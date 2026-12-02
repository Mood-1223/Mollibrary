# 阶段 4：llama-server 生命周期与后台翻译电源管理实施报告

> **核心原则**：绝不误杀用户进程、绝不无限重启、绝不半写入/空写入检查点；后台长时翻译期间保持系统运行同时允许显示器正常熄屏。  
> **实施范围**：基于阶段 0 运行时审计结果并直接复用阶段 1 统一网络策略模块（`book_maker/network_policy.py`），不修改翻译 Prompt、`text_segmenter.py` 的 `PRESET_TIERS` 与代价函数、云端翻译质量架构及 `document_processing/` 子系统，零新增强制第三方依赖（纯 Python 标准库 + 既有依赖）。

---

## 1. 变更总览

| 文件 | 关键改动（含行号） | 解决的问题 |
|---|---|---|
| `webui/local_llm/runtime.py` | `_direct_opener:52` 接入阶段 1 `network_policy.build_urllib_opener`；`_read_log_head:81` / `_read_log_tail_bytes:90` / `log_tail:115` / `verify_offload:874` 有界读取；`build_args` 将默认 `--verbosity` 从 `4` 降为 `3`；`_pid_alive:184` Windows 改用 Win32 `OpenProcess + GetExitCodeProcess`；新增 `_pid_start_id:222`（`GetProcessTimes` 64 位 FILETIME / `/proc/<pid>/stat` / `ps lstart`）与 `_pid_image_path:284`（`QueryFullProcessImageNameW` / `/proc/exe`）；`_decode_windows_output:318` + `_pid_cmdline:338` 在 PowerShell 显式 `[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)` 并以 `[Console]::Out.Write` 输出（辅以 `locale`/`mbcs` 严格解码回退、非零退出/无法解码返回空串、带 `timeout=5s`）；`_is_ours:387` 校验 `owned` + 存活 + 启动时间 + 映像路径 + 命令行 + `--port` + `--alias`（出现 `\ufffd` 解码损失时归为不可靠解码而非「其他程序」）；`start` 尝试 `CREATE_BREAKAWAY_FROM_JOB` 平滑回退并写 v2 `pid.json`；`probe_health` / `fetch_models` / `models_ready` / `wait_health`（监测 `proc.poll()` 早退） / `verify_server_ready`（有界重试 + 指数退避 + 总时长上限）；`stop_managed:786` 强杀前二次复验 `_is_ours`（暂不可读归 `unverified` 保留记录不误删）并补齐 `taskkill` 超时 | 修复中文 Windows `_pid_alive` 恒 True 与非 ASCII 路径 PowerShell cp936 乱码误判、防 PID 复用误杀、消除 1.52GB 日志 OOM 与 trace 膨胀、Windows Job 隔离、启动早退不盲等 180s、真实 HTTP 健康与模型探测 |
| `webui/local_llm/__init__.py` | `_preferred_port:87` 让 `reuse()` 与 `setup()` 同样尊重 `BBM_LLM_PORT`；`reuse:95` 端口被占时先直连探测兼容外部共享 llama-server（只连不杀不写 `pid.json`）；`_start_and_verify:200` 接入 `wait_health(proc=proc)` + `verify_server_ready`、端口冲突有限换端口重试（上限 `MAX_START_ATTEMPTS=3`）、`except BaseException` 兜底清理加载期 Ctrl+C 残留 | 区分自有与外部共享实例、加载期中断零孤儿、端口 TOCTOU 有限重试不死循环 |
| `book_maker/keep_awake.py` | `_start_windows:118` 去除 `ES_DISPLAY_REQUIRED`，仅设 `ES_CONTINUOUS \| ES_SYSTEM_REQUIRED`；`stop:86` 同样声明 `DWORD` `argtypes`/`restype`；新增 `_start_linux:163`（systemd logind D-Bus inhibitor + `systemd-inhibit --what=sleep --mode=block` + stdin EOF 自动退出）；`_start_macos:143` 改为 `caffeinate -is -w <pid>`（去除 `-d` 且绑定 PID） | 允许显示器正常熄屏、补齐 Linux 防休眠、修复 Windows `stop()` 类型声明与 macOS 强杀孤儿 |
| `book_maker/errors.py`（新增） | 定义 `SERVICE_UNAVAILABLE_MARK`、`TranslationError`、`ServiceUnavailableError`、`EmptyTranslationError` | 明确区分服务侧错误与翻译内容错误，统一日志归因标记 |
| `book_maker/translator/chatgptapi_translator.py` | `translate:285` 末次重试失败后去掉多余 `sleep`；重试耗尽或返回空串时抛 `ServiceUnavailableError`，绝不静默返回空串 | 服务器崩溃时快速失败、不再静默污染检查点 |
| `book_maker/loader/epub_loader.py` | `_safe_print:62` 忽略 `BrokenPipeError`；`_process_paragraph:581` 每完成一段新译文即原子调用 `_save_progress()`（回放期不重复写）；`except KeyboardInterrupt:1211` / `except ServiceUnavailableError:1229` / `except Exception` 均**先保存检查点再打印** | 断管不丢进度、硬重启/强杀可从最后成功段落恢复、服务错误明确提示续译 |
| `book_maker/loader/txt_loader.py`<br>`book_maker/loader/srt_loader.py` | 拒绝将空译文写入检查点（抛 `ServiceUnavailableError`）；每完成一批新译文即原子 `_save_progress()`；异常分支先保存再 `_safe_print` | TXT/SRT 同步杜绝静默空译文与断管丢进度 |
| `webui/server.py` | `local_model_state:579` 新增 `probe=True` 实时探测；新增 `probe_local_service:627` / `ensure_local_service_ready:647` 与 `GET /api/local-model/health:1967`；`task_start:2022` 与 `ScheduleManager.tick` 在本地模式启动前强制过健康门禁（失败 503 不启译）；`classify_failure:402` 区分 `cause="service"` 服务错误；`recover_stale_runs:1572` 在 `_startup:1601` 清理遗留 `running` 记录与 `task_config.json`；`_shutdown:1613` 补齐停止 `DOCTASK`；`TaskManager._reader:1231` 异常断管保护并在退出时清零 `pid`/`proc`；`TaskManager.stop:1350` 捕获局部 `proc` 修复竞态；`outputs_export:2689` 迁入 `run_in_executor` 不阻塞事件循环 | 健康检查失败不开始翻译、消除状态失真、优雅关闭不留孤儿、事件循环零阻塞 |
| `bootstrap.py` | `check_port:421` 兼容 IPv6 绑定地址；`--stop-local:539` 识别 `external` / `unverified` 返回态 | 远程 IPv6/Tailscale 绑定兼容与清晰提示 |
| `tests/test_runtime_power.py`（新增） | 47 项离线/本地回环回归测试，覆盖健康检查、代理直连、进程所有权与 PID 复用、非 ASCII 中文/日文路径命令行 UTF-8 解码与不可读归 `unverified`、取消不杀共享服务、三平台电源管理、第 21/27 段服务崩溃恢复、即时持久化与断管保存、启动清理与大日志有界读取 | 全链路可重复回归验证 |
| `tests/test_webui_profiles.py`<br>`tests/test_webui_api_style.py` | 离线假端口测试夹具中 stub `server.ensure_local_service_ready`（符合原文件「不发任何真实网络请求」声明） | 与新增启动前真实健康门禁对齐 |

