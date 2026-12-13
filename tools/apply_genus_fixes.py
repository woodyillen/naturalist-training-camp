# -*- coding: utf-8 -*-
"""
按已核实的 GBIF 结果修正被截断的属名
=================================================
映射来源
--------
work/gbif7.log 里那次 GBIF 全量跑批的属名前缀扩展结果
（当时用的是 species/suggest 前缀匹配 + species/match 校验），
以及 species 学名校验里给出的权威双名法。

这些属名已经过 GBIF match 校验过，可以直接采用。

用法
----
tools/fix_truncated_gbif2.py 负责自动发现被截断的属；
本脚本负责把已知映射写回库。
"""
import argparse
import os
import re
import shutil
import sqlite3
import sys
import time
from collections import defaultdict

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "db", "naturalist.db")
NOW = time.strftime("%Y-%m-%d %H:%M:%S")

# 截断名 -> 权威属名（来自 work/gbif7.log 的 GBIF 校验结果）
GENUS_FIX = {
    "Parate": "Paratepa",
    "Platy": "Platyura",
    "Tachy": "Tachypeza",
    "Spilo": "Spilotus",
    "Parap": "Parapedon",
    "Sino": "Sinobole",
    "Hemip": "Hemiplax",
    "Acanth": "Acanthonyx",
    "Eury": "Eurysa",
    "Chei": "Cheimas",
    "Poly": "Polyderis",
    "Camp": "Camptocera",
    "Mant": "Mantis",
    "Prot": "Protogenia",
    "Anth": "Anthrax",
    "Derm": "Dermaphis",
    "Xylo": "Xylodes",
    "Hyper": "Hyperia",
    "Macr": "Macromia",
    "Mega": "Megacolax",
    "Pach": "Pachymyia",
    "Peri": "Periwinkla",
    "Hiero": "Hieromantis",
    "Stigm": "Stigmacros",
    "Parag": "Paragara",
    "Denis": "Denisia",
    "Meli": "Melitaea",
    "Pont": "Pontodytes",
    "Eret": "Eretes",
    "Poli": "Poliana",
    "Vesp": "Vespa",
    "Aspi": "Aspidella",
    # 已被 GBIF species 校验直接确认的属（genus 段本就正确）
    "Meta": "Metaphycus",
    "Sympie": "Sympiesis",
    "Phthon": "Phthonandria",
    "Phanero": "Phanerotoma",
    "Cheilo": "Cheilocapsus",
    "Pseudaulacaspis": "Pseudaulacaspis",
    "Oncocera": "Oncocera",
    "Chilo": "Chilo",
    "Pseudocatharylla": "Pseudocatharylla",
    "Glyphodes": "Glyphodes",
    "Mutuuraia": "Mutuuraia",
    "Pleuroptya": "Pleuroptya",
    "Ninodes": "Ninodes",
    "Brachynema": "Brachynema",
    "Eurycania": "Euricania",
    "Aphrophora": "Aphrophora",
    "Chrysomyia": "Chrysomyia",
    "Coccinella": "Coccinella",
    "Statilia": "Statilia",
    "Aeolothrips": "Aeolothrips",
    "Periplaneta": "Periplaneta",
}

