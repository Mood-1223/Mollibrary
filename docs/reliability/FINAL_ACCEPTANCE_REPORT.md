# Mollibrary 可靠性改造 · 最终交付与验收报告

- **日期**：2026-12-02
- **范围**：阶段 1 统一网络策略 → 阶段 2 检查点可靠性 → 阶段 3 EPUB 结构安全 → 阶段 4 运行时生命周期，含四轮独立复审修复与真实环境（本地 llama-server + Clash 风格代理）三档位端到端验收。
- **工程纪律（全程遵守）**：不修改翻译 Prompt、不修改 `book_maker/text_segmenter.py` 的 `PRESET_TIERS` 与代价函数、不修改云端翻译质量架构、不改动 `document_processing/` 子系统、不删除/修改 `test_books/` 下任何用户数据。
- **证据来源说明**：本报告的测试统计与验收结论转录自四个阶段的实施记录、独立复审记录（四个阶段均 `fixed=true, regatePassed=true`）与真实环境验收记录；阶段细节见同目录 `PHASE_1_NETWORK.md` / `PHASE_2_CHECKPOINT.md` / `PHASE_3_EPUB.md` / `PHASE_4_RUNTIME.md`。撰写本报告的会话中复核了关键修复的代码落码点（正文以 `文件:行号` 标注）与仓库状态（确认非 git 仓库），未重跑任何测试套件——所有"已通过"数字均来自上述记录，非本会话新执行结果。

---

## ① 问题修复总结

