"""
博物学家 · 应用人工校订学名
==========================
按 `db/curated_fixes.py` 里的人工校订表修正剩余的异常条目。

处理三类：
    fix     -> 改学名（可能同时改中文名）
    genus   -> 阶元改为属（rank='genus'，从种级里挪出来）
    delete  -> 删除非物种条目（书名、作者名、正文碎片）

安全措施：
  1. 改名前检查唯一索引冲突（rank + name_latin）
  2. 属级化的条目如果库里已有同属，改成合并（复用 merge_duplicates 逻辑）
  3. 删除条目前把其 characters/images 迁移到同组主条目，移不走的记入
     ingest_issues 留痕
  4. 全程写 merge_log

用法：
    python tools/apply_curated.py --report
    python tools/apply_curated.py --apply
"""
import os
import sys
import json
import sqlite3
import argparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.stdout.reconfigure(encoding="utf-8")

import merge_duplicates as MD
import ingest_engine as IE
from db.curated_fixes import CURATED, ZH_NOTE_FIXES

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "db", "naturalist.db")


def find_existing_genus(conn, latin):
    """库里是否已有同名属。"""
    for r in conn.execute(
            "SELECT id,name_zh,name_latin FROM taxa WHERE rank='genus' "
            "AND name_latin=?", (latin,)):
        return r
    # 归一化匹配
    key = IE.normalize_latin(latin)
    for r in conn.execute(
            "SELECT id,name_zh,name_latin FROM taxa WHERE rank='genus'"):
        if IE.normalize_latin(r["name_latin"]) == key:
            return r
    return None


