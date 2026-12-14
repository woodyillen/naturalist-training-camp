"""
博物学家 · PDF 图鉴处理器
==========================
把扫描版图鉴 PDF 转换为结构化数据 + 图片素材。

流程:
    PDF页 -> (a) 整页高分辨率渲染 (b) OCR 文本行
         -> (c) 按版面切分图版区域 (d) 抽取物种图
         -> (e) 写入 SQLite

用法:
    python tools/process_book.py --pdf "D:\\...\\王家园昆虫.pdf" --book "王家园昆虫"
    python tools/process_book.py --pdf "..." --book "..." --pages 1-30 --dry-run
"""
import os
import sys
import json
import re
import argparse
import sqlite3
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pymupdf
from PIL import Image
import numpy as np

import ocr_engine
import parse_entries as PE

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 冻结模式下 __file__ 在临时解包目录：schema.sql 等只读资源走 _MEIPASS，
# 数据库/图片/工作目录走 launcher 的环境变量（与 ingest_engine 一致）。
FROZEN = bool(getattr(sys, "frozen", False))
BUNDLE_ROOT = getattr(sys, "_MEIPASS", ROOT) if FROZEN else ROOT
DATA_ROOT = os.environ.get("NATURALIST_DATA") or (
    os.path.dirname(os.path.abspath(sys.executable)) if FROZEN else ROOT)
LIBRARY_ROOT = os.environ.get("NATURALIST_LIBRARY") or DATA_ROOT
DB_PATH = os.path.join(LIBRARY_ROOT, "db", "naturalist.db")
ASSETS = os.environ.get("NATURALIST_ASSETS") or os.path.join(LIBRARY_ROOT, "assets")
WORK = os.path.join(DATA_ROOT, "work")


# ============================================================
# 数据库
# ============================================================

def book_slug(title):
    """
    书名 -> 安全的文件名标识（纯 ASCII）。
    图鉴名含中文，URL 编码会带来各种坑，直接转 ASCII 更稳。
    """
    s = re.sub(r"[^A-Za-z0-9]+", "_", title).strip("_").lower()
    if not s:
        # 全中文书名：用书名哈希保证唯一
        import hashlib
        s = "book_" + hashlib.md5(title.encode("utf-8")).hexdigest()[:8]
    return s


def get_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    with open(os.path.join(BUNDLE_ROOT, "db", "schema.sql"), "r", encoding="utf-8") as f:
        conn.executescript(f.read())
    migrate_schema(conn)
    conn.commit()
    return conn


# 需要在既有库上补齐的列：表名 -> [(列名, SQL类型)]
# CREATE TABLE IF NOT EXISTS 不会给已存在的表加列，
# 所以库升级后必须显式补列，否则新代码会撞 "no such column"。
MIGRATIONS = {
    "books": [
        ("slug", "TEXT"),
        ("layout", "TEXT"),
        ("status", "TEXT DEFAULT 'active'"),
        ("created_at", "TEXT"),
    ],
    "taxa": [
        ("distribution_cn", "TEXT"),
        ("body_length", "TEXT"),
        ("season", "TEXT"),
        ("host_plants", "TEXT"),
    ],
}


def migrate_schema(conn):
    """给既有数据库补齐新版本引入的列。幂等，可反复调用。"""
    for table, cols in MIGRATIONS.items():
        try:
            have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        except sqlite3.Error:
            continue
        if not have:
            continue
        for name, sqltype in cols:
            if name not in have:
                try:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {sqltype}")
                    print(f"  [迁移] {table}.{name}")
                except sqlite3.Error as e:
                    print(f"  [迁移失败] {table}.{name}: {e}")
    # 旧库的 books 没有 slug，用标题回填
    try:
        rows = conn.execute(
            "SELECT id, title FROM books WHERE slug IS NULL OR slug=''").fetchall()
        for r in rows:
            conn.execute("UPDATE books SET slug=? WHERE id=?",
                         (book_slug(r["title"]), r["id"]))
    except sqlite3.Error:
        pass

    # books.slug 需要唯一约束（用于书目去重），
    # 但旧表建于该约束加入之前，需单独补建
    try:
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_books_slug ON books(slug)")
    except sqlite3.Error as e:
        # 存在重复 slug 时不阻断建库，改为非唯一索引
        try:
            conn.execute("CREATE INDEX IF NOT EXISTS idx_books_slug_nu ON books(slug)")
            print(f"  [迁移] books.slug 存在重复，降级为普通索引")
        except sqlite3.Error:
            pass


def normalize_latin(name, known_genera=None, prefix_index=None):
    """
    规范化拉丁学名。

    OCR 的空格位置本身是有信息的：
        "Cassida pallidicol lis"  -> 属名 "Cassida"，种加词 "pallidicollis"
        "Celyphaflavipalpana"     -> 全部连写，需外部知识切分
        "Aiolopustamu lus"        -> 属名+种加词被连写，空格落在种加词内部

    策略:
      1. 先按空格切成若干段
      2. 若段数 >= 2：首段为属名，其余段拼成种加词（种加词内部不该有空格）
         但首段本身可能是"属名+部分种加词"的连写形式，
         此时用 known_genera / prefix_index 再切一次
      3. 若只有 1 段：用 known_genera 匹配前缀；否则原样返回
    """
    if not name:
        return name

    parts = [p for p in re.split(r"\s+", name.strip()) if p]
    if len(parts) >= 2:
        genus = parts[0]
        # 首段可能是 "属名+种加词前半段" 的连写形式，需再切
        # tail = 后续各段拼起来（种加词被空格截断时的后半部分）
        tail = "".join(parts[1:])
        genus, extra = _split_joined_genus(genus, known_genera, prefix_index, tail)
        epithet = extra + tail
        return f"{genus} {epithet}".strip()

    s = parts[0] if parts else ""
    if known_genera:
        # 长的属名优先匹配
        for g in sorted(known_genera, key=len, reverse=True):
            if s.lower().startswith(g.lower()) and len(s) > len(g):
                return f"{g} {s[len(g):]}"
    return s


    # 属名形态：首字母大写、其余小写、长度合理
    if len(g) < 4 or len(g) > 16:
        return False
    if not g[0].isupper():
        return False
    if not g[1:].islower():
        return False
    return g.isalpha()


