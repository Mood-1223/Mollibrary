# 任务：实现 document_processing 基础层（F0）

你在 `/home/lain/Desktop/Mollibrary` 仓库中工作。这是 Mollibrary（AI 双语图书翻译工具，Python + FastAPI + Vue3）
新增的「PDF → OCR → 人工校正 → EPUB → AZW3」子系统的**第一步：基础层**。

## 必读（先读再写，不要跳过）

1. `document_processing/DESIGN.md` —— 权威设计。重点读 §1（现状事实）、§2（15 条硬性要求映射）、
   §3（目录布局）、§4（**SQLite Schema 精确 DDL**）、§5（事件协议）、§10（红线隔离边界）。
2. `document_processing/CONTRACT.md` —— 通用规则 + **F0 段的精确接口签名**。
3. `book_maker/pdf2ebook/models.py` —— 上一轮的半成品，其事件协议思路可借鉴，但**不要照抄**，
   以 CONTRACT.md 的签名为准。（该目录将在后续阶段删除，不要修改它。）

## 你要创建的文件（只准创建/修改这些）

- `document_processing/__init__.py`
- `document_processing/models.py`
- `document_processing/config.py`
- `document_processing/storage.py`
- `tests/conftest.py`
- `tests/test_doc_config.py`
- `tests/test_doc_storage.py`
- `requirements-pdf.txt`

## 你要修改的文件（只做追加，不得删改既有内容）

- `pyproject.toml`：追加 `[tool.pytest.ini_options]` 段（markers: ocr / slow / calibre）。
  **不要设置 `testpaths`**（会改变既有 38 个用例的发现方式）。不要动 `[project]`、`[tool.pdm]`、`[build-system]` 任何既有段落。
- `.gitignore`：追加 `doc_library/` 与 `*.db-wal`、`*.db-shm`。

## 绝对禁止（红线，违反即返工）

- 禁止修改 `book_maker/**`、`make_book.py`、`bootstrap.py`、`requirements.txt`（PDM 生成）、
  `webui/server.py`、`webui/frontend/**`、`config.json`。
- 禁止在 `models.py` / `config.py` / `storage.py` 里 import `fitz`/`pymupdf`/`ebooklib`/`rapidocr`/`openai`。
  这三个文件必须是**纯 stdlib**，任何模块都能安全 import。
- 禁止硬编码任何绝对路径作为默认值（`/usr/bin/...`、`/home/lain/...`、`C:\...`）。
  发现顺序只能是 env → config → `shutil.which`。
- `storage.py` 中**不得存在**任何修改 `ocr_blocks.original_text` 的函数或 SQL。
  唯一的 `ocr_blocks` UPDATE 入口是 `update_block_layout(...)`，其 SQL 只能涉及
  `order_index` / `block_kind` / `confidence` / `lang_hint`。

## 实现要点（必须严格遵守）

### models.py
按 CONTRACT.md「F0 · models.py」实现全部常量元组、6 个 dataclass、11 个 emit_* 函数、4 个文本工具函数。
- `TextBlock.to_row(document_id)` 返回的元组顺序必须与 `storage.insert_blocks` 的 INSERT 列顺序一致，
  并在两处都写注释标明列序，避免以后错位。
- `emit_*` 全部走 `print(json.dumps(..., ensure_ascii=False), flush=True)`。
  这是子进程 → server 的唯一通道，**任何其他 print 都会破坏协议**。
- `normalize_for_match`：数字→`#`、去掉所有空白、转小写。
- `is_page_number_line` 要能识别：`12`、`- 12 -`、`— 12 —`、`第12页`、`第 12 页`、`Page 12`、`P.12`、`-12-`。

### config.py
按 CONTRACT.md「F0 · config.py」实现 `ProofreadConfig` 与 `DocConfig`。
- `ProofreadConfig.enabled` 默认必须是 **False**（硬性要求 #7：默认不自动改写原文）。
- `apply_env()` 读取：`MOL_DOC_DIR`、`MOL_TESSERACT_CMD`、`MOL_EBOOK_CONVERT`、`MOL_OCR_LANG`、`MOL_OCR_DPI`。
  env 优先级高于 JSON 配置文件。
- `resolved_doc_root()`：`self.doc_root` > env `MOL_DOC_DIR` > `<repo_root>/doc_library`。
  repo_root 用 `Path(__file__).resolve().parent.parent` 推导，**不要硬编码**。
- `validate()` 至少检查：pdf 存在且是 .pdf；formats 全部在 `OUTPUT_FORMATS` 内；
  ocr 在 `OCR_ENGINES` 内；chapters 在 `CHAPTER_MODES` 内；mode in ("auto","review")；
  ocr_dpi 在 72..600；`from_review=True` 时 doc_id 非空。返回错误消息列表（中文），空列表 = 合法。
- `db_path()` = `resolved_doc_root()/"documents.db"`。
- 各 `*_dir()` 路径严格按 DESIGN.md §3.2 的布局。
- `ensure_dirs()` 创建全部目录（幂等）。
- `from_dict` 要能容忍未知键（忽略）与缺失键（用默认值）。

### storage.py
按 CONTRACT.md「F0 · storage.py」实现全部函数，DDL 严格照抄 DESIGN.md §4。
- `connect()`：`sqlite3.connect(path, timeout=30, isolation_level=None)` 之外，
  **必须**执行 4 条 PRAGMA：`journal_mode=WAL`、`busy_timeout=10000`、`synchronous=NORMAL`、`foreign_keys=ON`。
  设 `row_factory = sqlite3.Row`。
