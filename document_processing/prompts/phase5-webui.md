# 任务：WebUI 集成（阶段 5）—— DocumentJobManager + /api/doc/* + 前端两个视图

你在 `/home/lain/Desktop/Mollibrary` 仓库中工作。`document_processing/` 后端全链路（阶段 1-4）已交付并测试通过。
本次把它接进现有 FastAPI + Vue3 WebUI，**且绝对不能破坏现有翻译功能**。

这是整个项目风险最高的一步：`webui/server.py` 是 1140 行的单文件后端，既有翻译任务全靠它。
下面的「现状事实」是**已核实**的，直接采用，不要重新勘察。

**执行方式（建议）**：本阶段文件多，可用子代理沿两条线并行——① 后端（`job_manager.py` + `api.py` +
`server.py` 追加式集成 + `tests/test_doc_job_manager.py` + `tests/test_doc_api.py`）；② 前端（`docstore.js` +
两个 Vue 视图 + `App.vue`/`main.js`/`api.js` 追加 + `npm run build`）。两条线都**严格照 DESIGN §6 与本文接口契约**
编码，保证路由路径/请求体/响应键一致（前端 `api.js` 方法名与后端路由一一对应）。最后由你统一做真机冒烟 + 全量回归。
** server.py 的集成只能由一个代理做**（避免并发改同一文件）；它是纯追加，见第三节。

---

## 一、现状事实（已核实，照用）

### 后端 `webui/server.py`
- FastAPI 0.128 + uvicorn **单进程单事件循环**（`uvicorn.run(app, host, port, log_level="warning")`，1140 行）。
  → 全局单例安全；**禁止 `--workers N`**。
- **SPA catch-all 在 `server.py:1119`**：`@app.get("/{full_path:path}")`；`/assets` 的 `StaticFiles` mount 在 `1117`。
  ★ 二者都在 `if DIST_DIR.exists():`（**1116 行**）这个块里；dist 已提交进 git 故该块必然生效。
  FastAPI 按注册顺序匹配 → ★ **你的新路由必须注册在 catch-all（1119）之前**，否则会被吞掉返回 index.html。
  实现方式：把文档路由放进 `document_processing/api.py` 的 `APIRouter`，在 server.py 里
  `app.include_router(doc_router)`。**最稳的插入点**：紧跟最后一个既有路由 `GET /api/download`（1106-1111）之后、
  `# ---------------- 前端静态托管 ----------------`（**1114 行**）这行注释**之前**。
  这样它一定早于 1116 的 `if DIST_DIR.exists():` 块（mount 1117 + catch-all 1119）。
- 现有任务执行：`class TaskManager`（`server.py:235`），模块级全局单例 `TASK = TaskManager()`（`525`）。
  `start()` 在 `state=="running"` 时抛 `HTTPException(409, "已有任务在运行")`（346-347）。
  → **不能复用**（文档任务与翻译任务要能并存）。新建 `DocumentJobManager`，**与 `TASK` 无互斥**。
- 现有进度协议**不是 JSON**：正则刮 tqdm 进度条（`TQDM_RE`，`server.py:109-112`）+ `strip_markup` 去 rich 标签（115）+
  `_ingest`（437-454）。→ **禁止改 `_ingest`/`TQDM_RE`/`strip_markup`**；文档任务用**独立解析器**。
- 子进程启动范式（照抄这个，已验证可靠）：
  `subprocess.Popen(cmd, stdout=PIPE, stderr=STDOUT, stdin=DEVNULL, cwd=PROJECT_ROOT, text=True,
  encoding="utf-8", errors="replace")`；Windows 加 `creationflags=CREATE_NEW_PROCESS_GROUP`；
  env 加 `PYTHONUNBUFFERED=1`/`PYTHONIOENCODING=utf-8`/`PYTHONUTF8=1`；
  读线程 `run_in_executor(None, self.proc.stdout.readline)`；
  停止 = SIGINT（Win 用 `CTRL_BREAK_EVENT`）→ 等 12s → `terminate()` → 等 5s → `kill()`。
- 密钥/配置走临时 JSON 文件（`webui/runs/task_config.json`，POSIX 下 chmod 0o600），**不进 argv**。照此办理。
- SSE 范式：`/api/task/stream`（896）用 `text/event-stream`，订阅者是 `asyncio.Queue(maxsize=5000)` 集合，
  `put_nowait` 满则静默丢弃；15s 无事件发 `: keepalive\n\n`；响应头
  `Cache-Control: no-cache` + `X-Accel-Buffering: no`。事件名 `hello|log|progress|status`。
