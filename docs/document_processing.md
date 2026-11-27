# 文档处理：PDF → EPUB / AZW3

本仓库在翻译系统之外附带一个**完全独立**的文档处理子系统：把 PDF（含扫描版）转成可以上架、
可以接着丢进翻译系统的电子书。它由 `document_processing/` 包提供，既能用命令行
（`make_ebook.py`），也能在 WebUI 的「文档处理」页面里点鼠标完成。

设计规格的权威文本在 [`document_processing/DESIGN.md`](../document_processing/DESIGN.md)，
模块级接口契约在 [`document_processing/CONTRACT.md`](../document_processing/CONTRACT.md)。
本文是**使用者视角**的说明。

---

## 1. 流水线是什么

```
PDF ──▶ analyze ──▶ extract ──▶ layout ──▶ ocr ──▶ order ──▶ chapters ──▶ proofread ──▶ epub ──▶ convert ──▶ qc
        页数/分类   文字层      分栏检测   仅扫页   阅读顺序   分章        LLM校对(默认关)  EPUB/TXT  AZW3/MOBI 质量报告
```

十个阶段的顺序是固定的（`--list-stages` 可以打印出来），每个阶段跑完都会在
`work/checkpoints/<stage>.done` 落一个标记，并记一份「这次吃的是什么范围」的指纹
（`<stage>.scope`）。所以：

- **Ctrl+C 或页面点「停止」不会白跑**：再跑一次（`--resume`，默认就是开的）会从断点继续，
  已完成的页直接复用 OCR 缓存，不重算。
- **改了配置会自动重算受影响的部分**：比如把 `--ocr-dpi` 从 200 改成 300，OCR 缓存键里含
  dpi，那一页会重新识别；上游阶段本轮真跑了，下游的旧标记一律作废（避免拿旧结果建新書）。
- **装好 Calibre 后点「恢复」能补出 AZW3**（见第 5 节）。

混合排版的 PDF 只会对**需要的页/区域**做 OCR：有文字层的页走原生提取，纯扫描页才渲染成图识别，
图文混排的页只对「没有文字的空块区域」补识别。

## 2. 装依赖（可选，不影响翻译）

```bash
pip install -r requirements-pdf.txt
```

这份 requirements 是**独立文件**，没装它的时候翻译功能完全照常。⚠️ 但安装顺序有坑，
`requirements-pdf.txt` 顶部注释里写了原因：`PyMuPDF 2.x → onnxruntime` 要求
`protobuf>=4.25.8`，而既有翻译栈的 `google-generativeai` 要求 `protobuf<5`。
文件里已显式钉住 `protobuf>=4.25.8,<5`，**不要放宽这个上界**，否则 `--model google`
翻译会直接坏掉。装完务必验证双栈共存：

```bash
pip check
python -c "import google.generativeai, proto, onnxruntime, rapidocr, pymupdf; print('双栈 OK')"
```

两个可选的**系统级**外部程序（不是 pip 包）：

| 程序 | 用途 | 没有会怎样 |
| --- | --- | --- |
| `tesseract` | OCR 兜底引擎（`--ocr tesseract` / `pymupdf` 路径需要） | 用 RapidOCR 就够；`--capabilities` 里会显示 `tesseract: false` |
| Calibre 的 `ebook-convert` | 产出 **AZW3 / MOBI** | **EPUB 照常产出**，任务状态记为 `completed_with_warnings`，装好 Calibre 后点「恢复」补出 AZW3 |

发现顺序一律是 `环境变量 → 配置项 → PATH`，代码里**不写死任何绝对路径**。

### 环境变量

| 变量 | 作用 |
| --- | --- |
| `MOL_DOC_DIR` | 数据根目录，默认仓库内 `doc_library/` |
| `MOL_EBOOK_CONVERT` | `ebook-convert` 可执行文件 |
| `MOL_TESSERACT_CMD` | `tesseract` 可执行文件 |
| `MOL_OCR_LANG` | RapidOCR 语言名，如 `chinese+english` |
| `MOL_OCR_DPI` | OCR 渲染分辨率（72–600，默认 200） |