- `insert_blocks()`：`INSERT OR IGNORE`，**同一页一个事务**（`with conn:`），返回实际新增行数
  （用 `cursor.rowcount` 累加，或插入前后 `changes()` 差值）。重复插入同一 `block_id` 必须返回 0 且
  原 `original_text` 逐字节不变 —— 这是硬性要求 #5 的落地点，必须有测试覆盖。
- `effective_blocks()` / `iter_effective_book()` 必须查 `v_effective_blocks` 视图，
  **不得**自己写 JOIN（视图是「校正不覆盖原文」的唯一权威）。
- `delete_document_blocks()` 签名带 `*, confirm: bool = False`，`confirm` 不为 True 时抛 `RuntimeError`。
- checkpoint 三函数（`stage_done`/`mark_stage_done`/`clear_checkpoints`）操作
  `cfg.checkpoint_dir()/f"{stage}.done"` 文件；`clear_checkpoints(from_stage=...)` 按
  `models.STAGES` 顺序清除该阶段及其之后的所有 checkpoint。

### tests/conftest.py（新增，但对既有测试必须零副作用）
提供 fixture：
- `doc_root(tmp_path)` → 临时 doc_library 根
- `sample_text_pdf()` → `tests/fixtures/sample_text.pdf` 的绝对路径（不存在则 `pytest.skip`）
- `sample_scanned_pdf()` → 同上
- `db(tmp_path)` → 已 `init_db` 的 connection，测试后 close
- `doc_cfg(tmp_path, sample_text_pdf)` → 一个可用的 `DocConfig`
**只加 fixture，不要加任何 `pytest_collection_modifyitems` / `collect_ignore` / autouse fixture**，
否则会改变既有 38 个用例的行为。

### 测试要求
- `tests/test_doc_config.py`：JSON 往返、env 覆盖优先级、未知键容忍、`validate()` 对每种非法输入都报错、
  路径推导正确（用 tmp_path，不依赖真实 repo 布局）。
- `tests/test_doc_storage.py` 必须覆盖：
  1. `init_db` 幂等（连跑两次不报错）；全部表与视图存在。
  2. **original_text 不可变**：插入块 → 再次插入同 block_id 但不同文本 → 断言 DB 里仍是第一次的文本，
     且 `insert_blocks` 返回 0。
  3. **源码级断言**：读 `document_processing/storage.py` 源码，用正则断言不存在
     `UPDATE\s+ocr_blocks` 与 `original_text\s*=` 同时出现在一条语句里；
     并断言 `original_text` 只出现在 CREATE TABLE / INSERT 列清单 / SELECT 中。
  4. `v_effective_blocks` 语义：无校正 → `effective_text == original_text`、`text_origin=='original'`；
     写入 human 校正 → `effective_text == corrected_text`、`text_origin=='human'`，
     且 `original_text` 列仍是原值；`delete_correction` → 自动回退到原文。
  5. `update_block_layout` 能改 `order_index`/`block_kind`，且改完 `original_text` 不变。
  6. `delete_document_blocks(confirm=False)` 抛错；`confirm=True` 生效。
  7. 双连接并发写（模拟子进程 + server 两个 writer）不抛 `database is locked`：
     开两个 connection，交替插入 200 个块 + 50 条校正，全部成功。
  8. `list_page_states` 的各 filter 值行为正确；`count_pages_by_review` 计数正确。
  9. checkpoint：`mark_stage_done` 后 `stage_done` 为真；`clear_checkpoints(from_stage="ocr")`
     清掉 ocr 及其后阶段、保留之前的。

### requirements-pdf.txt（新建）
```
# PDF -> EPUB/AZW3 子系统依赖（可选安装；不安装时翻译功能完全不受影响）
# 安装： pip install -r requirements-pdf.txt
PyMuPDF>=1.24
Pillow>=10.0
ebooklib>=0.18          # 已在主依赖中，此处仅声明
# OCR（二选一或都装）
rapidocr>=3.0           # 首选，自带 onnxruntime 模型
# rapidocr-onnxruntime>=1.3   # rapidocr 3.x 装不上时的替代
# OCR 兜底：系统 tesseract 二进制（非 pip 包），通过 MOL_TESSERACT_CMD 或 PATH 发现
# 测试夹具生成
img2pdf>=0.5
fpdf2>=2.7
```
（以上是意图，具体版本号你可按实际可安装情况微调，但**必须保留注释说明**。）

## 环境与验证

- 项目 venv：`/home/lain/Desktop/Mollibrary/.venv`（Python 3.12.3）。所有 python/pytest 命令都用 `.venv/bin/python`。
- 注意：`pymupdf` 可能正在后台安装中。F0 三个模块是纯 stdlib，**不需要** pymupdf，不要因为它缺失而卡住。
- 完成后必须执行并全部通过：
  ```
  .venv/bin/python -m pytest tests/test_doc_config.py tests/test_doc_storage.py -q
  .venv/bin/python -m pytest tests/test_glossary.py tests/test_order.py -q     # 既有测试回归，必须仍全绿
  .venv/bin/python -c "import document_processing.models as m, document_processing.config as c, document_processing.storage as s; print('F0 import OK', len(m.STAGES))"
  ```
- 每个模块底部的 `if __name__ == "__main__":` 自测入口也要能跑：
  `.venv/bin/python document_processing/storage.py` 应打印一个自建的临时 DB 的表清单。

## 交付说明（最后输出）

用中文输出，包含：
1. 创建/修改的文件清单（逐个一句话说明）。
2. 测试命令与结果（通过数/失败数，原样贴关键输出）。
3. `CONTRACT_CHANGE_REQUEST` 段：如果你发现 CONTRACT.md 的接口有缺陷或缺函数，列出来（不要自行改 CONTRACT.md）。
4. 任何你做的、超出契约的决策及理由。
