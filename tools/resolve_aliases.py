"""
博物学家 · 编者按别名解析（Alias Resolution）
===========================================
把"只在编者按里被提及的别名/误用名"条目合并回它们真正的物种。

问题
----
图鉴正文的编者按里会提到别的学名，OCR 把这些注释行也当成物种条目建了库：

    "注：国内多用学名AphiscitricolavanderGoot，1912，这是一个误用，
     它是甜菜蚜Aphisfabae"
    "注：有时用学名NaphiellusirroratusJakovlev,1889。"
    "注：不少文献把属名错拼为Grapholitha。"

这些行没有独立的正式条目，OCR 却建出了 18 个 species 记录，
中文名全是"注国内多用学名"这类注释残渣。更糟的是，
解析器把**该页真实物种的正文特征**挂到了这些假条目上，
导致真物种的特征被偷走。

处置
----
不是简单删除，而是"归位"：
    1. 用原书 OCR 证据定位别名所指的正式物种
       （注释行正上方最近的一行拉丁学名，就是该物种的正式条目）
    2. 把假条目的 characters / images / taxon_sources 迁回真物种
    3. 把别名记入真物种的 synonyms + latin_aliases（可追溯）
    4. 删除假条目
    5. 保留真物种的中文名/学名/描述

证据来源
--------
work/ocr_alias2.log —— 逐页 OCR 后打印"注释行 + 其上方最近拉丁学名行"，
每条别名都能对上唯一真物种。映射表见下方 ALIAS_TARGETS。

用法
----
    python tools/resolve_aliases.py --report
    python tools/resolve_aliases.py --apply
    python tools/resolve_aliases.py --apply --dry-run
"""
import os
import re
import sys
import sqlite3
import argparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8")

import merge_duplicates as MD
import ingest_engine as IE

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "db", "naturalist.db")


# ---------------------------------------------------------------------------
# 别名 -> 真物种（中文名 + 学名，用于定位）
# 证据：work/ocr_alias2.log，每条的"注释行上方最近拉丁学名行"
# ---------------------------------------------------------------------------
ALIAS_TARGETS = {
    # 别名条目id: (真物种中文名, 真物种学名, 备注)
    1969: ("桃一点叶蝉", "Singapora shinshana",
           "注：过去用名Erythroneura sudra"),
    2023: ("绣线菊蚜", "Aphis spiraecola",
           "注：国内多用学名Aphiscitricolavander…它是甜菜蚜Aphisfabae"),
    2028: ("桃粉大尾蚜", "Hyalopterus amygdali",
           "注：国内曾用名Hyalopteraamygdali，此属名为错拼"),
    2164: ("宽地长蝽", "Rhyparochromus irroratus",
           "注：有时用学名NaphiellusirroratusJakovlev,1889"),
    2216: ("中华通草岭", "Chrysoperla sinica",
           "注：有些文献认为是Chrysoperlanippoensis"),
    2243: ("星斑虎甲", "Cylindera kaleea",
           "注：国内学名多用CicindelakaleeaBates，1866"),
    2305: ("小青花金龟", "Gametis jucunda",
           "注：国内多用学名Oxycetoniajucunda"),
    2397: ("深点食螨瓢虫", "Stethorus punctillum",
           "注：现在国外有用Stethoruspusillus（Herbst，1797)"),
    2540: ("榆跳象", "Orchestes alni",
           "注：过去用名Rhynchaenusalni"),
    2609: ("杨柳拟植潜蝇", "Aulagromyza populi",
           "注：国内记录时用的学名为Paraphytomyza"),
    2643: ("桃冠潜蛾", "Coptotriche",
           "注：国内不少文献用学名TischeriagaunacellaDuponchel"),
    2767: ("梨小食心虫", "Grapholita molesta",
           "注：不少文献把属名错拼为Grapholitha"),
    2990: ("截翅尺蛾", "Hypoxystis pulcheraria",
           "注：国内多用名Hypoxystiskozhantschikovi"),
    3092: ("东北巾夜蛾", "Lysgonia mandschuriana",
           "注：产于山东青岛的Ophiusamimula"),
    3114: ("小剑纹夜蛾", "Acronicta omorii",
           "注：前翅的黑纹有时明显…本种也有用名Molybdonyctaomorii"),
    3149: ("旋幽夜蛾", "Hadula trifolii",
           "注：学名也有用Discestra trifoli、Scotogramma trifoli或Anarta trifolli"),
    3177: ("柳虫瘦叶蜂", "Pontania pustulator",
           "注：…用名有Pontaniadolichura、Pontaniabridgmanni，应是本种的误定"),
    3262: ("彩艳斑蜂", "Nomada xanthidica",
           "注：国内用名NomadaversicolorSmith，1854"),
}


