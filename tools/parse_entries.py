"""
博物学家 · 图鉴条目解析器
==========================
从图鉴 OCR 行中解析出结构化的物种条目。

版式特征 (王家园昆虫 等中国图鉴常见体例):
    「中文名 拉丁学名 (命名人, 1900)  ...图号」
    特征正文另起段落，描述形态结构。

解析产物:
    {
      "zh": "大灰优食蚜蝇",
      "latin": "Eupeodes corollae",
      "authority": "Fabricius, 1794",
      "fig_no": "215",
      "kind": "species" | "genus"
    }
"""
import os
import re

# ---------------------------------------------------------------------------
# 属名词表（权威属名集合）
#
# 用途：判断「单个拉丁词」到底是属名还是被 OCR 连写的双名法。
#
# 连写形态与独立属名在长度上高度重叠，光看长度不可靠：
#   连写双名法 "Celyphaflavipalpana" (17)
#   独立属名   "Phytocoris" (10) / "Chrysolina" (10) / "Lampyris" (8)
#
# 但只要该词本身就是权威属名，它就**一定**不是连写形态。
# 词表命中 -> 属级条目；
# 词表未命中 -> 仍有可能是连写形态，退回长度启发式。
# ---------------------------------------------------------------------------
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_GENUS_VOCAB_PATH = os.path.join(_ROOT, "work", "genus_vocab.txt")
_GENUS_VOCAB = None


def _load_genus_vocab():
    """读取权威属名词表（懒加载，只读一次）。"""
    global _GENUS_VOCAB
    if _GENUS_VOCAB is not None:
        return _GENUS_VOCAB
    vocab = set()
    try:
        if os.path.exists(_GENUS_VOCAB_PATH):
            with open(_GENUS_VOCAB_PATH, "r", encoding="utf-8") as f:
                for line in f:
                    w = line.strip()
                    if not w:
                        continue
                    # 行格式：属名 \t 出现次数 \t 说明
                    vocab.add(w.split("\t")[0].strip())
    except Exception:
        pass
    _GENUS_VOCAB = vocab
    return vocab


def is_known_genus(latin):
    """该拉丁串本身是不是一个已知属名。"""
    w = re.sub(r"[^A-Za-z\-]", "", (latin or "")).strip()
    if not w:
        return False
    if w in _load_genus_vocab():
        return True
    # 科/目/族级后缀的拉丁名（"Lampyridae" / "Hymenoptera"）也按已知处理
    if w.lower().endswith(("idae", "inae", "oidea")):
        return True
    return False

# 中文名: 允许汉字、·、连字符
RE_ZH = re.compile(r"^([\u4e00-\u9fa5·\-]{2,12})")
# 拉丁双名: 属名(首字母大写) + 空白 + 种加词(小写)
# 关键约束：
#   1) 属名前必须是"非字母"边界（中文名后紧接属名，没有 \b 词边界可用！）
#   2) 属名与种加词之间必须有空白（真双名法），避免把命名人姓氏当成属名
#   3) 种加词后不得紧跟 ",年份"（那是命名人）
#
# 注意种加词可能与命名人姓氏连写: "glareosaLinnaeus"。
# 这时种加词是"到下一个大写字母前为止"的小写串。
RE_LATIN = re.compile(
    r"(?<![A-Za-z])([A-Z][a-z]{2,19}[a-z\-])\s+([a-z]{2,24})(?![a-z])(?!\s*[,，]\s*\d{4})")
# 种加词 + 命名人姓氏连写
RE_LATIN_EPI_AUTH = re.compile(
    r"(?<![A-Za-z])([A-Z][a-z]{2,19}[a-z\-])\s+([a-z]{2,24})(?=[A-Z][a-z])")
# OCR 常把属名与种加词连写（如 "Celyphaflavipalpana"），需要回退匹配。
#
# 重要：连写串不能在正则里"猜"切分点。
# 早期实现用 ([A-Z][a-z]{2,19}[a-z\-])([a-z]{3,24}) 按长度贪心切，
# 结果 "Cinarabungeanae" 被切成 "Cinarabungea + nae" —— 属名是错的，
# 而错误的属名会污染整条链路（属关系、干扰项、检索）。
#
# 正解：这里只取"完整的一个拉丁名片段"（首字母大写 + 后续小写，
# 遇到命名人的大写字母或标点即止），把切分交给掌握属名词表的
# 归一化环节（process_book.normalize_latin）去做。
RE_LATIN_JOINED = re.compile(
    r"(?<![A-Za-z])([A-Z][a-z]{2,29})(?=[A-Z][a-z]|[,，;；。()（）]|\d|\s|$)")# 命名人带括号: (Fabricius, 1794)
