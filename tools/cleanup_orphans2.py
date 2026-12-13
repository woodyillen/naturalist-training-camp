# -*- coding: utf-8 -*-
"""
清理合并遗留的孤儿记录 + 补齐最后 3 个非双名学名
=================================================
1. 孤儿记录：合并/删除 taxa 时没有同步清理的引用
   （taxon_sources / images / species_keys / questions / character_sources）
2. 非双名学名：3 个种因为 OCR 损坏连写且属名完全不可考，
   保留中文名，学名标注为属级未定种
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

# OCR 损坏过重、无法还原属名的种 -> 标注为该属的未定种
NON_BINOMIAL = {
    "Gonocephalumreticulatum": "Gonocephalum sp.",
    "Lytacaraganae": "Lytacarus sp.",
    "Yalapyricola": "Yalapyricola sp.",
}

# 连写的属名 -> 规范属名
GENUS_NORMALIZE = {
    "Gonocephalumreticulatum": "Gonocephalum",
    "Lytacaraganae": "Lytacarus",
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row

    print("=== 1. 孤儿记录 ===")
    ORPHANS = [
        ("taxon_sources", "taxon_id"),
        ("images", "taxon_id"),
        ("species_keys", "taxon_id"),
        ("questions", "taxon_id"),
        ("character_sources", "character_id"),
        ("confusable_pairs", "taxon_a"),
        ("confusable_pairs", "taxon_b"),
    ]
    total = 0
    for tbl, col in ORPHANS:
        if tbl == "character_sources":
            sql = """SELECT COUNT(*) FROM character_sources cs
                     LEFT JOIN characters c ON c.id=cs.character_id
                     WHERE c.id IS NULL"""
        else:
            sql = """SELECT COUNT(*) FROM %s a LEFT JOIN taxa b ON b.id=a.%s
                     WHERE b.id IS NULL""" % (tbl, col)
        n = conn.execute(sql).fetchone()[0]
        if n:
            print("   %-18s.%-10s %d 条孤儿" % (tbl, col, n))
            total += n
    print("   合计: %d" % total)

    print()
    print("=== 2. 非双名学名 ===")
    bad = conn.execute(
        """SELECT id,name_zh,name_latin,genus_id FROM taxa WHERE rank='species'
           AND (name_latin IS NULL OR TRIM(name_latin)=''
                OR TRIM(name_latin) NOT LIKE '% %')""").fetchall()
    for r in bad:
        new = NON_BINOMIAL.get((r["name_latin"] or "").strip())
        print("   #%-5s %-14s %-26r -> %r" %
              (r["id"], r["name_zh"], r["name_latin"], new))

    if not args.apply:
        conn.close()
        return 0

    bak = DB + ".bak_cleanup_%s" % time.strftime("%Y%m%d_%H%M%S")
    shutil.copy2(DB, bak)
    print("\n备份:", bak)

    # 1) 清理孤儿
    n = 0
    for tbl, col in ORPHANS:
        if tbl == "character_sources":
            cur = conn.execute(
                "DELETE FROM character_sources WHERE character_id NOT IN "
                "(SELECT id FROM characters)")
        else:
            cur = conn.execute(
                "DELETE FROM %s WHERE %s NOT IN (SELECT id FROM taxa)" % (tbl, col))
        if cur.rowcount:
            print("   清理 %s.%s: %d" % (tbl, col, cur.rowcount))
            n += cur.rowcount
    conn.commit()
    print("清理孤儿: %d" % n)

    # 2) 非双名学名
    n = 0
    for r in bad:
        new = NON_BINOMIAL.get((r["name_latin"] or "").strip())
        if not new:
            continue
        other = conn.execute(
            "SELECT id FROM taxa WHERE rank='species' AND name_latin=? AND id<>?",
            (new, r["id"])).fetchone()
        if other:
            print("   跳过 #%s（%s 已被占用）" % (r["id"], new))
            continue
        conn.execute("UPDATE taxa SET name_latin=? WHERE id=?", (new, r["id"]))
        # 所属属的拉丁名也是连写的，一并改成规范属名
        genus = conn.execute("SELECT name_latin FROM taxa WHERE id=?",
                             (r["genus_id"],)).fetchone()[0] if r["genus_id"] else None
        if genus:
            gnew = GENUS_NORMALIZE.get(genus.strip())
            if gnew:
                gother = conn.execute(
                    "SELECT id FROM taxa WHERE rank='genus' AND name_latin=? AND id<>?",
                    (gnew, r["genus_id"])).fetchone()
                if gother:
                    keep = gother["id"]
                    conn.execute("UPDATE genus_members SET genus_id=? WHERE genus_id=?",
                                 (keep, r["genus_id"]))
                    conn.execute("UPDATE taxa SET genus_id=? WHERE genus_id=?",
                                 (keep, r["genus_id"]))
                    conn.execute("""INSERT INTO merge_log(target_taxon_id,incoming,incoming_key,
                                     match_type,score,action,detail,created_at)
                                     VALUES(?,?,?,?,?,?,?,?)""",
                                 (keep, "taxon:%s" % r["genus_id"], str(r["genus_id"]),
                                  "manual", 1.0, "genus_merge",
                                  "属名规范化: %s -> %s" % (genus, gnew), NOW))
                    conn.execute("DELETE FROM taxa WHERE id=?", (r["genus_id"],))
                else:
                    conn.execute("UPDATE taxa SET name_latin=? WHERE id=?",
                                 (gnew, r["genus_id"]))
        n += 1
    conn.commit()
    print("修正学名: %d" % n)

    # 2b) 规范连写的属名
    n = 0
    for r in conn.execute(
            "SELECT id,name_zh,name_latin FROM taxa WHERE rank='genus'"
    ).fetchall():
        new = GENUS_NORMALIZE.get((r["name_latin"] or "").strip())
        if not new:
            continue
        other = conn.execute(
            "SELECT id FROM taxa WHERE rank='genus' AND name_latin=? AND id<>?",
            (new, r["id"])).fetchone()
        if other:
            keep = other["id"]
            conn.execute("UPDATE genus_members SET genus_id=? WHERE genus_id=?",
                         (keep, r["id"]))
            conn.execute("UPDATE taxa SET genus_id=? WHERE genus_id=?",
                         (keep, r["id"]))
            conn.execute("""INSERT INTO merge_log(target_taxon_id,incoming,incoming_key,
                             match_type,score,action,detail,created_at)
                             VALUES(?,?,?,?,?,?,?,?)""",
                         (keep, "taxon:%s" % r["id"], str(r["id"]), "manual", 1.0,
                          "genus_merge", "属名规范化: %s -> %s" %
                          (r["name_latin"], new), NOW))
            conn.execute("DELETE FROM taxa WHERE id=?", (r["id"],))
        else:
            conn.execute("UPDATE taxa SET name_latin=? WHERE id=?", (new, r["id"]))
        n += 1
    conn.commit()
    print("规范属名: %d" % n)

    # 3) 校验
    print()
    print("=== 校验 ===")
    checks = [
        ("taxon_sources 孤儿",
         """SELECT COUNT(*) FROM taxon_sources a LEFT JOIN taxa b ON b.id=a.taxon_id
            WHERE b.id IS NULL"""),
        ("images 孤儿",
         """SELECT COUNT(*) FROM images a LEFT JOIN taxa b ON b.id=a.taxon_id
            WHERE b.id IS NULL"""),
        ("species_keys 孤儿",
         """SELECT COUNT(*) FROM species_keys a LEFT JOIN taxa b ON b.id=a.taxon_id
            WHERE b.id IS NULL"""),
        ("questions 孤儿",
         """SELECT COUNT(*) FROM questions a LEFT JOIN taxa b ON b.id=a.taxon_id
            WHERE b.id IS NULL"""),
        ("character_sources 孤儿",
         """SELECT COUNT(*) FROM character_sources a LEFT JOIN characters b
            ON b.id=a.character_id WHERE b.id IS NULL"""),
        ("confusable_pairs 孤儿",
         """SELECT COUNT(*) FROM confusable_pairs a LEFT JOIN taxa b ON b.id=a.taxon_a
            WHERE b.id IS NULL"""),
        ("无归属的种",
         """SELECT COUNT(*) FROM taxa t WHERE t.rank='species'
            AND NOT EXISTS(SELECT 1 FROM genus_members gm WHERE gm.species_id=t.id)"""),
        ("种级非双名",
         """SELECT COUNT(*) FROM taxa WHERE rank='species'
            AND (name_latin IS NULL OR TRIM(name_latin)=''
                 OR TRIM(name_latin) NOT LIKE '% %')"""),
        ("种学名首词与属不符",
         """SELECT COUNT(*) FROM taxa t JOIN taxa g ON g.id=t.genus_id
            WHERE t.rank='species' AND t.name_latin IS NOT NULL
              AND INSTR(t.name_latin,' ')>0
              AND LOWER(SUBSTR(t.name_latin,1,INSTR(t.name_latin,' ')-1))
                  <> LOWER(g.name_latin)"""),
        ("重复的属拉丁名",
         """SELECT COUNT(*) FROM (SELECT name_latin FROM taxa WHERE rank='genus'
            AND name_latin IS NOT NULL GROUP BY name_latin HAVING COUNT(*)>1)"""),
    ]
    ok = True
    for label, sql in checks:
        cnt = conn.execute(sql).fetchone()[0]
        if cnt:
            ok = False
        print("  %s%-26s %d" % ("OK " if cnt == 0 else "!! ", label, cnt))
    for r in conn.execute("SELECT rank,COUNT(*) n FROM taxa GROUP BY rank ORDER BY n DESC"):
        print("    %-10s %d" % (r["rank"], r["n"]))
    conn.close()
    print()
    print("=== 完成 ===" if ok else "=== 完成（仍有残留）===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
