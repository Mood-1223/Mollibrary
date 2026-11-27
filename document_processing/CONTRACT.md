# document_processing 模块契约（子代理开发规范）

设计原理、SQLite schema、事件协议、阶段计划的**权威来源是同目录 `DESIGN.md`**，本文件只规定
「谁写哪个文件、每个函数的精确签名、不得越界做什么」。实现前必须先读 `DESIGN.md` §2 §4 §5 §10。

---

## 通用规则（所有子代理必须遵守）

1. **只创建/修改分配给你的文件**。别人的模块一律不碰；`models.py`/`storage.py` 若需变更，
   写进交付说明的 `CONTRACT_CHANGE_REQUEST` 段，不要自行改。
2. Python ≥ 3.10。核心路径只用 stdlib + `pymupdf` + `ebooklib`。
   重型/可选依赖（`rapidocr`、`rapidocr_onnxruntime`、`onnxruntime`、`openai`、`PIL`）
   必须**函数内惰性 import**，缺失时抛带安装指引的 `RuntimeError`：
   `RuntimeError("缺少 rapidocr，请执行: pip install -r requirements-pdf.txt")`。
3. 面向用户的日志一律 `models.emit_log(msg, level)`（中文），进度 `models.emit_progress(...)`。
   **禁止裸 `print`**（会污染 JSON 事件流）。诊断信息走 `logging` 到 stderr。
4. 每个模块底部提供 `if __name__ == "__main__":` 最小自测入口，能对
   `tests/fixtures/sample_text.pdf` 或 `sample_scanned.pdf` 跑一遍并打印人类可读结果。
5. docstring 用英文，行内注释可中英混合。类型标注必填（`from __future__ import annotations`）。
6. **禁止修改** `DESIGN.md` §10 列出的红线文件。
7. **禁止**在 OCR/提取路径 import `requests` / `httpx` / `aiohttp` / `urllib.request` / `socket`
   （硬性要求 #15，有 AST 测试守着）。
8. **禁止**硬编码任何绝对路径作为默认值（`/usr/bin/...`、`/home/lain/...`、`C:\Program Files\...`）。
   只允许 env → config → `shutil.which` 三级发现。
9. 所有路径参数接受 `str | os.PathLike`，内部统一 `Path`。

---

## 文件归属（互不重叠，可并行）

| 代理 | 独占文件 | 依赖 |
|---|---|---|
| **F0 基础** | `models.py` `config.py` `storage.py` `__init__.py` | 无（最先完成） |
| **A 分析** | `analyzer.py` `extractor.py` `layout_analyzer.py` `header_footer.py` `reading_order.py` | F0 |
| **B 成书** | `chapter_detector.py` `cover.py` `ebook_builder.py` `calibre_adapter.py` | F0 |
| **C OCR** | `ocr_engine.py` `ocr_pymupdf.py` `ocr_cache.py` | F0 |
| **D 校正** | `correction.py` `review_store.py` `proofread_llm.py` `quality_checker.py` | F0 |
| **主会话** | `pipeline.py` `job_manager.py` `cli.py` `make_ebook.py` `DESIGN.md` `CONTRACT.md`、server 集成、前端、测试 | 全部 |

---

## ★ 契约变更记录（F0/A/B 交付后，主会话作为架构方裁定）

**读法**：下面每条都是**已经落进代码**的事实，与本文件后文各模块的原始签名冲突时
**以本节为准**。后文签名块未逐一回填，避免与已交付代码产生第二个真相来源。

### R1 · `models.normalize_for_match`：数字「串」→ 单个 `#`

原来是逐字符替换（`- 7 -` → `-#-`，`- 105 -` → `-###-`）。几百页的书会把同一个
页脚拆成 2~3 个模式，每个都达不到 `min_ratio`，页脚整体漏判 → 整页整页混进正文。
现在用 `\d+` → `#`。守卫：`tests/test_doc_storage.py::test_normalize_for_match`、
`tests/test_doc_header_footer.py::test_detect_finds_page_number_footer_across_varying_digit_widths`。

### R2 · 新增 `models.TextBlock.parse_bbox(raw) -> Optional[tuple[float,float,float,float]]`

`to_row()` 把 bbox 编码成 JSON 文本，这是它的逆运算。容忍 `None` / `''` /
已解码的序列 / 坏 JSON，一律返回 `None`。**调用方必须把 `None` 当「几何未知」，
绝不能当 0**（当成 0 会让页眉页脚分区和段落缝合静默出错）。
C 代理写 OCR 块、D 代理做校正回显时都会用到它。

### R3 · `header_footer.detect_header_footer(pages_blocks, min_ratio, *, page_heights=None)`

新增 keyword-only 的 `page_heights`（每页高度，取自 `PageInfo.height`）。
**pipeline 的 `order` 阶段必须传**：不传时用「最深块的底边」估页高，正文一旦排到
那一行就会被误判成页脚。A 已把这条边界写进测试。

### R4 · `layout_analyzer.LayoutInfo` 追加 3 个带默认值的诊断字段

`has_overlap` / `table_suspicion` / `block_count`，加在契约的 8 个字段**之后**，
位置构造仍然兼容。分栏检测还多了两道闸门（见 DESIGN §7.3），否则单栏书会被误判双栏。

### R5 · `reading_order` 新增跨块段落缝合（`stitch`）

`paragraphs_with_source` / `blocks_to_paragraphs` / `paragraphs_with_anchors` 都新增
keyword-only 的 `stitch: bool = False`；另新增纯函数：

```python
def is_punctuation_only(text: str) -> bool: ...
def text_margins(blocks) -> Optional[tuple[float, float]]: ...   # 版心 (left, right)
def looks_like_heading(text: str) -> bool: ...
def should_stitch(prev, nxt, *, prev_rect, nxt_rect, margins) -> bool: ...
def page_index_from_anchors(para_anchors) -> list[int]: ...      # ★ 见 R6
```

**为什么必须有**：很多 PDF（fpdf2 生成物、部分扫描书）一块就是一行，严格按
「块内合并、块间只排序」会产出**每行一段**——夹具 `sample_text.pdf` 4 页排出 34 段，
在 Kindle 上不可读。缝合后 20 段，去空白逐字符守恒。判据与局限见 DESIGN §7.6.1。
`cfg.stitch_paragraphs`（默认 **True**）控制；`stitch=False` 时行为与交付版完全一致。

### R6 · `reading_order.page_paragraph_index` 改为 `page_index_from_anchors` 的薄封装

页→段落映射**必须由同一份段落列表反推**。缝合会改变段落条数，拿原始块另算一遍
就会与列表不一致，导致**每个章节边界都错位**。新增的
`page_index_from_anchors(para_anchors) -> list[int]` 直接从 anchor（`"{page}:{block_id}"`）
推页号，语义与旧实现一致（无段落的页沿用前一位，长度 = 最大页号 + 1）。

### R7 · `documents.bookmarks` + `storage.set_bookmarks` / `get_bookmarks`

analyze 阶段把 `analyzer.get_metadata().bookmarks`（`[(level, title, page0), ...]`）
存成 `documents.bookmarks`（JSON）。成书阶段从 DB 读，**不重开 PDF**（要求 #9），
`build_epub` 也不必长出书签参数。

```python
def set_bookmarks(conn, doc_id, bookmarks: Optional[list[tuple[int,str,int]]]) -> None: ...
def get_bookmarks(conn, doc_id) -> list[tuple[int,str,int]]: ...   # 缺失/坏数据 → []
```

### R8 · `page_states` 新增 `width` / `height` / `has_images`

`storage.set_page_states_bulk` 会自动落这三列（宽高为 0 时留 NULL）。
order 阶段续跑、页眉页脚判定、以及 D 代理的校正 UI 画块框都靠它，
否则每次都要重开 PDF 跑 `classify_pages`。

### R9 · `SCHEMA_VERSION = 2` + `storage._migrate(conn)`