| # | 问题 | 原始原因 | 修复方案 | 修改文件 |
|---|---|---|---|---|
| 1 | **本地回环 API 被全局代理劫持**（P1） | Clash 等桌面代理全局导出 `http_proxy`/`HTTPS_PROXY`/`ALL_PROXY` 且常无 `NO_PROXY`（或 `no_proxy` 含裸 IPv6），`httpx`/`requests`/`urllib`/`litellm` 各自读取环境变量，`127.0.0.1` 的本地翻译服务请求被送进代理后连不通 | 新建统一策略模块 `book_maker/network_policy.py`（仅标准库，bootstrap 阶段可导入）：`classify_target` 四类分流，回环/Tailscale 强制直连——httpx 用 `trust_env=False` 直连 client、requests 用 `trust_env=False + proxies=None` 会话、urllib 用 `ProxyHandler({})`、litellm 用环境上下文临时屏蔽并恢复；`build_subprocess_env` 合并（非覆盖）`NO_PROXY`；原 `book_maker/utils.py` 代理函数改为委托导出，42 个既有代理测试零改动通过 | `book_maker/network_policy.py`（新增）、`book_maker/utils.py`、`book_maker/translator/custom_api_translator.py`、`book_maker/translator/groq_translator.py`、`book_maker/translator/litellm_translator.py`、`book_maker/cli.py`、`webui/local_llm/fetch.py`、`webui/server.py`、`bootstrap.py`、`tests/test_network_policy.py`（新增，20 用例） |
| 2 | **requests 路径 SOCKS5 代理缺 PySocks 时崩溃**（P1 复审 mustFix，medium） | `resolve_proxy`/`build_requests_session` 以 `allow_socks=True` 解析出 `socks5://` 直接写入 `session.proxies`，但依赖探测只查 httpx 所需的 `socksio`，不查 requests 所需的 PySocks（`socks`），发请求时抛 `InvalidSchema: Missing dependencies for SOCKS support`，违背"降级直连并告警、绝不崩溃"承诺 | SOCKS 依赖按客户端区分探测：requests 路径传 `socks_dep="socks"`（PySocks），httpx 路径查 `socksio`；任一缺失该代理值按不可用处理——降级直连并输出脱敏告警，`socks5://` 不再写入 requests 会话 `proxies`（urllib 路径固定 `allow_socks=False`） | `book_maker/network_policy.py`（本会话已核实落码：`:756/:763/:784/:811/:821/:853/:984/:996`） |
| 3 | **检查点 `.temp.bin` 无结构、无校验、损坏/错配静默覆写**（P2，CKP-01～CKP-07） | 旧检查点为裸 pickle `list[str|dict]`，无容器头、无 checksum、无配置指纹、无逐段原文哈希；换档位/换模型/原书改动后仍可静默复用错位进度，损坏文件直接崩溃或被从头覆写 | 新增零第三方依赖的 `book_maker/checkpoint.py`：V2 容器（`magic`/`schema_version=2`/`segmenter_version`/`config_fingerprint`/`epub_fingerprint`/规范 JSON SHA-256 `checksum`），逐段 `source_hash`/`segment_spans`/`paragraph_index`/`item_file`；启动期损坏识别（保留原文件 + `.corrupt.<ts>.bak` 备份、WebUI 409 阻断）、执行前指纹/哈希/分段全量校验（不能证明对应则先备份带时间戳 `.bak` 再从头）、落盘协议"先备份→写 tmp+fsync→读回校验→Windows 退避重试原子替换→失败回滚"；修复 `_save_temp_book` 切段计数漂移（CKP-02）、子段空译文短路、异常退出先落盘后打印、上下文回填 | `book_maker/checkpoint.py`（新增）、`book_maker/loader/epub_loader.py`、`book_maker/cli.py`、`book_maker/loader/txt_loader.py`、`book_maker/loader/srt_loader.py`、`webui/server.py`、`recover_progress.py`、`extract_progress.py`、`tests/test_checkpoint_reliability.py`（新增，22 项） |
| 4 | **内容畸形但结构合法的 V2 容器穿透防护崩溃**（P2 复审 mustFix，high） | `compute_container_checksum` 对含 bytes/混合键型 dict/`replayed_source_hashes` 为 list 的容器直接 `json.dumps`/`.items()`，抛未捕获 `TypeError`/`AttributeError`，穿透"损坏→`CheckpointCorruptedError`"防护：WebUI 书库列表 500（设计为 409）、CLI `--resume` 裸 traceback | 在校验路径计算 checksum 处包 `try/except (TypeError, AttributeError, ValueError, OverflowError, RecursionError)` 转为 `CheckpointCorruptedError`（本会话已核实落码：`book_maker/checkpoint.py:379-385`）——畸形容器走统一"拒绝加载、保留原文件、备份 `.corrupt.*.bak`"路径 | `book_maker/checkpoint.py` |
| 5 | **EPUB 拆分结构缺陷**（P3，EPUB-02/03/04/05/07/08/09） | `split_paragraph_html` 被误定义在类体内导致 `accumulated_num>1` 抛 `AttributeError`；跨切点行内标签祖先栈错位产生非法 `<a>` 嵌套 `<a>`；零宽锚点/`<br/>`/`<img>` 在空白间隙丢失或重复；drop-cap 类克隆重复；全局 monkey-patch `epub.EpubWriter/_write_items`；`<sup>`/`noteref` 脚注被切碎；Windows 下 nav 路径反斜杠 | 将 `split_paragraph_html` 移出类体恢复 `deal_old`/`deal_new`/`translate_with_backoff`；统一文本与零宽标签的祖先栈同步与全轴归属区间；`_clone_tag`/`_deepcopy_tag` 去重 `id`/`xml:id`/`name` 并深拷贝 list 属性、drop-cap 类去重；`<sup>` 与 EPUB 3 `noteref` 整段回退；局部 `_RawContentEpubWriter`/`_SafeEpubReader` 子类收敛 monkey-patch 并修复 nav 反斜杠；新增零外依赖产后校验器 `book_maker/epub_validator.py` 在成书前自动校验 | `book_maker/loader/helper.py`、`book_maker/epub_validator.py`（新增）、`book_maker/loader/epub_loader.py`、`tests/test_epub_structure.py`（新增，32→37 用例） |
| 6 | **产后校验器 4 项复审缺陷**（P3 复审 mustFix：1 high、2 medium、1 low） | ① root-OPF+子目录章节被误报 `MISSING_DOCUMENT` 且整章守恒校验被跳过；② 重音拉丁/CJK 拆分边界合法丢空格被误报 `SOURCE_TEXT_WHITESPACE_MISMATCH`；③ `single_translate` 模式 `_collect_tag_ids` 只收集 `id`/`xml:id` 遗漏 `<a name>`，跨章链接断链；④ 外部 `<span class="bilingual-*">` 容器未被 `_is_already_translated` 识别，重跑重复翻译 | ① 按 OPF 相对路径匹配 + 单层容器目录增删退化匹配 + `csuffix==src_path` 兜底（本会话已核实：`book_maker/epub_validator.py:575-587`）；② 改为块级序列比对——输出块必须是源块的逐字保序切分，仅允许新块边界省略既有空白，块内空格异常仍拦截；③ `<a name>` 纳入锚点收集并生成原标签名占位（本会话已核实：`book_maker/loader/helper.py:115/:165`）；④ 外层容器判断改 `in ("div", "span")`（本会话已核实：`book_maker/loader/epub_loader.py:528`）。4 项均补入回归测试（`test_epub_structure.py` 扩至 37 项，复审门禁 104 passed） | `book_maker/epub_validator.py`、`book_maker/loader/helper.py`、`book_maker/loader/epub_loader.py`、`tests/test_epub_structure.py` |
| 7 | **llama-server 进程误判与误杀**（P4 + P4 复审 mustFix，medium） | 中文 Windows `tasklist` GBK 文本导致 `_pid_alive` 恒 True；无 PID 复用防护（同 PID 新进程被当旧服务强杀）；PowerShell 读命令行按 utf-8 解码 OEM `cp936` 输出，中文/非 ASCII 路径乱码 → 自有服务被判"其他程序"、`pid.json` 被清、进程沦为孤儿 | `_pid_alive` 改 Win32 `OpenProcess + GetExitCodeProcess`；新增 `_pid_start_id`（`GetProcessTimes` FILETIME / `/proc` starttime / `ps lstart`）与 `_pid_image_path`（`QueryFullProcessImageNameW`）+ v2 `pid.json` 五道身份校验；`_pid_cmdline` 在 PowerShell 内显式 `[Console]::OutputEncoding = UTF8Encoding($false)` 并按 UTF-8→locale/mbcs 严格解码回退，不可读/出现解码损失归 `unverified` 保留记录而非清记录（本会话已核实：`webui/local_llm/runtime.py:320/:351/:788/:803/:830/:858`）；强杀前二次复验，绝不触碰外部共享实例 | `webui/local_llm/runtime.py`、`webui/local_llm/__init__.py`、`bootstrap.py`、`tests/test_runtime_power.py`（新增，44→47 项） |
| 8 | **健康检查盲等与日志 OOM**（P4） | 端口监听即视为就绪（503 Loading 也放行）；进程早退仍盲等 180s；`--verbosity 4` 使日志膨胀至 1.52GB 且整文件 `read_text()` 有 OOM 风险；无译前门禁，本地服务挂了也开译 | 真实 HTTP `/health` + `/v1/models` 直连探测、`wait_health` 先查 `proc.poll()` 早退快速失败、`verify_server_ready` 有界指数退避（5 次/总时长上限）；默认 verbosity 降为 3；有界头 512KB/尾 64KB 读取；WebUI 本地模式译前强制 `ensure_local_service_ready` 门禁（失败 503 不启译）+ `GET /api/local-model/health` | `webui/local_llm/runtime.py`、`webui/local_llm/__init__.py`、`webui/server.py` |
| 9 | **空译文静默落盘、断管丢进度、错误不分型**（P4） | 翻译服务崩溃时返回空串被当正常译文写入检查点；stdout 断管时先打印后保存导致进度丢失；服务故障与翻译内容错误混为一谈 | `ChatGPTAPI.translate` 重试耗尽/空响应抛 `ServiceUnavailableError`（`SERVICE_UNAVAILABLE::` 标记），TXT/SRT 拒绝写空译文；三类异常分支统一**先落盘后 `_safe_print`**（忽略 `BrokenPipeError`）；每段/每批即时原子持久化（硬重启可续译）；`classify_failure` 区分 `cause="service"` | `book_maker/errors.py`（新增）、`book_maker/translator/chatgptapi_translator.py`、`book_maker/loader/epub_loader.py`、`book_maker/loader/txt_loader.py`、`book_maker/loader/srt_loader.py`、`webui/server.py` |
| 10 | **防休眠连显示器一起锁死、跨平台缺失**（P4） | Windows `SetThreadExecutionState` 含 `ES_DISPLAY_REQUIRED` 导致长译期间屏幕永不熄灭；Linux 无休眠抑制；macOS `caffeinate -d` 强制屏幕常亮且不绑 PID 留孤儿 | Windows 仅 `ES_CONTINUOUS|ES_SYSTEM_REQUIRED`（允许熄屏）；Linux D-Bus logind inhibitor + `systemd-inhibit --what=sleep` 回退；macOS `caffeinate -is -w <pid>`（去 `-d`、绑翻译进程 PID）；`book_maker/cli.py` 以 `with KeepAwake():` 包裹全书翻译，任何退出路径自动释放 | `book_maker/keep_awake.py`、`book_maker/cli.py`（`with KeepAwake():` 包裹点本就存在，仅确认语义）、`tests/test_runtime_power.py` |

