"""
博物学家 · 形态诊断特征增强抽取
=================================
把图鉴正文里的"一段话"变成一条条**可出题**的识别特征。

为什么需要单独的模块
--------------------
`parse_description.py` 负责"把正文切成句子"，这一层负责回答：
  - 这条特征讲的是**哪个部位**？���头部 / 前胸背板 / 鞘翅 / 足 …）
  - 它是**阳性特征**（"具…"）还是**阴性特征**（"无…"）？
    —— 阴性特征同样能出题："以下哪项**不**属于该种？"
  - 它**可量化**吗？("体长比 1.6:1"、"具 3 个齿突")
    —— 可量化的特征最适合做"辨种对比"题。
  - 它有多**关键**？区分性强的特征权重高，出题频率高。

抽取结果写入 `characters` 表的对应字段
    body_part / polarity / weight / measurable / measurement。

用法:
    python tools/char_extract.py --taxon 164          # 重抽某个种
    python tools/char_extract.py --all                 # 全库重抽
    python tools/char_extract.py --stat                # 只看统计
"""
import os
import re
import sys
import json
import argparse
import sqlite3

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8")

import parse_description as PD

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(ROOT, "db", "naturalist.db")


# ============================================================
# 部位识别
# ============================================================

# 更细的部位体系：比 parse_description 的粗分类更适合出题
PART_RULES = [
    ("触角", ("触角", "触角第", "触角各", "触角长", "触角粗", "触角短")),
    ("头部", ("头顶", "额区", "复眼", "单眼", "喙", "口器", "唇基",
              "颜区", "颊", "上颚", "下颚", "头梁", "眼前", "后头",
              "头部", "头宽", "头长")),
    ("前胸背板", ("前胸背板", "前胸", "胸背板", "盾片", "pronotum",
                  "侧隆线", "侧缘", "侧角", "角突")),
    ("鞘翅", ("鞘翅", "鞘", "肩", "小盾片", "翅室", "刻点", "纵纹", "行间",
              "纵脊", "条沟", "圆斑", "横带", "elytra")),
    ("翅", ("前翅", "后翅", "翅", "翅脉", "膜翅")),
    ("足", ("跗节", "胫节", "腿节", "爪", "跗", "腿节", "基节", "转节",
            "前足", "中足", "后足")),
    ("腹部", ("腹部", "腹板", "腹背", "产卵器", "尾器", "臀", "腹端")),
    ("雄性", ("雄性", "阳茎", "交配器", "抱握器", "雄虫", "♂")),
    ("雌性", ("雌性", "卵巢", "雌虫", "♀")),
    ("胸部", ("中胸", "后胸", "侧叶")),
    ("整体", ("体长", "体宽", "体型", "全身", "被毛", "体色", "体表",
              "背面", "腹面", "刻点", "隆起", "斑纹")),
]

# 身体部位细分（用于"辨种对比"时更精确的定位）
FINE_PARTS = {
    "触角": ("触角",),
    "足": ("跗节", "胫节", "腿节", "爪", "跗", "腿"),
    "鞘翅": ("鞘翅", "小盾片", "肩", "行间", "刻点", "翅室"),
    "前胸背板": ("前胸背板", "盾片", "侧隆线", "侧缘", "侧角", "角突"),
    "头部": ("头顶", "额", "复眼", "喙", "唇基", "颊", "上颚", "下颚",
             "头梁", "触角"),
    "腹部": ("腹板", "腹背", "产卵器", "尾器", "臀", "腹端"),
}


def guess_part(text):
    """
    判断一段描述主要在讲哪个身体部位。

    命中关键词最多的部位胜出；都不命中则归为"整体"。

    与 parse_description.guess_body_part 的区别：
    这里用更细的部位体系（触角独立成项），关键词也更精确 ——
    "体"这种单字太泛，"体长"却能准确指向整体特征。
    """
    if not text:
        return "整体"
    scores = {}
    for part, kws in PART_RULES:
        n = sum(1 for k in kws if k in text)
        if n:
            scores[part] = n
    if not scores:
        return "整体"
    # 命中数相同时，PART_RULES 里靠前的部位优先（更具体）
    order = {p: i for i, (p, _) in enumerate(PART_RULES)}
    return max(scores.items(),
               key=lambda kv: (kv[1], -order.get(kv[0], 99)))[0]


