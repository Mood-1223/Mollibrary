# 任务：实现 Calibre AZW3 转换适配层（阶段 4）

你在 `/home/lain/Desktop/Mollibrary` 仓库中工作。阶段 1-3 已交付（提取/OCR/校正/EPUB 全链路可跑）。
本次只做一件事：把 EPUB 转成 AZW3，并优雅处理 Calibre 缺失的情况。

## 必读

1. `document_processing/DESIGN.md` §2（要求 #11 #12）§7.9 §9（阶段 4 验收门）§10
2. `document_processing/CONTRACT.md`「B · 成书层」的 `calibre_adapter.py` 段
3. 已交付源码（签名以实际代码为准）：`models.py`（`OUTPUT_FORMATS`/`emit_log`/`emit_progress`）、
   `config.py`（`DocConfig.ebook_convert_cmd`/`apply_env`/`resolved_output_dir`）、
   `storage.py`（`record_output`/`list_outputs`/`get_document`）、`pipeline.py`（`convert` 阶段现在如何 skip）

## 环境事实

- Calibre **7.6.0**，`/usr/bin/ebook-convert` **在 PATH 中**，`shutil.which("ebook-convert")` 可命中。
- venv `.venv/bin/python`。装包用 `export https_proxy=http://127.0.0.1:7890`；装完必须
  `pip check` + `python -c "import google.generativeai, proto, onnxruntime"` 双栈验证。
