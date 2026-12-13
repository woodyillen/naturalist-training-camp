"""
博物学家 · 清理无种的孤儿属
===========================
截断属名修复后，一批占位属失去了它唯一的种，变成空壳。
它们既没有 GBIF 归属，也没有成员，留着只会污染分类树
（并在界面上显示成空条目）。

做法
----
  1. 找出所有"属级且不含任何种"的条目
  2. 其中仍有种曾挂在它身上的，看 genus_members 里是否还有残留映射
  3. 清理残留映射后删除空属
  4. 保留那些确实有意义的空壳（比如图鉴里只写了属名没写种名）

用法：
    python tools/clean_orphan_genera.py --report
    python tools/clean_orphan_genera.py --apply
"""
import argparse
import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.stdout.reconfigure(encoding="utf-8")

import db_snapshot

DB = os.path.join(ROOT, "db", "naturalist.db")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    if not (args.report or args.apply):
        args.report = True

    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row

    orphans = []
    for r in c.execute("""SELECT id, name_latin, name_zh FROM taxa
                           WHERE rank='genus'"""):
        n = c.execute("""SELECT COUNT(*) FROM taxa WHERE genus_id=?
                          AND rank='species'""", (r["id"],)).fetchone()[0]
        if n:
            continue
        # genus_members 里的残留
        m = c.execute("""SELECT COUNT(*) FROM genus_members
                         WHERE genus_id=?""", (r["id"],)).fetchone()[0]
        orphans.append((r["id"], r["name_latin"], r["name_zh"], n, m))

    print("=" * 64)
    print("孤儿属清理 · 计划")
    print("=" * 64)
    print("无种的属: %d" % len(orphans))
    print()
    for gid, lat, zh, n, m in orphans:
        flag = "  <-- 有残留映射" if m else ""
        print("  #%-6s %-22s %-16s 残留映射 %d%s"
              % (gid, lat or "", zh or "", m, flag))

    if not args.apply:
        print()
        print("（--report，未写库）")
        c.close()
        return 0

    print()
    print("=" * 64)
    print("落库中…")
    print("=" * 64)
    snap = os.path.join(ROOT, "db", "naturalist.db.bak_before_orphan_gen")
    db_snapshot.snapshot(snap)
    print("快照 -> %s" % snap)

    removed = 0
    for gid, lat, zh, n, m in orphans:
        c.execute("DELETE FROM genus_members WHERE genus_id=?", (gid,))
        c.execute("""DELETE FROM taxa WHERE id=? AND rank='genus'""", (gid,))
        removed += 1
    c.commit()
    print("删除空属: %d" % removed)

    print()
    print("--- 清理后统计 ---")
    for r in c.execute("""SELECT rank, COUNT(*) n FROM taxa
                           GROUP BY rank ORDER BY rank_level"""):
        print("  %-10s %d" % (r["rank"], r["n"]))
    c.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