---

## 2. 健康检查流程与启动门禁

### 2.1 直连网络策略（绝不走代理）

`webui/local_llm/runtime.py:_direct_opener()`（`:52`）直接复用阶段 1 的 `book_maker.network_policy.build_urllib_opener(target=url)`（bootstrap 早期环境不可导入时安全回退至 `urllib.request.ProxyHandler({})`）。  
所有健康探测（`/health`）、模型列表探测（`/v1/models`）及短试译（`/chat/completions`）均经过该直连通道——即使系统处于 Clash 全局代理（`HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY` 大小写全开且无 `NO_PROXY`）下，本机 `127.0.0.1` 与 Tailscale 目标也不会经过任何代理服务器。

### 2.2 完整启动与译前门禁序列

```
1. 检查服务状态  → runtime.running_healthy(root) + runtime.alias_matches(api_base)
       │（已健康且为自有/共享兼容服务则直接复用）
       ▼
2. 检查首选端口  → runtime.port_is_free(127.0.0.1, port)
       │  • 若端口已被占：先直连探测 /health + /v1/models；
       │    若确为用户手动启动的兼容 llama-server → 直接连接复用（不杀、不写 pid.json）；
       │    若为无关程序 → 不触碰占用者，pick_port() 换空闲端口。
       ▼
3. 启动或连接    → runtime.start(...)（Windows 尝试 CREATE_BREAKAWAY_FROM_JOB，拒绝时平滑回退）
       │  • 写入 v2 pid.json（owned=True + PID + 启动时间 + 映像路径 + 命令行 + 端口）
       │  • 若遇端口 TOCTOU 绑定冲突，自动换端口重试，严格上限 MAX_START_ATTEMPTS=3 次（绝不无限重启）
       ▼
4. 等待 HTTP 健康 → runtime.wait_health(api_base, timeout_s, root, proc=proc)
       │  • 每次轮询先检查 proc.poll()，进程早退立即报 ServerError（绝不盲等 180s）
       │  • 端口已监听但返回 HTTP 503（Loading model）或 JSON status != "ok" 时持续退避等待，绝不误判就绪
       ▼
5. 验证模型可用  → runtime.verify_server_ready(api_base, expected_model="hymt2-local",
       │           max_attempts=5, base_delay=0.5, max_delay=8.0, total_timeout=...)
       │  • 校验 GET /health == 200 ok 且 GET /v1/models 包含目标模型别名
       │  • 重试有明确次数上限（默认 5 次）、指数退避与总时长上限
       ▼
6. 译前健康门禁  → WebUI task_start() 与 ScheduleManager.tick() 在 model_source="local" 时
       │           强制执行 await ensure_local_service_ready(...)
       │  • 任何一步失败 → 立即返回 HTTP 503 / 推迟定时任务，**绝不开始翻译**
       │  • 同时暴露 GET /api/local-model/health 供前端实时探测真实存活状态
       ▼
7. 开始翻译
```

