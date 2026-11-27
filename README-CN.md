**中文** | [English](./README.md)

# 📚 Mollibrary · 莫莉的译书房

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](./LICENSE)
[![Python](https://img.shields.io/badge/Python-3.9+-blue.svg)](https://www.python.org)
[![WebUI](https://img.shields.io/badge/WebUI-Vue%203%20%2B%20FastAPI-brightgreen.svg)](./webui)

**Mollibrary** 是一个 AI 双语图书翻译工具，在优秀的 [bilingual_book_maker](https://github.com/Yihong0618/bilingual_book_maker) 基础上改造而来。它完整保留了原项目的命令行能力，并额外提供了一套**开箱即用的 WebUI 控制台**——在浏览器里选书、配模型、排定翻译时间窗、实时查看进度，不用再背任何命令行参数。

支持格式：`epub` / `txt` / `srt`。可对接任意 **OpenAI 兼容接口**（OpenAI、DeepSeek、阿里百炼、Ollama、one-api 中转等），以及 Claude、Gemini、DeepL、Groq、xAI 等更多后端。

此外附带一套**完全独立**的文档处理能力：**PDF（含扫描版）→ EPUB / AZW3 / MOBI / TXT**，
带 OCR、断点续处理、人工校正页与质量报告，命令行与 WebUI 都能用 —— 详见 [📄 文档处理](#-文档处理--pdf-转-azw3)。

> ❤️ **致谢原作**：本项目基于 [Yihong0618](https://github.com/Yihong0618) 的 [bilingual_book_maker](https://github.com/Yihong0618/bilingual_book_maker)（[MIT 许可证](./LICENSE)）修改而来——**没有原作就没有 Mollibrary，强烈建议去给原项目点个 ⭐**。

> ⚠️ 本工具**仅用于公共领域作品**。使用前请阅读 [disclaimer.md](./disclaimer.md)。

---

## ✨ 亮点

- **🖥️ WebUI 控制台** —— 书库、翻译任务、定时计划、模型设置一应俱全，无需记忆命令行参数
- **📖 Kindle 双语排版** —— 长段按句智能拆分为相邻原文—译文对，支持 Hy-MT2 本地快速/文学翻译与异常译文自动修复
- **⏰ 定时翻译窗口** —— 例如每晚 `23:00 → 07:00`（支持跨天），到点自动开工、收工，跨天自动从断点续译，直到全书完成
- **📊 实时进度** —— 百分比进度条、翻译速度、ETA，以及 SSE 实时日志流
- **💾 断点续译** —— 每 20 段自动存档；停止、崩溃或定时暂停后，都能从上次位置精确继续
- **📖 目录解析** —— 自动生成 epub 目录树与各章段落统计，可按章节只译选中部分
- **🔐 密钥安全** —— API Key 经临时配置文件传递给翻译进程，绝不出现在命令行参数里
- **⌨️ CLI 完整保留** —— 原项目所有命令行用法照常可用，详见 [docs/](./docs/)
- **📄 文档处理（独立子系统）** —— PDF → EPUB/AZW3：十阶段流水线、只对扫描页 OCR、页面级缓存、
  随时中断随时续跑、逐页人工校正（原文永不覆盖）、可选 LLM 校对（默认关、可一键回退）、质量报告

## 🚀 快速开始

### 方式一：一键启动 WebUI（推荐，免配环境）

克隆后运行启动脚本即可，**无需手动配置 Python 环境**：

```bash
git clone https://github.com/Mood-1223/Mollibrary.git
cd Mollibrary

# Linux / macOS
bash webui/start_webui.sh
```

Windows 用户直接双击 `webui\start_webui.bat`。

首次运行时，脚本会自动：探测一个合适的 Python（**3.10 / 3.11 / 3.12**）→ 在项目内创建虚拟环境 `.venv` → 安装核心 + WebUI 依赖（约 2–5 分钟）→ 启动服务。之后再运行就是**秒开**（依赖无变化时自动跳过安装）。

浏览器打开 **http://127.0.0.1:8723**，然后：

1. **书库** —— 上传或选择一本书，目录会自动生成
2. **任务** —— 填入 API Base / API Key / 模型名（模型列表可自动拉取），选好目标语言，点 *开始*
3. 泡杯茶，看着进度条自己跑 ☕

首次使用：把 `config.example.json` 复制为 `config.json` 并填入你的密钥（真实的 `config.json` 已被 gitignore，永远不会被提交）。

> 💡 **为什么要求 Python 3.10–3.12？** `requirements.txt` 由 PDM 全版本锁定，其中 `pydantic-core` / `tiktoken` / `tokenizers` 等尚无 Python 3.13 的预编译 wheel，启动脚本会自动避开不合适的版本。若你只有 3.13，请另装一个 3.10–3.12，或用 `BBM_PYTHON` 指定。

**启动脚本支持的环境变量与参数：**

| 变量 / 参数 | 作用 |
| --- | --- |
| `BBM_PYTHON` | 指定用于建虚拟环境的 Python 解释器（路径或命令名） |
| `BBM_PIP_INDEX` | pip 镜像源，如 `https://pypi.tuna.tsinghua.edu.cn/simple`（国内加速） |
| `BBM_WEBUI_HOST` / `BBM_WEBUI_PORT` | 服务地址 / 端口（默认 `127.0.0.1:8723`） |
| `--check` | 只诊断环境，不做任何修改 |
| `--reinstall` | 强制重新安装依赖 |
| `--recreate-venv` | 删除并重建 `.venv` |

### 方式二：手动安装（已有 Python 环境）

```bash
pip install -r requirements.txt              # 核心翻译依赖
pip install -r webui/requirements-webui.txt  # WebUI 依赖（fastapi / uvicorn / python-multipart）
python webui/server.py
```

### 方式三：命令行

```bash
# 有了 config.json，一条命令就够了
python make_book.py --book_name test_books/animal_farm.epub --language zh-hans

# 从中断处续译
python make_book.py --book_name test_books/animal_farm.epub --resume

# 或者全部显式传参
python make_book.py --book_name test_books/animal_farm.epub \
  --openai_key sk-xxxx --api_base https://api.openai.com/v1 --language zh-hans
```

译本会输出为 `${book_name}_bilingual.epub`。全部命令行选项见 [docs/cmd.md](./docs/cmd.md)。

## 🖥️ WebUI 概览

| 模块 | 能力 |
| --- | --- |
| 📚 书库 | 书籍列表 / 拖拽上传 / 删除；epub 目录树与章节段落统计；按章节勾选 |
| ⚡ 任务 | 模型名 / API Key / API Base、目标语言、temperature、仅译文、上下文记忆、自定义 prompt、测试模式；实时进度 + 日志终端 |
| ⏰ 计划 | 每日运行窗口（支持跨天），自动开工 / 收工 / 续译；倒计时与调度日志 |
| ⚙️ 设置 | 默认配置管理（写入 `config.json`，CLI 同样生效）；一键测试连接；深浅主题切换 |
| 📄 文档处理 | PDF 上传 / 处理任务 / 十阶段进度 / 逐页人工校正 / EPUB·AZW3 下载（与翻译任务互不阻塞） |

更多细节见 [webui/README.md](./webui/README.md)。

## 📄 文档处理 / PDF 转 AZW3

一条**与翻译系统完全隔离**的流水线，把 PDF 变成能上架、也能直接丢进翻译书库的电子书：

```
PDF → analyze → extract → layout → ocr → order → chapters → (proofread) → epub → convert → qc
```

```bash
pip install -r requirements-pdf.txt          # 可选依赖；不装不影响翻译

python make_ebook.py --pdf mybook.pdf --formats epub,azw3            # 一路到底
python make_ebook.py --pdf scan.pdf --ocr auto --ocr-dpi 300         # 扫描版
python make_ebook.py --pdf scan.pdf --mode review                    # 先识别，停下等人工校正
python make_ebook.py --doc-id <ID> --from-review --formats epub,azw3 # 校正完再建书
python make_ebook.py --info                                         # 能力自检（OCR/Calibre 是否可用）
```

或者在 WebUI 侧边栏点 **「文档处理」**：拖拽上传 PDF → 选参数 → 看十阶段进度 →
（可选）逐页校正 → 下载 EPUB/AZW3 → 一键「送到翻译书库」接着翻译。

要点：

- **只 OCR 需要的页**：有文字层的页走原生提取，纯扫描页才渲染识别，图文混排只补识别空白区域。
- **随时可中断**：阶段 checkpoint + 页面级 OCR 缓存，`--resume` / 页面「恢复」从断点继续，不重算已完成的页。
- **原文永不被覆盖**：识别结果与人工校正分表存放，校正只做 `COALESCE`；UI 上原文与校正结果同屏可见。
- **LLM 校对默认关闭**：开启后写入独立标记（`corrected_by='llm'`），可单页或全书一键回退，人工校正不受影响。
- **没装 Calibre 也能用**：只是拿不到 AZW3/MOBI —— EPUB 照常产出（状态记为「完成（有警告）」），
  之后装上 Calibre 再点 **「恢复」** 就会补出 AZW3，不用重跑整本书。
- **与翻译互不干扰**：独立的进程、独立的 SQLite、独立的路由前缀 `/api/doc/*`；`pdf` **没有**被加进翻译书库的格式白名单。
- **隐私**：OCR 全程本机（RapidOCR / tesseract），无云端 OCR，PDF 不出机器。

完整说明（依赖冲突警告、环境变量、数据目录、快捷键、故障排查、API 一览）见
[docs/document_processing.md](./docs/document_processing.md)。

## ⚙️ 配置

`config.json`（参考 `config.example.json`）：

| 字段 | 说明 |
| --- | --- |
| `model` | 翻译后端：`chatgptapi` / `claude` / `gemini` / `deepl` / `groq` / `xai` / `litellm` … |
| `api_key` | 对应后端的 API 密钥 |
| `api_base` | OpenAI 兼容接口地址（使用官方 OpenAI 时可省略） |
| `model_name` | 模型 id，例如 `gpt-4o-mini` |
| `language` | 目标语言代码，例如 `zh-hans`（简体中文）、`ja`（日语） |

## 🗂️ 项目结构

```
Mollibrary/
├── make_book.py            # 命令行入口
├── book_maker/             # 翻译核心（loader + translator）
├── webui/                  # 🆕 WebUI 控制台（FastAPI + Vue 3）
│   ├── server.py           #    后端：任务管理 / SSE / 定时调度
│   └── frontend/           #    前端源码（构建产物在 frontend/dist）
├── make_ebook.py           # 🆕 文档处理命令行入口（与翻译入口 make_book.py 并列、互不影响）
├── document_processing/    # 🆕 PDF → EPUB/AZW3 独立子系统（含 DESIGN.md / CONTRACT.md）
├── doc_library/            # 🆕 文档处理的数据目录（SQLite + 源 PDF + 任务产物，已 gitignore）
├── extract_progress.py     # 🆕 从临时书提取续译进度
├── recover_progress.py     # 🆕 进度恢复辅助工具
├── config.example.json     # 🆕 配置模板
├── test_books/             # 示例书籍
└── docs/                   # 命令行文档
```

## ⚖️ 许可证与致谢

本项目是 [Yihong0618](https://github.com/Yihong0618) 的 [bilingual_book_maker](https://github.com/Yihong0618/bilingual_book_maker) 的修改版本，遵循 [MIT 许可证](./LICENSE)——**没有原作就没有 Mollibrary，强烈建议去给原项目点个 ⭐**。WebUI 在开发过程中学习借鉴了 [AstrBot](https://github.com/AstrBotDevs/AstrBot) 的一些设计理念，在此一并致谢。

本分支的改动：WebUI 控制台（FastAPI + Vue 3，含定时调度）、`config.json` 配置加载、断点提取 / 恢复辅助工具，以及翻译稳定性与超时方面的改进。

## ⚠️ 免责声明

仅用于学习目的与**公共领域**作品。完整条款见 [disclaimer.md](./disclaimer.md)。
