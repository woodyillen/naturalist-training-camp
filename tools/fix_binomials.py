"""
博物学家 · 学名规范化修复
=========================
修复库里"OCR 把双名法连写成一体"的种名。

现象：
    name_latin = "Acanthaspiscincticrus"   实际是 "Acanthaspis cinctricrus"
    name_latin = "Acronictahercules"        实际是 "Acronicta hercules"

这类条目无法与其他书正确对齐，必须拆开。

做法：
  1. 从目录/属名词表拿权威属名
  2. 对每个连写名，尝试用"属名 + 前缀匹配 + 种加词形态校验"切分
  3. 切不开的标记出来，留给人工复核

用法:
    python tools/fix_binomials.py --report     # 只看报告
    python tools/fix_binomials.py --apply      # 执行修复
"""
import os
import re
import sys
import json
import sqlite3
import argparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8")

import split_latin as SL
import ingest_engine as IE

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "db", "naturalist.db")


def load_known_genera(conn):
    """从库里已知的属名 + 目录骨架里收集权威属名词表。"""
    genera = set()
    for r in conn.execute(
            "SELECT name_latin FROM taxa WHERE rank='genus' AND name_latin IS NOT NULL"):
        g = (r["name_latin"] or "").strip()
        if re.match(r"^[A-Z][a-z]{2,19}$", g):
            genera.add(g)

    sk = os.path.join(ROOT, "db", "taxonomy_skeleton.json")
    if os.path.exists(sk):
        try:
            data = json.load(open(sk, "r", encoding="utf-8"))
            for g in data.get("genera", []):
                if re.match(r"^[A-Z][a-z]{2,19}$", g):
                    genera.add(g)
        except (OSError, ValueError):
            pass
    return genera


def build_prefix_index(conn):
    """用库里所有学名建前缀索引，供切分连写名使用。"""
    strings = []
    for r in conn.execute(
            "SELECT name_latin FROM taxa WHERE name_latin IS NOT NULL"):
        s = (r["name_latin"] or "").strip()
        if s:
            strings.append(s)
    return SL.build_prefix_index(strings, min_count=2)


def split_one(name, known_genera, prefix_index):
    """
    尝试把连写名切成 "属名 种加词"。

    返回切分后的字符串；切不开则返回原名。
    """
    s = (name or "").strip()
    if not s or " " in s:
        return s

    # 1) 权威属名词表直接前缀匹配（最可靠）
    for g in sorted(known_genera, key=len, reverse=True):
        if s.lower().startswith(g.lower()) and len(s) > len(g):
            rest = s[len(g):]
            if rest and rest[0].islower() and SL.looks_like_epithet(rest):
                return "%s %s" % (g, rest)

    # 2) 前缀频次索引 + 形态校验
    try:
        g, e = SL.split_binomial(s, prefix_index, genus_hint=None)
        if g and e and g[0].isupper() and SL.looks_like_epithet(e):
            return "%s %s" % (g, e)
    except Exception:
        pass

    # 3) 形态精修
    try:
        g, e = SL.refine_with_morphology(s, "")
        if g and e:
            return "%s %s" % (g, e)
    except Exception:
        pass

    return s


def main():
    ap = argparse.ArgumentParser(description="修复连写双名法")
    ap.add_argument("--apply", action="store_true", help="写回数据库")
    ap.add_argument("--report", action="store_true", help="只看报告")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    known = load_known_genera(conn)
    prefix_index = build_prefix_index(conn)
    print("权威属名 %d 个，前缀索引 %d 条" % (len(known), len(prefix_index)))

    # 找出所有种级且学名没有空格的条目
    rows = conn.execute("""SELECT id, name_zh, name_latin FROM taxa
                            WHERE rank='species' AND name_latin IS NOT NULL
                              AND name_latin <> '' AND name_latin NOT LIKE '% %'
                            ORDER BY id""").fetchall()
    if args.limit:
        rows = rows[:args.limit]

    # 阶元词过滤：目/科/亚目/总科等不是种，不能当双名法处理
    RANK_WORDS = ("目", "科", "亚目", "总科", "亚科", "族", "亚族",
                  "部", "亚部", "纲", "亚纲")
    rows = [r for r in rows
            if not any(w in (r["name_zh"] or "") for w in RANK_WORDS)]

    print("待检查的连写种名：%d 条" % len(rows))

    fixed = []
    unresolved = []
    for r in rows:
        old = r["name_latin"]
        new = split_one(old, known, prefix_index)
        if new != old and " " in new:
            fixed.append((r["id"], r["name_zh"], old, new))
        else:
            unresolved.append((r["id"], r["name_zh"], old))

    print()
    print("=== 可自动切分 %d 条 ===" % len(fixed))
    for tid, zh, old, new in fixed[:25]:
        print("  %-6s %-14s %-28s -> %s" % (tid, zh or "-", old, new))
    if len(fixed) > 25:
        print("  ... 其余 %d 条" % (len(fixed) - 25))

    print()
    print("=== 无法切分 %d 条（需人工） ===" % len(unresolved))
    for tid, zh, old in unresolved[:15]:
        print("  %-6s %-14s %s" % (tid, zh or "-", old))
    if len(unresolved) > 15:
        print("  ... 其余 %d 条" % (len(unresolved) - 15))

    if args.apply and fixed:
        for tid, zh, old, new in fixed:
            try:
                conn.execute("UPDATE taxa SET name_latin=?, updated_at=datetime('now') "
                             "WHERE id=?", (new, tid))
                conn.execute(
                    """INSERT OR IGNORE INTO latin_aliases (taxon_id, alias, raw_form, source)
                       VALUES (?,?,?,'fix')""",
                    (tid, IE.normalize_latin(old), old))
                # 同步身份键
                conn.execute(
                    """INSERT INTO species_keys (key, taxon_id, kind, hits)
                       VALUES (?,?,'species',1)
                       ON CONFLICT(key) DO UPDATE SET
                           hits=hits+1, updated_at=datetime('now')""",
                    ("L:" + IE.normalize_latin(new), tid))
            except sqlite3.Error as e:
                print("  更新失败 %s: %s" % (tid, e))
        conn.commit()
        print()
        print("已写回 %d 条" % len(fixed))

    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
