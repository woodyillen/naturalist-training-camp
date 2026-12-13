"""
博物学家 · 重复物种合并
=======================
把"同一部图鉴被多次摄取"产生的重复物种条目合并成一条。

背景
----
《王家园昆虫》被摄取了 4 次（见 import_log id=1..4）。旧流程
（process_book.py）直接建 taxa、不注册 species_keys，于是同一种
被建了两条：

    #10    碧伟蜓   Anaxparthenopejulis     <- 旧，有 species_keys
    #1915  碧伟蜓   Anax parthenope julis   <- 新，无 species_keys

两条的归一化 key 完全相同（normalize_latin 会去掉所有空白），
所以它们在 cross-book 语义上就是同一个物种。

做法
----
  1. 按归一化学名（或中文名）把 species 分组，找出 size>1 的组
  2. 组内选"主条目"：
       - 优先有 species_keys 的（避免打断跨书引用）
       - 其次特征/图片/来源最多的
       - 再其次 id 最小的（稳定）
  3. 把副条目的 characters / images / taxon_sources / latin_aliases
     迁移到主条目，去重（受 ux_* 唯一索引约束）
  4. 主条目的元数据取"字段级最全"：某个字段只有副条目有值就用副的
  5. 学名取更规范的那个（含空格的规范双名法优先）
  6. 写 synonyms 记录"别名"关系，保留来源可追溯
  7. 写 merge_log 留痕
  8. 删除副条目

用法
----
    python tools/merge_duplicates.py --report    # 只看报告
    python tools/merge_duplicates.py --apply     # 执行合并
    python tools/merge_duplicates.py --apply --dry-run
"""
import os
import re
import sys
import json
import sqlite3
import argparse
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8")

import ingest_engine as IE

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "db", "naturalist.db")

# 学名字段：非空且更长的优先（"Anax parthenope julis" > "Anaxparthenopejulis"）
# 但要用"规范度"打分，不能只比长度。
MERGE_FIELDS = [
    "name_zh", "name_en", "authority", "distribution_cn",
    "distribution_global", "habitat", "season", "body_length",
    "host_plants", "rarity", "red_list", "introduced", "notes",
    "raw_description",
]

# 学名规范度打分
GENUS_OK = re.compile(r"^[A-Z][a-z]{2,}$")


def latin_quality(name):
    """
    学名规范度打分，越高越规范。

    - 含空格且是双名法     -> 高
    - 首字母大写（属名规范）-> 高
    - 长度适中             -> 略高
    """
    s = (name or "").strip()
    if not s:
        return -1
    q = 0
    parts = s.split()
    if len(parts) >= 2:
        q += 100                      # 双名法
        if GENUS_OK.match(parts[0]):
            q += 40                   # 属名首字母大写
        if all(p.islower() for p in parts[1:]):
            q += 10                   # 种加词小写
    else:
        if GENUS_OK.match(s):
            q += 30
    if " " not in s:
        q -= 25                       # 连写要扣分
    return q


def group_key(row):
    """物种分组键：优先归一化学名，退化用归一化中文名。"""
    lat = IE.normalize_latin(row["name_latin"])
    if lat:
        return "L:" + lat
    zh = IE.normalize_zh(row["name_zh"])
    if zh:
        return "Z:" + zh
    return "I:%s" % row["id"]


def pick_primary(rows, conn):
    """
    从组内挑主条目。

    优先级：species_keys 引用数 -> 特征数 -> 图片数 -> 来源数 -> id 小
    """
    def score(r):
        nkey = conn.execute("SELECT COUNT(*) FROM species_keys WHERE taxon_id=?",
                            (r["id"],)).fetchone()[0]
        nchar = conn.execute("SELECT COUNT(*) FROM characters WHERE taxon_id=?",
                             (r["id"],)).fetchone()[0]
        nimg = conn.execute("SELECT COUNT(*) FROM images WHERE taxon_id=?",
                             (r["id"],)).fetchone()[0]
        nsrc = conn.execute("SELECT COUNT(*) FROM taxon_sources WHERE taxon_id=?",
                            (r["id"],)).fetchone()[0]
        # 有 key 的优先，但只在差距不大时；特征多的也重要
        return (nkey > 0, nchar, nimg, nsrc, -r["id"])

    return max(rows, key=score)


def merge_metadata(conn, primary_id, others):
    """字段级合并：主条目该字段为空时，用副条目的值补上。"""
    changed = {}
    for f in MERGE_FIELDS:
        cur = conn.execute("SELECT %s FROM taxa WHERE id=?" % f,
                           (primary_id,)).fetchone()[0]
        if cur not in (None, ""):
            continue
        for o in others:
            v = conn.execute("SELECT %s FROM taxa WHERE id=?" % f,
                             (o["id"],)).fetchone()[0]
            if v not in (None, ""):
                conn.execute("UPDATE taxa SET %s=? WHERE id=?" % f,
                             (v, primary_id))
                changed[f] = (o["id"], v)
                break
    return changed


