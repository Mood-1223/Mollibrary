# 开发进度

> 记录规则见 `docs/MISSION.md` 第一节：只记录当前阶段、已完成内容、下一步、真实测试结果、重要决策与阻塞项。所有"已完成"均以本次会话实际运行结果为准；未执行的验证明确标注为未验证。

## 当前阶段

Phase 1 关键修复、Phase 2 新前端与书库、Phase 3 翻译工作台/模型中心/顺序队列/定时调度（含单句模式、窗口结束安全暂停、跨午夜实时翻转与次日窗口自动续译）、Phase 4 排版工作台/EPUB 阅读器/零重译导出/Noto CJK 字体嵌入、Phase 5 PDF 逐页校正/运行监控/设置/Model Hub 多云端与本地模型控制均已实现，并按文末各日条目完成隔离或真实验收；Phase 6 发布准备进行中（中英文 README、Playwright 主链与 9 路由 144 组合响应式矩阵已覆盖），工作树实现已汇总到 `main` 上的单个本地提交；截至 2026-12-09，自 `origin/main` 起的汇总改动共 96 个文件，96 个文件的汇总改动已提交并推送至 origin/main；本地 main 与 origin/main 一致，工作树清洁。真实用户书籍最新状态（2026-12-08）：经 Translation Studio（`model_source=local`、本机 hymt2-local）完成用户提供的 EPUB 指定章节翻译，所选章节段落全部译毕、exit_code=0；`validate_epub` PASS（0 errors/warnings），所选章节均含中文段落且逐章对齐，其余未译章节文本逐章与原书完全一致且无中文译文，源 SHA-256 未变；浏览器工作台可从成品直达 Layout Studio（成品已选中、pageErrors=[]）。指定章节成品的 EPUBCheck 修复、零重译排版导出与局部 Kindle AZW3 导出（章节标记、脚注保留、空选择 fail-closed）已在函数级、请求层与真实浏览器逐层验收；定时调度跨午夜实时翻转与次日窗口自动续译已于 2026-12-08 按真实墙钟验收；设置页真实配置导出/导入往返已在常驻 8723 验收（见文末 2026-12-08 小节）。本机 Claude Code/GLM 连通性探测（`claude -p --output-format json`）正常返回——该项仅为开发辅助链路验证，不是 Model Hub 云供应商验收。8723 运行环境读数：Calibre 7.6、PyMuPDF、RapidOCR、hymt2-local 可用；EPUBCheck 已在本地缓存安装 Temurin 17.0.21.1 与 EPUBCheck 5.4.0，两个标准启动脚本可发现；8723 `/api/info` 报可用，真实书籍布局导出外部校验通过，Tesseract 未安装；目录打开因服务无 DISPLAY/WAYLAND 不可用。Model Hub 真实云供应商连通性已于 2026-12-08 在常驻 8723 以仅存在于当次调用的临时 GLM key 完成真实 API 验收——模型列表 13 个、短译文验证均通过，期间发现并修复 Anthropic 兼容分支 `text=None` 块 join TypeError（详见文末 2026-12-08 小节）；该验证 key 未持久化，常驻云端配置仍为空。真实用户 PDF 最新状态（2026-12-08）：用户提供的 PDF（页数与文件大小等可识别元数据不予记录）已经常驻 8723 的真实 `/next/documents` Chromium 页面上传，表单选 OCR=off、AZW3，`POST /api/doc/start` 返回 HTTP 200，任务 completed、exit_code=0；WebUI 同时输出 AZW3 与 EPUB 双产物，Calibre `ebook-meta` 可读取 AZW3 标题/作者/语言字段、`ebook-convert` 成功回转临时 EPUB（详见文末 2026-12-08 小节）。任务日志标记部分页面阅读顺序置信度较低；按用户最新指示，扫描 OCR 质量、这些页面的进一步检查及 PDF 缺陷修复无限期推迟，不再列为当前阻塞。仍待外部验收：Kindle 实机试读（暂无设备）、图形桌面目录打开（无 DISPLAY/WAYLAND）。2026-12-09 已按用户确认将根路径默认入口切换为 UI 2.0：`/` 重定向到 `/next/`，旧界面固定在 `/legacy/`（详见文末同日小节）。

真实用户书籍简体输出状态（2026-12-08）：现有译文早于 OpenCC 写出侧规范化；已保留原件并生成独立的 `_bilingual_zh-hans.epub` 及局部 AZW3。简体副本只改已译章节文件，EPUBCheck 与内部校验通过；AZW3 回转后所选章节指纹全部存在、未选章节指纹不存在。Kindle 实机仍待外部设备验收。


状态补充（2026-12-07）：用户提供 EPUB 的指定章节本地真实试译和阅读器验收已完成；此前“真实用户书籍仍待验收”现指全书翻译、其它真实书籍流程及 Kindle 实机，不代表本次章节试译未完成。试译期间发现依赖链接文档误入可见目录、导致 epub.js 无法打开的问题，已修复并实测，详见文末“用户 EPUB 选定章节目录修复与阅读器验收”。本轮又以真实浏览器和本地模型完成公开领域书籍单章正式翻译 **26/26、46 个分段**；全量后端回归 `timeout 240 .venv/bin/python -m pytest -q -rs` 为 **1309 passed / 13 skipped / 0 failed / 219 warnings in 149.40s**。

## 2026-12-07 当前工作树集成复验（沙箱外全量测试与 8723 部署复核）

- 本轮仅复验，未改源码与测试、未提交（工作树 66 处改动保持未提交，HEAD `ead70e3`）。沙箱内初次运行时 pytest 复现已知 `TestClient.__enter__` 挂起、Playwright E2E 复现 `webServer` 回环端口在沙箱内不可达，两者均未得到验收结果；随后在沙箱外以原命令重跑全部成功，属已知沙箱环境限制，不记为代码失败。
- 沙箱外 `.venv/bin/python -m pytest -q -rs` → **1316 passed / 13 skipped / 0 failed / 219 warnings in 153.64s**（较同日早前记录的 1309 passed 多 7 项）；跳过项仍为本机 Tesseract/tessdata 缺失、可选集成书籍未提供与真实供应商 API Key 未配置。
- `webui/frontend-next`：`npm test` **13 files / 94 passed**；`npm run typecheck` 与 `npm run typecheck:e2e` 均退出码 0；沙箱外 `npm run test:e2e` 生产构建成功并 **11 passed in 40.5s**。
- 部署复核（22:22 CST 只读）：Linux `bash webui/start_webui.sh` 已重启常驻 8723，`/next/` HTTP 200，任务 idle，本地模型 active 且 healthy（`hymt2-local` @ `127.0.0.1:35243/v1`，RX 580）。隔离 8724 跨午夜计划仍启用、任务 idle，窗口 `23:58–00:02` 与 `00:04–00:20`、`auto_resume=true`（队列 `Alice-Midnight-Rollover.epub`）；实时观察尚未结束，不能宣告跨午夜验收通过。
- 未完成的外部条件保持不变：Kindle 实机、真实云服务商凭据/连接、真实用户书籍与扫描 PDF、23:xx→00:xx 实时翻转与跨午夜次日窗口续跑待现场观察。本轮没有提交或推送。
- 发布忽略规则复核：根目录 `.gitignore` 环境段原先只忽略 `.env`，本轮新增 `.env.*`；`git check-ignore -v --no-index` 现确认 `.env`、`.env.local`、`.env.production` 全部忽略，`config.example.json` 未被忽略且未改动；按该文件 CRLF 规则执行 `git -c core.whitespace=cr-at-eol diff --check -- .gitignore` 通过（全树裸跑 `git diff --check` 因既有未提交改动的尾随空格告警为退出码 2，与本条改动无关）。

## 真实基线（本次实测）

- 环境：Linux (x86_64, 6.8.0-151-generic)、Python 3.12.3、仓库 `.venv`、沙箱外真实运行。
- 修复前基线：`python -m pytest -q` → **3 failed / 1144 passed / 13 skipped**。
  - 唯一失败项：`tests/test_runtime_power.py` 中三个 Windows 电源管理用例
    （`test_keepawake_windows_acquire_and_release`、
    `test_keepawake_start_failure_never_breaks_translation`、
    `test_keepawake_power_held_for_whole_task_scope`），在 Linux 上
    `monkeypatch.setattr(ctypes, "WinDLL", ...)` 因该属性不存在而报
    AttributeError；且未强制 `keep_awake` 走 Windows 分支。
- 修复后全量：`python -m pytest -q` → **1152 passed / 13 skipped / 0 failed**
  （1144 + 3 个修复 + 5 个新增回归）。13 条 skipped 为可选依赖/环境依赖项，与基线一致。
- Codex 审查定向修复（2026-12-05）后复测：`--only_filelist` 套件 6/6 通过
  （新增 nav 副本回归，无修复时该用例确实失败），全量
  `python -m pytest -q -rs` → **1153 passed / 13 skipped / 0 failed / 176 warnings
  in 102.67s**；定向套件 `tests/test_epub_only_filelist.py tests/test_runtime_power.py`
  → **53 passed in 11.87s**。源码、测试与进度文件通过 staged diff 空白检查；
  `docs/MISSION.md` 与粘贴原文逐字一致，保留原文第 3–4 行用于 Markdown 强制换行的两个尾随空格。
- 本轮全量回归（2026-12-05）：沙箱内完整 pytest 停在 `TestClient.__enter__`；最小 FastAPI `TestClient` 也复现挂起。本地套件在沙箱外运行 `timeout 240 .venv/bin/python -m pytest -q -rs` → **1253 passed / 13 skipped / 0 failed / 200 warnings in 119.06s**。跳过项为缺少 OCR/Tesseract、可选测试书籍或 API Key 的环境项；未调用在线翻译 API。

## 本次完成（Phase 1 三项确认工作）

### 1. `--only_filelist` 试译 EPUB 结构修复

- `book_maker/loader/epub_loader.py`：
  - 新增 `_prune_new_book_to_only_filelist()`：在 `make_bilingual_book()` 构建
    新书后调用。选中章节之外，从选中章节内容里的 `<a>/<area href>` 做**传递闭包**，
    保留内部链接指向的文档（脚注页、相邻章节等，原样入书、不翻译、不耗 API）；
    EPUB 3 nav 文档以**副本**挂回新书（原书 nav 对象不被改写；写盘时由裁剪后的
    `book.toc` 重新生成，双语样式链接经副本 `links` 渲染进 nav `<head>`）；
    spine 只保留选中章节（保持原顺序与 linear 属性）；toc/nav/NCX/guide 删除
    指向被裁文档的条目，Section 头被裁但子条目存活时提升子级（NCX 禁止空 src）。
  - 新增 `_linked_document_names()`、`_resolve_toc_doc_name()`、
    `_prune_toc_list()` 辅助方法；原书对象全程不被修改。
  - 产后校验改为 `validate_epub(..., keep_only_docs=保留集合)`。
- `book_maker/epub_validator.py`：`validate_epub()` 新增可选参数 `keep_only_docs`
  （OPF 相对文档名集合）；裁剪试译模式下，保留集合之外的源文档跳过
  MISSING_DOCUMENT 与整书对比检查，**输出自身的全部内部链接检查仍然全量执行**。
- 回归测试：新增 `tests/test_epub_only_filelist.py`（离线 FakeModel + 样本 EPUB），
  6 个用例覆盖：选中 c2 时 spine/TOC(nav+NCX)/manifest 一致、脚注与相邻章节
  依赖经闭包保留、选中章节图片/CSS/脚注锚点仍可用、仅选中章节被翻译
  （FakeModel 调用数=3）、输入文件字节不被覆盖、嵌套 toc 的 Section 提升、
  原书 EpubNav 对象产出后内容不变且输出 nav 合法并带双语样式引用，
  以及 `validate_epub` 带/不带 `keep_only_docs` 的门禁行为。
- 未验证（如实记录）：EPUBCheck 实跑、Calibre `ebook-convert`、Kindle 实机试读、
  真实模型/云端 API 全流程均未执行；本次仅离线 FakeModel + 内置结构校验。

### 2. Windows 电源管理用例跨平台修复

- `tests/test_runtime_power.py` 三个用例：补 `monkeypatch.setattr(ka.sys,
  "platform", "win32")` 强制走 Windows 分支，`ctypes.WinDLL` 打桩改为
  `raising=False`（Linux/macOS 上该属性本不存在）。Windows 分支真实断言
  （ES_CONTINUOUS|ES_SYSTEM_REQUIRED 获取、stop 只传 ES_CONTINUOUS、
  全程无 ES_DISPLAY_REQUIRED、声明失败不抛异常）全部保留，未跳过、未削弱。
- 生产代码 `book_maker/keep_awake.py` 未改动。

### 3. `.dockerignore` 补全

- 新增排除：`.env`/`.env.*`、`config.json`、`webui/local_model.json`、
  `.chatgpt_cache.json`（密钥与本地配置）；`test_books/`、`doc_library/`、
  `log/`、`*.log`、`*.temp.bin`、`*.epub`、`*.txt`、`*.srt`、`*.bin`、
  `webui/logs|runs|schedule.json|last_task.json|.llm-cache/`、`/tmp/`
  （私人书籍与运行数据）；`.venv`、`venv/`、`__pycache__/`、`.pytest_cache/`、
  `.mypy_cache/`、`.ruff_cache/`、`**/node_modules/` 等（虚拟环境与缓存）。
- 保留入库：`config.example.json`、三个 requirements 清单、源代码、
  `prompt_template_sample.txt`、`webui/frontend/dist`（镜像内直接服务）、
  两个 Dockerfile 条目本身照旧排除。
- 已与 `.gitignore` 及 `git ls-files` 核对：当前被跟踪文件中没有任何命中排除
  模式的文件（无误排公开示例或构建产物）。未实际执行 `docker build` 验证。

## 重要决策

- spine 只保留**选中章节**；闭包保留的依赖文档（脚注/相邻章）进入 manifest 但
  不进 spine，通过链接可达——试译产物聚焦选中章节，结构仍合法。
- `validate_epub` 选择"保留集合"语义（keep_only_docs）而非放宽校验：
  裁剪是有意行为按白名单跳过整书对比；输出自身断链检查不放松。
- 文件名不匹配任何文档时（如文件名拼错）不裁剪结构，让产后校验按整书对比
  如实报错，避免静默产出空书。

## 下一步

- 外部待验收项（如实保留，均需真实设备/凭据/图形环境）：Kindle 实机试读（Send to Kindle EPUB 与 USB 导入 AZW3，核对字号、灰度、双语顺序、字体、目录、脚注；暂无设备待外部验收）；有图形桌面的目录打开（常驻服务无 DISPLAY/WAYLAND，未验收）；私有真实书籍上的简体输出验收已于 2026-12-08 完成（详见「Phase 1.3 缺口核查」）。真实用户 PDF 已于 2026-12-08 完成全流程验收：用户提供的 PDF（页数与文件大小等可识别元数据不予记录）经常驻 8723 的真实 `/next/documents` Chromium 页面以 OCR=off、AZW3 目标完成任务（HTTP 200、completed、exit_code=0；AZW3 与 EPUB 双产物均生成，Calibre 可读取/回转，详见文末同日小节）；任务日志标记部分页面阅读顺序置信度较低，按用户最新指示，扫描 OCR 质量、这些页面的进一步检查及 PDF 缺陷修复无限期推迟，不再列为当前阻塞。Model Hub 真实云供应商连接已于 2026-12-08 以仅存在于当次调用的临时 GLM key 完成真实 API 验收（模型列表与短译文验证通过；key 未持久化，常驻云端配置仍为空，详见文末同日小节），不再列为待验收；此前的 Claude Code/GLM 连通性探测仍只是开发辅助链路验证，本次验收由真实 API 调用完成。
- 真实用户书籍（2026-12-08）：用户仅指定部分章节作为测试范围；所选章节已通过 Translation Studio 完成翻译并经 `validate_epub`、阅读器、排版导出与局部 Kindle 导出逐层验收；其余章节未翻译，按请求保留原文，不列为当前待办。
- 工程收尾：UI 2.0 实现、测试与中英文 README 已整理为 96 文件汇总提交并推送至 origin/main；当前本地工作树清洁；Kindle 实机试读和图形桌面目录打开仍待外部条件，Phase 6 不提前宣告完整验收。扫描 OCR 质量及低置信页面复核继续按用户指示无限期推迟。
- 外部条件复核（2026-12-08 23:42 CST）：常驻 8723 的 `/next/`、`/next/layout`、`/api/info`、翻译/文档任务状态均 HTTP 200，任务 idle；本机目录打开仍因无 `DISPLAY`/`WAYLAND_DISPLAY` 关闭，当前未枚举到 Amazon Kindle USB 设备。GitHub API 读回远端 `main` 仍为本地 `origin/main` 基点；已授权的 HTTPS `git push` 因无用户名凭据失败，SSH 因无可用 public key 失败。GitHub connector 确认仓库有 push 权限，但对本地提交执行 compare-and-swap `update_ref` 返回 `not_found`（提交对象尚未上传）；工作树仍 clean、`main` ahead `origin/main` 1 commit。接入 Git transport 凭据后再推送。

## Phase 1.3 缺口核查

- 代理失败路径：`book_maker/errors.py`、EPUB/TXT/SRT 加载器与
  `tests/test_webui_proxy_logging.py` 覆盖代理错误日志和用户可见恢复信息；全量套件通过。
- 本地服务恢复：`webui/local_llm/runtime.py`、`webui/local_llm/__init__.py` 与
  `tests/test_runtime_power.py` 覆盖 `/health`、`/v1/models`、健康状态识别、异常服务
  阻止任务启动和陈旧运行状态恢复；全量套件通过。
- 简繁输出：`book_maker/simplified_chinese.py` 提供 OpenCC t2s 转换，并在 `zh-hans` EPUB 译文写出侧统一规范化；繁体和其他目标语言保持原字形。2026-12-08 对真实用户书的既有译本抽查发现它早于此修复，大部分译文容器仍可被 t2s 改写。保留原件，另生成 `_bilingual_zh-hans.epub`：仅已译章节文件改变，其余 EPUB 成员逐字节不变；新文件全部译文容器再次经 t2s 后无差异。`validate_epub(..., keep_only_docs=selected)` PASS（0 errors/warnings），EPUBCheck 5.4.0 为 0 fatals / 0 errors / 0 warnings。局部 Kindle 导出仅保留所选章节；Calibre AZW3 回转的文本指纹覆盖全部所选章节、未选章节均不存在。原书 SHA-256 未变。详见文末 2026-12-08「真实用户译本简体副本与 Kindle 导出」条目。

## Phase 3.1 翻译工作台（进行中）

- `webui/frontend-next/` 新增翻译工作台：选择书籍和语言、云端/本地来源、三种现有策略、原译文顺序、智能分段、术语库/上下文、Prompt 与样式、高级代理、断点续译及快速试译（段落数和 EPUB 章节范围）；展示任务状态、进度、停止控制与 SSE 日志。书籍详情和概览已提供入口。
- 复用现有 `/api/config`、`/api/languages`、`/api/books`、`/api/books/toc`、`/api/local-model/health`、`/api/task/*`。浏览器不读取或回传明文云端密钥；任务请求中的 `api_key`、`api_base`、`model_name` 均为空，由服务端按所选来源解析配置。
- `.gitignore` 的 `lib/` 规则改为仅匹配仓库根目录 `/lib/`，避免忽略新前端必需的 `src/lib/` 源码。
- 本次验证：`npm run typecheck` 通过；`npm test` 为 **2 个文件、8 项通过**；`npm run build` 通过（Vite 生成生产包）。尚未通过真实浏览器验证交互/响应式，也未连接运行中的后端执行真实试译或正式翻译；不能以构建与单测替代这些验收。
- 翻译工作台的下一步验收仍是浏览器 UI 交互；后端真实正式翻译与 server 进程重启后续传已于 2026-12-06 经隔离 WebUI 服务 HTTP API 完成（见底部同日小节），CLI 层真实试译/正式翻译/续传亦已于同日完成，均未走工作台浏览器路径；模型中心初版另见 Phase 3.2。

## Phase 3.2 模型中心（进行中）

- 新增 `/models` 云端/本地设置页，复用 `/api/config`、`/api/local-model/health`、`/api/models/fetch` 与 `/api/model/verify`。支持云端 API Base、协议和模型名称、保存/显式删除云端密钥、本地健康状态与启动命令，以及共享翻译默认策略、分段长度、温度、术语库、上下文和 Prompt。
- 读取配置时密钥始终为空输入框；只显示“已保存”状态。仅在用户键入替换密钥或勾选删除时写入 `api_key`；浏览器请求复用服务端掩码标记来调用云端模型列表，不读取明文已存密钥。本地验证请求不带云端凭据。自动协议按 API Base 路径推导，避免旧存储覆盖用户当前选择。
- 本次验证：`npm run typecheck` 通过；`npm test` 为 **3 个文件、14 项通过**；`npm run build` 通过；翻译键审计无缺项。模型/配置后端契约套件 `tests/test_webui_profiles.py tests/test_webui_api_style.py tests/test_webui_server_endpoints.py tests/test_webui_proxy_logging.py` 在隔离 `/tmp` 路径和假客户端下 **137 passed / 15 warnings**；`git diff --check` 通过。该组契约测试使用隔离路径与假客户端；2026-12-06 已在隔离 WebUI 服务上以真实浏览器完成 Model Hub 页面与本机 hymt2-local 的级联验收（健康检查、设备枚举、云端表单走 loopback 端点的模型列表与短译文验证，详见底部同日小节），连接真实云端供应商仍未验收。
- 顺序队列与现有定时调度器已在 Phase 3.3 完成首版，详见下节。真实模型配置现已可用（本机 hymt2-local），2026-12-06 已在 CLI 层完成真实试译/正式翻译/暂停续传（见底部同日小节）；模型中心页面对本机本地模型的交互验收已于 2026-12-06 在隔离服务浏览器完成（见底部同日小节）；真实云端供应商连接仍待验收。

## Phase 3.3 顺序队列与定时调度（队列、指定星期与多每日窗口已实现；真实触发、窗口结束暂停和同日下一窗口本地模型续译已验收；跨午夜隔夜状态翻转与次日续跑待现场验证）

- 在现有 `ScheduleManager` 上扩展持久化顺序队列，没有新增第二个执行循环或并行翻译。旧版单书计划启动时迁移为单项队列；计划状态记录队列游标与已完成书目，重启后从首个未完成项继续。队列单次最多 50 本，拒绝重复书目、试译任务、运行中替换队列及已有双语成品的书目；计划保存时剔除云端密钥并清理 URL 凭据。支持跨午夜窗口并沿用原暂停/续译逻辑。
- 新增 `/next/schedule` 页面：编辑服务器本地每日运行窗口、跨日续译选项与书目顺序，添加/移除/调序队列项，显示倒计时、服务器时区、当前任务进度和调度事件。每项保存当前共享翻译默认值快照；凭据仍在任务启动时由服务端解析。已有双语成品的书籍在界面禁选，API 拒绝新加入，调度器遇到旧计划中的已有成品时跳过且不覆盖；已完成队列项在调序时保留完成状态。
- 本次实测：`tests/test_webui_scheduler.py` **27 passed / 7 warnings**；前端 `npm run typecheck` 通过，`npm test` **3 个文件、14 项通过**，`npm run build` 通过；`git diff --check` 通过。用例覆盖旧单书计划迁移、凭据剔除、队列顺序/去重/游标持久化、完成后顺序推进、运行中拒绝替换、已有成品拒绝与跳过。
- 浏览器 UI 验收（2026-12-06）：Playwright 在 `/next/schedule` 使用生产 GET/PUT 调度 API 和仅 `/tmp` 的 `schedule.json`，操作跨午夜时间窗（22:30–06:15）、添加两本合成书、调换顺序并保存；销毁内存调度器后从文件重建，再经 API 和页面刷新核对窗口、队列顺序与 current/pending 状态均恢复。原始队列请求不含 `api_key`/`resume`，没有启动翻译或模型请求。该用例验证界面、真实生产路由和调度文件重载，不等待真实时钟跨日，也不模拟正在执行的翻译任务进程重启；调度逻辑由 `tests/test_webui_scheduler.py` 的 **27 passed / 7 warnings** 覆盖。最新完整 `npm run test:e2e` **9 passed (37.9s)**，`npm run typecheck:e2e` 通过。
- 尚未验证：实时观察 23:xx→00:xx 翻转的隔夜调度全程与跨午夜后的次日窗口自动续跑；同日下一窗口的真实本地模型续译已于 2026-12-07 验证（见底部 20:40–20:42 小节）；窗口结束时正在运行任务的安全暂停/检查点保存已于 2026-12-07 在隔离服务以真实时钟跨午夜窗口验证（调度器自动暂停、检查点 186/4000，见底部同日小节）；真实模型试译/正式翻译/暂停续译已于 2026-12-06 在 CLI 层完成，WebUI 服务进程重启续传也已于同日在隔离 WebUI 服务上完成（均见底部同日小节）；按真实时钟在窗口内自动触发本地模型队列任务已于 2026-12-07 在隔离服务完成（见底部 2026-12-07 小节）。未启动公开服务。
- 仍待现场验收：跨 23:xx→00:xx 时的实时窗口状态翻转，以及跨午夜后的次日窗口自动续跑。按星期和多每日窗口逻辑已实现并由离线/真实 HTTP E2E 覆盖；同日两个窗口中的真实 Hy-MT2 自动暂停与检查点续译也已实测（见文末）。
- 单句分段已在 Phase 3.4 完成实现，并于同日以合成单段 EPUB 通过真实本地模型 CLI 实测（见底部同日小节⑤）。2026-12-06 已在 CLI 层用默认分段完成真实本地模型试译/正式翻译/暂停续传（见底部同日小节），同日另在隔离 WebUI 服务上完成 server 进程重启续传（见底部同日小节）；定时窗口内按真实时钟自动触发本地模型队列任务已于 2026-12-07 在隔离服务完成（见底部 2026-12-07 小节）；窗口结束时正在运行任务的安全暂停/检查点保存也已于同日在跨午夜真实时钟窗口验证（见底部同日小节），次日窗口自动续跑仍待验收。Phase 2 主路由视口矩阵已补入 Playwright。

## Phase 3.4 单句分段模式（实现完成，CLI 与隔离 WebUI 浏览器均已以合成 EPUB 通过真实本地模型实测；真实书籍待验收）

- EPUB 分段器新增单句模式：复用已有句界识别，每句独立送翻，不把短句合并，也不按目标字符数拆开超长单句。保留既有智能长度分段默认行为。翻译工作台和模型中心均可设单句默认值；工作台可逐任务切换，定时队列保存设置快照。TXT/SRT 不应用此选项。
- WebUI 任务配置到 CLI 临时配置完整透传；检查点指纹仅在 `single_sentence=true` 时增加字段，旧版默认分段检查点指纹保持不变，单句与目标长度模式之间切换时不能静默混用检查点。
- 本次实测：`tests/test_epub_segments.py tests/test_checkpoint_reliability.py` **44 passed / 58 warnings**；`tests/test_webui_profiles.py -k 'build_command or single_sentence'` **3 passed / 43 deselected**；前端 `npm run typecheck` 通过，`npm test` **3 个文件、16 项通过**，`npm run build` 通过；Python `py_compile` 与按 CLI 文件 CRLF 规则执行的 `git -c core.whitespace=cr-at-eol diff --check` 通过。
- 离线样例验收覆盖英文缩写、中文句界/引号、超长单句与 EPUB 原文译文对齐；2026-12-06 另以本机 hymt2-local 对合成单段 EPUB 完成单句模式真实本地模型 CLI 实测（详见底部同日小节⑤）。WebUI 单句任务已于 2026-12-07 在隔离 WebUI 服务上以浏览器 + 本机 hymt2-local 完成验收（详见底部 2026-12-07 小节）；真实用户书籍上的单句模式尚未验收。
- 下一步：单句分段模式已在本机 hymt2-local 上以合成单段 EPUB 完成真实翻译验证（见底部同日小节⑤）；Phase 3 的默认分段 CLI 真实试译/正式翻译/暂停恢复已于同日完成（见底部同日小节）。WebUI 服务进程重启续传已于同日在隔离 WebUI 服务上完成（见底部同日小节）；仍待：真实用户书籍验收；定时窗口内的真实模型任务已于 2026-12-07 在隔离服务按真实时钟完成触发验收（见底部同日小节），窗口结束时正在运行任务的安全暂停/检查点保存也已于同日验证（见底部同日小节），次日窗口自动续跑仍待。Phase 2 的 9 主路由响应式组合已由 Playwright 覆盖。

## Phase 4.1 统一排版参数与一级即时预览（实现与浏览器验收完成，真实书籍待做）

- 新增 `/next/layout` 排版工作台，使用统一 `LayoutSettings` 参数对象管理原文/译文字体、字号、字重、RGB 灰度、行距、段距、对齐、首行缩进、页边距和阅读顺序。字体当前提供继承默认、系统衬线、系统无衬线选项；尚未打包开源字体文件。
- 新增不可覆盖/删除的“原始默认”预设；个人预设可另存、修改、删除，存储在当前浏览器的 localStorage。加载时校验参数并忽略损坏数据。
- 一级预览使用明确标记的内置示例文本，按 Kindle Oasis 79:105 屏幕比例显示。参数改动立即更新 HTML/CSS 预览；该预览本身不重打包 EPUB、不调用模型。真实试译文本、单双屏阅读与分页由 Phase 4.2 阅读器提供；零重译导出见 Phase 4.3。
- 本次验证：前端 `npm run typecheck` 通过，`npm test` **4 个文件、19 项通过**，`npm run build` 通过；`git diff --check` 通过。排版页四种视口、移动导航抽屉、字体切换和阅读顺序即时预览已在应用内浏览器手动验收；2026-12-06 Playwright 又通过真实页面创建、修改、刷新恢复和删除自定义预设，并确认“原始默认”预设的保存/删除一直禁用。真实 EPUB 交互仍待真实书籍验收。
- 下一步：取得真实双语试译 EPUB 后，验收单屏/双屏阅读器；零重译排版、EPUB 校验与 Calibre 导出已实现并通过合成样本验证。

## Phase 4.2 EPUB 阅读器（首版已接入，合成 EPUB 浏览器验收完成，真实书籍待做）

- 在排版工作台新增真实 EPUB 阅读区域，从 `/api/outputs` 选择书库内已有的双语 EPUB 成品，并通过受限的 `/api/download?name=...` 读取文件；前端只接受列出的 EPUB 文件名，后端继续把文件名限制在书库目录。
- 使用 epub.js 0.3.93（BSD-2-Clause）本地解析和渲染 EPUB。单屏支持目录跳转、上一页/下一页；双屏分别显示原文和译文，共用章节选择及翻页控制。两屏章节跳转同步。排版工作台的字号、字体、字重、灰度、行距、段距、缩进、对齐、页边距和阅读顺序应用到 iframe 内容；阅读预览不写回 EPUB、不调用模型。
- 阅读 iframe 明确禁用书内脚本与弹窗，并在章节内容注入前加入 CSP：只允许 EPUB 内部 data/blob 资源，屏蔽外部网络、表单、对象和嵌套 frame，同时允许同源/blob 基准地址解析相对链接。阅读顺序调整只交换相邻且带有已知双语 class 的容器，不挪动其他 EPUB 标签。epub.js 按需加载，排版路由懒加载，静态资源随本地前端构建。BSD-2-Clause 与 MIT 第三方许可证随前端资源提供。
- epub.js 声明的 `@xmldom/xmldom` 仍限制在有安全公告的 0.7.x，因此 npm override 固定到修复版 0.8.15。2026-12-06 开发工具链也升级到 Vitest 5、happy-dom 21、vue-tsc 3、Vue Test Utils 2.6，并覆盖 js-beautify 带入的 editorconfig/glob 漏洞版本；本次 `npm audit` 与 `npm audit --omit=dev` 均为 **0 项漏洞**。生产依赖锁文件与升级前 103 个条目逐项一致，未升级生产运行时依赖。
- 本次实测：前端 `npm run typecheck` 通过，`npm test` **5 个文件、22 项通过**，`npm run build` 通过（首页 484.56 KB、EPUB 阅读器按需分包，无 Vite 超限警告），`git diff --check` 通过。Vitest 新增目录展开、原译文样式、可信阅读顺序、书内脚本/外部请求限制等测试。2026-12-06 后续使用 Playwright 对合成双语 EPUB 走实际 `epub.js` 阅读器：单屏显示原译文及脚注，双屏分别隐藏另一侧语言，排版对照模式能切换目录章节；第二章在两屏均显示本地图片（自然宽度 1）、表格和脚注，且分别呈现原文/译文。导出流程仍通过。
- 本轮实现：增加“排版对照”双屏模式；每屏可独立选择原始默认、已保存预设或当前工作台设置，并分别翻页。手动选章会让两屏跳到该章，屏幕翻页只更新该屏并让章节选择跟随，不同步另一屏 CFI/页码。原有单屏与原文/译文同步双屏保留。新增 `tests/epub-reader-panel.test.ts` 覆盖模式、两屏预设隔离、独立翻页/章节选择与原同步模式。
- 本轮独立验证：完整 `npm test` **9 个文件 / 45 项通过**，`npm run typecheck`、`npm run build`、`git diff --check` 通过。真实双语 EPUB 和浏览器手动操作尚未验证；当前环境无可用真实双语样本，不能以组件测试替代该验收。
- 尚未验证真实书籍、真实含图片/表格的 EPUB 和 Kindle 实机；浏览器以合成双语 EPUB 覆盖目录跳章、图片/表格/脚注与双屏渲染，仍不替代真实书籍验收。
- 2026-12-06 依赖升级后独立验证：`npm test -- --run` **11 个文件 / 67 项通过**，`npm run typecheck`、`npm run typecheck:e2e`、`npm run build` 与完整 `npm run test:e2e` **8 passed (22.2s)** 均通过。审查测试隔离后，移除 GLM 曾建议的 happy-dom iframe 页面加载开关；安全清理用例改为解析脱离页面的文档，默认不加载 iframe。完整与生产依赖审计均为 0 项漏洞，`git diff --check` 通过。
- 下一步：取得合法真实双语 EPUB 后，验收目录、脚注、图片、表格、单双屏阅读和排版后导出；在持久部署环境重验 EPUBCheck/Calibre，并用 Kindle 实机确认字体与阅读效果。零重译导出、EPUBCheck 与 Calibre 的合成样本流程已实现并通过本地验证。

## Phase 4.3 零重译排版 EPUB 导出（公开领域书籍已验收，用户书籍与 Kindle 实机待做）

