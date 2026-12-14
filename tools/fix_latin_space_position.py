# -*- coding: utf-8 -*-
"""修复学名里空格落错位置的条目。

问题形态（OCR 把空格插在了错误的地方）：
    "Alphito phagusbifasciatus"  -> "Alphitobius bifasciatus"
    "Chryso toxumelegans"        -> "Chrysotoxum elegans"
    "Phyllo philaobliterata"     -> "Phyllodes obliterata"
    "Fterostoma hoenei"          -> "Pterostoma hoenei"

判据：
  1. 该种已挂在某个属下（genus_id），且该属的拉丁名已知
  2. 把学名里的空格全部去掉后，应以该属名开头
  3. 去掉空格后，剩余部分是「属名 + 种加词」的形式

修法：按属名长度切开，空格补在属名与种加词之间。

另外顺带处理：
  - 属名与种加词整体连写（"Alphitobiusbifasciatus"）
  - 属名拼错一两个字母（"Fterostoma" 少了 P）—— 用编辑距离容忍
"""
import os
import sys
import sqlite3

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "db", "naturalist.db")

# 容错：允许的编辑距离（属名长度决定）
MAX_EDITS = {0: 0, 1: 0, 2: 0, 3: 0, 4: 0, 5: 1, 6: 1,
             7: 1, 8: 1, 9: 2, 10: 2, 11: 2, 12: 2}


def edit_dist_le(a, b, k):
    """a、b 之间编辑距离是否 <= k（带剪枝）。"""
    if abs(len(a) - len(b)) > k:
        return False
    prev = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        cur = [i] + [0] * len(b)
        best = cur[0]
        for j in range(1, len(b) + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            best = min(best, cur[j])
        if best > k:
            return False
        prev = cur
    return prev[len(b)] <= k


def repair(latin, genus):
    """
    把 latin 修正成 "genus epithet"。
    返回 (新名, 说明) 或 (None, 原因)。
    """
    flat = latin.replace(" ", "")
    g = genus.strip()
    if not flat or not g:
        return None, "空"

    # 已经正确
    if latin == "%s %s" % (g, flat[len(g):]) and len(flat) > len(g):
        return None, "已正确"

    # 属名完全匹配（可能只是少了/多了空格）
    if flat.lower().startswith(g.lower()) and len(flat) > len(g):
        epi = flat[len(g):]
        if epi and epi[0].islower():
            return "%s %s" % (g, epi), "属名精确"

    # 属名有 1-2 个字母的错字（OCR 丢字母）
    k = MAX_EDITS.get(len(g), 2)
    if k > 0 and len(flat) > len(g):
        for i in range(4, min(len(g) + 3, len(flat) - 2)):
            cand = flat[:i]
            if len(cand) != len(g):
                continue
            if cand.lower() == g.lower():
                continue
            if not edit_dist_le(cand.lower(), g.lower(), k):
                continue
            epi = flat[i:]
            if epi and epi[0].islower():
                return "%s %s" % (g, epi), "属名纠错(%d)" % k

    # 空格落在了属名**内部**（"Alphito phagusbifasciatus"）。
    # 这时按"属名长度"直接切：flat[:len(g)] 与属名比对，
    # 剩下的全是种加词。
    if len(flat) > len(g):
        cand = flat[:len(g)]
        rest = flat[len(g):]
        if (rest and rest[0].islower()
                and (cand.lower() == g.lower()
                     or edit_dist_le(cand.lower(), g.lower(),
                                     MAX_EDITS.get(len(g), 2)))):
            return "%s %s" % (g, rest), "空格落在属名内"

    # 属名末尾字母被 OCR 吞掉（"Fterostoma" / "Phyllophila" vs "Phyllodes"）。
    # 这时属名与种加词的边界要靠"种加词以小写开头"来定。
    # 做法：枚举所有切点，找切出来的后半段是合理种加词，
    # 且前半段与属名的编辑距离在容忍范围内。
    k2 = MAX_EDITS.get(len(g), 2) + 1
    for i in range(4, min(len(g) + 4, len(flat) - 2)):
        cand, epi = flat[:i], flat[i:]
        if not epi or not epi[0].islower():
            continue
        if not (2 <= len(epi) <= 24):
            continue
        if not epi.isalpha():
            continue
        if edit_dist_le(cand.lower(), g.lower(), k2):
            return "%s %s" % (g, epi), "边界重切(%d)" % k2

    return None, "无法切分"


def main():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row

    genus_lat = {}
    for r in conn.execute(
            "SELECT id,name_latin FROM taxa WHERE rank='genus'"):
        lat = (r["name_latin"] or "").strip()
        if lat:
            genus_lat[r["id"]] = lat

    sp = conn.execute(
        "SELECT id,name_zh,name_latin,genus_id FROM taxa "
        "WHERE rank='species'").fetchall()

    fixed = []
    unresolved = []
    for r in sp:
        lat = (r["name_latin"] or "").strip()
        g = genus_lat.get(r["genus_id"])
        if not lat or not g:
            continue
        if " " not in lat:
            continue          # 整体连写，另由别处处理
        first = lat.split()[0]
        if first == g:
            continue          # 首词就是属名，没问题
        new, why = repair(lat, g)
        if new:
            fixed.append((r["id"], r["name_zh"], lat, new, why))
        else:
            unresolved.append((r["id"], r["name_zh"], lat, g, why))

    print("=== 可自动修复 %d 条 ===" % len(fixed))
    for tid, zh, old, new, why in fixed:
        print("  %-6s %-14s %-28s -> %-28s [%s]" % (tid, zh, old, new, why))
    print()
    print("=== 无法修复 %d 条 ===" % len(unresolved))
    for tid, zh, old, g, why in unresolved[:20]:
        print("  %-6s %-14s %-28s 属=%-18s [%s]" % (tid, zh, old, g, why))

    if "--apply" in sys.argv and fixed:
        for tid, zh, old, new, why in fixed:
            conn.execute(
                "UPDATE taxa SET name_latin=?, updated_at=datetime('now') "
                "WHERE id=?", (new, tid))
            conn.execute(
                "INSERT OR IGNORE INTO latin_aliases "
                "(taxon_id,alias,raw_form,source) VALUES (?,?,?,'fix_space')",
                (tid, old.replace(" ", ""), old))
        conn.commit()
        print()
        print("已写回 %d 条" % len(fixed))

    conn.close()
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
