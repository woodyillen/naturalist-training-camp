# -*- coding: utf-8 -*-
"""从 GBIF 拉取属级中文名，补齐占位属名。

背景
----
图鉴只在种级印中文名，不印属级中文名，所以 712 个属的中文名
目前是「拉丁名 + 属」这种占位名（如 "Coleophora属"）。
GBIF 的 species/<key>/vernacularNames 提供中文俗名（language=zho），
是权威来源。

两个坑
------
1. **GBIF 的中文名是繁体**（"裳蛾屬"），而图鉴用的是简体。
   用 OpenCC 转成简体（工具会自动降级为内置字表）。
2. **GBIF 只覆盖一部分属**：不是每个属都有中文俗名。
   找不到就留空，不硬凑。

流程
----
1. 用已有缓存（work/gbif_cache.json 等）拿属 -> GBIF key
2. 缺 key 的用 species/match 按拉丁名查
3. 逐个拉 vernacularNames，取中文（zho/zh/chi）
4. 繁体转简体
5. 只接受「纯中文、2-12 字」的名称
6. 结果增量写入 work/genus_zh_gbif.json，可断点续跑

用法
----
    python tools/fetch_genus_zh.py           # 增量续跑（自动跳过已查过的）
    python tools/fetch_genus_zh.py --reset   # 忽略缓存重跑
    python tools/fetch_genus_zh.py --apply   # 写回 genus_zh_map.json
"""
import os
import re
import io
import json
import sys
import time
import sqlite3
import argparse
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "db", "naturalist.db")
WORK = os.path.join(ROOT, "work")
OUT = os.path.join(WORK, "genus_zh_gbif.json")

UA = "naturalist-training-app/1.0 (personal study)"
ZH_LANGS = ("zho", "zh", "chi", "zh-hans", "zh-cn", "zh-tw")
HAS_LATIN = re.compile(r"[A-Za-z]")
HAS_HAN = re.compile(r"[\u4e00-\u9fa5]")
TIMEOUT = 12
RETRIES = 2

# --- 繁简转换 ---
try:
    from opencc import OpenCC
    _CC = OpenCC("t2s")
except Exception:                                    # pragma: no cover
    _CC = None

# 兜底字表：OpenCC 不可用时，至少把属名里常见的繁体字转掉
_T2S_FALLBACK = str.maketrans({
    "屬": "属", "蛾": "蛾", "蟲": "虫", "螟": "螟", "蟬": "蝉",
    "蝽": "蝽", "蠅": "蝇", "蟻": "蚁", "蜻": "蜻", "蜓": "蜓",
    "葉": "叶", "花": "花", "金": "金", "毛": "毛", "綠": "绿",
    "灰": "灰", "斑": "斑", "黑": "黑", "紅": "红", "黃": "黄",
    "白": "白", "青": "青", "寬": "宽", "窄": "窄", "細": "细",
    "長": "长", "短": "短", "圓": "圆", "方": "方", "尖": "尖",
    "紋": "纹", "帶": "带", "點": "点", "線": "线", "邊": "边",
    "尾": "尾", "頭": "头", "腹": "腹", "背": "背", "翅": "翅",
    "腳": "脚", "足": "足", "眼": "眼", "角": "角", "嘴": "嘴",
    "鬚": "须", "髮": "发", "鱗": "鳞", "粉": "粉", "囊": "囊",
    "潛": "潜", "細": "细", "蛾": "蛾", "鳳": "凤", "蝶": "蝶",
    "蜂": "蜂", "蟻": "蚁", "蚜": "蚜", "介": "介", "軍": "军",
    "實": "实", "齒": "齿", "螢": "萤", "蠟": "蜡", "蟬": "蝉",
    "鯉": "鲤", "鱸": "鲈", "鯽": "鲫", "鰻": "鳗", "鰍": "鳅",
    "蝦": "虾", "蟹": "蟹", "螺": "螺", "貝": "贝", "蛙": "蛙",
    "龜": "龟", "鼴": "鼹", "猻": "猻", "獅": "狮", "貂": "貂",
    "麥": "麦", "稻": "稻", "穀": "谷", "豆": "豆", "棗": "枣",
})


def to_simplified(s):
    """繁体 -> 简体。"""
    if not s:
        return s
    if _CC is not None:
        try:
            return _CC.convert(s)
        except Exception:
            pass
    return s.translate(_T2S_FALLBACK)


def http_json(url, tries=RETRIES):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code in (404, 400):
                return None
            time.sleep(0.8 * (i + 1))
        except Exception:
            time.sleep(0.8 * (i + 1))
    return None


def load_genus_keys():
    """拉丁属名 -> GBIF key。优先用已有缓存，省网络请求。"""
    keys = {}
    for fn in ("gbif_cache.json", "gbif_trunc_cache.json",
               "gbif_genus_hierarchy.json"):
        p = os.path.join(WORK, fn)
        if not os.path.exists(p):
            continue
        try:
            with io.open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        for k, v in data.items():
            if isinstance(v, dict):
                key = v.get("usageKey") or v.get("genusKey") or v.get("key")
                if key:
                    keys.setdefault(k.lower(), key)
            elif isinstance(v, list) and v and isinstance(v[0], dict):
                it = v[0]
                key = it.get("genusKey") or it.get("key")
                if key:
                    keys.setdefault(k.lower(), key)
    return keys