RE_AUTHORITY = re.compile(
    r"[（(]\s*([A-Z][A-Za-z\-']+(?:\s*(?:&|et\s+al\.?|和|、)\s*[A-Z]?[A-Za-z\-']*)?)\s*[,，]?\s*(\d{4}[a-z]?)\s*[）)]"
)
# 命名人裸写: Fabricius, 1794
# 也覆盖与种加词连写的情况: "glareosaLinnaeus, 1767"
# （此处不能用 \b，因为小写->大写之间没有词边界）
RE_AUTHORITY_BARE = re.compile(
    r"(?<![A-Za-z])([A-Z][A-Za-z\-']{2,20})\s*[,，]\s*(\d{4}[a-z]?)(?![0-9])"
)
# 图号: 纯数字或 123-4
RE_FIGNO = re.compile(r"(?:图\s*)?(\d{1,4}(?:\s*[-–]\s*\d{1,4})?)\s*$")
# 正文章节标题
RE_SECTION = re.compile(r"(形态特征|特征|检索表|生活习性|分布|采集地|生境|习性|附注|备注)")

# 整行都是中文名（没有拉丁字母）—— 用来识别"中文名单独成行"的版式
RE_ZH_ONLY = re.compile(r"^[一-龥·\-\s]{2,14}$")
# 正文里的说明性行首，不是物种名
# （"注：…" / "又名…" / "本种…" / "分布于…"）
RE_NOT_NAME = re.compile(
    r"^(注|又名|亦名|本种|本属|分布于|常见|包括|隶属|属于|亦称|俗称|附记|"
    r"备注|参见|详见|以上|以下|据|观察|采集|标本|照片|图版|图\s*\d|表\s*\d)")
# 整行以拉丁学名开头（可带命名人）—— 这种行可能跟在中文名行后面
RE_LATIN_LINE = re.compile(
    r"^(?:[A-Z][a-z]{2,29}(?:\s+[a-z]{2,24})?|[A-Z][a-z]{2,29})"
    r"(?:\s*[（(][^）)]{2,40}[）)])?"
    r"(?:\s*[A-Z][A-Za-z\-']{2,20}\s*[,，]\s*\d{4}[a-z]?)?"
)


def _clean(text):
    """清除 OCR 常见噪声字符"""
    text = text.replace("\u00b7", "·")
    text = re.sub(r"[.。\u2026]{2,}$", "", text)
    text = text.strip(" \t.,;:·|-")
    return text


# 阶元识别：中文名里的分类阶元后缀
RANK_SUFFIX = [
    ("总目", "order"), ("总科", "family"), ("总族", "tribe"),
    ("亚目", "order"), ("亚科", "family"), ("亚族", "tribe"),
    ("亚属", "genus"), ("亚种", "subspecies"), ("变种", "variety"),
    ("目", "order"), ("科", "family"), ("族", "tribe"),
    ("属", "genus"), ("种", "species"), ("组", "species"),
]

# 「属名 + 种加词」连写形态的最小字母数。
#
# 连写形态与独立属名的区别就在长度上：
#   "Celyphaflavipalpana" (17)  连写双名法
#   "Lampyris"           (8)   独立属名
#   "Atta"               (4)   独立属名
#
# 低于此长度的单名拉丁一定不是连写形态，
# 应当按普通属名/科名处理（阶元 = genus）。
JOINED_MIN_LEN = 9


