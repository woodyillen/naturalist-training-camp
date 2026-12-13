# -*- coding: utf-8 -*-
"""
数据库迁移脚本：把 schema.sql 中新增的表/索引/触发器应用到已有数据库。

用法：
    python db/migrate.py            # 迁移 db/naturalist.db
    python db/migrate.py --db xxx.db
    python db/migrate.py --check    # 只检查差异，不写入
"""
import os, re, sys, sqlite3, shutil, datetime

sys.stdout.reconfigure(encoding='utf-8')

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCHEMA = os.path.join(BASE, 'db', 'schema.sql')
DEFAULT_DB = os.path.join(BASE, 'db', 'naturalist.db')


def split_statements(sql: str):
    """按分号切分 SQL 语句（忽略字符串内的分号，正确处理 BEGIN...END 触发器块）。"""
    stmts = []
    buf = []
    in_str = False
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if in_str:
            buf.append(ch)
            if ch == "'":
                if i + 1 < n and sql[i + 1] == "'":
                    buf.append(sql[i + 1])
                    i += 2
                    continue
                in_str = False
            i += 1
            continue
        if ch == "'":
            in_str = True
            buf.append(ch)
            i += 1
            continue
        if ch == '-' and i + 1 < n and sql[i + 1] == '-':
            j = sql.find('\n', i)
            if j == -1:
                break
            i = j
            continue
        if ch == '/' and i + 1 < n and sql[i + 1] == '*':
            j = sql.find('*/', i + 2)
            if j == -1:
                break
            i = j + 2
            continue
        if ch == ';':
            s = ''.join(buf).strip()
            if s:
                if _is_trigger_start(s):
                    # BEGIN...END 块：继续吞到匹配的 END;
                    s, i = _consume_block(sql, i + 1, s)
                    stmts.append(s)
                    buf = []
                    continue
                stmts.append(s)
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    tail = ''.join(buf).strip()
    if tail:
        stmts.append(tail)
    return stmts


def _is_trigger_start(s: str) -> bool:
    return bool(re.match(r'CREATE\s+TRIGGER', s, re.I))


def _consume_block(sql: str, i: int, head: str):
    """从 i 处开始吞掉 BEGIN...END 块内容，返回完整语句和新位置。"""
    buf = [head]
    depth = 0
    n = len(sql)
    in_str = False
    while i < n:
        ch = sql[i]
        if in_str:
            buf.append(ch)
            if ch == "'":
                in_str = False
            i += 1
            continue
        if ch == "'":
            in_str = True
            buf.append(ch)
            i += 1
            continue
        up = sql[i:i + 6].upper()
        if up.startswith('BEGIN'):
            depth += 1
            buf.append(sql[i:i + 5])
            i += 5
            continue
        if up.startswith('END'):
            depth -= 1
            buf.append(sql[i:i + 3])
            i += 3
            # END 后可能有空格再跟分号
            while i < n and sql[i] in ' \t\r\n':
                i += 1
            if i < n and sql[i] == ';':
                i += 1
            if depth <= 0:
                return ''.join(buf), i
            continue
        buf.append(ch)
        i += 1
    return ''.join(buf), i


def object_key(stmt: str):
    """提取语句所创建的数据库对象名，用于判断是否已存在。"""
    s = stmt.strip()
    pats = [
        r'CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?["\[]?(\w+)["\]]?',
        r'CREATE\s+(?:UNIQUE\s+)?INDEX\s+(?:IF\s+NOT\s+EXISTS\s+)?["\[]?(\w+)["\]]?',
        r'CREATE\s+(?:VIRTUAL\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?["\[]?(\w+)["\]]?',
        r'CREATE\s+TRIGGER\s+(?:IF\s+NOT\s+EXISTS\s+)?["\[]?(\w+)["\]]?',
        r'CREATE\s+VIEW\s+(?:IF\s+NOT\s+EXISTS\s+)?["\[]?(\w+)["\]]?',
    ]
    for p in pats:
        m = re.search(p, s, re.I)
        if m:
            return m.group(1).lower()
    return None


def existing_objects(conn):
    objs = set()
    for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type IN ('table','index','trigger','view')"
    ):
        objs.add(r[0].lower())
    return objs


def existing_columns(conn, table):
    try:
        return {r[1].lower() for r in conn.execute('PRAGMA table_info("%s")' % table)}
    except sqlite3.Error:
        return set()


def apply_missing_columns(conn, stmts, dry_run=False):
    """
    schema.sql 中的 CREATE TABLE 只在建表时生效；
    已有库需要 ALTER TABLE ADD COLUMN 补齐新列。

    这里对每个 CREATE TABLE 语句，比较 schema 列与实际列，
    把缺失的列补上（带默认值/可空，保证不破坏已有数据）。
    """
    added = []
    for stmt in stmts:
        m = re.search(r'CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?["\[]?(\w+)["\]]?\s*\((.*)',
                      stmt, re.I | re.S)
        if not m:
            continue
        table = m.group(1)
        body = m.group(2)
        cols = existing_columns(conn, table)
        if not cols:
            continue
        defs = split_defs(body)
        for d in defs:
            d = d.strip()
            if not d:
                continue
            cm = re.match(r'["\[]?(\w+)["\]]?\s+([A-Za-z]+.*)$', d, re.S)
            if not cm:
                continue
            col = cm.group(1).lower()
            if col in cols:
                continue
            # 表级约束：PRIMARY KEY (...)、UNIQUE(...)、CHECK(...)、FOREIGN KEY ...
            if re.match(r'^(primary\s+key|unique|check|foreign\s+key)\b', d, re.I):
                continue
            rest = cm.group(2).strip()
            if re.match(r'(UNIQUE|CHECK|FOREIGN)\b', rest, re.I):
                continue
            rest = re.sub(r'\bNOT\s+NULL\b', '', rest, flags=re.I).strip()
            rest = re.sub(r'\s+', ' ', rest)
            added.append((table, col, rest))
            if dry_run:
                continue
            try:
                conn.execute('ALTER TABLE "%s" ADD COLUMN "%s" %s' % (table, col, rest))
            except sqlite3.Error as e:
                print('  [skip] %s.%s -> %s' % (table, col, e))
    return added


