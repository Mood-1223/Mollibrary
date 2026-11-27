# 任务：实现 document_processing OCR 层（代理 C，阶段 2）

你在 `/home/lain/Desktop/Mollibrary` 仓库中工作，为「PDF → EPUB/AZW3」子系统实现**OCR 层**：
双引擎识别、页面级缓存。这是阶段 2 的核心，也是整个子系统最重、最容易出问题的一层。

前置：基础层（`models/config/storage`）与分析层（`analyzer/extractor/layout_analyzer/header_footer/reading_order`）
**已实现完毕**。先读懂它们。

## 必读

1. `document_processing/DESIGN.md` §1（含**依赖冲突陷阱**与 **PyMuPDF 2.x** 两节，务必读）、
   §2 要求 #8 #10 #15、§3.2、§5.3、§7.2、§10
2. `document_processing/CONTRACT.md` 通用规则 + **「C · OCR 层」** 段
   + **开头的「★ 契约变更记录（R1–R12）」**（F0/A/B 交付后主会话裁定的既成事实，
   与文档其余部分冲突时以它为准）。与你直接相关的两条：
   - **R2** `models.TextBlock.parse_bbox(raw)`：把 DB/JSON 里的 bbox（可能是 list、字符串、
     `None`、坏数据）安全还原成 4 元组或 `None`。`OcrCache` 反序列化**用它**，不要自己写
     `tuple(x)` —— 缓存文件可能是旧引擎写的、可能损坏，`parse_bbox` 已经把这些情况兜住了。
   - **R8** `page_states` 现在带 `width/height/has_images` 三列，由
     `storage.set_page_states_bulk` 自动落库。你的 `ocr_pages` 只写 OCR 相关列
     （`ocr_state` / `ocr_engine` / `char_count` …），**不要**自己拼几何列的 upsert。
3. 已交付源码（事实来源）：
   - `document_processing/models.py` —— `TextBlock` 真实字段、`emit_progress`/`emit_log`/`emit_page`
   - `document_processing/config.py` —— `DocConfig` 的 `ocr` / `ocr_lang` / `tesseract_lang` / `ocr_dpi` /
     `tesseract_cmd` / `ocr_cache_dir()` / `pdf` 等真实成员
   - `document_processing/storage.py` —— `insert_blocks` / `upsert_page_state`
   - `document_processing/analyzer.py` —— `render_page_png` / `page_clip_png` / `pdf_sha256` / `classify_pages`
     （**你要复用它们，不要自己重写渲染逻辑**）
   - `document_processing/extractor.py` —— `image_rects` / `textless_regions`（mixed 页局部 OCR 用）

## 环境事实（本机实测，先验证再用）

| 组件 | 值 |
|---|---|
| venv | `.venv/bin/python`，Python 3.12.3，**所有命令都用它** |
| pymupdf | **2.1**（2.x，API 与 1.x 教程有差异） |
| rapidocr | **3.10.0**，`from rapidocr import RapidOCR` 可用 |
| onnxruntime | 1.31.1 |
| pillow | 13.0.0 |
| tesseract | 5.5.3，**不在 PATH**，位于 conda 环境内；只能通过 `MOL_TESSERACT_CMD` 环境变量或 `cfg.tesseract_cmd` 指定，
  或 `shutil.which` 恰好命中。**代码里禁止出现该绝对路径** |
| 网络代理 | `export https_proxy=http://127.0.0.1:7890`（装包/下模型时用；OCR 推理本身**不需要**网络） |

⚠ **依赖红线**：`pymupdf 2.1` 拖入 `onnxruntime`，它要 `protobuf>=4.25.8`；翻译栈的 `proto-plus` 要 `protobuf<5.0.0`。
本机已钉 `protobuf 4.25.9`。**你若装任何包，装完必须执行**：
```
.venv/bin/pip check
.venv/bin/python -c "import google.generativeai, proto, onnxruntime, rapidocr, pymupdf; print('双栈 OK')"
```
两条都必须通过，否则你破坏了既有翻译功能（硬性要求 #13）。

