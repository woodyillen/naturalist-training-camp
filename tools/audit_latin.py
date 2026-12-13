# -*- coding: utf-8 -*-
"""
拉丁名质量审计
=================================================
检查并修复：
1. 拉丁名里混入的空格（OCR 把单词拆开，如 "Hemip tera" / "Chryso phagus"）
2. 种学名的属名前缀与所属属不一致
3. 种学名不是规范的 "属 种加词" 形式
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

# 拉丁学名里不合法出现空格的组合（全部小写单词且不是规范双名法）
GENUS_STOP = None


def is_proper_binomial(s):
    """合法的双名法：Genus species（两个词，首词大写）。"""
    t = (s or "").strip()
    return bool(re.match(r"^[A-Z][a-z]+\s+[a-z][a-z-]+$", t))


def has_bad_space(s):
    """拉丁名里出现空格，但又不是规范双名法 -> OCR 拆词。"""
    t = (s or "").strip()
    if " " not in t:
        return False
    return not is_proper_binomial(t)


def audit(conn):
    print("=== 拉丁名审计 ===")
    print()
    print("[A] 拉丁名含异常空格（OCR 拆词）")
    bad = conn.execute(
        """SELECT id, rank, name_zh, name_latin FROM taxa
           WHERE name_latin IS NOT NULL AND TRIM(name_latin) <> ''"""
    ).fetchall()
    bad = [r for r in bad if has_bad_space(r["name_latin"])]
    print("    %d 条" % len(bad))
    for r in bad:
        print("      #%-5s %-8s %-16s %r" %
              (r["id"], r["rank"], r["name_zh"], r["name_latin"]))

    print()
    print("[B] 种学名首词与所属属不一致")
    mism = []
    for r in conn.execute(
        """SELECT t.id, t.name_zh, t.name_latin, t.genus_id, g.name_latin gl
           FROM taxa t JOIN taxa g ON g.id = t.genus_id
           WHERE t.rank='species' AND t.name_latin IS NOT NULL"""
    ):
        lat = (r["name_latin"] or "").strip()
        gl = (r["gl"] or "").strip()
        if not lat or not gl:
            continue
        first = lat.split()[0]
        if first.lower() != gl.lower():
            mism.append((r["id"], r["name_zh"], lat, gl))
    print("    %d 条" % len(mism))
    for m in mism[:40]:
        print("      #%-5s %-14s %-30s 属=%s" % m)

    print()
    print("[C] 种学名不是规范双名法")
    weird = conn.execute(
        """SELECT id, name_zh, name_latin FROM taxa
           WHERE rank='species' AND name_latin IS NOT NULL
             AND TRIM(name_latin) <> ''"""
    ).fetchall()
    weird = [r for r in weird if not is_proper_binomial(r["name_latin"])]
    print("    %d 条" % len(weird))
    for r in weird[:40]:
        print("      #%-5s %-14s %r" % (r["id"], r["name_zh"], r["name_latin"]))

    return bad, mism, weird


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    audit(conn)
    conn.close()


if __name__ == "__main__":
    sys.exit(main())