### 能力自检

```bash
python make_ebook.py --info      # 人读的能力清单（依赖/引擎/Calibre 是否可用）
python make_ebook.py --capabilities  # 同一份信息，JSON 事件输出（WebUI 用的就是它）
```

## 3. 命令行用法

```bash
# 最省事：有文字层的 PDF，一路做到 EPUB
python make_ebook.py --pdf mybook.pdf

# 扫描版 + 中英混排 + 顺手要 AZW3
python make_ebook.py --pdf scan.pdf --ocr auto --ocr-lang chinese+english \
    --ocr-dpi 300 --formats epub,azw3

# 中断过？带 --doc-id 续跑（checkpoint + OCR 缓存都在 doc_library/jobs/<doc-id>/ 里）
python make_ebook.py --pdf scan.pdf --doc-id 3f2a… --resume

# 先做识别、停下人工校正，校正完再建书
python make_ebook.py --pdf scan.pdf --mode review
python make_ebook.py --doc-id 3f2a… --from-review --formats epub,azw3

# 只想从某个阶段重跑（前面的数据直接复用库里的）
python make_ebook.py --doc-id 3f2a… --stage chapters --formats epub
```

常用参数（完整列表 `python make_ebook.py --help`）：

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `--pdf` | — | 输入 PDF；`--from-review` 时可省，用 `--doc-id` 定位 |
| `--doc-id` | 自动生成 | 文档身份。**续跑 / 校正后重建必须带上** |
| `--formats` | `epub` | `epub,azw3,mobi,txt` 任意组合 |
| `--ocr` | `auto` | `auto` / `rapidocr` / `pymupdf` / `tesseract` / `off` / `force` |
| `--ocr-lang` | `chinese+english` | RapidOCR 语言名 |
| `--ocr-dpi` | `200` | 扫描页渲染分辨率（72–600） |
| `--chapters` | `auto` | `auto` / `bookmarks` / `heuristics` / `llm` / `none` |
| `--mode` | `auto` | `auto` 一路建书；`review` 分章就绪后停下等人工校正 |
| `--proofread` | **关** | 开启 LLM 校对（见第 6 节） |
| `--config` | — | JSON 配置文件（优先级：命令行 > JSON > 环境变量 > 默认值） |

密钥（LLM 校对的 `api_key`）建议写进 `--config` 的 JSON，不要放命令行参数里。
`python -m document_processing` 与 `python make_ebook.py` 等价。

## 4. WebUI 里怎么用

侧边栏 **「文档处理」**（`/docs`）。整个流程不需要碰命令行：

1. **上传 PDF**（拖拽或点选，XHR 上传带进度条）。同一份 PDF 重复上传不会堆重复记录——
   按源文件 SHA-256 查重，命中时提示「这份 PDF 已在库中」，直接续跑即可。
   文件落在 `doc_library/sources/<doc_id>/`，**永不自动删除**。
2. **建处理任务**：选 OCR 引擎（探测不到的引擎会置灰并写明原因）、语言、dpi、分章方式、
   输出格式、运行模式（自动 / 人工校正）。没装 Calibre 时 `azw3`/`mobi` 会置灰标注
   「需安装 Calibre」，`epub`/`txt` 始终可选。
3. **看进度**：总百分比 + 十个阶段的芯片进度条 + 速度曲线 + 实时日志终端 + 停止/恢复按钮。
   与翻译任务**互不阻塞**——同一时间可以一边跑文档转换、一边跑翻译。
