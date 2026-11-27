# 任务：实现 document_processing 校正层与质量检查（代理 D，阶段 3 后端部分）

你在 `/home/lain/Desktop/Mollibrary` 仓库中工作。基础层、分析层、成书层、编排层、OCR 层均已交付。
本次实现**人工校正后端**与**质量检查**：这是「OCR 原文永不被覆盖」这条硬性要求的最后落地点。

## 必读

1. `document_processing/DESIGN.md` §2（要求 #5 #6 #7）§4（Schema 与 storage API 纪律）§6 §7.7 §7.10
2. `document_processing/CONTRACT.md` 通用规则 + **「D · 校正与质量层」** 段
3. 已交付源码（**签名以实际代码为准**，先用 `inspect.signature` 摸清）：
   `models.py`（`QcReport`/`REVIEW_STATES`/`cjk_ratio`/`emit_*`）、`config.py`（`ProofreadConfig`/`DocConfig`）、
   `storage.py`（`upsert_correction`/`delete_correction`/`delete_corrections_by`/`effective_blocks`/
   `iter_effective_book`/`upsert_page_state`/`list_page_states`/`count_pages_by_review`/`save_qc`/`get_qc`/
   `correction_stats`/`list_chapters`/`list_outputs`/`get_document`）、
   `reading_order.py`（`blocks_to_paragraphs`）、`ebook_builder.py`（`paragraphs_from_db`）

## 环境事实

- venv `.venv/bin/python`（3.12.3）。protobuf 已钉 4.25.9，**装任何包后必须 `pip check` +
  `python -c "import google.generativeai, proto, onnxruntime"` 双栈验证**；装包用 `export https_proxy=http://127.0.0.1:7890`。
- Ollama 在 `http://127.0.0.1:11434`（OpenAI 兼容 `/v1`），本地有 `qwen3-4b` 等小模型。
  **测试中不得真的调用 Ollama**，一律用注入的假 `complete_fn`。
- `openai 1.30.3` 已装。

## 编排层集成事实（主会话已用 inspect.signature 核对，照着写少踩坑）

**pipeline 只调用你两个模块，且都是三个位置参数**（签名必须与此完全一致）：

```python
proofread_llm.proofread_blocks(conn, cfg, doc_id)      # _st_proofread，返回 stats dict
quality_checker.check_document(conn, cfg, doc_id)      # _st_qc，返回 models.QcReport
```

- `_st_qc` 拿到 report 后会 `storage.save_qc(conn, doc_id, report)` + `models.emit_qc(report)`，
  所以 `check_document` **必须返回 `models.QcReport` 实例**（`emit_qc` 依赖其字段）。
- ★ **交付 `quality_checker.py` 后，`lazy_layer("quality_checker")` 不再返回 None ⇒ 每一个跑到
  qc 阶段的 pipeline 测试都会真的执行 `check_document`。** 因此：(a) 绝不能裸 `print`
  ——stdout 是 JSON 事件协议，`tests/test_doc_pipeline.py::run_capture` 逐行断言以 `{` 开头，
  一行杂音就是回归；要发事件只能用 `models.emit_*`。(b) 健康文档不得抛未捕获异常。
  (c) verdict=fail/warn 只触发 `self._warn`，**不**改变退出码（退出码只看「要了却没拿到的格式」）。
- pipeline **不** import/调用 `review_store` 或 `correction`（已 grep 确认）。这两个模块服务于
  主会话后续要写的 `/api/doc/*` REST 路由与 `DocumentReview.vue`，签名只需满足 CONTRACT「D」段。
- `tests/test_doc_pipeline.py::test_review_gate_sits_after_proofread` 已被主会话改成**注入假
  proofread 层**（密闭，不连 Ollama）。它注入的假模块 `proofread_blocks(conn, cfg, doc_id)` 就是
  上面这个位置签名 —— 你的真实函数签名必须与之一致，否则该测试与 pipeline 都会 TypeError。

**实测数据形状（直接可用，别再猜）：**

