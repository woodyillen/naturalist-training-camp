# -*- coding: utf-8 -*-
"""测试阶元识别"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding='utf-8')
import parse_entries as PE

cases = [
    ("弹尾目 Collembola", "order"),
    ("膜翅目 Hymenoptera", "order"),
    ("鞘翅目 Coleoptera", "order"),
    ("螳螂科 Mantidae", "family"),
    ("飘甲亚科 Coccinellinae", "family"),
    ("眼天牛族 Cerambycini", "tribe"),
    ("萤科 Lampyridae", "family"),
    ("切叶蚁属 Atta", "genus"),
    # 这些是真正的种，即使名字里带"目"/"科"字
    ("目纹夜蛾 Eudocima phalonia", "species"),
    ("黄缘胸花萤 Lampyris", "genus"),
    ("碧伟蜓 Anax parthenope julis", "species"),
    ("白纹小灰蝶 Scoliopteryx libatrix", "species"),
    ("日本大蠊 Periplaneta japonica", "species"),
    ("黄蜻 Pantala flavescens", "species"),
]

ok = True
for text, want in cases:
    e = PE.parse_line(text)
    got = e["kind"] if e else None
    mark = "OK " if got == want else "BAD"
    if got != want:
        ok = False
    print("%s want=%-10s got=%-10s  %s" % (mark, want, got, text))

print()
print("ALL PASS" if ok else "SOME FAILED")
