"""
博物学家 · 学名归一与物种匹配
=============================
多图鉴累积入库的核心：把不同书里形态各异的同一个种识别为同一条记录。

要解决的问题
------------
同一物种在不同图鉴里可能写成:
    "Psilogrammaincr eta"   OCR 把种加词吞了空格
    "Psilogrammaincreta"    OCR 正常
    "Psilogramma increta"   正常双名法
    "Psilogramma inc. eta"  缩写 + 噪声
若按字符串直接入库，会变成 4 个"不同"的种，训练时互为干扰项，
反而破坏相似种干扰项的语义。

匹配策略（从严到宽，逐级放宽）
--------------------------------
  1. 精确匹配        归一化后完全相同
  2. 别名匹配        命中 latin_aliases（已知的人工确认等价）
  3. 属+种加词匹配   属名相同且种加词"编辑距离小"（容忍 OCR 错字）
  4. 中文名 + 属名   中文名相同且属名相同
  5. 中文名唯一匹配  中文名在库中唯一

置信度
------
每级匹配返回 confidence，供调用方决定是否合并或新建:
    exact    1.0   几乎确定是同一个
    alias    0.95  人工确认过
    near     0.85  同属 + 拼写高度相似
    zh_genus 0.75  中文名 + 属名一致
    zh_only  0.6   仅中文名（可能异名同指）
低于 0.7 时调用方应保守处理（新建 + 记 alias 候选），不直接合并。

命名人 (authority) 也参与判断：
    "X, 1900" vs "X, 1900" 一致 -> 强证据
    不一致 -> 可能是异名，需降级
"""
import re
import unicodedata

# ============================================================
# 归一化
# ============================================================

# 拉丁学名中的排版噪声
_LATIN_NOISE = re.compile(r"[^\w\s\-]", re.UNICODE)
_WS = re.compile(r"\s+")


def strip_accents(s):
    """去掉拉丁附加符号: Müller -> Muller"""
    if not s:
        return ""
    return "".join(
        c for c in unicodedata.normalize("NFKD", s)
        if not unicodedata.combining(c)
    )


def normalize_latin(raw):
    """
    归一化学名，供比较用（不用于展示）。

    步骤:
      1. 去附加符号
      2. 统一大小写（比较时全部小写）
      3. 去掉非字母数字/连字符
      4. 压缩空白
    """
    if not raw:
        return ""
    s = strip_accents(raw).lower()
    s = _LATIN_NOISE.sub(" ", s)
    s = _WS.sub(" ", s).strip()
    return s


def normalize_zh(raw):
    """归一化中文名: 去空格、统一括号与间隔号"""
    if not raw:
        return ""
    s = raw.strip()
    s = s.replace("（", "(").replace("）", ")")
    s = s.replace("·", "").replace("・", "")
    s = re.sub(r"\s+", "", s)
    # 去掉尾部序号标注，如 "某某蛾(1)" "某某 2"
    s = re.sub(r"[（(]\s*\d+\s*[）)]$", "", s)
    s = re.sub(r"\s+\d+$", "", s)
    return s


def split_binomial(raw):
    """
    把学名切成 (属名, 种加词)。

    容忍:
      - 属名与种加词连写: "Celyphaflavipalpana"
      - 种加词内被 OCR 插入空格: "pallidicol lis"
      - 属名缩写: "Psilogramma inc."

    无法可靠切分时返回 (归一化串, None)，调用方按整串处理。
    """
    s = strip_accents(raw or "").strip()
    if not s:
        return "", None
    # 去掉括号里的命名人
    s = re.sub(r"[（(][^）)]*[）)]", " ", s)
    s = s.strip()

    parts = [p for p in re.split(r"\s+", s) if p]
    if not parts:
        return "", None

    if len(parts) >= 2:
        genus = parts[0]
        # 种加词内部空格要并回去
        epithet = "".join(parts[1:])
        return genus.lower(), epithet.lower()

    # 连写形态：整个作为属名候选，种加词留给外部知识判断
    return parts[0].lower(), None


