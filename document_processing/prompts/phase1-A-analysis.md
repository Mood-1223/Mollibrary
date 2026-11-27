# 任务：实现 document_processing 分析层（代理 A）

你在 `/home/lain/Desktop/Mollibrary` 仓库中工作，为 Mollibrary 的「PDF → EPUB/AZW3」子系统实现**分析层**。
基础层（`models.py` / `config.py` / `storage.py`）**已经由另一个代理实现完毕**，你必须先读懂它再动手。

## 必读（按顺序，不要跳过）

1. `document_processing/DESIGN.md` §1 §2 §3 §7.1 §7.3 §7.4 §7.6 §10
2. `document_processing/CONTRACT.md` 通用规则 + **「A · 分析层」** 段（这是你的精确签名）
3. **已交付的基础层源码**（这是事实来源，签名以实际代码为准，若与 CONTRACT 有出入以实际代码为准并在交付说明中指出）：
   - `document_processing/models.py` —— `TextBlock` / `PageInfo` / `DocumentMeta` 的真实字段、`emit_*`、`cjk_ratio`/`guess_lang`/`normalize_for_match`/`is_page_number_line`
   - `document_processing/config.py` —— `DocConfig` 的真实字段与路径方法
   - `document_processing/storage.py` —— `insert_blocks` / `upsert_page_state` / `update_block_layout` 的真实签名
4. `tests/conftest.py` —— 可复用的 fixture（`sample_text_pdf`、`db`、`doc_cfg` 等）

## 环境事实（重要，先实测再用）

- 项目 venv：`.venv/bin/python`（Python 3.12.3）。**所有命令都用它。**
- PyMuPDF 已安装，但**版本可能是 2.x**，与网上常见的 1.x 教程 API 有差异。动手前必须先跑：
  ```
  .venv/bin/python -c "import pymupdf, fitz; print(pymupdf.__doc__); print('fitz is pymupdf:', fitz is pymupdf)"
  .venv/bin/python -c "
  import pymupdf as m
  d=m.open('tests/fixtures/sample_text.pdf')
  print('pages',d.page_count); print('meta',d.metadata); print('toc',d.get_toc()[:3])
  p=d[0]; print('dict keys',list(p.get_text('dict').keys()))
  print('blocks sample',p.get_text('dict')['blocks'][0])
  print('images',p.get_images(full=True)[:2]); print('image rects',p.get_image_rects(p.get_images(full=True)[0][0]) if p.get_images(full=True) else 'none')
  "
  ```
  **以实测输出为准**编写代码。优先 `import pymupdf`，并在模块顶部做
  `try: import pymupdf as fitz / except ImportError: import fitz` 的兼容处理。
- 惰性 import：`pymupdf` 必须在**函数内**或模块级 `try` 中导入，缺失时抛带
  `pip install -r requirements-pdf.txt` 指引的 `RuntimeError`。

## 你要创建的文件（只准这些）

- `document_processing/analyzer.py`
- `document_processing/extractor.py`
- `document_processing/layout_analyzer.py`
- `document_processing/header_footer.py`
- `document_processing/reading_order.py`
- `tests/test_doc_analyzer.py`
- `tests/test_doc_reading_order.py`
- `tests/test_doc_header_footer.py`

## 绝对禁止

- 禁止修改 `models.py` / `config.py` / `storage.py` / `DESIGN.md` / `CONTRACT.md` / `conftest.py`。
  若发现基础层缺函数或有 bug，写进交付说明的 `CONTRACT_CHANGE_REQUEST`，**不要自行改**。
- 禁止创建或修改其他代理的文件（`chapter_detector.py`、`cover.py`、`ebook_builder.py`、
  `ocr_*.py`、`correction.py`、`pipeline.py`、`cli.py` 等）—— 它们由别的代理并行开发。
- 禁止修改 `book_maker/**`、`webui/**`、`requirements.txt`、`pyproject.toml`、`make_book.py`。
- 禁止 import `requests`/`httpx`/`aiohttp`/`urllib.request`/`socket`（有 AST 测试守着）。
- 禁止硬编码绝对路径默认值。
- 禁止裸 `print`（用 `models.emit_log`）；`__main__` 自测块里可以 print。

## 实现要点

严格按 CONTRACT.md「A · 分析层」的签名实现，特别注意：

**analyzer.py**
- `classify_pages`：文字层「可打印字符数」= 去掉所有空白后的字符数，CJK 每字计 1。
  分类规则见 DESIGN §7.1（text / scanned / mixed / empty 四态，mixed = 有少量文字 + 有图像）。
- 大 PDF（页数 > `fast_scan_limit`）先抽样估算再全量，抽样要 `emit_log` 说明。
- 加密 PDF：`doc.needs_pass` 为真 → 抛 `EncryptedPdfError`，消息含「本工具不支持解密，请先移除密码保护」。
- `render_page_png` / `page_clip_png` 要 `mkdir -p` 输出目录；用 `pymupdf.Matrix(dpi/72, dpi/72)`。
- `textless_regions`（在 extractor.py）：图像矩形减去文字块 bbox 的**差集**，
  用矩形裁剪实现（不要求精确多边形，返回若干不重叠矩形即可），面积占比 < `min_area_ratio` 的丢弃。

