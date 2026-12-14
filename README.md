# 博物学家 · Naturalist

> 面向专业人员的昆虫识别训练软件
> **把新图鉴喂进去，软件自动建库** —— 拆图、配特征、增量扩充

---

## 这是什么

一个**会自动长大的昆虫识别训练系统**。

- **喂一本图鉴进去** → 自动拆出每个物种的照片、抽出形态描述、建立识别特征库
- **再喂一本** → 同名物种自动合并，新物种自动补充，数据库只增不减
- 看图 → 选出物种 → 立刻知道**为什么**对、**为什么**错
- 干扰项主要来自**同属 / 易混种**，逼你练出真正的鉴别力
- 游戏化外壳：等级、称号、成就、连击

---

## 快速开始

```bash
cd D:\BaiduSyncdisk\暂存\博物学家

# 依赖
python -m pip install pymupdf rapidocr-onnxruntime pillow

# 1) 建库（首次 / 全量）—— 用增量摄取引擎
python tools/ingest_engine.py ^
    --pdf "D:\BaiduSyncdisk\电子书\王家园昆虫_14104989、编号273178.pdf" ^
    --title "王家园昆虫" ^
    --authors "虞国跃,王合,冯术快" --year 2017

# 2) 启动网页
python tools/serve.py --port 8848
```

浏览器打开 <http://127.0.0.1:8848>

> **数据库结构变更后**（比如升级到新版本），跑一次迁移：
> ```bash
> python db/migrate.py          # 自动备份 + 补列补表
> python db/migrate.py --check  # 只看差异，不写入
> ```

---

## 三种喂书方式

### ① 网页上传（推荐）

打开网页 → **入库** 标签 → 拖入 PDF → 上传并开始入库。
后台逐页处理，界面实时显示进度与产出的种数/特征数/图数。

### ② 网页扫描本机目录

**入库** 标签 → ② 从本机图鉴目录导入 → 填目录 → 扫描 →
未入库的 PDF 一键导入。已入库的会打标记，不会重复处理。

### ③ 命令行

```bash
# 导入一本新图鉴（增量引擎：自动拆图 + 抽描述 + 合并入库）
python tools/ingest_engine.py --pdf "D:\books\新图鉴.pdf" --title "新图鉴"

# 指定元信息与页范围（调试用）
python tools/ingest_engine.py --pdf "D:\books\x.pdf" --title "某某图鉴" \
    --authors "张三,李四" --year 2020 --pages 1-50

# 查看所有摄取任务
python tools/ingest_engine.py --list

# 另有一套面向"书目管理"的命令行
python tools/ingest.py status    # 各图鉴贡献
python tools/ingest.py add "D:\books\x.pdf"
python tools/ingest.py list
python tools/ingest.py trace 2   # 某本书的溯源
```

---

## 界面

| 标签页 | 作用 |
|---|---|
| **图鉴库** | 检索物种、查看识别特征 / 标本图 / 同属其他种 / 易混种 |
| **训练场** | 四种题型可切换，干扰项优先取自同属与易混种 |
| **辨种对比** | 并排两个物种，高亮各自独有特征 |
| **成长** | 等级、称号、掌握度、正确率、成就 |
| **入库** | 上传新图鉴 / 扫描本机目录 / 查看书目 / 任务队列 |

### 四种题型

训练场的左上角可以切换题型：

| 题型 | 题干 | 考什么 |
|---|---|---|
| **看图识种** | 给一张标本图，四选一 | 形象记忆 —— 把图和名字绑在一起 |
| **特征归属** | "以下哪项是 XX 的识别特征？" | 特征记忆 —— 知道这个种**有什么** |
| **反向辨识** | "以下哪项**不**属于 XX？" | 鉴别力 —— 知道这个种**没有什么** |
| **同属辨析** | "XX 与 YY 的关键区别是？" | 区分力 —— 同属种之间到底差在哪 |

反向题和辨析题比正向题难得多。专业辨识的真正难点不是
"背下特征"，而是"在近缘种之间排除掉错的"。

---

## 入库管线