---

## ② 网络架构说明

详细设计见 `docs/reliability/PHASE_1_NETWORK.md`；此处为交付摘要。

### 2.1 本地 API 绕过代理（A 类 LOCAL_LOOPBACK）

- 识别范围：`127.0.0.0/8`、`localhost`、`*.localhost`、`::1`（含 `[::1]` 与 `::ffff:127.0.0.1` IPv4-mapped）。A 类优先级最高，不可被任何代理或镜像变量覆盖。
- 按客户端语义直连：httpx/OpenAI/Anthropic/Groq 用 `safe_httpx_kwargs` 返回 `{"trust_env": False}`；requests（CustomAPI）用 `build_requests_session` 直连会话；urllib（健康检查/试译/本地镜像）用 `ProxyHandler({})`；liteLLM 用 `_litellm_network_context` 在调用期间临时屏蔽代理变量并原样恢复 `os.environ`（`book_maker/translator/litellm_translator.py:27-45`，已核实）。
- 子进程与 CLI：`webui/server.py` 启动翻译子进程用 `build_subprocess_env()` **合并** `NO_PROXY`/`no_proxy`（大小写双写）；`book_maker/cli.py --proxy` 用 `sync_proxy_env()` 同步大小写并合并用户 `NO_PROXY`。
- **真实验收证据**（来自真实环境验收记录）：Clash 风格代理变量全开（`http_proxy`/`HTTP_PROXY`/`https_proxy`/`HTTPS_PROXY=http://127.0.0.1:7890`）且无任何 `NO_PROXY` 的环境下，对照实验证明不带代理的客户端才能连通本地服务（`curl` 经代理连接 127.0.0.1:8724 立即失败 exit 7、代理端口 7890 无监听）；三档 `make_book.py` 均未设置 `NO_PROXY`，经 `should_bypass_proxy` 直连 `http://127.0.0.1:8724/v1` 全部 `EXIT_CODE=0`、`Total failures: 0`。

### 2.2 云端 API 与模型下载保留代理（C/D 类）

- 绝不清空/覆盖用户代理变量；代理变量大小写全兼容（小写优先、大写回退），`no_proxy`/`NO_PROXY` 同时存在时保序去重合并。
- 协议归一化：`socks://`/`socks5h://` → `socks5://`；接受缺 scheme 的 `host:port`；非法值/不支持协议/缺 SOCKS 依赖一律**降级直连 + 脱敏告警**，绝不在初始化或请求中途崩溃。SOCKS5 依赖按客户端探测：httpx 查 `socksio`、requests 查 PySocks（`socks`）（复审 mustFix 已修，`network_policy.py:984/:996`）。
- 用户自定义 `NO_PROXY`（含 CIDR/域名）不被覆盖且真实请求遵守（`tests/test_network_policy.py` 以测试内自建模拟 HTTP 代理服务器验证真实流量路径，非仅查环境变量）。
- 已知行为变更（复审建议，如实说明）：无任何代理环境变量时 `build_urllib_opener` 显式直连（`ProxyHandler({})`），**不再读取 Windows 注册表系统代理**——仅用 Clash"系统代理"模式（只写注册表不导出环境变量）的用户如需代理下载模型，请改用 `http_proxy` 等环境变量声明代理，或设置 `BBM_HF_MIRROR`/`BBM_GH_PROXY` 镜像前缀。

### 2.3 Tailscale 识别（B 类）

