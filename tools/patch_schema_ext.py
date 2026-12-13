# -*- coding: utf-8 -*-
"""阶段1：把增量摄取所需的新表追加到 schema.sql（幂等，可重复运行）"""
import io, os, sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCHEMA = os.path.join(BASE, 'db', 'schema.sql')

MARK = '-- ===== 增量摄取引擎扩展 (INGEST-EXT) ====='

NEW_BLOCK = MARK + r'''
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
'''

src = io.open(SCHEMA, encoding='utf-8').read()
if MARK in src:
    print('[skip] 扩展块已存在，未重复追加')
else:
    if not src.endswith('\n'):
        src += '\n'
    src += '\n' + NEW_BLOCK
    io.open(SCHEMA, 'w', encoding='utf-8', newline='\n').write(src)
    print('[ok] 已追加 INGEST-EXT 扩展块，schema.sql 现在', src.count('\n') + 1, '行')
