# 任务：实现 document_processing 成书层（代理 B）

你在 `/home/lain/Desktop/Mollibrary` 仓库中工作，为 Mollibrary 的「PDF → EPUB/AZW3」子系统实现**成书层**：
章节识别、封面提取、EPUB 打包。基础层已实现完毕，分析层由另一个代理**并行**开发中。

## 必读（按顺序）

1. `document_processing/DESIGN.md` §1 §2 §3 §7.5 §7.6 §7.8 §10
2. `document_processing/CONTRACT.md` 通用规则 + **「B · 成书层」** 段（你的精确签名）
3. **已交付的基础层源码**（事实来源，签名以实际代码为准）：
   `document_processing/models.py`（`Chapter`/`TextBlock`/`emit_*`/`cjk_ratio`/`guess_lang`）、
   `document_processing/config.py`（`DocConfig` 真实字段）、
   `document_processing/storage.py`（`replace_chapters`/`list_chapters`/`iter_effective_book`/`record_output`）
4. `tests/conftest.py` 的 fixture
5. `document_processing/CONTRACT.md`「A · 分析层」段中 `reading_order.blocks_to_paragraphs` /
   `paragraphs_with_anchors` 的签名 —— **你要调用它们，但它们此刻可能还没写完**。见下方「并行开发约束」。

## ⚠ 并行开发约束（很重要）

`reading_order.py` / `analyzer.py` / `extractor.py` / `header_footer.py` / `layout_analyzer.py`
由另一个代理同时开发，你**不得创建或修改**这些文件。你的 `ebook_builder.py` 需要用到
`reading_order.blocks_to_paragraphs` 与 `paragraphs_with_anchors`：

- 按 CONTRACT.md 的签名 `from document_processing.reading_order import blocks_to_paragraphs, paragraphs_with_anchors` 正常导入。
- 但你的**单元测试不能依赖它们已存在**：在测试里用 `pytest.importorskip` 或
  `monkeypatch` 注入一个本地实现的最小替身，保证你的测试**在分析层尚未交付时也能独立通过**。
- 同理，`chapter_detector.build_chapters` 的输入是 `list[tuple[str, str]]`（段落文本 + anchor），
  这是纯数据结构，测试里你自己构造即可，**不要**为了造测试数据去调分析层。

## 环境事实（先实测再编码）

- venv：`.venv/bin/python`（Python 3.12.3），所有命令都用它。
- `ebooklib 0.18` 已装，`pymupdf 2.1` 已装。**pymupdf 是 2.x**，API 与 1.x 教程有差异，必须先实测：
  ```
  .venv/bin/python -c "
  import pymupdf as m
  d=m.open('tests/fixtures/sample_text.pdf'); p=d[0]
  print('images full:', p.get_images(full=True)[:2])
  print('extract_image keys:', list(d.extract_image(p.get_images(full=True)[0][0]).keys()) if p.get_images(full=True) else 'no image on page0')
  print('render:', type(p.get_pixmap(matrix=m.Matrix(150/72,150/72))))
  "
  ```
  导入统一写成 `try: import pymupdf as fitz / except ImportError: import fitz`，且**惰性**（函数内 import）。
- ⚠ 依赖坑：`pymupdf 2.1` 会拖 `onnxruntime`，后者要 `protobuf>=4.25.8`；而翻译栈的 `proto-plus` 要 `<5.0.0`。
  本机已钉到 `protobuf 4.25.9`。**你如果需要装任何包，装完必须跑 `.venv/bin/pip check`
  和 `.venv/bin/python -c "import google.generativeai, proto, onnxruntime"` 验证没破坏翻译功能。**
  装包请用代理：`export https_proxy=http://127.0.0.1:7890`。
- `tests/fixtures/sample_text.pdf` 是用 `fpdf2` + CJK 字体生成的中文书，**带真实 PDF 书签**
  （3 章，用 `pdf.start_section(title, level=0)` 生成）、带页眉、带 `- N -` 页脚。
  这是你测「书签优先」路径的理想夹具。

## 你要创建的文件（只准这些）

- `document_processing/chapter_detector.py`
- `document_processing/cover.py`
- `document_processing/ebook_builder.py`
- `tests/test_doc_chapters.py`
- `tests/test_doc_epub.py`

> `calibre_adapter.py` 属于**阶段 4**，本次不要实现、不要创建。

## 绝对禁止

- 禁止修改 `models.py`/`config.py`/`storage.py`/`conftest.py`/`DESIGN.md`/`CONTRACT.md`。
- 禁止创建/修改分析层文件（`analyzer.py` `extractor.py` `layout_analyzer.py` `header_footer.py` `reading_order.py`）、
  OCR 文件（`ocr_*.py`）、校正文件（`correction.py` `review_store.py` `proofread_llm.py`）、
  编排文件（`pipeline.py` `job_manager.py` `cli.py` `make_ebook.py`）。
