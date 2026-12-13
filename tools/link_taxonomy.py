"""
博物学家 · 分类层级连接
=======================
把孤立的属挂回科、把科挂回目，让分类树真正连通。

问题
----
库里 933 个属的 parent_id / family_id / order_id **全是 NULL**，
13 个科的 parent_id 也是 NULL。分类层级完全断开。

后果：
  - 「同科干扰项」「同目干扰项」这两个出题难度层无法启用
  - 界面上没法按科/目浏览
  - 无法回答"这个种和同科的哪些种容易混"

做法
----
  1. 用 tools/fetch_gbif_hierarchy.py 拉到的 GBIF 权威名录，
     为每个属定出 family + order
  2. 库里没有的科/目自动新建（带中文名）
  3. 三向指针一起写：
       genus.parent_id  = family_id
       genus.family_id  = family_id
       genus.order_id   = order_id
       family.parent_id = order_id
       family.family_id = order_id   （family_id 兼作"上级科"）
       family.order_id  = order_id
       species.parent_id = genus_id
       species.genus_id / family_id / order_id
  4. 中文名从库里已有的科/目借用（优先 name_zh 正常的），
     缺的中文名用"拉丁名科/目"占位，并记入待定清单

安全
----
  - 写库前自动快照（db_snapshot.py），出问题可回滚
  - --report 先看计划，--apply 才落库

用法：
    python tools/link_taxonomy.py --report
    python tools/link_taxonomy.py --apply
"""
import argparse
import json
import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8")

import db_snapshot

DB = os.path.join(ROOT, "db", "naturalist.db")
HIER = os.path.join(ROOT, "work", "gbif_genus_hierarchy.json")
PENDING = os.path.join(ROOT, "work", "taxonomy_pending.json")

# --- 人工核定的属→科→目 ---
#
# GBIF 名录覆盖不到的长尾属（多为近年新记录、分类调整或拼写差异），
# 依据是**图鉴自身的证据**：图鉴按科排版，同页邻居的学名即科归属；
# 形态描述里常直接写出"双翅目Diptera"这类目名。
#
# 每条都注明依据，便于日后复核。
MANUAL_GENUS = {
    "Anaxparthenope": {
        "family": "Aeshnidae", "order": "Odonata",
        "note": "碧伟蜓；同页为黄蜻(Pantala)，蜻蜓目。GBIF 拼写为 Anax parthenope"},
    "Raivunata": {
        "family": "Flatidae", "order": "Hemiptera",
        "note": "伯瑞象蜡蝉；同页为角蝉/沫蝉/飞虱，均半翅目"},
    "Rhypar": {
        "family": "Lygaeidae", "order": "Hemiptera",
        "note": "宽地长蝽；同页全为长蝽科(Lygaeus/Nysius/Pyrrhocoris)。"
                "GBIF 有族名 Rhyparini"},
    "Alphitobius": {
        "family": "Tenebrionidae", "order": "Coleoptera",
        "note": "二带粉菌甲；GBIF 直接给出 Tenebrionidae/Coleoptera"},
    "Nephrotom": {
        "family": "Tipulidae", "order": "Diptera",
        "note": "离斑指突短柄大蚊；形态描述原文写明'双翅目Diptera'"},
    "Helioth": {
        "family": "Geometridae", "order": "Lepidoptera",
        "note": "白点黑翅蛾；同页为草地螟(Loxostege)、麦蛾等鳞翅目"},
    "Delto": {
        "family": "Noctuidae", "order": "Lepidoptera",
        "note": "白肾夜蛾；形态为典型夜蛾（肾形纹/环形纹）"},
    "Eucartia": {
        "family": "Noctuidae", "order": "Lepidoptera",
        "note": "麟角希夜蛾；形态为夜蛾，前翅褐色带紫、白色内线"},
    "Yalapyricola": {
        "family": "Geometridae", "order": "Lepidoptera",
        "note": "梨尺；'梨尺'即梨树上的尺蛾"},
    "Lysgonia": {
        "family": "Erebidae", "order": "Lepidoptera",
        "note": "东北巾夜蛾；形态为裳蛾类夜蛾"},
    "Xanthorhoe": {
        "family": "Geometridae", "order": "Lepidoptera",
        "note": "花园潢尺蛾；GBIF 直接给出 Geometridae/Lepidoptera"},
    "Lytacarus": {
        "family": "Tetranychidae", "order": "Acari",
        "note": "绿荒螨；叶螨科，蛛形纲（非昆虫纲），单列"},
    "Alphito": {
        "family": "Tenebrionidae", "order": "Coleoptera",
        "note": "二带粉菌甲的属名被 OCR 截断成 Alphito；"
                "GBIF 直接给出 Alphitobius -> Tenebrionidae/Coleoptera"},
    "Phyllodes": {
        "family": "Erebidae", "order": "Lepidoptera",
        "note": "姬夜蛾；Rambur 1833，同页全为夜蛾科。"
                "GBIF 认 Phyllodes 为 Erebidae/Lepidoptera"},
}