- `ProofreadConfig()` 字段：`enabled=False, backend='ollama', api_base=None, api_key=None,
  model_name=None, batch_paragraphs=15, batch_chars=4000, temperature=0.1, prompt_ver='v1'`。
  ★ 模型字段名是 **`model_name`** 不是 `model`；`cfg.checkpoint_dir()` 存在。
- `models.QcReport(score=100, verdict='pass', checks={}, warnings=[], errors=[])`（dataclass，
  `checks`/`warnings`/`errors` 是 default_factory）。`models.REVIEW_STATES =
  ('unreviewed','in_progress','approved','flagged')`。
- `v_effective_blocks` 行（`effective_blocks` / `iter_effective_book` 产出）列：
  `document_id, page_number, block_id, order_index, original_text, corrected_text,
  corrected_by, provenance, effective_text, text_origin, bbox, confidence, source_type,
  block_kind, lang_hint`。★ `text_origin ∈ {'original','human','llm'}`
  （SQL：`CASE WHEN c.block_id IS NULL THEN 'original' ELSE c.corrected_by END`）。
  proofread「跳过人工已校正块」就是筛 `text_origin in ('original','llm')`。
  注意视图**不含** `ocr_engine`/`created_at`（它们在 ocr_blocks 里但没 SELECT 进视图）。
- `storage.correction_stats(conn, doc_id)` 返回 **`{"human": n, "llm": n, "pages_touched": n}`**
  —— ★ **不是** `page_review_bundle.stats` 要的 `{total,corrected,by_human,by_llm}` 形状！
  你要自己算：`by_human=stats["human"]`、`by_llm=stats["llm"]`、`corrected=human+llm`、
  `total=该页/全书块数`（用 `storage.block_count` 或数 effective_blocks）。
- `storage.count_pages_by_review(conn, doc_id)` 返回 **`{unreviewed,in_progress,approved,flagged}`
  → 每类页数**（缺失补 0）—— 这正是 `review_progress` 的计数来源。
- 关键 storage 签名（全部已存在，**不要**为「缺函数」写 CCR）：
  - `upsert_correction(conn, *, document_id, page_number, block_id, corrected_text,
    corrected_by='human', provenance=None) -> None`（★ 全 keyword-only）
  - `upsert_corrections_bulk(conn, rows: list[dict]) -> int`
  - `delete_correction(conn, document_id, page_number, block_id) -> bool`
  - `delete_corrections_by(conn, document_id, page_number: Optional[int], corrected_by) -> int`
  - `effective_blocks(conn, document_id, page_number) -> list[dict]`
  - `iter_effective_book(conn, document_id, *, body_only=True) -> Iterator[dict]`
  - `upsert_page_state(conn, document_id, page_number, **fields) -> None`
  - `list_page_states(conn, document_id, *, filter=None, offset=0, limit=100) -> list[dict]`
    （`limit=None` 取全部；`filter="needs_review"` 只取机器判定可疑页）
  - `save_qc(conn, document_id, report) -> None` / `get_qc(conn, document_id) -> Optional[QcReport]`
  - `create_document(conn, *, doc_id, source_pdf, workdir, output_dir, mode='auto',
    title=None, author=None, language=None) -> dict`（测试造文档用这个，**不是** upsert_document）

## 你要创建的文件（只准这些）

- `document_processing/correction.py`
- `document_processing/review_store.py`
- `document_processing/proofread_llm.py`
- `document_processing/quality_checker.py`
- `tests/test_doc_correction.py`
- `tests/test_doc_quality.py`

> `DocumentReview.vue` 与 `/api/doc/*` 路由由主会话在阶段 3 后续步骤实现，**不要碰 `webui/**`**。

## 绝对禁止

- 禁止修改任何已交付文件（`models/config/storage/analyzer/extractor/layout_analyzer/header_footer/`
  `reading_order/chapter_detector/cover/ebook_builder/ocr_*/ocr_cache/pipeline/cli`）、`conftest.py`、
  `DESIGN.md`、`CONTRACT.md`、`make_ebook.py`。缺函数 → 写 `CONTRACT_CHANGE_REQUEST`。