### ★ RapidOCR 3.10.0 的实测形态（主会话已在本机跑通，直接采用，不要再猜）

模型**已在本地**，无需联网：`.venv/lib/python3.12/site-packages/rapidocr/models/` 下有
`PP-OCRv6_det_small.onnx`、`ch_ppocr_mobile_v2.0_cls_mobile.onnx`、`PP-OCRv6_rec_small.onnx`。
（rapidocr 内部有 `download_file.py`，缺模型时会去下载 —— 那是**模型权重**不是用户文档，
不违反硬性要求 #15；本机不会触发。交付说明里提一句即可。）

```python
from rapidocr import RapidOCR
eng = RapidOCR()          # 构造 0.01s（懒加载，不碰模型）
res = eng("/tmp/p0.png")  # 首次调用 1.9s（加载 3 个 onnx 模型），之后每页快得多
```

`res` 是 **`rapidocr.utils.output.RapidOCROutput` 对象**，不是 1.x 的 `(result, elapse)` 元组。
可用字段（实测 `dir()`）：`boxes / txts / scores / elapse / elapse_list / img / vis / viser /
word_results / to_json() / to_markdown()`。

* `res.txts` → `('雾中来信', '测试作者著')`（tuple[str]）
* `res.scores` → `(0.99608, 0.99981)`（tuple[float]）
* `res.boxes` → `numpy.ndarray`，形状 `(N, 4, 2)`，每项是**四点多边形**
  （`[[x0,y0],[x1,y1],[x2,y2],[x3,y3]]`，顺时针，左上起）。
  ★ **坐标是渲染图像的像素坐标，不是 PDF point**：dpi=150 渲染时要除以 `150/72` 才能与
  文字层块、`page_states.width/height`（PDF point）以及校正 UI 的 bbox 高亮对齐。
  转 `models.TextBlock.bbox` 时取四点的外接矩形 `(minx, miny, maxx, maxy)`，
  并 `[round(x, 2) for x in ...]`（bbox 要 JSON 序列化进 ocr_cache）。
  `boxes` 可能是 `None`/空（识别不到文字）——必须容错。
* 用 `zip(res.boxes, res.txts, res.scores)` 遍历；三者长度一致，但仍要防御性 `min(len(...))`。

★ **RapidOCR 的日志走 stderr，stdout 干净**（实测：9 行 `[INFO] ... [RapidOCR] ...` 全在 stderr）。
我们的事件协议占用 stdout，所以协议本身安全；但 `DocumentJobManager` 是
`stderr=STDOUT` 合并读的，这些行会混进事件流（非 JSON → 进日志，可容忍但很吵）。
**你要在 `ocr_engine.py` 里把 rapidocr 的 logger 降到 WARNING**（例如
`logging.getLogger("RapidOCR").setLevel(logging.WARNING)`，实测它的 logger 名就是 `RapidOCR`；
若不生效就退化为给它加 `NullHandler` 并 `propagate=False`，或在初始化时用
`contextlib.redirect_stderr` 兜住）。**绝不许用 `print`，也不许改全局 root logger 的级别**
（那会吃掉 pipeline 自己的 warn）。把最终做法写进交付说明。

## 你要创建的文件（只准这些）

- `document_processing/ocr_engine.py`
- `document_processing/ocr_pymupdf.py`
- `document_processing/ocr_cache.py`
- `tests/test_doc_ocr.py`
- `tests/test_doc_no_network.py`

## 绝对禁止

- 禁止修改任何已交付文件（`models.py` `config.py` `storage.py` `analyzer.py` `extractor.py`
  `layout_analyzer.py` `header_footer.py` `reading_order.py` `chapter_detector.py` `cover.py`
  `ebook_builder.py` `conftest.py` `DESIGN.md` `CONTRACT.md`）。
  缺函数/有 bug → 写进 `CONTRACT_CHANGE_REQUEST`，不要自行改。
- 禁止创建/修改 `pipeline.py` `job_manager.py` `cli.py` `make_ebook.py` `quality_checker.py`
  `correction.py` `review_store.py` `proofread_llm.py` `calibre_adapter.py`、`webui/**`、`book_maker/**`、
  `requirements.txt`、`pyproject.toml`。