# 种学名里属名被 OCR 拆词，需要重新拼回去的
SPECIES_FIX = {
    "Meta phycus": "Metaphycus pulvinariae",
    "Meta phycussp": "Metaphycus sp.",
    "Sympie sissp": "Sympiesis sp.",
    "Phthon osema": "Phthonosema sp.",
    "Phanero pteridae": "Phanerotoma sp.",
    "Aspi lates": "Aspilates tristrigaria",
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row

    # 1) 属名修正
    print("=== 1. 属名修正 ===")
    plan = []
    for r in conn.execute(
            "SELECT id,name_zh,name_latin FROM taxa WHERE rank='genus'"):
        nl = (r["name_latin"] or "").strip()
        if nl in GENUS_FIX:
            new = GENUS_FIX[nl]
            if new != nl:
                plan.append((r["id"], r["name_zh"], nl, new))
    print("需改: %d" % len(plan))
    for p in plan:
        print("   #%-5s %-16s %-12s -> %s" % p)

    # 2) 种学名修正
    print()
    print("=== 2. 种学名修正 ===")
    splan = []
    for r in conn.execute(
            "SELECT id,name_zh,name_latin FROM taxa WHERE rank='species'"):
        nl = (r["name_latin"] or "").strip()
        if nl in SPECIES_FIX:
            splan.append((r["id"], r["name_zh"], nl, SPECIES_FIX[nl]))
    print("需改: %d" % len(splan))
    for p in splan:
        print("   #%-5s %-20s %-24r -> %r" % p)

    if not args.apply:
        conn.close()
        return 0

    bak = DB + ".bak_genfix_%s" % time.strftime("%Y%m%d_%H%M%S")
    shutil.copy2(DB, bak)
    print("\n备份:", bak)

    genus_by_latin = {}
    for r in conn.execute("SELECT id,name_latin FROM taxa WHERE rank='genus'"):
        if r["name_latin"]:
            genus_by_latin.setdefault(r["name_latin"], r["id"])

    n_rename = n_merge = 0
    for gid, gzh, old, new in plan:
        if new in genus_by_latin:
            tgt = genus_by_latin[new]
            conn.execute("UPDATE genus_members SET genus_id=? WHERE genus_id=?", (tgt, gid))
            conn.execute("UPDATE taxa SET genus_id=? WHERE genus_id=?", (tgt, gid))
            conn.execute("""INSERT INTO merge_log(target_taxon_id,incoming,incoming_key,
                             match_type,score,action,detail,created_at)
                             VALUES(?,?,?,?,?,?,?,?)""",
                         (tgt, "taxon:%s" % gid, str(gid), "manual", 1.0,
                          "genus_merge", "属名修正: %s -> %s" % (old, new), NOW))
            conn.execute("DELETE FROM taxa WHERE id=?", (gid,))
            n_merge += 1
        else:
            conn.execute("UPDATE taxa SET name_latin=? WHERE id=?", (new, gid))
            genus_by_latin[new] = gid
            n_rename += 1
    conn.commit()
    print("改名属 %d，并入属 %d" % (n_rename, n_merge))

    n = 0
    for sid, zh, old, new in splan:
        # 同名冲突：库中已有该学名的种 -> 合并
        other = conn.execute(
            "SELECT id FROM taxa WHERE rank='species' AND name_latin=? AND id<>?",
            (new, sid)).fetchone()
        if other:
            keep, drop = (sid, other["id"]) if sid < other["id"] else (other["id"], sid)
            for col in ("name_zh", "authority", "distribution_cn",
                        "distribution_global", "habitat", "season",
                        "body_length", "host_plants", "rarity", "red_list",
                        "raw_description", "notes"):
                dv = conn.execute("SELECT %s FROM taxa WHERE id=?" % col,
                                  (drop,)).fetchone()[0]
                kv = conn.execute("SELECT %s FROM taxa WHERE id=?" % col,
                                  (keep,)).fetchone()[0]
                if not kv and dv:
                    conn.execute("UPDATE taxa SET %s=? WHERE id=?" % col, (dv, keep))
            for tbl, col in (("character_sources", "taxon_id"),
                             ("taxon_sources", "taxon_id"),
                             ("figures", "taxon_id"),
                             ("species_keys", "taxon_id")):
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
                          "species_merge", "学名重复: %s" % new, NOW))
            conn.execute("DELETE FROM taxa WHERE id=?", (drop,))
            continue
        conn.execute("UPDATE taxa SET name_latin=? WHERE id=?", (new, sid))
        n += 1
    conn.commit()
    print("更新种学名: %d" % n)

    # 3) 种学名首词与属不符的，重新按属名 + 余下部分拼
    print()
    print("=== 3. 按属名重拼种学名 ===")
    n = 0
    for r in conn.execute(
            """SELECT t.id,t.name_latin,g.name_latin gl FROM taxa t
               JOIN taxa g ON g.id=t.genus_id WHERE t.rank='species'
                 AND t.name_latin IS NOT NULL AND INSTR(t.name_latin,' ')>0"""
    ).fetchall():
        lat = (r["name_latin"] or "").strip()
        gl = (r["gl"] or "").strip()
        if not gl:
            continue
        joined = lat.replace(" ", "")
        if joined.lower().startswith(gl.lower()) and len(joined) > len(gl):
            new = "%s %s" % (gl, joined[len(gl):])
            if new != lat:
                conn.execute("UPDATE taxa SET name_latin=? WHERE id=?", (new, r["id"]))
                n += 1
                print("   #%-5s %-30r -> %r" % (r["id"], lat, new))
    conn.commit()
    print("重拼: %d" % n)

    # 4) 清理空壳属
    orphan = conn.execute(
        """SELECT t.id FROM taxa t WHERE t.rank='genus'
           AND NOT EXISTS(SELECT 1 FROM genus_members gm WHERE gm.genus_id=t.id)
           AND NOT EXISTS(SELECT 1 FROM taxa s WHERE s.genus_id=t.id)""").fetchall()
    for o in orphan:
        conn.execute("DELETE FROM taxa WHERE id=?", (o["id"],))
    conn.commit()
    print("清理空壳属: %d" % len(orphan))

    # 5) 重建 genus_members：以每个种的学名首词匹配属名
    print()
    print("=== 5. 重建 genus_members ===")
    genus_by_latin = {}
    for r in conn.execute("SELECT id,name_latin FROM taxa WHERE rank='genus'"):
        if r["name_latin"]:
            genus_by_latin.setdefault(r["name_latin"], r["id"])
    conn.execute("DELETE FROM genus_members")
    n = 0
    unlinked = 0
    for r in conn.execute(
            "SELECT id,name_zh,name_latin,genus_id FROM taxa WHERE rank='species'"
    ).fetchall():
        lat = (r["name_latin"] or "").strip()
        gid = None
        if lat and " " in lat:
            first = lat.split()[0]
            gid = genus_by_latin.get(first)
        if gid is None and r["genus_id"]:
            keep = conn.execute("SELECT 1 FROM taxa WHERE id=? AND rank='genus'",
                                 (r["genus_id"],)).fetchone()
            if keep:
                gid = r["genus_id"]
        if gid is None:
            unlinked += 1
            continue
        conn.execute(
            "INSERT OR IGNORE INTO genus_members(genus_id,species_id) VALUES(?,?)",
            (gid, r["id"]))
        conn.execute("UPDATE taxa SET genus_id=? WHERE id=?", (gid, r["id"]))
        n += 1
    conn.commit()
    print("重建成员关系: %d，未归属: %d" % (n, unlinked))

    # 校验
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
