# -*- coding: utf-8 -*-
"""
按 GBIF 校正后的属名重写种学名
=================================================
背景
----
GBIF 校正把 857 个属的拉丁名改成了权威写法（如 Parate -> Paratepa、
Coccinella -> Coccinula），但种学名里的属名还是旧的，且大量种学名被
OCR 在属名和种加词之间插了空格：

    #24  Parate noderasinensis   属=Paratepa
    #707 Alphito phagusbifasciatus 属=Alphitophagus
    #701 Gonocephalumreticulatum  属=Gonoclostera

处理
----
1. 去掉 OCR 插入的空格：把 "Parate noderasinensis" -> "Paratenoderasinensis"
   再按 GBIF 的属名切分出属名和种加词
2. 若切出的属名与所属属一致 -> 写回规范双名法
3. 若所属属的拉丁名是该种名的前缀 -> 直接补空格
4. 切不出合法属名 -> 记入待人工核对清单，不瞎改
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


def load_genus_vocab():
    """权威属名词表。优先用 work/genus_vocab.txt，没有就从库里收集。"""
    p = os.path.join(ROOT, "work", "genus_vocab.txt")
    vocab = set()
    if os.path.exists(p):
        with open(p, "r", encoding="utf-8") as f:
            for line in f:
                w = line.strip()
                if w:
                    vocab.add(w)
    return vocab


def split_binomial(joined, vocab):
    """把 'Paratenoderasinensis' 切成 ('Parate', 'noderasinensis')。

    策略：在所有可能的切点里，找切出来的属名在词表里（或长度合理），
    且种加词是纯小写字母的那一个。
    """
    if not joined:
        return None
    # 已有空格
    parts = joined.split()
    if len(parts) >= 2:
        return parts[0], " ".join(parts[1:])
    s = joined
    cands = []
    for i in range(3, len(s) - 2):
        g, e = s[:i], s[i:]
        if not e.isalpha() or not e.islower():
            continue
        if g in vocab:
            cands.append((g, e))
    if cands:
        # 属名越长越可信
        return max(cands, key=lambda x: len(x[0]))
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    vocab = load_genus_vocab()
    print("权威属名词表: %d 词" % len(vocab))

    rows = conn.execute(
        """SELECT t.id, t.name_zh, t.name_latin, t.genus_id, g.name_latin gl
           FROM taxa t JOIN taxa g ON g.id = t.genus_id
           WHERE t.rank='species'"""
    ).fetchall()

    fixed = []
    unresolved = []
    for r in rows:
        lat = (r["name_latin"] or "").strip()
        gl = (r["gl"] or "").strip()
        if not lat or not gl:
            continue
        first = lat.split()[0] if lat.split() else ""
        if first.lower() == gl.lower() and re.match(r"^[A-Z][a-z]+\s+[a-z][a-z-]+$", lat):
            continue  # 已经规范

        # 去掉所有空格，得到连写名
        joined = lat.replace(" ", "")
        sp = split_binomial(joined, vocab)
        if sp:
            g, e = sp
        else:
            g, e = None, None

        # 情况 1：切出的属名正好是所属属
        if g and g.lower() == gl.lower():
            new = "%s %s" % (gl, e)
        # 情况 2：所属属名是连写名的前缀
        elif gl.lower() and joined.lower().startswith(gl.lower()):
            new = "%s %s" % (gl, joined[len(gl):])
        # 情况 3：切出的属名与所属属不同 -> 不动，记入待核对
        elif g:
            unresolved.append((r["id"], r["name_zh"], lat, gl, g))
            continue
        else:
            unresolved.append((r["id"], r["name_zh"], lat, gl, None))
            continue

        if new != lat:
            fixed.append((r["id"], r["name_zh"], lat, new))

    print()
    print("可自动修复: %d" % len(fixed))
    for f in fixed[:50]:
        print("   #%-5s %-14s %-32r -> %r" % f)
    print()
    print("待人工核对: %d" % len(unresolved))
    for u in unresolved[:50]:
        print("   #%-5s %-14s %-32r 属=%-16s 切出=%s" % u)

    if not args.apply:
        print("\n(--report 模式，加 --apply 写库)")
        conn.close()
        return 0

    bak = DB + ".bak_binomial_%s" % time.strftime("%Y%m%d_%H%M%S")
    shutil.copy2(DB, bak)
    print("\n备份:", bak)
    for sid, zh, old, new in fixed:
        conn.execute("UPDATE taxa SET name_latin=? WHERE id=?", (new, sid))
    conn.commit()
    print("已更新 %d 条种学名" % len(fixed))

    # 写待核对清单
    if unresolved:
        p = os.path.join(ROOT, "work", "unresolved_binomials.txt")
        with open(p, "w", encoding="utf-8") as f:
            for u in unresolved:
                f.write("#%s\t%s\t%s\t属=%s\t切出=%s\n" % u)
        print("待核对清单:", p)

    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
