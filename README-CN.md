**中文** | [English](./README.md)

# 📚 Mollibrary · 莫莉的译书房

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](./LICENSE)
[![Python](https://img.shields.io/badge/Python-3.8+-blue.svg)](https://www.python.org)
[![WebUI](https://img.shields.io/badge/WebUI-Vue%203%20%2B%20FastAPI-brightgreen.svg)](./webui)

**Mollibrary** 是一个 AI 双语图书翻译工具，基于优秀的开源项目 [bilingual_book_maker](https://github.com/Yihong0618/bilingual_book_maker) 打造，在完整保留命令行能力的基础上，新增了一套**开箱即用的 WebUI 控制台**——选书、配置模型、定时翻译、实时进度，全部在浏览器里完成。

支持格式：`epub` / `txt` / `srt`，支持任何 **OpenAI 兼容接口**（OpenAI / DeepSeek / 阿里百炼 / Ollama / 中转站……）以及 Claude、Gemini、DeepL 等多家翻译服务。

> 本工具仅用于翻译**已进入公有领域**的书籍。使用前请阅读[免责声明](./disclaimer.md)。

<!-- 效果截图位：截一张 WebUI 任务页的图放这里 -->

---

## ✨ 亮点

- **🖥️ WebUI 控制台**：书库管理、翻译任务、定时计划、模型设置四大模块，不用记命令行参数
- **⏰ 定时翻译窗口**：设定运行时段（如深夜 `23:00 → 07:00`），到点自动开工、收工，支持跨天，第二天自动从断点续译，直到全书译完
- **📊 实时进度监控**：百分比进度条、翻译速度、剩余时间预估、SSE 实时日志流
- **💾 断点续译**：每 20 段自动存档，停止 / 崩溃 / 定时暂停后一键继续
- **📖 目录解析**：自动解析 epub 目录树与章节段落统计，可按章节勾选只译部分
- **🔐 密钥安全**：API Key 经临时配置传递给翻译进程，不出现在命令行参数中
- **⌨️ CLI 完全保留**：原有命令行用法全部可用，详见 [docs/](./docs/)

## 📦 安装

```bash
git clone https://github.com/Mood-1223/Mollibrary.git
cd Mollibrary
pip install -r requirements.txt              # 翻译核心依赖
pip install -r webui/requirements-webui.txt  # WebUI 附加依赖（fastapi / uvicorn）
```

## 🚀 快速开始

### 方式一：WebUI（推荐）

```bash
python webui/server.py        # Windows 也可直接双击 webui/start_webui.bat
```

浏览器打开 **http://127.0.0.1:8723**，然后：

1. **书库** —— 上传或选择一本书，右侧自动生成目录
2. **翻译任务** —— 填 API Base / API Key / 模型名，选目标语言，点「开始翻译」
3. 泡杯茶，看进度条自己动 ☕

首次使用可参考配置模板：复制 `config.example.json` 为 `config.json` 后填入你的密钥（该文件已被 gitignore，不会误上传）。

### 方式二：命令行

```bash
# 写好 config.json 后，一条命令开译
python make_book.py --book_name test_books/animal_farm.epub --language zh-hans

# 断点续译
python make_book.py --book_name test_books/animal_farm.epub --resume

# 不用配置文件也行，直接传参
python make_book.py --book_name test_books/animal_farm.epub \
  --openai_key sk-xxxx --api_base https://api.openai.com/v1 --language zh-hans
```

译本输出为 `${书名}_bilingual.epub`。更多命令行用法见 [docs/cmd.md](./docs/cmd.md)。

## 🖥️ WebUI 功能一览

| 模块 | 能力 |
| --- | --- |
| 📚 书库 | 书籍列表 / 拖拽上传 / 删除；epub 目录树与章节段落统计；按章节勾选只译部分 |
| ⚡ 翻译任务 | 模型名 / API Key / API Base / 目标语言 / temperature / 仅译文 / 上下文记忆 / 自定义 prompt / 测试模式；实时进度 + 日志终端 |
| ⏰ 定时计划 | 每日运行窗口（支持跨天），到点自动开工收工、跨天自动续译；倒计时与调度日志 |
| ⚙️ 模型设置 | 默认配置管理（写入 `config.json`，CLI 同样生效）；一键连接测试 |

详细说明见 [webui/README.md](./webui/README.md)。

## ⚙️ 配置文件

`config.json`（参考 `config.example.json`）：

| 字段 | 说明 |
| --- | --- |
| `model` | 翻译渠道，如 `chatgptapi` / `claude` / `gemini` / `deepl` / `groq` / `xai` … |
| `api_key` | 对应渠道的 API Key |
| `api_base` | OpenAI 兼容接口地址（官方接口可省略） |
| `model_name` | 模型名，如 `gpt-4o-mini` / `qwen-plus` |
| `language` | 目标语言代码，如 `zh-hans`（简中）/ `ja`（日语） |

## 🗂️ 项目结构

```
Mollibrary/
├── make_book.py            # CLI 入口
├── book_maker/             # 翻译核心（loader + translator）
├── webui/                  # 🆕 WebUI 控制台（FastAPI + Vue 3）
│   ├── server.py           #    后端：任务管理 / SSE / 定时调度
│   └── frontend/           #    前端源码（构建产物在 frontend/dist）
├── extract_progress.py     # 🆕 从临时译本提取断点进度
├── recover_progress.py     # 🆕 进度恢复工具
├── config.example.json     # 🆕 配置模板
├── test_books/             # 示例书籍
└── docs/                   # 命令行文档
```

## ⚖️ 许可证与致谢

本项目基于 [Yihong0618](https://github.com/Yihong0618) 的 [bilingual_book_maker](https://github.com/Yihong0618/bilingual_book_maker)（[MIT 许可证](./LICENSE)）修改而来——没有原作就没有 Mollibrary，强烈建议去给原项目点个 ⭐。WebUI 界面风格参考了 [AstrBot](https://github.com/AstrBotDevs/AstrBot)。

本版本的主要改动：新增 WebUI 控制台（FastAPI + Vue 3 + 定时调度）、`config.json` 配置加载、断点进度提取/恢复工具、翻译稳定性与超时处理改进。

## ⚠️ 免责声明

本项目仅供学习与翻译**公有领域**作品使用，请勿用于侵犯版权的用途。完整条款见 [disclaimer.md](./disclaimer.md)。
