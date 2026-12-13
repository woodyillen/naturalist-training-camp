# -*- coding: utf-8 -*-
"""
学名规范度审计（最终版）
=================================================
只报真正有问题���，不刷屏：

A. 种学名与所属属不一致（首词对不上）
B. 种学名里含多词（OCR 拆词导致 "Parate noderasinensis"）
C. 属名是截断前缀（"Peri" / "Acanth" / "Prot" 这类）
D. 属拉丁名与库内其它属重复
"""
import re
import sqlite3
import os
import sys
from collections import defaultdict

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "db", "naturalist.db")


def main():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row

    print("=" * 60)
    print("A. 种学名首词与所属属不一致")
    rows = conn.execute(
        """SELECT t.id,t.name_zh,t.name_latin,g.id gid,g.name_latin gl
           FROM taxa t JOIN taxa g ON g.id=t.genus_id
           WHERE t.rank='species' AND t.name_latin IS NOT NULL
             AND INSTR(t.name_latin,' ')>0""").fetchall()
    bad = []
    for r in rows:
        first = r["name_latin"].split()[0]
        if first.lower() != (r["gl"] or "").lower():
            bad.append(r)
    print("   %d 条" % len(bad))
    for r in bad:
        print("      #%-5s %-16s %-34r 属=%s" %
              (r["id"], r["name_zh"], r["name_latin"], r["gl"]))

    print()
    print("=" * 60)
    print("B. 种学名含多词（OCR 在属名/种加词间插了空格）")
    multi = []
    for r in rows:
        parts = r["name_latin"].split()
        # 属名 + 种加词 = 2 词才是标准；3 词以上说明有空格错位
        if len(parts) > 2:
            multi.append(r)
        elif len(parts) == 2:
            # 属名和所属属一致，但种加词里可能还有空格
            joined = r["name_latin"].replace(" ", "")
            gl = (r["gl"] or "").replace(" ", "")
            if gl and joined.lower().startswith(gl.lower()):
                epi = joined[len(gl):]
                if not epi.isalpha() or not epi.islower():
                    multi.append(r)
    print("   %d 条" % len(multi))
    for r in multi[:40]:
        print("      #%-5s %-16s %-36r 属=%s" %
              (r["id"], r["name_zh"], r["name_latin"], r["gl"]))

    print()
    print("=" * 60)
    print("C. 疑似截断的属名（<=5 字母，且其下种的学名首词也是该截断串）")
    rows = conn.execute(
        """SELECT g.id,g.name_zh,g.name_latin,COUNT(*) n,
                  GROUP_CONCAT(t.name_latin) slats
           FROM genus_members gm JOIN taxa g ON g.id=gm.genus_id
           JOIN taxa t ON t.id=gm.species_id
           WHERE t.rank='species' GROUP BY gm.genus_id"""
    ).fetchall()
    trunc = []
    for r in rows:
        gl = (r["name_latin"] or "").strip()
        if not gl or len(gl.replace(" ", "")) > 5:
            continue
        # 该属下的种，其学名首词应等于属名（说明没拆错）
        ok = True
        for s in (r["slats"] or "").split(","):
            s = s.strip()
            if not s:
                continue
            first = s.split()[0]
            if first.lower() != gl.lower():
                ok = False
                break
        if ok:
            trunc.append(r)
    print("   %d 条" % len(trunc))
    for r in trunc:
        print("      #%-5s %-16s %-14s n=%d | %s" %
              (r["id"], r["name_zh"], r["name_latin"], r["n"], r["slats"]))

    print()
    print("=" * 60)
    print("D. 同名不同 id 的属（按拉丁名）")
    dups = conn.execute(
        """SELECT name_latin, COUNT(*) c FROM taxa WHERE rank='genus'
           AND name_latin IS NOT NULL GROUP BY name_latin HAVING c>1""").fetchall()
    print("   %d 条" % len(dups))
    for d in dups:
        print("      %s x%d" % (d["name_latin"], d["c"]))

    conn.close()


if __name__ == "__main__":
    main()
