# Mollibrary WebUI · 网页控制台

为 `bilingual_book_maker` 提供的图形化控制台：**FastAPI 后端 + Vue 3 / Vuetify 前端**
（Material Design 深浅双主题），完整覆盖命令行能力，并新增定时运行窗口与实时进度监控。

## 快速开始

**推荐：一键启动（自动配环境）。** 前端已构建在 `frontend/dist`，无需 Node 环境。

```bash
# Linux / macOS
bash webui/start_webui.sh

# Windows：双击 webui\start_webui.bat
```

首次运行会自动探测 Python 3.10–3.12、创建 `.venv`、安装依赖（约 2–5 分钟），之后秒开。浏览器打开 **http://127.0.0.1:8723**。

交互式首次启动可选择 PDF/OCR 组件、多款普通本地模型和多款视觉直译模型，再指定一款启动。缺失文件按需下载并校验，失败的项目可在下次交互启动继续。使用 `--setup` 重开完整向导，云端接口在 WebUI「模型中心」配置。

> 已有 Python 环境也可手动：`pip install -r requirements.txt -r webui/requirements-webui.txt` 后 `python webui/server.py`。

### 启动流程（bootstrap.py）

```
探测 Python 3.10–3.12 ──▶ .venv 存在且健康？──是──▶ 依赖指纹变化？──否──▶ 预检端口 ──▶ 启动服务
        │                        │否                      │是
        ▼                        ▼                        ▼
  找不到→分平台安装指引      创建/重建 .venv          pip 安装（成功后写指纹）
```

- 依赖指纹 = 两个 requirements 的有效行 + venv 内解释器版本，写入 `.venv/.bbm-deps.sha256`；改注释不触发重装，安装失败不写指纹。
- `BBM_PYTHON` 指定解释器、`BBM_PIP_INDEX` 指定镜像源、`--check` 诊断、`--reinstall` 强制重装、`--recreate-venv` 重建虚拟环境。

可选环境变量：`BBM_WEBUI_HOST`、`BBM_WEBUI_PORT`、`BBM_WEBUI_BOOKS_DIR`（书库目录，默认 `test_books/`）。

### 故障排查

| 现象 | 处理 |
| --- | --- |
| 端口 8723 被占用 | `BBM_WEBUI_PORT=8724` 换端口；`lsof -i :8723`（Win: `netstat -ano \| findstr 8723`）查占用 |
| 提示找不到 / 版本不合的 Python | 安装 3.10–3.12（`winget install Python.Python.3.12` / `brew install python@3.12` / `sudo apt install python3.12 python3.12-venv`），或 `BBM_PYTHON=<路径>` |
| pip 下载失败 / 超时 | 国内设镜像：`BBM_PIP_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple`；公司网配 `HTTP_PROXY`/`HTTPS_PROXY` |
| `.venv` 损坏 | 删除 `.venv` 重跑，或 `--recreate-venv` |
| 手动改过依赖导致异常 | `--reinstall` 强制重装 |
| 诊断环境 | `python bootstrap.py --check` |

> 旧的本地 `.venv312`（如曾手动创建）可以删除，启动脚本维护的是 `.venv`。

## 从书库到 Kindle

1. 启动 WebUI 后，在「模型设置」里选择翻译模型。
   - Linux 用 `bash webui/start_webui.sh`，Windows 用 `webui\start_webui.bat`。首次交互启动可选择自动 GPU、指定 Vulkan GPU、仅 CPU，或跳过并连接已有接口。用 `--setup-local` 重新配置，用 `--stop-local` 停止启动器管理的本地服务。
   - 云端 API：在模型设置中新增或选择服务商配置，再填写该项的 API Base、模型名和 API Key；切换配置只会使用所选项自己的密钥。
