"""
博物学家 · 学名人工校订表
=========================
存放需要人工判断的物种学名修正（OCR 连写、缺空格、属级误记为种级、
中文名被注释文字污染等）。

每条记录：
    id      -> 数据库 taxa.id
    latin   -> 正确的学名（None 表示不改）
    zh      -> 正确的中文名（None 表示不改）
    rank    -> 正确的阶元（None 表示不改）
    action  -> 'fix'（修正）| 'genus'（改为属级）| 'delete'（删除，非物种条目）

分类来源：
  A. 属名不在库里的真实双名法      -> fix
  B. 本就只有属名、无种加词        -> genus
  C. 书名/作者名/正文碎片误当物种   -> delete
  D. 中文名被"注..."等注释文字污染  -> fix（顺带清理中文名）
"""

# ---------------------------------------------------------------------------
# A/B/C/D 类逐条校订
# ---------------------------------------------------------------------------
CURATED = {
    # ---- A: 真实双名法，OCR 把属名和种加词连写了 ----
    38:   {"latin": "Acrida cinerea", "zh": "中华蚱蜢"},
    53:   {"latin": "Xya japonica", "zh": "日本蚤"},
    55:   {"latin": "Ducetia japonica", "zh": "日本条"},
    103:  {"latin": "Diostrombus politus", "zh": "红袖蜡蝉"},
    105:  {"latin": "Vekunta nigrolineata", "zh": "黑带寡室袖蜡蝉"},
    110:  {"latin": "Raivunata patruelis", "zh": "伯瑞象蜡蝉"},
    112:  {"latin": "Eurycania clara", "zh": "透翅疏广蜡蝉"},
    122:  {"latin": "Scaphoideus festivus", "zh": "横带叶蝉"},
    230:  {"latin": "Trialeurodes vaporariorum", "zh": "温室白粉虱"},
    333:  {"latin": "Stephanitis nashi", "zh": "梨冠网蝽"},
    381:  {"latin": "Adomerus rotundus", "zh": "圆阿土蝽"},
    387:  {"latin": "Erthesina fullo", "zh": "麻皮蝽"},
    445:  {"latin": "Hydaticus grammicus", "zh": "宽缝斑龙虱"},
    488:  {"latin": "Dolichus halensis", "zh": "步甲"},
    547:  {"latin": "Adoretus puberulus", "zh": "茸喙丽金龟"},
    551:  {"latin": "Gametis jucunda", "zh": "小青花金龟"},
    555:  {"latin": "Eucinetus haemorrhoidalis", "zh": "红端扁股花甲"},
    557:  {"latin": "Scirtes japonicus", "zh": "日本沼甲"},
    605:  {"latin": "Opilio fenestratus", "zh": "窗奥郭公虫"},
    743:  {"latin": "Oberea inclusa", "zh": "舟山筒天牛"},
    764:  {"latin": "Crioceris quatuordecimpunctata", "zh": "十四点负泥虫"},
    831:  {"latin": "Tomapoderus ruficollis", "zh": "榆锐卷象"},
    839:  {"latin": "Tomicus piniperda", "zh": "纵坑切梢小蠹"},
    916:  {"latin": "Episyrphus balteatus", "zh": "黑带食蚜蝇"},
    967:  {"latin": "Gymnosoma rotundatum", "zh": "普通膜腹寄蝇"},
    998:  {"latin": "Swammerdamia pyrella", "zh": "淡褐小巢蛾"},
    1060: {"latin": "Ethmiopsis prosectrix", "zh": "异脉筛麦蛾"},
    1119: {"latin": "Gynnidomorpha permixtana", "zh": "河北狭纹卷蛾"},
    1189: {"latin": "Arippara indicator", "zh": "盐肤木黑条"},
    1283: {"latin": "Ecpyrrhorrhoe rubiginalis", "zh": "红纹细突野螟"},
    1292: {"latin": "Haritalodes derogata", "zh": "棉褐环野螟"},
    1305: {"latin": "Nacoleia commixta", "zh": "黑点蚀叶野螟"},
    1398: {"latin": "Ampelophaga rubiginosa", "zh": "葡萄天蛾"},
    1418: {"latin": "Ligdia sinica", "zh": "中华尺蛾"},
    1426: {"latin": "Erastria perlutea", "zh": "黄双线尺蛾"},
    1433: {"latin": "Narraga fasciolaria", "zh": "灰蝶尺蛾"},
    1438: {"latin": "Calicha novaria", "zh": "金盅尺蛾"},
    1495: {"latin": "Timandra recompta", "zh": "紫条尺蛾"},
    1531: {"latin": "Rosama ornata", "zh": "锈玫舟蛾"},
    1573: {"latin": "Epatolmis caesarea", "zh": "黄臀灯蛾"},
    1584: {"latin": "Amata emma", "zh": "广鹿蛾"},
    1637: {"latin": "Dysgonia mandshuriana", "zh": "东北巾夜蛾"},
    1639: {"latin": "Thyas juno", "zh": "庸肖毛翅夜蛾"},
    1654: {"latin": "Anadevidia hebetata", "zh": "瓜夜蛾"},
    1670: {"latin": "Brevipecten consanguis", "zh": "胞短栉夜蛾"},
    1697: {"latin": "Eucartia virgo", "zh": "麟角希夜蛾"},
    1725: {"latin": "Chasminodes albonitens", "zh": "白夜蛾"},
    1770: {"latin": "Sericinus montela", "zh": "丝带凤蝶"},
    1775: {"latin": "Pieris rapae", "zh": "菜粉蝶"},
    1798: {"latin": "Zombrus bicolor", "zh": "两色刺足茧蜂"},
    1824: {"latin": "Vulgichneumon leucaniae", "zh": "黏虫白星姬蜂"},
    1834: {"latin": "Anastatus orientalis", "zh": "东方平腹小蜂"},
    1846: {"latin": "Roptrocerus cryphalus", "zh": "梢小蠹长尾金小蜂"},
    1854: {"latin": "Euplectrus medanensis", "zh": "玫登长距姬小蜂"},
    1863: {"latin": "Pristocera formosana", "zh": "台湾锉角肿腿蜂"},
    1867: {"latin": "Technomyrmex brunneus", "zh": "褐狡臭蚁"},
    1869: {"latin": "Crematogaster matsumurai", "zh": "玛氏举腹蚁"},
    1898: {"latin": "Philanthus coronatus", "zh": "皇冠大头泥蜂"},
    1961: {"latin": "Sivaloka damnosus", "zh": "隆缘蝽"},
    1969: {"latin": "Erythroneura sudra", "zh": None},
    2164: {"latin": "Naphiellus irroratus", "zh": None},
    2180: {"latin": "Legnotus breviguttulus", "zh": "短点边土蝽"},
    2305: {"latin": "Oxycetonia jucunda", "zh": None},
    2540: {"latin": "Rhynchaena alni", "zh": None},
    2554: {"latin": "Dasineura datifolia", "zh": "枣叶瘦蚊"},
    2643: {"latin": "Tischeria gaunacella", "zh": None},
    2679: {"latin": "Cuscuta japonica", "zh": None},
    2998: {"latin": "Yinchiea zaohui", "zh": "枣灰银尺蛾"},
    3092: {"latin": "Ophiusa mimula", "zh": None},
    3114: {"latin": "Molybdonycta omorii", "zh": None},
    3266: {"latin": "Eucera sociabilis", "zh": "长须蜂"},
    1477: {"latin": "Eilicrinia wehrli", "zh": "耳斑蟠尺蛾"},

    # ---- B: 只有属名、没有种加词 -> 应记为属级 ----
    449:  {"rank": "genus", "latin": "Enochrus", "zh": "苍白牙甲属"},
    500:  {"rank": "genus", "latin": "Aleochara", "zh": "前角隐翅虫属"},
    635:  {"rank": "genus", "latin": "Glischrochilus", "zh": "露尾甲属"},
    661:  {"rank": "genus", "latin": "Stethorus", "zh": "食螨瓢虫属"},
    2242: {"rank": "genus", "latin": "Batracomorphus", "zh": "突叶蝉属"},
    2692: {"rank": "genus", "latin": "Telphusa", "zh": "麦蛾属"},
    2784: {"rank": "genus", "latin": "Stericta", "zh": "丛螟属"},
    2941: {"rank": "genus", "latin": "Deilephila", "zh": "天蛾属"},
    3168: {"rank": "genus", "latin": "Satyrium", "zh": "灰蝶属"},
    3219: {"rank": "genus", "latin": "Quadrastichus", "zh": "小蜂属"},
    3270: {"rank": "genus", "latin": "Cybister", "zh": "龙虱属"},

    # ---- C: 非物种条目（书名/作者名/正文碎片），直接删除 ----
    2:    {"action": "delete"},
    1985: {"action": "delete"},
    3123: {"action": "delete"},
    3264: {"action": "delete"},
}

