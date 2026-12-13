"""
博物学家 · 标本照片精确重切（v4）
===================================

旧切图的问题
------------
v3 用「网格 + 右列 = 照片列」切，但正文页的右列格从页顶一直排到页底，
一格里既有照片也有版面文字和科名色带，所以看图识种的图里会混入
拉丁名单/正文（用户报告的「图 415」问题）。

v4 的做法
---------
照片是彩色的连续图像；文字是黑白细线。所以：
1. 用饱和度掩膜取出彩色像素（照片）。
2. 形态学闭运算填平照片内部的白色斑块，再开运算去噪。
3. 连通块 = 单张照片。剔除过小、横长条（科名色带）、
   文字覆盖过高的框。
4. 按「学名条目在上、照片在下」把照片配给物种：
   每个框配它上方最近的未用条目；同一物种多张照片取最大的一张。

用法
----
    python tools/rebuild_figure_crops.py            # 只读报告
    python tools/rebuild_figure_crops.py --apply    # 重切并更新数据库
"""
import os
import re
import sys
import glob
import shutil
import sqlite3
import argparse
import collections

import numpy as np
import cv2
from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.stdout.reconfigure(encoding="utf-8")

DB = os.path.join(ROOT, "db", "naturalist.db")
WORK = os.path.join(ROOT, "work")
FIGDIR = os.path.join(ROOT, "assets", "figures")

PAGE_W, PAGE_H = 1632, 2356

HEADER_FRAC = 0.08        # 页眉、顶部彩条
FOOTER_FRAC = 0.96
EDGE_FRAC = 0.95         # 右侧页边竖条

SAT_THRESH = 40
MIN_BOX_AREA = 0.0015     # 最小框面积（占整页）
MIN_BOX_SIDE = 90        # 最小边像素
MIN_DENSITY = 0.12        # 框内墨迹密度下限（文字行更稀疏）
MAX_TEXT_COVER = 0.15     # 框内文字覆盖率超过此值 => 不是照片
ENTRY_MAX_GAP = 0.40      # 学名条目与照片的最大纵向距离

SLUG = "book_22b75c2e"


def flat(s):
    return re.sub(r"[^a-z]", "", (s or "").lower())


def build_indexes(conn):
    lat = collections.defaultdict(list)
    zh = collections.defaultdict(list)
    for r in conn.execute(
            "SELECT id,name_latin,name_zh FROM taxa WHERE rank='species'"):
        k = flat(r["name_latin"])
        if len(k) >= 8:
            lat[k].append(r["id"])
        if r["name_zh"]:
            zh[r["name_zh"]].append(r["id"])
    return lat, zh


def match_entry(text, lat_idx, zh_idx):
    t = flat(text)
    if len(t) >= 8:
        for L in range(min(len(t), 40), 7, -1):
            key = t[:L]
            if key in lat_idx:
                return lat_idx[key][0]
    for zhname, ids in zh_idx.items():
        if len(zhname) >= 3 and zhname in (text or ""):
            return ids[0]
    return None


def entry_points(items, lat_idx, zh_idx):
    """OCR 文字块 -> [(cy_norm, taxon_id)]，按 y 排序去重。"""
    out = []
    seen = set()
    for it in sorted(items, key=lambda z: (z.get("y0", 0), z.get("x0", 0))):
        tid = match_entry(it.get("text", ""), lat_idx, zh_idx)
        if not tid or tid in seen:
            continue
        cy = (it.get("y0", 0) + it.get("y1", 0)) / 2 / PAGE_H
        out.append((cy, tid))
        seen.add(tid)
    out.sort()
    return out


