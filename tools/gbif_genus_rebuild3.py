# -*- coding: utf-8 -*-
"""
用 GBIF 反查每个种的权威属名（v3：只查需要修的种）
=================================================
v2 的教训
--------
给 1087 个种穷举前缀（9804 次 suggest）太慢。
v3 只对"匹配不上的种"做前缀扩展，而且：
  - 用 GBIF species/search?q= 的 verbatim/模糊匹配先试一遍
  - 用 GBIF 的 species/suggest?q=<整名> 直接给候选（suggest 支持前缀匹配，
    一次请求就能给出多个候选属名）
  - 用 species/{name}/name_backbone 之类不必要，全部跳过

关键
----
species/suggest?q=Paratenoderasinensis 会返回以该串开头的物种，
suggest?q=Paratepa 会返回属 Paratepa 及其下物种。
所以对每个种：
  1. suggest(q=去空格连写名) -> 看返回项的 genus 是否就是权威属
  2. 若返回项 canonicalName 本身是 "属 种" 形式，直接用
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
from collections import defaultdict

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "db", "naturalist.db")
CACHE = os.path.join(ROOT, "work", "gbif_suggest_cache.json")
NOW = time.strftime("%Y-%m-%d %H:%M:%S")
WORKERS = 12

_cache = {}
if os.path.exists(CACHE):
    try:
        with open(CACHE, "r", encoding="utf-8") as f:
            _cache = json.load(f)
    except (ValueError, OSError):
        _cache = {}
_nreq = [0]
_cache_lock = threading.Lock()


def save_cache():
    with _cache_lock:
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
    with urllib.request.urlopen(req, timeout=25) as resp:
        return json.loads(resp.read().decode("utf-8"))


def suggest(q):
    if q in _cache:
        return _cache[q]
    url = "https://api.gbif.org/v1/species/suggest?q=" + urllib.parse.quote(q)
    try:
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
        _nreq[0] += 1
        d = http_json(url)
    except Exception:
        d = None
    _cache[key] = d
    return d


def from_suggest(items, joined, cur_genus):
    """从 suggest 结果里找权威属名。

    规则：某个候选的 canonicalName 以 joined 开头（不区分大小写），
    说明它就是我们要找的那个种，其 genus 就是权威属名。
    """
    jl = joined.lower()
    best = None
    for s in items or []:
        cn = (s.get("canonicalName") or "").strip()
        rank = (s.get("rank") or "").upper()
        g = (s.get("genus") or "").strip()
        if not cn or rank not in ("SPECIES", "SUBSPECIES", "VARIETY", "FORM"):
            continue
        if not g:
            continue
        if cn.lower().replace(" ", "") == jl:
            return cn, g, "exact"
        if best is None:
            best = (cn, g, "prefix")
    return best


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row

    species = conn.execute(
        """SELECT t.id, t.name_zh, t.name_latin, t.genus_id, g.name_latin gl
           FROM taxa t LEFT JOIN taxa g ON g.id=t.genus_id
           WHERE t.rank='species' AND t.name_latin IS NOT NULL
             AND TRIM(t.name_latin)<>''""").fetchall()
    print("物种数: %d" % len(species))

    joined_map = {}
    for s in species:
        j = (s["name_latin"] or "").replace(" ", "")
        if j:
            joined_map[s["id"]] = j
    uniq = sorted(set(joined_map.values()))
    print("唯一连写名: %d" % len(uniq))

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = [ex.submit(suggest, q) for q in uniq]
        done = 0
        for fu in as_completed(futs):
            done += 1
            if done % 300 == 0:
                print("    %d/%d (%.0fs, 请求 %d)" %
                      (done, len(uniq), time.time() - t0, _nreq[0]))
                save_cache()
    save_cache()
    print("  suggest 完成 (%.0fs, 请求 %d)" % (time.time() - t0, _nreq[0]))

    sid_genus, sid_canon, sid_how = {}, {}, {}
    for sid, j in joined_map.items():
        items = suggest(j)
        r = from_suggest(items, j, None)
        if r:
            sid_canon[sid], sid_genus[sid], sid_how[sid] = r

    print("suggest 命中: %d / %d" % (len(sid_genus), len(species)))

    # 剩下的用 match 兜底
    rest = [s for s in species if s["id"] not in sid_genus]
    if rest:
        t0 = time.time()
        with ThreadPoolExecutor(max_workers=WORKERS) as ex:
            futs = {ex.submit(match, j): s for s, j in
                    ((s, joined_map.get(s["id"])) for s in rest) if j}
            done = 0
            for fu in as_completed(futs):
                done += 1
                if done % 300 == 0:
                    print("    %d/%d (%.0fs, 请求 %d)" %
                          (done, len(futs), time.time() - t0, _nreq[0]))
                    save_cache()
        save_cache()
        print("  match 完成 (%.0fs, 请求 %d)" % (time.time() - t0, _nreq[0]))

        for s in rest:
            j = joined_map.get(s["id"])
            if not j:
                continue
            d = match(j)
            if not d or (d.get("matchType") or "").upper() == "NONE":
                continue
            rank = (d.get("rank") or "").upper()
            cn = (d.get("canonicalName") or "").strip()
            g = (d.get("genus") or "").strip()
            if rank not in ("SPECIES", "SUBSPECIES", "VARIETY", "FORM"):
                continue
            if not cn or not g:
                continue
            sid_canon[s["id"]] = cn
            sid_genus[s["id"]] = g
            sid_how[s["id"]] = "match"

    print("最终匹配: %d / %d" % (len(sid_genus), len(species)))

    by_genus = defaultdict(list)
    for sid, g in sid_genus.items():
        by_genus[g].append(sid)

    cur_map = {s["id"]: s for s in species}
    changes = []
    for sid, g in sid_genus.items():
        s = cur_map[sid]
        if (s["gl"] or "").lower() != g.lower():
            changes.append((sid, s["name_zh"], s["name_latin"],
                            sid_canon.get(sid), s["gl"], g, sid_how.get(sid)))
    print("需改属归属: %d" % len(changes))

    if not args.apply:
        print()
        for ch in changes[:70]:
            print("   #%-5s %-14s %-30r -> %-32r 属 %s -> %s [%s]" % ch)
        print("\n(--report 模式，加 --apply 写库)")
        conn.close()
        return 0

    bak = DB + ".bak_gbifgenus3_%s" % time.strftime("%Y%m%d_%H%M%S")
    shutil.copy2(DB, bak)
    print("\n备份:", bak)

    genus_by_latin = {}
    for r in conn.execute("SELECT id,name_latin FROM taxa WHERE rank='genus'"):
        if r["name_latin"]:
            genus_by_latin.setdefault(r["name_latin"], r["id"])

    gid_of = {}
    for g, sids in by_genus.items():
        if g in genus_by_latin:
            gid_of[g] = genus_by_latin[g]
        else:
            base = (cur_map[sids[0]]["name_zh"] or g)
            base = re.sub(r"[科目亚科].*$", "", base) or g
            cur = conn.execute(
                "INSERT INTO taxa(rank,name_zh,name_latin,rank_level,notes,created_at,updated_at)"
                " VALUES('genus',?,?,?,?,?,?)",
                (base + "属", g, 4, "GBIF 权威属名", NOW, NOW))
            gid_of[g] = cur.lastrowid
            print("  新建属 #%s %s (%s)" % (cur.lastrowid, base + "属", g))
    conn.commit()

    conn.execute("DELETE FROM genus_members")
    n = 0
    for g, sids in by_genus.items():
        for sid in sids:
            conn.execute(
                "INSERT OR IGNORE INTO genus_members(genus_id,species_id) VALUES(?,?)",
                (gid_of[g], sid))
            n += 1
    conn.execute("""UPDATE taxa SET genus_id=(
                      SELECT gm.genus_id FROM genus_members gm
                      WHERE gm.species_id = taxa.id)""")
    conn.commit()
    print("重建成员关系: %d" % n)

    n = 0
    for sid, cn in sid_canon.items():
        cur = conn.execute("SELECT name_latin FROM taxa WHERE id=?", (sid,)).fetchone()[0]
        if cur != cn:
            conn.execute("UPDATE taxa SET name_latin=? WHERE id=?", (cn, sid))
            n += 1
    conn.commit()
    print("更新学名: %d" % n)

    dup = conn.execute("""SELECT name_latin, COUNT(*) c FROM taxa
                          WHERE rank='genus' AND name_latin IS NOT NULL
                          GROUP BY name_latin HAVING c>1""").fetchall()
    for d in dup:
        ids = [r["id"] for r in conn.execute(
            "SELECT id FROM taxa WHERE rank='genus' AND name_latin=?", (d["name_latin"],))]
        keep = ids[0]
        for o in ids[1:]:
            conn.execute("UPDATE genus_members SET genus_id=? WHERE genus_id=?", (keep, o))
            conn.execute("UPDATE taxa SET genus_id=? WHERE genus_id=?", (keep, o))
            conn.execute("""INSERT INTO merge_log(target_taxon_id,incoming,incoming_key,
                             match_type,score,action,detail,created_at)
                             VALUES(?,?,?,?,?,?,?,?)""",
                         (keep, "taxon:%s" % o, str(o), "manual", 1.0,
                          "genus_merge", "GBIF 重建后重名属", NOW))
            conn.execute("DELETE FROM taxa WHERE id=?", (o,))
    conn.commit()

    orphan = conn.execute("""SELECT t.id FROM taxa t WHERE t.rank='genus'
        AND NOT EXISTS(SELECT 1 FROM genus_members gm WHERE gm.genus_id=t.id)
        AND NOT EXISTS(SELECT 1 FROM taxa s WHERE s.genus_id=t.id)""").fetchall()
    for o in orphan:
        conn.execute("""INSERT INTO merge_log(target_taxon_id,incoming,incoming_key,
                     match_type,score,action,detail,created_at)
                     VALUES(?,?,?,?,?,?,?,?)""",
                     (None, "taxon:%s" % o["id"], str(o["id"]), "manual", 1.0,
                      "genus_drop", "GBIF 重建后无成员", NOW))
        conn.execute("DELETE FROM taxa WHERE id=?", (o["id"],))
    conn.commit()
    print("清理空壳属: %d" % len(orphan))

    print()
    print("=== 校验 ===")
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
        ("重复的属拉丁名",
         """SELECT COUNT(*) FROM (SELECT name_latin FROM taxa WHERE rank='genus'
            AND name_latin IS NOT NULL GROUP BY name_latin HAVING COUNT(*)>1)"""),
        ("种学名属名与所属属不符",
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
        print("  %s%-28s %d" % ("OK " if cnt == 0 else "!! ", label, cnt))
    for r in conn.execute("SELECT rank,COUNT(*) n FROM taxa GROUP BY rank ORDER BY n DESC"):
        print("    %-10s %d" % (r["rank"], r["n"]))
    conn.close()
    print()
    print("=== 完成 ===" if ok else "=== 完成（仍有残留）===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