---

## 3. 进程所有权、状态记录与日志安全

### 3.1 自有进程 vs 外部共享进程

Mollibrary 严格区分两类 `llama-server`：
- **Mollibrary 自己启动的（受管）**：由 `runtime.start()` 写入 `webui/.llm-cache/pid.json`（可通过 `BBM_LLM_CACHE` 重定向），标记 `"schema": "mollibrary-llama-pid-v2"` 与 `"owned": true`。
- **用户手动启动 / 共享复用的**：不写入 `pid.json`（或在记录中标记 `"owned": false`）。`running_healthy()` 只探测不停止，`stop_managed()` 返回 `"external"` 且绝不发送终止信号；取消翻译任务（`TaskManager.stop()`）全程仅向翻译子进程组发送 `CTRL_BREAK_EVENT`/`SIGINT`，永不调用 `stop_managed()`。

### 3.2 `pid.json` v2 身份记录与防 PID 复用校验

```json
{
  "schema": "mollibrary-llama-pid-v2",
  "owned": true,
  "pid": 12345,
  "server_path": "C:\\...\\llama-server.exe",
  "image_path": "C:\\...\\llama-server.exe",
  "cmdline": ["...\\llama-server.exe", "-m", "...", "--alias", "hymt2-local", "--host", "127.0.0.1", "--port", "8724", "..."],
  "cmdline_str": "...",
  "api_base": "http://127.0.0.1:8724/v1",
  "host": "127.0.0.1",
  "port": 8724,
  "started": "2026-12-02 17:00:00",
  "started_at": 1796202000.0,
  "process_start_id": "win:134406748642639973"
}
```