def detect_rank(zh, latin, joined=False):
    """
    判断条目属于哪个分类阶元。

    图鉴的目录页与检索表里会大量出现"某某目""某某科"的条目，
    它们只有单个拉丁名（没有种加词）。如果当成种处理，
    就会污染物种表、干扰项和出题。

    判据（从强到弱）：
      1. 中文名以阶元后缀结尾（"膜翅目" -> order）
      2. 拉丁名只有一个词（"Hymenoptera" -> 至少属级以上）
      3. 默认 species

    joined: 学名是 OCR 连写形态（如 "Cryptotympanaatrata"）。
      这种情况下**不能**按"单词 -> genus"来判 —— 连写的双名法
      （属名+种加词）同样只有一个词。所以单词且连写时，
      阶元留待归一化之后再定。
    """
    z = (zh or "").strip()
    la = (latin or "").strip()
    has_binomial = bool(la and " " in la)

    # 先匹配更长的后缀（"亚科" 要优先于 "科"）
    for suf, rank in RANK_SUFFIX:
        if not z.endswith(suf):
            continue
        # 中文名很长 + 拉丁名是双名法 -> 其实是种名里带这个字
        # （如"目纹夜蛾" —— 学名是双名法）
        if rank in ("order", "family", "tribe") and len(z) > len(suf) + 3:
            if has_binomial:
                continue
        return rank

    # 拉丁名单名（没有种加词）-> 属级以上
    # 连写形态除外：切分后可能是双名法，阶元待定
    if la and " " not in la and len(la) > 3 and not joined:
        return "genus"

    return "species"


def parse_line(text):
    """
    解析单行文本，判断是否为物种条目。
    返回 None 或条目 dict。

    关键: 中文名的边界是「拉丁学名起点」，而非固定字数。
    图鉴体例为「中文名(可含·-) + 拉丁双名 + (命名人) + 图号」，
    中文名长度不固定（2~10字），必须以学名作为终止锚点。
    """
    raw = text
    text = _clean(text)
    if not text or len(text) < 3:
        return None
    if RE_SECTION.search(text) and not RE_LATIN.search(text):
        return None

    # 1) 先定位拉丁双名（学名起点）
    #    优先真双名法（属名+空白+种加词）；OCR 连写时回退到 RE_LATIN_JOINED
    joined = False
    lm = RE_LATIN.search(text)
    if lm:
        latin = f"{lm.group(1)} {lm.group(2)}"
        latin_start = lm.start()
    else:
        # 种加词与命名人姓氏连写: "Spilomela glareosaLinnaeus"
        em = RE_LATIN_EPI_AUTH.search(text)
        if em:
            latin = f"{em.group(1)} {em.group(2)}"
            latin_start = em.start()
        else:
            jm = RE_LATIN_JOINED.search(text)
            if not jm:
                return None
            # 连写形态：整段作为一个名片段返回，切分交给归一化环节
            latin = jm.group(1)
            latin_start = jm.start()
            joined = True
            #
            # 注意：`joined` 的含义是「OCR 把属名+种加词连写成了一个词」，
            # 而不是「拉丁名只有一个词」。
            #
            # 二者必须区分，否则属级条目会被误判成种。例：
            #   "黄缘胸花萤 Lampyris"  —— 属级条目（单名拉丁）
            #   "Celyphaflavipalpana"  —— 连写的双名法
            #
            # 判定顺序：
            #   1) 该词本身就是权威属名 -> 一定是属级条目，不是连写形态
            #   2) 否则看长度：属名+种加词连写至少 JOINED_MIN_LEN 个字母，
            #      短于此的单名拉丁一定是普通属名/科名
            #
            # 若不区分，detect_rank 的「单词 -> genus」判据会被 joined
            # 抑制掉，属级条目会全部混进物种表。
            if is_known_genus(latin):
                joined = False
            else:
                frag0 = re.sub(r"[^A-Za-z]", "", latin)
                if len(frag0) < JOINED_MIN_LEN:
                    joined = False

    # 1b) 校验：捕到的不能只是命名人姓氏。
    #
    #     困难在于 ",年份" 既可能是命名人的年份，也可能是学名后紧跟
    #     裸写命名人的年份:
    #       "Fabricius, 1794"            -> 姓氏 + 年份，没有学名 -> 拒绝
    #       "Spilomela glareosaLinnaeus, 1767" -> 学名 + 命名人 -> 接受
    #
    #     区分依据：片段本身"像不像一个完整的学名"。
    #     姓氏一般 3~10 字母；属名+种加词至少 8 字母且首字母大写。
    #     若片段首字母大写且足够长，就认为它是学名而非姓氏。
    after = text[latin_start + len(latin):]
    frag = re.sub(r"[^A-Za-z]", "", latin)
    looks_like_both_names = (" " in latin) and len(frag) >= 8 and latin[0].isupper()
    if re.match(r"^\s*[,，]\s*\d{4}", after) and not looks_like_both_names:
        return None
    # 连写形态：片段后紧跟 "姓氏,年份" —— 此时片段本身必须是学名，
    # 用长度区分（属名+种加词连写至少 8 字母）
    #
    # 例外：单名拉丁 + 中文名以阶元后缀结尾（"切叶蚁属 Atta"）——
    # 这类条目是目录里的属级/科级条目，必须放行，
    # 否则整条分类骨架都会丢掉。
    if " " not in latin and len(frag) < 8:
        zh_guess = re.sub(r"[^一-龥·\-]", "", text[:latin_start]).strip("·-")
        if not any(zh_guess.endswith(s) for s, _ in RANK_SUFFIX):
            return None

    # 2) 中文名 = 学名之前的全部中文/·/- 字符
    head = text[:latin_start]
    zh = re.sub(r"[^一-龥·\-]", "", head).strip("·-")
    if len(zh) < 2:
        return None
    # 中文名不能是说明性行首（"注国内所用的"这类注文）
    if RE_NOT_NAME.match(zh):
        return None

    # 3) 命名人（只在学名之后找）
    #    限定搜索区间是关键：若在全文里搜，"YemmaexilisHorvath,1905"
    #    会把学名本身当成命名人。
    tail_txt = text[latin_start + len(latin):]
    authority = None
    am = RE_AUTHORITY.search(tail_txt)
    if am:
        authority = f"{am.group(1)}, {am.group(2)}"
    else:
        ab = RE_AUTHORITY_BARE.search(tail_txt)
        if ab:
            authority = f"{ab.group(1)}, {ab.group(2)}"

    # 4) 图号: 纯数字或 123-4。排除年份 (1000-2099)
    fig_no = None
    fm = RE_FIGNO.search(text)
    if fm:
        cand = fm.group(1).replace(" ", "")
        if not (cand.isdigit() and 1000 <= int(cand) <= 2099):
            fig_no = cand

    kind = detect_rank(zh, latin, joined=joined)

    return {
        "zh": zh,
        "latin": latin,
        "authority": authority,
        "fig_no": fig_no,
        "kind": kind,
        "joined": joined,
        "raw": raw.strip(),
    }


