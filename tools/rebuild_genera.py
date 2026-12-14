# -*- coding: utf-8 -*-
"""
按种学名重建属名（权威版）
=================================================
背景
----
GBIF 校正用 suggest 前缀匹配扩展被 OCR 截断的属名，但方向反了：
当一个"属"其实是照着它下面某个种的名字造出来的
（如属 Coccinula 来自种 Coccinella septempunctata），
前缀匹配会把属名改成另一个真实存在的属，把种挂到错误的属下。

处理
----
1. 从每个种的学名里切出"属名 + 种加词"（用全库属名词表 + 常见拼写）
2. 同一个属下的种，如果切出的属名一致 -> 用它作为权威属名
3. 该属名与现有属名不同 -> 改属名，并把该种迁到/并入对应的属条目
4. 迁入后若两个属合并 -> 记 merge_log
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


def load_vocab():
    p = os.path.join(ROOT, "work", "genus_vocab.txt")
    v = set()
    if os.path.exists(p):
        with open(p, "r", encoding="utf-8") as f:
            for line in f:
                w = line.strip()
                if w:
                    v.add(w)
    return v


def split_bino(lat, vocab):
    """'Paratenoderasinensis' -> ('Parate','noderasinensis')"""
    if not lat:
        return None
    parts = lat.split()
    if len(parts) >= 2 and re.match(r"^[A-Z][a-z]+$", parts[0]):
        return parts[0], parts[1]
    s = lat.replace(" ", "")
    if not s:
        return None
    cands = []
    for i in range(3, len(s) - 2):
        g, e = s[:i], s[i:]
        if not e.isalpha() or not e.islower():
            continue
        if g in vocab:
            cands.append((g, e))
    if cands:
        return max(cands, key=lambda x: len(x[0]))
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    vocab = load_vocab()

    # 库里现有的属拉丁名，加入词表
    existing = {r["name_latin"] for r in conn.execute(
        "SELECT name_latin FROM taxa WHERE rank='genus' AND name_latin IS NOT NULL")}
    vocab |= existing
    print("属名词表: %d" % len(vocab))

    # 属 -> 其物种
    gen_species = defaultdict(list)
    for r in conn.execute(
        """SELECT gm.genus_id, t.id sid, t.name_zh, t.name_latin
           FROM genus_members gm JOIN taxa t ON t.id = gm.species_id
           WHERE t.rank='species'"""
    ):
        gen_species[r["genus_id"]].append(r)

    # 逐属：用种学名里的属名投票
    genus_rename = {}     # genus_id -> 新属名
    genus_of_species = {} # species_id -> 切出的属名
    for gid, mem in gen_species.items():
        votes = defaultdict(list)
        for m in mem:
            sp = split_bino(m["name_latin"], vocab)
            if sp:
                g, e = sp
                votes[g].append((m["sid"], e))
                genus_of_species[m["sid"]] = g
        if not votes:
            continue
        # 票数最多，其次属名字典序
        best = sorted(votes.items(), key=lambda kv: (-len(kv[1]), kv[0]))[0][0]
        cur = conn.execute("SELECT name_latin FROM taxa WHERE id=?", (gid,)).fetchone()[0]
        if cur != best:
            genus_rename[gid] = best

    print("需改属名的属: %d" % len(genus_rename))

    # 统计每个新属名会从哪里来
    target = defaultdict(list)
    for gid, new in genus_rename.items():
        target[new].append(gid)

    # 预先构建新属 -> 目标属 id 的映射
    genus_by_latin = {}
    for r in conn.execute("SELECT id,name_latin FROM taxa WHERE rank='genus'"):
        if r["name_latin"]:
            genus_by_latin.setdefault(r["name_latin"], r["id"])

    plan = []
    for gid, new in sorted(genus_rename.items()):
        if new in genus_by_latin:
            plan.append((gid, genus_by_latin[new], new, "merge"))
        else:
            plan.append((gid, gid, new, "rename"))
    print("  其中并入已有属: %d，直接改名: %d" %
          (sum(1 for p in plan if p[3] == "merge"),
           sum(1 for p in plan if p[3] == "rename")))

    if not args.apply:
        print()
        for gid, tgt, new, kind in plan[:60]:
            cur = conn.execute("SELECT name_zh,name_latin FROM taxa WHERE id=?",
                               (gid,)).fetchone()
            n = len(gen_species.get(gid, []))
            print("  #%-5s %-16s %-18s -> %-18s (%s, %d 种)" %
                  (gid, cur["name_zh"], cur["name_latin"], new, kind, n))
        print("\n(--report 模式，加 --apply 写库)")
        conn.close()
        return 0

    bak = DB + ".bak_genusrebuild_%s" % time.strftime("%Y%m%d_%H%M%S")
    shutil.copy2(DB, bak)
    print("\n备份:", bak)

    n_rename = n_merge = 0
    for gid, tgt, new, kind in plan:
        if kind == "merge":
            # 把 gid 的成员搬到 tgt
            conn.execute("UPDATE genus_members SET genus_id=? WHERE genus_id=?",
                         (tgt, gid))
            conn.execute("UPDATE taxa SET genus_id=? WHERE genus_id=?", (tgt, gid))
            conn.execute("""INSERT INTO merge_log(target_taxon_id,incoming,incoming_key,
                             match_type,score,action,detail,created_at)
                             VALUES(?,?,?,?,?,?,?,?)""",
                         (tgt, "taxon:%s" % gid, str(gid), "manual", 1.0,
                          "genus_merge", "按种学名重建属：%s -> %s" %
                          (gid, new), NOW))
            conn.execute("DELETE FROM taxa WHERE id=?", (gid,))
            n_merge += 1
        else:
            conn.execute("UPDATE taxa SET name_latin=? WHERE id=?", (new, gid))
            n_rename += 1
    conn.commit()
    print("改名属 %d，并入属 %d" % (n_rename, n_merge))

    # 清掉合并后残留的重复属
    dup = conn.execute("""SELECT name_latin, COUNT(*) c FROM taxa
                          WHERE rank='genus' AND name_latin IS NOT NULL
                          GROUP BY name_latin HAVING c>1""").fetchall()
    for d in dup:
        ids = [r["id"] for r in conn.execute(
            "SELECT id FROM taxa WHERE rank='genus' AND name_latin=?", (d["name_latin"],))]
        keep = ids[0]
        for o in ids[1:]:
            conn.execute("UPDATE genus_members SET genus_id=? WHERE genus_id=?", (keep, o))
            conn.execute("UPDATE taxa SET genus_id=? WHERE genus_id=?", (keep, o))
            conn.execute("""INSERT INTO merge_log(target_taxon_id,incoming,incoming_key,
                             match_type,score,action,detail,created_at)
                             VALUES(?,?,?,?,?,?,?,?)""",
                         (keep, "taxon:%s" % o, str(o), "manual", 1.0,
                          "genus_merge", "重建后重名属", NOW))
            conn.execute("DELETE FROM taxa WHERE id=?", (o,))
    conn.commit()

    # 校验
    print()
    print("=== 校验 ===")
    checks = [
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
        ("种学名属名与所属属不符",
         """SELECT COUNT(*) FROM taxa t JOIN taxa g ON g.id=t.genus_id
            WHERE t.rank='species' AND t.name_latin IS NOT NULL
              AND LOWER(SUBSTR(t.name_latin,1,INSTR(t.name_latin,' ')-1))
                  <> LOWER(g.name_latin)"""),
    ]
    ok = True
    for label, sql in checks:
        n = conn.execute(sql).fetchone()[0]
        if n:
            ok = False
        print("  %s%-28s %d" % ("OK " if n == 0 else "!! ", label, n))
    for r in conn.execute("SELECT rank,COUNT(*) n FROM taxa GROUP BY rank ORDER BY n DESC"):
        print("    %-10s %d" % (r["rank"], r["n"]))
    conn.close()
    print()
    print("=== 完成 ===" if ok else "=== 完成（仍有残留）===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
