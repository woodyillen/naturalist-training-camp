"""博物学家 · 生僻字 OCR 误识别修正

OCR 常把昆虫名里的生僻字认成形近字：
  蠹 -> 囊 / 蠢      蛾 -> 娥      蝽 -> 春 / 椿      蜂 -> 峰
本脚本按「正确全名 -> 错误全名」精确映射修正，避免误伤含该字的
合法名称（例如「臭椿沟眶象」里的「椿」是寄主植物，不能改成「蝽」）。

用法：
    python tools/fix_rare_chars.py           # 预览
    python tools/fix_rare_chars.py --apply   # 写回数据库（自动备份）
"""
import os
import sys
import io
import shutil
import sqlite3
import json

if hasattr(sys.stdout, 'buffer'):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, 'db', 'naturalist.db')

# (错误名, 正确名) —— 只在完整中文名上匹配
NAME_FIXES = {
    # 蠹 -> 囊（鞘翅目小蠹科 / 长蠹科）
    '中华圆皮囊': '中华圆皮蠹',
    '黑毛皮囊': '黑毛皮蠹',
    '日本双棘长囊': '日本双棘长蠹',
    '日本双棘长囊属': '日本双棘长蠹属',
    '洁长棒长囊': '洁长棒长蠹',
    '脐腹小囊': '脐腹小蠹',
    '柏肤小囊': '柏肤小蠹',
    '热河梢小囊': '热河梢小蠹',
    '窃蠢': '窃蠹',
    # 蠹蛾 -> 囊蛾（鳞翅目木蠹蛾科）
    '榆木囊蛾': '榆木蠹蛾',
    '榆木囊蛾属': '榆木蠹蛾属',
    # 金小蜂：寄生小蠹的，"小囊" 应为 "小蠹"
    '小囊凹面四斑金小蜂': '小蠹凹面四斑金小蜂',
    '小囊凹面四斑金小蜂属': '小蠹凹面四斑金小蜂属',
    # 蛾 -> 娥
    '大袋娥': '大袋蛾',
    '小菜娥': '小菜蛾',
    '四点绢娥': '四点绢蛾',
    '梨娜刺蛾娥': '梨娜刺蛾',
    '榆凤娥': '榆凤蛾',
    '豆天娥': '豆天蛾',
    '松黑天娥': '松黑天蛾',
    '戚夜娥': '戚夜蛾',
    '戚夜娥属': '戚夜蛾属',
    '残夜娥': '残夜蛾',
    '刀夜娥': '刀夜蛾',
    # 蝽 -> 春
    '春尺': '蝽尺',  # 暂不采用：见下方 SKIP
    # 蜂 -> 峰
    '突峰尺蛾属': '突蜂尺蛾属',  # 暂不采用：见下方 SKIP
}
# 这些名字本身合法/需人工确认，不自动改
SKIP = {'春尺', '突峰尺蛾属', '小长椿属', '霜天蛾属'}
for k in SKIP:
    NAME_FIXES.pop(k, None)

# OCR 文本修正对：用于特征描述、题干、选项等长文本
# 仅在明确构词环境里替换，降低误伤
TEXT_FIXES = [
    ('皮囊', '皮蠹'),
    ('长囊', '长蠹'),
    ('小囊', '小蠹'),       # 前提：全库扫描确认 "小囊" 都为误识别
    ('梢小囊', '梢小蠹'),
    ('木囊蛾', '木蠹蛾'),
    ('袋娥', '袋蛾'),
    ('菜娥', '菜蛾'),
    ('绢娥', '绢蛾'),
    ('凤娥', '凤蛾'),
    ('天娥', '天蛾'),
    ('夜娥', '夜蛾'),
    ('刺蛾娥', '刺蛾'),
]


def main():
    apply = '--apply' in sys.argv
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row

    # 检查待修正的 taxa
    plan = []
    for wrong, right in NAME_FIXES.items():
        rows = conn.execute('SELECT id, name_zh FROM taxa WHERE name_zh = ?',
                            (wrong,)).fetchall()
        for r in rows:
            plan.append((r['id'], wrong, right))

    print(f'=== 物种名修正 {len(plan)} 条 ===')
    for tid, wrong, right in plan:
        print(f'  #{tid} {wrong} -> {right}')

    # 统计文本字段
    text_tables = {
        'taxa': ['name_zh', 'raw_description', 'notes'],
        'synonyms': ['name'],
        'characters': ['char_text'],
        'questions': ['stem', 'options', 'explanation'],
        'taxon_sources': ['zh_name'],
        'books': ['title'],
    }
    text_plan = []
    for table, cols in text_tables.items():
        try:
            cols_exist = [r[1] for r in conn.execute('PRAGMA table_info(' + table + ')')]
        except sqlite3.Error:
            continue
        for col in cols:
            if col not in cols_exist:
                continue
            for wrong, right in TEXT_FIXES:
                n = conn.execute(
                    f'SELECT count(*) FROM {table} WHERE {col} LIKE ?',
                    ('%' + wrong + '%',)).fetchone()[0]
                if n:
                    text_plan.append((table, col, wrong, right, n))
    print(f'\n=== 文本字段修正 {len(text_plan)} 组 ===')
    for t in text_plan:
        print('  ', t)

    if not apply:
        print('\n（预览模式，未写回。加 --apply 执行）')
        return

    # 备份
    backup = DB + '.bak_rare_chars'
    shutil.copy2(DB, backup)
    print('\n已备份:', backup)

    # 创建修正记录表
    conn.execute('''CREATE TABLE IF NOT EXISTS char_fix_log
        (id INTEGER PRIMARY KEY, table_name TEXT, field TEXT,
         old TEXT, new TEXT, n INTEGER, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)''')

    # 1) taxa.name_zh 精确修正
    for wrong, right in NAME_FIXES.items():
        cur = conn.execute('UPDATE taxa SET name_zh = ?, updated_at = CURRENT_TIMESTAMP WHERE name_zh = ?',
                           (right, wrong))
        if cur.rowcount:
            conn.execute('INSERT INTO char_fix_log(table_name,field,old,new,n) VALUES(?,?,?,?,?)',
                         ('taxa', 'name_zh', wrong, right, cur.rowcount))

    # 2) 文本字段子串修正
    for table, col, wrong, right, _ in text_plan:
        if table == 'taxa' and col == 'name_zh':
            continue  # 已按精确名修正
        # 用 replace() 一次完成
        n = conn.execute(
            f'UPDATE {table} SET {col} = replace({col}, ?, ?) WHERE {col} LIKE ?',
            (wrong, right, '%' + wrong + '%')).rowcount
        if n:
            conn.execute('INSERT INTO char_fix_log(table_name,field,old,new,n) VALUES(?,?,?,?,?)',
                         (table, col, wrong, right, n))

    conn.commit()
    print('写回完成。共修正记录:', conn.execute('SELECT count(*) FROM char_fix_log').fetchone()[0])

    # 重建 FTS 索引（名称变更后搜索需同步）
    try:
        conn.execute("INSERT INTO taxa_fts(taxa_fts) VALUES('rebuild')")
        conn.execute("INSERT INTO char_fts(char_fts) VALUES('rebuild')")
        conn.commit()
        print('FTS 索引已重建')
    except sqlite3.Error as e:
        print('FTS 重建跳过:', e)
    conn.close()


if __name__ == '__main__':
    main()
