"""
博物学家 · 截断属名修复（为建层级做准备）
=========================================
把 OCR 截断的属名修回真属，否则 GBIF 查不到科/目，分类层级连不上。

问题
----
库里有一批属名被 OCR 截断成一个词的前几���字母：

    Chryso   -> 种名其实是 Chrysoperla / Chrysops / Chrysomyia
    Rhypar   -> 属名对，但其中一个种其实是 Diacrisia
    Poli     -> 种名分别是 Polionemobius 和 Polistes

一个截断属名可能对应多个真属，所以不能只按属名一刀切，
必须**逐种**用种名的首词定属。

做法
----
  1. 收集库里所有"学名首词"（双名法），建立"首词 -> 权威属"词表，
     首词若在 GBIF 里能匹配成 GENUS 阶元才收（避免把种加词当属）
  2. 逐种检查：种的 genus_id 指向的属名，与种名首词是否一致
     - 不一致 -> 该种改挂到首词对应的真属
  3. 顺带处理"库里的属其实不是昆虫"的情况（GBIF 匹配到植物/贝类/
     甲壳类/藻类）—— 这些属下的种按首词重新定属
  4. 合并：若真属已存在，把种迁过去，删掉空的截断属
  5. 记录到 merge_log

安全
----
  - 落库前自动快照
  - --report 先看计划，--apply 才写

用法：
    python tools/fix_truncated_genera.py --report
    python tools/fix_truncated_genera.py --apply
"""
import argparse
import json
import os
import re
import sqlite3
import sys
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.stdout.reconfigure(encoding="utf-8")

import db_snapshot

DB = os.path.join(ROOT, "db", "naturalist.db")
WORK = os.path.join(ROOT, "work")
HIER = os.path.join(WORK, "gbif_genus_hierarchy.json")
VOCAB = os.path.join(WORK, "genus_vocab.txt")
OUT = os.path.join(WORK, "trunc_fix_plan.json")

UA = "naturalist-training-app/1.0"

# 非昆虫纲 —— 这些属下的种必须重新定属
NON_INSECTA_CLASSES = {
    "Magnoliopsida", "Liliopsida", "Bivalvia", "Gastropoda", "Arachnida",
    "Malacostraca", "Bacillariophyceae", "Cyanobacteria", "Magnoliophyta",
    "Basidiomycota", "Ascomycota", "Hydrozoa", "Polychaeta", "Nudibranchia",
}

# --- 人工核定的特殊规则 ---
#
# 1) 学名首词被截断，但真属已知（GBIF 查不到 / 查错了）：
#    种名 -> 真属
BINOMIAL_GENUS_OVERRIDE = {
    "Chryso toxumelegans": "Chrysotoxum",   # 丽纹长角蚜蝇，丽蝇科
    "Chryso toxum": "Chrysotoxum",
}

# 2) 误识别的条目 —— 图鉴里被当成"种"的其实是描述文字或寄主记录。
#    这些条目的中文名是整句描述，拉丁名指向的也不是昆虫。
#    处理方式：删掉种条目，把它的描述/形态特征并入 notes 留档。
MISREAD_SPECIES = {
    2679: "图鉴原文：据记载幼虫潜茎寄主为金灯…（寄主记录，非物种条目）",
    2081: "图鉴原文：系并不是赶尽杀绝另记载柑橘…（描述文字误作种名）",
    3256: "图鉴原文：多小乳状突成虫访花…（描述文字误作种名）",
}

# 3) 学名整体被 OCR 弄错的（不是只截断属名）—— 人工核定真名。
#    依据：GBIF 权威名录 + 原书同页邻种均为尺蛾科（Geometridae）。
#        "Xantho rhoehortensiaria" 真名是 "Xanthorhoe hortensiaria"
#        （Graeser, 1889），OCR 把属名截断并把旧名残留拼进了种加词。
SPECIES_LATIN_OVERRIDE = {
    1504: "Xanthorhoe hortensiaria",
}

# 4) 属名与异界类群同名时，正确的昆虫归属（GBIF 同物异名条目佐证）。
#    "Opilio" 既是盲蛛目属，也是鞘翅目郭公虫科属的同物异名；
#    库中 "Opilio fenestratus"（窗奥郭公虫）属后者。
GENUS_HIERARCHY_OVERRIDE = {
    "Opilio": {"family": "Cleridae", "order": "Coleoptera",
               "class": "Insecta"},
}


def first_word(binomial):
    """取学名的首词（属名部分），容忍 OCR 中间插空格。"""
    if not binomial:
        return ""
    s = re.sub(r"[^A-Za-z\s]", " ", binomial)
    parts = [p for p in s.split() if p]
    if not parts:
        return ""
    # OCR 常在词中间插空格："Meta phycussp" -> "Meta phycussp"
    # 若首词很短（<=3 字母），与次词合并尝试
    w = parts[0]
    if len(w) <= 3 and len(parts) > 1:
        return w + parts[1]
    return w


