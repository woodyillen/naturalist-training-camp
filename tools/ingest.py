"""
博物学家 · 图鉴入库管理
========================
面向"不断喂进新图鉴"的命令行工具。

用法
----
    # 查看库状态
    python tools/ingest.py status

    # 导入一本新图鉴（自动识别书名与页数）
    python tools/ingest.py add "D:\\books\\某某昆虫图鉴.pdf"

    # 指定书名与元信息
    python tools/ingest.py add "D:\\books\\x.pdf" --title "某某昆虫图鉴" \\
        --authors "张三,李四" --year 2020

    # 只处理部分页（试跑）
    python tools/ingest.py add "D:\\books\\x.pdf" --pages 1-20 --dry-run

    # 列出所有已导入的图鉴
    python tools/ingest.py list

    # 查看某本图鉴的溯源
    python tools/ingest.py trace 2

    # 重新导入某本（覆盖式重建，不影响其他图鉴）
    python tools/ingest.py reimport 2
"""
import os
import re
import sys
import json
import sqlite3
import argparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "db"))

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(ROOT, "db", "naturalist.db")


def conn():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    return c


# ============================================================
# 书名推断
# ============================================================

def guess_title(pdf_path):
    """
    从 PDF 文件名猜书名（去掉版本号、编号等后缀）。
    """
    base = os.path.splitext(os.path.basename(pdf_path))[0]
    # 去掉常见的噪音后缀: _14104989、编号273178、v2、2020版
    base = re.sub(r"[_\-]?\d{6,}.*$", "", base)
    base = re.sub(r"[_\-]?编号\s*\d+.*$", "", base)
    base = re.sub(r"[_\-]?v\d+.*$", "", base)
    base = re.sub(r"[_\-]?\d{4}版.*$", "", base)
    base = re.sub(r"\s+", " ", base).strip(" _-")
    return base or os.path.splitext(os.path.basename(pdf_path))[0]


def guess_authors(pdf_path):
    """尝试从文件名里提取作者（形如 "书名_张三_李四.pdf"）"""
    base = os.path.splitext(os.path.basename(pdf_path))[0]
    parts = re.split(r"[_\-]", base)
    tail = [p for p in parts[-2:] if re.match(r"^[\u4e00-\u9fa5]{2,4}$", p)]
    if len(tail) == 2:
        return ",".join(tail)
    return None


# ============================================================
# 状态
# ============================================================

def cmd_status(args):
    c = conn()
    print("\n=== 博物学家 · 数据库状态 ===\n")
    row = c.execute("SELECT COUNT(*) n FROM taxa WHERE rank='species'").fetchone()
    print(f"物种总数   {row['n']}")
    row = c.execute("SELECT COUNT(*) n FROM taxa WHERE rank='genus'").fetchone()
    print(f"属总数     {row['n']}")
    row = c.execute("SELECT COUNT(*) n FROM characters").fetchone()
    print(f"识别特征   {row['n']}")
    row = c.execute("SELECT COUNT(*) n FROM images").fetchone()
    print(f"图片       {row['n']}")
    row = c.execute("SELECT COUNT(*) n FROM books WHERE status='active'").fetchone()
    print(f"已导入图鉴 {row['n']}\n")

    print("--- 各图鉴贡献 ---")
    rows = c.execute("""
        SELECT b.id, b.title, b.page_count,
               COUNT(DISTINCT ts.taxon_id) taxa,
               COUNT(DISTINCT ci.id)      chars,
               COUNT(DISTINCT im.id)      imgs
        FROM books b
        LEFT JOIN taxon_sources ts ON ts.book_id = b.id
        LEFT JOIN characters ci    ON ci.taxon_id = ts.taxon_id
        LEFT JOIN images im        ON im.taxon_id = ts.taxon_id
        WHERE b.status='active'
        GROUP BY b.id ORDER BY b.id""").fetchall()
    if not rows:
        print("  (还没有导入任何图鉴)")
    for r in rows:
        print(f"  [{r['id']}] {r['title']}")
        print(f"      {r['page_count'] or '?'} 页 -> "
              f"{r['taxa']} 种 / {r['chars']} 特征 / {r['imgs']} 图")

    # 交叉验证：被多本图鉴共同收录的种 = 图鉴间的互补
    row = c.execute("""
        SELECT COUNT(*) n FROM (
            SELECT taxon_id FROM taxon_sources
            GROUP BY taxon_id HAVING COUNT(DISTINCT book_id) > 1
        )""").fetchone()
    print(f"\n多图鉴共同收录的种: {row['n']}")

    row = c.execute("SELECT COUNT(*) n FROM latin_aliases").fetchone()
    print(f"学名别名（跨书写法差异）: {row['n']}")
    c.close()


