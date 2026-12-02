# 阶段 1：统一网络代理管理与 Tailscale 兼容

本文档说明 Mollibrary 统一网络策略模块（`book_maker/network_policy.py`）的设计与落地细节，涵盖四类出站请求分流、各 HTTP 客户端库语义适配、Tailscale 与 MagicDNS 识别规则、远程服务器安全访问以及无 Tailscale 环境的行为边界。

---

## 1. 文字版网络架构图（入站与出站解耦）

```text
+------------------------------------------------------------------------------+
|  客户端入站（Inbound：设备 -> Tailscale 私有网络 -> Mollibrary WebUI）        |
+------------------------------------------------------------------------------+
  [笔记本 / 手机 / 平板浏览器]
        |
        |  推荐方式 1: tailscale serve (HTTPS 反代至本机 127.0.0.1:8723)
        |  推荐方式 2: BBM_WEBUI_HOST=<Tailscale-IP> 直连 http://100.x.y.z:8723
        |  (不推荐 0.0.0.0；若显式配置 0.0.0.0/:: 启动时打印明确安全警告)
        v
+------------------------------------------------------------------------------+
|  Mollibrary 主机 / 服务器                                                    |
|                                                                              |
|  [WebUI (FastAPI/Uvicorn)]   默认监听: 127.0.0.1:8723                        |
|        |                                                                     |
|        |  build_subprocess_env() 合并 NO_PROXY/no_proxy（保留用户代理）       |
|        v                                                                     |
|  [翻译子进程 / CLI / Bootstrap]                                              |
|        |                                                                     |
|        +---> 统一策略入口: book_maker/network_policy.py                      |
|              - classify_target()        四类目标分类                         |
|              - should_bypass_proxy()    直连裁决                             |
|              - resolve_proxy()          代理归一化与脱敏告警                 |
|              - get_http_client_config() httpx / requests / urllib 适配       |
|              - validate_network_config() 监听安全与代理合法性校验            |
|        |                                                                     |
|        +====== A 类: LOCAL_LOOPBACK (127.0.0.0/8, localhost, ::1) ==========>|---> [本机 llama-server 127.0.0.1:8724 / Ollama]
|        |       强制直连 (trust_env=False / ProxyHandler({}))，绝不走代理      |     (始终固定监听 127.0.0.1，不暴露到外部网卡)
|        |                                                                     |
|        +====== B 类: TAILSCALE (100.64.0.0/10, fd7a:115c:a1e0::/48, .ts.net)=>|---> [Tailscale 对端推理节点 / 私有镜像]
|        |       默认直连（规则可配置、BBM_TAILSCALE_BYPASS=0 可关闭）          |
|        |                                                                     |
|        +====== C 类: CLOUD_API (OpenAI / Claude / DeepSeek / Groq / XAI...) =>|---> [用户系统代理 HTTP/HTTPS/SOCKS5] ---> [云端 API]
|        |       保留用户代理与用户 NO_PROXY（socks:// 自动归一化）             |     (未配代理或命中用户 NO_PROXY 时直连)
|        |                                                                     |
|        +====== D 类: MODEL_DOWNLOAD (HuggingFace / GitHub / 镜像源) =========>|---> [用户系统代理 HTTP/HTTPS] ----------> [HF / GitHub]
|                保留用户代理（若镜像本身在回环/Tailscale，按 A/B 优先直连）     |
+------------------------------------------------------------------------------+
```

入站访问（用户设备通过 Tailscale 访问 WebUI）与后端出站请求（WebUI / 翻译进程调用本地模型、云端 API 或下载模型）完全解耦：即使服务端在远程通过 Tailscale 对外提供 WebUI，本机 `llama-server` 仍只监听 `127.0.0.1` 并直连，云端 API 仍按服务器自身代理变量出站。

---

## 2. 本地 API 如何绕过代理（A 类：LOCAL_LOOPBACK）

桌面代理客户端（Clash、V2Ray 等）常全局导出 `http_proxy` / `https_proxy` / `ALL_PROXY` 且不带完整 `NO_PROXY`，或者在 `no_proxy` 中包含裸 IPv6 地址（如 `::1`）。

