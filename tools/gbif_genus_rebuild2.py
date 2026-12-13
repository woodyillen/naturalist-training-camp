# -*- coding: utf-8 -*-
"""
用 GBIF 反查每个种的权威属名（修正版）
=================================================
问题
----
上一版把学名的空格全去掉再查 GBIF（"Paratenoderasinensis"），
GBIF match 不认，返回 matchType=NONE。

修正
----
1. 先用**原样**学名（带空格）查 GBIF —— 大部分种学名本来就有空格
2. 若查不到，用"当前属名 + 剩余部分"拼出候选再查
   （Parate + noderasinensis -> Parate noderasinensis）
3. 若仍查不到，把"去空格连写名"里的属前缀用 suggest 前缀扩展，
   拼上种加词再查
4. 记录所有用过的查询串到缓存，避免重复请求
"""
import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from collections import defaultdict

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "db", "naturalist.db")
CACHE = os.path.join(ROOT, "work", "gbif_match_cache.json")
NOW = time.strftime("%Y-%m-%d %H:%M:%S")
WORKERS = 8

_cache = {}
if os.path.exists(CACHE):
    try:
        with open(CACHE, "r", encoding="utf-8") as f:
            _cache = json.load(f)
    except (ValueError, OSError):
        _cache = {}
_nreq = [0]


def save_cache():
    tmp = CACHE + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_cache, f, ensure_ascii=False)
        os.replace(tmp, CACHE)
    except OSError:
        pass


def http_json(url):
    req = urllib.request.Request(url, headers={"User-Agent": "NaturalistBot/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def match(name):
    if name in _cache:
        return _cache[name]
    url = "https://api.gbif.org/v1/species/match?q=" + urllib.parse.quote(name)
    try:
        _nreq[0] += 1
        d = http_json(url)
    except Exception:
        d = None
    _cache[name] = d
    return d


def suggest(prefix):
    key = "SUG:" + prefix
    if key in _cache:
        return _cache[key]
    url = "https://api.gbif.org/v1/species/suggest?q=" + urllib.parse.quote(prefix)
    try:
        _nreq[0] += 1
        d = http_json(url)
    except Exception:
        d = []
    _cache[key] = d
    return d


def valid(d):
    if not d or "error" in d:
        return None
    if (d.get("matchType") or "").upper() == "NONE":
        return None
    rank = (d.get("rank") or "").upper()
    if rank not in ("SPECIES", "SUBSPECIES", "VARIETY", "FORM"):
        return None
    cn = (d.get("canonicalName") or "").strip()
    g = (d.get("genus") or "").strip()
    if not cn or not g:
        return None
    return cn, g


def candidates(lat, cur_genus):
    """生成一个种的候选查询串（按优先级）。"""
    out = []
    raw = (lat or "").strip()
    if not raw:
        return out
    joined = raw.replace(" ", "")
    # 1) 原样
    if " " in raw:
        out.append(raw)
    # 2) 当前属名 + 后缀
    if cur_genus:
        gl = cur_genus.strip()
        if gl and joined.lower().startswith(gl.lower()):
            out.append("%s %s" % (gl, joined[len(gl):]))
        # 3) 当前属名 + 原名第二段
        parts = raw.split()
        if len(parts) >= 2 and parts[0].lower() != gl.lower():
            out.append("%s %s" % (gl, parts[-1]))
    # 4) 用 suggest 扩展连写名的属前缀
    for i in range(4, min(16, len(joined) - 2)):
        pre, rest = joined[:i], joined[i:]
        if not rest.isalpha() or not rest.islower():
            continue
        sug = suggest(pre)
        for s in (sug or [])[:8]:
            cn = (s.get("canonicalName") or "").strip()
            if not cn:
                continue
            if cn.lower().startswith(pre.lower()):
                out.append("%s %s" % (cn, rest))
    # 去重保序
    seen = set()
    res = []
    for c in out:
        if c not in seen:
            seen.add(c)
            res.append(c)
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row

    species = conn.execute(
        """SELECT t.id, t.name_zh, t.name_latin, t.genus_id,
                  g.name_latin gl
           FROM taxa t LEFT JOIN taxa g ON g.id=t.genus_id
           WHERE t.rank='species' AND t.name_latin IS NOT NULL
             AND TRIM(t.name_latin)<>''""").fetchall()
    print("物种数: %d" % len(species))

    # 先把 suggest 的前缀查好
    pres = set()
    for s in species:
        joined = (s["name_latin"] or "").replace(" ", "")
        for i in range(4, min(16, len(joined) - 2)):
            pres.add(joined[:i])
    pres = sorted(pres)
    print("待查前缀: %d" % len(pres))
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = [ex.submit(suggest, p) for p in pres]
        done = 0
        for fu in as_completed(futs):
            done += 1
            if done % 300 == 0:
                print("    %d/%d (%.0fs, 请求 %d)" %
                      (done, len(pres), time.time() - t0, _nreq[0]))
                save_cache()
    save_cache()
    print("  完成 (%.0fs, 请求 %d)" % (time.time() - t0, _nreq[0]))

    # 逐种查
    t0 = time.time()
    results = {}
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = {}
        for s in species:
            for c in candidates(s["name_latin"], s["gl"]):
                if c not in futs:
                    futs[ex.submit(match, c)] = c
        done = 0
        for fu in as_completed(futs):
            done += 1
            if done % 300 == 0:
                print("    %d/%d (%.0fs, 请求 %d)" %
                      (done, len(futs), time.time() - t0, _nreq[0]))
                save_cache()
    save_cache()
    print("  查询完成 (%.0fs, 请求 %d)" % (time.time() - t0, _nreq[0]))

    # 逐种取第一个有效结果
    sid_genus, sid_canon, sid_how = {}, {}, {}
    for s in species:
        for c in candidates(s["name_latin"], s["gl"]):
            v = valid(match(c))
            if v:
                sid_canon[s["id"]], sid_genus[s["id"]] = v
                sid_how[s["id"]] = c
                break

    print("匹配成功: %d / %d" % (len(sid_genus), len(species)))

    by_genus = defaultdict(list)
    for sid, g in sid_genus.items():
        by_genus[g].append(sid)
    print("涉及权威属: %d" % len(by_genus))

    cur_map = {s["id"]: s for s in species}
    changes = []
    for sid, g in sid_genus.items():
        s = cur_map[sid]
        if (s["gl"] or "").lower() != g.lower():
            changes.append((sid, s["name_zh"], s["name_latin"],
                            sid_canon.get(sid), s["gl"], g))
    print("需改属归属: %d" % len(changes))

    if not args.apply:
        print()
        for ch in changes[:70]:
            print("   #%-5s %-14s %-30r -> %-32r 属 %s -> %s" % ch)
        print("\n(--report 模式，加 --apply 写库)")
        conn.close()
        return 0

    bak = DB + ".bak_gbifgenus_%s" % time.strftime("%Y%m%d_%H%M%S")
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