- 禁止修改 `book_maker/**`、`webui/**`、`requirements.txt`、`requirements-pdf.txt`、`pyproject.toml`。
- ★ **`correction.py` / `review_store.py` / `proofread_llm.py` 中不得出现任何写 `ocr_blocks.original_text` 的路径**。
  校正只能走 `storage.upsert_correction`。
- `quality_checker.py` / `correction.py` / `review_store.py` **禁止 import 网络库**
  （`requests`/`httpx`/`aiohttp`/`urllib.request`/`socket`）。
  `proofread_llm.py` 允许**惰性** import `openai`（函数内），因为它按设计要连 LLM；
  但默认 `ProofreadConfig.enabled=False`，且 `api_base` 缺省指向本地回环。
- 禁止硬编码绝对路径默认值。禁止裸 `print`。

## 实现要点

### `correction.py`
按 CONTRACT「D」段签名实现。重点：
- `save_correction`：先确认块存在（查 `ocr_blocks`），不存在抛 `KeyError`（**不允许凭空造块**）。
  返回 `{"before": <原 effective_text>, "after": text, "origin": "human"}`。
  `text` 与当前 `effective_text` 相同时也要正常写入（幂等），但若 `text == original_text`
  则**删除**已有校正（等于回退），并在返回值里标 `"reverted": True`。
- `save_corrections_bulk`：单事务，返回 `{"saved": n, "skipped": [{"block_id":..,"reason":..}]}`；
  块不存在的进 skipped 而不是抛异常（前端批量保存要能容忍）。
- `diff_block`：用 `difflib.SequenceMatcher(None, original, corrected)` 生成
  `[{"op":"equal"|"insert"|"delete"|"replace","text":...}]`，供前端逐字符高亮。
  注意中文按**字符**而非词切分（SequenceMatcher 默认就是字符级，OK）。
- `page_diff`：该页所有有校正的块的 diff 列表。
- `revert_llm_page` / `revert_all_llm`：调 `storage.delete_corrections_by(..., corrected_by="llm")`，返回删除条数。

### `review_store.py`
- 状态机：`unreviewed → in_progress → approved`；任意状态可 → `flagged`；`flagged → in_progress` 允许。
  **非法迁移**（如 `approved → unreviewed`）抛 `ValueError` 并说明。用一个 `_ALLOWED` 字典表达。
- `set_page_review_status` 同时把 `page_states.needs_review` 保持不动（needs_review 是**机器**判定，
  review_status 是**人工**进度，两者语义不同，不要互相覆盖）。
- `review_progress` 返回 CONTRACT 指定的 dict，`pct_approved` 为 0..100 的浮点（保留 1 位）。
- `next_unreviewed_page(conn, doc_id, after=-1)`：返回 > after 的最小 `review_status != 'approved'` 页号，
  优先返回 `needs_review=1` 的页（机器判定可疑的排前面）。无则 `None`。
- `page_review_bundle`：一次给前端渲染一页所需的全部数据，形状：
  ```python
  {"page_state": {...}, "blocks": [v_effective_blocks 行...],
   "prev_page": int|None, "next_page": int|None,
   "stats": {"total":n,"corrected":n,"by_human":n,"by_llm":n}}
  ```
- `can_build`：`mode=='review'` 且存在 `flagged` 页 → `(False, ["第 N 页被标记为待处理", ...])`；
  `mode=='auto'` → 恒 `(True, [])`；没有任何块 → `(False, ["文档尚无 OCR/提取结果"])`。

