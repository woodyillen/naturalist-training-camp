"""
博物学家 · 图注清理
==================
特征表里混进了一些"图版图注"，它们不是形态描述，对训练是噪声。

图注长什么样（来自原书图版页的图下注释）：
    "成虫和头胸部（枣，2013.V11.29）王家园昆虫161"
    "成虫（2014.VI1.28）王家园昆虫161"
    "幼虫寄生榆跳象Rhynchaenusalni。"
    "为害状、潜道和幼虫（山桃，2014.X.23）"

识别特征：
    1. 含"王家园昆虫"（书名水印）
    2. 含"（植物，YYYY.M.D）"这种采集信息括号
    3. 以"成虫/幼虫/若虫/蛹/为害状/卵/图"等图注词开头，且后面跟着括号或很短
    4. 末尾跟着页码残片

处理：
    - 明显是图注的 -> 从 characters 删除，并把内容转存到 images.caption
      （如果还没存的话）
    - 含"又名/又称/别名/俗名"的 -> 不是形态特征，但有分类学价值，
      转存到 taxa.notes，不留在特征表里

用法
----
    python tools/clean_captions.py --report
    python tools/clean_captions.py --apply
"""
import os
import re
import sys
import sqlite3
import argparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "db", "naturalist.db")

# 书名水印 —— 出现在图注末尾
BOOKMARK = "王家园昆虫"

# 图注词（开头）
CAPTION_START = (
    "成虫", "幼虫", "若虫", "蛹", "卵", "为害状", "危害状", "被害状",
    "寄生", "图", "照片", "示", "被寄生", "受害", "潜道", "虫瘿",
)

# 采集信息括号：(枣，2013.V11.29) / (2014.VI1.28)
COLLECT = re.compile(
    r"[（(][^）)]{0,24}[，,]\s*\d{4}\s*\.\s*[IVXivx]+\s*\d*\s*[）)]"
)
COLLECT2 = re.compile(r"[（(]\s*\d{4}\s*\.\s*[IVXivx]+\s*\d*\s*[）)]")

# 采集地点残片：结尾是"地名，地点/日期"但缺少左括号
#   "荆条，平谷金海湖/2014.1X.16)"
#   "棕榈，北京市农林科学院室内/2013.V.14"
LOOSE_COLLECT = re.compile(
    r"[，,]\s*[^，,（）()]{2,18}\s*/\s*\d{4}\s*\.\s*[IVXivx]+\s*\d*\s*[）)]?\s*$"
)

# 采集信息里的植物名 + 地点（无日期）
PLACEISH = re.compile(r"[，,]\s*[\u4e00-\u9fff]{2,10}\s*/\s*\d{4}")

# 异名标记
ALIAS_MARK = ("又名", "又称", "别名", "俗名", "旧称", "亦名")

# 明确要保留的行为/生态描述（虽以图注词开头，但有实质内容）
KEEP_EXACT = (
    "成虫、若虫均具有群栖性，飞翔力较弱，但善于跳跃",
    "成虫、若虫密集于杏、李等植物枝梢、叶上刺吸汁液，常使嫩叶畸形卷缩、嫩梢顶端卷曲",
)


def classify(text):
    """
    返回 ('caption' | 'alias' | 'keep', 原因)
    """
    t = (text or "").strip()
    if not t:
        return 'keep', '空'

    if t in KEEP_EXACT:
        return 'keep', '人工确认保留的行为描述'

    if BOOKMARK in t:
        return 'caption', "含书名水印"

    has_collect = bool(COLLECT.search(t)) or bool(COLLECT2.search(t))
    if has_collect:
        # 采集信息 + 图注词开头 => 图注
        if any(t.startswith(w) for w in CAPTION_START):
            return 'caption', "图注词开头 + 采集信息"
        # 只有采集信息、且整段较短
        if len(t) <= 60:
            return 'caption', "含采集信息且较短"

    # 采集地点残片（左括号被 OCR 吞掉）
    if PLACEISH.search(t) or LOOSE_COLLECT.search(t):
        return 'caption', "含采集地点/日期残片"

    for w in ALIAS_MARK:
        if t.startswith(w) or (w in t[:8]):
            return 'alias', "异名说明"

    if any(t.startswith(w) for w in CAPTION_START):
        # 以图注词开头但没有采集信息：
        #   "成虫体长14～18毫米"  -> 正常描述，保留
        #   "成虫和头胸部"        -> 图注（部位罗列，无实质描述）
        #   "成虫头部..."         -> 带部位词的描述，保留
        #   "成虫、若虫均具有群栖性" -> 行为描述，保留
        m = re.match(r'^(成虫|幼虫|若虫|蛹|卵|为害状|被害状|危害状)'
                     r'((?:和|、|,|，|及|与|的|头部|胸部|腹部|足|翅)'
                      r'[\u4e00-\u9fff]{0,8}){1,4}'
                     r'(.{4,})$', t)
        if m:
            tail = m.group(3)
            # 行为/生态描述（"常"、"均"、"可"、"能"、"使"、"集中"…）-> 保留
            if re.search(r'[常均可使能会集中分布栖寄吸爬飞跳爬产孵|]$|'
                         r'常|均|可|能|会|使|集中|往往|通常|多见|常见',
                         tail):
                return 'keep', '行为/生态描述'
            # 尾部是实质描述（够长、有形态词）-> 保留
            if len(tail) >= 18 and re.search(
                    r'[，,。；;]|毫米|色|斑|纹|长|宽|具|被|着生|常|多|密|'
                    r'腹|背|胸|足|翅|触角|眼', tail):
                return 'keep', '含实质描述'
            # 尾部只是部位罗列或很短 -> 图注
            if len(tail) < 18:
                return 'caption', "图注词 + 部位罗列"

    return 'keep', ''