# 库里还没有的中文属名（新建真属时用）
MANIFOLD_ZH = {
    "Xanthorhoe": "潢尺蛾属",
    "Chrysotoxum": "丽蝇属",
    "Anaxparthenope": "伟蜓属",
    "Raivunata": "象蜡蝉属",
    "Rhypar": "地长蝽属",
    "Alphitobius": "粉菌甲属",
    "Lytacarus": "绿荒螨属",
    "Nephrotom": "大蚊属",
    "Helioth": "黑翅蛾属",
    "Delto": "白肾夜蛾属",
    "Eucartia": "希夜蛾属",
    "Yalapyricola": "梨尺蛾属",
    "Lysgonia": "巾夜蛾属",
    "Phyllodes": "姬夜蛾属",
}

# 学名订正：OCR 把属名整体弄错（不是只截断）
SPECIES_LATIN_FIX = {
    # 姬夜蛾 Rambur 1833；GBIF 无此名，但 Phyllodes 是该属的权威写法
    "Phyllo philaobliterata": "Phyllodes philaobliterata",
    # 二带粉菌甲 Say 1824；属名被截断成 Alphito
    "Alphito phagusbifasciatus": "Alphitobius phagusbifasciatus",
}

# rank -> rank_level
LEVEL = {"order": 2, "family": 3, "genus": 4, "species": 5}

# 已知的目中文名（GBIF 库里没有中文，用这张表补）
ORDER_ZH = {
    "Coleoptera": "鞘翅目", "Collembola": "弹尾目",
    "Dermaptera": "革翅目", "Diptera": "双翅目",
    "Ephemeroptera": "蜉蝣目", "Hemiptera": "半翅目",
    "Hymenoptera": "膜翅目", "Lepidoptera": "鳞翅目",
    "Mantodea": "螳螂目", "Neuroptera": "脉翅目",
    "Odonata": "蜻蜓目", "Orthoptera": "直翅目",
    "Thysanoptera": "缨翅目", "Trichoptera": "毛翅目",
    "Entomobryomorpha": "跳虫目", "Blattodea": "蜚蠊目",
    "Siphonaptera": "蚤目", "Isoptera": "等翅目",
    "Phasmatodea": "竹节虫目", "Blattodea ": "蜚蠊目",
    "Archaeognatha": "石蛃目", "Zygentoma": "衣鱼目",
    "Psocodea": "啮虫目", "Megaloptera": "巨翅目",
    "Raphidioptera": "蛇蛉目", "Strepsiptera": "捻翅目",
    "Embioptera": "纺足目", "Zoraptera": "缺翅目",
    "Grylloblattodea": "石䗛目", "Mantophasmatodea": "螳蛱目",
    "Orthoptera ": "直翅目", "Hemiptera ": "半翅目",
    "Blattodea_": "蜚蠊目",
    # 常见中文别名（库里已有）
    "蜉蝣目": "蜉蝣目", "直翅目": "直翅目",
}

