# 开发进度

> 记录规则见 `docs/MISSION.md` 第一节：只记录当前阶段、已完成内容、下一步、真实测试结果、重要决策与阻塞项。所有"已完成"均以本次会话实际运行结果为准；未执行的验证明确标注为未验证。

## 当前阶段

Phase 3 真实模型验收仍待可用配置；Phase 4.1 一级排版预览、Phase 4.2 EPUB 阅读器首版和 Phase 4.3 零重译排版 EPUB 导出均已实现。Phase 5 的 PDF 处理/逐页校正、运行监控和设置页已迁移首版；监控页首轮浏览器验收通过，复制按钮已在合成日志上实测，常驻旧服务仍需重启才能加载新 API，浏览器下载点击和真实指标刷新待验收。一页合成文本 PDF 已通过隔离 CLI 实际产出 EPUB/AZW3/TXT；WebUI 上传 API 与全任务流仍待在可响应的 ASGI 环境验收。Phase 6 发布准备已开始，中英文 README 已说明 `/next/` 并行入口、构建步骤和当前默认入口状态。Calibre 已通过合成双语 EPUB → AZW3 烟测；Phase 2 的真实后端上传/详情流程、真实双语书籍、EPUBCheck 和 Kindle 实机验收仍待做。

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

- Phase 1 §1.3 核查已完成：代理失败提示和本地服务健康检查/异常恢复已有实现与回归测试，
  本次全量测试通过。简体中文目标目前映射为模型提示词 `simplified chinese`，没有
  后处理归一化；历史可靠性报告记录过简体目标混入繁体的真实样例。本环境缺少私有
  测试书籍与 API 密钥，无法安全重跑真实模型样例；该项保留为待真实样本验收，不宣称已解决。
- Phase 2：已建立 Vue 3 + TypeScript + Vite 新前端并接入 `/next/` 并行入口；实现可折叠桌面导航、移动端抽屉、响应布局、中文与英文文案、概览、书库、书籍详情、封面读取 API，以及 API/SSE 客户端与任务状态管理。旧前端仍保留。
  - 实测通过：`npm run typecheck`、`npm test`（Vitest：1 个文件、4 项通过）、`npm run build`；最新折叠导航改动后的 `npm run typecheck` 和 `npm run build` 也通过。后端 `tests/test_webui_books_flow.py` 通过轻量 ASGI app 挂载生产路由，以合成 EPUB 验证 multipart 上传→列表→元数据/目录→封面和缓存、同名及并发同名上传不覆盖、同秒同大小源书更改后缓存失效，**7 passed / 8 warnings**；`tests/test_webui_epub_cover.py tests/test_webui_frontend_next.py` 为 **5 passed / 1 warning**；相关 Python 文件 `py_compile` 与 `git diff --check` 通过。ASGI 测试使用新建 `/tmp` 目录运行，未启动主应用调度器。
  - 浏览器实测：应用内 Chromium 打开 `/next/layout`，390×844、768×1024、1366×768、1920×1080 四种视口均无横向溢出；平板 768px 使用导航抽屉，打开/关闭正常。排版页字体和阅读顺序控件会即时改变示例预览；切到“仅译文”后原文从可访问树中隐藏，恢复默认后原译文均重新出现。首次检查在 768px 发现侧栏导致内容宽度紧张和约 5px 溢出；将侧栏切换断点从 `md` 提到 `lg` 后复验通过。控制台无 error/warn。断点调整后 `npm run typecheck` 与 `npm run build` 通过，`git diff --check` 通过。用户界面连接真实运行中的后端后上传并查看详情仍待验收。
  - Phase 2 基础改动已本地提交为 `93c9d14`。工作区核查于 2026-12-05：`git worktree list --porcelain` 仅有本仓库 main 一个工作树；Phase 1 提交 `d78dc29` 已在其后本地落盘。

## Phase 1.3 缺口核查

- 代理失败路径：`book_maker/errors.py`、EPUB/TXT/SRT 加载器与
  `tests/test_webui_proxy_logging.py` 覆盖代理错误日志和用户可见恢复信息；全量套件通过。
- 本地服务恢复：`webui/local_llm/runtime.py`、`webui/local_llm/__init__.py` 与
  `tests/test_runtime_power.py` 覆盖 `/health`、`/v1/models`、健康状态识别、异常服务
  阻止任务启动和陈旧运行状态恢复；全量套件通过。
