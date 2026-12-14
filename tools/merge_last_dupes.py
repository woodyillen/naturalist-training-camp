# -*- coding: utf-8 -*-
"""
合并最后一对重复种
=================================================
#2079 真棉阔柄跳小蜂       'Meta phycus'
#3206 膜翅目真棉阔柄跳小蜂 'Metaphycus sp.'
两者是同一个种（后者名字里带了"膜翅目"前缀，是入库时把分类阶元
混进种名的产物）。合并到信息更全的一个。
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

MERGE = (2079, 3206)   # (drop, keep)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row

    drop, keep = MERGE
    for i in MERGE:
        r = conn.execute("SELECT id,name_zh,name_latin,notes FROM taxa WHERE id=?", (i,)).fetchone()
        print("#%s %r %r  notes=%r" % (r["id"], r["name_zh"], r["name_latin"], r["notes"]))

    if not args.apply:
        conn.close()
        return 0

    bak = DB + ".bak_lastmerge_%s" % time.strftime("%Y%m%d_%H%M%S")
    shutil.copy2(DB, bak)
    print("\n备份:", bak)

    # 资料并入 keep
    for col in ("name_zh", "authority", "distribution_cn", "distribution_global",
                "habitat", "season", "body_length", "host_plants", "rarity",
                "red_list", "raw_description", "notes"):
        dv = conn.execute("SELECT %s FROM taxa WHERE id=?" % col, (drop,)).fetchone()[0]
        kv = conn.execute("SELECT %s FROM taxa WHERE id=?" % col, (keep,)).fetchone()[0]
        if not kv and dv:
            conn.execute("UPDATE taxa SET %s=? WHERE id=?" % col, (dv, keep))
    # keep 的名字去掉"膜翅目"前缀
    conn.execute("UPDATE taxa SET name_zh=? WHERE id=?",
                 ("真棉阔柄跳小蜂", keep))

    # 子记录迁移
    for tbl, col in (("character_sources", "taxon_id"),
                     ("taxon_sources", "taxon_id"),
                     ("figures", "taxon_id"),
                     ("species_keys", "taxon_id"),
                     ("questions", "taxon_id")):
        try:
            conn.execute("UPDATE %s SET %s=? WHERE %s=?" % (tbl, col, col),
                         (keep, drop))
        except sqlite3.Error:
            pass
    conn.execute("DELETE FROM genus_members WHERE species_id=?", (drop,))
    conn.execute("""INSERT INTO merge_log(target_taxon_id,incoming,incoming_key,
                     match_type,score,action,detail,created_at)
                     VALUES(?,?,?,?,?,?,?,?)""",
                 (keep, "taxon:%s" % drop, str(drop), "manual", 1.0,
                  "species_merge", "同种重复：真棉阔柄跳小蜂", NOW))
    conn.execute("DELETE FROM taxa WHERE id=?", (drop,))
    conn.commit()
    print("已合并 #%s -> #%s" % (drop, keep))

    print()
    print("=== 校验 ===")
    checks = [
        ("无归属的种",
         """SELECT COUNT(*) FROM taxa t WHERE t.rank='species'
            AND NOT EXISTS(SELECT 1 FROM genus_members gm WHERE gm.species_id=t.id)"""),
        ("genus_members 指向非属",
         """SELECT COUNT(*) FROM genus_members gm JOIN taxa g ON g.id=gm.genus_id
            WHERE g.rank<>'genus'"""),
        ("genus_members 指向非物种",
         """SELECT COUNT(*) FROM genus_members gm JOIN taxa s ON s.id=gm.species_id
            WHERE s.rank<>'species'"""),
        ("物种 genus_id 悬空",
         """SELECT COUNT(*) FROM taxa t LEFT JOIN taxa g ON g.id=t.genus_id
            WHERE t.rank='species' AND t.genus_id IS NOT NULL AND g.id IS NULL"""),
        ("重复的属拉丁名",
         """SELECT COUNT(*) FROM (SELECT name_latin FROM taxa WHERE rank='genus'
            AND name_latin IS NOT NULL GROUP BY name_latin HAVING COUNT(*)>1)"""),
        ("种学名首词与属不符",
         """SELECT COUNT(*) FROM taxa t JOIN taxa g ON g.id=t.genus_id
            WHERE t.rank='species' AND t.name_latin IS NOT NULL
              AND INSTR(t.name_latin,' ')>0
              AND LOWER(SUBSTR(t.name_latin,1,INSTR(t.name_latin,' ')-1))
                  <> LOWER(g.name_latin)"""),
    ]
    ok = True
    for label, sql in checks:
        cnt = conn.execute(sql).fetchone()[0]
        if cnt:
            ok = False
        print("  %s%-24s %d" % ("OK " if cnt == 0 else "!! ", label, cnt))
    for r in conn.execute("SELECT rank,COUNT(*) n FROM taxa GROUP BY rank ORDER BY n DESC"):
        print("    %-10s %d" % (r["rank"], r["n"]))
    conn.close()
    print()
    print("=== 完成 ===" if ok else "=== 完成（仍有残留）===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