# 常见科中文名（GBIF 库里没有中文，挑高频的补上）
FAMILY_ZH = {
    "Carabidae": "步甲科", "Scarabaeidae": "金龟科",
    "Staphylinidae": "隐翅虫科", "Chrysomelidae": "叶甲科",
    "Curculionidae": "象甲科", "Cerambycidae": "天牛科",
    "Elateridae": "叩甲科", "Coccinellidae": "瓢虫科",
    "Tenebrionidae": "拟步甲科", "Cucujidae": "扁甲科",
    "Mordellidae": "花蚤科", "Pyrochroidae": "赤翅甲科",
    "Lycidae": "网纹红萤科", "Cantharidae": "萤科",
    "Meloidae": "芫菁科", "Oedemeridae": "拟天牛科",
    "Lampyridae": "萤科", "Geotrupidae": "金龟科",
    "Hydrophilidae": "水龟科", "Dytiscidae": "龙虱科",
    "Gyrinidae": "豉甲科", "Noteridae": "潛水科",
    "Histeridae": "阎甲科", "Sphindidae": "黄须甲科",
    "Erotylidae": "姬花甲科", "Cryptophagidae": "隐食甲科",
    "Lathridiidae": "姬花甲科", "Monotomidae": "姬花甲科",
    "Cerylonidae": "姬花甲科", "Eucinetidae": "姬花甲科",
    "Nosodendridae": "姬花甲科", "Bothrideridae": "姬花甲科",
    "Malachiidae": "姬花甲科", "Melyridae": "拟花萤科",
    "Cleridae": "郭公虫科", "Anthicidae": "花蚤科",
    "Aderidae": "拟姬花甲科", "Scydmaenidae": "姬花甲科",
    "Cerylonididae": "姬花甲科",
    # 半翅目
    "Aphididae": "蚜科", "Cicadellidae": "叶蝉科",
    "Delphacidae": "飞虱科", "Cercopidae": "沫蝉科",
    "Pentatomidae": "蝽科", "Scutelleridae": "盾蝽科",
    "Cydnidae": "土蝽科", "Lygaeidae": "长蝽科",
    "Rhyparochromidae": "地长蝽科", "Miridae": "盲蝽科",
    "Anthocoridae": "花蝽科", "Nabidae": "猎蝽科",
    "Reduviidae": "猎蝽科", "Coreidae": "缘蝽科",
    "Alydidae": "缘蝽科", "Plataspidae": "兜蝽科",
    "Membracidae": "角蝉科", "Flatidae": "蜡蝉科",
    "Derbidae": "飞虱科", "Psyllidae": "木虱科",
    "Aleyrodidae": "粉虱科", "Scale": "蜡蝉科",
    "Arctiidae": "灯蛾科", "Erebidae": "裳蛾科",
    # 鳞翅目
    "Noctuidae": "夜蛾科", "Geometridae": "尺蛾科",
    "Crambidae": "螟蛾科", "Pyralidae": "螟蛾科",
    "Sphingidae": "天蛾科", "Saturniidae": "大蚕蛾科",
    "Nolidae": " Nolidae 科", "Notodontidae": "舟蛾科",
    "Limacodidae": "刺蛾科", "Lasiocampidae": "枯叶蛾科",
    "Drepanidae": "钩蛾科", "Papilionidae": "凤蝶科",
    "Pieridae": "粉蝶科", "Nymphalidae": "蛱蝶科",
    "Lycaenidae": "灰蝶科", "Hesperiidae": "弄蝶科",
    "Gracillariidae": "潜叶蛾科", "Tortricidae": "卷蛾科",
    "Yponomeutidae": "巢蛾科", "Psychidae": "袋蛾科",
    "Lasiocampidae ": "枯叶蛾科",
    # 膜翅目
    "Apidae": "蜜蜂科", "Ichneumonidae": "姬蜂科",
    "Braconidae": "茧蜂科", "Chalcidoidea": "小蜂总科",
    "Formicidae": "蚁科", "Vespidae": "胡蜂科",
    "Sphecidae": "泥蜂科", "Halictidae": "地蜂科",
    "Megachilidae": "切叶蜂科", "Andrenidae": "地蜂科",
    "Colletidae": "地蜂科", "Scoliidae": "土蜂科",
    "Chrysididae": "青蜂科", "Trichogrammatidae": "缨小蜂科",
    "Encyrtidae": "跳小蜂科", "Eulophidae": "小蜂科",
    "Pteromalidae": "金小蜂科", "Bethylidae": "螯蜂科",
    "Dryinidae": "螯蜂科", "Aphelinidae": "小蜂科",
    "Tiphiidae": "带花蜂科", "Mutillidae": "蚁科",
    # 直翅目
    "Acrididae": "剑角蝗科", "Acrididae ": "剑角蝗科",
    "Tetrigidae": "脊锥蝗科", "Gryllidae": "蟋蟀科",
    "Gryllotalpidae": "蝼蛄科", "Tettigoniidae": "螽斯科",
    "Gryllacrididae": "露螽科", "Pyrgomorphidae": "拟态蝗科",
    # 蜻蜓目
    "Libellulidae": "蜻科", "Coenagrionidae": "蟌科",
    "Aeshnidae": "晏蜓科", "Gomphidae": "春蜓科",
    "Macromiidae": "大蜓科", "Corduliidae": "伪蜻科",
    "Petaluridae": "大蜻科", "Cordulegastridae": "大蜓科",
    # 脉翅目
    "Chrysopidae": "绿草蛉科", "Hemerobiidae": "褐蛉科",
    "Myrmecophilidae": "蚁蛉科", "Ascalaphidae": "蚁蛉科",
    "Nemopteridae": "蝶蛉科",
    # 其他
    "Ephemerellidae": "小蜉科", "Baetidae": "四节蚊蚛科",
    "Heptageniidae": "扁蜉科", "Leptophlebiidae": "细蜉科",
    "Ectobiidae": "姬蠊科", "Blattellidae": "姬蠊科",
    "Blaberidae": "硕蠊科", "Termitidae": "白蚁科",
    "Mantidae": "螳科", "Amorphoscelidae": "螳科",
    "Ecteidae": "螳科", "Empusidae": "螳科",
    "Trichoptera_": "毛翅目",
    "Psocidae": "啮虫科", "Lepidopsocidae": "啮虫科",
    "Lachesillidae": "啮虫科", "Trogidae": "宽纹象甲科",
    "Anobiidae": "窃甲科", "Ptinidae": "窃甲科",
    "Nitidulidae": "露尾甲科", "Languriidae": "拟扁甲科",
    "Cybocephalidae": "负甲科", "Lagridae": "邻吉丁科",
    "Lathrididae": "姬花甲科", "Scolytidae": "小蠹科",
    "Bostrichidae": "长蠹科", "Lyctidae": "粉蠹科",
    "Bruchinae": "豆象科", "Cicindelinae": "虎甲科",
    "Eumenidae": "蜾蠃科", "Polyrhachidae": "刺蚁科",
    "Myrmicinae": "蚁科", "Formicinae": "蚁科",
    "Entomobryidae": "跳虫科", "Sminthuridae": "圆跳虫科",
    "Neanuridae": "长跳虫科", "Symphypleona": "球跳虫科",
}