- 禁止修改 `book_maker/**`、`webui/**`、`requirements.txt`、`pyproject.toml`、`make_book.py`。
- 禁止 import `requests`/`httpx`/`aiohttp`/`urllib.request`/`socket`。
- 禁止硬编码绝对路径默认值。
- 禁止裸 `print`（用 `models.emit_log`）；`__main__` 自测块例外。
- 禁止把 `book_maker/pdf2ebook/` 当依赖（那是待删的半成品）。

## 实现要点

### chapter_detector.py
按 CONTRACT「B」段签名实现。重点：
- `chapters_from_bookmarks`：书签 title 可能带层级（level 1/2/3），要保留 `Chapter.level`；
  通过 `page_para_index` 把书签页映射到段落下标；**同一页多个书签**按出现顺序切分；
  书签指向的页超出范围时钳制到最后一页并 `emit_log(..., "warn")`。
- `chapters_from_heuristics`：正则见 DESIGN §7.5。额外要求：
  标题候选必须同时满足「长度 < 30 字符」「不以句末标点结尾」「后面至少跟 1 个正文段落」；
  连续多个标题候选（如「第一章」+「1.1 小节」）要能形成 level 1 / level 2 嵌套；
  首个标题之前的内容归入 `Chapter("前言", source="heuristic")`（若无内容则不产生该章）。
- `chapters_from_llm`：通过**注入的 `complete_fn`** 调用，模块内**不得 import openai**；
  候选段落最多 `max_candidates` 个；让 LLM 返回「哪些下标是真标题」；
  任何异常、超时、解析失败 → 返回 `None`（调用方回退），并 `emit_log(..., "warn")`。
- `build_chapters`：**必须保证段落无遗漏无重复地分配到各章**（这是测试硬断言）。
  `mode="auto"`：有 bookmarks 且 `len>=3` 走书签，否则启发式；启发式只切出 1 章时保留该章。
  `mode="none"`：`[Chapter("全文", source="single", paragraphs=全部)]`。
- `split_long_chapter(ch, max_chars)`：`max_chars<=0` 原样返回；否则按段落边界切成
  `f"{title}（{i}/{n}）"` 的多章，**不允许把一个段落从中间截断**。

### cover.py
- 优先第 0 页面积最大的内嵌图；若第 0 页文字字符数 > 200（说明是正文而非封面）则试第 1 页；
  都没有内嵌图 → 用 `fallback_dpi` 渲染第 0 页。
- 输出 `workdir/cover.jpg` 或 `.png`（按源图扩展名；渲染兜底统一 `.png`）。
- **任何失败都返回 `None`，不抛异常**（封面缺失不应导致整本书构建失败）。
- 尺寸保护：若图像任一边 > 3000px，等比缩到 3000px 以内再存（Kindle 不需要更大，且省体积）。
  缩放用 `PIL`，**惰性 import**，PIL 缺失时直接原样保存并 `emit_log(..., "warn")`。

### ebook_builder.py
- `paragraphs_from_db(conn, document_id, join=True)`：
  从 `storage.iter_effective_book`（内部查 `v_effective_blocks` 视图）取 `block_kind=='body'` 的块，
  按页分组后调 `reading_order.blocks_to_paragraphs` 得到段落，anchor 取该段首个块的 `f"{page}:{block_id}"`。
  返回 `list[tuple[str, str]]`。**必须走视图，不得自己 JOIN**（这是「校正不覆盖原文」的唯一权威）。
- `build_epub`：ebooklib `EpubBook`。要求：
  - `set_identifier(doc_id)`、`set_title`、`set_language`（用 `language_to_epub` 映射，未知则**不调用** `set_language`，
    避免 Calibre 报错）、`add_author`（有才加）。
  - 封面：`cfg` 指向的 `cover_path` 存在 → `set_cover("cover.jpg", bytes)`；不存在则跳过（不报错）。
  - 每章一个 `EpubHtml`，`file_name=f"chap_{i:04d}.xhtml"`，正文
    `<h1>`(level1)/`<h2>`(level2)/`<h3>`(level3+) + 每段 `<p>`；
    **所有文本必须 `html.escape`**（书名/段落里出现 `<` `&` 不能破坏 XML）。
  - `book.toc = tuple(嵌套结构)`，`spine` 含 `nav` + 所有章节；`add_item(EpubNcx())`、`add_item(EpubNav())`。
  - 内嵌一段 Kindle 友好 CSS：正文 `line-height:1.6; margin:0.8em 0; text-indent:2em`，
    标题 `page-break-before:always`（首章除外）、`line-height:1.2`，
    **不使用任何固定宽度/绝对定位**（水墨屏重排）。
  - `chapter_split_chars > 0` 时对超长章调 `split_long_chapter`。
  - `epublib.write_epub(out_path, book)`；返回 `Path`。
