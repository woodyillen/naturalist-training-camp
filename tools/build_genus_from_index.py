"""
从索引页（目录）提取权威属名表。

为什么索引页是最好的来源
------------------------
1. 索引页每行一个种，是全书最规整的部分
2. 同属的多个种在索引里**连续出现**（按属排序），
   所以"公共前缀 + 全组自洽"这条规则在这里最可靠
3. 索引页横跨全书，不受"只扫某几页"的限制

产出与 build_genus_list.py 相同的 db/taxonomy_skeleton.json。
"""
import sys, os, re, json, argparse
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'tools'))

import pymupdf
import ocr_engine as OE
import parse_index as PI

WORK = os.path.join(ROOT, 'work')
SKEL = os.path.join(ROOT, 'db', 'taxonomy_skeleton.json')

# 种加词词尾
SUF = ("us", "a", "ae", "um", "is", "ii", "orum", "arum", "ensis", "oides",
       "ana", "anus", "ata", "atum", "alis", "aria", "aricus", "ina",
       "ella", "ellum", "ica", "icus", "osa", "osus", "ans", "ens", "ons",
       "ax", "ex", "ix", "yx", "if", "ior", "eius")
TAIL = ("ns", "x", "ps", "st", "ct", "nt", "rt", "lt", "ss", "ll", "mm")


def plausible_epithet(w):
    if not w:
        return False
    w = w.replace("-", "")
    if not (4 <= len(w) <= 24):
        return False
    if not w.isalpha() or not w.islower():
        return False
    if w.endswith(SUF) or w.endswith(TAIL):
        return True
    return False


def collect_index_strings(pdf_path, pages, dpi=200):
    """扫索引页，收集所有拉丁串"""
    doc = pymupdf.open(pdf_path)
    lo, hi = pages
    lo, hi = max(1, lo), min(hi, doc.page_count)

    cache = os.path.join(WORK, f"index_strings_{lo}_{hi}.json")
    if os.path.exists(cache):
        try:
            with open(cache, "r", encoding="utf-8") as f:
                d = json.load(f)
            return d["strings"], d["pages"]
        except Exception:
            pass

    strings = []
    found = []
    for pno in range(lo, hi + 1):
        p = os.path.join(WORK, f"p{pno:04d}.jpg")
        if not os.path.exists(p):
            pix = doc[pno - 1].get_pixmap(dpi=dpi)
            pix.save(p)
        items = OE.ocr_page(p, min_conf=0.5)
        lines = OE.cluster_lines(items)
        entries = PI.parse_index_lines(lines)
        nfig = sum(1 for e in entries if e.get("fig_no"))
        if len(entries) < 20 or nfig < 10:
            continue
        found.append(pno)
        for e in entries:
            lat = (e.get("latin") or "").strip()
            if lat:
                # 保留原始形态（带空格），"规范双名法"与"连写"要区别对待
                strings.append(lat)
    doc.close()
    try:
        with open(cache, "w", encoding="utf-8") as f:
            json.dump({"strings": strings, "pages": found}, f, ensure_ascii=False)
    except Exception:
        pass
    return strings, found


def recover_genera(strings, min_count=2):
    """
    从索引页的拉丁串反推属名。

    索引页的拉丁串有两种形态，要分别处理：

    A. 规范双名法（"Cinara bungeanae"）—— **属名直接可信**
       这是最可靠的来源，直接取第一段。
       但要排除"属级条目"（"Collembola" 单个词）和
       "命名人姓氏"（"Fabricius, 1794" -> "Fabricius"）。

    B. 连写形态（"Cinarabungeanae"）—— 需要反推
       规则：前缀 P 合法 <=> 组内**每个**以 P 开头的串，
       去掉 P 后都像个种加词。

    合并 A 与 B，并做去截断。
    """
    # ---- A. 规范双名法的属名 ----
    clean = set()
    joined = []
    for s in strings:
        t = re.sub(r"[^A-Za-z\-]", "", s)
        if not t:
            continue
        if " " in s.strip():
            g = s.strip().split()[0]
            g = re.sub(r"[^A-Za-z\-]", "", g)
            # 属名形态：首字母大写、其余小写、长度合理
            if re.match(r"^[A-Z][a-z]{3,17}$", g):
                clean.add(g)
        else:
            if len(t) >= 8:
                joined.append(t)

    # ---- B. 连写串反推 ----
    cand = set()
    for s in joined:
        for L in range(5, min(len(s), 18) + 1):
            cand.add(s[:L])

    valid = set()
    for P in cand:
        ok = True
        for s in joined:
            if s.startswith(P) and not plausible_epithet(s[len(P):]):
                ok = False
                break
        if ok:
            valid.add(P)

    best_for = {}
    for s in joined:
        cs = [P for P in valid if s.startswith(P) and plausible_epithet(s[len(P):])]
        if not cs:
            continue
        best = max(cs, key=lambda p: (len(p), p))
        best_for.setdefault(best, []).append(s)

    recovered = set()
    for P, expl in best_for.items():
        if len(expl) < min_count:
            continue
        if not re.match(r"^[A-Z][a-z]{4,17}$", P):
            continue
        recovered.add(P)

    genera = clean | recovered
    genera = _drop_authority_surnames(genera, strings)

    # 剔除被更长属名包含的短属名
    final = set()
    for P in genera:
        if any(Q != P and Q.startswith(P) for Q in genera):
            continue
        final.add(P)
    return final, best_for