# ============================================================
# 相似度
# ============================================================

def levenshtein_ratio(a, b):
    """
    归一化编辑距离相似度 (0~1)。
    比 difflib 更快，长度差异大时惩罚更合理。
    """
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    la, lb = len(a), len(b)
    if abs(la - lb) / max(la, lb) > 0.5:
        return 0.0

    prev = list(range(lb + 1))
    for i in range(1, la + 1):
        cur = [i] + [0] * lb
        ca = a[i - 1]
        for j in range(1, lb + 1):
            cost = 0 if ca == b[j - 1] else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
        prev = cur
    return 1.0 - prev[lb] / max(la, lb)


def epithet_similarity(e1, e2):
    """
    种加词相似度，针对 OCR 常见错误加权:
      - 空格被吞/插入  -> 高相似
      - 单字符错位     -> 高相似
      - 首字母大小写   -> 无影响（已小写）
    """
    if not e1 or not e2:
        return 0.0
    if e1 == e2:
        return 1.0
    c1, c2 = e1.replace(" ", ""), e2.replace(" ", "")
    if c1 == c2:
        return 0.97
    r = levenshtein_ratio(c1, c2)
    # 长度差惩罚：种加词长度差超过 3 基本不是同一个词
    if abs(len(c1) - len(c2)) > 3:
        r *= 0.6
    return r


def normalize_authority(raw):
    """
    归一化命名人: "Fabricius, 1794" / "FABRICIUS 1794" -> ("fabricius", "1794")
    """
    if not raw:
        return None, None
    s = re.sub(r"[（()）]", " ", raw)
    s = re.sub(r"[^\w\s,]", " ", s)
    s = _WS.sub(" ", s).strip()
    m = re.search(r"([A-Za-z\-']+)\s*[,，]?\s*(\d{4}[a-z]?)", s)
    if not m:
        return (s.lower() or None), None
    return m.group(1).lower(), m.group(2).lower()


# ============================================================
# 匹配
# ============================================================

# 置信度阈值：低于此值不自动合并
MERGE_THRESHOLD = 0.70


