"""
博物学家 · 图鉴索引页解析器
===========================
从图鉴的"目录/索引页"提取权威的物种清单。

为什么需要
----------
正文页的物种标题行很不稳定：
  - OCR 常把大字号中文名读漏字（"华北蝼蛄" -> "华北"）
  - 连写的拉丁名需要猜切分点
  - 中文名有时是简称（"银川油葫芦"）

而**索引页**是图鉴里最规整的部分 —— 每行一个种：
    白皮松长足大蚜 Cinara bungeanae                39
    居松长足大蚜 Cinara pinihabitans              39
    柏长足大蚜   Cinara tujafilina                40
    油松长大蚜   Enlachnus pinitabulaeformis      40

右边的数字是**图号**（对应图版上的照片编号）。

索引页同时给出三样东西：
    1. 权威中文名（不受正文 OCR 漏字影响）
    2. 规范双名法（空格位置正确，不需要猜切分点）
    3. 图号 -> 物种的映射（把图版上的照片挂到物种上）

版式适配
--------
不同图鉴的索引页排布不同，本模块用"行"作为基本单位，
对每一行做宽松匹配：
    [中文名] [拉丁学名] ([命名人]) [图号]

图号列的识别：位于行内**最右侧**的纯数字块。
"""
import re


# 中文名：允许汉字、·、连字符
RE_ZH = re.compile(r"^([\u4e00-\u9fa5·\-]{2,14})")

# 拉丁双名：属名(大写开头) + 空白 + 种加词(小写)
#
# 注意属名中间可能夹着大写字母（OCR 对 "SomeSpecies" 这类
# 双词合并的属名会保留第二个大写），所以属名段用
# [A-Z][A-Za-z]* 而不是 [A-Z][a-z]+。
RE_BINOMIAL = re.compile(
    r"(?<![A-Za-z])([A-Z][A-Za-z]{2,19})\s+([a-z]{2,24})(?![a-z])")

# 连写双名（OCR 吞了空格）
RE_BINOMIAL_JOINED = re.compile(
    r"(?<![A-Za-z])([A-Z][a-z]{3,20})(?=[A-Z][a-z]|[,，;；。()（）\d\s]|$)")

# 命名人（括号或裸写）
RE_AUTHORITY = re.compile(
    r"[（(]\s*([A-Z][A-Za-z\-']+(?:\s*(?:&|et\s+al\.?|和|、)\s*[A-Z]?[A-Za-z\-']*)?)"
    r"\s*[,，]?\s*(\d{4}[a-z]?)\s*[）)]")
RE_AUTHORITY_BARE = re.compile(
    r"(?<![A-Za-z])([A-Z][A-Za-z\-']{2,20})\s*[,，]\s*(\d{4}[a-z]?)(?![0-9])")

# 纯图号（可带 "图" 前缀）
RE_FIGNO = re.compile(r"^(?:图\s*)?(\d{1,4})$")


def _clean(t):
    t = (t or "").replace("\u00b7", "·")
    t = re.sub(r"[.。\u2026]{2,}$", "", t)
    return t.strip(" \t.,;:·|-")


def parse_index_line(text):
    """
    解析索引页的一行。

    返回 None 或 {
        "zh": 中文名,
        "latin": "属名 种加词",
        "authority": "命名人, 年份",
        "fig_no": "图号",
        "raw": 原始行
    }
    """
    raw = text
    text = _clean(text)
    if not text or len(text) < 4:
        return None

    # 1) 找拉丁双名
    lm = RE_BINOMIAL.search(text)
    if lm:
        # "Fabricius, 1794" 会被误当成 "属名 + 种加词"（Fabricius 是姓氏）。
        # 判据：双名之后紧跟 ", 年份" -> 这是命名人，不是学名。
        after = text[lm.end():]
        if re.match(r"^\s*[,，]\s*\d{4}", after) and " " not in text[lm.end():][:20]:
            # 后面只有年份，没有第二个词 -> 整个片段是姓氏
            lm = None
        else:
            latin = f"{lm.group(1)} {lm.group(2)}"
            latin_start = lm.start()
            latin_end = lm.end()
    if lm is None:
        jm = RE_BINOMIAL_JOINED.search(text)
        if not jm:
            return None
        latin = jm.group(1)
        latin_start = jm.start()
        latin_end = jm.end()

    frag = re.sub(r"[^A-Za-z]", "", latin)
    # 太短的片段多半是命名人姓氏，不是学名
    if len(frag) < 6:
        return None

    # 2) 中文名 = 学名之前的汉字部分
    head = text[:latin_start]
    zh = re.sub(r"[^一-龥·\-]", "", head).strip("·-")
    if len(zh) < 2:
        return None

    # 3) 命名人（学名之后）
    tail_txt = text[latin_end:]
    authority = None
    am = RE_AUTHORITY.search(tail_txt)
    if am:
        authority = f"{am.group(1)}, {am.group(2)}"
    else:
        ab = RE_AUTHORITY_BARE.search(tail_txt)
        if ab:
            authority = f"{ab.group(1)}, {ab.group(2)}"

    # 4) 图号：优先取**最右侧**的纯数字块
    fig_no = None
    for m in RE_FIGNO.finditer(text):
        cand = m.group(1)
        if cand.isdigit() and not (1000 <= int(cand) <= 2099):
            fig_no = cand  # 后找到的更靠右，覆盖前面的

    return {
        "zh": zh,
        "latin": latin,
        "authority": authority,
        "fig_no": fig_no,
        "raw": raw.strip(),
    }


