"""
博物学家 · 空壳条目清理
=======================
少数条目只剩一个残缺的学名，中文名为空，特征和图片也没有 ——
它们是解析时抓错行留下的空壳。

典型：
    #2253  name_zh=""  name_latin="Bembidion"
           （真身是 #464 半点锥须步甲 Bembidion semipunctatum）
    #3216  name_zh=""  name_latin="Pach yneuronconcolor"
           （真身是 #3218 榆跳象小蜂 Quadrastichus sp.）

处置：
  1. 中文名为空 且 无图片 的条目 -> 认定为空壳
  2. 找它的真身：
     a. 同页同图的另一个条目
     b. 学名是另一个条目的前缀（"Bembidion" 是
        "Bembidion semipunctatum" 的前缀）
     c. 人工核对表 VERIFIED_MERGE
  3. 把特征/图片/来源迁到真身，空壳条目删除
  4. 真身找不到的 -> 中文名置空并标注待补（不删，保留溯源）

用法
----
    python tools/clean_stubs.py --report
    python tools/clean_stubs.py --apply
"""
import os
import re
import sys
import sqlite3
import argparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8")

import merge_duplicates as MD

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "db", "naturalist.db")

# 人工核对过的归并关系（已回原书确认）
VERIFIED_MERGE = {
    2253: 464,     # Bembidion -> 半点锥须步甲
    3216: 3218,    # Pach yneuronconcolor -> 榆跳象小蜂
}


def norm(s):
    return re.sub(r"[^A-Za-z]", "", s or "").lower()


def main():
    ap = argparse.ArgumentParser(description="清理空壳条目")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--report", action="store_true")
    args = ap.parse_args()

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=OFF")

    # 空壳：中文名为空 或 没有图片，且学名残缺
    stubs = conn.execute(
        """SELECT t.id, t.name_zh, t.name_latin, t.authority
             FROM taxa t
            WHERE t.rank='species'
              AND (t.name_zh IS NULL OR t.name_zh='' OR
                   t.name_zh LIKE '[%')
              AND NOT EXISTS (SELECT 1 FROM images i WHERE i.taxon_id=t.id)
        """).fetchall()

    print("=== 空壳条目报告 ===")
    print("候选空壳: %d" % len(stubs))

    # 所有 species 建索引，用来找真身
    allsp = conn.execute(
        "SELECT id,name_zh,name_latin,authority FROM taxa "
        "WHERE rank='species'").fetchall()

    plan = []
    for s in stubs:
        sid = s["id"]
        target = VERIFIED_MERGE.get(sid)
        why = "人工核对"
        if not target:
            sn = norm(s["name_latin"])
            # 学名是某个条目前缀 -> 那是真身
            for c in allsp:
                if c["id"] == sid:
                    continue
                cn = norm(c["name_latin"])
                if cn and sn and cn.startswith(sn) and len(cn) > len(sn):
                    target = c["id"]
                    why = "学名前缀匹配"
                    break
        plan.append((s, target, why))
        if target:
            t = conn.execute("SELECT name_zh,name_latin FROM taxa WHERE id=?",
                             (target,)).fetchone()
            print("  #%-5s %-22s -> #%-5s %-16s %-24s (%s)"
                  % (sid, (s["name_latin"] or "")[:22], target,
                     (t["name_zh"] or "")[:14], (t["name_latin"] or "")[:22], why))
        else:
            print("  #%-5s %-22s -> (找不到真身，置空待补)"
                  % (sid, (s["name_latin"] or "")[:22]))

    if not args.apply:
        print()
        print("(--report 模式，未写库。加 --apply 执行)")
        conn.close()
        return 0

    stats = {"merged": 0, "chars": 0, "images": 0, "srcs": 0, "blank": 0,
             "deleted": 0}
    for s, target, why in plan:
        sid = s["id"]
        if not target:
            conn.execute(
                "UPDATE taxa SET name_zh='', notes=?, "
                "updated_at=datetime('now') WHERE id=?",
                ("待补中文名（学名残缺：%s）" % (s["name_latin"] or ""), sid))
            stats["blank"] += 1
            continue
        m, d = MD.migrate_characters(conn, sid, target)
        stats["chars"] += m
        stats["images"] += MD.migrate_images(conn, sid, target)
        m, d = MD.migrate_sources(conn, sid, target)
        stats["srcs"] += m
        MD.migrate_aliases(conn, sid, target)
        MD.migrate_genus_members(conn, sid, target)
        MD.migrate_species_keys(conn, sid, target)
        MD.migrate_merge_log(conn, sid, target)
        try:
            conn.execute(
                """INSERT OR IGNORE INTO synonyms
                   (taxon_id, name, name_latin, source, note)
                   VALUES (?,?,?,'stub_merge',?)""",
                (target, s["name_zh"] or "", s["name_latin"] or "",
                 "空壳条目 #%d 并入（%s）" % (sid, why)))
        except sqlite3.Error:
            pass
        # 删除空壳
        conn.execute("DELETE FROM taxa WHERE id=?", (sid,))
        stats["deleted"] += 1
        stats["merged"] += 1

    conn.commit()

    print()
    print("=== 清理完成 ===")
    print("  归并空壳:   %d" % stats["merged"])
    print("  删除条目:   %d" % stats["deleted"])
    print("  迁移特征:   %d" % stats["chars"])
    print("  迁移图片:   %d" % stats["images"])
    print("  迁移来源:   %d" % stats["srcs"])
    print("  置空待补:   %d" % stats["blank"])

    empty = conn.execute(
        "SELECT COUNT(*) FROM taxa WHERE rank='species' AND "
        "(name_zh IS NULL OR name_zh='')").fetchone()[0]
    print("  剩余空中文名 species: %d" % empty)
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
