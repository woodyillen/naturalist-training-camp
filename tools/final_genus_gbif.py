# -*- coding: utf-8 -*-
"""
用原始连写学名向 GBIF 求证属名，修正最后的 26 个种
=================================================
背景
----
这批种的学名在库里是 "Peri phylluskoelreuteriae" 这种——OCR 把属名和种加词
拆开了。早期 GBIF 前缀扩展给出的属名（Periwinkla / Acanthonyx / Protogenia…）
全是猜的，而且多数是错的。

正确做法
--------
最早的备份（naturalist.db.bak_20261204_*）里存的是没被 OCR 拆开的连写名
（"Periphylluskoelreuteriae"）。把连写名按"属名 + 种加词"重新切开后，
拿 "属名 种加词" 去 GBIF species/search 求证，就能拿到权威属名。

切分点
------
用 GBIF suggest?q=<属名前缀> 拿到该属下的种，取其中种加词与目标后缀吻合的，
确定切分位置；随后用完整双名去 species/search 校验。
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
CACHE = os.path.join(ROOT, "work", "gbif_final_cache.json")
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
    url = "https://api.gbif.org/v1/species/search?q=" + urllib.parse.quote(q) + "&limit=10"
    try:
        with _lock:
            _nreq[0] += 1
        d = http_json(url)
        rows = [{"cn": (r.get("canonicalName") or "").strip(),
                 "genus": (r.get("genus") or "").strip(),
                 "rank": (r.get("rank") or "").upper(),
                 "accepted": (r.get("accepted") or "").strip()}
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

    # 当前这些"首词与属不符"的种
    rows = conn.execute(
        """SELECT t.id,t.name_zh,t.name_latin,g.name_latin gl
           FROM taxa t JOIN taxa g ON g.id=t.genus_id
           WHERE t.rank='species' AND t.name_latin IS NOT NULL
             AND INSTR(t.name_latin,' ')>0
             AND LOWER(SUBSTR(t.name_latin,1,INSTR(t.name_latin,' ')-1))
                 <> LOWER(g.name_latin)"""
    ).fetchall()
    print("待处理: %d" % len(rows))

    # 收集连写名 + 各种切分变体
    joined = {}
    for r in rows:
        j = (r["name_latin"] or "").replace(" ", "")
        if j:
            joined[r["id"]] = j
    uniq = sorted(set(joined.values()))
    print("连写名: %d" % len(uniq))

    # GBIF 的 canonicalName 是"属名 种加词"带空格，
    # 所以对每个连写名，尝试所有可能的切分点，构造 "属名 种加词" 变体
    variants = set()
    for j in uniq:
        for i in range(4, min(18, len(j) - 2)):
            g, e = j[:i], j[i:]
            if not e.isalpha() or not e.islower():
                continue
            variants.add("%s %s" % (g, e))
    variants = sorted(variants)
    print("检索变体: %d" % len(variants))

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = [ex.submit(search, q) for q in variants]
        done = 0
        for fu in as_completed(futs):
            done += 1
            if done % 100 == 0:
                print("    %d/%d (%.0fs, 请求 %d)" %
                      (done, len(variants), time.time() - t0, _nreq[0]))
                save_cache()
    save_cache()
    print("  完成 (%.0fs, 请求 %d)" % (time.time() - t0, _nreq[0]))

    # 从检索结果里挑权威属名 + 学名
    plan = []
    for r in rows:
        j = joined.get(r["id"])
        if not j:
            continue
        best = None
        # 先看连写名本身
        cands = [j] + sorted(
            v for v in variants if v.replace(" ", "").lower() == j.lower())
        for v in cands:
            for res in search(v):
                cn = (res.get("cn") or "").strip()
                g = (res.get("genus") or "").strip()
                rank = res.get("rank")
                if rank not in ("SPECIES", "SUBSPECIES", "VARIETY", "FORM"):
                    continue
                low = cn.lower()
                if "incertae" in low or "endymbiont" in low:
                    continue
                acc = (res.get("accepted") or "").strip()
                if acc and "incertae" not in acc.lower():
                    m = re.match(r"^([A-Z][a-z]+)\s+([a-z][a-z-]+)$", acc)
                    if m:
                        cn, g = acc, m.group(1)
                if not g:
                    m = re.match(r"^([A-Z][a-z]+)\s+([a-z][a-z-]+)$", cn)
                    if not m:
                        continue
                    g = m.group(1)
                # 权威双名去空格后必须等于连写名
                if cn.lower().replace(" ", "") != j.lower():
                    continue
                if best is None or len(g) > len(best[1]):
                    best = (cn, g)
            if best:
                break
        if best:
            plan.append((r["id"], r["name_zh"], r["name_latin"], best[0], best[1]))
        else:
            plan.append((r["id"], r["name_zh"], r["name_latin"], None, None))

    print()
    print("=== 方案 ===")
    for sid, zh, old, new, g in plan:
        if new:
            print("   #%-5s %-18s %-32r -> %-32r 属=%s" % (sid, zh, old, new, g))
        else:
            print("   #%-5s %-18s %-32r -> ?? (GBIF 未找到)" % (sid, zh, old))

    n_ok = sum(1 for p in plan if p[3])
    print()
    print("可确定: %d / %d" % (n_ok, len(plan)))

    if not args.apply:
        conn.close()
        return 0

    bak = DB + ".bak_finalgen_%s" % time.strftime("%Y%m%d_%H%M%S")
    shutil.copy2(DB, bak)
    print("\n备份:", bak)

    # 建/找属
    genus_by_latin = {}
    for r in conn.execute("SELECT id,name_latin FROM taxa WHERE rank='genus'"):
        if r["name_latin"]:
            genus_by_latin.setdefault(r["name_latin"], r["id"])

    gid_of = {}
    for sid, zh, old, new, g in plan:
        if not new:
            continue
        if g in genus_by_latin:
            gid_of[sid] = genus_by_latin[g]
        else:
            base = re.sub(r"[科目亚科].*$", "", zh) or g
            cur = conn.execute(
                "INSERT INTO taxa(rank,name_zh,name_latin,rank_level,notes,created_at,updated_at)"
                " VALUES('genus',?,?,?,?,?,?)",
                (base + "属", g, 4, "GBIF 权威属名", NOW, NOW))
            gid_of[sid] = cur.lastrowid
            genus_by_latin[g] = cur.lastrowid
            print("   新建属 #%s %s属 (%s)" % (cur.lastrowid, base, g))
    conn.commit()

    # 更新学名 + 挂属
    n = 0
    for sid, zh, old, new, g in plan:
        if not new:
            continue
        other = conn.execute(
            "SELECT id FROM taxa WHERE rank='species' AND name_latin=? AND id<>?",
            (new, sid)).fetchone()
        if other:
            print("   跳过 #%s（%s 已被占用）" % (sid, new))
            continue
        conn.execute("UPDATE taxa SET name_latin=? WHERE id=?", (new, sid))
        gid = gid_of[sid]
        conn.execute("DELETE FROM genus_members WHERE species_id=? AND genus_id<>?",
                     (sid, gid))
        conn.execute("INSERT OR IGNORE INTO genus_members(genus_id,species_id) VALUES(?,?)",
                     (gid, sid))
        conn.execute("UPDATE taxa SET genus_id=? WHERE id=?", (gid, sid))
        n += 1
    conn.commit()
    print("已修: %d" % n)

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