停止前 `_is_ours(rec)`（`runtime.py:355`）按以下五道防线逐项校验，任何一项不匹配或无法验证均拒绝触碰（绝不 `killall`、绝不按端口反查强杀）：
1. **所有权**：`owned` 不得为 `False`。
2. **存活探测（修复中文 Windows 缺陷）**：Windows 下改用 `ctypes` Win32 `OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION)` + `GetExitCodeProcess == STILL_ACTIVE(259)`，彻底摆脱中文 Windows `tasklist` GBK 文本导致 `_pid_alive(999999)` 恒为 `True` 的漏洞（`ERROR_ACCESS_DENIED` 判活并交后续身份校验保守拒绝）。
3. **进程启动时间（防 PID 复用核心）**：Windows 取 `GetProcessTimes` 64 位 `FILETIME`（`win:<ticks>`）；Linux 取 `/proc/<pid>/stat` 第 22 字段 `starttime`（`linux:<ticks>`）；macOS 取 `ps -p <pid> -o lstart=`（`posix:<lstart>`，带 5s 超时）。即使同一 PID 在毫秒级内被操作系统复用给另一个进程（甚至另一个手动 `llama-server`），启动时间不同即立刻拒绝。
4. **映像路径**：Windows 走 `QueryFullProcessImageNameW`，Linux 走 `/proc/<pid>/exe`，不符立刻拒绝。
5. **命令行 + 端口 + 别名**：Windows 下在 PowerShell 命令内显式设置 `[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)` 并以 `[Console]::Out.Write` 直接输出（避免 OEM 代码页 `cp936` 乱码与 80 列折行），解码按严格 UTF-8 → `locale`/`mbcs` 回退，均失败或非零退出返回空串（带 5s 超时）；命令行不可读或出现 `\ufffd` 解码损失时归为 `unverified` 并保留 `pid.json`，绝不误判为「其他程序」并清除记录。
6. **升级强杀前二次复验**：`stop_managed()`（`runtime.py:786`）在优雅退出等待期结束后、升级为 `taskkill /F` 或 `SIGKILL` 之前，**再次校验 `_pid_alive(pid)` 与 `_is_ours(rec)`**，彻底消除优雅等待窗口期内的 PID 复用误杀（若复验时仅因命令行暂不可读失败则保守返回 `unverified` 且保留 `pid.json`）；所有 `taskkill` 调用均带 `timeout=10s`。
7. **向后兼容**：对历史 v1 `pid.json`（无 `owned`/`process_start_id`），仍按 `server_path` + `--port` 校验识别，无缝平滑过渡。

### 3.3 大日志有界读取与 verbosity 降级

阶段 0 审计发现现场 `webui/.llm-cache/logs/llama-server.log` 已膨胀至 `1.52 GB`（因 GPU 模式硬编码 `--verbosity 4` 输出每请求 prompt cache / sampler trace 日志），且 `_read_log()`/`verify_offload()` 整文件 `read_text()` 存在 OOM 风险：
- `build_args()`（`runtime.py:447`）将 GPU 模式默认 `--verbosity` 从 `4` 降为 `3`（INFO，实测 `b12812` 已完整包含 `using device Vulkan0 ...` 与 `offloaded N/M layers to GPU` 两类卸载裁决行，并支持环境变量 `BBM_LLM_LOG_VERBOSITY` 按需覆盖）。
- `_read_log_head()` 限定最多读前 `512 KB`（设备/卸载行位于启动日志前 10 KB 内）；`log_tail()` / `_read_log_tail_bytes()` 从文件末尾 `seek` 读取最多 `64 KB`，O(1) 内存，面对 GB 级旧日志亦无 OOM 风险。

---

## 4. 服务器异常恢复、即时持久化与错误区分

### 4.1 第 21/27 段服务异常退出与断点续译

1. **禁止空译文静默落盘**：`ChatGPTAPI.translate()`（`chatgptapi_translator.py:285`）在 5 次有限重试（指数退避，末次失败去掉多余 32s sleep）耗尽或收到空响应时，抛出携带 `SERVICE_UNAVAILABLE::` 标记的 `ServiceUnavailableError`，不再静默返回 `""`。`TXTBookLoader` 与 `SRTBookLoader` 同步拒绝将空译文写入检查点。
2. **先落盘后打印（防断管丢进度）**：`EPUBBookLoader`、`TXTBookLoader`、`SRTBookLoader` 的 `except KeyboardInterrupt` / `except ServiceUnavailableError` / `except Exception` 均改为**先执行 `_save_progress()` + `_save_temp_book()`，再通过 `_safe_print()`（忽略 `BrokenPipeError`/`OSError`）输出日志**，避免父进程 WebUI 崩溃断开 stdout 管道时丢失进度。
3. **每段/每批即时原子持久化**：`EPUBBookLoader._process_paragraph()` 每完成一段新译文即执行一次原子 `_save_progress()`（`fsync` + 重试替换），回放期不重复写盘；`TXTBookLoader`、`SRTBookLoader` 每完成一批新译文即原子写盘。即使遭遇操作系统意外重启或 `SIGKILL`，重启后仍可从最后成功位置无缝续译。
4. **服务错误 vs 翻译错误区分**：
   - 翻译子进程遇服务故障抛出 `ServiceUnavailableError`（前缀 `SERVICE_UNAVAILABLE::`），打印「翻译服务不可用（进度已保存，可恢复续译）」。
   - `webui/server.py:classify_failure()`（`:402`）将其明确归类为 `cause="service"`（「服务错误：本地翻译服务不可用或无响应……重启本地模型后可继续续译」），与原文/内容类翻译错误（`crash`/`auth`/`quota` 等）清晰分离。