`init_db()` 现在会在建表后跑一次幂等的 `_migrate()`：读 `PRAGMA table_info`，
缺列就 `ALTER TABLE ADD COLUMN`，**老库数据不丢**。以后每加一列都要同时改
`_DDL` / `_MIGRATIONS` / `SCHEMA_VERSION` / `_*_FIELDS` 白名单 / DESIGN §4。

### R10 · `ebook_builder` 新增两个入口

```python
def paragraphs_from_db(conn, document_id, *, join=True, stitch=False) -> list[tuple[str,str]]: ...
def chapters_from_db(conn, document_id, para_anchors, *, mode="auto") -> list[Chapter]: ...
def build_txt(conn, document_id, out_path, *, stitch=True) -> Path: ...   # ← 已被 R15 扩展
```

`paragraphs_from_db` 现在**一次读全书**（而非逐页），版心分位统计才可信；
它会用 `parse_bbox` 把 bbox 还原进 TextBlock 供缝合使用。
`chapters_from_db` 是「读书签 → 反推 page_para_index → `build_chapters`」的唯一入口，
**`build_epub` / `build_txt` / pipeline 都必须走它**，不要自己调 `build_chapters`
（漏传书签 = 有目录的书永远只能启发式分章）。

### R11 · `reading_order.paragraphs_with_anchors` 另有 `body_only: bool = False`

A 交付时就加了，无害但需登记：默认 `False`，因为过滤是调用方的事
（`ebook_builder` 走 `iter_effective_book(body_only=True)`）。

### R12 · `storage.delete_document_blocks(conn, document_id, *, confirm=False)`

DESIGN §4 原文写「禁止存在 `DELETE FROM ocr_blocks` 的函数」，但「重新分析」确实需要
清空重来。裁定：保留该函数，但**必须显式 `confirm=True`**，否则 `RuntimeError`；
且它连带删除该文档的 `corrections`（否则同名 `block_id` 会被旧校正借尸还魂）。
常规流程永不触发。DESIGN §4 的 API 纪律一节已同步。

---

## ★ 契约变更记录（Z/pipeline 交付后，主会话作为架构方裁定）

> Z 的 10 条 `CONTRACT_CHANGE_REQUEST` 已全部裁定，编号 R13–R19；
> 采纳即生效（源码已改），下面每条都写清「谁必须怎么用」。

### R13 · checkpoint = `storage.<stage>.done` **＋** pipeline 的 `<stage>.scope` 指纹

采纳 CCR-1，不改 storage。`pipeline.scope_fingerprint(cfg, stage)` 按
`_SCOPE_KEYS[stage]` 取该阶段真正会读到的配置子集算指纹，落在
`<checkpoint_dir>/<stage>.scope`；`_checkpoint_done()` 要求 done 标记与指纹**同时**成立。
没有指纹文件的老 checkpoint 视为有效（不做「升级即全部重跑」）。
★ 加阶段或改阶段行为时，**必须**同时检查 `_SCOPE_KEYS`，否则新开关会被旧 checkpoint 永久跳过。
`_SCOPE_KEYS["order"]` 含 `ocr`（见 R17 的续跑陷阱）、含 `min_header_footer_ratio`
与 `remove_headers`（R3）。

### R14 · `storage.update_block_layout_bulk(conn, document_id, page_number, rows)`

`update_block_layout` 的批量版，**一页一个事务**（逐块提交在 400 页扫描书上会慢到不可用）。
`rows` 接受 `(block_id, order_index, block_kind, confidence, lang_hint)` 元组、dict 或
`models.TextBlock`；列值为 `None` 表示「不改这一列」（SQL 用 `COALESCE(?, col)`）。
可写列与单块版**完全同一套白名单**，写入前统一校验 `block_kind ∈ models.BLOCK_KINDS`。
★ 红线不变：这两个函数是 `ocr_blocks` 的**唯一** UPDATE 入口，SQL 里永不出现
`original_text`（`tests/test_doc_storage.py` 用 AST 扫源码守着）。
order 阶段现在每页调一次批量版。

### R15 · `build_txt` 的参数必须与 `build_epub` 一致；DB 章节 vs 显式 mode 的裁定规则

```python
def build_txt(conn, document_id, out_path, *, join=True, stitch=True, mode="auto",
              chapters: list[Chapter] | None = None) -> Path: ...
```

以前 `build_txt` 内部硬编码 `mode="auto"`/`join=True` 并自己重算章节，于是同一本书的
TXT 与 EPUB 会分段不同、章节不同（`--chapters none` 时 TXT 仍然是 4 章）。现在 pipeline
一律显式传 `cfg.join_lines` / `cfg.stitch_paragraphs` / `cfg.chapters` 与 chapters 阶段产物。

`chapters=None` 时两者都走同一个私有入口 `_chapters_preferring_rows(conn, doc_id,
para_anchors, mode=...)`，规则只有三条：

1. 库里有 `source='manual'` 的章节 → **无条件沿用**（人工调整过的目录不能被一次重算冲掉，
   `--from-review` 只跑 epub 阶段全靠它 —— 缺陷 1）；
2. 否则 `mode=='auto'` → 沿用库中章节（auto 的语义就是「用 pipeline 已定下来的结果」）；
3. 否则（用户显式给了 `none`/`bookmarks`/`heuristics`）→ **按 mode 重算**，忽略库中残留。

### R16 · 图注（caption）判据靠**容错重开源 PDF**，不加 schema 列

`classify_block_kinds(..., image_rects=...)` 需要每页的图像矩形。裁定不给 `page_states`
再加一列存 bbox JSON，而是 pipeline 里加 `_page_image_rects(pages)`：只对
`has_images` 为真的页开一次 PDF（`analyzer.document`），把
`extractor.page_image_rects(doc[pn])` 转成 float 元组；任何失败 → `emit_log(..., "warn")`
并返回 `{}`，order 阶段照常跑完（少一个 caption 判据不是致命错误，PDF 可能已被移走）。

### R17 · 新增 `block_kind = "superseded"`：`--ocr force` 的文字层去重

`--ocr force` 时同一页会同时有文字层块与 OCR 块，两者都算正文就成对重复。
删除或改写文字层块违反硬性要求 #5/#7，所以改成**改标注**：被 OCR 取代的文字层块标为
`superseded` —— `body_only=True` 的读取路径（`iter_effective_book` / `paragraphs_from_db`）
排除它，但 `original_text` 与该行记录原样留在库里，把 `block_kind` 改回 `'body'` 即可完全回退。
pipeline 的 `_supersede_textlayer(blocks)` 只在 `cfg.ocr == "force"` **且**该页确实有
`source_type=='ocr'` 的块时生效，且只动仍为 `body` 的文字层块（页眉/页码判定保留）。
★ 续跑陷阱：`ocr` 开关一变，order 必须重跑，否则旧的 `body` 标注会一直生效 ——
这就是 R13 里 `_SCOPE_KEYS["order"]` 含 `ocr` 的原因。
★ 阶段 2 的 OCR 代理：插入 OCR 块后**不要**自己去标 superseded，那是 order 阶段的事。

### R18 · 配置优先级全局唯一口径：命令行 > `--config` JSON > 环境变量 > 默认值

两个入口分工明确，**不要混用**：

* `DocConfig.apply_env()` —— **无条件**用环境变量覆盖当前值（env 赢）。只适合
  「配置还没合并命令行/JSON」的早期阶段。
* `pipeline.fill_env_defaults(cfg)` —— 只补**仍等于 dataclass 默认值**的字段
  （`doc_root` / `tesseract_cmd` / `ebook_convert_cmd` / `ocr_lang` / `ocr_dpi`）。CLI 走这条。

已经合并过命令行/JSON 的配置**不要再调 `apply_env()`**（会让 env 反过来压掉用户显式传的参数）。

### R19 · 级联失效：上游阶段本轮真跑了，下游的旧 checkpoint 一律作废

