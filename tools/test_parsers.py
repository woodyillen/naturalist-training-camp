"""
博物学家 · 解析器回归测试
=========================
锁定 OCR 解析的关键行为。这些用例都来自真实图鉴页面的真实失败。

背景
----
OCR 会以各种方式破坏拉丁学名，而错误的属名会污染整条链路
（属关系 -> 干扰项 -> 检索）。所以每个修复都必须有测试兜住。

运行:
    python tools/test_parsers.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import parse_entries as PE
import parse_description as PD
import name_match as NM

PASS, FAIL = 0, 0


def eq(label, got, want):
    global PASS, FAIL
    if got == want:
        PASS += 1
        print(f"  ✓ {label}")
    else:
        FAIL += 1
        print(f"  ✗ {label}\n      得到: {got!r}\n      期望: {want!r}")


def truthy(label, got):
    global PASS, FAIL
    if got:
        PASS += 1
        print(f"  ✓ {label}")
    else:
        FAIL += 1
        print(f"  ✗ {label}  (得到 {got!r})")


def test_entry_parsing():
    print("\n【条目解析】")
    cases = [
        # (输入, 期望中文名, 期望学名, 期望命名人)
        ("淡胸藜龟甲CassidapallidicollisBoheman，1856",
         "淡胸藜龟甲", "Cassidapallidicollis", "Boheman, 1856"),
        ("大灰优食蚜蝇Eupeodes corollae（Fabricius,1794)..",
         "大灰优食蚜蝇", "Eupeodes corollae", "Fabricius, 1794"),
        # 连写名不能被按长度乱切（曾把 Cinarabungeanae 切成 Cinarabungea+nae）
        ("白皮松长足大蚜CinarabungeanaeZhangetZhang，1993",
         "白皮松长足大蚜", "Cinarabungeanae", "ZhangetZhang, 1993"),
        ("锤胁蝽YemmaexilisHorvath，1905.",
         "锤胁蝽", "Yemmaexilis", "Horvath, 1905"),
        # 空格落在种加词内部
        ("花胫绿纹蝗Aiolopustamu lus（Fabricius,1798)",
         "花胫绿纹蝗", "Aiolopustamu lus", "Fabricius, 1798"),
        # 种加词与命名人连写
        ("星天蛾Spilomela glareosaLinnaeus,1767",
         "星天蛾", "Spilomela glareosa", "Linnaeus, 1767"),
        ("黄纹野.Pyraustaaurata（Scopoli,1763)",
         "黄纹野", "Pyraustaaurata", "Scopoli, 1763"),
    ]
    for text, zh, latin, auth in cases:
        e = PE.parse_line(text)
        if not e:
            eq(text[:20], None, f"应解析出 {latin}")
            continue
        eq(f"{text[:16]} 中文名", e["zh"], zh)
        eq(f"{text[:16]} 学名", e["latin"], latin)
        eq(f"{text[:16]} 命名人", e["authority"], auth)


def test_rejections():
    print("\n【应拒绝的行】")
    for text in ["Fabricius, 1794", "形态特征", "分布：北京、陕西"]:
        eq(f"拒绝 {text[:12]}", PE.parse_line(text), None)


def test_latin_normalization():
    print("\n【学名归一】")
    kg = {"Aiolopus", "Calliptamus", "Oedaleus"}
    cases = [
        ("Aiolopustamu lus", "Aiolopus tamulus"),
        ("Aiolopustamulus", "Aiolopus tamulus"),
        ("Calliptamusabbrevia tus", "Calliptamus abbreviatus"),
        ("Oedaleusinferna lis", "Oedaleus infernalis"),
    ]
    for raw, want in cases:
        import process_book as PB
        eq(f"{raw} -> {want}", PB.normalize_latin(raw, kg), want)


def test_name_matching():
    print("\n【跨书物种匹配】")
    eq("归一化去空格",
       NM.normalize_latin("  Psilogramma  increta "), "psilogramma increta")
    eq("去重音",
       NM.normalize_latin("Müller"), "muller")
    eq("中文名归一",
       NM.normalize_zh("某某蛾（1）"), "某某蛾")
    eq("命名人归一",
       NM.normalize_authority("（Staudinger, 1892）"), ("staudinger", "1892"))
    eq("双名切分",
       NM.split_binomial("Psilogramma increta"), ("psilogramma", "increta"))
    eq("种加词近似 1.0",
       round(NM.epithet_similarity("increta", "increta"), 2), 1.0)
    eq("种加词近似(单字错)",
       round(NM.epithet_similarity("increta", "incrata"), 2), 0.86)
    truthy("长度差过大时相似度降低",
           NM.epithet_similarity("increta", "incretaaaaaaaaaaaaaaaaaaaaa") < 0.7)


def test_description_parsing():
    print("\n【描述解析】")
    desc = ("体长雄14.3～20.0毫米，雌22.7～32.0毫米；体褐色或暗褐色，"
            "有时前胸背板侧隆线及前翅臀域具黄褐色纵条纹，前翅具黑褐色斑点；"
            "前翅较短，不达或仅达后足腿节顶端，后翅基部无红色。"
            "取食禾草、豆类、萝卜、白菜等；北京7～10月可见成虫。")
    r = PD.parse_description_block([desc])
    eq("体长解析", r["body_length"], "14.3～20.0毫米")
    eq("雌性体长", r["body_length_female"], "22.7～32.0毫米")
    truthy("切出特征", len(r["characters"]) >= 3)
    texts = [c["text"] for c in r["characters"]]
    truthy("排除取食句", not any("取食" in t for t in texts))
    truthy("排除出现期句", not any("可见成虫" in t for t in texts))
    truthy("保留形态句", any("前翅较短" in t for t in texts))
    # 身体部位判定
    parts = {c["body_part"] for c in r["characters"]}
    truthy("识别出翅部位", "翅" in parts)


def test_description_labels():
    print("\n【描述分段】")
    paras = [
        "体长雄14.3～20.0毫米，雌22.7～32.0毫米；体褐色或暗褐色。",
        "分布：北京、陕西、甘肃、内蒙古、东北、河北、山西、山东。",
        "成虫（2014.IX.10；圆叶牵牛，2014.V11.29）",
    ]
    r = PD.parse_description_block(paras)
    truthy("识别分布段", r["distribution"].startswith("北京"))
    truthy("识别采集记录", "2014" in r["specimens"])
    eq("标签序列", r["labels"], ["description", "distribution", "specimens"])


def test_index_parsing():
    """索引页（目录）解析 —— 提供权威中文名与图号"""
    print("\n【索引页解析】")
    import parse_index as PI

    # 索引页的一行：OCR 会把图号切成一个独立的框（最右侧）
    def frag(text, x0, x1):
        return {"text": text, "x0": x0, "x1": x1, "cy": 100}

    lines = [[
        frag("白皮松长足大蚜 Cinara bungeanae", 300, 700),
        frag("39", 1400, 1450),
    ]]
    e = PI.parse_index_lines(lines)[0]
    eq("索引中文名", e["zh"], "白皮松长足大蚜")
    eq("索引图号", e["fig_no"], "39")
    truthy("索引拉丁名", "Cinar" in e["latin"])

    # 规范双名法（空格正确）
    lines = [[frag("柏长足大蚜 Cinara tujafilina (del Guercio, 1909) 40", 300, 1200)]]
    e = PI.parse_index_lines(lines)[0]
    eq("索引双名法", e["latin"], "Cinara tujafilina")
    truthy("索引命名人", e["authority"] and "1909" in e["authority"])

    # 目级条目（无种加词）不应被当成物种
    lines = [[frag("1.弹尾目 Collembola", 290, 700)]]
    r = PI.parse_index_lines(lines)
    truthy("目级条目被识别为属级或跳过", len(r) <= 1)

    # 图号不该把年份当图号
    lines = [[frag("某某蛾 SomeSpecies abies Linnaeus, 1758", 300, 900)]]
    e = PI.parse_index_lines(lines)[0]
    truthy("年份不当图号", e["fig_no"] != "1758")

    # 没有拉丁名的行不应被解析
    lines = [[frag("目录", 1300, 1400)]]
    eq("无学名行跳过", len(PI.parse_index_lines(lines)), 0)


def test_plate_captions():
    """图版图注抽取 —— 把照片挂到物种的关键"""
    print("\n【图注抽取】")
    import process_book as PB
    from PIL import Image

    # 造一张 2x2 的"图版"，每格下方放一个图注
    W, H = 400, 400
    img = Image.new("RGB", (W, H), (255, 255, 255))
    items = [
        {"text": "10", "x0": 90, "x1": 110, "cy": 195, "x1b": 110},
        {"text": "11", "x0": 290, "x1": 310, "cy": 195, "x1b": 310},
        {"text": "12", "x0": 90, "x1": 110, "cy": 395, "x1b": 110},
        {"text": "13", "x0": 290, "x1": 310, "cy": 395, "x1b": 310},
    ]
    cells = [
        (0, None, [0.0, 0.0, 0.5, 0.5]),
        (1, None, [0.5, 0.0, 0.5, 0.5]),
        (2, None, [0.0, 0.5, 0.5, 0.5]),
        (3, None, [0.5, 0.5, 0.5, 0.5]),
    ]
    caps = PB.extract_plate_captions(items, cells, img)
    got = dict((c[0], c[1]) for c in caps)
    truthy("抽出 4 个图注", len(got) == 4)
    eq("格0图注", got.get(0), "10")
    eq("格1图注", got.get(1), "11")
    eq("格2图注", got.get(2), "12")
    eq("格3图注", got.get(3), "13")


def main():
    print("=" * 56)
    print("解析器回归测试")
    print("=" * 56)
    test_entry_parsing()
    test_rejections()
    test_latin_normalization()
    test_name_matching()
    test_description_parsing()
    test_description_labels()
    test_index_parsing()
    test_plate_captions()
    print("\n" + "=" * 56)
    print(f"通过 {PASS} 项，失败 {FAIL} 项")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
