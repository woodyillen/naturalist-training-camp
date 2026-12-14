# -*- coding: utf-8 -*-
"""
种学名最终校正（处理 OCR 空格落在属名内部的情况）
=================================================
背景
----
OCR 把属名和种加词之间的空格放错了位置：
    "Parate noderasinensis"  属 = Paratepa
    连写 = "Paratenoderasinensis"
    -> "Paratepa noderasinensis"   (Paratepa + noderasinensis)

    "Eury styluscostalis"  属 = Eurysa
    连写 = "Eurystyluscostalis"
    -> "Eurysa st yluscostalis"? 不对：
       实际是 "Eurysa" + "styluscostalis" -> "Eurysa styluscostalis"

规则
----
1. 连写名以所属属名开头 -> "属名 " + 余下
2. 连写名不以属名开头，但属名是连写名的前缀（如 Chrysomyia vs Chrysomya）
   -> 该属名本身是同物异名，保留原学名不动
3. 属名与连写名首词不匹配，且库里没有能匹配的属 -> 不动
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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row

    genus_by_latin = {}
    for r in conn.execute("SELECT id,name_latin FROM taxa WHERE rank='genus'"):
        if r["name_latin"]:
            genus_by_latin.setdefault(r["name_latin"], r["id"])

    rows = conn.execute(
        """SELECT t.id,t.name_zh,t.name_latin,g.name_latin gl
           FROM taxa t JOIN taxa g ON g.id=t.genus_id
           WHERE t.rank='species' AND t.name_latin IS NOT NULL
             AND INSTR(t.name_latin,' ')>0"""
    ).fetchall()

    plan = []
    for r in rows:
        lat = (r["name_latin"] or "").strip()
        gl = (r["gl"] or "").strip()
        if not gl:
            continue
        first = lat.split()[0]
        if first.lower() == gl.lower():
            continue  # 已经对上了
        joined = lat.replace(" ", "")
        jl = joined.lower()
        glj = gl.replace(" ", "").lower()
        if jl.startswith(glj) and len(joined) > len(glj):
            new = "%s %s" % (gl, joined[len(glj):])
            plan.append((r["id"], r["name_zh"], lat, new, gl))
            continue
        # 属名是连写名的前缀（属名被 GBIF 换成同物异名）
        if glj and jl.startswith(glj[:max(3, len(glj) - 2)]):
            continue
        plan.append((r["id"], r["name_zh"], lat, None, gl))

    fix = [p for p in plan if p[3]]
    stuck = [p for p in plan if not p[3]]
    print("=== 可自动修: %d / 待人工: %d ===" % (len(fix), len(stuck)))
    for p in fix:
        print("   FIX  #%-5s %-18s %-34r -> %r" % (p[0], p[1], p[2], p[3]))
    for p in stuck:
        print("   ??   #%-5s %-18s %-34r 属=%s" % (p[0], p[1], p[2], p[4]))

    if not args.apply:
        conn.close()
        return 0

    bak = DB + ".bak_finalbino_%s" % time.strftime("%Y%m%d_%H%M%S")
    shutil.copy2(DB, bak)
    print("\n备份:", bak)

    n = 0
    for sid, zh, old, new, gl in fix:
        other = conn.execute(
            "SELECT id FROM taxa WHERE rank='species' AND name_latin=? AND id<>?",
            (new, sid)).fetchone()
        if other:
            print("   跳过 #%s（%s 已被占用）" % (sid, new))
            continue
        conn.execute("UPDATE taxa SET name_latin=? WHERE id=?", (new, sid))
        n += 1
    conn.commit()
    print("已修: %d" % n)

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
