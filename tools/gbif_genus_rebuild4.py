# -*- coding: utf-8 -*-
"""
用 GBIF species/search 反查每个种的权威属名（v4）
=================================================
为什么用 search 而不是 match
---------------------------
GBIF 的 species/match 是"回退式"匹配：查 Coccinella septempunctata
会返回 matchType=EXACT 但 canonicalName=Animalia（退到界级），
加上 &kingdom=Animalia 反而更糟。
species/search 才是真正的名称检索，且能同时返回同物异名
（Neustrotia noloides -> accepted: Eustrotia noloides）。

策略
----
1. 对每个种的学名（保留原始空格，另做去空格变体）查 species/search
2. 从结果里挑：
   - 优先 accepted 非空（异名已归到接受名）
   - 否则取 canonicalName 与查询名最接近的一条
   - genus 字段为空时，从 canonicalName 的首词推导
3. 用 canonicalName + genus 重建 genus_members
4. 属条目按权威 genus 建/改名，多余的合并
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
CACHE = os.path.join(ROOT, "work", "gbif_search_cache.json")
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


def search(q):
    """species/search，返回精简结果列表。"""
    if q in _cache:
        return _cache[q]
    url = ("https://api.gbif.org/v1/species/search?q="
           + urllib.parse.quote(q) + "&limit=20")
    try:
        with _lock:
            _nreq[0] += 1
        d = http_json(url)
        rows = []
        for r in d.get("results", []):
            rows.append({
                "cn": (r.get("canonicalName") or "").strip(),
                "genus": (r.get("genus") or "").strip(),
                "rank": (r.get("rank") or "").upper(),
                "accepted": (r.get("accepted") or "").strip(),
                "status": (r.get("taxonomicStatus") or "").upper(),
                "kingdom": (r.get("kingdom") or "").strip(),
            })
    except Exception:
        rows = []
    _cache[q] = rows
    return rows


def pick(rows, query_norm):
    """从检索结果里挑权威属名。

    query_norm 是查询名的去空格小写形式。

    过滤掉明显的噪音：
      - Incertae sedis（分类未定）
      - 细菌共生体（Wolbachia / Flavobacterium endosymbiont ...）
      - 属名带 "endymbiont" / "spec." / "incertae"
      - 检索词与返回名完全对不上（只在 accepted 字段里出现）
    """
    best = None
    for r in rows:
        cn = r["cn"]
        if not cn:
            continue
        if r["rank"] not in ("SPECIES", "SUBSPECIES", "VARIETY", "FORM"):
            # rank 为空时，若有 accepted 名字仍可用
            if not (r["rank"] == "" and r["accepted"]):
                continue
        if r["kingdom"] and r["kingdom"] not in ("Animalia", "Metazoa", "Animalia/Metazoa"):
            continue
        low = cn.lower()
        if "incertae" in low or "endymbiont" in low or "incertae sedis" in low:
            continue
        if " spec" in low or low.endswith(" sp."):
            continue
        # genus 字段本身也要检查（共生体记录的 genus 常是细菌名）
        gl = (r["genus"] or "").lower()
        if "endymbiont" in gl or "wolbachia" in gl or "flavobacterium" in gl:
            continue
        genus = r["genus"]
        acc = r["accepted"]
        # 同物异名：接受名优先
        if acc:
            # "Incertae sedis" 是分类未定，不是学名
            if acc.lower().startswith("incertae"):
                continue
            # 细菌共生体不是昆虫
            if "endymbiont" in acc.lower() or "endosymbiont" in acc.lower():
                continue
            m = re.match(r"^([A-Z][a-z]+)\s+([a-z][a-z-]+)$", acc)
            if not m:
                continue
            canon, g2 = m.group(1), m.group(2)
            # 接受名的属必须和查询名对得上，否则是别的物种
            if cn.lower().replace(" ", "") == query_norm:
                score = 100
            elif canon.lower() + g2.lower() == query_norm:
                score = 95
            else:
                # 只是"某条结果恰好有个 accepted"，不可信
                continue
            if best is None or score > best[0]:
                best = (score, acc, canon)
            continue
        if not genus:
            m = re.match(r"^([A-Z][a-z]+)\s+([a-z][a-z-]+)$", cn)
            if not m:
                continue
            genus = m.group(1)
        # 只有属名没有种加词的（"Meimuna"、"Scaphoideus"）不能用来定属，
        # 因为那只是属级记录，种加词未知。
        if len(cn.split()) < 2:
            continue
        # canonicalName 必须和查询名一致，否则是"别的种恰好被搜出来"
        if cn.lower().replace(" ", "") != query_norm:
            continue
        score = 80
        if best is None or score > best[0]:
            best = (score, cn, genus)
    return best


def query_variants(lat):
    """一个学名的检索变体。

    "Genus sp" 这种未定种没法靠 GBIF 定属，直接放弃。
    """
    raw = (lat or "").strip()
    if not raw:
        return []
    parts = raw.split()
    if len(parts) >= 2 and parts[-1].lower() in ("sp", "sp.", "spec.", "spp."):
        return []
    out = []
    if " " in raw:
        out.append(raw)
        out.append(raw.replace(" ", ""))
    else:
        out.append(raw)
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

    species = conn.execute(
        """SELECT t.id, t.name_zh, t.name_latin, t.genus_id, g.name_latin gl
           FROM taxa t LEFT JOIN taxa g ON g.id=t.genus_id
           WHERE t.rank='species' AND t.name_latin IS NOT NULL
             AND TRIM(t.name_latin)<>''""").fetchall()
    print("物种数: %d" % len(species))

    variants = set()
    for s in species:
        for v in query_variants(s["name_latin"]):
            variants.add(v)
    variants = sorted(variants)
    print("检索词: %d" % len(variants))

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = [ex.submit(search, q) for q in variants]
        done = 0
        for fu in as_completed(futs):
            done += 1
            if done % 300 == 0:
                print("    %d/%d (%.0fs, 请求 %d)" %
                      (done, len(variants), time.time() - t0, _nreq[0]))
                save_cache()
    save_cache()
    print("  完成 (%.0fs, 请求 %d)" % (time.time() - t0, _nreq[0]))

    sid_genus, sid_canon, sid_how = {}, {}, {}
    for s in species:
        raw = (s["name_latin"] or "").strip()
        qn = raw.replace(" ", "").lower()
        best = None
        # 原样（含空格）优先，去空格版本只作兜底且分数打折
        for vi, v in enumerate(query_variants(raw)):
            r = pick(search(v), qn)
            if r and vi == 0:
                r = (r[0] + 5, r[1], r[2])
            if r and (best is None or r[0] > best[0]):
                best = r
        if best:
            sid_canon[s["id"]] = best[1]
            sid_genus[s["id"]] = best[2]
            sid_how[s["id"]] = best[0]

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

    bak = DB + ".bak_gbifgenus4_%s" % time.strftime("%Y%m%d_%H%M%S")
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
    n_merge = 0
    for sid, cn in sid_canon.items():
        cur = conn.execute("SELECT name_latin FROM taxa WHERE id=?", (sid,)).fetchone()[0]
        if cur == cn:
            continue
        # 同名冲突：GBIF 把两个种归到同一个接受名 -> 合并
        other = conn.execute(
            "SELECT id FROM taxa WHERE rank='species' AND name_latin=? AND id<>?",
            (cn, sid)).fetchone()
        if other:
            keep, drop = (sid, other["id"]) if sid < other["id"] else (other["id"], sid)
            # 把 drop 的资料并入 keep
            for col in ("name_zh", "authority", "distribution_cn",
                        "distribution_global", "habitat", "season",
                        "body_length", "host_plants", "rarity", "red_list",
                        "raw_description", "notes"):
                dv = conn.execute("SELECT %s FROM taxa WHERE id=?" % col,
                                  (drop,)).fetchone()[0]
                kv = conn.execute("SELECT %s FROM taxa WHERE id=?" % col,
                                  (keep,)).fetchone()[0]
                if not kv and dv:
                    conn.execute("UPDATE taxa SET %s=? WHERE id=?" % col, (dv, keep))
            # 子记录迁移
            for tbl, col in (("character_sources", "taxon_id"),
                             ("taxon_sources", "taxon_id"),
                             ("figures", "taxon_id"),
                             ("species_keys", "taxon_id"),
                             ("questions", "taxon_id"),
                             ("confusable_pairs", "taxon_a")):
                try:
                    conn.execute("UPDATE %s SET %s=? WHERE %s=?" % (tbl, col, col),
                                 (keep, drop))
                except sqlite3.Error:
                    pass
            # genus_members 稍后整体重建，这里先不管
            conn.execute("""INSERT INTO merge_log(target_taxon_id,incoming,incoming_key,
                             match_type,score,action,detail,created_at)
                             VALUES(?,?,?,?,?,?,?,?)""",
                         (keep, "taxon:%s" % drop, str(drop), "manual", 1.0,
                          "species_merge", "GBIF 接受名相同: %s" % cn, NOW))
            conn.execute("DELETE FROM taxa WHERE id=?", (drop,))
            n_merge += 1
            continue
        conn.execute("UPDATE taxa SET name_latin=? WHERE id=?", (cn, sid))
        n += 1
    conn.commit()
    print("更新学名: %d，合并重名种: %d" % (n, n_merge))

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

    # 合并/改名后整体重建 genus_members，保证没有重复或悬空
    conn.execute("DELETE FROM genus_members")
    n = 0
    for g, sids in by_genus.items():
        gid = gid_of.get(g)
        if not gid:
            continue
        for sid in sids:
            if conn.execute("SELECT 1 FROM taxa WHERE id=?", (sid,)).fetchone() is None:
                continue
            conn.execute(
                "INSERT OR IGNORE INTO genus_members(genus_id,species_id) VALUES(?,?)",
                (gid, sid))
            n += 1
    conn.execute("""UPDATE taxa SET genus_id=(
                      SELECT gm.genus_id FROM genus_members gm
                      WHERE gm.species_id = taxa.id)""")
    conn.commit()
    print("重建成员关系(最终): %d" % n)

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
