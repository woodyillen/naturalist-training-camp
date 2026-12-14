"""
博物学家 · 从图版图注恢复中文名
===============================
图版 caption 里存着完整的"中文名 + 学名 + 命名人"文本，例如：

    "网目土甲GonocephalumreticulatumMotschulsky，1854 166"
    "黄缘金龟Aphodiussublimbatus（Motschulsky，1860） 122"

这是最可靠的���文名来源（人工排版的图注，几乎不会被注释文字污染）。

做法
----
  1. 把所有 plates.caption 按分隔符切成"条目"片段
  2. 每个片段里找出"中文名 + 拉丁学名"的配对
  3. 与 taxa.name_latin 归一化匹配，回填 name_zh

用法：
    python tools/recover_zh_from_plates.py --report
    python tools/recover_zh_from_plates.py --apply
"""
import os
import sys
import re
import sqlite3
import argparse
from collections import defaultdict, Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8")

import ingest_engine as IE

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "db", "naturalist.db")

# 中文名与拉丁名之间没有空格，靠"拉丁名首字母大写 + 拉丁词"切分
LATIN_RUN = re.compile(r"[A-Z][A-Za-z]{2,}(?:\s+[a-z][A-Za-z]{2,})*")
# 图注片段分隔符
SPLIT_RE = re.compile(r"\s*\|\s*")

# 真正的中文名：2-10 字，不含注释词
NOTE_WORDS = ["注", "过去", "以前", "有时", "国内", "文献", "又名", "亦名",
              "曾", "现", "用名", "作者", "认为", "接近", "或为", "俗称"]
BAD_CHARS = set("（）()《》〈〉「」『』·。，、；：？！,.;:?!")


def looks_like_zh_name(s):
    """判断字符串是否像中文名。"""
    if not s or not (2 <= len(s) <= 10):
        return False
    if set(s) & BAD_CHARS:
        return False
    if any(w in s for w in NOTE_WORDS):
        return False
    # 至少要有一半是汉字
    han = sum(1 for ch in s if '\u4e00' <= ch <= '\u9fff')
    return han * 2 >= len(s)


def split_caption(cap):
    """
    把图注切成 (中文名, 拉丁学名) 列表。

    图注形如：
        "1.弹尾目Collembola | 似少刺齿跳虫Homidia similisSzeptycki，1973 | ..."

    图注的条目之间既可能用 " | " 分隔，也可能只是靠
    "中文名紧跟拉丁学名" 的排版规律直接连排：

        "朝鲜毛球DidesmococcuskoreanusBorchsenius，1955 61 | 瘤大球坚Eulecaniumgigantea..."

    所以分两步：
      1. 先按 " | " 切成大段
      2. 每段内再用"拉丁名后紧跟页码/下一条目"的规律继续切
    """
    out = []
    for seg in SPLIT_RE.split(cap or ""):
        seg = seg.strip()
        if not seg:
            continue
        # 去掉图号前缀 "1."
        seg = re.sub(r"^\d+\s*[.．、]\s*", "", seg)
        # 去掉尾部页码
        seg = re.sub(r"[\s.．]*\d{1,3}\s*$", "", seg)

        # 找拉丁学名的起点：首个大写字母开头的连续词
        m = LATIN_RUN.search(seg)
        if not m:
            continue
        start = m.start()
        zh = seg[:start].strip()
        latin = seg[start:]

        # 拉丁名只取到命名人之前
        # 命名人特征：后面跟 "（" 或 "," 或 空格 + 大写词 + 逗号年份
        latin = re.split(r"[（(,，]|\s+\d{4}", latin)[0].strip()
        # 处理 "Enochrus（Holcophilydrus）simulans" 这种括号插在中间的情况
        latin = latin.replace("（", " ").replace("(", " ").replace("）", " ")
        latin = latin.replace(")", " ").strip()
        latin = re.sub(r"\s+", " ", latin)

        if not zh or not latin:
            continue
        out.append((zh, latin))
    return out


def match_loose(name_latin, pairs):
    """
    宽松匹配：当学名含 OCR 多余空格时，用"属名 + 种加词"分别比对。

    "Ortho pagussplendens"  -> 属 "Ortho" + 种 "pagussplendens"
    图注里 "Orthopelma splendens" -> 属 "Orthopelma" + 种 "splendens"

    两边都去空格后若属名或种加词能对上，就认为匹配。
    """
    parts = [p for p in (name_latin or "").split() if p]
    if len(parts) < 2:
        return None
    genus = IE.normalize_latin(parts[0])
    epithet = IE.normalize_latin("".join(parts[1:]))
    if not genus or not epithet:
        return None

    hits = Counter()
    for key, zhs in pairs.items():
        # key 是归一化后的整串（属+种，无空格）
        if len(key) <= len(genus) + len(epithet):
            continue
        kg = key[:len(genus)]
        ke = key[len(genus):]
        # 属名前缀匹配 且 种加词后缀匹配
        if kg == genus and ke.endswith(epithet):
            hits.update(zhs)
        elif ke == epithet and kg.startswith(genus):
            hits.update(zhs)
    return hits if hits else None