- 简繁输出：`book_maker/utils.py` 将 `zh-hans` / `zh-hant` 映射为模型语言提示，
  未发现输出后处理。历史报告含简体目标混入繁体的实测样例；本次未调用真实模型，
  因仓库测试书籍和模型密钥不可用。是否增加归一化应先取得可复现的目标语言样本，
  避免误改专名、引用和原文保留内容。

## Phase 3.1 翻译工作台（进行中）

- `webui/frontend-next/` 新增翻译工作台：选择书籍和语言、云端/本地来源、三种现有策略、原译文顺序、智能分段、术语库/上下文、Prompt 与样式、高级代理、断点续译及快速试译（段落数和 EPUB 章节范围）；展示任务状态、进度、停止控制与 SSE 日志。书籍详情和概览已提供入口。
- 复用现有 `/api/config`、`/api/languages`、`/api/books`、`/api/books/toc`、`/api/local-model/health`、`/api/task/*`。浏览器不读取或回传明文云端密钥；任务请求中的 `api_key`、`api_base`、`model_name` 均为空，由服务端按所选来源解析配置。
- `.gitignore` 的 `lib/` 规则改为仅匹配仓库根目录 `/lib/`，避免忽略新前端必需的 `src/lib/` 源码。
- 本次验证：`npm run typecheck` 通过；`npm test` 为 **2 个文件、8 项通过**；`npm run build` 通过（Vite 生成生产包）。尚未通过真实浏览器验证交互/响应式，也未连接运行中的后端执行真实试译或正式翻译；不能以构建与单测替代这些验收。
- 翻译工作台的下一步验收仍是浏览器交互、后端真实试译、正式翻译与续传；模型中心初版另见 Phase 3.2。

## Phase 3.2 模型中心（进行中）

- 新增 `/models` 云端/本地设置页，复用 `/api/config`、`/api/local-model/health`、`/api/models/fetch` 与 `/api/model/verify`。支持云端 API Base、协议和模型名称、保存/显式删除云端密钥、本地健康状态与启动命令，以及共享翻译默认策略、分段长度、温度、术语库、上下文和 Prompt。
- 读取配置时密钥始终为空输入框；只显示“已保存”状态。仅在用户键入替换密钥或勾选删除时写入 `api_key`；浏览器请求复用服务端掩码标记来调用云端模型列表，不读取明文已存密钥。本地验证请求不带云端凭据。自动协议按 API Base 路径推导，避免旧存储覆盖用户当前选择。
- 本次验证：`npm run typecheck` 通过；`npm test` 为 **3 个文件、14 项通过**；`npm run build` 通过；翻译键审计无缺项。模型/配置后端契约套件 `tests/test_webui_profiles.py tests/test_webui_api_style.py tests/test_webui_server_endpoints.py tests/test_webui_proxy_logging.py` 在隔离 `/tmp` 路径和假客户端下 **137 passed / 15 warnings**；`git diff --check` 通过。未连接真实运行中的服务，也未调用云端/本地模型或浏览器验证页面交互。
- 顺序队列与现有定时调度器已在 Phase 3.3 完成首版，详见下节。真实模型/续传验收仍待可用配置。

## Phase 3.3 顺序队列与定时调度（实现完成，验收进行中）

- 在现有 `ScheduleManager` 上扩展持久化顺序队列，没有新增第二个执行循环或并行翻译。旧版单书计划启动时迁移为单项队列；计划状态记录队列游标与已完成书目，重启后从首个未完成项继续。队列单次最多 50 本，拒绝重复书目、试译任务、运行中替换队列及已有双语成品的书目；计划保存时剔除云端密钥并清理 URL 凭据。支持跨午夜窗口并沿用原暂停/续译逻辑。
- 新增 `/next/schedule` 页面：编辑服务器本地每日运行窗口、跨日续译选项与书目顺序，添加/移除/调序队列项，显示倒计时、服务器时区、当前任务进度和调度事件。每项保存当前共享翻译默认值快照；凭据仍在任务启动时由服务端解析。已有双语成品的书籍在界面禁选，API 拒绝新加入，调度器遇到旧计划中的已有成品时跳过且不覆盖；已完成队列项在调序时保留完成状态。
- 本次实测：`tests/test_webui_scheduler.py` **27 passed / 7 warnings**；前端 `npm run typecheck` 通过，`npm test` **3 个文件、14 项通过**，`npm run build` 通过；`git diff --check` 通过。用例覆盖旧单书计划迁移、凭据剔除、队列顺序/去重/游标持久化、完成后顺序推进、运行中拒绝替换、已有成品拒绝与跳过。
- 尚未验证：真实浏览器交互与响应式、实际等待跨午夜/隔夜调度、真实模型试译/正式翻译/暂停续译/服务重启续传。未启动公开服务，未调用真实模型。
- 单句分段最小能力已在 Phase 3.4 完成，详见下节。有可用配置后执行真实模型验收；同时完成 Phase 2 浏览器视口检查。

