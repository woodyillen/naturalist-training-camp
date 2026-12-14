"""
博物学家 · 按正文页切分照片
============================

背景
----
之前只切了 233 页。剩下的正文页（p0049 起，每页 2-4 个物种）
没切，所以它们的照片拿不到。

版式
----
正文页是「左栏正文 + 右栏照片」，栏缝贯穿整版，
detect_grid 能探出 2 列 x N 行。
右列格 = 照片，左列格 = 正文。

策略
----
1. 找出**所有**正文页（不含索引页 p0001-p0033）
2. 对还没切过的页做 detect_grid + split_plate
3. 同时登记 plate_regions（切分格子 -> 归一化坐标）

判别索引页
----------
索引页的特征：
  - 右栏是**数字**（图号列），不是照片
  - 整页几乎无彩色
用「彩色比」判定：彩色比 < 0.03 => 索引/文字页，不切。

用法
----
    python tools/split_body_plates.py            # 预览
    python tools/split_body_plates.py --apply    # 实际切分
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

# 彩色比低于此值 => 文字/索引页，没有照片
TEXT_PAGE_COLOR = 0.03


def existing_cuts():
    pat = re.compile(r"^(book_[0-9a-f]+)_p(\d+)_c(\d+)\.jpg$")
    out = collections.defaultdict(set)
    for f in os.listdir(FIGDIR):
        m = pat.match(f)
        if m:
            out[(m.group(1), int(m.group(2)))].add(int(m.group(3)))
    return out


def color_ratio(path):
    with Image.open(path) as im:
        a = np.asarray(im.convert("RGB")).astype(np.int16)
    sat = a.max(axis=2) - a.min(axis=2)
    return float((sat > 40).mean())


def fallback_grid(arr):
    """
    网格探测失败时的退化方案。

    正文页版式固定：左栏正文 + 右栏照片，两列。
    行数用行方向的空白通道推断。

    返回 (cols, rows)，cols 固定为 2。
    """
    from plate_split import _row_profile, _gutter_segments

    h, w = arr.shape[:2]
    rowp = _row_profile(arr)
    mgy = max(8, int(h * 0.010))
    rs = _gutter_segments(rowp, mgy, int(h * 0.04))
    if not (2 <= len(rs) <= 6):
        return (0, 0)
    return (2, len(rs))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--book", default="")
    ap.add_argument("--start", type=int, default=34, help="从第几页开始")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    books = {r["title"]: dict(r) for r in conn.execute(
        "SELECT id,title,slug FROM books")}
    cuts = existing_cuts()

    # 王家园昆虫的页图在 work/pNNNN.jpg
    page_imgs = sorted(glob.glob(os.path.join(WORK, "p*.jpg")))
    page_imgs = [p for p in page_imgs
                 if re.match(r"p\d+\.jpg$", os.path.basename(p))]
    print("可用页图: %d" % len(page_imgs))

    # 目标书：只处理实际有 images 的书
    src_books = [r["source_book"] for r in conn.execute(
        """SELECT DISTINCT p.source_book FROM plates p
           JOIN images i ON i.plate_id=p.id""")]
    if args.book:
        src_books = [args.book]
    print("目标书:", src_books)

    plan = []
    for src in src_books:
        slug = books.get(src, {}).get("slug")
        if not slug:
            continue
        # 只处理该书 plates 表里出现过的页（而不是全书页图）
        page_nos = [r["book_page"] for r in conn.execute(
            "SELECT DISTINCT book_page FROM plates WHERE source_book=? "
            "ORDER BY book_page", (src,))]
        for pno in page_nos:
            if pno < args.start:
                continue
            if (slug, pno) in cuts:
                continue
            pi = os.path.join(WORK, "p%04d.jpg" % pno)
            if not os.path.exists(pi):
                continue
            plan.append((slug, pno, pi))

    if args.limit:
        plan = plan[:args.limit]
    print("待切页: %d" % len(plan))

    from plate_split import detect_grid, split_plate

    ok = 0
    skipped_text = 0
    skipped_grid = 0
    new_cuts = 0
    for slug, pno, pi in plan:
        try:
            cr = color_ratio(pi)
        except Exception:
            continue
        if cr < TEXT_PAGE_COLOR:
            skipped_text += 1
            continue
        try:
            with Image.open(pi) as im:
                arr = np.array(im.convert("L"))
                cols, rows = detect_grid(arr)
                rgb = im.convert("RGB")
        except Exception:
            continue
        if not cols or not rows:
            # 退化：正文页的固定版式是「左栏正文 + 右栏照片」，
            # 栏缝常因正文栏位不整齐而探不出来（列段=1）。
            # 这种页用固定的 2 列 x N 行，N 由行段探测给出。
            cols, rows = fallback_grid(arr)
            if not cols or not rows:
                skipped_grid += 1
                continue
        if args.apply:
            cells = split_plate(rgb, FIGDIR, slug, pno, cols, rows)
            new_cuts += len(cells)
            ok += 1
            print("   页%-5d %s 网格 %dx%d -> %d 张 (彩色 %.2f)"
                  % (pno, slug, cols, rows, len(cells), cr))
        else:
            print("   页%-5d %s 网格 %dx%d (彩色 %.2f)"
                  % (pno, slug, cols, rows, cr))

    print()
    print("已切页: %d，新增切图: %d 张" % (ok, new_cuts))
    print("跳过：文字页 %d，网格探测失败 %d" % (skipped_text, skipped_grid))
    if not args.apply:
        print("预览模式（--apply 实际切分）")
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
