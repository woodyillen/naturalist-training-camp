"""
博物学家 · 数据库访问层
======================
对外暴露简洁的查询接口，供 API 与前端使用。
"""
import os
import re
import sqlite3
import json

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _db_path():
    """图鉴库数据库路径。延迟解析：启动器可能在导入后才设置环境变量。"""
    return os.path.join(
        os.environ.get("NATURALIST_LIBRARY")
        or os.environ.get("NATURALIST_DATA") or ROOT,
        "db", "naturalist.db")


def connect():
    if not os.path.exists(_db_path()):
        raise FileNotFoundError(f"数据库不存在: {_db_path()}")
    conn = sqlite3.connect(_db_path())
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def rows_to_dicts(rows):
    return [dict(r) for r in rows]


def get_stats(conn):
    """首页仪表盘统计"""
    q = lambda sql: conn.execute(sql).fetchone()[0]
    return {
        "species": q("SELECT COUNT(*) FROM taxa WHERE rank='species'"),
        "genera": q("SELECT COUNT(*) FROM taxa WHERE rank='genus'"),
        "families": q("SELECT COUNT(*) FROM taxa WHERE rank='family'"),
        "characters": q("SELECT COUNT(*) FROM characters"),
        "images": q("SELECT COUNT(*) FROM images"),
        "plates": q("SELECT COUNT(*) FROM plates"),
        "questions": q("SELECT COUNT(*) FROM questions"),
        "books": q("SELECT COUNT(*) FROM books"),
        "confusable": q("SELECT COUNT(*) FROM confusable_pairs"),
    }


def search_taxa(conn, keyword=None, rank=None, genus_id=None, family_id=None,
                limit=60, offset=0):
    """
    检索物种。

    注：FTS5 的 MATCH 不能与 JOIN 混用，而 SQLite 自带的 unicode61
    分词器对中文按字切分、效果有限。故中文检索统一走 LIKE，
    数据量在十万级以内时性能完全够用。
    """
    sql = ["SELECT DISTINCT t.* FROM taxa t"]
    args = []

    if genus_id:
        sql.append("LEFT JOIN genus_members gm ON gm.species_id = t.id")

    where = []
    if keyword:
        kw = f"%{keyword}%"
        where.append("(t.name_zh LIKE ? OR t.name_latin LIKE ? OR t.notes LIKE ?)")
        args += [kw, kw, kw]
    if rank:
        where.append("t.rank = ?")
        args.append(rank)
    if genus_id:
        where.append("gm.genus_id = ?")
        args.append(genus_id)
    if family_id:
        where.append("t.family_id = ?")
        args.append(family_id)

    if where:
        sql.append("WHERE " + " AND ".join(where))
    sql.append("ORDER BY t.name_zh")
    sql.append("LIMIT ? OFFSET ?")
    args += [limit, offset]

    items = rows_to_dicts(conn.execute(" ".join(sql), args))

    # 批量取主图（避免 N+1 查询）
    if items:
        ids = [i["id"] for i in items]
        marks = ",".join("?" * len(ids))
        imgs = conn.execute(
            f"""SELECT i.taxon_id, i.file_path, i.thumb_path, i.caption
                FROM images i
                WHERE i.taxon_id IN ({marks}) AND i.is_hero = 1
                  AND i.file_path LIKE 'assets/figures/%'""", ids
        ).fetchall()
        hero = {r["taxon_id"]: dict(r) for r in imgs}
        for it in items:
            h = hero.get(it["id"])
            it["image"] = h["file_path"] if h else None
            it["thumb"] = h["thumb_path"] if h else None
            it["image_caption"] = h["caption"] if h else None

    return items


def search_characters(conn, keyword, limit=40):
    """
    按识别特征文本检索物种。
    这是"反查式"训练的基础：给出特征文字，找出对应物种。
    """
    kw = f"%{keyword}%"
    return rows_to_dicts(conn.execute(
        """SELECT c.id AS char_id, c.char_text, c.body_part, c.weight,
                  t.id AS taxon_id, t.name_zh, t.name_latin
           FROM characters c JOIN taxa t ON t.id = c.taxon_id
           WHERE c.char_text LIKE ?
           ORDER BY c.weight DESC, t.name_zh
           LIMIT ?""",
        (kw, limit)))


