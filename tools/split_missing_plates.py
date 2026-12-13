"""
博物学家 · 补充切分图版页
========================
之前的切分只覆盖了 233 页（assets/figures 里有的），
剩下的正文页没切，所以那些种的照片拿不到。

本工具：把「还没有切图」的正文页补切一遍，
然后重跑 relink_figures.py 就能把更多种链接到照片。

注意
----
正文页的版式是「左栏正文 + 右栏照片」，
所以每页的网格不是 2xN 的图版，而是「2 列 x N 行」——
正好 detect_grid 能探出来（栏缝是整版贯穿的）。
右列格子里是照片，左列格子里是正文。

用法
----
    python tools/split_missing_plates.py            # 预览
    python tools/split_missing_plates.py --apply    # 实际切分
"""
import os
import re
import io
import sys
import json
import glob
import shutil
import sqlite3
import argparse
import collections

import numpy as np
from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.stdout.reconfigure(encoding="utf-8")

DB = os.path.join(ROOT, "db", "naturalist.db")
WORK = os.path.join(ROOT, "work")
FIGDIR = os.path.join(ROOT, "assets", "figures")
PLATEDIR = os.path.join(ROOT, "assets", "plates")


def existing_cuts():
    pat = re.compile(r"^(book_[0-9a-f]+)_p(\d+)_c(\d+)\.jpg$")
    out = collections.defaultdict(set)
    for f in os.listdir(FIGDIR):
        m = pat.match(f)
        if m:
            out[(m.group(1), int(m.group(2)))].add(int(m.group(3)))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--book", default="")
    args = ap.parse_args()

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    books = {r["title"]: dict(r) for r in conn.execute(
        "SELECT id,title,slug FROM books")}
    if args.book:
        books = {k: v for k, v in books.items() if k == args.book}

    cuts = existing_cuts()

    # 目标页：有 images 指向 plates 路径、且该页还没有切图
    targets = []
    seen = set()
    for r in conn.execute(
            """SELECT p.id,p.plate_no,p.book_page,p.source_book FROM plates p
               JOIN images i ON i.plate_id=p.id
               WHERE i.file_path LIKE '%/plates/%'
               GROUP BY p.id ORDER BY p.book_page"""):
        if r["book_page"] in seen:
            continue
        seen.add(r["book_page"])
        targets.append((r["id"], r["plate_no"], r["book_page"],
                        r["source_book"]))
    print("待处理页: %d" % len(targets))

    from plate_split import detect_grid, split_plate

    done = 0
    plan = []
    for pid, pno, page_no, src_book in targets:
        slug = books.get(src_book, {}).get("slug")
        if not slug:
            continue
        if (slug, page_no) in cuts:
            continue
        plan.append((pid, pno, page_no, slug))

    if args.limit:
        plan = plan[:args.limit]
    print("需要切分的页: %d" % len(plan))

    for pid, pno, page_no, slug in plan:
        page_img = os.path.join(WORK, "p%04d.jpg" % page_no)
        try:
            with Image.open(page_img) as im:
                arr = np.array(im.convert("L"))
                cols, rows = detect_grid(arr)
                im2 = im.convert("RGB")
        except Exception:
            continue
        if not cols or not rows:
            continue
        if args.apply:
            cells = split_plate(im2, FIGDIR, slug, page_no, cols, rows)
            done += 1
            print("   页%-5d %s 网格 %dx%d 切出 %d 张"
                  % (page_no, slug, cols, rows, len(cells)))
        else:
            print("   页%-5d %s 网格 %dx%d" % (page_no, slug, cols, rows))

    print()
    print("已切分: %d 页" % done)
    if not args.apply:
        print("预览模式（--apply 实际切分）")
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