def main():
    ap = argparse.ArgumentParser(description="从图注恢复中文名")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--report", action="store_true")
    args = ap.parse_args()

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row

    # 1) 收集图注里的配对
    pairs = defaultdict(Counter)   # 归一化学名 -> Counter(中文名)
    for r in conn.execute("SELECT id,caption FROM plates WHERE caption IS NOT NULL"):
        for zh, latin in split_caption(r["caption"]):
            if not looks_like_zh_name(zh):
                continue
            key = IE.normalize_latin(latin)
            if not key:
                continue
            pairs[key][zh] += 1

    print("=== 图注配对 ===")
    print("  从 plates.caption 提取到 %d 个学名" % len(pairs))

    # 2) 匹配到 taxa
    by_norm = defaultdict(list)
    for r in conn.execute("SELECT id,name_zh,name_latin,rank FROM taxa "
                           "WHERE name_latin IS NOT NULL AND name_latin<>''"):
        by_norm[IE.normalize_latin(r["name_latin"])].append(r)

    matched = 0
    conflicts = 0
    for key, zhs in pairs.items():
        if key not in by_norm:
            continue
        matched += 1
        if len(zhs) > 1:
            conflicts += 1

    print("  与库中物种匹配: %d" % matched)
    print("  图注中文名有歧义的: %d" % conflicts)

    # 3) 哪些污染条目能被救回
    def polluted(z):
        return bool(z) and (z.startswith("注") or any(
            w in z for w in ("过去用", "以前用", "国内用", "文献用",
                             "又名", "亦名", "俗名")))

    print()
    print("=== 可恢复的污染条目 ===")
    plan = []
    for r in conn.execute("SELECT id,name_zh,name_latin FROM taxa "
                           "WHERE name_zh IS NOT NULL ORDER BY id"):
        if not polluted(r["name_zh"]):
            continue
        key = IE.normalize_latin(r["name_latin"])
        zhs = pairs.get(key)
        if not zhs:
            # 宽松匹配：学名里有 OCR 多余空格时，尝试去空格比对
            #   "Ortho pagussplendens" -> "orthopagussplendens"
            #   图注里可能是 "Orthopelma splendens" -> "orthopelm Splendens"
            #   这两者归一化后仍不同，改用"属名首词 + 种加词"分别比对
            zhs = match_loose(r["name_latin"], pairs)
        if not zhs:
            continue
        best = zhs.most_common(1)[0][0]
        plan.append((r, best, len(zhs)))

    print("  %d 条可从图注恢复" % len(plan))
    for r, z, n in plan:
        amb = " (歧义%d)" % n if n > 1 else ""
        print("    #%-5s %-34s -> %s%s"
              % (r["id"], (r["name_zh"] or "")[:32], z, amb))

    # 4) 顺带：图注里的中文名可以补全所有 name_zh 缺失/占位的条目
    print()
    print("=== 顺带补全（其它条目）===")
    extra = []
    for key, zhs in pairs.items():
        for r in by_norm.get(key, []):
            zh = (r["name_zh"] or "").strip()
            if zh and not polluted(zh) and len(zh) <= 10:
                continue
            best = zhs.most_common(1)[0][0]
            if best:
                extra.append((r, best))
    print("  %d 条" % len(extra))
    for r, z in extra[:20]:
        print("    #%-5s %-30s -> %s" % (r["id"], (r["name_zh"] or "")[:28], z))
    if len(extra) > 20:
        print("    ... 其余 %d 条" % (len(extra) - 20))

    if not args.apply:
        print()
        print("(--report 模式，未写库)")
        conn.close()
        return 0

    changed = 0
    for item in plan + extra:
        r, z = item[0], item[1]
        clash = conn.execute("SELECT id FROM taxa WHERE name_zh=? AND id<>?",
                             (z, r["id"])).fetchone()
        if clash:
            continue
        conn.execute("UPDATE taxa SET name_zh=?, updated_at=datetime('now') "
                     "WHERE id=?", (z, r["id"]))
        changed += 1

    conn.commit()
    print()
    print("=== 完成 ===")
    print("  更新中文名: %d 条" % changed)
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
