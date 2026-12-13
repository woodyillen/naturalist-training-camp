"""
博物学家 · 题目生成器
=====================
除了"看图选物种"，专业辨识训练还需要另外两种题型：

  ① 特征题："以下哪项是 XX 的识别特征？"
     —— 干扰项来自**别的种**的特征，考验特征记忆与归属。

  ② 反向题："以下哪项**不**属于 XX？"
     —— 用**阴性特征**（"无纵脊"、"翅缘不具齿"）出题。
     这种题比正向题更能训练辨识力：知道"有什么"是入门，
     知道"没有什么"才是真功夫。

  ③ 辨析题："XX 与 YY 的关键区别是？"
     —— 从同属/易混种对的**独有特征**里出题。

用法:
    from quiz_builder import build_char_quiz, build_reverse_quiz, build_pair_quiz
"""
import os
import re
import sys
import random
import sqlite3

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 中文题干的否定表达
NEG_LEAD = ("以下哪项**不**属于", "以下哪项**不是**", "下列哪项**不符合**")
POS_LEAD = ("以下哪项是", "下列哪项属于")


def _conn():
    c = sqlite3.connect(os.path.join(ROOT, "db", "naturalist.db"), timeout=20)
    c.row_factory = sqlite3.Row
    return c


def _taxon_label(row):
    zh = row["name_zh"] or "—"
    la = row["name_latin"] or "—"
    return "%s（%s）" % (zh, la)


def _pick_chars(conn, taxon_id, limit=8, min_weight=1, polarity=None):
    q = """SELECT id, char_text, body_part, polarity, weight, measurable,
                 measurement FROM characters
            WHERE taxon_id=? AND char_text IS NOT NULL AND char_text <> ''
              AND weight >= ?"""
    args = [taxon_id, min_weight]
    if polarity:
        q += " AND polarity=?"
        args.append(polarity)
    q += " ORDER BY weight DESC, id LIMIT ?"
    args.append(limit)
    return conn.execute(q, args).fetchall()


def _other_chars(conn, taxon_id, limit=12):
    """取别的种的特征当干扰项。"""
    return conn.execute(
        """SELECT c.id, c.char_text, c.taxon_id, c.body_part, c.weight
             FROM characters c
             JOIN taxa t ON t.id = c.taxon_id
            WHERE c.taxon_id <> ?
              AND t.rank = 'species'
              AND c.char_text IS NOT NULL AND c.char_text <> ''
              AND c.weight >= 2
            ORDER BY RANDOM() LIMIT ?""", (taxon_id, limit)).fetchall()


def _char_label(r):
    """把一条特征包装成选项文本，带上部位前缀让题目更好读。"""
    txt = r["char_text"]
    part = r["body_part"] if "body_part" in r.keys() else None
    if part and part not in ("整体", "未知") and not txt.startswith(part):
        return "%s：%s" % (part, txt)
    return txt


def build_char_quiz(conn, taxon_id, n_opt=4):
    """
    特征题："以下哪项是 {种} 的识别特征？"

    干扰项 = 别的种的特征。
    """
    t = conn.execute(
        "SELECT id, name_zh, name_latin FROM taxa WHERE id=?", (taxon_id,)
    ).fetchone()
    if not t:
        return None

    chars = _pick_chars(conn, taxon_id, limit=n_opt, min_weight=2)
    if len(chars) < 1:
        return None

    correct = random.choice(chars)
    others = [c for c in _other_chars(conn, taxon_id, limit=n_opt * 4)
              if c["char_text"] != correct["char_text"]]
    # 干扰项尽量来自不同种，避免"这个特征是谁的"变成查作者
    picked = []
    used_taxa = {taxon_id}
    for o in others:
        if o["taxon_id"] in used_taxa:
            continue
        picked.append(o)
        used_taxa.add(o["taxon_id"])
        if len(picked) >= n_opt - 1:
            break
    if len(picked) < n_opt - 1:
        picked.extend(others[:n_opt - 1 - len(picked)])

    if not picked:
        return None

    opts = [{"text": _char_label(correct), "correct": True,
             "char_id": correct["id"], "source": "correct"}]
    for o in picked:
        opts.append({"text": _char_label(o), "correct": False,
                     "char_id": o["id"], "source": "other_species",
                     "from_taxon": o["taxon_id"]})
    random.shuffle(opts)
    for i, o in enumerate(opts):
        o["id"] = chr(65 + i)

    return {
        "type": "character",
        "stem": "以下哪项是 %s 的识别特征？" % (t["name_zh"] or t["name_latin"]),
        "options": opts,
        "taxon": {"id": t["id"], "name_zh": t["name_zh"],
                  "name_latin": t["name_latin"]},
        "answer_char_id": correct["id"],
        "explanation": {
            "body_part": correct["body_part"],
            "weight": correct["weight"],
            "measurable": correct["measurable"],
            "measurement": correct["measurement"],
        },
    }


