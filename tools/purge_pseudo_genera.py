# -*- coding: utf-8 -*-
"""
清理伪属条目与错误的 genus_members 关系
=================================================
背景
----
历史入库时，OCR 把属名截断成前缀（如 Cicindel / Lyct / Tricho），
引擎据此反推出"伪属"条目，并把上级分类（目/科）当成成员连了进去：

    genus #3293 Cicindel  --(成员)-->  family #2241 亚科
    genus #28   Ortho     --(成员)-->  order  #29   直翅目
    genus #2234 Coleop    --(成员)-->  order  #427  Coleoptera目

这些关系全是假的，会污染"同属"检索和干扰项生成。

处理
----
1. 删除所有 genus -> 非 species 的 genus_members 行（46 条）
2. genus_members 指向 order/family 的伪属条目直接删除（本身无意义）
3. 伪属里若含真正的物种成员，则保留属；否则删除空壳属
4. 顺带修正被 OCR 弄坏的目/科拉丁名（"Hemip tera" -> Hemiptera）
"""
import argparse
import os
import shutil
import sqlite3
import sys
import time

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "db", "naturalist.db")
NOW = time.strftime("%Y-%m-%d %H:%M:%S")

# OCR 把分类阶元拉丁名拆开了，常见形态是 "Hemip tera" / "Coleop tera"
LATIN_FIX = {
    "Hemip tera": "Hemiptera",
    "Coleop tera": "Coleoptera",
    "Ortho ptera": "Orthoptera",
    "Neurop tera": "Neuroptera",
    "Lepidop tera": "Lepidoptera",
    "Dermaptera": "Dermaptera",
}


def log_merge(conn, src, dst, action, detail):
    conn.execute(
        """INSERT INTO merge_log(target_taxon_id,incoming,incoming_key,match_type,
                                 score,action,detail,created_at)
           VALUES(?,?,?,?,?,?,?,?)""",
        (dst, "taxon:%s" % src, str(src), "manual", 1.0, action, detail, NOW),
    )


def backup():
    bak = DB + ".bak_pseudogenera_%s" % time.strftime("%Y%m%d_%H%M%S")
    shutil.copy2(DB, bak)
    return bak


def purge_bad_members(conn):
    """删除指向非物种的 genus_members 行。"""
    rows = conn.execute(
        """SELECT gm.rowid, gm.genus_id, gm.species_id,
                  g.rank g_rank, g.name_zh g_zh,
                  s.rank s_rank, s.name_zh s_zh
           FROM genus_members gm
           JOIN taxa g ON g.id = gm.genus_id
           JOIN taxa s ON s.id = gm.species_id
           WHERE s.rank <> 'species'"""
    ).fetchall()
    print("[1] genus_members 指向非物种: %d" % len(rows))
    for r in rows:
        print("    删除 #%s(%s) -> #%s(%s)" %
              (r["genus_id"], r["g_zh"], r["species_id"], r["s_zh"]))
        conn.execute("DELETE FROM genus_members WHERE rowid=?", (r["rowid"],))
        log_merge(conn, r["species_id"], r["genus_id"], "gm_purge",
                  "成员不是物种，删除错误成员关系")
    conn.commit()
    return len(rows)


def purge_non_genus_members(conn):
    """genus_members 指向非属条目（目/科）——整行删除。"""
    rows = conn.execute(
        """SELECT gm.rowid, gm.genus_id, gm.species_id, g.name_zh, g.rank
           FROM genus_members gm JOIN taxa g ON g.id = gm.genus_id
           WHERE g.rank <> 'genus'"""
    ).fetchall()
    print("[2] genus_members 指向非属条目: %d" % len(rows))
    for r in rows:
        print("    删除 #%s(%s, %s) 成员关系" % (r["genus_id"], r["name_zh"], r["rank"]))
        conn.execute("DELETE FROM genus_members WHERE rowid=?", (r["rowid"],))
        log_merge(conn, r["species_id"], r["genus_id"], "gm_purge",
                  "属条目等级不是 genus，删除成员关系")
    conn.commit()
    return len(rows)