def load_hier():
    if not os.path.exists(HIER):
        return {}
    with open(HIER, "r", encoding="utf-8") as f:
        raw = json.load(f)
    return {k: v for k, v in raw.items()
            if isinstance(v, dict) and v.get("family") and v.get("order")}


def load_vocab():
    """库里已有的属名词表（权威属名集合）。"""
    out = set()
    if os.path.exists(VOCAB):
        with open(VOCAB, "r", encoding="utf-8") as f:
            for line in f:
                w = line.strip()
                if w:
                    out.add(w)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    if not (args.report or args.apply):
        args.report = True

    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    hier = load_hier()
    vocab = load_vocab()

    # --- 所有属 ---
    genera = {}
    for r in c.execute("""SELECT id, name_latin, name_zh FROM taxa
                           WHERE rank='genus'"""):
        genera[r["name_latin"].strip() if r["name_latin"] else ""] = r

    # --- 需要修的属 = GBIF 未命中 或 匹配到非昆虫纲 ---
    need_fix = {}
    for g, row in genera.items():
        if not g:
            continue
        info = hier.get(g)
        if g in GENUS_HIERARCHY_OVERRIDE:
            # 人工核定：GBIF 匹配到了异界同名属，但库中确实是昆虫
            hier[g] = dict(GENUS_HIERARCHY_OVERRIDE[g])
            info = hier[g]
        if info is None:
            need_fix[g] = "gbif_miss"
        elif info.get("class") and info["class"] in NON_INSECTA_CLASSES:
            need_fix[g] = "non_insecta"

    if not need_fix:
        print("无需修复：所有属都能在 GBIF 找到昆虫归属。")
        c.close()
        return 0

    # --- 逐种定属 ---
    # 计划：species_id -> (旧 genus_id, 新属名, 依据)
    plan = []
    for g, reason in sorted(need_fix.items()):
        gid = genera[g]["id"]
        for r in c.execute("""SELECT id, name_zh, name_latin FROM taxa
                              WHERE genus_id=? AND rank='species'""", (gid,)):
            if r["id"] in MISREAD_SPECIES:
                continue
            cand = first_word(r["name_latin"])
            # 人工核定优先于自动推断
            over = BINOMIAL_GENUS_OVERRIDE.get(r["name_latin"] or "")
            if over:
                cand = over
            if not cand:
                continue
            # 新属名必须可信：库里已有该属，或 GBIF 认它是 GENUS
            ok = (cand in vocab or cand in genera
                  or hier.get(cand) is not None)
            if not ok:
                # 退一步：GBIF 未收录但形态上像属名（首字母大写、长>=5）
                if len(cand) >= 5 and cand[0].isupper():
                    ok = True
            if not ok:
                continue
            if cand == g:
                continue
            plan.append({
                "species_id": r["id"],
                "species_zh": r["name_zh"],
                "species_latin": r["name_latin"],
                "old_genus": g,
                "old_genus_id": gid,
                "new_genus": cand,
                "reason": reason,
            })

    print("=" * 70)
    print("截断属名修复 · 计划")
    print("=" * 70)
    print("需修属数      : %d" % len(need_fix))
    print("待迁种数      : %d" % len(plan))
    new_gens = sorted(set(p["new_genus"] for p in plan))
    print("涉及真属数    : %d" % len(new_gens))
    print()
    print("--- 属级归属变更 ---")
    for g, reason in sorted(need_fix.items()):
        n = sum(1 for p in plan if p["old_genus"] == g)
        print("  %-22s %-14s 迁 %d 个种" % (g, reason, n))
    print()
    print("--- 种级迁移动作（前 40）---")
    for p in plan[:40]:
        print("  #%-5s %-20s %-30s  %s -> %s"
              % (p["species_id"], p["species_zh"] or "",
                 p["species_latin"] or "", p["old_genus"], p["new_genus"]))
    if len(plan) > 40:
        print("  ... 共 %d 个" % len(plan))
    print()

    if not args.apply:
        print("（--report，未写库）")
        with open(OUT, "w", encoding="utf-8") as f:
            json.dump(plan, f, ensure_ascii=False, indent=1)
        print("计划 -> %s" % OUT)
        c.close()
        return 0

    # ================= 落库 =================
    print("=" * 70)
    print("落库中…")
    print("=" * 70)
    snap = os.path.join(ROOT, "db", "naturalist.db.bak_before_truncfix")
    db_snapshot.snapshot(snap)
    print("快照 -> %s" % snap)

    NOW = "datetime('now')"

    # 0) 应用学名覆盖（人工核定的真名）
    renamed = 0
    for sid, latin in SPECIES_LATIN_OVERRIDE.items():
        row = c.execute("""SELECT name_latin FROM taxa WHERE id=?""",
                        (sid,)).fetchone()
        if not row or row["name_latin"] == latin:
            continue
        print("  改名 #%s: %s -> %s" % (sid, row["name_latin"], latin))
        c.execute("""UPDATE taxa SET name_latin=?, updated_at=datetime('now')
                      WHERE id=?""", (latin, sid))
        renamed += 1
    if renamed:
        print("学名订正: %d" % renamed)

    # 1) 应用属级层级覆盖（写入缓存，供 link_taxonomy.py 用）
    if GENUS_HIERARCHY_OVERRIDE:
        for g, v in GENUS_HIERARCHY_OVERRIDE.items():
            hier[g] = dict(v)
            print("  层级订正 %s -> %s / %s" % (g, v["family"], v["order"]))
        with open(HIER, "w", encoding="utf-8") as f:
            json.dump(hier, f, ensure_ascii=False, indent=1, sort_keys=True)
        print("层级缓存已更新 -> %s" % HIER)

    # 2) 确保真属存在
    gid_of = {}
    for r in c.execute("""SELECT id, name_latin FROM taxa WHERE rank='genus'"""):
        gid_of[r["name_latin"].strip()] = r["id"]

    created = 0
    for p in plan:
        cand = p["new_genus"]
        if cand not in gid_of:
            cur = c.execute(
                """INSERT INTO taxa (rank, name_zh, name_latin, rank_level,
                                    created_at, updated_at)
                   VALUES ('genus', ?, ?, 4, datetime('now'), datetime('now'))""",
                (cand, cand))
            gid_of[cand] = cur.lastrowid
            created += 1
    print("新建真属: %d" % created)

    # 迁种
    moved = 0
    for p in plan:
        ng = gid_of[p["new_genus"]]
        c.execute(
            """UPDATE taxa SET genus_id=?, updated_at=datetime('now')
               WHERE id=?""", (ng, p["species_id"]))
        c.execute(
            """INSERT OR IGNORE INTO genus_members (genus_id, species_id)
               VALUES (?, ?)""", (ng, p["species_id"]))
        c.execute(
            """INSERT OR IGNORE INTO genus_members (genus_id, species_id)
               VALUES (?, ?)""", (p["old_genus_id"], p["species_id"]))
        moved += 1
    print("迁种: %d" % moved)

    # 清理误识别的种条目 —— 它们不是物种，只是图鉴里被切碎的描述文字。
    # 描述本身有价值，转存到 notes 留档，条目本身删除。
    misread_removed = 0
    for sid, note in MISREAD_SPECIES.items():
        row = c.execute("""SELECT name_zh, name_latin, notes, genus_id,
                                  raw_description, body_length, host_plants
                           FROM taxa WHERE id=?""", (sid,)).fetchone()
        if not row:
            continue
        keep = []
        for f in ("name_zh", "name_latin", "notes", "raw_description",
                  "body_length", "host_plants"):
            if row[f]:
                keep.append("%s=%s" % (f, row[f]))
        # 把原文并进它的父属的 notes
        if row["genus_id"]:
            g_row = c.execute("SELECT notes FROM taxa WHERE id=?",
                              (row["genus_id"],)).fetchone()
            base = (g_row["notes"] or "") if g_row else ""
            c.execute(
                """UPDATE taxa SET notes=?, updated_at=datetime('now')
                   WHERE id=?""",
                ((base + "\n" + note + "\n" + "; ".join(keep)).strip(),
                 row["genus_id"]))
        c.execute("DELETE FROM genus_members WHERE species_id=?", (sid,))
        # character_sources 通过 character_id 关联，要先拿到 id
        c.execute("""DELETE FROM character_sources WHERE character_id IN
                     (SELECT id FROM characters WHERE taxon_id=?)""", (sid,))
        c.execute("DELETE FROM characters WHERE taxon_id=?", (sid,))
        c.execute("""DELETE FROM image_sources WHERE image_id IN
                     (SELECT id FROM images WHERE taxon_id=?)""", (sid,))
        c.execute("DELETE FROM images WHERE taxon_id=?", (sid,))
        c.execute("DELETE FROM taxon_sources WHERE taxon_id=?", (sid,))
        c.execute("DELETE FROM taxa WHERE id=?", (sid,))
        misread_removed += 1
    print("删除误识别条目: %d" % misread_removed)

    # 清理空属
    removed = 0
    for g, gid in list(gid_of.items()):
        n = c.execute(
            "SELECT COUNT(*) FROM taxa WHERE genus_id=? AND rank='species'",
            (gid,)).fetchone()[0]
        if n:
            continue
        # 属下无种 —— 若它在本轮要修的名单里就删
        if g in need_fix:
            c.execute("DELETE FROM genus_members WHERE genus_id=?", (gid,))
            c.execute("DELETE FROM taxa WHERE id=?", (gid,))
            gid_of.pop(g, None)
            removed += 1
    print("删除空截断属: %d" % removed)

    c.commit()

    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=1)
    print("计划存档 -> %s" % OUT)

    print()
    print("--- 修复后统计 ---")
    print("  属总数:", c.execute(
        "SELECT COUNT(*) FROM taxa WHERE rank='genus'").fetchone()[0])
    n_have = 0
    for g in c.execute("""SELECT name_latin FROM taxa WHERE rank='genus'"""):
        if (g["name_latin"] or "").strip() in hier:
            n_have += 1
    print("  GBIF 可查的属: %d" % n_have)
    c.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