## Phase 3.4 单句分段模式（实现完成，真实模型验收待做）

- EPUB 分段器新增单句模式：复用已有句界识别，每句独立送翻，不把短句合并，也不按目标字符数拆开超长单句。保留既有智能长度分段默认行为。翻译工作台和模型中心均可设单句默认值；工作台可逐任务切换，定时队列保存设置快照。TXT/SRT 不应用此选项。
- WebUI 任务配置到 CLI 临时配置完整透传；检查点指纹仅在 `single_sentence=true` 时增加字段，旧版默认分段检查点指纹保持不变，单句与目标长度模式之间切换时不能静默混用检查点。
- 本次实测：`tests/test_epub_segments.py tests/test_checkpoint_reliability.py` **44 passed / 58 warnings**；`tests/test_webui_profiles.py -k 'build_command or single_sentence'` **3 passed / 43 deselected**；前端 `npm run typecheck` 通过，`npm test` **3 个文件、16 项通过**，`npm run build` 通过；Python `py_compile` 与按 CLI 文件 CRLF 规则执行的 `git -c core.whitespace=cr-at-eol diff --check` 通过。
- 尚未连接真实模型。本模式只用离线样例验收英文缩写、中文句界/引号、超长单句与 EPUB 原文译文对齐。
- 下一步：取得可用模型与合法样本后，完成 Phase 3 要求的真实试译、正式翻译、暂停恢复、服务重启续传及定时窗口验收；并完成 Phase 2 浏览器视口验收。

## Phase 4.1 统一排版参数与一级即时预览（实现完成，交互验收待做）

- 新增 `/next/layout` 排版工作台，使用统一 `LayoutSettings` 参数对象管理原文/译文字体、字号、字重、RGB 灰度、行距、段距、对齐、首行缩进、页边距和阅读顺序。字体当前提供继承默认、系统衬线、系统无衬线选项；尚未打包开源字体文件。
- 新增不可覆盖/删除的“原始默认”预设；个人预设可另存、修改、删除，存储在当前浏览器的 localStorage。加载时校验参数并忽略损坏数据。
- 一级预览使用明确标记的内置示例文本，按 Kindle Oasis 79:105 屏幕比例显示。参数改动立即更新 HTML/CSS 预览；该预览本身不重打包 EPUB、不调用模型。真实试译文本、单双屏阅读与分页由 Phase 4.2 阅读器提供；零重译导出见 Phase 4.3。
- 本次验证：前端 `npm run typecheck` 通过，`npm test` **4 个文件、19 项通过**，`npm run build` 通过；`git diff --check` 通过。排版页四种视口、移动导航抽屉、字体切换和阅读顺序即时预览已在应用内浏览器手动验收；预设保存/重载和真实 EPUB 交互仍待验收。
- 下一步：用真实试译 EPUB 完成单屏/双屏阅读器浏览器验收；随后实现零重译排版、EPUB 校验与 Calibre 导出。

## Phase 4.2 EPUB 阅读器（首版已接入，真实书籍与浏览器验收待做）