def _is_vertical_label(d, page_w=None):
    """
    判断一个 OCR 块是不是「竖排的页边标签」。

    图鉴常在页面右侧竖排印着科名/属名标签（侧标），
    例如《北京林业昆虫图谱》右边缘的「尖胸沫蝉科 Aphrophoridae」。

    特征很好认：块很窄、很高、贴在页面右边缘。
    如果不剔除，它会被并进正文行，把中文名污染成
    「体长…淡褐色至褐尖胸沫蝉科」这种乱七八糟的东西。

    判据（任一成立即认定）：
      1. 宽度 <= 42px 而高度 >= 2.2 倍宽度 —— 典型的竖排条
      2. 块右边缘距离页面右边缘 <= 60px，且块高 >= 3 倍宽度
    """
    bx = d.get("box")
    if not (isinstance(bx, list) and bx):
        return False
    xs = [p[0] for p in bx]
    ys = [p[1] for p in bx]
    w = max(xs) - min(xs)
    h = max(ys) - min(ys)
    if w <= 0 or h <= 0:
        return False

    # 1) 窄而高
    if w <= 42 and h >= w * 2.2:
        return True
    # 2) 贴右边缘且很高
    if page_w and max(xs) >= page_w - 60 and h >= w * 3:
        return True
    return False


def drop_vertical_labels(lines, page_w=None):
    """
    剔除竖排页边标签（科名/属名侧标）。

    这些标签是分类骨架的补充信息，不是条目内容；
    留着会污染条目解析，所以整行丢弃（而不是只丢块）。
    """
    out = []
    for ln in lines:
        keep = [d for d in ln if not _is_vertical_label(d, page_w)]
        if keep:
            out.append(keep)
    return out