- `build_txt`：纯文本导出，章节标题前加 `\n\n`，段落间空行，UTF-8，**不需要 Calibre**。
- `language_to_epub`：`zh`/`zh-cn`/`zh-hans`→`zh-CN`；`zh-tw`/`zh-hant`/`zh-hk`→`zh-TW`；
  `en`→`en`；`ja`→`ja`；其他/None→`None`。大小写不敏感。

## 测试要求

**全部离线、无需 OCR、无需 Calibre、无需网络**，总耗时 < 90s。

### `tests/test_doc_chapters.py`
1. 书签路径：构造 30 个段落 + 3 个书签（level 1，指向 page 0/5/12）+ `page_para_index`，
   断言切出 3 章、标题正确、`source=="bookmark"`、段落总数 == 30 且无重复。
2. 启发式：构造含「第一章 起源」「第二章 发展」「Chapter 3」「PART IV」「1.1 小节」的段落序列，
   断言标题都被识别、level 嵌套正确、首标题前的内容进了「前言」。
3. 误判防护：正文里出现「他说了一句「第三章」这样的话」不应被当标题（因为长度/标点/后继段落条件）。
4. `mode="none"` → 单章「全文」，段落数不变。
5. `chapters_from_llm` 注入一个抛异常的 `complete_fn` → 返回 `None`；
   注入一个返回垃圾文本的 → 返回 `None`；注入一个返回合法下标列表的 → 正确切章。
   **测试中不得真的调用任何网络/LLM。**
6. `build_chapters` 的**段落守恒**断言：对上述每一种 mode，
   `sum(len(ch.paragraphs) for ch in chapters) == len(input_paragraphs)` 且拼接后与输入逐段相等。
7. `split_long_chapter`：`max_chars=0` 原样；`max_chars=100` 且某段 80 字 → 该段不被截断。

### `tests/test_doc_epub.py`
1. **端到端（不依赖分析层）**：手工往 SQLite 插入一批中文 `TextBlock`
   （`body` + 若干 `header`/`footer`/`page_number` 块），写 `page_states`，
   调 `build_epub` → 用 `ebooklib.read_epub` 反读，断言：
   - 章节数正确；目录非空；
   - 正文中**不含**页眉/页脚/页码文本（`block_kind` 过滤生效）；
   - 中文不乱码（反读出的文本与插入的原文相等）；
   - 输出文件非空且是合法 zip（`zipfile.is_zipfile`）。
2. **校正生效**：给某个块写一条 human 校正 → 重新 `build_epub` → 反读断言 EPUB 里是**校正后**文本；
   同时断言 DB 里该块 `original_text` **逐字节未变**（硬性要求 #5 #6 的端到端证据）。
3. `html.escape`：插入含 `<script>` 与 `&` 的段落 → 反读后不产生额外元素、`&` 正确还原。
4. 封面：造一张小 PNG 当 cover → EPUB 内含封面；`cover_path=None` → 仍能正常出书。
5. `language_to_epub` 全部分支。
6. `build_txt`：内容与段落顺序正确、UTF-8。
7. `cover.py`：对 `sample_text.pdf` 调 `extract_cover` → 返回一个存在的非空图片文件；
   对一个不存在的 PDF 路径 → 返回 `None` 而非抛异常。

## 完成前必须执行（全绿才算完成）

```
.venv/bin/python -m pytest tests/test_doc_chapters.py tests/test_doc_epub.py -q
.venv/bin/python -m pytest tests/test_doc_config.py tests/test_doc_storage.py -q    # 不得破坏基础层
.venv/bin/python -m pytest tests/test_glossary.py tests/test_order.py -q            # 既有翻译回归
.venv/bin/python document_processing/chapter_detector.py
.venv/bin/python document_processing/cover.py
.venv/bin/python document_processing/ebook_builder.py
```
`ebook_builder.py` 的 `__main__` 自测应当：建一个临时 DB → 塞几段中文假数据 → 出 EPUB → 打印反读到的章节标题。

## 交付说明（最后输出，中文）

1. 创建的文件清单，每个一句话说明。
2. **实测的 ebooklib 与 pymupdf API 形态**（`read_epub` 返回结构、`set_cover` 签名、`extract_image` 返回键），
   以及你为兼容做的处理 —— 其他代理会复用。
3. 测试命令与结果（贴关键输出）。
4. `CONTRACT_CHANGE_REQUEST`：契约缺陷、缺函数，或你对分析层接口的额外需求。
5. 超出契约的决策及理由。