Mollibrary 通过多层保障确保本地回环请求**绝不**被代理劫持：

1. **统一目标识别（`is_loopback_host` / `classify_target`）**：
   - 完整识别 `127.0.0.0/8`、`localhost`、`*.localhost`、`::1`（含 `[::1]` 与 IPv4-mapped `::ffff:127.0.0.1`）。
   - A 类优先级最高，无法被任何代理或下载镜像变量覆盖。
2. **按 HTTP 客户端库语义显式使用 Direct Client**：
   - **`httpx` / `OpenAI` / `Anthropic` / `Groq`**：通过 `safe_httpx_kwargs(api_base=...)`（`get_http_client_config("httpx", ...)`）对直连目标直接返回 `{"trust_env": False}`（不挂载任何代理 transport，不读取任何代理环境变量），从根源规避 `httpx` 对 `NO_PROXY` CIDR/裸 IPv6 的解析缺陷。
   - **`requests`（`CustomAPI` 等）**：通过 `build_requests_session(target=...)` 返回 `session.trust_env = False` 且 `proxies={"http": None, "https": None}` 的直连会话。
   - **`urllib`（`webui/local_llm/runtime.py` 健康检查与试译、`webui/local_llm/fetch.py` 本地镜像）**：`runtime.py` 使用固定直连的 `_LOCAL_OPENER = build_opener(ProxyHandler({}))`；`fetch.py` 通过 `build_urllib_opener(target=url)` 对回环目标返回 `ProxyHandler({})`。
   - **`liteLLM`**：调用 `completion(...)` 时由 `_litellm_network_context()` 合并 `NO_PROXY`/`no_proxy`，并对需直连的 `api_base` 在局部上下文临时屏蔽代理变量，调用结束后原样恢复 `os.environ`。
3. **子进程与 CLI 环境同步**：
   - `webui/server.py` 启动翻译子进程时调用 `build_subprocess_env()`，**合并而非覆盖** `NO_PROXY` 与 `no_proxy`（大小写双写），追加 `127.0.0.1,localhost,::1` 及启用时的 Tailscale 规则。
   - `book_maker/cli.py` 处理 `--proxy` 时调用 `sync_proxy_env()`，同步写入 `http_proxy`、`https_proxy`、`HTTP_PROXY`、`HTTPS_PROXY` 避免大小写冲突，同时保留用户原有 `NO_PROXY` 并合并默认直连条目。

---

## 3. 云端 API 与模型下载如何保留代理（C 类 / D 类）

Mollibrary **绝不全局关闭代理**，也不清空用户的 `HTTP_PROXY` / `HTTPS_PROXY` / `ALL_PROXY` 或覆盖用户自定义 `NO_PROXY`：

1. **环境变量大小写全兼容**：
   - 代理变量按小写优先、大写回退读取（`http_proxy`/`HTTP_PROXY`、`https_proxy`/`HTTPS_PROXY`、`all_proxy`/`ALL_PROXY`）。
   - `no_proxy` 与 `NO_PROXY` 同时存在时（POSIX 环境）保序去重合并，保留用户两侧所有规则。
2. **协议归一化与健壮降级**：
   - 将桌面代理常见的 `socks://`、`socks5h://` 归一化为 `httpx` 支持的 `socks5://`。
   - 接受缺 scheme 的手填 `host:port`（按 `http://` 代理处理）。
   - 归一化 `no_proxy` 中的裸 IPv6（`::1` -> `all://[::1]`），避免 `httpx.Client` 创建阶段抛 `InvalidURL`。
   - 若遇到非法代理值、不支持协议（如 `socks4://`）或缺少 SOCKS 依赖，降级直连并输出明确告警，绝不在初始化或请求中途崩溃。SOCKS5 依赖按客户端区分探测：`httpx` 路径查 `socksio`，`requests` 路径查 PySocks（`socks` 模块），任一缺失该类请求均降级直连并告警（例如 requests 会话不会把无法使用的 `socks5://` 写入 `proxies`，避免运行时抛 `InvalidSchema: Missing dependencies for SOCKS support`）。