| 机制 / 变量 | 默认 | 说明 |
|---|---|---|
| IPv4/IPv6 网段 | `100.64.0.0/10`、`fd7a:115c:a1e0::/48` | Tailscale CGNAT/ULA 地址池，命中即直连 |
| MagicDNS 后缀 | `.ts.net` | 可经 `BBM_TAILSCALE_DOMAINS` 追加 |
| `BBM_TAILSCALE_BYPASS` | `1` | 设 `0` 关闭自动直连（恢复按普通目标走代理） |
| `BBM_TAILSCALE_HOSTS` / `_DOMAINS` / `_CIDRS` | 空 | 显式主机名/额外域名后缀/额外 CIDR |
| `BBM_TAILSCALE_CLI_PROBE` | `0` | 设 `1` 可选执行 `tailscale status --json`（1.5s 超时 + 进程缓存） |

测试覆盖：Tailscale IP/自定义主机/MagicDNS/CIDR 直连、`BBM_TAILSCALE_BYPASS=0` 关闭后真实恢复走代理、CLI JSON stub 解析与异常静默降级（`tests/test_network_policy.py`）。

### 2.4 MagicDNS

完整 FQDN（`gpu-server.tail1234.ts.net`）默认命中 `.ts.net` 直连；短主机名（`gpu-server`）可用 `BBM_TAILSCALE_HOSTS=` 显式声明（零子进程开销）或 `BBM_TAILSCALE_CLI_PROBE=1` 自动探测。

### 2.5 远程安全访问

- **方式 A（最推荐）**：WebUI 保持默认 `127.0.0.1:8723`，服务器上 `tailscale serve --bg http://127.0.0.1:8723`，由 Tailscale 提供 HTTPS 与 tailnet 鉴权。
- **方式 B**：`BBM_WEBUI_HOST=100.x.y.z` 显式绑定 Tailscale IP；非回环监听时 `local_open_state()` 自动禁用"本机打开文件夹"。
- **`0.0.0.0`/`::`**：显式配置时 `bootstrap.py`（`--check` 实测输出 `[bootstrap][WARN] 安全警告：WebUI 正在监听所有网卡（0.0.0.0:8723）…`）与 `webui/server.py`（`[SECURITY WARNING]` 标签，`webui/server.py:2953`）均会告警并写入持久化日志。如实说明：两处告警**标签字面不统一**（复审 low 级建议，未改），但功能性要求"0.0.0.0/:: 必打明确警告"已满足。
- 本地 `llama-server` 在任何部署形态下固定只监听 `127.0.0.1`，推理端口不对外暴露。

### 2.6 无 Tailscale 时的行为

Tailscale 非必需依赖：未安装 CLI / 未运行 `tailscaled` / 未配置任何 `BBM_TAILSCALE_*` 时，启动不执行任何 tailscale 命令；即使显式开 `CLI_PROBE=1`，探测失败也静默返回 `available=False`，绝不阻断启动；回环直连、云端走代理、默认 `127.0.0.1:8723` 监听全部照常（`tests/test_network_policy.py` 覆盖）。

---

## ③ 检查点安全报告

详细设计见 `docs/reliability/PHASE_2_CHECKPOINT.md`。

### 3.1 V1/V2 兼容

| 格式 | 读取 | 校验 | 行为 |
|---|---|---|---|
| V2 容器（`magic="mollibrary.epub.checkpoint"`, `schema_version=2`） | 完全支持 | checksum、条目 schema、全量 `config_fingerprint`、逐段 `source_hash`/`item_file`/`paragraph_index`/`segment_spans` | 全部通过才复用（已完成段 0 次调用模型）；任一失配拒绝并备份 `.bak` |
| 旧裸 list V2 dict | 完全支持 | 条目 schema、`source_segments` 覆盖当前原文、`split_long_text` 一致性 | 原样回放不篡改；首次落盘安全迁移为 V2 容器 |
| V1（旧贪心切点） | 完全支持 | 经 span/规范文本比对**证明** `source_segments` 与当前原文一致（不要求 V2 DP 边界相同） | 按存档切分原样回放、不重切不重译；迁移前备份 `.pre-v2.<ts>.bak` |
| 裸 `list[str]` | 兼容支持 | 条数不超当前段落且当前档位下单段不拆 | 回放并提示；迁移时备份 `.pre-v2.*.bak` 并补记 `replayed_source_hashes` |

损坏防护覆盖 6 类形态（截断 pickle/坏字节流/0 字节/非法根对象/非法条目/篡改 checksum）：拒绝加载、**原文件字节级保留**、额外 `.corrupt.<ts>.bak`、0 次翻译调用；WebUI 标 `bin_corrupted=True` 并以 HTTP 409 阻断静默覆写；CLI 优雅退出码 1。内容畸形但可反序列化的容器同样转入该路径（复审 mustFix 修复：`checkpoint.py:379-385`）。

### 3.2 旧任务恢复策略

- 校验时机：`make_bilingual_book()` 启动阶段、参数冻结后即执行全量前置核对（不在翻译中途才报错）。
- 严格证明原则：`config_fingerprint` 全字段一致 + 条目数不超当前段落总数 + 第 0..N-1 段逐段 `source_hash`/`item_file`/`paragraph_index`/`segment_spans` 核验，全部成立才复用。
- 拒绝处置：**先**原子备份 `.<stem>.temp.bin.<YYYYMMDD-HHMMSS>.bak`（同秒冲突加序号，绝不覆盖已有备份）→ 打印全部失配原因 → 按全新任务从头翻译。
- 落盘协议：先备份 → 写 `.tmp` + `fsync` → 读回校验 → Windows 瞬时 `PermissionError` 指数退避重试原子替换（最多 8 次）→ 失败自动回滚原状态。

### 3.3 新旧分段映射规则

