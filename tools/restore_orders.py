# -*- coding: utf-8 -*-
"""
恢复被误删的正确目条目，并把伪属条目名正言顺
=================================================
背景
----
fix_integrity.py 曾把重复的目条目合并，但保留了错误的幸存者：
    保留 #78 "Hemiptera目"（由种名反推产生的空壳，中文名是拉丁名+"目"）
    删除 #79 "半翅目"（真正的目条目，带完整描述、分布、季节、虫体长度）

本脚本从备份恢复 #79 / #428，并把正确的信息迁入现存条目：
    #78  -> 半翅目   (name_latin Hemiptera)
    #427 -> 鞘翅目   (name_latin Coleoptera)
同时删除把目当"属"用的错误 genus_members 关系（由 purge_pseudo_genera.py 负责）。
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

# 幸存者 id -> 被误删的正确条目 id, 以及正确的拉丁名
RESTORE = {
    78: (79, "Hemiptera"),
    427: (428, "Coleoptera"),
}


def log_merge(conn, src, dst, action, detail):
    conn.execute(
        """INSERT INTO merge_log(target_taxon_id,incoming,incoming_key,match_type,
                                 score,action,detail,created_at)
           VALUES(?,?,?,?,?,?,?,?)""",
        (dst, "taxon:%s" % src, str(src), "manual", 1.0, action, detail, NOW),
    )


def find_backup():
    """找最近一份含 #79/#428 的备份。"""
    d = os.path.join(ROOT, "db")
    cands = sorted(
        (f for f in os.listdir(d)
         if f.startswith("naturalist.db.bak_") and f.endswith(".db")
         or f.startswith("naturalist.db.bak_integrity_")),
        key=lambda f: os.path.getmtime(os.path.join(d, f)),
        reverse=True,
    )
    for f in cands:
        p = os.path.join(d, f)
        try:
            c = sqlite3.connect(p)
            n = c.execute("SELECT COUNT(*) FROM taxa WHERE id IN (79,428)").fetchone()[0]
            c.close()
            if n == 2:
                return p
        except sqlite3.Error:
            continue
    return None


def restore(conn, bak_path):
    src = sqlite3.connect(bak_path)
    src.row_factory = sqlite3.Row
    n = 0
    for keep_id, (good_id, good_latin) in RESTORE.items():
        row = src.execute("SELECT * FROM taxa WHERE id=?", (good_id,)).fetchone()
        if not row:
            print("  备份中找不到 #%s" % good_id)
            continue
        # 把正确条目的资料写入幸存者
        fields = ("name_zh", "name_en", "authority", "distribution_cn",
                  "distribution_global", "habitat", "season", "body_length",
                  "host_plants", "rarity", "red_list", "raw_description",
                  "notes", "created_at", "updated_at")
        vals = [row[f] for f in fields]
        conn.execute(
            "UPDATE taxa SET %s WHERE id=?" % ", ".join("%s=?" % f for f in fields),
            vals + [keep_id])
        # 拉丁名用修正后的
        conn.execute("UPDATE taxa SET name_latin=? WHERE id=?", (good_latin, keep_id))
        # 幸存者原本的 genus_id 是错挂的，清掉（目不该挂在属下）
        conn.execute("UPDATE taxa SET genus_id=NULL WHERE id=?", (keep_id,))
        log_merge(conn, good_id, keep_id, "taxon_restore",
                  "恢复正确目条目资料：%s" % row["name_zh"])
        print("  #%d %s -> 恢复为 #%d %s (%s)" %
              (good_id, row["name_zh"], keep_id, row["name_zh"], good_latin))
        n += 1
    src.close()
    conn.commit()
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row

    if not args.apply:
        bak = find_backup()
        print("备份源:", bak)
        for keep_id, (good_id, latin) in RESTORE.items():
            r = conn.execute("SELECT name_zh,name_latin,rank FROM taxa WHERE id=?",
                             (keep_id,)).fetchone()
            print("  现存 #%d %s -> 目标 %s" %
                  (keep_id, dict(r) if r else "MISSING", latin))
        conn.close()
        return 0

    bak = find_backup()
    if not bak:
        print("找不到可用备份，终止")
        return 1
    print("备份源:", bak)
    out = DB + ".bak_restore_%s" % time.strftime("%Y%m%d_%H%M%S")
    shutil.copy2(DB, out)
    print("当前库备份:", out)
    n = restore(conn, bak)
    print("已恢复 %d 个目条目" % n)
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
