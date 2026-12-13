"""
博物学家 · 属种关系清理
======================
属名修复之后，`genus_members` 里会留下两类脏数据：

  1. 旧假属上残留的关系
     物种已经迁到真属了，但旧假属条目上那条关系没删掉。
     结果：假属看起来还有成员，"同属"判定被污染。

  2. 一个种挂在多个属下
     迁移时如果旧关系没删，就会出现这种。

清理规则（保守，只删明确错的）：
  - 保留 (genus_id == taxa.genus_id) 那条 —— 这是权威归属
  - 删掉该种在其他属下的关系
  - 旧假属（name_zh 以 "[已合并到" 或 "[截断属]" 开头）上若已无成员，
    把条目标记为"空属"

用法
----
    python tools/clean_genus_members.py --report
    python tools/clean_genus_members.py --apply
"""
import os
import sys
import sqlite3
import argparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "db", "naturalist.db")

STALE_MARK = ("[已合并到", "[已并入", "[截断属]")


def main():
    ap = argparse.ArgumentParser(description="清理属种关系")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--report", action="store_true")
    args = ap.parse_args()

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=OFF")

    species = conn.execute(
        "SELECT id, genus_id, name_zh FROM taxa WHERE rank='species'").fetchall()

    # 每个种应该只挂在 taxa.genus_id 这一个属下
    del_rows = []
    for s in species:
        rows = conn.execute(
            "SELECT genus_id FROM genus_members WHERE species_id=?",
            (s["id"],)).fetchall()
        keep = s["genus_id"]
        for r in rows:
            if r["genus_id"] != keep:
                del_rows.append((r["genus_id"], s["id"], s["name_zh"]))

    # 缺失的权威关系（taxa.genus_id 指向的属里没这个种）
    add_rows = []
    for s in species:
        if not s["genus_id"]:
            continue
        exists = conn.execute(
            "SELECT 1 FROM genus_members WHERE genus_id=? AND species_id=?",
            (s["genus_id"], s["id"])).fetchone()
        if not exists:
            add_rows.append((s["genus_id"], s["id"], s["name_zh"]))

    print("=== 属种关系清理报告 ===")
    print("  多余关系(该删): %d" % len(del_rows))
    print("  缺失关系(该补): %d" % len(add_rows))

    # 旧假属统计
    # 注意：新建的真属条目中文名是 "[属]拉丁名"，那是**正常的真属**，
    # 不能当成假属。只有 "[已合并到...]" / "[已并入...]" 才是旧假属。
    stale = conn.execute("""
        SELECT gm.genus_id, t.name_latin, t.name_zh, COUNT(*) n
          FROM genus_members gm JOIN taxa t ON t.id = gm.genus_id
         GROUP BY gm.genus_id""").fetchall()
    old_with_members = []
    for r in stale:
        row = conn.execute("SELECT name_zh FROM taxa WHERE id=?",
                           (r["genus_id"],)).fetchone()
        zh = (row["name_zh"] or "") if row else ""
        if zh.startswith(("[已合并到", "[已并入", "[截断属]")):
            old_with_members.append((r, zh))

    print("  旧假属(仍有成员): %d" % len(old_with_members))
    for r, zh in old_with_members[:12]:
        print("     #%-5s %-20s %-18s %d条"
              % (r["genus_id"], r["name_latin"][:20], zh[:16], r["n"]))

    if not args.apply:
        print()
        print("(--report 模式，未写库。加 --apply 执行)")
        conn.close()
        return 0

    n_del = 0
    for gid, sid, zh in del_rows:
        n_del += conn.execute(
            "DELETE FROM genus_members WHERE genus_id=? AND species_id=?",
            (gid, sid)).rowcount
    n_add = 0
    for gid, sid, zh in add_rows:
        try:
            conn.execute(
                "INSERT OR IGNORE INTO genus_members (genus_id, species_id) "
                "VALUES (?,?)", (gid, sid))
            n_add += 1
        except sqlite3.Error:
            pass
    conn.commit()

    # 空掉的旧假属：标记一下，免得在属列表里占位
    n_mark = 0
    for r, zh in old_with_members:
        left = conn.execute(
            "SELECT COUNT(*) FROM genus_members WHERE genus_id=?",
            (r["genus_id"],)).fetchone()[0]
        if left == 0:
            # 保留"并入哪个属"的信息
            target = zh
            for pre in ("[已合并到", "[已并入"):
                if zh.startswith(pre):
                    target = zh[len(pre):].rstrip("]")
                    break
            conn.execute(
                "UPDATE taxa SET name_zh=?, updated_at=datetime('now') "
                "WHERE id=?", ("[已并入%s]" % target, r["genus_id"]))
            n_mark += 1
    conn.commit()

    print()
    print("=== 清理完成 ===")
    print("  删除多余关系: %d" % n_del)
    print("  补齐缺失关系: %d" % n_add)
    print("  标记空旧属:   %d" % n_mark)

    tot = conn.execute(
        "SELECT COUNT(*) FROM taxa WHERE rank='species'").fetchone()[0]
    with_sib = 0
    for r in conn.execute(
            "SELECT id, genus_id FROM taxa WHERE rank='species'"):
        if r["genus_id"] and conn.execute(
                "SELECT COUNT(*) FROM genus_members WHERE genus_id=? AND "
                "species_id<>?", (r["genus_id"], r["id"])).fetchone()[0]:
            with_sib += 1
    print("  有同属兄弟的物种: %d / %d (%.1f%%)"
          % (with_sib, tot, 100.0 * with_sib / max(tot, 1)))
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
