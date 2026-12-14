"""
博物学家 · 题库生成器
=====================
把数据库里的物种、特征、图片，生成成可练习的题目并存进 questions 表。

题型
----
  ① 看图识种 (image_ident)
     给一张标本图，四个选项里挑出正确的物种。
     干扰项优先取**同属**其他种 —— 这是专业辨识训练的核心。

  ② 特征归属 (character)
     "以下哪项是 XX 的识别特征？"
     干扰项取自别的种的特征。

  ③ 反向辨识 (reverse)
     "以下哪项**不**属于 XX？"
     三个是本种真实特征，一个是别的种的特征（正确答案）。
     比正向题更难：要求逐条判断"没有什么"。

  ④ 同属辨析 (pair)
     "XX 与 YY 的关键区别是？"
     答案取自 XX 的独有特征，干扰项取自 YY 的特征。

  ⑤ 分布判断 (distribution)
     "下列关于 XX 的描述正确的是？"（体长/分布/寄主）

用法
----
    python tools/build_question_bank.py --report
    python tools/build_question_bank.py --apply
    python tools/build_question_bank.py --apply --per-species 3
"""
import os
import re
import sys
import json
import random
import sqlite3
import argparse
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8")

import quiz_builder as QB

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 默认用主库；可用 --db 指定（例如「图鉴库/db/naturalist.db」）
DB = os.path.join(ROOT, "db", "naturalist.db")


def _json_opts(opts):
    """把选项转成 schema 的 JSON 形状。"""
    out = []
    for o in opts:
        out.append({
            "id": o["id"],
            "text": o["text"],
            "is_correct": bool(o.get("correct")),
            "taxon_id": o.get("taxon_id") or o.get("from_taxon"),
            "feature_id": o.get("char_id"),
            "distractor_type": o.get("source", "random"),
        })
    return json.dumps(out, ensure_ascii=False)


def make_image_question(conn, taxon, sibs, rand_pool, difficulty=2,
                        fam_peers=None):
    """
    看图识种题。

    sibs: 同属候选（已按"学名首词相同"过滤）
    fam_peers: 同科候选（已排除同属），分类层级补齐后才有
    """
    t = conn.execute(
        "SELECT id,name_zh,name_latin FROM taxa WHERE id=?", (taxon["id"],)
    ).fetchone()
    if not t:
        return None

    img = conn.execute(
        "SELECT id,file_path,caption FROM images WHERE taxon_id=? "
        "AND is_hero=1 AND file_path LIKE 'assets/figures/%' LIMIT 1", (taxon["id"],)).fetchone()
    if not img:
        return None

    n_same = {1: 1, 2: 2, 3: 3}.get(difficulty, 2)
    picked_sibs = sibs[:n_same]

    used = {taxon["id"]} | {s["id"] for s in picked_sibs}
    # 同科候选补上（排除已用过的同属兄弟）
    picked_fams = [p for p in (fam_peers or []) if p["id"] not in used]
    used |= {p["id"] for p in picked_fams}
    rest = [p for p in rand_pool if p["id"] not in used]
    random.shuffle(rest)

    opts = [{"id": "A", "text": t["name_zh"], "correct": True,
             "taxon_id": t["id"], "source": "correct"}]
    for s in picked_sibs:
        opts.append({"id": "X", "text": s["name_zh"], "correct": False,
                     "taxon_id": s["id"], "source": "same_genus"})
    # 同科干扰项：形态相近但不同属，是"辨种"最典型的迷惑项
    for p in picked_fams:
        if len(opts) >= 4:
            break
        opts.append({"id": "X", "text": p["name_zh"], "correct": False,
                     "taxon_id": p["id"], "source": "same_family"})
    for p in rest:
        if len(opts) >= 4:
            break
        opts.append({"id": "X", "text": p["name_zh"], "correct": False,
                     "taxon_id": p["id"], "source": "random"})

    random.shuffle(opts)
    for i, o in enumerate(opts):
        o["id"] = chr(65 + i)

    n_same_actual = sum(1 for o in opts if o["source"] == "same_genus")
    n_fam_actual = sum(1 for o in opts if o["source"] == "same_family")
    if n_fam_actual:
        src = "same_family"
    elif n_same_actual:
        src = "same_genus"
    else:
        src = "random"
    return {
        "qtype": "image_ident",
        "stem": "请选择正确的物种",
        "image_id": img["id"],
        "taxon_id": t["id"],
        "difficulty": difficulty,
        "feature_mode": "image",
        "options": _json_opts(opts),
        "answer_key": json.dumps([o["id"] for o in opts if o["correct"]]),
        "explanation": "正确标本图：%s（%s）" % (t["name_zh"], t["name_latin"]),
        "distractor_source": src,
    }