3. **D 类模型与运行时下载（`webui/local_llm/fetch.py`）**：
   - `huggingface.co`、`hf.co`、`hf-mirror.com`、`github.com`、`githubusercontent.com` 及 `BBM_HF_MIRROR` / `BBM_GH_PROXY` 外部镜像归为 `MODEL_DOWNLOAD`，保留用户代理。
   - 若镜像本身部署在本机回环或 Tailscale 节点，按 A/B 类优先直连。
   - `book_maker/network_policy.py` 顶层仅依赖 Python 标准库，确保 `bootstrap.py` 在 `.venv` 尚未创建前也能安全调用。
4. **凭据与日志安全**：
   - `safe_proxy_desc()` 与 `scrub_proxy_credentials()` 剥离 `scheme://user:pass@host` 中的用户名与密码；普通日志与所有网络配置告警中均不记录明文凭据。

---

## 4. Tailscale 识别规则（B 类：TAILSCALE）

Tailscale 流量默认识别并直连（不经由外部代理转发），且所有规则均可配置、可关闭：

| 机制 / 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| 默认 IPv4 网段 | `100.64.0.0/10` | Tailscale CGNAT 地址池 |
| 默认 IPv6 网段 | `fd7a:115c:a1e0::/48` | Tailscale ULA 地址池 |
| 默认 MagicDNS 后缀 | `.ts.net` | 标准 Tailscale MagicDNS 域名后缀 |
| `BBM_TAILSCALE_BYPASS` | `1`（启用） | 设为 `0`/`false`/`no`/`off` 关闭 Tailscale 自动直连（关闭后按普通目标走代理或用户 `NO_PROXY`） |
| `BBM_TAILSCALE_HOSTS` | 空 | 逗号分隔的显式 Tailscale 主机名、MagicDNS 短名或 IP（如 `gpu-box,100.88.1.2`） |
| `BBM_TAILSCALE_DOMAINS` | 空（追加到 `.ts.net`） | 逗号分隔的额外 MagicDNS 域名后缀（如 `.tail1234.ts.net`） |
| `BBM_TAILSCALE_CIDRS` | 空（追加到默认网段） | 逗号分隔的额外 CIDR（非法 CIDR 会在校验中告警并忽略） |
| `BBM_TAILSCALE_CLI_PROBE` | `0`（关闭） | 设为 `1` 时可选执行 `tailscale status --json`（1.5s 超时 + 进程缓存）自动提取 tailnet 后缀与节点名 |

---

## 5. MagicDNS 处理

- **完整 FQDN（如 `gpu-server.tail1234.ts.net`）**：默认命中 `.ts.net` 后缀，无需额外配置即可识别为 `TAILSCALE` 并直连。
- **自定义后缀**：通过 `BBM_TAILSCALE_DOMAINS=.my-tailnet.internal` 追加识别。
- **MagicDNS 短主机名（如 `gpu-server`）**：
  - 方式 1（推荐，零子进程开销）：设置 `BBM_TAILSCALE_HOSTS=gpu-server`；
  - 方式 2（自动探测）：设置 `BBM_TAILSCALE_CLI_PROBE=1`，自动从 `tailscale status --json` 读取 `MagicDNSSuffix`、`Self` 与 `Peer` 的 `HostName` / `DNSName` / `TailscaleIPs`。

---

## 6. 远程服务器安全访问指南

> **重要安全前提**：Mollibrary WebUI 当前**无内建用户鉴权**，远程访问必须依赖私有网络与访问控制列表（ACL）保护。

1. **本地模型永远只监听 `127.0.0.1`**：
   - `llama-server` 的监听地址在 `webui/local_llm/manifest.py` 与 `runtime.py` 中固定为 `127.0.0.1`，不对外暴露推理端口。
