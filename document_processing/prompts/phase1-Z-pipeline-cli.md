# 任务：实现 document_processing 编排层与 CLI（阶段 1 收口）

你在 `/home/lain/Desktop/Mollibrary` 仓库中工作。基础层、分析层、成书层**均已实现并通过测试**。
现在把它们串成一条可运行的流水线，并给出 CLI 入口，完成阶段 1 的验收目标：

> `python make_ebook.py --pdf tests/fixtures/sample_text.pdf --formats epub --ocr off`
> 产出结构正确、目录正确、中文不乱码的 EPUB。

## 必读

1. `document_processing/DESIGN.md` §3 §4 §5 §7 §9（阶段 1 验收门）§10
2. `document_processing/CONTRACT.md` 通用规则 + **文末「主会话独占」段的 `pipeline.py` 编排伪代码**（这是权威流程）
3. **全部已交付源码**（这是事实来源，签名一律以实际代码为准，不要照抄 CONTRACT 的设想）：
   ```
   .venv/bin/python -c "
   import inspect, document_processing as dp
   for m in ['models','config','storage','analyzer','extractor','layout_analyzer','header_footer','reading_order','chapter_detector','cover','ebook_builder']:
       mod = __import__('document_processing.'+m, fromlist=['x'])
       print('='*20, m)
       print([n for n,o in vars(mod).items() if inspect.isfunction(o) and not n.startswith('_')])
   "
   ```
   逐个模块 `inspect.signature` 确认真实签名后再调用。**签名对不上就按实际代码来**，并在交付说明里指出契约偏差。
4. `webui/server.py` 的 `TaskManager`（第 235 行起）—— 你要写的 `job_manager.py` 是它的**并列兄弟**，
   本阶段先不写 job_manager，但要理解 `make_ebook.py` 的 stdout 会被它按 JSON 行解析。

## 你要创建的文件（只准这些）

- `document_processing/pipeline.py`
- `document_processing/cli.py`
- `document_processing/__main__.py`（`from document_processing.cli import main; main()`）
- `make_ebook.py`（仓库根，镜像 `make_book.py` 的 3 行写法）
- `tests/test_doc_pipeline.py`

> `job_manager.py`、`calibre_adapter.py`、`quality_checker.py`、OCR 层、校正层、server 集成、前端
> **都不属于本阶段**，不要创建。（OCR/quality_checker 若已存在则正常接入；不存在则让对应阶段 skip。）

## 你可以修改的文件（只做必要追加）

- 无。若发现已交付模块有 bug 阻塞流水线：**优先在 `pipeline.py` 里绕过并记录**；
  只有确实是该模块的 bug 且无法绕过时，才最小化修改它，并在交付说明中**单独列出改了什么、为什么**。

## 绝对禁止

- 禁止修改 `book_maker/**`、`make_book.py`、`bootstrap.py`、`requirements.txt`、`webui/**`、
  `config.json`、`pyproject.toml`（`[tool.pytest.ini_options]` 已由前序代理加好）。
- 禁止把 `pdf` 加进 `webui/server.py` 的 `SUPPORTED_EXT`，禁止注册 `BOOK_LOADER_DICT` 条目。
- 禁止 import `requests`/`httpx`/`aiohttp`/`socket`。
- 禁止硬编码绝对路径默认值。
- 禁止裸 `print`（协议外输出会破坏 JSON 事件流）；诊断走 `logging` → stderr。

## ★ 集成缺陷与新增义务

**先读 `CONTRACT.md` 开头的「★ 契约变更记录（R1–R12）」**——那是 F0/A/B 交付后主会话
作为架构方裁定的既成事实，与本文件其余部分冲突时以它为准。下面几条直接决定你的实现。

### 缺陷 1（**已修复**）：EPUB 阶段拿不到 PDF 书签

