# -*- coding: utf-8 -*-
"""
修复 GBIF 校正后遗留的引用完整性问题
================================================
1. genus_members 误指向 order/family 条目 -> 重复目条目合并 + 伪属条目归位
2. 物种的 genus_id 指向已删除的属 -> 重建属条目
3. 残留空名 / 占位名 stub -> 列出待人工核对

所有改动写入 merge_log，可回溯。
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


def log_merge(conn, src, dst, action, detail):
    """写入 merge_log。真实 schema 无 source_taxon_id 列，
    来源用 incoming 承载，目标用 target_taxon_id。"""
    conn.execute(
        """INSERT INTO merge_log(target_taxon_id,incoming,incoming_key,match_type,
                                 score,action,detail,created_at)
           VALUES(?,?,?,?,?,?,?,?)""",
        (dst, "taxon:%s" % src, str(src), "manual", 1.0, action, detail, NOW),
    )


def backup():
    bak = DB + ".bak_integrity_%s" % time.strftime("%Y%m%d_%H%M%S")
    shutil.copy2(DB, bak)
    return bak


def find_or_create_genus(conn, genus_latin):
    """按拉丁属名找属条目，没有就建一个。"""
    if not genus_latin:
        return None
    row = conn.execute(
        "SELECT id FROM taxa WHERE rank='genus' AND name_latin=?",
        (genus_latin,)).fetchone()
    if row:
        return row["id"]
    cur = conn.execute(
        "INSERT INTO taxa(rank,name_zh,name_latin,rank_level,notes,created_at,updated_at)"
        " VALUES('genus',?,?,?,?,?,?)",
        (genus_latin + "属", genus_latin, 4, "由种名反推的属条目", NOW, NOW),
    )
    return cur.lastrowid


def fix_non_genus_members(conn):
    """genus_members 指向非 genus 等级的条目。

    实际数据里出现的是 order -> order 的错误关系：
      #78 Hemiptera目（由种名反推产生的伪属）-> #79 半翅目（真正的目条目）
    这类关系应删除，同时把伪属条目并入真正的目条目。
    """
    rows = conn.execute(
        """SELECT gm.genus_id, g.rank, g.name_zh, g.name_latin, gm.species_id,
                  s.name_zh s_zh, s.name_latin s_lat, s.rank s_rank
           FROM genus_members gm
           JOIN taxa g ON g.id = gm.genus_id
           JOIN taxa s ON s.id = gm.species_id
           WHERE g.rank <> 'genus'"""
    ).fetchall()
    print("[1] genus_members 指向非属条目: %d" % len(rows))
    if not rows:
        return 0
    for r in rows:
        old_gid = r["genus_id"]
        sid = r["species_id"]
        s_rank = r["s_rank"]

        # 情形 A：两端同等级（order->order / family->family）
        if s_rank == r["rank"]:
            keep, drop = (sid, old_gid) if old_gid > sid else (old_gid, sid)
            for col in ("name_latin", "notes", "raw_description"):
                dv = conn.execute("SELECT %s FROM taxa WHERE id=?" % col,
                                  (drop,)).fetchone()[0]
                kv = conn.execute("SELECT %s FROM taxa WHERE id=?" % col,
                                  (keep,)).fetchone()[0]
                if not kv and dv:
                    conn.execute("UPDATE taxa SET %s=? WHERE id=?" % col, (dv, keep))
            conn.execute("UPDATE taxa SET parent_id=? WHERE parent_id=?", (keep, drop))
            conn.execute("UPDATE taxa SET genus_id=? WHERE genus_id=?", (keep, drop))
            conn.execute("UPDATE taxa SET family_id=? WHERE family_id=?", (keep, drop))
            conn.execute("UPDATE taxa SET order_id=? WHERE order_id=?", (keep, drop))
            conn.execute("UPDATE genus_members SET genus_id=? WHERE genus_id=?",
                         (keep, drop))
            conn.execute("UPDATE genus_members SET species_id=? WHERE species_id=?",
                         (keep, drop))
            conn.execute("DELETE FROM genus_members WHERE genus_id=? AND species_id=?",
                         (old_gid, sid))
            conn.execute("DELETE FROM taxa WHERE id=?", (drop,))
            log_merge(conn, drop, keep, "taxon_merge",
                      "重复的 %s 条目并入 #%s" % (r["rank"], keep))
            print("    #%s %s 并入 #%s %s（重复的%s条目）"
                  % (drop, r["name_zh"], keep, r["s_zh"], r["rank"]))
            continue

        # 情形 B：伪属 -> 真物种，学名可推出属名 -> 归位
        lat = (r["s_lat"] or "").strip()
        gen = lat.split()[0] if lat else ""
        gid = find_or_create_genus(conn, gen)
        if gid is None:
            conn.execute("DELETE FROM genus_members WHERE genus_id=? AND species_id=?",
                         (old_gid, sid))
            log_merge(conn, sid, None, "gm_drop", "非属条目且无法推断属名")
            print("    #%s -> #%s 成员关系删除（无法推断属名）" % (old_gid, sid))
            continue
        # 若目标属已有该物种，先删旧关系，避免 UNIQUE 冲突
        exists = conn.execute(
            "SELECT 1 FROM genus_members WHERE genus_id=? AND species_id=?",
            (gid, sid)).fetchone()
        if exists:
            conn.execute("DELETE FROM genus_members WHERE genus_id=? AND species_id=?",
                         (old_gid, sid))
        else:
            conn.execute(
                "UPDATE genus_members SET genus_id=? WHERE genus_id=? AND species_id=?",
                (gid, old_gid, sid))
        conn.execute("UPDATE taxa SET genus_id=? WHERE id=?", (gid, sid))
        log_merge(conn, old_gid, gid, "gm_repoint",
                  "成员关系从 #%s(%s) 归位到 #%s" % (old_gid, r["name_zh"], gid))
        print("    #%s %s -> #%s (species #%s %s)" %
              (old_gid, r["name_zh"], gid, sid, r["s_zh"]))
    conn.commit()
    return len(rows)


def fix_missing_genus(conn):
    """物种 genus_id 指向不存在的属。"""
    rows = conn.execute(
        """SELECT t.id, t.name_zh, t.name_latin, t.genus_id
           FROM taxa t LEFT JOIN taxa g ON g.id = t.genus_id
           WHERE t.rank='species' AND t.genus_id IS NOT NULL AND g.id IS NULL"""
    ).fetchall()
    print("[2] 物种指向已删除的属: %d" % len(rows))
    for r in rows:
        sid = r["id"]
        lat = (r["name_latin"] or "").strip()
        gen = lat.split()[0] if lat else ""
        gid = find_or_create_genus(conn, gen)
        if gid:
            conn.execute("UPDATE taxa SET genus_id=? WHERE id=?", (gid, sid))
            conn.execute(
                "INSERT OR IGNORE INTO genus_members(genus_id,species_id) VALUES(?,?)",
                (gid, sid))
            log_merge(conn, sid, gid, "genus_relink", "重建属引用")
            print("    #%s %s -> 属 #%s (%s)" % (sid, r["name_zh"], gid, gen))
        else:
            conn.execute("UPDATE taxa SET genus_id=NULL WHERE id=?", (sid,))
            log_merge(conn, sid, None, "genus_clear", "属已不存在且无法推断")
            print("    #%s %s 清空 genus_id" % (sid, r["name_zh"]))
    conn.commit()
    return len(rows)


def find_stubs(conn):
    """空名 / 占位名的 stub 条目。"""
    return conn.execute(
        """SELECT id, name_zh, name_latin, rank FROM taxa
           WHERE name_zh IS NULL OR TRIM(name_zh)=''
              OR name_zh LIKE '[%]' OR TRIM(COALESCE(name_latin,''))=''"""
    ).fetchall()


def fix_stubs(conn):
    rows = find_stubs(conn)
    print("[3] 空名/占位 stub: %d" % len(rows))
    for r in rows:
        print("    #%s %r / %r (%s)" % (r["id"], r["name_zh"], r["name_latin"], r["rank"]))
    return len(rows)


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
    ]
    for label, sql in checks:
        n = conn.execute(sql).fetchone()[0]
        if n:
            ok = False
        print("  %s%-28s %d" % ("OK " if n == 0 else "!! ", label, n))
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row

    if not args.apply:
        print("=== 报告模式 ===")
        print("[1] 非属成员关系:",
              conn.execute(
                  """SELECT COUNT(*) FROM genus_members gm JOIN taxa g ON g.id=gm.genus_id
                     WHERE g.rank<>'genus'""").fetchone()[0])
        print("[2] 悬空 genus_id:",
              conn.execute(
                  """SELECT COUNT(*) FROM taxa t LEFT JOIN taxa g ON g.id=t.genus_id
                     WHERE t.rank='species' AND t.genus_id IS NOT NULL
                       AND g.id IS NULL""").fetchone()[0])
        print("[3] stub 条目:", len(find_stubs(conn)))
        conn.close()
        return 0

    bak = backup()
    print("备份:", bak)
    fix_non_genus_members(conn)
    fix_missing_genus(conn)
    fix_stubs(conn)
    ok = verify(conn)
    conn.commit()
    conn.close()
    print()
    print("=== 完成 ===" if ok else "=== 完成（仍有残留，请人工核对）===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