- `save_json`（219）用 `.tmp` + `Path.replace` 原子写；`load_json`（211）吞异常返回默认值。
- 上传：`POST /api/books/upload`（692），`SUPPORTED_EXT = {"epub","txt","srt"}`（58）。
  ★ **禁止往 `SUPPORTED_EXT` 加 `pdf`** —— 它同时把守 `/api/books`、`/api/cache`、上传校验、loader 分派，
  加了 PDF 会漏进翻译书库。文档子系统用**自己的目录和自己的路由**。
  现有上传的缺陷（**不要复制**）：`shutil.copyfileobj` 在 `async def` 里阻塞事件循环、无大小上限、重名静默覆盖。
- 下载：`GET /api/download?name=`（1106）→ `FileResponse`，路径安全靠 `safe_book_path`（101-106，
  `Path(name).name` 剥目录 + `startswith(BOOKS_DIR)` 前缀校验）。
- 路径：`PROJECT_ROOT`、`BOOKS_DIR`（45，`$BBM_WEBUI_BOOKS_DIR` 或 `<repo>/test_books`）、
  `DIST_DIR`（53，`webui/frontend/dist`）、`RUNS_DIR`（47）、`HOST`/`PORT`（55-56，默认 127.0.0.1:8723）。
- CORS 全开（637，`allow_origins=["*"]`），**无任何鉴权**，仅靠 loopback 绑定。
- 启动钩子用的是已废弃的 `@app.on_event("startup")`（640-642）。你新增钩子时**沿用同款写法**以保持一致
  （不要顺手迁移到 lifespan，那会动到既有代码）。
- 现有缺陷（**你要在文档子系统里修掉，但不要动翻译侧**）：日志/状态纯内存、无持久化、
  server 重启后运行中的子进程变孤儿且被遗忘。

### 前端 `webui/frontend/src`
- Vue **3.5.13**（`<script setup>` Composition API）、Vuetify **4.1.6**、vue-router **4.5.0**、Vite 6、`@mdi/font`。
  **无 Pinia/Vuex**（`store.js` 用模块级 `reactive()`），**无 axios**（原生 `fetch` + 一个 `XMLHttpRequest`）。
- 路由是 **hash 模式**（`createWebHashHistory()`，`main.js:66`）→ 新路由**不需要后端 rewrite**。
- `main.js:4-16` 全量注册 Vuetify 组件与指令 + mdi 图标；`54-62` 设了**全局组件默认值**
  （`VTextField/VSelect/VCombobox/VTextarea` 已是 `variant:'outlined' density:'comfortable'`，`VBtn` `rounded:'lg' variant:'flat'`，
  `VCard` `rounded:'lg' elevation:1`，`VSwitch` `color:'primary' inset:true`）。
  → ★ **新组件里不要再重复指定 `variant="outlined"` 等**，会破坏一致性。
- 导航接入只有 **2 处**：
  - `src/App.vue:11-16` 的 `NAV` 数组（`{to, name, label, icon}`；`:active` 比较 `route.name === n.name`，
    所以 `name` 必须等于路由 name）。渲染在 `<v-navigation-drawer permanent width="244">` → `<v-list nav>` → `<v-list-item>`（49-81）。
    75-79 有个 `#append` 插槽给 `task` 显示运行百分比 chip，可照抄给文档任务。
  - `src/main.js:67-72` 的 routes 数组，**懒加载** `component: () => import('./views/X.vue')`（既有 4 条都这样，
    会产出独立 dist chunk）。`meta` 必填 `{title, sub, icon}`，因为 `App.vue:104-107` 用它渲染 app bar。
- `api.js`：`const BASE = '/api'`（相对路径，靠 Vite dev proxy 或同源）。私有 `req(path, opts)`（3-17）
  自动设 `Content-Type`（FormData/字符串除外）、自动 `JSON.stringify`、`!res.ok` 时取 FastAPI 的 `detail` 当错误消息。
  导出**单个 `api` 对象字面量**（19）。
  `upload(file, onProgress)`（23-34）用**裸 XMLHttpRequest**（因为 `fetch` 没有上传进度），照抄这个模式传大 PDF。
  `downloadUrl(name)`（56）是**唯一非 Promise 方法**，返回 URL 字符串给 `:href` 用。