- ★ **禁止在 `ocr_engine.py` / `ocr_pymupdf.py` / `ocr_cache.py` 中 import
  `requests` / `httpx` / `aiohttp` / `urllib.request` / `urllib3` / `socket` / `http.client`**
  （硬性要求 #15：不得把用户 PDF 上传到外部 OCR 服务；`tests/test_doc_no_network.py` 会 AST 扫描断言）。
  注意：`rapidocr` 自身在**首次下载模型**时可能用网络，那是它内部行为，可接受；
  但**你的代码**不得发起任何网络请求，也不得把 PDF/图像路径传给任何远端服务。
- 禁止硬编码绝对路径默认值（tesseract / calibre / 模型目录一律 env → config → `shutil.which`）。
- 禁止裸 `print`（用 `emit_log`）；`__main__` 自测块例外。

## ★ `pipeline.py` / `cli.py` 已经存在（代理 Z 交付，你不许改）

阶段 1 已收口，`document_processing/pipeline.py::_st_ocr`（710-815 行）**已经在调你的 API**，
实现不存在时它 `lazy_layer("ocr_engine")` 拿不到模块 → warn + `DEFERRED` skip（不写 checkpoint）。
下面是主会话**逐行读过 pipeline 后摘出的真实契约**，比 CONTRACT「C」段更权威；
两者不一致时**以这里为准**，并在交付说明里指出差异。

### 你必须提供的确切形状

```python
# ocr_engine.py
def get_engine(cfg) -> Engine | None: ...
    # 按 cfg.ocr_engine（"auto"|"rapidocr"|"pymupdf"|"tesseract"）挑一个可用引擎；
    # "auto" = rapidocr → pymupdf → tesseract 依次试；全不可用返回 None（不要抛）。
    # pipeline 只捕获 (ImportError, RuntimeError, AttributeError)，别的异常会直接 fatal。

class Engine:                      # 名字随便，但必须有这两个成员
    name: str                      # ★ 必须是 "rapidocr" / "pymupdf" / "tesseract" 之一：
                                   #   pipeline 靠它决定语言串格式 ——
                                   #   name in ("tesseract","pymupdf") → 传 cfg.tesseract_lang
                                   #   （"chi_sim+eng" 形式），否则传 cfg.ocr_lang（"chinese_chinese"…）
    def ocr_page(self, pdf_path, page_number: int, *, dpi: int, lang: str,
                 clip: tuple[float,float,float,float] | None = None) -> list[models.TextBlock]: ...
        # ★ 逐页调用（不是批量 ocr_pages）；clip 为 None = 整页，非 None = 只识别该矩形区域
        #   （mixed 页只 OCR 无文字覆盖的图像区，DESIGN §7.2）。clip 单位是 **PDF point**。
        # 返回的 TextBlock 必须带：original_text、bbox（PDF point 的四点外接矩形）、
        #   confidence（0..1，识别不到就 None）、source_type="ocr"、ocr_engine=self.name。
        # ★ **不要自己算 block_id / order_index / block_kind** —— pipeline 的
        #   `_renumber_blocks`（817 行）会按「该页文字层块数」为基数重编号并排序，
        #   这样同页重跑得到**完全相同**的 id，`INSERT OR IGNORE` 才挡得住重复。
        #   你只需要给对 bbox（它按 (y0, x0) 排序）与 source_type/ocr_engine。
        # ★ 单页识别不到文字 → 返回 []，不要抛；抛了 pipeline 会把该页标 ocr_state='failed'。
```

```python
# ocr_cache.py
class OcrCache:
    def __init__(self, cache_dir, *, pdf_sha256_prefix: str): ...   # ← pipeline 就是这样构造的
    def get(self, page_number: int, engine: str, dpi: int, lang: str) -> list[models.TextBlock] | None: ...
    def put(self, page_number: int, engine: str, dpi: int, lang: str,
            blocks: list[models.TextBlock]) -> None: ...
```

