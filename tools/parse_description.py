"""
博物学家 · 形态描述解析器
=========================
从图鉴正文中提取结构化的种级信息。

图鉴正文的典型版式（各书不同，需兼容）：
    短星翅蝗 | Calliptamus abbreviatusIkonnikov,1913 | 斑腿蝗科 | Catantopidae
    体长雄14.3～20.0毫米，雌22.7～32.0毫米；体褐色或暗褐色，有时前胸背板侧隆线及
    前翅臀域具黄褐色纵条纹，前翅具黑褐色斑点……
    分布：北京、陕西、甘肃、内蒙古、东北、河北、山西、山东、江苏、浙江、安徽、江西、
    湖北、广东、四川、贵州；朝鲜，俄罗斯，蒙古。
    成虫（2014.IX.10；圆叶牵牛，2014.V11.29）

需要提取的字段：
    body_length  体长（雄/雌分别）
    description  形态描述正文（可切分成多条识别特征）
    distribution 分布
    habitat      栖息/生境
    season       成虫出现期
    host_plants  寄主
    specimens    采集记录

与 parse_entries.py 的分工：
    parse_entries  负责"物种标题行"（谁是谁）
    本模块         负责"正文段落"（这个种什么样）
"""
import re

# ============================================================
# 段落类型的识别标记
# ============================================================

# 段首标签：多数图鉴用固定词提示段落类型
RE_LEAD_LABEL = re.compile(
    r"^\s*("
    r"形态描述|形态特征|特征|描述|"
    r"分布|产地|地理分布|"
    r"生境|栖息地|栖息环境|"
    r"寄主|寄主植物|食性|"
    r"习性|生活习性|成虫出现期|出现期|"
    r"采集地|采集记录|标本记录|"
    r"备注|附注|注"
    r")\s*[:：]?\s*"
)

# 各段落类型的别名 -> 规范类型
LABEL_MAP = {
    "形态描述": "description", "形态特征": "description",
    "特征": "description", "描述": "description",
    "分布": "distribution", "产地": "distribution",
    "地理分布": "distribution",
    "生境": "habitat", "栖息地": "habitat", "栖息环境": "habitat",
    "寄主": "host", "寄主植物": "host", "食性": "host",
    "习性": "habitat", "生活习性": "habitat",
    "成虫出现期": "season", "出现期": "season",
    "采集地": "specimens", "采集记录": "specimens", "标本记录": "specimens",
    "备注": "notes", "附注": "notes", "注": "notes",
}

# ============================================================
# 各字段的内部抽取
# ============================================================

# 体长: "体长雄14.3～20.0毫米，雌22.7～32.0毫米"
RE_BODY_LENGTH = re.compile(
    r"体\s*长[^，。；;]{0,12}?(\d+(?:\.\d+)?)\s*[～~至\-—]\s*(\d+(?:\.\d+)?)\s*"
    r"(?:毫米|mm|厘米|cm)"
    r"(?:\s*[,，]\s*雌\s*(\d+(?:\.\d+)?)\s*[～~至\-—]\s*(\d+(?:\.\d+)?)\s*"
    r"(?:毫米|mm|厘米|cm))?"
)

# 泛化的量度: "翅长8毫米" "前翅长12～14毫米"
RE_MEASURE = re.compile(
    r"([一-龥]{1,8}?)\s*长\s*(\d+(?:\.\d+)?)\s*(?:[～~至\-—]\s*(\d+(?:\.\d+)?)\s*)?"
    r"(毫米|mm|厘米|cm)"
)

# 出现期: "7～10月" "北京6～9月可见成虫"
RE_SEASON = re.compile(
    r"(\d{1,2})\s*[～~至\-—]\s*(\d{1,2})\s*月"
    r"|(\d{1,2})\s*月\s*至\s*(\d{1,2})\s*月"
)

# 采集记录: "成虫（2014.IX.10；圆叶牵牛，2014.V11.29）"
RE_SPECIMEN = re.compile(
    r"[（(]\s*([^）)]{4,120}?)\s*[）)]"
)

# 图中引用的采集信息行: "成虫（2014.IX.10；圆叶牵牛，2014.V11.29）"
RE_SPECIMEN_LINE = re.compile(r"^\s*[成幼若]虫\s*[（(]")

# 分布里的国家/地区分隔符
RE_DIST_SPLIT = re.compile(r"[；;，,]\s*")

# 中文数字/阿拉伯数字月份
CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6,
          "七": 7, "八": 8, "九": 9, "十": 10, "十一": 11, "十二": 12}


# ============================================================
# 描述切分：把一段形态描述切成多条"识别特征"
# ============================================================

# 描述正文里的分句符（用于切分独立特征）
SENT_SPLIT = re.compile(r"[；;。]")

