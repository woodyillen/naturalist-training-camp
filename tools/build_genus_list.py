"""
博物学家 · 属名词表构建
=========================
从图鉴的"物种索引页"里反推权威属名。

为什么需要它
------------
OCR 会把双名法连写:
    "Cinarabungeanae"   实为 Cinara bungeanae
    "Aiolopustamu lus"  实为 Aiolopus tamulus

连写串无法直接切分，但图鉴索引页有个极好用的性质：
**同一属的多个种会连续出现**，因此"公共前缀 + 高频"就是属名。

原理
----
  1. 收集全部连写拉丁串
  2. 统计每个前缀能解释多少个不同的串（解释力）
  3. 保留解释力 >= 2 的前缀
  4. 同解释力取更长者；被更长同解释力前缀覆盖的短前缀丢弃

举例
----
    Cinarabungeanae, Cinarapinihabitans, Cinara tujafilina
    -> 公共前缀 "Cinara" 解释 3 个串 -> 属名 = Cinara

产出
----
    db/taxonomy_skeleton.json 里的 genera 字段 —— 干净的属名，
    供 process_book 的学名切分与属关系建立使用。
"""
import os
import re
import sys
import json
import argparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pymupdf
import ocr_engine as OE
import parse_entries as PE
import split_latin as SL

# 拉丁种加词常见词尾（用于判断"剩余部分像不像种加词"）
EPITHET_ENDINGS = (
    "us", "a", "ae", "um", "is", "ii", "orum", "arum", "arum",
    "ensis", "ensis", "oides", "ana", "anus", "ata", "atum",
    "alis", "alis", "aria", "aricus", "ina", "ina", "oides",
    "ella", "ellum", "ata", "ata", "ica", "icus", "osa", "osus",
    "ans", "ens", "ons", "ax", "ex", "ix", "yx", "if", "is",
    "oides", "oides", "ior", "ior", "eius",
)