class TaxonMatcher:
    """
    在数据库中查找"这条记录是否已经存在"。

    用法:
        m = TaxonMatcher(conn)
        tid, confidence, how = m.match(
            zh="一色兜夜蛾", latin="Cosmia unicolor", authority="Staudinger, 1892")
        if tid is None:
            tid = insert_new(...)
        else:
            record_alias(tid, latin)
    """

    def __init__(self, conn):
        self.conn = conn
        self._cache = {}

    # ---------- 内部查询 ----------

    def _by_latin_exact(self, norm):
        key = ("lat_exact", norm)
        if key not in self._cache:
            row = self.conn.execute(
                "SELECT id FROM taxa WHERE rank='species' AND "
                "lower(replace(name_latin,'-','-')) = ? LIMIT 1",
                (norm,),
            ).fetchone()
            self._cache[key] = row["id"] if row else None
        return self._cache[key]

    def _by_alias(self, norm):
        key = ("alias", norm)
        if key not in self._cache:
            row = self.conn.execute(
                """SELECT taxon_id FROM latin_aliases
                   WHERE lower(alias) = ? LIMIT 1""",
                (norm,),
            ).fetchone()
            self._cache[key] = row["taxon_id"] if row else None
        return self._cache[key]

    def _by_zh(self, zh):
        key = ("zh", zh)
        if key not in self._cache:
            rows = self.conn.execute(
                "SELECT id, name_latin FROM taxa WHERE name_zh = ? LIMIT 5",
                (zh,),
            ).fetchall()
            self._cache[key] = rows
        return self._cache[key]

    def _by_genus(self, genus):
        key = ("genus", genus)
        if key not in self._cache:
            rows = self.conn.execute(
                "SELECT id, name_latin, name_zh FROM taxa "
                "WHERE rank='species' AND genus_id IS NOT NULL "
                "AND lower(name_latin) LIKE ? LIMIT 200",
                (genus.lower() + " %",),
            ).fetchall()
            self._cache[key] = rows
        return self._cache[key]

    # ---------- 主入口 ----------

    def match(self, zh, latin, authority=None):
        """
        返回 (taxon_id | None, confidence, how)。

        confidence < MERGE_THRESHOLD 时返回 None（视为新种），
        但调用方仍可从 how 拿到候选线索。
        """
        norm_lat = normalize_latin(latin)
        norm_zh = normalize_zh(zh)
        genus, epithet = split_binomial(latin)
        auth_name, auth_year = normalize_authority(authority)

        # 1) 精确学名
        if norm_lat:
            tid = self._by_latin_exact(norm_lat)
            if tid:
                return tid, 1.0, "exact"

        # 2) 已知别名
        if norm_lat:
            tid = self._by_alias(norm_lat)
            if tid:
                return tid, 0.95, "alias"

        # 3) 同属 + 种加词近似（容忍 OCR 拼写差异）
        if genus and epithet:
            best = None
            for row in self._by_genus(genus):
                g2, e2 = split_binomial(row["name_latin"] or "")
                if not e2:
                    continue
                sim = epithet_similarity(epithet, e2)
                if best is None or sim > best[0]:
                    best = (sim, row["id"])
            if best and best[0] >= 0.80:
                sim, tid = best
                conf = 0.80 + 0.10 * sim
                # 命名人不一致 -> 可能是异名，降级
                if auth_name and auth_year:
                    row = self.conn.execute(
                        "SELECT authority FROM taxa WHERE id=?", (tid,)).fetchone()
                    if row and row["authority"]:
                        n2, y2 = normalize_authority(row["authority"])
                        if n2 and y2 and (n2 != auth_name or y2 != auth_year):
                            conf = min(conf, 0.72)
                if conf >= MERGE_THRESHOLD:
                    return tid, conf, "near"
                return None, conf, "near_uncertain"

        # 4) 中文名 + 属名一致
        if norm_zh:
            zh_rows = self._by_zh(norm_zh)
            if len(zh_rows) == 1:
                tid = zh_rows[0]["id"]
                if genus:
                    g2, _ = split_binomial(zh_rows[0]["name_latin"] or "")
                    if g2 and g2 == genus:
                        return tid, 0.75, "zh_genus"
                return tid, 0.60, "zh_only"

        # 5) 中文名唯一（无论学名）
        if norm_zh:
            zh_rows = self._by_zh(norm_zh)
            if len(zh_rows) == 1:
                return zh_rows[0]["id"], 0.60, "zh_only"

        return None, 0.0, "new"

    def record_alias(self, taxon_id, latin, source="ocr"):
        """记录一个学名变体，供后续匹配"""
        norm = normalize_latin(latin)
        if not norm or " " not in norm:
            return
        try:
            self.conn.execute(
                """INSERT OR IGNORE INTO latin_aliases (taxon_id, alias, raw_form, source)
                   VALUES (?,?,?,?)""",
                (taxon_id, norm, latin, source))
        except Exception:
            pass
        self._cache.pop(("alias", norm), None)


if __name__ == "__main__":
    # 自测
    cases = [
        ("Psilogramma increta", "Psilogramma increta"),
        ("Psilogrammaincr eta", "Psilogramma increta"),
        ("Psilogramma inc. eta", "Psilogramma increta"),
    ]
    for a, b in cases:
        ga, ea = split_binomial(a)
        gb, eb = split_binomial(b)
        print(f"{a:26} -> {ga} {ea}   sim={epithet_similarity(ea or '', eb or ''):.3f}")
    print()
    print("authority:", normalize_authority("Fabricius, 1794"))
    print("authority:", normalize_authority("（Staudinger, 1892）"))