```
   PDF（扫描件，无文本层）
      │
      ├─【第一遍】索引页扫描 ────────────────────────┐
      │    目录页每行一个种，是最规整的部分           │
      │    → 权威中文名 / 规范双名法 / 图号           │
      │                                             │
      ├─【第二遍】正文页逐页处理 ──────────────┐     │
      │    PyMuPDF 渲染 200dpi                 │     │
      │    RapidOCR（中文 + 拉丁）              │     │
      │    按竖直位置聚类成行                   │     │
      │    正则解析（以拉丁学名为锚点）         │     │
      │    → 物种条目 + 形态描述段落           │     │
      │                                        │     │
      ├─【切分】图版页 → 单物种图 ──────────────┤     │
      │    探测贯穿版面的空白通道 → 网格        │     │
      │    裁掉纯白边 → assets/figures/*.jpg    │     │
      │                                        │     │
      └─【挂载】靠图号把照片挂到物种 ──────────┴─────┘
           索引页/正文页 → 图号 → 物种
           图版页        → 图注 → 格子 → 照片

                 ▼
        SQLite（增量合并） + assets/
```

### 为什么索引页很关键

正文页的大字号中文名容易被 OCR 漏字（`华北蝼蛄` → `华北`），
连写的拉丁名需要猜切分点。但**索引页是图鉴里最规整的部分**：

    白皮松长足大蚜 Cinara bungeanae            39
    居松长足大蚜  Cinara pinihabitans          39
    柏长足大蚜    Cinara tujafilina            40

一行一个种，右边是图号。它同时提供三样正文页拿不到的东西：
权威中文名、正确的双名法空格位置、以及**图号**——
后者是把图版照片挂到物种上的唯一可靠线索。

### 多图鉴累积怎么合并

跨书匹配按可靠性逐级放宽（`tools/ingest_engine.py` → `resolve_taxon`）：

| 级别 | 判据 | 置信度 |
|---|---|---|
| key_exact | 命中物种身份键（`species_keys`） | 1.00 |
| latin_exact | 归一化后学名完全相同 | 0.95 |
| latin_alias | 命中已登记的学名别名 | 0.85 |
| zh_exact | 中文名一致 | 0.90 |
| zh_fuzzy | 中文名包含（短的被长的包含） | 0.60 |
| latin_fuzzy | 同属 + 种加词编辑距离小（容忍 OCR 错字） | ≥0.82 |

每次判定都会写进 `merge_log`（谁、从哪本书、用什么判据、置信度多少），
可以在网页的「增量库总览」里逐条查看。

**关键设计：合并只补空字段，绝不覆盖已有内容。**
新书记载的中文名更完整就补中文名，学名有异体写法就登记为别名，
描述和图片则追加 —— 已经校对过的字段不会被后来的书冲掉。

归一化（`normalize_latin` / `normalize_zh`）会抹平这些差异：

| 图鉴 A | 图鉴 B | 归一化后 |
|---|---|---|
| `Anax parthenope julis` | `Anaxparthenopejulis` | `anaxparthenopejulis` |
| `Acronicta hercules` | `Acronicta-hercules` | `acronictahercules` |
| `碧伟蜓。` | `碧 伟蜓` | `碧伟蜓` |

低于 0.60 **不合并**，保守新建 —— 宁可多一条，
不可把两个种错并成一个（那会直接毁掉"同属干扰项"的语义）。

---

## 目录结构