def main():
    ap = argparse.ArgumentParser(description="清理图注噪声特征")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--report", action="store_true")
    args = ap.parse_args()

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=OFF")

    rows = conn.execute(
        "SELECT id,taxon_id,char_text FROM characters "
        "WHERE char_text IS NOT NULL AND char_text<>''").fetchall()

    caps, aliases, keeps = [], [], []
    for r in rows:
        kind, why = classify(r["char_text"])
        if kind == 'caption':
            caps.append((r, why))
        elif kind == 'alias':
            aliases.append((r, why))
        else:
            keeps.append(r)

    print("=== 图注清理报告 ===")
    print("特征总数:        %d" % len(rows))
    print("判为图注(删):    %d" % len(caps))
    print("判为异名(转注):  %d" % len(aliases))
    print("保留为真特征:    %d" % len(keeps))

    if caps:
        print()
        print("--- 图注样例 ---")
        for r, why in caps[:20]:
            t = conn.execute("SELECT name_zh FROM taxa WHERE id=?",
                             (r["taxon_id"],)).fetchone()
            print("  #%-6s %-14s %-46s (%s)"
                  % (r["id"], (t["name_zh"] if t else "?")[:12],
                     r["char_text"][:44], why))

    if aliases:
        print()
        print("--- 异名样例 ---")
        for r, why in aliases[:12]:
            t = conn.execute("SELECT name_zh FROM taxa WHERE id=?",
                             (r["taxon_id"],)).fetchone()
            print("  #%-6s %-14s %s"
                  % (r["id"], (t["name_zh"] if t else "?")[:12],
                     r["char_text"][:56]))

    if not args.apply:
        print()
        print("(--report 模式，未写库。加 --apply 执行)")
        conn.close()
        return 0

    # ---- 执行 ----
    n_cap = 0
    for r, why in caps:
        # 图注内容转存到该物种的图片 caption（若还没相同的）
        exists = conn.execute(
            "SELECT 1 FROM images WHERE taxon_id=? AND caption=?",
            (r["taxon_id"], r["char_text"])).fetchone()
        if not exists:
            img = conn.execute(
                "SELECT id FROM images WHERE taxon_id=? LIMIT 1",
                (r["taxon_id"],)).fetchone()
            if img:
                conn.execute("UPDATE images SET caption=? WHERE id=?",
                             (r["char_text"], img["id"]))
        conn.execute("DELETE FROM characters WHERE id=?", (r["id"],))
        n_cap += 1

    n_alias = 0
    for r, why in aliases:
        row = conn.execute("SELECT notes FROM taxa WHERE id=?",
                            (r["taxon_id"],)).fetchone()
        notes = (row["notes"] if row else "") or ""
        piece = r["char_text"]
        if piece not in notes:
            conn.execute("UPDATE taxa SET notes=?, updated_at=datetime('now') "
                         "WHERE id=?",
                         ((notes + ("\n" if notes else "") + piece).strip(),
                          r["taxon_id"]))
        conn.execute("DELETE FROM characters WHERE id=?", (r["id"],))
        n_alias += 1

    conn.commit()

    left = conn.execute(
        "SELECT COUNT(*) FROM characters WHERE char_text IS NOT NULL "
        "AND char_text<>''").fetchone()[0]
    print()
    print("=== 清理完成 ===")
    print("  删除图注特征:   %d" % n_cap)
    print("  转存异名说明:   %d" % n_alias)
    print("  剩余特征:       %d" % left)
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
