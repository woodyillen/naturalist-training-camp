"""
博物学家 · 中文名修复
=====================
少数条目��中文名是从拉丁学名残片里误抓的，比如：

    #3159  name_zh = "Denis et"        name_latin = "Denis et"
    #3159  name_zh = "的看法杨忠岐和谷亚琴或把唇基圆突的称为"

这些名字会被搜索、对比、组卷当成正常中文名用，但它们根本不是物种名。

识别规则：
  - 中文名里含明显的拉丁字母，且字母占比高
  - 中文名是正文片段（很长、且以常见连接词开头/结尾）

处理：
  - 能从原书 OCR 找回真名的 -> 修回来
  - 找不回的 -> 中文名置空（宁可空着，也不要错名字误导用户）

用法
----
    python tools/fix_bad_zh_names.py --report
    python tools/fix_bad_zh_names.py --apply
"""
import os
import re
import sys
import sqlite3
import argparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8")

DB = os.path.join(ROOT, "db", "naturalist.db")
CACHE = os.path.join(ROOT, "work", "ocr_cache")

# 中文名里出现这些拉丁片段 -> 明显是误抓
LATIN_JUNK = (
    "et", "sp", "spp", "nov", "gen", "subsp", "var", "f",
)

# 正文碎片特征词（出现在"中文名"里说明抓错行了）
FRAGMENT_MARK = (
    "的看法", "或把", "称为", "或称", "本书", "编者", "认为", "以上",
    "以下", "介绍", "见图", "参见", "分布于", "采集自",
)

# ---------------------------------------------------------------------------
# 已回原书核对、确认真名的条目。
# 证据（work/ocr_cache/）：
#   p0144  "Bembidion semipunctatumDonovan,1806"
#          "步甲科 / Carabidae / 半点锥须步甲"
#          -> #2253 的真名是「半点锥须步甲」
#   p0506  "Pachyneuronsolitarium / Pteromalidae / 金小蜂科"
#          "松毛虫卵宽缘金小蜂"
#          下一条是 "Quadrastichus sp. / 姬小蜂科 / Eulophidae / 榆跳象小蜂"
#          -> #3216 抓的是上一条注释里的一句
#             "或把唇基圆突的称为PachyneuronconcolorForster"
#             该条在书里是「榆跳象小蜂」(Quadrastichus sp.)
# ---------------------------------------------------------------------------
VERIFIED_NAMES = {
    2253: "半点锥须步甲",
    3216: "榆跳象小蜂",
}


def looks_bad(name_zh):
    """判断中文名是否明显不是物种名。"""
    n = (name_zh or "").strip()
    if not n:
        return False
    # 全是拉丁字母
    if re.match(r"^[A-Za-z][A-Za-z\.\s\-]{1,40}$", n):
        return True
    # 含拉丁片段
    for w in LATIN_JUNK:
        if re.search(r"(^|\s)" + w + r"($|\s)", n):
            return True
    # 正文碎片
    for w in FRAGMENT_MARK:
        if w in n:
            return True
    return False


def find_in_book(name_latin):
    """去 OCR 缓存里找这条学名旁边的中文名。"""
    if not name_latin:
        return None
    flat = re.sub(r"[^A-Za-z]", "", name_latin)
    if len(flat) < 6:
        return None
    for f in sorted(os.listdir(CACHE)):
        if not f.endswith(".txt"):
            continue
        try:
            with open(os.path.join(CACHE, f), "r", encoding="utf-8") as fh:
                for line in fh:
                    t = line.strip()
                    if not t or t.startswith("注"):
                        continue
                    lf = re.sub(r"[^A-Za-z]", "", t)
                    if flat and flat in lf:
                        # 从行首抓中文名
                        m = re.match(r"^([\u4e00-\u9fff]{2,14})", t)
                        if m:
                            cand = m.group(1)
                            if not looks_bad(cand):
                                return cand
        except Exception:
            continue
    return None


def main():
    ap = argparse.ArgumentParser(description="修复错误中文名")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--report", action="store_true")
    args = ap.parse_args()

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row

    rows = conn.execute(
        "SELECT id, name_zh, name_latin FROM taxa "
        "WHERE rank='species' AND name_zh IS NOT NULL AND name_zh<>''"
    ).fetchall()

    bad = [r for r in rows if looks_bad(r["name_zh"])]
    print("=== 中文名异常报告 ===")
    print("species 总数: %d" % len(rows))
    print("中文名明显异常: %d" % len(bad))

    fixes = []
    for r in bad:
        if r["id"] in VERIFIED_NAMES:
            fixes.append((r, VERIFIED_NAMES[r["id"]]))
        else:
            fixes.append((r, find_in_book(r["name_latin"])))
        print("  #%-5s %-26s la=%-24s -> %s"
              % (r["id"], r["name_zh"][:24], (r["name_latin"] or "")[:22],
                 fixes[-1][1] or "(找不到，置空)"))

    if not args.apply:
        print()
        print("(--report 模式，未写库。加 --apply 执行)")
        conn.close()
        return 0

    n_fix = n_blank = 0
    for r, found in fixes:
        if found:
            clash = conn.execute(
                "SELECT id FROM taxa WHERE name_zh=? AND id<>? AND "
                "rank='species'", (found, r["id"])).fetchone()
            if clash:
                conn.execute(
                    "UPDATE taxa SET name_zh='', updated_at=datetime('now') "
                    "WHERE id=?", (r["id"],))
                n_blank += 1
                continue
            conn.execute(
                "UPDATE taxa SET name_zh=?, updated_at=datetime('now') "
                "WHERE id=?", (found, r["id"]))
            n_fix += 1
        else:
            conn.execute(
                "UPDATE taxa SET name_zh='', updated_at=datetime('now') "
                "WHERE id=?", (r["id"],))
            n_blank += 1
    conn.commit()

    print()
    print("=== 完成 ===")
    print("  修正中文名: %d" % n_fix)
    print("  置空待补:   %d" % n_blank)
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