4. **人工校正**（`/docs/:id/review`，模式选「人工校正」时）：左边页面预览图，点右侧文本块会在图上
   高亮它的框；右边每块同时显示**原文**（只读、灰底，永远不变）和**校正后文本**（可编辑），
   差异做字符级高亮（增绿、删红删除线）。快捷键：`Ctrl+S` 保存本页改动、`Alt+←` / `Alt+→` 翻页。
   每页可标记 `未审核 / 审核中 / 通过 / 待处理`，「待处理」可以填原因。
   有 LLM 校正的页可以单独「回退本页 LLM 校正」，**人工校正不受影响**。
5. **导出**：全部页审核完（或自动模式跑完）后下载 EPUB / AZW3 / TXT / MOBI。
   还可以一键 **「送到翻译书库」**——把产出的 EPUB 走既有的翻译上传接口灌进书库并跳到翻译任务页。
   这是两个子系统**唯一**的交汇点，其余完全隔离。

## 5. Calibre 缺失时发生了什么（重要）

要求 AZW3/MOBI 但机器上找不到 `ebook-convert` 时：

- `convert` 阶段返回 **deferred（跳过、不落 checkpoint）**，子进程退出码 2；
- 文档状态 `completed_with_warnings`，**EPUB 照常产出、照常可下载**；
- 日志里那条「未检测到 Calibre…」只出现一次，页面上会是黄色提示而不是红色失败。

★ 之后**装上 Calibre，对同一个文档点「恢复」**（或命令行带 `--doc-id … --resume`）就会补出 AZW3——
因为 convert 阶段没有 checkpoint，会被重新执行。这不是重跑整本书。

## 6. LLM 校对：默认关，且改不动原文

`--proofread` / WebUI 上的校对开关**默认关闭**。开启后它只会：

- 把建议写进 `corrections` 表并标记 `corrected_by='llm'`；
- **绝不**修改原始识别结果（`ocr_blocks.original_text` 在结构上不可写）；
- 可以一键回退：单页 `POST /api/doc/revert_llm`、全书同理，人工校正不受影响。

后端默认指向本地 Ollama（`http://127.0.0.1:11434/v1`，OpenAI 兼容），也支持任意
OpenAI 兼容接口（`--proofread-backend api --proofread-api-base … --proofread-api-key …`）。
分批带断点标记，不会重复花 token。

## 7. 数据放在哪

```
doc_library/                       # 根目录可用 MOL_DOC_DIR 覆盖，整目录已 gitignore
├── documents.db                   # SQLite（WAL 模式）
├── sources/<doc_id>/<原名>.pdf     # 原始 PDF，永不自动删除（删除文档时也要显式 purge=1）
└── jobs/<doc_id>/
    ├── work/
    │   ├── ocr_cache/page_0001.json   # 页面级 OCR 缓存（引擎+dpi+语言+sha 为键）
    │   ├── render/page_0001.png       # 前端预览图，按需生成
    │   ├── checkpoints/<stage>.done   # 阶段标记
    │   ├── checkpoints/<stage>.scope  # 该阶段本次的配置指纹
    │   └── job.json                   # 本次运行配置快照（api_key 已脱敏）
    ├── out/<name>.epub / .azw3 / …
    └── run.jsonl                      # 本次运行全部事件，可回放
```

## 8. 与翻译系统的隔离边界（红线）

- **没有**把 `pdf` 加进翻译侧的 `SUPPORTED_EXT`：PDF 不会漏进翻译书库、缓存列表、loader 分派。
  文档子系统有自己的目录、自己的上传路由。
- **没有**复用翻译的 `TaskManager`：文档任务用独立的 `DocumentJobManager` 单例，两边不互斥。
- **没有**复用翻译的进度协议：翻译侧靠正则刮 tqdm 进度条，文档侧是**每行一个 JSON 事件**的独立解析器。
- **独立的 SSE 流**（`/api/doc/stream`）与**独立的数据库**。
- 文档转换跑在**子进程**里（RapidOCR/onnxruntime 吃几 GB 内存，原生库崩了也不会带走 WebUI 服务）。
- WebUI 重启后**不再留孤儿进程**：启动时会扫库，把上次挂在 `running`/`building` 的任务标记为
  `stopped` 并提示「可点击恢复继续」。

