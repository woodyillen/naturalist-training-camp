"""
博物学家 · 增量摄取引擎 (Incremental Ingestion Engine)
=====================================================
把"任意一本新的图鉴 PDF"变成"库里的增量数据"。

设计要点
--------
1. **任务化**: 每次导入 = 一个 `ingest_jobs` 记录，可后台跑、可查进度、可断点续跑。
2. **版式自适应**: 先探测每本书的版式（图版页网格、正文分栏、字号、行距），
   存进 `books_layout` / `layout_profiles`，后续解析按该画像选策略。
   不同出版社的图鉴排版不同，靠画像而不是硬编码来适配。
3. **子图切分**: 图版页切成"每格一只虫"的小图，逐格裁切存盘，
   落库到 `plate_regions`，并尝试挂到物种上。
4. **跨书去重与合并**: 归一化学名 -> `species_keys` 唯一键；
   命中已有种则合并描述/图片，不产生重复条目。
5. **全程留痕**: 合并决策写 `merge_log`，异常写 `ingest_issues`，
   便于人工复核与回滚。

用法:
    # 命令行导入一本新图鉴
    python tools/ingest_engine.py --pdf "D:\\...\\新图鉴.pdf" --title "新图鉴"

    # 作为库使用（供 serve.py 的摄取 API 调用）
    from ingest_engine import IngestEngine
    eng = IngestEngine()
    job = eng.submit(pdf_path, title="新图鉴")
    eng.run(job_id)      # 同步跑完
"""
import os
import re
import sys
import json
import time
import hashlib
import argparse
import sqlite3
import threading
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
# 窗口版 exe 无控制台时 sys.stdout 为 None，直接 reconfigure 会崩，守卫之
try:
    if sys.stdout is not None:
        sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import pymupdf
from PIL import Image
import numpy as np

import ocr_engine
import parse_entries as PE
import parse_description as PD
import split_latin as SL

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 打包（冻结）时 __file__ 位于临时解包目录（_MEIPASS，只读且用完即删），
# 可写数据与图鉴库必须走 launcher 设置的环境变量定位到 exe 同级目录，
# 与 serve.py / dao.py 的路径规则保持一致，否则会写到临时目录或找不到库。
FROZEN = bool(getattr(sys, "frozen", False))
BUNDLE_ROOT = getattr(sys, "_MEIPASS", ROOT) if FROZEN else ROOT
DATA_ROOT = os.environ.get("NATURALIST_DATA") or (
    os.path.dirname(os.path.abspath(sys.executable)) if FROZEN else ROOT)
LIBRARY_ROOT = os.environ.get("NATURALIST_LIBRARY") or DATA_ROOT
DB_PATH = os.path.join(LIBRARY_ROOT, "db", "naturalist.db")
ASSETS = os.environ.get("NATURALIST_ASSETS") or os.path.join(LIBRARY_ROOT, "assets")
WORK = os.path.join(DATA_ROOT, "work")


# ============================================================
# 归一化：跨书去重的核心
# ============================================================

_LATIN_FIXUPS = [
    # 常见 OCR / 排版造成的异形拼写
    (r"\s+", ""),
    ("æ", "ae"), ("œ", "oe"), ("ø", "o"), ("ß", "ss"),
    ("’", ""), ("'", ""), ("-", ""), (".", ""),
]

_ZH_PUNCT = "·・。、，,;；:：!！?？()（）[]【】\"“”‘’<>《》"

# OCR 对昆虫名生僻字的稳定误识别：成词环境修正（入库时即时应用）
# 注意只替换明确的构词组合，避免把「臭椿」（寄主植物）改成「臭蝽」。
_ZH_OCR_FIXUPS = [
    ("皮囊", "皮蠹"), ("长囊", "长蠹"), ("小囊", "小蠹"),
    ("梢小囊", "梢小蠹"), ("木囊蛾", "木蠹蛾"),
    ("窃蠢", "窃蠹"),
    ("袋娥", "袋蛾"), ("菜娥", "菜蛾"), ("绢娥", "绢蛾"),
    ("凤娥", "凤蛾"), ("天娥", "天蛾"), ("夜娥", "夜蛾"),
    ("刺蛾娥", "刺蛾"),
]


def fix_zh_ocr(name):
    """修正中文名里的生僻字 OCR 误识别，其余原样返回。"""
    if not name:
        return name
    s = str(name)
    for wrong, right in _ZH_OCR_FIXUPS:
        s = s.replace(wrong, right)
    return s


def normalize_latin(name):
    """
    拉丁学名归一化 -> 用于跨书比对的稳定 key。

    例：
        "Anax parthenope  julis"  -> "anaxparthenopejulis"
        "Anax parthenope-julis"   -> "anaxparthenopejulis"
    归一化后与书名对照表里的 "Anax parthenope julis" 相同。
    """
    if not name:
        return ""
    s = name.strip()
    s = re.sub(r"[^\w\sÀ-ɏ]", " ", s)
    for pat, rep in _LATIN_FIXUPS:
        if pat.startswith("\\"):
            s = re.sub(pat, rep, s)
        else:
            s = s.replace(pat, rep)
    s = s.lower()
    s = re.sub(r"\s+", "", s)
    return s


def normalize_zh(name):
    """中文名归一化 -> 先修正 OCR 生僻字，再去标点空白，便于同名比对。"""
    if not name:
        return ""
    s = fix_zh_ocr(name.strip())
    for ch in _ZH_PUNCT:
        s = s.replace(ch, "")
    s = re.sub(r"\s+", "", s)
    return s


def species_key(latin, zh=None):
    """
    生成物种身份键。

    优先用拉丁双名法（全球唯一），退化时用中文名 + 属名。
    """
    lat = normalize_latin(latin)
    if lat and " " in latin.strip():
        # 归一化后失去了空格，需要按原始切分再拼
        parts = re.split(r"\s+", latin.strip())
        lat = "".join(normalize_latin(p) for p in parts if p)
    if lat:
        return "L:" + lat
    z = normalize_zh(zh)
    if z:
        return "Z:" + z
    return ""


def split_latin_key(latin):
    """从学名中取出 (genus, epithet)。"""
    parts = re.split(r"\s+", (latin or "").strip())
    parts = [p for p in parts if p]
    if not parts:
        return "", ""
    if len(parts) == 1:
        return parts[0], ""
    return parts[0], " ".join(parts[1:])


# ============================================================
# 版式探测
# ============================================================

class LayoutProfile:
    """
    一本书的版式画像。

    不同出版社图鉴排版差异很大（网格列数、正文分栏、字号）。
    与其硬编码每本书的规则，不如探测出参数、存库、按参数解析。
    """

    def __init__(self, plate_cols=3, plate_rows=4, text_cols=2,
                 line_gap=None, page_w=0, page_h=0):
        self.plate_cols = plate_cols
        self.plate_rows = plate_rows
        self.text_cols = text_cols
        self.line_gap = line_gap
        self.page_w = page_w
        self.page_h = page_h

    def to_dict(self):
        return {
            "plate_cols": self.plate_cols,
            "plate_rows": self.plate_rows,
            "text_cols": self.text_cols,
            "line_gap": self.line_gap,
            "page_w": self.page_w,
            "page_h": self.page_h,
        }

    @classmethod
    def from_dict(cls, d):
        d = d or {}
        return cls(
            plate_cols=d.get("plate_cols") or 3,
            plate_rows=d.get("plate_rows") or 4,
            text_cols=d.get("text_cols") or 2,
            line_gap=d.get("line_gap"),
            page_w=d.get("page_w") or 0,
            page_h=d.get("page_h") or 0,
        )

    def __repr__(self):
        return ("LayoutProfile(plate=%dx%d, text_cols=%d, gap=%s)"
                % (self.plate_cols, self.plate_rows, self.text_cols, self.line_gap))


def _box_rect(box):
    """
    把 OCR 的 box（4 个 [x,y] 角点）转成 (x0, y0, x1, y1)。

    box 可能是 4 点矩形，也可能是 [[x0,y0],[x1,y1]] 形式，
    统一按 min/max 取包围盒。
    """
    if not box:
        return (0, 0, 0, 0)
    xs, ys = [], []
    for p in box:
        try:
            xs.append(float(p[0]))
            ys.append(float(p[1]))
        except (TypeError, IndexError, ValueError):
            continue
    if not xs:
        return (0, 0, 0, 0)
    return (min(xs), min(ys), max(xs), max(ys))