def drop_empty_pseudo_genera(conn):
    """删除没有任何物种成员的伪属条目。"""
    rows = conn.execute(
        """SELECT t.id, t.name_zh, t.name_latin FROM taxa t
           WHERE t.rank='genus'
             AND NOT EXISTS (SELECT 1 FROM genus_members gm WHERE gm.genus_id=t.id)
             AND NOT EXISTS (SELECT 1 FROM taxa s WHERE s.genus_id=t.id)"""
    ).fetchall()
    print("[3] 无成员的伪属条目: %d" % len(rows))
    for r in rows:
        print("    删除 #%s %s (%s)" % (r["id"], r["name_zh"], r["name_latin"]))
        log_merge(conn, r["id"], None, "genus_drop", "无物种成员的空壳属条目")
        conn.execute("DELETE FROM taxa WHERE id=?", (r["id"],))
    conn.commit()
    return len(rows)


def fix_rank_latin(conn):
    """修复被 OCR 拆开的分类阶元拉丁名。"""
    print("[4] 分类阶元拉丁名修正:")
    n = 0
    for bad, good in LATIN_FIX.items():
        cur = conn.execute(
            "UPDATE taxa SET name_latin=? WHERE name_latin=? AND rank<>'species'",
            (good, bad))
        if cur.rowcount:
            print("    %s -> %s (%d 行)" % (bad, good, cur.rowcount))
            n += cur.rowcount
    if not n:
        print("    无需修正")
    conn.commit()
    return n


def fix_pseudo_order_names(conn):
    """伪属条目 'Hemiptera目' 的中文名带"目"字，但 rank 其实是 order；
    保留即可，这里只做展示性校正。"""
    pass


def verify(conn):
    print()
    print("=== 校验 ===")
    ok = True
    checks = [
        ("genus_members 指向缺失 taxa",
         """SELECT COUNT(*) FROM genus_members gm LEFT JOIN taxa g ON g.id=gm.genus_id
            WHERE g.id IS NULL"""),
        ("genus_members 指向非属",
         """SELECT COUNT(*) FROM genus_members gm JOIN taxa g ON g.id=gm.genus_id
            WHERE g.rank<>'genus'"""),
        ("genus_members 指向非物种",
         """SELECT COUNT(*) FROM genus_members gm JOIN taxa s ON s.id=gm.species_id
            WHERE s.rank<>'species'"""),
        ("物种 genus_id 悬空",
         """SELECT COUNT(*) FROM taxa t LEFT JOIN taxa g ON g.id=t.genus_id
            WHERE t.rank='species' AND t.genus_id IS NOT NULL AND g.id IS NULL"""),
        ("物种 genus_id 指向非属",
         """SELECT COUNT(*) FROM taxa t JOIN taxa g ON g.id=t.genus_id
            WHERE t.rank='species' AND g.rank<>'genus'"""),
        ("重复的属拉丁名",
         """SELECT COUNT(*) FROM (SELECT name_latin FROM taxa WHERE rank='genus'
            AND name_latin IS NOT NULL GROUP BY name_latin HAVING COUNT(*)>1)"""),
    ]
    for label, sql in checks:
        n = conn.execute(sql).fetchone()[0]
        if n:
            ok = False
        print("  %s%-28s %d" % ("OK " if n == 0 else "!! ", label, n))

    print()
    print("--- 统计 ---")
    for r in conn.execute("SELECT rank,COUNT(*) n FROM taxa GROUP BY rank ORDER BY n DESC"):
        print("    %-10s %d" % (r["rank"], r["n"]))
    print("    genus_members %d" %
          conn.execute("SELECT COUNT(*) FROM genus_members").fetchone()[0])
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row

    if not args.apply:
        print("=== 报告模式 ===")
        print("[1] 指向非物种:",
              conn.execute("""SELECT COUNT(*) FROM genus_members gm JOIN taxa s ON s.id=gm.species_id
                              WHERE s.rank<>'species'""").fetchone()[0])
        print("[2] 指向非属:",
              conn.execute("""SELECT COUNT(*) FROM genus_members gm JOIN taxa g ON g.id=gm.genus_id
                              WHERE g.rank<>'genus'""").fetchone()[0])
        print("[3] 无成员伪属:",
              conn.execute("""SELECT COUNT(*) FROM taxa t WHERE t.rank='genus'
                              AND NOT EXISTS(SELECT 1 FROM genus_members gm WHERE gm.genus_id=t.id)
                              AND NOT EXISTS(SELECT 1 FROM taxa s WHERE s.genus_id=t.id)""").fetchone()[0])
        conn.close()
        return 0

    bak = backup()
    print("备份:", bak)
    purge_bad_members(conn)
    purge_non_genus_members(conn)
    drop_empty_pseudo_genera(conn)
    fix_rank_latin(conn)
    ok = verify(conn)
    conn.commit()
    conn.close()
    print()
    print("=== 完成 ===" if ok else "=== 完成（仍有残留）===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