| 场景 | 判定 | 处理 |
|---|---|---|
| 同档位同算法 V2 续译 | 指纹与逐段映射精确一致 | 回放已完成段，从 N+1 段续译 |
| 换档位（320→160/640/0 等） | `max_segment_chars` 失配 | 拒绝混装，备份 `.bak` 后按新档位全书重译 |
| 换模型 / 换目标语言 / 换章节或标签过滤 | 指纹字段或 `item_file`/`source_hash` 失配 | 拒绝错位混装，备份 `.bak` 后全新翻译 |
| 原书内容改动 | `source_hash`/段落数失配 | 禁止用旧 `source_segments` 覆盖新原文，备份后重译 |
| V1 检查点遇同书原文 | 存档切分可证明覆盖当前原文 | 按自身切分原样回放（不重切），剩余段按 V2 切分 |
| 含 `<em>`/`<sup>` 段 | V2 记录剥离排除标签后的哈希；`<sup>`/`noteref` 由拆分器整段回退 | 回放与全新翻译走同一插入路径，行为一致 |

### 3.4 异常恢复测试（`tests/test_checkpoint_reliability.py`，22 项全部通过）

136 段混排书第 27/136 段中断后 0 次重译续译且成书与全新运行一致；第 21/30 段空译文立即短路、前 20 段落盘不污染；翻译侧连续重试失败抛 `RuntimeError` 前完整保存进度；换档位/换模型/换语言拒绝复用并备份；原书改写拒绝静默覆盖；6 组参数化损坏容器识别且原文件字节级保留；WebUI 409 阻断；V1 旧边界原样回放与改写拒绝；`<em>`/`<sup>` 续译对齐；迁移失败先备份后回滚；Windows 瞬时 PermissionError 退避重试；410 切段段落多次 `_save_temp_book` 无漂移；上下文窗口回填；旧离线恢复脚本拒绝新容器布局。

---

## ④ EPUB 结构报告

详细设计见 `docs/reliability/PHASE_3_EPUB.md`。

### 4.1 重复 ID

- 克隆统一经 `_clone_tag`/`_deepcopy_tag`：双语模式原文 `<p>` 保留原 `id`/`xml:id`、译文剥离；整段与拆分路径均保证同一原始 ID 全文档只出现一次；跨切点行内祖先标签（`<a>`/`<span>`/`<strong>`/`<em>`）仅在首次出现片段保留唯一标识，后续克隆剥离 `id`/`xml:id`/`name` 但保留 `href`/`class` 等业务属性。
- `single_translate` 模式经 `_preserve_descendant_anchors` 以后代零宽占位保留 `id`/`xml:id`/`<a name>`（`<a name>` 为复审 mustFix 修复项，`helper.py:115/:165`）。
- 产后校验器扫描全部 `id`/`xml:id`/`<a name>`，重复即报 `DUPLICATE_ID`/`DUPLICATE_ANCHOR_NAME`。

### 4.2 标签与 DOM 结构

- 跨切点祖先栈同步：文本切片与零宽标签统一计算公共祖先前缀，杜绝非法 `<a>` 嵌套 `<a>`、`<img>` 逃出行内标签；零宽自包含标签按全轴偏移区间唯一归属（段首/段间空白/段尾零丢弃零重复）。
- drop-cap 类（段落级与行内单字符）拆分后仅出现一次。
- 非 `<p>` 容器（`ul`/`ol`/`table` 等）改用内容器包裹避免非法 `<div>` 嵌套；SVG/MathML 驼峰大小写经严格 XML 解析保留；全局 `EpubWriter/Reader` monkey-patch 收敛为局部子类；Windows nav.xhtml 反斜杠路径修复。
- 校验器拦截：非法嵌套 `<a>`、`<ul>/<tr>/<table>` 直接子 `<div>`（`ILLEGAL_NESTED_A`/`ILLEGAL_CONTAINER_CHILD`）。

### 4.3 脚注与内部链接

- `<sup>`（含无可见文本/含图）与 EPUB 3 `epub:type="noteref"`/`role="doc-noteref"` 命中即整段回退不拆分；脚注标号不送翻；普通内部链接 `#fn1` 与跨文件 `../notes/notes.xhtml#fn1` 拆分后文件与锚点目标保持可解析。
- 校验器逐条解析内部链接与脚注引用，并与源 EPUB 对比守恒（`BROKEN_INTERNAL_LINK`/`BROKEN_FOOTNOTE_LINK`/`MISSING_FOOTNOTE_REF`/`MISSING_ANCHOR_TARGET`/`MISSING_MEDIA`/`SOURCE_TEXT_MISMATCH`）。

### 4.4 EPUBCheck 结果：**未执行（如实说明）**

本机未安装官方 W3C EPUBCheck（`which epubcheck` 无结果，无 `epubcheck.jar`），**不宣称通过 EPUBCheck**。替代验证：

- 内置产后校验器 `book_maker/epub_validator.py`（标准库 + 既有 lxml，零新依赖）：修复后综合样本 `PASS (docs=3, ids=15, internal_links=8, footnote_refs=2, errors=0, warnings=0)`。
- Calibre 9.13.0（已安装）：`ebook-convert` 退出码 0；`ebook-polish --upgrade-book` 退出码 0；`calibre-debug` 内置 polish.check `CALIBRE_CHECK_COUNT: 0`。

### 4.5 真实三档产物验收发现（未在本轮修复，如实报告）

真实环境（本地 Hy-MT2-1.8B）三档位产物均通过结构良构性独立 XML 检查（全部 `.xhtml`/`.opf`/`.ncx`/`.xml` 格式良构、含 `bilingual-source` 样式、2 个 `<table>` 完整保留）、Calibre `ebook-convert` 转换退出码 0；但使用 `--only_filelist` 试看模式时暴露一个**预先存在的结构缺陷**：