def get_taxon(conn, taxon_id):
    row = conn.execute("SELECT * FROM taxa WHERE id=?", (taxon_id,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["images"] = rows_to_dicts(conn.execute(
        "SELECT * FROM images WHERE taxon_id=? AND file_path LIKE 'assets/figures/%'",
        (taxon_id,)))
    d["characters"] = rows_to_dicts(conn.execute(
        "SELECT * FROM characters WHERE taxon_id=? ORDER BY weight DESC, id", (taxon_id,)))
    d["synonyms"] = rows_to_dicts(conn.execute(
        "SELECT * FROM synonyms WHERE taxon_id=?", (taxon_id,)))
    return d


def get_siblings(conn, taxon_id, limit=12):
    """同属其他种 —— 干扰项与对比学习的主要来源

    以 taxa.genus_id（属名修复后的权威归属）为准，
    并用权威属名校验成员的学名，避免 OCR 连写造成的假同属。
    """
    row = conn.execute(
        "SELECT genus_id FROM taxa WHERE id=?", (taxon_id,)).fetchone()
    if not row or not row["genus_id"]:
        return []
    g = conn.execute("SELECT name_latin FROM taxa WHERE id=?",
                     (row["genus_id"],)).fetchone()
    gname = (g["name_latin"] or "") if g else ""
    rows = rows_to_dicts(conn.execute(
        """SELECT t.id, t.name_zh, t.name_latin, t.rank
           FROM taxa t JOIN genus_members gm ON gm.species_id = t.id
           WHERE gm.genus_id=? AND t.id != ? AND t.rank='species'
           LIMIT ?""",
        (row["genus_id"], taxon_id, limit)))
    if gname:
        # 属名与学名的比对要容忍中间的空格：
        #   "Meta phycussp"     的属是 Metaphycus
        #   "Acro nictaintermedia" 的属是 Acronicta
        # 所以把两边去空格后比。
        gn = re.sub(r"[^A-Za-z]", "", gname)
        rows = [r for r in rows
                if gn and gn in re.sub(r"[^A-Za-z]", "",
                                       r["name_latin"] or "")]
    return rows


def get_family_peers(conn, taxon_id, limit=12):
    """同科其他种 —— 中等难度干扰项来源

    依赖 taxa.family_id（由 link_taxonomy.py 依据 GBIF 权威名录补齐）。
    同科往往形态相近但生态位不同，是"进阶"档最合适的干扰项：
    比同属更宽一档，又比随机物种近得多。

    若该种没有 family_id（例如 GBIF 未覆盖），返回空列表。
    """
    row = conn.execute(
        "SELECT family_id FROM taxa WHERE id=?", (taxon_id,)).fetchone()
    if not row or not row["family_id"]:
        return []
    return rows_to_dicts(conn.execute(
        """SELECT t.id, t.name_zh, t.name_latin, t.rank
           FROM taxa t
           WHERE t.family_id=? AND t.id != ? AND t.rank='species'
             AND t.genus_id IS NOT (
               SELECT genus_id FROM taxa WHERE id=?)
           LIMIT ?""",
        (row["family_id"], taxon_id, taxon_id, limit)))


def get_order_peers(conn, taxon_id, limit=12):
    """同目其他种 —— 专家档干扰项来源

    同目物种共享更大的形态类群框架（翅脉、体型、触角类型），
    但足以排除掉明显荒谬的选项。
    """
    row = conn.execute(
        "SELECT order_id FROM taxa WHERE id=?", (taxon_id,)).fetchone()
    if not row or not row["order_id"]:
        return []
    return rows_to_dicts(conn.execute(
        """SELECT t.id, t.name_zh, t.name_latin, t.rank
           FROM taxa t
           WHERE t.order_id=? AND t.id != ? AND t.rank='species'
             AND t.genus_id IS NOT (
               SELECT genus_id FROM taxa WHERE id=?)
           LIMIT ?""",
        (row["order_id"], taxon_id, taxon_id, limit)))


def get_confusables(conn, taxon_id, limit=8):
    """易混种 —— 训练区分能力"""
    rows = conn.execute(
        """SELECT cp.id, cp.similarity, cp.diff_points, cp.note,
                  t.id AS taxon_id, t.name_zh, t.name_latin
           FROM confusable_pairs cp
           JOIN taxa t ON t.id = CASE WHEN cp.taxon_a=? THEN cp.taxon_b ELSE cp.taxon_a END
           WHERE cp.taxon_a=? OR cp.taxon_b=?
           LIMIT ?""",
        (taxon_id, taxon_id, taxon_id, limit))
    return rows_to_dicts(rows)


def get_progress(conn, user_id):
    rows = conn.execute(
        """SELECT up.status, COUNT(*) AS n FROM user_progress up
           WHERE up.user_id=? GROUP BY up.status""", (user_id,))
    return {r["status"]: r["n"] for r in rows}


if __name__ == "__main__":
    c = connect()
    print(json.dumps(get_stats(c), ensure_ascii=False, indent=2))