def cmd_list(args):
    c = conn()
    rows = c.execute("SELECT * FROM books ORDER BY id").fetchall()
    print("\n=== 已导入图鉴 ===\n")
    for r in rows:
        print(f"[{r['id']}] {r['title']}")
        print(f"    作者: {r['authors'] or '-'}  出版: {r['publisher'] or '-'}  "
              f"年份: {r['year'] or '-'}  页数: {r['page_count'] or '-'}")
        print(f"    文件: {r['file_path']}")
        print(f"    状态: {r['status']}  标识: {r['slug']}")
        log = c.execute(
            "SELECT * FROM import_log WHERE book_id=? ORDER BY id DESC LIMIT 1",
            (r["id"],)).fetchone()
        if log:
            print(f"    最近导入: {log['run_at']}  处理 {log['pages_done']}/{log['pages_total']} 页"
                  f"  找到 {log['species_found']} 种  [{log['status']}]")
        print()
    c.close()


def cmd_add(args):
    pdf = args.pdf
    if not os.path.exists(pdf):
        print(f"找不到文件: {pdf}")
        return 1

    title = args.title or guess_title(pdf)
    authors = args.authors or guess_authors(pdf)
    print(f"\n导入: {os.path.basename(pdf)}")
    print(f"  书名: {title}")
    print(f"  作者: {authors or '-'}")

    import process_book as PB
    stats = PB.process_book(
        pdf, title, pages=args.pages, dry_run=args.dry_run,
        dpi=args.dpi, authors=authors, year=args.year,
        publisher=args.publisher)

    print(f"\n完成: {json.dumps(stats, ensure_ascii=False)}")
    return 0


def cmd_trace(args):
    c = conn()
    bid = args.book_id
    b = c.execute("SELECT * FROM books WHERE id=?", (bid,)).fetchone()
    if not b:
        print(f"没有 id={bid} 的图鉴")
        c.close()
        return 1
    print(f"\n=== {b['title']} (id={bid}) 的溯源 ===\n")

    rows = c.execute("""
        SELECT ts.page_no, ts.fig_no, t.name_zh, t.name_latin,
               (SELECT COUNT(*) FROM characters ch WHERE ch.taxon_id=t.id) nch,
               (SELECT COUNT(*) FROM images im WHERE im.taxon_id=t.id) nim
        FROM taxon_sources ts
        JOIN taxa t ON t.id = ts.taxon_id
        WHERE ts.book_id = ?
        ORDER BY ts.page_no, t.name_zh""", (bid,)).fetchall()
    print(f"共 {len(rows)} 条溯源记录\n")
    for r in rows[:args.limit]:
        print(f"  p{r['page_no']:<4} {r['name_zh'][:14]:16} "
              f"{(r['name_latin'] or '-')[:28]:30} "
              f"特征{r['nch']} 图{r['nim']}")
    if len(rows) > args.limit:
        print(f"  … 其余 {len(rows) - args.limit} 条")
    c.close()
    return 0


def cmd_reimport(args):
    """重新导入某本图鉴：先清掉它自己的溯源与图片，再重建"""
    c = conn()
    b = c.execute("SELECT * FROM books WHERE id=?", (args.book_id,)).fetchone()
    if not b:
        print(f"没有 id={args.book_id} 的图鉴")
        c.close()
        return 1
    if not b["file_path"] or not os.path.exists(b["file_path"]):
        print(f"原文件不存在: {b['file_path']}")
        c.close()
        return 1

    print(f"重新导入 [{b['id']}] {b['title']}")
    print("  将删除该书贡献的溯源记录与图片（物种与特征本身保留）")
    if not args.yes:
        print("  （加 --yes 确认执行）")
        c.close()
        return 0

    bid = b["id"]
    img_ids = [r[0] for r in c.execute(
        "SELECT image_id FROM image_sources WHERE book_id=?", (bid,))]
    c.execute("DELETE FROM image_sources WHERE book_id=?", (bid,))
    c.execute("DELETE FROM character_sources WHERE book_id=?", (bid,))
    c.execute("DELETE FROM taxon_sources WHERE book_id=?", (bid,))
    c.execute("DELETE FROM images WHERE id IN (%s)" %
              ",".join("?" * len(img_ids)) if img_ids else "SELECT 0", img_ids)
    c.execute("DELETE FROM plates WHERE source_id=?", (bid,))
    c.commit()
    c.close()

    import process_book as PB
    stats = PB.process_book(
        b["file_path"], b["title"], pages=args.pages,
        authors=b["authors"], year=b["year"], publisher=b["publisher"])
    print(f"\n完成: {json.dumps(stats, ensure_ascii=False)}")
    return 0


def main():
    ap = argparse.ArgumentParser(
        description="博物学家 · 图鉴入库管理",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("status", help="查看数据库状态")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("list", help="列出已导入的图鉴")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("add", help="导入一本新图鉴")
    p.add_argument("pdf")
    p.add_argument("--title")
    p.add_argument("--authors")
    p.add_argument("--publisher")
    p.add_argument("--year", type=int)
    p.add_argument("--pages", help="页范围，如 1-50")
    p.add_argument("--dpi", type=int, default=200)
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("trace", help="查看某本图鉴的溯源明细")
    p.add_argument("book_id", type=int)
    p.add_argument("--limit", type=int, default=40)
    p.set_defaults(func=cmd_trace)

    p = sub.add_parser("reimport", help="重新导入某本图鉴")
    p.add_argument("book_id", type=int)
    p.add_argument("--pages")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(func=cmd_reimport)

    args = ap.parse_args()
    return args.func(args) or 0


if __name__ == "__main__":
    sys.exit(main())