- `store.js`：`task = reactive({status, logs, history, connected})`（5-17）、`appState = reactive({selectedBook, selectedToc, onlyFilelist, lastPayload})`。
  `startTaskStream()`（36-53）：`new EventSource('/api/task/stream')`，监听 `hello|log|progress|status`
  （★ `progress` 事件**故意丢弃**，注释写「进度以 status 轮询为准，避免抖动」），
  外加 `setInterval(..., 2500)` 兜底轮询 `api.taskStatus()`。
  `classify(line)`（19-26）把日志行按前缀/关键词映射成 CSS 类 `t-webui|t-progress|t-terms|t-error|t-skip`；
  `pushLog` 有 **1200 行客户端上限**（28-31）；`hydrateLogs()`（55-62）挂载时拉 `api.taskLogs(500)` + `api.taskHistory()`；
  `fmtBytes`（64）/`fmtDuration`（71）。
  **`TaskCenter.vue` 自己不做任何轮询**，纯粹消费 store；轮询生命周期在 `App.vue` 的 `onMounted`（40-43）里全局启动一次。
- `TaskCenter.vue`（688 行）可抄的范式：
  `running = ['running','stopping'].includes(st.state)`；两套互斥模板（idle 显示配置表单 / 运行中显示控制台）；
  大号 `.big-pct` 数字 + `<v-progress-linear :model-value height="14" rounded :striped :indeterminate>`；
  **手写 SVG sparkline**（无图表库，`spark` computed 从最近 60 个 history 点拼 `M/L` path，viewBox `0 0 220 44`）；
  日志终端是普通可滚 `<div ref="logBox" class="log-terminal">` + `v-for` 应用 `:class="l.cls"`，
  `watch(() => task.logs.length)` + `nextTick()` + `scrollTop = scrollHeight` 自动滚动（受 `autoScroll` 开关控制）；
  `.log-terminal`/`.tl`/`.cursor`/`.t-*` 这些 class 来自 **`src/globals.css`**，不在组件里；
  snackbar 用 `reactive({show,text,color})` + `notify()`；停止确认用 dialog。
- `Bookshelf.vue`（315 行）上传范式：**隐藏原生 `<input type="file" multiple accept=...>` + 拖拽区**（没有 `v-file-input`）。
  `<v-sheet>` 虚线边框拖拽区，`@dragover.prevent` / `@dragleave` / `@drop.prevent`，`.dropzone-over` 高亮类；
  `uploadFiles` 是**串行 for 循环**逐个上传，客户端还有一道正则复检；进度喂给单个共享 `uploadPct` ref；
  完成后 snackbar + `await load()` 刷新列表。
  **跨页传值用 `appState`**（`select(b)` 设 `appState.selectedBook`）—— 这是既有惯例，
  「文档处理产出的 EPUB 交给翻译任务」就该走这个。
- `vite.config.js`：`server.port=5173`，proxy `'/api' → http://127.0.0.1:8723`（`changeOrigin: true`），
  **无 `ws: true`**（SSE 能过，WebSocket 不能）。`build: {outDir:'dist', assetsDir:'assets', sourcemap:false}`。
- ★ **`webui/frontend/dist/**` 是提交进 git 的**（`.gitignore:153-155` 反向放行），
  所以前端改完必须 `npm run build` 并让 dist 更新，否则实际服务的 UI 不变。
  node v24.19.0 / npm 11.17.0 可用，`webui/frontend/node_modules` 已存在（无需 `npm install`）。

---

## 二、你要创建的文件

**后端**
- `document_processing/api.py` —— `APIRouter`，全部 `/api/doc/*` 路由（DESIGN §6 的完整表）
- `document_processing/job_manager.py` —— `DocumentJobManager`（CONTRACT「主会话独占」段）

**前端**
- `webui/frontend/src/views/DocumentProcessing.vue` —— 上传 + 参数 + 任务列表 + 进度/日志 + 导出下载
- `webui/frontend/src/views/DocumentReview.vue` —— 人工校正（页面预览 + 原文/校正对比 + 按页跳转 + 审核状态）
- `webui/frontend/src/docstore.js` —— **独立**的文档任务 store（不要塞进 `store.js`，避免污染既有翻译状态）

**测试**
- `tests/test_doc_api.py` —— FastAPI `TestClient` 端到端
- `tests/test_doc_job_manager.py` —— 子进程生命周期（用一个假的会吐 JSON 行的子进程脚本，**不要跑真 OCR**）

## 三、你要修改的文件（严格追加式）