`cache_dir` 来自 `cfg.ocr_cache_dir()`，`pdf_sha256_prefix` 是 `analyzer.pdf_sha256(pdf)[:16]`
—— 两者都由 pipeline 传，你只管用。**键必须含 engine/dpi/lang**（要求 #10：参数变了自动失效）。
`get` 命中返回块列表、未命中返回 `None`（pipeline 用 `is not None` 判命中，所以
「命中但零块」要用 `[]` 表示，别返回 `None`，否则每轮都重识别）。

### 你要遵守的边界

1. 签名对不上时**改你的实现去适配 pipeline**，并在交付说明里写明；只有 pipeline 明显写错
   （例如把位置参数顺序弄反）才写 `CONTRACT_CHANGE_REQUEST` 交主会话裁定，
   **不要自己去改 pipeline.py**。
2. `extractor.textless_regions(pdf, page_number)` 已经交付，mixed 页的 clip 由 pipeline 算好传给你，
   你**不要**自己再开 PDF 找区域（但可以开 PDF 渲染该页 —— 那是你的本职）。
3. 交付前跑一次真实集成冒烟（**不修改任何文件**，只观察）：
   ```
   .venv/bin/python make_ebook.py --pdf tests/fixtures/sample_scanned.pdf \
       --formats epub --ocr auto --ocr-dpi 150 --doc-root /tmp/mol-ocr-e2e
   ```
   把事件流里 `ocr` 阶段的 start/done、每页 `page` 事件的 blocks/confidence、
   以及最终 EPUB 是否含 OCR 文本贴进交付说明。
   这一步失败但你的单元测试全绿，说明是集成口径问题，必须在交付说明里点出来。
   ★ 再跑一次**同一条命令**验证页级断点与缓存：第二次应当看到
   `断点跳过 N 页`（`ocr_state='done'` + 同引擎/dpi/lang）或 `缓存命中 N 页`，
   且 EPUB 正文**不能翻倍**。翻倍就是 block_id 不稳定，回去查 `_renumber_blocks` 的配合。

## ★ 阶段 1 收口时新增的四条裁定（R13/R14/R17/R19，与你直接相关）

CONTRACT.md「★ 契约变更记录（Z/pipeline 交付后…）」一节有全文，这里只写你要遵守的部分：

4. **R17：不要自己去标 `superseded`。** `models.BLOCK_KINDS` 现在多了 `"superseded"`，
   用途是 `--ocr force` 时把「被 OCR 取代的文字层块」从正文里排除（改标注，不删不改原文）。
   **标注动作在 pipeline 的 order 阶段**（`_supersede_textlayer`），你的 OCR 层只管
   返回 `source_type='ocr'` 的块，`block_kind` 一律留 `'body'`。你若抢先标注，
   order 阶段重跑就会把它覆盖回去，两处逻辑打架。
5. **R13/R19：checkpoint 语义已经变了，你的集成冒烟要按新语义解读。**
   `<stage>.done` 现在还要配一个 `<stage>.scope` 配置指纹才算数；而且**任一阶段本轮真跑了，
   下游所有阶段的旧 checkpoint 会级联作废**。所以 `--ocr off` 跑完再 `--ocr auto` 续跑时，
   order/chapters/epub **会**重跑（这正是我们要的：新识别的文本必须进书）。
   你的冒烟若发现「OCR 跑了但 EPUB 里没有 OCR 文本」，先怀疑自己是不是绕过了 pipeline
   直接调 `build_epub`，再怀疑级联失效没生效。
6. **R14：写库是 pipeline 的事，你一个 DB 函数都不要调。**
   `_st_ocr` 自己调 `storage.insert_blocks` / `upsert_page_state`；
   `update_block_layout*` 是 order 阶段的工具。你的模块**只返回 `list[models.TextBlock]`**，
   不碰 conn（`ocr_cache` 只碰文件系统）。这样测试也不需要建库。

## 实现要点

