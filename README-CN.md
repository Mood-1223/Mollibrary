**中文** | [English](./README.md)

# 📚 Mollibrary · 莫莉的译书房

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](./LICENSE)
[![Python](https://img.shields.io/badge/Python-3.9+-blue.svg)](https://www.python.org)
[![WebUI](https://img.shields.io/badge/WebUI-Vue%203%20%2B%20FastAPI-brightgreen.svg)](./webui)

**Mollibrary** 是一个 AI 双语图书翻译工具，在优秀的 [bilingual_book_maker](https://github.com/Yihong0618/bilingual_book_maker) 基础上改造而来。它完整保留了原项目的命令行能力，并额外提供了一套**开箱即用的 WebUI 控制台**——在浏览器里选书、配模型、排定翻译时间窗、实时查看进度，不用再背任何命令行参数。

支持格式：`epub` / `txt` / `srt`。可对接任意 **OpenAI 兼容接口**（OpenAI、DeepSeek、阿里百炼、Ollama、one-api 中转等），以及 Claude、Gemini、DeepL、Groq、xAI 等更多后端。

> ❤️ **致谢原作**：本项目基于 [Yihong0618](https://github.com/Yihong0618) 的 [bilingual_book_maker](https://github.com/Yihong0618/bilingual_book_maker)（[MIT 许可证](./LICENSE)）修改而来——**没有原作就没有 Mollibrary，强烈建议去给原项目点个 ⭐**。

> ⚠️ 本工具**仅用于公共领域作品**。使用前请阅读 [disclaimer.md](./disclaimer.md)。

---

## ✨ 亮点

- **🖥️ WebUI 控制台** —— 书库、翻译任务、定时计划、模型设置一应俱全，无需记忆命令行参数
- **⏰ 定时翻译窗口** —— 例如每晚 `23:00 → 07:00`（支持跨天），到点自动开工、收工，跨天自动从断点续译，直到全书完成
- **📊 实时进度** —— 百分比进度条、翻译速度、ETA，以及 SSE 实时日志流
- **💾 断点续译** —— 每 20 段自动存档；停止、崩溃或定时暂停后，都能从上次位置精确继续
- **📖 目录解析** —— 自动生成 epub 目录树与各章段落统计，可按章节只译选中部分
- **🔐 密钥安全** —— API Key 经临时配置文件传递给翻译进程，绝不出现在命令行参数里
- **⌨️ CLI 完整保留** —— 原项目所有命令行用法照常可用，详见 [docs/](./docs/)

## 📦 安装

```bash
git clone https://github.com/Mood-1223/Mollibrary.git
cd Mollibrary
pip install -r requirements.txt              # 核心翻译依赖
pip install -r webui/requirements-webui.txt  # WebUI 依赖（fastapi / uvicorn / python-multipart）
```

## 🚀 快速开始

### 方式一：WebUI（推荐）

```bash
python webui/server.py        # Windows 下也可双击 webui/start_webui.bat
```

浏览器打开 **http://127.0.0.1:8723**，然后：

1. **书库** —— 上传或选择一本书，目录会自动生成
2. **任务** —— 填入 API Base / API Key / 模型名（模型列表可自动拉取），选好目标语言，点 *开始*
3. 泡杯茶，看着进度条自己跑 ☕

首次使用：把 `config.example.json` 复制为 `config.json` 并填入你的密钥（真实的 `config.json` 已被 gitignore，永远不会被提交）。

### 方式二：命令行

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

更多细节见 [webui/README.md](./webui/README.md)。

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