主会话已按 **R7 + R10** 修好：
- `documents.bookmarks` 列 + `storage.set_bookmarks/get_bookmarks`；
- `ebook_builder.chapters_from_db(conn, document_id, para_anchors, *, mode)` 是
  「读书签 → 用 `reading_order.page_index_from_anchors(para_anchors)` 反推页→段落映射
  → `chapter_detector.build_chapters(..., bookmarks=, page_para_index=)`」的**唯一入口**，
  `build_epub` / `build_txt` 都已改走它。
- 守卫测试：`tests/test_doc_reading_order.py::test_chapters_from_db_uses_persisted_bookmarks`。

**你仍须做两件事**：

1. `analyze` 阶段拿到 `analyzer.get_metadata(cfg.pdf)` 后，**立刻**
   `storage.set_bookmarks(conn, document_id, meta.bookmarks)`。
   漏了这一步，后面所有阶段都只能启发式分章。
   `tests/fixtures/sample_text.pdf` 带 3 个真实书签（`pdf.start_section` 生成），
   这是 DESIGN §7.5「书签优先」的主路径，**不能退化**。

2. `chapters` 阶段：`para_anchors = ebook_builder.paragraphs_from_db(conn, doc_id,
   join=cfg.join_lines, stitch=cfg.stitch_paragraphs)`，然后
   `chapters = ebook_builder.chapters_from_db(conn, doc_id, para_anchors, mode=cfg.chapters)`
   → `storage.replace_chapters(...)`。`emit_log` 报告「章节来源：bookmark/heuristic/single，共 N 章」。
   **不要自己调 `chapter_detector.build_chapters`**（会漏书签、漏 page_para_index）。

   resume 从中间起跑时 DB 里已有书签快照，**不需要**重开 PDF —— 这正是 R7 的目的。

3. `build_epub` 增加**可选关键字参数** `chapters: list[Chapter] | None = None`：
   - 传了就直接用（pipeline 正常路径，避免与 `chapters` 阶段算两遍）。
   - 没传则**优先从 DB 复原**：`storage.list_chapters(conn, document_id)` 非空时，
     用每章的 `first_block` 锚点（`"{page}:{block_id}"`）在 `para_anchors` 里定位切点，
     把段落按锚点区间分配给各章（复用 `models.Chapter`，带 DB 里的 title/level/source/page_start）。
     锚点找不到时钳制到最近位置并 `emit_log(..., "warn")`，**必须保证段落守恒**（无遗漏无重复）。
     这条让 `--from-review` 只跑 epub 阶段时也能拿到正确章节，并且**尊重用户手工调整过的章节**
     （`source='manual'`）——直接重算会把它丢掉。
   - DB 里也没有章节时才退回 `chapters_from_db(...)`。
   **改 `ebook_builder.py` 本次特批**（集成缺陷而非新需求），但改动要最小化，
   且必须让 `tests/test_doc_epub.py` 原有测试继续全绿。

4. 在 `tests/test_doc_pipeline.py` 里加**针对性断言**：
   对 `sample_text.pdf` 跑完整流水线后，`storage.list_chapters` 的章节 `source` 必须是
   `"bookmark"`（不是 `"heuristic"`），章节数与 `get_metadata().bookmarks` 的顶层书签数一致，
   且反读 EPUB 的目录标题与书签标题逐一对应。
   再加一条：`--from-review` 路径下（先 mode=review 跑完、再 from_review 建书）章节 source 仍是 `"bookmark"`。

### 缺陷 2：封面路径没有配置项

`ebook_builder` 固定探测 `<workdir>/cover.jpg|png`（与 `cover.extract_cover` 的输出契约一致）。
所以 pipeline 必须调 `cover.extract_cover(cfg.pdf, cfg.resolved_workdir())`，**workdir 参数要与
`ebook_builder` 探测的目录一致**。跑通后确认 EPUB 里真的有封面（`read_epub` 后检查 `book.get_item_with_href`
或 zip 里存在 cover 项）。若不一致，改 pipeline 的调用参数，**不要改 ebook_builder 的探测逻辑**。

### 缺陷 3：`build_epub` / `build_txt` 不落库

