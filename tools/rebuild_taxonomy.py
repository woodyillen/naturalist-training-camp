"""
博物学家 · 分类阶元重建
=======================
修正被 OCR 污染的分类层级，并清理占位属。

问题
----
`process_book.py` 旧流程把图鉴里的层级文字当成了物种条目：

    #4   species  弹尾目          Collembola      <- 其实是"目"
    #2241 species 亚科            Cicindelinae   <- 其实是"亚科"
    #2340 species 注原属于粉科    Lyctidae        <- 其实是"科"

同时它为每个种名反推一个属，占位符形式：

    #3   genus  [属] Collembola   Collembola
    #37  genus  [属] Acridacinerea Acridacinerea   <- 属名连写且含种加词

而且占位属名常被 OCR 截断（Ortho / Mant / Stat / Peri / Calli）。

做法
----
  1. **学名后缀判阶元**：-idae 科 / -inae 亚科 / -oidea 总科 / -ptera 目
     -> 改为对应 rank，中文名用"…科/…亚科/…目"
  2. **属名反推**：物种双名法已修好，首词就是真属名
     -> 占位属改名为真属名；真属已存在则合并
  3. **合并真属**：把占位属和真属合并，genus_members 改指
  4. **清理无引用的占位属**：没有任何种引用的占位属直接删

用法：
    python tools/rebuild_taxonomy.py --report
    python tools/rebuild_taxonomy.py --apply
"""
import os
import sys
import re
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

# 学名后缀 -> (rank, rank_level, 中文后缀)
# 注意：-ptera 只在"整个学名就是一个词"时才判为目，
# 否则 Harutaeographa stenoptera（种加词）会被误判。
LATIN_SUFFIX = [
    ("idae",  "family", 3, "科"),
    ("inae",  "family", 3, "亚科"),
    ("oidea", "family", 3, "总科"),
]

# 整词即目级（蜻蜓目、螳螂目这类拉丁名以 -ptera 结尾）
ORDER_WORDS = {
    "coleoptera", "lepidoptera", "hymenoptera", "diptera", "hemiptera",
    "orthoptera", "neuroptera", "coleopetera", "trichoptera", "thysanoptera",
    "dermaptera", "mantodea", "ephemeroptera", "collembola", "isoptera",
    "phasmatodea", "blattodea", "mantodea", "siphonaptera",
}

# 中文名后缀 -> (rank, rank_level)
ZH_SUFFIX = [
    ("总科", "family", 3),
    ("亚科", "family", 3),
    ("亚目", "order", 2),
    ("科",   "family", 3),
    ("目",   "order", 2),
]


def classify_by_latin(name_latin, name_zh):
    """
    根据学名后缀/中文名后缀判断阶元。

    返回 (rank, rank_level, 新中文名) 或 None。
    """
    lat = (name_latin or "").strip()
    zh = (name_zh or "").strip()
    low = lat.lower()

    # 1) 整词即目级（拉丁名以 -ptera 等结尾，且学名本身就是一个词）
    if " " not in lat and low in ORDER_WORDS:
        base = clean_zh(zh)
        # 避免"弹尾目目"这种重复后缀
        if base and base.endswith("目"):
            new_zh = base
        elif base:
            new_zh = base + "目"
        else:
            new_zh = lat + "目"
        return "order", 2, new_zh

    # 2) 科级后缀（-idae / -inae / -oidea）
    #    只在"学名就是一个词"时判定，避免把种加词误判成科名
    if " " not in lat:
        for suf, rank, lvl, zhsuf in LATIN_SUFFIX:
            if low.endswith(suf) and len(low) > len(suf) + 2:
                new_zh = clean_zh(zh)
                if not new_zh or len(new_zh) > 12:
                    # 中文名被注释污染 -> 用学名 + 后缀，如 "Lyctidae科"
                    new_zh = lat + zhsuf
                elif not new_zh.endswith(zhsuf):
                    new_zh = new_zh + zhsuf
                return rank, lvl, new_zh

    # 3) 中文名后缀（学名没有明显后缀时）
    #    注意：排除像"丽象蜡蝉"这种以"目"字结尾但不是阶元的词
    if zh and len(zh) <= 8:
        for suf, rank, lvl in ZH_SUFFIX:
            if zh.endswith(suf):
                return rank, lvl, zh
    return None


def clean_zh(zh):
    """清理被注释污染的中文名：去掉'注'开头的整段解释文字。"""
    if not zh:
        return ""
    s = zh.strip()
    if s.startswith("注"):
        # 整段都是注释 -> 返回空
        return ""
    return s


def genus_from_species(latin):
    """从双名法取属名。"""
    parts = (latin or "").split()
    if len(parts) >= 2 and parts[0][:1].isupper():
        return parts[0]
    return ""


