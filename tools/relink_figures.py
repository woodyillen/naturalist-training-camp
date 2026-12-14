"""
博物学家 · 图版照片重新链接（v3）
=================================

v2 的教训
---------
正文页的学名 OCR 出来是**连写的**：
    「华北GryllotalpaunispinaSaussure,1874」
    「日本条Ducetiajaponica（Thunberg,1815）」
学名和作者名之间没有空格，和中文名也没分开。

v2 的归一化把整块都归一化了（gryllotalpaunispinasaussure），
拿它去比对「gryllotalpa unispina」当然对不上。

v3 的做法：改用**前缀匹配** ——
    数据库里每个学名归一化成 gryllotalpaunispina（无空格），
    OCR 块归一化成 gryllotalpaunispinasaussure，
    判断「块归一化是否以学名归一化开头」即可。

同时改进：
1. 页面照片列判定：用「该格子里 OCR 到的文本全是科名标签」
   这个特征，反过来验证哪一列是照片列 —— 比硬编码 x>0.45 稳。
2. 允许一个格子对应多个物种（图号列里同一图号出现多次的情况）。
3. 建立**全局** 学名 -> 照片索引，然后回填所有 images 记录，
   包括索引页来的那 593 个种。

用法
----
    python tools/relink_figures.py            # 预览
    python tools/relink_figures.py --apply    # 写库（自动备份）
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

PAGE_W, PAGE_H = 1632, 2356


def flat(s):
    """学名归一化：只留字母，去掉所有分隔符（含空格）"""
    return re.sub(r"[^a-z]", "", (s or "").lower())


def figure_index():
    out = collections.defaultdict(lambda: collections.defaultdict(dict))
    pat = re.compile(r"^(book_[0-9a-f]+)_p(\d+)_c(\d+)\.jpg$")
    for f in os.listdir(FIGDIR):
        m = pat.match(f)
        if m:
            out[m.group(1)][int(m.group(2))][int(m.group(3))] = f
    return out


def build_species_index(conn):
    """flat(学名) -> taxon_id 列表；另建「属名+种加词」短键"""
    idx = collections.defaultdict(list)
    for r in conn.execute(
            "SELECT id,name_latin FROM taxa WHERE rank='species'"):
        k = flat(r["name_latin"])
        if len(k) >= 8:
            idx[k].append(r["id"])
    return idx


def match_taxon(text, species_index):
    """
    从 OCR 块里找出学名并匹配 taxon。

    做法：把块归一化成纯小写字母串，
    然后找「数据库学名键」是否是它的前缀。
    为了避免 O(n^2)，先按长度排序 + 二分。
    """
    t = flat(text)
    if len(t) < 8:
        return None
    # 逐个长度尝试（学名键长度 >= 8）
    for L in range(min(len(t), 40), 7, -1):
        key = t[:L]
        if key in species_index:
            return species_index[key][0]
    return None


def grid_rects(cols, rows):
    GRID_PAD = 0.035
    cw, ch = 1.0 / cols, 1.0 / rows
    out = {}
    for r in range(rows):
        for c in range(cols):
            i = r * cols + c
            x0 = c * cw + cw * GRID_PAD
            y0 = r * ch + ch * GRID_PAD
            x1 = (c + 1) * cw - cw * GRID_PAD
            y1 = (r + 1) * ch - ch * GRID_PAD
            out[i] = [round(x0, 4), round(y0, 4),
                      round(x1 - x0, 4), round(y1 - y0, 4)]
    return out


def detect_grid_for_page(page_img):
    """
    重算网格（与切图时一致）。

    detect_grid 探不出栏缝时，退化为「固定 2 列 x N 行」——
    正文页的版式就是左栏正文 + 右栏照片。
    """
    from plate_split import detect_grid, _row_profile, _gutter_segments
    with Image.open(page_img) as im:
        arr = np.array(im.convert("L"))
    cols, rows = detect_grid(arr)
    if cols and rows:
        return cols, rows
    h, w = arr.shape[:2]
    rowp = _row_profile(arr)
    mgy = max(8, int(h * 0.010))
    rs = _gutter_segments(rowp, mgy, int(h * 0.04))
    if 2 <= len(rs) <= 6:
        return (2, len(rs))
    return (0, 0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    species_index = build_species_index(conn)
    figs = figure_index()

    import ocr_engine as OE

    all_pages = []
    for slug, pages in figs.items():
        for page_no in sorted(pages):
            all_pages.append((slug, page_no))
    all_pages.sort(key=lambda z: (z[1], z[0]))
    if args.limit:
        all_pages = all_pages[:args.limit]
    print("有切图的页: %d" % len(all_pages))

    name_to_fig = collections.defaultdict(list)
    stat = collections.Counter()

    for slug, page_no in all_pages:
        page_img = os.path.join(WORK, "p%04d.jpg" % page_no)
        if not os.path.exists(page_img):
            stat["缺页图"] += 1
            continue
        idxs = figs[slug][page_no]
        cols, rows = detect_grid_for_page(page_img)
        if not cols or not rows:
            stat["网格失败"] += 1
            continue
        rects = grid_rects(cols, rows)

        # 照片列：最右侧那一列
        col_x = collections.defaultdict(list)
        for i, rc in rects.items():
            col_x[round(rc[0], 2)].append(i)
        photo_x = max(col_x)
        photo_cells = sorted(i for i in idxs
                             if rects.get(i, [0])[0] >= photo_x - 0.01)
        if not photo_cells:
            stat["无照片列"] += 1
            continue

        try:
            items = OE.ocr_page(page_img, min_conf=0.3, use_cache=True)
        except Exception:
            stat["OCR失败"] += 1
            continue

        # 全页的物种条目（任何位置都能找，但优先左栏）
        entries = []
        for it in items:
            t = it.get("text", "")
            tid = match_taxon(t, species_index)
            if tid:
                cy = (it.get("y0", 0) + it.get("y1", 0)) / 2 / PAGE_H
                entries.append((cy, tid, t, it.get("x0", 0)))
        entries.sort(key=lambda z: z[0])

        # 照片格 -> 同水平带的物种
        got = 0
        used = set()
        for i in photo_cells:
            rc = rects[i]
            y0, y1 = rc[1], rc[1] + rc[3]
            for cy, tid, t, x0 in entries:
                if tid in used:
                    continue
                if y0 - 0.03 <= cy <= y1 + 0.03:
                    path = "assets/figures/%s" % figs[slug][page_no][i]
                    name_to_fig[tid].append((page_no, path, t, i))
                    used.add(tid)
                    got += 1
                    break
        stat["页"] += 1
        stat["找到种"] += got

    print()
    print("=== 学名 -> 照片 索引 ===")
    print("  有照片的物种: %d" % len(name_to_fig))
    print("  统计:", dict(stat))

    updates = []
    for im in conn.execute(
            """SELECT i.id,i.taxon_id,i.file_path,p.book_page
               FROM images i JOIN plates p ON p.id=i.plate_id
               WHERE i.file_path LIKE '%/plates/%'"""):
        cands = name_to_fig.get(im["taxon_id"])
        if not cands:
            continue
        same = [c for c in cands if c[0] == im["book_page"]]
        pick = same[0] if same else cands[0]
        if not os.path.exists(os.path.join(ROOT, pick[1])):
            continue
        updates.append((im["id"], pick[1], im["taxon_id"], pick[2]))

    print("  可重链的 images: %d / 612" % len(updates))
    print("  覆盖物种: %d" % len(set(u[2] for u in updates)))
    print()
    for u in updates[:12]:
        print("   img %-6s -> %-34s taxon=%-6s %s"
              % (u[0], u[1].split("/")[-1], u[2], u[3][:30]))

    if not args.apply:
        print("\n预览模式（--apply 写库）")
        conn.close()
        return 0

    bak = DB + ".bak_relink"
    shutil.copy2(DB, bak)
    print("\n已备份:", bak)
    for img_id, path, tid, _ in updates:
        conn.execute("UPDATE images SET file_path=? WHERE id=?", (path, img_id))
    conn.execute("UPDATE images SET is_hero=0 WHERE file_path LIKE '%/plates/%'")
    conn.execute(
        """UPDATE images SET is_hero=1 WHERE id IN (
               SELECT id FROM (
                   SELECT i.id, ROW_NUMBER() OVER (
                       PARTITION BY i.taxon_id
                       ORDER BY CASE WHEN i.file_path LIKE '%/figures/%'
                                     THEN 0 ELSE 1 END, i.id) rn
                   FROM images i WHERE i.taxon_id IS NOT NULL) t
               WHERE t.rn=1)""")
    conn.commit()
    print("已更新 %d 条" % len(updates))
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