def refine_part(text, coarse):
    """
    在粗部位基础上再细分一层。

    关键：粗部位本身如果已经是明确的解剖部位，就不要被别的关键词
    抢走 —— "上颚内缘具齿突"里的"齿"属于上颚，不该归到前胸背板。
    """
    if not text:
        return coarse

    # 粗部位已经明确命中某个细分部位时，优先保留
    if coarse in FINE_PARTS:
        n = sum(1 for k in FINE_PARTS[coarse] if k in text)
        if n:
            return coarse

    best = coarse
    best_n = 0
    for fine, kws in FINE_PARTS.items():
        if fine == coarse:
            continue
        n = sum(1 for k in kws if k in text)
        if n > best_n:
            best, best_n = fine, n
    return best


# ============================================================
# 极性（阳性 / 阴性）
# ============================================================

# 阴性表述：不具备某结构
NEG_PATTERNS = [
    r"无[^，。；]{0,12}(刺|毛|齿|斑|纹|线|脊|沟|突起|凹|瓣|眼|点|斑纹)",
    r"不具[^，。；]{0,12}",
    r"缺[^，。；]{0,8}",
    r"(没有|未见)[^，。；]{0,10}",
    r"[^，。；]{0,8}(消失|缺如|不见)",
]

# 阳性表述：具备某结构
POS_PATTERNS = [
    r"具[^，。；]{0,3}",
    r"(具有|带有|有)[^，。；]{0,12}",
    r"(显著|明显|突出|发达|粗壮|细长|狭长|短小|钝圆|尖|圆)",
    r"(被|覆)[^，。；]{0,10}",
]


def detect_polarity(text):
    """
    判断特征的极性。

    返回 "positive" / "negative" / "neutral"。

    阴性特征很有价值：可以做"以下哪项不属于本种"这种反向题，
    比单纯的"下列哪项正确"更能训练辨识力。
    """
    if not text:
        return "neutral"
    for pat in NEG_PATTERNS:
        if re.search(pat, text):
            return "negative"
    for pat in POS_PATTERNS:
        if re.search(pat, text):
            return "positive"
    return "neutral"


# ============================================================
# 量度抽取
# ============================================================

# "1.6:1" / "3:1" 这类比例
RE_RATIO = re.compile(r"(\d+(?:\.\d+)?)\s*[:：比]\s*(\d+(?:\.\d+)?)")
# "长 12 毫米" / "宽 3.5mm"
RE_DIM = re.compile(r"(长|宽|高|径|厚|粗|长宽|体长|体宽)\s*[约=]?\s*"
                    r"(\d+(?:\.\d+)?)\s*(毫米|厘米|mm|cm|米)")
# "具 3 个齿突" / "有 5 条纵纹" / "具齿突2枚" / "触角11节"
# 捕获：数量 + 计量单位（单位紧跟数字）
RE_COUNT = re.compile(
    r"(\d+|[一二三四五六七八九十两]+)\s*"
    r"(枚|个|条|片|齿|刺|毛|斑|点|纹|眼|室|节|对|根|列|行|块|粒)")
# "长度为体长的 1/3"
RE_FRACTION = re.compile(r"(\d+)\s*/\s*(\d+)")

CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
          "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _to_num(s):
    if s.isdigit():
        return int(s)
    return CN_NUM.get(s)


def extract_measurement(text):
    """
    从特征文本里抽取可量化信息。

    返回 (measurement_text, measurable)
      measurement_text 如 "体长比 1.6:1" / "长 12 毫米" / "3 个"
    """
    if not text:
        return None, False

    m = RE_RATIO.search(text)
    if m:
        return "比例 %s:%s" % (m.group(1), m.group(2)), True

    m = RE_DIM.search(text)
    if m:
        return "%s %s %s" % (m.group(1), m.group(2), m.group(3)), True

    m = RE_COUNT.search(text)
    if m:
        n = _to_num(m.group(1))
        if n:
            return "%d %s" % (n, m.group(2)), True

    m = RE_FRACTION.search(text)
    if m:
        return "约为 %d/%d" % (int(m.group(1)), int(m.group(2))), True

    return None, False


# ============================================================
# 关键度（区分力）
# ============================================================

# 区分性强的表述 —— 这些是"诊断特征"，出题权重应更高
STRONG_PATTERNS = [
    r"(显著|明显|突出|特有|特征|区别|不同于|与.+不同|唯一)",
    r"(仅|只|唯)",
    r"(具|有).{0,6}(刺|齿|突|嵴|脊|瘤|角|沟|刻|斑|纹|线)",
    r"(完全|完全缺失|退化|缺如|消失)",
]