**layout_analyzer.py**
- 分栏检测按 DESIGN §7.3：对块 x 中心做直方图（bin 宽 = 页宽/50），
  在页面中部 40% 范围内找连续空 bin 宽度 > `min_gutter_ratio * page_width` 的沟。
- `detect_vertical_cjk`：块的 `height / width > 3` 且 CJK 占比 > 0.5 → 竖排嫌疑。
- `LayoutInfo.confidence` 与 `reading_order.order_confidence` 分工：前者是**版面**置信度，
  后者是**最终排序**置信度（综合 layout + 重叠 + 竖排 + 块数异常），阈值见 DESIGN §7.3 的 1.0/0.8/0.5/0.2。

**header_footer.py**
- 只考察页面**上 15%** 与**下 15%** 高度内的块（用 `PageInfo.height`）。
- 用 `models.normalize_for_match` 规范化后统计跨页重复比例，`>= min_ratio` 判为页眉/页脚模式。
- ★ **只打 `block_kind` 标签，绝不删除任何块**（硬性要求 #7）。
- `caption` 启发式：短行（< 60 字符）且以 `图/表/圖/表/Fig/Figure/Table/Chart` 开头，或紧贴图像矩形下边缘。

**reading_order.py**
- `assign_order` 排序键 `(column_index, y_band, x_left)`，`y_band = int(y0 // (median_line_height * 0.6))`，
  写回连续 0-based `order_index`。
- `join_lines` 严格按 DESIGN §7.6：CJK 无句末标点直接相连不加空格；Latin 加空格；行尾连字符去连字符；
  空行 = 段落分隔。句末标点集合至少含 `。！？；…"'）)】>》` 与 `.!?;:`。
- `blocks_to_paragraphs` / `paragraphs_with_anchors` 必须保持 `order_index` 顺序，
  anchor 格式 `f"{page_number}:{block_id}"`。

## 测试要求

用 `tests/fixtures/sample_text.pdf`（真实带书签/页眉/页脚的中文 PDF）+ 合成数据。
**所有测试必须离线、无需 OCR 引擎、无需网络、无需 Calibre**，总耗时 < 60s。

- `test_doc_analyzer.py`：页数正确；元数据可读；`classify_pages` 对 sample_text.pdf 全部页判为 `text`；
  `classify_document` 返回 `"text"`；`render_page_png` 产出非空 PNG（用文件头 `\x89PNG` 断言）；
  `EncryptedPdfError` 可用一个临时加密 PDF 触发（`pymupdf` 支持 `doc.save(..., encryption=...)`；
  若该 API 在实测版本不可用则 `pytest.skip` 并说明）；`pdf_sha256` 稳定可复现。
- `test_doc_header_footer.py`：合成 10 页、每页首行都是「测试书眉」、末行都是「- N -」→
  正确识别为 header/footer 模式并打标；**断言块总数没变**（打标不删块）；
  `body_blocks` 过滤后只剩正文；不足 `min_ratio` 时不误判。
  再用 sample_text.pdf 实测：它的页眉/页脚应被识别（该 PDF 由 `tests/gen_test_pdfs.py` 生成，
  含 header 与 `- N -` footer）。
- `test_doc_reading_order.py`：单栏合成 → 顺序即 y 序、confidence 1.0；
  双栏合成（构造左栏 5 块 + 右栏 5 块，中间留沟）→ `detect_columns` 返回 2、
  排序为「左栏全部 → 右栏全部」、confidence 0.8；
  bbox 重叠 → confidence 降到 0.5；竖排 → 0.2 且 `needs_review`；
  `join_lines` 的 CJK/Latin/连字符/空行四种情形逐个断言；
  `blocks_to_paragraphs` 与 `paragraphs_with_anchors` 的 anchor 格式正确。

## 完成前必须执行（全绿才算完成）

```
.venv/bin/python -m pytest tests/test_doc_analyzer.py tests/test_doc_reading_order.py tests/test_doc_header_footer.py -q
.venv/bin/python -m pytest tests/test_doc_config.py tests/test_doc_storage.py -q      # 基础层不得被你破坏
.venv/bin/python -m pytest tests/test_glossary.py tests/test_order.py -q              # 既有翻译测试回归
.venv/bin/python document_processing/analyzer.py        # __main__ 自测
.venv/bin/python document_processing/layout_analyzer.py
.venv/bin/python document_processing/header_footer.py
.venv/bin/python document_processing/reading_order.py
.venv/bin/python document_processing/extractor.py
```

## 交付说明（最后输出，中文）

1. 创建的文件清单，每个文件一句话说明。
2. **实测的 PyMuPDF 版本与关键 API 形态**（`get_text("dict")` 的 block 结构、`get_toc()`、`get_image_rects()` 的真实返回），
   以及你为兼容 2.x 做的处理 —— 这部分其他代理要复用，请写清楚。
3. 测试命令与结果（贴关键输出）。
4. `CONTRACT_CHANGE_REQUEST`：基础层或其他契约的缺陷/缺函数。
5. 超出契约的决策及理由。
