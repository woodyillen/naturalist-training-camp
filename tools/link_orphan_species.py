# -*- coding: utf-8 -*-
"""
给没有归属的种建立属条目
=================================================
背景
----
GBIF 反查后，952 个种有了权威属，剩下 135 个没有归属，
分两类：
  A. 学名形如 "Parate noderasinensis" —— OCR 在属名和种加词间插了空格，
     属名就是 Parate，只是拼写可能少字母（GBIF 里没有这个拼法）
  B. 学名形如 "Contarinia sp" / "Mantispa sp" —— 只有属名，没有种加词，
     无法精确匹配，但属名本身是确定的

处理
----
A 类：用"去掉空格 + 从库内已有属名里找最长前缀"来切分，
     切出的属名若库里有就挂上去，没有就新建属条目
B 类：直接把学名首词当作属名，挂上去或新建属
另：把明显不是物种的条目（"学名索引"、"主要参考文献"、"Contributions to"）
    从物种表里剔除，移到 notes 或直接删除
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

# 明显不是物种的条目（书里的杂项标题）
NOT_SPECIES = {
    "学名索引", "主要参考文献", "参考文献", "索引", "目录", "前言", "附录",
}


def flat(s):
    return re.sub(r"[^A-Za-z]", "", s or "")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row

    # 1) 剔除非物种条目
    print("=== 1. 剔除非物种条目 ===")
    junk = conn.execute(
        "SELECT id,name_zh,name_latin FROM taxa WHERE rank='species' AND name_zh IN (%s)"
        % ",".join("?" * len(NOT_SPECIES)), list(NOT_SPECIES)).fetchall()
    for r in junk:
        print("    #%s %r (%r)" % (r["id"], r["name_zh"], r["name_latin"]))

    # 2) 库内现有属名（做前缀匹配用）
    genera = {}
    for r in conn.execute("SELECT id,name_latin FROM taxa WHERE rank='genus'"):
        if r["name_latin"]:
            genera.setdefault(r["name_latin"].lower(), r["id"])
    # 也接受首词形式（属名可能有空格）
    genus_by_first = {}
    for r in conn.execute("SELECT id,name_latin FROM taxa WHERE rank='genus'"):
        nl = (r["name_latin"] or "").strip()
        if nl:
            genus_by_first.setdefault(nl.split()[0].lower(), r["id"])

    orphans = conn.execute(
        """SELECT t.id,t.name_zh,t.name_latin FROM taxa t
           WHERE t.rank='species'
             AND NOT EXISTS(SELECT 1 FROM genus_members gm WHERE gm.species_id=t.id)
             AND t.name_zh NOT IN (%s)""" % ",".join("?" * len(NOT_SPECIES)),
        list(NOT_SPECIES)).fetchall()
    print()
    print("=== 2. 无归属的种: %d ===" % len(orphans))

    plan = []
    for r in orphans:
        lat = (r["name_latin"] or "").strip()
        joined = flat(lat)
        if not joined:
            continue
        # 先试：原样首词
        first = lat.split()[0] if lat.split() else ""
        gid = genus_by_first.get(first.lower()) or genera.get(first.lower())
        if gid:
            plan.append((r["id"], r["name_zh"], lat, gid, first, "existing"))
            continue
        # 再试：最长前缀匹配库内属名
        best = None
        for gl in genera:
            if gl and joined.lower().startswith(gl):
                if best is None or len(gl) > len(best):
                    best = gl
        if best:
            plan.append((r["id"], r["name_zh"], lat, genera[best], best, "prefix"))
            continue
        # 都没有 -> 用首词新建属
        if first:
            plan.append((r["id"], r["name_zh"], lat, None, first, "new"))

    by_reason = defaultdict(int)
    for p in plan:
        by_reason[p[5]] += 1
    print("   ", dict(by_reason))

    if not args.apply:
        for p in plan:
            print("   #%-5s %-14s %-34r -> %s (%s)" %
                  (p[0], p[1], p[2], p[4], p[5]))
        conn.close()
        return 0

    # 3) 剔除非物种条目（先做，避免污染）
    for r in junk:
        conn.execute("DELETE FROM genus_members WHERE species_id=?", (r["id"],))
        conn.execute("DELETE FROM taxa WHERE id=?", (r["id"],))
    conn.commit()
    print("已删除非物种条目: %d" % len(junk))

    # 4) 建属 / 挂属
    n_link = 0
    n_new = 0
    for sid, zh, lat, gid, gname, reason in plan:
        if gid is None:
            # 属名可能已存在（同名不同 id），先查一次
            exist = conn.execute(
                "SELECT id FROM taxa WHERE rank='genus' AND name_latin=?",
                (gname,)).fetchone()
            if exist:
                gid = exist["id"]
            else:
                cur = conn.execute(
                    "INSERT INTO taxa(rank,name_zh,name_latin,rank_level,notes,created_at,updated_at)"
                    " VALUES('genus',?,?,?,?,?,?)",
                    (gname + "属", gname, 4, "由种学名反推的属条目", NOW, NOW))
                gid = cur.lastrowid
                n_new += 1
        conn.execute(
            "INSERT OR IGNORE INTO genus_members(genus_id,species_id) VALUES(?,?)",
            (gid, sid))
        conn.execute("UPDATE taxa SET genus_id=? WHERE id=?", (gid, sid))
        n_link += 1
    conn.commit()
    print("挂接属: %d，新建属: %d" % (n_link, n_new))

    # 5) 清理无成员属
    orphan_g = conn.execute(
        """SELECT t.id FROM taxa t WHERE t.rank='genus'
           AND NOT EXISTS(SELECT 1 FROM genus_members gm WHERE gm.genus_id=t.id)
           AND NOT EXISTS(SELECT 1 FROM taxa s WHERE s.genus_id=t.id)""").fetchall()
    for o in orphan_g:
        conn.execute("DELETE FROM taxa WHERE id=?", (o["id"],))
    conn.commit()
    print("清理空壳属: %d" % len(orphan_g))

    # 6) 校验
    print()
    print("=== 校验 ===")
    checks = [
        ("无归属的种",
         """SELECT COUNT(*) FROM taxa t WHERE t.rank='species'
            AND NOT EXISTS(SELECT 1 FROM genus_members gm WHERE gm.species_id=t.id)"""),
        ("genus_members 指向缺失 taxa",
         """SELECT COUNT(*) FROM genus_members gm LEFT JOIN taxa g ON g.id=gm.genus_id
            WHERE g.id IS NULL"""),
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
    ]
    ok = True
    for label, sql in checks:
        cnt = conn.execute(sql).fetchone()[0]
        if cnt:
            ok = False
        print("  %s%-28s %d" % ("OK " if cnt == 0 else "!! ", label, cnt))
    for r in conn.execute("SELECT rank,COUNT(*) n FROM taxa GROUP BY rank ORDER BY n DESC"):
        print("    %-10s %d" % (r["rank"], r["n"]))
    conn.close()
    print()
    print("=== 完成 ===" if ok else "=== 完成（仍有残留）===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