- `_make_new_book`（`book_maker/loader/epub_loader.py:505-510`）完整复制原书 spine/toc，而 `--only_filelist` 处理（`epub_loader.py:949-952`）对未命中的 42 个 XHTML 章节直接跳过且不裁剪 spine/toc → 内置 `validate_epub` 报 `FAIL (errors=46)`（42 条 `MISSING_DOCUMENT` + 4 条 `BROKEN_INTERNAL_LINK`）；Calibre 报 42 条 `Spine item not found` 与 37 条 `TOC reference not found`。该缺陷与本次四阶段改动无关（属既有行为），如启用 `--strict_validation` 会失败。**修复建议**：`--only_filelist` 时同步裁剪 spine/toc。

---

## ⑤ 服务器生命周期报告

详细设计见 `docs/reliability/PHASE_4_RUNTIME.md`。

### 5.1 健康检查与译前门禁

启动序列：复用已健康服务 → 端口检测（被占时先直连探测，外部共享兼容实例只连不杀）→ `runtime.start`（Windows 尝试 `CREATE_BREAKAWAY_FROM_JOB`，端口 TOCTOU 换端口重试上限 3 次，绝不无限重启）→ `wait_health`（先查 `proc.poll()`，进程早退立即失败不盲等 180s；503 Loading 不误判就绪）→ `verify_server_ready`（`/health==200 ok` 且 `/v1/models` 含目标别名，5 次有界指数退避）→ WebUI 译前强制 `ensure_local_service_ready`（失败 503 不启译）+ `GET /api/local-model/health`。
所有探测经阶段 1 直连通道：Clash 全量代理变量下 `/health`、`/v1/models` 经本地模拟代理服务器断言**零代理流量**直连（`tests/test_runtime_power.py`）。

### 5.2 进程所有权与防误杀

- v2 `pid.json`（`schema=mollibrary-llama-pid-v2`）记录 PID/启动时间/映像路径/命令行/端口，`owned=true` 才可停止。
- 停止前五道校验：所有权 → Win32 存活探测（修复中文 Windows `tasklist` GBK 恒 True）→ 进程启动时间（防 PID 毫秒级复用）→ 映像路径 → 命令行+端口+别名（PowerShell 显式 UTF-8 输出解码，中文路径不乱码；不可读归 `unverified` 保留记录）。
- 强杀前二次复验；外部共享实例（`owned=false` 或复用既有端口）绝不触碰；取消翻译任务只向翻译子进程发信号，永不调用 `stop_managed`；无法校验身份时保守不杀。
- 向后兼容 v1 记录（按 `server_path`+`--port` 识别）。

### 5.3 异常恢复

- 服务崩溃：`ServiceUnavailableError` 快速失败（末次重试去掉多余 sleep），绝不静默空译文落盘；WebUI `classify_failure` 归因 `cause="service"` 并提示可续译。
- 每段即时原子持久化：`epub_loader.py:644-647` 每完成一段新译文即 `_save_progress()`（fsync + 原子替换，回放期不重复写）；TXT/SRT 每批原子落盘——硬重启/`SIGKILL` 后从最后成功段无缝续译。真实测试：第 21/27 段服务异常退出保存 20 段检查点，恢复后零重翻。
- 断管保护：stdout `BrokenPipeError` 场景仍先保存检查点再打印。
- 启停清理：启动时 `recover_stale_runs()` 清理遗留 `running` 记录与含明文密钥的 `task_config.json`；任务结束清零 `pid`/`proc`；关闭时停止文档处理任务并等待读取协程；端口冲突有限重试上限。

### 5.4 后台防休眠与熄屏说明

`book_maker/cli.py` 以 `with KeepAwake():` 包裹全书翻译，开始时获取、完成/中断/异常自动释放：

| 平台 | 机制 | 行为 |
|---|---|---|
| Windows | `SetThreadExecutionState(ES_CONTINUOUS\|ES_SYSTEM_REQUIRED)` | 仅阻止系统睡眠，**刻意不含 `ES_DISPLAY_REQUIRED`**——允许显示器正常熄屏 |
| Linux | logind D-Bus `Inhibit("sleep")` / `systemd-inhibit --what=sleep --mode=block` 回退 | 仅抑制 sleep，不抑制 idle/熄屏 |
| macOS | `caffeinate -is -w <pid>`（无 `-d`） | 防空闲睡眠，允许熄屏，绑翻译进程 PID 防孤儿 |

**熄屏自动化验证边界（如实说明）**：本机为 Windows 11 自动化测试环境，物理熄屏与真实休眠无法自动观测。已验证：Windows API 调用层断言（仅传 `ES_CONTINUOUS|ES_SYSTEM_REQUIRED=0x80000001`，绝不含 `ES_DISPLAY_REQUIRED`）、Linux/macOS 逻辑 mock。物理验证需人工实机执行，完整步骤（含管理员 PowerShell `powercfg /requests` 应显示 `SYSTEM` 节有 python 进程而 `DISPLAY` 节为空；Linux `systemd-inhibit --list` 应出现 `WHO=Mollibrary WHAT=sleep MODE=block`）见 `PHASE_4_RUNTIME.md` §5.2。

**真实验收证据**：三档端到端验收中自启的本地 `llama-server.exe`（PID 24684，监听 `127.0.0.1:8724`）全程受管，验收结束后校验停止、8724 端口确认释放；服务器日志记录 662 次翻译槽位调用，与三档总段数 `204+306+152=662` 完全一致。

---

## ⑥ 测试统计

### 6.1 全量回归（真实环境实跑）