# 种加词常见词尾（拉丁/希腊化名词与形容词）
_EPITHET_SUFFIXES = (
    "us", "a", "ae", "um", "is", "ii", "orum", "arum",
    "ensis", "oides", "ana", "anus", "ata", "atum",
    "alis", "aria", "aricus", "ina", "ella", "ellum",
    "ica", "icus", "osa", "osus", "ans", "ens", "ons",
    "ax", "ex", "ix", "yx", "if", "ior", "eius",
)
_EPITHET_TAILS = ("ns", "x", "ps", "st", "ct", "nt", "rt",
                  "lt", "ss", "ll", "mm")


def _is_valid_epithet(s):
    """判断一个完整的种加词是否形态合法。"""
    if not s or len(s) < 4 or len(s) > 24:
        return False
    if not s.isalpha() or not s.islower():
        return False
    if s.endswith(_EPITHET_SUFFIXES) or s.endswith(_EPITHET_TAILS):
        return True
    return False


def _is_epithet_fragment(s):
    """种加词的**残片**（被空格截断的前半段）形态校验。

    例："Aiolopustamu lus" -> 前半段 "tamu" 之后接 "lus" 才完整。
    残片本身不是合法种加词，但必须满足"补全后可能合法"的基本形态。
    """
    if not s or len(s) < 2 or len(s) > 20:
        return False
    if not s.isalpha() or not s.islower():
        return False
    return True


def _split_joined_genus(token, known_genera=None, prefix_index=None, tail=""):
    """
    把 "Aiolopustamu" 这类"属名+种加词开头"的连写串切开。

    返回 (属名, 剩余部分)。无法切分则原样返回。

    两个知识来源：
      1. known_genera —— 权威属名词表（目录页提取），最可靠
      2. prefix_index —— 前缀频次索引（由本页多个种自举得出），
         用于目录里没收录的属

    切分判据（两个条件都要满足）：
      a) 剩余部分必须**像个种加词**（词尾合法、长度合理）
      b) 切出的属名长度合理（4~16）

    tail —— 种加词被空格截断时的后半段（如 "Aiolopustamu lus" 中
    首段是 "Aiolopustamu"，tail 是 "lus"）。校验时用 "剩余+taiI"
    拼成完整种加词再判断，避免把 "tamu" 这种残片误判为非法。

    条件 (a) 至关重要：属名词表里可能有截断的条目（如 "Calli"），
    若只按"前缀匹配"就切，"Calliptamus" 会被切成 "Calli + ptamus"，
    而 "ptamus" 根本不是种加词。
    """
    if not token:
        return token, ""
    t = re.sub(r"[^A-Za-z\-]", "", token)
    if len(t) < 8:
        return token, ""

    def _ok_genus(g):
        return (len(g) >= 4 and len(g) <= 16 and g[0].isupper()
                and g[1:].islower() and g.isalpha())

    def _ok_epithet(rest):
        """剩余部分必须像个种加词（或可补全成种加词的残片）"""
        if not _is_epithet_fragment(rest):
            return False
        if tail:
            # 残片 + 尾部 必须构成完整合法的种加词
            return _is_valid_epithet(rest + tail)
        return _is_valid_epithet(rest)

    # 1) 权威属名词表
    if known_genera:
        for g in sorted(known_genera, key=len, reverse=True):
            if not _ok_genus(g):
                continue
            if t.lower().startswith(g.lower()):
                rest = t[len(g):]
                if _ok_epithet(rest):
                    return g, rest

    # 2) 前缀索引（自举）：取能匹配的最长前缀
    if prefix_index:
        best = None
        for p in prefix_index:
            if not _ok_genus(p):
                continue
            if t.lower().startswith(p.lower()):
                # 剩余部分必须像个种加词，否则这个前缀不是属名
                if not _ok_epithet(t[len(p):]):
                    continue
                if best is None or len(p) > len(best):
                    best = p
        if best:
            rest = t[len(best):]
            if _ok_epithet(rest):
                return best, rest

    return token, ""



def split_latin_name(compact, prefix_index, genus_hint=None):
    """
    切分连写的拉丁名 -> 规范化的 "属名 种加词"。
    优先使用权威属名词表（目录页提取），其次用前缀频次索引。
    """
    import split_latin as SL
    g, e = SL.split_binomial(compact, prefix_index, genus_hint)
    if g:
        g, e = SL.refine_with_morphology(g, e)
        # 种加词内部不该有空格
        e = re.sub(r"\s+", "", e)
        return f"{g} {e}".strip()
    return re.sub(r"\s+", " ", compact).strip()


def harvest_genera(entries):
    """
    从一批条目中收集"候选属名"。

    OCR 会把 "Cassida pallidicol lis" 的空格整个吞掉，
    仅靠单条无法切分。但图鉴里同一属的多个种会重复出现，
    且属名本身是合法的拉丁属名词形。

    启发式:
      1. 收集所有拉丁串（连写形态）
      2. 枚举每个串的前缀作为候选属名
      3. 一个候选属名"解释力"= 以它开头且剩余部分非空的串数
      4. 保留解释力 >= 2 的候选；同解释力时取更长者
         （如 "Galeruca" 与 "Galeruc" 同解释力，取长的）
    """
    cands = set()
    for e in entries:
        if e.get("kind") != "species":
            continue
        s = re.sub(r"[^A-Za-z\-]", "", e["latin"])
        if len(s) >= 6:
            cands.add(s)

    # 统计每个前缀能解释多少个不同的种
    cover = {}
    for p_len in range(4, 23):
        pref = set()
        for s in cands:
            if len(s) > p_len:
                pref.add(s[:p_len])
        for p in pref:
            cover.setdefault(p, set()).add(p)

    # 计算"解释力"：以 p 开头且剩余非空的串集合
    def explains(p):
        return {s for s in cands if s.lower().startswith(p.lower()) and len(s) > len(p)}

    scored = []
    for p in cover:
        if not p[0].isupper():
            continue
        ex = explains(p)
        if len(ex) >= 2:
            scored.append((len(ex), len(p), p))

    # 同解释力取更长前缀；再剔除被更长同解释力前缀包含的短前缀
    scored.sort(key=lambda t: (-t[0], -t[1]))
    genera = set()
    for n, L, p in scored:
        # 若已有更长的前缀解释同一批串，跳过
        redundant = False
        for g in genera:
            if all(s.lower().startswith(g.lower()) for s in explains(p)):
                redundant = True
                break
        if not redundant:
            genera.add(p)

    return genera