# 弱特征 —— 颜色、大小这类区分力低的
WEAK_PATTERNS = [
    r"(色|颜色|棕|黑|红|黄|绿|白|灰|蓝|紫|褐)",
    r"(体长|大小|长度)",
]


def score_weight(text, polarity, measurable):
    """
    给特征打权重 1~3。

      3 = 关键诊断特征（区分性最强，出题主力）
      2 = 常规特征
      1 = 弱特征（颜色、大小）

    负极性的"无某结构"通常也是强区分特征 —— 有结构 vs 无结构
    是最直观的区分点。
    """
    if not text:
        return 1
    s = 0
    for pat in STRONG_PATTERNS:
        if re.search(pat, text):
            s += 1
    if measurable:
        s += 1
    if polarity == "negative":
        s += 1
    if s >= 2:
        return 3
    if s == 1:
        return 2
    # 颜色/大小类即使命中弱特征也只给 1
    for pat in WEAK_PATTERNS:
        if re.search(pat, text):
            return 1
    return 2


# ============================================================
# 形态描述合理性校验
# ============================================================

# 图鉴正文里的形态描述几乎总会提到某个身体结构，
# 并且用某个状态词把它描述出来。
# 反之，目录行（"12.双翅目Diptera"）、图注（"连斑纹蜂Bombyliussp.. 212"）
# 只有结构词没有状态词（或反过来），必须排除 ——
# 否则会把目录当成特征存进库。
STRUCT_ANCHORS = (
    "头", "胸", "腹", "足", "腿", "翅", "鞘", "触角", "复眼", "单眼",
    "喙", "颚", "唇", "额", "颜", "颊", "背板", "盾片", "小盾片", "肩",
    "缘", "刻点", "刻纹", "毛", "刺", "齿", "突", "斑", "纹", "条",
    "脊", "隆", "凹", "凸", "平", "弯", "直", "长", "短", "宽", "窄",
    "圆", "尖", "钝", "节", "鳞", "腺", "刚", "膜", "感觉器",
)

STATE_ANCHORS = (
    "具", "有", "无", "被", "着", "呈", "为", "是", "较", "很", "极",
    "长", "短", "宽", "窄", "大", "小", "圆", "尖", "钝", "平", "弯",
    "直", "粗", "细", "黑", "棕", "褐", "红", "黄", "绿", "白", "灰",
    "紫", "蓝", "橙", "色", "密", "疏", "深", "浅", "显", "暗", "亮",
    "不", "缺", "各", "每", "第", "刻", "斑纹",
)

# 明显不是形态描述的行首模式
NOT_DESC_PATTERNS = (
    r"^\d+[\.、]\s*[一-龥]*目",          # "12.双翅目Diptera"
    r"^\d+[\.、]\s*\S+科",              # "13.某某科"
    r"^\d+\s*\S+\s+\d+$",                # "图 12-4"
    r"^[A-Za-z]+\s+sp\.",                # "Bombyliussp.."
    r"^\d+[\.、]?\s*\S{2,}\s+\d+$",        # 目录行
    r"^[一-龥]{2,6}[A-Za-z]+sp[\.]",     # "连斑纹蜂Bombyliussp.."
    r"^\S*\d\s*[A-Za-z]{3,}",            # 页眉页脚
    r"[A-Za-z]{4,}\s*\d{1,3}\s*$",       # 行尾带页码
    r"[A-Za-z]{6,}",                    # 大量拉丁字母（图注/索引）
)


def looks_like_description(text):
    """
    判断一段文字是否像"形态描述"。

    判据：必须同时含有
      1) 至少一个**身体结构词**
      2) 至少一个**状态描述词**
    目录行、图注行、索引行都过不了这一关。
    """
    if not text:
        return False
    t = text.strip()
    if len(t) < 8:
        return False
    for pat in NOT_DESC_PATTERNS:
        if re.search(pat, t):
            return False
    has_struct = any(a in t for a in STRUCT_ANCHORS)
    has_state = any(a in t for a in STATE_ANCHORS)
    return has_struct and has_state


