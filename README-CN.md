简体中文 | [English](README.md)

# Mollibrary · 莫莉的译书房

[![MIT 许可证](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.10–3.12](https://img.shields.io/badge/Python-3.10--3.12-blue.svg)](https://www.python.org/)

Mollibrary 是一款图书翻译与双语电子书制作工具。你可以在网页上管理书库、使用本地模型或云端 API 翻译、处理扫描 PDF，以及为电子阅读器排版和导出 EPUB。项目基于 [bilingual_book_maker](https://github.com/Yihong0618/bilingual_book_maker)，并保留命令行用法。

[安装与启动](#安装与启动) · [翻译图书](#翻译图书) · [处理-pdf](#处理-pdf) · [模型配置](#模型配置) · [命令行](#命令行)

## 安装与启动

Windows、Linux 和 macOS 请使用 **Python 3.10、3.11 或 3.12**。如果 Linux 发行版单独提供 `venv` 软件包，请安装与你的 Python 版本对应的软件包。首次配置需要联网下载依赖和选中的模型。仓库附带已构建的前端资源，启动 WebUI 无需安装 Node.js。

已有项目目录时，直接在项目根目录运行后面的启动命令。首次获取项目可先克隆仓库。

```bash
git clone https://github.com/Mood-1223/Mollibrary.git
cd Mollibrary
```

**Windows（PowerShell）**

```powershell
.\webui\start_webui.bat
```

也可以在文件资源管理器里双击 `webui\start_webui.bat`。

**Linux 和 macOS**

```bash
bash webui/start_webui.sh
```

服务就绪后打开 [WebUI](http://127.0.0.1:8723/)。根地址默认进入 UI 2.0 的 [`/next/`](http://127.0.0.1:8723/next/)，旧版界面位于 [`/legacy/`](http://127.0.0.1:8723/legacy/)。

### 首次启动

启动器会创建项目内的 `.venv` 并安装基础依赖。首次交互启动时，终端向导分四步配置：

| 步骤 | 选择方式 |
| --- | --- |
| 1. PDF 组件 | `1` 安装 PyMuPDF，用于提取 PDF 文字层。 `2` 在此基础上安装 RapidOCR 和 ONNX Runtime，用于识别扫描件。 `s` 跳过 PDF 组件。 |
| 2. 普通本地翻译模型 | 输入编号多选，例如 `1,3`。按回车跳过。 |
| 3. 本地视觉直译模型 | 可选择 Index-Translate 2B、9B 或两者，向导会下载对应的视觉投影文件。如果第一步跳过了 PDF 组件，这一步会补装 PDF 基础组件。 |
| 4. 启动时加载模型 | 可从已选或已缓存的模型中启动一款，设备可选 `auto`、`cpu` 或 `gpu:N`。按回车或输入 `s` 只准备文件，暂不加载模型。 |

确认前可查看下载预估。启动器会校验并复用已下载的文件，下次交互启动时可以继续安装尚未完成的组件。如果只用云端接口翻译图书，可以跳过可选组件，在 WebUI 启动后到「模型中心」配置服务商。

| 启动参数 | 用途 |
| --- | --- |
| `--setup` | 在交互式终端里重新打开完整安装向导。 |
| `--check` | 诊断当前环境，无需安装组件。 |
| `--extras pdf` / `--extras ocr` | 安装 PDF 基础组件或补装 OCR。 |
| `--reinstall` | 重新安装基础依赖。 |

例如，Linux 和 macOS 使用 `bash webui/start_webui.sh --setup`，Windows PowerShell 使用 `.\webui\start_webui.bat --setup`。

如果 `8723` 端口被占用，可在启动前通过 `BBM_WEBUI_PORT` 指定其他端口。用 `BBM_PYTHON` 可以指定 Python 可执行文件。依赖下载超时时，可将 `BBM_PIP_INDEX` 指向 pip 镜像的 simple index 地址。仓库还提供用于基础安装的 [WebUI Dockerfile](Dockerfile.webui)。

## 翻译图书

1. 在「模型中心」启动本地翻译模型，或保存并测试一项 OpenAI 兼容的云端配置。云端配置需要填写 API 地址、模型名和 API Key。
2. 在「我的书库」上传 EPUB、TXT、SRT、MOBI 或 AZW3。无 DRM 的 MOBI 和 AZW3 由 WebUI 服务器上的 Calibre 转为 EPUB。EPUB 支持按章节选择翻译范围。
3. 在「翻译工作台」选择源语言、目标语言和模型，并按需选择可用的章节。可以先用少量段落试译。试译与正式译本分别保存。
4. 立即开始翻译，或前往「队列与定时」安排多本书。定时任务按服务器时间运行，支持跨午夜，窗口结束后会暂停，并在下一个窗口从断点继续。定时运行时请保持 WebUI 和所选模型服务可用。
5. 在书库阅读或下载成品。双语 EPUB 可以送到「排版工作台」，调整字体、页边距和阅读顺序，预览后导出新版本。排版会复用已有译文。

翻译支持术语表、长段落切分，以及原文在前、译文在前或仅保留译文。概览页显示正在运行的任务，翻译工作台可查看进度、日志和运行历史。

**导入已有译本。** 上传 `A_bilingual.epub` 时，书库会显示“打开排版工作台”。按文件名识别的双语成品不会加入待翻译的源书列表。若要作为普通源书使用，请先移除文件名里的 `_bilingual` 后缀。

**同名书籍和断点。** 局部清理缓存和删除书籍只影响选中的格式。比如 `A.epub` 和 `A.txt` 分别保存翻译进度和术语。新文件按完整书名命名，例如 `.A.epub.progress.bin` 和 `.A.epub.glossary.json`。只有一个对应源文件时，程序继续使用旧的 `.A.temp.bin` 和 `.A.terms.json`。通过 WebUI 加入第二种格式前，已有缓存会转到原书的新文件名。

旧书库里已经有同名多种格式时，程序不会猜测共用缓存的归属。删除其中一本或继续导入同名书时，无法归属的旧文件会移到书库下的隐藏目录 `.legacy-recovery-*`，供人工核对。重新导出失败时会保留上次成功的文件。

### 让本地模型使用本书术语

在「翻译工作台」选好本地模型和目标语言，点击「本地生成」。EPUB 可以先选章节。程序从所选范围的前 1500 段内抽取最多 1600 个字符，向本机模型请求一次，最多返回 12 条候选。模型离线时不会改用云端。

1. 核对人名、地名和专有名词，改掉不合适的译名，删除普通词。也可以点「校对与编辑」手动补词。取消会放弃这次草稿。
2. 点「保存并启用」，再试译含有这些名字的段落。翻译时每次只发送当前原文命中的词对，最多 12 条。日志里的「首次命中」表示已经发送，请在译文中确认模型是否采纳。
3. 长篇可以换章节再生成，已有译名会保留。每本书保存一份词表，切换目标语言会停用不匹配的词表。

若没有现成词表，直接勾选「使用本书术语库」开始翻译会由所选模型分批预扫描，耗时较长。想先检查候选词时，请先点「本地生成」。

### 继续翻译还是从头重译

重新打开书库里的**原书**，进入「翻译工作台」。看到「已保存进度」后，检查段数、目标语言、分段长度和章节，再点「继续翻译」。例如上次按 160 字符分段，后来把全局设置改为 640，工作台会优先使用这本书断点里的 160。

- **继续翻译。** 工作台会带入可找回的设置。更改了分段、语言、翻译策略或章节范围时，点「恢复上次设置」即可还原。仍需自行选择对应的模型和推理来源，程序不会切换接口或恢复密钥。缺少配置记录的旧断点需要手动核对。仅上传一份临时译本无法重建续译点。
- **从头重译。** 在「续译方式」选择「从头开始」，确认「备份并重译」。会先备份未完成的进度和已有正式译本，备份失败就停止。新译本完成时才替换正式译本。如果只想比较翻译参数，使用「快速试译」即可，原进度保持不变。
- **找回进度。** 在书籍详情的「历史版本」里选择「恢复进度」，当前未完成的进度会先备份。之后回到翻译工作台继续。原书、正式译本和当前术语库保持不变。也可以提前「保存翻译进度」并写备注。每本书分别保留最近 20 份进度和 20 份正式译本。进度 ZIP 可能包含原文、译文和自定义提示词，请妥善保管。
- **迁移书库。** 一起复制原书、隐藏的断点、续译设置（例如 `.A.epub.resume.json`）、术语库和已有临时译本。历史版本另保存在 `webui/runs/versions/`。恢复时会核对源书内容，避免旧进度套用到同名新版。

### 书库索引、版本和回收站

「我的书库」按书名、作者、文件名或语言搜索，每页 20 本。程序会在本地缓存 EPUB 的书名、作者、语言和封面状态，书籍变动后自动更新。「重建索引」可重新读取全库元数据。「日语书籍」按 EPUB 语言标签筛选。

- 在书籍详情的「历史版本」里给正式译本保存快照，可填写备注、下载或恢复。每本源书按完整文件名保留最近 20 个快照。恢复时先备份现有译本，再替换正式译本。源书、续译点和已有导出文件保持原样。
- 「移入回收站」会一起保留源书、所属译本、续译点、术语和历史版本。可以立即撤销，也可以在「回收站」查看文件清单和还原。同名文件会阻止还原。回收站没有定期清空，只有确认「彻底删除」后才会清除该条记录关联的文件和版本。
- 迁移时请把书库隐藏目录 `.mollibrary/` 和 `webui/runs/versions/` 一起备份。前者包含索引和回收站，后者保存版本文件及其归属记录。

### 日语助读

打开 EPUB 或 TXT 的书籍详情，展开「日语助读」。可分别开关「汉字平假名」和「外来词原词」，并在双语 EPUB 中选择标注原文或译文。导出会生成整本副本，保留原书已有的注音。TXT 支持 UTF-8 和 CP932，每 100 行分为一节。

- 预览默认使用本地 UniDic Lite。需要其他兼容版本时，可在启动服务前将环境变量 `MOLLIBRARY_UNIDIC_DIR` 指向含 `sys.dic` 的 UniDic 词典目录。
- 在翻译工作台的术语库中打开「日语助读」，为原词填写全书通用的假名或外文拼写。保存后对源书和双语原文生效。不要为不同语境有不同意思的词指定统一拼写。
- 点击「本地 AI 校对本章」，让本机模型根据短上下文选择读音或原词。一次最多处理 120 处，可再次点击继续。只对主动校对的章节使用模型，失败时保留词典预览。切换标注版本或离开页面会清除临时选择，请先导出。已有注音、明确的术语和语法规则优先，拟声词和专名仍有可能误判。
- 本机 Index-Translate 的分层提示模式在日译简中时会检查句中残留的平假名。对单个可定位的片段最多补译一次，保留周围文字。自定义提示和云端请求不受影响。

标注使用随 WebUI 安装的 Fugashi 和 UniDic-lite 在本地完成，不调用翻译模型。读音按词切分，保留送假名，例如「食べる」只在「食」上方显示「タ」。外来词以词典原词和少量常见复合词补充为依据，例如 [パン → pão](https://kotobank.jp/word/%E3%81%B1%E3%82%93-362590) 和 [コーヒー → koffie](https://kotobank.jp/word/%E7%8F%88%E7%90%B2-498320)。无匹配的词会保留原样，专名、多音字和词源可能误判。

### 合并英文原版和中文出版译本

进入「我的书库 → 合并双语书 → 自动合并」，上传或选择两本 EPUB，设置质量和阅读粒度，再试合并前两章或合并整书。程序匹配章节和文本，优先复用可信的出版译文。有可用模型时补译可确认的缺口，其余内容保留英文原文。完成后可以下载 EPUB 和带译文来源的质量报告，也可以在排版工作台预览。中断后从最近完成的章节继续。

在项目根目录使用 WebUI 的 Python 环境安装向量模型。

```sh
python -m pip install -r requirements-alignment.txt
python -m webui.local_llm.reference_setup                   # 默认 E5，约 135 MB
python -m webui.local_llm.reference_setup --model labse     # 可选 LaBSE，约 488 MB
```

高质量模式会结合段落边界做句级搜索，并有限次调用模型检查疑难配对。可在模型中心启动本地翻译模型。已安装 Ollama 指令模型时，可在启动 WebUI 前设置 `BBM_MERGE_REVIEW_MODEL` 供语义校验使用。选择「仅用本地模型」可以离线运行。主动选择已配置的云端接口时，待校验或补译的片段会发送给该服务商，向量计算仍在本机完成。参考辅助和手动配对模式也可继续使用。

排版工作台会在导出前检查 EPUB 结构。系统能运行 `epubcheck` 命令，或通过 `BBM_EPUBCHECK_JAR` 指定 JAR 且 Java 可用时，还可运行 [EPUBCheck](https://github.com/w3c/epubcheck)。导出 AZW3 或 MOBI 时，运行 WebUI 的电脑需要安装 Calibre 并能调用 `ebook-convert`。EPUB 导出可以单独使用。

### 从 Tailscale 内的其他设备访问

1. 让服务器和客户端都连接 Tailscale。在服务器终端运行启动脚本。
2. 在服务器本机打开 `http://127.0.0.1:8723/`，进入「设置 → 网络」，点击「开启 Tailscale 访问」。随后用同一个脚本重新启动。如果由系统服务管理，则重启 WebUI 服务。
3. 在客户端浏览器打开设置页显示的 Tailscale 地址，即可选模型、上传书籍和翻译。

开启后只额外监听服务器的 Tailscale IPv4 地址，使用 HTTP。访问权限由 Tailscale 规则管理，Mollibrary 无独立登录。本机地址仍可使用，下次启动会沿用已保存的设置。

## 处理 PDF

在「PDF 文档处理」上传文件，再按你想要的结果选择处理方式。

| 处理方式 | 适合场景 | 依赖 | 输出 |
| --- | --- | --- | --- |
| **文字提取 / OCR** | 将 PDF 转为可重排电子书。优先提取已有文字层，需要时通过本地 OCR 识别扫描页。 | PyMuPDF。没有可用文字层的页面需要启用 OCR。 | EPUB 或 TXT。安装 Calibre 后可导出 AZW3、MOBI。 |
| **本地视觉端到端直译（Index-Translate）** | 用本地模型直接读取并翻译扫描页，也可在文字层可靠时走文本翻译。 | PyMuPDF，以及已启用视觉投影并正在运行的 Index-Translate 2B 或 9B。 | 纯译文或双语 EPUB。安装 Calibre 后可导出 AZW3、MOBI。 |

**文字提取 / OCR。** 可逐页检查和修改识别出的文字，再用保存的校正内容重建电子书。如需后续翻译，把生成的 EPUB 送入翻译书库。可选的 AI 校对默认关闭。

**本地视觉直译。** 在「模型中心」启动 Index-Translate 时启用视觉。回到「PDF 文档处理」，切换到视觉直译并等待模型就绪。选择目标语言后，可点击「试译前 5 页」，或手动填写 `15-17` 等页码范围。这里使用从 1 开始计数的 PDF 实际页码。留空会处理整份 PDF。翻译设置相同时，可以复用已完成的页面。

在「逐页校正」里可编辑 Markdown 译文、重译单页，或按已保存的内容重新生成电子书。双语成品可送到「排版工作台」。复杂公式、表格、插图和模糊扫描页建议先抽查。导出电子书采用可重排版式，页面布局可能与原始 PDF 不同。

解析器选项、存储与故障排查见 [PDF 文档处理指南](docs/document_processing.md)。

## 模型配置

本地启动器会下载并校验 GGUF 权重，再用 llama.cpp 启动模型。下表为下载体积，按十进制 GB 估算，另需下载 llama.cpp 和其他依赖。Index-Translate 的文字与视觉模式共用同一份模型权重，视觉模式需额外下载配套的投影文件。

| 模型 | 仅文字权重 | 含视觉投影 |
| --- | ---: | ---: |
| Hy-MT2 1.8B | 1.13 GB | — |
| TranslateGemma 4B | 2.49 GB | — |
| Hunyuan-MT 7B | 4.62 GB | — |
| Index-Translate 2B | 1.31 GB | 1.67 GB |
| Index-Translate 9B | 5.78 GB | 6.40 GB |

- **设备选择。** 支持 CPU 模式。Windows 和 Linux x64 使用 Vulkan 加速，Apple Silicon 使用 Metal。
- **Vulkan 视觉模型。** 设备报告的可用显存达到 4 GiB（2B）或 10 GiB（9B）时，启动器可以尝试把全部模型层放到 GPU。低于该阈值时使用该模型的默认 GPU 层数。可通过 `BBM_LLM_NGL` 覆盖，实际加载层数请查看运行状态。
- **云端配置。** 在「模型中心」维护服务商配置，在「翻译工作台」按任务选择模型来源。当前云端配置也会同步到 `config.json`，供翻译命令行使用。

WebUI 默认使用端口 `8723`（`BBM_WEBUI_PORT`）。托管的本地模型服务优先使用 `8724`（`BBM_LLM_PORT`）。模型默认缓存于 `webui/.llm-cache/`，可用 `BBM_LLM_CACHE` 指定目录。

## 命令行

在项目根目录、启动器创建的 Python 环境中运行。翻译图书前可参考 [配置示例](config.example.json)，在 `config.json` 中配置服务商。

```bash
# 正式翻译前先试译几段
python make_book.py --book_name book.epub --language zh-hans --test --test_num 10

# 将带文字层的 PDF 转为 EPUB
python make_ebook.py --pdf book.pdf --ocr off --formats epub

# 使用正在运行的本地视觉模型试译 PDF 前五页
python make_ebook.py --pdf scan.pdf --doc-id my-scan --vlm --vlm-pages 1-5 --vlm-target zh-hans --formats epub
```

更多参数见 [命令行参考](docs/cmd.md)、[语言代码](docs/model_lang.md) 和 [提示词指南](docs/prompt.md)。运行 `python make_ebook.py --info` 可查看已安装的 PDF、OCR 和格式转换组件。

## 数据与隐私

迁移书库或保留运行记录时，可备份下列目录和文件。

| 默认位置 | 内容 |
| --- | --- |
| `test_books/` | 源书、译本、排版版本，以及隐藏的断点和术语表文件。 |
| `doc_library/` | 源 PDF、文档任务、逐页处理结果与成品。 |
| `webui/runs/`、`webui/schedule.json`、`webui/last_task.json` | 翻译历史、日志、定时队列与最近任务状态。 |
| `config.json`、`cloud_profiles.json`、`webui/local_model.json` | 云端与本地模型配置。前两个文件可能含有 API Key。 |

OCR 和托管的本地视觉模型在本机运行。使用云端翻译或启用远程 AI 校对时，所选文字会发给对应的服务商。WebUI 默认仅监听本机回环地址，且没有内置登录认证。允许其他设备访问时，请在外层配置访问控制。详见 [网络配置说明](docs/reliability/PHASE_1_NETWORK.md)。

## 开发

默认的 Vue 3 前端在 `webui/frontend-next/`，后端使用 FastAPI。参见 [WebUI API 概览](webui/README.md#主要-api)、[PDF 子系统设计](document_processing/DESIGN.md) 和 [文档接口约定](document_processing/CONTRACT.md)。

后端使用 `pytest`。在 `webui/frontend-next/` 下运行 `npm ci` 安装前端依赖，`npm test` 运行 Vitest，`npm run typecheck` 检查类型，`npm run build` 重新构建资源。部分集成测试需要外部翻译服务、OCR 引擎或 Calibre。

## 许可证与致谢

Mollibrary 使用 [MIT 许可证](LICENSE)，保留上游 [bilingual_book_maker](https://github.com/Yihong0618/bilingual_book_maker) 的原版权声明。项目使用 [llama.cpp](https://github.com/ggml-org/llama.cpp)、[EbookLib](https://github.com/aerkalov/ebooklib)、[PyMuPDF4LLM](https://github.com/pymupdf/pymupdf4llm)、[RapidOCR](https://github.com/RapidAI/RapidOCR) 和 [Calibre](https://calibre-ebook.com/)，并可选用 [Docling](https://github.com/DS4SD/docling) 和 [EPUBCheck](https://github.com/w3c/epubcheck)。部分 WebUI 设计借鉴了 [AstrBot](https://github.com/AstrBotDevs/AstrBot)。

请仅处理公有领域作品或你有权处理的内容。使用前请阅读 [免责声明](disclaimer.md)。