def parse_index_fragments(frags):
    """
    解析索引页的一行（按 OCR 文本框切分的片段）。

    索引页的典型结构（OCR 框是分开来的）：
        [中文名+学名            ] [  39  ]
        x=370                  x=1440

    图号在**最右侧**的独立框里，所以不能只靠正则去正文里找数字
    （学名里的数字、中文名后的序号都会误伤）。

    做法：
      1. 找出**最靠右的纯数字片段** -> 图号
      2. 其余片段按顺序拼起来解析中文名/学名/命名人

    frags: [{"text":..., "x0":..., "x1":..., "cy":...}, ...]
    返回 None 或条目 dict
    """
    frags = [f for f in frags if (f.get("text") or "").strip()]
    if not frags:
        return None
    frags = sorted(frags, key=lambda f: f.get("x0", 0))

    # 1) 图号：最靠右的纯数字片段
    fig_no = None
    num_frags = []
    for f in frags:
        t = _clean(f["text"])
        m = RE_FIGNO.match(t)
        if m:
            cand = m.group(1)
            if cand.isdigit() and not (1000 <= int(cand) <= 2099):
                num_frags.append((f, cand))
    if num_frags:
        # 取 x0 最大的
        num_frags.sort(key=lambda p: p[0].get("x0", 0))
        fig_no = num_frags[-1][1]
        # 把图号片段从正文里剔除
        keep = [f for f in frags if f is not num_frags[-1][0]]
    else:
        keep = frags

    text = _clean(" ".join(f["text"] for f in keep))
    if not text:
        return None

    e = parse_index_line(text)
    if not e:
        return None
    e["fig_no"] = fig_no or e.get("fig_no")
    e["raw"] = text
    return e


def parse_index_lines(lines):
    """
    从 OCR 行序列中抽取索引条目。

    lines: [["片段1","片段2",...], ...]  (cluster_lines 的输出)
    返回: [entry, ...]
    """
    out = []
    for ln in lines:
        e = parse_index_fragments(ln)
        if e:
            out.append(e)
    return out


def merge_index_entries(entries):
    """
    合并索引页里被拆开的条目。

    典型情况：一行只 OCR 到 "白皮松长足大蚜"（中文名），
    下一行才是 "Cinara bungeanae   39"。两行合起来才是一个条目。

    规则：
      - 前一行有中文名但没学名 -> 与后一行合并
      - 后一行只有学名+图号（没中文名） -> 与前一行合并
    """
    out = []
    i = 0
    n = len(entries)
    while i < n:
        e = entries[i]
        # 有学名没中文名 -> 往前找纯中文名的条目
        if e["zh"] == "" and out:
            prev = out[-1]
            if prev.get("latin") in (None, "") or prev.get("zh"):
                merged = dict(e)
                merged["zh"] = prev.get("zh") or ""
                merged["raw"] = (prev.get("raw", "") + " " + e.get("raw", "")).strip()
                # 图号优先保留后一个（图号列在右侧，靠后更准）
                out[-1] = merged
                i += 1
                continue
        out.append(e)
        i += 1
    return out


if __name__ == "__main__":
    samples = [
        "白皮松长足大蚜 Cinarabungeanae 39",
        "居松长足大蚜 Cinara pinihabitans 39",
        "柏长足大蚜 Cinara tujafilina (del Guercio, 1909) 40",
        "短星翅蝗 Calliptamus abbreviatus Ikonnikov, 1913 10",
        "锤胁蝽 Yemmaexilis Horvath, 1905",
        "1.弹尾目 Collembola",
        "目录",
    ]
    for s in samples:
        e = parse_index_line(s)
        if e:
            print(f"  ✓ zh={e['zh']:16} latin={e['latin']:28} "
                  f"auth={e['authority'] or '-':22} fig={e['fig_no'] or '-'}")
        else:
            print(f"  ✗ {s}")
