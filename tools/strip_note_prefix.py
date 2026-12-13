"""
博物学家 · 中文名去注释（按类群词尾）
===================================
图鉴正文的编者按（"注"、"过去用名"、"国内多用学名" 等）常被 OCR
和紧跟其后的中文名连成一串：

    "注中国槐蚜"        -> 真实名 "中国槐蚜"
    "注过去用名"        -> 整段都是注释，没有真名
    "注与甘泉地细甲"    -> 真实名 "甘泉地细甲"

判定依据
--------
中文昆虫名几乎都以"类群词"结尾：
    甲  蝉  蛾  蝇  蚁  蜂  蝶  象  蝽  蚜  蝉  蠊  螳  蝗  蟋  蟀
    蓟马  飞虱  叶蝉  蜡蝉  瓢虫  金龟  天牛  象甲  吉丁  步甲  ...
所以"从右往左找到最后一个类群词，作为真名的结尾"，
真名的起点就是那个类群词往前能成词的最长位置。

用法：
    python tools/strip_note_prefix.py --report
    python tools/strip_note_prefix.py --apply
"""
import os
import sys
import re
import sqlite3
import argparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "db", "naturalist.db")

# 类群词（按长度降序优先匹配长的）
GROUP_MORPHEMES = [
    # 复合词优先
    "蓟马", "飞虱", "叶蝉", "蜡蝉", "木虱", "蓟马", "广蜡蝉",
    "瓢虫", "金龟", "天牛", "象甲", "吉丁", "步甲", "叶甲", "萤叶甲",
    "姬花蚤", "花蚤", "小蜂", "姬小蜂", "金小蜂", "茧蜂", "姬蜂",
    "瘿蚋", "实蝇", "食蚜蝇", "寄蝇", "蝇", "蜻", "蜓", "蟌", "蜉",
    "尺蛾", "夜蛾", "灯蛾", "毒蛾", "螟蛾", "卷蛾", "小蛾", "巢蛾",
    "蚜", "蝉", "蛾", "蝇", "蚁", "蜂", "蝶", "象", "蝽", "蠊", "螳",
    "蝗", "蟋", "蟀", "蜻", "蜓", "蜣", "甲", "蚊", "虻", "蚋", "蠓",
    "螽", "䗛", "螟", "蛉", "蜡", "蚧", "蟹", "蛛",
]

# 注释词（出现在真名里说明切错了）
NOTE_WORDS = ["注", "过去", "以前", "有时", "国内", "文献", "又名", "亦名",
              "曾", "现用", "用名", "用学名", "俗称", "作者", "认为",
              "接近", "或为", "也叫", "改称", "改用", "本书", "有的",
              "一些", "上述", "即"]

MORPHEME_SET = sorted(set(GROUP_MORPHEMES), key=len, reverse=True)


def has_note_word(s):
    return any(w in s for w in NOTE_WORDS)


def split_by_morpheme(s):
    """
    从右往左找类群词，返回 (注释部分, 真名) 或 None。

    例：
        "注与甘泉地细甲" -> ("注与", "甘泉地细甲")
        "注过去用名"     -> None（没有类群词）
    """
    if not s:
        return None
    # 找最靠右的类群词位置
    best = None
    for m in MORPHEME_SET:
        idx = s.rfind(m)
        if idx < 0:
            continue
        if best is None or idx > best[0]:
            best = (idx, m)
    if best is None:
        return None
    idx, m = best
    # 真名 = s[?] 末尾到 idx+m 结束
    end = idx + len(m)
    # 往前扩展到最长成词：逐步左移，只要不切进注释词
    start = 0
    for cut in range(idx, 0, -1):
        head = s[:cut]
        if has_note_word(head):
            break
        start = cut
    name = s[start:end]
    if len(name) < 2:
        return None
    if has_note_word(name):
        return None
    return (s[:start], name)


def is_polluted(z):
    return bool(z) and (z.startswith("注") or any(
        w in z for w in ("过去用", "以前用", "国内用", "文献用",
                         "又名", "亦名", "俗名")))


def main():
    ap = argparse.ArgumentParser(description="按类群词尾剥离中文名注释")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--report", action="store_true")
    args = ap.parse_args()

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row

    rows = conn.execute("SELECT id,name_zh,name_latin FROM taxa "
                        "WHERE name_zh IS NOT NULL ORDER BY id").fetchall()
    targets = [r for r in rows if is_polluted(r["name_zh"])]

    print("=== 中文名去注释 ===")
    print("  待处理: %d 条" % len(targets))

    plan = []
    for r in targets:
        res = split_by_morpheme(r["name_zh"].strip())
        plan.append((r, res))

    ok = sum(1 for _, res in plan if res)
    print("  可剥离: %d 条\n" % ok)

    for r, res in plan:
        if res:
            note, name = res
            print("  OK #%-5s %-32s -> %-14s (注释: %s)"
                  % (r["id"], r["name_zh"][:30], name, note))
        else:
            print("  ?? #%-5s %-32s (无类群词尾，需人工)"
                  % (r["id"], r["name_zh"][:30]))

    if not args.apply:
        print()
        print("(--report 模式，未写库)")
        conn.close()
        return 0

    changed = 0
    skipped = []
    for r, res in plan:
        if not res:
            continue
        name = res[1]
        clash = conn.execute("SELECT id FROM taxa WHERE name_zh=? AND id<>?",
                             (name, r["id"])).fetchone()
        if clash:
            skipped.append((r["id"], name, clash["id"]))
            continue
        conn.execute("UPDATE taxa SET name_zh=?, updated_at=datetime('now') "
                     "WHERE id=?", (name, r["id"]))
        changed += 1

    conn.commit()
    print()
    print("=== 完成 ===")
    print("  已清洗: %d 条" % changed)
    if skipped:
        print("  因重名跳过: %d 条" % len(skipped))
        for tid, name, other in skipped:
            print("    #%-5s %s  (与 #%s 同名)" % (tid, name, other))
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