5. **不无限自动重启**：启动器端口冲突重试上限 `MAX_START_ATTEMPTS=3`；译前健康检查上限 5 次；翻译单段重试上限 5 次；定时计划每天每窗口至多尝试一次（`attempted_window`）。

### 4.2 WebUI 生命周期与远程绑定纪律

- **监听地址约定（延续阶段 1）**：`webui/server.py` 与 `bootstrap.py` 默认仅绑定 `127.0.0.1:8723`；远程访问必须显式配置 `BBM_WEBUI_HOST`（推荐 Tailscale 地址如 `100.x.y.z` 或 `tailscale serve` 反代），监听 `0.0.0.0` / `::` 时输出 `[SECURITY WARNING]` 并自动禁用「本机打开文件夹」；`llama-server` 始终固定监听 `127.0.0.1` 不对外暴露；`bootstrap.py:check_port()` 已补齐 IPv6 地址族兼容。
- **启停清理与事件循环保护**：
  - `_startup()` 调用 `recover_stale_runs()` 将上次异常崩溃残留的 `running` 运行记录修正为 `failed` 并删除遗留的含明文密钥 `task_config.json`；
  - `_shutdown()` 补齐停止 `DOCTASK` 并等待 `_reader_task`（仅调用其公开 `stop()`，未改动 `document_processing/` 内部）；
  - `TaskManager._reader()` 在读取异常路径安全关闭管道与终止子进程防死锁，退出时归零 `self.pid`/`self.proc`；`TaskManager.stop()` 捕获局部 `proc` 句柄避免回收竞态；
  - `outputs_export` 将 `ebook-convert`（最长 120s）迁入 `run_in_executor`，不再阻塞 SSE、状态查询与任务停止。

---

## 5. 后台防休眠（电源管理）与熄屏测试说明

### 5.1 跨平台电源管理实现（`book_maker/keep_awake.py`）

`book_maker/cli.py:716` 使用 `with KeepAwake():` 包裹整个 `make_bilingual_book()` 生命周期：活动翻译开始时获取、任务完成/用户暂停（`SIGINT`/`SIGBREAK`）/异常退出（`SystemExit`/`Exception`）时通过 `__exit__()` 立即释放。

| 平台 | 实现机制 | 行为特性 | 强杀/崩溃自愈 |
|---|---|---|---|
| **Windows** | `kernel32.SetThreadExecutionState(ES_CONTINUOUS \| ES_SYSTEM_REQUIRED)`（`start`）与 `SetThreadExecutionState(ES_CONTINUOUS)`（`stop`），两侧均显式声明 `DWORD` `argtypes`/`restype` | 仅阻止系统进入空闲睡眠，**刻意不设 `ES_DISPLAY_REQUIRED`**，允许显示器按系统计划正常熄屏省电防烧屏；不修改用户电源计划，无需管理员权限 | 线程/进程退出或被强杀时由 Windows 内核自动清除线程执行状态 |
| **Linux** | 优先 D-Bus `org.freedesktop.login1.Manager.Inhibit("sleep", ...)` 持 fd；不可用时回退 `systemd-inhibit --what=sleep --who=Mollibrary --why="Background book translation" --mode=block <python> -c "import sys; sys.stdin.read()"`（`stdin=PIPE`） | 仅抑制 `sleep`（suspend/hibernate），**不抑制 `idle`/熄屏**；无 systemd（容器/WSL）时静默降级无操作 | `stop()` 关闭 fd / 关闭 `stdin` 并终止子进程；即便被 `SIGKILL`，内核自动关闭 fd 与管道写端，抑制器立即释放不留孤儿 |
| **macOS** | `caffeinate -is -w <pid>` | `-i` 防空闲睡眠、`-s` 接交流电防系统睡眠，**不含 `-d`**（允许熄屏） | `-w <pid>` 绑定翻译进程 PID，即便被 `SIGKILL` 跳过 `atexit`，`caffeinate` 也会随目标进程退出自动销毁 |

> 注：所有平台均不拦截用户主动点击「睡眠」或合盖操作（符合操作系统安全规范）。

### 5.2 熄屏测试说明（自动化验证边界 + 实机验证步骤）