def clean_description(text):
    """
    从段落中剔除混入的非描述内容，返回干净的形态描述。

    处理方式：按句号/分号切句，逐句判断，丢弃不像描述的句子。
    """
    if not text:
        return ""
    keep = []
    for piece in re.split(r"[。；;\n]", text):
        s = piece.strip()
        if not s:
            continue
        if looks_like_description(s):
            keep.append(s)
    if not keep:
        return ""
    return "。".join(keep)


# ============================================================
# 特征抽取主流程
# ============================================================

def enrich_char(item):
    """
    把一条原始特征增强成可出题的特征。

    输入可以是字符串，也可以是 {"text":..., "body_part":...} dict。
    输出: {"text", "body_part", "polarity", "weight",
           "measurable", "measurement"}
    """
    if isinstance(item, str):
        text = item.strip()
        coarse = None
    else:
        text = (item.get("text") or "").strip()
        coarse = item.get("body_part")
    if not text:
        return None

    coarse = coarse or guess_part(text)
    part = refine_part(text, coarse)

    polarity = detect_polarity(text)
    measurement, measurable = extract_measurement(text)
    weight = score_weight(text, polarity, measurable)

    return {
        "text": text,
        "body_part": part,
        "polarity": polarity,
        "weight": weight,
        "measurable": 1 if measurable else 0,
        "measurement": measurement,
    }


def extract_from_description(desc_text):
    """
    从一整段形态描述里抽出增强特征列表。

    desc_text: 图鉴里的形态描述原文
    返回: [增强后的特征 dict, ...]
    """
    if not desc_text:
        return []
    # 先剔除目录行/图注等混入内容
    clean = clean_description(desc_text)
    if not clean:
        return []
    raw = PD.split_description(clean)
    out = []
    seen = set()
    for item in raw:
        e = enrich_char(item)
        if not e:
            continue
        k = e["text"]
        if k in seen:
            continue
        seen.add(k)
        out.append(e)
    return out


def extract_from_description_block(desc):
    """
    从 `parse_description_block` 的结果里抽增强特征。

    desc: {"description": ..., "characters": [...], ...}
    """
    if not desc:
        return []
    if desc.get("description"):
        return extract_from_description(desc["description"])
    # 没有整段描述时，退回用已切好的 characters
    out = []
    seen = set()
    for item in desc.get("characters") or []:
        e = enrich_char(item)
        if e and e["text"] not in seen:
            seen.add(e["text"])
            out.append(e)
    return out


# ============================================================
# 数据库写入
# ============================================================