# 特征类型关键词 -> 身体部位
PART_KEYWORDS = [
    ("整体", ["体色", "体型", "体长", "体形", "一般", "全体"]),
    ("头部", ["头部", "头顶", "额", "触角", "复眼", "单眼", "喙", "口器", "颚"]),
    ("胸部", ["前胸", "中胸", "后胸", "背板", "小盾片", "胸背", "肩"]),
    ("腹部", ["腹部", "腹节", "腹端", "臀节", "产卵器"]),
    ("翅", ["前翅", "后翅", "翅", "翅痣", "翅端", "翅基"]),
    ("足", ["腿节", "胫节", "跗节", "后足", "前足", "中足", "足", "爪"]),
    ("毛", ["毛", "绒毛", "刚毛", "鳞片", "斑纹"]),
    ("雄性", ["雄", "阳茎", "抱器"]),
    ("雌性", ["雌", "产卵器"]),
]


def guess_body_part(text):
    """
    判断一段描述主要在讲哪个身体部位。
    命中关键词最多的部位胜出；都不命中则归为"整体"。
    """
    if not text:
        return "整体"
    scores = {}
    for part, kws in PART_KEYWORDS:
        n = sum(1 for k in kws if k in text)
        if n:
            scores[part] = n
    if not scores:
        return "整体"
    # 优先级：先命中"整体"但只算弱信号
    return max(scores.items(), key=lambda kv: kv[1])[0]


# 非形态特征的内容：这些句子里说的是生态/分布，不是"长什么样"，
# 不应作为识别特征（会污染干扰项的语义）
NON_MORPH_PATTERNS = [
    r"^取食", r"^寄主", r"^食", r"^以.+为食",
    r"可见成虫", r"可见幼虫", r"成虫期", r"幼虫期",
    r"^北京\d", r"^\d+[～~至\-—]\d+月",
    r"^分布于", r"^分布于",
    r"每年", r"一年生", r"多年生",
    r"趋光性", r"^有趋光", r"^白天", r"^夜间",
    r"^采集于", r"^模式产地",
]


def is_morphological(text):
    """判断一句话是否描述形态特征（而非生态/分布）"""
    if not text:
        return False
    t = text.strip()
    for pat in NON_MORPH_PATTERNS:
        if re.search(pat, t):
            return False
    # 必须提到某个身体结构或形态词
    morph_words = ("具", "有", "无", "被", "色", "纹", "斑", "条", "刻", "毛",
                   "刺", "齿", "距", "角", "眼", "翅", "足", "腿", "胫",
                   "背", "腹", "胸", "头", "长", "短", "宽", "窄", "大", "小",
                   "前", "后", "中", "端", "基", "突", "隆", "凹")
    if not any(w in t for w in morph_words):
        return False
    return True


def split_description(desc):
    """
    把形态描述正文切成若干条候选识别特征。

    原则：一句话一条特征，句子过长再按逗号切。
    过滤掉无实质内容的短句和非形态内容（生态、分布、采集信息）。
    """
    if not desc:
        return []
    parts = []
    for raw in SENT_SPLIT.split(desc):
        s = raw.strip()
        if not s:
            continue
        # 太长的句子按逗号再切
        if len(s) > 60:
            subs = re.split(r"[，,]", s)
            buf = ""
            for sub in subs:
                if len(buf) + len(sub) > 60 and buf:
                    parts.append(buf.strip())
                    buf = sub
                else:
                    buf += sub + "，"
            if buf.strip():
                parts.append(buf.strip())
        else:
            parts.append(s)

    out = []
    for p in parts:
        p = p.strip(" ，,、")
        # 太短的多是碎片（"。"、"（1）"之类）。
        # 注意不能用 6 作阈值 —— "后翅透明" 只有 4 字却是有效的识别特征。
        if len(p) < 4:
            continue
        if not re.search(r"[一-龥]", p):
            continue
        # 只保留形态描述
        if not is_morphological(p):
            continue
        out.append(p)
    return out


# ============================================================
# 主入口
# ============================================================