- 在排版工作台新增真实 EPUB 阅读区域，从 `/api/outputs` 选择书库内已有的双语 EPUB 成品，并通过受限的 `/api/download?name=...` 读取文件；前端只接受列出的 EPUB 文件名，后端继续把文件名限制在书库目录。
- 使用 epub.js 0.3.93（BSD-2-Clause）本地解析和渲染 EPUB。单屏支持目录跳转、上一页/下一页；双屏分别显示原文和译文，共用章节选择及翻页控制。两屏章节跳转同步。排版工作台的字号、字体、字重、灰度、行距、段距、缩进、对齐、页边距和阅读顺序应用到 iframe 内容；阅读预览不写回 EPUB、不调用模型。
- 阅读 iframe 明确禁用书内脚本与弹窗，并在章节内容注入前加入 CSP：只允许 EPUB 内部 data/blob 资源，屏蔽外部网络、表单、对象和嵌套 frame，同时允许同源/blob 基准地址解析相对链接。阅读顺序调整只交换相邻且带有已知双语 class 的容器，不挪动其他 EPUB 标签。epub.js 按需加载，排版路由懒加载，静态资源随本地前端构建。BSD-2-Clause 与 MIT 第三方许可证随前端资源提供。
- epub.js 声明的 `@xmldom/xmldom` 仍限制在有安全公告的 0.7.x，因此 npm override 固定到修复版 0.8.15；本次 `npm audit --omit=dev` 为 **0 项生产依赖漏洞**。安装时完整审计报告 **8 项中危、3 项高危开发依赖问题**，需在全局依赖整理时另行核查。
- 本次实测：前端 `npm run typecheck` 通过，`npm test` **5 个文件、22 项通过**，`npm run build` 通过（首页 484.56 KB、EPUB 阅读器按需分包，无 Vite 超限警告），`git diff --check` 通过。Vitest 新增目录展开、原译文样式、可信阅读顺序、书内脚本/外部请求限制等测试。
- 真实书库 EPUB、阅读器目录/脚注/图片/表格、双屏分页和 Kindle 实机尚未验收；本次没有可用的双语 EPUB 样本。排版页视口与一级示例交互已在浏览器检查，这不代表真实书籍验收。
- 下一步：在真实双语 EPUB 和浏览器环境下验收不同目录、脚注、图片、表格与单双屏同步，并验收 Phase 4.3 导出；随后接入 EPUBCheck/Calibre。

## Phase 4.3 零重译排版 EPUB 导出（实现完成，真实书籍验收待做）

- 新增 `book_maker/layout_export.py`，复用共享 `LayoutSettings`、现有安全 EPUB 读写器与 `validate_epub`。在现有 `style/bilingual.css` 追加带标记的覆盖区块，只更新该区块；保留文件原有其他 CSS。仅交换相邻且可一一配对的 `.bilingual-source` / `.bilingual-translation` 容器；结构无法确认时拒绝导出。单译文/单原文模式用 CSS 隐藏另一侧。
- 新增 `/api/outputs/layout`：只接受书库内双语 EPUB，写出新的唯一排版版本；先写临时文件并运行结构、内部链接、锚点、脚注与源文完整性校验，全部通过后才原子发布。源文件哈希前后复核一致。实现不调用翻译客户端或翻译 API。
- `/api/outputs` 把排版版标记为 `layout: true`、`canonical: false`，可在详情页下载、定位、阅读和经 Calibre 转换；中间产物仍不可转换。排版工作台可以选择已有双语正本/试译版/排版版，应用当前参数另存；支持从已有排版版再次导出且不累积版本后缀。
- 本次离线合成 EPUB 验证：`tests/test_layout_export.py` **8 passed**；覆盖源哈希不变、两组以上双语配对与顺序切换、样式保留、脚注锚点、未知配对拒绝、校验失败或源文件变化时不发布、重复排版版本及 API 索引。相关后端定向集 **13 passed / 44 deselected**。前端 `npm run typecheck` 通过、`npm test` **5 个文件 / 23 项通过**、`npm run build` 通过；Python 编译与 `git diff --check` 通过。全量 `pytest -q -rs` 本轮运行停在 6% 且无新输出，已中断；这次全量结果未完成，也未报告失败项。
- Calibre 烟测：本机 Calibre 7.6.0 的 `ebook-convert` 将本地合成双语 EPUB 转为 AZW3 成功，输出 11,773 字节；源 EPUB 的内置 `validate_epub` 校验通过。该结果确认本机转换工具可运行，不代表真实书籍兼容性或 Kindle 实机验收。
- 未验证：没有真实双语 EPUB 样本，EPUB 阅读器的目录、脚注、图片、表格、双屏分页、EPUBCheck 和 Kindle 实机验收均未完成。环境没有 Java，EPUBCheck 暂不可运行。排版页视口与一级示例交互已在浏览器检查；测试使用本地合成 EPUB，不代表真实书籍或设备验收。
- 下一步：取得合法真实双语 EPUB 后，实测目录、脚注、图片、表格、单/双屏与新排版文件下载；环境具备 Java 后运行 EPUBCheck，并完成 Kindle 实机验收。