def ensure_genus(conn, genus_latin):
    """
    确保属条目存在，返回 genus_id。
    图鉴常直接以种为单位排版，属名需从种名反推并自动建立。

    注意：反推的属条目没有中文名，不能把拉丁名塞进 name_zh ——
    那会让中文检索出现一堆拉丁串，也会污染按中文名排序的列表。
    """
    if not genus_latin:
        return None
    grow = conn.execute(
        "SELECT id FROM taxa WHERE rank='genus' AND name_latin=?", (genus_latin,)
    ).fetchone()
    if grow:
        return grow["id"]

    cur = conn.execute(
        """INSERT INTO taxa (rank, name_zh, name_latin, rank_level, notes)
           VALUES ('genus', ?, ?, 4, ?)""",
        (f"[属] {genus_latin}", genus_latin, "由种名反推的属条目（中文名待补）"),
    )
    return cur.lastrowid


def upsert_taxon(conn, entry, book_id, page_no, known_genera=None, matcher=None,
                 prefix_index=None):
    """
    插入或更新一个物种条目，返回 (taxon_id, is_new, confidence, how)。

    多图鉴累积的关键：不能只靠"插入或更新"，必须能识别
    "这条记录是不是已经存在过（换个写法）"。
    因此借 name_match.TaxonMatcher 做跨书匹配：
      - 匹配到 -> 更新 + 记录溯源 + 记学名别名
      - 没匹配 -> 新建 + 记溯源
    """
    name_latin = normalize_latin(entry["latin"], known_genera, prefix_index)
    if " " in name_latin:
        genus, epithet = name_latin.split(" ", 1)
    else:
        genus, epithet = name_latin, None

    confidence, how = 0.0, "new"
    tid = None

    if matcher is not None:
        tid, confidence, how = matcher.match(
            entry["zh"], name_latin, entry.get("authority"))
        if tid is not None:
            # 命中已有记录：补齐信息 + 记录该书写法为别名
            conn.execute(
                """UPDATE taxa SET
                     name_latin=COALESCE(NULLIF(name_latin,''), ?),
                     authority=COALESCE(authority, ?),
                     updated_at=datetime('now')
                   WHERE id=?""",
                (name_latin, entry.get("authority"), tid))
            matcher.record_alias(tid, name_latin)
            record_taxon_source(conn, tid, book_id, page_no, entry)
            return tid, False, confidence, how

    # 属条目自动建立（种名反推）
    genus_id = None
    if genus and entry["kind"] == "species":
        genus_id = ensure_genus(conn, genus)
    elif genus:
        genus_id = None

    rank = "species" if entry["kind"] == "species" else "genus"
    try:
        cur = conn.execute(
            """INSERT INTO taxa
               (rank, name_zh, name_latin, genus_id, authority, rank_level, notes)
               VALUES (?,?,?,?,?,?,?)""",
            (rank, entry["zh"], name_latin, genus_id, entry.get("authority"),
             5 if rank == "species" else 4,
             f"来源: book#{book_id}, p.{page_no}"),
        )
        tid = cur.lastrowid
    except sqlite3.IntegrityError:
        # 唯一索引冲突：另一条记录已占用该学名 —— 取回它并按别名处理
        row = conn.execute(
            "SELECT id FROM taxa WHERE rank=? AND COALESCE(name_latin,name_zh)=?",
            (rank, name_latin),
        ).fetchone()
        if row:
            tid = row["id"]
            if matcher is not None:
                matcher.record_alias(tid, name_latin)
            record_taxon_source(conn, tid, book_id, page_no, entry)
            return tid, False, 0.9, "integrity_fallback"
        raise

    record_taxon_source(conn, tid, book_id, page_no, entry)
    return tid, True, confidence, how


def record_taxon_source(conn, taxon_id, book_id, page_no, entry):
    """记录条目级溯源：该种在此书的此页被采录到"""
    try:
        conn.execute(
            """INSERT OR IGNORE INTO taxon_sources
               (taxon_id, book_id, page_no, fig_no, zh_name, latin_name)
               VALUES (?,?,?,?,?,?)""",
            (taxon_id, book_id, page_no, entry.get("fig_no"),
             entry.get("zh"), entry.get("latin")))
    except Exception:
        pass


def record_image_source(conn, image_id, book_id, page_no, crop_rect=None):
    """记录图片级溯源"""
    try:
        conn.execute(
            """INSERT OR IGNORE INTO image_sources
               (image_id, book_id, page_no, crop_rect) VALUES (?,?,?,?)""",
            (image_id, book_id, page_no,
             json.dumps(crop_rect) if crop_rect else None))
    except Exception:
        pass


