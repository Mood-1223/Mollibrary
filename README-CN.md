**中文** | [English](./README.md)

# 📚 Mollibrary · 莫莉的译书房

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](./LICENSE)
[![Python](https://img.shields.io/badge/Python-3.10--3.12-blue.svg)](https://www.python.org)
[![WebUI](https://img.shields.io/badge/WebUI-Vue%203%20%2B%20FastAPI-brightgreen.svg)](./webui/README.md)

Mollibrary 是一个 AI 双语图书翻译工具，基于 [bilingual_book_maker](https://github.com/Yihong0618/bilingual_book_maker)（MIT）改造而来。它完整保留原项目的命令行能力，并新增一套开箱即用的 **WebUI 控制台**（FastAPI + Vue 3）：书库、翻译任务、定时计划、模型设置、文档处理，全部在浏览器里完成。

新 Vue 3 工作台（UI 2.0）已是默认界面：服务运行后打开 **http://127.0.0.1:8723/** 会重定向到 `/next/`，即可使用概览、书库、翻译、排版阅读、PDF 文档、模型中心、监控和设置页面；旧界面保留在 **http://127.0.0.1:8723/legacy/**（含其深层路由与资源），也可直接访问 `/next/`。

翻译支持 `epub` / `txt` / `srt` 输入，可对接任意 **OpenAI 兼容接口**（OpenAI、DeepSeek、Ollama、one-api 中转等），以及 Claude、Gemini、DeepL、Groq、腾讯交互翻译、彩云小译、xAI 等后端；也可以一键配置**本地翻译模型**（llama.cpp + 腾讯 Hy-MT2-1.8B，支持 CPU / Vulkan GPU / Apple Metal）。

仓库另附带一套**与翻译系统完全隔离**的文档处理子系统：**PDF（含扫描版）→ 可重排 EPUB**，再送入翻译、最后经 Calibre 产出 **AZW3**，详见 [PDF → 可重排 EPUB → 翻译 → AZW3](#8-pdf--可重排-epub--翻译--azw3)。

> ⚠️ 本工具仅用于**公共领域作品**或已获授权的内容。使用前请阅读[免责声明](./disclaimer.md)。

## 目录

1. [核心功能](#1-核心功能)
2. [工作流](#2-工作流)
3. [系统要求](#3-系统要求)
4. [安装与一键启动](#4-安装与一键启动)
5. [快速开始](#5-快速开始)
6. [模型设置](#6-模型设置)
7. [运行模式与设备选择](#7-运行模式与设备选择)
8. [PDF → 可重排 EPUB → 翻译 → AZW3](#8-pdf--可重排-epub--翻译--azw3)
9. [任务历史、版本、下载与日志](#9-任务历史版本下载与日志)
10. [命令行（CLI）](#10-命令行cli)
11. [测试](#11-测试)
12. [常见问题与限制](#12-常见问题与限制)
13. [安全与隐私](#13-安全与隐私)
14. [参与贡献](#14-参与贡献)
15. [许可证与致谢](#15-许可证与致谢)
16. [参考项目](#参考项目)

## 1. 核心功能

- **网页控制台**：书库（上传 / 目录树 / 按章节勾选）、翻译任务、定时计划、模型设置、文档处理五个页面，无需记忆命令行参数
- **定时翻译窗口**：设置每日运行窗口（如 `23:00 → 07:00`，支持跨天），到点自动开工、收工，跨天自动从断点续译直到全书完成
- **实时进度**：百分比进度条、翻译速度、ETA、SSE 实时日志流
- **断点续译**：每 20 段自动保存进度；停止、崩溃或定时暂停后都能精确继续
- **试译**：先译少量段落单独保存，确认效果后再正式翻译；正式译本与断点互不影响
- **智能分段**：长段落按句切分为相邻的原文—译文对（默认约 320 字符），便于阅读器对照；含链接/强调样式的复杂段落保留原结构
- **输出顺序**：原文在前 / 译文在前 / 仅译文三种方式可选
- **术语库**：翻译前可先 AI 预扫描生成全书术语库，保证译名一致，任务页可直接编辑
- **本地翻译模型**：内置 llama.cpp + 腾讯 Hy-MT2-1.8B 一键启动器，按设备自动下载、校验、拉起服务
- **文档处理（独立子系统）**：PDF → EPUB/AZW3/MOBI/TXT，十阶段流水线、按需 OCR、页面级缓存、随时中断续跑、质量报告
- **UI 2.0 默认界面**：根路径 `/` 默认进入 Vue 3 新工作台（重定向到 `/next/`）；旧界面保留在 `/legacy/` 作为回退
- **CLI 完整保留**：原项目全部命令行用法照常可用

## 2. 工作流

```
                ┌────────────────────────────────────────────┐
  EPUB/TXT/SRT ──▶ 书库 ──▶ 翻译任务（或定时计划）──▶ *_bilingual.epub ──▶ Kindle / 阅读器
                │                                            │
  PDF ──▶ 文档处理（十阶段流水线）──▶ 可重排 EPUB ──┘
                │                    └─▶ AZW3 / MOBI / TXT（需 Calibre 出 AZW3/MOBI）
                └──────── 两个子系统互不阻塞，唯一交汇点：EPUB「送到翻译书库」
```

- 常规翻译输入支持 **EPUB / TXT / SRT**；PDF/AZW3/MOBI 不会直接送翻译——PDF 先经文档处理转成 EPUB，再由「送到翻译书库」桥接（桥接只发送 EPUB）。
- PDF → EPUB → 翻译 → AZW3 的完整链路见第 8 节。

## 3. 系统要求

| 项目 | 要求 |
| --- | --- |
| 操作系统 | Windows 10/11、Linux、macOS |
| Python | **3.10 / 3.11 / 3.12**（启动器自动探测；3.13 暂不支持，原因见 FAQ） |
| 网络 | 云端模型需能访问对应 API；本地模型首次配置需下载约 1.1 GB 模型 |
| GPU（可选） | 仅本地模型需要：Windows/Linux 走 Vulkan 构建（AMD/Intel/NVIDIA 显卡均经 Vulkan 驱动），macOS Apple Silicon 走 Metal；不用本地模型则无 GPU 要求 |
| Calibre（可选） | 需要 AZW3 / MOBI 产物时安装；EPUB/TXT 不依赖它 |
| EPUBCheck（可选） | 排版导出前的外部 EPUB 校验——`PATH` 中找到 `epubcheck` 命令、或用 `BBM_EPUBCHECK_JAR` 指向本地 jar（另需 Java）时运行；缺失时内置校验照常执行 |
| PDF 依赖（可选） | `requirements-pdf.txt`，使用文档处理子系统时安装；不装不影响翻译 |

## 4. 安装与一键启动

### Windows

1. 安装 Python 3.10–3.12：`winget install Python.Python.3.12`，或从 [python.org](https://www.python.org/downloads/) 下载，**务必勾选 "Add python.exe to PATH"**。
2. 双击 `webui\start_webui.bat`。

启动器会优先使用 py 启动器，并自动跳过 Microsoft Store 的假 python 别名。

### Linux / macOS

```bash
git clone https://github.com/Mood-1223/Mollibrary.git
cd Mollibrary
bash webui/start_webui.sh
```

Debian/Ubuntu 若缺 Python：`sudo apt install python3.12 python3.12-venv`；Fedora/RHEL：`sudo dnf install python3.12`；macOS：`brew install python@3.12`。

### 启动器做了什么（bootstrap.py）

首次运行自动完成：探测 Python 3.10–3.12 → 在项目内创建 `.venv` → 安装 `requirements.txt` 与 `webui/requirements-webui.txt`（约 2–5 分钟）→ 预检端口 → 启动服务。之后运行秒开（依赖无变化则跳过安装）。前端已预构建：UI 2.0 在 `webui/frontend-next/dist`（由 `/next/` 提供），旧界面在 `webui/frontend/dist`（`/legacy/`），无需 Node 环境。

交互式首次启动会打开安装向导。先选择 PDF 文字提取或 OCR，再多选普通本地模型和视觉直译模型，最后选择启动一款模型，或只下载。安装前会显示预计下载量及 Calibre 检测结果。同一模型的文字和视觉模式共用主模型文件，选择视觉直译会补齐 PDF 基础组件。模型文件会校验 SHA-256，缓存在 `webui/.llm-cache/`（可用 `BBM_LLM_CACHE` 自定义）。云端接口在 WebUI「模型中心」配置。

启动器参数与环境变量：

| 参数 / 变量 | 作用 |
| --- | --- |
| `--check` | 只诊断环境，不做任何修改 |
| `--reinstall` | 忽略缓存标记，强制重装依赖 |
| `--recreate-venv` | 删除并重建 `.venv` |
| `--python <路径>` / `BBM_PYTHON` | 指定解释器 |
| `--setup` | 重新打开完整安装向导，可补装组件或选择多个模型 |
| `--configure-local` / `--setup-local` | 交互式重新配置本地翻译模型 |
| `--local auto\|cpu\|gpu:N\|skip` | 非交互指定本地模型模式 |
| `--local-model <KEY>` | 指定本地模型；与 `--local auto` 一起使用可在首次启动自动下载并配置 |
| `--stop-local` | 停止启动器拉起的本地 llama-server |
| `BBM_PIP_INDEX` | pip 镜像源（如 `https://pypi.tuna.tsinghua.edu.cn/simple`） |
| `BBM_WEBUI_HOST` / `BBM_WEBUI_PORT` | 服务地址 / 端口（默认 `127.0.0.1:8723`） |
| `BBM_LLM_CACHE` / `BBM_LLM_PORT` / `BBM_LLM_NGL` | 本地模型缓存目录 / 端口偏好（默认 8724）/ GPU 卸载层数（默认 16） |
| `BBM_HF_MIRROR` / `BBM_GH_PROXY` | HuggingFace 镜像 / GitHub 下载代理前缀 |

手动安装（已有 Python 环境）：

```bash
pip install -r requirements.txt -r webui/requirements-webui.txt
python webui/server.py
```

Docker（可选）：仓库提供 `Dockerfile`（CLI，入口 `make_book.py`）与 `Dockerfile.webui`（WebUI，监听 8723）：

```bash
docker build -f Dockerfile.webui -t mollibrary-webui .
docker run -p 8723:8723 mollibrary-webui
```

## 5. 快速开始

1. 启动 WebUI 后打开 **http://127.0.0.1:8723**。
2. 在「模型设置」里配置模型：本地模型按向导选择设备，或新增/选择云端服务商配置，填写 OpenAI 兼容 API Base、模型名与 API Key（可一键测试连接、自动拉取模型列表）。当前启用的云端配置会同步到 `config.json`，CLI 同样生效。
3. 在「书库」上传你**有权使用**的 EPUB（仓库不随附样书）。PDF 请先在「文档处理」转成 EPUB 再送入书库。
4. 在「翻译任务」选择源语言与目标语言（源语言默认 auto 由模型自动识别），可先勾选「试译」验证效果，再开始正式翻译；也可只勾选部分章节。
5. 翻译完成后在书库在线阅读或下载 `*_bilingual.epub`，经 [Send to Kindle](https://www.amazon.co.jp/sendtokindle) 等方式导入 Kindle。

首次使用也可以从命令行开始：

```bash
python make_book.py --book_name your_book.epub --language zh-hans
```

### 排版工作台与 EPUB 校验（UI 2.0 预览）

在 UI 2.0 工作台（`/next/`）通过 `/next/layout` 进入**排版工作台**，把已完成的双语 EPUB 重排后再送去阅读器：

- **预设与对照预览**：调整排版（字体、字号、行高、缩进等）、页边距与阅读顺序（原文在前 / 译文在前 / 仅译文 / 仅原文）；草稿可保存为命名预设（存于浏览器本地，另有内置「原始默认」预设随时可用），旁侧预览阅读器实时套用草稿，可直接对照阅读。
- **内置中文字体**：原文和译文可分别选择 Noto Sans/Serif CJK 简体中文字面；导出时可选将完整字体文件一并嵌入（约 18.6/25.1 MiB，默认关闭）。TTC 嵌入字体的支持因阅读器而异。
- **零重译**：生成排版 EPUB 只重排已有双语段落与 CSS，不调用任何翻译模型/API。
- **校验**：内置 EPUB 结构校验始终执行（源文件与生成文件都会校验）；当 **Java 与本机 EPUBCheck** 可用时，发布前还会运行 EPUBCheck；未安装时继续内置校验，并由界面标注外部校验被跳过。
- **EPUBCheck 的发现方式**：`PATH` 中的 `epubcheck` 可执行文件，或用环境变量 `BBM_EPUBCHECK_JAR` 指向本地 jar，并要求 `java` 在 `PATH` 中。Mollibrary 不会下载或安装任何东西——请自行从官方项目获取：[github.com/w3c/epubcheck](https://github.com/w3c/epubcheck)
- **导出之后**：排版 EPUB（`*_layout_<id>.epub`）与原书一起保存在书库；可在书库用 Calibre 的 `ebook-convert` 导出 AZW3/MOBI，未装 Calibre 时 EPUB 照常可用。

## 6. 模型设置

「模型设置」页将公共默认参数保存到仓库根目录 `config.json`（模板见 [config.example.json](./config.example.json)）；多个命名云端服务商配置保存在已被 gitignore 的 `cloud_profiles.json`。当前启用的服务商会同步到 `config.json` 平铺字段，供旧版 CLI 共用。**源语言与目标语言在「翻译任务」页按任务选择**，不属于模型设置。

### 本地模型（离线，不依赖云端）

内置启动器会自动完成 llama.cpp 与模型文件的下载（强制 sha256 校验）、服务拉起与健康检查：

- 模型：腾讯 **Hy-MT2-1.8B**（`Hy-MT2-1.8B-Q4_K_M.gguf`，约 1.1 GB），翻译档位提供「Hy-MT2 快速」「Hy-MT2 文学」两种本地质量档位
- 首次交互启动时询问：**自动检测 GPU（推荐）/ 手动选 GPU / 仅 CPU / 暂不（用外部 API）**
- 本地服务**仅监听 127.0.0.1**（端口偏好 8724，被占用自动换新端口），与外部 API 设置互不影响；任何配置失败都明确告警并继续用外部 API，绝不静默回退
- 重新配置：`--configure-local`（交互）或 `--local auto|cpu|gpu:N|skip`（非交互）；`--stop-local` 停止服务
- 相关环境变量：`BBM_LLM_CACHE`（缓存目录，默认 `webui/.llm-cache`）、`BBM_LLM_PORT`、`BBM_LLM_NGL`、`BBM_HF_MIRROR`、`BBM_GH_PROXY`

### 云端模型（API Key 由用户自行提供）

- 支持管理多个命名的 **OpenAI 兼容服务商配置**，每项保存 API Base、模型名、API Key 与接口协议；可从 `{api_base}/models` 自动拉取模型列表，并一键测试连接（试译一句话）
- 定时计划只保存模型来源与源语言，**不保存密钥**
- 也支持 Claude、Gemini、DeepL、Groq、xAI、彩云小译、腾讯交互翻译等专用后端（CLI 通过对应 `--xxx_key` 参数或环境变量配置，见 [docs/env_settings.md](./docs/env_settings.md)）
- 密钥只保存在本机 `config.json` 与 `cloud_profiles.json`（均已被 gitignore）；API 响应只返回掩码密钥

## 7. 运行模式与设备选择

「运行模式」只涉及**本地翻译模型**的推理设备；云端模型与文档处理的 OCR 与此无关（OCR 引擎在文档处理任务里单独选择，全程 CPU/本机运行）。

| 模式 | 平台 | 说明 |
| --- | --- | --- |
| Vulkan GPU | Windows / Linux x64 | 通用 GPU 路线，AMD / Intel / NVIDIA 显卡均经 Vulkan 驱动（不使用 CUDA 专用构建）。`auto` 自动检测 GPU；`gpu:N` 手动指定序号（设备列表来自 llama-server / `vulkaninfo` 的真实枚举） |
| CPU | 全平台 | 显式选择仅 CPU 时使用官方 CPU 构建，不涉及 GPU 卸载 |
| Metal | macOS Apple Silicon | 官方唯一 GPU 路线 |

运行参数刻意保守：仅本机监听、单并发、小上下文、GPU 卸载层数默认 16（`BBM_LLM_NGL` 可调），避免独占显存。首次拉起后会做 GPU 卸载验证与短试译，验证通过才写入配置 `webui/local_model.json`。下载的 llama.cpp 构建与模型文件均经 sha256 校验，不匹配即删除重下。

CLI 翻译进程本身是普通 Python 子进程，不需要 GPU；模型推理发生在你连接的服务（本地 llama-server 或云端 API）上。

## 8. PDF → 可重排 EPUB → 翻译 → AZW3

文档处理是一个**与翻译系统完全隔离**的子系统（独立进程、独立 SQLite、独立 `/api/doc/*` 路由；PDF 不会漏进翻译书库）。流水线**阶段顺序固定**，OCR 引擎、解析路线与输出格式按任务可配置；**LLM 校对为可选项且默认关闭**，需要时在任务里显式勾选：

```
PDF → analyze → extract → layout → ocr → order → chapters → (proofread) → epub → convert → qc
      页数/分类   文字层     分栏检测   仅扫页   阅读顺序  分章       可选 LLM 校对(默认关闭)  EPUB/TXT  AZW3/MOBI  质量报告
```

分章之后既可直接成书，也可以先人工校正再成书：WebUI 的「逐页校正」页可编辑文本块、保存人工校正与页面审核状态，然后**基于修订重建成品**，无需重跑整条流水线。CLI/API 另提供 review 暂停模式（`make_ebook.py --mode review`，API 传 `mode=review`）：流水线在分章（及可选 LLM 校对）后暂停，等待校正完成，恢复时基于修订重建（`--from-review`）。

- **解析器路由**：有文字层的页面首选 **PyMuPDF4LLM** 提取（未安装时自动回退原生提取）；复杂/低置信版面可选回退到 **Docling** 结构化解析——Docling 未安装时自动降级并告警，流水线绝不因此中断。
- **按需 OCR**：有文字层的页走原生提取，纯扫描页才渲染识别（RapidOCR 首选，tesseract 兜底），图文混排页只补识别空白区域；OCR 全程本机完成，没有云 OCR。
- **断点续跑**：每阶段落 checkpoint + 页面级 OCR 缓存；中断、停止、服务重启后点「恢复」都从断点继续，已完成的页不重算。
- **产出可重排 EPUB**：CSS 全相对单位、段落带稳定 ID、目录最多两层；可选 `visual_mode` 在页界嵌入渲染图（不承诺对图片内容的语义理解）。
- **AZW3 / MOBI 由 Calibre 的 `ebook-convert` 生成**：未装 Calibre 时 EPUB 照常产出（任务标记 `completed_with_warnings`），装好后对同一文档点「恢复」即补出 AZW3；EPUB 始终保留。
- **翻译桥接**：文档详情页一键「送到翻译书库」，把 EPUB 灌进翻译系统；翻译侧按段落 ID 与原文对齐。红线：**桥接只发送 EPUB**——PDF/AZW3/MOBI 不会被直接送去翻译。

命令行等价用法：

```bash
pip install -r requirements-pdf.txt        # 可选依赖；不装不影响翻译

python make_ebook.py --pdf mybook.pdf --formats epub,azw3      # 文字层 PDF 一路到 EPUB+AZW3
python make_ebook.py --pdf scan.pdf --ocr auto --ocr-dpi 300   # 扫描版，提高识别分辨率
python make_ebook.py --doc-id <ID> --resume                    # 中断后续跑
python make_ebook.py --info                                    # 能力自检（OCR / Calibre）
```

WebUI 用法：侧边栏「文档处理」→ 拖入 PDF（按 SHA-256 查重）→（可选）勾选「启用可选 AI 校对」（默认关闭）→ 建任务 → 看十阶段进度与实时日志 → 在文档详情进入「逐页校正」页编辑文本块、标记页面审核状态（可跳过，页内也有可选的「AI 校对本页」）→ 校正后「生成成品」重建并下载 EPUB/AZW3 → （可选）「送到翻译书库」。

完整细节（依赖冲突注意事项、环境变量、数据目录、故障排查、API 一览）见 [docs/document_processing.md](./docs/document_processing.md)。

### 扫描 PDF 本地视觉直译

1. 在 UI 2.0 的「模型中心」选择 Index-Translate 2B 或 9B，勾选「启用扫描 PDF 视觉直译」后配置本地模型。首次额外下载约 362 MB 或 621 MB 的视觉投影文件。
2. 在「文档处理」上传 PDF，解析器选择「本地视觉端到端直译」。建议先输入 `1-5` 试译，确认效果后清空页码并沿用其余设置开始全书任务。已完成页会复用。文字层可靠的页面可走文本翻译，扫描页由本机模型直接读取页图。
3. 在「逐页校正」编辑 Markdown 或让模型重译单页。重新打包会读取已保存译文。双语成品可送到排版工作台。AZW3 / MOBI 转换另需 Calibre。

命令行也可调用已启用视觉的本机模型：

```bash
python make_ebook.py --pdf book.pdf --doc-id my-book --vlm --vlm-pages 1-5 --formats epub,azw3
```

Vulkan 视觉模式会读取所选设备报告的可用显存。9B 在可用显存达到 10 GiB 时默认全量 GPU 卸载，显存较少时沿用模型默认卸载层数。环境变量 `BBM_LLM_NGL` 可以手动指定层数。

使用同一 `--doc-id` 和翻译设置可续跑。文风、术语等可用 `--config` 的 `vlm_style`、`vlm_glossary` 设置；术语每行一组 `原文=译文`。


## 9. 任务历史、版本、下载与日志

- **任务历史**：每次翻译运行落盘 `webui/runs/<run_id>/`（含 task.log），`runs.json` 索引全部运行，任务页可回看
- **版本归档**：完成/停止的译本归档到 `webui/runs/versions/`，试译与正式译本分别独立保存，互不覆盖，可随时下载
- **下载**：书库与任务页均可下载译本（`*_bilingual.epub` 等）；文档处理的产物 EPUB/AZW3/MOBI/TXT 在文档详情页下载（下载路径严格限定在数据目录内）
- **日志**：翻译任务有 SSE 实时日志流（`/api/task/stream`）与按运行回放（`/api/task/runs/{run_id}/log`）；文档处理有独立 SSE 流与 `run.jsonl` 事件回放
- **断点**：翻译进度每 20 段自动保存；停止任务会触发进度保存，随时续译

### 手动备份

软件不提供一键备份/恢复，请按下面的位置自行备份（尽量在 WebUI 空闲、没有任务运行时操作）。除注明环境变量覆盖外，以下均为仓库根目录的相对路径：

| 位置 | 内容 |
| --- | --- |
| `test_books/`（`BBM_WEBUI_BOOKS_DIR`） | 书库：源书与全部成品（双语正本、语言变体、排版版本） |
| `.<书名 stem>.temp.bin`、`.<书名 stem>.terms.json`（书旁隐藏文件） | 每本书的断点续译检查点与术语库——`*.epub` 之类的通配符复制会漏掉它们 |
| `webui/runs/`（`BBM_WEBUI_RUNS_DIR`） | 任务历史、日志、版本快照 |
| `webui/schedule.json`（`BBM_WEBUI_SCHEDULE_PATH`）；`webui/last_task.json`（固定路径，无覆盖变量） | 定时计划、翻译队列、最近任务状态 |
| `doc_library/`（`MOL_DOC_DIR`） | 文档处理：源 PDF、OCR 缓存、任务 SQLite、产物 |
| `webui/.llm-cache/`（`BBM_LLM_CACHE`） | llama.cpp 构建与已下载模型——体积大但可重新下载，备份可跳过 |
| `webui/local_model.json` | 本地模型启动配置（本地路径与设备设置，不含云端密钥） |
| `config.json`、`cloud_profiles.json`（默认在仓库根目录；均随 `BBM_WEBUI_CONFIG_PATH` 移动——`cloud_profiles.json` 恒与 `config.json` 同目录） | 设置与云端服务商配置——**内含 API Key**（均已 gitignore）；请妥善保管副本，切勿外发 |

其余内容（已安装依赖、前端构建产物）都可从仓库重新构建。

## 10. 命令行（CLI）

翻译（原 bilingual_book_maker 用法完整保留）：

```bash
# 使用 config.json（由「模型设置」写入或手动从 config.example.json 复制修改）
python make_book.py --book_name test_books/test_small.epub --language zh-hans

# 全部显式指定
python make_book.py --book_name book.epub \
  --openai_key <你的API Key> --api_base https://api.openai.com/v1 \
  --model gpt4o --language zh-hans --source_language auto

# 试译前 10 段 / 续译
python make_book.py --book_name book.epub --test
python make_book.py --book_name book.epub --resume
```

| 常用参数 | 说明 |
| --- | --- |
| `--book_name` | 输入文件，支持 `epub` / `txt` / `srt` |
| `--config` | JSON 配置文件（默认读仓库根目录 `config.json`） |
| `-m` / `--model` | `chatgptapi`（OpenAI 兼容通用路线）、`claude`、`gemini`、`deepl`、`groq`、`xai`、`google`、`caiyun`、`tencentransmart`、`customapi` 等；Ollama 用 `--ollama_model` |
| `--language` / `--source_language` | 目标语言（如 `zh-hans`、`ja`，全集见 [docs/model_lang.md](./docs/model_lang.md)）/ 源语言（默认 `auto` 模型自动识别） |
| `--translation-profile` | `standard`（通用）/ `hymt_fast`（Hy-MT2 快速）/ `hymt_literary`（Hy-MT2 文学） |
| `--test` / `--test_num` | 只译前 N 段用于验证 |
| `--resume` | 从断点续译 |
| `--glossary` | 启用术语库 |

产出为 `*_bilingual.epub`（输出顺序、术语、分段长度等亦可在配置中控制）。全部参数见 [docs/cmd.md](./docs/cmd.md)，提示词自定义见 [docs/prompt.md](./docs/prompt.md)。

文档处理 CLI（`make_ebook.py`）的完整参数见第 8 节与 [docs/document_processing.md](./docs/document_processing.md)。

## 11. 测试

```bash
# Linux/macOS
.venv/bin/python -m pytest tests/ -q

# Windows
.venv\Scripts\python.exe -m pytest tests/ -q
```

- 文档处理子系统的用例可离线运行；需要 OCR 引擎或 Calibre 的用例按 pytest 标记（`ocr` / `slow` / `calibre`）在环境缺失时自动跳过
- `tests/fixtures/` 下的样书是**可生成的离线夹具**，干净克隆中可能不存在，可用 [tests/gen_test_pdfs.py](./tests/gen_test_pdfs.py) 重新生成
- 翻译侧旧在线集成用例（`tests/test_integration.py`）依赖可用的外部翻译服务与密钥，可选使用未跟踪的 `test_books/` 目录下的样书文件；这些文件缺失时相关用例会**明确跳过**，不会报错

## 12. 常见问题与限制

**Q：为什么要求 Python 3.10–3.12？**
`requirements.txt` 由 PDM 全量锁定，其中 `pydantic-core` / `tiktoken` / `tokenizers` 等还没有 3.13 的预编译 wheel，因此启动器会跳过 3.13。可用 `BBM_PYTHON` 指向一个 3.10–3.12 解释器。

**Q：端口 8723 被占用？**
`BBM_WEBUI_PORT=8724 bash webui/start_webui.sh`（Windows 先 `set BBM_WEBUI_PORT=8724`）。查占用：`lsof -i :8723`（Windows：`netstat -ano | findstr 8723`）。

**Q：pip 下载失败/超时？**
国内设镜像：`BBM_PIP_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple`；公司/校园网配 `HTTP_PROXY` / `HTTPS_PROXY`。

**Q：AZW3 一直出不来？**
AZW3/MOBI 需要 Calibre 的 `ebook-convert`。装好后对同一文档点「恢复」即可补出，EPUB 不受影响。

**Q：装了 PDF 依赖后 Google 模型翻译报错？**
项目将 protobuf 固定为 4.25.9，同时满足 ONNX Runtime 与 Google 依赖。旧环境可执行 `pip install "protobuf>=4.25.8,<5"` 后再运行 `pip check`。不要放宽 `requirements-pdf.txt` 里的上界。

**Q：翻译效果不理想？**
先用 `--test` 或「试译」小范围验证；更换模型；调整提示词（[docs/prompt.md](./docs/prompt.md)）；本地 Hy-MT2-1.8B 是小参数模型，定位是快速草译，质量不及前沿云端模型。

**限制（如实说明）**：

- 文档处理的主要目标是**纯文本 PDF**；扫描书依赖 OCR 还原文字。**不承诺**：图片内容语义理解（插图仅可按 `visual_mode` 嵌入渲染图）、代码块、复杂数学公式、复杂表格的结构化还原。
- OCR 质量受扫描质量与分辨率影响，识别结果请自行核对。
- 文档处理→翻译的桥接只发送 EPUB，PDF/AZW3/MOBI 不直接送翻译；常规翻译输入为 EPUB/TXT/SRT。EPUB 目录导航最多两层（更深层级保留在正文中）。
- 定时计划当前一次绑定一本书；窗口外自动暂停、下个窗口续译。
- 云端 API 的费用、限额与可用性由你的服务商决定。

更多故障排查见 [webui/README.md](./webui/README.md) 与 [docs/document_processing.md](./docs/document_processing.md)。

## 13. 安全与隐私

- **密钥卫生**：API Key 由用户自行提供，只保存在本机 `config.json` 与 `cloud_profiles.json`（均已 gitignore，不会提交）；配置接口对密钥掩码返回；WebUI 启动翻译子进程时密钥经临时配置文件传递，**绝不出现在命令行参数**；定时计划不落盘密钥；文档处理任务的运行配置快照对密钥脱敏。
- **本地优先**：OCR（RapidOCR / tesseract）全程本机执行，**不存在云 OCR**；源 PDF 保留在本机。本地翻译模型服务固定只监听 `127.0.0.1`。
- **文档文本的发送目的地**：云端翻译会把所选原文发送到你配置的服务商；只有你**显式启用远程 LLM 校对**时，识别文本才会发送到所配置的校对接口（校正页逐页操作只发送该页）。校对**默认关闭**；指向本地 Ollama 时该步骤仍在本机运行。
- **下载路径限制**：文档产物下载接口的路径严格限定在数据目录内，运行标识参数经过合法性校验。
- **默认只监听本机**：WebUI 默认绑定 `127.0.0.1`；如改为 `0.0.0.0` 对外暴露，请自行做好访问控制与密钥管理。

### 本地运行与代理配置

Mollibrary 通过统一网络策略模块（`book_maker/network_policy.py`）管理全部出站请求，本地运行无需为代理做任何特殊配置：

- **本地 API 永远直连**：本机回环目标（`127.0.0.1` / `localhost` / `::1`）被强制识别为直连——即使 Clash 等代理客户端全局导出 `http_proxy` / `HTTPS_PROXY` 且不带 `NO_PROXY`，本地模型服务、健康检查与翻译请求也绝不经过代理（采用 `trust_env=False` 直连客户端，而非依赖 `NO_PROXY` 解析）。
- **云端 API 保留你的代理**：OpenAI / Claude 等云端请求照常使用你的系统代理变量（大小写全兼容，`socks://` 自动归一化）；SOCKS5 依赖按客户端探测（httpx 需 `socksio`，requests 需 PySocks），缺失时降级直连并告警，不会中途崩溃。
- **NO_PROXY 合并而非覆盖**：你已有的 `NO_PROXY`/`no_proxy`（含 CIDR/域名规则）原样保留；WebUI 启动翻译子进程时只做合并，追加 `127.0.0.1,localhost,::1` 等默认直连条目。
- **llama-server 默认 127.0.0.1**：本地模型服务固定只监听 `127.0.0.1`（端口偏好 8724），不暴露到外部网卡。
- **Tailscale 非必需**：未安装 Tailscale 时一切功能照常；配置了 Tailscale 则其网段（`100.64.0.0/10`）、MagicDNS（`.ts.net`）自动识别并直连，可用 `BBM_TAILSCALE_BYPASS=0` 关闭。

### 远程服务器部署（规划）

如需把 WebUI 部署到远程服务器并从你的其他设备访问，推荐通过私有网络而非公网暴露：

- **方式 A（推荐）`tailscale serve`**：WebUI 保持默认 `127.0.0.1:8723`，在服务器上执行 `tailscale serve --bg http://127.0.0.1:8723`，由 Tailscale 提供 HTTPS 证书与 tailnet 鉴权，物理网卡不监听任何外部端口。
- **方式 B 显式绑定 Tailscale IP**：`BBM_WEBUI_HOST=100.x.y.z` 启动，仅 Tailscale 虚拟网卡监听；非回环监听时「本机打开」按钮自动禁用。
- **显式配置与安全警告**：远程模式必须显式设置 `BBM_WEBUI_HOST`——若配置 `0.0.0.0` 或 `::`（对所有网卡暴露），启动时会打印明确的安全警告并写入日志；WebUI 当前无内建鉴权，公网暴露请自行做好访问控制。
- 细则与验证记录见 [docs/reliability/PHASE_1_NETWORK.md](./docs/reliability/PHASE_1_NETWORK.md)。

## 14. 参与贡献

欢迎 Issue 与 PR：

- 前端开发：`cd webui/frontend && npm install && npm run dev`（自动代理 `/api` 到 127.0.0.1:8723）；构建产物输出到 `frontend/dist`（已提交进 git，由后端直接托管），改动后需 `npm run build`
- UI 2.0 开发：`cd webui/frontend-next && npm install && npm run dev`；开发服务器的 `/next/` 页面会将 `/api` 代理到 127.0.0.1:8723。运行 `npm run build` 后，新前端输出到 `frontend-next/dist`（已提交进 git，由后端在 `/next/` 提供）；根路径 `/` 默认重定向到 `/next/`，旧界面保留在 `/legacy/`。运行 `npm test`、`npm run typecheck`、`npm run typecheck:e2e` 检查前端；`npm run test:e2e` 会构建并用本机 Chrome 测试合成 EPUB 上传/详情/排版导出、文本 PDF 上传/分析/修订后重建并下载，以及安装了本地 RapidOCR 权重时的扫描 PDF 识别与校正页流程。测试数据隔离在 `/tmp`，不会调用翻译模型 API。
- Python 侧：用启动器维护的 `.venv` 安装依赖，跑第 11 节的测试
- 提交请保持改动聚焦，附复现步骤；文档处理子系统的设计规格见 [document_processing/DESIGN.md](./document_processing/DESIGN.md) 与 [document_processing/CONTRACT.md](./document_processing/CONTRACT.md)

## 15. 许可证与致谢

本项目基于 [Yihong0618](https://github.com/Yihong0618) 的 [bilingual_book_maker](https://github.com/Yihong0618/bilingual_book_maker) 修改而来，按 [MIT 许可证](./LICENSE)开源（许可证保留原作版权声明）——**没有原作就没有 Mollibrary，欢迎给上游项目点个 ⭐**。

相对上游的主要改动：WebUI 控制台（FastAPI + Vue 3，含定时计划与任务历史）、`config.json` 配置加载、本地翻译模型启动器、翻译档位与断点提取/恢复辅助工具，以及独立的 PDF→EPUB 文档处理子系统。

使用前请阅读[免责声明](./disclaimer.md)：本项目仅供学习与处理公共领域或已授权内容。

## 参考项目

以下项目是 Mollibrary 的基础或组成部分，仅说明借鉴点，不代表任何背书：

- [bilingual_book_maker](https://github.com/Yihong0618/bilingual_book_maker) — 本项目的上游，翻译核心（加载器/翻译器/CLI）沿用其结构
- [PyMuPDF4LLM](https://github.com/pymupdf/pymupdf4llm) — 文档处理文字层页面的首选解析器
- [Docling](https://github.com/DS4SD/docling) — 复杂/低置信版面的可选结构化回退解析器
- [Calibre](https://calibre-ebook.com/) — 其 `ebook-convert` 负责 EPUB → AZW3/MOBI 转换
- [EPUBCheck](https://github.com/w3c/epubcheck) — 排版导出前的可选外部 EPUB 校验器，检测到本机安装（含 Java）时运行
- [EbookLib](https://github.com/aerkalov/ebooklib) — 翻译与成书两层的 EPUB 读写库
- [RapidOCR](https://github.com/RapidAI/RapidOCR) — 扫描页的本地 OCR 引擎
- [AstrBot](https://github.com/AstrBotDevs/AstrBot) — WebUI 控制台的界面设计理念有所借鉴
