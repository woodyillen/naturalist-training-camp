# -*- coding: utf-8 -*-
"""测试描述清洗 v2"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding='utf-8')
import char_extract as CE

cases = [
    # 应 DROP
    ("白点冠脊菱蜡蝉Oecleopsissp. 21五胸脊菱蜡蝉Pentastiridiussp... 22", False),
    ("蓼钉毛蚜爪哇亚种CapitophorushippophaesjavanicusHillRisLambers，1953 50", False),
    ("淡绿刺鞘牙甲Berosus（Enoplurus)sp. 106", False),
    ("长隆小毛瓢虫Scymnus（Scymnus)folchiniCanepari，1979 154黑背毛瓢虫Scymnus（Neopullus）babaiSasaji,1971.", False),
    ("12.双翅目Diptera", False),
    ("连斑纹蜂Bombyliussp.. 212", False),
    ("分布：北京、陕西、甘肃", False),
    ("成虫（2014.IX.10；圆叶牵牛）", False),
    # 应 KEEP
    ("体长雄14.3～20.0毫米，雌22.7～32.0毫米；体褐色或暗褐色，前胸背板侧隆线及前翅臀域具黄褐色纵条纹", True),
    ("触角11节，呈棒状；复眼肾形，具细毛；上颚内缘具齿突2枚", True),
    ("头部宽大，具明显头梁；头顶平，额区略凹", True),
    ("前胸背板横宽，侧角尖锐；小盾片三角形；鞘翅肩部隆起，基部略窄", True),
    ("腹部腹板黑色，末端具短尾器", True),
]
ok = True
for text, want in cases:
    got = bool(CE.clean_description(text))
    mark = "OK " if got == want else "BAD"
    if got != want:
        ok = False
    print('%s want=%-5s got=%-5s  %s' % (mark, want, got, text[:56]))
print()
print('ALL PASS' if ok else 'SOME FAILED')
