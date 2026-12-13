"""
博物学家 · 图版切分
===================
把整版图切成一个物种一张图。

为什么需要
----------
图鉴的图版页是一张整版，上面排列着十几个物种的图。
只有整版图的话：
  - 用户看到的是"一堆小虫挤在一页"，无法辨认
  - 训练题无法给出单个物种的清晰图
  - 图片无法按物种/部位（头、胸、腹、翅）组织

切分策略
--------
图版的排布是规则的（中国图鉴常见 3列×4行 或 2列×多行），
但**每本书不同**，所以不能写死。

采用"版面网格探测 + 内容裁剪"两阶段：

阶段一 · 版面网格探测
    计算每列/每行的"墨量"，找出有内容的区块，
    区块数即列数/行数。这是自适应的，不写死版式。

阶段二 · 内容裁剪（去白边）
    切出单元后，把纯白边框裁掉，避免大片空白。

输出
----
    assets/plates/<slug>_pNNNN.jpg          整版图
    assets/figures/<slug>_pNNNN_cR.jpg      单个物种图
    裁剪框记录在 plates.crop_rect（归一化坐标）
"""
import os
import numpy as np
from PIL import Image

# 网格切分时，每格四周留多少比例的边距（去掉格线）
GRID_PAD = 0.035

# 判断"接近白色"的阈值
WHITE_THRESH = 235


# ============================================================
# 阶段一：版面网格探测
# ============================================================

def _column_profile(arr):
    """每列的非白像素数"""
    return (arr < WHITE_THRESH).sum(axis=0)


def _row_profile(arr):
    """每行的非白像素数"""
    return (arr < WHITE_THRESH).sum(axis=1)


def _segments(profile, thr):
    """找出有内容的连续区间"""
    segs = []
    start = None
    for i, v in enumerate(profile):
        if v > thr:
            if start is None:
                start = i
        else:
            if start is not None:
                segs.append((start, i))
                start = None
    if start is not None:
        segs.append((start, len(profile)))
    return segs


def _gutter_segments(profile, min_gutter, min_content):
    """
    按"空白通道"切分版面。

    与 _segments 的区别：图版是照片拼贴，墨迹四散，
    用"有内容区间"会把版面包碎成上百段。
    而照片之间存在**贯穿整版的空白通道**（栏缝），
    找这些通道才靠谱。

    做法：找出长度 >= min_gutter 的连续空白段，
    用它们把版面切成若干列（或行）。
    """
    blank = profile <= 1
    segs = []
    start = None
    i = 0
    n = len(profile)
    while i < n:
        if not blank[i]:
            if start is None:
                start = i
            i += 1
            continue
        # 空白段
        j = i
        while j < n and blank[j]:
            j += 1
        width = j - i
        is_gutter = width >= min_gutter
        if start is not None:
            if is_gutter:
                # 之前的块到此为止
                if i - start >= min_content:
                    segs.append((start, i))
                start = None
            else:
                # 只是小块空白，内容继续
                pass
        i = j
    if start is not None and n - start >= min_content:
        segs.append((start, n))
    return segs


def detect_grid(arr, min_cols=2, max_cols=5, min_rows=2, max_rows=6):
    """
    从页面图像里探测图版的行列结构。

    图版是照片拼贴，墨迹四散，不能靠"有内容区间"数列。
    可靠信号是**贯穿版面的空白通道**（栏缝/行缝）。

    返回 (cols, rows)；探测失败返回 (0, 0)。
    """
    h, w = arr.shape[:2]
    if h == 0 or w == 0:
        return (0, 0)

    colp = _column_profile(arr)
    rowp = _row_profile(arr)

    # 栏缝：宽度至少页宽的 1.5%，且该列几乎全白
    min_gutter_x = max(8, int(w * 0.015))
    min_gutter_y = max(8, int(h * 0.010))

    col_segs = _gutter_segments(colp, min_gutter_x, int(w * 0.05))
    row_segs = _gutter_segments(rowp, min_gutter_y, int(h * 0.04))

    cols = len(col_segs)
    rows = len(row_segs)

    # 图版页通常列数少、行数多；算出反常值就放弃自动探测
    if not (min_cols <= cols <= max_cols):
        cols = 0
    if not (min_rows <= rows <= max_rows):
        rows = 0
    return cols, rows


