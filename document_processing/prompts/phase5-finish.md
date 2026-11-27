# 任务：完成阶段 5（WebUI 集成）的收尾 —— 修复 + 补测 + 构建 + 冒烟 + 回归

你在 `/home/lain/Desktop/Mollibrary` 仓库工作。阶段 5 的**大部分代码已落盘**（上一轮 Claude Code
并行子代理被打印模式的后台等待上限中断，但文件已写出）。**你是来收尾的，不是重做。**
主会话已独立核验过红线，全部 PASS（见下）。请聚焦下面的**缺口**，不要重新勘察或重写已落盘的文件。

---

## 一、已落盘且已核验（不要重写，只在其基础上修缺口）

后端：`document_processing/api.py`（APIRouter，约 47KB）、`document_processing/job_manager.py`
（`DocumentJobManager` + 单例 `DOCTASK`，约 41KB）。二者 `import` 干净（`api.router` 是 APIRouter，
`job_manager.DOCTASK` 是 DocumentJobManager）。
前端：`webui/frontend/src/docstore.js`、`views/DocumentProcessing.vue`、`views/DocumentReview.vue`；
`App.vue`（+13 行）、`main.js`（+2 行）、`api.js`（+58 行）均**纯追加**。
集成：`webui/server.py` 已纯追加集成——import 在 70-71 行，`app.include_router(doc_router)` 在 **1131 行**，
SPA catch-all 在 **1152 行**（include_router 早于 catch-all，✓）。
测试：`tests/test_doc_job_manager.py`（约 26KB，**有 3 条失败，见下**）。
文档：`docs/document_processing.md`、`README-CN.md`、`README.md`、`webui/README.md` 已追加章节。

**主会话独立核验已 PASS 的红线（你必须保持，别破坏）：**
- `server.py` 相对集成前是**纯插入**（0 删除/替换）；27 条既有翻译路由全部保留；
  `SUPPORTED_EXT = {"epub", "txt", "srt"}` 未变（没混进 pdf）；`TaskManager`/`_ingest`/`TQDM_RE`/
  `strip_markup`/`safe_book_path` 原样都在。
- `src/store.js` 与集成前**字节一致**（红线：禁改）；`globals.css`、四个既有视图禁改。
- `api.py`/`job_manager.py` **无硬编码绝对路径**。
- `book_maker/**`、`requirements.txt`（PDM 生成）、`make_book.py`、`bootstrap.py` 禁改（mtime 仍是项目前）。

---

## 二、缺口与精确诊断（主会话已实测，照此修，别重新发现）

### 缺口 A：前端构建被 node_modules 损坏阻塞 —— ★ 主会话已修复并构建成功
原因曾是 `webui/frontend/node_modules/@vue/reactivity/` 目录存在但为空 → `npm run build` 报
`Cannot find module '@vue/reactivity'`。**主会话已跑 `npm ci`（exit 0）+ `npm run build`（exit 0，3.04s）**，
node_modules 已恢复，`dist/**` 已更新，`dist/assets/` 里已产出
`DocumentProcessing-DO7Mdhs_.js`（41.76KB）+ `DocumentReview-azfR3gm_.js`（19.74KB）及各自 css。
**两个 Vue 视图编译干净，无语法错误。** 你只需确认 dist 新鲜即可，**无需重新 npm ci/build**——
除非你在收尾中改动了前端源码（那时才需重新 `cd webui/frontend && npm run build` 让 dist 跟上）。

### 缺口 B：`tests/test_doc_job_manager.py` 有 3 条失败（实现与测试需对齐）
**原则：按契约判断到底哪边错，修根因；不要为了让测试变绿而削弱测试的保护意图。**

1. `test_job_manager_does_not_reuse_translation_parser`（约 297 行）：
   测试对 `job_manager.py` 源码做**裸子串扫描** `forbidden not in src`，禁止词含
   `TQDM_RE`/`strip_markup`/`TaskManager`/`_ingest(`/`RICH_TAG`。但 `job_manager.py` 的**文档字符串/注释**
   里为了解释「绝不复用翻译侧解析器」而**提到了这些名字**（如「…不调用 TQDM_RE / strip_markup /
   TaskManager._ingest」），于是被误伤。
   **修法（二选一，保留行为保护）**：① 让测试只扫描**代码**（先用 `tokenize`/`ast` 剥掉注释与 docstring
   再扫子串）；或 ② 把 `job_manager.py` 注释里的这些字面名改写掉（如「翻译侧的 tqdm 正则/去标签函数」）。
   推荐 ①（测试更稳健，且允许注释里说明设计意图）。核心保证不变：job_manager 用**独立解析器**。

