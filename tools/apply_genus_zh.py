# -*- coding: utf-8 -*-
"""把 GBIF 拉到的属级中文名写回数据库。

数据源：work/genus_zh_gbif.json（拉丁属名小写 -> 中文名）
作用：把「拉丁名+属」这种占位名换成真正的中文属名。

安全措施
--------
1. 只改「占位名」条目（name_zh == name_latin + '属'），
   已有真名的属一律不碰。
2. 新中文名与库里现有中文名冲突时跳过（同名会让人以为同属）。
3. 原名记入 latin_aliases 的别名表之外，另存 notes 留痕。
4. 写前自动备份库。

用法
----
    python tools/apply_genus_zh.py            # 预览
    python tools/apply_genus_zh.py --apply    # 写库
"""
import os
import re
import io
import json
import sys
import shutil
import sqlite3
import argparse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "db", "naturalist.db")
WORK = os.path.join(ROOT, "work")
SRC = os.path.join(WORK, "genus_zh_gbif.json")

HAS_LATIN = re.compile(r"[A-Za-z]")
HAS_HAN = re.compile(r"[\u4e00-\u9fa5]")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    if not os.path.exists(SRC):
        print("找不到映射文件:", SRC)
        print("先运行: python tools/fetch_genus_zh.py")
        return 1
    with io.open(SRC, "r", encoding="utf-8") as f:
        mapping = json.load(f)
    print("GBIF 中文名映射: %d 条" % len(mapping))

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row

    gen = conn.execute(
        "SELECT id,name_zh,name_latin,notes FROM taxa WHERE rank='genus'"
    ).fetchall()

    # 现有中文名占用表（排除占位名）
    used = set()
    for r in gen:
        zh = (r["name_zh"] or "").strip()
        lat = (r["name_latin"] or "").strip()
        if zh and zh != lat + "属":
            used.add(zh)

    plan = []
    skipped_conflict = []
    skipped_bad = []
    for r in gen:
        zh = (r["name_zh"] or "").strip()
        lat = (r["name_latin"] or "").strip()
        if not lat or zh != lat + "属":
            continue
        new = mapping.get(lat.lower())
        if not new:
            continue
        new = new.strip()
        # 只接受纯中文的属名
        if HAS_LATIN.search(new) or not HAS_HAN.search(new):
            skipped_bad.append((r["id"], lat, new))
            continue
        if not (2 <= len(new) <= 12):
            skipped_bad.append((r["id"], lat, new))
            continue
        if new in used:
            skipped_conflict.append((r["id"], lat, new))
            continue
        used.add(new)
        plan.append((r["id"], lat, zh, new))

    print()
    print("=== 可改名 %d 条 ===" % len(plan))
    for tid, lat, old, new in plan[:30]:
        print("  id=%-6s %-24s %-24s -> %s" % (tid, lat, old, new))
    if len(plan) > 30:
        print("  ... 其余 %d 条" % (len(plan) - 30))
    print()
    print("跳过（中文名冲突）%d 条" % len(skipped_conflict))
    for x in skipped_conflict[:8]:
        print("   id=%-6s %-24s -> %s（已被占用）" % x)
    print("跳过（含拉丁字母等）%d 条" % len(skipped_bad))
    for x in skipped_bad[:8]:
        print("   id=%-6s %-24s -> %s" % x)

    if not args.apply:
        print()
        print("(dry-run，加 --apply 执行)")
        conn.close()
        return 0

    # 备份
    bak = os.path.join(ROOT, "db",
                       "backup_genus_zh_%s.db"
                       % __import__("datetime").datetime.now().strftime(
                           "%Y%m%d_%H%M%S"))
    shutil.copy2(DB, bak)
    print()
    print("已备份: %s" % bak)

    for tid, lat, old, new in plan:
        conn.execute(
            "UPDATE taxa SET name_zh=?, notes=?, updated_at=datetime('now') "
            "WHERE id=?",
            (new,
             "属中文名据 GBIF vernacularNames 核定（原名：%s）" % old,
             tid))
        # 旧的中文名留痕
        conn.execute(
            "INSERT OR IGNORE INTO latin_aliases "
            "(taxon_id,alias,raw_form,source) VALUES (?,?,?,'genus_zh')",
            (tid, old, old))
    conn.commit()
    print("已写回 %d 条" % len(plan))

    # 复查
    ph = conn.execute(
        "SELECT COUNT(*) FROM taxa WHERE rank='genus' "
        "AND name_zh = name_latin || '属'").fetchone()[0]
    real = conn.execute(
        "SELECT COUNT(*) FROM taxa WHERE rank='genus' "
        "AND name_zh <> name_latin || '属' "
        "AND name_zh IS NOT NULL AND name_zh <> ''").fetchone()[0]
    print("复查：占位名剩余 %d，有真名 %d" % (ph, real))

    conn.close()
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