```
博物学家/
├── db/
│   ├── schema.sql          数据库 DDL（含增量摄取扩展块）
│   ├── migrate.py          迁移脚本（补表补列 + 自动备份）
│   ├── dao.py               查询层
│   ├── naturalist.db        SQLite 数据库
│   ├── taxonomy_skeleton.json  属名词表（学名切分的依据）
│   └── known_names.txt      人工校对词表（纠错用）
├── tools/
│   ├── ingest_engine.py    ★ 增量摄取引擎（主力）
│   ├── char_extract.py     ★ 形态诊断特征增强抽取
│   ├── fix_binomials.py    ★ 连写双名法修复
│   ├── process_book.py     早期单书处理器（保留对照）
│   ├── ingest.py            书目管理命令行
│   ├── ingest_tasks.py      后台任务管理（供网页调用）
│   ├── ocr_engine.py        OCR 封装（中文路径 + 磁盘缓存）
│   ├── parse_index.py       索引页（目录）解析器
│   ├── parse_entries.py     正文条目解析器
│   ├── parse_description.py 形态描述 → 识别特征切分
│   ├── split_latin.py       连写学名切分
│   ├── build_genus_list.py  属名词表构建
│   ├── plate_split.py       图版 → 单物种图切分
│   ├── name_match.py        跨书物种匹配
│   ├── quality.py           质量校验 + 校对报告
│   ├── test_ingest_engine.py ★ 增量摄取专项测试
│   └── serve.py             本地 HTTP 服务
├── tools/  (数据清洗)
│   ├── resolve_aliases.py   ★ 别名归位（编者按"过去用名"）
│   ├── merge_zh_dupes.py    ★ 同名异物合并（带原书核对证据）
│   ├── merge_duplicates.py  ★ 合并底层操作（特征/图片/来源迁移）
│   ├── repair_genera.py     ★ 属名修复（OCR 截断的属）
│   ├── clean_captions.py    ★ 图注碎片清理
│   ├── build_question_bank.py ★ 题库生成（四种题型）
│   └── quiz_builder.py      题目生成器（特征题/反向题/辨析题）
├── web/                     纯原生 HTML/CSS/JS 前端
├── assets/plates/           整版图
├── assets/figures/          切分出的单物种图
├── work/                    中间产物、OCR 缓存、报告
├── docs/设计文档.md          完整设计说明
└── docs/开发进度.md          分阶段开发状态
```

---

## 性能

- OCR 是最慢的一步（200dpi 一页约 10–13 秒）
- 结果按**图像内容哈希**落盘缓存（`work/ocr_cache/`），
  重跑同一本书几乎瞬间完成
- 全书 577 页首次约 1.5 小时，重跑 < 1 分钟

---

## 校对流程

自动建库**必然**有误差，尤其中文名漏字：

```bash
python tools/quality.py     # -> work/review_report.json
```

报告分三级：`bad`（必修）/ `warn`（待确认）/ `ok`（通过）。
人工校对后，把正确的名字追加到 `db/known_names.txt`，
后续批次会用它自动纠错。

### 数据清洗工具链

OCR 建出来的库不是完美的。这几个工具把噪声清掉，
让训练题出得有意义：

| 工具 | 解决什么 |
|---|---|
| `tools/resolve_aliases.py` | 把编者按里的"过去用名/又名"归位到正确物种，建立 `synonyms` |
| `tools/merge_zh_dupes.py` | 合并同名异物（OCR 把两个种错配成同一个中文名），特征/图片全部迁移 |
| `tools/repair_genera.py` | 修复被 OCR 截断的属名（`Chryso` → `Chrysoperla`），恢复"同属"关系 |
| `tools/clean_captions.py` | 剔除混入特征表的图注碎片（`成虫和头胸部（枣，2013.V11.29）`），异名说明转存到 `notes` |
| `tools/build_question_bank.py` | 从库里的物种/特征/图片生成题库（看图识种 / 特征归属 / 反向辨识 / 同属辨析） |

每个工具都支持 `--report`（只看不动）`--apply`（写库），
写库前会自动备份 `db/naturalist.db`。

### 怎么判断两个条目是同一个种

OCR 会把学名连写或拆错，直接比 token 不可靠。
`merge_zh_dupes.py` 用**归一化学名的编辑距离**判断：

```python
sim("Proci rruslewisi", "Proci rruslewisii")      # 0.938  同种
sim("Phalera favescens", "Phalera flavescens")    # 0.941  同种
sim("Macdunnoughiac onfusa", "...rassisigna")     # 0.667  不同种
```

相似度 ≥ 0.82 **且**作者一致 → 判同种，合并。
判不了的就**回原书 OCR 核对**，把结论写进代码里的
`FORCED_MERGE` / `CONFLICT_GROUPS` 常量，附上书页证据。