### `proofread_llm.py`（★ 默认关闭的可选功能，硬性要求 #7）
- `SYSTEM_PROMPT_VER = "v1"`。
- `make_complete_fn(cfg, proxy=None)`：惰性 `from openai import OpenAI`；
  `backend=="ollama"` 时 `api_base` 缺省 `http://127.0.0.1:11434/v1`、`api_key` 缺省 `"ollama"`；
  `backend=="api"` 时三者缺一即 `RuntimeError` 带中文指引。重试 3 次、退避 2/4/8s。
  返回的 `complete_fn(messages, temperature=None) -> str`。
  **`proxy` 只影响 http_client 构造**，不要写进任何默认路径。
- `build_prompt(paragraphs, lang)`：system 提示必须明确写死这些约束（中英各一版，按 `cjk_ratio` 选）：
  「只修正 OCR 造成的明显错字、漏字、串行、多余空格；**禁止**改写句式、润色、增删语义、翻译、补全内容；
  输出行数必须与输入**完全一致**；每行以 `N. ` 开头，N 为输入行号。」
- `parse_numbered_output(raw, expected)`：剥 ```` ``` ```` 围栏；逐行 `^\s*(\d+)[.、)]\s*` 提取；
  行号必须覆盖 1..expected 且无重复；**任何不满足 → 返回 `None`**（调用方保留原文）。
- `proofread_blocks`：
  - 取 `body` 块（`iter_effective_book` 或按页 `effective_blocks`），**用 `effective_text` 作为输入**
    （即允许在人工已校正的基础上继续修，但输出仍写 `corrected_by='llm'`）。
    ⚠ 注意：这会让人工校正被 LLM 覆盖。**因此必须跳过已有 `corrected_by='human'` 的块**，
    只对 `text_origin in ('original','llm')` 的块做校对。这条要有测试。
  - 分批（`batch_paragraphs` / `batch_chars` 双约束），逐批调用；
    `parse_numbered_output` 返回 None 或行数不符 → **该批全部保留原文**，计入 `failed_batches`，
    `emit_log("第 N 批校对结果无法解析，已保留原文","warn")`。
  - 只有当 LLM 输出与输入**不同**时才写 `upsert_correction(corrected_by="llm", provenance={...})`。
    `provenance` 含 `backend`/`model`/`prompt_ver`/`ts`/`batch`。
  - checkpoint：每批完成写 `cfg.checkpoint_dir()/f"proofread_batch_{n:04d}.json"`；
    resume 时已存在的批直接跳过。
  - 返回 `{"batches":n,"changed":n,"unchanged":n,"failed_batches":n,"pages":[...]}`。
  - `complete_fn=None` 时内部调 `make_complete_fn`；**测试注入假函数**。

### `quality_checker.py`
- `check_document`：按 DESIGN §7.10 的全部检查项与阈值实现，产出 `QcReport`。
  数据全部从 DB 取（`page_states` / `ocr_blocks` / `corrections` / `chapters`）。
  `score` 从 100 起扣：每个 warn −5，每个 error −15，下限 0；`verdict`：有 error→`fail`，有 warn→`warn`，否则 `pass`。
- `check_epub`：用 `ebooklib.read_epub` 反读；统计章节数、toc 是否为空、U+FFFD 计数、
  是否含 `<img>`（封面）。**读 EPUB 时加 `options={"ignore_ncx": True}` 之类的容错**（按实测 ebooklib 0.18 行为）。
  ⚠ 已知约定（成书层实现如此）：为满足「段落守恒」，`Chapter.paragraphs[0]` 保留了标题段落本身，
  但 `ebook_builder` 在渲染层**跳过**与章标题相等的首段，标题只以 `<h1>/<h2>/<h3>` 出现、不作为 `<p>` 重复。
  所以你若做「EPUB 文本 ⊇ DB 全段落」这类断言，**必须把标题段按 heading 计而非按 `<p>` 计**，否则会误报。
  ★ R5 相关的同类陷阱：`ebook_builder.paragraphs_from_db(..., stitch=)` 打开时会把被排版折断的
  跨块段落缝起来，所以**段落条数与 DB 块数不是一一对应**。你要拿 DB 段落与 EPUB 段落比对时，
  必须用与建书时**相同的 stitch 值**（建书走 `cfg.stitch_paragraphs`，默认 True），
  或者干脆比「去空白后的全文字符序列」而不是比段落条数 —— 后者更稳，推荐。
- `check_output_pair`：azw3 存在、非空、`size > epub_size * 0.3`。
- `report_to_markdown`：中文报告，含 verdict、score、逐项检查结果、warn/error 清单。
  `__main__` 自测对一个真实 EPUB 跑一遍并打印该 markdown。

### 测试
- `tests/test_doc_correction.py`（离线、快）：
  1. ★ **原文不可变**：插块 → 人工校正 → 断言 `ocr_blocks.original_text` 逐字节未变、
     `v_effective_blocks.effective_text == 校正文本`、`text_origin == 'human'`；
     再改一次校正 → `original_text` 仍未变；`revert_correction` → `effective_text` 回到原文。
  2. `save_correction` 对不存在的块抛 `KeyError`；`text == original_text` 时自动删除校正并返回 `reverted=True`。
  3. `save_corrections_bulk` 部分块不存在 → 进 skipped、不抛异常、事务原子（要么全成要么全不成？
     按你的实现写清断言）。
  4. `diff_block` 四种 op 都能产生；中文按字符级 diff。
  5. `review_store` 状态机：合法迁移通过、非法迁移抛 `ValueError`；
     `review_progress` 计数与 `pct_approved` 正确；`next_unreviewed_page` 优先返回 needs_review 页；
     `can_build` 三种情形；`page_review_bundle` 形状完整（含 prev/next 边界：第 0 页 prev 为 None）。
  6. ★ **proofread 跳过人工已校正块**：给块 A 写 human 校正、块 B 不写；
     注入假 `complete_fn`（返回把每行加个「修」字的编号输出）→
     断言只有 B 产生 `corrected_by='llm'` 的校正，A 的 human 校正完好。
  7. `parse_numbered_output`：正常、带围栏、行数不足、行号重复、完全垃圾 → 前 2 个返回列表，后 3 个返回 None。
  8. 假 `complete_fn` 抛异常 → 该批保留原文、`failed_batches` 计数正确、**不丢任何文本**。
  9. checkpoint：跑一次后 `proofread_batch_0000.json` 存在；再跑一次（resume）→ `complete_fn` 调用次数为 0。
  **全程不得访问网络/Ollama。**
- `tests/test_doc_quality.py`：
  1. 构造一个健康文档 → verdict `pass`、score 100。
  2. 构造高空页比例 / 低置信度块 / U+FFFD / 连续重复行 / 每页字符中位数 < 50 → 各自触发对应 warn/error，
     `checks` 里有对应键，`score` 递减，`verdict` 正确。
  3. `check_epub` 对一个真实产出的 EPUB（可用 `ebook_builder.build_epub` 现造）→ 章节数 > 0、无 U+FFFD。
  4. `check_output_pair`：azw3 缺失 / 过小 → 报错；正常 → 通过。
  5. `report_to_markdown` 输出含 verdict 与全部 warn 文案。

## 完成前必须执行（全绿）

```
.venv/bin/python -m pytest tests/test_doc_correction.py tests/test_doc_quality.py -q
.venv/bin/python -m pytest tests/ -q --ignore=tests/test_integration.py     # 零回归
.venv/bin/python document_processing/correction.py
.venv/bin/python document_processing/review_store.py
.venv/bin/python document_processing/proofread_llm.py
.venv/bin/python document_processing/quality_checker.py
.venv/bin/pip check
```

## 交付说明（中文）

1. 文件清单。2. 你实际依赖的 `storage.py` 函数签名（逐个列出，标明与契约的偏差）。
3. 测试结果。4. `CONTRACT_CHANGE_REQUEST`。5. 超出契约的决策及理由。
6. **给前端/路由实现者的一句话接口摘要**：`page_review_bundle` 与 `review_progress` 的确切返回形状
   （贴一个真实 JSON 样例），阶段 3 后续要照着写 Vue 组件。