- 新增 `book_maker/layout_export.py`，复用共享 `LayoutSettings`、现有安全 EPUB 读写器与 `validate_epub`。在现有 `style/bilingual.css` 追加带标记的覆盖区块，只更新该区块；保留文件原有其他 CSS。仅交换相邻且可一一配对的 `.bilingual-source` / `.bilingual-translation` 容器；结构无法确认时拒绝导出。单译文/单原文模式用 CSS 隐藏另一侧。
- 新增 `/api/outputs/layout`：只接受书库内双语 EPUB，写出新的唯一排版版本；先写临时文件并运行结构、内部链接、锚点、脚注与源文完整性校验，全部通过后才原子发布。源文件哈希前后复核一致。实现不调用翻译客户端或翻译 API。
- `/api/outputs` 把排版版标记为 `layout: true`、`canonical: false`，可在详情页下载、定位、阅读和经 Calibre 转换；中间产物仍不可转换。排版工作台可以选择已有双语正本/试译版/排版版，应用当前参数另存；支持从已有排版版再次导出且不累积版本后缀。
- 本次离线合成 EPUB 验证：`tests/test_layout_export.py` **8 passed**；覆盖源哈希不变、两组以上双语配对与顺序切换、样式保留、脚注锚点、未知配对拒绝、校验失败或源文件变化时不发布、重复排版版本及 API 索引。相关后端定向集 **13 passed / 44 deselected**。前端 `npm run typecheck` 通过、`npm test` **5 个文件 / 23 项通过**、`npm run build` 通过；Python 编译与 `git diff --check` 通过。全量 `pytest -q -rs` 本轮运行停在 6% 且无新输出，已中断；这次全量结果未完成，也未报告失败项。
- Calibre 烟测：本机 Calibre 7.6.0 的 `ebook-convert` 将本地合成双语 EPUB 转为 AZW3 成功，输出 11,773 字节；源 EPUB 的内置 `validate_epub` 校验通过。该结果确认本机转换工具可运行，不代表真实书籍兼容性或 Kindle 实机验收。
- 本轮续作（Phase 4 Level 3 外部校验接入，改动未提交）：排版导出在内部 `validate_epub` 通过后、原子发布前，对临时 EPUB 追加一次本机 EPUBCheck。探测与执行收敛到新模块 `book_maker/epubcheck.py`（`webui/server.py` 的 `_epubcheck_probe` 与导出流程共用同一实现）：仍只认 PATH `epubcheck` 可执行或 `BBM_EPUBCHECK_JAR` + `java` 两种本地安装，`--version` 真实运行通过才报可用，不联网下载；子进程一律固定 argv 列表调用，不经 shell。文件检查用官方默认错误阈值（不加 `--failonwarnings`；已核对 W3C 官方运行说明：无 errors 即 exit 0，warnings 不改变默认退出码），单次检查超时 300 秒、版本探测超时 5 秒。EPUBCheck 报错/崩溃/超时时转为结构化 `LayoutExportError`（cause=`epubcheck_failed` → 422、`epubcheck_error` → 500），临时文件由既有 finally 清理，不发布、不覆盖任何 EPUB，来源文件不变；错误 issues 最多 20 条并剥离绝对临时路径，不把原始命令、绝对路径或整段 stdout 吐给浏览器。工具缺失时内部校验成功结果照常发布，API 附 `epubcheck: {available:false, checked:false, reason:...}`；可用且通过时附 `{checked:true, ok:true, version, source}`。前端 `ExportResult.epubcheck` additive 类型；排版页成功提示区分“EPUBCheck v{version} 校验通过”与“仅内部校验通过，EPUBCheck 未运行”（中英文齐全）。
- 本轮验证：`tests/test_layout_export.py` 新增 5 项——缺工具时跳过外部校验（断言不发子进程）且成品照常发布、可用通过时报告版本且 warning-only 输出不失败（锁定默认阈值语义）、报错时中止并清理临时产物且不发布且 issues 无绝对路径、超时时中止并清理、API cause 映射 422/500（参数化）；与 `tests/test_webui_settings_diagnostics.py`（探测用例 patch 目标迁至 `book_maker.epubcheck`，行为断言不变）合并运行 **28 passed / 16 warnings**。前端 `npm test` **10 个文件 / 51 项通过**、`npm run typecheck`、`npm run build` 通过。
- 中英文 README 已补充 `/next/layout` 排版工作台、零重译导出、Calibre 导出与可选 EPUBCheck 的本机发现方式（`BBM_EPUBCHECK_JAR` 或 PATH 命令）；缺失依赖时的行为有说明，未声称完成 Kindle 实机验收。
- 未验证：没有真实双语 EPUB 样本，EPUB 阅读器的目录、脚注、图片、表格、真实书籍双屏分页和 Kindle 实机验收均未完成。系统 PATH 未安装 Java；本机部署若需实际 EPUBCheck，仍须配置可用 Java 与 `BBM_EPUBCHECK_JAR` 或 PATH 命令。排版页视口与一级示例交互已在浏览器检查；合成 EPUB 结果不代表真实书籍或设备验收。
- 2026-12-06 EPUBCheck 实际运行补验：在 `/tmp/mollibrary-epubcheck-runtime/` 下载 Eclipse Temurin JRE 17.0.21.1+2 与 W3C EPUBCheck 5.4.0；JRE SHA-256 与 Adoptium 官方 API 元数据一致（`5a092a0bc21de4c3d855480edd7945be9cfe157b38cdb84dac280511893bb009`），EPUBCheck ZIP SHA-256 与 GitHub release asset digest 一致（`33350c61038e71dfb3d45a76aed04bf5481e6d5500cb780f6e98db8bbd15a28c`）。真实 `java -version`、`EPUBCheck --version`、`book_maker.epubcheck.probe()`、`check_file()` 和生产 `layout_export.export_layout_epub()` 均执行成功；探测版本 `5.4.0`、`source=jar`，导出结果 `available/checked/ok=true`。之后 Codex 独立再运行一次生产导出和成品检查，结果仍为通过；输入/输出均为合成双语 EPUB，原文件 SHA-256 前后不变。临时文件位于 `/tmp`，未改动项目源码、未读取密钥或用户书籍。该验证关闭了本机真实 EPUBCheck 集成路径缺少真实程序运行的缺口，但不替代真实书籍验收或持久部署配置。
- 下一步：取得合法真实双语 EPUB 后，实测目录、脚注、图片、表格、单/双屏与新排版文件下载；在持久部署环境配置 Java + EPUBCheck 后复验设置页探测与版本显示，并完成 Kindle 实机验收。

## Phase 4.4 内置开源 Noto CJK 字体与可选整包嵌入（实现完成，改动未提交；真实书籍/设备验收待做）