def insert_question(conn, q):
    """写库（同一 (taxon_id, qtype, stem) 只写一次）。"""
    cur = conn.execute(
        """INSERT OR IGNORE INTO questions
           (qtype, stem, image_id, taxon_id, difficulty, feature_mode,
            options, answer_key, explanation, distractor_source, generated_by)
           VALUES (?,?,?,?,?,?,?,?,?,?, 'auto')""",
        (q["qtype"], q["stem"], q.get("image_id"), q.get("taxon_id"),
         q.get("difficulty", 2), q.get("feature_mode", "text"),
         q["options"], q.get("answer_key"), q.get("explanation"),
         q.get("distractor_source", "random")))
    return cur.rowcount


def build_pair_questions(conn, per_genus=2):
    """
    同属辨析题：对每个"有 >=2 个种且都有特征"的属，
    随机挑一对同属种，生成辨析题。

    同属判定用 **taxa.genus_id**（属名修复后的权威归属），
    不能用学名首词 —— OCR 常把属名和种加词连写成
    "Proci rruslewisi"，取首词会得到错误的属名。
    """
    out = []
    rows = conn.execute(
        """SELECT gm.genus_id, COUNT(*) n
             FROM genus_members gm
             JOIN taxa t ON t.id = gm.species_id
            WHERE t.rank='species'
              AND EXISTS (SELECT 1 FROM characters c WHERE c.taxon_id=t.id)
            GROUP BY gm.genus_id HAVING n >= 2""").fetchall()

    for r in rows:
        gid = r["genus_id"]
        members = conn.execute(
            """SELECT t.id, t.name_zh, t.name_latin
                 FROM genus_members gm JOIN taxa t ON t.id=gm.species_id
                WHERE gm.genus_id=?""", (gid,)).fetchall()
        # 只保留"权威属名 == 当前属名"的成员
        genus_name = conn.execute(
            "SELECT name_latin FROM taxa WHERE id=?", (gid,)).fetchone()
        genus_name = (genus_name["name_latin"] or "") if genus_name else ""
        # 比对时容忍空格（"Meta phycussp" 的属是 Metaphycus）
        import re as _re
        gn = _re.sub(r"[^A-Za-z]", "", genus_name)
        wlist = [m for m in members
                 if gn and gn in _re.sub(r"[^A-Za-z]", "",
                                         m["name_latin"] or "")]
        if len(wlist) < 2:
            continue
        for _ in range(per_genus):
            a, b = random.sample(wlist, 2)
            q = QB.build_pair_quiz(conn, a["id"], b["id"])
            if not q:
                continue
            opts = []
            for o in q["options"]:
                opts.append({
                    "id": o["id"], "text": o["text"],
                    "is_correct": bool(o["correct"]),
                    "feature_id": o.get("char_id"),
                    "distractor_type": o.get("source", "random"),
                })
            out.append({
                "qtype": "pair",
                "stem": q["stem"],
                "image_id": None,
                "taxon_id": a["id"],
                "difficulty": 3,
                "feature_mode": "text",
                "options": json.dumps(opts, ensure_ascii=False),
                "answer_key": json.dumps(
                    [o["id"] for o in opts if o["is_correct"]]),
                "explanation": "答案取自 %s 的独有特征" % a["name_zh"],
                "distractor_source": "same_genus",
            })
    return out


