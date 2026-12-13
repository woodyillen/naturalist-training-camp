# -*- coding: utf-8 -*-
"""
收尾：修正 GBIF 属名里的 "van-der" 冗余，并处理最后 9 个不匹配
=================================================
背景
----
GBIF 的 genus 字段有时会带作者名（"Periphyllus van-der"），
取最长属名就选中了这种脏数据。
另外还有 9 个种因 OCR 损坏过重，GBIF 查不到，需要人工规则兜底。
"""
import argparse
import os
import re
import shutil
import sqlite3
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "db", "naturalist.db")
NOW = time.strftime("%Y-%m-%d %H:%M:%S")

# OCR 损坏过重、GBIF 查不到的种，按原始连写名人工定属
MANUAL = {
    # 连写名 -> (权威双名, 属名)
    "Paratenoderaaridifolia": ("Paratenodera aridifolia", "Paratenodera"),
    "Eurycaniaclara": ("Euricania clara", "Euricania"),
    "Metaphycus": ("Metaphycus sp.", "Metaphycus"),
    "Deniset": ("Denisia et", "Denisia"),
    "Polygonia": ("Polygonia comma", "Polygonia"),
    "Polistidae": ("Polistes stidae", "Polistes"),
    "Anthophora": ("Anthophora sp.", "Anthophora"),
}

# GBIF genus 字段里带的作者名尾巴
AUTHOR_SUFFIX = re.compile(r"\s+(van-der|van-der\s+\w+|der\s+\w+)$", re.I)


def clean_genus(g):
    """去掉 GBIF genus 字段里的作者名尾巴。"""
    if not g:
        return g
    return AUTHOR_SUFFIX.sub("", g).strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row

    # 1) 清洗属名里的作者名尾巴
    print("=== 1. 清洗属名 ===")
    dirty = conn.execute(
        """SELECT id,name_zh,name_latin FROM taxa WHERE rank='genus'
           AND (name_latin LIKE '% van-der%' OR name_latin LIKE '% der %')""").fetchall()
    print("含作者名的属: %d" % len(dirty))
    for r in dirty:
        print("   #%-5s %-20s %r -> %r" %
              (r["id"], r["name_zh"], r["name_latin"], clean_genus(r["name_latin"])))

    # 2) 剩余不匹配的种
    print()
    print("=== 2. 剩余不匹配 ===")
    rows = conn.execute(
        """SELECT t.id,t.name_zh,t.name_latin,g.name_latin gl,g.id gid
           FROM taxa t JOIN taxa g ON g.id=t.genus_id
           WHERE t.rank='species' AND t.name_latin IS NOT NULL
             AND INSTR(t.name_latin,' ')>0
             AND LOWER(SUBSTR(t.name_latin,1,INSTR(t.name_latin,' ')-1))
                 <> LOWER(g.name_latin)"""
    ).fetchall()
    print("剩余: %d" % len(rows))
    plan = []
    for r in rows:
        joined = (r["name_latin"] or "").replace(" ", "")
        hit = MANUAL.get(joined)
        if hit:
            plan.append((r["id"], r["name_zh"], r["name_latin"], hit[0], hit[1]))
        else:
            plan.append((r["id"], r["name_zh"], r["name_latin"], None, None))
    for p in plan:
        if p[3]:
            print("   #%-5s %-20s %-30r -> %-28r 属=%s" % p)
        else:
            print("   #%-5s %-20s %-30r -> ??" % p[:3])

    if not args.apply:
        conn.close()
        return 0

    bak = DB + ".bak_polish_%s" % time.strftime("%Y%m%d_%H%M%S")
    shutil.copy2(DB, bak)
    print("\n备份:", bak)

    # 1) 清洗属名
    n = 0
    for r in dirty:
        new = clean_genus(r["name_latin"])
        other = conn.execute(
            "SELECT id FROM taxa WHERE rank='genus' AND name_latin=? AND id<>?",
            (new, r["id"])).fetchone()
        if other:
            # 与已有属重名 -> 合并
            keep = other["id"]
            conn.execute("UPDATE genus_members SET genus_id=? WHERE genus_id=?", (keep, r["id"]))
            conn.execute("UPDATE taxa SET genus_id=? WHERE genus_id=?", (keep, r["id"]))
            conn.execute("""INSERT INTO merge_log(target_taxon_id,incoming,incoming_key,
                             match_type,score,action,detail,created_at)
                             VALUES(?,?,?,?,?,?,?,?)""",
                         (keep, "taxon:%s" % r["id"], str(r["id"]), "manual", 1.0,
                          "genus_merge", "属名去作者名后重名", NOW))
            conn.execute("DELETE FROM taxa WHERE id=?", (r["id"],))
        else:
            conn.execute("UPDATE taxa SET name_latin=? WHERE id=?", (new, r["id"]))
            n += 1
    conn.commit()
    print("清洗属名: %d" % n)

    # 2) 人工兜底的种
    genus_by_latin = {}
    for r in conn.execute("SELECT id,name_latin FROM taxa WHERE rank='genus'"):
        if r["name_latin"]:
            genus_by_latin.setdefault(r["name_latin"], r["id"])

    n = 0
    for sid, zh, old, new, gname in plan:
        if not new:
            continue
        other = conn.execute(
            "SELECT id FROM taxa WHERE rank='species' AND name_latin=? AND id<>?",
            (new, sid)).fetchone()
        if other:
            print("   跳过 #%s（%s 已被占用）" % (sid, new))
            continue
        conn.execute("UPDATE taxa SET name_latin=? WHERE id=?", (new, sid))
        gid = genus_by_latin.get(gname)
        if gid is None:
            base = re.sub(r"[科目亚科].*$", "", zh) or gname
            cur = conn.execute(
                "INSERT INTO taxa(rank,name_zh,name_latin,rank_level,notes,created_at,updated_at)"
                " VALUES('genus',?,?,?,?,?,?)",
                (base + "属", gname, 4, "人工校正属名", NOW, NOW))
            gid = cur.lastrowid
            genus_by_latin[gname] = gid
        conn.execute("DELETE FROM genus_members WHERE species_id=? AND genus_id<>?",
                     (sid, gid))
        conn.execute("INSERT OR IGNORE INTO genus_members(genus_id,species_id) VALUES(?,?)",
                     (gid, sid))
        conn.execute("UPDATE taxa SET genus_id=? WHERE id=?", (gid, sid))
        n += 1
    conn.commit()
    print("人工兜底: %d" % n)

    # 3) 清理空壳属
    orphan = conn.execute(
        """SELECT t.id FROM taxa t WHERE t.rank='genus'
           AND NOT EXISTS(SELECT 1 FROM genus_members gm WHERE gm.genus_id=t.id)
           AND NOT EXISTS(SELECT 1 FROM taxa s WHERE s.genus_id=t.id)""").fetchall()
    for o in orphan:
        conn.execute("DELETE FROM taxa WHERE id=?", (o["id"],))
    conn.commit()
    print("清理空壳属: %d" % len(orphan))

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