范围指纹（R13）只能覆盖「配置变了」，覆盖不了「配置没变但**库里的数据**变了」。
实测踩过的场景：`--ocr off` 跑完出书 → 再 `--ocr auto` 续跑，ocr/order 重跑并往库里插了
新块，而 chapters/epub 的指纹一字未变 → 不级联的话产出的书里永远没有 OCR 文本。
`_Runner.run()` 现在维护一个 `dirty` 标志：任一阶段本轮真的执行并 `_mark_done` 后，
它下游所有阶段的 `<stage>.done`/`<stage>.scope` 都被 `_drop_checkpoint` 掉。
`DEFERRED`（层未实现/引擎不可用）**不算**跑了 —— 什么都没写，不该连累下游。

### R20 · OCR 空结果也要进页面缓存（CCR-C3 裁定）

`_st_ocr` 原来只在 `blocks` 非空时 `cache.put`，于是空白页/纯图页每轮续跑都要白付一次
OCR（150dpi 约 2s/页，插图多的书能白烧好几分钟）。「已经识别过、就是没字」是**结论**，
不是「没做」。现在无条件 `cache.put(...)`，配合 `OcrCache.get` 命中零块返回 `[]`（不是 `None`）
的语义，第二轮直接命中。守卫：`tests/test_doc_pipeline.py::test_blank_ocr_page_is_cached_and_not_rescanned`。
★ 识别**抛异常**的页仍然不进缓存（那是 `ocr_state='failed'`，下轮应当重试），两者不要混。

### R21 · `--doc-id` 是文档身份，CLI 不做 sha 归并（CCR-C2 裁定）

`cli.py` 不带 `--doc-id` 时每次生成新 doc_id（新 jobs 目录 + 新 DB 行）—— 这是**既有设计**
（一次新上传 = 一个新文档），不是缺陷。所以「同一条命令跑两遍看断点/缓存命中」在 CLI 上
必须显式带 `--doc-id <首轮 id>`，任务书里那句话已按此更正。
★ 阶段 5 的 WebUI 上传端点要做**反过来的事**：按 `documents.source_sha256` 查重，
同一份 PDF 再上传时返回已有文档（并提示可续跑），不要让用户每点一次上传就多一份重复文档。
CLI 侧不加这个行为（脚本化场景里「每次都是新任务」更可预期）。

### CCR 裁定为「文档义务」而非改码的三条

* **CCR-4**：`chapters_from_bookmarks` 会多产出一个「前言」章（第 1 个书签之前的段落要有
  归属，否则违反段落守恒）→ 章节数 = 书签数 + 1 是**正确**的。已写进 DESIGN §7.5/§7.8。
* **CCR-7**：运行时事件名只有 `stage|progress|log|page|qc|await_review|result|fatal`；
  非运行时的 `stages|capabilities|version` 只出现在 `--list-stages`/`--capabilities`/`--version`。
  已写进 DESIGN §5.3。
* **CCR-8**：`analyzer.classify_pages(on_progress=...)` 的逐页回调 —— 采纳但**推迟到阶段 5**
  （WebUI 要页级进度时再加），现在 analyze 阶段用 `total=页数` 的 stage 事件已够用。

### D 层交付裁定（CCR-D1..D4，阶段 3 后端交付后，主会话作为架构方裁定）

* **CCR-D1 · 采纳并已实现**：`page_states` 加 `review_note TEXT`（**SCHEMA v3**，迁移三件套
  `_DDL` + `_MIGRATIONS` + `SCHEMA_VERSION` + `_PAGE_STATE_FIELDS` 白名单 + DESIGN §4 均已同步）。
  `review_store.flag_page(reason=…)` 现在把原因落库到 `review_note`（部分字段 UPDATE，不动
  `needs_review`/`review_status`）。三者语义独立：`needs_review`=机器判定、`review_status`=人工进度、
  `review_note`=人工「为什么标记」。审核 UI 从 `page_review_bundle.page_state.review_note` 读它。
  测试：`test_doc_storage.py::test_migrate_v2_to_v3_adds_review_note`、
  `test_doc_correction.py::test_flag_page_persists_review_note`。
* **CCR-D2 · 推迟（性能，非阻塞）**：`page_review_bundle` 取 prev/next 目前全量读 `page_states`
  再二分。子代理已修掉其中的**真 bug**（目标页不在列表时 bisect 插入点导致 prev/next 错位）。
  纯性能优化（建议 `storage.page_numbers(conn, doc_id) -> list[int]`）推迟——本地 SQLite 读几百行
  开销可忽略， correctness 已保证。将来真有大部头书卡顿再加该 helper。
* **CCR-D3 · 推迟（性能，非阻塞）**：`iter_effective_book` 无页号过滤，按页校对要整表扫。
  校对默认关闭（要求 #7）且属低频操作，推迟。将来加 `pages=None` 关键字参数即可，不急着改签名。
* **CCR-D4 · 记录约定，不改已交付码**：产物键名存在**有意的边界翻译**——DB 行（`storage.list_outputs`）
  用 `fmt` / `size_bytes`；DESIGN §5.3 事件/结果协议（`pipeline._outputs_payload`、`result.outputs`）
  用 `format` / `size`。二者都不是 bug。★ **阶段 5 的 `/api/doc/*` 路由对前端统一暴露
  `format` / `path` / `size`**（与 SSE `result` 事件同形），在路由层做一次 `fmt→format` 归一，
  不要让前端同时见到两种键。`quality_checker` 已两键兼容（`row.get("fmt") or row.get("format")`）。

### D 层接口签名补记（阶段 5 路由/前端照此调用，已实测）

* `review_store.can_build(conn, document_id) -> tuple[bool, list[str]]` —— ★ **无 mode 参数**，
  从 `documents.mode` 读模式；理由文案里的页码是**人类 1-based**（`第 3 页`），数据字段全 0-based。
* `correction.save_correction(conn, *, document_id, page_number, block_id, text, note=None) -> dict`
  （★ conn 之后全 keyword-only），返回 `{before, after, origin, reverted, deleted, document_id,
  page_number, block_id}`。
* `review_store.page_review_bundle(conn, document_id, page_number)` 的 `blocks` 行里
  `bbox` 与 `provenance` 都是 **JSON 字符串**（前端 `JSON.parse` 或 `models.TextBlock.parse_bbox`）；
  `text_origin ∈ {original, human, llm}`。`stats` 是**该页**口径 `{total, corrected, by_human, by_llm}`；
  全书口径用 `correction.correction_summary(conn, doc_id)`（多一个 `pages_touched`）。

### F 层交付裁定（CCR-F1..F3，阶段 4 Calibre 交付后，主会话作为架构方裁定）

* **CCR-F1 · 采纳为文档义务（不改已交付码）**：`convert_document` **只产文件 + 返回行**
  （`{format,path,size,sha256}`），**入库由 `pipeline._st_convert` 调 `storage.record_output` 完成**。
  §B 伪代码「convert_document -> record_output」指 pipeline 串起两步，不是层自己入库
  （`record_output` 是 `INSERT OR REPLACE`，层若重复入库会用不同 `created_at` 换掉 pipeline 的排序）。
  已写进本文件 `calibre_adapter.py` 节签名注释。
* **CCR-F2 · 采纳并已实现（真 resume bug）**：旧 `_st_convert` 在「要了 azw3/mobi 但零产出」
  （典型：Calibre 缺失）时仍返回 `None` ⇒ 写 `convert.done` ⇒ 装好 Calibre 后 `--resume`
  因 checkpoint 命中**永久跳过** convert，azw3 再也补不出来（实测必须 `--no-resume`）。
  修复：`_st_convert` 末尾加 `if targets and not (set(targets) & self.produced): return DEFERRED`
  ——**只在零产出时** defer（不落 checkpoint）；部分成功（mobi 成了、azw3 挂了）仍落 checkpoint，
  避免 resume 重复转换已成功的格式。退出码仍由 `_finish` 按 `missing` 判 2，语义不变。
  测试：`test_doc_pipeline.py::test_resume_after_calibre_install_produces_azw3`（两轮假层密闭回归）；
  真机复现：`env PATH=/nonexistent-dir … --formats epub,azw3`（convert=skip、无 convert.done、exit 2、EPUB 照出）
  → 恢复 PATH 同 `--doc-id` 续跑（convert=done、补出 azw3 30242B、exit 0）。
