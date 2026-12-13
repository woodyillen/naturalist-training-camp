"""
博物学家 · 拉丁双名法切分
========================
OCR 会把 "Cassida pallidicollis" 的空格整个吞掉，变成连写串。
本模块用「前缀频率 + 形态规则」把连写串还原为 属名 + 种加词。

原理:
    属名是多个种共享的高频前缀；种加词则是多样化的。
    因此：
      1. 统计所有连写串的公共前缀频次
      2. 高频前缀（>= 2 次）即为属名候选
      3. 对每个串，用最长的匹配候选前缀切分
      4. 用拉丁词法规则做二次校验（种加词不能太长/太短）
"""
import re
from collections import Counter

# 拉丁种加词常见形态后缀（用于校验）
EPITHET_ENDINGS = (
    "us", "a", "ae", "um", "is", "ii", "orum", "arum", "ensis", "oides",
    "ana", "anus", "ata", "atum", "alis", "alis", "aria", "aricus",
    "oides", "ina", "ina", "oides", "ata", "ata", "ella", "ellum",
)

# 属名常见形态（拉丁属名多为 -us/-a/-um/-ia/-ea 等结尾）
GENUS_ENDINGS = ("us", "a", "um", "ia", "ea", "on", "es", "is", "ops", "ax")


def collect_strings(entries):
    """从条目列表中取出所有拉丁串"""
    out = []
    for e in entries:
        lat = (e.get("latin") or "").strip()
        if not lat:
            continue
        out.append(lat)
    return out


def build_prefix_index(strings, min_count=2, max_len=22):
    """
    构建 属名前缀 -> 覆盖种数 的索引。

    返回 dict: prefix -> set(被该前缀解释的连写串)
    """
    idx = {}
    for s in strings:
        compact = re.sub(r"[^A-Za-z\-]", "", s)
        if len(compact) < 6:
            continue
        for L in range(4, min(len(compact), max_len) + 1):
            p = compact[:L]
            if not p[0].isupper():
                continue
            idx.setdefault(p, set())

    # 计算每个前缀的解释力
    scored = {}
    for p in idx:
        expl = {s for s in strings
                if re.sub(r"[^A-Za-z\-]", "", s).lower().startswith(p.lower())
                and len(re.sub(r"[^A-Za-z\-]", "", s)) > len(p)}
        if len(expl) >= min_count:
            scored[p] = expl

    # 剔除冗余短前缀：若存在更长前缀解释同一集合，丢弃短的
    result = {}
    for p, expl in sorted(scored.items(), key=lambda kv: -len(kv[0])):
        dominated = False
        for q, exq in scored.items():
            if q != p and len(q) > len(p) and expl <= exq:
                dominated = True
                break
        if not dominated:
            result[p] = expl

    return result


def split_binomial(compact, prefix_index, genus_hint=None):
    """
    把连写拉丁串切成 (属名, 种加词)。
    优先用 genus_hint（权威属名表），否则用前缀索引。
    """
    s = re.sub(r"[^A-Za-z\-]", "", compact)
    if not s:
        return None, None

    # 1) 权威属名词表精确匹配（最长优先）
    if genus_hint:
        for g in sorted(genus_hint, key=len, reverse=True):
            if s.lower().startswith(g.lower()) and len(s) > len(g):
                return g, s[len(g):]

    # 2) 前缀索引：取能匹配的最长前缀
    if prefix_index:
        best = None
        for p in prefix_index:
            if s.lower().startswith(p.lower()) and len(s) > len(p):
                if best is None or len(p) > len(best):
                    best = p
        if best:
            return best, s[len(best):]

    return None, None


def looks_like_genus(word):
    """形态校验：是否像属名"""
    if not word or len(word) < 4:
        return False
    if not word[0].isupper():
        return False
    if not word[1:].islower():
        return False
    return True


def looks_like_epithet(word):
    """形态校验：是否像种加词（小写，长度合理）"""
    if not word or len(word) < 3 or len(word) > 26:
        return False
    if not word.islower():
        return False
    return True


def refine_with_morphology(genus, epithet):
    """
    形态微调：种加词过长时，尝试把末尾切给属名（反之亦然）。
    仅在明显违反词法时调整。
    """
    if not genus or not epithet:
        return genus, epithet

    # 种加词过长 —— 属名可能截短了
    if len(epithet) > 20 and len(genus) < 6:
        for cut in range(len(genus) + 1, min(len(genus) + 5, len(genus) + 4)):
            g2 = genus + epithet[:cut]
            e2 = epithet[cut:]
            if looks_like_genus(g2) and looks_like_epithet(e2):
                return g2, e2
    return genus, epithet


if __name__ == "__main__":
    demo = [
        "Acanthaspiscinctic", "Acanthaspisvagellata",
        "Adaliabipunct", "Adaliabimaculata",
        "Berosus sp", "Berosus (Enoplurus) sp",
    ]
    idx = build_prefix_index(demo)
    print("属名候选:", sorted(idx))
    for s in demo:
        g, e = split_binomial(s, idx)
        print(f"  {s:26} -> {g} {e}")