它们**不**调 `replace_chapters` / `record_output`（避免与编排层双写）。
所以 pipeline 必须自己负责：`chapters` 阶段 `replace_chapters`、`epub` 阶段 `record_output`。
（本提示词的实现要点里已写明，这里再强调一次。）

### 缺陷 4（**已确认为设计，不是缺陷**）：章节标题段落会被渲染两次

为满足「段落守恒」硬断言，`Chapter.paragraphs[0]` 保留了标题段落本身，
`ebook_builder._chapter_xhtml` 在渲染层跳过与章标题相等的首段（切分后的子章用 `base_title` 比对）。
→ 你的 pipeline 不要对此做额外处理，但 `tests/test_doc_pipeline.py` 断言 EPUB 正文时要知道：
**标题以 `<h1>/<h2>/<h3>` 出现，不作为 `<p>` 重复出现**。加一条断言确认没有重复。
QC 若断言「EPUB 文本 ⊇ DB 段落」，标题要算作 `h*` 而不是 `p`（见 DESIGN §7.8）。

### 新增义务 5（R3）：`order` 阶段必须传 `page_heights`

```python
headers, footers = header_footer.detect_header_footer(
    per_page_blocks, min_ratio=cfg.min_header_footer_ratio,
    page_heights=[p.height for p in page_infos])
```
不传的话它用「最深块的底边」估页高，正文一旦排到那一行就会被误判成页脚。

### 新增义务 6（R8）：`analyze` 阶段必须落页面几何

`analyzer.classify_pages()` 返回的 `PageInfo` 已带 `width/height/has_images`，
`storage.set_page_states_bulk(conn, document_id, page_infos)` 会自动落库。
**不要**自己拼 `upsert_page_state` 而漏掉这三列——order 阶段续跑和校正 UI 画框都靠它。

### 新增义务 7（R5）：段落缝合要全链路一致，且要能被关掉

`cfg.stitch_paragraphs` 默认 `True`。凡是「从块重建段落」的地方都必须传同一个值：
`chapters` 阶段、`epub` 阶段、`txt` 输出。**一处开一处关会让章节边界整体错位。**
`cli.py` 提供 `--no-stitch`（`store_true` → `cfg.stitch_paragraphs = False`）
与 `--stitch/--no-stitch` 的 JSON 配置项，方便对照排查。
`tests/test_doc_pipeline.py` 加一条：同一份 DB 分别用 `stitch=True/False` 建 TXT，
去空白后**逐字符相同**（要求 #7：缝合只接断行，绝不改字）。

---

## 实现要点

### `pipeline.py`

按 CONTRACT 文末的编排伪代码实现，特别注意：

```python
def run(cfg: DocConfig) -> int:      # 返回进程退出码：0 成功 / 2 部分失败 / 130 中断 / 1 致命
```

1. **初始化**：`cfg.apply_env()` → `cfg.validate()`（有错则 `emit_fatal` + return 1）→ `cfg.ensure_dirs()`
   → `storage.open_db(cfg.db_path())` → 若无 doc_id 则生成 uuid4().hex 并 `create_document`。
2. **阶段循环**：遍历 `models.STAGES`，每阶段：
   - `if cfg.resume and storage.stage_done(cfg, stage)` → `emit_stage(stage, "skip")`，continue
   - `if cfg.stage and STAGES.index(stage) < STAGES.index(cfg.stage)` → skip（`--stage` 指定起跑点）
   - 本阶段不在本次运行范围内（如 `cfg.ocr=="off"` 时的 `ocr`、`proofread.enabled=False` 时的 `proofread`、
     `formats` 无 azw3 时的 `convert`）→ `emit_stage(stage, "skip")` + `mark_stage_done`
   - 否则 `emit_stage(stage,"start",total=...)` → 执行 → `emit_stage(stage,"done")` → `mark_stage_done(cfg, stage)`
   - 任一阶段抛异常 → `emit_fatal(str(e), stage=stage)` + `set_document_state(...,'failed',error=...)` + return 1