def split_columns(lines, page_w=None, buckets=60, min_gap_ratio=0.02):
    """
    把 OCR 行按竖直间隙拆成"栏"。

    图鉴正文常是双栏排版：左栏 x≈90-690，右栏 x≈720-1330。
    一行里同时含左右两栏的块（OCR 的行聚类按 y 对齐，
    两栏同一高度的文字会被聚到一行）。

    拆分后每栏内部再各自成行，就不会跨栏粘连。

    栏界怎么找：
      正文每行都有**行首缩进**，所以一栏的"行首 x"会紧密聚集在
      一个窄区间里（实测：左栏 84~100，右栏 711~734）。
      两个栏 -> 两个聚集簇 -> 簇之间的中点就是栏界。

      不用"最长空隙"：正文中间常有整片留白（如某栏只有几行，
      或图版占位），最长空隙往往不在栏界上，会把一栏切碎。

    返回 [[line, ...], ...]，每个元素是一栏的行列表。
    """
    if not lines:
        return []

    # 收集每个块的 x 起点
    xs = []
    for ln in lines:
        for d in ln:
            bx = d.get("box")
            if isinstance(bx, list) and bx:
                xs.append(min(p[0] for p in bx))
    if len(xs) < 4:
        return [lines]

    x_min, x_max = min(xs), max(xs)
    span = max(page_w or (x_max - x_min), 1)

    # 直方图：看 x 起点在哪几段聚集
    hist = [0] * buckets
    for x in xs:
        b = int((x - x_min) / span * buckets)
        if 0 <= b < buckets:
            hist[b] += 1

    # 找所有"空隙区间"（连续的零桶）
    gaps = []
    run_start = None
    for i in range(buckets + 1):
        empty = (i == buckets) or (hist[i] == 0)
        if empty:
            if run_start is None:
                run_start = i
        else:
            if run_start is not None:
                gaps.append((run_start, i))
                run_start = None

    min_gap = max(2, int(buckets * min_gap_ratio))
    gaps = [g for g in gaps if (g[1] - g[0]) >= min_gap]
    if not gaps:
        return [lines]

    # 栏界 = 能把块分成"两簇、且两簇都够大"的空隙中点
    total = len(xs)
    best_split, best_score = None, 0.0
    for g0, g1 in gaps:
        split_x = x_min + (g0 + g1) / 2.0 * span / buckets
        left = [x for x in xs if x < split_x]
        right = [x for x in xs if x >= split_x]
        # 两簇都要够大（至少各占 15%）
        if len(left) < total * 0.15 or len(right) < total * 0.15:
            continue
        # 分数：两簇越均衡越好，且每簇都要"紧凑"（行首聚集）
        balance = min(len(left), len(right)) / max(len(left), len(right))
        compact = min(_cluster_spread(left), _cluster_spread(right))
        score = balance * compact
        if score > best_score:
            best_score = score
            best_split = split_x

    if best_split is None:
        return [lines]

    split_x = best_split
    left, right = [], []
    for ln in lines:
        lb, rb = [], []
        for d in ln:
            bx = d.get("box")
            if not (isinstance(bx, list) and bx):
                continue
            (lb if min(p[0] for p in bx) < split_x else rb).append(d)
        if lb:
            left.append(lb)
        if rb:
            right.append(rb)

    cols = [c for c in (left, right) if c]
    return cols if len(cols) > 1 else [lines]


def _cluster_spread(values):
    """
    衡量一组 x 的"聚集紧密度"：值域越窄越紧凑，返回 0~1。
    """
    if not values:
        return 0.0
    v = sorted(values)
    spread = v[-1] - v[0]
    # 取 80% 的核心区间，抗离群
    core = v[int(len(v) * 0.1): max(int(len(v) * 0.1) + 1, int(len(v) * 0.9))]
    if len(core) < 2:
        core = v
    s = core[-1] - core[0]
    return max(0.0, 1.0 - s / 200.0)


