"""
博物学家 · 补拉错配属的层级
=============================
GBIF 的 species/match?genus=X&rank=GENUS 是按"属名"匹配的，
遇到与植物/贝类/甲壳类同名的昆虫属就会张冠李戴：

    Opilio fenestratus   (窗奥郭公虫，鞘翅目郭公虫科)
        -> GBIF 匹配到盲蛛目 Phalangiidae
    Staurophora celsia   (干纹夜蛾，鳞翅目夜蛾科)
        -> GBIF 匹配到硅藻科 Anomoeoneidaceae
    Xantho rhoehortensiaria  (花园潢尺蛾，鳞翅目)
        -> GBIF 匹配到甲壳类 Xanthidae

这些是真昆虫，只是匹配到了同名异界属。
解法：改用**完整学名**去 match，让 GBIF 落到真正的物种条目上，
再从它的 higherClassificationMap 取科和目。

用法：
    python tools/refetch_mismatched.py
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

# 已知与昆虫同名的非昆虫属
PLANTISH = {"Cuscuta", "Convolvulaceae"}


def load_cache():
    if os.path.exists(HIER):
        with open(HIER, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_cache(cache):
    tmp = HIER + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=1, sort_keys=True)
    try:
        os.replace(tmp, HIER)
    except OSError:
        with open(HIER, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False, indent=1, sort_keys=True)


def match_species(binomial):
    """用完整学名查 GBIF，返回该物种条目的科/目。"""
    url = ("https://api.gbif.org/v1/species/match?name=" +
           urllib.parse.quote(binomial) + "&verbose=false")
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            d = json.loads(r.read().decode("utf-8"))
    except Exception as ex:
        return {"_error": str(ex)}
    if not d or d.get("confidence", 0) < 90:
        return None
    hcm = d.get("higherClassificationMap") or {}
    family = hcm.get("family") or d.get("family")
    order = hcm.get("order") or d.get("order")
    genus = hcm.get("genus") or d.get("genus")
    klass = hcm.get("class") or d.get("class")
    if not family or not order:
        return None
    return {
        "family": family, "order": order,
        "genus": genus, "class": klass,
        "key": d.get("usageKey"), "confidence": d.get("confidence"),
        "canonicalName": d.get("canonicalName"),
    }


def main():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    cache = load_cache()

    # 找出所有 GBIF 匹配到非昆虫纲的属
    bad = []
    for r in c.execute("""SELECT id, name_latin FROM taxa WHERE rank='genus'"""):
        g = (r["name_latin"] or "").strip()
        if not g:
            continue
        info = cache.get(g)
        if isinstance(info, dict) and info.get("class") \
                and info["class"] != "Insecta":
            bad.append((g, r["id"], info.get("class")))

    print("GBIF 匹配到非昆虫纲的属: %d" % len(bad))
    for g, gid, kl in bad:
        print("  %-22s class=%s" % (g, kl))
    print()

    fixed = 0
    for g, gid, kl in bad:
        # 该属下的种
        rows = c.execute("""SELECT id, name_latin FROM taxa
                            WHERE genus_id=? AND rank='species'""", (gid,)).fetchall()
        if not rows:
            print("  %-22s 属下无种，跳过" % g)
            continue
        # 用第一个种的全学名去查，看能否落到真昆虫
        got = None
        for r in rows:
            res = match_species(r["name_latin"])
            if res and res.get("_error"):
                print("  %-22s 网络错误: %s" % (g, res["_error"]))
                break
            if res:
                got = res
                break
            time.sleep(0.4)
        if not got:
            print("  %-22s 用全学名也查不到，保留原缓存" % g)
            continue
        print("  %-22s -> %s / %s (class=%s)  via %s"
              % (g, got["family"], got["order"], got.get("class"),
                 got.get("canonicalName")))
        # 用全学名查到的科/目覆盖属级缓存
        cache[g] = {
            "family": got["family"], "order": got["order"],
            "class": got.get("class"), "genus": got.get("genus"),
            "key": got.get("key"), "confidence": got.get("confidence"),
            "_refetched_by_species": True,
        }
        fixed += 1
        time.sleep(0.4)

    save_cache(cache)
    print()
    print("修正属数: %d" % fixed)
    c.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