2. `test_tqdm_like_line_never_becomes_progress`（约 263 行）：
   `assert dones[:2] == [5, 6]` 实际得到 `[0, 5]`。原因：manager 在 `stage` start 时多发了一条
   `progress done=0`。测试的本意是「tqdm 噪声（18/40、7/9）绝不能变成进度」——这条**核心保证仍然成立**
   （`18 not in dones`、`7 not in dones` 没炸）。炸的是对「前两条 progress 恰好是 5、6」的过严断言。
   **修法**：按 DESIGN §5.3 判断 stage-start 该不该发 progress=0。若该发（合理），测试应**过滤掉
   stage-start 的 done=0** 再断言 `[5,6]`，或改断言「dones 里按序含 5、6 且不含 18、7」。
   若不该发，则修 manager 不要在 stage start 发 progress=0。**保留**「噪声不进进度 + 噪声原样进日志 +
   Traceback 行级别猜成 error」这几条保护。

3. `test_stop_goes_through_stopping_to_stopped`（约 310 行）：
   `assert mgr.exit_code == 130`（注释「SIGINT → sys.exit(130)」）实际得到 `1`。
   用 `plan_env(..., hold=True)` 起的假 worker 在收到 SIGINT 后应 `sys.exit(130)`，但实测退出码是 1。
   **查根因**：看 `plan_env` 生成的假 worker 脚本有没有装 `signal.SIGINT` handler 退 130；看 manager
   的停止序列（SIGINT→等 12s→terminate→等 5s→kill）是不是在 worker 退 130 之前就 terminate 了它
   （terminate=SIGTERM 会让退出码变 -15/1）；或假 worker 因别的原因退 1。
   **修到根因**：停止后 `state=='stopped'`、`pid is None`、`exit_code==130`（SIGINT 正常中断）、
   DB `documents.state=='stopped'` 且 `error` 含「恢复」。若是假 worker 没装 handler 就给它装；
   若是 manager 过早 terminate 就修停止时序（先给 SIGINT 足够时间退 130）。其余 17 条已通过，别改坏。

### 缺口 C：`tests/test_doc_api.py` **缺失**，要新建
照原始阶段 5 任务书 `document_processing/prompts/phase5-webui.md` 第六节写。要点：
- 用 `fastapi.testclient.TestClient`（`httpx 0.27.0` 已装）。★ **不要 import `webui/server.py` 建 client**
  （它会启动 scheduler、依赖 dist、有全局副作用）。新建最小 `FastAPI()` app，`include_router(doc_router)`，
  只测文档路由。**另加一条**测试：断言 `server.py` 源码里 `include_router` 出现在 `/assets` mount 与
  catch-all **之前**（用源码行号/索引比较，简单可靠）。
- ★ `pytest-asyncio` **没装**：异步测试一律用 `asyncio.run()`（参照 `test_doc_job_manager.py` 的写法）。
- 覆盖：`/api/doc/info` 200 且字段齐全；上传非 pdf→400；上传超大（monkeypatch 上限）→413/400；
  正常上传→201/200 且文件落在 `doc_library/sources/<doc_id>/`（**不进 BOOKS_DIR**）；`documents` 列表；
  `pages`/`blocks` 分页；**correction 写入后 `original_text` 不变**（★ 端到端不可变性证据，要求 #5/#6）；
  `page_status` 非法值→400/422；`download` 越权路径（`../../etc/passwd`）→400；
  `document` 删除默认保留源 PDF、`purge=1` 才删；`build` 在 `can_build` 为假时 409。
- D 层签名照 `phase5-webui.md` 第五节「D 层接口事实」（`save_correction` conn 后全 keyword-only、
  `can_build` 无 mode 参数读 `documents.mode`、`DOC_STATES` 无 `uploaded` 态→上传后建行为 `pending`）。
- 产物键名归一（CCR-D4）：路由对前端暴露 `format`/`path`/`size`。
- 测试要密闭：不跑真 OCR、不真转 AZW3、不调外部服务；上传用 `tests/fixtures/sample_text.pdf`，
  能力探测/子进程按需 monkeypatch。本地回环探测（Ollama 1s）允许。