def match_key(latin):
    """用 GBIF match 按拉丁属名查 key。

    两个坑：
    1. `species/match` 不带 rank 参数时，会退到界级返回 "Animalia"。
       所以必须显式带 rank=GENUS。
    2. 仍然可能匹配到更高阶（matchType=HIGHERRANK）——
       比如 "Homidia"（跳虫属）会匹配到弹尾目。
       这种要靠返回体的 rank 字段再筛一次。
    """
    u = ("https://api.gbif.org/v1/species/match?name=%s&rank=GENUS"
         % urllib.parse.quote(latin))
    d = http_json(u)
    if not d or d.get("matchType") == "NONE":
        return None
    # 返回体里带 rank 的，必须确实是属级
    rank = (d.get("rank") or "").upper()
    if rank and rank != "GENUS":
        return None
    return d.get("usageKey")


def zh_vernacular(key):
    """取该 key 的中文俗名（已转简体）。"""
    u = "https://api.gbif.org/v1/species/%d/vernacularNames?limit=100" % key
    d = http_json(u)
    if not d:
        return None
    cands = []
    for r in d.get("results", []):
        lang = (r.get("language") or "").lower()
        nm = (r.get("vernacularName") or "").strip()
        if not nm or lang not in ZH_LANGS:
            continue
        if HAS_LATIN.search(nm):
            continue
        nm = to_simplified(nm).strip()
        if not nm or not HAS_HAN.search(nm):
            continue
        if not (2 <= len(nm) <= 12):
            continue
        cands.append(nm)
    if not cands:
        return None
    # 取最短的（"XX属" 这类简洁写法最贴近图鉴体例）
    cands.sort(key=len)
    best = cands[0]
    # 统一成「X属」结尾
    if not best.endswith("属"):
        best = best + "属"
    return best


def save_json(path, data):
    """写 JSON。百度同步盘会在同步期间锁住文件，直接写会 PermissionError。

    做法：先写临时文件，再 os.replace 覆盖（Windows 上 replace 是原子的）。
    """
    tmp = path + ".tmp"
    with io.open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    for attempt in range(5):
        try:
            os.replace(tmp, path)
            return True
        except PermissionError:
            time.sleep(1.0 * (attempt + 1))
        except OSError:
            time.sleep(1.0 * (attempt + 1))
    # 最后兜底：写个新名字，至少不丢数据
    alt = path + ".new"
    with io.open(alt, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    print("  ! %s 被占用，结果写到 %s" % (path, alt))
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--reset", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    gen = conn.execute(
        "SELECT id,name_zh,name_latin FROM taxa WHERE rank='genus'").fetchall()
    targets = []
    for r in gen:
        zh = (r["name_zh"] or "").strip()
        lat = (r["name_latin"] or "").strip()
        if lat and zh == lat + "属":
            targets.append((r["id"], lat))
    print("待补中文名的属: %d" % len(targets))
    print("OpenCC 可用: %s" % (_CC is not None))

    keys = load_genus_keys()
    print("已有 GBIF key 缓存: %d" % len(keys))

    found = {}
    if os.path.exists(OUT) and not args.reset:
        try:
            with io.open(OUT, "r", encoding="utf-8") as f:
                found = json.load(f)
            print("上次结果: %d 条" % len(found))
        except Exception:
            found = {}
    elif args.reset:
        print("--reset：忽略缓存")

    done = set(found.keys())
    missing = []
    todo = [(t, l) for t, l in targets if l.lower() not in done]
    if args.limit:
        todo = todo[:args.limit]
    print("本轮待查: %d" % len(todo))

    t0 = time.time()
    for i, (tid, lat) in enumerate(todo):
        key = keys.get(lat.lower())
        if not key:
            key = match_key(lat)
            if key:
                keys[lat.lower()] = key
        name = zh_vernacular(key) if key else None
        if name:
            found[lat.lower()] = name
        else:
            missing.append((tid, lat))
        # 每 20 条增量落盘，避免中断丢进度
        if (i + 1) % 20 == 0:
            save_json(OUT, found)
            print("  %d/%d 已找到 %d (%.0fs)"
                  % (i + 1, len(todo), len(found), time.time() - t0))

    save_json(OUT, found)

    print()
    print("=== 结果 ===")
    print("找到中文名: %d / %d" % (len(found), len(targets)))
    print("未找到: %d" % len(missing))
    for tid, lat in missing[:20]:
        print("   id=%-6s %s" % (tid, lat))
    print("耗时 %.0fs" % (time.time() - t0))
    print("已写: %s" % OUT)

    if args.apply:
        out_map = os.path.join(WORK, "genus_zh_map.json")
        save_json(out_map, found)
        print("映射表已写: %s" % out_map)

    conn.close()
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