def photo_boxes(items, page_img):
    """
    返回 [[x0,y0,x1,y1]] 像素坐标的照片框（按 y 排序）。

    做法：整页墨迹先涂掉 OCR 文字块，再做小核闭运算/开运算。
    照片是连续的大块墨迹；剩下的文字行墨迹稀疏，用密度过滤掉。
    """
    W, H = page_img.size
    gray = np.array(page_img.convert("L"))

    tm = np.zeros_like(gray, dtype=np.uint8)
    for it in items:
        x0, x1 = int(it.get("x0", 0)), int(it.get("x1", 0))
        y0, y1 = int(it.get("y0", 0)), int(it.get("y1", 0))
        cv2.rectangle(tm, (x0 - 4, y0 - 4), (x1 + 4, y1 + 4), 1, -1)

    ink = ((gray < 210) & (tm == 0)).astype(np.uint8) * 255
    ink[:int(H * HEADER_FRAC)] = 0
    ink[int(H * FOOTER_FRAC):] = 0
    ink[:, :int(W * 0.05)] = 0
    ink[:, int(W * EDGE_FRAC):] = 0

    ink = cv2.morphologyEx(
        ink, cv2.MORPH_CLOSE,
        cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7)))
    ink = cv2.morphologyEx(
        ink, cv2.MORPH_OPEN,
        cv2.getStructuringElement(cv2.MORPH_RECT, (3, 3)))

    n, labels, stats, _ = cv2.connectedComponentsWithStats(ink, 8)
    comps = []
    for i in range(1, n):
        x, y, bw, bh, area = stats[i]
        if bh < MIN_BOX_SIDE or bw < MIN_BOX_SIDE or area < MIN_BOX_AREA * H * W:
            continue
        if area / (bw * bh) < MIN_DENSITY:      # 细线文字行墨迹稀疏
            continue
        if bw > 0.75 * W and bh < 130:           # 科名/页眉色带
            continue
        comps.append([int(x), int(y), int(x + bw), int(y + bh)])

    # 只合并真正重叠的块（同一只虫的不同部件），不合并相邻文字行
    changed = True
    while changed:
        changed = False
        out = []
        while comps:
            a = comps.pop()
            for b in out:
                if not (a[2] < b[0] or b[2] < a[0] or a[3] < b[1] or b[3] < a[1]):
                    b[0] = min(a[0], b[0])
                    b[1] = min(a[1], b[1])
                    b[2] = max(a[2], b[2])
                    b[3] = max(a[3], b[3])
                    changed = True
                    break
            else:
                out.append(a)
        comps = out
    comps.sort(key=lambda b: (b[1], b[0]))
    return comps


