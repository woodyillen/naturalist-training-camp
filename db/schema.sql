-- 博物学家 (Naturalist) 昆虫图鉴数据库 Schema
-- 目标：支撑"专业识别训练"，需要物种 -> 识别特征 -> 相似种干扰项 的完整链路

PRAGMA foreign_keys = ON;

-- ============================================================
-- 1. 分类学 (Taxonomy)
-- ============================================================

CREATE TABLE IF NOT EXISTS taxa (
    id            INTEGER PRIMARY KEY,
    rank          TEXT NOT NULL,           -- species | genus | family | order
    name_zh       TEXT NOT NULL,           -- 中文名，如 "大锹甲"
    name_latin    TEXT,                    -- 学名，如 "Dorcus titanus"
    name_en       TEXT,
    parent_id     INTEGER REFERENCES taxa(id),
    genus_id      INTEGER,                 -- 冗余：便于"同属其他种"查询
    family_id     INTEGER,
    order_id      INTEGER,
    rank_level   INTEGER NOT NULL,        -- 数值化层级: 1纲 2目 3科 4属 5种
    authority     TEXT,                    -- 命名人，如 "Linnaeus, 1758"
    -- 分布
    distribution_cn TEXT,                  -- 中国分布
    distribution_global TEXT,
    habitat       TEXT,                    -- 栖息环境
    -- 生态/行为
    season        TEXT,                    -- 成虫出现期
    body_length   TEXT,                    -- 体长
    host_plants  TEXT,                    -- 寄主植物
    -- 状态
    rarity        TEXT,                    -- 常见 | 少见 | 稀有 | 极稀有
    red_list      TEXT,                    -- 国家/省级保护等级
    introduced    INTEGER DEFAULT 0,       -- 是否外来入侵种
    notes         TEXT,
    -- 该种的形态描述原文（整段）。保存原文才能在改进抽取算法后重新切分，
    -- 而不必重新 OCR 整本书。
    raw_description TEXT,
    verified      INTEGER DEFAULT 0,       -- 是否经人工校对
    created_at    TEXT DEFAULT (datetime('now')),
    updated_at    TEXT DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_taxa_zh    ON taxa(name_zh);
CREATE INDEX IF NOT EXISTS idx_taxa_latin ON taxa(name_latin);
CREATE INDEX IF NOT EXISTS idx_taxa_genus ON taxa(genus_id);
CREATE INDEX IF NOT EXISTS idx_taxa_rank   ON taxa(rank);

-- 唯一性：按"学名"去重，但允许 OCR 变体共存。
-- 原设计是 UNIQUE(rank, COALESCE(name_latin,name_zh))，实测会因 OCR
-- 拼写差异（"Psilogrammaincr eta" / "Psilogrammaincreta"）触发唯一约束
-- 冲突，导致整页数据被回滚 —— 多图鉴累积时这是硬伤。
-- 现改为：学名严格唯一，但 OCR 变体通过 latin_aliases 归并，
-- 只有在"同属 + 同种加词"确认为同一物种时才合并。
CREATE UNIQUE INDEX IF NOT EXISTS idx_taxa_uniq
    ON taxa(rank, COALESCE(name_latin, name_zh))
    WHERE name_latin IS NOT NULL AND name_latin <> '';
CREATE UNIQUE INDEX IF NOT EXISTS idx_taxa_uniq_zh
    ON taxa(rank, name_zh)
    WHERE name_latin IS NULL OR name_latin = '';

-- 异名/同物异名（专业训练必需：文献常有用旧名）
CREATE TABLE IF NOT EXISTS synonyms (
    id        INTEGER PRIMARY KEY,
    taxon_id  INTEGER NOT NULL REFERENCES taxa(id) ON DELETE CASCADE,
    name      TEXT NOT NULL,
    name_latin TEXT,
    source    TEXT,                       -- 出处文献
    note      TEXT
);
CREATE INDEX IF NOT EXISTS idx_syn_taxon ON synonyms(taxon_id);

-- ============================================================
-- 2. 识别特征 (Diagnostic characters) —— 训练的核心
-- ============================================================

CREATE TABLE IF NOT EXISTS characters (
    id            INTEGER PRIMARY KEY,
    taxon_id      INTEGER NOT NULL REFERENCES taxa(id) ON DELETE CASCADE,
    body_part     TEXT,                    -- 头部 | 胸部 | 腹部 | 附肢 | 整体 | 翅 | 雄性 | 雌性
    char_text     TEXT NOT NULL,           -- 特征描述，如 "上颚内缘具齿突"
    -- 极性：正/负，用于生成"以下哪项不属于"题目
    polarity      TEXT DEFAULT 'positive', -- positive | negative
    -- 关键度：决定出题权重
    weight        INTEGER DEFAULT 1,       -- 1=次要 2=常规 3=关键(诊断性)
    -- 出现的部位/量度
    measurable    INTEGER DEFAULT 0,       -- 是否可量化（长度比、齿数等）
    measurement  TEXT,                    -- 如 "体长比 1.6:1"
    -- 用于区分
    distinguishes_from TEXT,              -- JSON: [taxon_id,...] 该特征可区分的种
    figure_ref    TEXT,                    -- 图版引用 "图 123-4"
    page_ref      INTEGER,                 -- 来源页码
    verified      INTEGER DEFAULT 0,
    created_at    TEXT DEFAULT (datetime('now')),
    -- 同一物种的同一条特征只应存在一次。
    -- 增量摄取时多本书可能重复描述同一个特征，靠这个唯一约束兜底。
    UNIQUE(taxon_id, char_text)
);
CREATE INDEX IF NOT EXISTS idx_char_taxon  ON characters(taxon_id);
CREATE INDEX IF NOT EXISTS idx_char_weight ON characters(weight);

-- 成种检索表：属级检索（二分法）
CREATE TABLE IF NOT EXISTS dichotomous_keys (
    id        INTEGER PRIMARY KEY,
    taxon_id  INTEGER REFERENCES taxa(id) ON DELETE CASCADE,  -- NULL = 顶层节点
    step_no   INTEGER,
    question  TEXT NOT NULL,               -- "前足胫节外缘有无齿突？"
    yes_node  INTEGER REFERENCES dichotomous_keys(id),
    no_node   INTEGER REFERENCES dichotomous_keys(id),
    result_taxon_id INTEGER REFERENCES taxa(id),
    level     TEXT,                        -- 目/科/属/种
    note      TEXT
);

-- ============================================================
-- 3. 图版与图片 (Plates & Images)
-- ============================================================

CREATE TABLE IF NOT EXISTS plates (
    id          INTEGER PRIMARY KEY,
    source_book TEXT NOT NULL,             -- 图鉴书名
    source_id   INTEGER,                   -- -> books.id
    plate_no    TEXT,                      -- "图版 123"
    book_page   INTEGER,                   -- PDF 页码(1-based)
    scan_page   INTEGER,                   -- 原始扫描页
    caption     TEXT,                      -- 原始图注(整版)
    crop_rect   TEXT,                      -- JSON: [x,y,w,h] 归一化
    created_at  TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_plate_book ON plates(source_book, book_page);

CREATE TABLE IF NOT EXISTS images (
    id          INTEGER PRIMARY KEY,
    taxon_id    INTEGER REFERENCES taxa(id) ON DELETE CASCADE,
    plate_id    INTEGER REFERENCES plates(id) ON DELETE CASCADE,
    file_path   TEXT NOT NULL,             -- 相对 assets/ 的路径
    thumb_path  TEXT,                      -- 缩略图
    role        TEXT DEFAULT 'habitus',    -- habitus | head | thorax | abdomen | leg | antenna | genital | detail | habitat
    caption     TEXT,                      -- 该图的原始图注
    sex         TEXT,                      -- male | female | unknown
    view        TEXT,                      -- dorsal | lateral | ventral | head_on
    width       INTEGER,
    height      INTEGER,
    quality     INTEGER DEFAULT 0,         -- 0-5 人工评分
    is_hero     INTEGER DEFAULT 0,         -- 是否作为物种主图
    created_at  TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_img_taxon ON images(taxon_id);
CREATE INDEX IF NOT EXISTS idx_img_plate ON images(plate_id);

-- ============================================================
-- 4. 相似种 / 混淆对 (Confusable pairs) —— 区分训练的关键
-- ============================================================

CREATE TABLE IF NOT EXISTS confusable_pairs (
    id           INTEGER PRIMARY KEY,
    taxon_a      INTEGER NOT NULL REFERENCES taxa(id) ON DELETE CASCADE,
    taxon_b      INTEGER NOT NULL REFERENCES taxa(id) ON DELETE CASCADE,
    similarity   REAL DEFAULT 0.5,         -- 相似度 0-1
    diff_points  TEXT,                     -- JSON: [{feature:"...", a:"...", b:"..."}]
    note         TEXT,
    UNIQUE(taxon_a, taxon_b)
);
CREATE INDEX IF NOT EXISTS idx_cp_a ON confusable_pairs(taxon_a);
CREATE INDEX IF NOT EXISTS idx_cp_b ON confusable_pairs(taxon_b);

-- 同属 (genus members) — 干扰项来源之一
CREATE TABLE IF NOT EXISTS genus_members (
    genus_id    INTEGER NOT NULL REFERENCES taxa(id) ON DELETE CASCADE,
    species_id  INTEGER NOT NULL REFERENCES taxa(id) ON DELETE CASCADE,
    PRIMARY KEY (genus_id, species_id)
);

-- ============================================================
-- 5. 题目 (Questions)
-- ============================================================

CREATE TABLE IF NOT EXISTS questions (
    id            INTEGER PRIMARY KEY,
    qtype         TEXT NOT NULL,           -- multi_choice | true_false | matrix
    stem          TEXT NOT NULL,           -- 题干
    image_id      INTEGER REFERENCES images(id) ON DELETE SET NULL,
    taxon_id      INTEGER REFERENCES taxa(id) ON DELETE SET NULL,   -- 正确答案所属物种
    difficulty    INTEGER DEFAULT 2,       -- 1-5
    feature_mode  TEXT DEFAULT 'text',     -- text | image | text+image
    -- 选项 JSON: [{id, text, is_correct, taxon_id, feature_id, distractor_type}]
    options       TEXT NOT NULL,
    answer_key    TEXT,                    -- JSON 数组，正确 option id
    explanation   TEXT,                    -- 解析：为什么这样答
    -- 干扰项来源
    distractor_source TEXT,                -- same_genus | similar_species | random_same_family | manual
    generated_by  TEXT DEFAULT 'auto',     -- auto | manual
    created_at    TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_q_taxon ON questions(taxon_id);
CREATE INDEX IF NOT EXISTS idx_q_type  ON questions(qtype);

-- 特征题：每个 (物种, 特征) 组合生成一道题，便于细粒度训练
CREATE TABLE IF NOT EXISTS feature_questions (
    id          INTEGER PRIMARY KEY,
    taxon_id    INTEGER NOT NULL REFERENCES taxa(id) ON DELETE CASCADE,
    character_id INTEGER REFERENCES characters(id) ON DELETE CASCADE,
    question_id  INTEGER REFERENCES questions(id) ON DELETE CASCADE,
    UNIQUE(taxon_id, character_id)
);

-- ============================================================
-- 6. 用户与游戏化 (Users & Gamification)
-- ============================================================

CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY,
    username      TEXT NOT NULL UNIQUE,
    display_name  TEXT,
    avatar        TEXT,
    role          TEXT DEFAULT 'student',  -- student | expert | admin
    level         INTEGER DEFAULT 1,
    xp            INTEGER DEFAULT 0,
    title         TEXT,                    -- 称号："见习采集者"
    created_at    TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS user_progress (
    user_id       INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    taxon_id      INTEGER NOT NULL REFERENCES taxa(id) ON DELETE CASCADE,
    status        TEXT DEFAULT 'unseen',   -- unseen | learning | mastered
    seen_count    INTEGER DEFAULT 0,
    correct_count INTEGER DEFAULT 0,
    wrong_count   INTEGER DEFAULT 0,
    last_seen     TEXT,
    PRIMARY KEY (user_id, taxon_id)
);

CREATE TABLE IF NOT EXISTS attempts (
    id          INTEGER PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    question_id INTEGER NOT NULL REFERENCES questions(id) ON DELETE CASCADE,
    taxon_id    INTEGER,
    is_correct  INTEGER NOT NULL,
    answer_json TEXT,
    duration_ms INTEGER,
    hinted      INTEGER DEFAULT 0,
    created_at  TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_att_user ON attempts(user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_att_taxon ON attempts(taxon_id);

-- 每日任务
CREATE TABLE IF NOT EXISTS daily_quests (
    id        INTEGER PRIMARY KEY,
    user_id   INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    quest_type TEXT,                      -- daily_count | genus_master | no_miss | streak
    target    INTEGER,
    progress  INTEGER DEFAULT 0,
    reward_xp INTEGER,
    date      TEXT,
    done      INTEGER DEFAULT 0
);

-- 成就
CREATE TABLE IF NOT EXISTS achievements (
    id          INTEGER PRIMARY KEY,
    code        TEXT NOT NULL UNIQUE,
    name_zh     TEXT NOT NULL,
    description TEXT,
    icon        TEXT,
    tier        TEXT                       -- bronze | silver | gold
);

CREATE TABLE IF NOT EXISTS user_achievements (
    user_id       INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    achievement_id INTEGER NOT NULL REFERENCES achievements(id) ON DELETE CASCADE,
    earned_at     TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (user_id, achievement_id)
);

-- 徽章：按科/属的掌握度
CREATE TABLE IF NOT EXISTS badges (
    id        INTEGER PRIMARY KEY,
    code      TEXT NOT NULL UNIQUE,
    name_zh   TEXT NOT NULL,
    taxon_id  INTEGER REFERENCES taxa(id),
    criteria  TEXT,
    icon      TEXT
);

CREATE TABLE IF NOT EXISTS user_badges (
    user_id  INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    badge_id INTEGER NOT NULL REFERENCES badges(id) ON DELETE CASCADE,
    earned_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (user_id, badge_id)
);

-- 收藏夹
CREATE TABLE IF NOT EXISTS collections (
    id        INTEGER PRIMARY KEY,
    user_id   INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name      TEXT NOT NULL,
    taxon_id  INTEGER REFERENCES taxa(id) ON DELETE CASCADE,
    note      TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);

-- 闯关关卡：按科/属划分的学习关卡
CREATE TABLE IF NOT EXISTS levels (
    id          INTEGER PRIMARY KEY,
    code        TEXT NOT NULL UNIQUE,
    name_zh     TEXT NOT NULL,
    taxon_id    INTEGER REFERENCES taxa(id),   -- 关卡对应的科/属
    order_no    INTEGER,
    required_xp INTEGER DEFAULT 0,
    unlock_level INTEGER DEFAULT 1,
    description TEXT
);

-- ============================================================
-- 7. 元数据 / 书目 / 导入日志
-- ============================================================

CREATE TABLE IF NOT EXISTS books (
    id        INTEGER PRIMARY KEY,
    title     TEXT NOT NULL,
    authors   TEXT,
    publisher TEXT,
    year      INTEGER,
    file_path TEXT,
    page_count INTEGER,
    isbn      TEXT,
    -- 版权与用途标注（重要：个人学习用途）
    usage_note TEXT,
    -- 识别用稳定标识：同一本图鉴重复导入时用它去重
    slug      TEXT,
    -- 该图鉴的版式特征（导入时自动探测，见 books.layout_profile）
    layout    TEXT,
    status    TEXT DEFAULT 'active',   -- active | archived | failed
    created_at TEXT DEFAULT (datetime('now')),
    UNIQUE(slug)
);

-- 版式画像：不同图鉴排版不同，需要记录各自的特征以便针对性解析
CREATE TABLE IF NOT EXISTS books_layout (
    book_id       INTEGER PRIMARY KEY REFERENCES books(id) ON DELETE CASCADE,
    plate_cols    INTEGER,               -- 图版列数
    plate_rows    INTEGER,               -- 图版行数
    text_cols     INTEGER,               -- 正文分栏数
    -- 探测到的版式模式，供解析器选择策略
    patterns      TEXT,                  -- JSON
    updated_at    TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS import_log (
    id          INTEGER PRIMARY KEY,
    book_id     INTEGER REFERENCES books(id),
    run_at      TEXT DEFAULT (datetime('now')),
    pages_total INTEGER,
    pages_done  INTEGER,
    species_found INTEGER,
    chars_found INTEGER,
    status      TEXT,
    notes       TEXT
);

-- ============================================================
-- 8. 数据溯源 (Provenance)
-- ------------------------------------------------------------
-- 同一个种可能被多本图鉴描述。没有溯源就无法回答：
--   "这条特征是哪本书给的？" "这本书的描述要不要覆盖原有的？"
-- ============================================================

-- 条目级溯源：某物种在某书某页被采录到
CREATE TABLE IF NOT EXISTS taxon_sources (
    id        INTEGER PRIMARY KEY,
    taxon_id  INTEGER NOT NULL REFERENCES taxa(id) ON DELETE CASCADE,
    book_id   INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    page_no   INTEGER,
    fig_no    TEXT,                      -- 该书中的图号
    zh_name   TEXT,                      -- 该书使用的中文名（可能不同）
    latin_name TEXT,                     -- 该书使用的学名（可能拼写有别）
    -- 该来源提供的内容数量，用于判断信息量
    n_chars   INTEGER DEFAULT 0,
    n_images  INTEGER DEFAULT 0,
    created_at TEXT DEFAULT (datetime('now')),
    UNIQUE(taxon_id, book_id, page_no, fig_no)
);
CREATE INDEX IF NOT EXISTS idx_ts_book  ON taxon_sources(book_id);
CREATE INDEX IF NOT EXISTS idx_ts_taxon ON taxon_sources(taxon_id);

-- 特征级溯源：区分"合并进来的"与"本库原创"
CREATE TABLE IF NOT EXISTS character_sources (
    id           INTEGER PRIMARY KEY,
    character_id INTEGER NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
    book_id      INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    page_no      INTEGER,
    raw_text     TEXT,                   -- 该书原文，保留 OCR 原貌
    UNIQUE(character_id, book_id)
);
CREATE INDEX IF NOT EXISTS idx_cs_book ON character_sources(book_id);

-- 图片溯源：一张图来自哪本书哪一页
CREATE TABLE IF NOT EXISTS image_sources (
    id        INTEGER PRIMARY KEY,
    image_id  INTEGER NOT NULL REFERENCES images(id) ON DELETE CASCADE,
    book_id   INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    page_no   INTEGER,
    crop_rect TEXT,                      -- JSON: [x,y,w,h] 归一化，切图位置
    UNIQUE(image_id, book_id)
);
CREATE INDEX IF NOT EXISTS idx_is_book ON image_sources(book_id);

-- 学名别名（跨书拼写差异 / 异名）：容忍 OCR 与各家写法
CREATE TABLE IF NOT EXISTS latin_aliases (
    id        INTEGER PRIMARY KEY,
    taxon_id  INTEGER NOT NULL REFERENCES taxa(id) ON DELETE CASCADE,
    alias     TEXT NOT NULL,             -- 归一化后的替代学名
    raw_form  TEXT,                      -- 原文形式
    source    TEXT,                      -- ocr | manual | external
    UNIQUE(taxon_id, alias)
);
CREATE INDEX IF NOT EXISTS idx_la_alias ON latin_aliases(alias);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- 全文检索（特征描述、中文名）
CREATE VIRTUAL TABLE IF NOT EXISTS taxa_fts USING fts5(
    name_zh, name_latin, name_en, habitat, notes,
    content='taxa', content_rowid='id', tokenize='unicode61'
);

CREATE TRIGGER IF NOT EXISTS taxa_ai AFTER INSERT ON taxa BEGIN
    INSERT INTO taxa_fts(rowid, name_zh, name_latin, name_en, habitat, notes)
    VALUES (new.id, new.name_zh, new.name_latin, new.name_en, new.habitat, new.notes);
END;
CREATE TRIGGER IF NOT EXISTS taxa_ad AFTER DELETE ON taxa BEGIN
    INSERT INTO taxa_fts(taxa_fts, rowid, name_zh, name_latin, name_en, habitat, notes)
    VALUES ('delete', old.id, old.name_zh, old.name_latin, old.name_en, old.habitat, old.notes);
END;
CREATE TRIGGER IF NOT EXISTS taxa_au AFTER UPDATE ON taxa BEGIN
    INSERT INTO taxa_fts(taxa_fts, rowid, name_zh, name_latin, name_en, habitat, notes)
    VALUES ('delete', old.id, old.name_zh, old.name_latin, old.name_en, old.habitat, old.notes);
    INSERT INTO taxa_fts(rowid, name_zh, name_latin, name_en, habitat, notes)
    VALUES (new.id, new.name_zh, new.name_latin, new.name_en, new.habitat, new.notes);
END;

CREATE VIRTUAL TABLE IF NOT EXISTS char_fts USING fts5(
    char_text, body_part, content='characters', content_rowid='id', tokenize='unicode61'
);

CREATE TRIGGER IF NOT EXISTS char_ai AFTER INSERT ON characters BEGIN
    INSERT INTO char_fts(rowid, char_text, body_part) VALUES (new.id, new.char_text, new.body_part);
END;
CREATE TRIGGER IF NOT EXISTS char_ad AFTER DELETE ON characters BEGIN
    INSERT INTO char_fts(char_fts, rowid, char_text, body_part)
    VALUES ('delete', old.id, old.char_text, old.body_part);
END;

-- ===== 增量摄取引擎扩展 (INGEST-EXT) =====
-- ============================================================
-- 9. 增量摄取引擎 (Incremental Ingestion Engine)
-- ------------------------------------------------------------
-- 目标：可以不断喂入新的图鉴 PDF，自动拆图、抽描述、并入现有库而不重复。
-- ============================================================

-- 摄取任务：每喂一本书/一次导入 = 一个 job，可后台跑、可查进度、可续跑
CREATE TABLE IF NOT EXISTS ingest_jobs (
    id            INTEGER PRIMARY KEY,
    book_id       INTEGER REFERENCES books(id) ON DELETE CASCADE,
    source_path   TEXT NOT NULL,             -- 原始 PDF 路径
    slug          TEXT,                      -- 书籍去重标识 (sha1 前 8 位)
    status        TEXT DEFAULT 'pending',    -- pending | running | done | failed | aborted
    stage         TEXT DEFAULT 'queued',     -- queued|probe|ocr|parse|chars|split|merge|done
    title         TEXT,                      -- 书名（用户指定，缺省取文件名）
    authors       TEXT,                      -- 作者
    publisher     TEXT,                      -- 出版社
    year          INTEGER,                   -- 出版年
    pages_total   INTEGER DEFAULT 0,
    pages_done    INTEGER DEFAULT 0,
    taxa_new      INTEGER DEFAULT 0,
    taxa_updated  INTEGER DEFAULT 0,
    taxa_merged   INTEGER DEFAULT 0,         -- 合并到已有物种的数量
    chars_new     INTEGER DEFAULT 0,
    images_new    INTEGER DEFAULT 0,
    plates_new    INTEGER DEFAULT 0,
    message       TEXT,                      -- 当前阶段说明 / 错误信息
    error         TEXT,
    started_at    TEXT,
    finished_at   TEXT,
    created_at    TEXT DEFAULT (datetime('now')),
    UNIQUE(slug)
);
CREATE INDEX IF NOT EXISTS idx_ij_status ON ingest_jobs(status);

-- 物种身份键：跨书去重的唯一"物种身份证"
--   key = 归一化学名的稳定标识；同名不同书可指向同一条 taxa
CREATE TABLE IF NOT EXISTS species_keys (
    id          INTEGER PRIMARY KEY,
    key         TEXT NOT NULL UNIQUE,        -- 归一化学名 key
    taxon_id    INTEGER REFERENCES taxa(id) ON DELETE CASCADE,
    kind        TEXT DEFAULT 'species',      -- species | genus | family | order
    primary_book_id INTEGER REFERENCES books(id) ON DELETE SET NULL,
    hits        INTEGER DEFAULT 0,           -- 被多少本书命中
    created_at  TEXT DEFAULT (datetime('now')),
    updated_at  TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_sk_taxon ON species_keys(taxon_id);

-- 合并审计：每次把两条记录判定为"同一个种"都留痕，可回溯、可人工否决
CREATE TABLE IF NOT EXISTS merge_log (
    id           INTEGER PRIMARY KEY,
    job_id       INTEGER REFERENCES ingest_jobs(id) ON DELETE SET NULL,
    target_taxon_id INTEGER REFERENCES taxa(id) ON DELETE CASCADE,
    incoming     TEXT,                      -- 新书中的原始写法
    incoming_key TEXT,                      -- 归一化 key
    match_type   TEXT,                      -- latin_exact | latin_alias | zh_exact | fuzzy | manual
    score        REAL DEFAULT 0,
    action       TEXT,                      -- created | merged | renamed | aliased | skipped
    detail       TEXT,
    created_at   TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_ml_taxon ON merge_log(target_taxon_id);

-- 页面级缓存：OCR 结果按页缓存，续跑/重跑不重复算
CREATE TABLE IF NOT EXISTS page_cache (
    id          INTEGER PRIMARY KEY,
    book_id     INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    page_no     INTEGER NOT NULL,
    page_kind   TEXT,                       -- plate | text | toc | index | unknown
    ocr_json    TEXT,                       -- OCR 原始结果 JSON
    digest      TEXT,                       -- 页面图像指纹，用于识别版式变化
    updated_at  TEXT DEFAULT (datetime('now')),
    UNIQUE(book_id, page_no)
);
CREATE INDEX IF NOT EXISTS idx_pc_book ON page_cache(book_id);

-- 版式画像的详细条目：每本书的版式参数（行距/栏宽/图版区/字号）
CREATE TABLE IF NOT EXISTS layout_profiles (
    id          INTEGER PRIMARY KEY,
    book_id     INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    profile     TEXT NOT NULL,              -- JSON: 版式参数
    confidence  REAL DEFAULT 0,
    created_at  TEXT DEFAULT (datetime('now')),
    UNIQUE(book_id, profile)
);

-- 物种合并候选：待人工确认的疑似同种（低置信度匹配）
CREATE TABLE IF NOT EXISTS merge_candidates (
    id          INTEGER PRIMARY KEY,
    job_id      INTEGER REFERENCES ingest_jobs(id) ON DELETE SET NULL,
    taxon_a     INTEGER REFERENCES taxa(id) ON DELETE CASCADE,
    taxon_b     INTEGER REFERENCES taxa(id) ON DELETE CASCADE,
    score       REAL DEFAULT 0,
    reason      TEXT,
    status      TEXT DEFAULT 'pending',     -- pending | accepted | rejected
    created_at  TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_mc_status ON merge_candidates(status);

-- 图版子图（一张图版页上切出的多个独立小图）
CREATE TABLE IF NOT EXISTS plate_regions (
    id          INTEGER PRIMARY KEY,
    plate_id    INTEGER REFERENCES plates(id) ON DELETE CASCADE,
    book_id     INTEGER REFERENCES books(id) ON DELETE CASCADE,
    page_no     INTEGER,
    idx_in_page INTEGER,                    -- 该页内第几块（按行优先）
    rect        TEXT,                       -- JSON [x,y,w,h] 归一化
    file_path   TEXT,                       -- 裁切后的单图文件
    role        TEXT,                       -- habitus | head | detail | genital | unknown
    linked_taxon_id INTEGER REFERENCES taxa(id) ON DELETE SET NULL,
    linked_image_id INTEGER REFERENCES images(id) ON DELETE SET NULL,
    confidence  REAL DEFAULT 0,
    created_at  TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_pr_plate ON plate_regions(plate_id);

-- 摄取过程的告警/问题清单，供人工复核界面读取
CREATE TABLE IF NOT EXISTS ingest_issues (
    id          INTEGER PRIMARY KEY,
    job_id      INTEGER REFERENCES ingest_jobs(id) ON DELETE SET NULL,
    book_id     INTEGER REFERENCES books(id) ON DELETE CASCADE,
    page_no     INTEGER,
    level       TEXT DEFAULT 'warn',        -- info | warn | error
    code        TEXT,                       -- 机器可读代码
    message     TEXT,
    payload     TEXT,                       -- JSON 细节
    status      TEXT DEFAULT 'open',        -- open | resolved | ignored
    created_at  TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_ii_job ON ingest_issues(job_id);
CREATE INDEX IF NOT EXISTS idx_ii_status ON ingest_issues(status);
