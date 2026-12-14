"""
博物学家 · 易混种对生成
======================
`confusable_pairs` 表一直空着，导致网页的"易混种"区域没有内容，
干扰项也少了一条重要来源。

怎么找易混种
------------
真正的易混种有两个特征：
  1. **长得像** —— 共享多个形态部位的描述
     （"前翅黄褐色具3条黑横纹" vs "前翅黄褐色具3条黑横纹"）
  2. **常被混淆** —— 同属、近缘、或者在同一本书里挨着出现

所以用「特征文本相似度」打分：
  - 把每个物种的特征拆成 (部位, 描述) 对
  - 两个物种共享的 (部位, 描述) 越多、相似度越高 -> 越容易混
  - 同属加成（属名首词相同）

每个 pair 记录差异点（各自独有的特征），供网页并排对比显示。

用法
----
    python tools/build_confusables.py --report
    python tools/build_confusables.py --apply
    python tools/build_confusables.py --apply --threshold 0.55
"""
import os
import re
import sys
import json
import sqlite3
import argparse
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "db", "naturalist.db")

BODY_PARTS = (
    "头部", "前胸背板", "前翅", "后翅", "鞘翅", "腹部", "足", "触角",
    "复眼", "小盾片", "前胸侧板", "胸部", "翅", "头部与前胸", "头部和前胸",
    "前胸背板与腹部", "腹末", "雄性腹末", "背板", "鞘翅基部", "口器",
    "额", "头顶", "唇基", "颚", "须", "爪", "刻点", "毛", "斑纹",
)

PART_RE = re.compile(
    r"^(" + "|".join(map(re.escape, BODY_PARTS)) + r")\s*[:：]\s*(.+)$"
)


def parse_char(text):
    """把一条特征拆成 (部位, 描述)。没有部位前缀就返回 (None, 整句)。"""
    t = (text or "").strip()
    m = PART_RE.match(t)
    if m:
        return m.group(1), m.group(2).strip()
    return None, t


def norm(s):
    """归一化描述文字，去掉标点与空白，便于比较。"""
    return re.sub(r"[\s，。；、（）()·：:,.;]+", "", s or "")


def token_set(s):
    """把描述切成 2-gram 集合，做粗粒度相似度。"""
    n = norm(s)
    if len(n) < 2:
        return {n} if n else set()
    return {n[i:i + 2] for i in range(len(n) - 1)}