- `webui/server.py`：① 顶部 import `document_processing.api`；② 在 **`# 前端静态托管` 注释（1114 行）之前**
  （即 `if DIST_DIR.exists():` 块之前、`/api/download` 路由之后）`app.include_router(doc_router)`；
  ③ 如需 startup 钩子（恢复 job 状态、清理孤儿），
  **新增一个独立的 `@app.on_event("startup")` 函数**，不要改既有那个。
  除此之外**一行都不许动**。
- `webui/frontend/src/App.vue`：`NAV` 数组追加一项
  `{ to: '/docs', name: 'docs', label: '文档处理', icon: 'mdi-file-pdf-box' }`；
  可选：照抄 75-79 的 `#append` chip 给文档任务显示进度。
- `webui/frontend/src/main.js`：routes 追加两条懒加载路由
  `/docs`（name `docs`）与 `/docs/:id/review`（name `doc-review`），`meta` 必填。
- `webui/frontend/src/api.js`：追加 `doc` 相关方法（保持单 `api` 对象字面量风格；
  上传照抄 XHR 模式以显示进度）。
- `pyproject.toml`：如需 `httpx`（TestClient 依赖）已在依赖中则不动；**不要改既有段落**。
- `.gitignore`：确认 `doc_library/` 已忽略（前序代理应已加）；`webui/frontend/dist/**` 的反向放行**不要动**。
- `README-CN.md` / `README.md` / `docs/`：追加「文档处理 / PDF 转 AZW3」章节（阶段 5 验收要求更新文档）。

## 四、绝对禁止（红线，违反即返工）

- 禁止修改 `book_maker/**`、`make_book.py`、`bootstrap.py`、`requirements.txt`（PDM 生成）、`config.json` 结构。
- 禁止修改 `webui/server.py` 中既有的任何路由、`TaskManager`、`SUPPORTED_EXT`、`safe_book_path`、
  `_ingest`、`TQDM_RE`、`strip_markup`、`push_log`、`_sample`、既有 startup 钩子。
- 禁止修改 `webui/frontend/src/views/{Bookshelf,TaskCenter,Settings,Scheduler}.vue`、
  `src/store.js`、`src/globals.css`（可**读**、可复用其 class，但别改）。
- 禁止把文档任务的状态塞进既有 `task` reactive 对象或既有 `/api/task/*` 路由。
- 禁止硬编码绝对路径（含 `/usr/bin/ebook-convert`、`/home/lain/...`）。
- 禁止 `--workers N`、禁止引入 WebSocket（vite proxy 没开 `ws`）。
- 新增的文件下载路由**必须**做路径限定（只能落在 `doc_library` 内），比照 `safe_book_path` 的强度，
  但**不要复用/修改它**（它绑定的是 `BOOKS_DIR`）。自己写一个 `_safe_doc_path`。
- 上传**必须**：在 `run_in_executor` 里做阻塞写、有显式大小上限（`cfg.max_upload_mb`，默认 500）、
  校验扩展名是 `.pdf`、落到 `doc_library/sources/<doc_id>/`（**不是 `BOOKS_DIR`**）。

## 五、实现要点

### `job_manager.py`（`DocumentJobManager`）

- 与 `TaskManager` **并列且互不干涉**：独立单例 `DOCTASK`，**不与 `TASK` 互斥**
  （翻译和文档转换可同时跑）。自身同一时刻只允许一个文档任务（`409`）。
- 状态机：`idle → running → (awaiting_review | building) → completed | completed_with_warnings | failed | stopped`。
- 命令构造：`[sys.executable, "-u", str(PROJECT_ROOT/"make_ebook.py"), "--config", str(tmp_cfg)]`，
  resume 加 `--resume`，`from_review` 加 `--from-review`。配置写临时 JSON + chmod 0600。
- ★ **独立解析器 `_ingest_line`**：先 `json.loads`；成功 → 按 `event` 分派
  （`stage`/`progress`/`log`/`page`/`qc`/`await_review`/`result`/`fatal`）；
  失败 → 原样进日志（`level` 猜测：含 error/traceback/exception 则 `error`）。
  **绝不**把这些行喂给 `TQDM_RE` 或 `strip_markup`。
- 事件同时：① 广播到 SSE 订阅者；② 追加写 `cfg.run_log_path()`（run.jsonl，server 侧也写一份，
  这样即使子进程没写也有记录）；③ 关键状态落 SQLite（`documents.state`/`stage`/`error`）。