def build_reverse_quiz(conn, taxon_id, n_opt=4):
    """
    反向题："以下哪项不属于 {种}？"

    四个选项里三个是**别的种**的特征（正确的"不属于"）——
    等等，反过来做：三个选项是本种的真实特征（"属于"），
    一个是别的种的特征（"不属于"，正确答案）。

    这比"四个里挑一个属于"更难，因为用户要逐条判断。
    """
    t = conn.execute(
        "SELECT id, name_zh, name_latin FROM taxa WHERE id=?", (taxon_id,)
    ).fetchone()
    if not t:
        return None

    own = _pick_chars(conn, taxon_id, limit=n_opt, min_weight=2)
    if len(own) < n_opt - 1:
        own = _pick_chars(conn, taxon_id, limit=n_opt + 4, min_weight=1)
    if len(own) < n_opt - 1:
        return None

    others = [c for c in _other_chars(conn, taxon_id, limit=n_opt * 4)
              if c["char_text"] not in {o["char_text"] for o in own}]
    if not others:
        return None
    wrong = others[0]

    opts = [{"text": _char_label(o), "correct": False,
             "char_id": o["id"], "source": "own"} for o in own[:n_opt - 1]]
    opts.append({"text": _char_label(wrong), "correct": True,
                 "char_id": wrong["id"], "source": "other_species",
                 "from_taxon": wrong["taxon_id"]})
    random.shuffle(opts)
    for i, o in enumerate(opts):
        o["id"] = chr(65 + i)

    return {
        "type": "reverse",
        "stem": "以下哪项不属于 %s？" % (t["name_zh"] or t["name_latin"]),
        "options": opts,
        "taxon": {"id": t["id"], "name_zh": t["name_zh"],
                  "name_latin": t["name_latin"]},
        "answer_char_id": wrong["id"],
        "explanation": {
            "note": "该特征取自 %s，不属于本种" % (
                conn.execute("SELECT name_zh FROM taxa WHERE id=?",
                             (wrong["taxon_id"],)).fetchone()["name_zh"] or "其他物种"),
        },
    }


def build_pair_quiz(conn, taxon_a, taxon_b, n_opt=4):
    """
    辨析题："{A} 与 {B} 的关键区别是？"

    正确答案取自 A 的独有特征；干扰项取自 B 的特征。
    """
    a = conn.execute("SELECT id, name_zh, name_latin FROM taxa WHERE id=?",
                     (taxon_a,)).fetchone()
    b = conn.execute("SELECT id, name_zh, name_latin FROM taxa WHERE id=?",
                     (taxon_b,)).fetchone()
    if not a or not b:
        return None

    # A 的特征里，排除 B 也有的（共有特征做不了区分）
    b_texts = {r["char_text"] for r in _pick_chars(conn, taxon_b, limit=50)}
    only_a = [r for r in _pick_chars(conn, taxon_a, limit=40)
              if r["char_text"] not in b_texts]
    if not only_a:
        return None

    correct = random.choice(only_a)
    b_chars = [r for r in _pick_chars(conn, taxon_b, limit=12)
               if r["char_text"] != correct["char_text"]]
    if not b_chars:
        return None

    opts = [{"text": _char_label(correct), "correct": True,
             "char_id": correct["id"], "source": "only_a"}]
    for o in b_chars[:n_opt - 1]:
        opts.append({"text": _char_label(o), "correct": False,
                     "char_id": o["id"], "source": "only_b"})
    random.shuffle(opts)
    for i, o in enumerate(opts):
        o["id"] = chr(65 + i)

    return {
        "type": "pair",
        "stem": "%s 与 %s 的关键区别是？" % (
            a["name_zh"] or a["name_latin"], b["name_zh"] or b["name_latin"]),
        "options": opts,
        "taxon": {"id": a["id"], "name_zh": a["name_zh"],
                  "name_latin": a["name_latin"]},
        "compared_with": {"id": b["id"], "name_zh": b["name_zh"],
                          "name_latin": b["name_latin"]},
        "answer_char_id": correct["id"],
    }


def pick_species_with_chars(conn, n=30, min_chars=3):
    """挑一些特征比较丰富的物种作为出题对象。"""
    rows = conn.execute(
        """SELECT t.id, t.name_zh, t.name_latin, COUNT(c.id) n
             FROM taxa t JOIN characters c ON c.taxon_id = t.id
            WHERE t.rank='species'
            GROUP BY t.id HAVING n >= ?
            ORDER BY n DESC LIMIT ?""", (min_chars, n)).fetchall()
    return [dict(r) for r in rows]


def main():
    """命令行自测。"""
    conn = _conn()
    try:
        cands = pick_species_with_chars(conn, n=5)
        print("候选物种：", [(c["name_zh"], c["n"]) for c in cands])
        for c in cands[:2]:
            for builder, tag in ((build_char_quiz, "特征题"),
                                  (build_reverse_quiz, "反向题")):
                q = builder(conn, c["id"])
                if not q:
                    print("  %s：无法生成（特征不足）" % tag)
                    continue
                print("\n[%s] %s" % (tag, q["stem"]))
                for o in q["options"]:
                    print("   %s. %s%s" % (o["id"], o["text"],
                                          "  <== 答案" if o["correct"] else ""))
    finally:
        conn.close()


if __name__ == "__main__":
    main()