### `ocr_cache.py`（先做，最简单，其他两个要用）
按 CONTRACT「C」段实现 `CacheEntry` 与 `OcrCache`。
- 路径：`cache_dir/page_{page_number:04d}.json`。
- 写入必须**原子**：先写 `.tmp` 再 `os.replace`。
- `get()` 校验四要素：`engine`、`dpi`、`lang`、`pdf_sha256_prefix`（前 16 位）。
  任一不符 → 视为 miss（不删除旧文件，让 `put` 覆盖）。
- 缓存文件损坏（JSON 解析失败/缺字段）→ 视为 miss，**删掉该文件**，不抛异常。
- `stats()` 累计 `hits`/`misses`（实例级计数器）。
- `blocks` 序列化用 `TextBlock` 的 `dataclasses.asdict`；反序列化回 `TextBlock`
  （`bbox` 元组会变 list，要在 `__post_init__` 或反序列化处转回 tuple）。

### `ocr_engine.py`
- `detect_engines(tesseract_cmd=None)`：
  `rapidocr` = 能否 import（先试 `rapidocr`，再试 `rapidocr_onnxruntime`）；
  `pymupdf_ocr` = 调 `ocr_pymupdf.pymupdf_ocr_available()`；
  `tesseract` = `tesseract_cmd` → env `MOL_TESSERACT_CMD` → `shutil.which("tesseract")` → `shutil.which("tesseract.exe")`；
  `preferred` = rapidocr > pymupdf_ocr > tesseract > None。
  **探测过程不得真正加载 OCR 模型**（`RapidOCR()` 构造会加载模型，很慢），只用 `importlib.util.find_spec`。
- `RapidOcrEngine`：
  - 模块级单例缓存引擎实例（懒加载，第一次 `ocr_*` 调用时才构造）。
  - 兼容两种 import：`from rapidocr import RapidOCR`（3.x）与 `from rapidocr_onnxruntime import RapidOCR`（1.x）。
  - 都失败 → `RuntimeError("未检测到 RapidOCR，请执行: pip install -r requirements-pdf.txt；或改用 --ocr tesseract")`。
  - **以你实测到的 3.10.0 返回结构为准**解析出 `(box, text, score)` 三元组。
  - box 是四点或多点多边形 → 取外接矩形 `(minx, miny, maxx, maxy)` 存入 `TextBlock.bbox`。
  - `confidence = float(score)`（rapidocr 的 score 是 0..1）。
  - 同一页内结果按 `(y0, x0)` 排序后**重新编号** `block_id = f"p{page:04d}b{i:03d}"`，
    `order_index = i`，`source_type="ocr"`，`ocr_engine="rapidocr"`，`lang_hint=models.guess_lang(text)`。
  - 丢弃空文本与纯空白结果。
- `TesseractCliEngine`：
  - 二进制发现顺序同上；找不到 → `RuntimeError` 带「请安装 tesseract，或用 MOL_TESSERACT_CMD 指定路径，或改用 --ocr rapidocr」。
  - `subprocess.run([exe, img, "stdout", "-l", lang, "--psm", "6"], capture_output=True, timeout=300)`，
    UTF-8 解码（`errors="replace"`）。
  - 默认拿不到 bbox/置信度 → `confidence=None`、`bbox=None`，整页作为**一个** TextBlock。
  - **可选增强**：若 `tesseract ... tsv` 输出可解析，则按 TSV 生成带 bbox 与 conf 的多块结果
    （conf == -1 表示 tesseract 不认识，丢弃该词）。实现了就在交付说明里写明；没实现则说明原因。
- `get_engine(cfg)`：`cfg.ocr=="off"` → `None`；`"auto"` → `detect_engines()["preferred"]` 对应实例；
  `"rapidocr"`/`"tesseract"`/`"pymupdf"` → 显式实例；`"force"` 不是引擎名（它表示「强制全页 OCR」），
  在 `get_engine` 里按 `"auto"` 处理。显式引擎不可用 → `RuntimeError` 带安装指引。
- `ocr_pages(...)`：逐页 cache.get → 命中直接返回并 `hits+1`；miss 则 `engine.ocr_page` → `cache.put` → `on_page` 回调。
  每页 `emit_progress("ocr", done, total, rate=..., msg=f"第 {n+1} 页")`；
  单页失败 → `emit_log(f"第 {n+1} 页 OCR 失败：{e}", "error")`，该页返回空列表，**不中断整本书**，
  并记录到返回 dict 中（值为 `[]`）。