- 进度聚合：`stage` 事件驱动「当前阶段 + 阶段序号/总阶段数」，`progress` 事件驱动百分比。
  总进度建议 = `(已完成阶段数 + 当前阶段内 done/total) / len(STAGES)`，对外暴露 `pct`。
  另附 `stage`、`stage_index`、`stage_total`、`rate`、`eta`、`done`、`total`、`msg`。
- `status()` 返回 dict，形状**参照** `TaskManager.status()`（514-522）以便前端复用渲染逻辑，
  但字段按文档任务扩展：
  `state, doc_id, title, pid, stage, stage_index, stage_total, done, total, pct, rate, eta,
  started_at, finished_at, exit_code, outputs, pages_flagged, warnings`。
- **重启恢复**（修掉既有孤儿缺陷）：`recover()` 在 startup 时扫 `documents` 表，
  `state in ('running','building')` 的：若 `jobs.pid` 对应进程不存在 → 置 `stopped` 并记
  `error="服务重启导致任务中断，可点击「恢复」继续"`；若存在 → 置 `failed` 并说明无法重新附着
  （不要试图 reattach，太脆弱）。
- 停止：SIGINT → 12s → terminate → 5s → kill（沿用既有可靠参数）。子进程的 SIGINT handler 会写 checkpoint，
  所以**停止后必须能 resume**。

### `api.py`（`APIRouter`，全部路由）

按 DESIGN §6 的表实现全部端点。

**★ D 层接口事实（阶段 3 已交付，主会话实测过签名，照此调用别猜）：**

```python
# correction.py —— save_correction 在 conn 之后全 keyword-only
correction.save_correction(conn, *, document_id, page_number, block_id, text, note=None) -> dict
#   返回 {before, after, origin, reverted, deleted, document_id, page_number, block_id}
correction.save_corrections_bulk(conn, document_id, rows: list[dict]) -> dict
#   返回 {saved, reverted, skipped:[{block_id,page_number,reason}], requested}；坏块进 skipped 不抛
correction.revert_correction(conn, document_id, page_number, block_id) -> bool
correction.revert_llm_page(conn, document_id, page_number) -> int   # 只删 llm 行，不碰 human
correction.revert_all_llm(conn, document_id) -> int
correction.page_diff(conn, document_id, page_number) -> list[dict]
#   每项 {page_number,block_id,order_index,block_kind,corrected_by,provenance,original,corrected,ops}
#   ops 元素 {op: equal|insert|delete|replace, text, before?} —— 前端字符级高亮直接用
correction.correction_summary(conn, document_id) -> dict   # 全书 {total,corrected,by_human,by_llm,pages_touched}

# review_store.py
review_store.page_review_bundle(conn, document_id, page_number) -> dict
#   {page_state, blocks, prev_page, next_page, stats:{total,corrected,by_human,by_llm}}（stats 是该页口径）
#   ★ blocks 行里 bbox / provenance 都是 JSON 字符串；text_origin ∈ {original,human,llm}
#   ★ page_state.review_note（SCHEMA v3，CCR-D1）= 人工标记原因，审核 UI 要显示它
review_store.review_progress(conn, document_id) -> dict
#   {total,unreviewed,in_progress,approved,flagged,pct_approved,needs_review_auto}
review_store.can_build(conn, document_id) -> (bool, list[str])   # ★ 无 mode 参数，读 documents.mode
#   理由文案页码是 1-based（"第 3 页"），数据字段全 0-based
review_store.set_page_review_status(conn, document_id, page_number, status) -> None  # 非法迁移抛 ValueError
review_store.flag_page(conn, document_id, page_number, *, reason=None) -> None       # reason 落 review_note
review_store.next_unreviewed_page(conn, document_id, after=-1) -> int|None
review_store.list_pages_for_review(conn, document_id, *, filter=None, offset=0, limit=50) -> list[dict]
review_store.review_snapshot(conn, document_id) -> dict   # 进度+全书校正数+can_build+下一待办页，一次拿全
```

**★ CCR-D4 裁定（产物键名归一）**：DB 行（`storage.list_outputs`）用 `fmt`/`size_bytes`，
而 SSE `result.outputs` 事件用 `format`/`size`。**路由层对前端统一暴露 `format`/`path`/`size`**
（与 `result` 事件同形），做一次 `fmt→format` 归一，别让前端同时见到两种键。

**★ F 层事实（阶段 4 Calibre 交付 + 主会话裁定 CCR-F1/F2/F3，照用别猜）：**