* **CCR-F3 · 采纳并已实现（重复 warn）**：旧 `convert_document` 的 `warn()` 闭包既 append 返回值
  又 `emit_log(msg,"warn")`，而 pipeline 对每条返回的 warning 再 `self._warn` ⇒ 同一条
  「未检测到 Calibre…」发**两遍**。修复：层 `warn()` **只 append、不 emit**，pipeline 单点发事件
  （info/progress 事件不在此列，仍由层直接发，pipeline 不重发）。真机验证：缺 Calibre 首轮事件流里
  「未检测到 Calibre」恰好 **1** 次。测试：`test_doc_calibre.py` 两条降级用例改为断言层**不**发 warn 事件。

---

## F0 · 基础层

### `models.py`（stdlib only，任何模块可安全 import）

```python
BLOCK_KINDS   = ("body","header","footer","page_number","caption","unknown",
                 "superseded")        # superseded 见 R17：--ocr force 的文字层去重
PAGE_KINDS    = ("text","scanned","mixed","empty")
SOURCE_TYPES  = ("textlayer","ocr","empty")
DOC_KINDS     = ("text","scanned","mixed","empty")
REVIEW_STATES = ("unreviewed","in_progress","approved","flagged")
DOC_STATES    = ("pending","running","awaiting_review","building",
                 "completed","completed_with_warnings","failed","stopped")
OUTPUT_FORMATS= ("epub","azw3","mobi","txt")
OCR_ENGINES   = ("auto","rapidocr","pymupdf","tesseract","off","force")
CHAPTER_MODES = ("auto","bookmarks","heuristics","llm","none")
STAGES        = ("analyze","extract","layout","ocr","order","chapters",
                 "proofread","epub","convert","qc")

@dataclass
class TextBlock:
    page_number: int                 # 0-based
    block_id: str                    # f"p{page_number:04d}b{idx:03d}"
    original_text: str
    bbox: tuple[float,float,float,float] | None = None
    confidence: float | None = None  # textlayer => 1.0
    source_type: str = "textlayer"   # SOURCE_TYPES
    ocr_engine: str | None = None
    block_kind: str = "body"         # BLOCK_KINDS
    order_index: int = 0
    lang_hint: str | None = None     # "zh"|"en"|"zh-tw"|None
    def to_row(self, document_id: str) -> tuple: ...   # 供 storage.insert_blocks 使用

@dataclass
class PageInfo:
    page_number: int
    page_kind: str                   # PAGE_KINDS
    char_count: int = 0
    has_images: bool = False
    width: float = 0.0
    height: float = 0.0
    order_confidence: float | None = None
    needs_review: bool = False

@dataclass
class Chapter:
    title: str
    level: int = 1
    paragraphs: list[str] = field(default_factory=list)
    page_start: int = 0
    first_block: str | None = None   # f"{page}:{block_id}"
    source: str = "heuristic"        # bookmark|heuristic|llm|manual|single
    def word_count(self) -> int: ...

@dataclass
class DocumentMeta:
    title: str | None = None
    author: str | None = None
    page_count: int = 0
    is_encrypted: bool = False
    has_bookmarks: bool = False
    toc_entries: int = 0
    bookmarks: list[tuple[int,str,int]] = field(default_factory=list)  # (level,title,page0)
    producer: str | None = None
    creation_date: str | None = None
    language: str | None = None

@dataclass
class QcReport:
    score: int = 100
    verdict: str = "pass"            # pass|warn|fail
    checks: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    def to_json(self) -> str: ...
    @classmethod
    def from_json(cls, raw: str) -> "QcReport": ...

# --- 事件协议（见 DESIGN.md §5.3）---
def emit_event(event: str, **data: Any) -> None: ...       # print(json.dumps(...), flush=True)
def emit_stage(stage: str, state: str, total: int|None=None) -> None: ...
def emit_progress(stage: str, done: int, total: int,
                  rate: float|None=None, msg: str|None=None) -> None: ...
def emit_log(msg: str, level: str = "info") -> None: ...
def emit_page(page_number: int, state: str, blocks: int = 0,
              confidence: float|None = None, needs_review: bool = False,
              chars: int = 0) -> None: ...
def emit_qc(report: QcReport) -> None: ...
def emit_result(outputs: list[dict]) -> None: ...
def emit_await_review(msg: str, pages_flagged: int = 0) -> None: ...
def emit_fatal(msg: str, stage: str|None = None) -> None: ...

# --- 通用文本工具（多处复用，放这里避免循环依赖）---
def cjk_ratio(text: str) -> float: ...          # CJK 字符占比 0..1
def guess_lang(text: str) -> str | None: ...    # cjk_ratio>0.2 -> "zh" else "en"; 空 -> None
def normalize_for_match(text: str) -> str: ...  # 数字「串」→单个'#'、去空白、小写（页眉页脚比对用，★ R1）
def is_page_number_line(text: str) -> bool: ... # '- 12 -' / '第12页' / '12' / 'Page 12'
```

### `config.py`

```python
@dataclass
class ProofreadConfig:
    enabled: bool = False            # ★ 默认关闭（DESIGN §7.7）
    backend: str = "ollama"          # ollama | api
    api_base: str | None = None      # ollama 默认 http://127.0.0.1:11434/v1
    api_key: str | None = None
    model_name: str | None = None
    batch_paragraphs: int = 15
    batch_chars: int = 4000
    temperature: float = 0.1
    prompt_ver: str = "v1"
    @classmethod
    def from_dict(cls, d: dict | None) -> "ProofreadConfig": ...

@dataclass
class DocConfig:
    pdf: str = ""
    doc_id: str = ""                          # 空则由调用方生成
    doc_root: str = ""                        # env MOL_DOC_DIR > 默认 <repo>/doc_library
    workdir: str = ""
    output_dir: str = ""
    formats: list[str] = field(default_factory=lambda: ["epub"])
    title: str | None = None
    author: str | None = None
    language: str | None = None
    ocr: str = "auto"                         # OCR_ENGINES
    ocr_lang: str = "chinese+english"         # rapidocr 语言名
    tesseract_lang: str = "chi_sim+eng"       # tesseract -l 参数
    ocr_dpi: int = 200
    tesseract_cmd: str | None = None          # env MOL_TESSERACT_CMD 优先
    sample_chars: int = 60                    # 文字层判定阈值
    min_header_footer_ratio: float = 0.6
    remove_headers: bool = True               # 实为「打标并从正文排除」，不删数据
    join_lines: bool = True
    chapters: str = "auto"                    # CHAPTER_MODES
    chapter_split_chars: int = 0
    proofread: ProofreadConfig = field(default_factory=ProofreadConfig)
    mode: str = "auto"                        # auto | review
    resume: bool = True
    from_review: bool = False                 # 只跑 epub/convert，读 DB 有效文本
    stage: str | None = None                  # 从指定阶段起跑
    proxy: str | None = None
    ebook_convert_cmd: str | None = None      # env MOL_EBOOK_CONVERT 优先
    max_upload_mb: int = 500

    @classmethod
    def from_dict(cls, d: dict) -> "DocConfig": ...
    @classmethod
    def load(cls, path: str | Path) -> "DocConfig": ...
    def apply_env(self) -> "DocConfig": ...   # MOL_DOC_DIR / MOL_TESSERACT_CMD / MOL_EBOOK_CONVERT / MOL_OCR_LANG
    def validate(self) -> list[str]: ...      # 返回错误列表，空=合法
    def resolved_doc_root(self) -> Path: ...
    def resolved_workdir(self) -> Path: ...
    def resolved_output_dir(self) -> Path: ...
    def source_pdf_path(self) -> Path: ...
    def db_path(self) -> Path: ...            # doc_root/documents.db
    def ocr_cache_dir(self) -> Path: ...
    def checkpoint_dir(self) -> Path: ...
    def render_dir(self) -> Path: ...
    def run_log_path(self) -> Path: ...       # jobs/<doc_id>/run.jsonl
    def ensure_dirs(self) -> None: ...
    def to_dict(self) -> dict: ...
    def save(self, path: str | Path) -> None: ...
```

### `storage.py`（唯一 DB 出入口）