例如"瘦银锭夜蛾"有两个条目，去原书 p448 核对才发现
是"瘦银锭夜蛾 *Macdunnoughia confusa*"和
"银锭夜蛾 *Macdunnoughia crassisigna*"两个不同的种 ——
中文名被 OCR 错配了。这类结论不能靠算法猜，必须回原书。

---

## 测试

```bash
python tools/test_parsers.py       # 解析器单元测试
python tools/test_multi_book.py    # 多图鉴累积测试
python tools/test_ingest_engine.py --http  # 增量摄取专项测试（含 HTTP）
python tools/test_e2e.py           # 端到端（需先启动服务）
python tools/check_web.py          # 前端/后端一致性校验
```

专项测试覆盖 55 项：归一化、版式探测、跨书去重、增量合并、
特征增强、数据库约束、HTTP API。

---

## 增量摄取引擎（核心）

新需求是"把各种新图鉴喂给软件，软件自己拆图、配描述、建库，
并且数据库能被不断补充"。`tools/ingest_engine.py` 就是这条主链路。

```
   新图鉴 PDF
      │
      ├─【探测】版式自适应 ───────────────────────────┐
      │    抽样若干页，统计图版网格 / 正文分栏 / 行距  │
      │    存进 books_layout / layout_profiles         │
      │    → 不同出版社排版不同，靠画像而非硬编码适配   │
      │                                                │
      ├─【OCR】PyMuPDF 渲染 200dpi + RapidOCR ─────────┤
      │    按竖直位置聚类成行                           │
      │                                                │
      ├─【解析】条目 + 正文段落 ──────────────────────┤
      │    以拉丁学名为锚点切中文名（长度不定）         │
      │    段落按句号/分号归类到形态/分布/习性          │
      │                                                │
      ├─【增强】形态诊断特征抽取 ──────────────────────┤
      │    部位（触角/头部/前胸背板/鞘翅/足/腹部…）      │
      │    极性（阳性 / 阴性 —— 可出反向题）             │
      │    量度（"1.6:1" / "12 毫米" / "3 个"）          │
      │    权重（区分性强的权重高，出题频率高）          │
      │                                                │
      ├─【切图】图版页 → 单物种图 ─────────────────────┤
      │    探测空白通道 → 网格 → 逐格裁切                │
      │    落 plate_regions，逐格尝试挂到物种            │
      │                                                │
      └─【合并】跨书去重并入现有库 ────────────────────┘
           六级匹配（key/latin/alias/zh/…）
           只补空字段，不覆盖已有内容
           每次判定写 merge_log，可逐条回溯
```

### 版式自适应

不同出版社的图鉴排版差别很大：有的图版 3×4 网格、正文双栏，
有的图版 2×2、正文单栏。引擎不硬编码每本书的规则，
而是**探测**出参数并入库，后续解析按该画像选策略。

### 增量与幂等

- 同一本书重复导入 → 全部命中已有物种，`taxa_new=0`
- 合并只补空字段：中文名更全就补中文名，学名异体登记为别名
- 特征按文本去重，不重复插入
- 每次合并决策写 `merge_log`，异常写 `ingest_issues`

### 随时可重切

摄取时会把**原始形态描述段落**存进 `taxa.raw_description`。
将来改进抽取算法（比如加了部位细分、量度解析），
只需重跑特征抽取，不必重新 OCR 整本书：

```bash
python tools/char_extract.py --all      # 全库重抽
python tools/char_extract.py --taxon 164
python tools/char_extract.py --stat
```

---

## 版权

扫描图鉴的图片版权归原图鉴作者与出版社所有。
本项目标注用途为**个人学习**，数据库每条记录保留 `source_book` / `book_page` 溯源。
公开发布需另行取得授权。

---

## 设计要点

见 `docs/设计文档.md`，包含：
- 数据库 22 张表的职责划分
- 干扰项生成策略（同属 / 易混种 / 同科 / 随机）
- 特征权重 `weight` 与正反极性 `polarity` 的设计意图
- 游戏化数值（XP、等级、称号、成就）