3. **各阶段职责**（严格按 DESIGN §7 与 CONTRACT 伪代码）：
   - `analyze`：`open_pdf` / `get_metadata` / `classify_pages` / `classify_document` →
     `set_page_states_bulk`（★ R8：它会自动落 `width/height/has_images`，别自己拼 upsert 漏掉）→
     ★ **`storage.set_bookmarks(conn, doc_id, meta.bookmarks)`**（R7；漏了后面只能启发式分章）→
     `update_document(page_count, doc_kind, is_encrypted, title, author, source_sha256)`。
     加密 → `EncryptedPdfError` → fatal。
     进度：`emit_progress("analyze", i, n)` 每 20 页一次。
   - `extract`：对 `page_kind in ("text","mixed")` 的页 `extract_page_blocks` → `insert_blocks` →
     `upsert_page_state(extract_state="done", char_count=..., block_count=...)`。逐页 `emit_progress`。
   - `layout`：对每页（含 OCR 后的页）`analyze_layout` → 结果暂存内存 dict `{page_no: LayoutInfo}`。
     若 resume 从中间起跑导致内存里没有 LayoutInfo，**在这一阶段重算**（它很便宜，不落库）。
   - `ocr`：`cfg.ocr=="off"` → skip。否则 `get_engine(cfg)`；
     目标页 = `page_kind=="scanned"` 的全部页 + `page_kind=="mixed"` 的页（后者用 `textless_regions` 局部 OCR）。
     引擎为 None（找不到任何引擎）→ `emit_log("未找到可用 OCR 引擎，已跳过 OCR 阶段","warn")` + skip，**不 fatal**
     （文字层页面仍可出书）。
     逐页 `insert_blocks` + `upsert_page_state(ocr_state="done", ocr_engine=..., ...)` + `emit_page(...)`。
     **OCR 层若尚未实现**（`ImportError`）→ `emit_log("OCR 层未实现，跳过","warn")` + skip。
   - `order`：对每页取 `page_blocks` → `assign_order` → `classify_block_kinds`（用全书 `detect_header_footer` 结果）
     → `storage.update_block_layout(order_index=..., block_kind=...)` →
     `upsert_page_state(order_confidence=..., needs_review=order_confidence<0.6)`。
     ★ 注意：`header_footer.detect_header_footer` 需要**全书**的块，所以先一次性把全书块读进内存分组，
     算出 header/footer 模式集，再逐页打标。**逐页提交事务**，不要全书一个大事务。
     ★ R3：必须传 `page_heights=`。页高优先取 `analyze` 阶段留在内存里的 `PageInfo.height`；
     内存没有（resume 从 `order` 起跑）就读 `storage.list_page_states(conn, doc_id)` 的 `height` 列
     （R8 已把它落库了）。**两者都拿不到时才**省略该参数让它自己估。
     `classify_block_kinds(blocks, page, headers, footers)` 需要一个带 `height` 的 `PageInfo`，
     同理可由 `page_states` 的 `width/height/page_kind` 复原，不必重开 PDF。
   - `chapters`：★ R10 —— 走 `ebook_builder` 的两个入口，**不要**自己调 `chapter_detector.build_chapters`：
     ```python
     para_anchors = ebook_builder.paragraphs_from_db(
         conn, doc_id, join=cfg.join_lines, stitch=cfg.stitch_paragraphs)
     chapters = ebook_builder.chapters_from_db(conn, doc_id, para_anchors, mode=cfg.chapters)
     storage.replace_chapters(conn, doc_id, chapters)
     ```
     `chapters_from_db` 内部会从 DB 读书签（R7）并用 `reading_order.page_index_from_anchors`
     从**这一份** `para_anchors` 反推页→段落映射（R6）——自己另算一遍会让每个章节边界错位。
     `emit_log` 报告章节数与来源。
   - `proofread`：`cfg.proofread.enabled` 为假 → skip。为真但 `proofread_llm` 未实现 → warn + skip。
   - **`cfg.mode=="review"` 且非 `from_review`** → `emit_await_review(...)` +
     `set_document_state('awaiting_review')` + `mark_stage_done(cfg,"chapters")` + **return 0**（不建书）。
   - `epub`：`build_epub(conn, cfg, doc_id, out_path, chapters=<内存里有就传，没有就 None>)`
     → `record_output(fmt="epub", ...)`。
     传 `None` 时 `build_epub` 会自己从 DB 复原章节（缺陷 1 第 3 条），所以 resume 直接跑 `epub` 也正确。
     `formats` 含 `txt` 则再 `build_txt(conn, doc_id, out, stitch=cfg.stitch_paragraphs)`
     ★ 真实签名带 `stitch` 关键字参数，**必须显式传 `cfg.stitch_paragraphs`**，
     否则 TXT 与 EPUB 的分段会不一致（R5「全链路一致」）。
   - `convert`：`formats` 含 azw3/mobi 时才跑。`calibre_adapter` 未实现 → `emit_log(...,"warn")` + skip；
     已实现 → `convert_document(...)`，找不到 Calibre 时只 warning（DESIGN 要求 #11）。
   - `qc`：`quality_checker` 未实现 → skip；已实现 → `check_document` → `save_qc` → `emit_qc`。
