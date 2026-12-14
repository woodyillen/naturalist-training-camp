"""
博物学家 · 中文名重复条目合并
=============================
《王家园昆虫》的同一物种在库里可能建成两条：

    #1637  东北巾夜蛾  Dysgonia mandshuriana   auth=Staudinger,1892  0特征 1图  p29
    #3090  东北巾夜蛾  Lysgonia mandschuriana  auth=Staudinger,1892  5特征 0图  p441

原因：早期一次摄取只做了"图片索引"（图鉴前面的彩色图版页），
后期一次摄取做了"正文摄取"，两者各自建了 taxa，
而归一化学名因 OCR 连写差异（`Dysgonia mandshuriana` vs
`Lysgonia mandschuriana`）没有被 merge_duplicates 的分组键捕获。

特征
----
    1. 中文名完全相同
    2. 作者相同（OCR 偶尔会丢作者，跳过校验）
    3. 学名归一化后高度相似（允许 OCR 连写差异）

做法
----
    1. 按中文名分组，组内 size>1
    2. 选主条目：特征数 + 图片数 + 来源数最多者
    3. 迁移 characters / images / taxon_sources / aliases / genus_members
    4. 字段级补全（主条目空字段用副条目填）
    5. 学名取更规范的（双名法+属名大写+种加词小写）
    6. 写 synonyms 留痕，删副条目

用法
----
    python tools/merge_zh_dupes.py --report
    python tools/merge_zh_dupes.py --apply
    python tools/merge_zh_dupes.py --apply --dry-run
"""
import os
import re
import sys
import sqlite3
import argparse
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8")

import merge_duplicates as MD
import ingest_engine as IE

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "db", "naturalist.db")


def pick_primary(conn, rows):
    """主条目：特征数 -> 图片数 -> 来源数 -> id 小。"""
    def score(r):
        nch = conn.execute("SELECT COUNT(*) FROM characters WHERE taxon_id=?",
                           (r["id"],)).fetchone()[0]
        nimg = conn.execute("SELECT COUNT(*) FROM images WHERE taxon_id=?",
                            (r["id"],)).fetchone()[0]
        nsrc = conn.execute("SELECT COUNT(*) FROM taxon_sources WHERE taxon_id=?",
                            (r["id"],)).fetchone()[0]
        return (nch, nimg, nsrc, -r["id"])
    return max(rows, key=score)


# ---------------------------------------------------------------------------
# 冲突组：中文名相同，但经原书核对是两个不同的物种，不能合并。
# 证据 work/ocr_conflict.log / work/ocr_conflicts6.py / p448：
#   p30  图版索引：瘦银锭夜蛾 Macdunnoughia confusa (Stephens,1850)
#                 银锭夜蛾   Macdunnoughia crassisigna (Warren,1913)
#   p448 正文：两段独立描述，且"与上种瘦银锭夜蛾相似，主要区别是…"
#   -> 是两个种，只是中文名被 OCR 错配成了同一个。
# 处置：保留两条，把 #1657 的中文名改回书里的"银锭夜蛾"。
# ---------------------------------------------------------------------------
CONFLICT_GROUPS = {
    "瘦银锭夜蛾": {
        "keep_zh": {1657: "银锭夜蛾"},
        "note": "Macdunnoughia crassisigna(Warren,1913)，书里叫银锭夜蛾",
    },
}

# ---------------------------------------------------------------------------
# 已核对为同种、但"归一化学名相似度"判不出来���组。
# 证据（work/ocr_conflicts6.py 逐条 OCR 原书正文页）：
#   喜马锥天蛾 p376 书里写 "Neogurelca himachala sangaica(Bulter,1876)"
#                -> #1402 的 "sangaica" 只是把种加词吞进去了，同种
#   白缘星尖蛾 p280 书里写 "Pancalia isshikii amurella Gaedike,1967"
#                -> #2688 的 "Pancalia isshiki" 少了 "i amurella"，同种
#   苹掌舟蛾   p410 书里写 "Phalera flavescens (Bremeret Grey,1852)"
#                -> #1525 的 "favescens" 是 OCR 把 fl 读成 f，同种
#   阿副划蝽   p98  书里写 "Paracorixa concinna amurensis"
#                -> #272 的 "concinnamurensis" 连写，同种
#   黄地老虎   p479 书里写 "Agrotis segetum(Denis et Schiffermuller,1775)"
#                -> #3159 的 "Denis et" 是学名被作者名污染，同种
# ---------------------------------------------------------------------------
FORCED_MERGE = {
    "喜马锥天蛾": "p376 书里为 Neogurelca himachala sangaica(Bulter,1876)",
    "白缘星尖蛾": "p280 书里为 Pancalia isshikii amurella Gaedike,1967",
    "苹掌舟蛾": "p410 书里为 Phalera flavescens (Bremeret Grey,1852)",
    "阿副划蝽": "p98 书里为 Paracorixa concinna amurensis",
    "黄地老虎": "p479 书里为 Agrotis segetum(Denis et Schiffermuller,1775)",
}


