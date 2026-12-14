# -*- coding: utf-8 -*-
"""
针对性查询 GBIF 修正被截断的属名
=================================================
只查"连写名"（去空格的学名），因为缓存里存的是带空格的版本，
而带空格的版本（如 "Peri phylluskoelreuteriae"）GBIF 认不出来，
去掉空格变成 "Periphylluskoelreuteriae" 反而能命中（GBIF 会做前缀匹配）。

对每个被截断的属：
  1. 取其下种的连写名
  2. species/search?q=<连写名>
  3. 从结果里取 genus，要求该属名以截断串开头且更长
"""
import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "db", "naturalist.db")
CACHE = os.path.join(ROOT, "work", "gbif_trunc2_cache.json")
NOW = time.strftime("%Y-%m-%d %H:%M:%S")
WORKERS = 8

_cache = {}
if os.path.exists(CACHE):
    try:
        with open(CACHE, "r", encoding="utf-8") as f:
            _cache = json.load(f)
    except (ValueError, OSError):
        _cache = {}
_lock = threading.Lock()
_nreq = [0]


def save_cache():
    with _lock:
        snap = dict(_cache)
    tmp = CACHE + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(snap, f, ensure_ascii=False)
        os.replace(tmp, CACHE)
    except OSError:
        pass


def http_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "NaturalistBot/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def search(q):
    if q in _cache:
        return _cache[q]
    url = "https://api.gbif.org/v1/species/search?q=" + urllib.parse.quote(q) + "&limit=20"
    try:
        with _lock:
            _nreq[0] += 1
        d = http_json(url)
        rows = [{"cn": (r.get("canonicalName") or "").strip(),
                 "genus": (r.get("genus") or "").strip(),
                 "rank": (r.get("rank") or "").upper(),
                 "accepted": (r.get("accepted") or "").strip(),
                 "kingdom": (r.get("kingdom") or "").strip()}
                for r in d.get("results", [])]
    except Exception:
        rows = []
    _cache[q] = rows
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row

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
        if len(sids) != len(slats) or not sids:
            continue
        if all(s.split()[0].lower() == gl.lower() for s in slats):
            suspects.append((r["gid"], gl, r["gzh"], sids, slats))

    print("疑似截断属: %d" % len(suspects))

    # 收集要查的连写名
    queries = set()
    for gid, gl, gzh, sids, slats in suspects:
        for s in slats:
            queries.add(s.replace(" ", ""))
    queries = sorted(queries)
    print("待查: %d" % len(queries))

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = [ex.submit(search, q) for q in queries]
        done = 0
        for fu in as_completed(futs):
            done += 1
            if done % 30 == 0:
                print("    %d/%d (%.0fs, 请求 %d)" %
                      (done, len(queries), time.time() - t0, _nreq[0]))
                save_cache()
    save_cache()
    print("  完成 (%.0fs, 请求 %d)" % (time.time() - t0, _nreq[0]))

    plan = []
    for gid, gl, gzh, sids, slats in suspects:
        newg = canon = None
        for s in slats:
            joined = s.replace(" ", "")
            rows2 = search(joined)
            jl = joined.lower()
            for r in rows2:
                cn = (r.get("cn") or "").strip()
                g = (r.get("genus") or "").strip()
                rank = r.get("rank")
                if rank not in ("SPECIES", "SUBSPECIES", "VARIETY", "FORM"):
                    continue
                low = cn.lower()
                if "incertae" in low or "endymbiont" in low or " spec" in low:
                    continue
                acc = (r.get("accepted") or "").strip()
                cand_cn, cand_g = cn, g
                if acc and "incertae" not in acc.lower() and "endymbiont" not in acc.lower():
                    m = re.match(r"^([A-Z][a-z]+)\s+([a-z][a-z-]+)$", acc)
                    if m:
                        cand_cn, cand_g = acc, m.group(1)
                if not cand_g:
                    m = re.match(r"^([A-Z][a-z]+)\s+([a-z][a-z-]+)$", cand_cn)
                    if not m:
                        continue
                    cand_g = m.group(1)
                # 权威属名必须以截断串开头且更长
                if cand_g.lower().startswith(gl.lower()) and len(cand_g) > len(gl):
                    if newg is None or len(cand_g) > len(newg):
                        newg, canon = cand_g, cand_cn
        plan.append((gid, gl, gzh, newg, canon, sids, slats))

    print()
    for gid, gl, gzh, newg, canon, sids, slats in plan:
        if newg:
            print("   #%-5s %-12s -> %-26s %s" % (gid, gl, newg, canon))
        else:
            print("   #%-5s %-12s -> ??  (%s)" % (gid, gl, ", ".join(slats)[:55]))

    n_ok = sum(1 for p in plan if p[3])
    print()
    print("可确定: %d / %d" % (n_ok, len(plan)))

    if not args.apply:
        conn.close()
        return 0

    bak = DB + ".bak_truncfix2_%s" % time.strftime("%Y%m%d_%H%M%S")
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
        for sid, s in zip(sids, slats):
            joined = s.replace(" ", "")
            if joined.lower().startswith(gl.lower()):
                newname = "%s %s" % (newg, joined[len(gl):])
            else:
                newname = canon
            if newname and newname != s:
                conn.execute("UPDATE taxa SET name_latin=? WHERE id=?", (newname, sid))
                n_fix += 1
    conn.commit()
    print("改名属 %d，并入属 %d，修正种学名 %d" % (n_rename, n_merge, n_fix))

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
