# Mollibrary WebUI · 网页控制台

为 `bilingual_book_maker` 提供的图形化控制台：**FastAPI 后端 + Vue 3 / Vuetify 前端**
（界面风格参考 [AstrBot](https://github.com/AstrBotDevs/AstrBot) dashboard，Material Design 深浅双主题），
完整覆盖命令行能力，并新增定时运行窗口与实时进度监控。

## 快速开始

```bash
# 1. 安装依赖（主依赖 + WebUI 附加的 fastapi / uvicorn / python-multipart）
pip install -r requirements.txt -r webui/requirements-webui.txt

# 2. 一键启动（前端已构建在 frontend/dist，无需 Node 环境）
python webui/server.py            # 或双击 webui/start_webui.bat / ./start_webui.sh

# 3. 浏览器打开
http://127.0.0.1:8723
```

可选环境变量：`BBM_WEBUI_HOST`、`BBM_WEBUI_PORT`、`BBM_WEBUI_BOOKS_DIR`（书库目录，默认 `test_books/`）。

## 功能

| 页面 | 能力 |
| --- | --- |
| 📚 书库 | 书籍列表 / 上传（拖拽）/ 删除；**解析 epub 生成目录树与章节段落统计**；按章节勾选只译部分章节 |
| ⚡ 翻译任务 | 统一 **OpenAI 兼容** 路线：API Base + API Key + 模型名称；**模型列表自动拉取**（`/v1/models`，可手动输入兜底）；目标语言、temperature、仅译文、上下文记忆、自定义 prompt、测试模式；**实时进度条（百分比 / 已完成段数 / 速度 sparkline / ETA）+ SSE 实时日志**；停止后自动保存断点，可续译 |
| ⏰ 定时计划 | 设置每日运行窗口（如 `23:00 → 07:00`，支持跨天），到点自动开工、收工；跨天自动 `--resume` 续译直到全书完成；倒计时与调度日志 |
| ⚙️ 模型设置 | 默认配置写入 `config.json`（CLI 同样生效）；模型列表自动拉取；**一键测试连接**（试译一句话）；深浅主题切换 |

## 工作原理

- **任务执行**：后端以子进程运行 `python make_book.py --config <临时配置> …`（provider 固定
  `chatgptapi`，即 OpenAI 兼容路线），API Key 经临时配置文件传递，不出现在命令行参数中；
  停止时发送 `CTRL_BREAK / SIGINT`，触发翻译器自带的进度保存（每 20 段亦自动存 `.bin`）。
- **模型发现**：`POST /api/models/fetch` 用 `OpenAI SDK` 请求 `{api_base}/models`，
  返回模型 id 列表供前端下拉选择；失败时前端降级为手动输入。
- **进度计算**：读取 `{书名}.temp.bin`（pickle 的已完成译文列表）长度 ÷ epub 段落总数；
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
主题色值取自 AstrBot dashboard 的 `LightTheme.ts` / `DarkTheme.ts`，默认深色，可一键切换浅色。

## 主要 API

```
GET  /api/books                 书库列表
POST /api/books/upload          上传书籍
GET  /api/books/toc?name=       epub 目录 / 章节 / 段落统计
GET  /api/languages             支持的目标语言
GET  /api/config · PUT          读写默认配置（config.json，密钥掩码返回）
POST /api/models/fetch          拉取 OpenAI 兼容接口的模型列表
POST /api/task/start            启动任务（provider 固定 chatgptapi）
POST /api/task/stop             停止（保存断点）
GET  /api/task/status           进度快照
GET  /api/task/stream           SSE 实时日志 / 进度 / 状态
GET  /api/schedule · PUT        定时计划
POST /api/test_connection       模型连接测试
GET  /api/download?name=        下载译本
```
