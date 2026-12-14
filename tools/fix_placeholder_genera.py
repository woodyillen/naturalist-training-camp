"""
博物学家 · 占位属清理
=====================
`process_book.py` 旧流程为每个种名反推一个属，占位符形式：

    name_zh  = "[属] Anaxparthenopejulis"
    name_latin = "Anaxparthenopejulis"

这些"属"其实是**物种学名的误抄**，不是真属：
  - 有的连写了整个种名（Anaxparthenopejulis = 属+种）
  - 有的是目/科级学名（Collembola / Lyctidae）
  - 有的是真属名（Homidia / Pantala）

三步处理：
  1. **能反推出真属名的**（该属的种都有规范双名法）
     -> 用真属名替换，并合并到已有的同名真属
  2. **学名其实是物种学名的**（归一化后能匹配到某个 species）
     -> 该占位属与那个物种重复，删除占位属并把种挂到正确属
  3. **目/科级学名的占位属** -> 改为 order/family 阶元

用法：
    python tools/fix_placeholder_genera.py --report
    python tools/fix_placeholder_genera.py --apply
"""
import os
import sys
import sqlite3
import argparse
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8")

import ingest_engine as IE
import merge_duplicates as MD

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "db", "naturalist.db")

PLACEHOLDER = "[属] "

# 目/科级学名
ORDER_LATIN = {
    "collembola", "ephemeroptera", "mantodea", "orthoptera", "dermaptera",
    "thysanoptera", "hemiptera", "neuroptera", "coleoptera", "trichoptera",
    "lepidoptera", "hymenoptera", "diptera", "isoptera", "phasmatodea",
    "blattodea", "siphonaptera", "strepsiptera", "zygentoma",
}