def _norm_alpha(s):
    return ''.join(ch for ch in (s or '').lower() if ch.isalpha())


def _levenshtein(a, b):
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1,
                           prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def latin_similarity(a, b):
    """归一化双名法的相似度 0..1。

    OCR 连写会把种加词吞进属名，或把属名吞掉，直接比 token 不可靠，
    所以比较整条学名的字母序列。
    """
    na, nb = _norm_alpha(a), _norm_alpha(b)
    if not na or not nb:
        return 0.0
    return 1.0 - _levenshtein(na, nb) / max(len(na), len(nb))


def classify_group(rows):
    """
    判断一组同中文名的条目是不是同种。

    返回 (verdict, reason)
        'same'     -> 可合并
        'conflict' -> 不同种，不能合并
    """
    if len(rows) < 2:
        return 'same', '单条'

    best = None
    for i in range(len(rows)):
        for j in range(i + 1, len(rows)):
            s = latin_similarity(rows[i]["name_latin"], rows[j]["name_latin"])
            if best is None or s > best[0]:
                best = (s, rows[i], rows[j])
    s, a, b = best
    auth_same = _norm_alpha(a["authority"]) == _norm_alpha(b["authority"])

    # 人工核对的冲突组优先
    if a["name_zh"] in CONFLICT_GROUPS:
        return 'conflict', '原书核对为不同种'
    if a["name_zh"] in FORCED_MERGE:
        return 'same', FORCED_MERGE[a["name_zh"]]

    if s >= 0.82 and auth_same:
        return 'same', "归一化学名相似度 %.3f 且作者一致" % s
    return 'conflict', "相似度 %.3f, 作者%s" % (
        s, "一致" if auth_same else "不一致")