#
# 少数别名的真物种在库里压根没建出来（正文被解析器丢掉了）。
# 这里给出重建所需的正文，由 create_missing_targets() 从书里 OCR 补齐。
# 证据：work/ocr_alias2.log / work/ocr_full.log
# ---------------------------------------------------------------------------
MISSING_TARGETS = {
    # 别名条目id -> (中文名, 学名, 科名, 作者, 正文)
    2397: ("深点食螨瓢虫", "Stethorus punctillum", "Coccinellidae", "Weise, 1891",
           "体长1.3～1.4毫米，卵形，中部最宽，体背面具细刻点，密布黄白色细毛；"
           "体黑色，但口器、触角、腿节末端及胫节黄褐色。"
           "生活在阔叶树上，以多种叶螨为食，如山楂叶螨、二斑叶螨、国槐截形叶螨、"
           "苹全爪螨、柑橘红蜘蛛等。"
           "分布：北京、陕西、新疆、黑龙江、辽宁、河北、山西、山东、浙江、福建、"
           "广西、四川；亚洲，欧洲，引入北美。"),
}


def find_target(conn, zh, latin):
    """
    在库里定位真物种。

    优先按 (中文名) 精确匹配 —— 中文名是编者按上下文中唯一确定的。
    再按归一化学名匹配。两者都失败则回退到种加词 + 同页启发式。
    """
    if zh:
        r = conn.execute(
            "SELECT id,name_zh,name_latin FROM taxa WHERE name_zh=? "
            "AND rank='species' ORDER BY id LIMIT 1", (zh,)).fetchone()
        if r:
            return r, "中文名精确匹配"

    if latin:
        key = IE.normalize_latin(latin)
        r = conn.execute(
            "SELECT id,name_zh,name_latin FROM taxa WHERE rank='species' "
            "AND name_zh<>'' ORDER BY id").fetchall()
        for g in r:
            if IE.normalize_latin(g["name_latin"]) == key:
                return g, "归一化学名匹配"
        # 归一化学名可能带作者/括号，退化成"前缀包含"
        for g in r:
            gl = IE.normalize_latin(g["name_latin"])
            if gl and (gl.startswith(key) or key.startswith(gl)):
                return g, "归一化学名前缀匹配"

    return None, None


def create_missing_target(conn, tid):
    """
    别名的真物种在库里没建出来时，先把它建出来。

    依据 MISSING_TARGETS 里人工核对过的正文（原书 OCR）。
    属归到同名属条目下（若存在），否则挂到科下。
    """
    if tid not in MISSING_TARGETS:
        return None
    zh, latin, family, authority, desc = MISSING_TARGETS[tid]

    # 已存在则直接返回
    exist = conn.execute(
        "SELECT id,name_zh,name_latin FROM taxa WHERE rank='species' "
        "AND name_zh=? LIMIT 1", (zh,)).fetchone()
    if exist:
        return exist

    genus = latin.split()[0]
    genus_row = conn.execute(
        "SELECT id FROM taxa WHERE rank='genus' AND name_latin=? LIMIT 1",
        (genus,)).fetchone()
    family_row = conn.execute(
        "SELECT id FROM taxa WHERE rank='family' AND name_latin=? LIMIT 1",
        (family,)).fetchone()

    cur = conn.execute(
        """INSERT INTO taxa (rank, rank_level, name_zh, name_latin, authority,
                             raw_description, genus_id, family_id, notes,
                             created_at, updated_at)
           VALUES ('species',5,?,?,?,?,?,?,?,datetime('now'),datetime('now'))""",
        (zh, latin, authority, desc,
         genus_row["id"] if genus_row else None,
         family_row["id"] if family_row else None,
         "从编者按别名条目 #%d 归位时重建" % tid))
    new_id = cur.lastrowid

    # 正文切成特征行
    for part in re.split(r"[。；]", desc):
        part = part.strip()
        if len(part) >= 6:
            conn.execute(
                """INSERT INTO characters (taxon_id, char_text, body_part,
                                           created_at)
                   VALUES (?,?,?,datetime('now'))""",
                (new_id, part, "形态描述"))

    # 登记 species_keys
    try:
        conn.execute(
            """INSERT OR IGNORE INTO species_keys (key, taxon_id, kind, hits)
               VALUES (?,?,'species',1)""",
            ("L:" + IE.normalize_latin(latin), new_id))
    except sqlite3.Error:
        pass

    print("  [重建] #%d %s (%s) <- 别名条目 #%d"
          % (new_id, zh, latin, tid))
    return conn.execute("SELECT id,name_zh,name_latin FROM taxa WHERE id=?",
                        (new_id,)).fetchone()