def main():
    ap = argparse.ArgumentParser(description="清理占位属")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--report", action="store_true")
    args = ap.parse_args()

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=OFF")

    # 现有属名（归一化 -> 行）
    genus_by_norm = defaultdict(list)
    for r in conn.execute("SELECT id,name_zh,name_latin,rank FROM taxa "
                           "WHERE rank='genus'"):
        n = IE.normalize_latin(r["name_latin"])
        if n:
            genus_by_norm[n].append(r)

    # 物种学名（归一化 -> 行）
    species_by_norm = defaultdict(list)
    for r in conn.execute("SELECT id,name_zh,name_latin,genus_id FROM taxa "
                           "WHERE rank='species'"):
        n = IE.normalize_latin(r["name_latin"])
        if n:
            species_by_norm[n].append(r)

    # 属 -> 其下的种
    spp_by_genus = defaultdict(list)
    for r in conn.execute("SELECT id,name_zh,name_latin,genus_id FROM taxa "
                           "WHERE rank='species' AND genus_id IS NOT NULL"):
        spp_by_genus[r["genus_id"]].append(r)

    placeholders = [r for r in conn.execute(
        "SELECT id,name_zh,name_latin,rank FROM taxa "
        "WHERE name_zh LIKE ? ORDER BY id", (PLACEHOLDER + "%",))]

    print("=== 占位属统计 ===")
    print("  合计: %d" % len(placeholders))

    plan = []
    for g in placeholders:
        gid = g["id"]
        norm = IE.normalize_latin(g["name_latin"])
        spp = spp_by_genus.get(gid, [])
        action = None
        detail = ""

        # A) 该占位属的学名其实就是某个物种的学名 -> 重复
        if norm in species_by_norm:
            action = "dup_species"
            detail = "与物种 #%s 重复" % species_by_norm[norm][0]["id"]
        # B) 目/科级学名 -> 改阶元
        elif norm.lower() in ORDER_LATIN:
            action = "reclass"
            detail = "目级学名"
        # C) 能从属下的种反推出真属名
        else:
            names = set()
            ok = True
            for s in spp:
                parts = (s["name_latin"] or "").split()
                if len(parts) < 2 or not parts[0][:1].isupper():
                    ok = False
                    break
                names.add(parts[0])
            if ok and len(names) == 1:
                real = names.pop()
                if IE.normalize_latin(real) != norm:
                    if IE.normalize_latin(real) in genus_by_norm:
                        action = "merge_genus"
                        detail = "并入真属 %s" % real
                    else:
                        action = "rename"
                        detail = "改名 -> %s" % real
            else:
                action = "keep"
                detail = "无种或多种冲突"

        plan.append((g, action, detail))

    # 统计
    cnt = defaultdict(int)
    for g, a, d in plan:
        cnt[a] += 1
    print()
    for a in ("dup_species", "reclass", "merge_genus", "rename", "keep"):
        if cnt.get(a):
            print("  %-14s %d" % (a, cnt[a]))

    print()
    print("=== 明细（前 40 条）===")
    for g, a, d in plan[:40]:
        print("  #%-5s %-12s %-30s %s"
              % (g["id"], a, (g["name_latin"] or "")[:28], d))

    if not args.apply:
        print()
        print("(--report 模式，未写库)")
        conn.close()
        return 0

    # ---- 执行 ----
    stats = defaultdict(int)

    for g, action, detail in plan:
        gid = g["id"]

        if action == "dup_species":
            # 占位属与某个物种重复：把种挂到该物种的属上，删占位属
            sp = species_by_norm[IE.normalize_latin(g["name_latin"])][0]
            # 种的 genus 指向正确的属
            real_genus = ""
            parts = (sp["name_latin"] or "").split()
            if len(parts) >= 2:
                real_genus = parts[0]
            target = None
            for cand in genus_by_norm.get(IE.normalize_latin(real_genus), []):
                if not (cand["name_zh"] or "").startswith(PLACEHOLDER):
                    target = cand
                    break
            if target:
                conn.execute("UPDATE taxa SET genus_id=? WHERE genus_id=?",
                             (target["id"], gid))
                conn.execute(
                    """DELETE FROM genus_members WHERE genus_id=? AND species_id IN
                       (SELECT species_id FROM genus_members WHERE genus_id=?)""",
                    (target["id"], gid))
                conn.execute("UPDATE genus_members SET genus_id=? WHERE genus_id=?",
                             (target["id"], gid))
            conn.execute("DELETE FROM taxa WHERE id=?", (gid,))
            stats["dup_species"] += 1
            continue

        if action == "reclass":
            zh = g["name_latin"] + "目"
            # 该目级条目可能已存在（前面 rebuild_taxonomy 建过）
            clash = conn.execute(
                "SELECT id FROM taxa WHERE rank IN ('order','family') "
                "AND name_latin=? AND id<>?",
                (g["name_latin"], gid)).fetchone()
            if clash:
                # 合并到已有条目
                MD.migrate_characters(conn, gid, clash["id"])
                MD.migrate_images(conn, gid, clash["id"])
                MD.migrate_sources(conn, gid, clash["id"])
                MD.migrate_aliases(conn, gid, clash["id"])
                MD.migrate_species_keys(conn, gid, clash["id"])
                MD.migrate_merge_log(conn, gid, clash["id"])
                conn.execute("DELETE FROM taxa WHERE id=?", (gid,))
                stats["reclass_merged"] += 1
                continue
            conn.execute("UPDATE taxa SET rank='order', rank_level=2, "
                         "name_zh=?, name_latin=?, "
                         "updated_at=datetime('now') WHERE id=?",
                         (zh, g["name_latin"], gid))
            stats["reclass"] += 1
            continue

        if action == "merge_genus":
            real = detail.split()[-1]
            tgt = None
            for cand in genus_by_norm.get(IE.normalize_latin(real), []):
                if cand["id"] != gid:
                    tgt = cand
                    break
            if not tgt:
                stats["skipped"] += 1
                continue
            MD.migrate_characters(conn, gid, tgt["id"])
            MD.migrate_images(conn, gid, tgt["id"])
            MD.migrate_sources(conn, gid, tgt["id"])
            MD.migrate_aliases(conn, gid, tgt["id"])
            MD.migrate_species_keys(conn, gid, tgt["id"])
            MD.migrate_merge_log(conn, gid, tgt["id"])
            conn.execute("UPDATE taxa SET genus_id=? WHERE genus_id=?",
                         (tgt["id"], gid))
            conn.execute(
                """DELETE FROM genus_members WHERE genus_id=? AND species_id IN
                   (SELECT species_id FROM genus_members WHERE genus_id=?)""",
                (tgt["id"], gid))
            conn.execute("UPDATE genus_members SET genus_id=? WHERE genus_id=?",
                         (tgt["id"], gid))
            conn.execute("DELETE FROM taxa WHERE id=?", (gid,))
            stats["merge_genus"] += 1
            continue

        if action == "rename":
            real = detail.split("->")[-1].strip()
            clash = conn.execute(
                "SELECT id FROM taxa WHERE rank='genus' AND name_latin=? AND id<>?",
                (real, gid)).fetchone()
            if clash:
                stats["skipped"] += 1
                continue
            conn.execute("UPDATE taxa SET name_latin=?, name_zh=?, "
                         "updated_at=datetime('now') WHERE id=?",
                         (real, real + "属", gid))
            try:
                conn.execute(
                    """INSERT OR IGNORE INTO species_keys (key, taxon_id, kind, hits)
                       VALUES (?,?,'genus',1)""",
                    ("L:" + IE.normalize_latin(real), gid))
            except sqlite3.Error:
                pass
            stats["rename"] += 1
            continue

        stats["keep"] += 1

    conn.commit()

    print()
    print("=== 清理完成 ===")
    for k in ("dup_species", "reclass", "merge_genus", "rename", "keep", "skipped"):
        if stats.get(k):
            print("  %-14s %d" % (k, stats[k]))
    print()
    print("剩余占位属: %d" % conn.execute(
        "SELECT COUNT(*) FROM taxa WHERE name_zh LIKE ?",
        (PLACEHOLDER + "%",)).fetchone()[0])

    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