### 缺口 D：真机冒烟（原始任务书第七节）—— 必须做
```
.venv/bin/python webui/server.py &      # 单进程，禁 --workers
sleep 5
curl -sS http://127.0.0.1:8723/api/info | head -c 300        # 既有翻译 info 仍 200
curl -sS http://127.0.0.1:8723/api/doc/info | head -c 600    # ★ 必须是 JSON，不是 index.html
curl -sS -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8723/api/task/status   # 既有路由仍 200
curl -sS -F "file=@tests/fixtures/sample_text.pdf" http://127.0.0.1:8723/api/doc/upload
# 用返回的 doc_id 走 start（--ocr off 快速路径，formats epub,azw3）→ status → download，确认 EPUB+AZW3 产出
kill %1
```
★ `/api/doc/info` 若返回 HTML（index.html）= 路由注册在 catch-all 之后，必须修到返回 JSON。
本机 Calibre 7.6.0 在 PATH（`/usr/bin/ebook-convert`，但**代码里不许硬编码**），所以 azw3 应能真产出。

### 缺口 E：全量回归 + 依赖一致性 —— 必须全绿
```
.venv/bin/python -m pytest tests/test_doc_api.py tests/test_doc_job_manager.py -q
.venv/bin/python -m pytest tests/ -q --ignore=tests/test_integration.py     # 全绿（含修好的 3 条 + 新 api 测试）
.venv/bin/pip check
.venv/bin/python -c "import google.generativeai, onnxruntime; from book_maker.loader.epub_loader import EPUBBookLoader; print('translation OK')"
```
注：`tests/test_integration.py` 有**既有**失败（缺未跟踪夹具），与本轮无关，按惯例 --ignore。
`python -m book_maker --help` 退 1 是**既有**上游问题，非本轮引入。

---

## 三、红线（与原始任务书第四节一致，违反即返工）
- 禁改 `book_maker/**`、`make_book.py`、`bootstrap.py`、`requirements.txt`、`config.json` 结构。
- 禁改 `server.py` 既有路由/`TaskManager`/`SUPPORTED_EXT`/`safe_book_path`/`_ingest`/`TQDM_RE`/
  `strip_markup`/`push_log`/`_sample`/既有 startup 钩子。server.py 只许**纯追加**（如需再改，保持纯插入）。
- 禁改 `src/store.js`、`src/globals.css`、四个既有视图（Bookshelf/TaskCenter/Settings/Scheduler）。
- 禁硬编码绝对路径（含 `/usr/bin/ebook-convert`、`/home/lain/...`）；禁 `--workers N`；禁 WebSocket。
- 下载路由必须 `_safe_doc_path` 限定在 `doc_library` 内；上传必须 run_in_executor 写盘 + 大小上限 +
  `.pdf` 校验 + 落 `sources/<doc_id>/`（不进 BOOKS_DIR）；删除默认保留源 PDF（要求 #4）。
- 校正不得覆盖 `original_text`（要求 #5/#6）；不得自动改写/润色/删除原文（要求 #7）；
  不得把 PDF/用户文档传外部 OCR（要求 #15，本地回环除外）。

## 四、执行方式
剩余工作是**串行的调试 + 补一个测试文件 + 构建 + 冒烟 + 回归**，不需要并行子代理。
**请直接自己做完**（若用子代理，用前台、且务必等其完成——本轮就是被后台等待上限坑过）。
按缺口 A→B→C→D→E 顺序推进，每步实测验证再进行下一步。**全部做完、全量回归全绿后才退出。**

## 五、交付说明（中文）
1. 每个缺口怎么修的（尤其 B 的 3 条：判断了哪边错、修了根因还是测试、保护意图如何保留）。
2. `npm run build` 结果 + dist 变更文件清单（证明 dist 已更新、Document chunk 已产出）。
3. 真机冒烟完整输出（`/api/doc/info` 返回 JSON 的证据、EPUB/AZW3 产物 ls）。
4. 测试结果：`test_doc_api.py` 条数、`test_doc_job_manager.py` 20 条全绿、全量通过/失败/skip 数。
5. `git diff --stat webui/server.py` 证明仍是纯追加；红线文件 mtime 未变。
6. 已知缺陷与后续建议；`CONTRACT_CHANGE_REQUEST`（若有）。