# ---------------------------------------------------------------------------
# F 类：编者按里提到的"别名/误用名"，不是独立物种条目
# ---------------------------------------------------------------------------
# 经原书 OCR 逐页核对（work/ocr_batch2.log），这 18 条在书中都出现在
# 编者按（"注：…"）里，是被提及的别名或误用名，没有独立的正式条目：
#     "注：过去用名Erythroneura sudra（Distant，1908)…"
#     "注：国内多用学名AphiscitricolavanderGoot，1912，这是一个误用…"
#     "注：不少文献把属名错拼为Grapholitha。"
#     "注：国内用名NomadaversicolorSmith，1854；其实此种作为新种发表时…"
# 保留它们会让物种列表里出现一堆"注X"假条目，故删除；
# 其中 #2164 的正式条目是"宽地长蝽"（OCR 已确认），只补名不删。
#
# action: 'delete' 删除 | {'zh': ...} 只补中文名
NOTE_ONLY_TAXA = {
    1969: {"action": "delete"},
    2023: {"action": "delete"},
    2028: {"action": "delete"},
    2164: {"zh": "宽地长蝽"},
    2216: {"action": "delete"},
    2243: {"action": "delete"},
    2305: {"action": "delete"},
    2397: {"action": "delete"},
    2540: {"action": "delete"},
    2609: {"action": "delete"},
    2643: {"action": "delete"},
    2767: {"action": "delete"},
    2990: {"action": "delete"},
    3092: {"action": "delete"},
    3114: {"action": "delete"},
    3149: {"action": "delete"},
    3177: {"action": "delete"},
    3262: {"action": "delete"},
}