## Phase 5.1 运行监控（首版已接入，常驻服务重载与部分操作待验收）

- 新增 `webui/routers/system_monitor.py`：通过 `psutil` 返回 CPU、内存、书库所在磁盘和 WebUI 进程运行时间；指标缺失时使用 `null` 和可读错误，不用 0 伪装。NVIDIA 指标通过 `nvidia-smi` 读取，调用超时 1.5 秒且每 5 秒缓存；通用 GPU 名称复用 `webui/local_llm/devices.py`，只在首次监控请求后台枚举一次。无设备/驱动指标时明确报告不可用。
- 新增 `/api/system/metrics` 和 `/api/local-model/logs`；本地模型日志复用现有有界 `runtime.log_tail`。新前端 `/monitor` 页面 5 秒刷新系统/任务状态，可查看翻译与 PDF 速度、本地推理配置和 WebUI/翻译/本地模型日志，支持级别筛选、搜索、复制和下载。`webui/requirements-webui.txt` 增加 `psutil>=5.9`。
- 本次验证：`tests/test_webui_system_monitor.py` 原有 **3** 项监控指标用例通过；新增有界尾读与 limit 夹取回归后单独重跑该文件为 **7 passed / 7 warnings**。前端 `npm test` 为 **8 个文件 / 38 项通过**，`npm run typecheck`、`npm run build`、Python `py_compile` 和 `git diff --check` 通过。临时回环 FastAPI 服务的 HTTP smoke 中，`GET /api/system/metrics` 与 `GET /api/local-model/logs?limit=10` 均返回 **200**；CPU/内存/磁盘可读取，当前无 `nvidia-smi`，没有本地模型日志文件，页面会标记为不可用。监控页将 HTML SPA 回退显示为可读错误；日志加载期间禁用复制/下载，并丢弃源切换后的过期响应。
- 本次修复：复制失败使用独立错误提示，复制成功状态计时器会在重复复制时重置并在卸载时清理；空日志和无筛选结果禁用复制/下载。服务日志 API 改为最多读取末尾 256 KiB，避免整文件读入；任务日志的 limit 夹在 1–1000。
- 浏览器验证：合成日志搜索与“仅警告”筛选已验证；本轮复制按钮真实写入剪贴板，内容为筛选后的 `2026-12-05 10:20:01 WARNING smoke beta warning`。浏览器下载按钮未能完成点击验证；下载内容和三类文件名由 Vitest 覆盖。常驻服务重启后对实际指标 API 的浏览器请求及恢复成功后的完整指标显示仍待验收。旧服务重启留待用户安排，避免中断当前服务。
- 本轮聚焦的 `tests/test_webui_system_monitor.py tests/test_webui_proxy_logging.py` 组合运行达到 150 秒上限后以退出码 **124** 结束，没有完整结果；单独监控测试 7 项通过。GLM 报告其 Python 聚焦验证 **49 passed**，但 Codex 未独立复现这组组合结果。

## Phase 5.2 PDF 文档与逐页校正（新前端首版已迁移，真实任务验收待做）

- 新增 `/next/documents` 与 `/next/documents/:id/review`，复用既有 `/api/doc/*` 子系统和任务队列：PDF 上传/能力检查、解析与 OCR 配置、分析/处理任务控制、进度与日志、结果下载、导入翻译书库、质检、成品清理，以及按页查看 PDF 原图和文本块、保存人工修订、撤销修订、复核状态、LLM 校对与重新建书。新增独立文档任务 SSE 客户端；未另建处理算法或任务循环。
- 实测：前端类型检查、构建通过；Vitest 已覆盖文档 API 与 SSE；浏览器打开文档页并从真实 WebUI 读取文档能力和空文档列表，390×844、768×1024、1366×768、1920×1080 无横向溢出；逐页校正路由能加载，使用不存在的测试 ID 时显示后端 404 提示且没有浏览器错误/警告。未上传、删除或启动真实文档任务。
- 后端文档 API 的 pytest `TestClient` 用例在 `TestClient.__enter__` 处挂起；另以最小 `TestClient(FastAPI())` 复现，挂起在通用 anyio/Starlette portal 启动，不在文档路由。`/api/doc/info` 的探测函数直接调用均在 1 秒内返回，常驻 WebUI 的只读页面请求也成功；所以没有把测试客户端挂起误报为路由失败，也没有改生产路由绕过它。文档全任务生命周期、OCR 与真实逐页校正仍待端到端验收。
- 本轮隔离 CLI 烟测用 PyMuPDF 生成一页文本 PDF，执行真实 `make_ebook.py` 流水线（OCR auto、LLM 校对关闭），退出码 0，产出 EPUB 17,915 字节、AZW3 38,083 字节和 TXT 124 字节；输出位于自动清理的 `/tmp` 目录，没有读写用户书库或调用翻译模型。API 上传的 `asyncio.run_in_executor` 探针中，写盘 worker 已完成且临时 PDF 文件存在，但等待它的 asyncio 主循环仍停在 selector；这与现有 TestClient/全量 pytest 挂起一致。当前无法据此区分纯测试运行时问题与部署方式差异，未改生产路由；需要可响应的 WebUI/ASGI 运行环境再完成上传→任务→产物验收。
- 当前重新运行 `timeout 180 .venv/bin/python -m pytest -q -rs` 于 5% 无输出，到 180 秒以退出码 **124** 终止；本次全量结果未完成，未报告为通过或失败。