def genus_zh_name(genus_row, real_latin, species_rows):
    """
    给占位属生成中文名。

    优先用库中已有的规范中文名；
    否则用 "属名属"（如 Homidia属）；
    再否则保留原名。
    """
    cur = (genus_row["name_zh"] or "").strip()
    if cur and not cur.startswith(PLACEHOLDER):
        return cur

    # 属内若已有带规范中文名的种，其中文名常含属名（如"黄蜻"、"短额负蝗"）
    # 这里不做猜测，直接用拉丁属名 + "属"
    return real_latin + "属"


def main():
    ap = argparse.ArgumentParser(description="重建分类阶元")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--report", action="store_true")
    args = ap.parse_args()

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=OFF")

    # ---------- 1) 阶元修正 ----------
    reclass = []
    for r in conn.execute("SELECT id,rank,name_zh,name_latin FROM taxa "
                          "WHERE rank='species'"):
        info = classify_by_latin(r["name_latin"], r["name_zh"])
        if not info:
            continue
        rank, lvl, new_zh = info
        if rank == r["rank"]:
            continue
        reclass.append((r, rank, lvl, new_zh))

    print("=== 1. 阶元修正（species -> order/family）===")
    print("  待修正: %d 条" % len(reclass))
    for r, rank, lvl, new_zh in reclass[:30]:
        print("    #%-5s %-10s -> %-8s %-26s %s"
              % (r["id"], r["name_zh"][:10], rank, r["name_latin"], new_zh))
    if len(reclass) > 30:
        print("    ... 其余 %d 条" % (len(reclass) - 30))

    # ---------- 2) 占位属反推 ----------
    genus_by_norm = defaultdict(list)
    for r in conn.execute("SELECT id,name_zh,name_latin FROM taxa WHERE rank='genus'"):
        n = IE.normalize_latin(r["name_latin"])
        if n:
            genus_by_norm[n].append(r)

    spp_by_genus = defaultdict(list)
    for r in conn.execute("SELECT id,name_zh,name_latin,genus_id FROM taxa "
                           "WHERE rank='species' AND genus_id IS NOT NULL"):
        spp_by_genus[r["genus_id"]].append(r)

    renames = []      # 占位属 -> 真属名（真属已存在，需合并）
    new_gens = []     # 占位属 -> 真属名（真属不存在，需改名）
    self_rename = []  # 占位属 -> 真属名（就是这个属自己，只是学名错了）
    for gid, spp in spp_by_genus.items():
        g = conn.execute("SELECT id,name_zh,name_latin FROM taxa WHERE id=?",
                         (gid,)).fetchone()
        if not g or not (g["name_zh"] or "").startswith(PLACEHOLDER):
            continue
        names = set()
        ok = True
        for s in spp:
            gn = genus_from_species(s["name_latin"])
            if not gn:
                ok = False
                break
            names.add(gn)
        if not ok or len(names) != 1:
            continue
        real = names.pop()
        # 属自己就是这个真属，只是 OCR 把学名弄错了（例如 "Ortho" -> "Orthopelma"）
        if IE.normalize_latin(real) == IE.normalize_latin(g["name_latin"]):
            self_rename.append((g, real))
            continue
        ex = genus_by_norm.get(IE.normalize_latin(real))
        if ex:
            renames.append((g, ex[0], real))
        else:
            new_gens.append((g, real))

    print()
    print("=== 2. 占位属反推 ===")
    print("  需合并到已有真属: %d 个" % len(renames))
    for g, tgt, real in renames[:12]:
        print("    #%-5s %-26s => 真属 %-22s (#%s %s)"
              % (g["id"], g["name_latin"], real, tgt["id"], tgt["name_zh"]))
    print("  需直接改名:       %d 个" % len(new_gens))
    for g, real in new_gens[:12]:
        print("    #%-5s %-26s => %s" % (g["id"], g["name_latin"], real))
    print("  自身学名有误:     %d 个" % len(self_rename))
    for g, real in self_rename[:8]:
        print("    #%-5s %-26s => %s" % (g["id"], g["name_latin"], real))

    # ---------- 3) 无引用的占位属 ----------
    orphan_gens = []
    for g in conn.execute("SELECT id,name_zh,name_latin FROM taxa "
                           "WHERE rank='genus'"):
        if not (g["name_zh"] or "").startswith(PLACEHOLDER):
            continue
        if g["id"] in spp_by_genus:
            continue
        n = IE.normalize_latin(g["name_latin"])
        if n in genus_by_norm:
            continue          # 已有同名单的真属 -> 可合并
        orphan_gens.append(g)

    print()
    print("=== 3. 无引用的占位属（可删）===")
    print("  %d 个" % len(orphan_gens))
    for g in orphan_gens[:12]:
        print("    #%-5s %s" % (g["id"], g["name_latin"]))

    if not args.apply:
        print()
        print("(--report 模式，未写库)")
        conn.close()
        return 0

    # ---------- 执行 ----------
    stats = {"reclass": 0, "merge_genus": 0, "rename_genus": 0, "del_genus": 0,
             "self_rename": 0}

    # 1) 阶元修正
    for r, rank, lvl, new_zh in reclass:
        # 检查目标 rank 下是否已有同名条目
        clash = conn.execute(
            "SELECT id FROM taxa WHERE rank=? AND name_latin=? AND id<>?",
            (rank, r["name_latin"], r["id"])).fetchone()
        if clash:
            # 合并到已有条目
            MD.migrate_characters(conn, r["id"], clash["id"])
            MD.migrate_images(conn, r["id"], clash["id"])
            MD.migrate_sources(conn, r["id"], clash["id"])
            MD.migrate_aliases(conn, r["id"], clash["id"])
            MD.migrate_species_keys(conn, r["id"], clash["id"])
            MD.migrate_merge_log(conn, r["id"], clash["id"])
            conn.execute("DELETE FROM taxa WHERE id=?", (r["id"],))
            stats["reclass"] += 1
            continue
        conn.execute("UPDATE taxa SET rank=?, rank_level=?, name_zh=?, "
                     "updated_at=datetime('now') WHERE id=?",
                     (rank, lvl, new_zh or r["name_zh"], r["id"]))
        try:
            conn.execute(
                """INSERT OR IGNORE INTO species_keys (key, taxon_id, kind, hits)
                   VALUES (?,?,?,1)""",
                ("L:" + IE.normalize_latin(r["name_latin"]), r["id"], rank))
        except sqlite3.Error:
            pass
        stats["reclass"] += 1

    # 2) 占位属合并到已有真属
    for g, tgt, real in renames:
        MD.migrate_characters(conn, g["id"], tgt["id"])
        MD.migrate_images(conn, g["id"], tgt["id"])
        MD.migrate_sources(conn, g["id"], tgt["id"])
        MD.migrate_aliases(conn, g["id"], tgt["id"])
        MD.migrate_species_keys(conn, g["id"], tgt["id"])
        MD.migrate_merge_log(conn, g["id"], tgt["id"])
        # 把引用旧属 id 的物种改指真属
        conn.execute("UPDATE taxa SET genus_id=? WHERE genus_id=?",
                     (tgt["id"], g["id"]))
        # genus_members 里的 genus_id：
        # 该表有 UNIQUE(genus_id, species_id)，改指前先删掉会冲突的行
        conn.execute(
            """DELETE FROM genus_members WHERE genus_id=? AND species_id IN
               (SELECT species_id FROM genus_members WHERE genus_id=?)""",
            (tgt["id"], g["id"]))
        conn.execute("UPDATE genus_members SET genus_id=? WHERE genus_id=?",
                     (tgt["id"], g["id"]))
        conn.execute("DELETE FROM taxa WHERE id=?", (g["id"],))
        stats["merge_genus"] += 1

    # 3) 占位属直接改名
    for g, real in new_gens:
        clash = conn.execute(
            "SELECT id FROM taxa WHERE rank='genus' AND name_latin=? AND id<>?",
            (real, g["id"])).fetchone()
        if clash:
            continue
        zh_new = genus_zh_name(g, real, spp_by_genus.get(g["id"], []))
        conn.execute("UPDATE taxa SET name_latin=?, name_zh=?, "
                     "updated_at=datetime('now') WHERE id=?",
                     (real, zh_new, g["id"]))
        try:
            conn.execute(
                """INSERT OR IGNORE INTO species_keys (key, taxon_id, kind, hits)
                   VALUES (?,?,'genus',1)""",
                ("L:" + IE.normalize_latin(real), g["id"]))
        except sqlite3.Error:
            pass
        stats["rename_genus"] += 1

    # 3b) 自身学名有误的占位属：只改学名与中文名，保留原 id 与归属
    for g, real in self_rename:
        clash = conn.execute(
            "SELECT id FROM taxa WHERE rank='genus' AND name_latin=? AND id<>?",
            (real, g["id"])).fetchone()
        if clash:
            continue
        # 中文名：占位符 "[属] Homidia" -> "Homidia属"
        #      若属内种的属名已经是真名，中文名也可从中文字段推
        zh_new = genus_zh_name(g, real, spp_by_genus.get(g["id"], []))
        conn.execute("UPDATE taxa SET name_latin=?, name_zh=?, "
                     "updated_at=datetime('now') WHERE id=?",
                     (real, zh_new, g["id"]))
        try:
            conn.execute(
                """INSERT OR IGNORE INTO species_keys (key, taxon_id, kind, hits)
                   VALUES (?,?,'genus',1)""",
                ("L:" + IE.normalize_latin(real), g["id"]))
        except sqlite3.Error:
            pass
        stats["self_rename"] += 1

    # 4) 删除无引用的占位属
    for g in orphan_gens:
        conn.execute("DELETE FROM taxa WHERE id=?", (g["id"],))
        stats["del_genus"] += 1

    conn.commit()

    print()
    print("=== 重建完成 ===")
    print("  阶元修正:   %d" % stats["reclass"])
    print("  属合并:     %d" % stats["merge_genus"])
    print("  属改名:     %d" % stats["rename_genus"])
    print("  自身改名:   %d" % stats["self_rename"])
    print("  删除占位属: %d" % stats["del_genus"])

    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
