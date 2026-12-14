"""
博物学家 · 属名修复（Genus Name Repair）
======================================
把被 OCR 截断的属名恢复完整，让"同属其他种"训练真正能用。

问题
----
属名的第一个拉丁词是从 OCR 文本里切出来的，遇到连写就切错：

    "Chrysoperlajaponica"  -> 属 "Chryso"    种加词 "perlajaponica"   (错)
    "Trichopterakoreana"   -> 属 "Tricho"    种加词 "pterakoreana"    (错)

后果：真属被拆成多个假属。
    Chryso属  成员=10      <- 真属 Chrysoperla 被拆成多个
    Ortho属   成员=7       <- 真属 Orthoptera/Orthops 被拆
同一个真属下的物种落进不同假属，于是 get_siblings() 查不到兄弟，
"同属其他种"干扰项就总是 0。

一个假属里可能混着好几个真属
------------------------------
最极端的例子，假属 "Chryso"（10 个种）里其实有 7 个不同的真属：

    丽草岭       Chrysopa formosa        -> Chrysopa
    中华通草岭     Chrysoperla sinica      -> Chrysoperla
    薄荷金叶甲     Chrysolina exanthematica -> Chrysolina
    中华萝蘑叶甲   Chrysochus chinensis    -> Chrysochus
    中华斑蛇      Chrysops sinensis       -> Chrysops
    丽纹长角蚜蝇   Chrysotoxumelegans    -> Chrysotoxum
    大头金蝇      Chrysomyia megacephala  -> Chrysomyia
    客来夜蛾      Chrysorithrum amata     -> Chrysorithrum

所以**不能靠给假属名找一个最长前缀**来修复 ——
必须**逐个物种**判定它属于哪个真属。

判定依据（按可靠性排序）
------------------------
1. **物种自己的拉丁学名**：首词就是真属名
       "Chrysoperla sinica" -> Chrysoperla
   问题：OCR 常把属名和种加词连写（"Chrysoperlasinica"），
        这时首词是 "Chrysoperlasinica"，需要切分。

2. **权威属名词表**（work/genus_vocab.txt）：
   从原书原样写出的拉丁行提取（行首 [A-Z][a-z]+ + 空格 + 小写种加词），
   671 个属名。

   切分方法：把连写的学名，尝试切成 "词表里的属名 + 剩下的种加词"，
   要求种加词部分合理（长度、形态）。

3. **切不开就保守**：保留原状，不硬猜。

用法
----
    python tools/repair_genera.py --report
    python tools/repair_genera.py --apply
    python tools/repair_genera.py --apply --dry-run
"""
import os
import re
import sys
import sqlite3
import argparse
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "db", "naturalist.db")
VOCAB = os.path.join(ROOT, "work", "genus_vocab.txt")

FAMILY_SUFFIX = ("idae", "inae", "oidea", "omorpha", "omorphae")

# 种加词应该像什么：全是小写字母、可能有连字符，长度 3-20
EPITHET_RE = re.compile(r"^[a-z][a-z\-]{2,19}$")


def load_vocab(path=VOCAB):
    if not os.path.exists(path):
        return {}
    v = {}
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            parts = line.rstrip("\n").split("\t")
            if not parts or not parts[0]:
                continue
            name = parts[0].strip()
            cnt = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 1
            v[name] = cnt
    return v


def split_binomial(latin, vocab):
    """
    把一条学名切成 (属名, 种加词)。

    先试原样切（有空格），再试连写切（属名是词表里的某个词，
    且剩下的部分是合法种加词）。

    返回 None 表示切不开。
    """
    t = (latin or "").strip()
    if not t:
        return None

    # ① 原样切
    parts = t.split()
    if len(parts) >= 2:
        g, s = parts[0], parts[1]
        if g in vocab and EPITHET_RE.match(s):
            return g, s

    # ② 连写切：找词表里能当前缀的属名
    flat = re.sub(r"[^A-Za-z\-]", "", t)
    if not flat:
        return None
    cands = []
    for g in vocab:
        if len(g) < 4 or len(g) >= len(flat):
            continue
        if flat.startswith(g):
            rest = flat[len(g):]
            # 种加词：可能首字母大写被 OCR 弄丢了，或原本就是小写
            if EPITHET_RE.match(rest):
                cands.append((g, rest))
            elif EPITHET_RE.match(rest.lower()) and len(rest) >= 4:
                cands.append((g, rest.lower()))
    if not cands:
        return None
    # 属名越长越可信（"Chrysoperla" 比 "Chryso" 更具体）
    # 同长度时选词表里出现次数多的
    cands.sort(key=lambda x: (-len(x[0]), -vocab.get(x[0], 0), x[0]))
    g, s = cands[0]
    # 校验剩余部分不能太长（否则说明切错了位置）
    if len(s) > 20:
        return None
    return g, s


