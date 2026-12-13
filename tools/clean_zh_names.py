"""
博物学家 · 中文名清洗
=====================
清理被 OCR 注释文字污染的中文名，并修复剩余的连写学名。

污染形态
--------
图鉴正文里常有编者按，如"注国内曾用名"、"注过去用名"，
OCR 把注释和紧跟其后的中文名连成了一串：

    name_zh = "注国内曾用名"  +  "丽象蜡蝉"   -> "注国内曾用名丽象蜡蝉"
    name_zh = "注丽象蜡蝉"                      (注释只剩一个字)

判定"注释段"的特征：
  - 以 "注" 开头
  - 含注释性词：注 / 过去 / 以前 / 有时 / 国内 / 文献 / 名叫 / 又名 / 亦名
  - 注释段常含"用名""学名""称""为"等

做法
----
  1. 用"学名反查中文名"：库里若已有该学名的规范中文名，直接采用
  2. 否则用规则剥离注释前缀（找出注释结束的位置）
  3. 剥离后仍不合理（超长/含标点）的，标为待人工复核

用法：
    python tools/clean_zh_names.py --report
    python tools/clean_zh_names.py --apply
"""
import os
import sys
import re
import sqlite3
import argparse
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8")

import ingest_engine as IE

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "db", "naturalist.db")

# 注释性词汇
NOTE_WORDS = ["注", "过去", "以前", "有时", "国内", "文献", "名叫", "又名",
              "亦名", "曾", "已", "现", "用名", "用学名", "俗称", "本书",
              "作者", "认为", "接近", "或为", "即", "也用", "亦"]

# 真实中文名里不该出现的字符
BAD_CHARS = set("（）()《》〈〉「」『』·。，、；：？！,.;:?!")

# 常见属->中文 映射（用于反推属的中文名）
GENUS_ZH_HINT = {
    "Orthopelma": "直柄螳",
}


def is_polluted(zh):
    """中文名是否被注释污染。"""
    if not zh:
        return False
    if zh.startswith("注"):
        return True
    return any(w in zh for w in ("过去用", "以前用", "国内用", "文献用",
                                 "又名", "亦名", "俗名"))


def strip_note(zh):
    """
    剥离注释前缀，返回 (清洗后的中文名, 是否成功)。

    思路：注释段以"注"或注释性词开头，
    真实名通常在 3-8 字之间且不含注释词。
    """
    if not zh:
        return "", False
    s = zh.strip()

    # 1) 以"注"开头：找注释段的结束位置
    if s.startswith("注"):
        # 从后往前找 3-6 字的一段不含注释词且不含坏字符
        for cut in range(1, max(2, len(s) - 2)):
            tail = s[cut:]
            if 2 <= len(tail) <= 8:
                if not any(w in tail for w in NOTE_WORDS) and \
                   not (set(tail) & BAD_CHARS):
                    return tail, True
        # 找不到合适的尾巴 -> 整段都是注释
        return "", False

    # 2) 含注释词但不以"注"开头：找注释词之后的部分
    for w in NOTE_WORDS:
        idx = s.find(w)
        if idx > 0:
            tail = s[idx + len(w):]
            if 2 <= len(tail) <= 8 and not (set(tail) & BAD_CHARS):
                return tail, True
    return s, False


def main():
    ap = argparse.ArgumentParser(description="清洗中文名")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--report", action="store_true")
    args = ap.parse_args()

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row

    # 学名 -> 已有中文名（用于反查）
    by_latin = defaultdict(list)
    for r in conn.execute("SELECT id,name_zh,name_latin,rank FROM taxa "
                           "WHERE name_latin IS NOT NULL AND name_latin<>''"):
        by_latin[IE.normalize_latin(r["name_latin"])].append(r)

    # 干净的中文名集合（用于判断反查结果是否可靠）
    clean_zh = set()
    for r in conn.execute("SELECT name_zh FROM taxa WHERE name_zh IS NOT NULL"):
        z = r["name_zh"].strip()
        if z and not is_polluted(z) and len(z) <= 8 and not (set(z) & BAD_CHARS):
            clean_zh.add(z)

    polluted = conn.execute(
        "SELECT id,name_zh,name_latin,rank FROM taxa "
        "WHERE name_zh IS NOT NULL ORDER BY id").fetchall()
    targets = [r for r in polluted if is_polluted(r["name_zh"])]

    print("=== 中文名污染 ===")
    print("  待清洗: %d 条" % len(targets))

    plan = []
    for r in targets:
        n = IE.normalize_latin(r["name_latin"])
        resolved = None
        source = ""

        # 1) 反查：同归一化学名的其他条目里有没有干净中文名
        for o in by_latin.get(n, []):
            z = (o["name_zh"] or "").strip()
            if z and z in clean_zh:
                resolved = z
                source = "反查 #%s" % o["id"]
                break

        # 2) 剥离注释前缀
        if not resolved:
            z, ok = strip_note(r["name_zh"])
            if ok and z and z not in NOTE_WORDS:
                resolved = z
                source = "剥离"

        plan.append((r, resolved, source))

    ok = sum(1 for _, z, _ in plan if z)
    print("  可自动清洗: %d 条" % ok)
    print()
    for r, z, src in plan:
        flag = "OK " if z else "?? "
        print("  %s#%-5s %-36s -> %-14s %s"
              % (flag, r["id"], (r["name_zh"] or "")[:34], z or "(待人工)", src))

    if not args.apply:
        print()
        print("(--report 模式，未写库)")
        conn.close()
        return 0

    changed = 0
    unresolved = 0
    for r, z, src in plan:
        if not z:
            unresolved += 1
            continue
        # 唯一性检查
        clash = conn.execute(
            "SELECT id FROM taxa WHERE name_zh=? AND id<>?",
            (z, r["id"])).fetchone()
        if clash:
            # 已有同名条目 -> 不改名，避免破坏唯一性
            unresolved += 1
            continue
        conn.execute("UPDATE taxa SET name_zh=?, updated_at=datetime('now') "
                     "WHERE id=?", (z, r["id"]))
        changed += 1

    conn.commit()
    print()
    print("=== 清洗完成 ===")
    print("  已清洗: %d 条" % changed)
    print("  待人工: %d 条" % unresolved)

    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