- 随仓库内置两个可再分发的完整静态 OpenType Collection（未子集化、未转格式，逐字节复制自本机 `fonts-noto-cjk` 包）：`webui/frontend-next/public/fonts/NotoSansCJK-Regular.ttc`（19,484,784 字节 ≈ 18.6 MiB，含 `NotoSansCJKsc-Regular`，经 fc-scan 核对）与 `NotoSerifCJK-Regular.ttc`（26,286,892 字节 ≈ 25.1 MiB，含 `NotoSerifCJKsc-Regular`）；许可证文本 `LICENSE-Noto-CJK.txt` 随资源提供（SIL OFL 1.1，Google Corporation，仅收录字体相关 `Files: *` 段，不含 Debian 打包的 GPL 段），并补 `.gitignore` 例外使其可入库。不新增任何外部运行时/CDN 依赖。
- `LayoutFontFamily` 新增 `noto-sans-sc`、`noto-serif-sc`，原文/译文两个下拉各自独立可选；三个通用族（原始默认、衬线、无衬线）及已保存预设保持不变——未知/历史值照常回落预设默认，`embedFonts` 缺省视为 false。排版页一级预览（`ensureAppFontFace` 注入同源 `/next/fonts/...#PostScript` 的 `@font-face`，声明惰性加载）与 EPUB 阅读器（`ensureReaderFontFace` 在章节 iframe 注入 data-URL `@font-face`，满足阅读器 CSP `font-src data:`）都只用内置字体，不依赖操作系统字体；阅读器 data-URL 对同一字面按会话缓存，通用族不触发字体读取。
- 导出嵌入为显式可选（`embedFonts`，默认关闭）：开启且原文/译文选中内置字体时，`layout_export.py` 把对应 TTC 逐字节复制进新 EPUB（`fonts/` 下，`font/collection` 媒体类型、注册进 OPF manifest），并在受管理的 `mollibrary-layout:start/end` 区块内生成/替换 `@font-face`（CSS 内用 `../fonts/...#PostScript` 相对引用及 `format("collection")` 提示；TTC 用 URL 片段标识符选择 SC 字面）。通用/系统字体永不嵌入。对已嵌入字体的成果再以“不嵌入”重排时，仅移除同时满足 Mollibrary 资源 ID、受管路径及字节完全匹配的历史字体项并去掉受管 CSS，保留用户自有资源。选中字体后导出仍在内部校验（含来源哈希前后复核）+ EPUBCheck（若可用）全部通过后才原子发布；响应新增 `embedded_fonts`（逐字体 family/file_name/size/media_type）与 `embedded_fonts_size`，排版页成功提示与勾选项旁明示逐字体体积（约 18.6/25.1 MiB）。字体资源缺失时以 `font_asset_missing`（500）结构化报错，不发布。
- 兼容性限制（如实记录）：[RFC 8081](https://www.rfc-editor.org/rfc/rfc8081.html) 注册了 TTC 的 `font/collection` 媒体类型和用 PostScript 名选择集合字面的 URL 片段；[CSS Fonts 4](https://drafts.csswg.org/css-fonts-4/) 也定义了 `format("collection")` 及该片段行为。[EPUB 3.3 核心媒体类型表](https://www.w3.org/TR/epub-33/#sec-core-media-types)没有列出 `font/collection`，但其 §3.4 将表外字体列为 exempt resource，因此字体无需 manifest fallback；这不代表每个阅读器都会渲染。不能正确处理 TTC PostScript 片段的引擎可能显示集合首个字面（JP）。Kindle/Adobe Digital Editions 等阅读器对嵌入 TTC 的支持未验证，可能忽略嵌入字体或只取首个字面；本机系统 PATH 没有 Java，2026-12-06 已在临时 JRE + EPUBCheck 5.4.0 下实际验证导出校验路径（见上节），常驻部署配置和 Kindle 设备显示仍未验证。阅读器 data-URL 注入的 base64 字符串约 26/35 MiB，多屏同开时内存占用相应增加；默认不选内置字体时不受影响。
- 本次验证：`tests/test_layout_export.py` 新增 8 项（Noto 族/`embedFonts` 归一化与向后兼容、CSS 字体栈映射与 `format("collection")`、默认不嵌入时无字体项且 CSS 干净且来源哈希不变、嵌入两字体时字节一致/manifest 注册/CSS 相对引用/内部校验通过/体积汇总、仅通用族时嵌入无副作用、不嵌入重排时仅清除 Mollibrary 自有字体项、同名异内容 TTC 冲突保护、用户自有同字节 TTC 保留），与 `tests/test_epub_bilingual_layout.py` 合并 **35 passed**。前端新增 `tests/noto-fonts.test.ts`（9 项：元数据、字体栈、片段规则、体积格式化、按设置选字、应用级注入幂等、data-URL 加载缓存/空选/失败清缓存），扩充 layout-presets 与 epub-reader 测试；完整 `npm test` **11 个文件 / 67 项通过**，`npm run typecheck`、`npm run build` 通过（构建后 `dist/fonts/` 与内置资源逐字节一致），Python `py_compile`、`git diff --check` 通过。再次完整 Python 回归为 **1253 passed / 13 skipped / 0 failed / 200 warnings in 119.06s**。浏览器静态预览中两字体选项可选，注入的 CSS 包含正确 TTC URL/PostScript 片段和 `format("collection")`，观察到两份 TTC 请求且无浏览器控制台错误；临时预览不连后端，不能验证真实书籍阅读器。Calibre 7.6.0 可将合成排版 EPUB（含 TTC）转换为 AZW3（退出码 0），只验证转换流程，不代表字体被保留或 Kindle 显示正确。真实双语 EPUB、Kindle 实机仍未验证。2026-12-06 补充：合成双语 EPUB 经真实 `/api/outputs/layout` API 带双 Noto 字体嵌入导出成功（TTC 与前端资源逐字节一致、字体总负载 45,771,676 字节、源 SHA-256 不变，EPUBCheck 如实报 `java_missing`），详见下文同日小节；真实书籍与 Kindle 验收状态不变。
- 本轮 GLM 实现使用 `glm-5.3-flash[1m]`，144 轮、记录成本 **$9.390310**；Codex 独立审查并修正了 EPUB 媒体类型描述、字体体积单位、同名字体覆盖/清理边界及阅读器异步样式竞态。当前累计已知 GLM 成本 **$36.076104**；此前失败/超时调用有未返回成本的项目，累计实际成本可能更高。改动保留在工作区，**未提交**。

## Phase 5.1 运行监控（常驻指标、日志操作与模型重启恢复已验收）

- 新增 `webui/routers/system_monitor.py`：通过 `psutil` 返回 CPU、内存、书库所在磁盘和 WebUI 进程运行时间；指标缺失时使用 `null` 和可读错误，不用 0 伪装。NVIDIA 指标通过 `nvidia-smi` 读取，调用超时 1.5 秒且每 5 秒缓存；通用 GPU 名称复用 `webui/local_llm/devices.py`，只在首次监控请求后台枚举一次。无设备/驱动指标时明确报告不可用。
- 新增 `/api/system/metrics` 和 `/api/local-model/logs`；本地模型日志复用现有有界 `runtime.log_tail`。新前端 `/monitor` 页面 5 秒刷新系统/任务状态，可查看翻译与 PDF 速度、本地推理配置和 WebUI/翻译/本地模型日志，支持级别筛选、搜索、复制和下载。`webui/requirements-webui.txt` 增加 `psutil>=5.9`。
- 本次验证：`tests/test_webui_system_monitor.py` 原有 **3** 项监控指标用例通过；新增有界尾读与 limit 夹取回归后单独重跑该文件为 **7 passed / 7 warnings**。前端 `npm test` 为 **8 个文件 / 38 项通过**，`npm run typecheck`、`npm run build`、Python `py_compile` 和 `git diff --check` 通过。临时回环 FastAPI 服务的 HTTP smoke 中，`GET /api/system/metrics` 与 `GET /api/local-model/logs?limit=10` 均返回 **200**；CPU/内存/磁盘可读取，当前无 `nvidia-smi`，没有本地模型日志文件，页面会标记为不可用。监控页将 HTML SPA 回退显示为可读错误；日志加载期间禁用复制/下载，并丢弃源切换后的过期响应。
- 本次修复：复制失败使用独立错误提示，复制成功状态计时器会在重复复制时重置并在卸载时清理；空日志和无筛选结果禁用复制/下载。服务日志 API 改为最多读取末尾 256 KiB，避免整文件读入；任务日志的 limit 夹在 1–1000。
- 浏览器验证：合成日志搜索与“仅警告”筛选已验证；复制按钮曾真实写入筛选后的日志。2026-12-06 在隔离服务上成功点击日志下载，并观察到 CPU/内存/磁盘采样和 Radeon RX 580 设备名（使用率、显存和温度不可用）。2026-12-07 午间旧部署检查曾确认运行包过旧、当时工作树尚无模型文件；稍后经 Linux 部署脚本下载/配置并启动当前工作树后，常驻 `/next/monitor` 与新指标 API 已于 13:58 实测（详见底部部署小节）：CPU、内存、磁盘和运行时长返回实时数值，RX 580 被识别；设备不提供的利用率/显存/温度显示为不可用，服务日志可读，浏览器无错误或警告。随后于 2026-12-07 通过停止托管模型并重启 `start_webui.sh` 验证自动恢复，详见底部复验记录。
- 本轮聚焦的 `tests/test_webui_system_monitor.py tests/test_webui_proxy_logging.py` 组合运行达到 150 秒上限后以退出码 **124** 结束，没有完整结果；单独监控测试 7 项通过。GLM 报告其 Python 聚焦验证 **49 passed**，但 Codex 未独立复现这组组合结果。


- 2026-12-07 常驻复验：标准启动脚本重载 WebUI 后，托管模型健康恢复；之后从 Model Hub 停止模型，再以 `bash webui/start_webui.sh` 启动，启动器从 `local_model.json` 自动重启 llama-server，在 `127.0.0.1:41489` 完成 RX 580 16/33 层卸载及短译文验证。HTTP 复核模型健康、`hymt2-local` 可用、任务 idle、计划关闭、默认来源 cloud。
- 同日 Chromium 实测 `/next/monitor`：系统指标/API 正常，服务日志搜索 `server start` 并选择 Info 后剩 2 行；复制到剪贴板的文本与筛选结果完全一致，下载文件 `mollibrary-server-logs.txt` 为 267 字节且内容完全一致。API 无非 2xx、浏览器无 error/warning。

## Phase 5.2 PDF 文档与逐页校正（新前端首版已迁移；真实用户 PDF 全流程已于 2026-12-08 验收，扫描 OCR 质量检查按用户指示无限期推迟）

- 新增 `/next/documents` 与 `/next/documents/:id/review`，复用既有 `/api/doc/*` 子系统和任务队列：PDF 上传/能力检查、解析与 OCR 配置、分析/处理任务控制、进度与日志、结果下载、导入翻译书库、质检、成品清理，以及按页查看 PDF 原图和文本块、保存人工修订、撤销修订、复核状态、LLM 校对与重新建书。新增独立文档任务 SSE 客户端；未另建处理算法或任务循环。
- 2026-12-06 文档核对：英文/中文 README 的 PDF 章节现已说明任务阶段顺序固定、LLM 校对为可选且默认关闭、新 UI 有逐页人工校正与基于修订重建；README 与文档处理指南明确源 PDF 保留本机、OCR 本地执行，云端翻译或显式启用远程校对会发送相应文本到所选接口，逐页校对仅发送该页，本地 Ollama 不出网。依据核对了 `DocumentsView.vue`、`DocumentReviewView.vue` 和 `/api/doc/*` 行为；仅文档修改，未运行测试。
- 实测：前端类型检查、构建通过；Vitest 已覆盖文档 API 与 SSE；浏览器打开文档页并从真实 WebUI 读取文档能力和空文档列表，390×844、768×1024、1366×768、1920×1080 无横向溢出；逐页校正路由能加载，使用不存在的测试 ID 时显示后端 404 提示且没有浏览器错误/警告。未上传、删除或启动真实文档任务。
- 后端文档 API 的 pytest `TestClient` 用例在 `TestClient.__enter__` 处挂起；另以最小 `TestClient(FastAPI())` 复现，挂起在通用 anyio/Starlette portal 启动，不在文档路由。`/api/doc/info` 的探测函数直接调用均在 1 秒内返回，常驻 WebUI 的只读页面请求也成功；所以没有把测试客户端挂起误报为路由失败，也没有改生产路由绕过它。真实用户文本层 PDF→AZW3 WebUI 任务已于 2026-12-08 验收；扫描 OCR 质量按用户指示无限期推迟，真实用户 PDF 的逐页人工校正与质检仍未单独实测。
- 本轮隔离 CLI 烟测用 PyMuPDF 生成一页文本 PDF，执行真实 `make_ebook.py` 流水线（OCR auto、LLM 校对关闭），退出码 0，产出 EPUB 17,915 字节、AZW3 38,083 字节和 TXT 124 字节；输出位于自动清理的 `/tmp` 目录，没有读写用户书库或调用翻译模型。API 上传的 `asyncio.run_in_executor` 探针中，写盘 worker 已完成且临时 PDF 文件存在，但等待它的 asyncio 主循环仍停在 selector；这与现有 TestClient/全量 pytest 挂起一致。当前无法据此区分纯测试运行时问题与部署方式差异，未改生产路由；需要可响应的 WebUI/ASGI 运行环境再完成上传→任务→产物验收。2026-12-06 更新：该挂起在 `/tmp` 全重定向的进程内 TestClient 中未复现，上传→分析→处理（OCR 关、校对关、mode=review、text profile、legacy parser）→`awaiting_review`→人工修订→建书全流程实测通过（EPUB 24,013 字节、修订入章），详见下文同日小节。
- 当前重新运行 `timeout 180 .venv/bin/python -m pytest -q -rs` 于 5% 无输出，到 180 秒以退出码 **124** 终止；本次全量结果未完成，未报告为通过或失败。
- 2026-12-08 状态校准（详见文末同日小节）：用户提供的 PDF（页数与文件大小等可识别元数据不予记录）已经常驻 8723 的真实 `/next/documents` Chromium 页面完成上传（OCR=off、AZW3）→任务（HTTP 200、completed、exit_code=0）→产物（AZW3 与 EPUB 双产物均生成；如实记录，未推断各产物生成原因）→Calibre 复核（`ebook-meta` 可读标题/作者/语言、`ebook-convert` 成功回转临时 EPUB）。按用户要求对原 PDF 抽样页做只读渲染核对：PyMuPDF 均抽取到文字，肉眼渲染抽样页可见图文混排与双栏索引版式；抽查仅是样本，不声称全页语义或版面验收。任务日志标记部分页面阅读顺序置信度较低；按用户最新指示，扫描 OCR 质量、这些页面的进一步检查及 PDF 缺陷修复无限期推迟，不再列为当前阻塞。上文"文档全任务生命周期、OCR 与真实逐页校正仍待端到端验收"所述范围中，无 OCR 的真实用户 PDF 主链已由本项覆盖；扫描 OCR 质量与相关页面进一步检查按上述指示推迟。

## Phase 5.3 设置与环境诊断（新前端首版已迁移，部分端到端动作待做）

- 新增 `/next/settings` 与移动端设置导航：支持主题/语言切换入口、运行依赖和本地模型诊断、书库/文档库/运行目录、模型中心与排版工作台跳转、配置 JSON 导入/导出、缓存空间统计及逐本/全部清理确认。导出不包含 API key；API Base 会移除用户名/密码、敏感查询字段和片段，导入只接受受支持配置字段且忽略密钥。
- `/api/info` 增加真实 `runs_dir` 和 `local_open_reason`；新增 `POST /api/directories/reveal`，只接受服务端固定的 `books`/`runs`/`documents` 目录 ID，要求本机回环请求与同源，并使用不经 shell 的固定打开器参数。定向后端用例 **3 passed**；`/api/info` 扩展断言 **1 passed**。Vitest 新增 URL 凭据过滤用例。
- 实测：前端 `npm run typecheck` 通过，Vitest **6 个文件 / 27 项通过**，`npm run build` 通过；后端相关 Python `py_compile` 与 `git diff --check` 通过。浏览器 `/next/settings` 从真实运行的 WebUI 读取版本、Python、Calibre、OCR 依赖、本地模型状态及书库/文档库路径；窄屏视口宽度 357 CSS px，页面和 body 均无横向溢出，移动抽屉出现“设置”入口，控制台 error/warn 为空。
- 完整 `tests/test_webui_server_endpoints.py` 本轮无法跑完：停在第一条 `test_verify_models_fail_does_not_block_translate`；5 秒定时栈多次显示 pytest 主线程在 `asyncio.run` 的事件循环 selector 等待、executor worker 空闲，没有异常或路由栈，手动中断。新增目录端点 3 个用例和 `/api/info` 字段用例已分别运行通过；完整模块仍待排查，不能报告为通过。
- 2026-12-06/07 早期只读探测发现旧常驻服务未加载新增字段和路由；2026-12-07 稍后经 `start_webui.sh` 从当前工作树重新部署后，`/api/info` 的 `epubcheck`/`locations` 和 `/api/doc/info` 已在运行服务生效，`/next/` 新版 Dashboard 与排版页已打开。监控与云端 profile API 尚未逐一复验，重启后的本地模型自动恢复也未验证（详见底部部署小节）。隔离设置页已读取实际 `/tmp` 运行目录；配置 JSON 导出并回导成功，导出文件无非空密钥字段；主题与语言选择经刷新仍保存。非空缓存清理已由后续浏览器用例通过；打开目录按钮因无 `DISPLAY`/`WAYLAND_DISPLAY` 而禁用。真实用户配置文件往返和有图形桌面的目录打开仍待验收。
- 本轮续作（Phase 5 / Settings 首版缺口，后端定向套件 Codex 已独立复跑通过；改动未提交）：
  - `/api/info` additive 新增 `epubcheck` 探测与 `locations` 目录解析（`webui/server.py`）。EPUBCheck 探测遵循 `_calibre_probe` 模式（`lru_cache` + 子进程超时），必须同时找到 Java 运行时和 EPUBCheck 本体才报可用——PATH 上的 `epubcheck` 可执行或 `BBM_EPUBCHECK_JAR` 环境变量指向的 epubcheck.jar 二选一，`--version` 真实运行通过才计数；只有 Java 报 `java_missing`/`epubcheck_missing`，不误报为可用；不联网下载安装。单候选子进程超时为 5 秒（本轮从 20 秒收紧：`/api/info` 同步运行探测，PATH 可执行与 jar 两候选串行最多约 10 秒，适合版本探测；`java_missing`/`epubcheck_missing`/`epubcheck_broken` 错误状态逻辑不变）。缺失状态以可读键返回，由前端翻译展示。后续 Phase 4 外部校验接入时，探测实现已收敛到共享模块 `book_maker/epubcheck.py`，`server._epubcheck_probe` 改为委托调用，`/api/info` 响应形状与错误状态键保持不变。
  - `locations` 全部实时取自当前配置来源：书库 `BOOKS_DIR`、运行数据 `RUNS_DIR`、PDF 文档库 `DocConfig().resolved_doc_root()`、模型下载缓存 `webui.local_llm.store.cache_dir(PROJECT_ROOT)`（尊重 `BBM_LLM_CACHE`）、本地模型配置 `webui/local_model.json`，以及契约 `runtime.model_path` / `runtime.server_path`；每项附 `exists`，契约不存在时模型文件/服务程序为空串（前端显示“未配置”）。已核实翻译成品（`*_bilingual*` 及排版版本）与源书同在 `BOOKS_DIR`（`server.py` 任务输出与 `book_maker/layout_export.export_layout_epub` 均写入书库），界面如实标注“书库与翻译输出（同一目录）”，不虚构独立输出目录；版本快照副本在 `RUNS_DIR/versions`，归入“任务运行数据”。
  - 设置页目录卡片改为统一列表展示 7 项路径；仅 `books`/`runs`/`documents` 三个既有安全 reveal ID 提供“打开目录”按钮（沿用回环 + 同源 + 桌面判定，未新增任意路径打开能力），模型缓存/配置/模型文件/服务程序四项只展示路径。
  - 初次本机真实探测结果（本地模型部署前）：`epubcheck` = `java_missing`（本机无 Java，与既有记录一致）；`locations` 返回 `test_books`、`webui/runs`、`doc_library`（均存在）、`webui/.llm-cache`（不存在）、`webui/local_model.json`（未配置）、模型文件/服务程序未配置——路径均由代码/env 实时解析，无硬编码。
  - 新增 `tests/test_webui_settings_diagnostics.py`（仓库 `.venv`，默认 Python 环境缺 tiktoken 不用于本项目测试）**14 passed / 7 warnings**（0.83s）：Java 缺失、仅 Java 不误报、PATH 可执行版本解析、`BBM_EPUBCHECK_JAR` 探测、JAR 缺失、可执行损坏（同一用例内新增侦察断言：探测传给 `subprocess.run` 的 timeout ≤ 5 秒，并回归超时异常仍报 `epubcheck_broken`）、目录来源解析（含 `MOL_DOC_DIR` 与 `BBM_LLM_CACHE`）、契约路径透出与未配置标注、runtime 类型畸形按未配置处理（list/str/int 三参数化回归）、`/api/info` 既有契约不破坏。`tests/test_webui_api_style.py -k "info or calibre"` **3 passed**。以上后端定向套件 Codex 已独立复跑通过。
  - 前端新增 `src/lib/settings-diagnostics.ts`（EPUBCheck 状态映射 + 目录行排序/openable 判定）与 `tests/settings-diagnostics.test.ts`；`ServerInfo` 类型以可选字段 additive 扩展。`npm test` **10 个文件 / 51 项通过**，`npm run typecheck`、`npm run build` 通过，中英文 i18n 键核对齐全，`git diff --check` 通过。
  - 常驻部署复验（2026-12-07）：用户批准的 8723 `/next/settings` 由无头 Chromium 实际打开，HTTP 200、无页面异常；显示 EPUBCheck “Java runtime not found”、Calibre 7.6.0、本地模型 Healthy 和目录列表。部署 `/next/` 入口 SHA-256 与当前 `dist/index.html` 一致。截图 `/tmp/mollibrary-settings-8723-20261207.png`。由于服务器无 `DISPLAY`/`WAYLAND_DISPLAY`，`local_open=false`，打开目录操作按设计禁用，未执行点击；远程/容器部署状态与 Kindle 实机试读仍待验收。本机系统 PATH 无 Java，真实 JRE + EPUBCheck 探测和排版导出此前已在临时隔离生产应用中通过。
- 非空缓存清理浏览器补验（2026-12-06）：Playwright 打开隔离 `/next/settings`，通过实际生产 `/api/cache` 读取临时书库中合成 EPUB 的 checkpoint、术语与双语临时产物；先取消确认，核对三个缓存文件仍在；再确认后核对 API 清单为 0、三个缓存文件已删除、源 EPUB 与现有双语正本仍保留。未调用模型或翻译接口。当时完整 `npm run test:e2e` **8 passed (20.5s)**，`npm run typecheck:e2e` 和 E2E 宿主 `py_compile` 通过；非空缓存清理不再是待验收项。有图形桌面的目录打开、远程/容器环境状态显示与真实用户配置往返仍待验收；常驻服务 `runs_dir` 已由 `/api/info` 与 Settings 页核对。

## Phase 5.4 Model Hub 多云端配置（实现完成，真实供应商连接未验收）

- 新增命名云端 profile 管理：首次访问从旧版平铺 `config.json` 迁移为 `Default`；profile 支持新增、选择/启用、改名、编辑 API Base/模型/API 风格、删除。活动 profile 同步到 `config.json` 平铺字段，现有 CLI、翻译任务和调度器继续读取当前服务商；本地模型来源与云端 profile 分离。
- profile 密钥只存于 gitignored 的根目录 `cloud_profiles.json`，活动 Key 同步保存在既有 gitignored `config.json`；两个文件均排除于 Docker 构建上下文。所有配置 API 只返回掩码和 `api_key_set`；空输入/掩码保留选中项密钥，只有显式空字符串清除此项；切换服务商清空未提交输入，不把旧密钥带到新配置。
- 新增 `tests/test_webui_cloud_profiles.py` 覆盖迁移、CRUD、切换后任务解析、密钥保留/清除、响应脱敏与输入校验；合并运行 `tests/test_webui_cloud_profiles.py tests/test_webui_profiles.py` **57 passed / 10 warnings**。现有任务启动与验证测试补上 `InlineLoop` 测试替身，绕过本机 `run_in_executor` pytest 挂起；不改生产任务代码。
- Model Hub 增加中英文服务商选择、新增、改名、删除和切换界面；模型列表与短句验证使用当前所选服务商。前端 `npm test` **10 个文件 / 53 项通过**，`npm run typecheck` 与 `npm run build` 通过；Python `py_compile`、`git diff --check` 通过。尚未连接真实云端服务商验证。
- 2026-12-06 浏览器补验：Playwright 使用隔离后端与 `/tmp` 配置，写入测试假密钥后访问真实 `/api/config` 和 `/api/cloud-profiles`；响应、页面和密码框均未暴露明文。新建并激活第二个 profile 前输入的未保存假密钥在切换后被清空；编辑第二个 endpoint/model 并保存后，第一 profile 的 key 仍处于已保存但掩码状态，第二 profile 未继承该 key；重新激活第一 profile 后从设置页导出，备份 JSON 不含密钥值或 `api_key` 字段。没有对外请求、模型验证或翻译请求。当时完整 E2E **8 passed (20.5s)**、`npm run typecheck:e2e`、E2E 宿主 `py_compile` 通过；真实供应商连接仍待配置。
- 2026-12-06 页面级联验收（隔离服务 + 本机本地模型，非云端供应商）：在 `/tmp/mollibrary-phase3-local-24z10vo_/webui-model-hub` 的隔离 WebUI 服务打开 `/next/models`，云端表单 API Base 填同一 loopback 端点 `http://127.0.0.1:8724/v1`、模型名 hymt2-local、无 API Key；页面“获取模型列表”成功返回 1 个模型，“短译文验证”成功，连接验证通过，样例输出「今天天气很好」。“保存设置”后重新加载页面，API Base 与模型名仍保留；经隔离目录内 `config.json` / `cloud_profiles.json` 核验上述字段仅写入该 `/tmp` 环境、API Key 为空，临时 WebUI 已关闭。该项是页面真实浏览器交互 + 本地真实模型端点，不是云端供应商验收——没有真实 API Key、外网模型请求或真实用户数据；真实供应商连接仍待验收。
- 本轮 GLM/Claude Code：首次沙箱内调用遇到 DNS `EAI_AGAIN`（无输出）；后续一次 `error_max_turns` 成本 `$0.695699`，一次 `error_max_turns` 成本 `$1.166912`；另一次 210 秒调用超时且无成本元数据。两次有结果的调用合计 `$1.862611`，本轮总新增成本未知。累计已知 GLM 成本更新为 **$26.685794**，另有本次超时和更早一次超时成本未知。GLM 留下后端实现；Codex 审查、补全前端/测试/文档并独立验证。所有改动保留在工作区，**未提交**。

## Phase 5.5 Model Hub 本地模型控制（托管启停、真实模型下载与安装页流程已验收）

- Model Hub 新增按需 GPU/设备探测、`auto`/CPU/已枚举 GPU 模式选择、后台复用既有 `local_llm.stage` 安装/配置、作业状态轮询和托管本地服务停止控件。配置和停止操作通过同一状态锁串行；本地翻译运行时会拒绝重配或停止，配置期间也不能启动本地翻译。停止复用 `runtime.stop_managed` 既有托管服务身份判断。普通健康状态轮询不扫描硬件。
- 后端新增 `/api/local-model/devices`、`/api/local-model/setup/status`、`POST /api/local-model/setup`、`POST /api/local-model/stop`；前端补充接口类型、状态与中英文文案。新增离线 API 测试，所有安装/停止调用均为 mock，没有下载模型或停止真实进程。
- 验证：`tests/test_webui_local_model_controls.py tests/test_webui_cloud_profiles.py tests/test_webui_profiles.py` **74 passed / 10 warnings**，包含翻译占用本地服务时禁止重配/停止及配置期间禁止启动本地任务的回归；前端 Vitest **10 个文件 / 54 项通过**，类型检查与生产构建通过；Python `py_compile` 和 `git diff --check` 通过。2026-12-06 已在隔离服务浏览器确认本地页健康检查 ok（hymt2-local、`http://127.0.0.1:8724/v1`）、设备列表显示 AMD Radeon RX 580 2048SP (RADV POLARIS10) 并自动选择 GPU（详见底部同日小节）。2026-12-07 已在隔离 `/tmp` WebUI 浏览器完成被 Mollibrary 托管服务的真实启停与 GPU offload 验收（详见底部同日小节）；Hy-MT2 模型下载与配置由 Linux `webui/start_webui.sh --local auto` 从零完成并验证。常驻 Model Hub 安装页现已实测：浏览器点击安装按钮后 setup 状态为 `succeeded`，新服务端口上的健康检查与 `hymt2-local` 模型列表均通过，GPU 自动选择 RX 580，模型短译文成功；完整浏览器流程无页面异常。具体发现与修复见下方「2026-12-07 Model Hub 安装页端口同步修复与复验」。
- 本地模型控制委托 GLM 调用在 300 秒上限超时、没有留下改动或结构化成本结果；Codex 根据已有 `webui.local_llm` 管理模块完成实现并独立验证。当前累计已知 GLM 成本 **$26.685794**，另有更早的一次和本轮两次超时成本未知。改动仍在工作区，**未提交**。

## Phase 6 Playwright 浏览器验收（合成流程、真实本地模型主链与公开领域 EPUB 已验收；用户书籍/设备待做）

- 新增 Playwright 1.65.2 开发依赖、`npm run test:e2e` 与独立 `npm run typecheck:e2e`。Playwright 使用本机 Chrome；随机回环端口设置 `reuseExistingServer=false`，不会连接常驻 8723 服务。测试宿主只挂载 `/next/` 静态资源和真实书籍上传/列表/目录/封面、成品列表、布局导出、下载、版本 API 处理函数，不启动主服务 scheduler。
- 每次测试在 `/tmp/mollibrary-ui2-e2e-*` 下生成独立书库、运行目录、配置、日志和 EPUB 夹具；`BBM_WEBUI_BOOKS_DIR`、`BBM_WEBUI_RUNS_DIR`、`BBM_WEBUI_CONFIG_PATH`、`BBM_WEBUI_LOG_DIR` 均在导入后端前设置，结束时自动清理。服务只绑定 `127.0.0.1`。
- 浏览器流程：通过真实 UI 上传合成 EPUB，确认书库卡片和作者/目录详情；进入 `/next/layout`，对另一份预置合成双语 EPUB 点击排版导出；实际调用生产 `/api/outputs/layout`，确认 API 发布结果可下载、源文件 SHA-256 前后不变，且没有任何翻译/模型写请求或对外网络请求。导出端的生产 `validate_epub` 在发布前执行。测试不启动或伪造翻译，不等同真实书籍/模型验收。
- 验收期间发现排版按钮模板写成 `@click="void exportLayout"`（只读取函数引用），导致点击不发送请求；修为 `@click="void exportLayout()"`，Playwright 现已真实覆盖该按钮。
- 新增 PDF 浏览器流：测试宿主额外挂载生产 `/api/doc/*` 路由，把 `MOL_DOC_DIR` 和任务配置目录重定向到本次 `/tmp` 根；PyMuPDF 生成一页文本 PDF。浏览器上传并请求真实分析，UI 选择 `text` profile、`legacy` parser、关闭 OCR，启动生产文档处理子进程；处理结束后进入逐页校正页，渲染源页图，编辑并保存文本。测试核对源 PDF 与 `doc_job_config.json` 均位于临时根，再读取 `/api/doc/blocks` 核对修订已落库；随后从校正页触发生产 `/api/doc/build`，等待建书完成并成功下载 EPUB。浏览器没有外部网络或模型 API 请求。文档页与逐页校正页均在 390×844、768×1024、1366×768、1920×1080 检查无横向溢出。
- 新增真实本地 OCR 流：将仓库合成扫描 PDF 复制进本次 `/tmp` 根；只有 RapidOCR 包及三份本地 ONNX 权重文件全部存在时才运行，否则跳过，绝不为了 E2E 下载模型。浏览器选择 `scan` profile 和 `rapidocr`，启动生产文档处理子进程；验证页面状态记录 `ocr_state=done`、`ocr_engine=rapidocr`，OCR 原文识别出“雾中来信”“测试作者著”且置信度均高于 0.9，并在人工校正页显示。流程使用本地权重、不调用翻译模型 API；它验证的是合成扫描件，不代表真实用户扫描 PDF 的 OCR 质量。
- 测试宿主退出时通过 FastAPI lifespan 停止仍在运行的临时文档子进程；`e2e/run.mjs` 在 Playwright CLI 完全退出后清理整棵临时根。
- 本轮最终回归（2026-12-06）：`npm run test:e2e` **8 passed (20.5s)**，其中排版阅读器从目录切到第二章并检查两屏的译文隔离、本地 PNG 解码、表格和脚注；排版预设在真实页面中完成创建、编辑、刷新恢复与删除，且原始默认保持只读；调度页面经真实 API 保存跨午夜时间窗与排序队列、重建调度器并验证文件和页面均恢复。`npm run typecheck:e2e`、E2E 宿主 `py_compile` 通过。前端 `npm test -- --run` **11 files / 67 passed**，`npm run typecheck` 通过。全仓 `timeout 240 .venv/bin/python -m pytest -q -rs` 最新复跑 **1254 passed / 13 skipped / 0 failed / 212 warnings in 115.23s**；跳过项来自未安装的 Tesseract、缺失的可选测试书籍和未配置的云端 API keys。本轮测试不调用在线翻译服务。
- 实际结果：2026-12-06 `npm run test:e2e` **3 passed (17.2s)**，包含 EPUB 书库/零重译排版导出、文本 PDF 浏览器校正/重建/下载、RapidOCR 扫描件流程及文本 PDF 页面四种响应式视口检查；同命令 Vite 生产构建通过。`npm test` **11 files / 67 passed**；`npm run typecheck` 与 `npm run typecheck:e2e` 通过；`tests/test_layout_export.py` **22 passed / 28 warnings**；`tests/test_webui_settings_diagnostics.py tests/test_webui_profiles.py` **60 passed / 10 warnings**；e2e runner `py_compile` 和 `git diff --check` 通过。`npm audit --omit=dev --json` 报告生产依赖 **0 项漏洞**；完整安装审计提示开发依赖树有 11 项（8 moderate、3 critical），本次未升级既有依赖。
- 完整生产应用启动烟测（2026-12-06）：使用仓库 `.venv` 启动实际 `webui.server:app`，仅监听 `127.0.0.1:28723`；书库、runs、日志、配置、本地模型、模型缓存和 PDF 文档目录重定向到临时 `/tmp/mollibrary-prod-startup-*`，内存中禁用调度执行以避免触发翻译任务。FastAPI startup 的过期任务恢复、调度循环和文档恢复钩子均完成，shutdown 正常停止任务管理器并退出。`/next/`、`/next/library`、`/api/info`、`/api/task/status`、`/api/local-model/health`、`/api/system/metrics`、`/api/doc/info` 均 HTTP 200，返回状态为 idle / 未配置模型符合隔离数据。随后本机 Chrome 对 Dashboard、Library、Translation、Model Center、Schedule、Layout、Monitor、Documents、Settings 共 9 个 SPA 路由逐页加载，全部 HTTP 200、Vue 根节点已挂载、无页面级 JavaScript 异常；期间前端实际读取的静态资源和只读 API 也均 HTTP 200。进程退出后 `/tmp` 根已删除。该项补上了此前“常驻服务重载”之外的生产应用真实启动及全页路由 smoke；它使用隔离数据，不代表真实用户配置或常驻 8723 服务验收。
- 2026-12-06 EPUBCheck 生产应用浏览器验收：以临时 Temurin JRE 17 + EPUBCheck 5.4.0 环境启动完整 `webui.server:app`，配置数据目录全在 `/tmp`。设置页真实显示 `Available 5.4.0`，`/api/info` 返回 `available=true, source=jar`；布局页选取合成双语 EPUB 后经真实 UI 调用生产 `POST /api/outputs/layout`，返回 `checked=true, ok=true, version=5.4.0`，并通过 `/api/download` 下载 2,739 字节成品。源 SHA-256 保持 `44b79d1940c1972460c2def33c81b23b25c0bcbbe70d5b6233a627e3f5dac275`；Chrome 没有页面异常或外部请求。临时服务已正常 shutdown；只验证合成 EPUB 与临时运行环境，不代表常驻部署、真实双语书籍或 Kindle 验收。
- Dashboard 响应式缺陷修复（2026-12-06）：在完整生产应用首次跑 9 个页面 × 4 视口 × 4 语言/主题组合时发现 Dashboard 的 390×844 溢出，英文宽 452px、中文宽 401px。DOM 显示顶部 3 个快捷操作的 flex 行不换行；含长文件名的近期成品使单列卡片 grid 隐式 auto track 扩至 385px，而内容区只有 358px。`DashboardView.vue` 为快捷操作容器增加 `flex-wrap`，并将卡片网格基础列设为 `grid-cols-1`（Tailwind 的 `minmax(0,1fr)`），保留平板/桌面既有列数。E2E 新增长文件名合成夹具，覆盖四种代表视口、英文/简中、浅色/深色。`npm run test:e2e` **4 passed (17.4s)**，包含生产构建；`npm run typecheck`、`npm run typecheck:e2e` 均通过。完整生产应用 Chrome 矩阵复跑 **144/144**，9 个页面全部无横向溢出、偏好状态正确、0 页面异常。该回归的默认沙箱运行因本地回环连接 EPERM 未启动，按既有授权在沙箱外重跑通过。
- 9 路由响应式矩阵进入 E2E 回归（2026-12-06）：`e2e/ui-flow.spec.ts` 新增用例，对 Dashboard、Library、Translation Studio、Model Hub、Schedule/Queue、Layout Studio、Monitor、Documents、Settings 共 9 条主路由，在 390×844、768×1024、1366×768、1920×1080 × 简中/英文 × 浅色/深色的全部 144 个组合中断言 h2 页面标题可见、`html lang`/主题类正确、`document.documentElement.scrollWidth <= window.innerWidth`，并收集 `pageerror`（须为空）；溢出失败时报出路由/视口/语言/主题和实际宽度。每个页面加载后固定 300ms 稳定等待，让首轮 API 数据渲染后再进入视口循环。`e2e/server.py` 补挂载只读生产端点（`/api/languages`、`/api/task/status|logs|stream`、`/api/server/logs`、system_monitor 路由的 `/api/system/metrics` 与 `/api/local-model/logs`）并新增 `BBM_LLM_CACHE` 指向临时根，监控页真实采样本地数据，不触碰仓库 `.llm-cache`。
- Documents 日志溢出修复（2026-12-06）：该矩阵在完整套件中（PDF 用例先行留下日志与文档数据）暴露真实缺陷——`/next/documents` 390×844 横向溢出 182px（scrollWidth 572）。根因：任务日志 `<pre>` 用 `whitespace-pre-wrap break-words`，而 `overflow-wrap: break-word` 不缩减元素的 intrinsic min-content，日志中的长 token（如 `doc_id=<hex>`、绝对路径）把整条 min-content 链撑到 572px，`overflow-auto` 因此永不生效。修为 Tailwind v4 的 `wrap-anywhere`（`overflow-wrap: anywhere`，参与 min-content 计算），并统一修复同缺陷类实例：翻译工作台任务日志行、逐页校正原文段、调度事件行、模型中心本地安装/校验错误文本、文档卡片标题。单页诊断脚本复验溢出归零后删除。
- 本轮验证（2026-12-06）：Codex 独立复跑 `npm run test:e2e` **9 passed (37.9s)**（含 Vite 生产构建，矩阵用例 144/144 通过、无页面异常）；`npm run typecheck`、`npm run typecheck:e2e` 通过；完整 Vitest **11 个文件 / 67 项通过**；`py_compile` 与 `git diff --check` 通过。改动未提交。该矩阵使用隔离合成数据，不代表真实书籍、真实任务日志或常驻服务验收。
- 中英文 README 已补充 UI 2.0 的 Playwright / 类型检查运行方式、系统 Chrome 与合成测试的范围。真实翻译、真实用户书籍/PDF、常驻服务重载、真实扫描 PDF 的 OCR 质量和 Kindle 实机仍待验收；EPUBCheck 生产集成路径已用真实工具与合成 EPUB 通过，但常驻部署配置及真实书籍检查仍待验收。

## 2026-12-06 隔离本地 E2E 验证（进程内 ASGI，合成数据）

- 运行方式：进程内 FastAPI TestClient，`BOOKS_DIR`/`RUNS_DIR`/`CONFIG_PATH`/`LOG_DIR`/`MOL_DOC_DIR` 全部重定向到唯一 `/tmp` 目录。本次 TestClient 正常启动并持续响应，此前记录的 `TestClient.__enter__` 挂起未复现。全部测试数据与产物留在 `/tmp`；本次 E2E 未改动任何仓库源码文件。
- 书库流程（Phase 2，API 层）：`GET /api/info` 如实返回各临时路径；`GET /next/library` 返回已构建 SPA index；合成 EPUB 经 `/api/books/upload` 上传、`/api/books` 列出、`/api/books/toc` 解析目录，`/api/books/read` 返回原文/译文块；`GET /api/config` 对临时配置成功。
- 排版导出（Phase 4.3/4.4，API 层）：合成双语 EPUB 携带 Noto Sans CJK SC 与 Noto Serif CJK SC 嵌入走 `POST /api/outputs/layout` 成功且内部校验通过；导出内两份 TTC 与前端内置资源逐字节一致，字体总负载 45,771,676 字节；CSS collection 字体引用与译文在前的 DOM 顺序核对无误；源文件 SHA-256 前后一致。**该次** API 检查时 EPUBCheck 未运行（当时本机无 Java），API 如实返回 `java_missing`；后续同日临时安装官方 JRE/EPUBCheck 后的真实运行结果见 Phase 4 外部校验补验记录。
- PDF 全任务流（Phase 5.2，API 层）：一页纯文本合成 PDF（1,129 字节）经 `/api/doc/upload` 上传并分析为 1 个文本页，在临时文档库以 OCR 关、LLM 校对关、mode=review、text profile、legacy parser 处理，任务到达 `awaiting_review`；`PUT /api/doc/correction` 应用人工修订后，`POST /api/doc/build` 产出 24,013 字节 EPUB，修订内容出现在成书章节中。
- 边界（如实记录）：以上均为合成数据的进程内 ASGI/API 检查，不是浏览器驱动的前端交互，也不涉及真实书籍、真实模型翻译、Kindle 或 Java/EPUBCheck 实跑。本机 Tesseract、Java、epubcheck 缺失，Calibre 与本地 RapidOCR 权重已安装；此前这组 API 检查没有实际跑 OCR。既有阻塞项不因合成数据结果关闭。
- 浏览器驱动 UI 验收（同日第二轮，真实 HTTP 服务，合成数据）：以仓库 `.venv` 启动隔离后端 `127.0.0.1:18739`，测试数据位于 `/tmp/mollibrary-browser-e2e-20261206-02`。合成 `synthetic-ui.epub` 经 `/next/library` 浏览器 UI 实际上传，书库显示上传完成；详情页确认标题 Browser E2E Sample、作者 Local Fixture、语言 en、2 章/1 段；翻译工作台如实提示未配置云端密钥，因此未启动翻译。
- 设置页浏览器验收：导出 JSON 后从 UI 回导成功，提示原有凭据保持不变；导出文件经检查无非空密钥/令牌/密码字段。深色主题与 English/简体中文切换经刷新仍保存，最后恢复浅色主题与简体中文。缓存显示 0 B 且清理按钮禁用；目录打开按钮因无 `DISPLAY`/`WAYLAND_DISPLAY` 而禁用。
- 监控页浏览器验收：CPU/内存/磁盘采样实时显示，GPU 设备识别为 Radeon RX 580，任务 idle；日志下载成功。
- PDF 页浏览器路径未完成（历史记录）：第一次临时服务使用 Conda Python，误报文档依赖不可用；改用仓库 `.venv` 后直接 `GET /api/doc/info` 确认 PyMuPDF、RapidOCR、Calibre 可用，但随后 CUA 浏览器控制连续超时，未上传或分析 PDF。该次中断后，Phase 6 Playwright 已另行完成合成文本 PDF 的浏览器上传、分析、文档处理、人工逐页修订、重建和下载，并用合成扫描样本通过本地 RapidOCR；真实用户 PDF/OCR 质量仍待验收。
- 收尾与状态检查：隔离进程已停止，`/tmp` 测试目录已清理；`git diff --check` 通过，本轮浏览器 E2E 未修改仓库源码，所有改动仍未提交。本轮未涉及真实模型翻译、真实书籍、OCR、Kindle 或 Java/EPUBCheck，相关待验收项维持不变。

## 2026-12-06 真实本地模型 CLI 验收（合成 EPUB，hymt2-local）

- 运行方式：直接使用 `make_book.py`（`--api_base http://127.0.0.1:8724/v1`、`--ollama_model hymt2-local`、`--translation-profile hymt_fast`，语言对 zh-hans/en）；模型服务即本机 127.0.0.1:8724 的本地模型，与同日简中字形提示层修复的实机验证为同一服务。样本仅为 `/tmp` 合成 EPUB，未使用私有书籍。
- 试译（①）：`synthetic-local.epub` 以 `--test --test_num 1` 真实返回译文「老车站处，一盏绿色灯标出了地图的北部边缘。」，产出 `synthetic-local_trial_bilingual.epub`（2,654 字节）。
- 正式翻译（②）：同一合成 EPUB 的 2 段全部译出，产出 `synthetic-local_bilingual.epub`，两条译文分别为「老车站处，一盏绿色灯牌标出了地图的北边边缘。」与「米拉展开地图，找到了一条回家的路。」；CLI `validate_epub` PASS（docs=2, ids=1, internal_links=1, errors=0, warnings=0），源文件 SHA-256 `e02042b44bba7b29e273c456f0e322961a8a415de9b66021dd499bbc7c4c26bf` 前后不变。
- 暂停续传（③）：`synthetic-pause.epub` 含 32 个独特段落；经 PTY Ctrl-C 在 18/32 处中断，CLI 退出码 0 并保存 V2 检查点（schema 2、18 条记录、含配置指纹）；随后以新 CLI 进程 `--resume` 从 18/32 续译剩余 14 段，最终产物含 32 条原文 + 32 条译文，`validate_epub` PASS，源文件 SHA-256 `6d3c2c3d2d44d1e436cd18d29e466ff44effdd196d6fe05b77cd0b1651db5c61` 不变。该验证是命令行新进程恢复检查点，**不涉及 WebUI 服务进程重启后的任务恢复**；后者已于同日在隔离 WebUI 服务上另行验证（见下文同日小节）。
- 全量测试（④）：Codex 在本机可响应环境独立运行 `.venv/bin/python -m pytest -q -rs` → **1272 passed / 13 skipped / 0 failed / 212 warnings in 133.97s**；沙箱内同一全量运行停在 5% 后被终止，不计测试结果。
- 单句模式（⑤）：`/tmp/mollibrary-phase3-local-24z10vo_/synthetic-single-sentence.epub` 仅含一个原始 `<p>`（内容 “When the bell rang, Mira opened the map. Then she walked toward the river.”），经 `make_book.py --model chatgptapi --api_base http://127.0.0.1:8724/v1 --ollama_model hymt2-local --translation-profile hymt_fast --language zh-hans --source_language en --single-sentence` 执行成功，CLI 报告 “Total translated: 2”，两个分句分别实际译为「铃声响起时，米拉打开了地图。」与「然后她向河流方向走去。」；输出 `/tmp/mollibrary-phase3-local-24z10vo_/synthetic-single-sentence_bilingual.epub` 通过 `validate_epub`，原文在成品中按两个句子节点分别对齐，源 SHA-256 `d5df2ca2d233bb96376853b3f09cc383559023c8b5828ed9c6b05afdf4716a79` 前后不变。该验证为 CLI 层合成样例，未涉及 WebUI 单句任务或真实用户书籍。
- 边界（如实记录）：本次关闭的是 CLI 层真实本地模型的试译/正式翻译/暂停续传缺口，单句分段模式也已按⑤以合成单段 EPUB 完成真实本地模型实测；WebUI 单句任务已于 2026-12-07 在隔离服务浏览器完成（见 2026-12-07 小节）；真实用户书籍（含其上的单句模式）与 Kindle 实机验收仍待；Project Gutenberg #11 的真实双语阅读器已于 2026-12-07 完成实测，WebUI 服务进程重启后任务恢复已于同日在隔离 WebUI 服务上完成（见下文小节）。

## 2026-12-06 WebUI 隔离服务真实重启后续译验收（合成 EPUB，HTTP API + 本地真实模型）

- 运行方式：在 `/tmp/mollibrary-phase3-local-24z10vo_/webui-isolated` 启动隔离 Mollibrary WebUI 服务（127.0.0.1:41253），`BBM_ACTIVE_LOCAL_MODEL` 指向本机 127.0.0.1:8724/v1 的 hymt2-local，与同日 CLI 验收为同一本地模型服务。任务经真实 HTTP API 启动与控制；样本为 `/tmp` 合成 EPUB（32 段，与同日 CLI 暂停续传③为同一样本，源 SHA-256 `6d3c2c3d2d44d1e436cd18d29e466ff44effdd196d6fe05b77cd0b1651db5c61`），未使用私有书籍。
- 首次任务与中断：经 `/api/task/start` 启动 32 段合成 EPUB 翻译任务，进行到 6/32 时调用 `/api/task/stop`；CLI 保存 schema v2 检查点（有效，count=6），任务退出码 0。
- server 进程真实重启后续译：完全关闭并重新启动 WebUI server 进程，再经 `/api/task/start` 启动同一任务；API 返回 `resume_used=true`、`done=6`、`total=32`，CLI 日志明确记录 “Resuming from paragraph 6/32”。本地模型将剩余段落译至 32/32，最终 API 状态 completed、`exit_code=0`、`error_summary=null`，CLI 报告 Total failures=0。
- 产物核验：源 EPUB SHA-256 任务前后均为上述值、未被改动；产物 `webui-resume_bilingual.epub` 经 `validate_epub(source_epub_path=...)` 通过（docs=2、ids=1、internal_links=1、errors=0、warnings=0）。独立结构检查确认源文 32 段与输出 `bilingual-source` 32 节点逐一相同，`bilingual-translation` 共 32 个且全部非空。
- 边界（如实记录）：本项关闭此前 “WebUI 服务进程重启后任务恢复” 的待验收缺口。验收方式是隔离 WebUI 服务上的 HTTP API + 本地真实模型任务，并确实重启了 WebUI server 进程；不是浏览器驱动的工作台 UI 操作，也不涉及常驻 127.0.0.1:8723 服务（常驻服务全程未动，其新增 API 重载复验仍待）。测试数据全为 `/tmp` 合成 EPUB，不代表真实用户书籍。任务为默认分段模式；WebUI 单句任务已于 2026-12-07 在隔离服务浏览器完成（见 2026-12-07 小节），真实用户书籍（含其上的单句模式）与 Kindle 实机验收仍待；Project Gutenberg #11 的真实双语阅读器已于 2026-12-07 完成实测；定时窗口内真实模型任务已于同日在隔离服务按真实时钟完成触发验收（见底部 2026-12-07 小节），窗口结束时正在运行任务的安全暂停/检查点保存也已于同日在跨午夜真实时钟窗口验证（见底部同日小节），次日窗口自动续跑仍待。隔离服务验证后已停止。

## 2026-12-06 Model Hub 页面真实浏览器验收（隔离服务 + 本机 hymt2-local，非云端供应商）

- 运行方式：在 `/tmp/mollibrary-phase3-local-24z10vo_/webui-model-hub` 启动隔离 WebUI 服务，浏览器打开 `/next/models`；模型端点为本机 `127.0.0.1:8724/v1` 的 hymt2-local，与同日 CLI 验收为同一本地模型服务。全程为真实浏览器交互，测试数据仅写入该隔离 `/tmp` 环境，未使用真实用户数据。
- 本地页：初次加载后切到“本地”，页面健康检查显示 ok、model hymt2-local、`http://127.0.0.1:8724/v1`；本地设备列表显示 AMD Radeon RX 580 2048SP (RADV POLARIS10)，模式自动选择 GPU。全程未点击“安装/启动”，也未点击“停止托管服务”。
- 云端表单走 loopback：切回“云端”，API Base 填同一端点 `http://127.0.0.1:8724/v1`、模型名 hymt2-local、无 API Key；页面“获取模型列表”成功返回 1 个模型，“短译文验证”成功，连接验证通过，样例输出「今天天气很好」。
- 保存与持久化：点击“保存设置”后重新加载页面，API Base 与模型名仍保留；经隔离目录内 `config.json` / `cloud_profiles.json` 核验上述字段仅写入该 `/tmp` 环境、API Key 为空。临时 WebUI 已关闭。
- 边界（如实记录）：本项是 Model Hub 页面的真实浏览器交互 + 本地真实模型端点的页面级联验收，不是云端供应商验收——没有真实 API Key、外网模型请求或真实用户数据；不得据此宣称真实云端供应商已验收。未启动“安装/启动”或“停止托管服务”，本地模型下载/配置安装流程、被 Mollibrary 托管的服务启停和真实 GPU offload 尚未验证。常驻 127.0.0.1:8723 服务全程未动；真实用户书籍、PDF、Kindle 实机等既有待验收项维持不变。

## 2026-12-07 本地模型托管启停与 GPU offload 验收（隔离 WebUI 浏览器，非云端/真实书籍）

- 前置修复（Codex 审查 GLM 的 runtime 日志改造后修正）：日志改为二进制逐行写，单条日志同样遵守精确 8 MiB 落盘硬上限；多线程进程中以 POSIX `restore_signals=False` 取代 `preexec_fn`；slot 请求日志优先丢弃，避免提示词含 vulkan/error/failed 等词的行被错误关键字过滤器误留。GPU 日志默认 verbosity=4，保留 `using device`/`offloaded` 证据行；证据重扫有界。
- 误判说明（如实记录）：此前 verbosity=3 不输出 GPU 验收行，导致托管启动曾被误判失败；本次修复后全流程通过。
- 独立验证：`pytest -q tests/test_runtime_power.py -k "log_drain or verify_offload or default_verbosity or start_record_uses_v2_identity_fields"` → **9 passed**；相关 Python `py_compile` 与 `git diff --check` 通过。
- 运行方式：在 `/tmp` 隔离 WebUI 服务（127.0.0.1:41253）浏览器打开 Model Hub，以已校验的官方 b12812 Vulkan 运行时与 Hy-MT2 权重启动被 Mollibrary 托管的本地服务；不是从零下载安装。
- 启动验收：自动选择 AMD Radeon RX 580 2048SP (RADV POLARIS10)；日志确认 offloaded 16/33；契约 `test_ok=true`；UI 显示本地健康 ok；短试译真实返回「今天天气很好。一项本地模型测试。」。
- 停止验收：从 UI 停止托管服务后 `pid.json` 消失且 8734 端口无监听。
- 收尾与边界（如实记录）：临时 WebUI 41253 已关闭；本机常驻 8723/8724 服务全程未触碰且仍在运行。本次关闭 Phase 5.5 “被托管服务启停与真实 GPU offload 未验证”的缺口，但不涉及真实云端供应商、真实用户书籍/PDF 或 Kindle，从零模型下载/配置安装流程仍待验收；既有待验收项维持不变。改动保留在工作区，未提交。

## 2026-12-07 WebUI 单句任务浏览器验收与 SSE 优雅退出修复（隔离服务，非云端/真实书籍）

- 单句任务浏览器验收：在隔离 WebUI 服务上以浏览器 + 本机 127.0.0.1:8724 的 hymt2-local（与 2026-12-06 CLI/Model Hub 验收同一本地模型服务）真实运行合成单句 EPUB 的单句模式翻译任务；两句分别独立送翻，UI 显示 1/1 完成、2 段无失败，最终 EPUB 通过 `validate_epub` 且源文件 SHA 不变。样本为 `/tmp` 合成 EPUB；真实用户书籍上的单句验收仍待。
- SSE 阻塞退出修复：隔离实测发现浏览器挂住 `/api/task/stream` 长驻 SSE（无事件时每 15s 发 keepalive）时，uvicorn 默认 graceful shutdown 会无限等待该连接关闭，SIGINT 后 server 进程永不退出（当时只能 SIGKILL）。修复为 `webui/server.py` 的 `uvicorn.run(timeout_graceful_shutdown=5)`：Uvicorn 0.55 在超时取消请求任务后仍执行 lifespan shutdown，因此服务关闭时任务管理器停止翻译子进程并保存检查点的既有流程保留不变。
- 新增 `tests/test_webui_shutdown_sse.py`：子进程为真实 `python webui/server.py`，全部 `BBM_WEBUI_*` 状态路径（books/runs/config/schedule/logs）重定向进临时目录，绝不触碰仓库真实 config/runs/schedule/logs；保持 SSE 连接打开后对子进程发送 SIGINT（等价 Ctrl-C），等待退出带硬性 deadline，超时 SIGKILL 兜底并判失败（仓库无 pytest-timeout，测试必须自保）。
- Codex 独立验证：`env -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY -u http_proxy -u https_proxy -u all_proxy timeout 90 .venv/bin/python -m pytest -q tests/test_webui_shutdown_sse.py tests/test_webui_server_endpoints.py` → **27 passed / 9 warnings in 8.34s**。
- 沙箱复跑说明（如实记录）：第一次在沙箱内运行该组合，输出一个失败标记且撞满 90 秒超时；清代理环境变量后在沙箱外复跑通过。第一次失败的具体根因未查明，不做猜测。
- 收尾与边界（如实记录）：临时服务和临时浏览器已关闭；常驻 127.0.0.1:8723/8724 服务全程未触碰。真实书籍、Kindle 实机、真实云端供应商连接与从零模型下载/配置安装等待验收状态维持不变。改动保留在工作区，未提交。

## 2026-12-07 定时队列真实时钟触发验收（隔离服务，合成 EPUB，本地模型）

- 运行方式：Asia/Shanghai（CST, UTC+08:00）真实墙钟驱动。在 `/tmp/bbm_schedval_1207/` 启动隔离 WebUI 服务（127.0.0.1:8731，books/config/runs/logs/schedule 全部重定向到该 `/tmp` 根），2026-12-07 01:05:44 服务与调度器启动；01:06:04 经生产 `PUT /api/schedule` 写入启用计划：运行窗口 01:07–01:18、队列 1 项（合成 EPUB `schedval_en.epub`，本机 hymt2-local、`hymt_fast` profile、en→zh-hans）。全程无任何手动 `POST /api/task/start`（隔离服务日志核对为 0 次）。
- 真实时钟触发：调度器于 01:07:14 自行进入运行窗口并自动启动队列任务——run_id `r20261207-010714-schedval_en`、`started_by_scheduler=true`；run 记录 started_at 01:07:14、finished_at 01:07:18，完成 2/2、exit 0、`error_summary=null`，随后计划状态 `completed=true`、`queue_states=["completed"]`（15 秒轮询于 01:07:33 采到 completed）。调度事件序列：01:05:44 调度器已启动 → 01:06:04 计划已更新：启用 01:07 → 01:18 → 01:07:14 进入运行窗口，自动启动任务 → 01:07:18 计划队列已完成。
- 产物与独立核验：输出 `/tmp/bbm_schedval_1207/books/schedval_en_bilingual.epub`（2,413 字节）；Codex 独立运行生产 `validate_epub` → `ok=True`、1 文档、0 issues；独立解析输出确认 `bilingual-source` 与 `bilingual-translation` 节点各 2 个，两条中文译文均非空且含 CJK；源 EPUB SHA-256 任务前后一致（`53e70209c81671becfe21970c7ddb5245f29559f036933b5679561acba503729`）。
- 证据留档：PUT 请求/响应、轮询记录、最终计划/任务状态与独立校验结果在 `/tmp/bbm_schedval_1207/evidence/`；原始任务日志在同目录 `runs/r20261207-010714-schedval_en/task.log`，服务日志在 `logs/server.log`。
- 边界（如实记录）：本项关闭“计划按真实时钟触发本地模型队列任务”的缺口——调度器在无人工启动的情况下按真实时钟进入窗口并跑完本地模型任务。但它不覆盖：实际等待跨午夜或窗口结束时正在运行任务的安全暂停续传（任务在窗口内 4 秒完成，`auto_resume=true` 的窗口结束暂停路径未触发；`tests/test_webui_scheduler.py` 等既有边界测试不等同实时时段验收；窗口结束安全暂停路径已于同日稍后在跨午夜真实时钟窗口补验，见下方「2026-12-07 跨午夜窗口结束时运行任务安全暂停验收」小节）；也不涉及常驻 127.0.0.1:8723/8724（全程未触碰）、真实用户书籍与真实云端供应商。隔离服务验证后已停止并清理，无仓库改动。
- 常驻部署复验待处理（勿与上述隔离服务测试混淆）：常驻 WebUI（127.0.0.1:8723）本次仍未重启，其 `/api/info` 仍缺 `epubcheck`/`locations` 字段（2026-12-06 只读探测结论维持）；本轮不重启的原因是该常驻服务以 `KillMode=control-group` 托管，重启会连同本机本地模型服务一并终止，为不中断本地模型留待用户安排。同日稍后的只读复验已确认重启阻塞的具体证据与部署 `/next/` 旧包现状，详见下方「2026-12-07 常驻部署只读复验」小节。

## 2026-12-07 常驻部署只读复验（历史结论；已由稍后部署恢复更新）

- 只读边界（如实记录）：本轮对常驻 127.0.0.1:8723/8724 全程只读，未重启服务、未写入任何备份或用户模型文件；同日隔离服务的定时触发与 SSE 退出测试结果不与本次常驻部署验收混淆。
- 后续执行环境可达性复核（2026-12-07 午间，用户已明确批准访问本机端口）：对 127.0.0.1:8723（`/api/info`、任务与计划状态）、8724（`/health`）以及 5174（`/next/layout`）的只读请求均返回 connection refused；`ss -ltnp` 未显示这些端口的监听。`systemctl --user` 因当前环境没有 user bus 返回 `No medium found`。这描述的是本轮 CLI/浏览器执行环境，不能据此推断先前桌面会话观测到的服务当时状态；本轮未启动、停止或重启服务。
- 服务与任务状态：systemd 用户服务 active，MainPID 75272，ExecStart 为当前仓库 `webui/start_webui.sh --wait-port`，`KillMode=control-group`，start_time 2026-12-01 08:39 CST（UTC+8）；`GET /api/task/status` 返回 idle，`/api/schedule` 返回 enabled=false、has_task=false。
- API 现状（直读 127.0.0.1:8723）：`/api/info` 返回 JSON 但仍无 `epubcheck`/`locations`（旧进程未重载新代码，维持 2026-12-06 探测结论）；`/api/doc/info` 返回 JSON 200；`/api/system/metrics`、`/api/local-model/health`、`/api/local-model/logs`、`/api/local-model/setup/status`、`/api/cloud-profiles` 均 HTTP 200 但返回 text/html 的 SPA index（旧包不含这些新路由，命中 SPA 回退），即新 API 在常驻部署尚未生效。
- Codex CUA 浏览器核对真实部署 `/next/`：实际旧哈希路由只有书库、翻译任务、定时计划、模型设置、文档处理 5 项；模型设置页显示 hymt2-local 在 `http://127.0.0.1:8724/v1` 运行；文档页加载 PyMuPDF/RapidOCR/Tesseract/Calibre 等能力。按当前 source router 的 history 路由依次打开 `/next/library`、`/next/translate`、`/next/models`、`/next/schedule`、`/next/layout`、`/next/monitor`、`/next/documents`、`/next/settings`，返回均落到书库旧页，唯 `/next/monitor` 没有页面标题——当前部署 app 为旧包，不等于近期隔离测试通过的新路由，上述旧路由表现不得记为新前端通过。
- 重启阻塞的只读证据：`KillMode=control-group` 重启会终止 llama-server；活服务 `/proc` executable 指向另一份本地备份中的 llama-server；当前工作树的 `webui/local_model.json`、`webui/.llm-cache/pid.json`、模型 GGUF 与 runtime 文件均不存在，备份配置虽存在但其 runtime 路径指向当前工作树下不存在的文件——重启后无法按现有配置重新拉起本地模型。
- 结论与恢复路径（如实记录）：不重启服务、不写入备份或用户模型文件；常驻部署复验（新 API 生效确认与 `/next/` 新路由浏览器验收）仍待恢复可重载的本地模型运行时和配置，由用户安排维护窗口或先恢复模型状态后再进行。真实书籍/Kindle/云供应商等既有待验收项维持不变。
- 后续状态（同日稍后）：此前重启阻塞所依据的模型文件缺失已解除；按 Linux 部署入口下载 Hy-MT2-1.8B 并从当前工作树启动后，新版 UI 与本地模型 API 已恢复。历史只读结论保留作时间点记录，当前运行状态以紧随其后的 Linux 部署小节为准。
- 成本边界（如实记录）：本轮只读部署检查未调用任何模型；随后本次进度文档 GLM 调用后经结构化账单确认为 **$1.669793**（仅文档更新），累计已知 GLM 成本由 **$68.642644** 更新为 **$70.312437**（见底部账本）。

## 2026-12-07 跨午夜窗口结束时运行任务安全暂停验收（隔离服务，合成 EPUB，本地模型）

- 运行方式：Asia/Shanghai（CST, UTC+08:00）真实墙钟驱动。独立隔离 WebUI 服务运行于 `/tmp/bbm_midnight_stop_1207/`（127.0.0.1:56033），2026-12-07 01:36:51 服务与调度器启动；01:37:05 经生产 `PUT /api/schedule` 写入启用计划：运行窗口为 2026-12-06 23:00–2026-12-07 01:41、`auto_resume=true`、队列 1 项（4000 段合成 EPUB，本机 127.0.0.1:8724 hymt2-local、`hymt_fast` profile、en→zh-hans）。全程无任何手动 `POST /api/task/start`。
- 跨日窗口识别与窗口结束安全暂停：调度器 01:37:06 自动识别 window_day=2026-12-06 并启动队列任务；任务在窗口内真实运行至 01:41:07 窗口结束，由调度器发起暂停，SIGINT 后 CLI 进程退出码 0。任务状态回到 idle；run 记录 status=stopped、started_by_scheduler=true、无 error/cause。
- 检查点与产物核验：V2 检查点独立 inspect status=ok、schema=2、186 段，`load_checkpoint=186`，对应进度 186/4000；task.log 含 Progress saved 与“已停止并保存 186 段”记录，无失败或 traceback。源 EPUB SHA-256 `952b06759a0ab076925c7dd7a8f8cf2713711291ded121f3748cd8468d9ffa10` 前后不变。计划 `completed=false`、队列仍为 current，无正式双语输出，仅临时中间 EPUB。隔离 WebUI 于 01:42:21 关闭，端口与进程均已退出。
- 证据留档：关键证据在 `/tmp/bbm_midnight_stop_1207/evidence/`，任务日志在该 `/tmp` 根下 `runs/logs/`。
- 边界（如实记录）：本项只关闭“窗口结束时正在运行任务的安全暂停/检查点保存”待验项——验证的是已跨日窗口的凌晨尾段结束与调度器安全暂停；未实时观察 23:xx→00:xx 翻转，也未在下一日的下一窗口验证自动续跑，“次日自动恢复”待验项仍开放。数据为合成书，不代表真实用户书籍/PDF、Kindle 或真实云端供应商；常驻 127.0.0.1:8723/8724 服务与本项无关，全程未参与，也未涉及任何服务重启。无仓库改动，未提交或推送。

## 2026-12-07 指定星期与多每日窗口调度实现（离线与隔离 E2E 测试通过；同日多窗口模拟端点实测通过）

- 功能范围：`webui/server.py` 的 `ScheduleManager` 与 `PUT/GET /api/schedule` 新增 `weekdays`（ISO 1=周一…7=周日，默认全周）与 `windows: [{start,end}]`（多每日窗口，至少一个）。旧 JSON/旧 API（仅 `start`/`end`）加载与保存时迁移为单一每日窗口，`start`/`end` 继续作为第一窗口对外镜像并持久化，旧客户端不受影响。跨午夜窗口归属开始日；停用计划时状态 `in_window` 恒为 false。校验拒绝无效时间、start=end、空/越界星期（HTTP 400）、空窗口，以及把每个（星期，窗口）展开到一周循环半开区间后检测的重叠——含跨天溢出与周日→周一回绕；相邻窗口（前窗结束=后窗开始）合法。
- 调度语义：`next_edge`/`status`/`tick` 按星期与全部窗口计算唯一活动窗口、下次启停时刻；窗口实例以“所属星期的开始时刻”唯一标识，每个所选窗口每次最多自动启动一次，离窗自动暂停，后续窗口依据 `auto_resume` + V2 检查点续译；队列、模型 profile/密钥解析、本地健康门禁与单窗口兼容逻辑不变。窗口标识从旧“日期”改为“日期+时刻”仅存在于内存（`attempted_window` 本就不落盘），对持久化无影响。
- 前端：`/next/schedule` 窗口卡片新增星期多选（7 个 chip、可访问的 checkbox 组）与多窗口行（增删按钮、至少保留一行、每行时长与跨午夜提示、`role=group` 的“窗口 N”分组标签），完整中英文 i18n，显示服务端时区；客户端在空星期、无效/相等时间、窗口重叠（含回绕镜像算法 `webui/frontend-next/src/lib/schedule-windows.ts`）时禁用保存并提示。新增 `weekdays`/`windows` 类型与保存/回读；Dashboard 继续显示第一窗口镜像，无需改动。
- 测试（真实运行结果）：后端 `tests/test_webui_scheduler.py` 新增 11 项（旧 JSON/API 迁移、星期与跨日归属、多窗口边界与 next_edge、周日回绕/相邻/重叠、无效星期与窗口 400、PUT→reload→GET 持久化、按窗口启动/暂停/checkpoint 续传、停用时 in_window=false），连同 `tests/test_webui_schedule_path.py`、`test_webui_translation_flow.py`、`test_webui_profiles.py`、`test_webui_server_endpoints.py` 定向 **112 passed**；全量 `pytest -q` → **1291 passed / 13 skipped / 0 failed (171.59s)**。前端新增 `tests/schedule-windows.test.ts`（重叠/回绕/时长纯函数）与 `tests/schedule-queue-view.test.ts`（加载回读、窗口增删、星期切换、保存载荷、无效表单阻断、跨午夜提示）共 26 项，完整 Vitest **13 文件 / 93 passed**；`vue-tsc` 与 E2E 两个类型检查、生产构建通过。
- Playwright E2E：既有“跨午夜窗口+队列”测试适配新分组选择器并断言 PUT 携带 `weekdays`/`windows`；新增“选择运行日、多窗口管理并经生产 API 持久化”用例——真实 `/api/schedule` 路由上填写清晨窗+跨午夜窗、验证客户端重叠阻断与相邻合法、仅保留周一/三/五、390px 无横向溢出、保存后经 GET/调度器 reload/`schedule.json` 落盘三路核对，页面刷新后表单回读两个窗口与星期状态。完整 E2E **10 passed (58.7s)**；隔离 E2E 主机的计划文件仅在 `/tmp` 测试根。
- 边界（如实记录）：上述回归证明的是代码、生产 API 和前端行为；同日多窗口真实墙钟启停及自动续传另见下节模拟端点实测。跨午夜 23:xx→00:xx 翻转与次日窗口自动恢复仍未实时验证；真实本地/云端模型、用户书籍、Kindle 与常驻 8723 服务也仍待验收。改动未提交或推送。

## 2026-12-07 多窗口真实墙钟调度暂停与自动续传验收（隔离服务，合成 EPUB，模拟模型）

- 环境与计划：Asia/Shanghai（UTC+08:00）真实墙钟。隔离 WebUI 仅监听 `127.0.0.1:56035`，OpenAI 兼容模拟端点仅监听 `127.0.0.1:56036`；书籍、配置、日志、运行目录和证据全部位于 `/tmp/bbm_multiwindow_1207/`。生产 `PUT /api/schedule` 设置周一两个窗口（12:00–12:04、12:07–12:12）、`auto_resume=true`，队列书籍为 900 段合成 EPUB `multiwindow_sample.epub`。没有手动调用任务启动 API。
- 第一窗口：调度器于 12:00:05 自动启动 `r20261207-120005-multiwindow_sample`；12:04:05 识别离窗并发送 SIGINT，任务于 12:04:06 回到 idle，退出码 0，检查点进度 235/900。
- 第二窗口：调度器于 12:07:06 自动启动新 run `r20261207-120706-multiwindow_sample`，状态报告 `resume_used=true`，从首窗检查点继续；12:12:06 再次自动暂停，12:12:11 回到 idle，退出码 0，进度 526/900，无 `error_summary` 或 `cause`。
- 结果核验与清理：独立检查 V2 检查点 `status=ok`、`schema_version=2`、`load_checkpoint=526`；源 EPUB SHA-256 `27bf4bac666db6acafe4cb8aa35caa5325f758a972d382ffd9e0bff5e6b5e79f` 前后不变；没有正式双语成品。完成后在隔离服务中停用计划，确认任务 idle，关闭服务。证据保留在 `/tmp/bbm_multiwindow_1207/evidence/`。
- 本轮独立回归：全量 pytest **1291 passed / 13 skipped / 212 warnings (147.64s)**；Vitest **13 files / 93 passed**；`npm run typecheck`、`npm run typecheck:e2e` 通过；`npm run test:e2e` 内生产构建成功，Playwright **10 passed (1.0m)**；`git -c core.whitespace=cr-at-eol diff --check` 通过。
- 限制：本机 `127.0.0.1:8724` 的只读 `/health` 与 `/v1/models` 探测返回 connection refused，因此此轮使用本地模拟端点；该结果只验证真实墙钟窗口调度、自动暂停、检查点保存与下一窗自动续传控制流，不代表翻译质量、真实模型、真实书籍或云端供应商验收。常驻 8723 服务未触碰。

## 2026-12-07 调度任务手动停止挂起修复与回归验证

- 行为修复：`/api/task/stop` 仅当停止的是调度器启动任务时，才在等待 `TASK.stop()` 之前将 `manual_stop=true` 原子保存到 `schedule.json`；检测任务归属到持久化标记之间没有 `await`，因此停止进程最长等待十几秒期间，调度器和可能重启的服务都已看见挂起意图。旧计划无该字段时默认为 false。用户手动停止后，调度器在后续所有运行窗口不自动启动或续译，重启重新加载后仍保持挂起。调度器窗口结束时直接调用 `TASK.stop()`，不设置该标记，后续窗口继续依据 `auto_resume` 与 V2 检查点恢复。手动保存 `enabled=true` 的计划或替换队列可明确清除标记；单独停用或编辑时间不会清除。
- 前端：`ScheduleStatus.manual_stop` 与后端对齐；定时计划页在 `manual_stop=true` 时显示中英文说明，告知用户如何恢复。
- 时序回归：`test_manual_stop_visible_and_persisted_during_stop` 在 `TASK.stop()` 协程让出事件循环、尚未返回时，核对内存标记和 `schedule.json` 都已为 true；该测试在临时恢复旧的“先 await stop、后写标记”实现时失败，确认能捕获竞态。
- 独立回归：基础手动停止语义修复后，`tests/test_webui_scheduler.py tests/test_webui_schedule_path.py` **47 passed / 19 warnings (1.29s)**；新增停止时序回归后，`tests/test_webui_scheduler.py tests/test_webui_shutdown_sse.py` **48 passed / 7 warnings (7.05s)**。整合工作区全量复验：`timeout 240 .venv/bin/python -m pytest -q -rs` **1300 passed / 13 skipped / 212 warnings (144.09s)**；Vitest **13 files / 94 passed**；`npm run typecheck` 与 `npm run typecheck:e2e` 通过；`npm run test:e2e` 内生产构建成功，Playwright **10 passed (47.6s)**；`git -c core.whitespace=cr-at-eol diff --check` 通过。13 项跳过项由缺少 Tesseract、可选样书或外部 API key 引起。未提交或推送。


## 2026-12-07 Linux 一键部署与 Hy-MT2 模型下载验证

- 用户明确允许下载并尝试本地模型，按 Linux 部署入口 `webui/start_webui.sh` 执行 `--local auto`。下载并校验 Hy-MT2-1.8B-Q4_K_M GGUF（1,133,080,448 字节）及 llama.cpp b12812 Vulkan runtime；本地配置写入 `webui/local_model.json`，缓存位于 `webui/.llm-cache/`。RX 580 使用 Vulkan 卸载 16/33 层，启动器内置短翻译验证通过。随后只读 `bash webui/start_webui.sh --check` 确认 `.venv` 健康可复用、模型配置已启用、模型服务健康；8724 被占用是当前模型服务在运行。
- 部署入口：Linux/macOS `webui/start_webui.sh` 与 Windows `webui\start_webui.bat` 都将参数转交给根目录 `bootstrap.py`；本次 Linux 下载与启动由 `.sh` 完成，Windows `.bat` 未在 Linux 环境执行。中英文 README 和 `webui/README.md` 均记录了两种入口及 `--local`/`--check` 用法，后续部署逻辑应继续落在共享 bootstrap 以保持一致。
- 当前部署复核：`127.0.0.1:8723/api/info` 返回 200 且包含 `epubcheck`、`locations` 新字段；`/api/doc/info` 返回组件 JSON；任务为 idle，计划 disabled、`manual_stop=false`。`127.0.0.1:8724/health` 返回 `{"status":"ok"}`，`/v1/models` 列出 `hymt2-local`。直接调用本地 OpenAI 兼容接口，`The old station is quiet.` 返回「老车站很安静。」；当前 `/next/` Dashboard 显示运行中的本地模型，浏览器实开 `/next/layout` 确认新排版工作台和字体控件已部署，控制台无 error/warn。Linux 服务保持运行，未提交或推送。
- 常驻监控实测（2026-12-07 13:58）：新版 `/next/monitor` 等待首轮加载后显示 CPU 3–7%、内存 40.4%（3.1/7.7 GB）、系统盘 96.3%（200/219 GB）、WebUI 运行约 40 分钟；GPU 显示 AMD Radeon RX 580 2048SP (RADV POLARIS10)，利用率/显存/温度按设备能力标记不可用。翻译/PDF/本地推理状态均为 idle，WebUI 服务日志可读，浏览器无 error/warn。重启模型恢复、监控日志复制/下载在常驻服务上的复验仍待做；复制/下载此前已在隔离服务验证。
- 运行配置与空间状态（只读）：`/api/config` 返回 `model_source=cloud`、未设置云端 Key、本地配置存在；因此本地服务虽健康，默认翻译来源仍是云端，本轮未更改全局来源或启动翻译任务。系统盘同一文件系统 `200/219 GB` 已用、约 `7.8 GB` 可用，`webui/.llm-cache` 约 `1.2 GB`；没有清理任何文件。
- 用户再次授权尝试模型下载后，复核发现目标 GGUF 与运行时已经完整缓存，且 8724 的 `/health`、`/v1/models` 和 WebUI `/api/local-model/health` 均返回健康；因此未重复下载，也未重启现有服务。直接向 `hymt2-local` 发送短句翻译返回「图书馆今天开放。」（HTTP 200，29 tokens）；复查 `/api/config` 仍为 `model_source=cloud`，没有更改默认来源或启动书籍任务。
- 2026-12-07 14:52 常驻复查：`/api/local-model/health` HTTP 200，健康模型为 `hymt2-local`，设备为 RX 580，当前动态 API 地址是 `127.0.0.1:41489/v1`；直查旧端口 `8724` 返回 connection refused。向动态地址发送一条不含项目源码或用户书籍的合成英文短句，HTTP 200，译文为「绿色信号标志着地图的北缘。」；模型已有缓存，未重复下载、未切换默认 `model_source=cloud`，也未启动书籍任务。
- 修复部署后发现的依赖冲突：主项目与 `requirements.txt` 现在都固定 protobuf 4.25.9，满足 ONNX Runtime `>=4.25.8` 与 Google 翻译栈 `<5` 的交集；同步更新 `requirements-pdf.txt`、README 中英文及文档依赖说明。在当前 `.venv` 安装 4.25.9 后，`pip check` 报 `No broken requirements found`，`google.generativeai`、`proto`、`onnxruntime`、`rapidocr`、`pymupdf` 均可导入。
- 新前端标题回归修复：移除桌面顶栏陈旧阶段说明，将其固定为应用名，侧栏改为简短功能提示；Playwright 页面标题断言改用精确匹配，避免 “Mollibrary” 被当成 “Library”。Vitest **13 文件 / 94 项通过**，`npm run typecheck`、`npm run typecheck:e2e` 通过；完整浏览器 E2E **10 passed (39.6s)**。构建产物已更新至 `webui/frontend-next/dist`。
- 修正后回归：全量 pytest **1302 passed / 13 skipped / 216 warnings (133.88s)**；OCR 定向套件 **27 passed / 2 skipped**（两个跳过项为 Tesseract/PyMuPDF OCR 支持缺失）；排版导出 **24 passed**，含字体路径冲突后的重排复用与切换字体子集后清理未选字体。完整 Python 回归是在 protobuf 更新后执行的。
- 2026-12-07 15:44 首次按用户要求用 `bash webui/start_webui.sh --local auto` 更新部署；确认 8723 任务 idle、计划 disabled 后仅优雅重启 WebUI，保留缓存和书库。16:03 完成最终 EPUB writer 改动后再次用同一脚本重载当前工作树；两次均复用已缓存的 Hy-MT2-1.8B 与 llama.cpp b12812，RX 580 Vulkan 卸载 16/33 层并通过内置短句实译。最终 `/api/info`、`/api/task/status`、`/api/schedule`、`/api/local-model/health` 均 HTTP 200；任务 idle、计划 disabled，模型 API 地址 `127.0.0.1:35243/v1`。CUA 浏览器连接超时后改以 Playwright 只读打开 `/next/layout`：1366×768、页面 HTTP 200、标题和排版工作台渲染正常、无横向溢出及 console/page 错误；截图 `/tmp/mollibrary-layout-deploy-20261207.png`。书库当前没有正式/试译产物，因此页面如实显示空状态。

## 2026-12-07 Model Hub 安装页端口同步修复与复验

- 常驻 Model Hub 的首轮“Install / start”点击返回 setup `succeeded`，但健康检查仍请求旧端口 `8724` 并报连接拒绝；只读核验发现 setup 已成功将 llama-server 拉起至新端口 `56779`，模型服务 `/health` 与 `/v1/models` 正常，问题来自常驻 WebUI 的 `BBM_ACTIVE_LOCAL_MODEL` 环境变量未随页面重配置更新。
- 修复 `webui/server.py` 的后台 setup：阶段成功后读取 Mollibrary 登记的健康托管服务地址并更新当前 WebUI 进程的 `BBM_ACTIVE_LOCAL_MODEL`；服务未健康或 setup 抛错时清除过期地址并标记失败，避免页面报告成功却把任务导向旧端口。`tests/test_webui_local_model_controls.py` 增加成功换端口、失败清除旧地址回归。
- 以 `bash webui/start_webui.sh` 重载常驻服务，启动器复用现有 `.venv` 与已缓存模型，在 `56779` 健康服务上启动 WebUI。重载后通过 Model Hub 再次点击安装：浏览器观察 setup `succeeded`、健康状态 true、模型列表 `hymt2-local`、RX 580 自动设备选项、0 页面异常；该次选择的新端口为 `37817`。直接调用新地址完成翻译「A quiet river winds past the old library.」→「一条安静的河流蜿蜒经过旧图书馆。」（HTTP 200，34 tokens）。期间 `/api/config` 始终为 `model_source=cloud`，翻译任务保持 idle，计划保持关闭。
- 追加重启恢复验证：经 Model Hub 停止托管模型后，`start_webui.sh` 从已保存配置自动拉起新端口服务；启动日志记录 Vulkan GPU 16/33 层卸载及真实短译文，随后常驻 API 健康检查通过。
- 定向回归 `tests/test_webui_local_model_controls.py` **18 passed / 7 warnings**；新地址健康检查与实际推理均通过。流程复用了已缓存模型/运行时，没有再次下载或清理文件。


## 2026-12-07 临时生产实例真实模型主链验收（合成 EPUB）

- 在 `/tmp/mollibrary-real-flow-79p5epw2` 启动生产 `webui.server:app`，WebUI 仅监听已批准的 `127.0.0.1:8724`，数据/配置/运行目录全部重定向到该临时根；使用当前真实 `hymt2-local` 服务 `127.0.0.1:41489`，配置 `model_source=local`，无云端 Key。本次合成书含 3 个英文段落，不含用户书籍或 PDF。
- Playwright 通过 Library 页面上传 EPUB（HTTP 200），在 Translation Studio 选择 `en→zh-hans` 与 `hymt_fast`，真实本地模型快速试译 2/2 段并产生单独的 `_bilingual_preview.epub`；原书 SHA-256 未变。试译 EPUB 的 `validate_epub(source_epub_path=原书)` 通过（docs=2、ids=1、内部链接=1、0 错误/警告），并核对了两段简体中文译文及未译的第三段原文仍在。
- Layout Studio 读取该预览成品，以“translation-first”顺序生成新版本；浏览器只发送 `POST /api/outputs/layout`，未调用 `/api/task/start`；预览源 SHA-256 前后相同，新布局 EPUB 的 `validate_epub(source_epub_path=预览)` 通过。隔离实例没有 Java，响应 `java_missing`，因此本次仅记录内部结构校验，不冒称 EPUBCheck 已运行（合成 EPUB 的 EPUBCheck 集成此前另有临时 JRE 实测记录）。
- 再由 Translation Studio 对原书正式全书翻译（`test=false`、`resume=false`），真实模型完成 3/3 段、退出码 0，生成与预览分离的标准 `_bilingual.epub`；原书 SHA-256 仍不变，`validate_epub(source_epub_path=原书)` 通过（docs=2、0 错误/警告），检查到 3 组原文/译文段落。无浏览器外部网络请求。
- 浏览器日志：缺省封面夹具让 Library 请求缺失封面 API（404），随后显示设计好的默认封面；阅读器 iframe 触发 Chromium `Permissions policy violation: unload is not allowed in this document.` 控制台消息，定位于 epub.js default manager 的 `unload` 监听器（bundled `src-*.js` 第 6 行）。页面无 `pageerror`，布局导出、阅读器加载和 EPUB 校验均完成；该第三方清理监听器消息保留为已知非阻塞项。验收结束后关闭临时服务并清理 `/tmp` 数据根，常驻 WebUI 和模型服务保持运行。

## 2026-12-07 Project Gutenberg 真实 EPUB 翻译、EPUBCheck 与零重译排版

- 样本为 Project Gutenberg 第 11 号电子书《Alice’s Adventures in Wonderland》（Lewis Carroll，1865；来源页标注美国公有领域），文件仅用于隔离验证；原 EPUB SHA-256 `d74d6896e5bd7507778ff22fa5503f6135cb431ef9413ce87eb1fe73060e59e2`。无用户书籍或 PDF 参与。[Project Gutenberg 书目页](https://www.gutenberg.org/ebooks/11)
- 通过隔离 8724 生产 API + 本机 `hymt2-local`/`hymt_fast` 对副本真实试译第一章前 5 段，任务 `5/5`、退出码 `0`；源副本哈希保持一致。试译 EPUB 使用 `validate_epub(..., keep_only_docs=...)` 按章节裁剪范围校验通过（2 documents、4 IDs、1 internal link、0 errors/warnings）；裁剪范围外被整书对比标记为预期缺章。EPUBCheck 5.4.0 对实际试译 EPUB 检查 **0 fatals / 0 errors / 0 warnings**。
- 真实 EPUB 触发了历史未覆盖问题：EbookLib 0.18 写盘固定输出 EPUB 3，却保留 EPUB 2 的 `opf:scheme`、`opf:file-as`、`opf:role`、`opf:event` 与 `xsi:type`，还可能重复 `dc:date`、缺少 EPUB 3 nav，并使生成 NCX 的 `dtb:uid` 与包标识符不一致；旧 XHTML doctype 与 `Content-Style-Type` meta 也不适用于 EPUB 3。`book_maker/loader/epub_loader.py` 的共享 writer 现在会将文件作者/角色转换为 EPUB 3 refinement、把附加日期转为 `dcterms:date`、补建 nav、对齐 NCX 标识符，并规范旧 XHTML 头部；临时 nav 会在写盘后从内存 book 移除。新回归测试覆盖 EPUB 2 输入及原书对象不受写盘污染。
- 对实际试译 EPUB 执行零重译排版，识别并重排 6 对双语段落；排版导出未启动翻译任务，源试译 SHA-256 前后未变。排版 EPUB 的内部验证通过（2 documents、4 IDs、1 internal link、0 errors/warnings），EPUBCheck 5.4.0 同样 **0 fatals / 0 errors / 0 warnings**；本机 `ebook-convert` 退出码 `0`，生成 141,531 字节 AZW3。
- 回归结果：`tests/test_layout_export.py` **26 passed / 34 warnings**；`tests/test_epub_only_filelist.py tests/test_epub_structure.py` **43 passed / 49 warnings**；全量 `timeout 240 .venv/bin/python -m pytest -q -rs` 在沙箱外 **1305 passed / 13 skipped / 218 warnings (139.33s)**。沙箱内同命令 240 秒停在 5%，与仓库已有的 TestClient 沙箱挂起记录一致；相关 Python 文件 `py_compile` 通过。EPUBCheck 与 Calibre 结果基于临时隔离运行环境，尚未配置到常驻服务，也不替代 Kindle 实机阅读效果。

## 阻塞 / 待验收

- Claude Code 委托：前端 scaffold 阶段三次 GLM 调用均以 `error_max_turns` 结束，已知成本
  **$5.691312**。本次追加一次 180 秒调用超时（无结构化结果，成本未知）、一次可调用性诊断
  成功（`$0.103620`）和三次 Phase 2 定向调用（均以轮数上限结束，已知成本 `$1.280488`）；
  合计已知成本 **$7.075420**，另有一次超时成本未知。定向调用在轮数上限前留下了书籍流程
  测试及上传保护改动，主控审查后自行运行验收。所有调用使用用户批准的沙箱外权限与
  `--permission-mode acceptEdits`。用户已删除 `cc-delegate` 技能；后续直接使用 `claude-code`
  技能包装器，不重复询问沙箱外授权。
  Phase 3.1 的一次翻译工作台委托以 `error_max_turns` 结束（已知 `$0.776545`），续跑调用
  240 秒超时且无结构化结果/成本记录；主控审查并补齐现有实现后完成上述前端验证，不重发同一宽泛任务。
- 本轮用户要求重新按项目流程使用 GLM。两次有界 `acceptEdits` 调用均因 `error_max_turns`
  结束，未修改工作树；第一次有 5 条环境信息/解释器探测命令遭权限拒绝，未泄露变量值；
  第二次无权限拒绝，仍在 8 轮上限结束。两次已知成本分别 `$0.487993` 和 `$0.791599`，
  新增 `$1.279592`，累计已知成本 **$8.355012**，另有前述一次超时成本未知。
- 本轮按仓库诊断要求执行 `timeout 120 claude -p --output-format json '请只回复：你好' 2>&1`：CLI 成功经
  `open.bigmodel.cn` 路由到 GLM-5.3-Flash，返回“你好”，退出码 0、无权限拒绝，成本 `$0.104802`；
  stderr 的 `unrecognized_model` 诊断按仓库说明不视为失败。累计已知成本更新为 **$8.459814**，
  先前一次调用超时的成本仍未知。之后用户明确授权向 GLM 发送 Mollibrary 源码，并允许 Claude Code
  在项目仓库直接修改。监控日志定向实现调用成功，成本 **$2.740045**；累计已知成本
  **$11.199859**，另有一次早期超时成本未知。改动包括监控源切换竞态、复制状态/错误处理、空结果按钮状态，
  服务日志有界尾读和任务日志 limit 夹取；GLM 报告 Vitest 38 项、类型检查、构建和 Python 聚焦
  49 项通过。Codex 独立复核后，Vitest 38 项、类型检查、构建和新增监控 Python 测试 7 项通过；
  组合 `tests/test_webui_system_monitor.py tests/test_webui_proxy_logging.py` 在本机达到 150 秒上限，
  因此不记为通过。
- Phase 4.2 排版对照模式的 GLM 调用修改了阅读器组件、预设接线、双语文案和组件测试；静默运行约 20 分钟、82 轮后 Codex 中断调用以接手验收，CLI 未返回最终摘要，记录成本 **$5.179198**。Codex 复核改动后独立运行前端全套检查（9 个文件 / 45 项、类型检查、构建）均通过。后续设置诊断、EPUBCheck 接入、README 与 Model Hub 多配置和本地控制 GLM 调用已完成 Codex 独立测试，改动仍未提交。当前累计已知 GLM 成本 **$26.685794**，另有更早调用及本轮两次超时的成本未知；本轮改动暂留工作区，尚未提交。
- 浏览器视口验收：Phase 4 排版页与全部 9 个主页面均已用 Chrome 检查 390×844、768×1024、1366×768、1920×1080；9 页在简中/英文、浅色/深色生产应用矩阵中 **144/144 无横向溢出**。768px 抽屉导航、排版页字体和阅读顺序即时预览已验证。Phase 2 合成 EPUB 已在隔离真实 HTTP 后端完成浏览器上传、书库与详情流程；2026-12-08 用户提供的原始 EPUB 已经前端 Library 上传验收，元数据/目录解析正常且上传哈希匹配（详见下方）；用户书籍双语 EPUB 已在隔离 `/next/layout` 阅读器通过单屏/双屏检查，EPUBCheck 5.4.0 验证修复文件 0 错误。Phase 4 真实文件零重译排版导出已完成（见下方）；Calibre AZW3 往返后目录仍只含所选章节，此前转换产物 spine 将依赖文档拍平为大量线性文档的缺陷已由新增局部 Kindle 导出 sanitizer（`book_maker/partial_export.py`）与真实书籍 AZW3 往返指纹复验修复（见下方 2026-12-08 条目），Kindle 实机阅读流确认仍待验收。
- Phase 5 端到端验收：合成文本 PDF 的 WebUI API 上传、分析、人工修订和 EPUB 建书链路已于 2026-12-06 在隔离 `/tmp` 环境通过；Playwright 后续又通过真实浏览器 UI 完成合成文本 PDF 上传、分析、文档处理、逐页人工修订、落库核对、重建并下载 EPUB。另一合成扫描 PDF 经浏览器启动生产文档处理进程，由本地 RapidOCR 识别出预期中英文文本并在校正页显示。真实用户 PDF 的 AZW3 WebUI 转换已于 2026-12-08 验收；扫描 OCR 质量及低置信阅读顺序页的进一步检查按用户要求无限期推迟，其他格式仍未验证。本机缺少 Tesseract，但 RapidOCR 权重可用。监控页日志搜索、级别筛选、复制和隔离服务上的下载/实时指标显示已在浏览器验收；常驻 WebUI 新指标 API 与模型恢复现已实测：2026-12-07 午间旧部署检查曾发现旧包且当时工作树没有本地模型；稍后已通过 `start_webui.sh` 下载并部署当前工作树，新 Dashboard、设置诊断和本地模型 API 已在常驻页面确认。监控 API、日志复制/下载与服务重启后的模型自动恢复均已于 2026-12-07 实测。隔离设置页导入导出已完成；本轮缓存为 0 B，清理按钮禁用；目录按钮因无图形会话禁用。真实用户配置往返仍待验收；常驻 `/next/settings` 已实际显示 `test_books`、`webui/runs` 等目录路径，`/api/info` 确认 `runs_dir` 存在。该 WebUI 进程没有 `DISPLAY` / `WAYLAND_DISPLAY`，目录打开按钮按设计禁用，因此有图形桌面的目录打开仍待验收。非空缓存清理已于 2026-12-06 用隔离浏览器/API 复核通过。
- Kindle 实机试读与环境验收：用户提供的真实双语 EPUB 选定章节已完成阅读器单双屏、EPUBCheck 5.4.0、零重译排版和 Calibre AZW3 转换；AZW3 反向转换后目录只含所选章节，此前 Calibre 生成的 EPUB spine 有大量线性依赖文档的缺陷已由新增局部 Kindle 导出 sanitizer（`book_maker/partial_export.py`）与真实产物 AZW3 往返指纹复验修复，实机阅读流尚未确认。当前没有可用 Kindle 设备，USB 导入与 Send to Kindle 实际显示仍待验收。真实用户 PDF 已于 2026-12-08 使用 OCR=off 完成 WebUI→AZW3 实测；扫描质量按用户要求无限期推迟。常驻部署 Java/JAR 已由标准启动脚本复用并经 8723 `/api/info` 确认可用（见同日记录）。
- 2026-12-06 GLM 文档委托：进度续记首次调用在 8 轮上限结束，成本 **$0.660599**；交叉引用修订一次成功（`acceptEdits`，4 轮，**$0.433064**），另一次 120 秒超时（退出码 124，无结构化结果，成本未知）。README PDF/隐私说明校正调用成功（GLM-5.3-Flash / `acceptEdits`，13 轮，成本 **$0.547687**，`permission_denials` 为空）；Codex 复核 README 与 API 行为后进一步收紧了源 PDF/OCR 与远程文本发送的表述，并更新进度交叉引用。当前已知 GLM 成本累计 **$37.717454**（此前及超时调用的未知成本仍未知）。没有提交或推送。
- 2026-12-06 Playwright 开发任务两次委托 GLM（第一次 240 秒、缩小后 180 秒）均以退出码 **124** 超时，没有结构化结果或成本信息，也没有留下可用改动；遵循计划的有限重试规则后由 Codex 实现并验收。两次调用成本未知，累计已知 GLM 成本仍为 **$37.717454**；仓库改动仍未提交或推送。
- 2026-12-06 EPUBCheck 临时运行环境与生产导出验证委托 GLM-5.3-Flash 成功，成本 **$0.805136**；Codex 独立复跑 `probe`、源 EPUB 检查、生产布局导出与成品检查均通过。累计已知 GLM 成本更新为 **$38.522590**；此前超时调用成本仍未知。项目改动继续留在工作区，未提交或推送。
- 2026-12-06 Dashboard 响应式修复委托 GLM-5.3-Flash 后在 240 秒外层限时退出码 **124**，无成本元数据；调用在退出前已留下针对性页面改动和隔离 E2E 回归。Codex 审查后在沙箱外独立运行 E2E、双类型检查与完整生产应用矩阵，全部通过。新增调用成本未知，累计已知 GLM 成本仍为 **$38.522590**；没有提交或推送。
- 2026-12-06 定时队列浏览器回归最初委托 GLM-5.3-Flash，150 秒上限退出码 **124**、无成本元数据且没有改动；Codex 先补上浏览器 mock 流程，随后继续把队列 E2E 改为真实生产 `/api/schedule` 路由、临时计划文件持久化与调度器重载检查。当时完整套件为 7 项，Codex 独立复跑 **7 passed (20.6s)**；随后又增加排版预设浏览器验收，当前为 8 项。该测试不启动翻译，也不代表真实时钟跨日或正在运行的翻译任务重启验收。
- 2026-12-06 GLM 调度队列 E2E 强化调用：首次 120 秒外层限时退出码 **124**，成本未知、没有改动；后续无外层时限调用成功（GLM-5.3-Flash，成本 **$2.094182**），再由 GLM 加入导入前的计划路径环境覆盖和专门回归测试（成本 **$0.896498**）。Codex 独立验证 `tests/test_webui_schedule_path.py` **1 passed**、`py_compile`、`npm run typecheck:e2e`、完整 E2E **7 passed (20.6s)** 与全量 pytest **1254 passed / 13 skipped / 0 failed / 212 warnings in 115.23s**；计划文件与合成书籍仅在 E2E `/tmp` 根。累计已知 GLM 成本为 **$41.513270**，此前及本轮超时调用的未知成本仍未知；未提交或推送。
- 2026-12-06 GLM 排版预设浏览器验收调用成功（GLM-5.3-Flash，成本 **$1.006299**）：新增浏览器端自定义预设创建、编辑、刷新恢复、删除及“原始默认”只读验证。Codex 独立复跑 `npm run typecheck:e2e` 和完整 E2E **8 passed (20.5s)**。已知 GLM 成本累计 **$42.519569**；此前和本轮早先超时调用成本仍未知。改动未提交或推送。
- 2026-12-06 GLM 前端开发依赖安全修复调用成功（GLM-5.3-Flash，成本 **$2.562636**）：升级 Vitest、happy-dom、vue-tsc 与 Vue Test Utils，并覆盖 `editorconfig`/`glob` 的易受影响传递版本。Codex 审查时移除了不必要的 happy-dom iframe 页面加载选项，随后独立验证完整 Vitest **11 文件 / 67 项**、两个类型检查、生产构建、Playwright E2E **8 passed (22.2s)**，以及 `npm audit`/`npm audit --omit=dev` 均为 0 项漏洞；生产锁文件 103 个条目无差异。当前已知 GLM 成本累计 **$45.082205**，既往超时调用的成本仍未知；改动未提交或推送。
- 2026-12-06 GLM 9 路由响应式验收调用成功（GLM-5.3-Flash，成本 **$7.550032**）：扩展 9 主路由 × 4 视口 × 4 语言/主题组合并补齐隔离 E2E 主机的只读 API；在 `/documents` 发现长任务日志的 390px intrinsic min-content 横向溢出，使用 Tailwind v4 `wrap-anywhere` 修复日志、事件、原文和错误文本等同类位置。Codex 独立复跑完整 E2E **9 passed (37.9s)**、矩阵 **144/144**，Vitest **11 文件 / 67 项**、两个类型检查及 `git diff --check` 全部通过。当前已知 GLM 成本累计 **$52.632237**，此前失败/超时调用成本仍未知；改动未提交或推送。
- 2026-12-06 简中繁体字形修复（提示层，GLM-5.3-Flash）：真实本地模型曾把 "simplified chinese" 当普通语言名、将英文译成繁体；修复为仅对简体目标在提示末尾追加简体字形约束，繁体/其他语言提示保持不变。共享 helper 覆盖 ChatGPTAPI 默认、Hy-MT 与自定义模板、修复/batch 通道、Groq、LiteLLM、Gemini、Claude；支持项目语言代码 `zh`、`zh-hans`、`zh-cn` 和常用简体别名。自定义模板变量、glossary/context 与 Hy-MT 采样参数保留。新增 `tests/test_simplified_chinese_prompt.py` 18 项，更新 `tests/test_webui_profiles.py` 一条模板断言。Codex 独立复跑全量 pytest **1272 passed / 13 skipped / 0 failed (133.97s, 212 warnings)**；另独立运行定向测试 **64 passed (6.7s)**、相关 Python 文件 `py_compile` 和 CRLF 感知的 diff 空白检查通过。修复后的 Hy-MT prompt 实际发送给本机 `127.0.0.1:8724`，同一合成英文句返回简体「老车站处，一盏绿色灯标出了地图的北边边缘。」。GLM 调用成本 **$2.826681**（`acceptEdits`，10 轮，权限拒绝 0）；累计已知成本 **$55.458918**，既往超时成本仍未知。改动未提交或推送。
- 2026-12-06 GLM 进度账本修订调用（记录 CLI 试译/正式翻译/恢复结果）成本 **$1.087952**（账单元数据），该阶段累计已知成本 **$56.546870**；既往超时调用成本仍未知。未提交或推送。
- 2026-12-06 GLM 单句模式验收进度更新调用（仅修改 `docs/PROGRESS.md`）成本 **$0.944310**（账单元数据）；累计已知 GLM 成本更新为 **$57.491180**，既往超时成本仍未知。未提交或推送。
- 2026-12-06 GLM WebUI 重启续译进度记录调用（`glm-5.3-flash[1m]`，11 轮，成本 **$0.754281**；权限拒绝 0）：补记隔离 WebUI 服务进程重启后从 checkpoint 6/32 恢复到 32/32 的 HTTP API + 本地模型实测，并修正待验收交叉引用。累计已知 GLM 成本更新为 **$58.245461**，既往超时成本仍未知；没有提交或推送。
- 2026-12-06 GLM Model Hub 页面验收进度更新调用（`glm-5.3-flash[1m]`，9 轮，成本 **$0.751159**；权限拒绝 0）：记录隔离浏览器对本机 hymt2-local 的健康、设备枚举、模型列表、短译文验证及保存后重载结果，区分真实云端与托管安装流程待验收。累计已知 GLM 成本更新为 **$58.996620**，既往超时成本仍未知；没有提交或推送。
- 2026-12-07 GLM runtime 日志改造代码修复调用（31 轮，成本 **$3.488043**；Codex 审查修正内容与后续验收见上方 2026-12-07 小节）：累计已知 GLM 成本由 **$58.996620** 更新为 **$62.484663**，历史超时成本继续标未知；没有提交或推送。
- 2026-12-07 GLM 进度文档续记调用（`glm-5.3-flash[1m]`，7 轮，成本 **$0.951904**；权限拒绝 0）：补记隔离 Model Hub 浏览器托管安装、RX 580 Vulkan offload 与 UI 停止验收；累计已知 GLM 成本更新为 **$63.436567**，历史超时成本继续标未知；没有提交或推送。
- 2026-12-07 GLM SSE 优雅退出修复调用（`glm-5.3-flash[1m]`，36 轮，账单成本 **$1.113702**；修复内容与 Codex 独立复跑 27 passed 见上方 2026-12-07 小节）：累计已知 GLM 成本由 **$63.436567** 更新为 **$64.550269**。随后 GLM 进度文档更新调用 20 轮、成本 **$1.071035**、权限拒绝 0，累计已知成本更新为 **$65.621304**；既往超时成本仍未知。没有提交或推送。
- 2026-12-07 GLM 定时队列真实时钟验收调用（`glm-5.3-flash[1m]`，7 轮，成本 **$1.773092**；权限拒绝 0）：在隔离服务的真实时钟窗口内自动启动 hymt2-local 队列任务并完成 2/2；Codex 独立验证产物与源文件哈希（见上方同日小节）。累计已知成本由 **$65.621304** 更新为 **$67.394396**。紧接的进度文档更新调用实际由此前结构化账单确认为 20 轮、成本 **$1.248248**、权限拒绝 0，累计已知成本由 **$67.394396** 更新为 **$68.642644**；历史超时成本仍未知，没有提交或推送。
- 2026-12-07 GLM 常驻部署只读复验进度更新调用（仅修改 `docs/PROGRESS.md`）：本轮常驻部署检查为只读、未调用模型；此前记录“结构化账单尚未返回”，后经结构化账单确认为 **$1.669793**（仅文档更新），据实更正本条。累计已知 GLM 成本由 **$68.642644** 更正为 **$70.312437**，历史超时成本仍未知；没有提交或推送。
- 2026-12-07 GLM 跨午夜窗口安全暂停验收调用（`glm-5.3-flash[1m]`）：Claude 本地 cost-state 显示成本 **$3.018096**，且 `hasUnknownModelCost=true`——会话仍提示另有未知模型成本，已知值按 **$3.018096** 计入。累计已知成本由 **$70.312437** 更新为 **$73.330533**，既往超时成本继续标未知；没有提交或推送。
- 随后的 GLM 跨午夜验收进度文档更新调用（`glm-5.3-flash[1m]`，17 轮，结构化账单 **$1.448961**，权限拒绝 0）：记录真实时钟窗口结束暂停证据并修正旧待验交叉引用；累计已知成本由 **$73.330533** 更新为 **$74.779494**。指定星期/多窗口实现最初 3 次委托均在 API 建连阶段以 `EAI_AGAIN` 失败、各自结构化账单为 **$0**，无权限拒绝且无仓库改动；中间一次 CLI 连通性诊断成功（返回“你好”，1 轮、**$0.106925**）。后续续跑检查发现根域 HTTP 200、未鉴权 API 路由 HTTP 401、Node DNS 可解析 A/AAAA，但在这项外部连接状态证据后再试的 2 次实现请求仍以 `EAI_AGAIN` 失败、成本均为 **$0**，未改代码。该功能已于同日改由本轮直连实现完成并通过离线与隔离 E2E 测试（见上方同日小节），GLM 委托通道不再阻塞此项；星期与多窗口实现调用（GLM-5.3-Flash，100 轮，权限拒绝 0，账单成本 **$7.011668**）尚未计入上方累计；累计已知成本由 **$74.886419** 更新为 **$81.898087**（诊断 **$0.106925** 已包含在前值中）。随后手动停止语义实现调用在 300 秒外层时限后以退出码 124 结束，无结构化账单但留下后端改动与回归测试，成本未知；前端提示续跑调用成功（GLM-5.3-Flash，27 轮、权限拒绝 0、成本 **$0.606294**），累计已知成本由 **$81.898087** 更新为 **$82.504381**。随后手动停止时序竞态修复调用成功（GLM-5.3-Flash，23 轮、权限拒绝 0、成本 **$0.730631**），累计已知成本由 **$82.504381** 更新为 **$83.235012**。随后 Phase 4 零重译导出深度复核及字体缺陷修复两次定向调用均在 240 秒外层时限、另一次缩小范围修复调用在 180 秒外层时限以退出码 124 结束，无结构化结果、无目标文件改动，成本均未知；按仓库诊断命令复核 Claude Code/GLM 通道成功（“你好”，1 轮、**$0.105625**），累计已知成本由 **$83.235012** 更新为 **$83.340637**。此前两次进度文档委托（120 秒、180 秒）也以退出码 124 结束且无结构化账单，成本未知；历史未知模型成本继续标未知。没有提交或推送。


## 2026-12-07 本地模型短句试译与 Gutenberg 真实双语阅读器验收

- 用户允许下载模型试用；检查后发现已下载并运行 Hy-MT2-1.8B-Q4_K_M（GGUF 1,133,080,448 字节，`hymt2-local`，本机 `127.0.0.1:35243/v1`），无需重复下载。使用本地 OpenAI 兼容接口翻译公开短句 “The old clock kept time in the quiet house.”，返回「那台旧钟在安静的房子里计时。」（31 tokens，模型约 0.66 秒；未请求云端）。
- `npm run build` 成功（Vite 6.4.6，6.52 秒）。将 Project Gutenberg #11《Alice’s Adventures in Wonderland》真实双语试译 EPUB 的副本放入 `/tmp/mollibrary-real-reader-20261207/books/`，大小 112,420 字节、SHA-256 `65f10c51bb25649ea4ef19042b4c57b955e4ffc6f5cd9a9aab1104e5fc8975ee`；未写入永久 `test_books`。
- 隔离 WebUI `127.0.0.1:8724` + Playwright 实开 `/next/layout`：单屏同屏显示英文与中文；目录列出试译范围内的 CHAPTER I；双语同步模式加载 2 个 EPUB rendition，分别显示原文与译文；排版对比模式也加载两屏；点击“Next page”后分页容器 `scrollLeft` 从 0 增至 574，证明分页实际切换。截图保存在 `/tmp/mollibrary-real-reader-20261207/{single,dual,compare}.png`。本书是仅含第 1 章的试译，不代表全书、表格或脚注验收。
- 浏览器无 pageerror 或失败网络请求；Chromium 对 epub.js 的内置 iframe `unload` 监听记录 `Permissions policy violation: unload is not allowed in this document` 提示（源自依赖 `epubjs/src/managers/default/index.js` 的事件注册），阅读与翻页不受影响。隔离 8724 服务测试后已停止。
- 按用户指定的 Linux 部署入口 `bash webui/start_webui.sh` 恢复 8723：复用现有 `.venv` 和健康的 Hy-MT2 服务，没有重新下载或重启模型。`/api/info`、`/api/task/status`、`/api/schedule`、`/api/local-model/health`、`/api/outputs` 与 `/next/layout` 均 HTTP 200；任务 idle、计划 disabled，永久书库当前输出数为 0。Playwright 实开 `/next/layout`，新构建资产均 200、无控制台/页面异常。常驻服务留在 127.0.0.1:8723。未调用 GLM，未提交。

## 2026-12-07 公版书本地模型完整试译/排版/正式翻译与格式导出

- 在隔离 WebUI `127.0.0.1:8724` 中由 Playwright 经 Library 上传 Project Gutenberg #11《Alice’s Adventures in Wonderland》，上传源 SHA-256 `d74d6896e5bd7507778ff22fa5503f6135cb431ef9413ce87eb1fe73060e59e2`。实际使用已下载的 Hy-MT2-1.8B (`hymt2-local`, GPU RX 580 Vulkan, 320 字符分段, `hymt_fast`, en→zh-hans)，未请求云端。
- 翻译工作台选中 `CHAPTER I. Down the Rabbit-Hole` 后，浏览器真实启动 5 段试译，任务 **5/5、0 失败**，临时 EPUB 内部检查 2 文档、4 IDs、1 内链、0 错误/警告。曾因 TOC 第一项实际是扉页而第一次选择不准确；第二次明确按章名选中 Chapter I，后续验收均用正文试译。
- Layout Studio 从试译结果创建 `Alice-Wonderland-recheck_bilingual_preview_layout_331cdb894ffc.epub`（112,538 字节），生产 `/api/outputs/layout` 返回 `ok=true`、6 对双语段、内部校验通过；报告的源 SHA `3641beb7580b07ac9a5f3b4a5d7199c50b5a0c902ae1467281136381262e249a` 与试译文件一致。试译、排版成品及原书哈希互不覆盖。对试译、排版和正式 EPUB 均用内部 `validate_epub` 检查；对排版与正式 EPUB 用 EPUBCheck 5.4.0 检查，均 **0 fatal / 0 errors / 0 warnings**。
- 后端正式任务 API 以 `only_filelist=8620333367427747180_11-h-1.htm.html` 指定 Chapter I（26 段），真实本地翻译完成 **26/26、46 个分段、0 失败**，历时约 1.8 分钟，canonical EPUB 为 117,218 字节；原书 SHA 不变。此正式步骤通过生产 `/api/task/start` 执行，**没有从 UI 启动**，因为当前 `TranslationStudioView.vue` 只在 Quick trial 勾选后显示章节多选框，`buildPayload()` 也只在 `form.trial` 时传入 `only_filelist`；正式翻译页面当前无法按所选章节缩小范围。这与计划中“正式翻译使用完整选定范围”不符，是下一项前端修复和回归测试目标。全书正式翻译仍未执行。
- 书籍详情页通过生产 `/api/outputs/export` 将正式 EPUB 转为 AZW3，Calibre 转换成功（152,630 字节）；再从详情页链接下载到 `/tmp/mollibrary-ui2-real-flow-20261207/browser-downloaded.azw3`，与服务端产物 SHA 相同 (`498e5966bcf715630c670d0c1d3e3e68b5c4528eba372d085b325bd97a30366b`)。导出期间未发任务启动请求，任务 run_id 保持正式翻译 ID。
- 临时服务关闭后确认：常驻 8723 仍 HTTP 200、任务 idle、计划 disabled、书库 outputs=0、本地模型健康；8724 已停止。工作流输入、配置、任务、EPUB/AZW3 与截图均在 `/tmp/mollibrary-ui2-real-flow-20261207/`，没有写入常驻书库。

## 2026-12-07 翻译工作台章节范围与用户 EPUB 选定章节验收

- 修复章节范围入口：EPUB 章节多选框在正式翻译与快速试译模式都可见；选择后 `only_filelist` 传入所选 XHTML，未选或全选时传空值表示整本书；切换试译不会清除章节选择。非 EPUB 仍不传章节列表，目录读取错误在两种模式均显示。
- 新增 `e2e/translate-chapters.spec.ts`，浏览器覆盖正式模式单章/全书、试译模式章节与段落上限、中英文文案、切换试译保留选择及目录错误。浏览器用例拦截启动端点，不会真正启动任务或模型。验证：E2E **11 passed**，`npm run typecheck`、`npm run typecheck:e2e` 通过，Vitest **13 files / 94 passed**，生产构建通过。
- 使用用户提供的 EPUB 副本，通过隔离 WebUI `127.0.0.1:8724` 与本地 Hy-MT2-1.8B (`hymt2-local`, RX 580, `hymt_fast`) 只翻译用户指定的章节范围；`only_filelist` 指向所选章节 XHTML，正式模式 `test=false`，所选章节段落全部译毕、退出码 0。没有调用云端模型，也没有翻译所选范围以外的内容。
- 成品仅含所选章节正文文档，去除模型复述的简体中文提示词尾缀后正文均为 CJK 内容；源文对照 EPUB 校验 **PASS**（0 错误、0 警告）。原书 SHA-256 前后一致。隔离服务停止、输入副本与中间文件清理后，成品保留在 `/tmp` 隔离根；常驻 8723 任务仍 idle，模型服务健康。没有提交或推送。

## 2026-12-07 用户 EPUB 选定章节目录修复与阅读器验收

- 真实阅读器首次打开上节试译 EPUB 时失败。诊断确认 TOC 把仅用于内部链接的 Contents、前置页、后续章节等列为可见入口，而它们不在裁剪后 spine 中；epub.js 从第一个目录项打开非 spine 页面后无法启动阅读器。
- `_prune_new_book_to_only_filelist()` 现将“所选章节”与“内部链接依赖文档”分开：spine/nav/NCX/guide 仅包含所选章节，依赖文档继续保留在 manifest 与正文中，以维持脚注和章节链接。新增合成 EPUB 回归覆盖 spine、nav、NCX、依赖保留和链接可达；`tests/test_epub_only_filelist.py tests/test_epub_structure.py` **44 passed**（仅有 EbookLib FutureWarning/UserWarning）。
- 在 `/tmp` 隔离 WebUI 上以 Playwright 验证修复后实际打开译本、章节目录仅含所选章节、可跳转任一所选章节并显示英文/中文双语内容；单屏、双语同步、排版对比三种模式均无页面错误。390 px 窄屏下页面宽度保持 390 px，无横向页面溢出。测试结束后已关闭 8724 临时服务并恢复其隔离书库副本；没有操作常驻 8723。
- 成品按原路径更新为修复后的 EPUB：`/tmp` 隔离根内的双语成品。spine/nav/NCX 均严格列出所选章节。清理时扫描到多条以 `[目标语言要求]` 开头、由本地模型重复到译文末尾的简体约束提示并从译文中精确删除；新增修复 Hy-MT 官方提示路径的指令顺序回归，定向简体中文与翻译档位测试独立复跑 **24 passed**，本机 Hy-MT2 一句烟测返回正常中文短句且无提示词残留。最终相对原 EPUB 源的章节/链接校验 **PASS**（0 错误、0 警告），译文没有提示词标记，用户原书 SHA-256 未变化。翻译只用本地 Hy-MT2；GLM 仅处理提示词代码，未收到 EPUB 或书籍内容；没有提交或推送。

## 2026-12-07 真实正式章节翻译浏览器流程与用户书 AZW3

- 在新的 `/tmp` 隔离 WebUI 中，通过真实 `/next/translate` 浏览器界面选择公开领域《Alice’s Adventures in Wonderland》第 I 章、`en → zh-hans`、本地 `hymt2-local` / `hymt_fast`，正式模式启动任务。拦截到的真实请求为 `model_source=local`、`test=false`、`only_filelist=8620333367427747180_11-h-1.htm.html`；任务 **26/26 段、46 个分段、0 失败、退出码 0**。产物 spine/nav 只含第 I 章，源文对照 EPUB 校验 **PASS**（2 文档、4 IDs、1 内链、0 错误/警告），无提示词标记；源 SHA-256 `d74d6896e5bd7507778ff22fa5503f6135cb431ef9413ce87eb1fe73060e59e2` 未变化。隔离 8724 服务已停止，书籍、运行记录和截图均留在 `/tmp/mollibrary-ui2-formal-ui-20261207/`，没有触碰常驻书库。
- 对用户提供的所选章节双语 EPUB 运行 Calibre 7.4.0 `ebook-convert`，生成 AZW3；再用 Calibre 反向转 EPUB 检查目录，章节目录仍只含所选章节。原 EPUB SHA-256 未变化。该 AZW3 留在 `/tmp` 隔离根。本机当前没有 `java` 或 `epubcheck` 可执行文件，因此未对这份用户书产物运行 EPUBCheck；没有 Kindle 设备，实机导入与显示仍待验收。
- 当前完整 Python 回归：`timeout 240 .venv/bin/python -m pytest -q -rs` **1309 passed / 13 skipped / 0 failed / 219 warnings in 149.40s**。跳过项来自本机没有 Tesseract/tessdata、可选集成书籍未安装及真实供应商 API Key 未配置；没有向云端发起翻译。
- 下一项仍待：调度窗口跨午夜后的实时状态翻转与跨午夜后的次日窗口自动续跑、真实用户 PDF 的 OCR 质量，以及用户真实设备/云服务商条件下的验收。同日相邻计划窗口的本地模型断点自动续译已于 2026-12-07 实测。用户书本轮按明确范围只处理指定章节，没有翻译全书。

## 2026-12-07 真实本地模型多窗口调度暂停与自动续译验收

- 使用隔离 WebUI `127.0.0.1:8724` 和 `/tmp/mollibrary-scheduler-real-20261207/` 独立书库、计划、运行记录；复用主部署中已健康的本机 `hymt2-local`（`127.0.0.1:35243/v1`），没有重启或改动常驻 WebUI、模型配置与用户书库。
- Asia/Shanghai 真实时钟设置第一窗口 20:40–20:41、第二窗口 20:42–20:49，任务为 Project Gutenberg《Alice’s Adventures in Wonderland》第 I 章、正式模式 `test=false`、`hymt_fast`、`en → zh-hans`、`only_filelist=8620333367427747180_11-h-1.htm.html`。调度器于 20:40:05 自动启动；20:41:05 离开窗口自动暂停，检查点记录 13/26，`manual_stop=false`；20:42:05 后续窗口自动重启并显示 `resume_used=true`，从检查点续译至 26/26，20:42:53 队列完成，进程退出码 0、0 失败。
- 双语 EPUB 为 116,779 字节。源对照 `validate_epub` **PASS**（2 文档、4 IDs、1 内部链接、0 错误/警告），未发现 `[目标语言要求]` 提示标记；输入 SHA-256 `d74d6896e5bd7507778ff22fa5503f6135cb431ef9413ce87eb1fe73060e59e2` 未变。临时 8724 服务已停止；复查常驻 8723 本地模型健康为 true。没有提交或推送。
- 本次关闭了“同日后续运行窗口是否能在真实本地模型任务上自动暂停并断点续译”的待验项。23:xx→00:xx 实时状态翻转、跨午夜后的次日窗口恢复仍未现场观察；它们不由本次同日测试替代。

## 2026-12-07 GLM 工作树只读审查

- 按用户已授权的直接交互方式启动 Claude Code / GLM-5.3-Flash；未设置 CLI 外层超时。约 8 分钟后完整报告返回，CLI 正常结束。GLM 对 47 个已修改文件和 15 个新增文件（约 4,555 行）按五个高风险区域审阅并对照 `MISSION.md`；结论为未发现阻塞性高优先级代码缺口。该结论是 GLM 审查结果，不替代下面列出的现场验收。
- 审查覆盖调度跨午夜与次日续跑、正式/试译章节范围、零重译排版导出与 EPUBCheck、本地模型运行时、文档双栏阅读顺序。GLM 将章节范围和双栏 gutter 历史缺陷列为已修复；调度、排版导出和本地模型运行时未报告确认缺陷。
- GLM 初审列出的四项低危观察中，slot 日志说明、受管模型停止后的活动端点和单节点双双语 class 输入已按下方记录修复并复验；剩余 Java/EPUBCheck 探测进程内单项缓存仍按现状保留，装好 Java 后重启常驻服务即可刷新，导出路径每次实际运行时仍会检查工具。
- 仍需现场验收的项目包括：23:xx→00:xx 实时窗口翻转和次日窗口自动续译、Kindle 实机阅读、真实用户书籍及扫描 PDF、真实云服务凭据、本机 Java/EPUBCheck 常驻配置、图形桌面目录打开与真实配置导入导出往返。此次审查期间 Claude Code 自报启动了 5 个后台审查任务、更新了 4 条 Claude 记忆；项目工作树仍保留原有未提交改动，没有提交或推送。

## 2026-12-07 当前工作区全量回归复验

- 在隔离真实时钟任务等待期间重新验证当前代码：`.venv/bin/python -m pytest -q -rs` **1309 passed / 13 skipped / 219 warnings in 169.27s**。跳过项仅涉及本机 Tesseract/tessdata 缺失、可选集成书籍未提供和真实供应商 API Key 未配置。
- `webui/frontend-next`：`npm test` **13 files / 94 passed**；`npm run typecheck` 与 `npm run typecheck:e2e` 均退出码 0；`npm run test:e2e` 包含生产构建并通过 **11 tests in 59.9s**。Playwright 使用 `/tmp` 隔离根与随机回环端口，覆盖章节范围、书籍上传/零重译排版、文本 PDF、RapidOCR 扫描 PDF、四种视口和中英/深浅色矩阵、定时队列、模型密钥切换及排版预设。
- 构建后复核常驻 8723：`/next/` HTTP 200 并返回当前 Vite 资产（`index-B2oTgFbH.js`、`index-DliOeT_V.css`）；`/api/info` 显示书库、运行记录和文档目录存在，Calibre 7.6.0 可用，任务 idle、本地 Hy-MT2 健康。EPUBCheck 仍因 Java 缺失而不可用，`local_open` 因无 `DISPLAY`/`WAYLAND_DISPLAY` 禁用；这两项未声称完成。隔离 E2E 未覆盖常驻数据，并未改变 8724 计划。
- 回归后复查隔离 8724：计划仍启用，窗口 `23:58–00:02` 与 `00:04–00:20`（CST/UTC+08），`auto_resume=true`；21:44:48 倒计时 7,987 秒，任务为 idle，本地 `hymt2-local` 健康并指向 RX 580。另通过 `systemd-inhibit --list` 确认当前主机有 GDM 的 sleep `block` inhibitor。该实时窗口尚未开始，之后仍需观察自动启动、跨零点暂停、次日窗口 `resume_used=true` 与完成产物校验。

## 2026-12-07 GLM 低危观察定向修复

- `stop_local_model()` 仅在受管服务确实返回 `stopped` 或登记状态 `stale` 时清除 `BBM_ACTIVE_LOCAL_MODEL`，`external`、`foreign`、`unverified`、`none` 保留可能仍有效的地址；返回体同步显示 `active=false`。新增覆盖两种清除及四种保留状态的测试。
- 排版导出在双语配对前拒绝同一 XHTML 节点同时带 `bilingual-source` 与 `bilingual-translation` class，返回 `unknown_layout`，不发布文件且不改源 EPUB；新增畸形输入回归。`runtime.py` 模块说明现明确说明 slot 的 I/W/E 请求行会在保留规则前整行丢弃；日志过滤行为未改变。
- GLM 聚焦测试与 Codex 独立复跑均为 `tests/test_webui_local_model_controls.py tests/test_layout_export.py` **51 passed**（35 warnings，均为既有 FastAPI/EbookLib 弃用提示）。`git -c core.whitespace=cr-at-eol diff --check` 通过。Java/EPUBCheck 探测缓存观察仍保留为重启后刷新这一操作说明；没有提交或推送。
- 成本记录（CLI 结构化结果，四次无外层超时的 GLM-5.3-Flash 调用均正常结束，权限拒绝均为 0）：集成复验进度记录 14 轮、成本 **$0.381687**；`.gitignore` 的 `.env.*` 修复 8 轮、成本 **$0.119268**；忽略规则进度补记 8 轮、成本 **$0.330464**；账本补记调用 6 轮、成本 **$0.091673**。本轮新增已知成本合计 **$0.923092**，累计已知成本由 **$83.340637** 更新为 **$84.263729**；历史超时的未知成本仍标未知。工作树保持原有未提交改动，没有提交或推送。

## 2026-12-07 Phase 6 大文件（约 16 MB EPUB）浏览器上传验收

- `/tmp` 本地合成 15,982,473 字节（15.24 MiB）合法 EPUB（10 章 × 60 段 + EPUB3 nav/NCX、5 幅 1024×1024 无隐私合成噪点 PNG、24,000 条合成 CSS 规则），zip 完整性与仓库 `validate_epub` 均 0 错误/0 警告；构造脚本、书籍、日志、截图仅存 `/tmp/mollibrary-phase6-large-upload-20261207/`。构建 1.1 s。
- 用现有 `webui/frontend-next/e2e/server.py` 在随机回环端口 **37083**（避开 8723/8724）启动隔离后端（根 `/tmp/mollibrary-ui2-e2e-large6/`），Playwright（Chromium，`channel: chrome`）实开 `/next/library`：`setInputFiles` 真实上传，`POST /api/books/upload -> 200`，进度条可见、2,611 ms 后显示 "Uploaded"，浏览器脚本全程 4.1 s。
- 列表网格与列表视图均显示元数据：标题 "Large Upload Fixture"、作者 "Phase 6 Acceptance Fixture · EPUB"、大小 "15 MB"、修改时间；`/api/books` 行 `size=15982473` 与源文件完全一致；`/api/books/toc` 返回标题/作者/语言与 10 条目录、11 个内容文档（10 章 + nav.xhtml）。16 项断言全过：无 pageerror、无网络级失败请求；仅有的 404 为无封面书 `/api/books/cover` 的既有降级路径（BookCover 回退封面，官方 E2E 同行为）。
- 服务端副本 `books/large-upload-fixture.epub` 与上传源 `cmp` 逐字节一致，大小均 15,982,473 字节，SHA-256 同为 `da70c54d146b95f7a56b61fb8d1bbc06a2f0772f390734368d2b958944fd0f18`。同名重复上传在首轮复跑中被正确拒绝（`409 同名书籍已存在`），错误处理符合预期。
- 未发现应用缺陷，未改任何源码；隔离服务已 SIGTERM 停止且 37083 释放，常驻 8723/8724、书库、配置、计划、模型服务未触碰；未调用项目内云端翻译 API 或本地翻译/GPU。开发验收本身使用了 Claude Code / GLM-5.3-Flash，没有提交或推送。

## 2026-12-08 跨午夜 23:xx→00:xx 实时翻转与次日窗口自动续译验收（隔离 8724，公版书）

- 运行方式：Asia/Shanghai（CST, UTC+08:00）真实墙钟驱动。隔离 WebUI 服务监听 `127.0.0.1:8724`，测试根 `/tmp/mollibrary-scheduler-midnight-20261207/`；启用计划为每日窗口 `23:58–00:02` 与 `00:04–00:20`、`auto_resume=true`，队列 1 项 `Alice-Midnight-Rollover.epub`（源 SHA-256 `d74d6896e5bd7507778ff22fa5503f6135cb431ef9413ce87eb1fe73060e59e2`，与此前 2026-12-07 记录的 Project Gutenberg #11《Alice’s Adventures in Wonderland》一致）。全程由调度器按窗口自动启动、暂停与续跑，无手动启动或手动停止。
- 第一窗口（2026-12-07）：调度器于 23:58:01 自动启动队列任务；2026-12-08 00:02:01 窗口结束自动暂停，进度 58/97，CLI 退出码 0，`manual_stop=false`——首次运行止于 58/97 是按计划窗口结束暂停，不是手动停止。暂停时检查点文件已写盘，源 EPUB SHA-256 保持不变。
- 跨午夜翻转与第二窗口（2026-12-08）：00:04:02 调度器自动续启下一窗口，`resume_used=true`，从检查点继续译至 97/97，00:05:16 完成，退出码 0，无 error_summary。
- 产物核验：输出 `Alice-Midnight-Rollover_bilingual.epub` 通过 zip 完整性检查；以 `translation_style=formal` 按所选章节 1–3 裁剪范围对源书执行 `validate_epub` 通过（4 docs、10 IDs、3 internal links、0 errors/warnings）。
- 边界（如实记录）：本项关闭“23:xx→00:xx 实时窗口状态翻转”与“跨午夜后次日窗口自动续跑”两项待验缺口——第一窗口在 2026-12-07 深夜启动，第二窗口在 2026-12-08 凌晨自动续跑并完成，全程按真实墙钟。样本为公版书，不代表真实用户书籍；本次未做 Kindle 实机验证，不宣称 Kindle 验收通过；真实云端供应商、常驻 8723 部署与真实用户书籍等既有待验收项维持不变。
- GLM 开发辅助调用账：Phase 6 大文件上传验收调用耗时 362.8 秒、成本 **$1.389314**（一次截图 Read 权限拒绝未影响验收）；跨午夜进度记录调用耗时 167.5 秒、成本 **$1.123274**（权限拒绝 0）；真实书阅读器进度记录调用耗时 87.4 秒、成本 **$0.898134**（权限拒绝 0）。三次均经 Claude Code / GLM-5.3-Flash 正常结束，未设置 CLI 外层超时；累计已知 GLM 成本由 **$84.263729** 更新为 **$87.674451**，早先超时调用的未知成本仍标未知。跨午夜翻译使用本地 `hymt2-local`，真实书阅读器验证未调用翻译模型；两者均未调用项目云端翻译 API。

## 2026-12-08 用户书籍双语 EPUB 真实阅读器隔离验收（/next/layout，无翻译调用）

- 运行方式：用户书籍所选章节的双语成品逐字节复制进隔离 `/tmp` 根的 `books/` 目录，仅由既有 E2E 服务器（`webui/frontend-next/e2e/server.py`）监听回环 `127.0.0.1:37643` 提供；全程未发起任何翻译或模型调用。成品与源用户 EPUB 的 SHA-256 本轮独立复算并前后核对一致（具体哈希值不予记录）。
- 真实 `/next/layout` Chromium 阅读器验收：成品可在阅读器中选择且目录恰为所选章节选项；单屏模式渲染所选章节，`bilingual-source` 与 `bilingual-translation` 节点数量两两一致，双侧同屏可见。双语同步模式加载两个 EPUB iframe：原文屏只显示原文并隐藏译文，译文屏只显示译文并隐藏原文。
- 健康与证据：无 pageerror、无失败网络请求、无 ≥400 响应；截图经人工目检，留档于该 `/tmp` 根（`reader-single.png`、`reader-dual.png`）。
- 收尾与边界（如实记录）：源文件与成品哈希核验不变；常驻 8723 与 8724 全程未触碰；临时服务器已停止、端口 37643 已释放。本结论仅限本次提供的用户书籍 EPUB，不外推到全书或其它书籍；未做 Kindle 实机验证，不宣称 Kindle 验收通过。

## 2026-12-08 用户书籍双语 EPUBCheck 修复与真实译文复验

- 使用临时运行时 `/tmp/mollibrary-epubcheck-runtime/` 的 JRE 17 与 EPUBCheck 5.4.0 检查此前的用户书籍双语成品。源用户 EPUB 保持原有 1 个 `NCX-001`（NCX UID 与 OPF identifier 不一致）；旧双语成品新增大量错误：以 `RSC-005`（`valign`/`width` 展示属性、裸 `<col>`、Calibre `title_sort` 伪命名空间元素）与 `RSC-011`（跨文档超链接目标不在 spine）为主。原始成品报告留在 `/tmp` 隔离根。
- GLM 修复 EPUB 3 写出：将 EPUB 2 表格展示属性迁移为内联 CSS、将裸 `<col>` 包入 `<colgroup>`、将 ebooklib 拆出的 Calibre `title_sort` 还原为合法 `name/content` 元数据，并将仅用于链接的依赖文档写入 `linear="no"` spine 项。用户所选章节仍为线性阅读顺序，nav/NCX 只展示所选章节。Codex 在复验旧双语成品时发现同名双语 CSS 重复写入；已将原书非文档资源复制提前至 nav 裁剪之前，并添加回归用例。
- 独立验证：`tests/test_epubcheck_rsc_fixes.py tests/test_epub_only_filelist.py` **20 passed / 12 warnings**；`git diff --check` 通过。用不调用模型的替身从旧双语成品重打包：模型调用数 **0**、可见文本逐章完全一致、内部结构校验 **PASS**（0 errors/warnings）、ZIP 成员无重复；EPUBCheck 5.4.0 对重打包成品报告 **0 fatals / 0 errors / 0 warnings / 0 infos**。隔离成品留在 `/tmp` 隔离根。旧故障成品与原用户书未覆盖或改写。
- GLM 调用经 Claude Code / GLM-5.3-Flash 正常完成（`stop_reason=end_turn`、`is_error=false`、退出码 0），未设 CLI 外层超时；本次报告成本 **$7.562946**，GLM 报告 267 项离线相关测试通过。Codex 独立复跑上述 20 项测试并对真实译文副本执行 EPUBCheck。累计已知 GLM 成本从 **$87.674451** 更新为 **$95.237397**；更早未返回成本的调用仍标未知。本轮源码、测试与文档改动保留在工作区，**未提交**。
- 全量 Python 回归：沙箱内 `TestClient` 门户在最小 FastAPI app 启动阶段停滞；沙箱外最小 `/ping` 对照返回 200，随后沙箱外全量 `.venv/bin/python -m pytest -q -rs` **1329 passed / 13 skipped / 225 warnings in 132.20s**。13 项跳过来自本机 Tesseract/tessdata、缺失的可选测试书和未配置的真实供应商 API Key；未发起项目云端翻译请求。
- 真实成品零重译排版：对上一项隔离副本调用 `export_layout_epub`，模型/翻译接口未参与；全部双语段落按“译文优先”重排，所选章节保持线性 spine 顺序，内部验证通过，源哈希不变，ZIP 无重复项，EPUBCheck 5.4.0 **0 错误/警告**。Calibre 7.6.0 转出 AZW3，反向转换退出码 0、目录只含所选章节；反向 EPUB 的 spine 将大量依赖文档列为线性项，可能包含原文依赖页面，Kindle 实际行为待设备验证。文件与日志位于 `/tmp` 隔离根。

## 2026-12-08 用户原始 EPUB 前端 Library 上传验收

- 运行于临时 E2E HTTP 服务 `127.0.0.1:32791` 和 `/tmp` 隔离根目录；从 Chromium `/next/library` 页面上传用户原始 EPUB，UI 显示上传完成，书库详情可打开。书名/作者元数据与目录均正确解析（具体书目信息不予记录）。
- 上传原件与落盘文件逐字节一致（SHA-256 前后核对一致，具体哈希值不予记录）。未发起翻译或模型调用，常驻 8723/8724 未触碰；浏览器、临时服务、测试副本与临时数据均已清理。该结果验证真实 Library 上传与元数据/目录解析，不代表翻译或 Kindle 实机验收。

## 2026-12-08 局部章节试译 EPUB 转 AZW3/MOBI 未选章节入 Kindle 线性阅读流修复

- 缺陷定位：`--only_filelist` 双语 EPUB 为满足 EPUBCheck RSC-011，把内部链接闭包中的未选文档（脚注页、书内目录页、相邻章节等）以 `linear="no"` 挂入 spine；Calibre 7.6.0 转 AZW3 时把这些文档拍平进线性阅读流——上一节记录的“反向 EPUB 大量线性文档”即此机制（选中章节链接到书内目录页，传递闭包把未选章节拉进包内）。
- 修复（两层）：写侧 `book_maker/loader/epub_loader.py` 的 `_prune_new_book_to_only_filelist` 现在在产物 manifest 登记包级标记 `mollibrary-partial-translation.json`（JSON 资源项，记录用户点选章节文件名；不用 legacy `<meta name=...>`——ebooklib reader 会把带前缀 name 解析错形，layout_export 重读重写会损坏 OPF）；`make_bilingual_book` 复制原书非文档资源时剥离旧标记，完整书输出保证无标记。读侧新增 `book_maker/partial_export.py`：`read_partial_selection` / `build_partial_kindle_input` 构建仅含选中章节 + nav + 封面文档 + 全部资源的 Calibre 专用临时 EPUB，被移除文档的 `<a>/<area>` 入链去掉 href 但保留锚文本，OPF manifest/spine/guide 同步裁剪，未登记的 stray 文档一并移除，NCX 原样保留。
- 端点接入：`webui/server.py` 的 `/api/outputs/export` 仅在源为 EPUB 且目标为 azw3/mobi 且读到标记时走临时输入路径（mkstemp 唯一命名于 `runs/exports/`，转换/失败/超时均 finally 清理，失败先清 stale 目标文件）；标记损坏/构建失败在转换前结构化报 `conversion_failed`，绝不动正本；无标记完整书、普通 EPUB 与其它格式维持原行为。不重译、不触碰翻译范围/Kindle reader/下载安装依赖。
- 测试：新增 `tests/test_partial_kindle_export.py` 18 例——离线：loader 标记写入（selected=点选集合）、完整书无标记、整书重译丢弃旧标记、ebooklib 重读重写后标记存活、标记损坏/异 schema 判定、Kindle 输入仅含选中章节+nav、锚文本保留与同页/外链/资源链接保留、封面文档保留、OPF/spine 裁剪、源哈希不变；端点：azw3 走临时输入并清理、无标记/非 Kindle 格式直转正本、转换失败清理半成品、标记损坏与垃圾 EPUB 转换前拦截。真机（`@pytest.mark.calibre`，本机 Calibre 7.6.0）：带标记合成书与 loader 真实产物 AZW3 回转 EPUB 均不含未选章节/依赖页文本且选中内容完好，端到端端点导出源哈希不变，无标记对照书回转仍含全部章节（原行为不变）。
- 验证命令与结果：`.venv/bin/python -m pytest tests/test_partial_kindle_export.py -q` **18 passed**；`tests/test_epub_only_filelist.py tests/test_epub_structure.py tests/test_webui_runs_versions.py` **71 passed**；`tests/test_layout_export.py tests/test_epubcheck_rsc_fixes.py tests/test_epub_bilingual_layout.py` **52 passed**；`tests/test_webui_api_style.py tests/test_webui_profiles.py tests/test_webui_scheduler.py` **121 passed**。边界：本修复经 Calibre 离线回转验证，未做 Kindle 实机验证；不提交不推送。

## 2026-12-08 局部 Kindle 导出补缺：脚注目标保留与空选择 fail-closed

- 缺口一（脚注丢失）：`build_partial_kindle_input` 把 linear="no" 依赖文档全部移除，选中章节引用的脚注/尾注页正文随之从 Kindle 成品消失，既有测试还错误断言脚注正文不应出现。修复：读侧只保留「选中章节直接引用、且 #fragment 目标元素带明确脚注/尾注语义」的文档——EPUB 3 `epub:type=footnote/endnote`、ARIA `role=doc-footnote/doc-endnote`（引用侧 noteref/doc-noteref 为常见配对，属性名同时兼容 html.parser 字面前缀与 lxml-xml 展开 URI 形式）；普通跨章/目录链接即使带 fragment、即使引用侧标了 noteref，只要目标元素无语义仍去掉 href 保锚文本。保留的脚注文档在 manifest/spine 中原位（linear="no" 不动，Calibre 拍平后正文可见），指向选中章节的回链保留，脚注文档自身指向未选章节的普通外链仍去 href——脚注保留不做传递闭包，未选章节不会被再次带入。
- 缺口二（空选择 fail-open）：`read_partial_selection` 对合法 schema + `selected: []` 返回空列表，端点 `if selection:` 判 falsy 后把原 EPUB 整本交给 Calibre。修复：`_marker_selection` 区分「无标记→None」与「有标记但 selected 缺失/非列表/空集合→ValueError」，另补标记 JSON 非 dict 的防护；新增 `_resolve_selection_to_members` 要求每个章节名映射到真实 XHTML manifest item 且在 spine 中，映射不到（包括部分可映射的混合列表）整体 ValueError；端点改 `if selection is not None:` 判断。转换器在标记异常时绝不启动，不存在回退原 EPUB 的路径。
- 测试：`tests/test_partial_kindle_export.py` 更新至 24 例——fixture 为脚注目标补明确语义（`epub:type="footnote"` 与 `role="doc-footnote"` 两条路径）、选中章节引用带 noteref/doc-noteref、目录页 fragment 锚点无语义仍排除；新增空标记/坏引用 fail-closed 读侧 3 例与端点 2 例（ebook-convert 零调用、无临时输入残留）、仅引用侧 noteref 不足以保留 1 例；真机 Calibre 用例改为断言脚注正文（含 ARIA 路径句）在 AZW3 回转 EPUB 中存在、未选章节与目录页不存在，loader 真实产物路径断言 c6 经闭包入包后仍被读侧排除。既有断言如实翻转（`SENT_NOTES` 由 "不出现" 改为 "出现"）。
- 验证命令与结果：`.venv/bin/python -m pytest tests/test_partial_kindle_export.py -q`（真机 Calibre 7.6.0 参与，代理 env 已清）**24 passed / 退出码 0**；`tests/test_epub_only_filelist.py tests/test_layout_export.py tests/test_epubcheck_rsc_fixes.py` **47 passed / 退出码 0**。范围仅 `book_maker/partial_export.py`、`webui/server.py`（判断与注释）、上述测试与本文档；loader 写侧零改动（写侧从不产出空标记：`retained` 为空时提前返回不写标记）。完整未标记书与普通 non-linear 附录行为不变；正本与源 EPUB 字节不改写；全程合成 fixture，未读取或发送用户书籍内容；常驻 8723/8724 未触碰。Kindle 实机验收仍待；不提交不推送。
- 本轮独立复验（用既有真实产物做本地内容指纹核对）：`tests/test_partial_kindle_export.py` **24 passed**；全量 pytest **1353 passed / 13 skipped / 233 warnings in 146.36s**。真实用户书籍双语 EPUB 经 Calibre 7.6 AZW3 往返：所选章节指纹全部存在、未选章节指纹均不存在、目录只含所选章节。明确本次为既有真实产物的本地内容指纹复验，**未做 Kindle 实机测试**，Kindle 实机验收仍待。本轮两笔 GLM-5.3-Flash 调用均成功，运行约 15m29s 与 8m26s，成本分别 **$5.850015** 与 **$3.575324**；进度记录调用成功，成本 **$0.694652**。已知累计 GLM 成本由 **$95.237397** 更新为 **$105.357388**。不提交不推送。

## 2026-12-08 真实双语成品 outputs_export 局部 Kindle 导出函数级验收（隔离 /tmp，无翻译调用）

- 运行方式：在独立 /tmp 环境直接调用生产 `webui.server.outputs_export()` 路由函数——本次是 Python 层直接函数调用，不是浏览器操作，也未发出真实 HTTP 请求；输入为既有真实双语成品（与同日 EPUBCheck 修复条目登记的隔离成品一致）的带标记临时副本，全程未上传书中文字或原书数据。
- 导出结果：端点读到 `mollibrary-partial-translation.json` 标记后构建 Calibre 专用临时 EPUB，Calibre 7.6.0 转换成功，函数返回 JSONResponse `status_code=200`，生成 AZW3，`duration_ms=4691`。
- 临时输入内容核对：转换器收到的临时 EPUB 恰只含所选章节与 nav，未选章节文档全部移除（日志记录的移除数一致）；所选章节均在转换输入中；临时 Kindle 输入在 finally 后已清理，无残留。
- 完整性与收尾：原真实 EPUB SHA-256 前后一致；全程未调用翻译或云端模型；常驻 8723/8724 未触碰；/tmp 测试根已删除。
- 验收范围（如实记录）：本项验证的是「读标记→建临时 Kindle 输入→Calibre 转换→清理」的端点函数级真实产物导出链路，不代表浏览器端到端或真实 HTTP 请求路径；未做 Kindle 实机验证，不宣称 Kindle 验收通过。
- 本条进度记录由 GLM-5.3-Flash 成功更新，调用成本 **$0.290064**；已知累计 GLM 成本由 **$105.357388** 更新为 **$105.647452**。

## 2026-12-08 真实双语成品 outputs_export 局部 Kindle 导出请求层验收（生产 FastAPI app + TestClient，隔离 /tmp，无翻译调用）

- 运行方式：使用生产 FastAPI app 挂载 TestClient，在独立 /tmp 数据目录实际发起 POST `/api/outputs/export` 请求——本次是 ASGI TestClient 内存内请求，覆盖真实路由注册、请求解析与响应序列化路径，比上述函数级直调更靠近请求层，但仍**不是浏览器操作，也不是网络监听服务**（未绑定端口、无真实网络往返）；输入为既有真实双语成品的带标记临时副本，全程未上传书中文字或原书数据。
- 导出结果：端点读到 `mollibrary-partial-translation.json` 标记后构建 Calibre 专用临时 EPUB，Calibre 7.6.0 转换成功，请求返回 **HTTP 200**，`duration_ms=4708`。
- 临时输入内容核对：转换器实际输入恰只含所选章节与 nav，日志记录的 `removed_docs` 数一致；selected docs 均存在于转换输入中。
- 完整性与收尾：正本与临时带标记副本哈希均在请求前后不变；finally 清除了临时 Kindle 输入，无残留；临时服务器完整走完 startup/shutdown 生命周期，测试根已删除。
- 全程无翻译或云端模型调用；常驻 8723/8724 未触碰。
- 与上述函数级验收条目**并列保留、历史不覆盖**（两轮独立运行，AZW3 字节数与 duration 的细微差异属正常）。验收范围仍如实限定：请求层证据不等于浏览器端到端 E2E，也不代表 Kindle 实机验证——**浏览器 E2E 与 Kindle 实机阅读流仍待验收**。
- 本条进度记录由 GLM-5.3-Flash 成功更新，调用成本 **$0.263449**；已知累计 GLM 成本由 **$105.647452** 更新为 **$105.910901**。

## 2026-12-08 真实浏览器出口验收：书籍详情→AZW3 导出/下载（生产 FastAPI 服务 + 静态前端，隔离 /tmp，无翻译调用）

- 运行方式：使用生产 FastAPI 服务与静态前端在隔离 /tmp 数据根真实监听回环端口，浏览器实际访问页面；测试根内复制了用户原 EPUB 与既有真实双语 EPUB（均以临时别名放置，全程不含书中文字发送）。
- 浏览器流程：实开 `/next/books/mollibrary-ui-export.epub`，详情页正常显示双语成品后点击 AZW3 导出，实际生产 `POST /api/outputs/export` 返回 **HTTP 200**，Calibre 7.6.0 生成并下载 `mollibrary-ui-export_bilingual.azw3`（`duration_ms=4647`，下载数据字节数与产物一致）。
- 页面健康：无 JS 错误、无非预期请求失败，请求仅到 loopback。Chrome 对 `/api/download` 记录的一条 `ERR_ABORTED` 是浏览器接管页面请求转为下载的预期事件，实际 download event 成功，非缺陷。
- 完整性与收尾：临时服务器 startup/shutdown 完整，/tmp 测试根已删除，原双语 EPUB hash 未变；全程未调用翻译/云端模型，常驻 8723/8724 未触碰。
- 验收范围（如实记录）：本项只验收浏览器端书籍详情→AZW3 导出/下载链路，**不等于完整上传/试译/翻译流程，也不等于 Kindle 实机验证**——两者仍待验收。此前函数级与 ASGI TestClient 请求层两条验收记录并列保留、历史不覆盖。
- 本条进度记录由 GLM-5.3-Flash 成功更新，调用成本 **$0.258733**；已知累计 GLM 成本由 **$105.910901** 更新为 **$106.169634**。

## 2026-12-08 Layout Studio 真实浏览器零重译排版导出与下载验收（生产 FastAPI 服务 + 静态前端，隔离 /tmp，无翻译调用）

- 运行方式：在隔离 /tmp 数据根启动当前生产 FastAPI 服务与静态前端，真实监听回环端口；浏览器实际访问 `/next/layout`（Layout Studio），页面内选择用户书籍双语成品（临时副本放置，全程未上传书中文字或原书数据）。
- 浏览器流程：点击 Create layout EPUB 后，生产 `POST /api/outputs/layout` 返回 **HTTP 200**，零重译生成排版 EPUB（临时别名文件名，大小不予记录）。
- 产物验证：结构验证 ok——文档/ID/内部链接计数与来源成品一致，双语段落对全部重排；通过 `/api/download` 下载返回 HTTP 200 且下载数据字节数一致。
- 完整性核对：源双语 EPUB 与用户原 EPUB 哈希导出前后均一致；全程未调用翻译或云端模型。
- 页面健康：浏览器 JS errors、意外请求失败、翻译请求均为 **0**；HTTP(S) 请求仅访问 loopback；EPUB reader 使用本地 blob scheme。
- 收尾：临时服务 startup/shutdown 完整，/tmp 测试根已清理；常驻 8723/8724 未触碰。
- 验收范围（如实记录）：本项是浏览器 UI 对真实书籍的排版导出/下载验证，**不是 Kindle 实机验收**——Kindle 实机阅读流仍待验收。
- 上述此前各条验收记录并列保留、历史不覆盖。
- 本条进度记录由 GLM-5.3-Flash 成功更新，调用成本 **$0.248841**；已知累计 GLM 成本由 **$106.169634** 更新为 **$106.418475**。

## 2026-12-08 常驻 8723 部署更新

- 确认常驻 8723 原进程 PID 3411445 的翻译任务为空闲、本地 `hymt2-local` 健康后，发送 SIGINT 正常退出，并按用户指定的 `bash webui/start_webui.sh` 从当前工作树重启。启动器复用 `.venv` 和既有本地模型，无依赖安装或模型下载。
- 重启后 `/api/info`、`/api/task/status`、`/api/local-model/health` 与 `/next/layout` 分别返回 HTTP 200、idle、healthy 与 HTTP 200。隔离 8724 未触碰，查询时任务已 completed（97/97）。未发起翻译任务；未提交或推送。

## 2026-12-08 翻译工作台成品呈现与排版试读直达（实现与离线/E2E 验证完成，改动未提交）

- 缺口：`TranslationStudioView` 此前只有任务进度与日志，任务完成后产出的双语 EPUB（正式/试译预览/排版版）没有任何页面内呈现，只能自行前往书籍详情页查找；与 `docs/MISSION.md` §3「试译结束可直接进入排版试读」不符。本轮补齐该用户流程闭环，不改动任何后端（`/api/outputs`、`/api/download` 均为既有接口，无 Python 改动）。
- 改动（均在 `webui/frontend-next/`）：
  - `TranslationStudioView.vue` 新增「翻译成品」卡片：按当前所选书过滤 `/api/outputs`（排除 `_bilingual_temp` 中间产物），逐行显示正式译文/试译预览/排版版徽标、体积、时间，提供 `/api/download` 下载链接与「排版试读」链接（仅 EPUB），卡片头提供书籍详情入口；任务状态从非 completed 进入 completed 时自动刷新列表（纯前端 watch，无轮询）；成品接口失败仅在本卡片显示错误，不影响页面其余功能。试译模式提示由「到书籍详情查看独立预览成品」改为「显示在下方成品区域」（中英文同步）。
  - `LayoutStudioView.vue` 支持 `?source=<成品名>` 预选导出源，仅首次加载生效；排版导出成功后清除该查询参数，避免阅读器 remount 时被旧参数拉回原文件而非新排版版。
  - `EpubReaderPanel.vue` 新增可选 `initialName` prop：父组件与面板各自异步加载 outputs，存在「面板先返回、prop 尚未就绪」的真实竞态；实现为 pending 名与可用列表都就绪后一次性消费（watch prop 变化 + 加载后尝试应用），找不到指定名时保持原回退行为。
- 回归验证（全部实际运行）：
  - 新增 `tests/translation-studio-view.test.ts` 6 项——徽标/下载 href/三个排版链接、跨书与 temp 过滤及非 EPUB 无排版链接、空态、completed 刷新（outputs 调用 2 次）、非完成态不刷新、成品接口失败降级；挂载使用 memory history 真实 router 以解析 RouterLink href。
  - `tests/epub-reader-panel.test.ts` outputs mock 改为可变列表，新增 4 项 initialName 用例（指定选中、缺失回退、默认最新、prop 晚于列表到达的竞态）。
  - `e2e/translate-chapters.spec.ts` 两处试译提示文案断言更新为新文案；新增成品呈现用例：拦截 `/api/outputs` 返回两个成品（被链接指向的不是第一个，保证预选与默认回退可区分），断言成品卡片、下载 href、点击「排版试读」跳转 `/next/layout` 后导出源下拉与阅读器文件均按 `?source=` 选中目标成品；任务启动端点被拦截，绝不启动翻译。
  - 结果：`npm run typecheck`、`npm run typecheck:e2e` 退出码 0；完整 Vitest **14 files / 104 passed**；`npm run build` 通过；完整 `npm run test:e2e` **12 passed (40.7s)**（含生产构建、9 路由 144 组合响应式矩阵）；`git diff --check` 对本次触碰文件通过。
- 边界（如实记录）：浏览器用例全部拦截任务启动端点，本轮无任何真实翻译/模型调用；成品下载与排版跳转未在真实后端数据上重复走浏览器（书籍详情成品列表与排版导出链路此前已有真实产物验收）；常驻 8723/8724 全程未触碰。不提交不推送。
- 本次 Claude Code / GLM-5.3-Flash 调用正常完成（`stop_reason=end_turn`、`is_error=false`、退出码 0、111 轮），GLM API 时长 **688.5 秒**，完整 CLI 会话 **903.6 秒**，成本 **$6.802880**；未设置 CLI 外层超时、权限拒绝 0。累计已知 GLM 成本由 **$106.418475** 更新为 **$113.221355**；历史未知成本仍未知。

## 2026-12-08 章节选择器整书标题冒充章节名修复（parse_epub 改用 TOC 条目标题，未提交）

- 缺陷与根因（用户真实书复现）：Translation Studio 章节选择器中全部章节显示标题都重复为书名，而文件值正确。根因：`webui/server.py` 的 `parse_epub()` 对每个 ITEM_DOCUMENT 先取 h1-h3、再回退 XHTML `<title>`，该书各文档 `<title>` 均为整书标题且无可用 heading，书名由此冒充了每个章节名；该函数本已返回 nav/NCX 构建的 `toc` 树但未用于章节命名。
- 改动（仅 `webui/server.py` 后端，无前端改动，无翻译逻辑改动）：新增 `_toc_chapter_titles()`——把 TOC 条目 href 切 `#fragment`、百分号解码、normpath 后，与章节 `file_name`（ebooklib unquote 后的 OPF 相对路径）做 精确/前后缀/唯一 basename 匹配，兼容 nav（ebooklib 已按 nav 所在目录归一化）与 NCX（raw `src` 相对 NCX 目录）两种坐标系；同一文档被多个条目指向取 TOC 顺序首个。`parse_epub()` 标题回退链改为：TOC 条目标题 → h1-h3 heading → 与整书标题（casefold 比对）不同的 `<title>` → 章节文件名 stem，重复整书标题不再作为章节名回退。`chapters[].file_name`（章节选择/only_filelist 的文件值）、`paragraphs` 与 `toc` 树输出逐字不变。
- 回归测试（新增 `tests/test_parse_epub_chapter_titles.py`，3 项，全部合成 EPUB，不含用户书籍内容）：EPUB3 nav 覆盖嵌套 Section 下带 `#fragment` 的章节链接、全文档重复 `<title>`=书名、`%20` 编码 href、nav 与 OPF 不同目录的相对 href、同文档双条目取首个、无 TOC 覆盖文档的 heading/不同 `<title>`/文件名 stem 三级回退（含 nav 自身文档），并断言 `file_name` 集合逐字不变、`toc` 树结构不被改写；EPUB2（仅 NCX）覆盖 raw `src` 带 fragment 匹配；另挂载生产 `/api/books/toc` 路由做端点层断言。
- 验证（全部实际运行，`.venv/bin/python`，已清代理 env）：新测试 3 项通过；`tests/test_webui_books_flow.py` 7 项通过；相关套件 `test_webui_profiles/test_webui_scheduler/test_epub_only_filelist/test_layout_export/test_epubcheck_rsc_fixes/test_partial_kindle_export` 合计 164 项通过；全量后端 `pytest tests/` **1356 passed / 13 skipped**（143 秒，退出码 0）。`git diff --check` 对本次触碰文件（`webui/server.py`、新测试文件）干净；仓库中其他在途修改的既有 trailing-whitespace/CRLF 告警不属本次改动，未触碰。另用一次性 /tmp 脚本（已删）验证 TOC href 带 `EPUB/` 目录前缀 + `../` 相对形式的命中。
- 真实书只读复核：修复后直接调用 `parse_epub()` 解析用户原 EPUB（未把正文发送给 GLM），全部文档解析正常；所选章节显示各自的独立章节标题（不再冒充书名，具体标题不予记录），章节文件值逐字正确。
- 本地真实 UI 快速试译：将该 EPUB 经 `/api/books/upload` 放入 8723 当前配置的书库（HTTP 200）；Translation Studio 浏览器请求明确为 `model_source=local`、`source_language=en`、`language=zh-hans`、`test=true`、`test_num=3`、`only_filelist` 指向所选章节文件，只调用本机 `hymt2-local`，未调用云端翻译 API。任务完成 **3/3，exit_code=0**，生成 `*_bilingual_preview.epub`；源文件 SHA-256 不变。`validate_epub` 对预览报告 **0 errors/warnings**，所选章节恰有 3 个 `bilingual-translation` 块。工作台显示成品；点击 “Open in Layout Studio” 后，排版源和阅读器都预选该预览 EPUB，页面错误 0。
- 部署：先确认 8723 翻译/文档任务 idle、调度器禁用、`llama-server` 独立运行；按用户指定 `bash webui/start_webui.sh` 重启 8723，复用现存 `hymt2-local`，未安装依赖或下载模型。重启后 `/api/local-model/health` healthy、翻译任务 idle，实时 `/api/books/toc` 返回上述正确章名；生产 `/next/translate` 浏览器中手动选择该书后，全部章节选项标题均正确、文件值未变（只读核验，不启动任务）；8724 未触碰。
- GLM-5.3-Flash 定向修复调用正常结束（`stop_reason=end_turn`、`is_error=false`、退出码 0、权限拒绝 0），GLM API 时长 **356.5 秒**、成本 **$2.503113**，无 CLI 外层超时。累计已知 GLM 成本由 **$113.221355** 更新为 **$115.832443**（含本轮无源码“你好”连通性探测 $0.107975）；更早未知成本仍未知。
- 边界（如实记录）：真实试译仅覆盖所选章节开头若干段，不代表所选章节或全书重新翻译，也不等于 Kindle 实机验收；TOC 缺失或自身条目全都误写书名时，按 heading/非重复 `<title>`/文件名 stem 回退。改动未提交或推送。

## 2026-12-08 Translation Studio 选定章节完整试译与 GLM 连通性复核

- GLM 连通性：本机已有一个存活的 Claude Code 交互进程（PID 3321796），但它在终端等待输入，没有子进程或 GLM 网络连接，故当时并未执行模型请求。另以 `claude -p --output-format json` 发出无源码的简短问候探测；GLM-5.3-Flash 返回“你好”，`stop_reason=end_turn`、`is_error=false`、退出码 0，API 时长 2.5 秒、成本 **$0.107975**。stderr 的 `[claude-code:unrecognized_model]` 是本机诊断，不影响成功结果；未设置 CLI 外层超时。
- 真实前端闭环：使用 Translation Studio、`model_source=local` 和 `hymt2-local` 翻译用户原 EPUB 的指定章节（`only_filelist` 指向所选章节 XHTML），不请求 GLM。Run 完成 **全部段落、exit_code=0**；产出 canonical 双语 EPUB。浏览器工作台显示产物并可直达 Layout Studio，排版源已选该成品、页面错误 0。
- 产物核验：`validate_epub(output, source_epub_path=source, keep_only_docs=selected)` **PASS**（0 errors/warnings）。所选章节均有中文段落且逐章对齐；其余章节中文段落数均为 0，且逐章提取文本与源 EPUB 完全一致。用户原书 SHA-256 未变化。不提交、不推送。

## 2026-12-08 设置页真实配置导出导入往返验收与运行环境读数（常驻 8723）

- 往返验收：在常驻 8723 设置页真实导出配置 JSON 后，将同一 JSON 原样导回 8723，toast 为「已导入支持的设置，原有凭据保持不变」。导出文件 schema 1、不含 `api_key` 字段；导入后 `model_source`、`translation_profile` 与云端 base/model/style 均与导出内容一致，cloud key 仍不存在（导入未引入任何密钥）；翻译任务状态 completed。此前 Phase 5.3 记录的「真实用户配置文件往返仍待验收」缺口就此关闭。
- 同轮运行环境读数（常驻 8723）：Calibre 7.6、PyMuPDF、RapidOCR 与本机 `hymt2-local` 可用；EPUBCheck 因 Java runtime missing 报不可用；Tesseract 未安装；「打开目录」因服务进程无 `DISPLAY`/`WAYLAND` 不可用，与既有记录一致。
- 边界（如实记录）：Kindle 实机、真实用户扫描 PDF、Model Hub 配置下的真实云供应商连接、有图形桌面的目录打开与常驻 EPUBCheck Java/JAR 配置仍为外部待验收项；本机 Claude Code/GLM 连通性探测（`claude -p --output-format json` 正常返回「你好」、exit 0、`is_error=false`、`stop_reason=end_turn`、API 2501ms、成本 $0.107975；host 上另一交互 Claude 进程当时仅在 TTY 等输入、无网络请求）只是开发辅助链路验证，不得记为 Model Hub 云供应商验收。
- 成本账：上述探测的 $0.107975 已计入同日「章节选择器」条目的累计已知 GLM 成本，不重复累加；本次文档更新调用使用 GLM-5.3-Flash，15 轮、API 用时 217.827 秒、成本 $1.552943、exit 0 且无权限拒绝。累计已知 GLM 成本更新为 **$117.385386**；历史未返回的调用成本仍记未知。不提交、不推送。


## 2026-12-08 便携 EPUBCheck 部署与真实书籍排版校验（常驻 8723）

- 本地运行时：使用先前已缓存并按官方元数据核对 SHA-256 的 Temurin JRE 17.0.21.1 与 W3C EPUBCheck 5.4.0，放入已由 `.gitignore` 忽略的 `webui/.llm-cache/epubcheck-runtime/`；没有把二进制加入源码改动。两个启动脚本新增可选自动发现逻辑：Linux/macOS 脚本在 PATH 找不到 Java 时使用本地 Java；两脚本仅在 `BBM_EPUBCHECK_JAR` 为空且本地 jar 存在时设置 jar。Windows `.bat` 当前主机未实跑，文件仍保持 ASCII/CRLF。
- GLM-5.3-Flash 仅改 `webui/start_webui.sh`、`webui/start_webui.bat`。独立审阅 diff 后，`bash -n webui/start_webui.sh` 通过，未运行测试。
- 常驻部署：先确认 8723 翻译任务 completed、文档任务 idle、调度器关闭且队列为空；用 `env -u JAVA_HOME -u BBM_EPUBCHECK_JAR BBM_WEBUI_HOST=127.0.0.1 BBM_WEBUI_PORT=8723 bash webui/start_webui.sh` 平滑重启。启动器复用 `.venv` 与既有 `hymt2-local`，自动导出本地 Java/JAR 环境变量；8723 `/api/info` 返回 `{available:true, java:true, found:true, version:"5.4.0", source:"jar"}`。翻译/文档任务继续 idle、调度器 disabled；8724 与共享 `llama-server` 未停止或改动。
- 真实书排版：经 8723 `POST /api/outputs/layout` 对用户书籍 canonical 双语 EPUB 生成排版成品（成品文件名含书目信息，不予记录）。响应报告 EPUBCheck 5.4.0 `available=true, checked=true, ok=true`。随后独立 `validate_epub(output, source_epub_path=source)` **PASS**：0 errors/warnings；来源双语 EPUB SHA-256 前后相同。
- 边界：这关闭当前 Linux 8723 的 EPUBCheck Java/JAR 缺口；运行时留在本地忽略缓存中，不属于源码提交。Kindle 实机、真实用户扫描 PDF、Model Hub 真实云供应商连接、有图形桌面的目录打开与私有书籍简繁输出验收仍待外部条件。
- GLM 调用：`stop_reason=end_turn`、`is_error=false`、exit 0、权限拒绝 0；API 69.987 秒、7 轮、成本 `$0.467709`。累计已知 GLM 成本更新为 **$117.853095**；历史未返回成本仍未知。不提交、不推送。

## 2026-12-08 常驻 8723 扫描 PDF 夹具端到端验收（上传→OCR→逐页人工校正→建书→下载→清理）

- 运行方式：使用仓库合成夹具 `tests/fixtures/sample_scanned.pdf`（4 页，553,252 字节，SHA-256 `fa91f15dd252ee04b26602b4172bd6ffbd82efca91e7db73203652045b9461f7`）经常驻 8723 的 `POST /api/doc/upload` 上传；`/api/doc/analyze` 识别 4 页 scanned；`/api/doc/start` 采用页面默认 auto profile/parser/OCR、AI proofreading disabled。
- OCR 结果：RapidOCR 新识别 **4/4 页**，逐页块数 **2/12/15/15**，日志页平均 confidence **0.9967/0.9969/0.9991/0.9978**。Quality report **score 100 / pass**、0 warnings、0 errors；机器将 3 页标为阅读顺序低置信度待检查。
- 人工逐页校正：主控逐页查看 4 张原图和 OCR 块，发现封面作者 OCR `测试作者著` 与图片中可见空格不符，通过 `PUT /api/doc/correction` 修为 `测试作者 著`；其余三页逐块顺序与文本核对无误。4/4 页经 `PUT /api/doc/page_status` 标 approved，机器低置信标记仍保留。
- 建书与产物验证：`POST /api/doc/build` 使用复核结果生成 `sample_scanned.epub`（**14,767 字节**）；修正文本 `测试作者 著` 已进入成品，旧写法 `测试作者著` 不在成品；`validate_epub` **PASS**（6 docs、24 IDs、4 internal links、0 errors/warnings）；`/api/doc/download` 返回 14,767 字节、`application/epub+zip`。
- 清理与完整性：`DELETE /api/doc/document?id=...&purge=1` 清除本次上传副本与输出，文档列表恢复 0；仓库原始 fixture SHA-256 复核仍为 `fa91f15dd252ee04b26602b4172bd6ffbd82efca91e7db73203652045b9461f7`。全程未调用翻译模型或云端 API。
- 边界（如实记录）：本项是仓库合成扫描夹具在常驻 8723 上的文档端到端链路验收，**不等于用户真实扫描 PDF 的 OCR 质量验收，也不等于 GUI 浏览器逐页校正页操作验收**；外部待验收项「真实用户扫描 PDF」仍保留。
- 成本账：本次文档更新调用使用 GLM-5.3-Flash，`stop_reason=end_turn`、`is_error=false`、exit 0、权限拒绝 0；API 用时 35.466 秒、5 轮、成本 **$0.469984**。累计已知 GLM 成本更新为 **$118.323079**；历史未返回成本仍未知。不提交、不推送。

## 2026-12-08 Model Hub 真实 GLM 云端验证与 Anthropic 兼容分支 text=None 修复（常驻 8723，临时 key 未持久化）

- 运行方式：对常驻 8723 的 `POST /api/models/fetch` 使用仅存在于当前调用环境、未写入任何配置文件的 GLM key（open.bigmodel.cn），成功返回 **13 个模型**（含 `glm-5.3-flash`）。key 只随当次请求传入。
- 缺陷暴露与修复：首次真实 `POST /api/model/verify` 失败——Anthropic 兼容端点返回的 content block 可能 `text=None`，`"".join(b.text for b in blocks)` 直接抛 TypeError。修复 `webui/server.py` 的 Anthropic 分支为只拼接 `isinstance(text, str)` 的文本块，`text=None` 与缺失 text 的块跳过；全部块均无文本时仍走既有的清晰「无译文」失败路径。
- 新增离线回归（`tests/test_webui_server_endpoints.py`，fake 客户端整体替换 `create_anthropic_client`/`fetch_anthropic_model_ids`，零网络、零真实配置）两项：mixed `text=None`/字符串/缺失 text 块时 verify 成功且只拼接字符串文本块；所有块均无 text 时报告清晰的 translate 失败而非抛异常。
- 独立 diff review 与 `git diff --check` 通过；沙箱外 `pytest -k anthropic` → **2 passed / 26 deselected**。
- 修复后以同一临时凭据重新真实 verify 成功：`model_list_ok=true`（13 models）、`translate_ok=true`，`glm-5.3-flash` 将 "Hello." 译为「你好。」，耗时 1767ms。
- 凭据与持久化边界（如实记录）：verify 前后 `GET /api/config` 均为 `api_key_set=false`、`api_base`/`model_name` 为空、`model_source=cloud`；key 未写入 `config.json` 或 `cloud_profiles.json`。本项证明的是 live API 的 provider/model-list/translation 真实路径，**不声称已保存用户 cloud profile**——常驻 Model Hub 云端配置仍为空，用户自行保存云端 profile 的操作验收仍待。
- 补记（真实页面 UI 验收）：随后在常驻 8723 的真实 Chromium `/next/models` 页面临时填写 Anthropic API Base、GLM key 与 `glm-5.3-flash`，点击 `Verify with a short translation`：HTTP 200、`model_list_ok=true`（13 models）、`translate_ok=true`（1297ms），样本文本译为「今天天气很好。」，前端 `pageErrors=0`。验证后 `GET /api/config` 仍为 `api_key_set=false`、`api_base`/`model_name` 为空、`model_source=cloud`；全程未点击 Save、未创建/切换服务商 profile、未启动翻译任务。至此明确：此前直接 API 请求与这次页面 UI 两条路径均未持久化 key。
- 成本账：本次源码修复调用 GLM-5.3-Flash 成本 **$0.789514**（此前累计已知 **$118.323079** → 新累计 **$119.112593**）；加计两次进度文档 GLM 调用 **$0.968222** 与 **$0.367264** 后，当前累计已知成本 **$120.448079**。本次 Model Hub 页面 verify 的 translate API 不返回 token/cost 用量，无法精确计价，记未知；历史未返回成本的调用仍标未知。不提交、不推送。

## 2026-12-08 zh-hans 译文写出侧 OpenCC t2s 简体规范化（提示层之外的第二道防线）

- 动机：仅靠提示层约束不能保证 zh-hans 输出全为简体（真实书籍本地模型运行仍有数千繁简变体差异）。本轮在 EPUB 译文的统一写入点对译文做标准 OpenCC t2s 转换（单字表 + 词组表，词组转换保留：藉口→借口、憑藉→凭借，乾隆 等专名受词组表保护不被误转）；提示层修复原样保留，判别函数 `is_simplified_chinese_target` 唯一真源迁至新模块 `book_maker/simplified_chinese.py` 并由 `base_translator` re-export，所有既有导入路径不变。
- 硬边界：只转换译文文本——源文节点、脚注原文、原书其余内容不经转换；zh-hant/繁体与其他目标语言逐字不变（helper 从 `translate_model.language` 判别，未启用时 `normalize_translation` 原样返回）；HTML 结构不变。检查点内保存原始译文、写出点转换，因此旧检查点 resume 回放即自动获得规范化，且该开关不进配置指纹（不失效既有检查点）。
- 覆盖路径：`helper.insert_trans`（单段整插/合并早退路径之外的全部写入）与 `insert_segment_pairs`（分段配对）在方法入口规范化；合并段落路径因译文先写进 `p.string` 且 insert_trans 会因相等早退，在赋值之前规范化（含检查点回放臂）；累积批量 `translate_paragraphs_acc→deal_new/deal_old` 与 `batch_use_flag` 单段写均汇入 insert_trans。
- 依赖：新增 `opencc==1.1.9`（pyproject.toml + requirements.txt）。钉版理由：官方 OpenCC（Apache-2.0）1.4.x 线不再提供 Python 3.9 wheel，与项目 floor >=3.9 冲突；1.1.9 提供 CPython 3.9–3.12 的 Windows/Linux/macOS x86_64 wheel；Python 3.13 与非 x86_64 组合的安装未验证。转换器模块级惰性单例复用（词典不按段重载）；初始化/转换失败抛 `SimplifiedConversionError` 并经 make_bilingual_book 通用异常路径中止当前 EPUB 翻译（进度检查点保留），绝不静默退回繁简混杂字形。
- 测试：新增 `tests/test_simplified_chinese_output.py` 14 项（典型字与词组转换、转换器复用、缺依赖 fail-closed、insert_trans 源节点不变、繁体/french/None 逐字不变、分段配对逐段转换、合并段落赋值前转换、合并检查点回放臂、累积批量路径、batch_use_flag 单段写、完整 make_bilingual_book 正常写出 + 真实检查点 resume 回放写出、转换失败中止 exit(1)）；本次实际独立复跑 `test_simplified_chinese_output.py` + `test_simplified_chinese_prompt.py`：**38 passed (5.99s)**；改动文件 `py_compile`、CRLF-aware diff-check 通过。另启动的六文件 100-case 交叉集运行至 72% 后卡在既有 TTC 字体嵌入排版测试近 10 分钟，已中断，未将其记为通过；全量套件未运行。改动未提交。
- 边界（如实记录）：`tests/test_webui_profiles.py::test_custom_prompt_without_source_placeholder_still_works` 曾在当前工作树为红，原因是该用例旧断言写死了「约束后置」顺序，与回环 api_base 的本地简体字形约束前置设计（chatgptapi 对回环启用 `before_source=True`）不一致——并非 provider 改动冲突；现已按实际行为更新该断言（确认约束位于模板之前、原模板正文完整保留在后、auto/french 源语言不会插入模板）；与本轮改动无关（本轮未触碰任何 translator provider 文件，18 项提示层测试全过）。用户书译文写出侧复验：使用此前已完成的本地模型译文副本，未再次调用模型，只对全部译文块运行 OpenCC t2s；简体字形差异由数千级降至极少量残余（集中在少数常用字形对），提示标记 0。转换后 EPUB 通过结构验证（0 errors/warnings）与 EPUBCheck 5.4.0；源文件 SHA-256 未变。产物存于被 gitignore 排除的 test_books/。这验证的是既有译文的写出侧规范化结果，不是使用新代码重新调用模型的完整 CLI 实跑。
- 后续完整回归（2026-12-08）：本条为完整测试完成结果。此前旧顺序断言（`test_custom_prompt_without_source_placeholder_still_works`）已按实际行为修正；随后以完整命令 `.venv/bin/python -m pytest tests/ -q -rs` 跑完全量测试套件，最终结果 **1375 passed、13 skipped、242 warnings、159.05s，exit 0**。13 个跳过项的原因仅为：PyMuPDF OCR/Tesseract 组件缺失、两个可选测试样书缺失、未配置真实服务商 API Key，无其他跳过。早先中断于 72% 的六文件 100-case 交叉集运行不计为通过，以本次全量结果为准。

## 2026-12-08 zh-hans 本地模型单段 CLI 实跑（make_book.py × hymt2-local，/tmp 合成 EPUB 单段落）

- 实跑方式：使用项目 `.venv` 的 `make_book.py`，对 /tmp 合成 EPUB 的一个段落真实调用本机 `hymt2-local`（zh-hans）。源书仅为 /tmp 合成数据；未改动用户书籍，未调用 GLM 或任何云翻译 API。
- 译文输出：该段译文为「治疗室很安静，窗户是开的。」；OpenCC t2s 写出侧规范化对该输出幂等——本次译文原本已是简体，转换未改变任何字符。
- 产物验证：`validate_epub`（带源书与仅章节裁剪参数）**PASS**：2 docs、1 id、1 internal link、0 errors、0 warnings。
- 结束状态：8723 翻译任务 idle；8724 仅做只读检查，未改变任何状态。不提交、不推送。

## 2026-12-08 EPUB 阅读器安全策略与书库下载路径边界回归

- 范围：本次改动仅限测试侧——在 `tests/test_webui_books_flow.py` 新增两项书库下载 API 路径边界测试，并为既有 EPUB reader 安全测试补上 CSP allowlist 断言；没有修改任何生产实现。
- 书库下载路径边界（`tests/test_webui_books_flow.py` 的隔离 `/api/download` 测试）：`../../outside.epub` 返回 404；书库内指向目录外文件的符号链接返回 400；两类响应均不包含外部哨兵内容。
- EPUB 阅读器安全策略（`webui/frontend-next/tests/epub-reader.test.ts`）：进一步断言 CSP 中 `script-src`/`object-src`/`frame-src` 均为 `none`、`img-src` allowlist 严格只有 `data:` 与 `blob:`；现有脚本/事件处理器/危险链接清理测试全部保留。
- 实际复跑结果：`tests/test_webui_books_flow.py` **9 passed（8 warnings）**；Vitest EPUB reader 测试文件 **5 passed**；两个文件 `git diff --check` 干净。
- 边界（如实记录）：越界外部文件与哨兵内容全程以 pytest `tmp_path` 合成，未访问用户文件。不提交、不推送。

## 2026-12-08 Phase 6 部署只读复核（本机 8723 与 8724 入口、深层路由与静态资源可达性）

- 本轮对本机 8723 与 8724 两个常驻服务做只读 HTTP 实测：`GET /api/info` 均为 HTTP 200；`/next/`、`/next/library`、`/next/translate`、`/next/models`、`/next/schedule`、`/next/layout`、`/next/monitor`、`/next/documents`、`/next/settings`、`/next/books/audit-check` 十条深层路由均返回 200 `text/html`。
- 两服务的 `/next/` HTML 均引用同一组前端构建产物 `index-CoXhu88q.js` 与 `index-DliOeT_V.css`，二者在 8723 与 8724 上均返回 HTTP 200（`text/javascript` / `text/css`）。
- 边界（如实记录）：以上结果只证明当前部署的入口、深层路由与静态资源可达，**不替代浏览器交互验收**；本轮没有运行代码测试。未改动任何状态或配置，不提交、不推送。

## 2026-12-08 Docker 发布验证烟测（本机构建镜像、临时容器隔离启动与容器内路由探测）

- Docker Engine 29.10.1；`Dockerfile.webui` 本机构建成功，镜像标签 `mollibrary-webui:codex-acceptance-20261208`（首次构建因基础镜像元数据请求超时失败，显式拉取基础镜像 `python:3.10-slim` 后重跑通过）。
- 以 `docker run --rm` 启动临时容器 `mollibrary-ui2-acceptance-20261208`，未映射任何宿主机端口；经 `docker exec` 在容器内以 Python urllib 探测 `http://127.0.0.1:8723`，`/api/info`、`/next/`、`/next/layout` 三个端点均为 HTTP 200；容器随后正常停止（退出码 0）并自动删除。
- 镜像内容检查：对已构建镜像以 `docker run --rm --network none`（无网络）临时运行并检查容器内 `/app`：`config.example.json` 与 `prompt_template_sample.txt` 存在；`config.json`、`cloud_profiles.json`、`webui/local_model.json`、`test_books`、`doc_library`、`webui/.llm-cache` 均不存在。检查只判断路径是否存在，没有读取任何密钥或书籍内容，容器自动删除。该结果补充验证了 `.dockerignore` 对密钥、本地模型配置、测试书、文档库与缓存的构建排除效果。
- 边界（如实记录）：本轮仅为容器构建与隔离启动/路由烟测，**不替代容器持久化挂载、真实翻译、Kindle 实机或生产部署验收**；本轮未运行代码测试。仅追加本节文档，不提交、不推送。

## 2026-12-08 运行态只读复核（8723 与 8724 `/api/info`、`/api/config` 当前读数）

- 本轮对 8723 与 8724 两个常驻服务做只读 HTTP 实测：`GET /api/info` 与 `GET /api/config` 均返回 HTTP 200。
- 运行环境读数：两服务 `local_open=false`，原因均为无 `DISPLAY`/`WAYLAND_DISPLAY`（图形桌面目录打开仍不可用）；Calibre 7.6.0 两边均可用；EPUBCheck 仅 8723 可用（5.4.0，Java 可用），8724 因 `java_missing` 无 EPUBCheck。
- 模型配置读数：两边 `model_source=cloud`，但 `api_key_set=false` 且 `api_base`/`model_name` 均未设置。
- 边界（如实记录）：以上为**当前运行状态快照**，此前 2026-12-08 以仅当次调用有效的临时 GLM key 完成的真实云 API 连通性验证**不能**描述为已保存的云端 profile——常驻云端配置当前确实为空。本轮未读取或记录任何密钥值，未改动配置、任务或计划，未运行代码测试。仅追加本节文档，不提交、不推送。
- 追加本轮实际回归结果（沙箱外执行）：`.venv/bin/python -m pytest tests/test_webui_cloud_profiles.py tests/test_webui_profiles.py -q`，结果 **57 passed、10 warnings、1.96s**。两组测试均用 pytest `tmp_path` 隔离配置目录，覆盖命名 profile 的持久化与切换、旧平铺配置到命名 profile 的迁移与同步、API key 的掩码显示/留空保留/显式清除等行为。边界（如实记录）：这组回归只验证配置层逻辑与测试隔离，**不等价于真实供应商连通性验证，也不代表已配置或持久化任何云端凭据**——常驻服务的云端 profile 当前仍为空（见上文 `/api/config` 读数）。仅追加本条文档，不提交、不推送；未新增、计算或更新任何 GLM 成本、累计、费用或 token 统计。

## 2026-12-08 EPUB validator 协议相对外链修复（`_resolve_internal_link` netloc 判定）

- `book_maker/epub_validator.py` 的 `_resolve_internal_link()` 由仅判断 `parsed.scheme` 改为 `parsed.scheme or parsed.netloc`：`urlsplit()` 后带 netloc 的协议相对 URL（如 `//example.invalid/path`，scheme 为空但 netloc 非空）现在被正确识别为外链，不再误报 `BROKEN_INTERNAL_LINK`。
- `tests/test_epub_structure.py` 新增回归：协议相对外链不再触发 `BROKEN_INTERNAL_LINK`，同时确认 `#missing` 悬空锚点仍被判为错误。
- 独立复跑 `.venv/bin/python -m pytest tests/test_epub_structure.py -q`：**38 passed、43 warnings、7.09s**；指定两文件（`book_maker/epub_validator.py`、`tests/test_epub_structure.py`）diff check 通过。
- 边界（如实记录）：本轮仅修复 validator 的内链/外链判定并补测试，**不替代真实样书全量验证或 EPUBCheck 实测**。仅追加本节文档，不提交、不推送；未新增、计算或更新任何 GLM 成本、累计、费用或 token 统计。

## 2026-12-08 最终验收报告中两个可复现网络/EPUB误报修复（协议相对外链误报断链 + no_proxy 方括号 IPv6 双重括号 InvalidURL）

- 本节合并记录最终验收报告之后复现并修复的两个误报问题；两项均只改对应源码与其测试文件，并通过对应文件 diff check。
- 修复一（EPUB 协议相对外链被误报为内部断链）：`book_maker/epub_validator.py` 的 `_resolve_internal_link()` 外链判定由仅看 `parsed.scheme` 改为 `parsed.scheme or parsed.netloc`——`urlsplit()` 后 netloc 非空的协议相对 URL（如 `//example.invalid/path`，scheme 为空但 netloc 非空）现按外链放行，不再误报 `BROKEN_INTERNAL_LINK`。`tests/test_epub_structure.py` 新增回归 `test_validator_ignores_protocol_relative_external_link`，并同时断言 `#missing` 悬空锚点仍被判为错误。独立复跑 `.venv/bin/python -m pytest tests/test_epub_structure.py -q`：**38 passed、43 warnings、7.09s**。
- 修复二（no_proxy 方括号 IPv6+端口被双重包裹致 httpx `InvalidURL`）：`book_maker/network_policy.py` 的 `_no_proxy_mount_pattern()` 曾把 `[::1]:8724` 整体剥括号后重新包成 `all://[[::1]:8724]`，httpx `Client(mounts=...)` 在创建阶段即抛 `InvalidURL`；现改为解析方括号边界，IPv6 字面量保持 `[host]:port` 形态（`all://[::1]:8724`），未闭合、嵌套括号、空括号、`]` 后跟非 `:端口` 等非法形式返回 `None` 不构造坏 mount，普通主机名带方括号的行为不变。`tests/test_network_policy.py` 新增回归覆盖合法/非法 bracketed IPv6 各形态、`_env_proxy_map` 与 `get_http_client_config` 全链路 mount 生成，以及真实 `httpx.Client` 构造。独立复跑 `.venv/bin/python -m pytest tests/test_network_policy.py -q`：**22 passed、10 warnings、3.41s**。
- 边界（如实记录）：本轮改动范围仅为上述四个文件（`book_maker/epub_validator.py`、`tests/test_epub_structure.py`、`book_maker/network_policy.py`、`tests/test_network_policy.py`）与本进度文档。仅追加本节文档，不提交、不推送；未修改历史 FINAL_ACCEPTANCE_REPORT，未新增、计算或更新任何 GLM 成本、累计、费用或 token 统计。

## 2026-12-08 集成回归与部署刷新（全量测试 + 8723 原地重启 + 镜像重建验证）

- 全量测试回归：针对上述 EPUB validator 协议相对外链修复与 no_proxy 方括号 IPv6 修复，沙箱外执行 `.venv/bin/python -m pytest tests/ -q -rs`，结果 **1379 passed、13 skipped、242 warnings、165.38s**。13 个跳过项原因仅为：缺 PyMuPDF/Tesseract OCR 能力、可选测试书籍缺失、真实 provider API key 未配置，无其他跳过。
- 8723 原地重启：重启前确认 task state=idle；仅向原 8723 Python PID 发送 SIGINT 正常退出，随后用 `bash webui/start_webui.sh` 从当前工作树重新启动，复用 `.venv` 与已运行的本地 Hy-MT2 服务（未触碰常驻 8723 之外的 llama-server 进程）。重启后实测 `/api/info`、`/next/`、`/next/layout`、`/api/local-model/health`、`/api/task/status` 均 HTTP 200；本地模型 healthy，任务 idle。未启动任何翻译、未改动配置、未创建计划；8724 全程未触碰。
- 镜像重建与容器内验证：用最新源码重建本地镜像 `mollibrary-webui:codex-acceptance-20261208`；以 `--network none` 且不映射任何宿主机端口的方式临时启动容器，在容器内断言两项修复（协议相对外链放行、bracketed IPv6 no_proxy mount 形态）已打包进镜像，并验证 `/api/info`、`/next/`、`/next/layout` 均 HTTP 200；容器随后停止并自动删除。
- 边界（如实记录）：本轮为集成回归与部署刷新记录，**不替代浏览器交互验收、真实翻译实跑或生产部署验收**。本轮改动仅为追加本节文档，未提交、不推送；未新增、计算或更新任何 GLM 成本、累计、费用或 token 统计。

## 2026-12-08 Groq 客户端生命周期修复、全量回归与最终部署刷新

- 修复内容（`book_maker/translator/groq_translator.py`）：`GroqClient` 每次同步非流式请求创建的 `httpx.Client`，现由 `finally` 在 Groq 构造/请求成功或失败后统一关闭——此前 Groq 构造异常或请求异常时该 client 可能泄漏；请求行为与返回值不变。`tests/test_network_policy.py` 新增成功、请求异常、Groq 初始化异常三路径生命周期断言（fake 客户端整体替换，零网络）。
- 独立定向复跑：`.venv/bin/python -m pytest tests/test_network_policy.py tests/test_simplified_chinese_prompt.py -q`，结果 **49 passed、10 warnings、9.17s**。
- Groq 改动后最新完整后端回归：`.venv/bin/python -m pytest tests/ -q -rs`，结果 **1382 passed、13 skipped、242 warnings、144.52s**。13 个跳过项原因仅为：PyMuPDF/Tesseract 能力缺失、可选测试书籍缺失、真实 provider API key 未配置，无其他跳过。
- 常驻 8723 部署刷新：重启前确认翻译任务 idle；对该 Python listener 进程发送 SIGINT 正常退出，随后按标准 `bash webui/start_webui.sh` 从当前工作树重启。重启后实测 `/api/info`、`/next/`、`/api/local-model/health`、`/api/task/status` 均 HTTP 200；本地模型 healthy、任务 idle。未发起翻译、未改动配置与计划；8724 全程未触碰。
- 镜像重建与容器内验证：用最新源码重建本地镜像 `mollibrary-webui:codex-acceptance-20261208`；以 `--network none` 且不映射任何宿主机端口的临时容器内验证三项均 PASS——validator 协议相对外链放行、bracketed IPv6 NO_PROXY mount 形态、Groq httpx.Client 已由 finally 关闭；`/next/` 与 `/next/layout` 均 HTTP 200；容器停止后自动删除。
- 边界（如实记录）：本轮为 Groq 客户端生命周期修复及其回归、部署刷新记录，**不替代浏览器交互验收、真实翻译实跑或生产部署验收**。仅追加本节文档，不改其他文件；改动未提交、未推送；未新增、计算或更新任何 GLM 成本、累计、费用或 token 统计。

## 2026-12-08 真实用户 PDF 全流程验收（/next/documents 上传 → OCR off → AZW3 产物与 Calibre 复核）

- 输入：用户提供的 PDF（页数、文件大小与可提取文本量等可识别元数据不予记录）。
- 上传与任务：经常驻 8723 的真实 `/next/documents` Chromium 页面上传，表单选择 OCR=off、目标格式 AZW3；`POST /api/doc/start` 返回 HTTP 200，任务最终 completed、exit_code=0。
- 产物：WebUI 同时输出 AZW3 与 EPUB 两个产物。如实记录两个产物均被列出；未推断 EPUB 同时存在的生成原因。
- Calibre 复核：`ebook-meta` 可读取该 AZW3 的标题/作者/语言字段；`ebook-convert` 成功将 AZW3 重新转换为临时 EPUB。
- 原书抽查（按用户要求抽样若干页做只读核对）：PyMuPDF 抽样页均抽取到文字；肉眼渲染检查显示抽样页含图与正文文字，另有双栏索引版式页。抽查仅是样本，不声称全页语义或版面验收。
- 任务日志：WebUI 文档任务日志标记部分页面阅读顺序置信度较低。按用户最新指示，扫描 OCR 质量、这些页面的进一步检查及 PDF 缺陷修复均可无限期推迟，不再列为当前阻塞。
- 仍未验收的外部项：原生图形桌面目录打开（常驻服务无 DISPLAY/WAYLAND，未验收）；Kindle 实机试读（暂无设备，待外部验收）。
- 边界（如实记录）：本轮仅更新本进度文档——校准开头当前阶段、Phase 5.2 状态与「下一步」摘要并追加本节，历史日期条目保持原义；未修改源码、测试或其他文件，不提交、不推送；未新增、计算或更新任何 GLM 成本、累计、费用或 token 统计。


## 2026-12-08 真实用户译本简体副本与 Kindle 导出

- 对已生成的用户书籍双语 EPUB 做离线字形核对，确认原产物早于写出侧 OpenCC t2s 规范化：过半 `.bilingual-translation` 容器会被现有 `to_simplified()` 改写。原产物保留不变。
- 使用项目现有 `to_simplified()` 仅规范化译文容器，另生成 `test_books/` 下的 `*_bilingual_zh-hans.epub`。包对比确认只有已译章节 XHTML 改变，其余 ZIP 成员逐字节相同；原始源书 SHA-256 未变化。新副本全部译文容器经 t2s 复查均无残留差异。
- EPUB 校验：`validate_epub(..., source_epub_path=source, keep_only_docs=selected)` PASS（0 errors/warnings）；EPUBCheck 5.4.0：0 fatals / 0 errors / 0 warnings。非排版内容及未选章节保持不变。
- Kindle 导出：`read_partial_selection()` 确认所选章节；`build_partial_kindle_input()` 从副本移除未选成员后，经 Calibre 7.6.0 生成 `test_books/` 下的 `*_bilingual_zh-hans.azw3`。AZW3 回转 EPUB 成功，抽样指纹覆盖全部所选章节、未选章节均不存在；Calibre 回转日志提示 `text/page-template.xpgt` 不存在但命令退出码为 0。未声称 Kindle 实机视觉验收。
- 常驻 8723 曾停止响应；按用户指定的 `bash webui/start_webui.sh` 恢复，启动器复用 `.venv` 与本地 `hymt2-local`。`/api/info`、`/api/task/status`、`/api/doc/status`、`/api/schedule`、`/next/documents` 均 HTTP 200；翻译/文档任务 idle，调度关闭，未启动任务，8724 未触碰。系统图形桌面仍无 DISPLAY/WAYLAND。
- 边界：本条只记录既有真实书翻译的简体字形规范化副本、局部 AZW3 导出与常驻服务恢复；不改变原译本或源书，不重译，不做 Kindle 实机验收，不改源码/测试，不提交、不推送，也不更新费用记录。

## 2026-12-08 简体双语变体误分类复现与实现前基线

- 在常驻 8723 对真实 `_bilingual_zh-hans.epub` 做只读接口复核：`GET /api/books` 把该文件列为源书，`GET /api/outputs` 的 4 行成品中没有它；`GET /api/outputs/location?kind=translation` 对 `_bilingual.epub` 返回 200、对 `_bilingual_zh-hans.epub` 返回 400。缺口由当前运行接口直接复现。
- 源码核对：`/api/books` 与 `_translation_output_path` 仅匹配 canonical/temp/preview 后缀；成品列表 `_BILINGUAL_TAIL` 未识别 locale 变体；`/api/task/start` 在检查输入是否为派生 EPUB 前先解析模型并可能探测本地服务；调度队列和前端输出筛选/标签也没有 locale 变体语义。修复需统一分类，过滤所有双语与排版派生产物，阻止它们作为直接/定时翻译输入，并让变体可读、可导出和可继续排版，同时保留 `canonical=false`、既有安全路径、已完成队列重排语义及原删除行为。
- 实现前回归基线：沙箱外 `.venv/bin/python -m pytest tests/test_webui_runs_versions.py tests/test_webui_server_endpoints.py tests/test_webui_scheduler.py -q` 为 **101 passed、25 warnings、1.91s**；`webui/frontend-next` 的 `npm test` 为 **14 files / 104 passed**，`npm run typecheck` 与 `npm run build` 退出码均为 0。
- Phase 6 响应式矩阵复验：隔离临时服务上执行 `npx playwright test -g 'all nine main routes'`，**1 passed（20.1s）**；用例实际覆盖 9 个主路由 × 4 种中英文/深浅色组合 × 4 个代表性视口，共 144 次检查，并断言标题、语言、主题、无横向溢出及无页面异常。该项不代替翻译完整主链与 Kindle 实机验收。
- Phase 4/6 EPUB 浏览器主链抽验：隔离临时服务执行 `npx playwright test -g 'uploads a book and exports a zero-translation layout EPUB'`，**1 passed（3.1s）**；真实浏览器上传样本 EPUB、检查 Foliate 阅读器单双屏/章节/脚注/图片/表格，创建排版输出并验证源 SHA-256 未变、未发送翻译或外部网络请求。
- 成品跳转回归基线：`npx playwright test -g 'finished outputs appear in the studio and the layout link preselects the file'` **1 passed（2.3s）**；普通正本/试译预览仍能显示、下载并将被选成的预览文件传递到排版页。该用例目前不含 locale 变体，将在实现中扩展覆盖。
- 队列与跨午夜定时计划浏览器复验：`npx playwright test -g 'edits an overnight schedule and saves an ordered translation queue'` **1 passed（2.5s）**；真实 UI 将窗口设为 22:30→06:15 并保存有序队列，测试未启动翻译任务。
- 翻译工作台章节范围与快速试译浏览器复验：`npx playwright test -g 'chapter range applies to full runs and quick trials in the translation studio'` **1 passed（2.9s）**；覆盖选章、全书、快速试译段数与中英文界面，请求被测试拦截，未启动模型。
- 完整隔离 E2E 回归：`npm run test:e2e` **12 passed（42.3s）**，包含翻译工作台、成品跳转、EPUB 零重译排版、九路由响应式矩阵、队列/定时、设置、模型配置及合成文本/扫描 PDF 流程。该套件仅使用隔离临时数据，不触碰用户真实 PDF，也未调用 GLM；真实 PDF 低置信页复核仍按用户要求延期。
- Playwright 脚本静态类型检查：`npm run typecheck:e2e` 退出码 0。
- 下一步：按工作流在上海时间 18:00 后交由 GLM-5.3-Flash 实现并补回归；本记录时点为高峰窗口内，GLM 定时会话仍在等待，尚未发起调用。PDF/OCR 质量检查继续按用户最新指示延期。仅追加本节，源码与测试未改动，未提交、不推送。

## 语言变体双语成品全链路（实现与真实验收完成，2026-12-08）

- 背景：用户在书库手工生成 `*_bilingual_zh-hans.epub`（及由其导出的 `_bilingual_zh-hans.azw3`）后，常驻 8723 的 `/api/outputs` 不列出该文件、`/api/outputs/location` 返回 400，反而 `/api/books` 把它当翻译源列出；Translation Studio 按 `output.book` 关联不到，Book Detail 导出按钮与 Layout Studio 来源下拉也只认 canonical/layout/preview。根因：后端各端点各自维护 `_bilingual`/`_temp`/`_preview` 后缀列表，没有语言变体概念。
- 新增单一分类源 `book_maker/bilingual_outputs.py`：识别 `<src>_bilingual`、`_bilingual_temp`、`_bilingual_preview`、语言变体 `_bilingual_<BCP47 风格语言标签>`（大小写不敏感、`-`/`_` 分隔均可，统一归一小写，如 `zh-hans`/`en_us`/`zh-hans-tw`），且任意一种可再带 `_layout_<12hex>` 尾缀；其余命名一律不算双语成品。分类结果含 edition/locale/layout/src_stem。
- `webui/server.py` 全面改用该分类：`/api/outputs` 现在列出语言变体及其排版版本并归属到原始源书，新增 `locale` 元数据字段，`canonical` 仍只标真 canonical；`/api/books` 与缓存清单 `/api/cache` 排除全部成品（缓存清单同时修掉了此前 preview 文件漏排除的不一致）；`_translation_output_path`（location/reveal）、`/api/outputs/export`、`/api/outputs/layout` 均接受语言变体（导出仍拒绝 temp 与未排版 preview；排版仍拒绝 temp）；`book_maker/layout_export.py` 来源校验同样放行变体（排版产物命名 `<src>_bilingual_zh-hans_layout_<hex>.epub`）。canonical/temp/preview 行为、删除 sidecar 语义、版本快照与 `_collect_run_outputs` 均未改动。
- 翻译源防护：`/api/task/start` 在模型解析与本地健康检查之前就拒绝双语成品作源（400）；`TaskManager.start`（调度器直连路径兜底）与 `PUT /api/schedule` 队列校验同样拒绝。上传不做此限制——语言变体本就应由用户放入书库。
- 前端：`OutputRow` 增加 `locale: string | null`；新增 `lib/bilingual-outputs.ts`（`isConvertibleOutput`/`isLayoutSourceOutput`）供 Book Detail 导出可用性与 Layout Studio 来源过滤共用；Translation Studio、Book Detail 增加语言徽标（`Locale {locale}`/`语言 {locale}`）；Layout Studio 与 EPUB 阅读器的成品标签增加语言变体分支（不再回落裸文件名）。变体可下载、可导出、可排版、可阅读，且永远不会出现在翻译源下拉（`/api/books` 已过滤）。
- 回归：新增 `tests/test_webui_bilingual_outputs.py`（18 项：分类形状、outputs 归属与 canonical=false、books/缓存源过滤、location/导出/排版接受度与拒绝、离线真实排版发布变体兄弟文件、task_start 在模型解析前拒绝、调度器路径与队列拒绝）；前端新增 `tests/bilingual-outputs.test.ts`，扩展 Translation Studio 变体徽标/下载/排版链接与阅读器语言标签用例，e2e 与面板夹具补 `locale` 字段。
- 验证（均沙箱外）：`pytest tests/test_webui_bilingual_outputs.py` 18 passed；`test_webui_books_flow + test_webui_server_endpoints + test_layout_export + test_webui_scheduler + test_webui_schedule_path` 112 passed；`test_webui_profiles + test_runtime_power` 100 passed；`test_webui_runs_versions + test_webui_translation_flow + test_partial_kindle_export + test_epubcheck_rsc_fixes` 63 passed。前端 `npm run typecheck`、`npm test`（15 文件/109 项）、`npm run build` 全部通过。
- 真实验收（不改常驻 8723）：以真实书库为 `BBM_WEBUI_BOOKS_DIR`、`/tmp` 隔离 runs/config/schedule 在 8729 端口另起服务实例，实测 `/api/books` 只列原书与所选章节局部书（变体不再是源）；`/api/outputs` 列出全部成品（zh-hans EPUB 与 AZW3 均带 `locale: zh-hans`、`canonical: false`，归属原书；canonical/temp/preview/layout 不变）；`/api/outputs/location` 对变体返回 200（原为 400）；导出守卫对变体放行（同格式回 400「正本本身就是 epub 格式」）而 temp 仍拒绝。验收后临时实例已停止，常驻 8723 全程未动。改动未提交。

## 2026-12-08 语言变体修复的常驻部署复核

- 按高峰安排直到上海时间 18:01 才启动已授权的 Claude Code/GLM 调用；GLM 返回成功后审查实现。随后把分类器对子标签数量最多 3 个的限制去掉，补充多段 locale 回归（`en-u-ca-gregory-x-extra`）；`.venv/bin/python -m pytest tests/test_webui_bilingual_outputs.py -q` **18 passed**。
- 独立合并复跑 12 个相关后端测试文件（包括扩展后的 locale 子标签回归）：**293 passed、88 warnings、42.81s**。前端 `npm test` **15 files / 109 passed**，`npm run typecheck` 与 `npm run build` 均通过。
- 常驻 8723 翻译任务 idle、调度关闭且队列为空后，向旧 Python listener 发送 SIGINT 正常退出，并执行 `bash webui/start_webui.sh`。启动器复用 `.venv` 与正在运行的 `hymt2-local`（`127.0.0.1:35243`），新 listener 正常启动。
- 8723 只读复核：`/api/books` 有 2 个源书且没有把 locale 变体列为源；`/api/outputs` 列出 zh-hans EPUB 与 AZW3，均归属原书且 `canonical=false`；对变体调用 `/api/outputs/location?kind=translation` 为 HTTP 200；翻译仍 idle、调度仍关闭。实际浏览器中 Translation Studio 显示「语言 zh-hans」、下载和排版入口；从变体进入 Layout Studio 后，变体被选为来源并在 EPUB 阅读器中成功加载章节。没有开始翻译或另行生成成品。
- 临时验收端口 8729 已停止；常驻 8724 未触碰；工作区仍未提交或推送。本条没有进行费用核算或更新费用记录。

## 2026-12-08 Phase 6 工作树审查（README 手动备份缺口修复 + 全套件复验）

- 审查范围（只读为主，未丢弃/覆盖任何既有改动）：对照 `docs/MISSION.md` Phase 6 清单逐项核查当前未提交工作树（HEAD `ead70e3`，57 个修改文件 + 20 个新增文件）。源码层复查了 `book_maker/bilingual_outputs.py` 分类器及其在 `webui/server.py` 六处守卫（books/outputs/cache/task_start/schedule 队列/TaskManager 兜底）与 `layout_export.py` 来源校验的一致性；前端 `bilingual-outputs.ts` 导出/排版可用性判定与后端契约逐条对照；最近三处定向修复（validator 协议相对外链、no_proxy 方括号 IPv6、Groq httpx.Client finally 关闭）与 zh-hans 提示层/写出侧简体规范化的 diff 复核；`start_webui.sh`/`start_webui.bat` 的便携 EPUBCheck 运行时发现逻辑（本机 `webui/.llm-cache/epubcheck-runtime` 实存 jar 与 JRE，脚本只发现不下载）；Playwright 配置（随机回环端口、`reuseExistingServer=false`、`channel: chrome`、`/tmp` 隔离根）与 README 描述一致。
- 发现并修复一个明确缺口：MISSION Phase 6 与 §10 要求 README 说明「手动备份目录」，但中英文 README、`webui/README.md`、`docs/document_processing.md` 均无备份说明。已在两份 README §9 末尾新增「手动备份 / Manual backup」小节：书库（含断点 `.temp.bin` 与术语 `.<stem>.terms.json` 隐藏文件、`*.epub` 通配复制会漏掉的提示）、`webui/runs/`、`schedule.json`/`last_task.json`、`doc_library/`、`webui/.llm-cache/`（可重下载可跳过）、`local_model.json`、`config.json`/`cloud_profiles.json`（标注内含 API Key）。路径与 env 覆盖名经源码核实（`BBM_WEBUI_BOOKS_DIR`/`BBM_WEBUI_RUNS_DIR`/`MOL_DOC_DIR`/`BBM_LLM_CACHE`、`bin_path_for`、`terms_path_for`）；同轮复核 `webui/server.py` 发现初版表格两处标注不准并已更正：`BBM_WEBUI_SCHEDULE_PATH` 仅覆盖 `schedule.json`，`last_task.json` 为固定路径 `webui/last_task.json`（`LAST_TASK_PATH` 无环境变量覆盖），初版误将其并入该变量标注；`config.json` 与 `cloud_profiles.json` 实受 `BBM_WEBUI_CONFIG_PATH` 覆盖（`cloud_profiles.json` 恒取 `CONFIG_PATH` 同目录，见 `_cloud_profiles_path`），初版仅标「仓库根目录」漏写该变量，两份 README 备份表已按此更正。纯文档改动，无源码/测试变更；`git -c core.whitespace=cr-at-eol diff --check` 通过。
- 其余逐项对照未发现新的可闭环缺口：新旧前端并行入口未切换（根路径仍旧 UI，符合用户要求）；README 中英文对 EPUBCheck/Calibre/云端 profile/文档校对默认关闭/E2E 的描述与实现一致；Kindle 实机与图形桌面目录打开保持「待外部验收」措辞，无提前宣告；`__pycache__` 已被忽略规则覆盖，工作树无遗留临时产物。
- 本轮全套件复验（沙箱外，全部隔离 `/tmp`，未触碰常驻 8723/8724、未动用户书籍/配置/计划）：后端 `timeout 480 .venv/bin/python -m pytest -q -rs` → **1400 passed / 13 skipped / 0 failed / 243 warnings in 151.65s**（较语言变体轮记录的 1382 多 18 项 = 新增 locale 回归；跳过项仍为 Tesseract×2、可选测试书籍×2、真实 API key×9）；前端 `npm test -- --run` **15 files / 109 passed**、`npm run typecheck` 通过、`npm run typecheck:e2e` 通过、`npm run test:e2e`（先生产构建）**12 passed (44.3s)**。
- 外部待验收项不变：Kindle 实机试读（Send to Kindle EPUB 与 USB 导入 AZW3，暂无设备）；有图形桌面的目录打开（常驻服务无 DISPLAY/WAYLAND）；扫描 OCR 质量与部分页低置信阅读顺序复核按用户指示无限期推迟。审查与验收完成后，于 2026-12-08 18:43 创建本地汇总提交（93 个文件）；未推送。

## 2026-12-09 默认入口切换为 UI 2.0（`/` → `/next/`，旧界面固定在 `/legacy/`）

- 用户已明确批准切换并保留旧版回退。实现：新增 `webui/routers/frontend_legacy.py`——`register_default_entry()` 将根路径 `/` 注册为重定向入口（`frontend-next/dist/index.html` 存在 → 307 `/next/`；否则旧 dist 存在 → 307 `/legacy/`；两者都缺失 → JSON 构建提示，提示改指 frontend-next）；`register_frontend_legacy()` 在旧 SPA catch-all 之前注册 `/legacy`、`/legacy/`、`/legacy/{path}`（dist 内真实文件直接返回，其余回落旧 `index.html`，兼容旧 hash 深层路由），并把旧资源同时挂在 `/assets`（旧 `index.html` 引用绝对路径 `/assets/...`，该挂载必须保留）与 `/legacy/assets`。`webui/server.py` 静态托管段改为依次注册 next 入口、默认入口、legacy 托管，随后旧 `/{full_path:path}` catch-all 行为原样保留；`/api/doc/*`、system_monitor 及所有 API 路由的注册位置未动。
- 行为核对（真实服务隔离烟测，`/tmp` 全隔离目录 + 端口 28799，只读 GET，测后进程与临时目录已清理）：`/` → 307 `/next/`；`/next/`、`/next/monitor` → 200；`/legacy/`、`/legacy/library` 深链 → 200 `text/html`；`/assets/index-*.js` 与 `/legacy/assets/index-*.js` → 200；未知根路径仍按 catch-all 回落旧界面（历史行为）；`/api/info`、`/api/doc/info` → 200（优先级不变）。随后常驻 8723 部署刷新：翻译/文档任务均 idle、调度关闭；向原 Python listener 发 SIGINT 正常退出，再运行 `bash webui/start_webui.sh`，启动器复用 `.venv` 与已运行的本地 Hy-MT2 服务。新服务 PID 4072104；HTTP 实测 `/` → 307 `/next/`，`/next/`、`/next/monitor`、`/legacy/`、`/legacy/library`、`/api/info`、`/api/doc/info`、`/api/task/status`、`/api/doc/status`、`/api/schedule` 全部 200；两任务仍 idle，调度仍关闭；旧 bundle 同时经 `/assets/index-CFeTulFJ.js`、`/legacy/assets/index-CFeTulFJ.js` 返回 200。8724 未触碰。
- 新增 `tests/test_webui_default_entry.py` 7 项：三种根入口分支（next 重定向 / legacy 回退 / 双缺失构建提示）、`/next/` 不回归、legacy 页面与 hash 深链回落、`/assets` 与 `/legacy/assets` 双挂载及路径穿越保护、legacy 路由先于 catch-all 的优先级与未知路径历史行为。
- 验证：本轮独立重跑 `pytest tests/test_webui_default_entry.py tests/test_webui_frontend_next.py -q` → **9 passed**（沙箱内 TestClient 生命周期受限，沙箱外运行通过）；实现时 `tests/test_webui_server_endpoints.py tests/test_webui_books_flow.py tests/test_webui_api_style.py -q` → **65 passed**，`tests/test_doc_pipeline.py tests/test_doc_correction.py -q` → **104 passed**。前端 `webui/frontend-next` 的 `npm run typecheck`、`npm test -- --run`（15 文件 / 109 项）、`npm run build` 全部通过（本轮无前端源码改动，为验证性重跑）。
- 中英文 README 已同步：根路径默认进入 UI 2.0（重定向 `/next/`）、旧界面在 `/legacy/`（含开发说明与功能列表两处）。
- 边界（如实记录）：本轮浏览器级 UI 交互未验收（HTTP 层路由与资源烟测通过）；Kindle 实机试读、图形桌面目录打开按既有记录待外部条件满足。95 个文件的汇总变更已更新到 `main` 上唯一的本地领先提交；推送尝试因本机 HTTPS Git 缺少可读取的 GitHub 用户凭证而失败（`could not read Username`），等待可用的 Git 认证后再推送。未新增、计算或更新任何 GLM 成本、累计、费用或 token 统计。

## 2026-12-09 Linux 目录打开器 PATH 污染修复（_folder_opener 限定系统默认路径）

- 发现：本机服务环境的完整 `PATH` 中存在用户级同名包装器 `~/.npm-global/bin/xdg-open`——它是一个把参数写入 `/tmp/gemini_auth/url.txt` 的 URL 捕获脚本，不是文件夹打开器；真实系统程序在 `/usr/bin/xdg-open`（本机同时存在 `/bin/xdg-open`）。修复前 `webui/server.py` 的 `_folder_opener()` 走 `shutil.which("xdg-open")` 会命中该包装器，一旦有图形会话触发 reveal 就会把目录路径喂给捕获脚本。实际只读解析对比：完整 PATH → `/home/user/.npm-global/bin/xdg-open`；`os.defpath` → `/bin/xdg-open`。已确认 `os.defpath` 在本机目标平台为 `'/bin:/usr/bin'`。
- 修复：Linux 分支改为 `shutil.which("xdg-open", path=os.defpath)`，只解析系统默认路径，不跟随完整 `PATH`；Windows（explorer.exe）与 macOS（open）行为不变。`_open_folder` / `local_open_state` 逻辑未动（继续经 `_folder_opener()` 取打开器，无 opener 时照旧拒绝）。
- 回归测试（`tests/test_webui_server_endpoints.py` 新增 3 项，均只做 `shutil.which` 存在性探测，不启动任何 GUI/子进程）：① posix `os.defpath` 必须覆盖 `/bin` 与 `/usr/bin` 的前提断言；② `PATH` 中有同名用户包装器时仍选 `os.defpath` 内的系统 xdg-open（用 tmp 目录模拟系统 bin 与用户包装器）；③ `os.defpath` 无 xdg-open 时返回 `None` 且 `PATH` 里的包装器不能补位。
- 测试结果（`.venv/bin/python`，代理 env 已清）：`tests/test_webui_server_endpoints.py` **31 passed**（含 3 个新增用例与既有 reveal 用例）；`-k "opener or defpath or reveal"` 子集 **14 passed**；`tests/test_webui_api_style.py`（含 reveal 风格断言）**28 passed**；`py_compile` 与 `git diff --check` 通过。改动为源码 `webui/server.py` 与测试 `tests/test_webui_server_endpoints.py` 两文件，另加本进度文档 `docs/PROGRESS.md`；未提交、未推送。
- 边界（如实记录）：本机/常驻 8723 服务进程（复核 PID 4072104 环境只读读数）仍无 `DISPLAY`/`WAYLAND_DISPLAY`，`local_open` 按设计禁用，真实目录打开未执行；全程未运行 xdg-open/gio/文件管理器、未调用 reveal API、未设置或猜测 DISPLAY。修复只保证解析层选对系统打开器，有图形桌面的目录打开 GUI 实机验收仍待外部条件满足。

## 2026-12-09 Kindle 旁支成品定位缺口修复（TRANSLATION_OUTPUT_EXT 与源输入白名单分离）

- 真实 HTTP 发现（只读复核常驻 8723）：`/api/outputs` 列出多个已完成成品，其中用户书籍的语言变体 Kindle 旁支成品（`*_bilingual_zh-hans.azw3`）记录为 `canonical=false, format=azw3`；`GET /api/outputs/location?kind=translation&name=<该 azw3>` → **400「只支持定位双语成品及其排版版本」**，其余 EPUB 成品全部 200（响应同时自报 `local_open=false`，原因「未检测到图形桌面会话（DISPLAY / WAYLAND_DISPLAY）」）。
- 根因：`webui/server.py` 的 `_translation_output_path` 复用源书籍白名单 `SUPPORTED_EXT={epub,txt,srt}` 校验输出扩展名，而 `/api/outputs/export` 的 `KINDLE_EXPORT_FORMATS=("azw3","mobi")` 会产出 `*_bilingual.azw3/.mobi` 旁支成品且 `/api/outputs` 按 `classify_bilingual_output` 全扩展名列出它们——列表可见、定位拒绝。`SUPPORTED_EXT` 还被 `/api/books/upload`、`/api/task/start`、调度器直连路径、书库清单等输入校验使用，不能全局扩宽。
- 修复：模块头新增独立集合 `TRANSLATION_OUTPUT_EXT = SUPPORTED_EXT | {"azw3", "mobi"}`（注释注明与 `KINDLE_EXPORT_FORMATS` 的交叉引用关系，后者注释同步回指防漂移）；仅 `_translation_output_path` 改用它。`/api/outputs/location` 与 `/api/outputs/reveal` 共用 `_resolve_output`，reveal 自动继承同一守卫结果。上传 / task/start / 调度队列 / 书库列表等源输入守卫逐点核对，一行未动。
- 回归测试（`tests/test_webui_server_endpoints.py` 新增 5 项）：① `*_bilingual.azw3/.mobi` 正本命名、`*_bilingual_zh-hans.azw3` 语言变体、`*_bilingual_layout_*.azw3` 排版版本均真实落盘后可定位；② 真实存在但不符合双语命名的 `book.azw3` 仍 400；③ 不存在的 `book_bilingual.azw3` 仍 404；④ `SUPPORTED_EXT` 仍恒等于 `{epub,txt,srt}`、不含 azw3/mobi，`TRANSLATION_OUTPUT_EXT` 恰为五元素超集；⑤ reveal 路由对 `book_bilingual.azw3` 经同一守卫解析后由 **stub Popen** 接收（argv[0]=stub 打开器、无 shell），绝不启动真实打开器。
- 测试读数（`.venv/bin/python`，代理 env 已清）：`tests/test_webui_server_endpoints.py` **36 passed**（31 旧 + 5 新；`-k "kindle or azw3 or supported_ext"` 子集 5 passed）；与 `test_webui_api_style.py` 同轮 **64 passed**；相邻 webui 套件（books_flow/bilingual_outputs/default_entry/frontend_next）**36 passed**、其余 12 个 webui 套件 **223 passed**（webui 合计 323 passed，0 failed）；`py_compile` 与 `git diff --check` 通过。
- 端到端隔离 HTTP 验证（全隔离 `/tmp` 实例：`BBM_WEBUI_BOOKS_DIR/RUNS_DIR/CONFIG_PATH/SCHEDULE_PATH/LOG_DIR/HOST/PORT` 全部重定向到临时目录，端口 8791，自建假成品文件，未触碰常驻 8723 与真实书库/配置）：azw3/mobi 正本命名、zh-hans 变体、排版版本 location 全部 **200**；`plain.azw3` → **400**（同文案）；`ghost_bilingual.azw3` → **404「成品文件不存在」**；同实例真实 HTTP `POST /api/books/upload` azw3 → **400「仅支持 epub, srt, txt」**（输入策略未变）。测后实例已停止（进程确认无残留）、临时目录已清理、常驻 8723 复核 200 健康。
- 边界（如实记录）：常驻 8723 仍运行修复前代码，该 400 缺口在常驻进程上要到下次部署刷新重启后才消失（按既定纪律未贸然重启常驻服务）；服务进程无 `DISPLAY`/`WAYLAND`，`reveal` 桌面打开仍未验收；全程未运行 xdg-open/gio/文件管理器、未调用 reveal API、未设置或猜测 DISPLAY、未更改真实用户书籍或翻译配置。另按任务最小口径，`EXPORT_FORMATS` 中可产出的 `*_bilingual.pdf` 旁支暂未纳入 `TRANSLATION_OUTPUT_EXT`，定位仍 400（如后续有真实 pdf 成品定位需求可同法追加）。未提交、未推送。

## 2026-12-09 EXPORT_FORMATS 全格式定位覆盖（含 PDF）与进度文档书目元数据泛化

- 代码：`EXPORT_FORMATS`/`KINDLE_EXPORT_FORMATS` 上移到模块头（`SUPPORTED_EXT` 之后、`TRANSLATION_OUTPUT_EXT` 之前），后者改为 `SUPPORTED_EXT | set(EXPORT_FORMATS)` 派生——成品定位守卫由此覆盖全部真实支持的导出格式（含 pdf；azw3/mobi 为同日上一条目已修）。该集合仅供 `_translation_output_path` 使用（`/api/outputs/location` 与 `/api/outputs/reveal` 经 `_resolve_output` 共用同一守卫）；`SUPPORTED_EXT` 的源输入校验（上传 / task/start / 调度队列 / 书库清单）一行未动；`/api/download` 仍为 safe_book_path 书库限定 + FileResponse，实现未改。
- 回归测试（`tests/test_webui_server_endpoints.py`）：真实存在的 `*_bilingual.pdf` 与排版版 `*_bilingual_layout_*.pdf` 可定位（200）；非双语 `book.pdf`（真实存在）仍 400；缺失 `ghost_bilingual.pdf` 仍 404；集合关系断言 `TRANSLATION_OUTPUT_EXT == SUPPORTED_EXT | set(EXPORT_FORMATS)`、`TRANSLATION_OUTPUT_EXT - SUPPORTED_EXT == {pdf, azw3, mobi}`、`SUPPORTED_EXT` 恒为 `{epub, txt, srt}`、`EXPORT_FORMATS == (pdf, mobi, azw3, epub, txt)`；既有 Kindle azw3/mobi 定位与 stub reveal 用例继续通过；新增 `/api/download` AZW3 路径测试（FileResponse 指向书库内真实文件、缺失仍 404）。全部用例仅 stub 文件与 Popen，无真实文件管理器。
- 测试读数（`.venv/bin/python`，代理 env 已清）：`tests/test_webui_server_endpoints.py` **40 passed**（36 旧 + 4 新）；与 `test_webui_api_style.py` / `test_webui_books_flow.py` / `test_webui_bilingual_outputs.py` 同轮 **95 passed**；`tests/test_webui_default_entry.py` + `tests/test_webui_frontend_next.py` **9 passed**；`py_compile`（server.py + 测试文件）与 `git diff --check` 通过。
- 书目元数据泛化（同轮任务）：复查 `docs/PROGRESS.md` 全文，移除/泛化用户提供的 EPUB/PDF 可识别元数据——精确书名与作者、真实成品文件名（`_bilingual_zh-hans.azw3`、`_bilingual_layout_*.epub`、`chapters-1-5_bilingual.epub` 等）、用户书及衍生成品 SHA-256 值、含书名的 run_id 与 `/tmp` 临时路径、EPUB/PDF 及产物的精确字节数、PDF 页数/抽样页号/页级字符数、章节标题与文件名、结构计数（36 docs/93 IDs/239 内链、1,275 容器、907/907、292/204/153/350/276、6–23 章、43 章节、5/5、0/18、808 errors 分解、119 页等）。通用验收结论保留，统一使用「用户提供的 EPUB/PDF」「用户书籍」「所选章节」等表述；测试通过数、日期、端口、模型名、软件哈希（Temurin/EPUBCheck）等非书目信息保留。公有领域样书（Project Gutenberg #11，公开来源）与仓库合成夹具记录原样保留；历史 GLM 成本段落未改动、未重新累计；未修改代码与真实测试数据。
- 边界（如实记录）：全程未运行 xdg-open/gio/文件管理器、未调用 reveal API、未设置或猜测 DISPLAY、未访问或重写用户书籍文件；本机 GUI 目录打开仍无 DISPLAY/WAYLAND，GUI 实机验收待外部条件满足。未提交、未推送。

## 2026-12-09 全量套件审计：修正 test_doc_api 陈旧的 server.py 源码布局断言

- 发现：全量套件审计发现 `tests/test_doc_api.py` 的集成点回归用例仍按旧源码布局断言 `webui/server.py` 内含 `app.mount("/assets")`——但 `/assets` 与 `/legacy/assets` mount 已随默认入口切换迁入 `webui/routers/frontend_legacy.py`（`register_frontend_legacy`），server.py 只调用注册函数再挂 SPA catch-all；旧断言与实际源码脱节（行为路由本身一直正确）。
- 修正（仅测试与注释，应用路由行为一行未动）：用例改名 `test_server_py_registers_doc_router_before_frontend_routes`，保留源码索引比较法（不 import server.py），断言 `app.include_router(doc_router)` 位于 `register_frontend_next`、`register_default_entry`、`register_frontend_legacy` 及 `@app.get("/{full_path:path}")` catch-all 四者之前；另断言 `webui/routers/frontend_legacy.py` 注册 `/assets` 与 `/legacy/assets` 两个 mount。`webui/server.py` 的 doc_router 集成点注释同步改为指向新前端注册调用与 frontend_legacy 内部 mount。
- 验证（`.venv/bin/python`，代理 env 已清）：`tests/test_doc_api.py` **19 passed**（含改名用例）；前端路由套件 `tests/test_webui_default_entry.py`（7）+ `tests/test_webui_frontend_next.py`（2）**9 passed**；三套件同轮合计 **28 passed**；`py_compile`（server.py + 测试文件）与 `git diff --check` 通过。
- 边界（如实记录）：不涉及路由实现、真实书籍数据或运行中常驻服务；进度文档延续书目元数据泛化口径，不记录任何个人书目、文件名、哈希或成本统计。未提交、未推送。

## 2026-12-09 全量回归最终结果与常驻 8723 只读部署复核（汇总提交已推送）

- 全量回归最终结果（独立复核，沙箱外，代理 env 已清）：`env -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY .venv/bin/python -m pytest tests/ -q -rs` → **1419 passed / 13 skipped / 0 failed / 243 warnings in 147.48s**。
- 0 failed 的前提是同日上文「全量套件审计」发现的 `tests/test_doc_api.py` 陈旧 `webui/server.py` 源码布局断言已修正——修正前该陈旧断言会使全量套件报失败，本次全量运行为修正后的结果。13 个 skipped 仍全部为环境/可选项：本机 Tesseract/tessdata OCR 能力缺失、可选集成测试书籍未提供、真实云端 provider API Key 未配置三类，无其他跳过（分布与 2026-12-08 全套件审计记录的 Tesseract×2、可选书籍×2、真实 API key×9 一致，合计仍为 13）。
- 常驻 8723 只读部署复核（经 `bash webui/start_webui.sh` 重启后，全部为只读 HTTP 检查）：`/` → 307 `/next/`（用户批准的默认入口决策保持不变：根路径进 UI 2.0，旧界面固定在 `/legacy/` 回退）；`/next/`、`/legacy/`、`/legacy/library`、`/api/info`、`/api/doc/info` 均 HTTP 200；翻译任务与文档任务状态均 idle；定时调度 disabled；`/api/outputs` 现有全部 6 条双语成品记录（5 条 epub、1 条 azw3）经 `/api/outputs/location`（kind=translation）全部解析成功（6/6 → 200）。本条不记录任何实际文件名。
- 工作树与提交状态：2026-12-09 各轮源码与测试修改（默认入口切换、目录打开器系统路径限定、Kindle 旁支成品定位、`EXPORT_FORMATS` 全格式定位覆盖、test_doc_api 布局断言修正）已纳入 96 文件汇总提交 `90332d1` 并推送至 `origin/main`；本地 `main` 与 `origin/main` 一致，工作树清洁。
- 边界（如实记录）：本条为最终状态更正，仅修改进度文档；不含书目、作者、文件名、哈希、run ID、页级测量或费用统计。扫描 OCR 质量与低置信阅读顺序页复核继续按用户指示无限期推迟；Kindle 实机试读与图形桌面目录打开仍待外部条件满足。

## 2026-12-09 续审计复验：前端发布门禁复跑、E2E 沙箱对照与外部条件复核（仅文档，未提交）

- 本轮为续审计，仅追加本节进度文档：不改源码与测试，不提交、不推送。上一条「全量回归最终结果」所记「工作树清洁、96 文件汇总提交已推送至 origin/main」仍是彼时快照；本节新增的文档改动本身保持未提交。
- 前端发布门禁在当前树上复跑通过：`npm test` **15 files / 109 passed**；`npm run typecheck` 通过；`npm run typecheck:e2e` 通过。
- E2E 沙箱对照：沙箱内 `npm run test:e2e` 等待其隔离 loopback webServer 30 秒后超时，未得到验收结果（已知沙箱限制，不记为代码失败）；同一套件在沙箱外、代理 env 已清后重跑 **12/12 passed（44.5s）**，并重建生产前端资产（4,700 modules）。
- E2E 边界（如实记录）：该 harness 使用自有 `/tmp` 隔离根与随机回环端口，不连接常驻 8723；此为合成隔离 E2E，不是 Kindle 实机证据。
- 当前外部条件读数（与既有记录一致）：本机无 `DISPLAY`/`WAYLAND`，常驻 8723 `/api/info` 报 `local_open=false`（未检测到图形桌面会话）；未发现 Amazon USB vendor 1949 设备。这两项解释了有图形桌面的目录打开与 Kindle 实机试读仍待外部条件满足。
- E2E 后常驻 8723 只读复核：`/` → 307 `/next/`（默认入口切换决策保持不变）；`/next/` 与 `/legacy/` 均 HTTP 200。
- 扫描 OCR 质量、部分页低置信阅读顺序复核及 PDF 缺陷修复继续按用户指示无限期推迟，不列为当前阻塞。
- 边界：本节不含书目、作者、真实文件名、密钥或费用统计；既有历史条目未改动。
- 视觉抽查（仓库 E2E Python 服务 + 合成隔离数据）：经 Playwright/Chrome 截图在 1366×768 与 390×844 两档视口检查仪表盘——页面标题为 Mollibrary，两档布局均无横向溢出，`pageErrors` 为空；桌面端侧栏/内容区与移动端折叠导航、单列卡片渲染正确。此为合成数据下仪表盘的视觉抽查，不是逐页全量视觉审计，亦非 Kindle 实机证据；临时 `/tmp` 审计根已删除、回环服务已停止。本条仅追加文档：不改源码与测试、不提交。

## 2026-12-09 续审计：阅读器视口/双屏对照/预设与字体源码复查 + 主机条件读数（仅文档追加，未提交）

- 本轮为续审计，仅追加本节进度文档：不改源码与测试、不提交、不推送；本轮未重跑任何测试套件，以下源码结论均来自只读复查并逐条在当前树上核实。
- 源码复查确认：阅读器视口按 79:105 比例渲染，阅读器面板各屏容器与排版试读画布一致；双屏对照使用两条独立 rendition、每屏有独立的上一页/下一页控件，章节选择器为两屏共享（单一章节状态驱动双屏显示，单屏翻页时同步回共享章节状态）；排版预设保留不可变的「原始默认」预设（固定 ID 与 immutable 标记，改写与删除路径均排除该预设，新建预设恒为可变）；打包的 Noto CJK 字体集合随附含 SIL OFL 1.1 全文的许可说明，前端 public 目录与构建产物中均随该说明一同分发；排版导出测试覆盖可选的完整字体嵌入——`embedFonts` 非布尔值拒绝且缺省视为 False、仅嵌入时输出 @font-face、不嵌入时不加入字体资源且 embedded_fonts 为空/大小为 0、嵌入时所选 Noto 字体按字节一致写入产物。
- 主机条件读数（本轮实测）：`127.0.0.1:8723` 与 `:8724` 的 `/api/info` 均 HTTP 200 且 `local_open=false`；8723 翻译与文档任务均 idle，8724 翻译任务为已结束的完成状态（pid 空、exit_code=0，非运行中）且文档任务 idle——两端口均无正在执行的翻译/文档任务。本 shell 环境 `DISPLAY` 与 `WAYLAND_DISPLAY` 均为空；`lsusb` 未列出 Amazon vendor 1949 设备。
- 结论：Kindle 实机试读与有图形桌面的目录打开维持待验收状态，需待外部硬件/图形会话条件满足后再验，不提前宣告。本节不含书目、作者、真实文件名、哈希、run ID 或费用统计；既有历史条目未改动。

## 2026-12-09 干净检出部署修复：UI 2.0 dist 解禁入库（README 预构建说明与 Docker 许可例外）

- 缺口：标准启动脚本不构建 Node 资产；修复前 `webui/frontend-next/dist` 被忽略，而根路径 `/` 已重定向到 `/next/`、服务端需要该 dist 的 `index.html`——干净检出后新界面没有可用资产。
- 修复：`webui/frontend-next/.gitignore` 以 `!dist/`、`!dist/**` 覆盖根级 `dist/` 忽略规则，UI 2.0 构建产物改为随仓库分发；当前工作树已含 51 个文件的生产构建。dist 内的 Noto 字体副本与已跟踪的 public 字体逐字节一致。
- README：中英文 README 均已写明 UI 2.0 与旧界面为预构建产物、常规启动无需 Node 环境。
- Docker：`.dockerignore` 新增 4 条例外，保留 UI/字体许可声明（public 与 dist 两处的第三方许可与 Noto CJK 许可文件）；以临时 FROM scratch 构建上下文实测 4 条许可路径均进入构建产物，镜像与容器测后已清理。
- 独立检查：`git diff --check` 干净；`git check-ignore -q` 确认 dist 文件不再被忽略、`node_modules` 仍被忽略；常驻 8723 只读复核——`/` 307 到 `/next/`，`/next/` 200 且响应字节与 `dist/index.html` 一致，静态资产与字体/许可文件 200，`/next/library` SPA 回退 200，`/legacy/` 200。
- 边界（如实记录）：未改源码与测试，未重跑测试套件；未暂存、未提交、未推送——生成的 dist 在本工作树仍为未跟踪状态，将随最终改动一并提交。本节不含书目、作者、真实书籍文件名、哈希、run ID 或费用统计。

## 2026-12-09 更正：图形桌面会话实际存在（Wayland/Xwayland），GUI 目录打开不再视为受阻

- 更正声明：此前多条审计条目以本 shell 的 `DISPLAY`/`WAYLAND_DISPLAY` 为空（Codex shell 环境读数）推断「本机无图形桌面」，该推断现由权威证据更正——环境变量为空只说明当时那个 shell 未继承图形会话变量，不代表主机没有图形会话。此前各条中「图形桌面目录打开待外部条件满足」「服务无 DISPLAY/WAYLAND」等表述凡涉及主机桌面存在性的部分，均以本节为准。
- 权威证据（本轮实测）：`loginctl` 报告当前用户会话 active 且 `Type=wayland`；GNOME 用户会话正在运行；Xwayland 显示器 `:1` 可达（使用该会话自身的 XAUTHORITY）。
- 原因复盘：此前常驻 WebUI 进程从仓库启动时未携带任何图形环境变量，因此其 `/api/info` 报 `local_open=false`——是进程环境使然，并非主机缺桌面。重启前只读复核：翻译与文档状态端点均 idle、定时调度 disabled，确认无可中断任务后才执行重启。
- 重启操作：仅重启经核实为 idle 的常驻 WebUI 进程——原进程正常退出后以标准 `bash webui/start_webui.sh` 重启，环境显式携带 `DISPLAY=:1`、该会话自身的 XAUTHORITY、`XDG_RUNTIME_DIR=/run/user/1000`、`WAYLAND_DISPLAY=wayland-0`，host/port 保持 loopback；启动器照旧复用 `.venv`。8724 未触碰。
- 重启后只读复核：`/api/info` 报 `local_open=true`；`/` → 307 `/next/`（默认入口决策不变）；`/next/` 与 `/legacy/` 均 200；翻译与文档任务仍 idle，调度仍 disabled。
- 口径更正（对后续条目生效）：桌面可用，不得再将「有图形桌面的目录打开」描述为受阻或待外部条件满足。但不得声称已打开任何私有书籍/文档目录——本轮未打开任何用户内容文件夹（全程未运行 xdg-open/gio/文件管理器、未调用 reveal API，GUI reveal 的真实点击打开仍可另行实机验收）。
- 不变项：Kindle 硬件仍缺席，实机试读维持待验收状态，不提前宣告。
- 边界（如实记录）：本轮无源码/测试改动，未重跑任何测试套件；未暂存、未提交、未推送；既有历史条目原样保留、未改写。本节不含书目、作者、真实书籍文件名、哈希、run ID 或费用统计。

## 2026-12-09 运行态审计：8723 带桌面环境实例复核、8724 只读对照与外部待验收盘点（仅文档追加，未提交）

- 常驻 8723 当前状态：listener 即刚刚以标准 `bash webui/start_webui.sh` 重启、显式携带当前活动图形桌面环境（DISPLAY/WAYLAND/XAUTHORITY/XDG_RUNTIME_DIR）的那一实例。只读实测：`GET /api/info` HTTP 200 且 `local_open=true`；翻译任务与文档任务均为 idle；定时调度 disabled；`/` → 307 `/next/`（默认入口切换决策保持不变），`/next/` 与 `/legacy/` 均 HTTP 200。
- 端口 8724 对照读数（只读，刻意不重启、不修改该服务）：8724 由另一独立 Python 服务占用；`GET /api/info` HTTP 200 且 `local_open=false`；翻译任务为已结束的完成态（pid 为空，非运行中）；文档任务 idle；定时调度 enabled=true（调度开启）。两端口当前均无正在执行的翻译或文档任务。
- 外部待验收（不变项）：`lsusb` 未列出 Amazon vendor 1949 设备——Kindle Oasis 实机验收（Send to Kindle EPUB 与 USB 导入 AZW3 的渲染检查）在用户接入设备前维持待验收状态，不提前宣告。
- 任务口径：本轮不宣告整体任务完成。PDF 扫描质量与页面复核继续按用户指示无限期推迟，不列为当前阻塞。
- 边界（如实记录）：本轮无源码或测试改动、未重跑任何测试套件、未暂存、未提交、未推送，仅追加本节文档；全程未调用 reveal API、未运行文件管理器、未访问或改动用户书籍与配置。本节不含书目、作者、真实书籍文件名、哈希、run ID 或费用统计。

## 2026-12-09 扫描 PDF 本地视觉直译与 RX 580 16 GiB 适配

- UI 2.0 与 CLI 接入 Index-Translate 2B/9B 视觉直译。模型中心下载并校验投影器，文档任务逐页持久化 Markdown、状态及独立人工修订。可按页试译、从断点继续、单页重译和重新打包。双语 EPUB 可送入排版工作台。标准 EPUB 结构校验和 Calibre 导出复用现有实现。
- 当前 RX 580 2048SP 实测由驱动和 llama.cpp 识别为 16 GiB。视觉模式上下文为 8192。Vulkan 可用显存达到 9B 的 10240 MiB 或 2B 的 4096 MiB 阈值时请求全量 GPU 卸载，保留环境变量的手动覆盖。
- 隔离回环端口实测：从官方 ModelScope 镜像下载并校验 2B 主模型与投影器，26/26 层在 RX 580，测试图正确识别。合成纯扫描样张复测生成 EPUB 与 AZW3，EPUB 内置结构检查通过，外部 EPUBCheck 因隔离进程未检测到 Java 跳过。该页推理约 64 秒，主要语句译出，末尾仍附有一处多余短语。9B 主模型与投影器合计约 6.4 GB，当前磁盘空间不足，尚未做 9B 或 Kindle 实机验收。
- 验证：相关后端回归 215 项通过，之后新增的输出清洗、截断切半、双语排版兼容与其他视觉用例共 6 项通过。前端 112 项单元测试、类型检查及生产构建通过。现有 WebUI 实例没有重启。

## 2026-12-09 Index-Translate 9B Vulkan 全层真机验收与启动参数

- 在数据盘缓存官方 Index-Translate 9B Q4_K_M 与 Q8_0 视觉投影器，文件大小和 SHA-256 验证通过。常规模型缓存通过符号链接复用这两份权重。
- RX 580 16 GiB 实测用 Vulkan0，启动参数为 `--n-gpu-layers 99 --ctx-size 8192`。llama.cpp 日志确认 34/34 层卸载到 GPU，视觉投影器也使用 Vulkan0。短文本和小图试译通过。只启动了临时回环模型实例，验证后已停止，常驻 WebUI 未切换模型。
- 启动脚本曾添加 9B 专用快捷参数；按用户最新要求已移除。9B、视觉能力和下载选择改由首次交互向导或 WebUI「模型中心」统一配置，脚本保留通用 `--local auto --local-model <KEY>` 参数转发。

## 2026-12-10 全自动双语 EPUB

- 书库合并页默认使用自动模式。英文底本和中文出版译本支持直接上传。对齐按 spine、目录标题和正文样本划分章节范围，再做两阶段段落或句级搜索、局部换序修复和限次语义校验。出版译文按原始位置提取。对未覆盖片段使用本地补译或保留英文，并提供逐块来源的 JSON 报告。
- 默认 E5 和本地推理。可选 LaBSE 通过固定版本和校验和安装。只有用户选择已保存的云端配置时才发送相关片段。常驻 8723 在翻译与文档处理均空闲时更新，回环及本机 Tailscale 监听地址的合并页面均返回 HTTP 200。真实云端供应商本轮未调用。
- 《爱丽丝》前两章按 49 个原文段的已核对范围比对。E5 段落级完整正确复用 22 段，E5 句级 28 段，LaBSE 句级 17 段，E5 加段落范围和本地 Qwen3 4B 得到 43 段完整正确复用和 6 段部分正确复用。最后一组 67 条配对记录均落在人工标注的对应范围内。边界标注用于验收，任务运行本身没有人工校对步骤。
- Chromium 实测上传两册、刷新后恢复进度、下载 EPUB 和质量报告、打开排版工作台。测试运行耗时 107 秒，168 个原文片段中 AI 补译 5 个，另 5 个留为英文，人工干预为零。英文正文逐字比对一致。《爱丽丝》原文件与合并文件均有同一组 178 项 EPUBCheck 报错，按文件、错误码和消息核对零新增。
- 《动物庄园》采用张毅、高孝先译本作交叉验证。前两章 56 个原文段中，E5 段落级 28 个含出版译文，E5 句级 47 个，LaBSE 句级 46 个。句级 E5 耗时约 11 秒，LaBSE 约 33 秒。该组为覆盖统计，未逐段标注正确性。合并文件通过 EPUBCheck。
- 自带标准答案的用例覆盖删节、部分漏译、重复目标、局部换序、去重约束、断点和脚注链接。技术样本覆盖列表、专业术语与代码原样保留。定向后端 15 项通过，前端 114 项通过，类型检查和生产构建通过。全量后端运行记录为 1456 通过、13 跳过和 1 项 SSE 退出码失败。相同失败已在本轮改动前的 HEAD 重现。
- 实际技术书《Pro Git》使用官方英、中 EPUB 的「起步」章验证。118 个原文块有 93 个复用了出版译文，91 个完整覆盖；22 个代码片段原样保留，6 个正文片段留为英文。E5 任务耗时约 31 秒，进程峰值 RSS 约 926 MiB。仅测试章的 XHTML 有改动，原图像及链接属性保持一致，EPUBCheck 无错误或警告。

## 2026-12-10 Codex 分支 WebUI 回归修复

- 自动合并在提交前保存加密随机任务号，服务器按同一编号和设置去重。隔离 WebUI 实测服务端收到请求而浏览器未收到响应时刷新，仍可凭该编号取回任务、下载 EPUB 与报告并打开排版工作台。短暂 404 会继续查询，持续失败时可重试或清除本机记录。
- 短章在语义证据稀少时采用更完整的正文样本，保留原有匹配阈值。实际 E5 对三段一一对应的合成短章从零复用恢复到全部复用。四段中缺一段时只保留该段英文。无关译本仍为零匹配，WebUI 明示仅含原文，下载件与原 EPUB 字节一致。
- 移动导航使用可聚焦的抽屉，支持 Tab、Esc 和关闭后返回触发按钮。深色主题在应用脚本加载前生效，运动偏好变化后画布实时响应。前端全量 Chromium 回归 16 项通过，后端定向 19 项通过；全量回归的唯一失败仍是此前复现的 SSE 连接下 SIGINT 退出码。

## 2026-12-16 主分支合并与书库数据保护

- 经用户确认，`main` 从 `a7c2e3b` 快进到 `8288133`，包含自动双语 EPUB 合并和导航改进。原开发分支保留，后续在 `main` 迭代。
- 同名 EPUB、TXT、SRT 按带扩展名的书名分别保存进度和术语，按格式清理中间文件。旧文件仅在单一来源时复用，WebUI 新增同名格式前会将原有文件转到原书的新路径。归属不明的旧文件在同名导入或删除时移入 `.legacy-recovery-*` 目录。译本和转换文件按格式与导出记录归属，阻止跨书覆盖。
- Calibre 在临时目录生成文件，成功且非空时才替换目标。隔离测试中，真实 AZW3 再次导出时因损坏的 EPUB 失败，之前的 AZW3 的 SHA-256 不变，重新上传可成功转换回 EPUB。未进行 Kindle 实机验证。
- 书库上传已识别的双语 EPUB 后直接提供排版入口，合并页拒绝把成品作为源书。目录解析移入工作线程。本机 10002 段合成样本并发请求 4 次目录时，任务状态查询的额外延迟由先前单次约 846 ms 降至三次约 6–53 ms。此结果仅反映本机合成样本。
- 服务退出时先通知 SSE 连接关闭，完成清理后处理 Uvicorn 重发的 Ctrl+C。退出集成测试检查正常退出码、清理日志及未触发超时取消。
- Python 3.12 隔离全量回归 1481 项通过、11 项因缺少可选样书或供应商密钥跳过、0 失败。前端 135 项单测、两项类型检查、生产构建与 17 项 Chromium 端到端测试通过。CI 增加书库、导出、版本和服务退出回归。本轮未重启常驻 WebUI，未操作真实书库。

## 2026-12-17 书库索引、历史版本、回收站与日语助读

- 书库使用本地 SQLite 缓存 EPUB 书名、作者、语言与封面状态。任务、断点和译本状态仍从当前书库读取。新增日语筛选、搜索、分页与重建索引，进入详情才读取完整目录。修正慢扫描覆盖刚上传的书或重新显示已移走的书的问题。
- 历史版本按完整源书文件名隔离，支持备注、下载、手动保存和恢复。每本保留最近 20 个快照。恢复前先暂存所选版本，再备份已有译本，覆盖正式译本。已测试恢复最旧快照、同名不同格式及恢复前备份。
- 两套前端都使用专用回收站接口，避免新版界面连到旧后端时触发旧版永久删除。新版可撤销、查看文件清单、还原或二次确认彻底删除。还原遇到冲突时停止且不覆盖。文件批量移动失败会尝试回滚。翻译、合并与导出进行中禁止移动相关书籍或恢复译本。
- 日语助读用本地 Fugashi 和 UniDic-lite 给 EPUB、TXT 的汉字加片假名，给可识别外来词加原词。两者分别开关，可预览章节并下载整本 EPUB。Mollibrary 双语 EPUB 可选原文或译文。保留原有 ruby、链接和代码段，词典读音和词源仍有误判可能。
- 隔离书库运行 Python 全量测试 1492 项通过、11 项因缺少可选样书或供应商密钥跳过。新前端 137 项单元测试、两项类型检查、18 项 Chromium 端到端测试及新旧前端生产构建通过。另用 Chromium 验证中文日语书架、手机切章、旧服务提示，以及故意延迟索引响应至上传完成后的列表状态。
- 合成日语 EPUB 和 TXT 导出的两本助读 EPUB 均通过 EPUBCheck 5.4.0，零错误、零警告。Calibre 将助读 EPUB 转为 AZW3 再转回 EPUB，读音和外来词原词仍在。Kindle 真机显示待验证。未重启托管本地模型的 8723 旧服务，使用标准启动脚本重启后新接口才生效。

## 2026-12-18 本地生成术语和翻译验证

- 翻译工作台按书显示术语数量和启用状态。可以在桌面或手机上生成草稿、搜索、补词、改译名或删除候选，保存后为当前书启用。换书使用各自的选择，切换目标语言会停用不匹配的词表。重新抽样保留已有译名，保存前校验原书和词表是否已变化。
- 「本地生成」只调用本机回环地址，不经过代理或云端。EPUB 遵循章节和标签范围，跳过注音文字。TXT 按行采样，SRT 只取对白。每次从前 1500 段内抽取最多 1600 字符，最多提供 12 条候选。核对原词确实出现在样本中，简体目标自动转换候选译名。取消、失败和空结果都不会写入词表。
- 未保存词表时，直接启用仍走分批预扫描。本地每批缩至 1600 字符，连续两次提取报错后停止扫描。翻译请求只携带当前段落匹配的词对，最多 12 条且总长不超过 1000 字符，不截断单条词对。首次成功发送时，日志提示「首次命中」。这条提示本身不包含词表内容，也不能保证模型采纳。
- 临时书库使用自造短文和本机 Index-Translate 9B Q4_K_M 验证。一次英文 183 字符请求约 7.3 秒，返回 5 条。日文 58 字符约 7.6 秒，返回 5 条，其中「図書館」是可去除的普通词。数据仅代表这两次短样本。用命令行和浏览器分别试译，手改的 Mira Valen、Silver Harbor、Orin 在译文中均按指定写成「米拉·青岚」「霜银港」「欧临」，浏览器任务日志确认首次命中。
- Python 3.12 隔离全量回归 1504 项通过，11 项因缺少可选样书或供应商密钥跳过。新前端 137 项单元测试、两项类型检查、生产构建与 19 项 Chromium 端到端测试通过。术语用例验证搜索后修改译名、换书、切换目标语言、手机布局和取消草稿。本轮未重启托管模型的 8723 服务，未修改真实书库。

## 2026-12-18 续译设置、重译备份与进度恢复

- 工作台打开原书时读取有效断点。新版任务还会把可恢复的设置、原书和断点摘要写到隐藏的 `.书名.扩展名.resume.json`。旧 EPUB 优先读取断点中的分段、语言、翻译策略和章节，兼容的运行记录可以补充其他选项。原始记录缺失时提示核对。切换书籍不切换服务商、模型接口或密钥。
- 分段、逐句模式、章节、模型等关键设置不一致时，工作台提示冲突并提供「恢复上次设置」。WebUI 启动的 EPUB 任务若发现已译段落与原文不匹配，会在调用翻译模型前中止。直接调用命令行仍沿用原来的备份后重译行为。旧服务未启用进度保护时，新工作台会阻止直接重译已有工作。
- 从头重译需要确认。先备份正式译本及未完成的进度，备份失败则停止。进度 ZIP 包含断点、可恢复的设置和已有临时译本。损坏断点只提供文件包，不当作可续译进度。试译不清除断点。历史版本分别保留 20 份正式译本和 20 份进度，恢复进度不会替换正式译本、当前术语库或导出文件。
- 在隔离书库中用实际 CLI、EPUB 读写和离线翻译替身验证。5 段书翻译 2 段后中断，以另一种分段重新译完整本，再恢复旧进度，模型仅收到剩余 3 段。另用停在 27 段的合成 EPUB 检查中文界面、手机二次确认、进度备注和历史入口。未改动实际书库，也未重启托管本地模型的 8723 服务。
- 最终隔离回归通过 Python 3.12 测试 1511 项，另有 11 项因缺少可选样书或供应商密钥跳过。新前端两项类型检查、137 项单元测试、生产构建和 21 项 Chromium 端到端测试通过。CI 增加真实翻译子进程的离线回归。

## 2026-12-24 日语助读、术语读音与本地校对

- 日语助读默认使用平假名。支持通过 `MOLLIBRARY_UNIDIC_DIR` 指定兼容词典，保留原有 ruby，校验注音前后文本一致。按整词匹配术语读音，外来词支持参考专名拼写、复合词和同形候选。日语术语草稿可建议专名读音，`reading` 不进入翻译提示。
- 书籍详情可主动校对当前章节。模型只接收短上下文和候选，限定本机回环地址。按上下文和候选关联结果，导出复用选择，不改原件。不确定的部分外来词留空。每轮最多 120 处，退出页面或切换版本后临时选择清除。分层提示下日译简中可对单处残留平假名补译一次。
- 隔离实测使用本地 Index-Translate 9B Q4_K_M 单独实例。原始 EPUB 的首章 72 段经翻译器逐段翻译，自动提取的重复人名命中 22 段。发现一处夹杂日文，自动补译。再经实际助读路由校对 21 处，最终 1,343 组假名和 33 处原词或专名，EPUBCheck 零错误零警告，Calibre 7.6 转 AZW3 再转回后双语正文、标注与基字逐项一致。离线阅读页在 320、390、1030 像素宽度验证。未使用人工润色，译名、特殊拼写、语义及多音词仍需抽查。未验证 Kindle 真机。试译使用临时书库，书籍、模型响应和成品不入库、不提交。
- CI 后端范围加两组简体输出测试 279 项通过。前端生产构建、应用与 E2E 类型检查、137 项单测及两条 Chromium 端到端流程通过。确认无运行中的翻译、文档转换与定时任务后重启用户服务，8723 页面、助读 GET/POST 和托管 9B 模型健康检查通过。
