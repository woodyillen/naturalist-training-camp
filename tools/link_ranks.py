"""
博物学家 · 补上层级（目 -> 纲 -> 界）
====================================
库里有 17 个目，但目之上是空的（parent_id = NULL）。
这不是错误 —— 物种分类还有「纲」「界」两级没建。

补上之后，从任一物种往上走可以拿到完整的
    物种 -> 属 -> 科 -> 目 -> 纲 -> 界

纲的划分按昆虫分类惯例：
    昆虫纲 Insecta        —— 绝大多数目
    弹尾纲 Collembola   —— 跳虫目（弹尾目）
    蛛形纲 Arachnida     —— 蜱螨目
    多足纲 Myriapoda    —— 唇足目（如果有）

界统一为 动物界 Animalia。

用法：
    python tools/link_ranks.py --report
    python tools/link_ranks.py --apply
"""
import argparse
import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8")

import db_snapshot

DB = os.path.join(ROOT, "db", "naturalist.db")

# 目 -> 纲
ORDER_CLASS = {
    # 弹尾纲（不算真正的昆虫，但图鉴收录了跳虫）
    "Entomobryomorpha": ("Collembola", "弹尾纲"),
    # 蛛形纲（蜱螨）
    "Acari": ("Arachnida", "蛛形纲"),
    # 多足纲
    "Chilopoda": ("Myriapoda", "多足纲"),
}

# 旧版把「弹尾目」建成了名为 Collembola 的目级条目，但 Collembola
# 在分类学上是**纲**名。真正的目是 Entomobryomorpha（跳虫目）。
# 那个旧条目下面没有种，直接删掉，由本脚本按纲重建。
# （种子 id 4 = "Collembola / 弹尾目"，空壳）
LEGACY_COLLEMBOLA_ORDER = 4

CLASS_ZH = {
    "Insecta": "昆虫纲",
    "Collembola": "弹尾纲",
    "Arachnida": "蛛形纲",
    "Myriapoda": "多足纲",
    "Diplopoda": "倍足纲",
}