4. **封面**：在 `epub` 阶段前调 `cover.extract_cover`（它属于成书层，已实现），
   把返回路径写进 `cfg`（或作为参数传给 `build_epub`）。**按 `build_epub` 的真实签名来**。
5. **SIGINT**：注册 handler → 写当前阶段 checkpoint（不 mark_done）→
   `emit_log("收到中断信号，已保存进度，可用 --resume 继续","warn")` → `set_document_state('stopped')` → `sys.exit(130)`。
6. **run.jsonl**：把本次运行发出的**全部事件**同时追加写到 `cfg.run_log_path()`。
   实现方式：在 `pipeline` 里包一层 `_emit(fn)`，或用 `contextlib.redirect_stdout` 配合 tee。
   **推荐**：给 `models` 加一个可选的事件 sink 回调是不可行的（不能改 models.py），
   所以在 pipeline 里自己维护一个 `TeeStdout` 上下文管理器：进入时替换 `sys.stdout` 为一个
   同时写原 stdout 与 run.jsonl 的对象，退出时还原。注意 `emit_*` 用的是内建 `print`，
   它读的是 `sys.stdout`，所以替换 `sys.stdout` 有效。
7. 结束时 `emit_result(outputs)`（`outputs` 从 `storage.list_outputs` 取）+
   `set_document_state('completed' | 'completed_with_warnings')`。有 warning 的判定：
   qc verdict != 'pass'、或 convert 被跳过但 formats 里要了 azw3、或存在 needs_review 页。

### `cli.py`

```python
def build_parser() -> argparse.ArgumentParser
def main(argv: list[str] | None = None) -> int
```

参数（中文 help）：
```
--pdf PATH            必填（--from-review 时可省，用 --doc-id 定位）
--doc-id ID
--config PATH         JSON 配置文件，读成 DocConfig（与 make_book.py 的 --config 语义一致）
--output-dir PATH     --workdir PATH      --doc-root PATH
--formats epub,azw3   逗号分隔，默认 epub
--title / --author / --language
--ocr auto|rapidocr|pymupdf|tesseract|off|force     默认 auto
--ocr-lang / --tesseract-lang / --ocr-dpi / --tesseract-cmd
--chapters auto|bookmarks|heuristics|llm|none
--chapter-split-chars N
--no-stitch                           关掉跨块段落缝合（R5；默认开，用于对照排查碎段问题）
--mode auto|review
--proofread / --no-proofread          默认 --no-proofread（★ 硬性要求 #7）
--proofread-backend ollama|api --proofread-model NAME --proofread-api-base URL --proofread-api-key KEY
--resume / --no-resume                默认 resume
--from-review                         只跑 epub/convert，读 DB 有效文本
--stage NAME                          从指定阶段起跑
--list-stages                         打印 STAGES 后退出
--info                                打印能力探测（各依赖是否可用、calibre/tesseract 是否可发现）后退出
--version
```
- 优先级：命令行 > `--config` JSON > 环境变量 > 默认值。
- `main()` 里 `sys.exit(run(cfg))`；**捕获所有异常**转成 `emit_fatal` + 退出码 1，不让 traceback 污染 stdout。
- `--info` 的输出也要走 `emit_event`（保持协议一致），额外 `emit_event("capabilities", **caps)`。

