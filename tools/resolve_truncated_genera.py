# -*- coding: utf-8 -*-
"""
用 GBIF 反查截断属名的真身
=================================================
背景
----
OCR 把属名截断了（Parate <- Paratenoptera? / Peri <- Periacma?），
直接拿截断串当属名会造出一堆垃圾属（Peri、Acanth、Prot、Macr…）。

处理
----
对每个截断属名：
  1. 用 species/suggest?q=<截断名> 拿前缀候选
  2. 用该候选属名 + 下面的种加词去 species/match 校验
  3. 命中就采纳权威属名；命中不了就保留原样（宁可保留也不乱猜）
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
CACHE = os.path.join(ROOT, "work", "gbif_trunc_cache.json")
NOW = time.strftime("%Y-%m-%d %H:%M:%S")
WORKERS = 10

_cache = {}
if os.path.exists(CACHE):
    try:
        with open(CACHE, "r", encoding="utf-8") as f:
            _cache = json.load(f)
    except (ValueError, OSError):
        _cache = {}
_lock = threading.Lock()


def save_cache():
    with _lock:
        snapshot = dict(_cache)
    tmp = CACHE + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(snapshot, f, ensure_ascii=False)
        os.replace(tmp, CACHE)
    except OSError:
        pass


def http_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "NaturalistBot/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def suggest(q):
    if q in _cache:
        return _cache[q]
    url = "https://api.gbif.org/v1/species/suggest?q=" + urllib.parse.quote(q)
    try:
        with _lock:
            _nreq[0] += 1
        d = http_json(url)
    except Exception:
        d = []
    _cache[q] = d
    return d


def match(name):
    key = "M:" + name
    if key in _cache:
        return _cache[key]
    url = "https://api.gbif.org/v1/species/match?q=" + urllib.parse.quote(name)
    try:
        with _lock:
            _nreq[0] += 1
        d = http_json(url)
    except Exception:
        d = None
    _cache[key] = d
    return d


_nreq = [0]


def genus_candidates(prefix):
    """从 suggest 结果里取以 prefix 开头的属名候选。"""
    out = []
    for s in suggest(prefix) or []:
        rank = (s.get("rank") or "").upper()
        cn = (s.get("canonicalName") or "").strip()
        if rank == "GENUS" and cn.lower().startswith(prefix.lower()):
            out.append(cn)
        elif rank == "SPECIES":
            g = (s.get("genus") or "").strip()
            if g.lower().startswith(prefix.lower()):
                out.append(g)
    # 去重保序
    seen = set()
    res = []
    for o in out:
        if o not in seen:
            seen.add(o)
            res.append(o)
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row

    # 找短属名（<=6 字母，很可能是截断）
    rows = conn.execute(
        """SELECT gm.genus_id, g.name_latin, COUNT(*) n,
                  GROUP_CONCAT(t.id) sids, GROUP_CONCAT(t.name_latin) slats
           FROM genus_members gm JOIN taxa g ON g.id=gm.genus_id
           JOIN taxa t ON t.id=gm.species_id
           GROUP BY gm.genus_id
           HAVING LENGTH(REPLACE(g.name_latin,' ','')) <= 6"""
    ).fetchall()
    print("短属名(疑似截断): %d" % len(rows))
    for r in rows:
        print("   #%-5s %-14s n=%d" % (r["genus_id"], r["name_latin"], r["n"]))

    # 查候选属名
    prefixes = sorted({(r["name_latin"] or "").strip() for r in rows if r["name_latin"]})
    print("待查前缀: %d" % len(prefixes))
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = [ex.submit(genus_candidates, p) for p in prefixes]
        for fu in as_completed(futs):
            pass
    save_cache()
    print("  suggest 完成 (%.0fs, 请求 %d)" % (time.time() - t0, _nreq[0]))

    # 用候选属名 + 种加词去 match 校验
    plan = []
    for r in rows:
        prefix = (r["name_latin"] or "").strip()
        cands = genus_candidates(prefix)
        sids = [int(x) for x in (r["sids"] or "").split(",") if x]
        # 取该属下第一个种的"去空格连写名"，把候选属名代进去再 match
        best = None
        for c in cands:
            for sid in sids:
                lat = conn.execute("SELECT name_latin FROM taxa WHERE id=?",
                                   (sid,)).fetchone()[0] or ""
                joined = lat.replace(" ", "")
                low = joined.lower()
                if not low.startswith(prefix.lower()):
                    continue
                epithet = joined[len(prefix):]
                if not epithet or not epithet.isalpha():
                    continue
                q = "%s %s" % (c, epithet)
                d = match(q)
                if not d:
                    continue
                if (d.get("matchType") or "").upper() == "NONE":
                    continue
                rank = (d.get("rank") or "").upper()
                cn = (d.get("canonicalName") or "").strip()
                g = (d.get("genus") or "").strip()
                if rank not in ("SPECIES", "SUBSPECIES", "VARIETY", "FORM"):
                    continue
                if not cn or not g:
                    continue
                lowcn = cn.lower().replace(" ", "")
                if lowcn != joined.lower():
                    continue
                if best is None or len(c) > len(best[1]):
                    best = (cn, c, q)
                break
        plan.append((r["genus_id"], prefix, best, len(cands)))

    print()
    print("=== 结果 ===")
    n_res = 0
    for gid, prefix, best, nc in plan:
        if best:
            n_res += 1
            print("   #%-5s %-12s -> %-28s (候选 %d)" % (gid, prefix, best[1], nc))
        else:
            print("   #%-5s %-12s -> ?? (候选 %d，未能校验)" % (gid, prefix, nc))
    print()
    print("可确定: %d / %d" % (n_res, len(plan)))

    if not args.apply:
        conn.close()
        return 0

    bak = DB + ".bak_truncgen_%s" % time.strftime("%Y%m%d_%H%M%S")
    shutil.copy2(DB, bak)
    print("\n备份:", bak)

    genus_by_latin = {}
    for rr in conn.execute("SELECT id,name_latin FROM taxa WHERE rank='genus'"):
        if rr["name_latin"]:
            genus_by_latin.setdefault(rr["name_latin"], rr["id"])

    n_rename = n_merge = 0
    for gid, prefix, best, nc in plan:
        if not best:
            continue
        canon, newg, q = best
        if newg in genus_by_latin:
            tgt = genus_by_latin[newg]
            conn.execute("UPDATE genus_members SET genus_id=? WHERE genus_id=?", (tgt, gid))
            conn.execute("UPDATE taxa SET genus_id=? WHERE genus_id=?", (tgt, gid))
            conn.execute("""INSERT INTO merge_log(target_taxon_id,incoming,incoming_key,
                             match_type,score,action,detail,created_at)
                             VALUES(?,?,?,?,?,?,?,?)""",
                         (tgt, "taxon:%s" % gid, str(gid), "manual", 1.0,
                          "genus_merge", "截断属名修正: %s -> %s" % (prefix, newg), NOW))
            conn.execute("DELETE FROM taxa WHERE id=?", (gid,))
            n_merge += 1
        else:
            conn.execute("UPDATE taxa SET name_latin=? WHERE id=?", (newg, gid))
            genus_by_latin[newg] = gid
            n_rename += 1
    conn.commit()
    print("改名属 %d，并入属 %d" % (n_rename, n_merge))

    # 修正种学名
    n = 0
    for gid, prefix, best, nc in plan:
        if not best:
            continue
        canon, newg, q = best
        for sid in [int(x) for x in (conn.execute(
                "SELECT GROUP_CONCAT(species_id) FROM genus_members WHERE genus_id=?",
                (gid,)).fetchone()[0] or "").split(",") if x]:
            conn.execute("UPDATE taxa SET name_latin=? WHERE id=?", (canon, sid))
            n += 1
    conn.commit()
    print("更新种学名: %d" % n)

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
    ]
    ok = True
    for label, sql in checks:
        cnt = conn.execute(sql).fetchone()[0]
        if cnt:
            ok = False
        print("  %s%-24s %d" % ("OK " if cnt == 0 else "!! ", label, cnt))
    conn.close()
    print()
    print("=== 完成 ===" if ok else "=== 完成（仍有残留）===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
