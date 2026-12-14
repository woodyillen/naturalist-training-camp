"""
博物学家 · GBIF 属→科→目 映射拉取器
=====================================
为库中每个属向 GBIF 权威名录查询它所属的科与目，
结果落盘缓存（可断点续传），供 rebuild_taxonomy.py 建层级用。

为什么要这一步：
    库里有 933 个属，但 parent_id / family_id / order_id 全为 NULL ——
    分类层级完全断开。同科干扰项、同目干扰项这两个出题难度层
    因此无法启用。

GBIF 的 species/match 接口接受 genus 参数并限定 rank=GENUS，
返回的 confidence < 90 的结果会被丢弃（避免张冠李戴）。

用法:
    python tools/fetch_gbif_hierarchy.py            # 增量拉取
    python tools/fetch_gbif_hierarchy.py --status   # 只看进度
"""
import json
import os
import sqlite3
import sys
import time
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORK = os.path.join(ROOT, 'work')
DB_PATH = os.path.join(ROOT, 'db', 'naturalist.db')
CACHE = os.path.join(WORK, 'gbif_genus_hierarchy.json')

# GBIF 建议的礼貌间隔；这里再保守一点，避免被限流
SLEEP = 0.35
TIMEOUT = 25
UA = 'naturalist-training-app/1.0 (local field-guide tool)'


def load_cache():
    if os.path.exists(CACHE):
        try:
            with open(CACHE, 'r', encoding='utf-8') as f:
                return json.load(f)
        except (OSError, ValueError):
            pass
    return {}


def save_cache(cache):
    """写缓存。"""
    tmp = CACHE + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(cache, f, ensure_ascii=False, indent=1, sort_keys=True)
    try:
        os.replace(tmp, CACHE)
    except (OSError, PermissionError):
        # 同步盘/杀软可能短暂占用目标文件；退回到直接覆盖
        try:
            with open(CACHE, 'w', encoding='utf-8') as f:
                json.dump(cache, f, ensure_ascii=False, indent=1, sort_keys=True)
            try:
                os.remove(tmp)
            except OSError:
                pass
        except OSError:
            pass


def db_genera():
    """库中所有属名（去重、剔除无效）。"""
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    rows = c.execute(
        """SELECT name_latin FROM taxa WHERE rank='genus'
           AND name_latin IS NOT NULL AND trim(name_latin)<>''"""
    ).fetchall()
    c.close()
    names = []
    seen = set()
    for r in rows:
        g = (r['name_latin'] or '').strip()
        # 属名必须是单个词、且首字母大写
        if ' ' in g or not g or not g[0].isupper():
            continue
        if g.lower() in seen:
            continue
        seen.add(g.lower())
        names.append(g)
    return names