```python
SCHEMA_VERSION = 1

def connect(db_path: str | Path) -> sqlite3.Connection: ...
    # 建目录、WAL、busy_timeout=10000、synchronous=NORMAL、foreign_keys=ON、row_factory=Row

def init_db(conn) -> None: ...                # 执行 DESIGN §4 全部 DDL（幂等 CREATE IF NOT EXISTS）

def open_db(db_path) -> sqlite3.Connection: ...   # connect + init_db

# documents
def create_document(conn, *, doc_id, source_pdf, workdir, output_dir, mode="auto",
                    title=None, author=None, language=None) -> dict: ...
def update_document(conn, doc_id, **fields) -> None: ...   # 白名单字段，自动刷 updated_at
def get_document(conn, doc_id) -> dict | None: ...
def list_documents(conn, limit=200) -> list[dict]: ...
def set_document_state(conn, doc_id, state, *, stage=None, error=None) -> None: ...

# jobs
def create_job(conn, *, document_id, kind, config_json, pid=None) -> int: ...
def finish_job(conn, job_id, *, state, exit_code=None) -> None: ...
def list_jobs(conn, document_id) -> list[dict]: ...

# page_states
def upsert_page_state(conn, document_id, page_number, **fields) -> None: ...
def set_page_states_bulk(conn, document_id, pages: list[PageInfo]) -> None: ...
def get_page_state(conn, document_id, page_number) -> dict | None: ...
def list_page_states(conn, document_id, *, filter=None, offset=0, limit=100) -> list[dict]: ...
    # filter: None|'needs_review'|'unreviewed'|'approved'|'flagged'|'scanned'|'text'
def count_pages_by_review(conn, document_id) -> dict[str,int]: ...

# ocr_blocks  —— 只增不改（DESIGN §4 API 纪律）
def insert_blocks(conn, blocks: list[TextBlock], document_id: str) -> int: ...
    # INSERT OR IGNORE；返回实际新增行数；同一页一个事务
def page_blocks(conn, document_id, page_number) -> list[dict]: ...          # 原始行
def effective_blocks(conn, document_id, page_number) -> list[dict]: ...      # 走 v_effective_blocks
def iter_effective_book(conn, document_id, *, body_only=True) -> Iterator[dict]: ...
    # 按 page_number, order_index 顺序产出全书有效块
def block_count(conn, document_id) -> int: ...
def update_block_layout(conn, document_id, page_number, block_id, *,
                        order_index=None, block_kind=None,
                        confidence=None, lang_hint=None) -> bool: ...
    # ★ ocr_blocks 的 UPDATE 入口之一（另一个是下面的批量版）。可写列白名单只有
    #   order_index/block_kind/confidence/lang_hint —— SQL 里永不出现 original_text。
    #   参数为 None 表示「不改这一列」（COALESCE(?, col)）。
def update_block_layout_bulk(conn, document_id, page_number, rows) -> int: ...
    # ★ R14：批量版，**一页一个事务**，order 阶段用这个（逐块提交在 400 页书上太慢）。
    #   rows 元素可以是 (block_id, order_index, block_kind, confidence, lang_hint) 元组、
    #   dict（按列名取）或 models.TextBlock；写入前统一校验 block_kind ∈ models.BLOCK_KINDS。
def delete_document_blocks(conn, document_id) -> int: ...   # 仅供「重新分析」显式调用，需 confirm 参数

# corrections
def upsert_correction(conn, *, document_id, page_number, block_id, corrected_text,
                      corrected_by="human", provenance=None) -> None: ...
def upsert_corrections_bulk(conn, rows: list[dict]) -> int: ...
def delete_correction(conn, document_id, page_number, block_id) -> bool: ...
def delete_corrections_by(conn, document_id, page_number, corrected_by) -> int: ...  # revert_llm
def correction_stats(conn, document_id) -> dict: ...   # {human:int, llm:int, pages_touched:int}

# chapters / outputs / qc
def replace_chapters(conn, document_id, chapters: list[Chapter]) -> int: ...
def list_chapters(conn, document_id) -> list[dict]: ...
def record_output(conn, *, document_id, fmt, path, size_bytes=None, sha256=None) -> int: ...
def list_outputs(conn, document_id) -> list[dict]: ...
def save_qc(conn, document_id, report: QcReport) -> None: ...
def get_qc(conn, document_id) -> QcReport | None: ...

# checkpoints（文件，不在 DB）
def stage_done(cfg, stage: str) -> bool: ...
def mark_stage_done(cfg, stage: str) -> None: ...
def clear_checkpoints(cfg, from_stage: str | None = None) -> None: ...
```

**硬约束**：本文件源码中不得出现 `UPDATE ocr_blocks` 或对 `original_text` 的赋值式 UPDATE。
`tests/test_doc_storage.py` 会 AST 扫描 + 行为断言（重复插入同 block_id 后 original_text 不变）。

---

## A · 分析层

### `analyzer.py`

```python
def open_pdf(path) -> "fitz.Document": ...      # 惰性 import fitz；加密且无密码 -> raise EncryptedPdfError
class EncryptedPdfError(RuntimeError): ...

def get_metadata(pdf_path) -> DocumentMeta: ...
def count_pages(pdf_path) -> int: ...
def classify_pages(pdf_path, sample_chars: int = 60, *, fast_scan_limit: int = 200) -> list[PageInfo]: ...
    # 逐页：文字层可打印字符数（CJK 计 1）>= sample_chars -> "text"
    #        ==0 且有图像 -> "scanned"；==0 无图像 -> "empty"
    #        0 < n < sample_chars 且有图像 -> "mixed"
    # fast_scan_limit: 页数超此值时先抽样 fast_scan_limit//10 页估 doc_kind，再全量分类
def classify_document(pages: list[PageInfo]) -> str: ...    # -> DOC_KINDS
def render_page_png(pdf_path, page_no: int, dpi: int, out_path) -> Path: ...
def page_clip_png(pdf_path, page_no: int, clip: tuple[float,float,float,float],
                  dpi: int, out_path) -> Path: ...           # 混合页局部 OCR 用
def pdf_sha256(pdf_path) -> str: ...
```

### `extractor.py`

```python
def extract_page_blocks(pdf_path, page_no: int) -> list[TextBlock]: ...
    # page.get_text("dict") -> block 级；bbox 取 block["bbox"]；source_type="textlayer"；
    # confidence=1.0；block_id=f"p{page_no:04d}b{i:03d}"；lang_hint=guess_lang(text)
    # 丢弃纯图像 block（block["type"]==1），但记录其 bbox 供 mixed 页使用
def extract_textlayer(pdf_path, pages: list[int] | None = None) -> Iterator[list[TextBlock]]: ...
def image_rects(pdf_path, page_no: int) -> list[tuple[float,float,float,float]]: ...
def textless_regions(pdf_path, page_no: int,
                     min_area_ratio: float = 0.02) -> list[tuple[float,float,float,float]]: ...
    # 图像区域减去文字块 bbox 后的剩余部分（mixed 页只 OCR 这些区域）
```

### `layout_analyzer.py`

```python
@dataclass
class LayoutInfo:
    columns: int                       # 1 | 2
    column_bounds: list[tuple[float,float]]   # 每栏 [x0,x1]
    gutter_x: float | None
    median_line_height: float
    page_width: float
    page_height: float
    has_vertical_cjk: bool
    confidence: float

def detect_columns(blocks: list[TextBlock], page_width: float,
                   min_blocks_per_side: int = 3,
                   min_gutter_ratio: float = 0.03) -> LayoutInfo: ...
    # x 中心直方图找中部空白沟；两侧块数都 >= min_blocks_per_side 才判双栏
def analyze_layout(blocks: list[TextBlock], page: PageInfo) -> LayoutInfo: ...
def detect_vertical_cjk(blocks: list[TextBlock]) -> bool: ...
```

### `header_footer.py`

