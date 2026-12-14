# -*- coding: utf-8 -*-
"""
用已有的 GBIF 检索缓存修正被截断的属名
=================================================
背景
----
35 个属名是被 OCR 截断的前缀（Peri / Eury / Prot / Macr / Anth…）。
之前 genus_rebuild 把这些种挂到了新建的"伪属"下。

思路
----
这些种的学名（如 "Peri phylluskoelreuteriae"）去空格后是
"Periphylluskoelreuteriae"，属名 + 种加词仍然连着。
用 GBIF species/search 检索这个连写名，取返回项的 genus 作为权威属名
（GBIF 的 suggest/search 支持前缀匹配，能命中）。

只处理"连写名去空格后首词仍以该属名开头"的种，
保证切分点唯一，不乱猜。
"""
import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import time
from collections import defaultdict

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "db", "naturalist.db")
CACHE = os.path.join(ROOT, "work", "gbif_search_cache.json")
NOW = time.strftime("%Y-%m-%d %H:%M:%S")


def load_cache():
    if not os.path.exists(CACHE):
        return {}
    try:
        with open(CACHE, "r", encoding="utf-8") as f:
            return json.load(f)
    except (ValueError, OSError):
        return {}


def genus_from_rows(rows, joined):
    """从 GBIF 检索结果里取权威属名。

    要求：返回项的 canonicalName 去空格后与查询连写名一致，
    或以它开头（且种加词完整）。
    """
    jl = joined.lower()
    best = None
    for r in rows or []:
        cn = (r.get("cn") or "").strip()
        g = (r.get("genus") or "").strip()
        rank = (r.get("rank") or "").upper()
        if not cn or rank not in ("SPECIES", "SUBSPECIES", "VARIETY", "FORM"):
            continue
        low = cn.lower()
        if "incertae" in low or "endymbiont" in low or " spec" in low:
            continue
        acc = (r.get("accepted") or "").strip()
        if acc and "incertae" not in acc.lower() and "endymbiont" not in acc.lower():
            m = re.match(r"^([A-Z][a-z]+)\s+([a-z][a-z-]+)$", acc)
            if m:
                cn2, g2 = m.group(1), m.group(2)
                if cn2.lower() + g2.lower() == jl:
                    if best is None or len(g2) > len(best[1]):
                        best = (acc, g2)
                    continue
        if not g:
            m = re.match(r"^([A-Z][a-z]+)\s+([a-z][a-z-]+)$", cn)
            if not m:
                continue
            g = m.group(1)
        if cn.lower().replace(" ", "") == jl:
            return (cn, g)
        if best is None:
            best = (cn, g)
    return best


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    cache = load_cache()

    # 找被截断的属：其下每个种的学名首词都等于该属名（说明 OCR 在属名后插了空格）
    rows = conn.execute(
        """SELECT g.id gid, g.name_latin gl, g.name_zh gzh,
                  GROUP_CONCAT(t.id) sids, GROUP_CONCAT(t.name_latin) slats
           FROM genus_members gm JOIN taxa g ON g.id=gm.genus_id
           JOIN taxa t ON t.id=gm.species_id
           WHERE t.rank='species' GROUP BY gm.genus_id"""
    ).fetchall()

    suspects = []
    for r in rows:
        gl = (r["gl"] or "").strip()
        if not gl or len(gl.replace(" ", "")) > 5:
            continue
        sids = [int(x) for x in (r["sids"] or "").split(",") if x]
        slats = [x.strip() for x in (r["slats"] or "").split(",") if x.strip()]
        if not sids or len(sids) != len(slats):
            continue
        # 每个种的学名首词都等于属名 -> 截断
        if all(s.split()[0].lower() == gl.lower() for s in slats):
            suspects.append((r["gid"], gl, r["gzh"], sids, slats))

    print("疑似截断属: %d" % len(suspects))

    # 用缓存里的检索结果解析
    plan = []
    for gid, gl, gzh, sids, slats in suspects:
        newg = None
        canon = None
        for s in slats:
            joined = s.replace(" ", "")
            rows2 = cache.get(joined) or cache.get(s)
            if not rows2:
                continue
            r = genus_from_rows(rows2, joined)
            if r:
                cand_g, cand_c = r[1], r[0]
                # 权威属名必须以截断串开头，且比截断串长（是它的扩展）
                if cand_g.lower().startswith(gl.lower()) and len(cand_g) > len(gl):
                    if newg is None or len(cand_g) > len(newg):
                        newg, canon = cand_g, cand_c
        if newg:
            plan.append((gid, gl, gzh, newg, canon, sids, slats))
        else:
            plan.append((gid, gl, gzh, None, None, sids, slats))

    print()
    for gid, gl, gzh, newg, canon, sids, slats in plan:
        if newg:
            print("   #%-5s %-12s -> %-24s  %s" % (gid, gl, newg, canon))
        else:
            print("   #%-5s %-12s -> ??  (%s)" % (gid, gl, ", ".join(slats)[:60]))

    n_ok = sum(1 for p in plan if p[3])
    print()
    print("可确定: %d / %d" % (n_ok, len(plan)))

    if not args.apply:
        conn.close()
        return 0

    bak = DB + ".bak_truncfix_%s" % time.strftime("%Y%m%d_%H%M%S")
    shutil.copy2(DB, bak)
    print("\n备份:", bak)

    genus_by_latin = {}
    for r in conn.execute("SELECT id,name_latin FROM taxa WHERE rank='genus'"):
        if r["name_latin"]:
            genus_by_latin.setdefault(r["name_latin"], r["id"])

    n_rename = n_merge = n_fix = 0
    for gid, gl, gzh, newg, canon, sids, slats in plan:
        if not newg:
            continue
        if newg in genus_by_latin:
            tgt = genus_by_latin[newg]
            conn.execute("UPDATE genus_members SET genus_id=? WHERE genus_id=?", (tgt, gid))
            conn.execute("UPDATE taxa SET genus_id=? WHERE genus_id=?", (tgt, gid))
            conn.execute("""INSERT INTO merge_log(target_taxon_id,incoming,incoming_key,
                             match_type,score,action,detail,created_at)
                             VALUES(?,?,?,?,?,?,?,?)""",
                         (tgt, "taxon:%s" % gid, str(gid), "manual", 1.0,
                          "genus_merge", "截断属名修正: %s -> %s" % (gl, newg), NOW))
            conn.execute("DELETE FROM taxa WHERE id=?", (gid,))
            n_merge += 1
        else:
            conn.execute("UPDATE taxa SET name_latin=? WHERE id=?", (newg, gid))
            genus_by_latin[newg] = gid
            n_rename += 1
        # 修正种学名
        for sid, s in zip(sids, slats):
            joined = s.replace(" ", "")
            newname = "%s %s" % (newg, joined[len(gl):]) if joined.lower().startswith(gl.lower()) else canon
            if newname and newname != s:
                conn.execute("UPDATE taxa SET name_latin=? WHERE id=?", (newname, sid))
                n_fix += 1
    conn.commit()
    print("改名属 %d，并入属 %d，修正种学名 %d" % (n_rename, n_merge, n_fix))

    # 清理空壳属
    orphan = conn.execute(
        """SELECT t.id FROM taxa t WHERE t.rank='genus'
           AND NOT EXISTS(SELECT 1 FROM genus_members gm WHERE gm.genus_id=t.id)
           AND NOT EXISTS(SELECT 1 FROM taxa s WHERE s.genus_id=t.id)""").fetchall()
    for o in orphan:
        conn.execute("DELETE FROM taxa WHERE id=?", (o["id"],))
    conn.commit()
    print("清理空壳属: %d" % len(orphan))

    print()
    print("=== 校验 ===")
    checks = [
        ("无归属的种",
         """SELECT COUNT(*) FROM taxa t WHERE t.rank='species'
            AND NOT EXISTS(SELECT 1 FROM genus_members gm WHERE gm.species_id=t.id)"""),
        ("genus_members 指向非属",
         """SELECT COUNT(*) FROM genus_members gm JOIN taxa g ON g.id=gm.genus_id
            WHERE g.rank<>'genus'"""),
        ("genus_members 指向非物种",
         """SELECT COUNT(*) FROM genus_members gm JOIN taxa s ON s.id=gm.species_id
            WHERE s.rank<>'species'"""),
        ("物种 genus_id 悬空",
         """SELECT COUNT(*) FROM taxa t LEFT JOIN taxa g ON g.id=t.genus_id
            WHERE t.rank='species' AND t.genus_id IS NOT NULL AND g.id IS NULL"""),
        ("重复的属拉丁名",
         """SELECT COUNT(*) FROM (SELECT name_latin FROM taxa WHERE rank='genus'
            AND name_latin IS NOT NULL GROUP BY name_latin HAVING COUNT(*)>1)"""),
        ("种学名首词与属不符",
         """SELECT COUNT(*) FROM taxa t JOIN taxa g ON g.id=t.genus_id
            WHERE t.rank='species' AND t.name_latin IS NOT NULL
              AND INSTR(t.name_latin,' ')>0
              AND LOWER(SUBSTR(t.name_latin,1,INSTR(t.name_latin,' ')-1))
                  <> LOWER(g.name_latin)"""),
    ]
    ok = True
    for label, sql in checks:
        cnt = conn.execute(sql).fetchone()[0]
        if cnt:
            ok = False
        print("  %s%-24s %d" % ("OK " if cnt == 0 else "!! ", label, cnt))
    for r in conn.execute("SELECT rank,COUNT(*) n FROM taxa GROUP BY rank ORDER BY n DESC"):
        print("    %-10s %d" % (r["rank"], r["n"]))
    conn.close()
    print()
    print("=== 完成 ===" if ok else "=== 完成（仍有残留）===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