def main():
    global DB
    ap = argparse.ArgumentParser(description="生成题库")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--per-species", type=int, default=2,
                    help="每个物种生成多少道看图识种题")
    ap.add_argument("--db", help="数据库路径（默认为项目 db/naturalist.db）")
    ap.add_argument("--book-id", type=int,
                    help="只为某一本图鉴的物种出题（默认全书所有物种）")
    args = ap.parse_args()

    if args.db:
        DB = args.db

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=OFF")

    existing = conn.execute("SELECT COUNT(*) FROM questions").fetchone()[0]
    print("现有题目: %d" % existing)

    # 出题对象：有图 + 有中文名的种；指定图鉴时只取该书的物种
    if args.book_id:
        species = conn.execute(
            """SELECT t.id, t.name_zh, t.name_latin, t.family_id
                 FROM taxa t
                WHERE t.rank='species' AND t.name_zh<>''
                  AND t.id IN (SELECT taxon_id FROM taxon_sources WHERE book_id=?)
            """, (args.book_id,)).fetchall()
        rand_pool = [dict(r) for r in conn.execute(
            """SELECT id,name_zh,name_latin FROM taxa
                WHERE rank='species' AND name_zh<>''
                  AND id IN (SELECT taxon_id FROM taxon_sources WHERE book_id=?)
            """, (args.book_id,))]
    else:
        species = conn.execute(
            """SELECT t.id, t.name_zh, t.name_latin, t.family_id
                 FROM taxa t
                WHERE t.rank='species' AND t.name_zh<>''
                  AND EXISTS (SELECT 1 FROM images i WHERE i.taxon_id=t.id)
            """).fetchall()
        rand_pool = [dict(r) for r in conn.execute(
            "SELECT id,name_zh,name_latin FROM taxa WHERE rank='species' "
            "AND name_zh<>''")]
    print("出题对象物种: %d" % len(species))

    print()
    print("=== 生成题目 ===")
    made = {"image_ident": 0, "character": 0, "reverse": 0, "pair": 0}
    pending = []

    for sp in species:
        # 同属候选：以属名修复后的权威 genus_id 为准。
        # 不能用学名首词 —— OCR 常把属名和种加词连写（"Proci rruslewisi"），
        # 取首词会得到错误的属名。
        sibs = []
        for s in conn.execute(
                """SELECT t.id,t.name_zh,t.name_latin FROM genus_members gm
                     JOIN taxa t ON t.id=gm.species_id
                    WHERE gm.genus_id=(SELECT genus_id FROM taxa WHERE id=?)
                      AND t.id<>? AND t.rank='species'""",
                (sp["id"], sp["id"])):
            sibs.append(dict(s))
        # 只保留权威属名确实出现在学名里的成员
        # 比对时容忍空格（"Meta phycussp" 的属是 Metaphycus）
        import re as _re
        gname = conn.execute(
            "SELECT name_latin FROM taxa WHERE genus_id="
            "(SELECT genus_id FROM taxa WHERE id=?)", (sp["id"],)).fetchone()
        gname = (gname["name_latin"] or "") if gname else ""
        gn = _re.sub(r"[^A-Za-z]", "", gname)
        if gn:
            sibs = [s for s in sibs
                    if gn in _re.sub(r"[^A-Za-z]", "", s["name_latin"] or "")]

        # 同科候选（不同属）—— 分类层级补齐后才有。
        # 同科物种形态相近而生态位不同，是"辨种"最典型的迷惑项，
        # 比随机干扰项有意义得多。
        fam_peers = []
        if sp["family_id"]:
            for s in conn.execute(
                    """SELECT t.id,t.name_zh,t.name_latin FROM taxa t
                       WHERE t.family_id=? AND t.id<>? AND t.rank='species'
                         AND t.genus_id IS NOT (
                             SELECT genus_id FROM taxa WHERE id=?)""",
                    (sp["family_id"], sp["id"], sp["id"])):
                fam_peers.append(dict(s))

        for k in range(args.per_species):
            diff = 1 + (k % 3)
            q = make_image_question(conn, sp, sibs, rand_pool, diff,
                                    fam_peers=fam_peers)
            if q:
                pending.append(q)
                made["image_ident"] += 1

        # 特征题 + 反向题
        for builder, tag, qtype in ((QB.build_char_quiz, "特征题", "character"),
                                    (QB.build_reverse_quiz, "反向题", "reverse")):
            q = builder(conn, sp["id"])
            if not q:
                continue
            opts = []
            for o in q["options"]:
                opts.append({
                    "id": o["id"], "text": o["text"],
                    "is_correct": bool(o["correct"]),
                    "feature_id": o.get("char_id"),
                    "taxon_id": o.get("from_taxon"),
                    "distractor_type": o.get("source", "random"),
                })
            pending.append({
                "qtype": qtype,
                "stem": q["stem"],
                "image_id": None,
                "taxon_id": sp["id"],
                "difficulty": 2 if qtype == "character" else 3,
                "feature_mode": "text",
                "options": json.dumps(opts, ensure_ascii=False),
                "answer_key": json.dumps(
                    [o["id"] for o in opts if o["is_correct"]]),
                "explanation": (q.get("explanation") or {}).get("note")
                or "正确特征的部位与权重见该物种识别特征表",
                "distractor_source": "similar_species",
            })
            made[qtype] += 1

    # 同属辨析题
    pair_qs = build_pair_questions(conn, per_genus=2)
    pending.extend(pair_qs)
    made["pair"] = len(pair_qs)

    print("  看图识种: %d" % made["image_ident"])
    print("  特征归属: %d" % made["character"])
    print("  反向辨识: %d" % made["reverse"])
    print("  同属辨析: %d" % made["pair"])
    print("  合计:     %d" % len(pending))

    if not args.apply:
        print()
        print("(--report 模式，未写库。加 --apply 执行)")
        conn.close()
        return 0

    n = 0
    # 重建：先清空自动生成的题目（保留用户手动录入的）
    del_where = ("distractor_source IS NOT NULL AND distractor_source <> 'manual'")
    del_args = ()
    if args.book_id:
        # 只重建指定图鉴的题目，不影响其他书的题库
        del_where += (" AND taxon_id IN (SELECT taxon_id "
                      "FROM taxon_sources WHERE book_id=?)")
        del_args = (args.book_id,)
    cur = conn.execute("DELETE FROM questions WHERE " + del_where, del_args)
    print("  清除旧自动题: %d" % cur.rowcount)
    conn.commit()
    for q in pending:
        n += insert_question(conn, q)
    conn.commit()

    total = conn.execute("SELECT COUNT(*) FROM questions").fetchone()[0]
    print()
    print("=== 题库生成完成 ===")
    print("  新增题目: %d" % n)
    print("  题库总量: %d" % total)
    for r in conn.execute(
            "SELECT qtype,COUNT(*) n FROM questions GROUP BY qtype"):
        print("    %-14s %d" % (r["qtype"], r["n"]))
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