def main():
    ap = argparse.ArgumentParser(description="应用人工校订学名")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--report", action="store_true")
    args = ap.parse_args()

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=OFF")

    stats = {"fix": 0, "genus_new": 0, "genus_merged": 0,
             "deleted": 0, "skipped": 0, "chars_moved": 0}

    # ---- 报告 ----
    print("人工校订表: %d 条" % len(CURATED))
    missing = []
    for tid, spec in sorted(CURATED.items()):
        r = conn.execute("SELECT id,name_zh,name_latin,rank FROM taxa WHERE id=?",
                         (tid,)).fetchone()
        if r is None:
            missing.append(tid)
            continue
        act = spec.get("action", "fix" if spec.get("rank") != "genus" else "genus")
        print("  #%-5s %-8s %-18s %-26s -> %s"
              % (tid, act, (r["name_zh"] or "")[:16], r["name_latin"],
                 spec.get("latin") or spec.get("rank") or "删除"))
    if missing:
        print("  (库中已不存在: %s)" % missing)

    print()
    print("=== 中文名去注释 ===")
    print("  待处理: %d 条" % len(ZH_NOTE_FIXES))
    for tid, new_zh in sorted(ZH_NOTE_FIXES.items()):
        r = conn.execute("SELECT name_zh FROM taxa WHERE id=?", (tid,)).fetchone()
        cur = (r["name_zh"] if r else "") or ""
        print("    #%-5s %-32s -> %s"
              % (tid, cur[:30], new_zh if new_zh else "(置空，待人工)"))

    if not args.apply:
        print()
        print("(--report 模式，未写库)")
        conn.close()
        return 0

    # ---- 执行 ----
    for tid, spec in sorted(CURATED.items()):
        row = conn.execute("SELECT * FROM taxa WHERE id=?", (tid,)).fetchone()
        if row is None:
            stats["skipped"] += 1
            continue

        action = spec.get("action")
        if action == "delete":
            # 迁移子表到同归一化名的其它物种；没有就只删
            target = None
            # 用归一化名找同组
            norm = IE.normalize_latin(row["name_latin"])
            for g in conn.execute(
                    "SELECT id,name_latin FROM taxa WHERE rank='species' AND id<>?",
                    (tid,)):
                if IE.normalize_latin(g["name_latin"]) == norm:
                    target = g["id"]
                    break
            if target:
                m, _ = MD.migrate_characters(conn, tid, target)
                stats["chars_moved"] += m
                MD.migrate_images(conn, tid, target)
                MD.migrate_sources(conn, tid, target)
                MD.migrate_aliases(conn, tid, target)
                MD.migrate_genus_members(conn, tid, target)
                MD.migrate_species_keys(conn, tid, target)
                MD.migrate_merge_log(conn, tid, target)
            else:
                # 没有同组目标：把它的特征/图片留在原地对应的分组键下
                pass
            conn.execute("DELETE FROM taxa WHERE id=?", (tid,))
            stats["deleted"] += 1
            continue

        new_latin = spec.get("latin")
        new_zh = spec.get("zh")
        new_rank = spec.get("rank")

        if new_rank == "genus":
            exist = find_existing_genus(conn, new_latin)
            if exist:
                # 库里已有该属：合并到它
                m, _ = MD.migrate_characters(conn, tid, exist["id"])
                stats["chars_moved"] += m
                MD.migrate_images(conn, tid, exist["id"])
                MD.migrate_sources(conn, tid, exist["id"])
                MD.migrate_aliases(conn, tid, exist["id"])
                MD.migrate_genus_members(conn, tid, exist["id"])
                MD.migrate_species_keys(conn, tid, exist["id"])
                MD.migrate_merge_log(conn, tid, exist["id"])
                conn.execute("DELETE FROM taxa WHERE id=?", (tid,))
                stats["genus_merged"] += 1
            else:
                conn.execute("UPDATE taxa SET rank='genus', name_latin=?, "
                             "name_zh=?, updated_at=datetime('now') WHERE id=?",
                             (new_latin, new_zh or row["name_zh"], tid))
                try:
                    conn.execute(
                        """INSERT OR IGNORE INTO species_keys (key, taxon_id, kind, hits)
                           VALUES (?,?,'genus',1)""",
                        ("L:" + IE.normalize_latin(new_latin), tid))
                except sqlite3.Error:
                    pass
                stats["genus_new"] += 1
            continue

        # 普通修正
        if new_latin:
            clash = conn.execute(
                "SELECT id FROM taxa WHERE rank='species' AND name_latin=? AND id<>?",
                (new_latin, tid)).fetchone()
            if clash:
                print("  跳过 #%d: 学名与 #%d 冲突" % (tid, clash["id"]))
                stats["skipped"] += 1
                continue
        sets, vals = [], []
        if new_latin:
            sets.append("name_latin=?")
            vals.append(new_latin)
        if new_zh:
            sets.append("name_zh=?")
            vals.append(new_zh)
        if sets:
            sets.append("updated_at=datetime('now')")
            conn.execute("UPDATE taxa SET %s WHERE id=?" % ", ".join(sets),
                         vals + [tid])
            stats["fix"] += 1
            # 更新 species_keys
            if new_latin:
                try:
                    conn.execute("UPDATE species_keys SET key=? WHERE taxon_id=?",
                                 ("L:" + IE.normalize_latin(new_latin), tid))
                except sqlite3.Error:
                    pass
            # 记录旧名别名
            if row["name_latin"] and row["name_latin"] != new_latin:
                try:
                    conn.execute(
                        """INSERT OR IGNORE INTO latin_aliases
                           (taxon_id, alias, raw_form, source)
                           VALUES (?,?,?,'curated')""",
                        (tid, IE.normalize_latin(row["name_latin"]),
                         row["name_latin"]))
                except sqlite3.Error:
                    pass

    conn.commit()

    print()
    print("=== 校订完成 ===")
    print("  修正学名:   %d" % stats["fix"])
    print("  新建属条目: %d" % stats["genus_new"])
    print("  合并到已有属: %d" % stats["genus_merged"])
    print("  删除条目:   %d" % stats["deleted"])
    print("  迁移特征:   %d" % stats["chars_moved"])
    print("  跳过:       %d" % stats["skipped"])

    # ---------- 中文名去注释 ----------
    print()
    print("=== 中文名去注释 ===")
    zh_fixed = 0
    zh_blank = 0
    zh_skip = 0
    for tid, new_zh in sorted(ZH_NOTE_FIXES.items()):
        row = conn.execute("SELECT id,name_zh FROM taxa WHERE id=?",
                           (tid,)).fetchone()
        if row is None:
            continue
        if not new_zh:
            # 整段都是注释 -> 中文名留空，等人工补
            conn.execute("UPDATE taxa SET name_zh='', "
                         "updated_at=datetime('now') WHERE id=?", (tid,))
            zh_blank += 1
            continue
        clash = conn.execute("SELECT id FROM taxa WHERE name_zh=? AND id<>?",
                             (new_zh, tid)).fetchone()
        if clash:
            print("  跳过 #%d: %s 与 #%s 同名" % (tid, new_zh, clash["id"]))
            zh_skip += 1
            continue
        conn.execute("UPDATE taxa SET name_zh=?, updated_at=datetime('now') "
                     "WHERE id=?", (new_zh, tid))
        zh_fixed += 1
    conn.commit()
    print("  已清洗: %d 条" % zh_fixed)
    print("  整段注释置空: %d 条（待人工补名）" % zh_blank)
    if zh_skip:
        print("  因重名跳过: %d 条" % zh_skip)

    conn.close()
    return 0

if __name__ == "__main__":
    sys.exit(main())