def migrate_characters(conn, src_id, dst_id):
    """
    迁移特征，按 (taxon_id, char_text) 去重。

    同文本时不是简单丢弃，而是把副条目这条的"更全"的字段
    （测量值/权重/极性/部位/区分对象/图号）补到保留的那条上，
    避免特征信息在合并中丢失。
    同时把 character_sources 改指向保留的特征行，
    否则删除副行会留下外键孤儿。
    """
    moved = skipped = 0
    rows = conn.execute("SELECT * FROM characters WHERE taxon_id=?",
                        (src_id,)).fetchall()
    # 副条目的字段要往主条目上补的列（取第一个非空）
    ENRICH = ["body_part", "polarity", "weight", "measurable", "measurement",
              "distinguishes_from", "figure_ref", "page_ref", "verified"]
    for c in rows:
        dup = conn.execute(
            "SELECT * FROM characters WHERE taxon_id=? AND char_text=?",
            (dst_id, c["char_text"])).fetchone()
        if dup:
            # 同文本：把副条目里有而主条目没有的字段补上
            sets, vals = [], []
            for f in ENRICH:
                v = c[f]
                if v in (None, ""):
                    continue
                if dup[f] in (None, "") or (f == "verified" and not dup[f]):
                    sets.append("%s=?" % f)
                    vals.append(v)
            if sets:
                try:
                    conn.execute("UPDATE characters SET %s WHERE id=?"
                                 % ", ".join(sets), vals + [dup["id"]])
                except sqlite3.Error:
                    pass
            # 把来源改指向保留的行；冲突则删副来源
            for cs in conn.execute("SELECT * FROM character_sources "
                                   "WHERE character_id=?", (c["id"],)).fetchall():
                exists = conn.execute(
                    """SELECT id FROM character_sources
                       WHERE character_id=? AND book_id IS ?
                         AND page_no IS ?""",
                    (dup["id"], cs["book_id"], cs["page_no"])).fetchone()
                if exists:
                    conn.execute("DELETE FROM character_sources WHERE id=?",
                                 (cs["id"],))
                else:
                    conn.execute("UPDATE character_sources SET character_id=? "
                                 "WHERE id=?", (dup["id"], cs["id"]))
            conn.execute("DELETE FROM characters WHERE id=?", (c["id"],))
            skipped += 1
            continue
        conn.execute("UPDATE characters SET taxon_id=? WHERE id=?",
                     (dst_id, c["id"]))
        moved += 1
    return moved, skipped


def migrate_genus_members(conn, src_id, dst_id):
    """
    迁移属-种归属关系 genus_members(genus_id, species_id)。

    副条目若是某个属的成员，主条目也要成为该属的成员。
    该表没有 id 列，用 (genus_id, species_id) 定位。
    """
    rows = conn.execute("SELECT * FROM genus_members WHERE species_id=?",
                        (src_id,)).fetchall()
    moved = skipped = 0
    for g in rows:
        gid = g["genus_id"]
        exists = conn.execute(
            "SELECT 1 FROM genus_members WHERE genus_id=? AND species_id=?",
            (gid, dst_id)).fetchone()
        if exists:
            conn.execute("DELETE FROM genus_members WHERE genus_id=? AND species_id=?",
                         (gid, src_id))
            skipped += 1
            continue
        conn.execute("UPDATE genus_members SET species_id=? WHERE genus_id=? "
                     "AND species_id=?", (dst_id, gid, src_id))
        moved += 1
    return moved, skipped


def migrate_images(conn, src_id, dst_id):
    """迁移图片。"""
    rows = conn.execute("SELECT * FROM images WHERE taxon_id=?", (src_id,)).fetchall()
    moved = 0
    for im in rows:
        conn.execute("UPDATE images SET taxon_id=? WHERE id=?",
                     (dst_id, im["id"]))
        moved += 1
    return moved


def migrate_sources(conn, src_id, dst_id):
    """迁移 taxon_sources，按唯一索引 (taxon_id,book_id,page_no,fig_no) 去重。"""
    rows = conn.execute("SELECT * FROM taxon_sources WHERE taxon_id=?",
                        (src_id,)).fetchall()
    moved = skipped = 0
    for s in rows:
        dup = conn.execute(
            """SELECT id FROM taxon_sources
               WHERE taxon_id=? AND book_id IS ? AND page_no IS ?
                 AND fig_no IS ?""",
            (dst_id, s["book_id"], s["page_no"], s["fig_no"])).fetchone()
        if dup:
            conn.execute("DELETE FROM taxon_sources WHERE id=?", (s["id"],))
            skipped += 1
            continue
        conn.execute("UPDATE taxon_sources SET taxon_id=? WHERE id=?",
                     (dst_id, s["id"]))
        moved += 1
    return moved, skipped


