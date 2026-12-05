# 开发进度

> 记录规则见 `docs/MISSION.md` 第一节：只记录当前阶段、已完成内容、下一步、真实测试结果、重要决策与阻塞项。所有"已完成"均以本次会话实际运行结果为准；未执行的验证明确标注为未验证。

## 当前阶段

Phase 1 — 现状盘点与关键修复（收尾）。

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

- Phase 1 收尾核查项（MISSION §二/§六 1.3）：简繁输出行为、代理失败报错、
  本地服务自动恢复的缺口核查（此前可靠性轮次已覆盖大部分，按需补缺）。
- Phase 2：`frontend-next` 新前端、概览与书库——尚未开始。
  （工作区核查于 2026-12-05：`git worktree list --porcelain` 仅有本仓库
  main 一个工作树，main 与 origin/main 同在 f20cd89，无领先提交。）

## 阻塞 / 待验收

- Kindle 实机试读、EPUBCheck、Calibre AZW3 转换：无设备/依赖未实测，
  待环境具备后按 Phase 4/6 验收，不以浏览器或离线工具冒充实机结果。