# 属名不应该以这些词尾结尾 —— 它们是种加词的典型词尾。
# 若属名以此结尾，说明切分切短了（如 "Agrot" 应为 "Agrotis"）。
GENUS_BAD_ENDINGS = (
    "us", "a", "ae", "um", "is", "ii", "orum", "arum",
    "ana", "anus", "ata", "atum", "alis", "aria", "aricus",
    "ina", "ella", "ellum", "ica", "icus", "osa", "osus",
    "ans", "ens", "ons", "ax", "ex", "ix", "yx", "if",
    "ior", "eius", "oides",
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORK = os.path.join(ROOT, "work")


def collect_joined_strings(pdf_path, pages, dpi=150, verbose=False):
    """
    扫描指定页，收集所有拉丁串（连写与规范双名法都要）。

    返回 (all_strings, toc_entries)
      all_strings   —— 用于统计前缀
      toc_entries   —— 规范双名法里的属名（直接可用，可信度最高）
    """
    doc = pymupdf.open(pdf_path)
    lo, hi = pages
    lo, hi = max(1, lo), min(hi, doc.page_count)

    os.makedirs(WORK, exist_ok=True)
    all_strings = []
    clean_genera = set()
    cache_path = os.path.join(
        WORK, f"latin_strings_{lo}_{hi}.json")

    # 缓存 OCR 结果：属名词表要反复调参，每次重扫太慢
    if os.path.exists(cache_path):
        try:
            with open(cache_path, "r", encoding="utf-8") as f:
                cached = json.load(f)
            return cached["all_strings"], set(cached["clean_genera"])
        except Exception:
            pass

    for pno in range(lo, hi + 1):
        tmp = os.path.join(WORK, f"idx_{pno:04d}.jpg")
        if not os.path.exists(tmp):
            pix = doc[pno - 1].get_pixmap(dpi=dpi)
            pix.save(tmp)

        items = OE.ocr_page(tmp, min_conf=0.5)
        lines = OE.cluster_lines(items)

        for ln in lines:
            joined = PE._clean(" ".join(d["text"] for d in ln))
            if not joined:
                continue
            for e in PE.parse_page_lines([ln]):
                lat = (e.get("latin") or "").strip()
                if not lat:
                    continue
                all_strings.append(lat)

                # 提取"规范双名法"里的属名。
                #
                # 关键：属名必须是**双名法的第一段**，
                # 且后面跟着一个**合法的种加词**。
                #   "Acleris fimbriana"  -> 属名 Acleris ✓
                #   "Aclerisfimbriana"   -> 整串当成属名 ✗（这是连写的种名）
                #
                # 早期实现只判断 "首字母大写 + 全小写 + 长度 <= 15"，
                # 于是 "Acronictamajor"（连写的种名）也被当成属名，
                # 污染了整个属名词表（多出 149 个假属名）。
                if " " not in lat:
                    continue
                parts = lat.split()
                g = parts[0]
                if not re.match(r"^[A-Z][a-z]{2,15}$", g):
                    continue
                # 剩余部分必须是像样的种加词
                rest = "".join(parts[1:])
                if _plausible_epithet(rest):
                    clean_genera.add(g)

        if verbose:
            print(f"  p{pno}: 累计 {len(all_strings)} 串, {len(clean_genera)} 干净属名")

    doc.close()
    try:
        with open(cache_path, "w", encoding="utf-8") as f:
            json.dump({"all_strings": all_strings,
                       "clean_genera": sorted(clean_genera)},
                      f, ensure_ascii=False)
    except Exception:
        pass
    return all_strings, clean_genera


def _filter_clean_genera(clean_genera, all_strings, min_sharing=1):
    """
    过滤"干净属名"里的可疑项。

    问题：OCR 把 "Acleris fimbriana" 读成 "Aclerisfimbriana"，
    解析时又被切成 "Aclerisfimbriana + ..." 之类，
    于是把整个连写串当成了属名。

    判据：真属名后面必须跟一个**像个种加词**的剩余部分。
    "Aclerisfimbriana" 后面是空或乱码 -> 排除
    "Abraxas" 后面是 "spectabilis" -> 保留

    关键约束：**必须对所有以它开头的串都自洽**
    ----------------------------------------------------
    早期实现只要求"存在**某一个**串能解释它"，于是:
        "Calli" <- "Callicorixawollastoni"  留下 "corixawollastoni"（长度超限）
    但同一前缀下的 "Calliptamusabbreviatus" 留下 "ptamusabbreviatus"，
    根本不是种加词 —— 说明 "Calli" 是被截断的属名（真属名是 Calliptamus）。

    所以改为：组内**每一个**以它开头的串，去掉它之后都必须像个种加词。
    注意不能用"被多个种共享"作条件 —— 单种属（只含一个种的属）
    在图鉴里很常见，用共享数会误杀大量正确属名。
    """
    out = set()
    for g in clean_genera:
        ok = False
        bad = False
        for s in all_strings:
            t = re.sub(r"[^A-Za-z\-]", "", s)
            if not t.startswith(g):
                continue
            rest = t[len(g):]
            if not rest:
                # 串本身就是这个"属名"，没有剩余部分可供判断
                continue
            if _plausible_epithet(rest):
                ok = True
            elif not re.match(r"^[a-z]{2,24}$", rest):
                # 剩余部分连小写串都不是 -> 明显不是种加词
                bad = True
                break
        if ok and not bad:
            out.add(g)
    return out


def _plausible_epithet(w):
    """
    判断一个词是否像个拉丁种加词。

    种加词（specific epithet）的典型形态：
      - 长度 5~20
      - 全小写
      - 常见的拉丁词尾：-us, -a, -um, -is, -ii, -ae, -orum, -arum,
        -ensis, -oides, -ana, -anus, -atus, -alis, -ica, -icus,
        -aria, -aricus, -ina, -ella, -ellum, -ata, -ata 等
      - 或以常见辅音结尾（-ns, -x, -ps, -st, -ct, -nt, -rt, -lt）
    """
    if not w:
        return False
    w = w.replace("-", "")
    if not (5 <= len(w) <= 20):
        return False
    if not w.isalpha() or not w.islower():
        return False

    # 词尾命中
    for suf in EPITHET_ENDINGS:
        if w.endswith(suf):
            return True

    # 以常见拉丁辅音簇结尾（-ans, -ens, -ons 等也在 ENDINGS 里，
    # 这里补充一些不规则但常见的）
    if w[-2:] in ("ns", "ns"):
        return True
    if w.endswith(("x", "ps", "st", "ct", "nt", "rt", "lt", "ss", "ll", "mm")):
        return True
    return False


def recover_genera(all_strings, clean_genera, min_count=2):
    """
    用前缀频次从连写串反推属名。

    核心规则
    --------
    属名 = 满足以下条件的最短前缀 P:
      1. 对每个以 P 开头的串，"去掉 P 后的剩余部分"像个种加词
      2. 至少被 min_count 个不同的串共享（同一属的多个种）
      3. P 本身像个拉丁属名（首字母大写、长度合理）

    为什么要"最短"?
      "Acanthaspiscinctic" 的候选前缀有 Acant / Acanth / ... / Acanthaspis。
      Acant 留下的 "haspiscinctic" 不像个种加词（词尾不对），
      而 Acanthaspis 留下的 "cinctic" 像 —— 所以正确答案是 Acanthaspis。

    举例:
      "Acanthaspiscinctic" "Acanthaspisvagellata"
        P="Acanthaspis" -> 剩余 "cinctic"/"vagellata" ✓
        P="Acant"      -> 剩余 "haspiscinctic" ✗ (词尾不像种加词)
      => 属名 = Acanthaspis

    返回 (恢复的属名集合, 统计信息)
    """
    # 连写串（不含空格的才是连写形态）
    joined = [s for s in all_strings if " " not in s]
    joined = [re.sub(r"[^A-Za-z\-]", "", s) for s in joined]
    joined = [s for s in joined if len(s) >= 8]

    # 候选前缀：所有串的前缀集合
    cand = set()
    for s in joined:
        for L in range(5, min(len(s), 17) + 1):
            cand.add(s[:L])

    # 核心信号：**公共前缀 + 全组自洽**
    #   真属名被同属的多个种共享，因此 "至少 min_count 个串的最长公共前缀"
    #   就是属名。
    #     Aclerisfimbriana + Aclerisulmicola -> 公共前缀 "Acleris" ✓
    #     Acronictahercules + Acronictaintermedia + ... -> "Acronicta" ✓
    #     Cinarabungeanae + Cinarapinihabitans -> "Cinara" ✓
    #
    # 关键约束：**前缀必须对组内所有成员都自洽**
    #   若 P="Calli"，组里会有 "Calliptamusabbreviatus"，
    #   去掉 "Calli" 后是 "ptamusabbreviatus" —— 不是种加词，
    #   说明这串属于另一个属（Calliptamus）。
    #   所以 "Calli" 不是真属名，必须丢弃。

    # 统计每个前缀被多少个串共享
    cover = {}
    for P in cand:
        n = sum(1 for s in joined if s.startswith(P))
        if n >= min_count:
            cover[P] = n

    # 全组自洽校验：组内每个串去掉 P 后都必须像个种加词
    valid_prefix = set()
    for P, n in cover.items():
        ok = True
        for s in joined:
            if not s.startswith(P):
                continue
            if not _plausible_epithet(s[len(P):]):
                ok = False
                break
        if ok:
            valid_prefix.add(P)

    # 对每个串，选能解释它的**最长**有效前缀
    best_for = {}
    for s in joined:
        cs = [P for P in valid_prefix
              if s.startswith(P) and _plausible_epithet(s[len(P):])]
        if not cs:
            continue
        best = max(cs, key=lambda p: (len(p), p))
        best_for.setdefault(best, []).append(s)

    recovered = set()
    for P, expl in best_for.items():
        if len(expl) < min_count:
            continue
        # 属名形态
        if not re.match(r"^[A-Z][a-z]{4,15}$", P):
            continue
        recovered.add(P)

    # 剔除被更长属名包含的短属名（Acler vs Acleris）
    final = set()
    for P in recovered:
        if any(Q != P and Q.startswith(P) for Q in recovered):
            continue
        final.add(P)

    # 若某个"干净属名"（来自规范双名法）以某个反推属名为前缀，
    # 说明反推切短了 —— 优先信干净属名。
    #   反推出 "Agrot"，但干净属名里有 "Agrotis" -> 用 Agrotis
    for P in list(final):
        if any(Q != P and Q.startswith(P) for Q in clean_genera):
            final.discard(P)

    stats = {
        "joined_strings": len(joined),
        "prefix_candidates": len(cand),
        "recovered": len(final),
        "clean": len(clean_genera),
    }
    return final, stats


def main():
    ap = argparse.ArgumentParser(
        description="从图鉴索引页反推权威属名词表")
    ap.add_argument("--pdf", required=True)
    ap.add_argument("--pages", default="13-30",
                    help="物种索引页范围（属名在这里最密集）")
    ap.add_argument("--out", default=os.path.join(ROOT, "db", "taxonomy_skeleton.json"))
    ap.add_argument("--min-count", type=int, default=2,
                    help="一个前缀至少要解释这么多个种才算属名")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    lo, hi = args.pages.split("-")
    print(f"扫描索引页 {lo}-{hi} …")
    all_strings, clean_genera = collect_joined_strings(
        args.pdf, (int(lo), int(hi)), verbose=args.verbose)

    recovered, stats = recover_genera(all_strings, clean_genera,
                                     min_count=args.min_count)
    print(f"\n连写串 {stats['joined_strings']} 条")
    print(f"前缀候选 {stats['prefix_candidates']} 个")
    print(f"反推出属名 {stats['recovered']} 个")
    print(f"规范双名法里的属名 {stats['clean']} 个")

    # 过滤可疑的"干净属名"（连写串被误切成属名的情况）
    clean_filtered = _filter_clean_genera(clean_genera, all_strings)
    dropped = len(clean_genera) - len(clean_filtered)
    print(f"过滤可疑属名 {dropped} 个")

    # 合并后做一次全局"前缀去截断"：
    # 若 A 是 B 的真前缀（且 A 更短），说明 A 是切短的版本，保留 B。
    #   反推的 "Acanth" vs 干净的 "Acanthaspis" -> 留 Acanthaspis
    #   反推的 "Calli"   vs 干净的 "Calliptamus" -> 留 Calliptamus
    merged = clean_filtered | recovered
    short_versions = set()
    for a in merged:
        for b in merged:
            if a != b and b.startswith(a) and len(b) > len(a):
                short_versions.add(a)
                break
    genera = sorted(merged - short_versions)
    if short_versions:
        print(f"剔除截断属名 {len(short_versions)} 个: "
              f"{', '.join(sorted(short_versions)[:8])}")

    # 合并进已有的骨架文件（保留 orders/families）
    out = args.out
    sk = {}
    if os.path.exists(out):
        try:
            with open(out, "r", encoding="utf-8") as f:
                sk = json.load(f)
        except Exception:
            sk = {}
    old_genera = set(sk.get("genera", []))
    sk["genera"] = sorted(genera)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(sk, f, ensure_ascii=False, indent=2)

    print(f"\n属名总数 {len(genera)}（原有 {len(old_genera)}）-> {out}")
    print("样例:", ", ".join(genera[:20]))
    print("\n含 Calliptamus:", "Calliptamus" in genera)
    print("含 Aiolopus:", "Aiolopus" in genera)
    print("含 Cinara:", "Cinara" in genera)


if __name__ == "__main__":
    main()