## 9. 隐私

OCR 全程在本机完成（RapidOCR 本地模型 / 本机 tesseract），**不存在任何云端 OCR**，
PDF 与识别结果都不会离开这台机器。唯一可能出网的是**可选**的 LLM 校对，而它默认关闭，
且指向本地 Ollama 时也不出网。

## 10. 命令行 API 一览（给想自己接前端的读者）

所有端点都在 `/api/doc` 前缀下，注册在 SPA catch-all 之前（顺序是硬约束，否则会被前端路由吞掉）：

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/doc/info` | 能力探测（只探测不加载模型） |
| POST | `/api/doc/upload` | 上传 PDF（按 SHA-256 查重） |
| GET | `/api/doc/documents` | 文档列表 + 状态 + 产物 |
| POST | `/api/doc/analyze` | 只跑 analyze，返回页数/加密/逐页分类 |
| POST | `/api/doc/start` | 创建处理任务（起子进程） |
| GET | `/api/doc/status?id=` | 任务快照 |
| POST | `/api/doc/stop?id=` / `/api/doc/resume?id=` | 停止 / 从 checkpoint 恢复 |
| GET | `/api/doc/logs?id=&limit=` | 回放 `run.jsonl` |
| GET | `/api/doc/stream` | SSE 实时事件 |
| GET | `/api/doc/pages?id=` / `/api/doc/blocks?id=&page=` | 页状态分页 / 逐页块（原文+校正） |
| GET | `/api/doc/page_image?id=&page=&dpi=` | 页面 PNG 预览（按需渲染，dpi 50–300） |
| PUT | `/api/doc/correction` | 保存单块人工校正 |
| POST | `/api/doc/corrections` | 批量保存 |
| DELETE | `/api/doc/correction?…` | 撤销校正（回退到原文） |
| POST | `/api/doc/proofread` / `/api/doc/revert_llm` | LLM 校对 / 回退 LLM 校对 |
| PUT | `/api/doc/page_status` | 页审核状态 |
| POST | `/api/doc/build` | 从当前（已校正）数据建书 |
| GET | `/api/doc/qc?id=` | 质量报告 |
| GET | `/api/doc/download?id=&fmt=` | 下载产物（路径限定在 `doc_library` 内） |
| DELETE | `/api/doc/document?id=&purge=1` | 删任务与产物；**默认保留源 PDF** |

## 11. 故障排查

| 现象 | 处理 |
| --- | --- |
| `/api/doc/info` 返回的是 HTML | 路由被 SPA catch-all 吞了——检查 `app.include_router(doc_router)` 是否在 `# 前端静态托管` 块**之前** |
| 装了 PDF 依赖后 `google` 模型翻译报错 `MessageMapContainer` | protobuf 被顶到 7.x；`pip install "protobuf>=4.25.8,<5"` 后 `pip check` |
| AZW3 一直出不来 | WebUI「文档处理」页顶部会显示 Calibre 探测结果；装上后对同一文档点「恢复」 |
| 扫描页识别很差 | 提高 `--ocr-dpi` 到 300，或对全书 `--ocr force` 强制 OCR（原文字层块会被标 `superseded`，不删数据、可回退） |
| 段落碎/被误缝 | 加 `--no-stitch` 对照排查（默认开启跨块缝合） |
| 想从头重跑 | `--no-resume`（忽略 checkpoint）；要连 OCR 缓存一起作废就删 `jobs/<doc_id>/work` |
| 服务重启后任务显示「已中断」 | 点「恢复」，会从断点继续，不会重复已完成的页 |
| WebUI 前端改了没生效 | `dist/` 是提交进 git 的：`cd webui/frontend && npm run build` 后刷新（Ctrl+Shift+R） |