def detect_layout_profile(page_images, ocr_items_per_page):
    """
    从若干页的图像 + OCR 结果探测版式。

    思路：
      - 图版页：文字块极少、图像区域成规则网格 -> 数出列/行
      - 正文页：文本块密集、纵向排成多栏 -> 数出栏数
      - 行距：相邻文本块 cy 差的中位数
    """
    plate_cols = 3
    plate_rows = 4
    text_cols = 2
    line_gap = None
    page_w = page_h = 0

    gaps = []
    text_col_counts = []
    for img, items in zip(page_images, ocr_items_per_page):
        if img is not None:
            page_w = img.width
            page_h = img.height
        if not items:
            continue
        # 行距：同列相邻块的 cy 差
        by_col = {}
        for it in items:
            x0, y0, x1, y1 = _box_rect(it.get("box"))
            if x1 <= x0:
                continue
            col = int(x0 // max(1, (x1 - x0)))
            cy = it.get("cy")
            if cy is None:
                cy = (y0 + y1) / 2.0
            by_col.setdefault(col, []).append(cy)
        for col, cys in by_col.items():
            cys.sort()
            for a, b in zip(cys, cys[1:]):
                d = b - a
                if 4 < d < 120:
                    gaps.append(d)
        # 分栏：看 x 起点是否明显分成两簇
        xs = []
        for it in items:
            x0, y0, x1, y1 = _box_rect(it.get("box"))
            if x1 > x0:
                xs.append((x0 + x1) / 2.0)
        xs.sort()
        if len(xs) >= 6:
            span = (page_w or 2000)
            mid = span / 2.0
            left = [x for x in xs if x < mid]
            right = [x for x in xs if x >= mid]
            if len(left) >= 2 and len(right) >= 2:
                # 两簇的中心差远大于簇内散布 -> 双栏
                if (min(right) - max(left)) > 0.12 * span:
                    text_col_counts.append(2)
                else:
                    text_col_counts.append(1)
            else:
                text_col_counts.append(1)

    if gaps:
        gaps.sort()
        line_gap = gaps[len(gaps) // 2]

    if text_col_counts:
        # 取众数
        text_cols = max(set(text_col_counts), key=text_col_counts.count)

    # 图版网格：默认 3x4，但若页面高宽比很方且文字少，可用 2x3
    if page_w and page_h:
        ar = page_h / page_w
        if ar > 1.35:
            plate_rows = 4
        elif ar > 1.15:
            plate_rows = 3
        else:
            plate_rows = 2

    return LayoutProfile(plate_cols, plate_rows, text_cols, line_gap,
                         page_w, page_h)


# ============================================================
# 引擎
# ============================================================

# 并行 OCR 的线程数。
# 关键教训：每路 OCR 是一份独立的 RapidOCR/ONNX 模型（检测+识别+方向，
# 约 150~250MB），再加上预取的图像（200dpi 每页约 11MB）。原先按 CPU 核
# 数无脑开 12 路，在只剩 2GB 可用内存的机器上会被系统 OOM 直接杀掉进程，
# 表现为「入库频繁失败/中断/续跑」。现在按**可用内存**动态收敛并发数。
# 每会话线程数由 ocr_engine 的 NATURALIST_OCR_THREADS 控制（默认 1）。
def _available_memory_gb():
    """返回当前可用物理内存（GB）；取不到时返回 None。"""
    try:
        import psutil  # 可选依赖，打包环境通常没有
        return psutil.virtual_memory().available / (1024 ** 3)
    except Exception:
        pass
    if sys.platform == "win32":
        try:
            import ctypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong),
                            ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong),
                            ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong),
                            ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong),
                            ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                return stat.ullAvailPhys / (1024 ** 3)
        except Exception:
            pass
    return None


def _ocr_workers():
    env = os.environ.get("NATURALIST_OCR_WORKERS")
    if env:
        try:
            return max(1, min(16, int(env)))
        except ValueError:
            pass
    cores = max(1, min(12, (os.cpu_count() or 2)))
    avail = _available_memory_gb()
    if avail is None:
        return min(cores, 2)  # 无法确定内存时保守取值
    # 每路预留 0.7GB（模型 + 预取图 + ONNX 运行时开销），
    # 并始终给系统留 1GB 余量，避免把可用内存吃满触发 OOM。
    budget = max(0.0, avail - 1.0)
    by_mem = max(1, int(budget / 0.7))
    return max(1, min(cores, by_mem, 4))


class _PagePrefetch:
    """按页序预取 (页面图, OCR 结果) 的流水线。

    渲染在主线程按序做（PyMuPDF 的 Document 不是线程安全的），
    只有 OCR 这步（最慢，约 8 秒/页）丢进线程池并行。
    解析、写库、跨页索引仍在主线程按序执行，结果与串行版本完全一致。
    线程池有界，最多领先 max_pending 页，内存占用可控。
    """

    def __init__(self, eng, doc, rng, dpi, slug, max_pending=None):
        self.eng = eng
        self.doc = doc
        self.dpi = dpi
        self.slug = slug
        self.pnos = list(rng)
        self.pos = 0
        self.workers = _ocr_workers()
        # 200dpi 一页约 11MB，领先页数过多会占大量内存，控制在 workers+2
        self.max_pending = max_pending or (self.workers + 2)
        self.page_paths = {}
        self.images = {}
        self.futures = {}
        self.exe = None
        if self.workers > 1 and self.pnos:
            from concurrent.futures import ThreadPoolExecutor
            self.exe = ThreadPoolExecutor(max_workers=self.workers,
                                          thread_name_prefix="ocr")
            self._fill()

    def _fill(self):
        """在主线程渲染后续页（有界预取），再把 OCR 提交到线程池。"""
        while self.pos < len(self.pnos) and len(self.futures) < self.max_pending:
            # 运行时内存保护：可用内存低于 0.8GB 时停止预取，
            # 避免和其他程序抢内存导致 OCR 进程被系统 OOM 杀掉。
            avail = _available_memory_gb()
            if avail is not None and avail < 0.8 and self.futures:
                break
            pno = self.pnos[self.pos]
            page_path = self.eng._page_cache_path(self.slug, pno)
            img = self.eng._render(self.doc, pno, self.dpi)
            if not os.path.exists(page_path):
                try:
                    img.convert("RGB").save(page_path, quality=90)
                except (OSError, PermissionError):
                    page_path = None  # 缓存被占用：改提交内存图 OCR
            self.page_paths[pno] = page_path
            self.images[pno] = img
            if page_path and os.path.exists(page_path):
                self.futures[pno] = self.exe.submit(
                    ocr_engine.ocr_page, page_path, 0.55)
            else:
                self.futures[pno] = self.exe.submit(
                    ocr_engine.ocr_page_from_image, img, 0.55)
            self.pos += 1

    def get(self, pno):
        if self.exe is None:
            return None
        fut = self.futures.pop(pno, None)
        if fut is None:
            return None
        try:
            items = fut.result()
        except Exception:
            items = None
        page_path = self.page_paths.pop(pno, None)
        img = self.images.pop(pno, None)
        self._fill()
        if items is None or img is None:
            return None
        return {"page_path": page_path, "img": img, "items": items}

    def close(self):
        if self.exe is not None:
            self.exe.shutdown(wait=False, cancel_futures=True)
            self.exe = None
        self.page_paths.clear()
        self.images.clear()


