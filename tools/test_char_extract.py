# -*- coding: utf-8 -*-
"""测试特征增强抽取质量"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding='utf-8')
import char_extract as CE

samples = [
    "体长雄14.3～20.0毫米，雌22.7～32.0毫米；体褐色或暗褐色，有时前胸背板侧隆线及前翅臀域具黄褐色纵条纹，前翅具黑褐色斑点，后翅腿上侧具3个黑色横斑",
    "触角11节，呈棒状，第三节最长；复眼肾形，具细毛；上颚内缘具齿突2枚；前胸背板近方形，侧缘具角突1对；鞘翅光亮，各鞘翅具纵刻点5行；足跗节3节，后足第一跗节延长",
    "头部宽大，具明显头梁；头顶平，额区略凹；前胸背板横宽，侧角尖锐；小盾片三角形；鞘翅肩部隆起，基部略窄；腹部腹板黑色，末端具短尾器",
    "分布：北京、陕西、甘肃、内蒙古；成虫（2014.IX.10；圆叶牵牛）",
]

for s in samples:
    print("原文:", s[:70], "…")
    for f in CE.extract_from_description(s):
        print("   [%-6s|%-8s|w%d|m%d] %s%s" % (
            f["body_part"], f["polarity"], f["weight"], f["measurable"],
            f["text"], ("  <<%s>>" % f["measurement"]) if f["measurement"] else ""))
    print()