- **CCR-F1**：`/api/doc/start`、`/api/doc/build`、`/api/doc/resume` 都是**起子进程跑 `make_ebook.py`**，
  由 pipeline 内部完成 convert + `record_output` 入库。**路由层绝不直接调 `calibre_adapter.convert_document`
  自己入库**（那是 pipeline 的职责）。路由只负责写临时 config、起子进程、读 DB/事件回传前端。
- **CCR-F2（已修，影响前端状态判断）**：要了 azw3/mobi 但 **Calibre 缺失**时，pipeline 的 convert 阶段
  现在返回 `DEFERRED`（stage 事件 `convert=skip`、**不落 checkpoint**），子进程 **exit 2**、
  `documents.state='completed_with_warnings'`，**EPUB 照常产出**。这是**合法的部分成功**，不是 failed：
  前端要显示 EPUB 下载按钮 + 一条「未检测到 Calibre，仅产出 EPUB；安装 Calibre 后可点『恢复』补出 AZW3」提示。
  ★ 装好 Calibre 后对同一 doc_id 点「恢复」（`POST /api/doc/resume`，子进程带 `--resume`）**会补出 azw3**
  （convert 无 checkpoint 故重跑）——这条已真机验证，前端「恢复」按钮要能对 `completed_with_warnings` 的文档点击。
- **CCR-F3**：同一条 Calibre 警告现在事件流里只出现 **1** 次（层只返回、pipeline 单点发）。前端日志去重不必再做。
- `/api/doc/info` 的 `calibre`/`calibre_version` 探测：用 `calibre_adapter.find_ebook_convert()`（返回 exe 或 None）
  + `calibre_adapter.calibre_version(exe)`，**不要硬编码路径**（要求 #12）。`calibre=False` 时前端格式多选里
  azw3/mobi 要 disable 并标注「需安装 Calibre」，但 epub/txt 始终可选（要求 #11）。

要点：
- `GET /api/doc/info`：能力探测（**只探测不加载模型**，要快，< 1s）：
  `{pymupdf, rapidocr, onnxruntime, tesseract, calibre, calibre_version, ollama_reachable, ebooklib, versions:{...},
  doc_root, ocr_langs:[...], formats:[...], max_upload_mb}`。
  Ollama 可达性用 **1s 超时**的本地回环探测（这是允许的：本地回环，不是外部服务）。
- `POST /api/doc/upload`：`UploadFile`，`.pdf` 校验、大小上限、`run_in_executor` 写盘、
  建 `documents` 行、返回文档信息。**不落 `BOOKS_DIR`**。
  ★ **R21（阶段 2 裁定）：按 `documents.source_sha256` 查重**。同一份 PDF 再上传时
  **不要**新建文档 —— 返回已有文档并在响应里带 `{"duplicate": true, "doc_id": ..., "state": ...}`，
  前端据此提示「这份 PDF 已在库中，可直接续跑/查看」。sha256 用 `analyzer.pdf_sha256(path)` 算
  （落盘后算一次，别在内存里算两遍）。理由：CLI 侧「不带 --doc-id 就是新文档」是脚本化语义，
  但 UI 上用户重复点上传不该堆出一堆重复文档与重复 jobs 目录。
  ★ 查重只在**同一 `doc_root`** 内做；`source_sha256` 为 NULL 的老行不参与匹配。
- `POST /api/doc/start`：body 用 pydantic 模型（`DocStartPayload`），字段对齐 `DocConfig`；
  写临时 config JSON → `DOCTASK.start(...)`。`409` 当已有任务。
- `GET /api/doc/stream`：SSE，照抄既有范式（Queue 集合、15s keepalive、两个响应头）。
  ★ 与 `/api/task/stream` **完全独立**，不复用其订阅者集合。
- `GET /api/doc/page_image`：按需 `analyzer.render_page_png` 到 `cfg.render_dir()` 后 `FileResponse`；
  已存在则直接返回。dpi 参数限制在 50..300。渲染是阻塞的 → `run_in_executor`。
- `PUT /api/doc/correction` / `POST /api/doc/corrections` / `DELETE /api/doc/correction`：
  调 `correction.py`。**响应里必须同时返回 `original_text` 与 `effective_text`**，
  让前端能立即显示对比。
- `POST /api/doc/build`：`from_review=True` 的子进程运行（只跑 epub/convert）。
  先 `review_store.can_build`，不允许则 `409` 带原因列表。
