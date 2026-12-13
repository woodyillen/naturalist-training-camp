"""
博物学家 · 增量摄取专项测试
==========================
验证"喂新图鉴 -> 自动拆图 -> 抽描述 -> 合并入现有库"这条主链路。

覆盖
----
1. 归一化：拉丁名/中文名归一化与物种身份键
2. 跨书去重：同一本书重跑 -> 合并而非新建
3. 增量合并：新条目并入已有物种，不产生重复
4. 版式探测：不同版式的参数能被探测出来
5. 形态特征增强：部位/极性/量度/权重
6. 数据库约束：唯一键、外键、去重表
7. HTTP API：增量库总览、任务、问题

用法:
    python tools/test_ingest_engine.py          # 不需要服务器
    python tools/test_ingest_engine.py --http   # 附带 HTTP 检查
"""
import os
import re
import sys
import json
import sqlite3
import tempfile
import shutil
import urllib.request
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8")

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(BASE, "db", "naturalist.db")
HTTP = "http://127.0.0.1:8848"

PASS = FAIL = 0


def check(label, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ✓ %s%s" % (label, ("  (%s)" % detail) if detail else ""))
    else:
        FAIL += 1
        print("  ✗ %s  %s" % (label, detail))


def section(name):
    print("\n=== %s ===" % name)


# ============================================================
def test_normalize():
    section("1. 归一化与物种身份键")
    import ingest_engine as E

    check("拉丁名去空格",
          E.normalize_latin("Anax parthenope  julis") == "anaxparthenopejulis",
          E.normalize_latin("Anax parthenope  julis"))
    check("连写拉丁名归一",
          E.normalize_latin("Anaxparthenopejulis") == "anaxparthenopejulis")
    check("连字符忽略",
          E.normalize_latin("Coccinella-7-punctata") == "coccinella7punctata")
    check("大小写归一",
          E.normalize_latin("ANAX Parthenope") == "anaxparthenope")

    check("中文名去标点",
          E.normalize_zh("碧伟蜓。") == "碧伟蜓",
          E.normalize_zh("碧伟蜓。"))
    check("中文名去空格",
          E.normalize_zh("碧 伟蜓") == "碧伟蜓")

    k1 = E.species_key("Anax parthenope julis", "碧伟蜓")
    k2 = E.species_key("Anaxparthenopejulis", "碧伟蜓")
    check("同一物种不同写法 -> 同一 key", k1 == k2, "%s / %s" % (k1, k2))
    k3 = E.species_key("", "碧伟蜓")
    check("无拉丁名时退化到中文名", k3.startswith("Z:"), k3)

    g, e = E.split_latin_key("Anax parthenope julis")
    check("学名拆分", g == "Anax" and e == "parthenope julis", "%s|%s" % (g, e))


def test_layout():
    section("2. 版式自适应探测")
    import ingest_engine as E
    from PIL import Image

    # 构造一页：左栏文字密集，右栏文字密集 -> 应判为双栏
    img = Image.new("RGB", (1000, 1400), "white")
    items = []
    for i in range(8):
        cy = 60 + i * 40
        items.append({"box": [[100, cy], [400, cy], [400, cy + 20], [100, cy + 20]],
                      "cy": cy + 10, "text": "x", "conf": 0.9})
        items.append({"box": [[620, cy], [920, cy], [920, cy + 20], [620, cy + 20]],
                      "cy": cy + 10, "text": "y", "conf": 0.9})
    prof = E.detect_layout_profile([img], [items])
    check("探测到双栏正文", prof.text_cols == 2, "text_cols=%d" % prof.text_cols)
    check("探测到行距", prof.line_gap and prof.line_gap > 0,
          "line_gap=%s" % prof.line_gap)
    check("版式画像可序列化", isinstance(prof.to_dict(), dict))

    p2 = E.LayoutProfile.from_dict(prof.to_dict())
    check("版式画像可往返", p2.plate_cols == prof.plate_cols
          and p2.text_cols == prof.text_cols)


def test_merge():
    section("3. 跨书去重与增量合并")
    tmpdir = tempfile.mkdtemp(prefix="natest_")
    dbpath = os.path.join(tmpdir, "t.db")
    try:
        # 建一个空库
        conn = sqlite3.connect(dbpath)
        conn.executescript(open(os.path.join(BASE, "db", "schema.sql"),
                                   encoding="utf-8").read())
        conn.commit()
        conn.close()

        import ingest_engine as E
        eng = E.IngestEngine(db_path=dbpath, root=BASE)
        c = eng.conn()

        # 模拟"第一本书"建了一个种
        cur = c.execute(
            """INSERT INTO taxa (rank, name_zh, name_latin, rank_level)
               VALUES ('species','碧伟蜓','Anax parthenope julis',5)""")
        tid = cur.lastrowid
        c.commit()

        # 第二本书用不同写法（OCR 连写）来，应该合并
        r = eng.resolve_taxon(c, "Anaxparthenopejulis", "碧伟蜓", "species")
        check("连写学名命中已有种", r[0] == tid and r[1] == "merged",
              "action=%s type=%s score=%.2f" % (r[1], r[2], r[3]))

        # 中文名完全相同但学名不同 -> 也应合并
        cur2 = c.execute(
            """INSERT INTO taxa (rank, name_zh, name_latin, rank_level)
               VALUES ('species','桃蚜','Myzus persicae',5)""")
        tid2 = cur2.lastrowid
        c.commit()
        r2 = eng.resolve_taxon(c, "Myzuspersicae", "桃蚜", "species")
        check("中文名命中已有种", r2[0] == tid2 and r2[1] == "merged",
              "action=%s type=%s" % (r2[1], r2[2]))

        # 完全不同的种 -> 应新建
        r3 = eng.resolve_taxon(c, "Coccinella septempunctata", "七星瓢虫", "species")
        check("新种不被误并", r3[0] is None and r3[1] == "created",
              "action=%s" % r3[1])

        # species_keys 已注册
        n_keys = c.execute("SELECT COUNT(*) FROM species_keys").fetchone()[0]
        check("物种身份键已登记", n_keys >= 2, "keys=%d" % n_keys)

        # 合并留痕
        eng.log_merge(c, None, tid, "碧伟蜓 Anaxparthenopejulis",
                       "L:anaxparthenopejulis", "latin_exact", 0.95, "merged")
        c.commit()
        n_log = c.execute("SELECT COUNT(*) FROM merge_log").fetchone()[0]
        check("合并决策已留痕", n_log >= 1, "merge_log=%d" % n_log)

        # 学名别名登记
        cur_b = c.execute(
            """INSERT INTO books (title, slug, page_count, status)
               VALUES ('测试图鉴','test_book',100,'active')""")
        book_id = cur_b.lastrowid
        c.commit()
        eng._merge_into_taxon(c, tid, {"zh": "碧伟蜓",
                                       "latin": "Anaxparthenopejulis",
                                       "authority": "Brauer, 1865"},
                              book_id, 30)
        c.commit()
        n_alias = c.execute(
            "SELECT COUNT(*) FROM latin_aliases WHERE taxon_id=?", (tid,)
        ).fetchone()[0]
        check("学名别名已登记", n_alias >= 1, "aliases=%d" % n_alias)

        # 溯源已记录
        n_src = c.execute(
            "SELECT COUNT(*) FROM taxon_sources WHERE taxon_id=?", (tid,)
        ).fetchone()[0]
        check("条目级溯源已记录", n_src >= 1, "sources=%d" % n_src)

        # 合并只补空字段，不覆盖已有内容
        c.execute("UPDATE taxa SET name_zh='原名' WHERE id=?", (tid,))
        c.commit()
        eng._merge_into_taxon(c, tid, {"zh": "新名", "latin": "Anax parthenope julis"},
                              book_id, 30)
        c.commit()
        nm = c.execute("SELECT name_zh FROM taxa WHERE id=?", (tid,)).fetchone()[0]
        check("合并不覆盖已有中文名", nm == "原名", nm)

        c.close()
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_char_enhance():
    section("4. 形态特征增强抽取")
    import char_extract as CE

    feats = CE.extract_from_description(
        "触角11节，呈棒状；复眼肾形，具细毛；上颚内缘具齿突2枚；"
        "前胸背板近方形，侧缘具角突1对；鞘翅光亮，各鞘翅具纵刻点5行")
    check("切出多条特征", len(feats) >= 4, "%d 条" % len(feats))

    by_text = {f["text"]: f for f in feats}
    t1 = by_text.get("触角11节，呈棒状")
    check("触角部位正确", t1 and t1["body_part"] == "触角",
          t1["body_part"] if t1 else "-")
    check("节数可量化", t1 and t1["measurable"] == 1 and "11" in (t1["measurement"] or ""),
          t1["measurement"] if t1 else "-")

    t2 = by_text.get("上颚内缘具齿突2枚")
    check("上颚归头部", t2 and t2["body_part"] == "头部",
          t2["body_part"] if t2 else "-")
    check("枚数可量化", t2 and t2["measurable"] == 1 and "2" in (t2["measurement"] or ""),
          t2["measurement"] if t2 else "-")

    t3 = by_text.get("前胸背板近方形，侧缘具角突1对")
    check("角突归前胸背板", t3 and t3["body_part"] == "前胸背板",
          t3["body_part"] if t3 else "-")

    # 阴性极性
    neg = CE.detect_polarity("鞘翅无纵脊，翅缘不具齿")
    check("阴性特征识别", neg == "negative", neg)
    pos = CE.detect_polarity("鞘翅具纵脊")
    check("阳性特征识别", pos == "positive", pos)

    # 权重
    w_strong = CE.score_weight("前胸背板侧缘具尖锐角突1对", "positive", True)
    w_weak = CE.score_weight("体色褐色", "neutral", False)
    check("关键特征权重更高", w_strong > w_weak, "%d vs %d" % (w_strong, w_weak))

    # 清洗：目录行必须被剔除
    check("目录行被剔除",
          CE.clean_description("12.双翅目Diptera") == "",
          CE.clean_description("12.双翅目Diptera"))
    check("图注行被剔除",
          CE.clean_description("连斑纹蜂Bombyliussp.. 212") == "")
    kept = CE.clean_description("体褐色，前胸背板具纵刻点5行")
    check("形态描述被保留", "纵刻点" in kept, kept)

    # 分布/采集信息不作为特征
    no_feats = CE.extract_from_description("分布：北京、陕西、甘肃；成虫（2014.IX.10）")
    check("分布采集信息不出特征", len(no_feats) == 0, "%d 条" % len(no_feats))


def test_db_constraints():
    section("5. 数据库约束与幂等")
    if not os.path.exists(DB):
        check("数据库存在", False, DB)
        return
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row

    for t in ("ingest_jobs", "species_keys", "merge_log", "page_cache",
              "layout_profiles", "merge_candidates", "plate_regions",
              "ingest_issues"):
        try:
            c.execute("SELECT COUNT(*) FROM %s" % t).fetchone()
            check("表 %s 存在" % t, True)
        except sqlite3.Error as e:
            check("表 %s 存在" % t, False, str(e))

    # species_keys.key 唯一
    try:
        rows = c.execute(
            "SELECT key FROM species_keys GROUP BY key HAVING COUNT(*)>1"
        ).fetchall()
        check("species_keys.key 无重复", len(rows) == 0, "%d 组重复" % len(rows))
    except sqlite3.Error as e:
        check("species_keys.key 无重复", False, str(e))

    # ingest_jobs.slug 唯一
    try:
        rows = c.execute(
            "SELECT slug FROM ingest_jobs GROUP BY slug HAVING COUNT(*)>1"
        ).fetchall()
        check("ingest_jobs.slug 无重复", len(rows) == 0, "%d 组重复" % len(rows))
    except sqlite3.Error as e:
        check("ingest_jobs.slug 无重复", False, str(e))

    # 同一物种不应在 taxa 里有两条相同的记录。
    # 注意必须带上 rank —— 属级条目只存属名（"Acronicta"），
    # 种级条目存双名法（"Acronicta hercules"），两者本来就会撞名。
    try:
        rows = c.execute("""SELECT rank, name_latin, COUNT(*) n FROM taxa
                     WHERE name_latin IS NOT NULL AND name_latin <> ''
                     GROUP BY rank, name_latin HAVING COUNT(*)>1""").fetchall()
        check("库内无重复条目（同层级同学名）", len(rows) == 0,
              "%d 个重复：%s" % (len(rows), [(r[0], r[1]) for r in rows[:3]]))
    except sqlite3.Error as e:
        check("库内无重复条目（同层级同学名）", False, str(e))

    # 属级条目不得占用双名法（否则会被误判为种）
    try:
        rows = c.execute("""SELECT COUNT(*) FROM taxa
                     WHERE rank='genus' AND name_latin LIKE '% %'""").fetchone()[0]
        check("属级条目不含双名法", rows == 0, "%d 条" % rows)
    except sqlite3.Error as e:
        check("属级条目不含双名法", False, str(e))

    # 种级条目必须有双名法
    try:
        rows = c.execute("""SELECT COUNT(*) FROM taxa
                     WHERE rank='species' AND (name_latin IS NULL
                       OR name_latin NOT LIKE '% %')""").fetchone()[0]
        check("种级条目均为双名法", rows == 0, "%d 条缺双名法" % rows)
    except sqlite3.Error as e:
        check("种级条目均为双名法", False, str(e))

    # 外键完整性
    try:
        rows = c.execute("PRAGMA foreign_key_check").fetchall()
        check("外键完整", len(rows) == 0, "%d 处违规" % len(rows))
    except sqlite3.Error as e:
        check("外键完整", False, str(e))

    c.close()


def test_http():
    section("6. HTTP API")
    try:
        def get(path):
            r = urllib.request.urlopen(HTTP + path, timeout=20)
            return json.loads(r.read().decode("utf-8")), r.status

        d, st = get("/api/ingest/library")
        check("/api/ingest/library 可用", st == 200 and "totals" in d,
              "books=%d" % len(d.get("books", [])))
        check("总览含物种计数", "species" in d.get("totals", {}),
              str(d.get("totals", {}).get("species")))

        d2, st2 = get("/api/ingest/jobs")
        check("/api/ingest/jobs 可用", st2 == 200 and "jobs" in d2)

        d3, st3 = get("/api/ingest/issues")
        check("/api/ingest/issues 可用", st3 == 200 and "issues" in d3)

        d4, st4 = get("/api/ingest/books")
        check("/api/ingest/books 可用", st4 == 200 and "books" in d4)

        # 原有接口不受影响
        d5, st5 = get("/api/stats")
        check("/api/stats 未受影响",
              st5 == 200 and ("species" in d5 or "taxa" in d5),
              str(list(d5)[:4]))
    except Exception as e:
        check("HTTP 服务可用", False, repr(e))


def main():
    http_mode = "--http" in sys.argv
    print("博物学家 · 增量摄取专项测试")
    print("=" * 46)

    test_normalize()
    test_layout()
    test_merge()
    test_char_enhance()
    test_db_constraints()
    if http_mode:
        test_http()

    print("\n" + "=" * 46)
    print("通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
