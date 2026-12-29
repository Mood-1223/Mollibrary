简体中文 | [English](README.md)

# Mollibrary · 莫莉的译书房

[![MIT 许可证](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.10–3.12](https://img.shields.io/badge/Python-3.10--3.12-blue.svg)](https://www.python.org/)

本地优先的图书翻译与双语电子书工作台：支持书库管理、本地/云端模型翻译、日语假名注音与外来词溯源、双语书自动对齐合并、扫描 PDF 识别与视觉端到端直译，以及面向阅读器的排版导出。

基于 [bilingual_book_maker](https://github.com/Yihong0618/bilingual_book_maker) 构建，并完整保留其命令行工作流。

[快速开始](#快速开始) · [核心功能](#核心功能) · [日语助读](#日语助读) · [双语合并](#双语合并) · [处理-pdf](#处理-pdf) · [模型配置](#模型配置) · [命令行](#命令行)

---

## 核心功能

- **一书一目录的书库工作区**：按书名/作者/文件名/语言搜索，每页 20 本，支持封面缓存、历史版本、进度快照与可还原回收站。每本书拥有独立子目录，集中存放原书、双语成品、日语助读版、排版快照、Kindle 导出及隐藏缓存（向下兼容旧版平铺书库）。
- **翻译工作台**：支持 EPUB、TXT、SRT 及无 DRM 的 MOBI/AZW3（通过 Calibre 转换），可选本地 GGUF 模型或 OpenAI/Anthropic 兼容云端 API；支持章节选择、快速试译、长段落切分、排版顺序、本地术语表生成、断点续译、备份重译与跨午夜定时队列。
- **日语助读与一键注音翻译**：基于 Fugashi + UniDic-lite 的离线平假名注音与外来词原词标注，支持全书自定义读音、本地 AI 有限校对、双语对话块重排与短段对照导出（`*_ja-short.epub`）；也可在翻译工作台一键开启注音并自动导出 AZW3。
- **排版工作台与阅读器**：内置 EPUB 阅读器与排版预览，调整字体（可选嵌入 Noto CJK）、页边距与阅读顺序，零重译导出新副本；内置结构校验并可选接 EPUBCheck，配合 Calibre 导出 AZW3/MOBI。
- **双语书自动合并**：使用本地 E5/LaBSE 向量模型匹配英文原版与中文出版译本，优先复用可信译文，缺口可由模型补译，输出 EPUB 及逐段来源质量报告。
- **PDF 文档处理**：支持提取文字层或本地 RapidOCR 扫描识别 + 逐页校正，也支持使用 Index-Translate 2B/9B（视觉投影）对扫描页进行本地端到端直译。
- **Tailscale 远程访问**：可按需额外监听服务器的 Tailscale IPv4 地址，方便在私有网络内跨设备使用。

---

## 快速开始

Windows、Linux 与 macOS 请使用 **Python 3.10、3.11 或 3.12**（部分 Linux 发行版需单独安装对应版本的 `venv` 包）。仓库已自带构建好的前端静态资源，**运行 WebUI 无需 Node.js**。

```bash
git clone https://github.com/Mood-1223/Mollibrary.git
cd Mollibrary
```

**Windows（PowerShell）**（也可直接双击 `webui\start_webui.bat`）：

```powershell
.\webui\start_webui.bat
```

**Linux / macOS**：

```bash
bash webui/start_webui.sh
```

服务就绪后访问 **http://127.0.0.1:8723/**。根路径默认进入 [`/next/`](http://127.0.0.1:8723/next/) 新版界面，旧版界面保留在 [`/legacy/`](http://127.0.0.1:8723/legacy/)。

### 首次启动向导

启动器会自动创建项目内 `.venv` 并安装基础依赖，随后按四步引导选择可选组件：

| 步骤 | 选择方式 |
| --- | --- |
| 1. PDF 组件 | `1` 安装 PyMuPDF（文字层提取）· `2` 追加 RapidOCR + ONNX Runtime（扫描件 OCR）· `s` 跳过 |
| 2. 本地文本模型 | 输入编号多选（如 `1,3`），回车跳过 |
| 3. 本地视觉模型 | Index-Translate 2B、9B 或两者（自动配套视觉投影与基础 PDF 组件） |
| 4. 启动时加载模型 | 以 `auto`、`cpu` 或 `gpu:N` 启动一款模型，回车或 `s` 暂不加载 |

所有下载会校验并缓存复用。仅使用云端 API 时，可直接跳过全部可选组件，启动后在「模型中心」配置服务商。

### 常用启动参数与环境变量

| 参数 / 变量 | 说明 |
| --- | --- |
| `--setup` | 在交互式终端重新打开完整安装向导 |
| `--check` | 仅诊断当前环境，不执行安装 |
| `--extras pdf` / `--extras ocr` | 安装 PDF 基础组件或补装 OCR |
| `--reinstall` | 重新安装基础依赖 |
| `BBM_WEBUI_PORT` | 自定义 WebUI 端口（默认 `8723`） |
| `BBM_LLM_PORT` | 自定义托管本地模型端口（默认 `8724`） |
| `BBM_LLM_CACHE` | 自定义模型缓存目录（默认 `webui/.llm-cache/`） |
| `BBM_PYTHON` | 指定 Python 可执行文件路径 |
| `BBM_PIP_INDEX` | 指定 pip 镜像 simple index 地址 |

仓库同时提供用于基础部署的 [WebUI Dockerfile](Dockerfile.webui)。

---

## 使用指南

### 1. 翻译图书

1. 在「模型中心」启动本地模型，或保存并测试云端配置（API 地址、模型名、API Key）。
2. 在「我的书库」上传 EPUB、TXT、SRT、MOBI 或 AZW3。无 DRM 的 MOBI/AZW3 会由服务器上的 Calibre 自动转为 EPUB；EPUB 支持按章节选择。
3. 在「翻译工作台」设置源/目标语言、模型、分段长度、输出顺序（原文在前 / 译文在前 / 仅译文）与章节范围。建议先跑一次**快速试译**，试译结果与正式译本独立保存。
4. 立即开始或加入「队列与定时」。定时任务按服务器时间运行，支持跨午夜窗口，结束时安全暂停并在下一窗口断点续译。
5. 在内置阅读器或「排版工作台」查看与导出成品。

**实用说明：**
- 上传 `A_bilingual.epub` 会引导至「排版工作台」，不会误入待翻译源书列表；若需作为源书重译，请先去掉 `_bilingual` 后缀。
- **一书一目录与同名隔离**：每本书的源文件、双语版、日语助读版、排版快照、Kindle 导出与隐藏缓存集中存放在 `test_books/` 下的对应子目录中。同名不同格式（如 `A.epub` 与 `A.txt`）使用独立进度和术语文件（`.A.epub.progress.bin`、`.A.epub.glossary.json`）；旧书库中无法判断归属的共用旧缓存会安全移至 `.legacy-recovery-*` 供人工核对。
- **一键日语注音与自动导出 AZW3**：在翻译工作台可直接勾选翻译后生成日语助读版（平假名、外来词原词、短段对照模式），不会污染标准双语 EPUB；安装 Calibre 后还可顺带自动导出 AZW3。

### 2. 本地术语表

在「翻译工作台」选好本地模型、目标语言与章节后，点击「本地生成」。程序会在选定范围的前 1500 段内抽取最多 1600 字符，向本地模型单次请求最多 12 条候选（模型离线时不会回退云端）。

1. 核对译名、删去普通词，或点「校对与编辑」手动补充。
2. 点击「保存并启用」，每次翻译请求最多自动携带 12 条命中词对，日志会标注命中情况。
3. 长书可切换章节再次生成，已有词条会保留。切换目标语言会自动停用不匹配的词表。

若未保存词表便直接勾选「使用本书术语库」，则会触发较慢的分批预扫描。

### 3. 续译、重译与版本管理

- **继续翻译**：打开原书后自动恢复断点记录的语言、分段、策略与章节范围；调整冲突时可点「恢复上次设置」。模型端点与密钥不会自动切换或回填，请自行确认。
- **从头重译**：会先分别备份未完成进度与现有正式译本（备份失败则中止），新译本完成后才替换正式版本。
- **版本与进度快照**：每本书分别保留最近 20 份正式译本快照和 20 份进度快照；进度 ZIP 可能含原文、译文与自定义提示词，请妥善保管。
- **回收站**：移入回收站会连带保留原书、译本、断点、术语与版本，支持立即撤销和冲突校验还原，仅在确认「彻底删除」后清除。
- **迁移备份**：请一并备份 `test_books/`（含 `.mollibrary/` 索引与回收站及隐藏文件）和 `webui/runs/versions/`。

### 4. 日语助读

打开 EPUB 或 TXT（UTF-8 / CP932，每 100 行一节）书籍详情，展开「日语助读」。可独立开关「汉字平假名」与「外来词原词」；双语 EPUB 可选标注原文或译文，并可开启**短段对照**对相邻日/中对话块重排，导出 `*_ja-short.epub`（与 `*_ja-reading.epub` 并存）。

- 预览与导出完全离线，基于 **Fugashi + UniDic-lite**。读音按词切分并保留送假名（如「食べる」仅在「食」上标「タ」）；外来词原词依据词典及少量常见词补充（如 [パン → pão](https://kotobank.jp/word/%E3%81%B1%E3%82%93-362590)、[コーヒー → koffie](https://kotobank.jp/word/%E7%8F%88%E7%90%B2-498320)）。专名、多音字与词源仍建议人工复核。
- 启动前设置 `MOLLIBRARY_UNIDIC_DIR`（含 `sys.dic`）可切换到兼容的自定义 UniDic 词典。
- 可在术语表的「日语助读」中设定全书统一读音或外文拼写（仅建议用于无歧义词条）。
- 「本地 AI 校对本章」仅在主动触发时将短上下文送交本机模型做候选选择（单次最多 120 处）；已有注音、确定术语与语法规则优先。
- 本机 Index-Translate 分层提示模式在日译简中时会检查孤立残留的平假名并局部重试一次，云端与自定义提示词不受影响。

### 5. 排版工作台与导出

在「排版工作台」调整字体、页边距、阅读顺序及可选嵌入 **Noto CJK** 字体，预览后零重译导出新版本。发布前会执行内部结构校验；若系统安装了 `epubcheck` 命令或配置了 `BBM_EPUBCHECK_JAR` + Java，还会自动调用 [EPUBCheck](https://github.com/w3c/epubcheck)。导出 AZW3/MOBI 需本机可用 Calibre 的 `ebook-convert`，EPUB 导出无此依赖。

### 6. Tailscale 远程访问

1. 服务器与客户端均接入 Tailscale，在服务器终端通过启动脚本运行 Mollibrary。
2. 本机打开 `http://127.0.0.1:8723/`，进入「设置 → 网络 → 开启 Tailscale 访问」后重启服务。
3. 在客户端打开设置页显示的 Tailscale 地址即可使用。

开启后仅额外在服务器的 Tailscale IPv4 地址上监听 HTTP。Mollibrary 无内置登录认证，请依赖 Tailscale 访问规则控制权限。

---

## 双语合并

进入「我的书库 → 合并双语书 → 自动合并」，上传或选择英文原版与中文出版译本 EPUB。可先试合并前两章或直接合并整书：系统会对齐章节与段落，优先复用可靠的出版译文，有模型时补译确认的缺口，其余保留英文原文；完成后导出 EPUB 及逐段来源质量报告，中断可从最近章节继续。

在 WebUI 的 Python 环境中安装本地向量模型：

```bash
python -m pip install -r requirements-alignment.txt
python -m webui.local_llm.reference_setup               # 默认 E5（约 135 MB）
python -m webui.local_llm.reference_setup --model labse # 可选 LaBSE（约 488 MB）
```

选择「仅用本地模型」即可完全离线运行（若本机装有 Ollama 指令模型，可通过 `BBM_MERGE_REVIEW_MODEL` 指定语义校验模型）。仅在显式选择云端配置时，待校验/补译片段才会发送至对应服务商，向量计算始终在本地完成。同时保留参考辅助与手动配对模式。

---

## 处理 PDF

在「PDF 文档处理」上传文件并选择工作流：

| 处理方式 | 适合场景 | 依赖 | 输出 |
| --- | --- | --- | --- |
| **文字提取 / OCR** | 将文字型或扫描 PDF 转为可重排电子书 | PyMuPDF（扫描件需启用 OCR） | EPUB、TXT（配 Calibre 可出 AZW3/MOBI） |
| **本地视觉直译（Index-Translate）** | 直接读取并翻译扫描页，文字层可靠时自动走文本翻译 | PyMuPDF + 启用视觉投影的 Index-Translate 2B/9B | 纯译文或双语 EPUB（配 Calibre 可出 AZW3/MOBI） |

- **文字提取 / OCR**：逐页检查与编辑文本后重建电子书，可送入翻译书库继续翻译；远程 AI 校对默认关闭。
- **本地视觉直译**：在「模型中心」启用视觉模式启动 Index-Translate，可先「试译前 5 页」或填写从 1 开始的物理页码范围（如 `15-17`），留空则处理全文。支持逐页编辑 Markdown 译文、单页重试、重新生成或送入排版工作台；参数不变时自动复用已完成页面。

详细选项与故障排查见 [PDF 文档处理指南](docs/document_processing.md)。

---

## 模型配置

启动器会自动下载并校验 GGUF 权重，经由 `llama.cpp` 运行。下表为十进制 GB 估算体积，不含运行时依赖。

| 模型 | 仅文字权重 | 含视觉投影 |
| --- | ---: | ---: |
| Hy-MT2 1.8B | 1.13 GB | — |
| TranslateGemma 4B | 2.49 GB | — |
| Hunyuan-MT 7B | 4.62 GB | — |
| Index-Translate 2B | 1.31 GB | 1.67 GB |
| Index-Translate 9B | 5.78 GB | 6.40 GB |

- **硬件加速**：支持 CPU、Vulkan（Windows / Linux x64）与 Metal（Apple Silicon）。
- **Vulkan 视觉卸载**：可用显存达到 4 GiB（2B）或 10 GiB（9B）时尝试全层卸载到 GPU，否则按模型默认层数运行，可用 `BBM_LLM_NGL` 手动覆盖。
- **云端配置**：在「模型中心」管理 OpenAI/Anthropic 兼容配置，当前启用配置会同步到 `config.json` 供命令行使用。

---

## 命令行

在项目根目录激活 `.venv` 后运行；命令行翻译前可参考 [config.example.json](config.example.json) 创建 `config.json`。

```bash
# 先试译前 10 段
python make_book.py --book_name book.epub --language zh-hans --test --test_num 10

# 将带文字层的 PDF 转为 EPUB
python make_ebook.py --pdf book.pdf --ocr off --formats epub

# 使用本地视觉模型试译扫描 PDF 第 1–5 页
python make_ebook.py --pdf scan.pdf --doc-id my-scan --vlm --vlm-pages 1-5 --vlm-target zh-hans --formats epub

# 查看已安装的 PDF、OCR 与导出组件
python make_ebook.py --info
```

更多文档：[命令行参考](docs/cmd.md) · [语言代码](docs/model_lang.md) · [提示词指南](docs/prompt.md)

---

## 数据与隐私

| 默认路径 | 内容 |
| --- | --- |
| `test_books/` | 一书一目录工作区、原书、双语与日语助读成品、排版快照、隐藏缓存及 `.mollibrary/`（索引与回收站） |
| `doc_library/` | 源 PDF、文档任务、逐页结果与成品 |
| `webui/runs/`、`webui/schedule.json`、`webui/last_task.json` | 运行历史、日志、版本快照、定时队列与最近任务状态 |
| `config.json`、`cloud_profiles.json`、`webui/local_model.json` | 服务商与本地模型配置（前两项可能含 API Key，已忽略入库） |

OCR、向量对齐、日语标注与托管本地模型均在本机离线运行；仅在你主动选择云端模型或开启远程 AI 校对时才会将相应片段发给服务商。WebUI 默认仅绑定 `127.0.0.1` 且无内置登录认证，开放到其他设备前请务必配置访问控制。详见 [网络配置说明](docs/reliability/PHASE_1_NETWORK.md)。

---

## 开发

- **前端**：`webui/frontend-next/`（Vue 3 + TypeScript + Vite）
- **后端**：`webui/`（FastAPI）、`book_maker/`（翻译与排版引擎）、`document_processing/`（PDF 子系统）

```bash
# 后端测试
pytest

# 前端测试、类型检查与构建（在 webui/frontend-next/ 下）
npm ci
npm test
npm run typecheck
npm run build
```

相关文档：[WebUI API 概览](webui/README.md#主要-api) · [PDF 子系统设计](document_processing/DESIGN.md) · [文档接口约定](document_processing/CONTRACT.md)

---

## 许可证与致谢

Mollibrary 使用 [MIT 许可证](LICENSE)，保留上游 [bilingual_book_maker](https://github.com/Yihong0618/bilingual_book_maker) 的原版权声明。项目使用 [llama.cpp](https://github.com/ggml-org/llama.cpp)、[EbookLib](https://github.com/aerkalov/ebooklib)、[PyMuPDF4LLM](https://github.com/pymupdf/pymupdf4llm)、[RapidOCR](https://github.com/RapidAI/RapidOCR) 和 [Calibre](https://calibre-ebook.com/)，并可选用 [Docling](https://github.com/docling-project/docling) 和 [EPUBCheck](https://github.com/w3c/epubcheck)。

请仅处理公有领域作品或你有权处理的内容，使用前请阅读 [免责声明](disclaimer.md)。