def _merge_list_field(existing, new):
    """
    合并"列表型"字段（分布、寄主等）。

    分布这类字段是**集合**而非字符串：
    第一本书说"北京、河北、山西"，第二本说"北京、江苏、浙江"，
    正确的做法是取**并集**，而不是二选一 —— 否则会丢失信息。

    返回合并后的字符串；无法合并时返回 None（表示不该动）。
    """
    if not existing:
        return new
    if not new:
        return None

    # 按中英文分隔符切分
    def _split(s):
        parts = re.split(r"[、，,;；]\s*", s)
        return [p.strip() for p in parts if p.strip()]

    old = _split(existing)
    new_items = _split(new)
    if not old or not new_items:
        return None

    old_set = set(old)
    merged = list(old)
    added = 0
    for it in new_items:
        if it not in old_set:
            merged.append(it)
            added += 1

    if added == 0:
        return None          # 完全被覆盖，无需改动
    # 并集显著变大才更新，避免零碎噪声堆积
    if added >= max(1, len(old) // 3):
        return "、".join(merged)
    return None


def write_description(conn, taxon_id, desc, book_id, page_no):
    """
    把解析出的正文信息写入数据库。

    多图鉴累积的关键策略：**不覆盖，要互补**。
      - 分布/寄主等集合型字段 -> 取并集
      - 体长/出现期等单值型字段 -> 补充空缺，或保留更详细的
      - 识别特征 -> 按内容去重追加（不同图鉴的描述互补）
    所有来源都记进 character_sources / taxon_sources。

    返回写入的特征条数。
    """
    if not desc:
        return 0

    # 1) 补充 taxa 上的字段
    #    集合型：分布、寄主 -> 并集
    #    单值型：体长、出现期 -> 填空或取更详细的
    set_fields = {
        "distribution": "distribution_cn",
        "host_plants": "host_plants",
    }
    single_fields = {
        "body_length": "body_length",
        "season": "season",
    }

    sets, vals = [], []
    for src_key, col in set_fields.items():
        val = (desc.get(src_key) or "").strip()
        if not val:
            continue
        cur = conn.execute(f"SELECT {col} FROM taxa WHERE id=?",
                           (taxon_id,)).fetchone()
        existing = (cur[col] if cur else None) or ""
        merged = _merge_list_field(existing, val)
        if merged:
            sets.append(f"{col}=?")
            vals.append(merged)

    for src_key, col in single_fields.items():
        val = (desc.get(src_key) or "").strip()
        if not val:
            continue
        cur = conn.execute(f"SELECT {col} FROM taxa WHERE id=?",
                           (taxon_id,)).fetchone()
        existing = (cur[col] if cur else None) or ""
        if not existing:
            sets.append(f"{col}=?")
            vals.append(val)
        elif len(val) > len(existing) * 1.5:
            # 明显更详细的描述才替换
            sets.append(f"{col}=?")
            vals.append(val)
    if desc.get("description"):
        cur = conn.execute("SELECT notes FROM taxa WHERE id=?", (taxon_id,)).fetchone()
        if not (cur and cur["notes"]):
            sets.append("notes=?")
            vals.append(desc["description"][:2000])
    if sets:
        vals.append(taxon_id)
        conn.execute(f"UPDATE taxa SET {', '.join(sets)} WHERE id=?", vals)

    # 2) 写入识别特征（按内容去重）
    n = 0
    for c in desc.get("characters") or []:
        text = (c.get("text") or "").strip()
        # 阈值说明：早期用 6 字过滤掉"后翅透明"这类简短但有效的特征。
        # 特征是否有效由"是否描述形态"决定（parse_description 已过滤），
        # 这里只兜住极端短的碎片。
        if len(text) < 4:
            continue
        exists = conn.execute(
            "SELECT id FROM characters WHERE taxon_id=? AND char_text=? LIMIT 1",
            (taxon_id, text)).fetchone()
        if exists:
            # 已有的特征补记来源
            try:
                conn.execute(
                    """INSERT OR IGNORE INTO character_sources
                       (character_id, book_id, page_no, raw_text) VALUES (?,?,?,?)""",
                    (exists["id"], book_id, page_no, text))
            except Exception:
                pass
            continue
        try:
            cur = conn.execute(
                """INSERT INTO characters
                   (taxon_id, body_part, char_text, weight, page_ref)
                   VALUES (?,?,?,?,?)""",
                (taxon_id, c.get("body_part") or "整体", text,
                 2, page_no))
            conn.execute(
                """INSERT OR IGNORE INTO character_sources
                   (character_id, book_id, page_no, raw_text) VALUES (?,?,?,?)""",
                (cur.lastrowid, book_id, page_no, text))
            n += 1
        except Exception:
            continue

    return n


def link_genus_member(conn, taxon_id, genus_id):
    if genus_id and taxon_id:
        conn.execute(
            "INSERT OR IGNORE INTO genus_members (genus_id, species_id) VALUES (?,?)",
            (genus_id, taxon_id),
        )


# ============================================================
# PDF 渲染
# ============================================================

def render_page(doc, page_idx, dpi=200, out_path=None):
    """渲染单页为 PNG，返回 (路径, PIL Image)"""
    page = doc[page_idx]
    zoom = dpi / 72.0
    mat = pymupdf.Matrix(zoom, zoom)
    pix = page.get_pixmap(matrix=mat, colorspace=pymupdf.csRGB)
    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    if out_path:
        img.save(out_path)
    return out_path, img


def extract_embedded(doc, page_idx, out_path):
    """
    提取页面内嵌的原始扫描图（比渲染更清晰）。
    失败返回 None。
    """
    page = doc[page_idx]
    imgs = page.get_images(full=True)
    if not imgs:
        return None
    best = max(imgs, key=lambda im: im[2] * im[3])
    xref = best[0]
    try:
        info = doc.extract_image(xref)
        data = info["image"]
        ext = info["ext"]
        tmp = out_path + f".{ext}"
        with open(tmp, "wb") as f:
            f.write(data)
        if ext in ("png", "jpeg", "jpg"):
            return tmp
        # 转换其他格式
        im = Image.open(tmp)
        im.convert("RGB").save(out_path + ".png")
        os.remove(tmp)
        return out_path + ".png"
    except Exception:
        return None


# ============================================================
# 版面分析：图版区域 vs 文字区域
# ============================================================

def scan_index_pages(doc, rng, dpi, known_genera, max_pages=90):
    """
    扫描图鉴的索引页（目录页），建立"权威物种注册表"。

    返回: {归一化学名: {zh, latin, authority, fig_no}}

    索引页的识别特征（自动判定，不写死页码）：
      - 一页能解析出 >= 20 个条目
      - 其中 >= 10 个带图号
    满足这两条的页就是索引页。

    注册表的价值：
      - 正文页大字号中文名容易被 OCR 漏字（"华北蝼蛄" -> "华北"）
      - 图号是图版照片挂到物种上的唯一可靠线索
      - 索引页的空格位置正确，不用猜连写切分点
    """
    import parse_index as PI

    registry = {}
    found_pages = []
    lo = min(rng) if rng else 1
    hi = max(rng) if rng else doc.page_count
    # 索引页（目录）通常在全书靠前。只在一个有限的窗口里找，
    # 并且**找到索引页之后，连续 5 页都不像索引页才停** —— 免得白扫几百页。
    #
    # 关键：判定"连续错过"只在**已经找到过索引页之后**才生效。
    # 否则书的前言/版权页（都不是索引页）会被误判成"索引页已结束"，
    # 导致真正的目录页被跳过。
    #
    # 若用户指定了页范围（试跑），索引页可能不在范围内，
    # 那就从该范围的开头往前后各看一点。
    scan_from = max(1, lo - 8)
    scan_to = min(hi, scan_from + 80)
    checked = 0
    misses = 0

    for pno in range(scan_from, scan_to + 1):
        if checked >= max_pages:
            break
        if misses >= 5 and found_pages:
            break
        checked += 1
        idx = pno - 1
        try:
            page_path = os.path.join(WORK, f"p{pno:04d}.jpg")
            if not os.path.exists(page_path):
                _, img = render_page(doc, idx, dpi=dpi, out_path=page_path)
                img.convert("RGB").save(page_path, quality=92)
            items = ocr_engine.ocr_page(page_path, min_conf=0.5)
            lines = ocr_engine.cluster_lines(items)
            entries = PI.parse_index_lines(lines)
        except Exception as e:
            print(f"  [warn] 索引页 p{pno} 失败: {e}")
            continue

        if len(entries) < 20 or sum(1 for e in entries if e.get("fig_no")) < 10:
            misses += 1
            continue
        misses = 0

        found_pages.append(pno)
        for e in entries:
            lat = normalize_latin(e["latin"], known_genera)
            # 连写的学名（OCR 吞了空格）也要收：
            # 索引页上 "Cinarabungeanae" 很常见，
            # 用属名词表切开后同样是权威条目。
            if " " not in lat:
                g, ep = _split_joined_genus(lat, known_genera)
                if not ep:
                    continue
                lat = f"{g} {ep}"
            key = _latin_key(lat)
            if not key:
                continue
            rec = registry.get(key)
            if rec is None:
                registry[key] = {
                    "zh": e["zh"], "latin": lat,
                    "authority": e.get("authority"),
                    "fig_no": e.get("fig_no"),
                    "page": pno,
                }
            elif e.get("fig_no") and not rec.get("fig_no"):
                rec["fig_no"] = e["fig_no"]

    if found_pages:
        print(f"  索引页 {len(found_pages)} 页: {found_pages[:12]}"
              f"{' …' if len(found_pages) > 12 else ''}")
        n_fig = sum(1 for r in registry.values() if r.get("fig_no"))
        print(f"  索引条目 {len(registry)} 条（其中带图号 {n_fig} 条）")
    return registry


def _latin_key(name):
    """
    学名比较用的归一化键。

    直接去掉所有非字母会把 "Cinara bungeanae" 与 "Cinarabungeanae"
    变成同一个键（这正是我们想要的），但切分点略有差异时
    （"Cinara bungeana" vs "Cinarabungeanae"）就匹配不上。

    所以用 **属名 + 种加词前若干字母** 作为键，
    容忍切分点的微小差异。
    """
    if not name:
        return ""
    s = re.sub(r"[^a-z]", "", name.lower())
    if not s:
        return ""
    return s[:14]


def link_plates_to_species(conn, book_id, plate_cells, plate_captions,
                           index_registry, fig_index, slug):
    """
    收尾：把图版切出的单物种图挂到对应的物种上。

    图版页与正文页常常不在同一页，正文条目拿不到图版的照片。
    靠**图号**把两边连起来：
        索引页/正文页  ->  图号  ->  物种
        图版页          ->  图注  ->  格子  ->  照片

    返回新挂上的图片数。
    """
    added = 0

    # 图号 -> taxon_id：先从索引注册表取，再补充正文页收集到的
    fig2taxon = dict(fig_index)
    for rec in (index_registry or {}).values():
        fid = rec.get("fig_no")
        if not fid:
            continue
        row = conn.execute(
            "SELECT id FROM taxa WHERE name_latin=? AND rank='species'",
            (rec["latin"],)).fetchone()
        if row:
            fig2taxon.setdefault(fid, row["id"])

    if not fig2taxon:
        return 0

    for (pno, plate_id), cells in (plate_cells or {}).items():
        if not cells:
            continue
        capt = plate_captions.get(pno) or []
        for idx, path, bbox in cells:
            # 找到这个格子的图注
            fig = None
            for ci, cfig in capt:
                if ci == idx:
                    fig = cfig
                    break
            if fig is None:
                continue
            tid = fig2taxon.get(fig)
            if tid is None:
                continue

            # 该物种是否已经有这张图
            rel = os.path.relpath(path, ROOT).replace("\\", "/")
            dup = conn.execute(
                "SELECT id FROM images WHERE taxon_id=? AND file_path=?",
                (tid, rel)).fetchone()
            if dup:
                continue

            cur = conn.execute(
                """INSERT INTO images (taxon_id, plate_id, file_path, role, caption, is_hero)
                   VALUES (?,?,?,?,?,?)""",
                (tid, plate_id, rel, "habitus", f"图 {fig}", 0),
            )
            record_image_source(conn, cur.lastrowid, book_id, pno)
            added += 1

    conn.commit()
    return added


def detect_regions(items, page_w, page_h):
    """
    依据文本块的分布粗判版面:
      - 图版页: 文字块集中在页面下部或中部的一列（窄列）
      - 文字页: 文字块覆盖整个页面宽度（宽列）
    返回 "plate" / "text" / "mixed"
    """
    if not items:
        return "text"

    # 计算文本块宽度占比
    widths = [d["x1"] - d["x0"] for d in items]
    max_w = max(widths) if widths else 0
    cover = max_w / page_w if page_w else 0

    # 索引/目录页：一页几十条「中文名 + 拉丁名 + 年份 + 页码」。
    # 这类页绝不能当图版：此前整页文字图被挂到每个物种名下，
    # 出现"拉丁名单被识别成昆虫图片"的问题。
    n_year_latin = 0
    for d in items:
        t = d.get("text") or ""
        if re.search(r"(1[6-9]\d\d|20\d\d)", t) and re.search(r"[A-Z][a-z]{2,}", t):
            n_year_latin += 1
    if n_year_latin >= 15:
        return "index"

    # 文本块数量少 -> 图版页
    n = len(items)
    if n < 12:
        return "plate"
    if cover > 0.55:
        return "text"
    return "plate"


# 图注：纯数字 / "图12" / "12a" 之类
RE_CAPTION_NO = re.compile(r"^(?:图\s*)?(\d{1,4})(?:\s*[-–]\s*(\d{1,4}))?$")
RE_CAPTION_ALPHA = re.compile(r"^(?:图\s*)?(\d{1,4})\s*([a-zA-Z])$")


def extract_plate_captions(items, cells, img):
    """
    从图版页上找出每个照片格对应的**图注图号**。

    图版的排布是"照片 + 紧邻的照片号"，例如:
        [照片 12]  [照片 13]
        [照片 14]  [照片 15]

    做法：
      1. 找出页面上所有"像图注"的文本框（纯数字 / "图12" / "12a"）
      2. 对每个图注，找**离它最近的格子**（按中心点距离）
      3. 图注可能在格子的上方或下方，两种都试

    返回 [(格子序号, 图号字符串), ...]
    """
    if not items or not cells:
        return []

    W, H = img.size

    # 1) 候选图注
    caps = []
    for it in items:
        t = (it.get("text") or "").strip().rstrip(".")
        if not t or len(t) > 8:
            continue
        m = RE_CAPTION_NO.match(t)
        if m:
            no = m.group(1)
            if m.group(2):
                no = f"{no}-{m.group(2)}"
            caps.append((it, no))
            continue
        m = RE_CAPTION_ALPHA.match(t)
        if m:
            caps.append((it, f"{m.group(1)}{m.group(2).lower()}"))

    if not caps:
        return []

    # 2) 格子中心
    boxes = []
    for idx, path, bbox in cells:
        x, y, w, h = bbox
        boxes.append((idx, x + w / 2.0, y + h / 2.0, w, h))

    # 3) 每个图注归到最近的格子
    out = []
    for it, no in caps:
        # 归一化到 0~1，与格子的 bbox 同一坐标系
        cx = (it["x0"] + it["x1"]) / 2.0 / max(W, 1)
        cy = it["cy"] / max(H, 1)
        best = None
        bestd = None
        for idx, bx, by, bw, bh in boxes:
            # 图注应在格子的垂直范围附近（上方或下方）
            if not (by - bh * 0.6 <= cy <= by + bh * 0.6 + 0.06):
                continue
            dx = abs(cx - bx)
            dy = abs(cy - by)
            # 水平优先：图注基本就在照片正下方或正上方
            d = dx * 2.0 + dy
            if bestd is None or d < bestd:
                bestd = d
                best = idx
        if best is not None:
            out.append((best, no))

    # 同一格子只保留一个图注（取最先出现的）
    seen = set()
    uniq = []
    for idx, no in out:
        if idx in seen:
            continue
        seen.add(idx)
        uniq.append((idx, no))
    return uniq


def figure_grid_boxes(page_w, page_h, cols=3, rows=4):
    """
    图版页的标准网格：切成 cols x rows 的候选图框。
    中国图鉴常用 3列x4行 或 2列x多行。
    """
    boxes = []
    cw = page_w / cols
    ch = page_h / rows
    for r in range(rows):
        for c in range(cols):
            x0 = c * cw + cw * 0.04
            y0 = r * ch + ch * 0.04
            x1 = (c + 1) * cw - cw * 0.04
            y1 = (r + 1) * ch - ch * 0.04
            boxes.append((x0, y0, x1, y1))
    return boxes


def save_thumb(img, out_path, size=(420, 420)):
    """生成缩略图"""
    im = img.copy()
    im.thumbnail(size, Image.LANCZOS)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    im.save(out_path, quality=88)
    return out_path


def save_plate(img, out_path):
    """保存整版图"""
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    img.save(out_path, quality=92)
    return out_path


# ============================================================
# 主流程
# ============================================================

def process_book(pdf_path, book_title, pages=None, dry_run=False, dpi=200,
                 authors=None, year=None, publisher=None, limit_species=None):
    doc = pymupdf.open(pdf_path)
    total = doc.page_count
    os.makedirs(WORK, exist_ok=True)
    os.makedirs(os.path.join(ASSETS, "plates"), exist_ok=True)
    os.makedirs(os.path.join(ASSETS, "thumbs"), exist_ok=True)

    conn = get_db()
    slug = book_slug(book_title)

    # 书目去重：同一本书重复导入时复用同一条记录，
    # 这样"重新导入"不会产生重复书目，溯源关系也保持稳定。
    # 不依赖 UNIQUE 约束（老库可能没有），改用显式查询。
    existing = conn.execute(
        "SELECT id FROM books WHERE slug=? OR (title=? AND file_path=?)",
        (slug, book_title, pdf_path)).fetchone()
    if existing:
        book_id = existing["id"]
        conn.execute(
            """UPDATE books SET authors=?, publisher=?, year=?, file_path=?,
                                page_count=?, status='active' WHERE id=?""",
            (authors, publisher, year, pdf_path, total, book_id))
    else:
        cur = conn.execute(
            """INSERT INTO books (title, authors, publisher, year, file_path,
                                  page_count, usage_note, slug, status)
               VALUES (?,?,?,?,?,?,?,?, 'active')""",
            (book_title, authors, publisher, year, pdf_path, total,
             "个人学习用途；图片版权归原图鉴作者与出版社", slug))
        book_id = cur.lastrowid
    conn.commit()

    # 跨书物种匹配器
    import name_match as NM
    matcher = NM.TaxonMatcher(conn)

    if pages:
        lo, hi = (pages.split("-") + [pages])[:2]
        rng = range(int(lo), min(int(hi), total) + 1)
    else:
        rng = range(1, total + 1)

    stats = {"pages": 0, "species": 0, "chars": 0, "plates": 0, "images": 0}
    t0 = time.time()
    species_seen = 0
    # (页码, plate_id) -> [(格号, 文件路径, bbox), ...]
    plate_cells = {}
    # 图号 -> taxon_id。跨页有效：
    #   正文页给物种标图号，图版页给图片标图注，两边靠图号对上。
    # 这是把图片正确挂到物种上的关键 —— 图版常与正文不在同一页。
    fig_index = {}
    # 本页图版上的图注（OCR 出来的图号串）-> 格子序号
    plate_captions = {}

    # 属名词表：优先用目录页提取的权威属名，其次随处理过程累积
    known_genera = set()
    skeleton_path = os.path.join(BUNDLE_ROOT, "db", "taxonomy_skeleton.json")
    if os.path.exists(skeleton_path):
        with open(skeleton_path, "r", encoding="utf-8") as f:
            sk = json.load(f)
        for g in sk.get("genera", []):
            known_genera.add(g)
        print(f"已载入目录属名 {len(known_genera)} 个")

    # ---------- 第一遍：索引页 ----------
    #
    # 索引页（目录）是图鉴里最规整的部分，每行一个种：
    #     白皮松长足大蚜 Cinara bungeanae            39
    # 它给出三样正文页拿不到的东西：
    #   1. 权威中文名（正文页大字号中文名常被 OCR 漏字）
    #   2. 图号（把图版上的照片挂到物种上的唯一可靠线索）
    #   3. 规范双名法（空格位置正确）
    #
    # 先扫索引页建"注册表"，正文页的条目再按学名去注册表里校正。
    index_registry = {}
    if not dry_run:
        index_registry = scan_index_pages(doc, rng, dpi, known_genera)
        if index_registry:
            print(f"索引页注册表：{len(index_registry)} 条")

    # 前缀索引：用于切分连写拉丁名
    import split_latin as SL
    prefix_index = {}
    # 累积所有见过的拉丁串，索引按需增量更新（避免每页 O(n²) 重建）
    all_latin_strings = []

    for pno in rng:
        idx = pno - 1
        try:
            page_path = os.path.join(WORK, f"p{pno:04d}.jpg")
            _, img = render_page(doc, idx, dpi=dpi, out_path=page_path)
            if not os.path.exists(page_path):
                img.convert("RGB").save(page_path, quality=92)

            items = ocr_engine.ocr_page(page_path, min_conf=0.55)
            lines = ocr_engine.cluster_lines(items)
            region = detect_regions(items, img.width, img.height)

            entries = PE.parse_page_lines(lines)

            # 建立"行下标 -> 条目"映射，便于回填正文段落
            entry_line_idx = []
            for i, ln in enumerate(lines):
                joined = PE._clean(" ".join(d["text"] for d in ln))
                if joined and PE.parse_line(joined):
                    entry_line_idx.append(i)

            # 提取每个条目后面的正文段落（形态描述/分布/采集记录）
            import parse_description as PD
            for i, e in enumerate(entries):
                if i < len(entry_line_idx):
                    paras = PD.group_paragraphs_after_entry(lines, entry_line_idx[i])
                    e["desc"] = PD.parse_description_block(paras)
                else:
                    e["desc"] = {}

            # 用本页 + 已处理页的拉丁串构建前缀索引，用于切分连写学名
            # 累积所有见过的拉丁串，索引按需增量更新（避免每页 O(n²) 重建）
            page_strings = [e["latin"] for e in entries]
            all_latin_strings.extend(page_strings)
            if len(all_latin_strings) % 25 == 0 or not prefix_index:
                prefix_index = SL.build_prefix_index(all_latin_strings, min_count=2)

            # 记录图版
            plate_id = None
            if region in ("plate", "mixed") and entries:
                plate_file = os.path.join(ASSETS, "plates", f"{slug}_p{pno:04d}.jpg")
                # 文件已存在则不重复保存（重跑时省掉大量 JPEG 编码）
                if not os.path.exists(plate_file):
                    save_plate(img, plate_file)
                rel = os.path.relpath(plate_file, ROOT).replace("\\", "/")

                # 切分图版：把整版拆成单个物种的图
                cells = []
                try:
                    import plate_split as PS
                    cells = PS.split_plate(
                        img, os.path.join(ASSETS, "figures"),
                        slug, pno)
                except Exception as ex:
                    print(f"  [warn] p{pno} 图版切分失败: {ex}")

                c = conn.execute(
                    "INSERT INTO plates (source_book, source_id, plate_no, book_page, caption, crop_rect) VALUES (?,?,?,?,?,?)",
                    (book_title, book_id, f"p{pno}", pno,
                     " | ".join(e["raw"] for e in entries[:8]),
                     json.dumps(cells[0][2]) if cells else None),
                )
                plate_id = c.lastrowid
                stats["plates"] += 1
                stats["figures"] = stats.get("figures", 0) + len(cells)
                plate_cells[(pno, plate_id)] = cells

                # 抽取图版上的图注图号 -> 格子序号
                plate_captions[pno] = extract_plate_captions(items, cells, img)

            # 规范化拉丁名（连写的按前缀切分）
            for e in entries:
                e["latin"] = split_latin_name(e["latin"], prefix_index, known_genera)
                if " " in e["latin"]:
                    g0 = e["latin"].split(" ")[0]
                    if re.match(r"^[A-Z][a-z]{2,19}$", g0):
                        known_genera.add(g0)

            # 用索引页注册表校正条目
            #
            # 正文页的缺陷：
            #   - 大字号中文名常被 OCR 漏字（"华北蝼蛄" -> "华北"）
            #   - 图号可能没识别出来
            # 索引页的权威版本可以补上这些。
            if index_registry:
                for e in entries:
                    key = _latin_key(e["latin"])
                    rec = index_registry.get(key)
                    if not rec:
                        continue
                    # 中文名：索引页更完整
                    if len(rec["zh"]) > len(e["zh"]):
                        e["zh"] = rec["zh"]
                    # 图号：正文页没有就补上
                    if not e.get("fig_no") and rec.get("fig_no"):
                        e["fig_no"] = rec["fig_no"]
                    # 命名人：正文页没有就补上
                    if not e.get("authority") and rec.get("authority"):
                        e["authority"] = rec["authority"]

            for e in entries:
                if limit_species and species_seen >= limit_species:
                    break
                if dry_run:
                    print(f"p{pno} [{region}] {e['kind']:7} {e['zh']:18} {e['latin']:30} fig={e['fig_no']}")
                    species_seen += 1
                    continue
                tid, is_new, conf, how = upsert_taxon(
                    conn, e, book_id, pno, known_genera, matcher=matcher,
                    prefix_index=prefix_index)
                if is_new:
                    stats["species"] += 1
                    species_seen += 1
                else:
                    stats["merged"] = stats.get("merged", 0) + 1
                    stats.setdefault("merge_how", {})
                    stats["merge_how"][how] = stats["merge_how"].get(how, 0) + 1

                # 归入属（属名从规范化后的种名取）
                if e["kind"] == "species":
                    g = normalize_latin(e["latin"], known_genera,
                                        prefix_index).split(" ")[0]
                    gid = ensure_genus(conn, g)
                    if gid:
                        known_genera.add(g)
                        link_genus_member(conn, tid, gid)
                        conn.execute(
                            "UPDATE taxa SET genus_id=? WHERE id=?", (gid, tid))

                # 写入形态描述等正文信息
                n_chars = write_description(conn, tid, e.get("desc") or {},
                                            book_id, pno)
                if n_chars:
                    stats["chars"] = stats.get("chars", 0) + n_chars

                # 记录图号 -> 物种，供后面图版页的图片挂载
                if e["fig_no"]:
                    fig_index.setdefault(e["fig_no"], tid)

                # 图号 -> 图片记录（关联到图版）
                # 只允许 figures/ 单物种切图入库；整版图 assets/plates/ 绝不挂到物种，
                # 否则索引页/整页图会被当成昆虫照片展示（拉丁名单冒充标本图）。
                if e["fig_no"] and plate_id and region != "index":
                    img_rel = None

                    # 优先指向"切分后的单物种图"而不是整版图。
                    #
                    # 挂载策略（按可靠性排序）：
                    #   1) 图版页上的**图注图号**与本条目的图号一致
                    #      —— 最可靠，图注本来就标着"图 12"
                    #   2) 同页条目按**图号出现顺序**与格子顺序对应
                    #      —— 图版页常与正文同页，图注自左向右、自上而下排布
                    #   3) 都不中 -> 只挂整版图，不硬猜
                    cells = plate_cells.get((pno, plate_id)) or []
                    cell_idx = None
                    if cells:
                        # 1) 用图注图号精确匹配
                        capt = plate_captions.get(pno) or []
                        for ci, cfig in capt:
                            if cfig and cfig == e["fig_no"]:
                                cell_idx = ci
                                break
                        # 2) 退回到顺序对应
                        if cell_idx is None:
                            order = [x["fig_no"] for x in entries
                                     if x.get("fig_no")]
                            try:
                                pos = order.index(e["fig_no"])
                                if pos < len(cells):
                                    cell_idx = cells[pos][0]
                            except ValueError:
                                cell_idx = None
                    if cell_idx is not None:
                        fig_path = os.path.join(
                            ASSETS, "figures", f"{slug}_p{pno:04d}_c{cell_idx}.jpg")
                        if os.path.exists(fig_path):
                            img_rel = os.path.relpath(fig_path, ROOT).replace("\\", "/")

                    if not img_rel:
                        # 没有可靠的单物种切图就不挂图，宁缺毋滥
                        continue

                    cur = conn.execute(
                        """INSERT INTO images (taxon_id, plate_id, file_path, role, caption, is_hero)
                           VALUES (?,?,?,?,?,?)""",
                        (tid, plate_id, img_rel, "habitus",
                         f"图 {e['fig_no']}", 1 if is_new else 0),
                    )
                    record_image_source(conn, cur.lastrowid, book_id, pno)
                    stats["images"] += 1

            stats["pages"] += 1
            if not dry_run:
                conn.commit()

            if pno % 10 == 0:
                el = time.time() - t0
                print(f"  p{pno}/{total}  species={stats['species']}  "
                      f"plates={stats['plates']}  {el:.0f}s", flush=True)
        except Exception as e:
            print(f"  [warn] p{pno}: {e}", flush=True)

    if not dry_run:
        # ---------- 收尾：把图版上的照片挂到物种上 ----------
        #
        # 图版页与正文页常常**不在同一页**，所以正文条目拿不到
        # 图版切出的单物种图。此时靠**图号**把两者连起来：
        #   索引页/正文页 -> 图号 -> 物种
        #   图版页        -> 图注 -> 格子 -> 照片
        if index_registry or fig_index:
            n = link_plates_to_species(conn, book_id, plate_cells,
                                       plate_captions, index_registry,
                                       fig_index, slug)
            stats["linked"] = n

        # 以数据库实际计数为准，避免与 upsert 标志不同步
        stats["species"] = conn.execute(
            "SELECT COUNT(*) FROM taxa WHERE rank='species'").fetchone()[0]
        stats["genera"] = conn.execute(
            "SELECT COUNT(*) FROM taxa WHERE rank='genus'").fetchone()[0]
        stats["images"] = conn.execute(
            "SELECT COUNT(*) FROM images").fetchone()[0]
        conn.execute(
            """INSERT INTO import_log (book_id, pages_total, pages_done, species_found, status, notes)
               VALUES (?,?,?,?,?,?)""",
            (book_id, total, stats["pages"], stats["species"], "done", json.dumps(stats)),
        )
        conn.commit()

    print(f"\n完成: {stats}")
    conn.close()
    doc.close()
    return stats


def main(argv=None):
    ap = argparse.ArgumentParser(description="图鉴 PDF -> 博物学家数据库")
    ap.add_argument("--pdf", required=True)
    ap.add_argument("--book", required=True, help="图鉴书名")
    ap.add_argument("--authors")
    ap.add_argument("--year", type=int)
    ap.add_argument("--publisher")
    ap.add_argument("--pages", help="如 1-50")
    ap.add_argument("--dpi", type=int, default=200)
    ap.add_argument("--limit", type=int, help="限制物种数(调试用)")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    process_book(args.pdf, args.book, pages=args.pages, dry_run=args.dry_run,
                 dpi=args.dpi, authors=args.authors, year=args.year,
                 publisher=args.publisher, limit_species=args.limit)


if __name__ == "__main__":
    main()