### `ocr_pymupdf.py`
- `pymupdf_ocr_available()`：实测 `fitz` 是否编译了 TESSERACT 支持。
  探测方式：`hasattr(page, "get_textpage_ocr")` **不足以**证明可用（方法可能存但运行时抛）。
  建议：构造一个 1x1 的临时 PDF 或直接 `try` 调用一次并捕获异常；结果用模块级变量缓存，避免重复探测。
  不可用 → 返回 `False`（**不要抛**，因为 `detect_engines` 要能安全探测）。
- `PyMuPdfOcrEngine.__init__`：不可用时抛 `RuntimeError` 带说明
  （「当前 PyMuPDF 未编译 Tesseract 支持，请改用 --ocr rapidocr 或 --ocr tesseract」）。
- `ocr_page_via_pymupdf`：`page.get_textpage_ocr(language=..., dpi=..., full=True)`，
  再 `page.get_text("dict", textpage=tp)` 拿块与 bbox。
  语言参数直接用 `cfg.tesseract_lang`（如 `chi_sim+eng`）。
  若需要 `TESSDATA_PREFIX`，从 env 读取并透传，**不硬编码路径**。
- 若实测发现该 API 在 pymupdf 2.1 上不可用或形态不同，**照实实现能用的那个**，
  并在交付说明里写清楚实测结论。

### `tests/test_doc_no_network.py`（★ 硬性要求 #15 的守卫）
用 `ast` 模块扫描 `document_processing/` 下的
`ocr_engine.py`、`ocr_pymupdf.py`、`ocr_cache.py`、`extractor.py`、`analyzer.py`，断言：
- `import` / `from ... import` 中不出现 `requests`、`httpx`、`aiohttp`、`urllib.request`、
  `urllib3`、`socket`、`http.client`、`ftplib`、`smtplib`。
- 源码字符串里不出现 `http://` / `https://`（例外：注释与 docstring 中的安装指引、
  以及 `http://127.0.0.1:11434` 这类**本地回环**地址 —— 回环地址应被显式允许）。
  实现方式：先用 `ast` 剥掉 docstring，再对剩余代码行做正则；或直接对 `ast.Str`/`ast.JoinedStr` 之外的部分检查。
  把豁免规则写在测试注释里。
