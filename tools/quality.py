"""
博物学家 · 物种名校验
======================
OCR 对中文名的识别会有漏字/错字（如"二点织蛾"->"二点织"）。
本模块用「分类学后缀规律」+「已知词表」做后校验与纠错。

作用:
    1. 记录可疑条目，输出 review 报告供人工校对
    2. 对缺后缀的中文名给出补字建议
"""
import re
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 昆虫学常用分类后缀 —— 中文名通常以这些字结尾
SUFFIXES = [
    "蚜蝇", "食蚜", "叶甲", "象甲", "天牛", "瓢虫", "金龟", "拟天牛", "步甲",
    "虎甲", "吉丁", "叩甲", "露尾", "扁甲", "赤翅", "隐翅", "阎甲", "郭甲",
    "粪金龟", "蜣螂", "圣甲", "叩头",
    "蛾", "蝶", "甲", "蝇", "蚊", "蜂", "蚁", "蜻", "蜓", "蝉", "蝽", "象",
    "螽", "蝗", "蟋", "蚱", "蜢", "蜡蝉", "叶蝉", "飞虱", "蓟马", "蚜",
    "介", "粉虱", "木虱", "蚧", "缘蝽", "盲蝽", "猎蝽", "姬蝽", "蛛", "蝎",
    "蜱", "螨", "蝼", "蛴", "螟", "潜蝇", "实蝇", "瘿蝇", "丽蝇", "家蝇",
    "蚜蝇", "熊蜂", "切叶蜂", "泥蜂", "隧蜂", "土蜂", "姬蜂", "茧蜂",
    "螳", "螳螂", "蜻蜓", "蜻蛉", "石蝇", "蜉", "襁", "石蛾",
    "毛翅", "蓟马", "蓟", "小蜂", "瘿",
]

# 已知物种名（人工校对后累积，用于纠错）
KNOWN_PATH = os.path.join(ROOT, "db", "known_names.txt")


def load_known_names(path=None):
    """载入已知物种名"""
    path = path or KNOWN_PATH
    if not os.path.exists(path):
        return set()
    with open(path, "r", encoding="utf-8") as f:
        return {l.strip() for l in f if l.strip() and not l.startswith("#")}


def save_known_names(names, path=None):
    """保存已知物种名"""
    path = path or KNOWN_PATH
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for n in sorted(names):
            f.write(n + "\n")


def suffix_of(zh):
    """返回中文名的分类学后缀（最长匹配）"""
    for s in sorted(SUFFIXES, key=len, reverse=True):
        if zh.endswith(s):
            return s
    return None


def has_class_suffix(zh):
    """中文名是否带分类后缀 —— 缺后缀通常是 OCR 漏字"""
    return suffix_of(zh) is not None


def suggest_correction(zh, known):
    """
    若 zh 增删一个字后可匹配已知名，给出建议。
    例: "二点织" -> "二点织蛾"
    """
    if not known or zh in known:
        return None
    # 1) 补后缀
    for s in sorted(SUFFIXES, key=len, reverse=True):
        if zh + s in known:
            return zh + s
    # 2) 删一个字
    for i in range(len(zh)):
        cand = zh[:i] + zh[i + 1:]
        if cand in known:
            return cand
    # 3) 中间插入一个常见后缀字
    for i in range(1, len(zh)):
        for ch in "蛾甲蝶蝇蜂":
            if zh[:i] + ch + zh[i:] in known:
                return zh[:i] + ch + zh[i:]
    return None


def validate_entry(entry, known=None):
    """
    对单条目做质量评估。
    返回 (level, message, suggestion)
    level: "ok" | "warn" | "bad"
    """
    known = known if known is not None else set()
    zh = (entry.get("zh") or entry.get("name_zh") or "").strip()
    latin = (entry.get("latin") or entry.get("name_latin") or "").strip()

    if len(zh) < 2:
        return "bad", "中文名过短", None
    if " " not in latin:
        return "warn", "拉丁名非双名法", None

    if not has_class_suffix(zh):
        sug = suggest_correction(zh, known)
        if sug:
            return "warn", f"疑似漏字，疑为「{sug}」", sug
        return "warn", "中文名缺少分类后缀", None

    epithet = latin.split(" ", 1)[1]
    if len(epithet) > 22:
        return "warn", "种加词异常长，可能OCR串行", None
    if len(epithet) < 3:
        return "warn", "种加词过短", None

    return "ok", "", None


def review_report(conn, out_path=None):
    """
    扫描数据库中所有物种，输出质量报告 JSON。
    """
    known = load_known_names()
    rows = conn.execute(
        "SELECT id, name_zh, name_latin, authority FROM taxa ORDER BY name_zh"
    ).fetchall()

    issues = []
    for r in rows:
        level, msg, sug = validate_entry(
            {"zh": r["name_zh"], "latin": r["name_latin"]}, known)
        if level != "ok":
            issues.append({
                "id": r["id"], "zh": r["name_zh"], "latin": r["name_latin"],
                "authority": r["authority"], "level": level,
                "message": msg, "suggestion": sug,
            })

    out_path = out_path or os.path.join(ROOT, "work", "review_report.json")
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({"total": len(rows), "issue_count": len(issues),
                   "issues": issues}, f, ensure_ascii=False, indent=2)

    return {"total": len(rows), "issue_count": len(issues), "path": out_path}


if __name__ == "__main__":
    import sqlite3
    db = os.path.join(ROOT, "db", "naturalist.db")
    if os.path.exists(db):
        conn = sqlite3.connect(db)
        conn.row_factory = sqlite3.Row
        rep = review_report(conn)
        print(json.dumps({k: v for k, v in rep.items() if k != "path"},
                         ensure_ascii=False, indent=2))
    else:
        print("数据库尚未建立")