def load_hier():
    if not os.path.exists(HIER):
        raise SystemExit(
            "缺少 GBIF 层级缓存：%s\n"
            "先运行：python tools/fetch_gbif_hierarchy.py" % HIER)
    with open(HIER, "r", encoding="utf-8") as f:
        raw = json.load(f)
    out = {}
    for g, v in raw.items():
        if not isinstance(v, dict):
            continue
        if v.get("_error") or v.get("_miss"):
            continue
        if v.get("family") and v.get("order"):
            out[g] = v
    # 人工核定覆盖 GBIF（GBIF 对长尾属覆盖不全）
    for g, v in MANUAL_GENUS.items():
        out[g] = dict(v)
    return out


def zh_for_order(latin, existing):
    """目的中文名。"""
    if latin in ORDER_ZH:
        return ORDER_ZH[latin]
    zh = existing.get(latin)
    if zh and zh != latin and "科" not in zh and "目" not in zh:
        return zh
    return latin + "目"


def zh_for_family(latin, existing):
    """科的中文名。"""
    if latin in FAMILY_ZH:
        return FAMILY_ZH[latin]
    zh = existing.get(latin)
    if zh and zh != latin and not zh.endswith("亚科"):
        # 库里已有的中文名如果像噪声（含"放"、"写成"、"现为"），仍视为不可用
        if not any(k in zh for k in ("放在", "写成", "现为", "原属", "亚科")):
            return zh
    return latin + "科"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", action="store_true", help="只看计划")
    ap.add_argument("--apply", action="store_true", help="落库")
    args = ap.parse_args()
    if not (args.report or args.apply):
        args.report = True

    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    hier = load_hier()

    # ---- 库里已有的科/目（按拉丁名索引）----
    ex_orders = {}
    for r in c.execute("""SELECT id, name_latin, name_zh FROM taxa
                           WHERE rank='order' AND name_latin IS NOT NULL"""):
        ex_orders[r["name_latin"].strip()] = r["name_zh"]
    ex_fams = {}
    for r in c.execute("""SELECT id, name_latin, name_zh FROM taxa
                          WHERE rank='family' AND name_latin IS NOT NULL"""):
        ex_fams[r["name_latin"].strip()] = r["name_zh"]

    # ---- 属清单 ----
    genera = {}
    for r in c.execute("""SELECT id, name_latin, name_zh FROM taxa
                           WHERE rank='genus'"""):
        genera[r["name_latin"].strip() if r["name_latin"] else ""] = r

    # ---- 属名订正：种名首词才是权威属名 ----
    #
    # 有些种被挂在截断属下（Xantho / Alphito / Call / Cono …），
    # 而真属要么不存在、要么是空壳。GBIF 认得首词是真属时，
    # 就把种迁到首词对应的属（必要时新建该属）。
    #
    # 判定依据：学名首词 + GBIF 名录里它是 GENUS 阶元。
    reassign = []
    for r in c.execute("""SELECT id, name_zh, name_latin, genus_id
                           FROM taxa WHERE rank='species'
                           AND name_latin IS NOT NULL"""):
        latin = (r["name_latin"] or "").strip()
        if " " not in latin:
            continue
        # 人工核定的学名订正（属名整体被 OCR 弄错）
        if latin in SPECIES_LATIN_FIX:
            latin = SPECIES_LATIN_FIX[latin]
        first = latin.split()[0]
        if len(first) < 3:
            continue
        cur_row = c.execute("""SELECT name_latin FROM taxa WHERE id=?""",
                            (r["genus_id"],)).fetchone()
        cur = (cur_row["name_latin"] or "").strip() if cur_row else ""
        if cur == first:
            continue
        # 首词必须是权威属名：GBIF 认它是属，或库里已有它
        if first not in genera and first not in hier:
            continue
        reassign.append({"species_id": r["id"],
                         "species_zh": r["name_zh"],
                         "species_latin": latin,
                         "from_genus": cur,
                         "to_genus": first})

    # ---- 规划 ----
    plan_genus = []      # (genus_id, family_id, order_id)
    new_fams = {}        # latin -> zh
    new_orders = {}      # latin -> zh
    unmatched = []       # GBIF 没覆盖的属
    fam_order = {}       # family_latin -> order_latin

    for gname, row in genera.items():
        info = hier.get(gname)
        if not info:
            unmatched.append(gname)
            continue
        fam, order = info["family"], info["order"]
        fam_order[fam] = order
        if fam not in ex_fams and fam not in new_fams:
            new_fams[fam] = zh_for_family(fam, ex_fams)
        if order not in ex_orders and order not in new_orders:
            new_orders[order] = zh_for_order(order, ex_orders)
        plan_genus.append((row["id"], gname, fam, order))

    print("=" * 66)
    print("分类层级连接 · 计划")
    print("=" * 66)
    print("属总数            : %d" % len(genera))
    print("GBIF 有归属       : %d" % len(plan_genus))
    print("GBIF 未覆盖       : %d" % len(unmatched))
    print("需新建科          : %d" % len(new_fams))
    print("需新建目          : %d" % len(new_orders))
    print("涉及科合计        : %d" % len(set(f for _, _, f, _ in plan_genus)))
    print("涉及目合计        : %d" % len(set(o for _, _, _, o in plan_genus)))
    print("属名订正（迁种）  : %d" % len(reassign))
    print()

    if reassign:
        print("--- 属名订正（种迁到真属）---")
        for p in reassign:
            print("  #%-5s %-20s %-30s %-14s -> %s"
                  % (p["species_id"], p["species_zh"] or "",
                     p["species_latin"] or "", p["from_genus"] or "?",
                     p["to_genus"]))
        print()

    if new_orders:
        print("--- 将新建的目 ---")
        for o, zh in sorted(new_orders.items()):
            print("  %-24s %s" % (o, zh))
    if new_fams:
        print("--- 将新建的科（前 40）---")
        for i, (f, zh) in enumerate(sorted(new_fams.items())):
            if i >= 40:
                print("  ... 共 %d 个" % len(new_fams))
                break
            print("  %-26s %s" % (f, zh))
    if unmatched:
        print("--- GBIF 未覆盖的属（前 30）---")
        for g in unmatched[:30]:
            print("  ", g)
        if len(unmatched) > 30:
            print("  ... 共 %d 个" % len(unmatched))
    print()

    if not args.apply:
        print("（这是 --report 报告，未写库。用 --apply 落库）")
        c.close()
        return 0

    # ================= 落库 =================
    print("=" * 66)
    print("开始落库…")
    print("=" * 66)
    snap = os.path.join(ROOT, "db", "naturalist.db.bak_before_link")
    db_snapshot.snapshot(snap)
    print("快照 -> %s" % snap)

    # 0) 属名订正 + 清空属 —— 必须走在建科/建目之前，
    #    否则像 Decapoda（甲壳类）这种错误归属会凭空造出一个目。
    if reassign:
        gid_of = {}
        for r in c.execute("""SELECT id, name_latin FROM taxa
                              WHERE rank='genus'"""):
            gid_of[(r["name_latin"] or "").strip()] = r["id"]
        made = 0
        for p in reassign:
            tgt = p["to_genus"]
            old_latin = p["species_latin"]
            if old_latin in SPECIES_LATIN_FIX:
                c.execute("""UPDATE taxa SET name_latin=?,
                              updated_at=datetime('now') WHERE id=?""",
                          (SPECIES_LATIN_FIX[old_latin], p["species_id"]))
            if tgt not in gid_of:
                zh = MANIFOLD_ZH.get(tgt)
                if not zh:
                    for row in c.execute(
                            """SELECT name_zh FROM taxa WHERE rank='genus'
                               AND name_latin=?""", (tgt,)):
                        zh = row["name_zh"]
                        break
                zh = zh or tgt
                cur = c.execute(
                    """INSERT INTO taxa (rank, name_zh, name_latin, rank_level,
                                        created_at, updated_at)
                       VALUES ('genus', ?, ?, 4, datetime('now'),
                               datetime('now'))""", (zh, tgt))
                gid_of[tgt] = cur.lastrowid
                made += 1
            c.execute("""UPDATE taxa SET genus_id=?,
                          updated_at=datetime('now') WHERE id=?""",
                      (gid_of[tgt], p["species_id"]))
            c.execute("""INSERT OR IGNORE INTO genus_members
                          (genus_id, species_id) VALUES (?, ?)""",
                      (gid_of[tgt], p["species_id"]))
        print("属名订正迁种: %d（新建真属 %d）" % (len(reassign), made))

        # 迁完后失去全部成员的属成了空壳，删掉
        emptied = []
        for gname, gid in list(gid_of.items()):
            n = c.execute("""SELECT COUNT(*) FROM taxa WHERE genus_id=?
                              AND rank='species'""", (gid,)).fetchone()[0]
            if n == 0:
                emptied.append((gname, gid))
        for gname, gid in emptied:
            c.execute("DELETE FROM genus_members WHERE genus_id=?", (gid,))
            c.execute("DELETE FROM taxa WHERE id=? AND rank='genus'", (gid,))
        print("删除空属: %d" % len(emptied))

        # 重新规划（属变了，科和目的集合也跟着变）
        genera = {}
        for r in c.execute("""SELECT id, name_latin, name_zh FROM taxa
                              WHERE rank='genus'"""):
            genera[(r["name_latin"] or "").strip()] = r
        plan_genus = []
        new_fams = {}
        new_orders = {}
        unmatched = []
        fam_order = {}
        for gname, row in genera.items():
            info = hier.get(gname)
            if not info:
                unmatched.append(gname)
                continue
            fam, order = info["family"], info["order"]
            fam_order[fam] = order
            if fam not in ex_fams and fam not in new_fams:
                new_fams[fam] = zh_for_family(fam, ex_fams)
            if order not in ex_orders and order not in new_orders:
                new_orders[order] = zh_for_order(order, ex_orders)
            plan_genus.append((row["id"], gname, fam, order))

    # 1) 新建目
    oid_of = {}
    for r in c.execute("""SELECT id, name_latin FROM taxa WHERE rank='order'"""):
        oid_of[r["name_latin"].strip()] = r["id"]
    for o, zh in new_orders.items():
        cur = c.execute(
            """INSERT INTO taxa (rank, name_zh, name_latin, rank_level,
                                created_at, updated_at)
               VALUES ('order', ?, ?, 2, datetime('now'), datetime('now'))""",
            (zh, o))
        oid_of[o] = cur.lastrowid
    print("新建目: %d" % len(new_orders))

    # 2) 新建科
    fid_of = {}
    for r in c.execute("""SELECT id, name_latin FROM taxa WHERE rank='family'"""):
        fid_of[r["name_latin"].strip()] = r["id"]
    for f, zh in new_fams.items():
        cur = c.execute(
            """INSERT INTO taxa (rank, name_zh, name_latin, rank_level,
                                created_at, updated_at)
               VALUES ('family', ?, ?, 3, datetime('now'), datetime('now'))""",
            (zh, f))
        fid_of[f] = cur.lastrowid
    print("新建科: %d" % len(new_fams))

    # 3) 修正已有科的中文名（OCR 噪声 -> 规范名）
    fixed_zh = 0
    for f, zh in new_fams.items():
        pass
    for f, fid in fid_of.items():
        row = c.execute("SELECT name_zh, name_latin FROM taxa WHERE id=?",
                        (fid,)).fetchone()
        if not row:
            continue
        zh = row["name_zh"]
        bad = (not zh) or zh == row["name_latin"] or any(
            k in zh for k in ("放在", "写成", "现为", "原属", "亚科", "��"))
        if bad:
            good = zh_for_family(f, ex_fams)
            c.execute("UPDATE taxa SET name_zh=?, updated_at=datetime('now') "
                      "WHERE id=?", (good, fid))
            fixed_zh += 1
    print("修正科中文名: %d" % fixed_zh)

    # 4) 写三层指针
    now = "datetime('now')"
    n_g = 0
    for gid, gname, fam, order in plan_genus:
        fid = fid_of.get(fam)
        oid = oid_of.get(order)
        if not fid or not oid:
            continue
        c.execute(
            """UPDATE taxa SET parent_id=?, family_id=?, order_id=?,
                   updated_at=datetime('now') WHERE id=?""",
            (fid, fid, oid, gid))
        n_g += 1
    print("连接属: %d" % n_g)

    n_f = 0
    for fam, order in fam_order.items():
        fid, oid = fid_of.get(fam), oid_of.get(order)
        if not fid or not oid:
            continue
        c.execute(
            """UPDATE taxa SET parent_id=?, family_id=?, order_id=?,
                   updated_at=datetime('now') WHERE id=?""",
            (oid, oid, oid, fid))
        n_f += 1
    print("连接科: %d" % n_f)

    # 5) 种 -> 属
    n_s = 0
    for r in c.execute("""SELECT id, genus_id FROM taxa
                           WHERE rank='species' AND genus_id IS NOT NULL""").fetchall():
        g = c.execute("SELECT parent_id, family_id, order_id FROM taxa WHERE id=?",
                      (r["genus_id"],)).fetchone()
        if not g or not g["parent_id"]:
            continue
        c.execute(
            """UPDATE taxa SET parent_id=?, family_id=?, order_id=?,
                   updated_at=datetime('now') WHERE id=?""",
            (r["genus_id"], g["parent_id"], g["order_id"], r["id"]))
        n_s += 1
    print("连接种: %d" % n_s)

    c.commit()

    # 6) 报告待定项
    pend = {"unmatched_genera": unmatched,
            "generated_family_zh": {k: v for k, v in new_fams.items()
                                    if v.endswith("科") and v == k + "科"},
            "generated_order_zh": {k: v for k, v in new_orders.items()
                                   if v == k + "目"}}
    with open(PENDING, "w", encoding="utf-8") as f:
        json.dump(pend, f, ensure_ascii=False, indent=1)
    print("待定清单 -> %s" % PENDING)

    print()
    print("=" * 66)
    print("完成")
    print("=" * 66)
    for r in c.execute("""SELECT rank, COUNT(*) n,
                                 SUM(CASE WHEN parent_id IS NOT NULL THEN 1 ELSE 0 END) linked
                          FROM taxa GROUP BY rank ORDER BY rank_level"""):
        print("  %-10s 共 %4d  已连层级 %4d" % (r["rank"], r["n"], r["linked"]))
    c.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