另外再加一条：扫描 `document_processing/*.py`，断言**不存在**任何绝对路径字面量
（`/usr/`、`/opt/`、`/home/`、`/tmp/`、`C:\`）——这是硬性要求 #12（Calibre 路径不得硬编码）
与「本地优先」的守卫。豁免与口径：

- **豁免**：`DESIGN.md` / `CONTRACT.md` / `prompts/`（文档）；docstring 与注释（先 `ast` 剥掉）；
  `__main__.py`。
- **入口文件例外**（`pipeline.py` / `cli.py` / `job_manager.py` / `api.py`）：它们的 `--help`
  文案里可能出现示例路径，所以对这些文件只断言「**函数默认值与模块级常量**里没有绝对路径」
  （真正的红线是默认值），用 `ast.arguments.defaults` + `ast.Assign` 的常量值来查。
- 其余库层文件（含你新写的三个）：全文件严格扫描，出现即失败。
- ★ 若在**你无权修改**的文件里扫出违规：不要改它，也不要为了让测试变绿而把它加进豁免名单；
  在该测试里用 `xfail(strict=True, reason=...)` 单独列出这个文件，并写进 `CONTRACT_CHANGE_REQUEST`
  交给主会话裁定。

### `tests/test_doc_ocr.py`
- 全部 OCR 实测用例打 `@pytest.mark.ocr`；模块顶部用
  `pytestmark = pytest.mark.ocr` 或逐函数标记，并在引擎不可用时 `pytest.skip`。
  判定方式：`document_processing.ocr_engine.detect_engines()["preferred"] is None` → skip 整个模块。
- 必测：
  1. `detect_engines()` 返回结构完整（4 个键），且**不加载模型**（用耗时断言 < 2s 证明）。
  2. `OcrCache`：put→get 命中；改 dpi/lang/engine 后 miss；损坏文件 miss 且被删除；
     `pdf_sha256_prefix` 变化后 miss；原子写（中途不产生半个文件）。
  3. `RapidOcrEngine.ocr_page` 对 `tests/fixtures/sample_scanned.pdf` 第 0 页 →
     返回非空 `TextBlock` 列表、`source_type=="ocr"`、`ocr_engine=="rapidocr"`、
     `confidence` 在 0..1、`block_id` 格式匹配 `^p\d{4}b\d{3}$`、
     **识别出的文本包含中文**（该 PDF 由中文字体渲染，断言 `cjk_ratio(joined) > 0.3`）。
  4. `ocr_pages` 二次调用缓存 100% 命中：`cache.stats()["hits"] == 页数`、`misses == 0`，
     且两次返回的文本完全一致。
  5. 单页失败不中断：monkeypatch 引擎让第 2 页抛异常 → 其余页正常、第 2 页返回 `[]`、
     有 error 级日志事件。
  6. `get_engine(DocConfig(ocr="off"))` → `None`；`ocr="rapidocr"` 而引擎缺失 → `RuntimeError` 且消息含安装指引
     （用 monkeypatch 让 `find_spec` 返回 None 来模拟缺失，**不要真的卸载包**）。
- 为控制耗时，OCR 实测只跑**前 2 页**，dpi 用 150。整个测试文件应 < 3 分钟；若超过，标记 `@pytest.mark.slow`。

## 完成前必须执行（全绿才算完成）

```
.venv/bin/python -m pytest tests/test_doc_no_network.py -q
.venv/bin/python -m pytest tests/test_doc_ocr.py -q -m "ocr or not ocr"      # 含 skip 情况
.venv/bin/python -m pytest tests/ -q --ignore=tests/test_integration.py      # 全部单元测试不得回归
.venv/bin/python document_processing/ocr_cache.py
.venv/bin/python document_processing/ocr_engine.py
.venv/bin/python document_processing/ocr_pymupdf.py
.venv/bin/pip check
.venv/bin/python -c "import google.generativeai, proto, onnxruntime, rapidocr, pymupdf; print('双栈 OK')"
```

最后跑一次真实端到端冒烟（把输出贴进交付说明）：
```
.venv/bin/python -c "
from document_processing.config import DocConfig
from document_processing import ocr_engine, analyzer
cfg = DocConfig(pdf='tests/fixtures/sample_scanned.pdf', ocr='auto', ocr_dpi=150)
print('engines:', ocr_engine.detect_engines(cfg.tesseract_cmd))
pages = analyzer.classify_pages(cfg.pdf)
print('kinds:', [p.page_kind for p in pages])
scanned = [p.page_number for p in pages if p.page_kind in ('scanned','mixed','empty')]
eng = ocr_engine.get_engine(cfg)
res = ocr_engine.ocr_pages(cfg.pdf, scanned[:3], eng, cfg)
for n, blocks in res.items(): print(n, len(blocks), repr(''.join(b.original_text for b in blocks)[:120]))
"
```

## 交付说明（最后输出，中文）

1. 创建的文件清单，每个一句话说明。
2. ★ **rapidocr 3.10.0 的实测调用形态与返回结构**（这是其他代理和后续维护最需要的信息，请写详细，
   含你实际用的属性名/索引方式）。
3. ★ **pymupdf 2.1 的 OCR 能力实测结论**：`get_textpage_ocr` 是否可用、语言参数形态、是否需要 TESSDATA_PREFIX。
4. tesseract CLI 路径在本机是否可发现（`shutil.which` 结果），以及你如何让测试在无 tesseract 时优雅跳过。
5. 测试命令与结果（贴关键输出，含 OCR 实测识别出的中文样本前 100 字）。
6. 单页 OCR 耗时与整本 300 页书的预估耗时。
7. `CONTRACT_CHANGE_REQUEST`。
8. 超出契约的决策及理由。
