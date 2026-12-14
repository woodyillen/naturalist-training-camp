"""
博物学家 · 目录/索引页解析
==========================
图鉴前部的「目录 + 分类索引」页提供了全书的分类学骨架：

    8.缨翅目Thysanoptera
    9.半翅目Hemiptera
    黑圆角蝉Gargaragenistae（Fabricius,1775)

从中可提取：
    - 目 / 科 层级标题（含拉丁名）
    - 属名词表（拉丁属名）—— 用于切分 OCR 连写的双名法
    - 物种 -> 目/科 的归属

用法:
    python tools/parse_toc.py --pdf "...pdf" --pages 10-18
"""
import os
import re
import sys
import json
import argparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pymupdf
import ocr_engine
import parse_entries as PE

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 目级标题: "8.缨翅目Thysanoptera" / "半翅目 Hemiptera"
RE_ORDER = re.compile(
    r"(?:(\d{1,2})[.、]\s*)?([\u4e00-\u9fa5]{2,6}目)\s*([A-Z][a-zA-Z]{4,30})?"
)
# 科级标题: 科名 + 拉丁名，如 "叶甲科Chrysomelidae"
RE_FAMILY = re.compile(
    r"([\u4e00-\u9fa5]{2,6}科)\s*([A-Z][a-zA-Z]{4,30})?"
)


def parse_toc_page(lines):
    """
    从目录页的行中提取分类标题与属名。
    返回 {"orders": [...], "families": [...], "genera": [...]}
    """
    orders, families, genera = [], [], []
    joined = []          # 连写的拉丁串（属名+种加词），用于反推属名

    for ln in lines:
        joined_text = PE._clean(" ".join(d["text"] for d in ln))
        if not joined_text:
            continue

        # 目级
        om = RE_ORDER.search(joined_text)
        if om and om.group(3):  # 有拉丁名才是真标题
            orders.append({
                "no": om.group(1),
                "zh": om.group(2),
                "latin": om.group(3),
                "raw": joined_text,
            })
            continue

        # 科级
        fm = RE_FAMILY.search(joined_text)
        if fm and fm.group(2):
            families.append({
                "zh": fm.group(1),
                "latin": fm.group(2),
                "raw": joined_text,
            })
            continue

        # 其余按条目解析，收集属名
        for e in PE.parse_page_lines([ln]):
            lat = (e.get("latin") or "").strip()
            if not lat:
                continue
            # 已经是规范双名法：取属名
            if " " in lat:
                g = lat.split(" ")[0]
                if re.match(r"^[A-Z][a-z]{2,19}$", g):
                    genera.append(g)
            elif re.match(r"^[A-Z][a-z]{2,19}$", lat):
                # 单个拉丁词：属级条目
                genera.append(lat)
            else:
                # 连写的"属名+种加词"（如 "Aiolopustamu"）——
                # 直接当属名会引入垃圾，收集起来靠前缀频次还原。
                joined.append(lat)

    return {
        "orders": orders,
        "families": families,
        "genera": sorted(set(genera)),
        "joined": joined,
    }

    return {
        "orders": orders,
        "families": families,
        "genera": sorted(set(genera)),
    }


def extract_from_pdf(pdf_path, page_range, dpi=150, verbose=False):
    """扫描指定页范围，汇总分类骨架"""
    doc = pymupdf.open(pdf_path)
    lo, hi = page_range
    lo, hi = max(1, lo), min(hi, doc.page_count)

    os.makedirs(os.path.join(ROOT, "work"), exist_ok=True)
    all_orders, all_families, all_genera = [], [], set()
    all_joined = []          # 连写的拉丁串，用来反推属名

    for pno in range(lo, hi + 1):
        tmp = os.path.join(ROOT, "work", f"toc_{pno:04d}.jpg")
        if not os.path.exists(tmp):
            pix = doc[pno - 1].get_pixmap(dpi=dpi)
            pix.save(tmp)

        items = ocr_engine.ocr_page(tmp, min_conf=0.5)
        lines = ocr_engine.cluster_lines(items)
        res = parse_toc_page(lines)

        all_orders.extend(res["orders"])
        all_families.extend(res["families"])
        all_genera.update(res["genera"])
        all_joined.extend(res.get("joined", []))

        if verbose:
            print(f"p{pno}: orders={len(res['orders'])} "
                  f"families={len(res['families'])} genera={len(res['genera'])}")

    # 用前缀频次从连写串里反推属名。
    # 目录页同一属的多个种会共享前缀，频次最高的那个前缀就是属名。
    if all_joined:
        import split_latin as SL
        idx = SL.build_prefix_index(all_joined, min_count=2)
        # 只取能被 >=2 个串解释、且本身像属名的前缀
        for p, expl in idx.items():
            if len(expl) < 2:
                continue
            if not re.match(r"^[A-Z][a-z]{3,15}$", p):
                continue
            all_genera.add(p)
        if verbose:
            print(f"  连写串反推出属名 {len(idx)} 个候选")

    doc.close()
    return {
        "orders": all_orders,
        "families": all_families,
        "genera": sorted(all_genera),
    }


def main():
    ap = argparse.ArgumentParser(description="解析图鉴目录页，提取目/科/属骨架")
    ap.add_argument("--pdf", required=True)
    ap.add_argument("--pages", default="10-18")
    ap.add_argument("--out", default=os.path.join(ROOT, "db", "taxonomy_skeleton.json"))
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    lo, hi = args.pages.split("-")
    res = extract_from_pdf(args.pdf, (int(lo), int(hi)), verbose=args.verbose)

    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=2)

    print(f"\n目: {len(res['orders'])}  科: {len(res['families'])}  属: {len(res['genera'])}")
    print(f"-> {args.out}")
    print("\n属名样例:", ", ".join(res["genera"][:25]))
    print("\n目:")
    for o in res["orders"]:
        print(f"  {o['no'] or '?':>3} {o['zh']:8} {o['latin']}")


if __name__ == "__main__":
    main()