KINGDOM = ("Animalia", "动物界")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    if not (args.report or args.apply):
        args.report = True

    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row

    orders = c.execute("""SELECT id, name_latin, name_zh, parent_id
                           FROM taxa WHERE rank='order'""").fetchall()

    plan = []
    for o in orders:
        lat = (o["name_latin"] or "").strip()
        cls_lat, cls_zh = ORDER_CLASS.get(lat, ("Insecta", "昆虫纲"))
        plan.append((o["id"], lat, o["name_zh"], cls_lat, cls_zh))

    print("=" * 60)
    print("补上层级（目 -> 纲 -> 界）· 计划")
    print("=" * 60)
    print("现有目: %d" % len(orders))
    print()
    by_cls = {}
    for _, lat, zh, cl, clzh in plan:
        by_cls.setdefault((cl, clzh), []).append((lat, zh))
    for (cl, clzh), items in sorted(by_cls.items()):
        print("  %s (%s) —— %d 个目" % (clzh, cl, len(items)))
        for lat, zh in items:
            print("      %-22s %s" % (lat, zh or ""))

    if not args.apply:
        print()
        print("（--report，未写库）")
        c.close()
        return 0

    print()
    print("=" * 60)
    print("落库中…")
    print("=" * 60)
    snap = os.path.join(ROOT, "db", "naturalist.db.bak_before_ranks")
    db_snapshot.snapshot(snap)
    print("快照 -> %s" % snap)

    # 0) 删掉旧的空壳目（Collembola 弹尾目）—— 该名在分类学上是纲名
    legacy = c.execute("""SELECT id, name_latin FROM taxa
                           WHERE id=?""", (LEGACY_COLLEMBOLA_ORDER,)).fetchone()
    if legacy:
        n_spec = c.execute("""SELECT COUNT(*) FROM taxa
                              WHERE rank='species'
                                AND (order_id=? OR family_id=?)""",
                            (legacy["id"], legacy["id"])).fetchone()[0]
        if n_spec == 0:
            c.execute("DELETE FROM taxa WHERE id=?", (legacy["id"],))
            print("删除旧空壳目: %s (#%d)"
                  % (legacy["name_latin"], legacy["id"]))
        else:
            print("旧目 %s 下还有 %d 个种，保留"
                  % (legacy["name_latin"], n_spec))

    # 1) 纲
    cid_of = {}
    for r in c.execute("""SELECT id, name_latin FROM taxa WHERE rank='class'"""):
        cid_of[(r["name_latin"] or "").strip()] = r["id"]
    made_cls = 0
    for cl, clzh in sorted({(c_, z) for _, _, _, c_, z in plan}):
        if cl in cid_of:
            continue
        cur = c.execute(
            """INSERT INTO taxa (rank, name_zh, name_latin, rank_level,
                                created_at, updated_at)
               VALUES ('class', ?, ?, 1, datetime('now'), datetime('now'))""",
            (clzh, cl))
        cid_of[cl] = cur.lastrowid
        made_cls += 1
    print("新建纲: %d" % made_cls)

    # 2) 界
    kid_of = {}
    for r in c.execute("""SELECT id, name_latin FROM taxa WHERE rank='kingdom'"""):
        kid_of[(r["name_latin"] or "").strip()] = r["id"]
    if KINGDOM[0] not in kid_of:
        cur = c.execute(
            """INSERT INTO taxa (rank, name_zh, name_latin, rank_level,
                                created_at, updated_at)
               VALUES ('kingdom', ?, ?, 0, datetime('now'), datetime('now'))""",
            (KINGDOM[1], KINGDOM[0]))
        kid_of[KINGDOM[0]] = cur.lastrowid
        print("新建界: %d" % 1)
    else:
        print("界已存在")

    # 3) 纲挂界
    for cl, cid in cid_of.items():
        c.execute("""UPDATE taxa SET parent_id=?, updated_at=datetime('now')
                      WHERE id=?""", (kid_of[KINGDOM[0]], cid))

    # 4) 目挂纲
    linked = 0
    for oid, lat, zh, cl, clzh in plan:
        c.execute("""UPDATE taxa SET parent_id=?, updated_at=datetime('now')
                      WHERE id=?""", (cid_of[cl], oid))
        linked += 1
    print("目挂纲: %d" % linked)

    # 5) 科挂目
    #
    # 科自己不一定记了 order_id（那是种的字段），但它下面的属记了
    # order_id —— 属的 order_id 就是这个科所属的目。
    linked_f = 0
    for r in c.execute("""SELECT f.id FROM taxa f
                           WHERE f.rank='family' AND f.parent_id IS NULL""").fetchall():
        row = c.execute("""SELECT g.order_id FROM taxa g
                            WHERE g.rank='genus' AND g.family_id=?
                              AND g.order_id IS NOT NULL LIMIT 1""",
                         (r["id"],)).fetchone()
        if row:
            c.execute("""UPDATE taxa SET parent_id=?,
                          updated_at=datetime('now') WHERE id=?""",
                      (row["order_id"], r["id"]))
            linked_f += 1
    print("科挂目: %d" % linked_f)

    # 6) 属挂科
    linked_g = 0
    for r in c.execute("""SELECT g.id, g.family_id, g.parent_id FROM taxa g
                           WHERE g.rank='genus' AND g.family_id IS NOT NULL"""):
        if r["parent_id"]:
            continue
        c.execute("""UPDATE taxa SET parent_id=?, updated_at=datetime('now')
                      WHERE id=?""", (r["family_id"], r["id"]))
        linked_g += 1
    print("属挂科: %d" % linked_g)

    c.commit()

    print()
    print("--- 层级链验证 ---")
    n = c.execute("""SELECT COUNT(*) FROM taxa s
                     JOIN taxa g ON g.id=s.genus_id
                     JOIN taxa f ON f.id=g.family_id
                     JOIN taxa o ON o.id=f.order_id
                     JOIN taxa cl ON cl.id=o.parent_id
                     JOIN taxa k ON k.id=cl.parent_id
                     WHERE s.rank='species'""").fetchone()[0]
    print("  完整链路(种->属->科->目->纲->界)的物种: %d / %d"
          % (n, c.execute("""SELECT COUNT(*) FROM taxa
                              WHERE rank='species'""").fetchone()[0]))
    c.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
