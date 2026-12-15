"""
博物学家 · 本地 API 服务
======================
轻量 HTTP 服务，为网页前端提供数据与训练接口。
零外部依赖，仅用标准库 + SQLite。

启动:
    python tools/serve.py --port 8848
"""
import os
import time
import sys
import json
import random
import re
import sqlite3
import argparse
import json
import threading
import mimetypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "db"))

import dao
import ingest_tasks

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 打包为 exe 时 __file__ 指向临时解包目录，web/ 等只读资源在那里；
# 可写数据（数据库、上传、进度）放到 launcher 指定的数据目录。
if getattr(sys, "frozen", False) and getattr(sys, "_MEIPASS", None):
    ROOT = sys._MEIPASS
# 打包为 exe 时，可写数据（数据库、上传、进度）放在数据目录；
# 由 launcher.py 通过环境变量指定，源码运行时就是项目根目录。
DATA = os.environ.get("NATURALIST_DATA") or ROOT
# 图鉴库根目录：存放题库数据库与标本图片（打包时可外置）
LIBRARY = os.environ.get("NATURALIST_LIBRARY") or DATA
# 标本图片根目录：打包版由 launcher 指向图鉴库所在目录
ASSETS_ROOT = os.environ.get("NATURALIST_ASSETS") or ROOT
WEB_DIR = os.path.join(ROOT, "web")

# 调试开关：serve.py --debug 时打印出题内部状态
DEBUG = "--debug" in sys.argv


class Store:
    """
    用户进度存储。

    早期版本纯内存，重启即丢；现改为 SQLite 持久化，
    训练记录是长期积累的资产，不能因一次关服而消失。

    表结构（自行创建，不依赖 schema.sql 的建库流程）：
        user_state(name PK, payload JSON)
      payload 内含 xp / streak / mastered / wrong / history。
    """

    DB_PATH = os.path.join(DATA, "db", "progress.db")

    def __init__(self):
        self.lock = threading.Lock()
        self.users = {}
        self.next_id = 1
        self._load()

    def _conn(self):
        c = sqlite3.connect(self.DB_PATH, timeout=15)
        c.row_factory = sqlite3.Row
        # 图鉴库/进度库常放在百度网盘等同步目录：WAL 的 -wal/-shm 会被同步冲突损坏
        # （file is not a database / disk image is malformed），故统一用 DELETE 日志。
        c.execute("PRAGMA journal_mode=DELETE")
        c.execute("PRAGMA busy_timeout=15000")
        c.execute("""CREATE TABLE IF NOT EXISTS user_state (
                        name TEXT PRIMARY KEY,
                        payload TEXT NOT NULL,
                        updated_at TEXT DEFAULT (datetime('now'))
                    )""")
        return c

    def _load(self):
        if not os.path.exists(self.DB_PATH):
            return
        try:
            c = self._conn()
            for row in c.execute("SELECT name, payload FROM user_state"):
                try:
                    d = json.loads(row["payload"])
                    d["mastered"] = set(d.get("mastered", []))
                    d["collection"] = set(d.get("collection", []))
                    d.setdefault("expeditions", {})
                    d.setdefault("companions", {})
                    d.setdefault("companion_id", None)
                    d.setdefault("companion_last", {})
                    self.users[row["name"]] = d
                    self.next_id = max(self.next_id, d.get("id", 0) + 1)
                except Exception:
                    continue
            c.close()
        except Exception as e:
            print("进度载入失败（忽略）:", e)

    def _save(self, name):
        u = self.users.get(name)
        if not u:
            return
        payload = dict(u)
        payload["mastered"] = sorted(u["mastered"])
        payload["collection"] = sorted(u.get("collection", set()))
        try:
            c = self._conn()
            c.execute(
                """INSERT INTO user_state (name, payload, updated_at)
                   VALUES (?,?,datetime('now'))
                   ON CONFLICT(name) DO UPDATE SET
                     payload=excluded.payload, updated_at=datetime('now')""",
                (name, json.dumps(payload, ensure_ascii=False)))
            c.commit()
            c.close()
        except Exception as e:
            print("进度保存失败（忽略）:", e)

    def ensure_user(self, name):
        with self.lock:
            if name not in self.users:
                self.users[name] = {
                    "id": self.next_id,
                    "name": name,
                    "level": 1,
                    "xp": 0,
                    "streak": 0,
                    "mastered": set(),
                    "wrong": {},
                    "history": [],
                    # 野外考察剧情：已通关的考察点 id；每点若干局取得最佳星数
                    "expeditions": {},
                    # 标本卡收集：已采集的物种 id
                    "collection": set(),
                    # 精灵伙伴：当前伙伴物种 id 与每只伙伴的养成记录
                    "companion_id": None,
                    "companions": {},
                    "companion_last": {},
                }
                self.next_id += 1
                self._save(name)
            return self.users[name]

    def persist(self, name):
        with self.lock:
            self._save(name)


STORE = Store()

LEVEL_TITLES = [
    (0, "初识博物"), (100, "博物爱好者"),
    (300, "博物小咖"), (700, "博物大咖"),
]


def title_for_xp(xp):
    t = "初识博物"
    for th, name in LEVEL_TITLES:
        if xp >= th:
            t = name
    return t

# ============================================================
# 精灵伙伴（宠物小精灵式养成）
# 伙伴 = 已采集的某个物种；答题得经验升级，跨阶段触发进化；
# 喂食/摸头/特训为互动动作（带冷却）。数据存 user payload 的
# companions 字典：{taxon_id(str): {exp, bond, fed, patted, trained}}
# fed/patted/trained 为上次互动时间戳（秒）。
# ============================================================
COMPANION_STAGES = [
    # (最低等级, 阶段名)
    (1, "幼体"), (5, "成长"), (10, "蜕变"), (16, "成熟"), (20, "完全体"),
]
COMPANION_INTERACT = {
    # action: (冷却秒, 经验, 亲密度, 提示语)
    "feed":  (3600, 8, 3, "吃饱啦，肚子圆鼓鼓的！"),
    "pat":   (60, 0, 5, "被摸摸头，开心得直晃触角！"),
    "train": (1800, 15, 1, "特训结束，经验值提升了！"),
}


def companion_level(exp):
    """由累计经验推等级：到 L 级需 25*L*L 累计经验（2级100 / 5级625 / 20级封顶）。"""
    lvl = 1
    while lvl < 20 and exp >= 25 * (lvl + 1) * (lvl + 1):
        lvl += 1
    return lvl


def companion_exp_next(lvl):
    return 25 * (lvl + 1) * (lvl + 1) if lvl < 20 else None


def companion_stage(lvl):
    name = COMPANION_STAGES[0][1]
    for th, nm in COMPANION_STAGES:
        if lvl >= th:
            name = nm
    return name


def _companion_rec(u, tid):
    comps = u.setdefault("companions", {})
    key = str(tid)
    if key not in comps:
        comps[key] = {"exp": 0, "bond": 10, "fed": 0, "patted": 0, "trained": 0}
    return comps[key]


def companion_apply_gain(u, tid, gain):
    """给伙伴加经验；返回 (经验增量, 是否升级, 是否进化, 旧阶段, 新阶段, 伙伴快照)。"""
    rec = _companion_rec(u, tid)
    old_lvl = companion_level(rec["exp"])
    old_stage = companion_stage(old_lvl)
    rec["exp"] += int(gain)
    new_lvl = companion_level(rec["exp"])
    new_stage = companion_stage(new_lvl)
    snap = _companion_snapshot(u, tid, rec)
    return int(gain), new_lvl > old_lvl, new_stage != old_stage, old_stage, new_stage, snap


