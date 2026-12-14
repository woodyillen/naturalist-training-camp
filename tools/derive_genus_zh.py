"""
用属内物种的中文名推断属的中文名。

中文昆虫名里，"属名 + 种加词"是常见构词，例如：
    属 Anaxparthenope  ->  种"碧伟蜓"
    属 Aphis           ->  种"中国槐蚜"、"柳蚜"、"棉蚜"
    属 Collembola     ->  属级无种名

对于有多个种的属，可以取**共有前缀**（如"蚜"、"步甲"、"金龟"）。
对于只有一个种的属，取种名的**类群词尾**部分。

做法：
  1. 收集属内所有物种的中文名
  2. 找它们的最长公共前缀（至少 1 个字，且不是完整的种名）
  3. 公共前缀即属名的候选

用法：
    python tools/derive_genus_zh.py --report
    python tools/derive_genus_zh.py --apply
"""
import os
import sys
import sqlite3
import argparse
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "db", "naturalist.db")

PLACEHOLDER = "[属] "

# 类群词尾（用于单种属）
TAIL_WORDS = [
    "蜡蝉", "叶蝉", "飞虱", "蓟马", "木虱", "蚜", "蝉", "蛾", "蝇", "蚁",
    "蜂", "蝶", "象", "蝽", "蠊", "螳", "蝗", "蟋", "蟀", "蜻", "蜓",
    "蜣", "甲", "蚊", "虻", "蚋", "螽", "螟", "蛉", "蜡", "蚧", "蟹",
    "蛛", "瓢虫", "金龟", "天牛", "象甲", "吉丁", "步甲", "叶甲",
    "萤叶甲", "姬花蚤", "花蚤", "小蜂", "姬小蜂", "金小蜂", "茧蜂",
    "姬蜂", "瘿蚋", "实蝇", "食蚜蝇", "寄蝇", "尺蛾", "夜蛾", "灯蛾",
    "毒蛾", "螟蛾", "卷蛾", "巢蛾", "刺蛾", "虎甲", "步", "扁甲",
    "龟甲", "瓢", "实", "长", "小", "大",
]


def common_prefix(names):
    """一组中文名的最长公共前缀。"""
    if not names:
        return ""
    if len(names) == 1:
        return names[0]
    pre = names[0]
    for n in names[1:]:
        while pre and not n.startswith(pre):
            pre = pre[:-1]
        if not pre:
            return ""
    return pre


def common_suffix(names):
    """一组中文名的最长公共后缀。"""
    if not names:
        return ""
    if len(names) == 1:
        return names[0]
    suf = names[0]
    for n in names[1:]:
        while suf and not n.endswith(suf):
            suf = suf[1:]
        if not suf:
            return ""
    return suf


def tail_of(name):
    """取中文名的类群词尾（结尾的类群词）。"""
    for t in TAIL_WORDS:
        if name.endswith(t) and len(name) > len(t):
            return t
    return ""


def main():
    ap = argparse.ArgumentParser(description="推断属的中文名")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--report", action="store_true")
    args = ap.parse_args()

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row

    # 属 -> 其下的种
    # 优先用 taxa.genus_id；占位属的种常只挂在 genus_members 上
    spp_by_genus = defaultdict(list)
    seen = set()
    for r in conn.execute("SELECT id,name_zh,name_latin,genus_id FROM taxa "
                           "WHERE rank='species' AND genus_id IS NOT NULL "
                           "AND name_zh IS NOT NULL AND name_zh<>''"):
        spp_by_genus[r["genus_id"]].append(r)
        seen.add((r["genus_id"], r["id"]))
    # genus_members 里的种也计入（占位属靠这个关联）
    for r in conn.execute(
            "SELECT gm.genus_id AS gid, t.id AS tid, t.name_zh AS zh, "
            "t.name_latin AS lat FROM genus_members gm "
            "JOIN taxa t ON t.id=gm.species_id "
            "WHERE t.rank='species' AND t.name_zh IS NOT NULL "
            "AND t.name_zh<>'' AND t.name_zh NOT LIKE '[属]%'"):
        key = (r["gid"], r["tid"])
        if key in seen:
            continue
        seen.add(key)
        spp_by_genus[r["gid"]].append(
            {"id": r["tid"], "name_zh": r["zh"], "name_latin": r["lat"]})

    placeholders = conn.execute(
        "SELECT id,name_zh,name_latin FROM taxa WHERE name_zh LIKE ? ORDER BY id",
        (PLACEHOLDER + "%",)).fetchall()

    print("=== 属名推断 ===")
    print("  占位属: %d 个" % len(placeholders))

    plan = []
    for g in placeholders:
        spp = spp_by_genus.get(g["id"], [])
        names = [s["name_zh"] for s in spp]
        real = None
        method = ""

        if not names:
            plan.append((g, None, "无种可参照"))
            continue

        # 1) 多有种：找共有后缀（中文属名常是种名的共同部分）
        #    "柳蚜/萝蚜/绣线菊蚜/棉蚜" -> 共有后缀 "蚜"
        if len(names) >= 2:
            suf = common_suffix(names)
            if suf and len(suf) >= 1 and suf not in names:
                real = suf
                method = "共有后缀(%d种)" % len(names)

        # 2) 单一/少数种：取类群词尾
        #    单字结果（如 "日本大" -> "大"）不可靠，跳过
        if real is None or (len(real) == 1 and method.startswith("类群词尾")):
            if real is not None and len(real) == 1:
                real = None
                method = ""
            for n in names:
                t = tail_of(n)
                if t and len(t) >= 2:
                    real = t
                    method = "类群词尾"
                    break

        # 3) 兜底：用属名本身（拉丁属名 + "属"）
        if real is None:
            real = (g["name_latin"] or "") + "属"
            method = "拉丁属名"

        plan.append((g, real, method))

    ok = sum(1 for _, z, _ in plan if z)
    print("  可推断: %d 个\n" % ok)

    for g, z, m in plan[:50]:
        print("  %s#%-5s %-26s -> %-10s %s"
              % ("OK " if z else "?? ", g["id"],
                 (g["name_latin"] or "")[:24], z or "(待人工)", m))

    if not args.apply:
        print()
        print("(--report 模式，未写库)")
        conn.close()
        return 0

    changed = 0
    for g, z, m in plan:
        if not z:
            continue
        # 避免与已有中文名冲突
        clash = conn.execute("SELECT id FROM taxa WHERE name_zh=? AND id<>?",
                             (z, g["id"])).fetchone()
        if clash:
            continue
        conn.execute("UPDATE taxa SET name_zh=?, updated_at=datetime('now') "
                     "WHERE id=?", (z, g["id"]))
        changed += 1

    conn.commit()
    print()
    print("=== 完成 ===")
    print("  更新属中文名: %d 条" % changed)
    print("  剩余占位属: %d" % conn.execute(
        "SELECT COUNT(*) FROM taxa WHERE name_zh LIKE ?",
        (PLACEHOLDER + "%",)).fetchone()[0])
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
