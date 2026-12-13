"""
博物学家 · 属归属纠正
=====================
把挂在截断/错误属下的种，迁回它们真正的属。

问题
----
OCR 把属名截断成一个词的前几���字母，图鉴入库时建了这些截断属：

    Call / Cono / Stat / Hiero / Pseud / Asia / Ortho / Holcocerus ...

更糟的是，**同一截断前缀下混着不同的真属**：

    Call  -> Calliptamus（短星翅蝗）/ Callosobruchus（绿豆象）
    Cono  -> Conogethes（桃蛀）   / Conocephalus（长瓣蝗）
    Holcocerus -> Yakudza（榆木囊蛾）/ Streltzoviella（小线角木蛾）
    Smaragdina -> Physosmaragdina（黑额光叶甲）

于是有些种明明有真属（Calliptamus），却被挂在截断属（Call）下，
真属自己则变成空壳。

做法
----
  1. 对每个种，取学名首词（双名法的属部分）作为**权威属名**
  2. 若权威属名在库里已存在，且与当前属不同 -> 迁过去
  3. 迁移后，删掉失去全部成员的截断属
  4. 迁到不存在的属时，新建该属（沿用真属的中文名）

安全
----
  - 落库前自动快照
  - --report 先看计划，--apply 才写

用法：
    python tools/fix_genus_assignments.py --report
    python tools/fix_genus_assignments.py --apply
"""
import argparse
import json
import os
import re
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.stdout.reconfigure(encoding="utf-8")

import db_snapshot

DB = os.path.join(ROOT, "db", "naturalist.db")
OUT = os.path.join(ROOT, "work", "genus_assign_fix.json")


def first_word(binomial):
    """取学名首词（属名部分），容忍 OCR 中间插空格。"""
    if not binomial:
        return ""
    s = re.sub(r"[^A-Za-z\s]", " ", binomial)
    parts = [p for p in s.split() if p]
    if not parts:
        return ""
    w = parts[0]
    if len(w) <= 3 and len(parts) > 1:
        return w + parts[1]
    return w


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    if not (args.report or args.apply):
        args.report = True

    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row

    # 现有属：拉丁名 -> id
    genera = {}
    for r in c.execute("""SELECT id, name_latin, name_zh FROM taxa
                           WHERE rank='genus'"""):
        genera[(r["name_latin"] or "").strip()] = r

    # 属 id -> 拉丁名
    gname_of = {r["id"]: (r["name_latin"] or "").strip()
                for r in c.execute("""SELECT id, name_latin FROM taxa
                                      WHERE rank='genus'""")}

    # 所有种
    species = c.execute("""SELECT id, name_zh, name_latin, genus_id
                            FROM taxa WHERE rank='species'""").fetchall()

    plan = []
    for s in species:
        latin = s["name_latin"] or ""
        if not latin or " " not in latin:
            continue
        true_genus = first_word(latin)
        if not true_genus or len(true_genus) < 3:
            continue
        cur_row = gname_of.get(s["genus_id"], "")
        if cur_row == true_genus:
            continue
        # 只有当权威属名"确实存在于库"时才迁 —— 否则可能是 OCR 噪声，
        # 让它新建属反而添乱。首词不在库里且当前属也不对时，
        # 交由 fix_truncated_genera.py 处理。
        if true_genus not in genera:
            continue
        plan.append({
            "species_id": s["id"],
            "species_zh": s["name_zh"],
            "species_latin": latin,
            "from_genus": cur_row,
            "from_genus_id": s["genus_id"],
            "to_genus": true_genus,
            "to_genus_id": genera[true_genus]["id"],
        })

    # 迁完后哪些属会变空
    from collections import Counter
    cnt = Counter(p["from_genus"] for p in plan)
    empty_after = []
    for g, n in cnt.items():
        row = genera.get(g)
        if not row:
            continue
        total = c.execute("""SELECT COUNT(*) FROM taxa WHERE genus_id=?
                              AND rank='species'""", (row["id"],)).fetchone()[0]
        if total == n:
            empty_after.append((g, row["id"], n))

    print("=" * 70)
    print("属归属纠正 · 计划")
    print("=" * 70)
    print("种总数        : %d" % len(species))
    print("待迁移种数    : %d" % len(plan))
    print("迁完会空的属  : %d" % len(empty_after))
    print()
    print("--- 迁移明细 ---")
    for p in plan:
        print("  #%-5s %-20s %-32s %-14s -> %s"
              % (p["species_id"], p["species_zh"] or "",
                 p["species_latin"] or "", p["from_genus"], p["to_genus"]))
    print()
    print("--- 迁完后将清空的属 ---")
    for g, gid, n in empty_after:
        print("  #%-6s %-22s (%d 个种)" % (gid, g, n))

    if not args.apply:
        print()
        print("（--report，未写库）")
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(plan, f, ensure_ascii=False, indent=1)
        c.close()
        return 0

    print()
    print("=" * 70)
    print("落库中…")
    print("=" * 70)
    snap = os.path.join(ROOT, "db", "naturalist.db.bak_before_genusfix")
    db_snapshot.snapshot(snap)
    print("快照 -> %s" % snap)

    for p in plan:
        c.execute("""UPDATE taxa SET genus_id=?, updated_at=datetime('now')
                      WHERE id=?""", (p["to_genus_id"], p["species_id"]))
        c.execute("""INSERT OR IGNORE INTO genus_members (genus_id, species_id)
                      VALUES (?, ?)""",
                  (p["to_genus_id"], p["species_id"]))
    print("迁种: %d" % len(plan))

    # 删空属
    removed = 0
    for g, gid, n in empty_after:
        c.execute("DELETE FROM genus_members WHERE genus_id=?", (gid,))
        c.execute("DELETE FROM taxa WHERE id=? AND rank='genus'", (gid,))
        removed += 1
    print("删除空属: %d" % removed)

    c.commit()

    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=1)
    print("计划存档 -> %s" % OUT)

    print()
    print("--- 纠正后统计 ---")
    for r in c.execute("""SELECT rank, COUNT(*) n FROM taxa
                           GROUP BY rank ORDER BY rank_level"""):
        print("  %-10s %d" % (r["rank"], r["n"]))
    c.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