```python
def detect_header_footer(pages_blocks: list[list[TextBlock]],
                         min_ratio: float = 0.6,
                         *, page_heights: list[float] | None = None,   # ★ R3，pipeline 必须传
                         ) -> tuple[set[str], set[str]]: ...
    # 返回 (header_patterns, footer_patterns)，元素为 normalize_for_match 后的字符串
    # 只考察每页最上方 15% 与最下方 15% 高度内的块
    # 不传 page_heights 时用「最深块的底边」估页高 → 正文排到那一行就会被误判成页脚
def classify_block_kinds(blocks: list[TextBlock], page: PageInfo,
                         headers: set[str], footers: set[str],
                         *, image_rects=None) -> list[TextBlock]: ...
    # 原地设置 block_kind：header/footer/page_number/caption/body
    # ★ 不删除任何块（DESIGN 要求 #7）
    # caption 启发式：紧贴图像下方、短行、以「图/表/Fig/Table」开头
    # ★ R16：image_rects 由 pipeline 的 _page_image_rects() 提供（只对 has_images 的页
    #   重开一次 PDF；取不到就 warn 并传 None，caption 判据降级，绝不 fatal）
def body_blocks(blocks: list[TextBlock]) -> list[TextBlock]: ...   # 过滤出 block_kind=='body'
```

### `reading_order.py`

```python
def assign_order(blocks: list[TextBlock], layout: LayoutInfo) -> list[TextBlock]: ...
    # 排序键 (column_index, y_band, x_left)；y_band = y0 // (median_line_height*0.6)
    # 写回每个 block.order_index（0-based 连续）
def order_confidence(blocks: list[TextBlock], layout: LayoutInfo) -> float: ...
    # 见 DESIGN §7.3 的 1.0/0.8/0.5/0.2 规则
def join_lines(text: str, lang: str | None) -> str: ...
    # CJK：行尾非句末标点 -> 直接相连（不加空格）；句末标点 。！？；…"'） 后断句
    # Latin：加空格相连；行尾 '-' -> 去连字符再连
    # 空行保留为段落分隔
def blocks_to_paragraphs(blocks: list[TextBlock], *, join: bool = True,
                         body_only: bool = False, stitch: bool = False) -> list[str]: ...
    # 每块先 join_lines，再按空行切段；返回非空段落列表（保持 order_index 顺序）
    # body_only=True 丢掉非 body 块；stitch=True 打开跨块段落缝合（★ R5，见 DESIGN §7.6.1）
def paragraphs_with_anchors(blocks: list[TextBlock], *, join: bool = True,
                            body_only: bool = False, stitch: bool = False
                            ) -> list[tuple[str,str]]: ...
    # [(paragraph_text, first_block_anchor)]，anchor = f"{page}:{block_id}"，章节映射用
    # 缝合后的段落保留**第一个**块的 anchor（校正 UI 靠它回跳原文位置）
def page_index_from_anchors(para_anchors: list[tuple[str,str]]) -> list[int]: ...
    # ★ R6：[i] = 第 i 页首个段落在该列表中的下标。必须由**同一份**列表反推，
    #   否则缝合改变段落条数后每个章节边界都会错位。无段落的页沿用前一位。
def page_paragraph_index(blocks, *, join=True, body_only=True, stitch=False) -> list[int]: ...
    # 上者的薄封装（从块直接算），语义一致
def is_punctuation_only(text) -> bool: ...          # ★ R5
def text_margins(blocks) -> tuple[float,float]|None: ...   # 版心 (left, right)；不可信时 None
def looks_like_heading(text) -> bool: ...
def should_stitch(prev, nxt, *, prev_rect, nxt_rect, margins) -> bool: ...
```

---

## B · 成书层

### `chapter_detector.py`

```python
def chapters_from_bookmarks(para_anchors: list[tuple[str,str]],
                            bookmarks: list[tuple[int,str,int]],
                            page_para_index: list[int]) -> list[Chapter]: ...
    # page_para_index[i] = 第 i 页首个段落在 para_anchors 中的下标
def chapters_from_heuristics(para_anchors: list[tuple[str,str]]) -> list[Chapter]: ...
    # 正则见 DESIGN §7.5；首个标题前的内容 -> Chapter("前言", source="heuristic")
def chapters_from_llm(para_anchors: list[tuple[str,str]], complete_fn,
                      max_candidates: int = 200) -> list[Chapter] | None: ...
    # 任何异常/解析失败 -> None（调用方回退）。本模块不 import openai
def build_chapters(para_anchors: list[tuple[str,str]], mode: str = "auto", *,
                   bookmarks=None, page_para_index=None,
                   complete_fn=None) -> list[Chapter]: ...
    # auto: bookmarks 且 len>=3 -> bookmarks，否则 heuristics
    # none: [Chapter("全文", source="single")]
    # 保证：所有段落都被分配到某一章，无遗漏无重复（有测试断言）
    # ★ R10：pipeline / build_epub / build_txt **不要直接调它**，
    #   走 ebook_builder.chapters_from_db —— 它才会带上 DB 里的书签快照与
    #   从同一份 para_anchors 反推的 page_para_index（R6）。
def split_long_chapter(ch: Chapter, max_chars: int) -> list[Chapter]: ...
```

### `cover.py`

```python
def extract_cover(pdf_path, workdir, *, fallback_dpi: int = 150) -> Path | None: ...
    # 优先第 0 页最大内嵌图；第 0 页文字很多则试第 1 页；都没有 -> 渲染第 0 页
    # 输出 workdir/cover.jpg 或 .png；失败返回 None（不抛）
```

### `ebook_builder.py`

> 签名以「★ 契约变更记录」R10 / R15 为准（本节已同步）。

```python
def paragraphs_from_db(conn, document_id: str, *, join: bool = True,
                       stitch: bool = False) -> list[tuple[str,str]]: ...
    # 从 v_effective_blocks 取 body 块（含 bbox）-> 整书一次交给
    # reading_order.paragraphs_with_anchors -> [(paragraph, "page:block_id")]
    # stitch=True 打开跨块段落缝合（R5），bbox 是它的必要条件
def chapters_from_db(conn, document_id, para_anchors, *, mode: str = "auto") -> list[Chapter]: ...
    # ★ 唯一的分章入口：内部读 storage.get_bookmarks（analyze 阶段落的书签快照）
    #   并用 reading_order.page_index_from_anchors(para_anchors) 反推页->段落映射
    #   （R6）。调用方**不要**自己调 chapter_detector.build_chapters。
def build_epub(conn, cfg: DocConfig, document_id: str, out_path, *,
               chapters: list[Chapter] | None = None) -> Path: ...
    # 完整流程：paragraphs_from_db -> _chapters_preferring_rows -> split_long_chapter -> EpubBook
    # chapters 传入时直接用它（pipeline chapters 阶段的产物）；为 None 时走
    # _chapters_preferring_rows（R15）：manual 章节 > mode=='auto' 时沿用库中章节 >
    # 按 cfg.chapters 重算。--from-review / --stage epub 靠 chapters 表的 first_block
    # 锚点在段落列表里定位起点（_chapters_from_rows：锚点失效则钳制到该页首段并 warn，
    # 起点强制单调不减 -> 段落守恒，无遗漏无重复）。
    # metadata(title/author/language 映射见 DESIGN §7.8)、封面、每章 EpubHtml、spine+toc+NCX/Nav
    # 全部文本 html.escape 后进 <p>；UTF-8
    # CSS：Kindle 友好（正文 1em 行高 1.6，无固定宽度，标题不孤行）
def build_txt(conn, document_id: str, out_path, *, join: bool = True, stitch: bool = True,
              mode: str = "auto", chapters: list[Chapter] | None = None) -> Path: ...
    # 无需 Calibre。★ R15：四个参数必须与建 EPUB 时一致，pipeline 显式传
    #   cfg.join_lines / cfg.stitch_paragraphs / cfg.chapters / chapters 阶段产物。
    #   长章切分（chapter_split_chars）是 EPUB 导航层的事，TXT 保持整章。
def language_to_epub(lang: str | None) -> str | None: ...        # zh->zh-CN, zh-tw->zh-TW, en->en
```

### `calibre_adapter.py`