def migrate_aliases(conn, src_id, dst_id):
    """迁移 latin_aliases，按唯一索引 (taxon_id, alias) 去重。"""
    rows = conn.execute("SELECT * FROM latin_aliases WHERE taxon_id=?",
                        (src_id,)).fetchall()
    moved = skipped = 0
    for a in rows:
        dup = conn.execute(
            "SELECT id FROM latin_aliases WHERE taxon_id=? AND alias=?",
            (dst_id, a["alias"])).fetchone()
        if dup:
            conn.execute("DELETE FROM latin_aliases WHERE id=?", (a["id"],))
            skipped += 1
            continue
        conn.execute("UPDATE latin_aliases SET taxon_id=? WHERE id=?",
                     (dst_id, a["id"]))
        moved += 1
    return moved, skipped


def migrate_species_keys(conn, src_id, dst_id):
    """把副条目的 species_keys 改指向主条目（key 唯一，冲突则删副的）。"""
    rows = conn.execute("SELECT * FROM species_keys WHERE taxon_id=?",
                        (src_id,)).fetchall()
    moved = skipped = 0
    for k in rows:
        conflict = conn.execute(
            "SELECT taxon_id FROM species_keys WHERE key=? AND taxon_id<>?",
            (k["key"], dst_id)).fetchone()
        if conflict:
            # key 已属于主条目，删副的并把 hits 累加过去
            conn.execute(
                """UPDATE species_keys SET hits=hits+?, updated_at=datetime('now')
                   WHERE key=?""", (k["hits"], k["key"]))
            conn.execute("DELETE FROM species_keys WHERE id=?", (k["id"],))
            skipped += 1
            continue
        conn.execute("UPDATE species_keys SET taxon_id=? WHERE id=?",
                     (dst_id, k["id"]))
        moved += 1
    return moved, skipped


def migrate_merge_log(conn, src_id, dst_id):
    """把副条目在 merge_log 里的记录改指向主条目。"""
    n = conn.execute("UPDATE merge_log SET target_taxon_id=? WHERE target_taxon_id=?",
                     (dst_id, src_id)).rowcount
    return n


def record_synonym(conn, dst_id, src_row, alias):
    """把被删条目的中文名/学名记为 synonym，保留可追溯性。"""
    zh = src_row["name_zh"]
    lat = src_row["name_latin"]
    if not zh and not lat:
        return
    try:
        conn.execute(
            """INSERT INTO synonyms (taxon_id, name, name_latin, source, note)
               VALUES (?,?,?,'merge',?)""",
            (dst_id, zh, lat, "合并自 #%s" % src_row["id"]))
    except sqlite3.Error:
        pass