def merge_split_zh_latin(lines, page_w=None):
    """
    把「中文名单独一行 + 学名另起一行」的版式合并回一行。

    为什么需要：
      不同出版社排版习惯不同。王家园昆虫是「中文名 学名 (命名人) 图号」
      同一行；而《北京林业昆虫图谱》等书把中文名和学名**分两行排**：

          白带尖胸沫蝉
          Aphrophora intermediaUhler,1896

      parse_line 要求中文名与学名在同一行，否则整页条目都会被丢掉。

    判据（保守，宁可漏也不错并）：
      1. 当前行整行是纯中文（2~14 字），且不含任何拉丁字母
      2. 下一行整行以拉丁学名开头（含命名人或图号）
      3. 两行在版面上相邻（y 方向有重叠或紧邻）

    返回合并后的行列表；原始 lines 不会被修改。
    """
    if not lines:
        return lines

    def text_of(ln):
        return _clean(" ".join(d.get("text") or "" for d in ln))

    def y_of(ln):
        ys = []
        for d in ln:
            bx = d.get("box")
            if isinstance(bx, list) and bx:
                ys += [p[1] for p in bx]
            elif d.get("y0") is not None:
                ys.append(d["y0"])
        return (min(ys), max(ys)) if ys else (0, 0)

    def x_span(ln):
        xs = []
        for d in ln:
            bx = d.get("box")
            if isinstance(bx, list) and bx:
                xs += [p[0] for p in bx]
        return (min(xs), max(xs)) if xs else (0, 0)

    out = []
    i = 0
    n = len(lines)
    while i < n:
        cur = lines[i]
        t = text_of(cur)
        # 当前行是纯中文名？（排除"注：…"这类说明行）
        if (t and RE_ZH_ONLY.match(t)
                and not RE_LATIN.search(t)
                and not RE_NOT_NAME.match(t)
                and i + 1 < n):
            nxt = lines[i + 1]
            nt = text_of(nxt)
            # 下一行是拉丁学名行？
            # 注意：不能只用 RE_LATIN（要求属名与种加词之间有空格）——
            # OCR 常把双名法连写成 "Aphrophoraintermedia"，
            # 这种行也要能接上中文名，所以放行 RE_LATIN_JOINED。
            has_latin = bool(RE_LATIN.search(nt) or RE_LATIN_JOINED.search(nt))
            if nt and RE_LATIN_LINE.match(nt) and has_latin:
                # 版面上必须相邻（避免跨栏误并）
                y0c, y1c = y_of(cur)
                y0n, y1n = y_of(nxt)
                adjacent = (y1n >= y0c - 4) and (y0n <= y1c + 40)
                # 同一栏：两行的 x 范围不能跨越栏界。
                # 双栏版式下，同一"行"里还塞着另一栏的内容，
                # 跨栏合并会把右栏的"分布：…"也拼进来，污染中文名。
                x0c, x1c = x_span(cur)
                x0n, x1n = x_span(nxt)
                mid = (page_w / 2.0) if page_w else None
                same_col = True
                if mid is not None:
                    same_col = ((x0c < mid) == (x0n < mid))
                if adjacent and same_col:
                    merged = list(cur) + list(nxt)
                    merged.sort(key=lambda d: d.get("x0", 0))
                    out.append(merged)
                    i += 2
                    continue
        out.append(cur)
        i += 1
    return out


def parse_page_lines(lines, merge_split=True, page_w=None, split_cols=True):
    """
    从分行结果中抽取所有条目。
    lines: [["片段1","片段2",...], ...]
    page_w: 页面宽度（用于识别竖排页边标签与栏界）
    返回: [entry, ...]
    """
    # 先剔除竖排页边标签（科名/属名侧标），否则会污染中文名
    if page_w:
        lines = drop_vertical_labels(lines, page_w)

    # 双栏版式：先把左右栏拆开，各自成行，
    # 避免右栏的"分布：…"混进左栏的条目行
    if split_cols:
        cols = split_columns(lines, page_w)
        flat = []
        for col in cols:
            flat.extend(col)
        lines = flat

    if merge_split:
        lines = merge_split_zh_latin(lines, page_w)

    entries = []
    for ln in lines:
        joined = _clean(" ".join(d.get("text") or "" for d in ln))
        if not joined:
            continue
        e = parse_line(joined)
        if e:
            if not e["fig_no"]:
                for d in ln:
                    t = (d.get("text") or "").strip()
                    if re.fullmatch(r"\d{1,4}", t):
                        e["fig_no"] = t
                        break
            entries.append(e)
    return entries


def split_name_and_fig(text):
    """把一行拆成 (名称部分, 图号) —— 用于图版图注。"""
    text = _clean(text)
    m = RE_FIGNO.search(text)
    if m and m.group(1):
        head = text[:m.start()].strip(" .·")
        return head, m.group(1).replace(" ", "")
    return text, None


if __name__ == "__main__":
    samples = [
        "大灰优食蚜蝇Eupeodes corollae（Fabricius,1794)..",
        "新月斑优食蚜蝇Eupeodes luniger(Meigen,1822).…",
        "短腹管蚜蝇Eristalis arbustorum（Linnaeus，1758)...",
        "尾蜂眼蝇Thecophora sp...",
        "丽真蝇Eupyrgota sp...",
        ".215",
        "红繁真蝇Eupyrgota rufosetosa Chen,1947...",
    ]
    for s in samples:
        e = parse_line(s)
        if e:
            print(f"[{e['kind']:7}] {e['zh']:16} | {e['latin']:28} | {e['authority'] or '-':24} | 图 {e['fig_no'] or '-'}")
        else:
            print(f"[   skip ] {s}")