def main():
    ap = argparse.ArgumentParser(description="合并中文名重复条目")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=OFF")

    rows = conn.execute(
        "SELECT id,name_zh,name_latin,authority,rank FROM taxa "
        "WHERE rank='species' AND name_zh IS NOT NULL AND name_zh<>'' "
        "ORDER BY id").fetchall()

    groups = defaultdict(list)
    for r in rows:
        groups[r["name_zh"]].append(r)
    dups = {k: v for k, v in groups.items() if len(v) > 1}

    print("species 总数: %d" % len(rows))
    print("中文名重复组: %d (多余条目 %d)"
          % (len(dups), sum(len(v) - 1 for v in dups.values())))

    if not dups:
        print("无需合并。")
        conn.close()
        return 0

    print()
    print("=== 合并计划 ===")
    plan = []
    skip = []
    for zh, grp in sorted(dups.items()):
        verdict, reason = classify_group(grp)
        if verdict == 'conflict':
            skip.append((zh, grp, reason))
            continue
        primary = pick_primary(conn, grp)
        others = [r for r in grp if r["id"] != primary["id"]]
        plan.append((zh, primary, others, reason))
        print("  %s   [%s]" % (zh, reason))
        print("    主: #%-5s %-28s auth=%s" % (primary["id"],
                                          primary["name_latin"],
                                          primary["authority"] or "-"))
        for o in others:
            print("    并: #%-5s %-28s auth=%s" % (o["id"], o["name_latin"],
                                              o["authority"] or "-"))

    if skip:
        print()
        print("=== 不合并（判定为不同种）===")
        for zh, grp, reason in skip:
            print("  %s  (%s)" % (zh, reason))
            for r in grp:
                print("      #%-5s %-30s auth=%s"
                      % (r["id"], r["name_latin"], r["authority"] or "-"))

    if not args.apply:
        print()
        print("(--report 模式，未写库。加 --apply 执行)")
        conn.close()
        return 0

    stats = {"groups": 0, "removed": 0, "chars": 0, "chars_dup": 0,
             "images": 0, "srcs": 0, "srcs_dup": 0, "syn": 0,
             "latin_upgraded": 0, "conflict_kept": 0, "conflict_renamed": 0}

    # ---- 冲突组：中文名被 OCR 错配的，改回各自正确的名字 ----
    for zh, grp, reason in skip:
        cfg = CONFLICT_GROUPS.get(zh)
        if not cfg:
            stats["conflict_kept"] += len(grp)
            continue
        keep_zh = cfg.get("keep_zh", {})
        for r in grp:
            new_zh = keep_zh.get(r["id"])
            if not new_zh:
                stats["conflict_kept"] += 1
                continue
            clash = conn.execute(
                "SELECT id FROM taxa WHERE name_zh=? AND id<>?",
                (new_zh, r["id"])).fetchone()
            if clash:
                print("  ! %s #%d 改名 %s 与 #%s 冲突，跳过"
                      % (zh, r["id"], new_zh, clash["id"]))
                stats["conflict_kept"] += 1
                continue
            conn.execute(
                "UPDATE taxa SET name_zh=?, updated_at=datetime('now') "
                "WHERE id=?", (new_zh, r["id"]))
            print("  [改名] #%d %s -> %s  (%s)"
                  % (r["id"], zh, new_zh, cfg.get("note", "")))
            stats["conflict_renamed"] += 1

    for zh, primary, others, reason in plan:
        pid = primary["id"]

        for o in others:
            oid = o["id"]
            m, d = MD.migrate_characters(conn, oid, pid)
            stats["chars"] += m
            stats["chars_dup"] += d
            stats["images"] += MD.migrate_images(conn, oid, pid)
            m, d = MD.migrate_sources(conn, oid, pid)
            stats["srcs"] += m
            stats["srcs_dup"] += d
            MD.migrate_aliases(conn, oid, pid)
            MD.migrate_genus_members(conn, oid, pid)
            MD.migrate_species_keys(conn, oid, pid)
            MD.migrate_merge_log(conn, oid, pid)
            # 记录被并条目的学名为别名
            try:
                conn.execute(
                    """INSERT OR IGNORE INTO synonyms (taxon_id, name, name_latin,
                                                      source, note)
                       VALUES (?,?,?,'merge',?)""",
                    (pid, o["name_zh"], o["name_latin"],
                     "中文名重复合并自 #%d" % oid))
                stats["syn"] += 1
            except sqlite3.Error:
                pass
            try:
                conn.execute(
                    """INSERT OR IGNORE INTO latin_aliases (taxon_id, alias,
                                                            raw_form, source)
                       VALUES (?,?,?,'zh_dupe')""",
                    (pid, IE.normalize_latin(o["name_latin"]), o["name_latin"]))
            except sqlite3.Error:
                pass

        MD.merge_metadata(conn, pid, others)

        other_latins = [o["name_latin"] for o in others if o["name_latin"]]
        for o in others:
            conn.execute("DELETE FROM taxa WHERE id=?", (o["id"],))
            stats["removed"] += 1
        stats["groups"] += 1

        # 学名升级
        best = primary["name_latin"]
        for lat in other_latins:
            if MD.latin_quality(lat) > MD.latin_quality(best):
                best = lat
        if best and best != primary["name_latin"]:
            try:
                conn.execute("UPDATE taxa SET name_latin=?, "
                             "updated_at=datetime('now') WHERE id=?",
                             (best, pid))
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
    print("  合并组数:     %d" % stats["groups"])
    print("  删除条目:     %d" % stats["removed"])
    print("  学名升级:     %d" % stats["latin_upgraded"])
    print("  迁移特征:     %d (同文本合并 %d)" % (stats["chars"], stats["chars_dup"]))
    print("  迁移图片:     %d" % stats["images"])
    print("  迁移来源:     %d (同源去重 %d)" % (stats["srcs"], stats["srcs_dup"]))
    print("  新增 synonyms:%d" % stats["syn"])
    if stats["conflict_kept"] or stats["conflict_renamed"]:
        print("  冲突组改名:  %d (保留未合并 %d)"
              % (stats["conflict_renamed"], stats["conflict_kept"]))

    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