## Phase 5.3 设置与环境诊断（新前端首版已迁移，部分端到端动作待做）

- 新增 `/next/settings` 与移动端设置导航：支持主题/语言切换入口、运行依赖和本地模型诊断、书库/文档库/运行目录、模型中心与排版工作台跳转、配置 JSON 导入/导出、缓存空间统计及逐本/全部清理确认。导出不包含 API key；API Base 会移除用户名/密码、敏感查询字段和片段，导入只接受受支持配置字段且忽略密钥。
- `/api/info` 增加真实 `runs_dir` 和 `local_open_reason`；新增 `POST /api/directories/reveal`，只接受服务端固定的 `books`/`runs`/`documents` 目录 ID，要求本机回环请求与同源，并使用不经 shell 的固定打开器参数。定向后端用例 **3 passed**；`/api/info` 扩展断言 **1 passed**。Vitest 新增 URL 凭据过滤用例。
- 实测：前端 `npm run typecheck` 通过，Vitest **6 个文件 / 27 项通过**，`npm run build` 通过；后端相关 Python `py_compile` 与 `git diff --check` 通过。浏览器 `/next/settings` 从真实运行的 WebUI 读取版本、Python、Calibre、OCR 依赖、本地模型状态及书库/文档库路径；窄屏视口宽度 357 CSS px，页面和 body 均无横向溢出，移动抽屉出现“设置”入口，控制台 error/warn 为空。
- 完整 `tests/test_webui_server_endpoints.py` 本轮无法跑完：停在第一条 `test_verify_models_fail_does_not_block_translate`；5 秒定时栈多次显示 pytest 主线程在 `asyncio.run` 的事件循环 selector 等待、executor worker 空闲，没有异常或路由栈，手动中断。新增目录端点 3 个用例和 `/api/info` 字段用例已分别运行通过；完整模块仍待排查，不能报告为通过。
- 当前常驻后端进程尚未重载本次 `/api/info` 改动，因此本次浏览器的运行目录显示为空；服务重启后应读取新增字段。未在浏览器点击清缓存、导出配置或打开文件夹按钮；缓存删除及本机目录打开的接口分别由确认 UI 和桩替身回归覆盖。真实用户配置文件的往返导入/导出、缓存删除与不同桌面/远程部署环境仍待实测。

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
- 浏览器视口验收：排版页已在应用内 Chromium 检查 390×844、768×1024、1366×768、1920×1080，全部无横向溢出；768px 抽屉导航、字体和阅读顺序即时预览已验证。Phase 2 尚需连接真实后端走通上传、列表和详情流程；Phase 4 尚需用真实双语 EPUB 验证阅读器。
- Phase 5 端到端验收：PDF 真实上传/分析/OCR/建书/格式导出与逐页修订尚未实测；监控页日志搜索、级别筛选和复制已在浏览器验收，浏览器下载按钮与常驻 WebUI 重启后的指标刷新待验收。配置导入导出、缓存清理和允许目录打开尚未执行真实 UI 动作；重启后也需核验 `runs_dir` 显示。
- Kindle 实机试读与 EPUBCheck：无 Kindle 设备，且当前环境没有 Java；待条件具备后按 Phase 4/6 验收，不以浏览器或离线工具冒充实机结果。Calibre 7.6.0 已通过合成 EPUB 的 AZW3 转换烟测；真实双语书籍的转换与阅读效果仍待验收。