### `make_ebook.py`（仓库根）
镜像 `make_book.py`：
```python
from document_processing.cli import main

if __name__ == "__main__":
    main()
```
（`make_book.py` 实际写法请先 `cat make_book.py` 照抄风格。）

### `tests/test_doc_pipeline.py`
全部离线、`--ocr off`、无需 Calibre、无需网络，总耗时 < 120s。必测：
1. **端到端**：`sample_text.pdf` → `run(cfg)` 返回 0 → `outputs` 里有 epub → 文件存在、`zipfile.is_zipfile`、
   `ebooklib.read_epub` 反读章节数 > 1、目录非空、中文不乱码、**页眉页脚文本不在正文里**。
2. **事件协议**：捕获 stdout（`capsys` 或 tee 到 StringIO），断言**每一行都是合法 JSON**，
   都含 `event` 字段，`event` 取值都在协议白名单内，
   `stage` 事件的 stage 名都在 `models.STAGES` 内，且出现 `result` 事件。
   ★ 这条测试是 server 能解析的前提，必须严格。
3. **run.jsonl** 被写出且行数 >= stdout 事件行数。
4. **checkpoint/resume**：跑完一次 → `stage_done(cfg,"epub")` 为真 →
   再跑一次（`resume=True`）→ 断言 `stage` 事件里 epub 是 `"skip"`，且最终产物仍正确。
5. **`--stage` 起跑点**：`cfg.stage="epub"` 时 analyze/extract 等被 skip。
6. **mode=review**：跑到 chapters 后发 `await_review` 事件、文档状态 `awaiting_review`、**不产出 epub**。
7. **from_review**：接上一步，写一条 human 校正，再以 `from_review=True` 跑 →
   产出 epub 且反读后含校正文本、`original_text` 在 DB 里未变。
8. **加密/不存在的 PDF** → 返回非 0 且有 `fatal` 事件，不抛未捕获异常。
9. **原文不可变（端到端证据）**：跑完整条流水线后，断言
   `SELECT COUNT(*) FROM ocr_blocks` > 0，且对任一 block，
   其 `original_text` 与从 PDF 重新提取的同 block_id 文本一致。
10. `cli.main(["--pdf", ..., "--formats","epub","--ocr","off","--doc-root",str(tmp_path)])` 返回 0；
    `--list-stages`、`--info` 正常退出。

## 完成前必须执行（全绿才算完成）

```
.venv/bin/python -m pytest tests/test_doc_pipeline.py -q
.venv/bin/python -m pytest tests/ -q --ignore=tests/test_integration.py     # 全部单元测试，零回归
.venv/bin/python make_ebook.py --pdf tests/fixtures/sample_text.pdf --formats epub --ocr off --doc-root /tmp/mol-e2e
.venv/bin/python make_ebook.py --info
.venv/bin/python make_ebook.py --list-stages
ls -la /tmp/mol-e2e/jobs/*/out/    # 确认 EPUB 真的产出了
.venv/bin/pip check
```
把最后那条 EPUB 产出的 `ls` 结果与 `--info` 输出原样贴进交付说明。

## 交付说明（最后输出，中文）

1. 创建/修改的文件清单。
2. **各模块真实签名与契约的偏差点**（你实际调用时发现的差异）—— 这对后续阶段很重要。
3. 端到端命令的真实输出（事件流样例 10 行 + EPUB 产物 ls + 反读到的章节标题）。
4. 测试结果（通过/失败数）。
5. 已知缺陷与未完成项（例如 OCR 层尚未接入、qc 尚未接入），明确写清阶段 2 需要补什么。
6. `CONTRACT_CHANGE_REQUEST`。
