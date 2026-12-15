"""
博物学家 · 图鉴入库任务管理
==========================
把"喂一本新图鉴"这件事变成可被网页调用的后台任务。

为什么需要独立模块
------------------
入库是**长耗时**操作：一本图鉴 500+ 页，OCR 每页约 10 秒，
整本要跑一两个小时。HTTP 请求不可能同步等那么久，
所以必须做成"提交任务 -> 后台跑 -> 轮询状态"的模式。

任务状态
--------
    queued  排队中
    running 处理中（带进度）
    done    完成（带统计）
    failed  失败（带错误信息）
    interrupted 服务重启导致中断（可续跑）
    cancelled   用户取消

状态持久化在 db/ingest_tasks.json，重启服务器不丢。
"""

import os
import re
import sys
import json
import time
import uuid
import threading
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")
# 打包运行时由 launcher 指定可写数据目录
DATA = os.environ.get("NATURALIST_DATA") or ROOT
# 打包（冻结）时 sys.executable 是 exe 本身，不能用 `exe -u script.py` 拉子进程：
# exe 不认识 -u 与脚本路径，会直接报 unrecognized arguments。冻结时改走
# launcher 的 --ingest-worker 哨兵，由 exe 自己重新进入完成入库。
FROZEN = bool(getattr(sys, "frozen", False))
STATE_PATH = os.path.join(DATA, "db", "ingest_tasks.json")
UPLOAD_DIR = os.path.join(DATA, "work", "uploads")


# ============================================================
# 任务状态存储
# ============================================================