class IngestEngine:
    """增量摄取引擎。"""

    def __init__(self, db_path=DB_PATH, root=None):
        self.db_path = db_path
        # schema.sql / taxonomy_skeleton.json 是只读资源：源码模式在项目根，
        # 冻结模式在 _MEIPASS（build_exe 用 --add-data 打入 db/）。
        self.root = root or BUNDLE_ROOT
        self._lock = threading.Lock()

    # ---------- DB ----------
    def conn(self):
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        c = sqlite3.connect(self.db_path, timeout=30)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys = ON")
        # 同步目录下 WAL 的 -wal/-shm 易被百度网盘等同步冲突损坏
        # （file is not a database / disk image is malformed），统一用 DELETE。
        c.execute("PRAGMA journal_mode = DELETE")
        c.execute("PRAGMA busy_timeout = 30000")
        return c

    def _ensure_schema(self, c):
        with open(os.path.join(self.root, "db", "schema.sql"), "r",
                  encoding="utf-8") as f:
            c.executescript(f.read())

    def _diag(self, msg):
        """轻量诊断日志：写到 data/work/ingest_diag.log，便于定位崩溃点。"""
        try:
            p = os.path.join(WORK, "ingest_diag.log")
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "a", encoding="utf-8") as f:
                f.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
        except Exception:
            pass

    # ---------- 任务 ----------
    def submit(self, pdf_path, title=None, authors=None, publisher=None,
               year=None, pages=None, dpi=200, priority=0):
        """
        登记一个摄取任务（幂等：同一 PDF 重复提交返回同一 job）。
        """
        if not os.path.exists(pdf_path):
            raise FileNotFoundError(pdf_path)
        title = title or os.path.splitext(os.path.basename(pdf_path))[0]
        slug = self.book_slug(title, pdf_path)
        c = self.conn()
        self._ensure_schema(c)
        try:
            row = c.execute("SELECT id FROM ingest_jobs WHERE slug=?", (slug,)).fetchone()
            if row:
                return row["id"]
            cur = c.execute(
                """INSERT INTO ingest_jobs (source_path, slug, title, authors,
                       publisher, year, status, stage, message)
                   VALUES (?,?,?,?,?,?, 'pending', 'queued', ?)""",
                (pdf_path, slug, title, authors, publisher, year,
                 "已登记，等待处理"))
            job_id = cur.lastrowid
            c.commit()
            return job_id
        finally:
            c.close()

    def book_slug(self, title, pdf_path=None):
        """
        书名 -> slug。

        优先复用库中已有的 slug（按书名匹配），这样重新导入同一本书
        不会产生第二条书目记录；书名不在库里时，用"书名 + 路径哈希"，
        以便区分"同名不同书"。
        """
        base = re.sub(r"[^A-Za-z0-9]+", "_", title).strip("_").lower()
        if not base:
            base = "book_" + hashlib.md5(title.encode("utf-8")).hexdigest()[:8]

        c = self.conn()
        try:
            row = c.execute(
                "SELECT slug FROM books WHERE title=? ORDER BY id LIMIT 1",
                (title,)).fetchone()
            if row:
                return row["slug"]
        except sqlite3.Error:
            pass
        finally:
            c.close()

        if pdf_path:
            h = hashlib.md5(pdf_path.encode("utf-8")).hexdigest()[:8]
            return base + "_" + h
        return base

    def get_job(self, job_id):
        c = self.conn()
        try:
            r = c.execute("SELECT * FROM ingest_jobs WHERE id=?", (job_id,)).fetchone()
            return dict(r) if r else None
        finally:
            c.close()

    def list_jobs(self, limit=50):
        c = self.conn()
        try:
            rows = c.execute(
                "SELECT * FROM ingest_jobs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            c.close()

    def _set_job(self, c, job_id, **kw):
        if not kw:
            return
        # dry-run 期间不写 job 状态。
        # 原因：dry-run 中途有多处 commit()，事后 rollback 撤不回来，
        # 一次试跑会把任务状态改成 "running/ocr"，而实际什么都没入库 ——
        # 网页端显示的进度和统计都是误导。
        if getattr(self, "_dry_run", False):
            return
        sets = ", ".join("%s=?" % k for k in kw)
        c.execute("UPDATE ingest_jobs SET %s WHERE id=?" % sets,
                  tuple(kw.values()) + (job_id,))

    def _restore_job(self, c, job_id, snapshot):
        """把 job 状态还原到快照（用于 dry-run 收尾）。"""
        if not snapshot:
            return
        sets = ", ".join("%s=?" % k for k in snapshot)
        c.execute("UPDATE ingest_jobs SET %s WHERE id=?" % sets,
                  tuple(snapshot.values()) + (job_id,))

    # ---------- 书目 ----------
    def ensure_book(self, c, title, pdf_path, page_count, authors=None,
                    publisher=None, year=None):
        slug = self.book_slug(title, pdf_path)
        row = c.execute("SELECT id FROM books WHERE slug=?", (slug,)).fetchone()
        if row:
            c.execute(
                """UPDATE books SET title=?, authors=?, publisher=?, year=?,
                                    file_path=?, page_count=?, status='active'
                   WHERE id=?""",
                (title, authors, publisher, year, pdf_path, page_count, row["id"]))
            return row["id"], slug, False
        cur = c.execute(
            """INSERT INTO books (title, authors, publisher, year, file_path,
                                  page_count, usage_note, slug, status)
               VALUES (?,?,?,?,?,?,?,?, 'active')""",
            (title, authors, publisher, year, pdf_path, page_count,
             "个人学习用途；图片版权归原图鉴作者与出版社", slug))
        return cur.lastrowid, slug, True

    # ---------- 合并 ----------
    def resolve_taxon(self, c, latin, zh, kind="species", job_id=None):
        """
        跨书物种解析：把"新书里的一条记录"对应到库里的 taxa。

        返回 (taxon_id, action, match_type, score)
          action: created | merged | skipped
        """
        key = species_key(latin, zh)
        if not key:
            return None, "skipped", "none", 0.0

        # 1) 精确 key 命中
        r = c.execute(
            """SELECT t.id FROM species_keys sk JOIN taxa t ON t.id=sk.taxon_id
               WHERE sk.key=?""", (key,)).fetchone()
        if r:
            return r["id"], "merged", "key_exact", 1.0

        # 2) 学名精确（忽略大小写/空格）
        if latin and " " in latin.strip():
            parts = split_latin_key(latin)
            g, e = parts
            row = c.execute(
                """SELECT t.id FROM taxa t
                   WHERE REPLACE(LOWER(COALESCE(t.name_latin,'')),' ','') = ?
                     AND t.rank = ?""",
                (normalize_latin(g) + normalize_latin(e), kind)).fetchone()
            if row:
                self._register_key(c, row["id"], key, kind)
                return row["id"], "merged", "latin_exact", 0.95

        # 3) 学名别名命中（异名/旧拼写）
        alias = normalize_latin(latin)
        if alias:
            row = c.execute(
                """SELECT t.id FROM taxa t JOIN latin_aliases la ON la.taxon_id=t.id
                   WHERE la.alias=? AND t.rank=?""", (alias, kind)).fetchone()
            if row:
                self._register_key(c, row["id"], key, kind)
                return row["id"], "merged", "latin_alias", 0.85

        # 4) 中文名精确
        z = normalize_zh(zh)
        if z:
            rows = c.execute(
                "SELECT id, name_zh, name_latin FROM taxa WHERE name_zh=? AND rank=?",
                (zh, kind)).fetchall()
            # 同名不同属（跨类群）绝不合并：例如"白桦"植物 vs 昆虫中文别名
            if len(rows) == 1:
                row = rows[0]
                ok = True
                if latin and " " in latin.strip() and row["name_latin"]:
                    new_g = split_latin_key(latin)[0]
                    old_g = split_latin_key(row["name_latin"])[0]
                    ok = normalize_latin(new_g) == normalize_latin(old_g)
                if ok:
                    self._register_key(c, row["id"], key, kind)
                    return row["id"], "merged", "zh_exact", 0.9

        # 5) 中文名包含（短的被长的包含，可能是OCR截断）
        #    铁律：仅凭中文子串绝不能跨类群合并！
        #    事故案例：植物「白桦 Betula platyphylla」被合并进蛾类
        #    「白桦角须野 Agrotera nemoralis」——两者中文都含"白桦"，
        #    但属名 Betula vs Agrotera 完全不同，目/科也不同。
        #    因此这里必须做属名一致性校验：有新学名时，候选的属必须
        #    与新学名的属相同；无学名时则要求候选在库里有完整分类层级
        #    且中文名长度差不超过 2 字（避免"白桦"→"白桦角须野"）。
        if z and len(z) >= 2:
            rows = c.execute(
                """SELECT t.id, t.name_zh, t.name_latin FROM taxa t
                   WHERE t.rank=? AND t.name_zh LIKE ?""",
                (kind, "%" + z + "%")).fetchall()
            if len(rows) == 1:
                cand = rows[0]
                ok = True
                if latin and " " in latin.strip():
                    new_g, _ = split_latin_key(latin)
                    cand_latin = cand["name_latin"] or ""
                    cand_g = split_latin_key(cand_latin)[0] if cand_latin else ""
                    if normalize_latin(cand_g) != normalize_latin(new_g):
                        # 同属校验还可通过别名表确认（旧分类/异名）
                        alias_ok = c.execute(
                            """SELECT 1 FROM latin_aliases WHERE taxon_id=?
                               AND alias LIKE ?""",
                            (cand["id"], normalize_latin(new_g) + "%")).fetchone()
                        ok = bool(alias_ok)
                if ok:
                    self._register_key(c, cand["id"], key, kind)
                    return cand["id"], "merged", "zh_fuzzy", 0.6

        # 6) 学名模糊：属名相同 + 种加词编辑距离小
        if latin and " " in latin.strip():
            g, e = split_latin_key(latin)
            rows = c.execute(
                """SELECT id, name_latin FROM taxa WHERE rank=?
                   AND name_latin LIKE ?""", (kind, g + " %")).fetchall()
            best = None
            best_score = 0.0
            for row in rows:
                rg, re_ = split_latin_key(row["name_latin"] or "")
                if normalize_latin(rg) != normalize_latin(g):
                    continue
                d = _levenshtein(normalize_latin(e), normalize_latin(re_))
                denom = max(1, max(len(normalize_latin(e)), len(normalize_latin(re_))))
                score = 1.0 - d / denom
                if score > best_score:
                    best, best_score = row["id"], score
            if best and best_score >= 0.82:
                self._register_key(c, best, key, kind)
                return best, "merged", "latin_fuzzy", best_score

        return None, "created", "none", 0.0

    def _register_key(self, c, taxon_id, key, kind="species"):
        try:
            c.execute(
                """INSERT INTO species_keys (key, taxon_id, kind, hits)
                   VALUES (?,?,?,1)
                   ON CONFLICT(key) DO UPDATE SET
                       hits = hits + 1, updated_at = datetime('now')""",
                (key, taxon_id, kind))
        except sqlite3.Error:
            pass

    def log_merge(self, c, job_id, taxon_id, incoming, key, match_type,
                  score, action, detail=None):
        try:
            c.execute(
                """INSERT INTO merge_log (job_id, target_taxon_id, incoming,
                       incoming_key, match_type, score, action, detail)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (job_id, taxon_id, incoming, key, match_type, score, action, detail))
        except sqlite3.Error:
            pass

    def add_issue(self, c, job_id, book_id, page_no, level, code, message,
                  payload=None):
        try:
            c.execute(
                """INSERT INTO ingest_issues (job_id, book_id, page_no, level,
                       code, message, payload)
                   VALUES (?,?,?,?,?,?,?)""",
                (job_id, book_id, page_no, level, code, message,
                 json.dumps(payload, ensure_ascii=False) if payload else None))
        except sqlite3.Error:
            pass

    # ---------- 版式画像 ----------
    def save_layout(self, c, book_id, profile):
        c.execute(
            """INSERT INTO layout_profiles (book_id, profile, confidence)
               VALUES (?,?,?)
               ON CONFLICT(book_id, profile) DO UPDATE SET
                   confidence=excluded.confidence""",
            (book_id, json.dumps(profile.to_dict(), ensure_ascii=False), 0.6))
        c.execute(
            """INSERT INTO books_layout (book_id, plate_cols, plate_rows,
                       text_cols, patterns)
               VALUES (?,?,?,?,?)
               ON CONFLICT(book_id) DO UPDATE SET
                   plate_cols=excluded.plate_cols,
                   plate_rows=excluded.plate_rows,
                   text_cols=excluded.text_cols,
                   patterns=excluded.patterns""",
            (book_id, profile.plate_cols, profile.plate_rows, profile.text_cols,
             json.dumps(profile.to_dict(), ensure_ascii=False)))

    def load_layout(self, c, book_id):
        r = c.execute("SELECT profile FROM layout_profiles WHERE book_id=?"
                      " ORDER BY id DESC LIMIT 1", (book_id,)).fetchone()
        if r:
            return LayoutProfile.from_dict(json.loads(r["profile"]))
        r = c.execute("SELECT * FROM books_layout WHERE book_id=?", (book_id,)).fetchone()
        if r and r["patterns"]:
            return LayoutProfile.from_dict(json.loads(r["patterns"]))
        return LayoutProfile()

    # ============================================================
    # 主流程
    # ============================================================
    def run(self, job_id, pages=None, dpi=200, dry_run=False,
            progress_cb=None):
        """
        执行一次摄取。返回统计字典。

        阶段： probe -> ocr -> parse -> chars -> split -> merge -> done

        dry_run=True 时是"体检"模式：
          - 只解析、不写库
          - 不改 job 状态、不写 import_log
          - 返回 entries_parsed / rejected 等解析侧统计
        """
        c = self.conn()
        self._ensure_schema(c)
        # 这个标志让 _set_job 在 dry-run 期间直接跳过写状态
        self._dry_run = bool(dry_run)
        try:
            job = c.execute("SELECT * FROM ingest_jobs WHERE id=?", (job_id,)).fetchone()
            if not job:
                raise ValueError("job %s 不存在" % job_id)
            pdf_path = job["source_path"]
            if not os.path.exists(pdf_path):
                raise FileNotFoundError(pdf_path)

            title = job["title"] or os.path.splitext(
                os.path.basename(pdf_path))[0]
            doc = pymupdf.open(pdf_path)
            total = doc.page_count

            # dry-run 不应该改动任务的正式状态 ——
            # 先把 job 的关键字段拍个快照，收尾时还原。
            job_snapshot = None
            if dry_run:
                job_snapshot = {k: job[k] for k in
                                ("status", "stage", "message", "pages_total",
                                 "pages_done", "started_at", "finished_at",
                                 "taxa_new", "taxa_merged", "taxa_updated",
                                 "chars_new", "images_new", "plates_new")
                                if k in job.keys()}

            if dry_run:
                # dry-run 不新建书目行，只查已有的（没有就用临时 id）
                slug = self.book_slug(title, pdf_path)
                row = c.execute("SELECT id FROM books WHERE slug=?",
                                (slug,)).fetchone()
                book_id = row["id"] if row else 0
            else:
                book_id, slug, is_new_book = self.ensure_book(
                    c, title, pdf_path, total,
                    authors=job["authors"], publisher=job["publisher"],
                    year=job["year"])
                c.commit()

            self._set_job(c, job_id, status="running", stage="probe",
                          pages_total=total, started_at=time.strftime("%Y-%m-%d %H:%M:%S"),
                          message="正在探测版式")
            c.commit()
            self._diag("run job=%s total=%s pages=%s workers=%s avail=%.2fGB"
                       % (job_id, total, pages, _ocr_workers(),
                          _available_memory_gb() or -1))

            rng = self._page_range(total, pages)

            # ---------- 阶段1: 版式探测 ----------
            prof = self._probe_layout(doc, rng, dpi, c, book_id, slug=slug)
            self._set_job(c, job_id, stage="ocr", message="版式探测完成，进入 OCR")
            c.commit()

            # ---------- 阶段2: 逐页处理 ----------
            stats = {"pages": 0, "taxa_new": 0, "taxa_merged": 0,
                     "taxa_hit": 0, "chars_new": 0, "images_new": 0,
                     "plates_new": 0, "issues": 0,
                     "entries_parsed": 0, "samples": []}
            hit_set = set()          # 本次命中的不同已有物种
            prefix_index = {}
            latin_strings = []
            fig_index = {}          # 图号 -> taxon_id
            plate_cells = {}        # (page, plate_id) -> cells
            plate_captions = {}
            known_genera = set()
            self._load_known_genera(c, known_genera)

            total_pages = len(list(rng))
            t0 = time.time()
            # OCR 是最慢的一步（约 8 秒/页）。渲染仍按页序在主线程做
            # （PyMuPDF 的 Document 不是线程安全的），但把 OCR 丢到线程池
            # 预取若干页，解析/写库仍严格按页序执行，结果与串行完全一致。
            prefetch = _PagePrefetch(self, doc, rng, dpi, slug)
            try:
                for pno in rng:
                    try:
                        self._process_page(doc, pno, dpi, c, book_id, job_id, slug,
                                           prof, stats, prefix_index, latin_strings,
                                           fig_index, plate_cells, plate_captions,
                                           known_genera, dry_run,
                                           book_title=title, hit_set=hit_set,
                                           prefetched=prefetch.get(pno))
                    except Exception as ex:
                        self.add_issue(c, job_id, book_id, pno, "error",
                                       "page_fail", "页面处理失败: %s" % ex,
                                       {"trace": traceback.format_exc()[-1200:]})
                        stats["issues"] += 1
                    stats["pages"] += 1
                    self._set_job(c, job_id, pages_done=stats["pages"],
                                  message="已处理 %d/%d 页" % (stats["pages"],
                                                           total_pages))
                    c.commit()
                    if progress_cb:
                        progress_cb(stats)
                    # 进度输出（每 10 页或每 30 秒）
                    if stats["pages"] % 10 == 0:
                        el = time.time() - t0
                        self._diag("job=%s p%d/%d new=%d merge=%d chars=%d plates=%d %ds avail=%.2fGB"
                                   % (job_id, stats["pages"], total_pages,
                                      stats["taxa_new"], stats["taxa_merged"],
                                      stats["chars_new"], stats["plates_new"],
                                      el, _available_memory_gb() or -1))
                        print("  p%d/%d  新种=%d 合并=%d 特征=%d 图=%d 图版=%d  %ds"
                              % (stats["pages"], total_pages, stats["taxa_new"],
                                 stats["taxa_merged"], stats["chars_new"],
                                 stats["images_new"], stats["plates_new"], el),
                              flush=True)
            finally:
                prefetch.close()

            # ---------- 阶段3: 补跑挂载 ----------
            # 图版页常常排在正文之前，处理到图版页时图号索引还不完整。
            # 这里用**完整的**图号索引把所有图版再挂一次，
            # OCR 结果有磁盘缓存，第二遍几乎不花时间。
            if plate_cells and fig_index and not dry_run:
                self._set_job(c, job_id, stage="split",
                              message="正在挂载图版图片（补跑）")
                c.commit()
                n_retry = 0
                for (pno, pid), cells in sorted(plate_cells.items()):
                    caps = plate_captions.get(pno) or []
                    try:
                        n_retry += self._attach_plate_images(
                            c, book_id, pno, pid, cells, caps, fig_index,
                            stats, only_missing=True)
                    except Exception as ex:
                        self.add_issue(c, job_id, book_id, pno, "warn",
                                       "attach_retry_fail",
                                       "图片补挂失败: %s" % ex)
                c.commit()
                if n_retry:
                    print("  补挂图片 %d 张" % n_retry, flush=True)

            # ---------- 阶段4: 收尾 ----------
            #
            # dry-run 只做"体检"，不碰库的正式状态：
            #   - 不改 job 的 status/stage（否则一次试跑会把任务标记成"完成"，
            #     而实际什么都没入库，网页端显示的统计是误导）
            #   - 不写 import_log（那是正式导入的审计记录）
            if dry_run:
                # 顺序很重要：先 rollback（丢弃 dry-run 期间的所有写操作，
                # 包括中途的 _set_job 状态变更），再还原 job 快照。
                # 反过来的话，rollback 会把还原操作一起回滚掉。
                c.rollback()
                self._restore_job(c, job_id, job_snapshot)
                c.commit()
                doc.close()
                stats["dry_run"] = True
                stats["message"] = (
                    "试跑完成（未写库）：解析 %d 条，新增 %d 条形态特征，"
                    "拒绝 %d 条脏条目"
                    % (stats.get("entries_parsed", 0),
                       stats.get("chars_new", 0),
                       stats.get("rejected", 0)))
                return stats

            self._diag("job=%s DONE pages=%d/%d new=%d merge=%d chars=%d plates=%d"
                       % (job_id, stats["pages"], total_pages, stats["taxa_new"],
                          stats["taxa_merged"], stats["chars_new"], stats["plates_new"]))
            self._set_job(c, job_id, stage="done", status="done",
                          taxa_new=stats["taxa_new"], taxa_merged=stats["taxa_merged"],
                          taxa_updated=stats["taxa_hit"],
                          chars_new=stats["chars_new"], images_new=stats["images_new"],
                          plates_new=stats["plates_new"],
                          finished_at=time.strftime("%Y-%m-%d %H:%M:%S"),
                          message="摄取完成：新增 %d 种，合并命中 %d 种"
                                  % (stats["taxa_new"], stats["taxa_hit"]))
            c.execute("""INSERT INTO import_log (book_id, run_at, pages_total,
                          pages_done, species_found, chars_found, status, notes)
                          VALUES (?,?,?,?,?,?,?,?)""",
                       (book_id, time.strftime("%Y-%m-%d %H:%M:%S"), total,
                        stats["pages"], stats["taxa_new"], stats["chars_new"],
                        "done", json.dumps(stats, ensure_ascii=False)))
            c.commit()
            doc.close()
            return stats
        except Exception as ex:
            self._diag("job=%s FAILED: %r" % (job_id, ex))
            try:
                self._set_job(c, job_id, status="failed", stage="error",
                              error=str(ex), message="失败: %s" % ex,
                              finished_at=time.strftime("%Y-%m-%d %H:%M:%S"))
                c.commit()
            except sqlite3.Error:
                pass
            raise
        finally:
            c.close()

    def _page_range(self, total, pages):
        if not pages:
            return range(1, total + 1)
        lo, hi = (pages.split("-") + [pages])[:2]
        return range(int(lo), min(int(hi), total) + 1)

    def _load_known_genera(self, c, known_genera):
        p = os.path.join(self.root, "db", "taxonomy_skeleton.json")
        if os.path.exists(p):
            try:
                sk = json.load(open(p, "r", encoding="utf-8"))
                for g in sk.get("genera", []):
                    known_genera.add(g)
            except (OSError, ValueError):
                pass
        for r in c.execute("SELECT name_latin FROM taxa WHERE rank='genus'"):
            if r["name_latin"]:
                known_genera.add(r["name_latin"])

    def _page_cache_path(self, slug, pno):
        """按书隔离的页面图缓存路径：work/pages/{slug}/pNNNN.jpg。

        旧逻辑用全局 work/pNNNN.jpg 且存在就不覆盖，导致第二本书
        读到第一本书同页码的图（华北野花混入昆虫索引页）。
        OCR 本身按内容哈希缓存，这里只是中间图，必须按书分开。
        """
        safe = slug or "book_unknown"
        d = os.path.join(WORK, "pages", safe)
        os.makedirs(d, exist_ok=True)
        return os.path.join(d, "p%04d.jpg" % pno)

    # ---------- 版式探测 ----------
    def _probe_layout(self, doc, rng, dpi, c, book_id, slug=""):
        """抽样若干页，统计图版页与正文页，得出版式画像。"""
        sample = []
        sample_n = 12
        step = max(1, len(rng) // sample_n)
        for i, pno in enumerate(rng):
            if i % step:
                continue
            try:
                img = self._render(doc, pno, dpi)
            except Exception:
                continue
            # 必须按书隔离页面缓存，否则会读到其他书籍同页码的图（串页）
            page_path = self._page_cache_path(slug, pno)
            items = []
            if os.path.exists(page_path):
                items = ocr_engine.ocr_page(page_path, min_conf=0.5)
            else:
                try:
                    img.convert("RGB").save(page_path, quality=90)
                    items = ocr_engine.ocr_page(page_path, min_conf=0.5)
                except (OSError, PermissionError):
                    # 缓存文件被占用：直接用内存图 OCR，样本依然有效
                    items = ocr_engine.ocr_page_from_image(img, min_conf=0.5)
            sample.append((img, items))
            if len(sample) >= sample_n:
                break
        prof = detect_layout_profile([s[0] for s in sample],
                                     [s[1] for s in sample])
        self.save_layout(c, book_id, prof)
        return prof

    def _render(self, doc, pno, dpi=200):
        idx = pno - 1
        page = doc[idx]
        zoom = dpi / 72.0
        mat = pymupdf.Matrix(zoom, zoom)
        pix = page.get_pixmap(matrix=mat, colorspace=pymupdf.csRGB)
        return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)

    def _process_page(self, doc, pno, dpi, c, book_id, job_id, slug, prof,
                      stats, prefix_index, latin_strings, fig_index,
                      plate_cells, plate_captions, known_genera, dry_run,
                      book_title="", hit_set=None, prefetched=None):
        # 命中集合：跨页累积，用于统计"本次合并到了几个不同的已有种"。
        # 必须由调用方传入 —— 它要跨整本书累积，
        # 放在方法内部新建会丢掉前面页的命中。
        if hit_set is None:
            hit_set = set()

        page_path = self._page_cache_path(slug, pno)
        if prefetched is not None and prefetched.get("page_path") == page_path:
            # 线程池已渲染并 OCR 完这一页：直接取用，避免重复渲染与 OCR
            img = prefetched["img"]
            items = prefetched["items"]
        else:
            img = self._render(doc, pno, dpi)
            # 按书隔离后可安全复用同书缓存；不存在时写入本次渲染图
            # 注意：同步盘/杀毒软件可能短暂占用缓存文件导致 PermissionError，
            # 此时跳过落盘直接用内存图 OCR，绝不能让整本书入库失败。
            if not os.path.exists(page_path):
                try:
                    img.convert("RGB").save(page_path, quality=90)
                except (OSError, PermissionError):
                    page_path = None
            if page_path and os.path.exists(page_path):
                items = ocr_engine.ocr_page(page_path, min_conf=0.55)
            else:
                items = ocr_engine.ocr_page_from_image(img, min_conf=0.55)
        lines = ocr_engine.cluster_lines(items)
        region = self._classify_region(items, lines, img)

        # 先剔除竖排页边标签（科名/属名侧标），再按栏拆开，
        # 最后合并「中文名 + 学名」的分行版式 ——
        # 这几步都会改变行的构成，所以正文段落关联必须用**同一套** lines，
        # 否则条目与描述会对错行。
        if img.width:
            lines = PE.drop_vertical_labels(lines, img.width)
        lines = [ln for col in PE.split_columns(lines, img.width) for ln in col]
        lines = PE.merge_split_zh_latin(lines, img.width)

        entries = PE.parse_page_lines(lines, merge_split=False)
        if not entries:
            return

        # 条目行下标 -> 正文段落
        entry_line_idx = []
        for i, ln in enumerate(lines):
            joined = PE._clean(" ".join(d.get("text") or "" for d in ln))
            if joined and PE.parse_line(joined):
                entry_line_idx.append(i)
        for i, e in enumerate(entries):
            if i < len(entry_line_idx):
                paras = PD.group_paragraphs_after_entry(lines, entry_line_idx[i])
                e["desc"] = PD.parse_description_block(paras)
            else:
                e["desc"] = {}

        # 拉丁名前缀索引（用于切分连写学名）
        page_strings = [e["latin"] for e in entries]
        latin_strings.extend(page_strings)
        if len(latin_strings) % 25 == 0 or not prefix_index:
            prefix_index = SL.build_prefix_index(latin_strings, min_count=2)

        # 归一化学名
        for e in entries:
            e["latin"] = self._normalize_entry_latin(e["latin"], prefix_index,
                                                     known_genera)
            if " " in e["latin"]:
                g = e["latin"].split(" ")[0]
                if re.match(r"^[A-Z][a-z]{2,19}$", g):
                    known_genera.add(g)
                # 连写学名切分成功后，阶元要重新判一次。
                #
                # 解析阶段 `detect_rank` 看到的是连写形态
                # （"Cryptotympanaatrata" 只有一个词），
                # 只能保守地判成 species（阶元待定）。
                # 切分后才知道它是真双名法 —— 这时如果中文名带
                # 阶元后缀（"某某科"），要按阶元条目处理；
                # 否则才是种。
                if e.get("joined"):
                    e["kind"] = PE.detect_rank(e["zh"], e["latin"])

        # 合并 / 新建
        page_taxa = []   # 本页解析出的物种（供"单图兜底"挂图用）
        for e in entries:
            if dry_run:
                # dry-run 也要报告解析结果 —— 否则调新书时只能看到
                # 一片 0，无法判断"是没解析出来"还是"只是没写库"。
                stats["entries_parsed"] = stats.get("entries_parsed", 0) + 1
                if e.get("zh"):
                    stats.setdefault("samples", []).append(
                        "%s | %s | %s" % (e.get("kind"), e.get("zh"),
                                           e.get("latin")))
                continue

            # 质量闸门：脏条目不入库（书名页、缺种加词、OCR 噪声）
            ok, why = self._passes_quality_gate(e)
            if not ok:
                stats["rejected"] = stats.get("rejected", 0) + 1
                self.add_issue(c, job_id, book_id, pno, "warn", "quality_gate",
                               "条目被质量闸门拒绝: %s" % why,
                               {"zh": e.get("zh"), "latin": e.get("latin"),
                                "kind": e.get("kind")})
                continue

            kind = e.get("kind") or "species"
            tid, action, mtype, score = self.resolve_taxon(
                c, e["latin"], e["zh"], kind, job_id)
            if tid is not None and kind == "species" and tid not in page_taxa:
                page_taxa.append(tid)
            if tid is None:
                tid = self._create_taxon(c, e, book_id, job_id, slug, kind, pno)
                if tid is None:
                    continue
                if kind == "species" and tid not in page_taxa:
                    page_taxa.append(tid)
                action = "created"
                self._register_key(c, tid, species_key(e["latin"], e["zh"]), kind)
                stats["taxa_new"] += 1
                self.log_merge(c, job_id, tid, e["zh"] + " " + e["latin"],
                               species_key(e["latin"], e["zh"]), mtype, score,
                               "created")
            else:
                if action == "merged":
                    stats["taxa_merged"] += 1
                    # 统计口径：
                    #   taxa_merged  = 合并事件数（同一本书里索引页+正文会重复命中）
                    #   taxa_hit     = 命中的**不同**已有物种数（真正的去重效果）
                    if tid not in hit_set:
                        hit_set.add(tid)
                        stats["taxa_hit"] = len(hit_set)
                    self.log_merge(c, job_id, tid, e["zh"] + " " + e["latin"],
                                   species_key(e["latin"], e["latin"]), mtype, score,
                                   "merged", detail=mtype)
                    self._merge_into_taxon(c, tid, e, book_id, pno)

            # 属级归类
            if kind == "species" and " " in e["latin"]:
                g = e["latin"].split(" ")[0]
                gid = self._ensure_genus(c, g)
                if gid:
                    known_genera.add(g)
                    # 不要覆盖已确定的属：合并进来的物种可能属于完全不同的
                    # 类群（如白桦角须野被误并后，属不能被改成 Betula）。
                    # 仅当目标物种尚无属时才填入。
                    c.execute(
                        """UPDATE taxa SET genus_id=? WHERE id=?
                           AND (genus_id IS NULL OR genus_id=0)""", (gid, tid))
                    c.execute(
                        """INSERT OR IGNORE INTO genus_members (genus_id, species_id)
                           VALUES (?,?)""", (gid, tid))

            # 形态描述 -> characters
            n = self._write_description(c, tid, e.get("desc") or {},
                                        book_id, pno)
            stats["chars_new"] += n

            # 图号索引
            if e.get("fig_no"):
                fig_index.setdefault(e["fig_no"], tid)
                # 同时登记数字形式，便于"39"与"39a"这类匹配
                fnum = re.sub(r"[^0-9]", "", str(e["fig_no"]))
                if fnum:
                    fig_index.setdefault(fnum, tid)

        # 图版页处理（放在合并之后 —— 这样当前页的图号已经进了索引）
        plate_id = None
        cells = []
        if region in ("plate", "mixed"):
            plate_id, cells = self._handle_plate(
                doc, pno, img, items, c, book_id, job_id, slug, stats,
                plate_captions, dry_run, book_title=book_title)
            if plate_id:
                plate_cells[(pno, plate_id)] = cells

        # 把图版上的图挂到物种上（跨页靠图号对上）
        if plate_id:
            self._attach_plate_images(c, book_id, pno, plate_id, cells,
                                      plate_captions.get(pno) or [],
                                      fig_index, stats, page_taxa=page_taxa)

        c.commit()

    def _classify_region(self, items, lines, img):
        """判定页面类型：plate / text / mixed。"""
        if not items:
            return "unknown"
        n_text = len(items)
        # 文本块数量少 + 页面尺寸大 -> 图版页
        area = max(1, img.width * img.height)
        text_area = 0
        for it in items:
            x0, y0, x1, y1 = _box_rect(it.get("box"))
            if x1 > x0:
                text_area += (x1 - x0) * max(0, y1 - y0)
        ratio = text_area / area
        # 索引/目录页：一页大量「拉丁名 + 年份」条目，绝不能当图版，
        # 否则整页文字图会被挂到每个物种名下当标本照片。
        n_year_latin = 0
        for it in items:
            t = it.get("text") or ""
            if re.search(r"(1[6-9]\d\d|20\d\d)", t) and re.search(r"[A-Z][a-z]{2,}", t):
                n_year_latin += 1
        if n_year_latin >= 15:
            return "index"
        if n_text <= 12 and ratio < 0.10:
            return "plate"
        if n_text >= 30:
            return "text"
        return "mixed"

    # ---------- 质量闸门 ----------
    # 入库前的最后一道过滤：宁可不收，也不能让脏条目污染库。
    #
    # 实测踩到的坑（第二本图鉴《北京林业昆虫图谱》）：
    #   - 书名页被当成物种："王家园昆虫 / Insects of"
    #   - 目录页只有属名："乌苏苍白牙甲 / Enochrus"（种加词被 OCR 漏掉）
    # 这类条目如果入库，会产生"种级非双名"的坏数据，
    # 还会污染同属干扰项（属名不完整的种没法参与属内辨析）。

    # 书名页的典型特征：中文名包含"图鉴/图谱/昆虫志/丛书/出版"
    RE_BOOKISH = re.compile(
        r"(图鉴|图谱|动物志|植物志|真菌志|昆虫志|丛书|出版|编著|手册|大全|写真)")

    def _is_genus_only(self, latin):
        """学名是否只有一个词（属名，没有种加词）。"""
        la = (latin or "").strip()
        return bool(la) and " " not in la and len(la) > 3 and la[0].isupper()

    def _passes_quality_gate(self, e):
        """
        返回 (通过?, 原因)。不通过就不入库，并记 issue。
        """
        zh = (e.get("zh") or "").strip()
        latin = (e.get("latin") or "").strip()
        kind = e.get("kind") or "species"

        if not zh or not latin:
            return False, "缺中文名或学名"

        # 书名页
        if self.RE_BOOKISH.search(zh) and len(zh) <= 12:
            return False, "疑似书名页条目"

        # 种级条目却只有属名
        if kind == "species" and self._is_genus_only(latin):
            return False, "种级条目缺种加词（学名仅属名）"

        # OCR 噪声过多（大量替换符）
        if re.search(r"[�]{2,}", zh + latin):
            return False, "中文名/学名 OCR 噪声过多"

        return True, ""

    # ---------- 拉丁名规范化 ----------
    def _normalize_entry_latin(self, latin, prefix_index, known_genera):
        """
        把 OCR 出来的学名规范成 "属名 种加词"。

        OCR 常把属名和种加词连写或错误插空格
        （"Anax parthenopejulis" / "Parate noderasinensis"）。
        这里复用 process_book 的切分逻辑。
        """
        if not latin:
            return latin
        try:
            import process_book as PB
            out = PB.normalize_latin(latin, known_genera, prefix_index)
        except Exception:
            out = latin.strip()
        # 仍然连写 -> 用前缀索引再切一次
        if out and " " not in out:
            try:
                g, e = SL.split_binomial(out, prefix_index, genus_hint=None)
                if g and e:
                    out = "%s %s" % (g, e)
            except Exception:
                pass
        return out or latin

    # ---------- 图版 ----------
    def _handle_plate(self, doc, pno, img, items, c, book_id, job_id, slug,
                       stats, plate_captions, dry_run, book_title=""):
        """保存整版图、切分子图、记录 plate_regions。"""
        plate_file = os.path.join(ASSETS, "plates", "%s_p%04d.jpg" % (slug, pno))
        os.makedirs(os.path.dirname(plate_file), exist_ok=True)
        if not os.path.exists(plate_file):
            try:
                img.convert("RGB").save(plate_file, quality=88)
            except (OSError, PermissionError) as ex:
                self.add_issue(c, job_id, book_id, pno, "warn", "plate_save_fail",
                               "整版图保存失败（文件被占用），已跳过: %s" % ex)
        rel = os.path.relpath(plate_file, LIBRARY_ROOT).replace("\\", "/")

        cells = []
        try:
            import plate_split as PS
            cells = PS.split_plate(img, os.path.join(ASSETS, "figures"),
                                   slug, pno)
        except Exception as ex:
            self.add_issue(c, job_id, book_id, pno, "warn", "plate_split_fail",
                           "图版切分失败: %s" % ex)

        cur = c.execute(
            """INSERT INTO plates (source_book, source_id, plate_no, book_page,
                   caption, crop_rect) VALUES (?,?,?,?,?,?)""",
            (book_title or slug, book_id, "p%d" % pno, pno,
             None, json.dumps(cells[0][2]) if cells else None))
        plate_id = cur.lastrowid
        stats["plates_new"] += 1

        # 记录子图区域
        for cell in cells:
            try:
                _cell_idx, fpath_abs, rect = cell
            except (IndexError, TypeError, ValueError):
                continue
            fpath = os.path.relpath(fpath_abs, LIBRARY_ROOT).replace("\\", "/")
            c.execute(
                """INSERT INTO plate_regions (plate_id, book_id, page_no,
                       idx_in_page, rect, file_path, role, confidence)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (plate_id, book_id, pno, _cell_idx,
                 json.dumps(rect), fpath, "unknown", 0.5))

        # 图注图号
        try:
            import process_book as PB
            plate_captions[pno] = PB.extract_plate_captions(items, cells, img)
        except Exception:
            plate_captions[pno] = []

        return plate_id, cells

    # ---------- 物种写入 ----------
    def _create_taxon(self, c, e, book_id, job_id, slug, kind, pno=None):
        cur = c.execute(
            """INSERT INTO taxa (rank, name_zh, name_latin, authority,
                   rank_level, notes, created_at, updated_at)
               VALUES (?,?,?,?,?,?,datetime('now'),datetime('now'))""",
            (kind, e["zh"], e["latin"], e.get("authority"),
             {"species": 5, "genus": 4, "family": 3, "order": 2}.get(kind, 5),
             e.get("raw")))
        tid = cur.lastrowid
        self.log_merge(c, job_id, tid, e["zh"] + " " + e["latin"],
                       species_key(e["latin"], e["zh"]), "none", 0.0, "created")
        # 记录来源（新建的种也必须可溯源）
        if book_id:
            try:
                c.execute(
                    """INSERT OR IGNORE INTO taxon_sources (taxon_id, book_id,
                           page_no, fig_no, zh_name, latin_name)
                       VALUES (?,?,?,?,?,?)""",
                    (tid, book_id, pno, e.get("fig_no"), e.get("zh"),
                     e.get("latin")))
            except sqlite3.Error:
                pass
        return tid

    def _merge_into_taxon(self, c, tid, e, book_id, pno):
        """把新书的条目合并进已有物种：补齐空字段，不覆盖已有内容。"""
        sets, vals = [], []
        for col, val in (("name_zh", e.get("zh")),
                         ("name_latin", e.get("latin")),
                         ("authority", e.get("authority"))):
            if not val:
                continue
            has = c.execute("SELECT %s FROM taxa WHERE id=?" % col,
                            (tid,)).fetchone()[0]
            if not has:
                sets.append("%s=?" % col)
                vals.append(val)
        if sets:
            c.execute("UPDATE taxa SET %s, updated_at=datetime('now') WHERE id=?"
                      % ", ".join(sets), tuple(vals) + (tid,))

        # 学名别名
        if e.get("latin"):
            alias = normalize_latin(e["latin"])
            try:
                c.execute(
                    """INSERT OR IGNORE INTO latin_aliases (taxon_id, alias, raw_form, source)
                       VALUES (?,?,?,'ingest')""", (tid, alias, e["latin"]))
            except sqlite3.Error:
                pass

        # 条目级溯源
        if book_id:
            try:
                c.execute(
                    """INSERT OR IGNORE INTO taxon_sources (taxon_id, book_id, page_no,
                           fig_no, zh_name, latin_name)
                       VALUES (?,?,?,?,?,?)""",
                    (tid, book_id, pno, e.get("fig_no"), e.get("zh"),
                     e.get("latin")))
            except sqlite3.Error:
                pass

    def _ensure_genus(self, c, genus_latin):
        """
        确保属条目存在，返回 genus_id。

        库里有就复用；没有就新建一个属级 taxa，
        这样新图鉴带来的新属也能自动进入分类骨架。
        """
        g = (genus_latin or "").strip()
        if not g or not re.match(r"^[A-Z][a-z]{2,19}$", g):
            return None
        row = c.execute(
            "SELECT id FROM taxa WHERE rank='genus' AND name_latin=?", (g,)
        ).fetchone()
        if row:
            return row["id"]
        cur = c.execute(
            """INSERT INTO taxa (rank, name_zh, name_latin, rank_level,
                   notes, created_at, updated_at)
               VALUES ('genus', ?, ?, 4, ?, datetime('now'), datetime('now'))""",
            (g, g, "属级条目（自动创建）"))
        gid = cur.lastrowid
        try:
            c.execute(
                """INSERT OR IGNORE INTO species_keys (key, taxon_id, kind, hits)
                   VALUES (?,?,'genus',1)""",
                ("L:" + normalize_latin(g), gid))
        except sqlite3.Error:
            pass
        return gid

    def _write_description(self, c, tid, desc, book_id, pno):
        """
        把正文描述写入数据库。

        流程：
          1. 保存**原始描述段落**到 `taxa.raw_description`
             —— 有了原文，将来改进抽取算法时可以重切，不必重新 OCR
          2. 用 `char_extract` 增强抽取：切出部位、极性、量度、关键度
          3. 写入 `characters`（同文本不重复插入）
        """
        n = 0
        raw_desc = ""
        try:
            import char_extract as CE
            # 清洗：剔除混入的目录行/图注行
            raw_desc = CE.clean_description(desc.get("description") or "")
        except Exception:
            raw_desc = (desc.get("description") or "").strip()
        if raw_desc:
            try:
                cur_raw = c.execute(
                    "SELECT raw_description FROM taxa WHERE id=?", (tid,)
                ).fetchone()[0]
                new_raw = raw_desc
                if cur_raw:
                    # 多本书的描述并存，用分隔符连接
                    if raw_desc not in cur_raw:
                        new_raw = (cur_raw + "\n" + raw_desc)
                c.execute("UPDATE taxa SET raw_description=? WHERE id=?",
                          (new_raw, tid))
            except sqlite3.Error:
                pass

        # 增强抽取
        try:
            import char_extract as CE
            feats = CE.extract_from_description_block(desc)
        except Exception:
            feats = []
        if not feats:
            feats = [
                {"text": (it.get("text") or "").strip(),
                 "body_part": it.get("body_part") or "整体",
                 "polarity": it.get("polarity") or "positive",
                 "weight": it.get("weight") or 2,
                 "measurable": 1 if it.get("measurement") else 0,
                 "measurement": it.get("measurement")}
                for it in (desc.get("characters") or [])
                if (it.get("text") or "").strip()
            ]

        for item in feats:
            text = (item.get("text") or "").strip()
            if not text or len(text) < 3:
                continue
            dup = c.execute(
                "SELECT id FROM characters WHERE taxon_id=? AND char_text=?",
                (tid, text)).fetchone()
            if dup:
                # 已存在 -> 补齐缺失的增强字段
                c.execute(
                    """UPDATE characters SET
                           body_part=COALESCE(NULLIF(body_part,''), ?),
                           polarity=CASE WHEN polarity='neutral' THEN ? ELSE polarity END,
                           weight=CASE WHEN weight<2 THEN ? ELSE weight END,
                           measurable=CASE WHEN measurable=0 THEN ? ELSE measurable END,
                           measurement=COALESCE(measurement, ?)
                       WHERE id=?""",
                    (item.get("body_part") or "整体",
                     item.get("polarity") or "positive",
                     item.get("weight") or 2,
                     item.get("measurable") or 0,
                     item.get("measurement"), dup["id"]))
                continue
            part = item.get("body_part") or "整体"
            weight = item.get("weight") or 2
            measurable = 1 if item.get("measurement") else 0
            cur = c.execute(
                """INSERT INTO characters (taxon_id, body_part, char_text,
                       polarity, weight, measurable, measurement, page_ref)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (tid, part, text, item.get("polarity") or "positive", weight,
                 measurable, item.get("measurement"), pno))
            cid = cur.lastrowid
            try:
                c.execute(
                    """INSERT OR IGNORE INTO character_sources (character_id,
                           book_id, page_no, raw_text)
                       VALUES (?,?,?,?)""",
                    (cid, book_id, pno, text))
            except sqlite3.Error:
                pass
            n += 1
        return n

    # ---------- 图片挂载 ----------
    def _match_fig(self, fig, fig_index):
        """
        把图注图号匹配到物种 id。

        图注可能是 "39"、"39a"、"图39"；正文条目的图号格式各异。
        这里做逐级放宽：精确 -> 去前缀数字 -> 数字相等。
        """
        if not fig:
            return None
        f = str(fig).strip()
        if f in fig_index:
            return fig_index[f]
        num = re.sub(r"[^0-9]", "", f)
        if num and num in fig_index:
            return fig_index[num]
        # 数字相等（"39a" -> "39"）
        if num:
            for k, v in fig_index.items():
                if re.sub(r"[^0-9]", "", str(k)) == num:
                    return v
        return None

    def _attach_plate_images(self, c, book_id, pno, plate_id, cells,
                             captions, fig_index, stats, only_missing=False,
                             page_taxa=None):
        """把图版格子挂到物种上（优先按图注图号，其次按顺序）。

        page_taxa: 本页解析出的物种 id 列表。单图页面若图号匹配失败
        （植物/鸟类图鉴常见），用本页物种兜底，避免有图却挂不上。
        """
        if not cells:
            return 0
        n = 0
        for ci, cell in enumerate(cells):
            try:
                _cell_idx, fpath_abs, rect = cell
            except (IndexError, TypeError, ValueError):
                continue
            fpath = os.path.relpath(fpath_abs, LIBRARY_ROOT).replace("\\", "/")
            fig = None
            if ci < len(captions):
                fig = captions[ci][1]
            tid = self._match_fig(fig, fig_index) if fig else None
            # 兜底：单图页面 + 图号匹配失败 + 本页恰好解析出一个物种
            # => 这张照片必然属于该物种（蘑菇/鸟类/植物图鉴常见版式）
            if tid is None and len(cells) == 1 and page_taxa and len(page_taxa) == 1:
                tid = page_taxa[0]
            if tid is None:
                continue
            exists = c.execute("SELECT id, taxon_id FROM images WHERE file_path=?",
                               (fpath,)).fetchone()
            if exists:
                # 已挂过：如果挂错了物种，这次修正
                if exists["taxon_id"] != tid and only_missing:
                    c.execute("UPDATE images SET taxon_id=? WHERE id=?",
                              (tid, exists["id"]))
                    c.execute(
                        """UPDATE plate_regions SET linked_taxon_id=?,
                               linked_image_id=? WHERE plate_id=? AND idx_in_page=?""",
                        (tid, exists["id"], plate_id, ci))
                continue
            cur = c.execute(
                """INSERT INTO images (taxon_id, plate_id, file_path, role,
                       caption, width, height, is_hero)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (tid, plate_id, fpath, "habitus", None, rect[2], rect[3], 0))
            image_id = cur.lastrowid
            c.execute(
                """INSERT OR IGNORE INTO image_sources (image_id, book_id,
                       page_no, crop_rect) VALUES (?,?,?,?)""",
                (image_id, book_id, pno, json.dumps(rect)))
            c.execute(
                """UPDATE plate_regions SET linked_taxon_id=?, linked_image_id=?
                   WHERE plate_id=? AND idx_in_page=?""",
                (tid, image_id, plate_id, ci))
            n += 1
        stats["images_new"] += n
        return n

    def _slug_of(self, book_id):
        c = self.conn()
        try:
            r = c.execute("SELECT slug FROM books WHERE id=?", (book_id,)).fetchone()
            return r["slug"] if r else "book"
        finally:
            c.close()

    def _sequential_taxon(self, c, pno, fig_index):
        return None


def _levenshtein(a, b):
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1,
                           prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


# ============================================================
# CLI
# ============================================================

def main(argv=None):
    ap = argparse.ArgumentParser(description="博物学家 · 增量图鉴摄取引擎")
    ap.add_argument("--pdf", help="图鉴 PDF 路径")
    ap.add_argument("--title", help="书名")
    ap.add_argument("--authors", help="作者")
    ap.add_argument("--publisher", help="出版社")
    ap.add_argument("--year", type=int, help="出版年")
    ap.add_argument("--pages", help="页码范围，如 1-50")
    ap.add_argument("--dpi", type=int, default=200)
    ap.add_argument("--job", type=int, help="运行已有的 job id")
    ap.add_argument("--list", action="store_true", help="列出所有摄取任务")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    eng = IngestEngine()
    if args.list:
        for j in eng.list_jobs():
            print(json.dumps(j, ensure_ascii=False))
        return 0
    if args.job:
        stats = eng.run(args.job, pages=args.pages, dpi=args.dpi,
                        dry_run=args.dry_run)
        print(json.dumps(stats, ensure_ascii=False, indent=2))
        return 0
    if not args.pdf:
        ap.print_help()
        return 1

    job_id = eng.submit(args.pdf, title=args.title, authors=args.authors,
                        publisher=args.publisher, year=args.year)
    print("job id =", job_id)
    stats = eng.run(job_id, pages=args.pages, dpi=args.dpi, dry_run=args.dry_run)
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