def _conn():
    c = sqlite3.connect(DB_PATH, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON")
    return c


def taxon_description_text(conn, taxon_id):
    """
    取某个种的形态描述原文。

    优先用 `taxa.raw_description`（摄取时保存的原始段落），
    没有则退回用 `character_sources.raw_text` 拼。
    """
    row = conn.execute(
        "SELECT raw_description FROM taxa WHERE id=?", (taxon_id,)).fetchone()
    if row and (row["raw_description"] or "").strip():
        return row["raw_description"]

    rows = conn.execute(
        """SELECT DISTINCT cs.raw_text FROM character_sources cs
           JOIN characters c ON c.id = cs.character_id
           WHERE c.taxon_id = ?""", (taxon_id,)).fetchall()
    return " ".join((r["raw_text"] or "") for r in rows)


def apply_to_taxon(conn, taxon_id, book_id=None, dry_run=False, replace=True):
    """
    对某个种重新抽取并更新特征字段。

    replace=True 时会删除旧的粗粒度特征（整段描述），
    换成重新切分后的细粒度特征。

    返回 (更新条数, 特征列表)
    """
    desc_text = taxon_description_text(conn, taxon_id)
    feats = extract_from_description(desc_text)
    if not feats:
        return 0, []

    existing = {}
    for r in conn.execute(
            "SELECT id, char_text FROM characters WHERE taxon_id=?", (taxon_id,)):
        existing[r["char_text"]] = r["id"]

    # 旧的粗粒度特征：整段描述被当成一条特征（长度远大于正常特征）
    if replace:
        new_texts = {f["text"] for f in feats}
        stale = []
        for r in conn.execute(
                "SELECT id, char_text FROM characters WHERE taxon_id=?",
                (taxon_id,)):
            t = r["char_text"] or ""
            # 正常特征一般不超过 120 字；明显更长的是"整段描述"
            if len(t) > 120 and t not in new_texts:
                stale.append(r["id"])
        for sid in stale:
            if not dry_run:
                conn.execute("DELETE FROM characters WHERE id=?", (sid,))
                conn.execute("DELETE FROM character_sources WHERE character_id=?",
                             (sid,))

    updated = 0
    for f in feats:
        cid = existing.get(f["text"])
        if cid:
            if not dry_run:
                conn.execute(
                    """UPDATE characters SET body_part=?, polarity=?,
                           weight=?, measurable=?, measurement=?
                       WHERE id=?""",
                    (f["body_part"], f["polarity"], f["weight"],
                     f["measurable"], f["measurement"], cid))
            updated += 1
        else:
            if not dry_run:
                cur = conn.execute(
                    """INSERT INTO characters (taxon_id, body_part, char_text,
                           polarity, weight, measurable, measurement, verified)
                       VALUES (?,?,?,?,?,?,?,0)""",
                    (taxon_id, f["body_part"], f["text"], f["polarity"],
                     f["weight"], f["measurable"], f["measurement"]))
                cid = cur.lastrowid
                if book_id:
                    try:
                        conn.execute(
                            """INSERT OR IGNORE INTO character_sources
                                   (character_id, book_id, page_no, raw_text)
                               VALUES (?,?,NULL,?)""",
                            (cid, book_id, f["text"]))
                    except sqlite3.Error:
                        pass
            updated += 1
    return updated, feats


def rescan_all(limit=None, dry_run=False, verbose=True):
    """全库重抽。"""
    conn = _conn()
    try:
        ids = [r["id"] for r in conn.execute(
            """SELECT DISTINCT taxon_id FROM character_sources
               WHERE raw_text IS NOT NULL AND raw_text <> ''""")]
        if limit:
            ids = ids[:limit]
        total = 0
        n = 0
        for tid in ids:
            try:
                cnt, _ = apply_to_taxon(conn, tid, dry_run=dry_run)
                total += cnt
                n += 1
                if verbose and n % 200 == 0:
                    print("  已处理 %d/%d 个种" % (n, len(ids)))
            except sqlite3.Error as e:
                print("  [%s] 失败: %s" % (tid, e))
        if not dry_run:
            conn.commit()
        if verbose:
            print("完成：%d 个种，%d 条特征" % (n, total))
        return n, total
    finally:
        conn.close()


def stats():
    """统计增强效果。"""
    conn = _conn()
    try:
        out = {}
        out["total"] = conn.execute("SELECT COUNT(*) FROM characters").fetchone()[0]
        rows = conn.execute(
            """SELECT body_part, COUNT(*) n FROM characters
               GROUP BY body_part ORDER BY n DESC""").fetchall()
        out["by_part"] = {r["body_part"] or "未分类": r["n"] for r in rows}
        rows = conn.execute(
            """SELECT polarity, COUNT(*) n FROM characters
               GROUP BY polarity""").fetchall()
        out["by_polarity"] = {r["polarity"] or "neutral": r["n"] for r in rows}
        rows = conn.execute(
            """SELECT weight, COUNT(*) n FROM characters
               GROUP BY weight ORDER BY weight""").fetchall()
        out["by_weight"] = {r["weight"]: r["n"] for r in rows}
        out["measurable"] = conn.execute(
            "SELECT COUNT(*) FROM characters WHERE measurable=1").fetchone()[0]
        return out
    finally:
        conn.close()


def main():
    ap = argparse.ArgumentParser(description="形态诊断特征增强抽取")
    ap.add_argument("--taxon", type=int, help="只处理某个 taxon_id")
    ap.add_argument("--all", action="store_true", help="全库重抽")
    ap.add_argument("--limit", type=int, help="限制处理数量")
    ap.add_argument("--stat", action="store_true", help="只看统计")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    if args.stat:
        print(json.dumps(stats(), ensure_ascii=False, indent=2))
        return 0

    if args.taxon:
        conn = _conn()
        try:
            cnt, feats = apply_to_taxon(conn, args.taxon, dry_run=args.dry_run)
            if not args.dry_run:
                conn.commit()
            print("更新 %d 条特征" % cnt)
            for f in feats[:30]:
                print("  [%s|%s|w%d] %s" % (f["body_part"], f["polarity"],
                                            f["weight"], f["text"]))
        finally:
            conn.close()
        return 0

    if args.all:
        rescan_all(limit=args.limit, dry_run=args.dry_run)
        return 0

    ap.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