```python
class CalibreNotFound(RuntimeError): ...     # .hint 属性含可操作建议

def find_ebook_convert(override: str | None = None) -> str | None: ...
    # env MOL_EBOOK_CONVERT -> override -> shutil.which("ebook-convert")
    #   -> shutil.which("ebook-convert.exe") -> None
    # ★ 源码中不得出现任何绝对路径字面量
def calibre_version(exe: str) -> str | None: ...
def convert_from_epub(epub_path, fmt: str, out_path, exe: str,
                      *, timeout: int = 1800) -> Path: ...
    # subprocess.run([exe, str(epub), str(out)], capture_output=True, text=True, timeout=timeout)
    # Windows 加 creationflags=CREATE_NO_WINDOW
    # 失败 -> RuntimeError，消息含 stderr 末尾 2000 字符
def convert_document(conn, cfg: DocConfig, document_id: str,
                     formats: list[str]) -> tuple[list[dict], list[str]]: ...
    # 返回 (outputs, warnings)；找不到 calibre 时不抛，只 warning（DESIGN 要求 #11）
    # ★ CCR-F1：层**只产文件 + 返回行**，每行 {"format","path","size","sha256"}；
    #   **入库（record_output）是 pipeline._st_convert 的职责**，层绝不写 outputs 表
    #   （record_output 是 INSERT OR REPLACE，层若重复入库会用不同 created_at 换掉
    #   pipeline 的排序）。§B 伪代码「convert_document -> record_output」指 pipeline
    #   串起这两步，不是层自己入库。
    # ★ CCR-F3：warning 只进返回值，层不 emit_log(warn)；pipeline 对每条返回的 warning
    #   单点 self._warn（避免同一条警告发两遍）。info/progress 事件仍由层直接发。
    # formats 允许混传 ["epub","txt",...]：内部剔除 epub/未知格式、去重保序；永不抛。
```

---

## C · OCR 层

> ★ **本节签名已与 `pipeline.py::_st_ocr`（710-815 行，阶段 1 交付）对齐**。
> pipeline 只用三个东西：`get_engine(cfg)`、`engine.name`、`engine.ocr_page(...)`，
> 外加 `ocr_cache.OcrCache(dir, pdf_sha256_prefix=...)` 的 `get/put`。
> **它自己**负责：页级断点（`page_states.ocr_state/ocr_engine/ocr_dpi/ocr_lang` 四者全等才跳过）、
> mixed 页的 clip 计算（`extractor.textless_regions`）、`_renumber_blocks` 重编 block_id、
> `insert_blocks` 落库、`upsert_page_state` 写统计、`emit_page`/`emit_progress` 发事件。
> 所以 OCR 层**不要碰 DB、不要发事件、不要自己编 block_id**（编了也会被覆盖）。
> `ocr_pages()` 这个批量入口 pipeline **不调用**，保留为可选便利函数即可。

### `ocr_engine.py`

```python
def detect_engines(tesseract_cmd: str | None = None) -> dict: ...
    # {"rapidocr": bool, "pymupdf_ocr": bool, "tesseract": str|None,
    #  "preferred": "rapidocr"|"pymupdf"|"tesseract"|None}

class OcrEngine(ABC):
    name: str        # ★ 必须是 "rapidocr"|"pymupdf"|"tesseract"：pipeline 靠它决定语言串
                     #   格式（tesseract/pymupdf → cfg.tesseract_lang "chi_sim+eng"；
                     #   否则 → cfg.ocr_lang）。写别的名字会让整页识别失败。
    def ocr_image_file(self, img_path, lang: str | None = None) -> list[TextBlock]: ...
    def ocr_page(self, pdf_path, page_no: int, *, dpi: int = 200,
                 lang: str | None = None,
                 clip: tuple|None = None) -> list[TextBlock]: ...
        # clip 单位是 PDF point；None = 整页。识别不到文字返回 []（不要抛）

class RapidOcrEngine(OcrEngine): ...
    # 惰性 import：先试 `from rapidocr import RapidOCR`(3.x)，再试
    # `from rapidocr_onnxruntime import RapidOCR`(1.x)；模块级单例缓存实例（模型懒加载）
    # ★ 3.10.0 实测：调用返回 `RapidOCROutput` 对象（**不是** 1.x 的 (result, elapse) 元组），
    #   字段 boxes(numpy (N,4,2) 四点多边形) / txts(tuple[str]) / scores(tuple[float]) /
    #   elapse / to_json()。**boxes 是渲染图像的像素坐标**，必须除以 dpi/72 才是 PDF point。
    # 结果 -> TextBlock(source_type="ocr", ocr_engine="rapidocr",
    #                   confidence=float(score), bbox=四点多边形的外接矩形, 单位 PDF point)
    # ★ 不要自己重编 block_id（pipeline._renumber_blocks 会按「该页文字层块数」为基数重编，
    #   这样同页重跑 id 完全相同，INSERT OR IGNORE 才挡得住重复）
    # ★ rapidocr 的 logger（名 "RapidOCR"）会往 stderr 打 9 行 INFO；把它降到 WARNING，
    #   否则 DocumentJobManager 的 stderr=STDOUT 合并读会让事件流很吵。禁止改 root logger。

class TesseractCliEngine(OcrEngine): ...
    # subprocess: [tesseract, img, "stdout", "-l", lang, "--psm", "6"]
    # tesseract 二进制发现：cfg.tesseract_cmd -> env MOL_TESSERACT_CMD -> shutil.which
    # 无 bbox/置信度 -> confidence=None（可用 `tesseract ... tsv` 拿，作为可选增强）

def get_engine(cfg: DocConfig) -> OcrEngine | None: ...
    # cfg.ocr == "off" -> None
    # "auto" -> detect_engines()["preferred"]；全不可用 -> None（pipeline 会 warn + DEFERRED）
    # 显式引擎不可用 -> RuntimeError 带安装指引（pipeline 只捕
    #   ImportError/RuntimeError/AttributeError，别的异常会直接 fatal）
def ocr_pages(pdf_path, page_nos: list[int], engine: OcrEngine, cfg: DocConfig,
              cache: "OcrCache | None" = None,
              on_page: "Callable[[int, list[TextBlock]], None] | None" = None
              ) -> dict[int, list[TextBlock]]: ...
    # ⚠ pipeline **不调用**它（它自己逐页跑，好夹带页级断点与 page_states 统计）。
    #   保留为可选便利函数/自测入口即可，不要为了它改变 ocr_page 的语义。
```

### `ocr_pymupdf.py`

```python
class PyMuPdfOcrEngine(OcrEngine): ...
    # 用 fitz 自带 OCR：page.get_textpage_ocr(language=..., dpi=..., full=True)
    # 需要 fitz 编译时带 TESSERACT 支持；不支持 -> 构造时抛 RuntimeError 带说明
    # 语言名映射：cfg.tesseract_lang "chi_sim+eng" -> fitz 需要的 "chi_sim+eng"（同名，直接透传）
def pymupdf_ocr_available() -> bool: ...
def ocr_page_via_pymupdf(pdf_path, page_no: int, *, dpi: int = 200,
                         language: str = "chi_sim+eng") -> list[TextBlock]: ...
```

### `ocr_cache.py`

```python
@dataclass
class CacheEntry:
    page_number: int
    engine: str
    dpi: int
    lang: str
    pdf_sha256_prefix: str      # 前 16 位，防止换了同名 PDF 复用脏缓存
    blocks: list[dict]
    created_at: float

class OcrCache:
    def __init__(self, cache_dir: str | Path, *, pdf_sha256_prefix: str = ""): ...
    def key_matches(self, entry: CacheEntry, engine: str, dpi: int, lang: str) -> bool: ...
    def get(self, page_number: int, engine: str, dpi: int, lang: str) -> list[TextBlock] | None: ...
        # ★ 未命中/文件损坏 → None；**命中但零块 → []**（pipeline 用 `is not None` 判命中，
        #   返回 None 会让「这页本来就识别不出字」每轮都重识别一遍）
    def put(self, page_number: int, engine: str, dpi: int, lang: str,
            blocks: list[TextBlock]) -> Path: ...
    def path_for(self, page_number: int) -> Path: ...     # page_{n:04d}.json
    def stats(self) -> dict: ...                          # {entries:int, hits:int, misses:int, bytes:int}
    def clear(self) -> int: ...
    # 写入用 tmp + os.replace 原子替换；损坏的缓存文件视为 miss 并删除（不抛）
```