**自动化可验证部分（已在 `tests/test_runtime_power.py` 全部通过）：**
- Windows API 调用层断言：`KeepAwake.start()` 仅传入 `ES_CONTINUOUS | ES_SYSTEM_REQUIRED`（`0x80000001`），绝不含 `ES_DISPLAY_REQUIRED`（`0x00000002`）；`stop()` / 正常退出 / 异常退出均传入 `ES_CONTINUOUS`（`0x80000000`）释放。
- Linux 逻辑 mock 断言：D-Bus inhibitor fd 在 `start()` 持有、`stop()` 关闭；`systemd-inhibit` 回退命令行严格为 `--what=sleep --mode=block` 且绑 stdin EOF。
- macOS 逻辑 mock 断言：`caffeinate` 参数为 `-is -w <pid>`，不含 `-d` / `-dims`。

**物理熄屏与真实 OS 休眠行为（自动化无法验证，需人工实机核验）：**
1. **Windows 实机熄屏验证**：
   - 打开「设置 → 系统 → 电源和电池 → 屏幕和睡眠」，将「接通电源时关闭屏幕」临时设为 `1 分钟`、「使设备进入睡眠状态」临时设为 `2 分钟`。
   - 启动一本书的本地或云端翻译任务，确认终端日志出现 `[keep-awake] 翻译期间系统不睡眠（屏幕可正常熄灭；结束或中途停止后自动恢复）`。
   - 在管理员 PowerShell 中运行 `powercfg /requests`：
     - 期望结果：`SYSTEM` 节下出现当前 `python.exe` 进程（持有系统活跃请求），而 **`DISPLAY` 节下为空（无 `python.exe`）**。
   - 保持键鼠无操作超过 `1 分钟`：观察显示器正常熄灭；继续等待超过 `2 分钟`：通过另一台设备（或再次查看日志时间戳）确认系统未进入睡眠且翻译段落持续推进。
   - 点击 WebUI「停止」或等待翻译完成后再次运行 `powercfg /requests`：`SYSTEM` 节下的 `python.exe` 条目已消失，系统恢复正常睡眠策略。
2. **Linux 实机验证**：
   - 在带 `systemd-logind` 的桌面/服务器上启动翻译后，运行 `systemd-inhibit --list`：
     - 期望结果：出现 `WHO=Mollibrary`、`WHAT=sleep`、`MODE=block` 的条目（不包含 `idle`）。
   - 停止或完成翻译后再次运行 `systemd-inhibit --list`：该条目已消失。

---

## 6. 验证记录与暂缓项

### 6.1 本机实测验证结果

使用 `C:/Users/19693/Desktop/Mollibrary-main/.venv/Scripts/python.exe` 实测执行：
- `pytest tests/test_runtime_power.py -v -W ignore`：**47 passed**（37.41s）
- `pytest tests/test_webui_profiles.py tests/test_webui_api_style.py tests/test_webui_scheduler.py tests/test_network_policy.py -q -W ignore`：**111 passed**（100.40s）
- `pytest tests/test_webui_profiles.py tests/test_webui_api_style.py tests/test_webui_scheduler.py tests/test_webui_translation_flow.py tests/test_checkpoint_reliability.py -q -W ignore`：**113 passed**（114.69s）
- `pytest tests/test_epub_segments.py tests/test_epub_structure.py tests/test_text_segmenter.py tests/test_webui_proxy_logging.py -q -W ignore`：**117 passed**（62.75s）
- `python bootstrap.py --check`：只读诊断正常通过（退出码 0）。

### 6.2 暂缓 / 本机无法自动完成的项

1. **`document_processing/` 子系统内部审计项（遵守工程纪律「不动 `document_processing/` 子系统」）**：
   - `document_processing/pipeline.py` / `make_ebook.py` Windows `SIGBREAK` 优雅中断处理；
   - `document_processing/job_manager.py` `_finish()` 清理 `doc_job_config.json`、`recover()` 写回 reconciled state 及 `_reader()` 异常断管保护。
   - 注：`webui/server.py:_shutdown()` 中已安全补齐调用 `DOCTASK.stop()`，未触碰 `document_processing/` 任何文件。
2. **物理熄屏与真实跨平台（Linux/macOS）电源实机验证**：本机为 Windows 11 自动化测试环境，物理显示器熄灭、真实 `powercfg /requests` 观测以及 Linux `systemd-logind` / macOS `caffeinate` 实机行为无法在单测中物理触发，已按上文第 5.2 节给出完整实机验证清单；Windows API 调用层与 Linux/macOS 逻辑路径已全部通过自动化测试覆盖。