- ⚠ **绝对禁止把 `/usr/bin/ebook-convert` 或任何绝对路径写进源码默认值**（硬性要求 #12）。
  发现顺序只能是：env `MOL_EBOOK_CONVERT` → `cfg.ebook_convert_cmd` → `shutil.which("ebook-convert")`
  → `shutil.which("ebook-convert.exe")` → `None`。
  有测试会扫源码里的绝对路径字面量（`/usr/`、`/opt/`、`C:\`），**测试文件里也要避免**，
  用 `monkeypatch.setenv` / `monkeypatch.setattr(shutil, "which", ...)` 来构造场景。

## 你要创建的文件（只准这些）

- `document_processing/calibre_adapter.py`
- `tests/test_doc_calibre.py`

## ★ pipeline 已接好线 —— 不要改 pipeline.py，也不要改 test_doc_pipeline.py

主会话在阶段 1 就把 `convert` 阶段**前瞻性接好了**（`pipeline.py::_st_convert`，995-1029 行）：
它通过 `lazy_layer("calibre_adapter")` 发现你的模块，模块一旦存在就自动生效，**无需任何接线改动**。
实测它已经做了这些事（你只管实现被调用的函数，别重复做）：

- `targets = [f for f in cfg.formats if f in ('azw3','mobi')]`，只把 azw3/mobi 传给你；
  formats 只含 epub/txt 时 `_out_of_scope` 直接 skip convert（你根本不会被调用）。
- 调 `calibre_adapter.convert_document(conn, cfg, doc_id, targets)`（★ 四个**位置**参数）。
- 模块缺失 / 没有 epub 记录 / convert_document 抛异常 → 它自己 warn + DEFERRED，EPUB 不受影响。
- **它自己**对每个返回 row 调 `storage.record_output(...)`、`emit_log`、累计 `self.produced`、
  并对「要了却没拿到」的格式 warn。所以 **convert_document 不要自己调 record_output**
  （CONTRACT 伪代码 `convert_document -> record_output` 指的就是 pipeline 在你之后记录）。
- 它读 row 的字段：`format`(或 `fmt`)、`path`、`size`(或 `size_bytes`)、`sha256`。
  ★ 你返回的 row **必须含 `sha256`**，否则 pipeline 会用 None 覆盖（record_output 是 INSERT OR REPLACE）。

`tests/test_doc_pipeline.py::test_requested_azw3_without_calibre_still_delivers_epub` 已被主会话
改成**注入假 calibre 层**（密闭，模拟「找不到 Calibre」）。它注入的假模块
`convert_document(conn, cfg, document_id, formats)` 就是上面这个位置签名 —— 你的真实函数
签名必须与之一致。端到端出 azw3 的测试请放进 **你自己的 `tests/test_doc_calibre.py`**
（标 `@pytest.mark.calibre`），不要碰 test_doc_pipeline.py。

## 绝对禁止

- 禁止修改 `models/config/storage/analyzer/extractor/layout_analyzer/header_footer/reading_order/`
  `chapter_detector/cover/ebook_builder/ocr_*/ocr_cache/correction/review_store/proofread_llm/`
  `quality_checker/cli.py`、**`pipeline.py`**、**`tests/test_doc_pipeline.py`**、`make_ebook.py`、
  `conftest.py`、`DESIGN.md`、`CONTRACT.md`。
- 禁止修改 `book_maker/**`、`webui/**`、`requirements*.txt`、`pyproject.toml`。
- 禁止 import 网络库。禁止裸 `print`。

## 实现要点

### `calibre_adapter.py`

```python
class CalibreNotFound(RuntimeError):
    """带 .hint 属性：中文可操作建议。"""

def find_ebook_convert(override: str | None = None) -> str | None: ...
def calibre_version(exe: str) -> str | None: ...
def convert_from_epub(epub_path, fmt: str, out_path, exe: str, *, timeout: int = 1800) -> Path: ...
def convert_document(conn, cfg, document_id: str, formats: list[str]) -> tuple[list[dict], list[str]]: ...
```

- `calibre_version`：`subprocess.run([exe, "--version"], capture_output=True, timeout=30)`，
  解析首行版本号；失败返回 `None`（不抛）。
- `convert_from_epub`：
  - `fmt` 必须在 `OUTPUT_FORMATS` 且不为 `epub`（epub 是输入）；`txt` **不走 Calibre**，直接文本写出。
  - `subprocess.run([exe, str(epub), str(out)], capture_output=True, text=True, timeout=timeout)`。
  - Windows：`creationflags=subprocess.CREATE_NO_WINDOW`（用 `sys.platform == "win32"` 守卫，
    且 `CREATE_NO_WINDOW` 需 `getattr(subprocess, "CREATE_NO_WINDOW", 0)` 容错）。
  - 输出目录先 `mkdir(parents=True, exist_ok=True)`。
  - 失败（returncode != 0 或产物不存在/为空）→ `RuntimeError`，消息含
    `fmt`、`exe`、returncode、**stderr 末尾 2000 字符**、以及一句可操作建议。
  - `subprocess.TimeoutExpired` → 转成 `RuntimeError("Calibre 转换超时（{timeout}s）...")`。
  - 成功 → `emit_log(f"已生成 {fmt.upper()}：{out.name}")`，返回 `Path`。
- `convert_document`：
  - 找到 `exe`（`find_ebook_convert(cfg.ebook_convert_cmd)`）；
    **找不到时不抛异常**：返回 `([], ["未检测到 Calibre ebook-convert，已保留 EPUB；安装 Calibre 或设置环境变量 MOL_EBOOK_CONVERT 后可导出 AZW3"])`
    并 `emit_log(该文案, "warn")`（硬性要求 #11）。
  - 需要 DB 里已记录的 epub 路径作为输入：`storage.list_outputs(conn, document_id)` 取 `fmt=="epub"` 那条；
    没有则返回 `([], ["没有可转换的 EPUB，请先执行 epub 阶段"])`。
  - 对 `formats` 里除 `epub` 外的每个格式转换；**单个格式失败不影响其他格式**，
    失败信息进 warnings，成功的进 outputs。（pipeline 传进来的 `formats` 已是 azw3/mobi 子集，
    且 pipeline 已预先确认存在 epub 记录；你内部的 epub 检查只为 standalone 调用兜底。）
  - ★ **不要自己调 `storage.record_output`** —— pipeline 拿到你返回的 row 后会记录（见上文）。
    你只负责产出文件 + 算 sha256（可在本模块内写一个通用 `_sha256`，复用 `analyzer.pdf_sha256`
    的思路但不要改它）+ 返回 row。
  - 返回 `(outputs, warnings)`，`outputs` 元素形状（pipeline 与 emit_result 都按这个读）：
    `{"format": fmt, "path": str, "size": int, "sha256": str}`。★ **sha256 必填**。
  - 进度：`emit_progress("convert", i, max(len(formats)-1, 1), msg=f"转换 {fmt}")`。

### pipeline `convert` 阶段接线 —— 已存在，只读参考，**不要改**

`pipeline.py::_st_convert`（995-1029 行）已经是这样（节选）：

```python
targets = [f for f in cfg.formats if f in _CONVERSION_FORMATS]   # ('azw3', 'mobi')
calibre_adapter = lazy_layer("calibre_adapter")
if calibre_adapter is None:
    self._warn("Calibre 适配层尚未实现（阶段 4）..."); return DEFERRED
epubs = [r for r in storage.list_outputs(conn, doc_id)
         if r["fmt"] == "epub" and Path(str(r["path"])).is_file()]
if not epubs:
    self._warn("没有可转换的 EPUB..."); return DEFERRED
outputs, warnings = calibre_adapter.convert_document(conn, cfg, doc_id, targets)
for w in warnings or []:
    self._warn(str(w))
for row in outputs or []:
    storage.record_output(conn, document_id=doc_id, fmt=row["format"], path=row["path"],
                          size_bytes=row.get("size"), sha256=row.get("sha256"))
    self.produced.add(row["format"]); models.emit_log(f"已输出 {row['format']}：{row['path']}")
missing = set(targets) - set(self.produced)
if missing:
    self._warn(f"未产出 {sorted(missing)}...EPUB 已保留...")
```

你交付 `calibre_adapter.py` 后这段自动生效。**不要修改它**，也不要修改 `_out_of_scope`
（formats 只含 epub/txt 时它已 skip convert）。`_st_convert` 返回 None（非 DEFERRED）即记 done。

### `tests/test_doc_calibre.py`

**大部分测试必须能在没有 Calibre 的机器上跑**（用 monkeypatch 模拟），
只有标记 `@pytest.mark.calibre` 的实测用例才要求真机有 Calibre，且缺失时自动 skip。

1. `find_ebook_convert` 四级优先级，逐级 monkeypatch 验证：
   - `MOL_EBOOK_CONVERT` 环境变量存在 → 返回它（即使 `which` 也能命中别的）；
   - 无 env、有 `override` → 返回 override；
   - 都没有、`shutil.which("ebook-convert")` 返回假路径 → 返回该假路径；
   - `which` 全返回 None → 返回 `None`。
   - Windows 分支：monkeypatch `sys.platform="win32"` 且 `which("ebook-convert")` 为 None、
     `which("ebook-convert.exe")` 返回假路径 → 返回后者。
2. ★ **源码扫描断言无硬编码路径**：读 `document_processing/calibre_adapter.py` 源码，
   正则断言不含 `/usr/`、`/opt/`、`/bin/`、`C:\\`、`Program Files`、`/home/`。
3. `CalibreNotFound` 的 `.hint` 含中文可操作建议（提到 `MOL_EBOOK_CONVERT`）。
4. `convert_document` 在 `find_ebook_convert` 返回 None 时：**不抛异常**、
   返回 `(outputs=[], warnings=[...])`、warning 文案提到「已保留 EPUB」。
5. `convert_document` 无 epub 记录时的 warning 正确。
6. `convert_from_epub` 失败路径：monkeypatch `subprocess.run` 返回 returncode=1 + 假 stderr →
   抛 `RuntimeError` 且消息含 stderr 片段；monkeypatch 抛 `TimeoutExpired` → 抛 `RuntimeError` 含「超时」。
7. `convert_from_epub` 成功路径：monkeypatch `subprocess.run` 让它**真的创建**一个假 azw3 文件
   （side_effect 写文件）并返回 returncode=0 → 返回 Path、文件存在且非空。
   （★ record_output 由 pipeline 负责，不在 convert_from_epub 里测；端到端记录在 #10 用真实 DB 验证。）
8. `fmt="txt"` 不调用 subprocess（断言 `subprocess.run` 未被调用），直接写出文本。
9. **真机实测**（`@pytest.mark.calibre`，`shutil.which("ebook-convert")` 为 None 时 skip）：
   用 `ebook_builder.build_epub` 现造一个中文 EPUB → `convert_from_epub(..., "azw3", ...)` →
   断言产物存在、非空、大小 > epub*0.3、且 `zipfile.is_zipfile(azw3)` 为 False（azw3 是 KF8 容器不是 zip，
   若实测发现是 zip 就按实测改断言并说明）。
   把实测耗时与产物大小贴进交付说明。
10. **端到端**（`@pytest.mark.calibre`）：`pipeline.run(cfg)` 且 `cfg.formats=["epub","azw3"]` →
    返回 0、`list_outputs` 里同时有 epub 与 azw3（★ 这一步才验证 record_output——由 pipeline 记录）、
    **epub 仍然存在**（要求：保留 EPUB）、事件流里有 `result` 事件且 `outputs` 含两个格式。
11. ★ **convert_document 不自己记录**：monkeypatch `find_ebook_convert` 返回假 exe、
    monkeypatch `convert_from_epub`（或 subprocess.run）真的写一个假 azw3 文件 →
    直接调 `convert_document(conn, cfg, doc_id, ["azw3"])` → 断言返回 row 含
    `format/path/size/sha256` 四键、sha256 非空，且调用后 `storage.list_outputs` **没有**新增 azw3 行
    （记录是 pipeline 的职责，convert_document 只产出 + 返回）。

## 完成前必须执行（全绿）

```
.venv/bin/python -m pytest tests/test_doc_calibre.py -q
.venv/bin/python -m pytest tests/ -q --ignore=tests/test_integration.py     # 零回归，含既有 pipeline 测试
.venv/bin/python document_processing/calibre_adapter.py                     # __main__ 自测
# 真机端到端（把输出贴进交付说明）：
rm -rf /tmp/mol-azw3
.venv/bin/python make_ebook.py --pdf tests/fixtures/sample_text.pdf --formats epub,azw3 --ocr off --doc-root /tmp/mol-azw3
find /tmp/mol-azw3 -name '*.epub' -o -name '*.azw3' | xargs ls -la
.venv/bin/pip check
```

## 交付说明（中文）
1. 文件清单。2. 真机端到端输出（事件流关键行 + 产物 ls）。3. azw3 实测形态（是否 zip、大小比、耗时）。
4. 测试结果。5. `CONTRACT_CHANGE_REQUEST`。6. 超出契约的决策。