def query(genus, retries=2):
    """
    查 GBIF：返回 {'family','order','class','phylum','key','confidence'}
    查不到返回 None。

    两条通道：
      1. species/match —— 快，但遇到歧义名（"Multiple equal matches"）
         直接放弃。著名的属（Anania / Drosophila / Pieris）反而
         因为同名条目多而查不到。
      2. species/search?rank=GENUS —— 慢些，但能穿透歧义。
         通道 1 失败时才走它。

    search 通道必须做过滤，否则会拿到别的东西。GBIF 名录里
    植物、贝类、甲壳、硅藻都有，搜 "Cuscuta" 会得到菟丝子，
    搜 "Xantho" 会得到螃蟹。所以按门/纲筛：
      - 门必须是 Arthropoda（节肢动物）
      - 纲限 Insecta（昆虫）/ Collembola（弹尾）/ Arachnida（蛛形）
        —— 弹尾目在图鉴里常单独成目，蛛形纲里只有蜱螨类会入书
      - 再排除掉明显非昆虫的目（Opiliones 盲蛛、Decapoda 十足目、
        Araneae 蜘蛛目 —— 这些只有捕食性种类会被收录，与本库的
        食草/寄生类图鉴内容不符）

    只用 class='Insecta' 不够：弹尾目（Collembola）本身是独立纲，
    国内图鉴常按"弹尾目"单列，是有效的检索目标。
    """
    # --- 通道 1 ---
    url = ("https://api.gbif.org/v1/species/match?genus=" +
           urllib.parse.quote(genus) + "&rank=GENUS&verbose=false")
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': UA})
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                d = json.loads(r.read().decode('utf-8'))
        except Exception:
            if attempt >= retries:
                break
            time.sleep(1.5 * (attempt + 1))
            continue

        if d and d.get('confidence', 0) >= 90 \
                and str(d.get('rank', '')).upper() == 'GENUS' \
                and d.get('family') and d.get('order') \
                and acceptable(d.get('phylum'), d.get('class'), d.get('order')):
            return {
                'family': d['family'],
                'order': d['order'],
                'class': d.get('class'),
                'phylum': d.get('phylum'),
                'key': d.get('usageKey') or d.get('key'),
                'confidence': d.get('confidence'),
                'via': 'match',
            }
        break

    # --- 通道 2：search ---
    url2 = ("https://api.gbif.org/v1/species/search?rank=GENUS&q=" +
            urllib.parse.quote(genus) + "&limit=20")
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url2, headers={'User-Agent': UA})
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                res = json.loads(r.read().decode('utf-8')).get('results', [])
        except Exception:
            if attempt >= retries:
                return {'_error': True}
            time.sleep(1.5 * (attempt + 1))
            continue

        cands = [it for it in res
                 if str(it.get('rank', '')).upper() == 'GENUS'
                 and it.get('family') and it.get('order')
                 and acceptable(it.get('phylum'), it.get('class'),
                                it.get('order'))]
        if not cands:
            return None
        # 名称完全一致 + ACCEPTED 优先
        exact = [it for it in cands
                 if (it.get('canonicalName') or '') == genus]
        acc = [it for it in cands
               if it.get('taxonomicStatus') == 'ACCEPTED']
        pick = None
        for pool in (exact, acc, cands):
            if pool:
                pick = pool[0]
                break
        return {
            'family': pick['family'],
            'order': pick['order'],
            'class': pick.get('class'),
            'phylum': pick.get('phylum'),
            'key': pick.get('key'),
            'confidence': 90 if pick in exact else 85,
            'via': 'search',
            'matched_name': pick.get('canonicalName'),
            'status': pick.get('taxonomicStatus'),
        }
    return None


def main():
    status_only = '--status' in sys.argv
    retry_miss = '--retry-miss' in sys.argv
    genera = db_genera()
    cache = load_cache()

    done = set(cache.keys())
    if retry_miss:
        # 只重查上次没命中的（用改进后的 search 通道）
        todo = [g for g in genera
                if g in done and (cache[g].get('_miss')
                                  or cache[g].get('_error'))]
    else:
        todo = [g for g in genera if g not in done]
    print('库中属: %d   缓存已有: %d   待查: %d'
          % (len(genera), len(done), len(todo)))

    if status_only:
        fams = set(v.get('family') for v in cache.values() if v.get('family'))
        ords = set(v.get('order') for v in cache.values() if v.get('order'))
        print('已知科: %d   已知目: %d' % (len(fams), len(ords)))
        return 0

    if not todo:
        print('全部已缓存，无需查询。')
        return 0

    print('开始拉取（每条约 %.2f 秒，预计 %.1f 分钟）...'
          % (SLEEP, len(todo) * SLEEP / 60))
    t0 = time.time()
    ok = fail = 0
    for i, g in enumerate(todo, 1):
        res = query(g)
        if res and res.get('_error'):
            fail += 1
            print('  [%d/%d] %-24s 网络错误，跳过' % (i, len(todo), g))
            time.sleep(2.0)
            continue
        cache[g] = res or {'_miss': True}
        if res:
            ok += 1
        else:
            fail += 1
        if i % 20 == 0 or i == len(todo):
            save_cache(cache)
            print('  [%d/%d] 命中 %d / 未命中 %d   %.0fs'
                  % (i, len(todo), ok, fail, time.time() - t0))
            sys.stdout.flush()
        time.sleep(SLEEP)

    save_cache(cache)
    print('完成：命中 %d，未命中 %d，总耗时 %.0f 秒'
          % (ok, fail, time.time() - t0))

    fams = set(v.get('family') for v in cache.values() if v.get('family'))
    ords = set(v.get('order') for v in cache.values() if v.get('order'))
    print('已知科: %d   已知目: %d' % (len(fams), len(ords)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