def parse_description_block(paragraphs):
    """
    把一个物种的正文段落解析为结构化信息。

    paragraphs: 按顺序的段落文本列表（可多行拼接）
    返回 dict:
        {
          "description": "形态描述原文",
          "body_length": "体长原文",
          "body_length_male": "14.3～20.0毫米",
          "body_length_female": "22.7～32.0毫米",
          "distribution": "北京、陕西…",
          "habitat": "...",
          "season": "...",
          "host_plants": "...",
          "specimens": "...",
          "characters": [{"text":..., "body_part":...}, ...],
          "labels": ["description", "distribution", ...],
        }
    """
    result = {
        "description": "",
        "body_length": "",
        "body_length_male": "",
        "body_length_female": "",
        "distribution": "",
        "habitat": "",
        "season": "",
        "host_plants": "",
        "specimens": "",
        "characters": [],
        "labels": [],
    }
    if not paragraphs:
        return result

    buckets = {}

    for para in paragraphs:
        para = (para or "").strip()
        if not para:
            continue

        # 采集记录行: "成虫（2014.IX.10；圆叶牵牛，2014.V11.29）"
        if RE_SPECIMEN_LINE.match(para):
            result["specimens"] = (result["specimens"] + " " + para).strip()
            result["labels"].append("specimens")
            continue

        # 段首标签 -> 归类
        label = None
        m = RE_LEAD_LABEL.match(para)
        if m:
            label = LABEL_MAP.get(m.group(1))
            if label:
                para = para[m.end():].strip()

        if label:
            buckets.setdefault(label, []).append(para)
            result["labels"].append(label)
        else:
            # 无标签：默认视为形态描述
            buckets.setdefault("description", []).append(para)
            result["labels"].append("description")

    # 合并同类段落
    for k, v in buckets.items():
        joined = " ".join(v).strip()
        if k == "description":
            result["description"] = joined
        elif k == "distribution":
            result["distribution"] = joined
        elif k == "habitat":
            result["habitat"] = joined
        elif k == "host":
            result["host_plants"] = joined
        elif k == "season":
            result["season"] = joined
        elif k == "notes":
            result["notes"] = joined

    # 体长
    desc_all = result["description"]
    bl = RE_BODY_LENGTH.search(desc_all)
    if bl:
        lo, hi = bl.group(1), bl.group(2)
        unit = re.search(r"(毫米|mm|厘米|cm)", bl.group(0))
        u = unit.group(1) if unit else "毫米"
        result["body_length"] = f"{lo}～{hi}{u}"
        result["body_length_male"] = f"{lo}～{hi}{u}"
        if bl.group(3):
            result["body_length_female"] = (
                f"{bl.group(3)}～{bl.group(4)}{u}")

    # 出现期（从描述和习性里找）
    season_src = desc_all + " " + result.get("habitat", "") + " " + result.get("season", "")
    sm = RE_SEASON.search(season_src)
    if sm:
        if sm.group(1):
            result["season"] = f"{sm.group(1)}～{sm.group(2)}月"
        elif sm.group(3):
            result["season"] = f"{sm.group(3)}～{sm.group(4)}月"

    # 特征切分
    result["characters"] = [
        {"text": t, "body_part": guess_body_part(t)}
        for t in split_description(result["description"])
    ]

    return result


def group_paragraphs_after_entry(lines, entry_index):
    """
    在 OCR 行序列里，找到某个物种标题行之后、下一个物种标题行之前的
    所有正文段落。

    lines: [[{text,bbox...}, ...], ...]  （cluster_lines 的输出）
    entry_index: 物种标题行的下标
    返回: 段落文本列表
    """
    from parse_entries import parse_line, _clean

    paras = []
    buf = []
    for ln in lines[entry_index + 1:]:
        joined = _clean(" ".join(d["text"] for d in ln))
        if not joined:
            continue
        # 下一个物种标题行？
        if parse_line(joined):
            break
        buf.append(joined)

    # 把连续的行合并成段落：以句末标点为界
    cur = ""
    for t in buf:
        cur += t
        if re.search(r"[。；;）)]$", t):
            paras.append(cur.strip())
            cur = ""
    if cur.strip():
        paras.append(cur.strip())
    return paras


if __name__ == "__main__":
    demo_paras = [
        "体长雄14.3～20.0毫米，雌22.7～32.0毫米；体褐色或暗褐色，有时前胸背板侧隆线及前翅臀域具黄褐色纵条纹，前翅具黑褐色斑点，后翅腿上侧具3个黑色横斑",
        "分布：北京、陕西、甘肃、内蒙古、东北、河北、山西、山东、江苏、浙江、安徽、江西、湖北、广东、四川、贵州；朝鲜，俄罗斯，蒙古。",
        "成虫（2014.IX.10；圆叶牵牛，2014.V11.29）",
    ]
    r = parse_description_block(demo_paras)
    print("体长      :", r["body_length"], "| 雄", r["body_length_male"],
          "| 雌", r["body_length_female"])
    print("分布      :", r["distribution"][:50], "...")
    print("出现期    :", r["season"])
    print("采集      :", r["specimens"])
    print("标签      :", r["labels"])
    print(f"\n切出 {len(r['characters'])} 条特征:")
    for c in r["characters"]:
        print(f"  [{c['body_part']:4}] {c['text']}")
