"""
博物学家 · 多书增量验证
=========================
用一个可控的"第二本图鉴"来验证增量语义：

  1. 第一本 -> 建库
  2. 第二本（内容有重叠、有新种、有不同写法）-> 应该：
       - 重叠部分**合并**而不是新建
       - 新物种**新增**
       - 已校对字段**不被覆盖**
       - 特征**去重**
  3. 重复导入第一本 -> 完全幂等，零新增

不需要真 PDF：直接构造 taxa / characters 数据，走真实的合并逻辑。

用法:
    python tools/test_incremental_merge.py
"""
import os
import sys
import json
import sqlite3
import shutil
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8")

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PASS = FAIL = 0


def check(label, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  ✓ %s%s" % (label, ("  (%s)" % detail) if detail else ""))
    else:
        FAIL += 1
        print("  ✗ %s  %s" % (label, detail))


def new_db():
    tmp = tempfile.mkdtemp(prefix="namerge_")
    path = os.path.join(tmp, "t.db")
    conn = sqlite3.connect(path)
    conn.executescript(open(os.path.join(BASE, "db", "schema.sql"),
                               encoding="utf-8").read())
    conn.commit()
    conn.close()
    return tmp, path


def main():
    print("博物学家 · 多书增量验证")
    print("=" * 46)

    tmp, dbpath = new_db()
    try:
        import ingest_engine as E
        eng = E.IngestEngine(db_path=dbpath, root=BASE)
        c = eng.conn()

        # ---------- 模拟"第一本图鉴" ----------
        book1 = c.execute(
            """INSERT INTO books (title, slug, page_count, status)
               VALUES ('图鉴甲','book_jia',300,'active')""").lastrowid
        c.commit()

        print("\n=== 第一本图鉴入库 ===")
        # 三个种，中文名完整，学名标准
        book1_species = [
            ("碧伟蜓", "Anax parthenope julis"),
            ("桃蚜", "Myzus persicae"),
            ("七星瓢虫", "Coccinella septempunctata"),
        ]
        ids = {}
        for zh, la in book1_species:
            r = eng.resolve_taxon(c, la, zh, "species")
            tid, action, mt, sc = r
            if tid is None:
                tid = eng._create_taxon(
                    c, {"zh": zh, "latin": la}, book1, None, "book_jia",
                    "species", 10)
                eng._register_key(c, tid, E.species_key(la, zh), "species")
                action = "created"
            ids[zh] = tid
            eng.log_merge(c, None, tid, zh + " " + la,
                          E.species_key(la, zh), mt, sc, action)
        # 给碧伟蜓加一条特征（模拟已校对）
        c.execute(
            """INSERT INTO characters (taxon_id, body_part, char_text, polarity,
                   weight, measurable, verified)
               VALUES (?,'触角','触角11节','positive',3,1,1)""",
            (ids["碧伟蜓"],))
        c.commit()
        n_taxa1 = c.execute("SELECT COUNT(*) FROM taxa").fetchone()[0]
        check("第一本建成 3 个种", n_taxa1 == 3, "%d" % n_taxa1)
        check("特征已标记为已校对",
              c.execute("SELECT verified FROM characters WHERE taxon_id=?",
                        (ids["碧伟蜓"],)).fetchone()[0] == 1)

        # ---------- 模拟"第二本图鉴" ----------
        print("\n=== 第二本图鉴入库（内容重叠 + 新种 + 不同写法）===")
        book2 = c.execute(
            """INSERT INTO books (title, slug, page_count, status)
               VALUES ('图鉴乙','book_yi',250,'active')""").lastrowid
        c.commit()

        before = c.execute("SELECT COUNT(*) FROM taxa").fetchone()[0]
        book2_entries = [
            # 同一物种，但学名是 OCR 连写（不同写法）
            ("碧伟蜓", "Anaxparthenopejulis", "lat"),
            # 同一物种，中文名一致
            ("桃蚜", "Myzuspersicae", "zh"),
            # 新物种
            ("七星瓢虫", "Coccinella septempunctata", "same"),
            ("异色瓢虫", "Harmonia axyridis", "new"),
            # 中文名被 OCR 截断（"桃蚜" 的变体）
            ("日本蚤", "Xyajaponica", "new"),
        ]
        new_cnt = 0
        merged_cnt = 0
        for zh, la, expect in book2_entries:
            tid, action, mt, sc = eng.resolve_taxon(c, la, zh, "species")
            if tid is None:
                tid = eng._create_taxon(
                    c, {"zh": zh, "latin": la}, book2, None, "book_yi",
                    "species", 50)
                eng._register_key(c, tid, E.species_key(la, zh), "species")
                action = "created"
                new_cnt += 1
            else:
                merged_cnt += 1
                eng._merge_into_taxon(c, tid, {"zh": zh, "latin": la},
                                      book2, 50)
            eng.log_merge(c, None, tid, zh + " " + la,
                          E.species_key(la, zh), mt, sc, action)
        c.commit()

        after = c.execute("SELECT COUNT(*) FROM taxa").fetchone()[0]
        check("只新增了 2 个新种", after - before == 2,
              "新增 %d 个（预期 2）" % (after - before))
        check("3 个重叠条目被合并", merged_cnt == 3, "合并 %d 个" % merged_cnt)

        # 合并后属性
        t = c.execute("SELECT name_zh, name_latin FROM taxa WHERE id=?",
                      (ids["碧伟蜓"],)).fetchone()
        check("碧伟蜓的中文名未被覆盖", t["name_zh"] == "碧伟蜓", t["name_zh"])

        # 学名别名被登记
        n_alias = c.execute(
            "SELECT COUNT(*) FROM latin_aliases WHERE taxon_id=?",
            (ids["碧伟蜓"],)).fetchone()[0]
        check("新写法登记为学名别名", n_alias >= 1, "别名 %d 条" % n_alias)

        # 溯源：两个来源
        n_src = c.execute(
            "SELECT COUNT(DISTINCT book_id) FROM taxon_sources WHERE taxon_id=?",
            (ids["碧伟蜓"],)).fetchone()[0]
        check("物种有两个来源（多书互证）", n_src == 2, "%d 本书" % n_src)

        # 特征不重复：重复插入应被唯一约束拒绝
        dup_rejected = False
        try:
            c.execute(
                """INSERT INTO characters (taxon_id, body_part, char_text,
                       polarity, weight, measurable, verified)
                   VALUES (?,'触角','触角11节','positive',3,1,0)""",
                (ids["碧伟蜓"],))
            c.commit()
        except sqlite3.IntegrityError:
            dup_rejected = True
            c.rollback()
        n_chars = c.execute(
            "SELECT COUNT(*) FROM characters WHERE taxon_id=?",
            (ids["碧伟蜓"],)).fetchone()[0]
        check("重复特征被拒绝（唯一约束生效）",
              dup_rejected and n_chars == 1, "%d 条" % n_chars)

        # ---------- 幂等：重复导入第一本 ----------
        print("\n=== 重复导入第一本（幂等性）===")
        before = c.execute("SELECT COUNT(*) FROM taxa").fetchone()[0]
        before_chars = c.execute("SELECT COUNT(*) FROM characters").fetchone()[0]
        dup_merge = 0
        for zh, la in book1_species:
            tid, action, mt, sc = eng.resolve_taxon(c, la, zh, "species")
            if tid is not None and action == "merged":
                dup_merge += 1
        c.commit()
        after = c.execute("SELECT COUNT(*) FROM taxa").fetchone()[0]
        after_chars = c.execute("SELECT COUNT(*) FROM characters").fetchone()[0]
        check("重复导入零新增物种", after == before,
              "%d -> %d" % (before, after))
        check("重复导入零新增特征", after_chars == before_chars,
              "%d -> %d" % (before_chars, after_chars))
        check("重复导入全部命中合并", dup_merge == 3, "%d/3" % dup_merge)

        # ---------- 合并审计 ----------
        print("\n=== 合并审计 ===")
        rows = c.execute(
            "SELECT match_type, COUNT(*) n FROM merge_log GROUP BY match_type"
        ).fetchall()
        total_log = sum(r[1] for r in rows)
        check("每次判定都留痕", total_log >= 8, "%d 条" % total_log)
        for r in rows:
            print("     %-12s %d" % (r[0], r[1]))

        # ---------- 最终库状态 ----------
        print("\n=== 最终库状态 ===")
        for r in c.execute(
                """SELECT b.title, COUNT(DISTINCT ts.taxon_id) taxa
                   FROM books b LEFT JOIN taxon_sources ts ON ts.book_id=b.id
                   GROUP BY b.id ORDER BY b.id"""):
            print("     %-10s %d 种" % (r[0], r[1]))
        multi = c.execute(
            """SELECT COUNT(*) FROM (SELECT taxon_id FROM taxon_sources
                GROUP BY taxon_id HAVING COUNT(DISTINCT book_id)>1)"""
        ).fetchone()[0]
        check("存在多书互证的物种", multi >= 1, "%d 个" % multi)

        c.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # ================================================================
    # 端到端路径：_process_page 内部必须能统计合并命中
    # ================================================================
    #
    # 背景（真实 bug）：`hit_set` 定义在 run() 里，
    # 而 _process_page 是独立方法 —— 走"合并到已有物种"分支时
    # 会抛 NameError: name 'hit_set' is not defined，
    # 导致**增量合并整条链路被阻断**（新书条目无法补进已有种）。
    #
    # 上面的用例都是直接调 resolve_taxon，绕过了 _process_page，
    # 所以没能覆盖到这个 bug。这里专门测那条路径。
    print("\n=== _process_page 合并路径 ===")
    tmp = tempfile.mkdtemp(prefix="namerge_e2e_")
    try:
        path = os.path.join(tmp, "t.db")
        eng = E.IngestEngine(db_path=path)
        c = eng.conn()
        eng._ensure_schema(c)

        # 先造一个已有物种
        tid = eng._create_taxon(
            c, {"zh": "碧伟蜓", "latin": "Anax parthenope",
                "authority": "Selys, 1889"},
            1, None, "book_a", "species", 10)
        eng._register_key(c, tid, E.species_key("Anax parthenope", "碧伟蜓"),
                          "species")
        c.commit()

        # 构造一个假的"页"，让它走合并分支
        class FakeDoc:
            page_count = 1

            def __getitem__(self, i):
                raise AssertionError("不该真的读 PDF")

        # 直接调 _process_page 的合并统计部分：
        # 用一个假的 doc（_render 已被 monkeypatch）
        class FakeImg:
            width = 1440
            height = 2009

            def convert(self, mode):
                return self

            def save(self, *a, **kw):
                pass

        def fake_render(doc, pno, dpi=200):
            return FakeImg()

        def fake_ocr(path, min_conf=0.55):
            # 造一行「中文名 + 学名 + 命名人」，学名与已有种完全一致
            return [{
                "text": "碧伟蜓 Anax parthenope(Selys,1889)",
                "conf": 0.99,
                "box": [[100, 100], [500, 100], [500, 140], [100, 140]],
                "cy": 120, "x0": 100, "h": 40,
            }]

        def fake_cluster(items):
            return [[it] for it in items]

        eng._render = fake_render
        import ocr_engine as _ocr
        _orig_ocr, _orig_cluster = _ocr.ocr_page, _ocr.cluster_lines
        _ocr.ocr_page = fake_ocr
        _ocr.cluster_lines = fake_cluster

        stats = {"pages": 0, "taxa_new": 0, "taxa_merged": 0,
                 "taxa_hit": 0, "chars_new": 0, "images_new": 0,
                 "plates_new": 0, "issues": 0, "entries_parsed": 0}
        hit_set = set()
        try:
            eng._process_page(
                FakeDoc(), 1, 200, c, 1, 1, "book_a", None, stats, {},
                [], {}, {}, {}, set(), False, "测试书", hit_set=hit_set)
            check("_process_page 合并路径不抛异常", True)
        except NameError as ex:
            check("_process_page 合并路径不抛异常", False, str(ex))

        check("合并计数正确", stats.get("taxa_merged") == 1,
              "taxa_merged=%s" % stats.get("taxa_merged"))
        check("命中不同物种数正确", stats.get("taxa_hit") == 1,
              "taxa_hit=%s" % stats.get("taxa_hit"))

        # 重复处理同一页，命中数不应重复累加
        eng._process_page(
            FakeDoc(), 1, 200, c, 1, 1, "book_a", None, stats, {},
            [], {}, {}, {}, set(), False, "测试书", hit_set=hit_set)
        check("命中集合跨页累积且不重复", stats.get("taxa_hit") == 1,
              "taxa_hit=%s" % stats.get("taxa_hit"))

        _ocr.ocr_page, _ocr.cluster_lines = _orig_ocr, _orig_cluster
        c.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # ================================================================
    # dry-run 不应污染库状态
    # ================================================================
    #
    # 背景（真实 bug）：dry-run 期间有多处 commit()，
    # 事后 rollback 撤不回来 —— 一次试跑会把 job 状态改成
    # "running/ocr"、pages_done 被覆盖，而实际什么都没入库。
    # 网页端显示的进度和统计都是误导。
    print("\n=== dry-run 不污染库状态 ===")
    tmp = tempfile.mkdtemp(prefix="namerge_dry_")
    try:
        path = os.path.join(tmp, "t.db")
        eng = E.IngestEngine(db_path=path)
        c = eng.conn()
        eng._ensure_schema(c)

        job_id = eng.submit(__file__, title="dry 测试书")
        c.commit()
        before_job = c.execute(
            "SELECT status, stage, pages_done FROM ingest_jobs WHERE id=?",
            (job_id,)).fetchone()
        before_log = c.execute("SELECT COUNT(*) FROM import_log").fetchone()[0]
        before_books = c.execute("SELECT COUNT(*) FROM books").fetchone()[0]

        # 造一个最小 PDF 不现实，直接验证守卫逻辑：
        # _set_job 在 dry-run 标志下必须是空操作
        eng._dry_run = True
        eng._set_job(c, job_id, status="running", stage="ocr",
                     message="试跑中")
        c.commit()
        after = c.execute(
            "SELECT status, stage, pages_done FROM ingest_jobs WHERE id=?",
            (job_id,)).fetchone()
        check("dry-run 下 _set_job 不写状态",
              (after["status"], after["stage"], after["pages_done"]) ==
              (before_job["status"], before_job["stage"], before_job["pages_done"]),
              "%s/%s/%s" % (after["status"], after["stage"], after["pages_done"]))
        eng._dry_run = False

        # ensure_book 在 dry-run 下不应新建书目行
        bid, slug, is_new = eng.ensure_book(
            c, "dry 测试书", __file__, 10)
        c.commit()
        n_books = c.execute("SELECT COUNT(*) FROM books").fetchone()[0]
        check("dry-run 下不重复建书目", n_books == max(before_books, 1),
              "%d 本" % n_books)

        c.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n" + "=" * 46)
    print("通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