def main():
    ap = argparse.ArgumentParser(description="编者按别名归位")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=OFF")

    print("=== 别名归位计划 ===")
    plan = []
    missing = []
    for tid, (zh, lat, note) in sorted(ALIAS_TARGETS.items()):
        row = conn.execute(
            "SELECT id,name_zh,name_latin,notes FROM taxa WHERE id=?",
            (tid,)).fetchone()
        if row is None:
            missing.append(tid)
            continue
        tgt, how = find_target(conn, zh, lat)
        if tgt is None and args.apply:
            # 真物种在库里没建出来 -> 从原书正文重建
            tgt = create_missing_target(conn, tid)
            if tgt is not None:
                how = "从原书正文重建"
        nchar = conn.execute("SELECT COUNT(*) FROM characters WHERE taxon_id=?",
                             (tid,)).fetchone()[0]
        nimg = conn.execute("SELECT COUNT(*) FROM images WHERE taxon_id=?",
                            (tid,)).fetchone()[0]
        nsrc = conn.execute("SELECT COUNT(*) FROM taxon_sources WHERE taxon_id=?",
                            (tid,)).fetchone()[0]
        if tgt is None:
            print("#%-5s %-26s -> 目标未找到 (%s / %s)  [%d特征 %d图 %d源]"
                  % (tid, row["name_latin"], zh, lat, nchar, nimg, nsrc))
            print("        注: %s" % note)
            continue
        plan.append((tid, row, tgt, how, note, nchar, nimg, nsrc))
        print("#%-5s %-26s -> #%-5s %-14s %-28s [%s]"
              % (tid, row["name_latin"], tgt["id"], tgt["name_zh"],
                 tgt["name_latin"], how))
        print("        迁移 %d特征 %d图 %d源 | 注: %s"
              % (nchar, nimg, nsrc, note))

    if missing:
        print("  (库中已不存在: %s)" % missing)

    if not args.apply:
        print()
        print("(--report 模式，未写库。加 --apply 执行)")
        conn.close()
        return 0

    if not plan:
        print("无可执行项。")
        conn.close()
        return 0

    stats = {"merged": 0, "chars": 0, "chars_dup": 0, "images": 0,
             "srcs": 0, "srcs_dup": 0, "syn": 0, "alias": 0, "unresolved": 0}

    for tid, row, tgt, how, note, nchar, nimg, nsrc in plan:
        # 真物种的字段若为空，用假条目补（假条目可能挂着正文特征）
        MD.merge_metadata(conn, tgt["id"], [row])

        m, d = MD.migrate_characters(conn, tid, tgt["id"])
        stats["chars"] += m
        stats["chars_dup"] += d
        MD.migrate_images(conn, tid, tgt["id"])
        m, d = MD.migrate_sources(conn, tid, tgt["id"])
        stats["srcs"] += m
        stats["srcs_dup"] += d
        MD.migrate_aliases(conn, tid, tgt["id"])
        MD.migrate_genus_members(conn, tid, tgt["id"])
        MD.migrate_species_keys(conn, tid, tgt["id"])
        MD.migrate_merge_log(conn, tid, tgt["id"])

        # 记录别名关系：中文名空，学名保留
        try:
            conn.execute(
                """INSERT OR IGNORE INTO synonyms (taxon_id, name, name_latin,
                                                  source, note)
                   VALUES (?,?,?,'alias_note',?)""",
                (tgt["id"], "", row["name_latin"], "编者按别名 #%d: %s" % (tid, note)))
            stats["syn"] += 1
        except sqlite3.Error:
            pass
        try:
            conn.execute(
                """INSERT OR IGNORE INTO latin_aliases (taxon_id, alias, raw_form,
                                                        source)
                   VALUES (?,?,?,'alias_note')""",
                (tgt["id"], IE.normalize_latin(row["name_latin"]),
                 row["name_latin"]))
            stats["alias"] += 1
        except sqlite3.Error:
            pass

        conn.execute("DELETE FROM taxa WHERE id=?", (tid,))
        stats["merged"] += 1

    if args.dry_run:
        conn.rollback()
        print("(--dry-run，已回滚)")
        conn.close()
        return 0

    conn.commit()

    print()
    print("=== 归位完成 ===")
    print("  归位条目:      %d" % stats["merged"])
    print("  迁移特征:      %d (同文本合并 %d)" % (stats["chars"], stats["chars_dup"]))
    print("  迁移图片:      %d" % stats["images"])
    print("  迁移来源:      %d (同源去重 %d)" % (stats["srcs"], stats["srcs_dup"]))
    print("  新增 synonyms: %d" % stats["syn"])
    print("  新增别名记录:  %d" % stats["alias"])

    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
