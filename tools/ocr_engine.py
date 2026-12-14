"""
博物学家 · OCR 引擎封装
========================
统一处理中文路径、Windows 编码、RapidOCR 初始化与缓存。

作者: 博物学家项目
"""
import os
import sys
import json
import hashlib
import threading
import numpy as np
import cv2
from PIL import Image

# RapidOCR 在部分环境会打印大量日志，降到 ERROR 级别
os.environ.setdefault("GLOG_minloglevel", "2")

# 每个线程一个 OCR 实例：入库时多线程并行 OCR 每页，
# 共享同一个实例会在 onnxruntime 会话里互相踩状态。
_TLS = threading.local()

# OCR 结果磁盘缓存目录（按页面图像指纹存储）
# 打包时 __file__ 在临时解包目录，缓存必须落到可写数据目录。
_FROZEN = bool(getattr(sys, "frozen", False))
_DATA_ROOT = os.environ.get("NATURALIST_DATA") or (
    os.path.dirname(os.path.abspath(sys.executable)) if _FROZEN
    else os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CACHE_DIR = os.path.join(_DATA_ROOT, "work", "ocr_cache")


_OCR_CONFIG_PATH = None
_CONFIG_LOCK = threading.Lock()


def _build_config():
    """生成限线程数的 RapidOCR 配置（只做一次）。

    默认配置每个 ONNX 会话都用满所有核心（intra_op_num_threads: -1），
    多个 OCR 会话并行时会互相抢核，反而不提速。这里把每会话限制为
    NATURALIST_OCR_THREADS（默认 1），配合入库的多线程并行才能真正提速
    （实测 12 核：12 路并行 × 1 线程 ≈ 3 秒/页，串行 ≈ 6 秒/页）。
    """
    global _OCR_CONFIG_PATH
    with _CONFIG_LOCK:
        if _OCR_CONFIG_PATH is not None:
            return _OCR_CONFIG_PATH or None
        _OCR_CONFIG_PATH = _write_config()
        return _OCR_CONFIG_PATH or None


def _write_config():
    try:
        import rapidocr_onnxruntime as pkg
        base = os.path.join(os.path.dirname(pkg.__file__), "config.yaml")
        n = int(os.environ.get("NATURALIST_OCR_THREADS", "1"))
        with open(base, "r", encoding="utf-8") as f:
            text = f.read()
        text = text.replace("intra_op_num_threads: &intra_nums -1",
                            "intra_op_num_threads: &intra_nums %d" % n)
        text = text.replace("inter_op_num_threads: &inter_nums -1",
                            "inter_op_num_threads: &inter_nums 1")
        out = os.path.join(CACHE_DIR, "rapidocr_config.yaml")
        os.makedirs(CACHE_DIR, exist_ok=True)
        with open(out, "w", encoding="utf-8") as f:
            f.write(text)
        _OCR_CONFIG_PATH = out
    except Exception:
        _OCR_CONFIG_PATH = ""
    return _OCR_CONFIG_PATH or None


def get_ocr():
    """惰性初始化当前线程的 RapidOCR 实例（每线程只加载一次模型）。"""
    ocr = getattr(_TLS, "ocr", None)
    if ocr is None:
        from rapidocr_onnxruntime import RapidOCR
        cfg = _build_config()
        ocr = RapidOCR(config_path=cfg) if cfg else RapidOCR()
        _TLS.ocr = ocr
    return ocr


def read_image(path):
    """
    以 numpy 数组方式读取图像。
    cv2.imread 在 Windows 中文路径下会失败，必须走 PIL。
    """
    with Image.open(path) as im:
        im = im.convert("RGB")
        return cv2.cvtColor(np.array(im), cv2.COLOR_RGB2BGR)


def _cache_key(path, min_conf):
    """
    缓存键 = 图像内容哈希 + 置信度阈值。
    用内容而非路径，这样重命名/换目录也能命中缓存。
    """
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    h.update(f"|conf={min_conf}".encode())
    return h.hexdigest()


def ocr_page(path, min_conf=0.6, use_cache=True):
    """
    对单页图像做 OCR，返回按阅读顺序排列的文本框列表。

    返回: [{"text": str, "conf": float, "box": [[x,y]*4], "cy": float}]
           cy = 文本框竖直中心（用于分行聚类）

    OCR 是整条流水线里最慢的一步（一页约 8 秒），
    全书 577 页需要跑好几轮，所以结果落盘缓存。
    """
    key = None
    cache_path = None
    if use_cache:
        try:
            key = _cache_key(path, min_conf)
            os.makedirs(CACHE_DIR, exist_ok=True)
            cache_path = os.path.join(CACHE_DIR, f"{key}.json")
            if os.path.exists(cache_path):
                with open(cache_path, "r", encoding="utf-8") as f:
                    return json.load(f)
        except OSError:
            cache_path = None

    ocr = get_ocr()
    img = read_image(path)
    result, _ = ocr(img)
    if not result:
        items = []
    else:
        items = []
        for box, txt, conf in result:
            if conf < min_conf:
                continue
            xs = [p[0] for p in box]
            ys = [p[1] for p in box]
            items.append({
                "text": txt.strip(),
                "conf": float(conf),
                "box": box,
                "x0": min(xs), "x1": max(xs),
                "y0": min(ys), "y1": max(ys),
                "cy": (min(ys) + max(ys)) / 2.0,
                "h": max(ys) - min(ys),
            })

    items.sort(key=lambda d: (d["cy"], d["x0"]))

    if cache_path:
        try:
            tmp = cache_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(items, f, ensure_ascii=False)
            os.replace(tmp, cache_path)
        except OSError:
            pass

    return items


def ocr_page_from_image(img, min_conf=0.6):
    """直接从内存图片做 OCR（页面缓存写盘失败时的降级路径）。

    img 为 RGB PIL 图像；返回格式与 ocr_page 一致（但不做磁盘缓存）。
    """
    ocr = get_ocr()
    arr = cv2.cvtColor(np.array(img.convert("RGB")), cv2.COLOR_RGB2BGR)
    result, _ = ocr(arr)
    items = []
    if result:
        for box, txt, conf in result:
            if conf < min_conf:
                continue
            xs = [p[0] for p in box]
            ys = [p[1] for p in box]
            items.append({
                "text": txt.strip(), "conf": float(conf), "box": box,
                "x0": min(xs), "x1": max(xs),
                "y0": min(ys), "y1": max(ys),
                "cy": (min(ys) + max(ys)) / 2.0,
                "h": max(ys) - min(ys),
            })
    items.sort(key=lambda d: (d["cy"], d["x0"]))
    return items


def cluster_lines(items, tol_ratio=0.6):
    """
    把文本框按竖直位置聚类成"行"。
    图鉴的排版是严格的表格结构：每行一个物种。
    """
    if not items:
        return []
    lines = []
    cur = [items[0]]
    cur_cy = items[0]["cy"]
    for it in items[1:]:
        ref_h = it["h"] if it["h"] > 0 else 10
        if abs(it["cy"] - cur_cy) <= ref_h * tol_ratio:
            cur.append(it)
            cur_cy = sum(d["cy"] for d in cur) / len(cur)
        else:
            lines.append(cur)
            cur = [it]
            cur_cy = it["cy"]
    lines.append(cur)

    out = []
    for ln in lines:
        ln.sort(key=lambda d: d["x0"])
        out.append(ln)
    return out


def page_text_lines(path, min_conf=0.6):
    """OCR + 分行，返回 [['片段','片段',...], ...]"""
    items = ocr_page(path, min_conf)
    return cluster_lines(items)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="单页 OCR 调试工具")
    ap.add_argument("image")
    ap.add_argument("--conf", type=float, default=0.6)
    args = ap.parse_args()

    for ln in page_text_lines(args.image, args.conf):
        print(" | ".join(f"{d['text']}({d['conf']:.2f})" for d in ln))