def jaccard(a, b):
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def main():
    ap = argparse.ArgumentParser(description="生成易混种对")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--threshold", type=float, default=0.55,
                    help="相似度阈值，越低配对越多")
    ap.add_argument("--max-per-species", type=int, default=3)
    args = ap.parse_args()

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row

    # ---- 载入特征，按物种归组 ----
    feats = defaultdict(list)
    for r in conn.execute(
            "SELECT taxon_id, char_text, body_part, weight FROM characters "
            "WHERE char_text IS NOT NULL AND char_text<>'' AND weight>=2"):
        part, desc = parse_char(r["char_text"])
        feats[r["taxon_id"]].append({
            "raw": r["char_text"],
            "part": part or r["body_part"] or "整体",
            "desc": desc,
            "tok": token_set(desc),
        })

    meta = {}
    for r in conn.execute(
            "SELECT id,name_zh,name_latin,genus_id FROM taxa "
            "WHERE rank='species' AND name_zh<>''"):
        w = (r["name_latin"] or "").split()
        meta[r["id"]] = {
            "id": r["id"], "zh": r["name_zh"], "la": r["name_latin"],
            "genus": w[0].lower() if w else "",
            "genus_id": r["genus_id"],
        }

    # 只保留特征够多的物种（>=2 条），否则没有对比价值
    pool = {tid: f for tid, f in feats.items()
            if len(f) >= 2 and tid in meta}
    print("候选物种（特征>=2）: %d" % len(pool))

    # ---- 先用同属缩小范围，再算相似度 ----
    by_genus = defaultdict(list)
    for tid in pool:
        by_genus[meta[tid]["genus"]].append(tid)

    pairs = []
    compared = set()
    for g, members in by_genus.items():
        if len(members) < 2:
            continue
        for i in range(len(members)):
            for j in range(i + 1, len(members)):
                a, b = members[i], members[j]
                key = (min(a, b), max(a, b))
                if key in compared:
                    continue
                compared.add(key)
                fa, fb = pool[a], pool[b]
                # 同部位的特征两两比较（严格）
                by_part_a = defaultdict(list)
                for c in fa:
                    by_part_a[c["part"]].append(c)
                shared = 0
                scored = 0
                for c in fb:
                    for d in by_part_a.get(c["part"], []):
                        s = jaccard(c["tok"], d["tok"])
                        scored += 1
                        if s >= 0.55:
                            shared += 1

                # 部位标签可能一边有一边没有（"前翅黄褐色" vs "黄褐色"），
                # 这时做一次跨部位比较，门槛略低
                if scored == 0:
                    for c in fa:
                        for d in fb:
                            s = jaccard(c["tok"], d["tok"])
                            scored += 1
                            if s >= 0.6:
                                shared += 1

                if scored == 0:
                    continue
                # 相似度 = 同部位高相似特征占自身特征数的比例，
                # 再加同属加成（同属是最强的"易混"信号）
                sim = shared / max(len(fa), 1)
                if g:
                    sim = min(1.0, sim + 0.35)
                if sim < args.threshold:
                    continue

                # 差异点：各自独有的特征
                only_a = [c["raw"] for c in fa
                          if not any(jaccard(c["tok"], d["tok"]) >= 0.6
                                     for d in fb)]
                only_b = [c["raw"] for c in fb
                          if not any(jaccard(c["tok"], d["tok"]) >= 0.6
                                     for d in fa)]
                diff = []
                for k in range(min(len(only_a), 3)):
                    diff.append({
                        "feature": "%s差异" % ("形态" if k == 0 else "补充"),
                        "a": only_a[k], "b": only_b[k] if k < len(only_b) else "",
                    })
                if not diff:
                    diff.append({
                        "feature": "形态差异",
                        "a": only_a[0] if only_a else "",
                        "b": only_b[0] if only_b else "",
                    })

                pairs.append({
                    "a": a, "b": b, "sim": round(sim, 3),
                    "diff": diff,
                    "note": "同属 %s，共享 %d 项形态描述"
                            % (meta[a]["la"].split()[0] if meta[a]["la"] else "",
                               shared),
                })

    # 每个物种最多保留 N 个最相似的对
    by_species = defaultdict(list)
    for p in pairs:
        by_species[p["a"]].append(p)
        by_species[p["b"]].append(p)
    keep = set()
    for tid, lst in by_species.items():
        lst.sort(key=lambda x: -x["sim"])
        for p in lst[:args.max_per_species]:
            keep.add((min(p["a"], p["b"]), max(p["a"], p["b"])))
    pairs = [p for p in pairs
             if (min(p["a"], p["b"]), max(p["a"], p["b"])) in keep]

    pairs.sort(key=lambda x: -x["sim"])
    print("生成候选对: %d" % len(pairs))
    print()
    print("=== 易混种对（Top 25）===")
    for p in pairs[:25]:
        ma, mb = meta[p["a"]], meta[p["b"]]
        print("  sim=%.2f  %-14s (%s)  <->  %-14s (%s)"
              % (p["sim"], ma["zh"][:12], ma["la"][:20],
                 mb["zh"][:12], mb["la"][:20]))
        print("        %s" % p["note"])
        d = p["diff"][0]
        print("        差异: A=%s" % (d["a"][:52] or "-"))
        print("              B=%s" % (d["b"][:52] or "-"))

    if not args.apply:
        print()
        print("(--report 模式，未写库。加 --apply 执行)")
        conn.close()
        return 0

    n = 0
    # 重建：先清空旧的对（全部由本脚本自动生成）
    cur = conn.execute("DELETE FROM confusable_pairs")
    print("  清除旧易混对: %d" % cur.rowcount)
    conn.commit()
    for p in pairs:
        a, b = p["a"], p["b"]
        if a == b:
            continue
        cur = conn.execute(
            "INSERT OR IGNORE INTO confusable_pairs "
            "(taxon_a, taxon_b, similarity, diff_points, note) "
            "VALUES (?,?,?,?,?)",
            (a, b, p["sim"], json.dumps(p["diff"], ensure_ascii=False),
             p["note"]))
        n += cur.rowcount
    conn.commit()

    total = conn.execute("SELECT COUNT(*) FROM confusable_pairs").fetchone()[0]
    print()
    print("=== 完成 ===")
    print("  新增易混种对: %d" % n)
    print("  库中总计:     %d" % total)
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