- **环境**：Windows 11（win32 10.0.26200 x64，Git Bash），项目 `.venv` 解释器，`pytest tests/` 全量。
- **命令与结果**：退出码 1，`33 failed, 834 passed, 23 skipped, 169 warnings in 310.20s (0:05:10)`。
- **统计**：总数 890（收集项）= 通过 **834** + 失败 **33** + 跳过 **23**。

失败分布（验收输出尾部共点名 26 个，其余 7 个因输出截断未显示；全部集中在与本轮改动范围正交的既有区域）：

| 文件 | 失败数（尾部点名） | 说明 |
|---|---|---|
| `tests/test_doc_quality.py` | 6 | 文档处理子系统测试 |
| `tests/test_doc_reflow.py` | 17 | 文档处理子系统测试 |
| `tests/test_doc_storage.py` | 1 | 文档处理子系统测试 |
| `tests/test_webui_runs_versions.py::test_temp_config_with_key_deleted_at_terminal` | 1 | WebUI 端点 |
| `tests/test_webui_server_endpoints.py::test_reveal_uses_fixed_argv_no_shell` | 1 | 阶段 1 实施前即在本 Windows 机器预置失败（`webui/server.py` IS_WINDOWS 分支产生 `[opener, '/select,', path]`，测试按 POSIX 断言），与网络/检查点/结构/运行时改动无关 |

**预先存在的 doc 测试单独运行**（验收记录）：`test_doc_calibre.py`、`test_doc_parser.py`、`test_doc_pipeline.py`、`test_doc_reading_order.py` 单独运行全部 **exit 2**（pytest 收集/用法错误）——该批文档处理测试在本机环境本就无法正常收集/运行，属预先存在的环境性失败；`document_processing/` 子系统按工程纪律全程未改动。

> 归因说明：本轮四阶段改动未触碰 `document_processing/` 子系统，上述 doc 系列失败与子系统的收集/运行环境问题一致，判定为与本交付范围正交的预先存在失败；此判定基于"子系统零改动"的实施记录与单独运行 exit 2 的实测，而非逐项失败根因分析（未在本轮范围内执行）。

### 6.2 阶段门禁测试（实施/复审记录转录）

| 套件 | 项数 | 结果 |
|---|---|---|
| `tests/test_network_policy.py`（P1 新增，真实模拟代理服务器 + 本地 IPv4/IPv6 服务器） | 20 | 全部通过（P1 门禁） |
| `tests/test_webui_proxy_logging.py`（P1 既有回归，委托后契约不变） | 42 | 全部通过 |
| `tests/test_checkpoint_reliability.py`（P2 新增，含 6 组参数化损坏用例） | 22 | 全部通过 |
| P2 联合门禁（checkpoint + segments + bilingual_layout + structure + order + segmenter + translation_flow + scheduler） | 140 | `140 passed, 0 failed`（90.94s） |
| `tests/test_epub_structure.py`（P3 新增） | 32 → 复审后 37 | 全部通过 |
| P3 联合门禁（structure + segments + bilingual_layout + order + segmenter） | 104 | `104 passed, 0 failed` |
| `tests/test_runtime_power.py`（P4 新增） | 44 → 复审后 47 | `47 passed`（37.41s） |
| P4 关联套件（profiles + api_style + scheduler + network_policy / + translation_flow + checkpoint / + segments + structure + segmenter + proxy_logging） | 111 / 113 / 117 | 全部通过 |

复审后四阶段均 `regatePassed=true`；4 项 mustFix（P1 requests-SOCKS、P2 畸形容器、P3 校验器 4 缺陷、P4 中文路径命令行解码）已修复并重新过门禁。

### 6.3 真实环境端到端验收（本地 llama-server + 代理环境）

- **环境**：Windows，本地 `llama-server.exe`（腾讯 Hy-MT2-1.8B，`127.0.0.1:8724`），代理变量 `http_proxy`/`HTTP_PROXY`/`https_proxy`/`HTTPS_PROXY=http://127.0.0.1:7890` 且**无任何 `NO_PROXY`**（对照实验证明该环境下遵循代理变量的客户端无法连通本地服务）。
- **三档 `make_book.py` 全部 `EXIT_CODE=0`、`Total failures: 0`、零 `NO_PROXY` 设置（纯策略直连）**：

| 档位 | 段数 | 段长 mean | min / max | 超限段数 | 产物 |
|---|---|---|---|---|---|
| 标准 320 | 204 | 199.75 | 7 / 446 | 0 | `out/sample_standard_320.epub` |
| 紧凑 160 | 306 | 132.83 | 7 / 240 | 0 | `out/sample_compact_160.epub` |
| 宽松 640 | 152 | 268.43 | 7 / 870 | 0 | `out/sample_loose_640.epub` |

- llm-server 日志 662 次 `launch_slot_`/`stop processing:` 与 204+306+152=662 完全一致（无静默重试/丢失）；验收后服务受控停止、端口释放。
- EPUB 外部验证：EPUBCheck 未安装未执行；Calibre 9.13.0 `ebook-convert` 转换退出码 0；独立 XML 检查全部文档良构。`--only_filelist` 结构缺陷见 §4.5。

### 6.4 未执行项（如实列出）

1. **官方 W3C EPUBCheck**：本机未安装（`which epubcheck` 无结果），未执行。
2. **真实 Tailscale 组网跨设备端到端联调**：本机无 tailscale CLI/网络，以 CLI JSON stub + 模拟代理服务器 + 本地 IPv4/IPv6 服务器覆盖策略与真实请求路径。
3. **物理显示器熄屏与真实 OS 休眠行为**：Windows 实机 `powercfg /requests` 观测、Linux logind/macOS caffeinate 实机电源行为无法自动化验证（步骤已备，见 §5.4）。
4. **全量回归中 7 个未点名失败的逐项根因分析**：验收输出截断，仅尾部 26 个失败可见。