- `GET /api/doc/download?id=&fmt=`：`_safe_doc_path` 限定在 `doc_library` 内 → `FileResponse`。
- `DELETE /api/doc/document?id=`：默认**保留源 PDF**；只有 `?purge=1` 才删 `sources/<doc_id>/`。
  正在运行的文档不许删（`409`）。
- 所有 DB 访问：`async def` 里的 SQLite 调用要么很快（可接受），要么 `run_in_executor`。
  **逐页拉块**这类可能较大的查询走 `run_in_executor`。
  连接管理：每次请求 `storage.open_db(...)` 开新连接、用完 close（SQLite 连接不宜跨事件循环共享）；
  或用 `contextlib.closing`。WAL 已开，多连接安全。

### 前端

- `docstore.js`：镜像 `store.js` 的结构但**完全独立**：
  `docTask = reactive({status, logs, pages, connected})`、`startDocStream()`（`new EventSource('/api/doc/stream')`，
  监听 `hello|log|progress|page|status|qc|result`）、2500ms 兜底轮询、`classify` 复用同样的类名思路、
  1200 行上限。**在 `DocumentProcessing.vue` 的 `onMounted` 里启动**（不要塞进 `App.vue`，
  避免不看文档页的人也白开一条 SSE）。`onUnmounted` 里 `close()`。
- `DocumentProcessing.vue`：
  - 上传区照抄 `Bookshelf.vue` 的隐藏 input + 拖拽 `v-sheet` 范式，`accept=".pdf"`，XHR 进度条。
  - 文档列表 `v-data-table` 或 `v-list`：标题、页数、类型（text/scanned/mixed）、状态 chip、产物按钮。
  - 「新建处理任务」表单：OCR 引擎（`v-select`，选项来自 `/api/doc/info`，不可用的引擎要 disable 并标注原因）、
    OCR 语言、dpi、章节模式、`mode`（自动/人工校正）、格式多选（epub/azw3/mobi/txt）、
    校对开关（**默认关**，旁边要有醒目说明「会用 LLM 修改文字，结果单独标记可一键回退」）。
  - 运行态照抄 `TaskCenter.vue`：大号百分比 + `v-progress-linear`（`:striped` 运行中、`:indeterminate` 停止中）
    + **阶段进度条**（10 个 STAGES 的 `v-chip-group` 或 `v-slide-group`，当前阶段高亮）
    + 手写 SVG sparkline + `.log-terminal` 日志区（复用 `globals.css` 的 class）。
  - 停止/恢复按钮（恢复走 `POST /api/doc/resume`）、QC 报告面板（`v-expansion-panels` 展示 warn/error）。
  - 产物区：EPUB / AZW3 下载按钮（`:href="api.docDownloadUrl(id, fmt)"`），
    以及一个「**送到翻译书库**」按钮 —— 把产出的 EPUB 通过既有 `POST /api/books/upload` 传进翻译书库，
    然后设 `appState.selectedBook` 并 `router.push('/task')`。这是两个子系统的**唯一**交汇点，
    要走既有的翻译上传路由，**不要**新增跨系统耦合。
- `DocumentReview.vue`（路由 `/docs/:id/review`）：
  - 左侧：PDF 页面预览图（`GET /api/doc/page_image`），点击文本块可在图上高亮其 bbox（bbox 数据已在 blocks 里）。
  - 右侧：该页块列表，每块显示 `original_text`（只读、灰底、等宽）与 `effective_text`（可编辑 `v-textarea`），
    有差异时用 `diff` 接口返回的 op 列表做**字符级高亮**（insert 绿、delete 红删除线）。
  - 顶部：页码跳转（`v-text-field` + 上一页/下一页）、审核状态选择
    （`unreviewed/in_progress/approved/flagged`，`v-btn-toggle`）、
    「只看待检查页」过滤（`filter=needs_review`）、进度摘要（已审核 x/y）。
  - 保存：单块 `PUT` 或批量 `POST`；保存成功后刷新该块显示但**保留 `original_text` 原样可见**。
  - 「撤销本页校正」按钮（`DELETE`）；若本页有 LLM 校正，额外给「回退本页 LLM 校正」按钮
    （`POST /api/doc/revert_llm`）并说明它会保留人工校正。
  - 全部页审核完 → 「导出 EPUB/AZW3」按钮（`POST /api/doc/build`），跳转回 `/docs` 看进度。
  - **键盘快捷键**：`Ctrl+S` 保存、`Alt+←/→` 翻页（校对是重体力活，快捷键很关键）。