def _companion_snapshot(u, tid, rec=None):
    if rec is None:
        rec = (u.get("companions") or {}).get(str(tid))
    if not rec:
        return None
    lvl = companion_level(rec["exp"])
    # 确定性种族值：由物种 id 派生，保证同一物种属性稳定、不同物种有差异
    seed = (int(tid) * 2654435761) % 100000
    stats = {
        "hp": 40 + lvl * 5 + seed % 12,
        "atk": 12 + lvl * 2 + (seed // 7) % 12,
        "def": 10 + lvl * 2 + (seed // 13) % 10,
        "spd": 12 + lvl * 2 + (seed // 29) % 12,
        "bond": rec.get("bond", 10),
    }
    nxt = companion_exp_next(lvl)
    cur_base = 25 * lvl * lvl if lvl > 1 else 0
    pct = 100 if nxt is None else round(100 * (rec["exp"] - cur_base) / max(1, nxt - cur_base), 1)
    now = time.time()
    cds = {}
    for act, (cd, _e, _b, _m) in COMPANION_INTERACT.items():
        last = rec.get({"feed": "fed", "pat": "patted", "train": "trained"}[act], 0) or 0
        cds[act] = max(0, int(last + cd - now)) if last else 0
    return {
        "taxon_id": int(tid), "level": lvl, "exp": rec["exp"],
        "stage": companion_stage(lvl), "stats": stats,
        "exp_next": nxt, "exp_progress": pct, "cooldowns": cds,
    }


def companion_json(u):
    """当前伙伴的完整展示数据（名称/学名/目/代表图在后端补齐，前端只渲染）。"""
    tid = u.get("companion_id")
    if not tid:
        return None
    snap = _companion_snapshot(u, tid)
    if not snap:
        return None
    try:
        c = dao.connect()
        row = c.execute(
            """SELECT t.name_zh, t.name_latin, o.name_zh AS order_zh,
                      (SELECT i.file_path FROM images i WHERE i.taxon_id=t.id
                        AND i.is_hero=1 AND i.file_path LIKE 'assets/figures/%' LIMIT 1) AS img
               FROM taxa t LEFT JOIN taxa o ON o.id=t.order_id WHERE t.id=?""",
            (tid,)).fetchone()
        c.close()
        if row:
            snap.update({"name_zh": row["name_zh"], "name_latin": row["name_latin"],
                         "order_zh": row["order_zh"], "image": row["img"]})
    except Exception:
        pass
    return snap



class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass  # 静默

    # ---------- 基础 ----------
    def _send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path):
        if not os.path.isfile(path):
            self.send_error(404)
            return
        ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        with open(path, "rb") as f:
            data = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        # 前端资源不缓存：迭代时改完刷新即生效
        # （图片资源仍可长缓存，见 /assets/ 分支）
        self.send_header("Cache-Control", "no-store, must-revalidate")
        self.end_headers()
        self.wfile.write(data)

    def _serve_static(self, rel):
        rel = unquote(rel).lstrip("/")
        if rel == "":
            rel = "index.html"
        full = os.path.normpath(os.path.join(WEB_DIR, rel))
        if not full.startswith(WEB_DIR):
            self.send_error(403)
            return
        self._send_file(full)

    # ---------- 路由 ----------
    def do_GET(self):
        try:
            self._route_get()
        except Exception as e:
            import traceback
            traceback.print_exc()
            try:
                self._send_json({"error": str(e)}, 500)
            except Exception:
                pass

    def _route_get(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        p = u.path

        if p == "/api/version":
            import version as VER
            return self._send_json({"version": VER.VERSION,
                                    "name": VER.APP_NAME,
                                    "note": VER.RELEASE_NOTE})

        if p == "/api/stats":
            conn = dao.connect()
            return self._send_json(dao.get_stats(conn))

        if p == "/api/search-chars":
            conn = dao.connect()
            kw = (q.get("q") or [""])[0]
            if not kw:
                return self._send_json({"items": []})
            return self._send_json({"items": dao.search_characters(conn, kw)})

        if p == "/api/query/filters":
            """查询面板用：返回目/科/属/图鉴下拉选项。"""
            conn = dao.connect()
            try:
                orders = dao.rows_to_dicts(conn.execute(
                    "SELECT id,name_zh FROM taxa WHERE rank='order' AND name_zh<>'' ORDER BY name_zh"))
                families = dao.rows_to_dicts(conn.execute(
                    "SELECT id,name_zh FROM taxa WHERE rank='family' AND name_zh<>'' ORDER BY name_zh"))
                genera = dao.rows_to_dicts(conn.execute(
                    "SELECT id,name_zh,name_latin FROM taxa WHERE rank='genus' ORDER BY name_zh"))
                books = dao.rows_to_dicts(conn.execute(
                    "SELECT id,title FROM books ORDER BY title"))
                return self._send_json({"orders": orders, "families": families,
                                        "genera": genera, "books": books})
            finally:
                conn.close()

        if p == "/api/query/species":
            """多条件物种查询：名称 / 学名 / 目 / 科 / 属 / 图鉴 / 特征 / 分布。"""
            conn = dao.connect()
            try:
                kw = (q.get("q") or [""])[0].strip()
                where = ["t.rank = 'species'"]
                args = []
                if kw:
                    where.append("(t.name_zh LIKE ? OR t.name_latin LIKE ? OR t.name_en LIKE ?)")
                    like = f"%{kw}%"
                    args += [like, like, like]
                for key, col in (("order", "t.order_id"), ("family", "t.family_id"),
                                 ("genus", "t.genus_id")):
                    v = (q.get(key) or [""])[0]
                    if v.isdigit():
                        where.append(f"{col} = ?")
                        args.append(int(v))
                book = (q.get("book") or [""])[0]
                if book.isdigit():
                    where.append("EXISTS (SELECT 1 FROM taxon_sources ts WHERE ts.taxon_id=t.id AND ts.book_id=?)")
                    args.append(int(book))
                char = (q.get("char") or [""])[0].strip()
                if char:
                    where.append("EXISTS (SELECT 1 FROM characters c WHERE c.taxon_id=t.id AND c.char_text LIKE ?)")
                    args.append(f"%{char}%")
                dist = (q.get("dist") or [""])[0].strip()
                if dist:
                    where.append("(t.distribution_cn LIKE ? OR t.distribution_global LIKE ?)")
                    args.append(f"%{dist}%"); args.append(f"%{dist}%")
                limit = min(500, int((q.get("limit") or ["120"])[0]))
                sql = """SELECT t.id,t.name_zh,t.name_latin,t.rank,t.order_id,t.family_id,
                        t.genus_id,t.distribution_cn,t.habitat,t.rarity,
                        (SELECT i.file_path FROM images i WHERE i.taxon_id=t.id AND i.is_hero=1
                           AND i.file_path LIKE 'assets/figures/%' LIMIT 1) AS image,
                        (SELECT COUNT(*) FROM characters c WHERE c.taxon_id=t.id) AS n_chars
                 FROM taxa t WHERE """ + " AND ".join(where) + " ORDER BY t.name_zh LIMIT ?"
                args.append(limit)
                items = dao.rows_to_dicts(conn.execute(sql, args))
                return self._send_json({"items": items, "count": len(items)})
            finally:
                conn.close()

        if p == "/api/taxa":
            conn = dao.connect()
            kw = (q.get("q") or [None])[0]
            rank = (q.get("rank") or [None])[0]
            gid = (q.get("genus") or [None])[0]
            fid = (q.get("family") or [None])[0]
            bid = (q.get("book") or [None])[0]
            limit = int((q.get("limit") or ["60"])[0])
            offset = int((q.get("offset") or ["0"])[0])
            if bid and bid.isdigit():
                # 按图鉴筛选：该图鉴收录过的物种（taxon_sources 是权威来源表）
                conn = dao.connect()
                try:
                    rows = conn.execute(
                        "SELECT DISTINCT taxon_id FROM taxon_sources WHERE book_id=?",
                        (int(bid),)).fetchall()
                    allowed = {r[0] for r in rows}
                    data = dao.search_taxa(conn, kw, rank, gid, fid, 100000, 0)
                    data = [d for d in data if d["id"] in allowed][:limit]
                finally:
                    conn.close()
                return self._send_json({"items": data, "count": len(data)})
            try:
                data = dao.search_taxa(conn, kw, rank, gid, fid, limit, offset)
            except Exception as e:
                import traceback, sys
                print("SEARCH ERROR:", repr(e), file=sys.stderr, flush=True)
                traceback.print_exc(file=sys.stderr)
                raise
            return self._send_json({"items": data, "count": len(data)})

        if p.startswith("/api/taxon/"):
            tid = int(p.rsplit("/", 1)[1])
            conn = dao.connect()
            d = dao.get_taxon(conn, tid)
            if not d:
                return self._send_json({"error": "not found"}, 404)
            d["siblings"] = dao.get_siblings(conn, tid)
            d["confusables"] = dao.get_confusables(conn, tid)
            return self._send_json(d)

        if p == "/api/user":
            name = (q.get("name") or ["采集者"])[0]
            u = STORE.ensure_user(name)
            return self._send_json(self._user_json(u))

        if p == "/api/quiz":
            return self._build_quiz(q)

        if p == "/api/quiz/bank":
            return self._build_quiz_from_bank(q)

        if p == "/api/meta/filters":
            return self._send_json(self._filter_meta())

        if p == "/api/companion":
            name = (q.get("name") or ["采集者"])[0]
            u = STORE.ensure_user(name)
            return self._send_json({"companion": companion_json(u)})

        if p == "/api/collection":
            name = (q.get("name") or ["采集者"])[0]
            u = STORE.ensure_user(name)
            return self._send_json(self._collection_json(u))

        # ---------- 图鉴入库 ----------
        if p == "/api/ingest/books":
            return self._send_json({
                "books": ingest_tasks.books_summary(
                    os.path.join(LIBRARY, "db", "naturalist.db"))
            })

        if p == "/api/ingest/library":
            # 增量库总览：各书的贡献、合并统计、待处理问题
            return self._send_json(self._library_summary())

        if p == "/api/ingest/book-view":
            # 图鉴内容浏览：某本书的物种清单、图版页与描述
            bid = (q.get("id") or [""])[0]
            if not bid.isdigit():
                return self._send_json({"error": "缺少图鉴 id"}, 400)
            return self._send_json(self._book_view(int(bid)))

        if p == "/api/ingest/jobs":
            return self._send_json({"jobs": self._engine_jobs()})

        if p.startswith("/api/ingest/job/"):
            jid = int(p.rsplit("/", 1)[1])
            return self._send_json(self._engine_job(jid))

        if p == "/api/ingest/issues":
            return self._send_json({"issues": self._engine_issues()})

        if p == "/api/ingest/tasks":
            return self._send_json({"tasks": ingest_tasks.TASKS.list()})

        if p.startswith("/api/ingest/task/"):
            tid = p.rsplit("/", 1)[1]
            t = ingest_tasks.TASKS.get(tid)
            if not t:
                return self._send_json({"error": "not found"}, 404)
            return self._send_json(t)

        if p == "/api/ingest/scan":
            # 扫描本机图鉴目录，列出尚未入库的 PDF
            folder = (q.get("folder") or [r"D:\BaiduSyncdisk\电子书"])[0]
            known = set()
            dbp = os.path.join(LIBRARY, "db", "naturalist.db")
            if os.path.exists(dbp):
                import sqlite3
                cc = sqlite3.connect(dbp)
                for (fp,) in cc.execute(
                        "SELECT file_path FROM books WHERE file_path IS NOT NULL"):
                    if fp:
                        known.add(os.path.basename(fp))
                cc.close()
            files = []
            if os.path.isdir(folder):
                for fn in sorted(os.listdir(folder)):
                    if not fn.lower().endswith(".pdf"):
                        continue
                    full = os.path.join(folder, fn)
                    if not os.path.isfile(full):
                        continue
                    files.append({
                        "name": fn,
                        "path": full,
                        "size": os.path.getsize(full),
                        "ingested": fn in known,
                        "guess_title": ingest_tasks.guess_title(fn),
                        "guess_authors": ingest_tasks.guess_authors(fn),
                    })
            return self._send_json({"folder": folder, "files": files})

        if p.startswith("/assets/"):
            # 必须 URL 解码：图片文件名含中文，浏览器会做百分号编码
            rel = unquote(p[len("/assets/"):])
            assets_root = os.path.join(ASSETS_ROOT, "assets")
            full = os.path.normpath(os.path.join(assets_root, rel))
            if not full.startswith(assets_root):
                self.send_error(403)
                return
            return self._send_file(full)

        # 图版页（output/图鉴库/plates）与单物种切图（output/图鉴库/figures）
        # 与 assets/ 平级存放，入库引擎写的是这两种路径，浏览图鉴时需直接可访问。
        for sub, prefix in (("plates", "/plates/"), ("figures", "/figures/")):
            if p.startswith(prefix):
                rel = unquote(p[len(prefix):])
                root = os.path.join(ASSETS_ROOT, sub)
                if not os.path.isdir(root):
                    root = os.path.join(ASSETS_ROOT, "assets", sub)
                full = os.path.normpath(os.path.join(root, rel))
                if not full.startswith(root):
                    self.send_error(403)
                    return
                return self._send_file(full)

        return self._serve_static(p)

    def do_POST(self):
        try:
            self._route_post()
        except Exception as e:
            import traceback
            traceback.print_exc()
            try:
                self._send_json({"error": str(e)}, 500)
            except Exception:
                pass

    def _route_post(self):
        u = urlparse(self.path)
        p = u.path

        # ---------- 图鉴上传（multipart/form-data） ----------
        if p == "/api/ingest/upload":
            return self._handle_upload()

        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            body = {}

        if p == "/api/answer":
            return self._record_answer(body)

        if p == "/api/companion/set":
            return self._companion_set(body)

        if p == "/api/companion/interact":
            return self._companion_interact(body)

        if p == "/api/expedition/clear":
            return self._expedition_clear(body)

        if p == "/api/user":
            u2 = STORE.ensure_user(body.get("name", "采集者"))
            return self._send_json(self._user_json(u2))

        # ---------- 启动入库任务 ----------
        if p == "/api/ingest/start":
            pdf = body.get("pdf")
            if not pdf or not os.path.exists(pdf):
                return self._send_json(
                    {"error": f"找不到文件: {pdf}"}, 400)
            task = ingest_tasks.start_task(
                pdf,
                title=body.get("title"),
                authors=body.get("authors"),
                year=body.get("year"),
                publisher=body.get("publisher"),
                pages=body.get("pages"),
                engine=body.get("engine") or "ingest",
            )
            return self._send_json(task)

        # ---------- 续跑 / 取消入库任务 ----------
        if p == "/api/ingest/resume":
            task = ingest_tasks.resume_task(body.get("id"))
            if not task:
                return self._send_json({"error": "任务不存在"}, 404)
            return self._send_json(task)

        if p == "/api/ingest/cancel":
            ok = ingest_tasks.cancel_task(body.get("id"))
            return self._send_json({"cancelled": ok})

        # ---------- 删除图鉴（整个书目）----------
        if p == "/api/ingest/delete-book":
            bid = body.get("id")
            try:
                bid = int(bid)
            except Exception:
                return self._send_json({"error": "缺少图鉴 id"}, 400)
            return self._send_json(self._delete_book(bid))

        # ---------- 合并候选：人工确认 ----------
        if p == "/api/ingest/resolve":
            cid = body.get("id")
            decision = body.get("decision")     # accepted | rejected
            if not cid or decision not in ("accepted", "rejected"):
                return self._send_json({"error": "参数不完整"}, 400)
            c = self._db()
            try:
                c.execute(
                    "UPDATE merge_candidates SET status=? WHERE id=?",
                    (decision, cid))
                c.commit()
                return self._send_json({"ok": True, "id": cid,
                                        "status": decision})
            finally:
                c.close()

        return self._send_json({"error": "not found"}, 404)

    # ---------- 增量库总览 ----------
    def _db(self):
        p = os.path.join(LIBRARY, "db", "naturalist.db")
        c = sqlite3.connect(p, timeout=20)
        c.row_factory = sqlite3.Row
        try:
            c.execute("PRAGMA busy_timeout=20000")
        except sqlite3.Error:
            pass
        return c

    def _delete_book(self, bid):
        """删除一本图鉴：清掉该书来源及仅在该书中出现的物种/图片/图版文件。

        多本书共有的物种保留（其 taxon_sources 中该书的记录会被删），
        仅该书独有的物种连同特征、图片、问题、收藏一并删除。
        """
        import shutil as _sh
        dbp = os.path.join(LIBRARY, "db", "naturalist.db")
        c = sqlite3.connect(dbp, timeout=30)
        c.row_factory = sqlite3.Row
        try:
            book = c.execute("SELECT id,title,slug FROM books WHERE id=?",
                             (bid,)).fetchone()
            if not book:
                return {"error": "图鉴不存在"}
            slug = book["slug"] or ""
            # 备份（同目录，带时间戳），删错可恢复
            bk = dbp + f".bak_before_delete_book{bid}_" + time.strftime("%Y%m%d_%H%M%S")
            _sh.copy2(dbp, bk)

            taxa_only = [r[0] for r in c.execute(
                """SELECT DISTINCT ts.taxon_id FROM taxon_sources ts
                    WHERE ts.book_id=? AND NOT EXISTS (
                      SELECT 1 FROM taxon_sources s2
                       WHERE s2.taxon_id=ts.taxon_id AND s2.book_id<>?)""",
                (bid, bid))]
            img_paths = []
            if taxa_only:
                ph = ",".join("?" * len(taxa_only))
                img_paths = [r[0] for r in c.execute(
                    f"SELECT file_path FROM images WHERE taxon_id IN ({ph})",
                    taxa_only)]
            # 判定该书图版文件（按 slug 前缀），删独有种后一并清理
            stats = {"book": dict(book), "taxa_removed": len(taxa_only),
                     "database_backup": os.path.basename(bk)}
            c.execute("PRAGMA foreign_keys=ON")
            if taxa_only:
                ph = ",".join("?" * len(taxa_only))
                # questions 对 taxa 是 SET NULL，删其对应题目改为显式删除
                c.execute(f"DELETE FROM questions WHERE taxon_id IN ({ph})", taxa_only)
                c.execute(f"DELETE FROM feature_questions WHERE taxon_id IN ({ph})", taxa_only)
                # 自引用 parent_id 先置空，再删物种，最后删空属
                c.execute(f"UPDATE taxa SET parent_id=NULL, genus_id=NULL "
                          f"WHERE parent_id IN ({ph}) OR genus_id IN ({ph})", taxa_only + taxa_only)
                c.execute(f"DELETE FROM taxa WHERE id IN ({ph})", taxa_only)
            # 删该书来源映射（级联删 character_sources 等）
            c.execute("DELETE FROM taxon_sources WHERE book_id=?", (bid,))
            # 清掉引用该书的日志/记录（NO ACTION 外键会阻塞删书）
            for _sql in ("DELETE FROM import_log WHERE book_id=?",
                         "DELETE FROM merge_log WHERE job_id=?",
                         "DELETE FROM ingest_jobs WHERE book_id=?",
                         "DELETE FROM ingest_issues WHERE book_id=?"):
                try:
                    c.execute(_sql, (bid,))
                except sqlite3.Error:
                    pass
            # 删该书图版（plate_regions 级联，images.plate_id 级联）
            plate_ids = [r[0] for r in c.execute(
                "SELECT id FROM plates WHERE source_id=?", (bid,))]
            if plate_ids:
                ph = ",".join("?" * len(plate_ids))
                c.execute(f"DELETE FROM plates WHERE id IN ({ph})", plate_ids)
            c.execute("DELETE FROM books WHERE id=?", (bid,))
            c.commit()

            # 清理孤儿属：无任何下属种的 genus 记录
            try:
                c.execute("""DELETE FROM taxa WHERE rank='genus' AND id NOT IN
                             (SELECT genus_id FROM taxa WHERE genus_id IS NOT NULL)
                             AND id NOT IN (SELECT parent_id FROM taxa WHERE parent_id IS NOT NULL)
                             AND notes LIKE '%反推%'""")
                c.commit()
            except sqlite3.Error:
                c.rollback()

            # 删除孤立图片文件（按 slug 前缀且库中已无引用才删）
            removed_files = 0
            if slug:
                roots = [os.path.join(ASSETS_ROOT, "assets"),
                         os.path.join(LIBRARY, "assets")]
                for fp in img_paths:
                    if not fp:
                        continue
                    for root in roots:
                        full = os.path.normpath(os.path.join(root, fp))
                        if full.startswith(root) and os.path.exists(full):
                            try:
                                os.remove(full)
                                removed_files += 1
                            except OSError:
                                pass
                            break
                for sub in ("figures", "plates", "thumbs"):
                    d = os.path.join(ASSETS_ROOT, "assets", sub)
                    if os.path.isdir(d):
                        for fn in os.listdir(d):
                            if fn.startswith(slug + "_"):
                                try:
                                    os.remove(os.path.join(d, fn))
                                    removed_files += 1
                                except OSError:
                                    pass
            stats["files_removed"] = removed_files
            left = c.execute("SELECT count(*) FROM books WHERE status='active'").fetchone()[0]
            stats["books_left"] = left
            return {"ok": True, **stats}
        finally:
            c.close()

    def _library_summary(self):
        """
        增量图鉴库总览。

        回答用户最关心的问题：
          - 我的库里现在有哪几本书，各自贡献了多少
          - 新书进来时有多少物种是"合并"而非"新建"（去重效果）
          - 有多少条特征来自多本书的交叉印证
        """
        c = self._db()
        try:
            books = []
            for r in c.execute("""
                SELECT b.id, b.title, b.authors, b.publisher, b.year,
                       b.page_count, b.slug, b.status, b.layout,
                       (SELECT COUNT(DISTINCT ts.taxon_id) FROM taxon_sources ts
                         WHERE ts.book_id=b.id) AS taxa,
                       (SELECT COUNT(DISTINCT ci.id) FROM characters ci
                         JOIN character_sources cs ON cs.character_id=ci.id
                        WHERE cs.book_id=b.id) AS chars,
                       (SELECT COUNT(DISTINCT im.id) FROM images im
                         JOIN image_sources isrc ON isrc.image_id=im.id
                        WHERE isrc.book_id=b.id) AS images,
                       (SELECT COUNT(*) FROM plates p
                         WHERE p.source_id=b.id) AS plates
                  FROM books b WHERE b.status='active' ORDER BY b.id"""):
                books.append(dict(r))

            totals = {}
            for key, q in (
                ("taxa", "SELECT COUNT(*) FROM taxa"),
                ("species", "SELECT COUNT(*) FROM taxa WHERE rank='species'"),
                ("genera", "SELECT COUNT(*) FROM taxa WHERE rank='genus'"),
                ("characters", "SELECT COUNT(*) FROM characters"),
                ("images", "SELECT COUNT(*) FROM images"),
                ("plates", "SELECT COUNT(*) FROM plates"),
                ("books", "SELECT COUNT(*) FROM books WHERE status='active'"),
                ("species_keys", "SELECT COUNT(*) FROM species_keys"),
                ("aliases", "SELECT COUNT(*) FROM latin_aliases"),
                ("open_issues", "SELECT COUNT(*) FROM ingest_issues WHERE status='open'"),
            ):
                try:
                    totals[key] = c.execute(q).fetchone()[0]
                except sqlite3.Error:
                    totals[key] = 0

            # 合并统计：多书共同记载的物种数
            try:
                totals["multi_book_species"] = c.execute("""
                    SELECT COUNT(*) FROM (
                      SELECT taxon_id FROM taxon_sources
                       GROUP BY taxon_id HAVING COUNT(DISTINCT book_id) > 1
                    )""").fetchone()[0]
            except sqlite3.Error:
                totals["multi_book_species"] = 0

            # 最近合并记录
            merges = []
            try:
                for r in c.execute("""
                    SELECT m.id, m.incoming, m.match_type, m.score, m.action,
                           m.created_at, t.name_zh, t.name_latin, b.title AS book
                      FROM merge_log m
                      LEFT JOIN taxa t ON t.id=m.target_taxon_id
                      LEFT JOIN books b ON b.id=m.job_id
                     ORDER BY m.id DESC LIMIT 30"""):
                    merges.append(dict(r))
            except sqlite3.Error:
                pass

            return {"books": books, "totals": totals, "merges": merges}
        finally:
            c.close()

    def _engine_jobs(self):
        c = self._db()
        try:
            rows = c.execute(
                "SELECT * FROM ingest_jobs ORDER BY id DESC LIMIT 50").fetchall()
            return [dict(r) for r in rows]
        except sqlite3.Error:
            return []
        finally:
            c.close()

    def _engine_job(self, jid):
        c = self._db()
        try:
            r = c.execute("SELECT * FROM ingest_jobs WHERE id=?", (jid,)).fetchone()
            if not r:
                return {"error": "not found"}
            job = dict(r)
            try:
                job["issues"] = [dict(x) for x in c.execute(
                    "SELECT id, page_no, level, code, message FROM ingest_issues "
                    "WHERE job_id=? ORDER BY id DESC LIMIT 50", (jid,))]
            except sqlite3.Error:
                job["issues"] = []
            return job
        finally:
            c.close()

    def _engine_issues(self):
        c = self._db()
        try:
            rows = c.execute(
                """SELECT i.*, b.title AS book_title FROM ingest_issues i
                   LEFT JOIN books b ON b.id=i.book_id
                   WHERE i.status='open' ORDER BY i.id DESC LIMIT 100""").fetchall()
            return [dict(r) for r in rows]
        except sqlite3.Error:
            return []
        finally:
            c.close()

    # ---------- 上传处理 ----------
    def _handle_upload(self):
        """
        处理 multipart/form-data 上传的 PDF。

        自己解析 multipart（标准库没有现成的），只提取文件名与文件内容，
        够用即可 —— 上传入口只需要"把 PDF 存下来"。
        """
        ctype = self.headers.get("Content-Type", "")
        if "multipart/form-data" not in ctype:
            return self._send_json({"error": "需要 multipart/form-data"}, 400)

        m = re.search(r'boundary="?([^";]+)"?', ctype)
        if not m:
            return self._send_json({"error": "缺少 boundary"}, 400)
        boundary = m.group(1).encode()

        length = int(self.headers.get("Content-Length", 0))
        if length <= 0:
            return self._send_json({"error": "空请求"}, 400)
        if length > 800 * 1024 * 1024:
            return self._send_json({"error": "文件过大（上限 800MB）"}, 413)

        data = self.rfile.read(length)
        sep = b"--" + boundary
        parts = data.split(sep)

        filename = None
        fields = {}
        pdf_bytes = None

        for part in parts:
            part = part.strip(b"\r\n")
            if not part or part == b"--":
                continue
            if b"\r\n\r\n" not in part:
                continue
            head, content = part.split(b"\r\n\r\n", 1)
            head_s = head.decode("utf-8", "replace")

            fn_m = re.search(r'filename="([^"]*)"', head_s)
            name_m = re.search(r'name="([^"]*)"', head_s)

            if fn_m:
                filename = fn_m.group(1)
                pdf_bytes = content
            elif name_m:
                fields[name_m.group(1)] = content.decode("utf-8", "replace")

        if not pdf_bytes or not filename:
            return self._send_json({"error": "没有收到 PDF 文件"}, 400)
        if not filename.lower().endswith(".pdf"):
            return self._send_json({"error": "只接受 PDF 文件"}, 400)
        if not pdf_bytes.startswith(b"%PDF"):
            return self._send_json({"error": "文件不是有效的 PDF"}, 400)

        path, size = ingest_tasks.save_upload(pdf_bytes, filename)

        # 上传后直接建任务开始处理
        task = ingest_tasks.start_task(
            path,
            title=fields.get("title") or ingest_tasks.guess_title(filename),
            authors=fields.get("authors") or ingest_tasks.guess_authors(filename),
            year=int(fields["year"]) if fields.get("year", "").isdigit() else None,
            pages=fields.get("pages") or None,
        )
        return self._send_json({"task": task, "saved": path, "size": size})

    # ---------- 业务 ----------
    def _user_json(self, u):
        xp = u["xp"]
        lvl = 1
        for i, (th, _) in enumerate(LEVEL_TITLES):
            if xp >= th:
                lvl = i + 1
        # 称号进度：当前档、下一档及进度（用于前端可视化）
        idx = max(i for i, (th, _) in enumerate(LEVEL_TITLES) if xp >= th)
        cur_th, cur_name = LEVEL_TITLES[idx]
        if idx + 1 < len(LEVEL_TITLES):
            nxt_th, nxt_name = LEVEL_TITLES[idx + 1]
            pct = round(100 * (xp - cur_th) / (nxt_th - cur_th), 1)
        else:
            nxt_th, nxt_name = cur_th, cur_name
            pct = 100
        hist = u["history"]
        return {
            "id": u["id"], "name": u["name"], "xp": xp,
            "level": lvl, "title": title_for_xp(xp),
            "title_rank": idx + 1, "title_tiers": len(LEVEL_TITLES),
            "next_title": nxt_name, "next_title_xp": nxt_th,
            "title_progress": pct,
            "streak": u["streak"],
            "mastered": len(u["mastered"]),
            "accuracy": (round(100 * sum(1 for h in hist if h["correct"])
                               / len(hist), 1) if hist else None),
            "total_answered": len(hist),
            "wrong_species": len(u["wrong"]),
            "collection": len(u.get("collection", ())),
            "expeditions": u.get("expeditions", {}),
            "companion": companion_json(u),
        }

    def _collection_json(self, u):
        """标本卡收集册：按分类目分组，返回已采集种与总数。"""
        coll = u.get("collection", set())
        c = self._db()
        try:
            groups = []
            for o in c.execute(
                    "SELECT id,name_zh,name_latin FROM taxa WHERE rank='order' "
                    "ORDER BY name_zh"):
                total = c.execute(
                    "SELECT COUNT(*) FROM taxa WHERE rank='species' AND order_id=?",
                    (o["id"],)).fetchone()[0]
                if not total:
                    continue
                cards = []
                for r in c.execute(
                        """SELECT t.id,t.name_zh,t.name_latin,
                                  (SELECT i.file_path FROM images i
                                    WHERE i.taxon_id=t.id AND i.is_hero=1
                                    AND i.file_path LIKE 'assets/figures/%'
                                    LIMIT 1) AS img
                             FROM taxa t
                            WHERE t.rank='species' AND t.order_id=?
                            ORDER BY t.name_zh""", (o["id"],)):
                    cards.append({
                        "id": r["id"], "name_zh": r["name_zh"],
                        "name_latin": r["name_latin"], "image": r["img"],
                        "collected": r["id"] in coll,
                    })
                got = sum(1 for cd in cards if cd["collected"])
                groups.append({
                    "order_id": o["id"], "name_zh": o["name_zh"],
                    "name_latin": o["name_latin"],
                    "collected": got, "total": total, "cards": cards,
                })
            return {"groups": groups,
                    "collected": len(coll),
                    "total": sum(g["total"] for g in groups)}
        finally:
            c.close()

    def _expedition_clear(self, body):
        """记录一个考察点的通关结果（保留最佳星数）。"""
        name = body.get("name", "采集者")
        u = STORE.ensure_user(name)
        site = str(body.get("site") or "")
        stars = max(0, min(3, int(body.get("stars") or 0)))
        if not site:
            return self._send_json({"error": "缺少考察点"}, 400)
        exp = u.setdefault("expeditions", {})
        if stars > int(exp.get(site, 0)):
            exp[site] = stars
        STORE.persist(name)
        return self._send_json({"expeditions": exp, "user": self._user_json(u)})

    def _book_view(self, bid):
        """图鉴内容浏览：某本书收录的物种清单（含主图/特征数）、图版页。

        用户角度："我入库的这本图鉴里到底有什么，能翻着看吗？"
        """
        c = self._db()
        try:
            book = c.execute(
                "SELECT id,title,authors,publisher,year,page_count,file_path "
                "FROM books WHERE id=?", (bid,)).fetchone()
            if not book:
                return {"error": "图鉴不存在"}

            # 该书收录的物种（按分类目/中文名排序）
            # DISTINCT：taxon_sources 同一物种可能存在多条来源记录（多页出现），
            # 名录里必须去重，否则同一物种会重复出现。
            species = []
            seen = set()
            for r in c.execute("""
                SELECT t.id, t.name_zh, t.name_latin, t.rank,
                       t.order_id,
                       (SELECT name_zh FROM taxa WHERE id=t.order_id) AS order_zh,
                       (SELECT name_zh FROM taxa WHERE id=t.family_id) AS family_zh,
                       (SELECT COUNT(*) FROM characters ci
                         WHERE ci.taxon_id=t.id) AS chars,
                       (SELECT i.file_path FROM images i
                         WHERE i.taxon_id=t.id AND i.is_hero=1
                         ORDER BY i.id LIMIT 1) AS img
                  FROM taxa t
                  JOIN taxon_sources ts ON ts.taxon_id=t.id
                 WHERE ts.book_id=? AND t.rank='species'
                 ORDER BY order_zh, t.name_zh""", (bid,)):
                if r["id"] in seen:
                    continue
                seen.add(r["id"])
                species.append(dict(r))

            # 图版页（该书扫描/切分出的整版图）
            plates = []
            for r in c.execute("""
                SELECT id, plate_no, book_page, caption, crop_rect
                  FROM plates WHERE source_id=?
                 ORDER BY book_page, id""", (bid,)):
                d = dict(r)
                pno = d.get("book_page")
                d["file"] = None
                # plates 不存文件路径，按 slug 约定拼
                slug = book["file_path"] and ""
                plates.append(d)

            # 该书的图版缩略图（plates 目录按 slug 命名）
            bslug = c.execute("SELECT slug FROM books WHERE id=?",
                              (bid,)).fetchone()
            slug = bslug["slug"] if bslug else ""
            files = {}
            pdir = os.path.join(ASSETS_ROOT, "plates")
            if slug and os.path.isdir(pdir):
                for fn in os.listdir(pdir):
                    if fn.startswith(slug + "_p"):
                        try:
                            num = int(fn.split("_p")[1].split(".")[0])
                            files[num] = "plates/" + fn
                        except (IndexError, ValueError):
                            pass
            for d in plates:
                if d.get("book_page") in files:
                    d["file"] = files[d["book_page"]]

            # 该书贡献的图片（单物种切图）
            images = []
            for r in c.execute("""
                SELECT DISTINCT i.file_path, i.caption, i.taxon_id,
                       t.name_zh, t.name_latin
                  FROM images i
                  JOIN taxa t ON t.id=i.taxon_id
                  JOIN image_sources isr ON isr.image_id=i.id
                 WHERE isr.book_id=?
                 ORDER BY i.id LIMIT 300""", (bid,)):
                images.append(dict(r))

            return {
                "book": dict(book),
                "species": species,
                "species_count": len(species),
                "plates": plates,
                "images": images,
            }
        finally:
            c.close()

    def _filter_meta(self):
        """训练/浏览的筛选维度：可用图鉴、分类目、以及各自的题目覆盖。"""
        c = self._db()
        try:
            books = []
            for r in c.execute("""
                SELECT b.id, b.title,
                       (SELECT COUNT(*) FROM questions q
                         WHERE q.taxon_id IN (SELECT taxon_id
                                                FROM taxon_sources
                                               WHERE book_id=b.id)) AS questions
                  FROM books b WHERE b.status='active'
                 ORDER BY b.id"""):
                books.append(dict(r))
            orders = []
            for r in c.execute("""
                SELECT o.id, o.name_zh, o.name_latin,
                       (SELECT COUNT(*) FROM questions q
                          JOIN taxa t ON t.id=q.taxon_id
                         WHERE t.order_id=o.id) AS questions
                  FROM taxa o WHERE o.rank='order'
                 ORDER BY o.name_zh"""):
                orders.append(dict(r))
            return {"books": books, "orders": orders}
        finally:
            c.close()

    def _build_quiz_from_bank(self, q):
        """
        从题库（questions 表）随机抽一道题。

        相比实时生成的看图题，题库里的题已经人工/规则校对过选项，
        并且包含"特征归属""反向辨识""同属辨析"三种题型。
        """
        conn = self._db()
        try:
            qtype = (q.get("qtype") or [""])[0].strip()
            difficulty = (q.get("difficulty") or [""])[0].strip()
            taxon_id = (q.get("taxon_id") or [""])[0].strip()
            book_id = (q.get("book_id") or [""])[0].strip()
            order_id = (q.get("order_id") or [""])[0].strip()

            where = []
            args = []
            if qtype and qtype != "all":
                where.append("qtype=?")
                args.append(qtype)
            if book_id.isdigit():
                # 题库来源图鉴：物种由该图鉴收录（taxon_sources 是权威来源表）。
                # 不能用图片->图版->书籍：切图都出自同一本书，会误判。
                where.append(
                    "taxon_id IN (SELECT taxon_id FROM taxon_sources "
                    "WHERE book_id=?)")
                args.append(int(book_id))
            if order_id.isdigit():
                where.append(
                    "taxon_id IN (SELECT id FROM taxa WHERE order_id=?)")
                args.append(int(order_id))
            if difficulty.isdigit():
                # 难度是"目标难度"，但每种题型的难度分布不一样：
                #   反向辨识/同属辨析 只在难度 3 生成，
                #   特征归属 只在难度 2 生成。
                # 若严格按 difficulty<=? 过滤，选"标准"(2) 时
                # 会抽不到反向题，直接 404。
                # 所以先按 <= 目标难度找，找不到再放宽到该题型全部。
                where.append("difficulty<=?")
                args.append(int(difficulty))
            if taxon_id.isdigit():
                where.append("taxon_id=?")
                args.append(int(taxon_id))
            clause = ("WHERE " + " AND ".join(where)) if where else ""

            row = conn.execute(
                "SELECT * FROM questions %s ORDER BY RANDOM() LIMIT 1"
                % clause, args).fetchone()
            if not row and difficulty.isdigit():
                # 放宽：只去掉难度约束（保留题型/物种约束）
                loose = []
                loose_args = []
                for w, a in zip(where, args):
                    if w.startswith("difficulty"):
                        continue
                    loose.append(w)
                    loose_args.append(a)
                lclause = ("WHERE " + " AND ".join(loose)) if loose else ""
                row = conn.execute(
                    "SELECT * FROM questions %s ORDER BY RANDOM() LIMIT 1"
                    % lclause, loose_args).fetchone()
            if not row:
                return self._send_json({"error": "题库为空或无匹配题目"}, 404)

            opts = json.loads(row["options"])
            ans = json.loads(row["answer_key"] or "[]")
            taxon = None
            if row["taxon_id"]:
                t = conn.execute(
                    "SELECT id,name_zh,name_latin FROM taxa WHERE id=?",
                    (row["taxon_id"],)).fetchone()
                if t:
                    taxon = dict(t)

            image = None
            if row["image_id"]:
                im = conn.execute(
                    "SELECT file_path,caption FROM images WHERE id=?",
                    (row["image_id"],)).fetchone()
                if im:
                    image = {"path": im["file_path"], "caption": im["caption"]}

            return self._send_json({
                "question_id": "qb%d" % row["id"],
                "qtype": row["qtype"],
                "stem": row["stem"],
                "options": [{
                    "id": o["id"], "text": o["text"],
                    "correct": o["id"] in ans,
                    "source": o.get("distractor_type", "random"),
                    "taxon_id": o.get("taxon_id"),
                } for o in opts],
                "taxon": taxon,
                "image": image["path"] if image else None,
                "image_caption": image["caption"] if image else None,
                "difficulty": row["difficulty"],
                "distractor_source": row["distractor_source"],
                "explanation": row["explanation"],
            })
        finally:
            conn.close()

    def _build_quiz(self, q):
        """生成一道多选题：干扰项来自同属/同科/相似种"""
        conn = dao.connect()
        genus = (q.get("genus") or [None])[0]
        difficulty = int((q.get("difficulty") or ["2"])[0])
        n_opt = int((q.get("options") or ["4"])[0])
        # 干扰项来源偏好："genus"（同属）/ "family"（同科）/ "auto"（自动）
        pref = (q.get("distractor") or ["auto"])[0]
        if DEBUG:
            sys.stderr.write("[quiz] ENTER pref=%r q=%r\n" % (pref, q))

        pool = dao.search_taxa(conn, rank="species", limit=100000)
        if genus:
            gid = int(genus)
            pool = dao.search_taxa(conn, rank="species", genus_id=gid,
                                    limit=100000)
        if not pool:
            return self._send_json({"error": "no species in db"}, 404)

        # 优先选有标本图的物种 —— 看图辨认才是训练的核心形式
        with_img = [p for p in pool if p.get("image")]
        if with_img:
            pool = with_img

        # 按难度决定干扰项的"接近程度"：
        #
        #   难度1（入门）：同属 1 个，其余随机
        #   难度2（进阶）：同属 2 个
        #   难度3（专家）：同属 3 个（全同属，最难）
        #
        # 分类层级补齐后（link_taxonomy.py），干扰项来源变成四档，
        # 按"形态接近程度"从近到远取：
        #     同属 > 同科 > 同目 > 随机
        # 同科物种往往形态相近但生态位不同，是进阶档的理想干扰项；
        # 同目共享更大的形态框架（翅脉、体型、触角），只用来垫底。
        same_genus_want = {1: 1, 2: 2, 3: n_opt - 1}.get(difficulty, 2)

        # --- 挑选"正确项" ---
        #
        # 关键：库里 1082 个物种只有 339 个有同属兄弟，且多数属
        # 只收录 2 个种。若正确项是随机选的，难度 3 要求 3 个同属
        # 干扰项就几乎永远凑不满 —— 难度实际退化。
        #
        # 所以高难度时优先从"同属兄弟够多"的物种里选正确项，
        # 让难度梯度真正成立。
        #
        # 分类层级补齐后（link_taxonomy.py），同科干扰项覆盖了 89.3%
        # 的物种，比同属（31.6%）广得多。于是"同科出题"模式可以让
        # 正确项选自一个成员多的科，干扰项取同科但不同属的种 ——
        # 这正是"辨种对比"最典型的训练场景：
        #     看图认出是哪个种，而不是认出是哪个属。
        if pref == "family":
            fam_count = {}
            for r in conn.execute(
                    "SELECT family_id, COUNT(*) AS n FROM taxa "
                    "WHERE rank='species' AND family_id IS NOT NULL "
                    "GROUP BY family_id"):
                fam_count[r["family_id"]] = r["n"]
            rich_fam = [p for p in pool
                        if fam_count.get(p.get("family_id") or -1, 0)
                        >= same_genus_want + 1]
            if rich_fam:
                pool = rich_fam
        elif difficulty >= 2 and same_genus_want >= 2:
            # 按同属成员数给物种打分，取同属成员最多的那些
            sib_count = {}
            for r in conn.execute(
                    "SELECT gm.genus_id, COUNT(*) AS n FROM genus_members gm "
                    "JOIN taxa t ON t.id=gm.species_id AND t.rank='species' "
                    "GROUP BY gm.genus_id"):
                sib_count[r["genus_id"]] = r["n"]
            rich = [p for p in pool
                    if sib_count.get(p.get("genus_id") or -1, 0) >= same_genus_want + 1]
            if rich:
                pool = rich

        correct = random.choice(pool)
        sibs = dao.get_siblings(conn, correct["id"], limit=40)

        # 同属兄弟里排除"其实不同种"的误配：
        # 用**权威属名**（taxa.genus_id 指向的属的拉丁名）比对，
        # 不能用学名首词 —— OCR 常把属名和种加词连写成
        # "Proci rruslewisi"，取首词会得到错误的属名。
        # 比对时容忍空格（"Meta phycussp" 的属是 Metaphycus）。
        def same_genus_word(o):
            g = conn.execute(
                "SELECT name_latin FROM taxa WHERE id=(SELECT genus_id "
                "FROM taxa WHERE id=?)", (correct["id"],)).fetchone()
            gname = (g["name_latin"] or "") if g else ""
            if not gname:
                return True
            gn = re.sub(r"[^A-Za-z]", "", gname)
            return gn in re.sub(r"[^A-Za-z]", "",
                                o.get("name_latin") or "")

        strict_sibs = [s for s in sibs if same_genus_word(s)]
        loose_sibs = [s for s in sibs if not same_genus_word(s)]

        # 同属兄弟里，优先选"形态重叠度最高"的（confusable_pairs 里
        # 算过的易混种）—— 它们才是真正容易认错的，才配得上当干扰项。
        conf_rank = {}
        for cf in dao.get_confusables(conn, correct["id"], limit=20):
            tid = cf.get("taxon_id")
            if tid:
                conf_rank[tid] = float(cf.get("similarity") or 0)
        strict_sibs.sort(key=lambda s: -conf_rank.get(s["id"], 0))
        loose_sibs.sort(key=lambda s: -conf_rank.get(s["id"], 0))

        # 同属优先取，严格同属不够时才用宽松同属补
        chosen_sibs = strict_sibs[:same_genus_want]
        if len(chosen_sibs) < same_genus_want:
            chosen_sibs += loose_sibs[:same_genus_want - len(chosen_sibs)]

        # 同属不够时的补充来源（分类层级补齐后才有）：
        #   同科 > 同目
        #
        # 原来这里只能拿随机物种凑数 —— 因为 886 个属的 parent_id
        # 全是 NULL，species->genus->family 这条路走不通，
        # 同科/同目无从查起。
        # link_taxonomy.py 依 GBIF 权威名录补齐了 family_id/order_id，
        # 于是同科（形态相近、生态位不同）和同目（共享更大的形态框架）
        # 都可以作为干扰项，比随机物种有意义得多。
        #
        # 注意：confusable_pairs 的配对种 100% 同属，正好就是上面的
        # 同属兄弟，不能当作"同属之外"的补充来源。
        used_ids = {correct["id"]} | {s["id"] for s in chosen_sibs}
        fam_peers = []
        ord_peers = []
        # "同科出题"模式：同属只取 1 个（甚至 0 个），
        # 主要干扰项来自同科的不同属 —— 训练的是"辨种"而非"辨属"
        if pref == "family":
            keep = 1 if n_opt >= 4 else 0
            chosen_sibs = chosen_sibs[:keep]
            used_ids = {correct["id"]} | {s["id"] for s in chosen_sibs}
        if len(chosen_sibs) < same_genus_want or pref == "family":
            fam_peers = [p for p in dao.get_family_peers(
                conn, correct["id"], limit=60)
                if p["id"] not in used_ids]
            fam_peers.sort(key=lambda s: -conf_rank.get(s["id"], 0))
            ord_peers = [p for p in dao.get_order_peers(
                conn, correct["id"], limit=40)
                if p["id"] not in used_ids]
            ord_peers.sort(key=lambda s: -conf_rank.get(s["id"], 0))

        # 随机干扰项：从整个池子里随机取，而不是固定前 N 个
        rand_pool = [p for p in pool if p["id"] not in used_ids]
        random.shuffle(rand_pool)

        opts = [correct] + chosen_sibs
        # 填充顺序：同科 > 同目 > 随机
        # （同科出题模式下同属只留 1 个，其余全给同科）
        tier = "same_genus"
        for extra, src_tag in ((fam_peers, "same_family"),
                               (ord_peers, "same_order")):
            if len(opts) >= n_opt:
                break
            for p in extra:
                if len(opts) >= n_opt:
                    break
                if p["id"] in used_ids:
                    continue
                opts.append(p)
                used_ids.add(p["id"])
                tier = src_tag
        for p in rand_pool:
            if len(opts) >= n_opt:
                break
            if p["id"] in used_ids:
                continue
            opts.append(p)
            used_ids.add(p["id"])
            tier = "random"

        # 选项不足（物种太少）时放宽，允许同属兄弟重复占位
        if len(opts) < n_opt:
            for p in rand_pool:
                if len(opts) >= n_opt:
                    break
                opts.append(p)

        random.shuffle(opts)
        # 记录每个选项的干扰来源，供前端显示标签
        sib_ids = {s["id"] for s in chosen_sibs}
        src_map = {}
        for s in chosen_sibs:
            src_map[s["id"]] = "same_genus"
        for p in fam_peers:
            if p["id"] in used_ids and p["id"] not in src_map:
                src_map[p["id"]] = "same_family"
        for p in ord_peers:
            if p["id"] in used_ids and p["id"] not in src_map:
                src_map[p["id"]] = "same_order"
        if DEBUG:
            sys.stderr.write(
                "[quiz] pref=%s diff=%s sibs=%d fam=%d ord=%d opts=%d\n"
                % (pref, difficulty, len(chosen_sibs), len(fam_peers),
                   len(ord_peers), len(opts)))
        options = []
        for i, o in enumerate(opts):
            if o["id"] == correct["id"]:
                src = "correct"
            else:
                src = src_map.get(o["id"], "random")
            options.append({
                "id": chr(65 + i),
                "text": f"{o['name_zh']}（{o.get('name_latin') or '—'}）",
                "taxon_id": o["id"],
                "correct": o["id"] == correct["id"],
                "source": src,
            })

        return self._send_json({
            "question_id": f"q{correct['id']}",
            "stem": "请选择正确的物种",
            "options": options,
            "taxon": {"id": correct["id"], "name_zh": correct["name_zh"],
                      "name_latin": correct.get("name_latin")},
            # 标本图 —— 训练的核心形式
            "image": correct.get("image"),
            "image_caption": correct.get("image_caption"),
            "difficulty": difficulty,
            "distractor_mix": {
                "same_genus": sum(1 for o in options if o["source"] == "same_genus"),
                "same_family": sum(1 for o in options if o["source"] == "same_family"),
                "same_order": sum(1 for o in options if o["source"] == "same_order"),
                "random": sum(1 for o in options if o["source"] == "random"),
                "total": len(options),
            },
        })

    def _companion_set(self, body):
        """选定/更换伙伴：仅限已采集（collection 或 mastered）的物种。"""
        name = body.get("name", "采集者")
        u = STORE.ensure_user(name)
        try:
            tid = int(body.get("taxon_id"))
        except Exception:
            return self._send_json({"error": "缺少物种"}, 400)
        owned = set(u.get("collection") or ()) | set(u.get("mastered") or ())
        if tid not in owned:
            return self._send_json({"error": "尚未采集该物种，先在训练场答对一次再结为伙伴"}, 400)
        u["companion_id"] = tid
        _companion_rec(u, tid)
        STORE.persist(name)
        return self._send_json({"companion": companion_json(u),
                                "user": self._user_json(u)})

    def _companion_interact(self, body):
        """喂食 / 摸头 / 特训：受动作冷却限制，成功后给经验与亲密度。"""
        name = body.get("name", "采集者")
        u = STORE.ensure_user(name)
        act = str(body.get("action") or "")
        if act not in COMPANION_INTERACT:
            return self._send_json({"error": "未知互动动作"}, 400)
        tid = u.get("companion_id")
        if not tid:
            return self._send_json({"error": "还没有伙伴"}, 400)
        cd, exp_gain, bond_gain, msg = COMPANION_INTERACT[act]
        field = {"feed": "fed", "pat": "patted", "train": "trained"}[act]
        rec = _companion_rec(u, tid)
        now = time.time()
        remain = int((rec.get(field, 0) or 0) + cd - now)
        if remain > 0:
            return self._send_json({"error": "冷却中",
                                    "cooldown": remain,
                                    "companion": companion_json(u)}, 429)
        rec[field] = now
        rec["bond"] = min(999, rec.get("bond", 10) + bond_gain)
        gained, leveled, evolved, frm, to, snap = companion_apply_gain(u, tid, exp_gain)
        STORE.persist(name)
        return self._send_json({
            "ok": True, "message": msg, "gain": gained,
            "leveled": leveled, "evolved": evolved,
            "from_stage": frm, "to_stage": to,
            "companion": companion_json(u), "user": self._user_json(u)})

    def _record_answer(self, body):
        name = body.get("name", "采集者")
        u = STORE.ensure_user(name)

        # 新版前端会直接告知对错，并带上物种 id；
        # 老版只传 chosen / correct_taxon，服务端自行比对。
        if "correct" in body:
            is_ok = bool(body.get("correct"))
        else:
            is_ok = body.get("chosen") == body.get("correct_taxon")

        chosen = body.get("chosen")
        correct_id = body.get("correct_taxon") or body.get("taxon_id")
        qtype = body.get("qtype") or "image_ident"

        u["history"].append({"correct": is_ok, "taxon_id": correct_id,
                             "chosen": chosen, "qtype": qtype, "t": 0})
        new_card = None
        if is_ok:
            if correct_id is not None:
                u["mastered"].add(correct_id)
                # 标本卡收集：第一次答对即采集
                coll = u.setdefault("collection", set())
                if correct_id not in coll:
                    coll.add(correct_id)
                    new_card = correct_id
            u["xp"] += 10
        else:
            if correct_id is not None:
                u["wrong"][correct_id] = u["wrong"].get(correct_id, 0) + 1
            u["xp"] += 2
            u["streak"] = 0
        u["streak"] = u["streak"] + 1 if is_ok else 0

        # 精灵伙伴随答题成长：答对 +12 经验（新卡额外 +20），答错 +3
        comp_gain = comp_leveled = comp_evolved = comp_snap = None
        comp_from = comp_to = None
        active = u.get("companion_id")
        if active:
            gain = 12 if is_ok else 3
            if new_card == active:
                gain += 20
            (comp_gain, comp_leveled, comp_evolved,
             comp_from, comp_to, comp_snap) = companion_apply_gain(u, active, gain)

        # 持久化进度（重启不丢训练记录）
        STORE.persist(name)

        return self._send_json({
            "correct": is_ok,
            "companion_gain": comp_gain,
            "companion_leveled": comp_leveled,
            "companion_evolved": comp_evolved,
            "companion_from_stage": comp_from,
            "companion_to_stage": comp_to,
            "companion": comp_snap,
            "xp": u["xp"],
            "level": self._user_json(u)["level"],
            "title": title_for_xp(u["xp"]),
            "streak": u["streak"],
            "wrong_count": u["wrong"].get(correct_id, 0),
            "new_card": new_card,
            # 一并返回完整用户状态，前端直接合并即可
            "user": self._user_json(u),
        })


def kill_port(host, port):
    """终止占用指定端口的进程（Windows）。"""
    import subprocess
    try:
        out = subprocess.run(
            ["netstat", "-ano"], capture_output=True, text=True, timeout=10
        ).stdout
    except Exception:
        return
    pids = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and f":{port}" in parts[1] and parts[3] == "LISTENING":
            try:
                pids.add(int(parts[4]))
            except ValueError:
                pass
    for pid in pids:
        print(f"  终止占用端口 {port} 的进程 {pid}")
        try:
            subprocess.run(["taskkill", "/F", "/PID", str(pid)],
                           capture_output=True, timeout=10)
        except Exception:
            pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8848)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--force", action="store_true",
                    help="若端口已被占用，先终止占用进程")
    ap.add_argument("--debug", action="store_true",
                    help="打印出题内部状态，便于排查干扰项来源")
    args = ap.parse_args()
    global DEBUG
    DEBUG = args.debug

    # 单实例保护：避免多份服务争抢同一端口，
    # 导致请求命中旧代码（曾经导致过一整轮诡异 bug）
    if args.force:
        kill_port(args.host, args.port)

    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    srv.allow_reuse_address = True
    print(f"博物学家训练营 · 本地服务  http://{args.host}:{args.port}")
    print(f"网页目录: {WEB_DIR}")
    srv.serve_forever()


if __name__ == "__main__":
    main()