---

## D · 校正与质量层

### `correction.py`

```python
def save_correction(conn, *, document_id, page_number, block_id, text,
                    note: str | None = None) -> dict: ...
    # corrected_by="human"；返回 {before, after, origin}
    # ★ 校验 block 存在，不存在 -> KeyError（不允许凭空造块）
def save_corrections_bulk(conn, document_id: str, rows: list[dict]) -> dict: ...
    # rows: [{page_number, block_id, text}]；单事务；返回 {saved, skipped}
def revert_correction(conn, document_id, page_number, block_id) -> bool: ...
def revert_llm_page(conn, document_id, page_number) -> int: ...
def revert_all_llm(conn, document_id) -> int: ...
def diff_block(original: str, corrected: str) -> list[dict]: ...
    # [{op:'equal'|'insert'|'delete'|'replace', text}]，用 difflib.SequenceMatcher
    # 前端高亮对比用
def page_diff(conn, document_id, page_number) -> list[dict]: ...
```

### `review_store.py`

```python
def set_page_review_status(conn, document_id, page_number, status: str) -> None: ...
    # 校验 status in REVIEW_STATES
def mark_page_in_progress(conn, document_id, page_number) -> None: ...
def approve_page(conn, document_id, page_number) -> None: ...
def flag_page(conn, document_id, page_number, *, reason: str | None = None) -> None: ...
def review_progress(conn, document_id) -> dict: ...
    # {total, unreviewed, in_progress, approved, flagged, pct_approved, needs_review_auto}
def next_unreviewed_page(conn, document_id, after: int = -1) -> int | None: ...
def page_review_bundle(conn, document_id, page_number) -> dict: ...
    # {page_state, blocks:[v_effective_blocks 行], prev_page, next_page, stats}
def list_pages_for_review(conn, document_id, *, filter=None, offset=0, limit=50) -> list[dict]: ...
def can_build(conn, document_id) -> tuple[bool, list[str]]: ...
    # mode=='review' 且存在 flagged 页 -> (False, [原因...])；否则 (True, [])
```

### `proofread_llm.py`（可选功能，默认不启用）

```python
SYSTEM_PROMPT_VER = "v1"

def make_complete_fn(cfg: ProofreadConfig, proxy: str | None = None): ...
    # 返回 complete_fn(messages: list[dict], temperature: float|None=None) -> str
    # 惰性 import openai；backend=="ollama" 时 api_key 缺省填 "ollama"
    # 重试 3 次，指数退避 2/4/8s；未配置 -> RuntimeError 带指引
def build_prompt(paragraphs: list[str], lang: str) -> list[dict]: ...
    # system: 只修 OCR 明显错字/漏字/串行；禁止改写、润色、增删语义、翻译；
    #         输出行数必须与输入一致；每行以 "N. " 开头
    # 中英自适应（cjk_ratio 决定用中文还是英文 system prompt）
def parse_numbered_output(raw: str, expected: int) -> list[str] | None: ...
    # 剥 ```fence```；逐行 regex ^\s*(\d+)[.、)]\s*；行数不符 -> None
def proofread_blocks(conn, cfg: DocConfig, document_id: str,
                     page_numbers: list[int] | None = None,
                     *, complete_fn=None,
                     on_progress: "Callable[[int,int],None]|None" = None) -> dict: ...
    # 取 body 块 -> 按 batch_paragraphs/batch_chars 分批 -> LLM -> 解析
    # 解析失败或行数不符 -> 该批全部保留原文（绝不丢字）
    # 结果 upsert_correction(corrected_by="llm", provenance={backend,model,prompt_ver,ts})
    # checkpoint: workdir/checkpoints/proofread_batch_{n}.json，resume 时跳过已完成批
    # 返回 {batches, changed, unchanged, failed_batches, pages}
```

### `quality_checker.py`

```python
def check_document(conn, cfg: DocConfig, document_id: str) -> QcReport: ...
    # 检查项与阈值见 DESIGN §7.10
def check_epub(epub_path) -> dict: ...
    # ebooklib 反读：章节数、是否有 toc、是否 UTF-8、CJK 是否乱码（U+FFFD 计数）
def check_output_pair(epub_path, azw3_path) -> dict: ...
    # azw3 非空、大小合理（> epub*0.3）
def report_to_markdown(report: QcReport) -> str: ...
```

---

## 主会话独占（子代理勿动）

`pipeline.py`、`job_manager.py`、`cli.py`、`make_ebook.py`、`webui/server.py` 集成、
`webui/frontend/**`、全部 `tests/**`、`README*.md`、`docs/**`、`requirements-pdf.txt`、`.gitignore`。

### `pipeline.py` 编排（供理解，不要实现）

```
run(cfg) ->
  ensure_dirs, open_db
  if not cfg.from_review:
      analyze    : open_pdf -> metadata -> classify_pages -> upsert_page_states -> update_document
                   -> storage.set_bookmarks(conn, doc_id, meta.bookmarks)（R7，--stage epub
                      续跑与有书签的书分章都靠这份快照，不要省）
      extract    : text/mixed 页 -> extract_page_blocks -> insert_blocks
      layout     : 每页 detect_columns -> 暂存内存
      ocr        : scanned 页(+mixed 页 textless_regions) -> OcrCache -> insert_blocks
                   （cfg.ocr=='off' 则 skip）
      order      : assign_order + classify_block_kinds(page_heights=..., R3,
                     image_rects=_page_image_rects(pages), R16) + order_confidence
                   -> _supersede_textlayer(blocks)（R17，仅 cfg.ocr=='force' 且该页确有 OCR 块）
                   -> update_block_layout_bulk 每页一次（R14；order_index/block_kind 可写，
                      original_text 永不可写）
                   -> upsert_page_state(needs_review)
      chapters   : paragraphs_from_db(stitch=cfg.stitch_paragraphs) -> chapters_from_db
                   -> replace_chapters（R6/R10：不要自己调 build_chapters）
      proofread  : cfg.proofread.enabled 才跑
      若 cfg.mode=='review' -> emit_await_review + set_document_state('awaiting_review') + return
  else:
      从 DB 读 chapters/页状态（不重新分析）
  epub    : build_epub(..., chapters=chapters 阶段产物) -> record_output
            （formats 含 txt 时 build_txt 用同一套 join/stitch/mode/chapters，R15）
  convert : formats 含 azw3/mobi -> convert_document -> record_output
  qc      : check_document -> save_qc -> emit_qc
  emit_result(outputs)
  set_document_state('completed' | 'completed_with_warnings')
```

每个阶段：`if cfg.resume and _checkpoint_done(cfg, s): skip`（done 标记 **＋** `<stage>.scope`
范围指纹，R13）；结束 `_mark_done(cfg, s)` 同时写指纹。
★ **R19 级联失效**：任一阶段本轮真的跑了（`_mark_done`），它下游所有阶段的旧 checkpoint
立刻作废 —— 指纹只管「配置变了」，管不了「配置没变但库里的数据变了」。`DEFERRED`
（层未实现/引擎不可用）不算跑了，不触发级联。
SIGINT handler：写 checkpoint → `emit_log("收到中断信号，已保存进度","warn")` → `sys.exit(130)`。

> 注意：`order` 阶段需要更新 `ocr_blocks.order_index` / `block_kind`。
> 这不违反「original_text 不可变」，但 `storage.py` 只提供两个 ocr_blocks UPDATE 入口：
> `update_block_layout(conn, document_id, page_number, block_id, *, order_index, block_kind)`
> 与它的批量版 `update_block_layout_bulk(conn, document_id, page_number, rows)`（R14，
> 一页一个事务，order 阶段用的就是它），两者的 SQL 中都不得出现 `original_text`。
> —— 这两个函数属于 F0，已交付。
