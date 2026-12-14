# -*- coding: utf-8 -*-
"""
消除 OCR 在属名/种加词之间插入的空格
=================================================
背景
----
属名从 "Parate" 扩展成 "Paratepa" 后，种学名 "Parate noderasinensis"
里的空格还留在老位置，首词对不上属名。

规则
----
对每个种：
  - 取"去空格连写名"和所属属的拉丁名
  - 若连写名以属名开头（不区分大小写）-> 写回 "属名 + ' ' + 剩余种加词"
  - 若连写名不以属名开头，但去掉空格后能匹配上别的已知属名 -> 换属
  - 否则不动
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
        gl_joined = gl.replace(" ", "").lower()
        if jl.startswith(gl_joined) and len(joined) > len(gl_joined):
            new = "%s %s" % (gl, joined[len(gl_joined):])
            plan.append((r["id"], r["name_zh"], lat, new, gl))
            continue
        # 属名对不上，看看连写名是不是另一个已知属开头
        alt = None
        for cand in genus_by_latin:
            cl = cand.lower()
            if cl and jl.startswith(cl) and len(jl) > len(cl):
                if alt is None or len(cl) > len(alt.lower()):
                    alt = cand
        if alt:
            plan.append((r["id"], r["name_zh"], lat,
                         "%s %s" % (alt, joined[len(alt):]), alt))

    print("=== 需修 ===")
    print("%d 条" % len(plan))
    for p in plan:
        print("   #%-5s %-18s %-32r -> %-34r (属 %s)" % p)

    if not args.apply:
        conn.close()
        return 0

    bak = DB + ".bak_spacelatin_%s" % time.strftime("%Y%m%d_%H%M%S")
    shutil.copy2(DB, bak)
    print("\n备份:", bak)

    n = 0
    n_re = 0
    for sid, zh, old, new, gname in plan:
        other = conn.execute(
            "SELECT id FROM taxa WHERE rank='species' AND name_latin=? AND id<>?",
            (new, sid)).fetchone()
        if other:
            print("   跳过 #%s（%s 已被占用）" % (sid, new))
            continue
        conn.execute("UPDATE taxa SET name_latin=? WHERE id=?", (new, sid))
        # 属名变了的话，迁移属归属
        gid = genus_by_latin.get(gname)
        if gid:
            conn.execute("DELETE FROM genus_members WHERE species_id=? AND genus_id<>?",
                         (sid, gid))
            conn.execute("INSERT OR IGNORE INTO genus_members(genus_id,species_id) VALUES(?,?)",
                         (gid, sid))
            conn.execute("UPDATE taxa SET genus_id=? WHERE id=?", (gid, sid))
            n_re += 1
        n += 1
    conn.commit()
    print("已修: %d，其中换属: %d" % (n, n_re))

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