2. **WebUI 远程访问的两种推荐方式**：
   - **方式 A（最推荐：`tailscale serve` 反代）**：
     WebUI 保持默认绑定 `127.0.0.1:8723`，在服务器上执行：
     ```bash
     tailscale serve --bg http://127.0.0.1:8723
     ```
     由 Tailscale 提供 HTTPS 证书与 tailnet 鉴权，服务器物理网卡不监听任何外部端口。
   - **方式 B（显式绑定 Tailscale IP）**：
     ```bash
     BBM_WEBUI_HOST=100.x.y.z BBM_WEBUI_PORT=8723 ./webui/start_webui.sh
     ```
     仅在 Tailscale 虚拟网卡监听，不暴露到局域网/公网网卡；启动时会打印 Tailscale 远程模式提示，`local_open_state()` 会自动关闭「本机打开所在文件夹」按钮。
3. **禁止随意绑定 `0.0.0.0` / `::`**：
   - 若显式配置 `BBM_WEBUI_HOST=0.0.0.0` 或 `::`，`bootstrap.py` 与 `webui/server.py` 都会通过 `describe_bind_security()` 输出明确的 `[SECURITY WARNING]` 并写入持久化日志 `webui/logs/server.log`。

---

## 7. 无 Tailscale 时的行为

Tailscale **不是** Mollibrary 的强制依赖：

- 未安装 `tailscale` CLI、未运行 `tailscaled`、未配置任何 `BBM_TAILSCALE_*` 环境变量时：
  - 启动不执行任何 `tailscale` 命令（`BBM_TAILSCALE_CLI_PROBE` 默认关闭）；
  - 即使显式开启 `BBM_TAILSCALE_CLI_PROBE=1`，`detect_tailscale_info()` 在找不到可执行文件、命令失败或超时时均静默返回 `available=False`，绝不抛异常或阻断启动；
  - 本机回环直连、云端 API 走代理、模型下载走代理与默认 `127.0.0.1:8723` 监听均完全照常工作。

---

## 8. 实施变更与核查清单

- **新增模块**：`book_maker/network_policy.py`（统一网络策略与四类分流）。
- **兼容委托**：`book_maker/utils.py` 原代理函数全部委托至 `book_maker/network_policy.py`。
- **接入修复**：
  - `book_maker/translator/custom_api_translator.py`：接入 `build_requests_session`，解决本机回环被代理劫持问题。
  - `book_maker/translator/groq_translator.py`：注入基于 `safe_httpx_kwargs` 的 `httpx.Client`。
  - `book_maker/translator/litellm_translator.py`：调用前通过 `_litellm_network_context` 合并 `NO_PROXY` 并保护回环/Tailscale 直连（未修改任何翻译 Prompt）。
  - `book_maker/cli.py`：`--proxy` 接入 `sync_proxy_env`，大小写代理变量同步写入并合并 `NO_PROXY`。
  - `webui/local_llm/fetch.py`：接入 `build_urllib_opener`，云端保留代理、回环/Tailscale 镜像直连。
  - `webui/server.py` 与 `bootstrap.py`：翻译子进程接入 `build_subprocess_env`；启动与 `--check` 接入 `describe_bind_security` 与 `validate_network_config`。
- **已验证正确、保持未改动**：
  - `ChatGPTAPI` / `Claude` / `XAIClient` 与 `webui/server.py` 的模型验证/列表路由均已通过 `safe_httpx_kwargs` 接入统一策略；
  - `webui/local_llm/runtime.py` 固定 `127.0.0.1` 监听与 `_LOCAL_OPENER` 强制直连；
  - `webui/server.py` 默认 `127.0.0.1:8723` 与 `local_open_state()` 非回环自动禁用。
- **暂缓项说明**：
  - `document_processing/proofread_llm.py`：依据本阶段工程纪律「不动 `document_processing/` 子系统」保持原样未修改，后续若放开该子系统再接入 `safe_httpx_kwargs`。
  - 真实 Tailscale 组网下的跨设备端到端联调：本机无真实 Tailscale 环境，已通过本地模拟 HTTP 代理服务器、IPv4/IPv6 目标服务器与 CLI JSON stub 覆盖全部策略与真实请求路径。