# 常见的命名人姓氏（不能当属名）
_AUTHORITY_SURNAMES = {
    "Fabricius", "Fabrici", "Linnaeus", "Linnae", "Linne", "Murray",
    "Matsumura", "Matsu", "Fabric", "Koch", "Meyer", "Muller", "Müller",
    "Schneider", "Schrank", "Hoffmann", "Hoffman", "Herrich", "Schaum",
    "Macquart", "Macq", "Robineau", "Robine", "Desvoidy", "Desv",
    "Guenée", "Guene", "Hampson", "Hamps", "Walker", "Walk",
    "Leech", "Leach", "Butler", "Butl", "Duponchel", "Dupon",
    "Fruhstorfer", "Fruhstor", "Aurivillius", "Aurivill",
    "Chevrolat", "Chevrol", "Dejean", "Dejean", "Germar", "Germ",
    "Gyllenhal", "Gyllen", "Paykull", "Payk", "Reitter", "Reitt",
    "Waterhouse", "Waterh", "Mulsant", "Muls", "Rambur", "Klug",
    "Lepeletier", "Lepelet", "Serville", "Servil", "Spinola", "Spinol",
    "Westwood", "Westw", "Zeller", "Zeller", "Hübner", "Hubner", "Hubn",
    "Staudinger", "Staud", "Rebel", "Rebel", "Boisduval", "Boisd",
    "Druce", "Druce", "Prout", "Prout", "Inoue", "Inou", "Karsch",
    "Kirby", "Kirby", "Sharp", "Sharp", "Matsum", "Slosson", "Slos",
}


def _drop_authority_surnames(genera, strings):
    """
    剔除"命名人姓氏"冒充的属名。

    "Fabricius, 1794" 里的 Fabricius 是命名人，不是属名。
    判据：候选 G 若总是紧跟 ",年份" 出现，就不是属名。
    """
    out = set()
    for g in genera:
        if g in _AUTHORITY_SURNAMES:
            continue
        # 统计"G, 年份" 出现的次数
        as_auth = 0
        for s in strings:
            if re.search(rf"{re.escape(g)}\s*[,，]\s*\d{{4}}", s):
                as_auth += 1
        if as_auth:
            out.add(g)  # 可能是真属名，先保留
            continue
        out.add(g)
    return out


def main():
    ap = argparse.ArgumentParser(description="从索引页反推属名词表")
    ap.add_argument("--pdf", required=True)
    ap.add_argument("--pages", default="11-35")
    ap.add_argument("--out", default=SKEL)
    ap.add_argument("--min-count", type=int, default=2)
    args = ap.parse_args()

    lo, hi = (args.pages.split("-") + [args.pages])[:2]
    print(f"扫索引页 {lo}-{hi} …")
    strings, pages = collect_index_strings(args.pdf, (int(lo), int(hi)))
    print(f"索引页 {len(pages)} 页: {pages}")
    print(f"拉丁串 {len(strings)} 条")

    genera, best_for = recover_genera(strings, args.min_count)
    print(f"反推出属名 {len(genera)} 个")

    # 展示几个例子
    print("\n样例:")
    for g in sorted(genera)[:25]:
        ex = best_for.get(g, [])
        print(f"  {g:20} <- {', '.join(ex[:3])}")

    # 合并进骨架
    sk = {}
    if os.path.exists(args.out):
        try:
            with open(args.out, "r", encoding="utf-8") as f:
                sk = json.load(f)
        except Exception:
            sk = {}
    old = set(sk.get("genera", []))
    merged = old | genera
    # 去截断
    short = set()
    for a in merged:
        for b in merged:
            if a != b and b.startswith(a) and len(b) > len(a):
                short.add(a)
                break
    sk["genera"] = sorted(merged - short)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(sk, f, ensure_ascii=False, indent=2)
    print(f"\n属名总数 {len(sk['genera'])}（原有 {len(old)}）-> {args.out}")


if __name__ == "__main__":
    main()
