"""
博物学家 · 一键全量建库
======================
按顺序处理多本图鉴：先解析目录页建立分类骨架，再逐本建库。

用法:
    python tools/build_all.py                  # 处理配置中的全部图鉴
    python tools/build_all.py --only wangjiayuan
"""
import os
import sys
import json
import time
import argparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import process_book as PB
import parse_toc as TOC

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

EBOOK = r"D:\BaiduSyncdisk\电子书"

# 已知的图鉴清单
BOOKS = [
    {
        "key": "wangjiayuan",
        "file": "王家园昆虫_14104989、编号273178.pdf",
        "book": "王家园昆虫",
        "authors": "虞国跃, 王合, 冯术快",
        "year": 2017,
        "toc_pages": "10-19",
        "note": "北京王家园昆虫图谱，1062种，15目203科",
    },
    {
        "key": "daguowei",
        "file": "692 中国昆虫生态大图鉴 张巍巍主编.pdf",
        "book": "中国昆虫生态大图鉴",
        "authors": "张巍巍 主编",
        "year": 2017,
        "toc_pages": None,
        "note": "中国生态昆虫彩色图鉴，714页",
    },
    {
        "key": "hunjie",
        "file": "0032-中国蝴蝶生活史图鉴.pdf",
        "book": "中国蝴蝶生活史图鉴",
        "authors": None,
        "year": None,
        "toc_pages": None,
        "note": "蝴蝶生活史，612页",
    },
]


def find_pdf(fname):
    p = os.path.join(EBOOK, fname)
    if os.path.exists(p):
        return p
    # 允许部分文件名匹配
    for f in os.listdir(EBOOK):
        if fname[:12] in f and f.lower().endswith(".pdf"):
            return os.path.join(EBOOK, f)
    return None


def build_toc(pdf_path, pages_range, book_key):
    """解析目录页，合并进分类骨架"""
    out = os.path.join(ROOT, "db", "taxonomy_skeleton.json")
    if os.path.exists(out):
        with open(out, "r", encoding="utf-8") as f:
            sk = json.load(f)
    else:
        sk = {"orders": [], "families": [], "genera": []}

    if pages_range:
        print(f"[{book_key}] 解析目录页 {pages_range} ...")
        res = TOC.extract_from_pdf(pdf_path, tuple(map(int, pages_range.split("-"))))
        # 合并属名
        sk["genera"] = sorted(set(sk.get("genera", [])) | set(res["genera"]))
        # 合并目/科（按拉丁名去重）
        seen_o = {o.get("latin") for o in sk.get("orders", [])}
        for o in res["orders"]:
            if o.get("latin") not in seen_o:
                sk["orders"].append(o)
                seen_o.add(o.get("latin"))
        seen_f = {f.get("latin") for f in sk.get("families", [])}
        for fam in res["families"]:
            if fam.get("latin") not in seen_f:
                sk["families"].append(fam)
                seen_f.add(fam.get("latin"))

        with open(out, "w", encoding="utf-8") as f:
            json.dump(sk, f, ensure_ascii=False, indent=2)
        print(f"[{book_key}] 累计 属 {len(sk['genera'])} / 目 {len(sk['orders'])} / 科 {len(sk['families'])}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", help="只处理指定 key")
    ap.add_argument("--pages", help="限制页数，如 20-30（调试）")
    ap.add_argument("--no-toc", action="store_true")
    args = ap.parse_args()

    for b in BOOKS:
        if args.only and b["key"] != args.only:
            continue
        pdf = find_pdf(b["file"])
        if not pdf:
            print(f"[{b['key']}] 跳过：找不到 {b['file']}")
            continue

        if not args.no_toc and b.get("toc_pages"):
            build_toc(pdf, b["toc_pages"], b["key"])

        print(f"\n[{b['key']}] 建库 {b['book']} ...")
        t = time.time()
        PB.process_book(pdf, b["book"], authors=b.get("authors"),
                        year=b.get("year"), pages=args.pages)
        print(f"[{b['key']}] 用时 {time.time()-t:.0f}s\n")


if __name__ == "__main__":
    main()
