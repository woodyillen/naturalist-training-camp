# -*- coding: utf-8 -*-
"""
用 GBIF 反查每个种的权威属名，修正属-种错挂
=================================================
思路
----
不靠前缀猜测，直接拿种的学名去 GBIF species/match 查，
取返回的 genus 作为权威属名，再重建 genus_members。

这样：
  - "Coccinella septempunctata" -> genus=Coccinella
  - "Parate noderasinensis"     -> genus=Paratenoptera（若 GBIF 有）
属名就来自 GBIF 的真实数据，而不是猜。

流程
----
1. 收集所有种的学名，去空格拼成 "Genusspecies"
2. GBIF species/match 批量校验，取 canonicalName + genus
3. 按 genus 分组，落到 genus_members
4. 属条目按 genus 建/改名，多余属合并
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
    """GBIF species/match，返回 dict 或 None。"""
    if name in _cache:
        return _cache[name]
    url = ("https://api.gbif.org/v1/species/match?q="
           + urllib.parse.quote(name))
    try:
        _nreq[0] += 1
        d = http_json(url)
    except Exception:
        d = None
    _cache[name] = d
    return d


def join_binomial(lat):
    """'Parate noderasinensis' -> 'Paratenoderasinensis'
       'Coccinella septempunctata' -> 'Coccinella septempunctata'"""
    t = (lat or "").strip()
    if not t:
        return None
    if " " in t:
        return t.replace(" ", "")
    return t


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row

    species = conn.execute(
        """SELECT t.id, t.name_zh, t.name_latin, t.genus_id
           FROM taxa t WHERE t.rank='species' AND t.name_latin IS NOT NULL
             AND TRIM(t.name_latin)<>''""").fetchall()
    print("物种数: %d" % len(species))

    queries = {}
    for s in species:
        q = join_binomial(s["name_latin"])
        if q:
            queries.setdefault(q, []).append(s["id"])
    print("待查双名: %d" % len(queries))

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = {ex.submit(match, q): q for q in queries}
        done = 0
        for fu in as_completed(futs):
            done += 1
            if done % 200 == 0:
                print("    %d/%d (%.0fs, 请求 %d)" %
                      (done, len(queries), time.time() - t0, _nreq[0]))
                save_cache()
    save_cache()
    print("  完成 (%.0fs, 请求 %d)" % (time.time() - t0, _nreq[0]))

    # 解析结果
    sid_genus = {}     # species_id -> 权威属名
    sid_canon = {}     # species_id -> 权威学名
    for q, sids in queries.items():
        d = match(q)
        if not d or "error" in d:
            continue
        rank = (d.get("rank") or "").upper()
        cn = (d.get("canonicalName") or "").strip()
        g = (d.get("genus") or "").strip()
        if rank not in ("SPECIES", "SUBSPECIES", "VARIETY", "FORM"):
            continue
        if not g or not cn:
            continue
        for sid in sids:
            sid_genus[sid] = g
            sid_canon[sid] = cn

    print("匹配成功: %d / %d" % (len(sid_genus), len(species)))

    # 按权威属名分组
    by_genus = defaultdict(list)
    for sid, g in sid_genus.items():
        by_genus[g].append(sid)

    print("涉及权威属: %d" % len(by_genus))

    if not args.apply:
        print()
        # 预览变化最大的
        cur_map = {s["id"]: s for s in species}
        changes = []
        for sid, g in sid_genus.items():
            s = cur_map[sid]
            old_genus = None
            if s["genus_id"]:
                r = conn.execute("SELECT name_latin FROM taxa WHERE id=?",
                                 (s["genus_id"],)).fetchone()
                old_genus = r["name_latin"] if r else None
            if (old_genus or "").lower() != g.lower():
                changes.append((sid, s["name_zh"], s["name_latin"],
                                sid_canon.get(sid), old_genus, g))
        print("需改属归属的种: %d" % len(changes))
        for ch in changes[:60]:
            print("   #%-5s %-14s %-30r -> %-30r  属 %s -> %s" % ch)
        print("\n(--report 模式，加 --apply 写库)")
        conn.close()
        return 0

    bak = DB + ".bak_gbifgenus_%s" % time.strftime("%Y%m%d_%H%M%S")
    shutil.copy2(DB, bak)
    print("\n备份:", bak)

    # 1) 建/改属条目
    genus_by_latin = {}
    for r in conn.execute("SELECT id,name_latin FROM taxa WHERE rank='genus'"):
        if r["name_latin"]:
            genus_by_latin.setdefault(r["name_latin"], r["id"])

    gid_of = {}
    for g, sids in by_genus.items():
        if g in genus_by_latin:
            gid_of[g] = genus_by_latin[g]
        else:
            zh = conn.execute(
                "SELECT name_zh FROM taxa WHERE id IN (%s)" %
                ",".join("?" * len(sids)), sids).fetchone()
            # 用第一个种的中文名去掉"属/科/目"后缀 + 属
            base = (zh["name_zh"] if zh else g) or g
            base = re.sub(r"[科目亚科].*$", "", base) or g
            cur = conn.execute(
                "INSERT INTO taxa(rank,name_zh,name_latin,rank_level,notes,created_at,updated_at)"
                " VALUES('genus',?,?,?,?,?,?)",
                (base + "属", g, 4, "GBIF 权威属名", NOW, NOW))
            gid_of[g] = cur.lastrowid
            print("  新建属 #%s %s (%s)" % (cur.lastrowid, base + "属", g))
    conn.commit()

    # 2) 重建 genus_members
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

    # 3) 写回权威学名
    n = 0
    for sid, cn in sid_canon.items():
        cur = conn.execute("SELECT name_latin FROM taxa WHERE id=?", (sid,)).fetchone()[0]
        if cur != cn:
            conn.execute("UPDATE taxa SET name_latin=? WHERE id=?", (cn, sid))
            n += 1
    conn.commit()
    print("更新学名: %d" % n)

    # 4) 合并重名属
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

    # 5) 清理无成员属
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

    # 校验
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