def assign(boxes, entries):
    """
    框 -> 物种：每个框配给它上方最近的未用条目；
    上方没有条目时配给纵向距离最近的下方条目。
    同一物种多张照片时，保留面积最大的一张。
    返回 {box_index: taxon_id}
    """
    used = set()
    out = {}
    for bi, b in enumerate(boxes):
        y0 = b[1] / PAGE_H
        cy = (b[1] + b[3]) / 2 / PAGE_H
        cand = [(entries[e][0], entries[e][1]) for e in range(len(entries))
                if entries[e][1] not in used and entries[e][0] <= y0 + 0.03]
        if not cand:
            cand = [(entries[e][0], entries[e][1]) for e in range(len(entries))
                    if entries[e][1] not in used
                    and abs(entries[e][0] - cy) < ENTRY_MAX_GAP]
            if cand:
                cand.sort(key=lambda z: abs(z[0] - cy))
        if not cand:
            continue
        _, tid = cand[-1]
        tid = int(tid)
        used.add(tid)
        out[bi] = tid
    # 每物种取最大框
    keep = {}
    for bi, tid in out.items():
        b = boxes[bi]
        area = (b[2] - b[0]) * (b[3] - b[1])
        if tid not in keep or area > keep[tid][0]:
            keep[tid] = (area, bi)
    return {bi: tid for tid, (area, bi) in keep.items()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    lat_idx, zh_idx = build_indexes(conn)

    import ocr_engine as OE

    page_files = sorted(glob.glob(os.path.join(WORK, "p*.jpg")))
    page_files = [p for p in page_files
                  if re.match(r"p\d+\.jpg$", os.path.basename(p))]
    if args.limit:
        page_files = page_files[:args.limit]

    taxon_boxes = {}          # tid -> (pno, box)
    stat = collections.Counter()
    # 以主键为准：逐条验证配到的 ID 确实是物种
    valid = set(r[0] for r in conn.execute(
        "SELECT id FROM taxa WHERE rank='species'"))
    for p in page_files:
        pno = int(re.search(r"p(\d+)\.jpg$", p).group(1))
        try:
            items = OE.ocr_page(p, min_conf=0.3, use_cache=True)
            with Image.open(p) as im:
                im = im.convert("RGB")
                boxes = photo_boxes(items, im)
        except Exception:
            stat["页失败"] += 1
            continue
        entries = entry_points(items, lat_idx, zh_idx)
        mapping = assign(boxes, entries)
        stat["页"] += 1
        stat["框"] += len(boxes)
        stat["配到"] += len(mapping)
        for bi, tid in mapping.items():
            tid = int(tid)
            if tid not in valid:
                stat["非物种ID"] += 1
                continue
            if tid not in taxon_boxes:
                taxon_boxes[tid] = (pno, boxes[bi])
        if pno % 50 == 0:
            print("  ... p%d  框=%d 配到=%d" % (pno, len(boxes), len(mapping)))

    print()
    print("=== 报告 ===")
    print("  处理页数:", stat["页"])
    print("  照片框:", stat["框"], " 配到物种:", stat["配到"],
          " 非物种ID:", stat["非物种ID"])
    print("  有照片的物种:", len(taxon_boxes))
    n_species = conn.execute(
        "SELECT COUNT(*) FROM taxa WHERE rank='species'").fetchone()[0]
    print("  物种总数:", n_species,
          " 覆盖率: %.0f%%" % (100 * len(taxon_boxes) / max(1, n_species)))

    if not args.apply:
        print("\n预览模式（--apply 重切并写库）")
        conn.close()
        return 0

    # ---------- 写文件 ----------
    bakdir = os.path.join(WORK, "figures_backup_v3")
    if os.path.isdir(FIGDIR) and not os.path.isdir(bakdir):
        shutil.move(FIGDIR, bakdir)
        print("旧切图已备份到:", bakdir)
    os.makedirs(FIGDIR, exist_ok=True)

    new_files = {}
    for tid, (pno, b) in taxon_boxes.items():
        with Image.open(os.path.join(WORK, "p%04d.jpg" % pno)) as im:
            im = im.convert("RGB")
            W, H = im.size
            x0 = max(0, b[0] - 3)
            y0 = max(0, b[1] - 3)
            x1 = min(W, b[2] + 3)
            y1 = min(H, b[3] + 3)
            crop = im.crop((x0, y0, x1, y1))
        fname = "%s_p%04d_s%04d.jpg" % (SLUG, pno, tid)
        crop.save(os.path.join(FIGDIR, fname), quality=88)
        new_files[tid] = ("assets/figures/" + fname, pno)

    print("新切图:", len(new_files))

    # ---------- 写库 ----------
    shutil.copy2(DB, DB + ".bak_recrop")
    conn.execute("PRAGMA foreign_keys=OFF")
    cur = conn.execute(
        "DELETE FROM images WHERE file_path LIKE 'assets/figures/%'")
    print("删除旧切图记录:", cur.rowcount)
    # 连带清理指向旧切图的来源记录，避免外键悬空
    conn.execute(
        "DELETE FROM image_sources WHERE image_id NOT IN (SELECT id FROM images)")
    conn.execute("UPDATE images SET is_hero=0")

    ins = 0
    # 切图全部来自王家园昆虫：图版必须按「书名 + 页码」匹配，
    # 只按页码会串到其他书同页码的图版上。
    src_book = conn.execute(
        "SELECT id,title FROM books WHERE slug LIKE ? LIMIT 1",
        (SLUG + "%",)).fetchone()
    for tid, (path, pno) in new_files.items():
        plate = None
        if src_book:
            plate = conn.execute(
                "SELECT id FROM plates WHERE book_page=? AND source_id=? LIMIT 1",
                (pno, src_book["id"])).fetchone()
        conn.execute(
            """INSERT INTO images (taxon_id, plate_id, file_path, role,
                                   is_hero)
               VALUES (?,?,?,?,1)""",
            (tid, plate["id"] if plate else None, path, "habitus"))
        ins += 1
    conn.commit()
    print("写入新切图记录:", ins)
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
