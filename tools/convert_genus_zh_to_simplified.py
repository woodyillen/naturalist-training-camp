# -*- coding: utf-8 -*-
"""把 work/genus_zh_gbif.json 里存量的繁体中文名转成简体。

背景：早期一轮拉取时还没接 OpenCC，缓存里存的是繁体
（"姬蠊屬" / "劍角蝗屬"）。图鉴用的是简体，必须统一。
"""
import io
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORK = os.path.join(ROOT, "work")
SRC = os.path.join(WORK, "genus_zh_gbif.json")

from opencc import OpenCC

CC = OpenCC("t2s")


def main():
    if not os.path.exists(SRC):
        print("找不到", SRC)
        return 1
    with io.open(SRC, "r", encoding="utf-8") as f:
        data = json.load(f)
    print("条目数: %d" % len(data))

    changed = 0
    out = {}
    for k, v in data.items():
        nv = CC.convert(v).strip()
        if nv != v:
            changed += 1
        out[k] = nv
    print("需转换: %d" % changed)

    tmp = SRC + ".tmp"
    with io.open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    for i in range(6):
        try:
            os.replace(tmp, SRC)
            break
        except (PermissionError, OSError):
            import time
            time.sleep(1.2 * (i + 1))

    print()
    print("=== 转换后样例 ===")
    for k, v in list(out.items())[:14]:
        print("   %-24s -> %s" % (k, v))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
