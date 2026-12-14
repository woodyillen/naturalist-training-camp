# -*- coding: utf-8 -*-
"""
修复外键完整性（PRAGMA foreign_key_check）
=================================================
背景
----
合并/删除 taxa 时，多个脚本没有同步清理所有引用表，
导致 PRAGMA foreign_key_check 报出孤儿行。

处理
----
对每张有外键的表：
  - characters.taxon_id    -> 指向已删种 -> 把特征迁到合并目标，或删除
  - synonyms.taxon_id      -> 指向已删种 -> 删除（异名随主体一起走）
  - latin_aliases.taxon_id -> 指向已删种 -> 删除
  - image_sources.image_id -> 指向已删图 -> 删除
  - merge_log.target_taxon_id -> 指向已删种 -> 置 NULL（保留合并历史）
另外还要处理 character_sources.character_id 的孤儿。
"""
import argparse
import os
import shutil
import sqlite3
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "db", "naturalist.db")
NOW = time.strftime("%Y-%m-%d %H:%M:%S")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row

    print("=== 修复前 ===")
    rows = conn.execute("PRAGMA foreign_key_check").fetchall()
    from collections import Counter
    print("   违规: %d 处 %s" % (len(rows), dict(Counter(r[0] for r in rows))))

    if not args.apply:
        conn.close()
        return 0

    bak = DB + ".bak_fkfix_%s" % time.strftime("%Y%m%d_%H%M%S")
    shutil.copy2(DB, bak)
    print("\n备份:", bak)

    total = 0

    # 1) merge_log：目标已删 -> 置空，保留历史记录
    cur = conn.execute(
        """UPDATE merge_log SET target_taxon_id=NULL
           WHERE target_taxon_id IS NOT NULL
             AND target_taxon_id NOT IN (SELECT id FROM taxa)""")
    print("merge_log.target_taxon_id 置空: %d" % cur.rowcount)
    total += cur.rowcount

    # 2) characters：指向已删种 -> 先找同名的存活种迁移，否则删除
    orphans = conn.execute(
        """SELECT c.id,c.taxon_id,c.char_text,t.name_zh,t.name_latin
           FROM characters c LEFT JOIN taxa t ON t.id=c.taxon_id
           WHERE c.taxon_id IS NOT NULL AND t.id IS NULL""").fetchall()
    print("characters 孤儿: %d" % len(orphans))
    for o in orphans:
        # 找同名存活种
        keep = conn.execute(
            """SELECT id FROM taxa WHERE rank='species' AND name_latin=?
               AND id<>? LIMIT 1""",
            (o["name_latin"], o["taxon_id"])).fetchone()
        if keep:
            try:
                conn.execute("UPDATE characters SET taxon_id=? WHERE id=?",
                             (keep["id"], o["id"]))
                conn.execute(
                    "UPDATE character_sources SET character_id=? WHERE character_id=?",
                    (keep["id"], o["id"]))
                continue
            except sqlite3.Error:
                pass
        conn.execute("DELETE FROM character_sources WHERE character_id=?", (o["id"],))
        conn.execute("DELETE FROM characters WHERE id=?", (o["id"],))
        total += 1
    conn.commit()

    # 3) synonyms / latin_aliases：删除
    for tbl in ("synonyms", "latin_aliases"):
        cur = conn.execute(
            """DELETE FROM %s WHERE taxon_id IS NOT NULL
               AND taxon_id NOT IN (SELECT id FROM taxa)""" % tbl)
        print("%s 孤儿清理: %d" % (tbl, cur.rowcount))
        total += cur.rowcount
    conn.commit()

    # 4) image_sources：图片已删
    cur = conn.execute(
        """DELETE FROM image_sources WHERE image_id IS NOT NULL
           AND image_id NOT IN (SELECT id FROM images)""")
    print("image_sources 孤儿清理: %d" % cur.rowcount)
    total += cur.rowcount
    conn.commit()

    # 5) character_sources：特征已删
    cur = conn.execute(
        """DELETE FROM character_sources WHERE character_id IS NOT NULL
           AND character_id NOT IN (SELECT id FROM characters)""")
    print("character_sources 孤儿清理: %d" % cur.rowcount)
    total += cur.rowcount
    conn.commit()

    # 6) 其余表通用清理
    GENERIC = [
        ("taxon_sources", "taxon_id", "taxa"),
        ("species_keys", "taxon_id", "taxa"),
        ("questions", "taxon_id", "taxa"),
        ("images", "taxon_id", "taxa"),
        ("images", "plate_id", "plates"),
        ("genus_members", "genus_id", "taxa"),
        ("genus_members", "species_id", "taxa"),
        ("questions", "image_id", "images"),
        ("taxon_sources", "book_id", "books"),
        ("character_sources", "book_id", "books"),
        ("species_keys", "primary_book_id", "books"),
        ("image_sources", "book_id", "books"),
    ]
    for tbl, col, ref in GENERIC:
        try:
            cur = conn.execute(
                "DELETE FROM %s WHERE %s IS NOT NULL AND %s NOT IN "
                "(SELECT id FROM %s)" % (tbl, col, col, ref))
            if cur.rowcount:
                print("%s.%s 孤儿清理: %d" % (tbl, col, cur.rowcount))
                total += cur.rowcount
        except sqlite3.Error:
            pass
    conn.commit()

    # 7) confusable_pairs：任一端已删则整对删除
    try:
        cur = conn.execute(
            """DELETE FROM confusable_pairs
               WHERE taxon_a NOT IN (SELECT id FROM taxa)
                  OR taxon_b NOT IN (SELECT id FROM taxa)""")
        print("confusable_pairs 孤儿清理: %d" % cur.rowcount)
        total += cur.rowcount
    except sqlite3.Error:
        pass
    conn.commit()

    print()
    print("=== 修复后 ===")
    rows = conn.execute("PRAGMA foreign_key_check").fetchall()
    print("   违规: %d 处 %s" % (len(rows), dict(Counter(r[0] for r in rows))))
    print("   共处理: %d" % total)
    conn.close()
    return 0 if not rows else 1


if __name__ == "__main__":
    sys.exit(main())