class TaskStore:
    """入库任务的内存 + 磁盘状态存储。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.tasks = {}
        self.running = {}          # tid -> Popen（本进程内正在跑的子进程）
        self._load()
        self._recover()

    def _recover(self):
        """启动时把上次残留的 running/queued 任务标记为中断。

        服务重启后，旧的后台子进程已不存在，任务会永远停在 running。
        标记为 interrupted 后用户可点「续跑」重试。
        """
        changed = False
        for t in self.tasks.values():
            if t.get("status") in ("running", "queued"):
                t["status"] = "interrupted"
                t["error"] = "服务已重启，任务被中断（可点「续跑」继续）"
                changed = True
        if changed:
            self._save()

    def _load(self):
        if not os.path.exists(STATE_PATH):
            return
        try:
            with open(STATE_PATH, "r", encoding="utf-8") as f:
                self.tasks = json.load(f)
        except Exception as e:
            print("入库任务状态载入失败（忽略）:", e)
            self.tasks = {}

    def _save(self):
        # 状态文件位于百度同步盘目录，os.replace 偶尔会撞上同步盘/杀毒
        # 短暂锁定（PermissionError 13），历史上这会让**已经成功完成**的
        # 入库任务被误标为 failed。这里做多次退避重试，绝不因写状态失败
        # 而打断入库主流程。
        os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
        tmp = STATE_PATH + ".tmp"
        blob = json.dumps(self.tasks, ensure_ascii=False, indent=2)
        last = None
        for i in range(8):
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    f.write(blob)
                os.replace(tmp, STATE_PATH)
                return True
            except (OSError, PermissionError) as ex:
                last = ex
                time.sleep(0.15 * (i + 1))
        # Sync folder may hold the file for a while: keep the in-memory state
        # (so progress still works) and log once; final save on task finish.
        try:
            print("任务状态暂存失败（同步盘占用），稍后重试:", last)
        except Exception:
            pass
        return False

    def flush(self):
        """强制写盘（任务结束等关键节点）。"""
        with self.lock:
            return self._save()

    def create(self, pdf_path, title=None, authors=None, year=None,
               publisher=None, pages=None, engine="ingest"):
        tid = uuid.uuid4().hex[:12]
        task = {
            "id": tid,
            "pdf": pdf_path,
            "title": title or os.path.splitext(os.path.basename(pdf_path))[0],
            "authors": authors,
            "year": year,
            "publisher": publisher,
            "pages": pages,
            "engine": engine,
            "status": "queued",
            "progress": "",
            "pages_done": 0,
            "pages_total": 0,
            "created_at": time.time(),
            "started_at": None,
            "finished_at": None,
            "stats": None,
            "error": None,
        }
        with self.lock:
            self.tasks[tid] = task
            self._save()
        return task

    def update(self, tid, **fields):
        with self.lock:
            t = self.tasks.get(tid)
            if not t:
                return None
            t.update(fields)
            self._save()
            return t

    def get(self, tid):
        with self.lock:
            return self.tasks.get(tid)

    def list(self):
        with self.lock:
            out = []
            for t in self.tasks.values():
                # 旧任务无 pages_* 字段：从 progress 文本里回填页码，供进度条显示
                if not t.get("pages_total"):
                    m = re.search(r"p(\d+)/(\d+)", t.get("progress") or "")
                    if m:
                        t["pages_done"] = int(m.group(1))
                        t["pages_total"] = int(m.group(2))
                out.append(t)
            return sorted(out, key=lambda t: t.get("created_at", 0), reverse=True)


TASKS = TaskStore()


# ============================================================
# 后台执行
# ============================================================

_PAGE_RE = re.compile(r"p(\d+)/(\d+)")


_LAST_PROGRESS_SAVE = [0.0]   # [monotonic] 上次进度落盘时间


def _log_buffer(tid, line):
    """把子进程输出转成任务进度，并解析页码给前端进度条。

    注意：ingest_tasks.json 位于百度同步盘目录，每行输出都写盘会
    频繁撞上文件占用（PermissionError 13），历史上导致已完成的入库
    任务被误标为 failed。这里改为节流写盘：仅当页码推进或距上次
    落盘超过 3 秒时才写，进度本身仍逐行更新在内存里。
    """
    line = line.rstrip()
    if not line:
        return
    with TASKS.lock:
        t = TASKS.tasks.get(tid)
        if not t:
            return
        t["progress"] = line[-400:]
        changed = False
        m = _PAGE_RE.search(line)
        if m:
            try:
                done, total = int(m.group(1)), int(m.group(2))
                if done != t.get("pages_done") or total != t.get("pages_total"):
                    t["pages_done"] = done
                    t["pages_total"] = total
                    changed = True
            except ValueError:
                pass
        now = time.monotonic()
        if changed or now - _LAST_PROGRESS_SAVE[0] >= 3.0:
            _LAST_PROGRESS_SAVE[0] = now
            TASKS._save()   # 已持有 self.lock，直接调用内部保存


def _friendly_error(raw, returncode=None):
    """把子进程原始输出（含乱码的旧版 exe 参数错误）翻译成可读中文。

    旧版打包时任务子进程用 `exe -u ingest_engine.py ...` 启动，exe 不认识
    -u 与脚本路径，直接退出并打印 unrecognized arguments（中文路径在
    控制台编码下还会乱码）。这类失败不是用户文件的问题，统一提示为
    「打包版启动入口错误，请点续跑用新版重新入库」。
    """
    blob = raw or ""
    if "unrecognized arguments" in blob or "ingest_engine.py --pdf" in blob or "process_book.py --pdf" in blob:
        return ("启动失败：打包版入库子进程入口错误（旧版 exe 以脚本参数方式启动失败，"
                "并非图鉴文件问题）。已修复，请点「续跑」用新版重新入库。")
    if "file is not a database" in blob or "database disk image is malformed" in blob:
        return ("失败原因：图鉴库数据库文件损坏（多因同步盘同步了 -wal/-shm 临时文件造成冲突）。"
                "新版已改用同步安全的存储模式，请先关闭正在运行的博物学家训练营，"
                "删除图鉴库 db 目录下的 .db-wal / .db-shm 文件后，再点「续跑」重试。")
    if "PermissionError" in blob or "拒绝访问" in blob:
        # 常见根因：页面缓存/图版图片被百度同步盘或杀毒软件短暂占用。
        # 新版已对这些写盘操作做降级（改用内存 OCR / 跳过该图），一般不会
        # 再让整本书失败；若仍发生，把原始错误尾部一并展示便于定位。
        tail = " | ".join(x.strip() for x in blob.splitlines()[-3:] if x.strip())
        return ("文件被占用或无权访问（多见于同步盘/杀毒软件占用页面缓存）。"
                "新版已自动降级处理，请点「续跑」重试；若仍失败，请把以下信息反馈："
                + tail[:180])
    for key, msg in [
        ("FileNotFoundError", "失败原因：找不到所需文件（PDF 或数据库路径不存在），请确认文件未被移动后重试。"),
        ("MemoryError", "失败原因：内存不足，入库进程被终止。可尝试页数较少的文件，或重启软件后重试。"),
        ("EOFError", "失败原因：PDF 文件读取中断，可能文件不完整或已损坏，请重新上传完整的 PDF。"),
    ]:
        if key in blob:
            return msg
    txt = "\n".join(l for l in blob.splitlines() if l.strip())
    if not txt:
        return "入库子进程无输出即退出（退出码 %s），请查看日志或点击续跑重试。" % (
            returncode if returncode is not None else "?")
    return txt[-1200:]


# OCR 是内存/CPU 密集型：多个入库子进程并行会同时加载多份 ONNX 模型，
# 在 16GB 但仅剩 2GB 可用的机器上必然 OOM（表现为任务频繁中断/失败）。
# 同一时刻只允许一个任务真正跑，其余排队等待。
_INGEST_GATE = threading.Lock()


def run_task(tid):
    """
    后台线程入口：以子进程方式跑摄取。

    之所以用子进程而不是同进程 import：
      1. OCR 是重量级 C++ 推理，同进程跑会拖慢 HTTP 响应
      2. 子进程崩溃不会带走服务器
      3. 可以随时 kill 掉跑飞的任务

    引擎选择：
      - engine="ingest"（默认）-> tools/ingest_engine.py
        带跨书去重合并、版式自适应、任务落库，是"喂新图鉴"的主路径。
      - engine="legacy" -> tools/process_book.py
        早期的单书全量处理器，保留用于对照与回溯。
    """
    task = TASKS.get(tid)
    if not task:
        return

    # 排队等锁：同时只允许一个入库子进程运行（OCR 极吃内存）。
    # 等待期间状态保持 queued，前端会显示「排队中」。
    TASKS.update(tid, status="queued", progress="正在等待其他入库任务完成…")
    _INGEST_GATE.acquire()
    try:
        # 等待期间用户可能点了取消/或另一线程已处理，重新读取状态
        cur = TASKS.get(tid)
        if not cur or cur.get("status") in ("cancelled", "done"):
            return
        return _run_task_locked(tid, cur)
    finally:
        _INGEST_GATE.release()


def _run_task_locked(tid, task):
    """持有入库锁时的实际执行逻辑（从 run_task 拆出）。"""
    if not os.path.exists(task["pdf"]):
        TASKS.update(tid, status="failed", finished_at=time.time(),
                     error="找不到 PDF 文件（可能已被删除）：%s" % task["pdf"])
        return

    TASKS.update(tid, status="running", started_at=time.time(),
                 error=None, progress="")

    engine = task.get("engine") or "ingest"
    if FROZEN:
        # 打包版：exe 是自己的解释器，用 --ingest-worker 哨兵重进本程序。
        # 子命令 ingest / legacy 区分走新引擎还是旧引擎（旧引擎仅回溯对照用）。
        if engine == "legacy":
            cmd = [sys.executable, "--ingest-worker", "legacy",
                   "--pdf", task["pdf"], "--book", task["title"]]
        else:
            cmd = [sys.executable, "--ingest-worker", "ingest",
                   "--pdf", task["pdf"], "--title", task["title"]]
    elif engine == "legacy":
        cmd = [
            sys.executable, "-u", os.path.join(TOOLS, "process_book.py"),
            "--pdf", task["pdf"],
            "--book", task["title"],
        ]
    else:
        cmd = [
            sys.executable, "-u", os.path.join(TOOLS, "ingest_engine.py"),
            "--pdf", task["pdf"],
            "--title", task["title"],
        ]
    if task.get("authors"):
        cmd += ["--authors", task["authors"]]
    if task.get("year"):
        cmd += ["--year", str(task["year"])]
    if task.get("publisher"):
        cmd += ["--publisher", task["publisher"]]
    if task.get("pages"):
        cmd += ["--pages", task["pages"]]

    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace",
            cwd=ROOT)
        with TASKS.lock:
            TASKS.running[tid] = proc
        out = []
        read_error = None
        try:
            for line in proc.stdout:
                out.append(line)
                try:
                    _log_buffer(tid, line)
                except Exception:
                    # 状态落盘失败（同步盘占用）绝不能中断 stdout 读取，
                    # 否则已完成的入库任务会被误判为失败。
                    pass
        except Exception as ex:
            # 管道读取异常（编码/同步盘占用等）：仍等待子进程结束，
            # 以真实退出码判定成败，不把已完成的任务误标为失败。
            read_error = ex
        proc.wait()
        with TASKS.lock:
            TASKS.running.pop(tid, None)

        # 从输出末尾解析统计
        stats = None
        for line in reversed(out):
            m = re.search(r"完成:\s*(\{.*\})", line)
            if m:
                try:
                    stats = json.loads(m.group(1))
                except Exception:
                    stats = None
                break
        if stats is None:
            # 新引擎直接打印 JSON
            for line in reversed(out):
                line = line.strip()
                if line.startswith("{") and line.endswith("}"):
                    try:
                        stats = json.loads(line)
                        break
                    except Exception:
                        pass

        # 输出末尾的 JSON 统计没有页码，进度会停在最后一个 10 页
        # 里程碑（如 190/193），成功收尾时把页码补齐，避免前端显示
        # 「成功却只有 98%」的怪象。
        final_pages = None
        if stats and isinstance(stats.get("pages"), int):
            total = t_total = (TASKS.get(tid) or {}).get("pages_total") or 0
            if stats["pages"] >= total and total > 0:
                final_pages = total
        if proc.returncode == 0:
            fields = {"status": "done", "finished_at": time.time(),
                      "stats": stats or {}}
            if final_pages is not None:
                fields["pages_done"] = final_pages
            if read_error is not None:
                fields["note"] = "进度读取中断（不影响入库结果）：%s" % read_error
            TASKS.update(tid, **fields)
        else:
            err = "\n".join(out[-8:]) if out else ""
            TASKS.update(tid, status="failed", finished_at=time.time(),
                         error=_friendly_error(err, proc.returncode))
    except Exception as e:
        TASKS.update(tid, status="failed", finished_at=time.time(),
                     error=repr(e))


def start_task(pdf_path, **kw):
    """创建并启动一个入库任务，返回任务 dict。"""
    task = TASKS.create(pdf_path, **kw)
    t = threading.Thread(target=run_task, args=(task["id"],), daemon=True)
    t.start()
    return task


def resume_task(tid):
    """续跑一个被中断/失败的任务：复用原任务记录，重新启动子进程。

    新引擎按 job 幂等续跑（同一 PDF 已处理页会跳过），不会重复入库。
    """
    task = TASKS.get(tid)
    if not task:
        return None
    if task.get("status") in ("running", "queued"):
        return task
    TASKS.update(tid, status="queued", error=None)
    t = threading.Thread(target=run_task, args=(tid,), daemon=True)
    # （续跑复用原记录；页码进度会在新进程输出时刷新）
    t.start()
    return TASKS.get(tid)


def cancel_task(tid):
    """终止一个正在运行的任务。"""
    with TASKS.lock:
        proc = TASKS.running.get(tid)
    if proc:
        try:
            proc.terminate()
        except Exception:
            pass
        TASKS.update(tid, status="cancelled", finished_at=time.time())
        return True
    return False


# ============================================================
# 文件名清洗
# ============================================================

_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe_filename(name, fallback="upload.pdf"):
    """把用户上传的文件名洗成安全的磁盘文件名（保留中文）。"""
    name = _BAD_CHARS.sub("_", (name or "").strip())
    name = name.replace("..", "_")
    if not name:
        return fallback
    if not name.lower().endswith(".pdf"):
        name += ".pdf"
    return name


def guess_title(filename):
    """从文件名推断书名：去掉编号、版本号等噪音后缀。"""
    base = os.path.splitext(filename)[0]
    base = re.sub(r"[_\-]?\d{6,}.*$", "", base)
    base = re.sub(r"[_\-]?编号\s*\d+.*$", "", base)
    base = re.sub(r"[_\-]?v\d+.*$", "", base)
    base = re.sub(r"[_\-]?\d{4}版.*$", "", base)
    base = re.sub(r"\s+", " ", base).strip(" _-")
    return base or os.path.splitext(filename)[0]


def guess_authors(filename):
    """从文件名推断作者：形如 "书名_张三_李四.pdf" 的尾部中文段。"""
    base = os.path.splitext(filename)[0]
    parts = re.split(r"[_\-]", base)
    tail = [p for p in parts[-2:] if re.match(r"^[\u4e00-\u9fa5]{2,4}$", p)]
    if len(tail) == 2:
        return ",".join(tail)
    return None


def save_upload(raw_bytes, filename):
    """
    保存上传的 PDF 到 work/uploads/。

    返回 (保存路径, 文件大小)。文件过大直接拒绝。
    """
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    fname = safe_filename(filename)
    # 加时间戳避免同名覆盖
    stem, ext = os.path.splitext(fname)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    final = f"{stem}_{stamp}{ext}"
    path = os.path.join(UPLOAD_DIR, final)
    with open(path, "wb") as f:
        f.write(raw_bytes)
    return path, len(raw_bytes)


# ============================================================
# 书目摘要（给网页展示）
# ============================================================

def books_summary(db_path):
    """读数据库里的书目与贡献统计。"""
    import sqlite3
    if not os.path.exists(db_path):
        return []
    c = sqlite3.connect(db_path)
    c.row_factory = sqlite3.Row
    try:
        rows = c.execute("""
            SELECT b.id, b.title, b.authors, b.publisher, b.year,
                   b.page_count, b.slug, b.status, b.file_path,
                   (SELECT COUNT(DISTINCT ts.taxon_id) FROM taxon_sources ts
                     WHERE ts.book_id = b.id) AS taxa,
                   (SELECT COUNT(DISTINCT ci.id) FROM characters ci
                     JOIN taxon_sources ts2 ON ts2.taxon_id = ci.taxon_id
                    WHERE ts2.book_id = b.id) AS chars,
                   (SELECT COUNT(DISTINCT im.id) FROM images im
                     JOIN taxon_sources ts3 ON ts3.taxon_id = im.taxon_id
                    WHERE ts3.book_id = b.id) AS imgs
              FROM books b
             WHERE b.status = 'active'
          ORDER BY b.id""").fetchall()
        return [dict(r) for r in rows]
    finally:
        c.close()
