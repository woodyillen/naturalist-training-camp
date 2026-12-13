# -*- coding: utf-8 -*-
"""人工核定：学名 OCR 错位导致属链接错误的 3 个物种。

背景
----
OCR 把空格插在了错误的位置（或吞掉了字母），导致：
  1) 学名本身错位（"Alphito phagusbifasciatus"）
  2) 属链接错位（种被挂到了同名相近的属下面）

自动切分只能猜，猜错就会把错的学名写进库。
所以这 3 条按权威文献人工核定。

核定依据（见注释里的链接）
--------------------------
二带粉菌甲  Alphitophagus bifasciatus (Say, 1824)
  - GBIF: https://www.gbif.org/taxon/LJHDC
  - BugGuide: Two-banded Fungus Beetle
  - 农研机构食品害虫サイト: フタオビツヤゴミムシダマシ
  注意属名是 Alphitophagus，不是 Alphitobius。

姬夜蛾  Phyllophila obliterata (Rambur, 1833)
  - 维基百科「姬夜蛾属」: 属为 Phyllophila
  - euroleps / lepidoptera.eu / Lepiforum 一致
  注意属名是 Phyllophila，不是 Phyllodes。

红羽舟蛾  Pterostoma hoenei
  - 属名 Fterostoma 掉了首字母 P（OCR 吞字）
"""
import os
import sys
import sqlite3

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "db", "naturalist.db")

# taxon_id -> (新学名, 属拉丁名, 属中文名)
CURATED = {
    707: ("Alphitophagus bifasciatus", "Alphitophagus", "粉菌甲属"),
    1707: ("Phyllophila obliterata", "Phyllophila", "姬夜蛾属"),
    3025: ("Pterostoma hoenei", "Pterostoma", "羽舟蛾属"),
}

# 属条目的中文名 -> 新中文名（若已存在同名属则复用）
GENUS_ZH_FIX = {
    "Phyllodes": "姬夜蛾属",
}


def main():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row

    print("=== 待核定的种条目 ===")
    for tid, (lat, g, gzh) in CURATED.items():
        r = conn.execute(
            "SELECT id,name_zh,name_latin,rank,genus_id FROM taxa WHERE id=?",
            (tid,)).fetchone()
        print("  id=%-6s %-12s 旧学名=%-30s 属id=%s"
              % (tid, r["name_zh"], r["name_latin"], r["genus_id"]))

    if "--apply" not in sys.argv:
        print()
        print("(dry-run，加 --apply 执行)")
        conn.close()
        return 0

    for tid, (lat, g, gzh) in CURATED.items():
        r = conn.execute(
            "SELECT name_latin FROM taxa WHERE id=?", (tid,)).fetchone()
        old = r["name_latin"]

        # 1) 找（或建）目标属条目
        gid = conn.execute(
            "SELECT id FROM taxa WHERE rank='genus' AND name_latin=?",
            (g,)).fetchone()
        if gid:
            gid = gid["id"]
        else:
            # 找一个中文名匹配的属条目（可能拉丁名当时是错的）
            cand = conn.execute(
                "SELECT id,name_latin FROM taxa WHERE rank='genus' "
                "AND name_zh=?", (gzh,)).fetchone()
            if cand:
                gid = cand["id"]
                print("  复用属条目 id=%s (%s -> %s)"
                      % (gid, cand["name_latin"], g))
                conn.execute(
                    "UPDATE taxa SET name_latin=?, updated_at=datetime('now') "
                    "WHERE id=?", (g, gid))
            else:
                cur = conn.execute(
                    "INSERT INTO taxa (rank,name_zh,name_latin,rank_level,created_at)"
                    " VALUES ('genus',?,?,?,datetime('now'))",
                    (gzh, g, 60))
                gid = cur.lastrowid
                print("  新建属条目 id=%s %s (%s)" % (gid, gzh, g))

        # 2) 修种条目的学名与属链接
        conn.execute(
            "UPDATE taxa SET name_latin=?, genus_id=?, "
            "updated_at=datetime('now') WHERE id=?", (lat, gid, tid))
        # 3) 记录旧学名为异名
        conn.execute(
            "INSERT OR IGNORE INTO latin_aliases "
            "(taxon_id,alias,raw_form,source) VALUES (?,?,?,'curated')",
            (tid, old.replace(" ", ""), old))
        # 4) 更新 genus_members
        conn.execute("DELETE FROM genus_members WHERE species_id=?", (tid,))
        conn.execute(
            "INSERT OR IGNORE INTO genus_members (genus_id,species_id) "
            "VALUES (?,?)", (gid, tid))
        print("  已修正 id=%s -> %s (属 id=%s %s)"
              % (tid, lat, gid, g))

    conn.commit()

    print()
    print("=== 复查 ===")
    for tid, (lat, g, gzh) in CURATED.items():
        r = conn.execute(
            "SELECT name_zh,name_latin,genus_id FROM taxa WHERE id=?",
            (tid,)).fetchone()
        gl = conn.execute(
            "SELECT name_zh,name_latin FROM taxa WHERE id=?",
            (r["genus_id"],)).fetchone()
        print("  %-12s %-30s 属=%s(%s)"
              % (r["name_zh"], r["name_latin"], gl["name_zh"], gl["name_latin"]))

    # 重新生成 FTS 索引
    print()
    try:
        conn.execute("INSERT INTO taxa_fts(taxa_fts) VALUES('rebuild')")
        conn.commit()
        print("FTS 索引已重建")
    except Exception as e:
        print("FTS 重建失败:", e)

    conn.close()
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
