"""
博物学家 · 按全学名补齐剩余属的层级
===================================
有些属名是真实存在的，只是 GBIF 的属名检索匹配不到
（分类调整、新近记录、或拼写差异）。

解法：改用**完整学名**（属名+种加词）去 match，
GBIF 会落到具体的物种条目上，从它的 higherClassificationMap
取科和目。

用法：
    python tools/fetch_hierarchy_by_species.py
"""
import json
import os
import sqlite3
import sys
import time
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8")

DB = os.path.join(ROOT, "db", "naturalist.db")
HIER = os.path.join(ROOT, "work", "gbif_genus_hierarchy.json")
UA = "naturalist-training-app/1.0"


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.loads(r.read().decode("utf-8"))


def match_species(binomial):
    """用完整学名查 GBIF，取该物种条目的科/目。"""
    url = ("https://api.gbif.org/v1/species/match?name=" +
           urllib.parse.quote(binomial) + "&verbose=false")
    try:
        d = get(url)
    except Exception as ex:
        return {"_error": str(ex)}
    if not d or d.get("confidence", 0) < 90:
        return None
    hcm = d.get("higherClassificationMap") or {}
    family = hcm.get("family") or d.get("family")
    order = hcm.get("order") or d.get("order")
    klass = hcm.get("class") or d.get("class")
    genus = hcm.get("genus") or d.get("genus")
    if not family or not order:
        return None
    return {"family": family, "order": order, "class": klass,
            "genus": genus, "key": d.get("usageKey"),
            "confidence": d.get("confidence"),
            "canonicalName": d.get("canonicalName")}


def main():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    cache = json.load(open(HIER, "r", encoding="utf-8")) \
        if os.path.exists(HIER) else {}

    # 找出所有还没有 GBIF 归属的属
    todo = []
    for r in c.execute("""SELECT id, name_latin FROM taxa WHERE rank='genus'"""):
        g = (r["name_latin"] or "").strip()
        if not g:
            continue
        info = cache.get(g)
        if isinstance(info, dict) and info.get("family") and info.get("order"):
            continue
        todo.append((g, r["id"]))

    print("待补齐属: %d" % len(todo))
    fixed = 0
    for g, gid in todo:
        rows = c.execute("""SELECT name_latin FROM taxa WHERE genus_id=?
                            AND rank='species'""", (gid,)).fetchall()
        got = None
        for r in rows:
            latin = (r["name_latin"] or "").strip()
            if not latin:
                continue
            res = match_species(latin)
            if res and res.get("_error"):
                print("  %-22s 网络错误 %s" % (g, res["_error"]))
                break
            if res:
                got = res
                break
            time.sleep(0.35)
        if not got:
            print("  %-22s 仍查不到" % g)
            continue
        print("  %-22s -> %-22s %-20s (class=%s) via %s"
              % (g, got["family"], got["order"], got.get("class"),
                 got.get("canonicalName")))
        cache[g] = got
        fixed += 1
        time.sleep(0.35)

    with open(HIER, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=1, sort_keys=True)
    print()
    print("补齐属: %d / %d" % (fixed, len(todo)))
    c.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