2. 保存模型设置，在「书库」上传 EPUB。PDF 可先在「文档处理」转换为 EPUB，再送入书库。
3. 可在「翻译任务」勾选「试译（单独保存）」，先翻译少量段落。返回书库在线阅读或下载试译。试译独立保存，正式译本和正式任务断点会保留。
4. 在「定时计划」点击「绑定书库选中的书」，设置低峰窗口并启用，例如 `23:00–07:00`。如需译整本书，在绑定前选择全部章节。时间以运行 WebUI 的电脑为准。低峰期间让电脑保持唤醒，并保持 WebUI 和本地 Ollama 服务运行。当前计划一次绑定一本书，窗口结束自动暂停并在下一窗口续译。
5. 完成后可按章节在书库阅读，也可下载 `*_bilingual.epub`，通过 [Send to Kindle](https://www.amazon.co.jp/sendtokindle) 上传到 Kindle 资料库。

## 功能

| 页面 | 能力 |
| --- | --- |
| 📚 书库 | 书籍列表 / 上传（拖拽）/ 删除；**解析 epub 生成目录树与章节段落统计**；按章节勾选只译部分章节 |
| ⚡ 翻译任务 | 统一 **OpenAI 兼容** 路线：API Base + API Key + 模型名称；支持通用、Hy-MT2 快速、Hy-MT2 文学三种档位；长段落按句智能拆成原文—译文对；异常译文自动检测与选择性校订；实时进度与断点续译 |
| ⏰ 定时计划 | 设置每日运行窗口（如 `23:00 → 07:00`，支持跨天），到点自动开工、收工；跨天自动 `--resume` 续译直到全书完成；倒计时与调度日志 |
| ⚙️ 模型设置 | 多个云端服务商配置保存在 gitignored `cloud_profiles.json`，活动项同步到 `config.json`（CLI 同样生效）；模型列表自动拉取；**一键测试连接**（试译一句话） |
| 📄 文档处理 | **PDF → EPUB / AZW3 / MOBI / TXT**（独立子系统）：拖拽上传 PDF、十阶段流水线进度、逐页人工校正、QC 报告、产物下载，并可一键「送到翻译书库」；与翻译任务**互不阻塞** |

此外还包含若干便捷能力：

- **术语库**：翻译前 AI 预扫描生成全书术语库（`.{书名}.terms.json`）以保证译名一致，可在「翻译任务」页直接编辑。
- **智能分段**：纯文本 EPUB 段落超过设定长度时按句切分，默认约 320 字符。每个短段紧邻对应译文，便于 Kindle 对照阅读；含链接或强调样式的复杂段落保留原结构。
- **本地质量档位**：Hy-MT2 快速模式检查空译、照抄、数字遗漏与长度异常；文学模式还会选择性校订长篇文学段落。质量修复仅重跑被标记的段落。
- **缓存清理**：「模型设置」页支持按书单本清除，或一键全部清理翻译缓存 / 断点。
- **输出顺序**：「翻译任务」页可在「原文在前 / 译文在前 / 仅译文」三种输出方式中三选一。

## 工作原理

- **任务执行**：后端以子进程运行 `python make_book.py --config <临时配置> …`（provider 固定
  `chatgptapi`，即 OpenAI 兼容路线），API Key 经临时配置文件传递，不出现在命令行参数中；
  停止时发送 `CTRL_BREAK / SIGINT`，触发翻译器保存进度。常规 EPUB 翻译每完成一段即保存断点。
- **模型发现**：`POST /api/models/fetch` 用 `OpenAI SDK` 请求 `{api_base}/models`，
  返回模型 id 列表供前端下拉选择；失败时前端降级为手动输入。
- **进度计算**：从每本书的断点读取已译数量，并统计 EPUB 段落总数，
  并结合子进程 tqdm 输出解析实时速率与 ETA。
- **定时引擎**：服务内 asyncio 循环每 15 秒检查一次时间窗口；窗口内无任务则自动启动
  （带断点则续译），窗口外自动优雅停止。计划保存在 `webui/schedule.json`。

## 前端二次开发

```bash
cd webui/frontend
npm install
npm run dev      # 开发模式（自动代理 /api → 127.0.0.1:8723）
npm run build    # 产物输出到 frontend/dist，由后端直接托管
```

技术栈：Vue 3 + Vuetify（Material Design）+ vue-router + @mdi/font；
默认深色主题，可一键切换浅色。

## 主要 API

```
GET  /api/books                 增量索引书库，reindex=true 强制刷新书籍元数据
GET  /api/books/trash           列出回收站记录
POST /api/books/trash?name=     书籍和关联文件移入回收站，兼容旧客户端 DELETE /api/books
POST /api/books/trash/{id}/restore  还原，重名时返回 409
DELETE /api/books/trash/{id}    彻底删除该条记录、文件及关联历史版本
GET  /api/books/japanese?name=  按 chapter 预览。edition=source|bilingual|translation
                                download=true 导出整本 EPUB，kana 和 loans 控制两种标注
GET  /api/books/progress?name=  读取续译设置、进度、正式译本状态及 revision
                                正式任务启动时传 progress_revision，状态过期则返回 409
GET  /api/versions?book=        按完整书名列出历史版本
POST /api/versions              保存译本快照，传 book 和可选 label。progress=true 保存翻译进度
POST /api/versions/{id}/restore 按快照类型恢复进度或正式译本，传 book。先备份已有内容
GET  /api/versions/{id}/download 下载译本快照
POST /api/books/upload          上传书籍
GET  /api/books/toc?name=       epub 目录 / 章节 / 段落统计
GET  /api/books/terms?name=     读取术语、目标语言及修订号 revision
POST /api/books/terms/suggest   本机模型抽样生成草稿，不保存。传入 name、language，可选 only_filelist 和 translate_tags
PUT  /api/books/terms           保存 name、language、terms 和读取时的 revision。书或词表已变更时返回 409
DELETE /api/books/terms?name=   删除本书术语库
GET  /api/languages             支持的目标 / 源语言
GET  /api/config · PUT          读写默认配置（config.json，密钥掩码返回；
                                含 cloud 云端 profile / local 本地实时状态 / model_source 推理来源）
GET  /api/cloud-profiles        列出云端服务商配置（密钥掩码）
POST /api/cloud-profiles        新增云端服务商配置
PUT/DELETE /api/cloud-profiles/{id}  更新 / 删除服务商配置；POST .../{id}/activate 切换活动项
POST /api/models/fetch          拉取 OpenAI 兼容接口的模型列表
POST /api/task/start            启动任务（按 model_source 解析接口与密钥；
                                source_language 缺省 auto = 模型自动识别）
POST /api/task/stop             停止（保存断点）
GET  /api/task/status           进度快照
GET  /api/task/stream           SSE 实时日志 / 进度 / 状态
GET  /api/schedule · PUT        定时计划（只存 model_source + source_language，不存密钥）
POST /api/model/verify          两阶段模型验证（可指定 cloud / local 来源）
POST /api/test_connection       模型连接测试
GET  /api/download?name=        下载译本
```