### 构建与提交
```
cd webui/frontend && npm run build      # 必须成功；dist/** 会更新，这是要提交的
```

## 六、测试要求

- `tests/test_doc_job_manager.py`：**不要跑真 OCR/真 PDF 转换**。
  写一个临时的假 worker 脚本（`tmp_path/fake_worker.py`），按协议吐若干 JSON 行
  （stage/progress/page/log/result/fatal 各来几条），然后：
  1. `start` → `status()` 状态流转正确、`pct` 单调不减、SSE 订阅者收到事件；
  2. 非 JSON 行（如 tqdm 样式文本）→ 进日志而**不**被当进度解析（★ 证明独立解析器）；
  3. `stop` → 状态 `stopping` → `stopped`，子进程真的退出；
  4. worker 非 0 退出 → `failed` 且 `error` 有内容；
  5. worker 吐 `fatal` → `failed`；吐 `await_review` → `awaiting_review`；
  6. `recover()`：DB 里 `state='running'` 但 pid 不存在 → 被置为 `stopped` 且 error 提示可恢复；
  7. 并发两个 `start` → 第二个 `409`；
  8. run.jsonl 被写出且每行合法 JSON。
- `tests/test_doc_api.py`：用 `fastapi.testclient.TestClient`。
  ★ **不要 import `webui/server.py` 来建 TestClient**（它会启动 scheduler、依赖 dist 目录、有全局副作用）。
  改为：新建一个最小 `FastAPI()` app，`include_router(doc_router)`，只测文档路由本身。
  另外**单独**加一个测试，用 `importlib` 加载 `webui/server.py` 的 `app` 对象（若可行）或
  至少断言源码里 `include_router` 出现在 `/assets` mount **之前**（用源码行号比较，简单可靠）。
  覆盖：`/api/doc/info` 200 且字段齐全；上传非 pdf → 400；上传超大（monkeypatch 上限）→ 413/400；
  正常上传 → 201/200 且文件落在 `doc_library/sources/<doc_id>/`；
  `documents` 列表；`pages`/`blocks` 分页；`correction` 写入后 `original_text` 不变（★ 端到端证据）；
  `page_status` 非法值 → 400/422；`download` 越权路径（`../../etc/passwd`）→ 400；
  `document` 删除默认保留源 PDF、`purge=1` 才删；`build` 在 `can_build` 为假时 409。
- **回归**（必须全绿）：`tests/` 全部（除 `test_integration.py`）、`make_book.py --help`、
  `/api/task/*` 路由清单未变（可断言 `server.py` 里既有路由路径字符串仍全部存在）。

## 七、完成前必须执行

```
.venv/bin/python -m pytest tests/test_doc_api.py tests/test_doc_job_manager.py -q
.venv/bin/python -m pytest tests/ -q --ignore=tests/test_integration.py
(cd webui/frontend && npm run build)
# 真机起服务冒烟：
.venv/bin/python webui/server.py &   # 或 bash webui/start_webui.sh
sleep 5
curl -sS http://127.0.0.1:8723/api/info | head -c 300          # 既有翻译 info 仍 200
curl -sS http://127.0.0.1:8723/api/doc/info | head -c 600      # 新路由不被 SPA catch-all 吞掉
curl -sS -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8723/api/task/status   # 既有路由仍 200
# 上传真实 PDF 并跑一遍（--ocr off 快速路径），确认 EPUB 产出
curl -sS -F "file=@tests/fixtures/sample_text.pdf" http://127.0.0.1:8723/api/doc/upload
# 然后用返回的 doc_id 走 start → status → download
kill %1
.venv/bin/pip check
```
★ `/api/doc/info` 若返回的是 HTML（index.html），说明路由注册在 catch-all 之后 —— 必须修到返回 JSON 为止。

## 八、交付说明（中文）

1. 创建/修改的文件清单（修改的逐个说明改了哪几行、为什么是纯追加）。
2. `git diff --stat webui/server.py` 与 `webui/frontend/src/App.vue`、`main.js`、`api.js` 的结果，
   **证明既有代码未被破坏**。
3. 真机冒烟的完整输出（尤其 `/api/doc/info` 返回 JSON 而非 HTML 的证据、EPUB 产物 ls）。
4. `npm run build` 结果与 dist 变更文件清单。
5. 测试结果（通过/失败/skip 数）。
6. 前端两个视图的**实际交互说明**（给用户的操作路径）。
7. 已知缺陷与后续建议。
8. `CONTRACT_CHANGE_REQUEST`。
