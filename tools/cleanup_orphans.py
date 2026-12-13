"""
博物学家 · 孤儿数据清理
=======================
清除引用了已不存在 taxon 的子表行。

多图鉴累积场景下，合并/删除物种后常会留下孤儿：
  - taxon_sources / characters / images / genus_members / species_keys
  - latin_aliases / merge_log / character_sources / image_sources

这些行会污染统计、拖慢查询，还会让 `PRAGMA foreign_key_check` 报错。
本工具按依赖顺序清理，并把清理结果记入 `ingest_issues` 留痕。

用法：
    python tools/cleanup_orphans.py --report
    python tools/cleanup_orphans.py --apply
"""
import os
import sys
import sqlite3
import argparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "db", "naturalist.db")

# (子表, 外键列, 父表) —— 按依赖顺序排列：先删依赖字符/图片的，再删依赖物种的
CLEANUP_ORDER = [
    ("character_sources", "character_id", "characters"),
    ("image_sources", "image_id", "images"),
    ("characters", "taxon_id", "taxa"),
    ("images", "taxon_id", "taxa"),
    ("taxon_sources", "taxon_id", "taxa"),
    ("species_keys", "taxon_id", "taxa"),
    ("latin_aliases", "taxon_id", "taxa"),
    ("merge_log", "target_taxon_id", "taxa"),
    ("genus_members", "species_id", "taxa"),
    ("genus_members", "genus_id", "taxa"),
    ("synonyms", "taxon_id", "taxa"),
]


def count_orphans(conn, child, fkcol, parent):
    try:
        return conn.execute(
            """SELECT COUNT(*) FROM %s c
               WHERE c.%s IS NOT NULL AND NOT EXISTS
                 (SELECT 1 FROM %s p WHERE p.id=c.%s)"""
            % (child, fkcol, parent, fkcol)).fetchone()[0]
    except sqlite3.Error:
        return 0


def main():
    ap = argparse.ArgumentParser(description="清理孤儿数据")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--report", action="store_true")
    args = ap.parse_args()

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row

    total = 0
    plan = []
    for child, fkcol, parent in CLEANUP_ORDER:
        n = count_orphans(conn, child, fkcol, parent)
        if n:
            plan.append((child, fkcol, parent, n))
            total += n

    print("=== 孤儿数据 ===")
    if not plan:
        print("  无孤儿数据，库是干净的。")
    for child, fkcol, parent, n in plan:
        print("  %-20s.%-18s -> %-12s %d 行" % (child, fkcol, parent, n))
    print("  合计: %d 行" % total)

    fk = conn.execute("PRAGMA foreign_key_check").fetchall()
    print()
    print("PRAGMA foreign_key_check: %d 处违规" % len(fk))

    if not args.apply:
        print()
        print("(--report 模式，未写库)")
        conn.close()
        return 0

    conn.execute("PRAGMA foreign_keys=OFF")
    removed = 0

    # 循环清理直到收敛：
    # 子表（如 character_sources）清理时父行还在，
    # 之后父行被删又会制造新的孤儿，所以要反复扫。
    for rnd in range(6):
        round_removed = 0
        for child, fkcol, parent, n in plan:
            cur = conn.execute(
                """DELETE FROM %s WHERE %s IS NOT NULL AND NOT EXISTS
                   (SELECT 1 FROM %s p WHERE p.id=%s.%s)"""
                % (child, fkcol, parent, child, fkcol))
            if cur.rowcount:
                print("  清理 %-20s %d 行" % (child, cur.rowcount))
                round_removed += cur.rowcount
        removed += round_removed
        if round_removed == 0:
            break
        # 重新扫描，找出因父行删除而新产生的孤儿
        plan = []
        for child, fkcol, parent in CLEANUP_ORDER:
            n = count_orphans(conn, child, fkcol, parent)
            if n:
                plan.append((child, fkcol, parent, n))

    # 留下痕迹
    try:
        conn.execute(
            """INSERT INTO ingest_issues (book_id, page_no, level, code, message)
               VALUES (NULL, NULL, 'warn', 'orphan_cleanup', ?)""",
            ("清理孤儿数据 %d 行" % removed,))
    except sqlite3.Error:
        pass

    conn.commit()

    fk2 = conn.execute("PRAGMA foreign_key_check").fetchall()
    print()
    print("清理 %d 行" % removed)
    print("清理后 foreign_key_check: %d 处违规" % len(fk2))

    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