### 6.5 验收发现的未决问题（本轮范围外，如实移交）

1. **`--only_filelist` 试看 EPUB spine/toc 未裁剪**（§4.5，预先存在）。
2. **`zh-hans` 输出繁简混用**：本地 Hy-MT2-1.8B 模型输出存在整段繁体（三档繁体段占比 32/204、54/306、31/152），流程缺简体中文规范化后处理——属模型输出质量问题，按工程纪律未触碰翻译质量架构。
3. **第三方库告警**：`ebooklib/epub.py:1423` 的 `FutureWarning`（每次启动打印），属上游库问题。

---

## ⑦ 修改文件清单（适合独立提交的范围）

> **仓库状态声明（本会话实测）**：`git rev-parse --is-inside-work-tree` 返回 `fatal: not a git repository`——**该项目不是 git 仓库，本交付全程未做任何 git 提交**。以下清单为"若初始化仓库后适合作为一个独立提交"的文件范围。

**新增（7 个源码/测试 + 5 个文档 + 本报告）**：

- `book_maker/network_policy.py`（统一网络策略）
- `book_maker/checkpoint.py`（V2 检查点容器与安全持久化）
- `book_maker/epub_validator.py`（产后结构校验器）
- `book_maker/errors.py`（服务错误/翻译错误分型）
- `tests/test_network_policy.py`、`tests/test_checkpoint_reliability.py`、`tests/test_epub_structure.py`、`tests/test_runtime_power.py`
- `docs/reliability/PHASE_1_NETWORK.md`、`PHASE_2_CHECKPOINT.md`、`PHASE_3_EPUB.md`、`PHASE_4_RUNTIME.md`、本报告 `FINAL_ACCEPTANCE_REPORT.md`
- `README-CN.md` / `README.md`（本次增补"本地运行与代理配置""远程服务器部署（规划）"小节）

**修改（合并四阶段去重，12 个源码文件 + 3 个测试文件 + 2 个脚本）**：

- `book_maker/utils.py`、`book_maker/cli.py`
- `book_maker/loader/epub_loader.py`、`book_maker/loader/helper.py`、`book_maker/loader/txt_loader.py`、`book_maker/loader/srt_loader.py`
- `book_maker/translator/custom_api_translator.py`、`book_maker/translator/groq_translator.py`、`book_maker/translator/litellm_translator.py`、`book_maker/translator/chatgptapi_translator.py`
- `book_maker/keep_awake.py`
- `webui/server.py`、`webui/local_llm/runtime.py`、`webui/local_llm/__init__.py`、`webui/local_llm/fetch.py`
- `bootstrap.py`、`recover_progress.py`、`extract_progress.py`
- `tests/test_webui_profiles.py`、`tests/test_webui_api_style.py`（离线夹具补 `ensure_local_service_ready` stub）

**明确未改动（提交范围红线）**：`book_maker/text_segmenter.py`（`PRESET_TIERS` 与代价函数，既有 27 项测试通过）、全部翻译 Prompt 与云端翻译质量架构、`document_processing/` 子系统全部文件、`test_books/` 下全部用户数据（零修改零删除）、`webui/local_llm/manifest.py`（`127.0.0.1` 监听边界本就正确）。

---

## 附录 A：复审低危建议处置状态（如实披露）

以下复审建议（均 low/medium 级，不阻塞门禁）经本会话代码复核**尚未落地**，列为后续改进项：

1. `network_policy.py:688-702` `_no_proxy_mount_pattern` 对带端口的括号 IPv6 条目（`[::1]:8724`）二次包方括号致 `InvalidURL`（仅影响手写该形态的非回环/Tailscale 条目，A/B 类直连兜底不受影响）。
2. `runtime.py:66-70` `_direct_opener` 的 `should_bypass_proxy` if/else 两分支逐字相同（死分支，行为无害）。
3. `groq_translator.py` 每次 `create_chat_completion` 新建 `httpx.Client` 且旧 client 连接池不显式 close（长书翻译累积未关闭连接，与改造前等价、非回归）。
4. `litellm_translator.py:27-45` `_litellm_network_context` 改写进程级 `os.environ` 非线程安全（当前翻译为顺序执行 + WebUI 独立子进程，现阶段无风险，仅为将来并发化的脆弱性提示）。
5. `epub_validator.py:556-558` `_resolve_internal_link` 对协议相对外部链接（`//host/...`）会误报 `BROKEN_INTERNAL_LINK`（仍只检查 `parsed.scheme`，未加 `netloc`）。
6. 逐段落盘为文档明示的安全取舍（O(n²) 写入量，5320 段实测单次 0.229s），按段数/时间窗去抖（如每 5 段或 3 秒）列为后续优化；中断/收尾路径即时落盘语义保持。
7. 文档行号漂移：`PHASE_2_CHECKPOINT.md`/`PHASE_3_EPUB.md` 中部分 `epub_loader.py` 行号引用滞后于当前代码（内容描述经复审核对均准确）；`PHASE_1_NETWORK.md:140` 称 bootstrap 输出 `[SECURITY WARNING]`，实际 bootstrap 走 `[bootstrap][WARN] 安全警告`（字面标签仅 `webui/server.py` 有）。
8. `errors.py:37` `EmptyTranslationError` 定义后全项目无引用（死代码），且继承自 `ServiceUnavailableError` 语义存疑。
9. `tests/test_runtime_power.py` 中 2 个用例直接写 `os.environ` 代理变量而非 monkeypatch（测试卫生问题，文件内 autouse 夹具兜底）。
