# -*- coding: utf-8 -*-
"""
按属名重写种学名（正确处理 OCR 空格）
=================================================
背景
----
OCR 把属名和种加词之间的空格放错了位置，或者把属名拆开了：

    "Parate noderasinensis"  属 = Paratepa
        连写 = "Paratenoderasinensis"
        属名 Paratepa 确实在连写名开头 -> "Paratepa noderasinensis" ✅
    "Peri phylluskoelreuteriae" 属 = Periwinkla
        连写 = "Periphylluskoelreuteriae"
        "Periwinkla" 不在开头 -> 属名本身是错的，不能只去空格

规则
----
1. 连写名以所属属名开头（不区分大小写）-> 用 "属名 种加词" 重写
2. 否则尝试用连写名的开头去匹配库里的其它属名（长者优先）-> 换属 + 重写
3. 都不行 -> 不动（保留原样，宁缺毋滥）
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
        joined = lat.replace(" ", "")
        jl = joined.lower()
        glj = gl.replace(" ", "").lower()
        new = None
        kind = ""
        if jl.startswith(glj) and len(joined) > len(glj):
            new = "%s %s" % (gl, joined[len(glj):])
            kind = "FIX"
        else:
            alt = None
            for cand in genus_by_latin:
                cl = cand.lower()
                if cl and jl.startswith(cl) and len(joined) > len(cl):
                    if alt is None or len(cl) > len(alt.lower()):
                        alt = cand
            if alt:
                new = "%s %s" % (alt, joined[len(alt):])
                kind = "REGN"
        if new and new != lat:
            plan.append((r["id"], r["name_zh"], lat, new, kind))

    print("=== 需修: %d ===" % len(plan))
    for p in plan:
        print("   %-4s #%-5s %-18s %-34r -> %r" % p)

    if not args.apply:
        conn.close()
        return 0

    bak = DB + ".bak_rebinom_%s" % time.strftime("%Y%m%d_%H%M%S")
    shutil.copy2(DB, bak)
    print("\n备份:", bak)

    n = 0
    for sid, zh, old, new, kind in plan:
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

    # 重建 genus_members：按学名首词找属
    print()
    print("=== 重建 genus_members ===")
    conn.execute("DELETE FROM genus_members")
    cnt = 0
    unlinked = 0
    for r in conn.execute(
            "SELECT id,name_latin,genus_id FROM taxa WHERE rank='species'"
    ).fetchall():
        lat = (r["name_latin"] or "").strip()
        gid = None
        if lat and " " in lat:
            gid = genus_by_latin.get(lat.split()[0])
        if gid is None:
            keep = conn.execute("SELECT 1 FROM taxa WHERE id=? AND rank='genus'",
                                 (r["genus_id"],)).fetchone()
            if keep:
                gid = r["genus_id"]
        if gid is None:
            unlinked += 1
            continue
        conn.execute("INSERT OR IGNORE INTO genus_members(genus_id,species_id) VALUES(?,?)",
                     (gid, r["id"]))
        conn.execute("UPDATE taxa SET genus_id=? WHERE id=?", (gid, r["id"]))
        cnt += 1
    conn.commit()
    print("成员关系: %d，未归属: %d" % (cnt, unlinked))

    # 清理空壳属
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