def main():
    ap = argparse.ArgumentParser(description="合并重复物种条目")
    ap.add_argument("--apply", action="store_true", help="写回数据库")
    ap.add_argument("--report", action="store_true", help="只看报告")
    ap.add_argument("--dry-run", action="store_true", help="执行但回滚")
    args = ap.parse_args()

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=OFF")

    # ---- 分组 ----
    rows = conn.execute(
        "SELECT id,name_zh,name_latin,genus_id,parent_id FROM taxa "
        "WHERE rank='species' ORDER BY id").fetchall()
    groups = defaultdict(list)
    for r in rows:
        groups[group_key(r)].append(r)
    dups = {k: v for k, v in groups.items() if len(v) > 1}

    print("species 总数: %d" % len(rows))
    print("重复组: %d  (多余条目 %d)"
          % (len(dups), sum(len(v) - 1 for v in dups.values())))

    sizes = defaultdict(int)
    for v in dups.values():
        sizes[len(v)] += 1
    if sizes:
        print("  组大小分布: %s"
              % ", ".join("%d条x%d组" % (k, sizes[k]) for k in sorted(sizes)))

    # 中文名不一致的组（合并后需注意）
    zh_mismatch = sum(1 for v in dups.values()
                      if len(set(x["name_zh"] for x in v if x["name_zh"])) > 1)
    print("  组内中文名不一致的: %d 组" % zh_mismatch)

    if not dups:
        conn.close()
        print("无需合并。")
        return 0

    # ---- 预估 ----
    plan = []
    for key, grp in dups.items():
        primary = pick_primary(grp, conn)
        others = [r for r in grp if r["id"] != primary["id"]]
        plan.append((key, primary, others))

    print()
    print("=== 合并计划（前 12 组）===")
    for key, primary, others in plan[:12]:
        print("组 %s" % key)
        print("  主: #%-5s %-14s %-26s (key=%s)"
              % (primary["id"], primary["name_zh"], primary["name_latin"],
                 conn.execute("SELECT COUNT(*) FROM species_keys WHERE taxon_id=?",
                              (primary["id"],)).fetchone()[0]))
        for o in others:
            print("  并: #%-5s %-14s %-26s (key=%s)"
                  % (o["id"], o["name_zh"], o["name_latin"],
                     conn.execute("SELECT COUNT(*) FROM species_keys WHERE taxon_id=?",
                                  (o["id"],)).fetchone()[0]))

    if not args.apply:
        print()
        print("（--report 模式，未写库。加 --apply 执行）")
        conn.close()
        return 0

    # ---- 执行 ----
    stats = {"groups": 0, "removed": 0, "chars": 0, "chars_dup": 0,
             "images": 0, "srcs": 0, "srcs_dup": 0,
             "aliases": 0, "aliases_dup": 0, "keys": 0, "keys_dup": 0,
             "mlogs": 0, "synonyms": 0, "latin_upgraded": 0,
             "genus_members": 0, "genus_members_dup": 0}

    for key, primary, others in plan:
        pid = primary["id"]
        # 1) 先把副条目的子表数据迁到主条目
        for o in others:
            oid = o["id"]
            m, d = migrate_characters(conn, oid, pid)
            stats["chars"] += m
            stats["chars_dup"] += d
            m, d = migrate_genus_members(conn, oid, pid)
            stats["genus_members"] += m
            stats["genus_members_dup"] += d
            stats["images"] += migrate_images(conn, oid, pid)
            m, d = migrate_sources(conn, oid, pid)
            stats["srcs"] += m
            stats["srcs_dup"] += d
            m, d = migrate_aliases(conn, oid, pid)
            stats["aliases"] += m
            stats["aliases_dup"] += d
            m, d = migrate_species_keys(conn, oid, pid)
            stats["keys"] += m
            stats["keys_dup"] += d
            stats["mlogs"] += migrate_merge_log(conn, oid, pid)
            record_synonym(conn, pid, o, o["name_latin"])

        # 2) 元数据补全（主条目空字段用副条目的值填）
        merge_metadata(conn, pid, others)

        # 3) 记住副条目的学名（副条目马上要删，先存下来）
        other_latins = [o["name_latin"] for o in others if o["name_latin"]]

        # 4) 删除副条目 —— 必须在学名升级之前，
        #    否则唯一索引 idx_taxa_uniq 会因副条目仍在而冲突
        for o in others:
            conn.execute("DELETE FROM taxa WHERE id=?", (o["id"],))
            stats["removed"] += 1
        stats["groups"] += 1

        # 5) 学名升级：副条目已删除，此时改名不会再撞唯一索引
        best_latin = primary["name_latin"]
        for lat in other_latins:
            if latin_quality(lat) > latin_quality(best_latin):
                best_latin = lat
        if best_latin and best_latin != primary["name_latin"]:
            try:
                conn.execute("UPDATE taxa SET name_latin=?, "
                             "updated_at=datetime('now') WHERE id=?",
                             (best_latin, pid))
                stats["latin_upgraded"] += 1
            except sqlite3.Error as e:
                print("  学名升级失败 #%s: %s" % (pid, e))

    if args.dry_run:
        conn.rollback()
        print("(--dry-run，已回滚)")
        conn.close()
        return 0

    conn.commit()

    print()
    print("=== 合并完成 ===")
    print("  合并组数:      %d" % stats["groups"])
    print("  删除条目:      %d" % stats["removed"])
    print("  学名升级:      %d" % stats["latin_upgraded"])
    print("  迁移特征:      %d (同文本合并 %d)" % (stats["chars"], stats["chars_dup"]))
    print("  迁移属种关系:  %d (去重 %d)" % (stats["genus_members"], stats["genus_members_dup"]))
    print("  迁移图片:      %d" % stats["images"])
    print("  迁移来源:      %d (同源去重 %d)" % (stats["srcs"], stats["srcs_dup"]))
    print("  迁移别名:      %d (同别名去重 %d)" % (stats["aliases"], stats["aliases_dup"]))
    print("  迁移 key:      %d (合并 hits %d)" % (stats["keys"], stats["keys_dup"]))
    print("  修正 merge_log:%d" % stats["mlogs"])

    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