# ============================================================
# 阶段二：内容裁剪
# ============================================================

def trim_white(img, pad=2, thresh=WHITE_THRESH):
    """
    裁掉图片四周的纯白边。

    返回裁剪后的 PIL Image；若全白则原样返回。
    """
    try:
        arr = np.array(img.convert("L"))
    except Exception:
        return img
    if arr.size == 0:
        return img
    mask = arr < thresh
    if not mask.any():
        return img
    rows = np.where(mask.any(axis=1))[0]
    cols = np.where(mask.any(axis=0))[0]
    if len(rows) == 0 or len(cols) == 0:
        return img
    y0 = max(0, rows[0] - pad)
    y1 = min(img.height, rows[-1] + 1 + pad)
    x0 = max(0, cols[0] - pad)
    x1 = min(img.width, cols[-1] + 1 + pad)
    if (y1 - y0) < 8 or (x1 - x0) < 8:
        return img
    return img.crop((x0, y0, x1, y1))


# ============================================================
# 主切分
# ============================================================

def split_plate(img, out_dir, slug, page_no, cols=0, rows=0,
                min_ink_ratio=0.008):
    """
    切分一个图版页。

    cols, rows:  已知或探测出的网格（0 表示自动探测）
    min_ink_ratio: 某格非白像素占比低于此值则跳过（空白格）

    返回 [(cell_index, out_path, bbox_norm), ...]
      bbox_norm = [x, y, w, h]，相对于整版的归一化坐标
    """
    os.makedirs(out_dir, exist_ok=True)
    W, H = img.size
    if not W or not H:
        return []

    arr = np.array(img.convert("L"))
    if not (cols and rows):
        cols, rows = detect_grid(arr)
    if not cols or not rows:
        return []

    cw = W / cols
    ch = H / rows
    results = []

    for r in range(rows):
        for c in range(cols):
            idx = r * cols + c
            x0 = int(c * cw + cw * GRID_PAD)
            y0 = int(r * ch + ch * GRID_PAD)
            x1 = int((c + 1) * cw - cw * GRID_PAD)
            y1 = int((r + 1) * ch - ch * GRID_PAD)
            if x1 - x0 < 12 or y1 - y0 < 12:
                continue

            cell = img.crop((x0, y0, x1, y1))

            # 空白格跳过
            try:
                carr = np.array(cell.convert("L"))
                ink = float((carr < WHITE_THRESH).mean())
            except Exception:
                ink = 1.0
            if ink < min_ink_ratio:
                continue

            cell = trim_white(cell)
            if cell.width < 12 or cell.height < 12:
                continue

            out_path = os.path.join(out_dir, f"{slug}_p{page_no:04d}_c{idx}.jpg")
            try:
                cell.save(out_path, quality=88)
            except Exception:
                continue

            results.append((idx, out_path, [
                round(x0 / W, 4), round(y0 / H, 4),
                round((x1 - x0) / W, 4), round((y1 - y0) / H, 4)]))

    return results


def save_thumb(img, out_path, size=(420, 420)):
    """生成缩略图"""
    im = img.copy()
    im.thumbnail(size, Image.LANCZOS)
    if im.mode != "RGB":
        im = im.convert("RGB")
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    im.save(out_path, quality=85)
    return out_path


if __name__ == "__main__":
    import sys
    import glob

    files = sorted(glob.glob(os.path.join("work", "p*.jpg")))
    print(f"扫描 {len(files)} 个页面缓存")
    for f in files[:12]:
        try:
            im = Image.open(f)
        except Exception:
            continue
        arr = np.array(im.convert("L"))
        print(f"  {os.path.basename(f):16} {im.size}  grid={detect_grid(arr)}")
