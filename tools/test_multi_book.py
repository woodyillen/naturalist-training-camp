"""
博物学家 · 多图鉴累积测试
=========================
验证"喂新图鉴 -> 自动入库 -> 库被补充"这条主链路。

测试构造两本"图鉴"（用同一批物种但写法不同），
检查：
  1. 第二本导入时，同一个种被识别为同一条记录（而不是新建）
  2. 描述内容互补合并（不覆盖）
  3. 溯源记录正确（谁贡献了什么）
  4. 学名别名被记录

用法:
    python tools/test_multi_book.py
"""
import os
import sys
import json
import sqlite3
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "db"))

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(ROOT, "db", "naturalist.db")

PASS, FAIL = 0, 0


def check(label, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✓ {label}" + (f"  ({detail})" if detail else ""))
    else:
        FAIL += 1
        print(f"  ✗ {label}  {detail}")


def main():
    import name_match as NM

    # 用独立的临时库，不污染真实数据
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    conn = sqlite3.connect(tmp.name)
    conn.row_factory = sqlite3.Row
    conn.executescript(open(os.path.join(ROOT, "db", "schema.sql"),
                            encoding="utf-8").read())

    print("\n【1】第一本图鉴入库")
    # 模拟第一本书的三个种
    book1 = [
        {"zh": "淡胸藜龟甲", "latin": "Cassidapallidicollis",
         "authority": "Boheman, 1856", "fig_no": "183", "kind": "species",
         "desc": {"description": "体长雄6.5～7.5毫米；体背黄褐色，具黑色斑纹。",
                  "body_length": "6.5～7.5毫米", "body_length_male": "6.5～7.5毫米",
                  "body_length_female": "7.0～8.0毫米",
                  "distribution": "北京、河北、山西", "season": "",
                  "host_plants": "", "specimens": "",
                  "characters": [{"text": "体背黄褐色，具黑色斑纹", "body_part": "整体"}]}},
        {"zh": "薄荷龟甲", "latin": "Cassidamurraea",
         "authority": "Linnaeus, 1767", "fig_no": "183", "kind": "species",
         "desc": {"description": "体长8.0～9.0毫米；鞘翅绿色，具金属光泽。",
                  "body_length": "8.0～9.0毫米", "body_length_male": "8.0～9.0毫米",
                  "body_length_female": "", "distribution": "北京、辽宁",
                  "season": "", "host_plants": "", "specimens": "",
                  "characters": [{"text": "鞘翅绿色，具金属光泽", "body_part": "翅"}]}},
    ]

    import process_book as PB
    book1_id = 1
    conn.execute(
        "INSERT INTO books (title, slug, status) VALUES (?,?, 'active')",
        ("测试图鉴甲", "test_book_a"))
    conn.commit()

    matcher = NM.TaxonMatcher(conn)
    tids = {}
    for e in book1:
        tid, is_new, conf, how = PB.upsert_taxon(
            conn, e, book1_id, 10, known_genera={"Cassida"},
            matcher=matcher, prefix_index={})
        tids[e["zh"]] = tid
        PB.write_description(conn, tid, e["desc"], book1_id, 10)
    conn.commit()

    n_species = conn.execute(
        "SELECT COUNT(*) n FROM taxa WHERE rank='species'").fetchone()["n"]
    check("第一本建立 2 个种", n_species == 2, f"{n_species}")
    n_chars = conn.execute("SELECT COUNT(*) n FROM characters").fetchone()["n"]
    check("第一本写入 2 条特征", n_chars == 2, f"{n_chars}")

    print("\n【2】第二本图鉴：同样的种，写法不同")
    conn.execute(
        "INSERT INTO books (title, slug, status) VALUES (?,?, 'active')",
        ("测试图鉴乙", "test_book_b"))
    conn.commit()
    book2_id = 2

    # 关键：拉丁名 OCR 变体 + 同一物种
    book2 = [
        {"zh": "淡胸藜龟甲", "latin": "Cassida pallidicollis",
         "authority": "Boheman, 1856", "fig_no": "12", "kind": "species",
         # 描述互补：第二本补充了头部特征与分布
         "desc": {"description": "头部黑色，前胸背板红褐色；后翅透明。",
                  "body_length": "", "body_length_male": "",
                  "body_length_female": "", "distribution": "北京、江苏、浙江",
                  "season": "5～8月", "host_plants": "薄荷", "specimens": "",
                  "characters": [{"text": "头部黑色，前胸背板红褐色", "body_part": "胸部"},
                                 {"text": "后翅透明", "body_part": "翅"}]}},
        # 新种
        {"zh": "紫背叶甲", "latin": "Cryptocephalusjapanus",
         "authority": "Baly, 1887", "fig_no": "45", "kind": "species",
         "desc": {"description": "体长4.0～4.5毫米；鞘翅紫蓝色。",
                  "body_length": "4.0～4.5毫米", "body_length_male": "4.0～4.5毫米",
                  "body_length_female": "", "distribution": "北京",
                  "season": "", "host_plants": "", "specimens": "",
                  "characters": [{"text": "鞘翅紫蓝色", "body_part": "翅"}]}},
    ]

    matcher2 = NM.TaxonMatcher(conn)
    for e in book2:
        tid, is_new, conf, how = PB.upsert_taxon(
            conn, e, book2_id, 20, known_genera={"Cassida", "Cryptocephalus"},
            matcher=matcher2, prefix_index={})
        if e["zh"] == "淡胸藜龟甲":
            merged_tid, merged_new, mconf, mhow = tid, is_new, conf, how
        PB.write_description(conn, tid, e["desc"], book2_id, 20)
    conn.commit()

    print("\n【3】合并结果")
    n_species = conn.execute(
        "SELECT COUNT(*) n FROM taxa WHERE rank='species'").fetchone()["n"]
    check("种数只增加到 3（没重复建）", n_species == 3, f"{n_species}")
    check("淡胸藜龟甲被识别为已有记录",
          merged_tid == tids["淡胸藜龟甲"],
          f"id {merged_tid} vs {tids['淡胸藜龟甲']} (方式={mhow}, 置信={mconf:.2f})")
    check("合并方式不是新建", merged_new is False)

    print("\n【4】描述互补合并")
    row = conn.execute(
        "SELECT * FROM taxa WHERE name_zh='淡胸藜龟甲'").fetchone()
    check("保留了第一本的体长", row["body_length"] == "6.5～7.5毫米",
          row["body_length"])
    check("第一本的特征还在", conn.execute(
        "SELECT COUNT(*) n FROM characters WHERE taxon_id=?",
        (row["id"],)).fetchone()["n"] == 3, "3 条（2 本各贡献）")
    check("补充了第二本的分布",
          "江苏" in (row["distribution_cn"] or ""), row["distribution_cn"])
    check("补充了第二本的寄主", row["host_plants"] == "薄荷", row["host_plants"])
    check("补充了第二本的出现期", row["season"] == "5～8月", row["season"])

    print("\n【5】溯源")
    ts = conn.execute(
        "SELECT COUNT(*) n FROM taxon_sources WHERE taxon_id=?",
        (row["id"],)).fetchone()["n"]
    check("淡胸藜龟甲有 2 条溯源（两本书）", ts == 2, f"{ts}")
    per_book = conn.execute(
        """SELECT b.title, COUNT(*) n FROM taxon_sources ts
           JOIN books b ON b.id=ts.book_id WHERE ts.taxon_id=?
           GROUP BY b.title""", (row["id"],)).fetchall()
    check("两本书都有贡献",
          len(per_book) == 2, ", ".join(f"{r['title']}:{r['n']}" for r in per_book))
    cs = conn.execute(
        """SELECT COUNT(DISTINCT book_id) n FROM character_sources cs
           JOIN characters ch ON ch.id=cs.character_id
           WHERE ch.taxon_id=?""", (row["id"],)).fetchone()["n"]
    check("特征来源跨 2 本书", cs == 2, f"{cs}")

    print("\n【6】学名别名")
    al = conn.execute(
        "SELECT alias, source FROM latin_aliases WHERE taxon_id=?",
        (row["id"],)).fetchall()
    check("记录了学名别名", len(al) >= 1,
          ", ".join(r["alias"] for r in al))

    print("\n【7】第三本：完全不同的种，只增不改")
    conn.execute(
        "INSERT INTO books (title, slug, status) VALUES (?,?, 'active')",
        ("测试图鉴丙", "test_book_c"))
    conn.commit()
    book3 = [{"zh": "白条小萤", "latin": "Lacconectus spar",
               "authority": "", "fig_no": "7", "kind": "species",
               "desc": {"description": "体长6.0毫米；体背黑色，具白条。",
                        "body_length": "6.0毫米", "body_length_male": "6.0毫米",
                        "body_length_female": "", "distribution": "北京",
                        "season": "", "host_plants": "", "specimens": "",
                        "characters": [{"text": "体背黑色，具白条", "body_part": "整体"}]}}]
    matcher3 = NM.TaxonMatcher(conn)
    for e in book3:
        PB.upsert_taxon(conn, e, 3, 30, known_genera=set(),
                        matcher=matcher3, prefix_index={})
        PB.write_description(conn, conn.execute(
            "SELECT id FROM taxa WHERE name_zh='白条小萤'").fetchone()["id"],
            e["desc"], 3, 30)
    conn.commit()

    n_species = conn.execute(
        "SELECT COUNT(*) n FROM taxa WHERE rank='species'").fetchone()["n"]
    check("种数增加到 4", n_species == 4, f"{n_species}")
    n_chars = conn.execute("SELECT COUNT(*) n FROM characters").fetchone()["n"]
    # 2(第一本) + 2(第二本补的) + 1(第三本) + 1(第二本的薄荷龟甲) = 6
    check("特征数增加到 6", n_chars == 6, f"{n_chars}")
    n_books = conn.execute(
        "SELECT COUNT(*) n FROM books WHERE status='active'").fetchone()["n"]
    check("书目记录 3 本", n_books == 3, f"{n_books}")

    print("\n【8】重复导入同一本不应产生重复")
    before = conn.execute(
        "SELECT COUNT(*) n FROM taxa WHERE rank='species'").fetchone()["n"]
    matcher4 = NM.TaxonMatcher(conn)
    for e in book1:
        PB.upsert_taxon(conn, e, book1_id, 10, known_genera={"Cassida"},
                        matcher=matcher4, prefix_index={})
    conn.commit()
    after = conn.execute(
        "SELECT COUNT(*) n FROM taxa WHERE rank='species'").fetchone()["n"]
    check("重复导入不增加种数", before == after, f"{before} -> {after}")

    conn.close()
    os.unlink(tmp.name)

    print("\n" + "=" * 56)
    print(f"通过 {PASS} 项，失败 {FAIL} 项")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