# 图鉴正文的编者按与紧跟其后的中文名被 OCR 连成了一串，例如
#     图注原文: "注：与甘泉地细甲"
#     入库中文名: "注与甘泉地细甲"
# 真实中文名 = 去掉注释段之后的部分。
#
# 判定依据（人工核对）：
#   1. 同属其它种的中文名骨架（如 Dichillus -> "…地细甲"）
#   2. 中文名的类群词尾（甲/蛾/蚜/蜡蝉/…）
#   3. 图注原文中 "注：" 之后紧接的词
#
# None 表示该条中文名整段都是注释，没有可用真名 -> 留空待人工
ZH_NOTE_FIXES = {
    1955: "丽象蜡蝉",
    1969: None,          # 注过去用名（整段注释）
    2023: None,          # 注国内多用学名（整段注释）
    2024: "中国槐蚜",
    2028: None,          # 注国内曾用名（整段注释）
    2079: "真棉阔柄跳小蜂",
    2164: None,          # 注有时用学名（整段注释）
    2203: "中华东蚁岭",
    2216: None,          # 注有些文献认为是（整段注释）
    2228: "齿缘龙虱",
    2231: "吉尔沟背牙甲",
    2243: None,          # 注国内学名多用（整段注释）
    2247: "边圆步甲",
    2299: "华阿鳃金龟",
    2305: None,          # 注国内多用学名（整段注释）
    2397: None,          # 注现在国外有用（整段注释）
    2417: "杨氏姬花蚤",
    2423: "中华垫甲",
    2426: "甘泉地细甲",
    2435: "光滑栉甲",
    2526: "多毛小蠹",
    2540: None,          # 注过去用名（整段注释）
    2609: None,          # 注国内记录时用的学名为（整段注释）
    2643: None,          # 注国内不少文献用学名（整段注释）
    2711: "双齿绿刺蛾",
    2731: "桃褐卷蛾",
    2767: None,          # 注不少文献把属名错拼为（整段注释）
    2971: "梨尺",
    2990: None,          # 注国内多用名（整段注释）
    3006: "长眉眼尺蛾",
    3047: "戟盗毒蛾",
    3092: None,          # 注产于山东青岛的（整段注释）
    3114: None,          # 注前翅的黑纹…本种也有用名（整段注释）
    3149: None,          # 注学名也有用（整段注释）
    3177: None,          # 注我国上述省市柳叶上叶蜂的用名有（整段注释）
    3207: "绵阔柄跳小蜂",
    3243: "马蜂科",
    3262: None,          # 注国内用名（整段注释）
}