def main():
    ap = argparse.ArgumentParser(description="修复被截断的属名")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--vocab", default=VOCAB)
    args = ap.parse_args()

    vocab = load_vocab(args.vocab)
    if not vocab:
        print("!! 没有属名词表：%s" % args.vocab)
        print("   先运行 python work/extract_genus_vocab.py")
        return 1
    print("权威属名词表: %d 个属名" % len(vocab))

    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=OFF")

    # ---- 逐物种判定真属 ----
    species = conn.execute(
        "SELECT id, name_zh, name_latin, genus_id FROM taxa "
        "WHERE rank='species'").fetchall()

    assign = {}          # taxon_id -> 真属名
    undecided = []
    for s in species:
        r = split_binomial(s["name_latin"], vocab)
        if r:
            assign[s["id"]] = r[0]
        else:
            undecided.append(s)

    print("物种总数: %d  已判定真属: %d  切不开: %d"
          % (len(species), len(assign), len(undecided)))

    # ---- 汇总：真属 -> 物种列表 ----
    by_genus = defaultdict(list)
    for tid, g in assign.items():
        by_genus[g].append(tid)

    # 当前假属 -> 物种
    old_of = {}
    for s in species:
        old_of[s["id"]] = s["genus_id"]

    # 只处理"现在归属的假属"与"应归属的真属"不一致的物种
    moves = []
    for tid, g in assign.items():
        cur = conn.execute("SELECT name_latin FROM taxa WHERE id=?",
                           (old_of[tid],)).fetchone()
        cur_name = (cur["name_latin"] or "") if cur else ""
        if cur_name != g:
            moves.append((tid, old_of[tid], g, cur_name))

    print("需要改属的物种: %d" % len(moves))

    # 现有属条目里，哪些名字是合法的真属（词表里有）
    existing = {}
    for r in conn.execute(
            "SELECT id, name_latin, name_zh FROM taxa WHERE rank='genus'"):
        if r["name_latin"] in vocab:
            existing[r["name_latin"]] = r["id"]
    print("现有真属条目: %d" % len(existing))

    print()
    print("=== 属归属变化 ===")
    by_old = defaultdict(list)
    for tid, og, g, cur in moves:
        by_old[og].append((tid, g))
    for og, lst in sorted(by_old.items(), key=lambda kv: -len(kv[1])):
        row = conn.execute("SELECT name_latin,name_zh FROM taxa WHERE id=?",
                           (og,)).fetchone()
        cnt = defaultdict(int)
        for _, g in lst:
            cnt[g] += 1
        print("  假属 #%-5s %-20s %d个种 -> %s"
              % (og, (row["name_latin"] if row else "?")[:20], len(lst),
                 ", ".join("%s×%d" % (g, n) for g, n in
                           sorted(cnt.items(), key=lambda x: -x[1]))))

    if not args.apply:
        print()
        print("(--report 模式，未写库。加 --apply 执行)")
        conn.close()
        return 0

    # ---- 执行：建立/复用真属条目，迁移物种 ----
    stats = {"new_genus": 0, "moved": 0, "syn": 0, "old_marked": 0}

    for g, tids in by_genus.items():
        if g in existing:
            gid = existing[g]
        else:
            # 新建真属条目
            zh = ""
            for tid in tids:
                row = conn.execute("SELECT name_zh FROM taxa WHERE id=?",
                                   (tid,)).fetchone()
                # 属的中文名取"属"字结尾的，或者留空
                if row and row["name_zh"] and row["name_zh"].endswith("属"):
                    zh = row["name_zh"]
                    break
            if not zh:
                zh = "[属]%s" % g
            cur = conn.execute(
                "INSERT INTO taxa (rank, rank_level, name_zh, name_latin, "
                "notes, created_at, updated_at) "
                "VALUES ('genus', 4, ?, ?, ?, datetime('now'), datetime('now'))",
                (zh, g, "属名修复：从 OCR 截断名还原"))
            gid = cur.lastrowid
            existing[g] = gid
            stats["new_genus"] += 1

        for tid in tids:
            old_gid = old_of[tid]
            if old_gid == gid:
                continue
            conn.execute("UPDATE taxa SET genus_id=? WHERE id=?",
                         (gid, tid))
            stats["moved"] += 1
            # 属种关系
            exists = conn.execute(
                "SELECT 1 FROM genus_members WHERE genus_id=? AND species_id=?",
                (gid, tid)).fetchone()
            if exists:
                conn.execute(
                    "DELETE FROM genus_members WHERE genus_id=? AND "
                    "species_id=?", (old_gid, tid))
            else:
                conn.execute(
                    "INSERT OR IGNORE INTO genus_members (genus_id, species_id) "
                    "VALUES (?,?)", (gid, tid))

    # 旧假属条目：登记别名 + 标记为已合并
    for og, lst in by_old.items():
        row = conn.execute("SELECT name_latin,name_zh FROM taxa WHERE id=?",
                           (og,)).fetchone()
        if not row:
            continue
        # 找出这个假属最终都去了哪
        targets = defaultdict(int)
        for tid, g in lst:
            targets[g] += 1
        best = max(targets.items(), key=lambda x: x[1])[0]
        try:
            conn.execute(
                """INSERT OR IGNORE INTO synonyms
                   (taxon_id, name, name_latin, source, note)
                   VALUES (?,?,?,'genus_repair',?)""",
                (existing.get(best, og), row["name_zh"] or "",
                 row["name_latin"] or "",
                 "原属名，OCR 截断；真属 %s" % best))
            stats["syn"] += 1
        except sqlite3.Error:
            pass
        conn.execute(
            "UPDATE taxa SET name_zh=?, updated_at=datetime('now') WHERE id=?",
            ("[已合并到%s]" % best, og))
        stats["old_marked"] += 1

    if args.dry_run:
        conn.rollback()
        print()
        print("(--dry-run，已回滚)")
        conn.close()
        return 0

    conn.commit()

    print()
    print("=== 修复完成 ===")
    print("  新建真属条目:   %d" % stats["new_genus"])
    print("  迁移物种:       %d" % stats["moved"])
    print("  旧属标记合并:   %d" % stats["old_marked"])
    print("  新增 synonyms:  %d" % stats["syn"])

    # ---- 顺带修好物种自己的学名 ----
    # 属名修复后，"Acro nictaintermedia" 这种连写学名也该写成
    # "Acronicta intermedia"。学名是干扰项判定的依据，
    # 不修的话同属判断会一直失败。
    n_fixed = 0
    for tid, g in assign.items():
        row = conn.execute(
            "SELECT name_latin FROM taxa WHERE id=?", (tid,)).fetchone()
        old = (row["name_latin"] or "") if row else ""
        if not old:
            continue
        r = split_binomial(old, vocab)
        if not r:
            continue
        true_g, epithet = r
        # 属名要跟刚判定的真属一致才改
        if true_g != g:
            continue
        new = "%s %s" % (true_g, epithet)
        if new != old:
            conn.execute(
                "UPDATE taxa SET name_latin=?, updated_at=datetime('now') "
                "WHERE id=?", (new, tid))
            n_fixed += 1
    conn.commit()
    print("  修正物种学名:   %d" % n_fixed)

    # 同属覆盖率
    tot = conn.execute(
        "SELECT COUNT(*) FROM taxa WHERE rank='species'").fetchone()[0]
    with_sib = 0
    for r in conn.execute(
            "SELECT id, genus_id FROM taxa WHERE rank='species'"):
        if r["genus_id"] and conn.execute(
                "SELECT COUNT(*) FROM genus_members WHERE genus_id=? AND "
                "species_id<>?", (r["genus_id"], r["id"])).fetchone()[0]:
            with_sib += 1
    print("  有同属兄弟的物种: %d / %d (%.1f%%)"
          % (with_sib, tot, 100.0 * with_sib / max(tot, 1)))
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