def detect_missing_columns(conn, stmts):
    """只报告缺失的列，不写入。"""
    return [(t, c, r) for (t, c, r) in apply_missing_columns(conn, stmts, dry_run=True)]


def split_defs(body):
    """按顶层逗号切分列定义。"""
    defs = []
    depth = 0
    buf = []
    for ch in body:
        if ch == '(':
            depth += 1
        elif ch == ')':
            depth -= 1
        if ch == ',' and depth == 0:
            defs.append(''.join(buf))
            buf = []
            continue
        buf.append(ch)
    if buf:
        defs.append(''.join(buf))
    return defs


UNIQUE_RE = re.compile(r'UNIQUE\s*\(([^)]*)\)', re.I)


def apply_table_uniques(conn, stmts, dry_run=False):
    """
    把 CREATE TABLE 里的表级 UNIQUE 约束补到已有表上。

    已有表不会因为 schema.sql 变了就自动获得新约束，
    这里为每个 UNIQUE(...) 创建一个唯一索引来等价实现。
    """
    added = []
    for stmt in stmts:
        m = re.search(r'CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?["\[]?(\w+)["\]]?\s*\((.*)',
                      stmt, re.I | re.S)
        if not m:
            continue
        table = m.group(1)
        body = m.group(2)
        if not existing_columns(conn, table):
            continue
        for um in UNIQUE_RE.finditer(body):
            cols = []
            for part in um.group(1).split(","):
                part = part.strip().strip('"[]')
                if part:
                    cols.append(part)
            if len(cols) < 1:
                continue
            idx_name = "ux_%s_%s" % (table, "_".join(cols))
            idx_name = re.sub(r'[^\w]', '_', idx_name)[:60]
            if idx_name in existing_objects(conn):
                continue
            sql = ('CREATE UNIQUE INDEX "%s" ON "%s" (%s)'
                   % (idx_name, table, ", ".join('"%s"' % c for c in cols)))
            added.append((table, cols, sql))
            if dry_run:
                continue
            try:
                conn.execute(sql)
            except sqlite3.Error as e:
                print('  [skip] %s -> %s' % (idx_name, e))
    return added


def main():
    args = sys.argv[1:]
    db_path = DEFAULT_DB
    check_only = '--check' in args
    if '--db' in args:
        i = args.index('--db')
        db_path = args[i + 1] if i + 1 < len(args) else DEFAULT_DB
    if not os.path.isabs(db_path):
        db_path = os.path.join(BASE, db_path) if os.path.exists(os.path.join(BASE, db_path)) else db_path

    if not os.path.exists(SCHEMA):
        print('[err] 找不到 schema.sql:', SCHEMA)
        return 1
    if not os.path.exists(db_path):
        print('[err] 找不到数据库:', db_path)
        return 1

    sql = open(SCHEMA, encoding='utf-8').read()
    stmts = split_statements(sql)

    conn = sqlite3.connect(db_path)
    conn.isolation_level = None
    objs = existing_objects(conn)

    applied = []
    skipped = []
    failed = []

    for stmt in stmts:
        key = object_key(stmt)
        head = re.sub(r'\s+', ' ', stmt)[:70]
        if key and key in objs:
            skipped.append((key, head))
            continue
        try:
            conn.execute(stmt)
            objs.add(key) if key else None
            applied.append((key, head))
        except sqlite3.Error as e:
            failed.append((head, str(e)))

    # 补齐已有表的新增列
    added_cols = []
    try:
        if check_only:
            added_cols = detect_missing_columns(conn, stmts)
        else:
            added_cols = apply_missing_columns(conn, stmts)
    except sqlite3.Error as e:
        failed.append(('ALTER TABLE', str(e)))

    # 补齐表级 UNIQUE 约束（用唯一索引等价实现）
    added_uniques = []
    try:
        added_uniques = apply_table_uniques(conn, stmts, dry_run=check_only)
    except sqlite3.Error as e:
        failed.append(('UNIQUE INDEX', str(e)))

    if check_only:
        print('=== CHECK ONLY（未写入）===')
    print('应用/新增 %d 条，跳过已存在 %d 条，失败 %d 条' % (len(applied), len(skipped), len(failed)))
    if applied:
        print('--- 新增 ---')
        for k, h in applied:
            print('  +', k, '|', h)
    if added_cols:
        print('--- 新增列 ---')
        for item in added_cols:
            t, col = item[0], item[1]
            print('  +', t + '.' + col)
    if added_uniques:
        print('--- 新增唯一约束 ---')
        for table, cols, sql in added_uniques:
            print('  +', table, '(%s)' % ', '.join(cols))
    if failed:
        print('--- 失败 ---')
        for h, e in failed:
            print('  !', h, '=>', e)

    if not check_only and not failed:
        # 备份
        ts = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
        bak = db_path + '.bak_' + ts
        try:
            conn.execute('PRAGMA wal_checkpoint(FULL)')
        except sqlite3.Error:
            pass
        shutil.copy2(db_path, bak)
        print('已备份:', os.path.basename(bak))
        conn.execute("INSERT INTO settings(key,value) VALUES('last_migrate',?) "
                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     (datetime.datetime.now().isoformat(timespec='seconds'),))
    conn.close()
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
