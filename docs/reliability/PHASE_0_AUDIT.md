# Mollibrary 可靠性改造 Phase 0 全面审查报告

- **审查对象**：`C:/Users/19693/Desktop/Mollibrary-main`
- **审查日期**：2026-12-02
- **文档角色**：Phase 0 现状审计与阶段 1–4 改造基线（本文仅整理审查结果，未修改任何项目代码）
- **数据来源说明**：本报告所有源码定位、实测输出与环境探测数据均直接取材自 Phase 0 四个专项领域（网络代理、检查点续译、EPUB 结构、运行时）的审查记录；本报告整理阶段未额外运行测试或修改代码。

---

## ① 当前架构

### 1.1 网络与代理架构
- **监听边界**：WebUI 默认绑定 `127.0.0.1:8723`（`webui/server.py:63-64, 2740`；`bootstrap.py:422-423`），本地 `llama-server` 固定绑定 `127.0.0.1`（默认端口 `8724`，`webui/local_llm/manifest.py:60`；`webui/local_llm/runtime.py:163`），无 `0.0.0.0` 默认公网暴露风险。非回环监听或容器环境下，`webui/server.py:652-659` 的 `local_open_state()` 会自动关闭「本机打开所在文件夹」。
- **代理隔离核心**：`book_maker/utils.py:178-367` 已实现统一的 `safe_httpx_kwargs`、`is_loopback_api_base` 与 `_env_proxy_map`，对 `127.0.0.1`/`localhost`/`::1` 直接返回 `trust_env=False` 绕过代理，同时处理小写优先+大写回退的环境变量、`socks://` 归一化及裸 IPv6 归一化。
- **已接入与未接入链路**：
  - 核心翻译与管理链路（`ChatGPTAPI`、`Claude`、`XAIClient`、`webui/server.py` 模型校验与列表、`webui/local_llm/runtime.py` 的 `_LOCAL_OPENER`）均已绕过本机代理；`webui/server.py:1032-1036` 启动翻译子进程时会对回环 `api_base` 合并写入 `NO_PROXY`/`no_proxy`。
  - 边缘链路（`document_processing/proofread_llm.py`、`custom_api_translator.py`、`groq_translator.py`、`litellm_translator.py` 及 `book_maker/cli.py` 的 `--proxy` 处理）尚未统一接入代理安全策略。

### 1.2 分段翻译与检查点续译架构
- **检查点数据模型**：`EPUBBookLoader` 在内存中以裸列表 `self.p_to_save` 保存已译段落（`book_maker/loader/epub_loader.py:142, 869`），落盘为同目录 `.<stem>.temp.bin`（pickle 序列化）。列表元素存在三态：裸 `str`（未切段或 `batch_use_flag`，仅译文）、V1 `dict`（历史分段算法，`version=1`）与 V2 `dict`（含 `version`/`source_segments`/`translations`/`split_output`）。
- **断点回放与落盘机制**：
  - `epub_loader.py:218-227, 240-251, 272-290` 在 `index < p_to_save_len` 时按存档 `source_segments` 与 `translations` 直接回放，不对已保存段落重新调用 `split_long_text`。
  - 默认模式（`accumulated_num == 1`）每 20 段写一次 `.temp.bin`（`.bin.tmp` + `Path.replace()`，见 `epub_loader.py:864-872`），每 200 段写一次 `_bilingual_temp.epub`（`epub_loader.py:265-270, 802-860`）；空译文在入库前被拦抛 `ValueError` 并于异常分支触发落盘（`epub_loader.py:237-238, 787-793`）。
  - WebUI 在 `webui/server.py:516-550, 919-929, 2646-2677` 为正本 `_bilingual.*` 提供版本快照与运行中清缓存保护，但对 `.temp.bin` 与 `_bilingual_temp.epub` 无备份机制。

### 1.3 EPUB 解析、DOM 改写与成书架构
- **解析与回写**：`epub_loader.py:416-417, 573, 652, 819` 使用 `BeautifulSoup(..., "html.parser")` 解析 XHTML 并用 `soup.encode()` 回写；`__init__` 中对 `epub.EpubWriter._write_items` 与 `epub.EpubReader._check_deprecated` 实施进程级 monkey-patch（`epub_loader.py:102-124`）。
- **双语排版与切段重建**：`book_maker/loader/helper.py` 通过 `_make_wrapper`、`insert_trans`、`insert_segment_pairs` 与 `split_paragraph_html` 生成 `.bilingual-source` / `.bilingual-translation` 包裹层，并通过 `_ensure_bilingual_styling`（`epub_loader.py:517-547`）注入相对路径 CSS。主成书路径采用 `.epub.tmp` + `Path.replace()` 原子替换（`epub_loader.py:751-759`）。
- **当前整段回退触发条件清单**（由 EPUB 结构审查梳理）：
  1. `book_maker/loader/helper.py:228`：某 segment `strip()` 为空，或 `raw.startswith(seg, pos)` 失败（如含可见文本的 `<sup>` 仅在 `new_p` 被剔除；`<span> </span>` 未计入 `raw`；旧检查点 `source_segments` 与当前原文不一致）。
  2. `book_maker/loader/helper.py:232`：全部 segment 匹配后 `raw[pos:].strip()` 非空（如段尾残留 `<sup>1</sup>`）。
  3. `book_maker/loader/helper.py:271`：重建后 `out.get_text() != segments[i].strip()`。
  4. `book_maker/loader/epub_loader.py:250, 276`：`NavigableString`（`split_output=False`）或检查点 `source_segments` 与 `translations` 长度不等/为空时直接走 `insert_trans`。
- **外部校验工具与依赖环境现状**（由 EPUB 结构审查通过 Bash 实测）：
  - **EPUBCheck**：未安装（`which epubcheck` 无结果，用户目录与 Program Files 未见 `*epubcheck*` jar，`.venv` 无 `epubcheck` 模块）。
  - **Java**：已安装 `/c/Program Files/Java/jdk-17.0.1/bin/java`（`17.0.1` LTS），后续可直接运行官方 `epubcheck.jar`。
  - **Calibre**：已安装 `/c/Program Files/Calibre2/ebook-convert.exe`、`ebook-polish.exe`、`calibre-debug.exe`（calibre `9.13.0`）。
  - **Python（`.venv`）**：`lxml 5.2.1`、`bs4 4.12.3`、`ebooklib (0, 18, 1)`，具备零外部依赖实现内置 EPUB 结构校验器的条件。

### 1.4 运行时进程、后台任务与电源管理架构
WebUI 与本地推理相关的全部后台进程、线程与协程清单（由运行时审查完整盘点）：

| 类别 | 组件/任务 | 启动与管理位置 | 持久化与通信方式 |
| --- | --- | --- | --- |
| 独立常驻子进程 | `llama-server` | `bootstrap.py:406` -> `webui/local_llm/runtime.py:189-198`（Win: `CREATE_NO_WINDOW\|CREATE_NEW_PROCESS_GROUP`；POSIX: `start_new_session=True`） | PID 记入 `webui/.llm-cache/pid.json`，日志重定向到 `webui/.llm-cache/logs/llama-server.log`；`webui/server.py` 不管理其启停 |
| 托管长任务子进程 + 协程 | 翻译任务 `TASK`（`python -u make_book.py`） | `webui/server.py:1050`（Win 加 `CREATE_NEW_PROCESS_GROUP`），配套协程 `TASK._reader_task`（`:1060`）走默认线程池 `run_in_executor` 读 `stdout.readline` / `proc.wait`（`:1131,1136,1244`） | 密钥经 `webui/runs/task_config.json`（POSIX `0600`）传递；进度存 `.<stem>.temp.bin`、`webui/runs/runs.json` 与 `<run_id>/task.log` |
| 托管长任务子进程 + 协程 | 文档处理任务 `DOCTASK`（`python -u make_ebook.py`） | `document_processing/job_manager.py:400`（Win 加 `CREATE_NEW_PROCESS_GROUP`），配套协程 `DOCTASK._reader_task`（`:411`）走 `run_in_executor`（`:421,430,708`）；内部再调 `tesseract`（`ocr_engine.py:430`）与 `ebook-convert`（`calibre_adapter.py:458`） | 进度存 SQLite（`doc_library`）与 `jobs/<doc_id>/run.jsonl`；临时配置写 `webui/runs/doc_job_config.json` |
| 常驻 `asyncio` 循环 | 定时调度 `SCHEDULER._loop` | `webui/server.py:1443` 启动 `ScheduleManager.run()`（`:1345-1353`），每 15s `tick()` | 状态存 `webui/schedule.json`，通过 `attempted_window` 保证每日窗口最多启动一次 |
| 短生命周期线程池与子进程 | 模型检测、查询、导出、电源防休眠 | `webui/server.py:2197,2247,2352,2404,2703`、`document_processing/api.py`（`run_in_executor`）；`webui/server.py:428`（`ebook-convert --version`）、`:745`（`_open_folder`）、`:2516`（`outputs_export`）；`book_maker/keep_awake.py:70`（macOS `caffeinate`） | `book_maker/cli.py:702-703` 用 `with KeepAwake():` 包裹翻译主流程 |

---

## ② 实际问题及根因（按领域，带 `path:line`）

### 问题总览

| 领域 | High | Medium | Low | 小计 | 对应改造阶段 |
| --- | ---: | ---: | ---: | ---: | --- |
| 网络代理 | 1 | 1 | 2 | 4 | 阶段 1 |
| 检查点续译 | 4 | 3 | 0 | 7 | 阶段 2 |
| EPUB 结构 | 6 | 4 | 0 | 10 | 阶段 3 |
| 运行时 | 5 | 3 | 0 | 8 | 阶段 4 |
| **合计** | **16** | **11** | **2** | **29** | — |

> 说明：`_save_temp_book()` 切段重复递增 `index` 与过滤缺失问题在“检查点续译（CKP-02）”与“EPUB 结构（EPUB-05）”两份审查中均有独立证据，以下保留各自视角并做交叉标注；异常保存与空译文相关问题在“检查点续译（CKP-04/05）”与“运行时（RUN-05）”互为补充。

---

### 2.1 网络代理

#### [NET-01]（High）`document_processing` LLM 校对客户端未接入 `safe_httpx_kwargs`
- **位置**：`document_processing/proofread_llm.py:119-126`
- **现象与根因**：当 `proxy` 为空时代码直接调用 `OpenAI(api_key=api_key, base_url=api_base)`，未传入自定义 `http_client`，导致走 OpenAI SDK 默认的 `httpx.Client(trust_env=True)`。当 `backend == 'ollama'` 或 `api_base` 指向 `127.0.0.1`/`localhost` 且环境存在 `http_proxy=http://127.0.0.1:7890`（无 `NO_PROXY`）时，本机回环请求会被代理劫持；若环境变量含 `socks://` 或裸 IPv6 `no_proxy`，客户端在创建阶段即抛异常。

#### [NET-02]（Medium）`CustomAPI` 翻译器使用默认 `requests.post` 存在本机回环劫持风险
- **位置**：`book_maker/translator/custom_api_translator.py:27`
- **现象与根因**：直接调用 `requests.post(url=custom_api, data=post_data, timeout=10)`，而 `requests` 默认 `trust_env=True`。若 `custom_api` 指向本机回环地址且存在 `http_proxy`（无 `NO_PROXY`），请求会被代理劫持。

#### [NET-03]（Low）`GroqClient` 与 `liteLLM` 翻译器未接入 `safe_httpx_kwargs`
- **位置**：`book_maker/translator/groq_translator.py:24`；`book_maker/translator/litellm_translator.py:33,40`
- **现象与根因**：分别直接调用 `Groq(api_key=next(self.keys))` 与 `litellm.completion(...)`，均默认 `trust_env=True`。系统代理含 `socks://` 或 `no_proxy` 含裸 IPv6 时可能创建失败；`litellm` 配置本机模型时亦存在被 `http_proxy` 劫持的风险。

#### [NET-04]（Low）CLI `--proxy` 参数仅写小写环境变量，可能与父环境大写变量冲突
- **位置**：`book_maker/cli.py:511-514`
- **现象与根因**：处理 `--proxy` 时仅设置 `os.environ["http_proxy"] = PROXY` 与 `os.environ["https_proxy"] = PROXY`，未同步设置或清理大写的 `HTTP_PROXY`/`HTTPS_PROXY`。父环境已存在大写变量时，不同 HTTP 库对大小写环境变量的优先级差异会导致代理行为不一致。

---

### 2.2 检查点续译

#### [CKP-01]（High）检查点缺少原文 hash、segment 偏移、分段算法版本与任务配置指纹，纯下标回放存在静默错位与混装
- **位置**：`book_maker/loader/epub_loader.py:142-146, 217-260, 272-290`；`book_maker/loader/helper.py:123-147, 174, 220-234`；`book_maker/text_segmenter.py:350-352, 519-525`
- **现象与根因**：
  1. `self.p_to_save` 为无头部的裸 `list`，元素仅存裸 `str` 或 V1/V2 `dict`，缺少文件级 schema/header/checksum、原文 hash、章节/DOM 锚点、segment 在原文中的 `(start, end)` 偏移（`text_segmenter.py:350-352` 内部有 `_Unit.start/end` 但 `split_long_text` 仅返回 `list[str]`）以及任务配置指纹（`model`/`language`/`source_language`/`max_segment_chars`/`translation_profile`/`prompt_config`/`translate_tags`/`only_filelist`/`exclude_filelist`/`allow_navigable_strings`）。
  2. 仅更换 `max_segment_chars` 或 V1 升 V2 时，`index < p_to_save_len` 直接回放不重切，不会段内错配，但会静默混装前半旧档位与后半新档位（换语言/模型同样静默混装无警告）。
  3. `epub_loader.py:218-219` 仅凭列表下标 `self.p_to_save[index]` 取值而不核对当前段落文本；一旦 `--resume` 时变更过滤参数或原 EPUB 段落序列变化，纯文本段落走 `helper.py:142-144, 174` 会直接用检查点旧 `source_segments` 覆盖当前 `<p>` 原文并 `extract` 原 `<p>`（静默丢原文+错位译文）；含标签段走 `helper.py:125-134` 回退 `insert_trans` 后将错位旧译文静默贴到当前段后。

#### [CKP-02]（High）`_save_temp_book()` 多次保存对切段段落重复递增 `index` 且缺失章节与嵌套标签过滤（关联 [EPUB-05]）
- **位置**：`book_maker/loader/epub_loader.py:560-577, 802-862`；`book_maker/loader/helper.py:164-174`
- **现象与根因**：
  1. `_save_temp_book()` 首次读取 `self._cached_origin_book` 后，在 `:857` 执行 `item.content = soup.encode()` 原地修改缓存书内容。当某长段落经 `insert_segment_pairs`（`helper.py:164-174`）拆为 `K` 个 `div.bilingual-source > p` 后，下次触发 `_save_temp_book()`（如第 400 段或异常退出 `epub_loader.py:792`）在 `:833-843` 对每个已翻译且父节点不含 `bilingual-translation` 的 `<p>` 均执行 `index += 1`，导致单条 `p_to_save[i]` 使 `index` 多递增 `K - 1`，后续所有新段译文在 `_bilingual_temp.epub` 中向后错位甚至截断。
  2. `_save_temp_book()`（`epub_loader.py:817-823`）缺少主流程 `process_item`（`epub_loader.py:560-576`）的 `only_filelist`、`exclude_filelist` 与 `filter_nest_list` 过滤，启用章节过滤或存在嵌套标签时 `_bilingual_temp.epub` 从第一次保存起即与 `p_to_save` 错位。

#### [CKP-03]（High）`load_state()` 吞掉损坏 `.bin` 根因且不校验反序列化结构；WebUI 遇坏 `.bin` 静默不续译并覆写原检查点
- **位置**：`book_maker/loader/epub_loader.py:795-800`；`webui/server.py:203-215, 931-938`
- **现象与根因**：
  1. `load_state()` 用裸 `except Exception:` 捕获 `pickle.load` 所有异常，丢弃原始异常类型（不区分 `FileNotFoundError`/`EOFError`/`pickle.UnpicklingError`/`PermissionError`）仅抛 `Exception("can not load resume file")`，且不校验结果类型（若含非 `list` 对象要到 `make_bilingual_book:724` 或 `_insert_saved_translation` 才崩溃）。
  2. `webui/server.py:203-215` 的 `read_bin_count()` 捕获所有异常返回 `None`；`webui/server.py:931-932` 的 `resume = bin_path_for(book).exists() and read_bin_count(book)` 在 `.bin` 损坏时因 `None` 为 falsy 而静默置 `resume = False` 从头重译，并在第 20 段 `_save_progress()` 时直接覆写损坏的 `.bin`，用户无感知也无备份可退。

#### [CKP-04]（High）`.temp.bin` 与 `_bilingual_temp.epub` 均无备份机制，且缺 `fsync`、Windows 替换冲突无重试、temp epub 非原子直写、先报成功再落盘
- **位置**：`book_maker/loader/epub_loader.py:265-270, 780-793, 860, 864-872`；`webui/server.py:516-550, 926-929, 2658-2677`；`book_maker/loader/txt_loader.py:171-176`；`book_maker/loader/srt_loader.py:299-304`
- **现象与根因**：
  1. `_save_progress()`（`epub_loader.py:864-872`）使用 `.bin.tmp` + `Path.replace()` 但未调用 `f.flush()` 与 `os.fsync(f.fileno())`；Windows 下与 WebUI `read_bin_count`/`cache_inventory` 并发读 `.temp.bin` 时 `replace()` 无重试可能抛 `PermissionError`；无上一代 `.bak` 轮转备份。
  2. `_save_temp_book()`（`epub_loader.py:860`）直接 `epub.write_epub(f"{name}_bilingual_temp.epub", ...)` 原地覆写，中断即损坏临时书。
  3. `epub_loader.py:783-785, 790-792` 在执行 `_save_progress()` 前即打印 `"Progress saved..."`，落盘失败会误导用户。
  4. `webui/server.py:516-550` 仅快照正本 `_bilingual.*`，清缓存（`:926-929, 2658-2677`）直接 `unlink` 不留备份；正常完成后旧 `.temp.bin` 长期滞留书库目录（审查实查 `test_books/` 下存在 2MB 旧 `.temp.bin` 与已完成正本并存）。
  5. 非 EPUB loader（`txt_loader.py:171-176`、`srt_loader.py:299-304`）未做 `tmp + replace`，直接截断覆写。

#### [CKP-05]（Medium）失败与续译边界路径存在多子段未短路、上下文窗口丢失、合并段落未写进度及 `accumulated_num > 1` 无断点保护（关联 [RUN-05]）
- **位置**：`book_maker/loader/epub_loader.py:218-239, 292-330, 780-793`；`book_maker/translator/chatgptapi_translator.py:107, 290-342`；`book_maker/translator/claude_translator.py:52-70`
- **现象与根因**：
  1. `ChatGPTAPI` 单段 5 次重试失败后在 `consecutive_failures < 50` 时返回 `""`；若当前段拆成多子段，`epub_loader.py:236` 列表推导在首子段返回 `""` 后仍继续请求剩余子段，最后才于 `:237` 抛 `ValueError` 丢弃整段。
  2. `_process_combined_paragraph`（`epub_loader.py:292-330`，`single_translate + block_size > 0`）从未将新译文 `append` 到 `self.p_to_save`，且 `:297` 直接 `p.string = self.p_to_save[index]` 不兼容 V1/V2 `dict`。
  3. `accumulated_num > 1` 时 `epub_loader.py:782, 789` 跳过进度保存且 `translate_paragraphs_acc` 不维护 `p_to_save`。
  4. `context_flag=True` 时，`epub_loader.py:218-227` 断点回放未回填 `translate_model.context_list`/`context_translated_list`，续译第 N 段时上下文窗口为空。
  5. 异常退出（`epub_loader.py:786, 793`）直接 `sys.exit` 跳过 `pbar.close()`；`claude_translator.py:52-70` 缺少异常重试。

#### [CKP-06]（Medium）离线恢复脚本 `recover_progress.py` / `extract_progress.py` 不兼容当前双语容器布局与 V2 切段结构
- **位置**：`recover_progress.py:25-39, 77-96`；`extract_progress.py:58-89, 123-125`
- **现象与根因**：两脚本均直接 `soup.findAll(tags)` 遍历裸 `<p>` 并写出 `list[str]` 到 `.temp.bin`，完全未感知默认 `bilingual-source`/`bilingual-translation` wrapper 及 V2 切段拆出的多对 `<p>`；按脚本说明从当前 `_bilingual_temp.epub` 恢复会导致原文与译文混提、下标彻底错位。

#### [CKP-07]（Medium）现有 `resume` 单元测试仅覆盖同配置理想路径
- **位置**：`tests/test_epub_segments.py:313-394`；`tests/test_epub_bilingual_layout.py:359-409`
- **现象与根因**：`test_epub_segments.py` 仅 3 项 resume 测试（同 `max_segment_chars=12` 截断续译、完整回放未断言模型调用次数为 0、V1 同参数回放）；`test_epub_bilingual_layout.py` 仅测未切段短句。缺少换档位/配置指纹冲突、错位检测、坏 `.bin` 处理、第 N 段失败后落盘再续跑、切段跨 >200 段多次 `_save_temp_book`、含行内标签/`<sup>` 断点回放、原子替换失败与 `.bak` 回退等 7 类测试。

---

### 2.3 EPUB 结构

#### [EPUB-01]（High）克隆标签未剥离 `id`/`xml:id`/`name`，几乎所有双语与分段分支均产生重复 HTML ID
- **位置**：`book_maker/loader/helper.py:78, 142, 145, 239, 261`（`insert_trans`、`insert_segment_pairs`、`split_paragraph_html`）；关联 `document_processing/ebook_builder.py:321-323`
- **现象与根因**：所有分支均直接调用 `copy(p)` / `copy(tag)` 而不剥离唯一标识属性。审查实测：
  - `insert_trans` 双语/legacy 模式对 `<p id="p1">` 生成 2 份 `id="p1"`；
  - `insert_segment_pairs` 纯文本与含标签分支对 N 段生成 `2N` 份 `id="p1"`（`single_translate=True` 下为 N 份），且 `split_paragraph_html:261` 对跨切点行内标签（`<span id="x">`、`<a id="a1" name="n1" xml:id="xa1" href="#fn1">`）在每个跨越分段各克隆一次。
  - 端到端实测 `make_bilingual_book()` 输出 `ch1.xhtml` 重复 ID 达 `['p1','p2','p3','p4','s1']`。Mollibrary 自建 EPUB（`document_processing/ebook_builder.py:321-323`）为每个 `<p>` 赋予稳定 `pa-`/`px-` ID，翻译自建书必然全书撞 ID。

#### [EPUB-02]（High）`split_paragraph_html` 在段间/段首/段尾空白间隙静默丢弃无文本自包含标签，造成内链断链与媒体丢失
- **位置**：`book_maker/loader/helper.py:208-209, 247-248`（`split_paragraph_html`）
- **现象与根因**：无可见文本标签（`<a id="page10"></a>`、`<span epub:type="pagebreak" id="pg12"></span>`、`<br/>`、`<img/>`）被记为 `(offset, offset, child, ancestors, False)`，归属判定为 `elif not (a <= s < b or (s == total and b == total)): continue`。审查实测 5 类位置全部命中间隙而被静默丢弃：(1) 段间空白前（`First.<a id="a1"></a> Second.`）；(2) 段间空白间（`First. <a id="page10"></a> Second.`）；(3) `<br/>` 后带空格或换行；(4) 段首空白前；(5) 段尾空白前后。端到端实测中 `<a id="page10"></a>` 消失导致 `href="#page10"` 成为悬空断链，且 `:271` 的 `get_text()` 校验无法察觉。

#### [EPUB-03]（High）`split_paragraph_html` 追加无文本自包含标签未按 `anc` 同步祖先栈，导致错挂父节点与非法嵌套 `<a>`
- **位置**：`book_maker/loader/helper.py:249-270`（`split_paragraph_html`）
- **现象与根因**：`:268-270` 对 `is_text=False` 节点仅执行 `parent = stack[-1] if stack else out; parent.append(copy(node))`，完全忽略其真实祖先路径 `anc`。审查实测复现两类破坏：(1) 前驱行内标签已闭合但栈未回退时被吸入内部，生成非法的 `<a href="#fn1">Link<a id="after"></a></a>` 或 `<em>Hello<br/></em>world.`；(2) 段首行内标签内先出现自包含标签时因栈为空被弹出外部，如 `<em><img src="x.png"/>Second.</em>` 变为 `<img src="x.png"/><em>Second.</em>`。

#### [EPUB-04]（High）`split_paragraph_html` 被误插入 `class EPUBBookLoaderHelper` 定义中间，导致 3 个类方法成死代码
- **位置**：`book_maker/loader/helper.py:178-311`；`book_maker/loader/epub_loader.py:351, 355, 360, 362, 368`
- **现象与根因**：`helper.py:46` 定义 `class EPUBBookLoaderHelper`，但在 `:178-274` 于第 0 列定义了模块级 `_NON_TEXT_STRING_TYPES` 与 `split_paragraph_html`，打断了类体；后续 `:276-311` 保持 4 空格缩进的 `translate_with_backoff`、`deal_new`、`deal_old` 实际落在 `split_paragraph_html` 的 `return result` 之后成为不可达嵌套函数。审查实测 `hasattr(EPUBBookLoaderHelper, 'deal_new'/'deal_old'/'translate_with_backoff')` 均为 `False`，导致 `--accumulated_num > 1` 调用 `self.helper.deal_old/deal_new` 时必然抛 `AttributeError`。

#### [EPUB-05]（High）`_save_temp_book()` 对拆分段重复累加 `index` 且缺嵌套标签过滤（关联 [CKP-02]）
- **位置**：`book_maker/loader/epub_loader.py:802-860`（`_save_temp_book`）
- **现象与根因**：每 200 段触发 `_save_temp_book` 时遍历已原地改写的 `_cached_origin_book`，把拆分为 K 个的 `.bilingual-source > p` 各计一次 `index += 1`。审查实测 4 段书（首段拆 3 份）在两次保存后第 3、4 段完全漏译。另 `:820` 缺少主流程 `:576` 的 `filter_nest_list`。

#### [EPUB-06]（High）EPUB 写入与任务收尾路径缺少产后结构校验
- **位置**：`book_maker/loader/epub_loader.py:102-124, 477, 746, 751-759, 860`；`book_maker/cli.py:701-705`；`webui/server.py:1162-1172`（参考 `document_processing/quality_checker.py:356-376`）
- **现象与根因**：全链路均未校验输出 EPUB 的 XML/XHTML 良构性、文档内及跨文档唯一 `id`/`xml:id`、内部链接 `href="#id"` / `file.xhtml#id` 目标存在性，以及原文文本与媒体/锚点守恒。同仓 `document_processing/quality_checker.py` 的部分校验逻辑也未被 `book_maker` 复用。

#### [EPUB-07]（Medium）克隆 `<p>` 扩散段落级 `class`/`style` 且共享可变列表；`single_translate` 丢失行内结构
- **位置**：`book_maker/loader/helper.py:78-94, 124-174, 239`
- **现象与根因**：
  1. `copy(p)` 连带复制 `class`/`style`，导致配合 CSS `::first-letter` 的首字下沉类扩散至所有拆分段和译文段；且审查实测 bs4 4.12.3 中 `copy(p)["class"] is p["class"] == True`，修改一处会静默污染其他克隆。
  2. `single_translate=True` 分支（`helper.py:87-94, 150-151, 160-162, 174`）丢弃原 `p`/`source_p`，仅留纯文本译文，导致段内全部 `<a href>`、`<a id>`、`<sup>`、`<span class="drop-f">`、`<img/>` 丢失，同时 `:124-125` 仍无谓调用 `split_paragraph_html`。

#### [EPUB-08]（Medium）`html.parser` 小写化 SVG/MathML、非 `<p>` 标签生成非法 `<ul><div><li>`、全局 monkey-patch 污染进程
- **位置**：`book_maker/loader/epub_loader.py:123-124, 416-417, 573, 652, 819`；`book_maker/loader/helper.py:62-68, 95-103, 164-173`；`book_maker/cli.py:365-370, 627-628`；`webui/server.py:894-895, 1813`
- **现象与根因**：
  1. `bs(item.content, "html.parser")` 会把内嵌 SVG/MathML 驼峰标签与属性强制小写（如 `viewBox` -> `viewbox`，`<linearGradient/>` -> `<lineargradient></lineargradient>`），不符合 EPUB 3/SVG 规范。
  2. 自定义 `translate_tags` 包含 `li/td/th/dt/dd/span` 时，`helper.py` 仍一律以 `<div class="bilingual-source">` 包裹，审查实测生成非法的 `<ul><div class="bilingual-source"><li id="li1">...</li></div>...</ul>`。
  3. `epub_loader.py:123-124` 全局覆写 `epub.EpubWriter._write_items` 与 `epub.EpubReader._check_deprecated`，污染同进程内的 `document_processing.ebook_builder` 等模块。

#### [EPUB-09]（Medium）无可见文本的 `<sup>` 不触发回退且受间隙缺陷影响；EPUB 3 `epub:type="noteref"` 未受保护
- **位置**：`book_maker/loader/epub_loader.py:74, 208-215, 623`；`book_maker/loader/helper.py:194-209`
- **现象与根因**：`_extract_paragraph` 仅按标签名剥离 `exclude_translate_tags`（默认 `"sup"`）。当 `<sup>` 仅含图片或空锚点时 `_has_visible_text` 为 `False`，不会触发整段回退，进而暴露在 [EPUB-02]/[EPUB-03] 缺陷下；EPUB 3 中无 `<sup>` 包裹的 `<a id="r1" href="#fn1" epub:type="noteref">[1]</a>` 不会被排除，`"[1]"` 会被送译且跨切点时被拆成两个重复 ID 链接。

#### [EPUB-10]（Medium）EPUB 分段测试缺少结构安全断言覆盖
- **位置**：`tests/test_epub_segments.py:182-299`；`tests/test_text_segmenter.py:1-339`
- **现象与根因**：`test_text_segmenter.py` 仅测纯文本切段；`test_epub_segments.py` 的 `<br/>` 用例（`:290`）因无空格换行恰好避开了间隙丢弃缺陷。两者均未覆盖 ID 唯一性、内链完整性、空白间隙零宽标签、非法嵌套 `<a>`、lxml XML 良构性、脚注变体及 `accumulated_num > 1` / 多次 `_save_temp_book`。

---

### 2.4 运行时

#### [RUN-01]（High）Windows `_pid_alive()` 恒返回 `True` 且 `pid.json` 缺创建时间与端口绑定，导致升级强杀与 PID 复用误杀风险
- **位置**：`webui/local_llm/runtime.py:81-153, 199-205, 233-271`（`_pid_alive`、`_pid_cmdline`、`_is_ours`、`running_healthy`、`start`、`stop_managed`）
- **现象与根因**：
  1. `runtime.py:84-89` 运行 `tasklist /FI "PID eq %d" /FO CSV /NH` 按 UTF-8 解码并判断 `not line.upper().startswith('"INFO"')`。审查使用 `.venv/Scripts/python.exe` 实测：对不存在的 PID `999999`，中文 Windows 返回 GBK 文本 `'信息: 没有运行的任务匹配指定标准。'`（英文版 `INFO:` 也不带双引号），导致 `_pid_alive(999999)` 实际返回 `True`。
  2. 由此引发：`stop_managed()`（`:246-255`）每次空等 `6 × 0.5s = 3s` 后无条件升级 `taskkill /F /PID`（3s 内 PID 复用即误杀）；`_is_ours()`（`:127-136`）被迫无超时调用 PowerShell `Get-CimInstance`（`:106-110`）并返回 `'无法读取进程命令行'`，使 `running_healthy()`（`:145` 仅判断 `'其他程序' in why`）无法清理过期 `pid.json`。
  3. `pid.json`（`:199-205`）未记录进程 OS 创建时间与完整命令行/端口参数，`_is_ours()` 仅做 `server_path` 子串匹配（`:135`）且未校验 `started` 字段。

#### [RUN-02]（High）GPU 模式下 `llama-server` 强制 `--verbosity 4` 且日志无轮转（现场 1.52 GB），整文件 `read_text()` 存在 OOM 风险
- **位置**：`webui/local_llm/runtime.py:41-50, 167-168, 177-198, 280-282`（`_read_log`、`log_tail`、`build_args`、`start`、`verify_offload`）
- **现象与根因**：`build_args` 在非 CPU 模式强制附加 `'--verbosity', '4'`，`start()` 将 stdout/stderr 无上限持续追加写入 `webui/.llm-cache/logs/llama-server.log`。审查实测现场该文件已达 `1,520,086,101` 字节（约 1.52 GB），尾部充斥单次请求 prompt cache 与 sampler 调试日志。`_read_log()`/`log_tail()`/`verify_offload()` 直接整文件 `read_text()`，诊断或超时报错时极易 OOM 或长时间卡死。

#### [RUN-03]（High）`llama-server` 在 Windows 未脱离父级 Job Object 易被连带杀掉，且 WebUI 从不探测其真实健康状态
- **位置**：`webui/local_llm/runtime.py:185-198`；`bootstrap.py:398-416, 446-455`；`webui/server.py:557-598`
- **现象与根因**：
  1. Windows 下 `runtime.py:186-192` 仅设 `CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP`，未尝试 `CREATE_BREAKAWAY_FROM_JOB`/`DETACHED_PROCESS`；`bootstrap.py:449-451` 经 `subprocess.call` 维持父进程存活。当启动器运行于带 `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` 的 Job Object（IDE/终端/Agent 执行器）中时，关联进程中断会连带杀死继承同一 Job 的 `llama-server`。
  2. `webui/server.py:557-577`（`local_model_state`）仅静态读取启动时注入的 `BBM_ACTIVE_LOCAL_MODEL` 或 `webui/local_model.json`，从未向 `llama-server` 做真实 `/health` 探测，崩溃或 `--stop-local` 后仍持续误报 `available=True, active=True` 直至翻译 5 次重试全败。

#### [RUN-04]（High）WebUI 关闭遗漏停止 `DOCTASK`、`make_ebook.py` 缺 Windows `SIGBREAK`、`doc_job_config.json` 未清理、`recover()` 状态写回错误
- **位置**：`webui/server.py:1448-1455`；`document_processing/job_manager.py:324-325, 610-661, 689-719, 751-789`；`make_ebook.py:1-4`；`document_processing/pipeline.py:1509-1515`
- **现象与根因**：
  1. `webui/server.py:1448-1455`（`_shutdown`）仅停 `SCHEDULER._loop` 和 `TASK`，未调 `DOCTASK.stop()` 及等待 `_reader_task`，优雅关闭时 `make_ebook.py` 沦为孤儿且 SQLite 残留 `running`/`building`。
  2. `job_manager.py:700-701` 在 Windows 发 `CTRL_BREAK_EVENT`，但 `make_ebook.py:1-4` 与 `pipeline.py:1510-1511` 仅注册 `SIGINT` 未注册 `SIGBREAK`（对比 `make_book.py:6-7`），导致点停止直接强杀子进程、跳过优雅收尾与事务回滚。
  3. `job_manager.py:324-325, 610-661` 写入可能含校对 API 密钥的 `webui/runs/doc_job_config.json`，但 `_finish()` 从未清理该临时文件。
  4. `job_manager.py:753-755, 781-789`（`recover`）清理孤儿任务时将旧 `job.get('state')`（`'running'`）原样传回 `storage.finish_job()`，导致已结束记录仍保持 `state='running'`。

#### [RUN-05]（High）`epub_loader` 异常保存前先 `print` 有断管丢进度风险；服务崩溃时 `ChatGPTAPI` 返回空串致 TXT/SRT/合批静默持久化空译文（关联 [CKP-04/05]）
- **位置**：`book_maker/loader/epub_loader.py:235-238, 780-793`；`book_maker/translator/chatgptapi_translator.py:106-107, 290-342`；`book_maker/loader/txt_loader.py:103-107`；`book_maker/loader/srt_loader.py:222-262`
- **现象与根因**：
  1. `epub_loader.py:780-793` 在 `except KeyboardInterrupt` 与 `except Exception` 中先执行 `print(...)` 再执行 `_save_progress()`/`_save_temp_book()`；若父进程 `webui/server.py` 崩溃使 stdout 管道关闭，`print()` 会抛 `BrokenPipeError`/`OSError`，导致进度根本来不及保存。
  2. `chatgptapi_translator.py:290-342` 在 5 次重试全败后仍无效 `sleep(32)`（总计 62s）并返回 `""`（直到 `consecutive_failures >= 50`，`:107, 326`）。EPUB 多段列表推导（`:236`）将 62s 放大 N 倍后才判空；而 `txt_loader.py:103-107`、`srt_loader.py:222-262` 及 EPUB `accumulated_num > 1` 不判空，最多静默将 49 批空译文写入检查点。

#### [RUN-06]（Medium）`keep_awake.py` 在 Windows 违规设 `ES_DISPLAY_REQUIRED`、Linux 缺失抑制器、macOS 缺 `-w <pid>`
- **位置**：`book_maker/keep_awake.py:26-92`（`KeepAwake.start`、`KeepAwake.stop`）
- **现象与根因**：
  1. Windows `keep_awake.py:57-59` 调用 `SetThreadExecutionState(_ES_CONTINUOUS | _ES_SYSTEM_REQUIRED | _ES_DISPLAY_REQUIRED)` 强制屏幕常亮，违背阶段 4 仅防系统休眠允许息屏的要求；`stop()`（`:87`）新建未设 `argtypes`/`restype` 的 `ctypes.WinDLL('kernel32')`，审查实测在 64 位 Python 下按 `c_int` 返回 `-2147483648`（32 位/严格类型下有溢出隐患）。
  2. Linux（`:12, 48-77`）为空操作，未实现 `systemd-inhibit` / `org.freedesktop.login1.Manager.Inhibit('sleep', ...)`。
  3. macOS（`:70-74`）使用 `['caffeinate', '-dims']`，既含阻止息屏的 `-d`，又缺 `-w <pid>`，进程被 `SIGKILL` 强杀时 `atexit` 不执行，`caffeinate` 将永久孤儿驻留。

#### [RUN-07]（Medium）`llama-server` 启动存在端口 TOCTOU、`wait_health` 不检早退死等 180s、加载期中断留孤儿
- **位置**：`webui/local_llm/runtime.py:56-75, 172-206, 222-230`；`webui/local_llm/__init__.py:87-118, 176-207`
- **现象与根因**：
  1. `pick_port()`（`runtime.py:56-75`）释放探测 socket 后再由 `start()` 启动服务，存在 TOCTOU 端口抢占窗口。
  2. `_start_and_verify()`（`__init__.py:181-187`）丢弃了 `runtime.start()` 返回的 `proc` 对象，`wait_health()`（`runtime.py:222-230`）只轮询 HTTP 直到 `HEALTH_TIMEOUT_S=180s` 而不检查 `proc.poll()`，进程启动即崩溃时用户需盲等 3 分钟。
  3. `__init__.py:186-205` 仅捕获 `ServerError` 调用 `stop_managed()`，未捕获 `KeyboardInterrupt`/`BaseException`，加载模型时按 Ctrl+C 遗留孤儿。此外 `reuse()`（`__init__.py:89`）未尊重 `BBM_LLM_PORT` 环境变量。

#### [RUN-08]（Medium）`outputs_export` 同步阻塞事件循环最长 120s，`TaskManager` 缺启动清扫且退出不清空 `pid`，`_reader` 异常有管道死锁隐患
- **位置**：`webui/server.py:1123-1185, 1439-1455, 2488-2517`；`document_processing/job_manager.py:414-434`
- **现象与根因**：
  1. `webui/server.py:2488-2517`（`outputs_export`）在 `async def` 路由中直接同步执行 `subprocess.run(..., timeout=120)`，阻塞整个 FastAPI/uvicorn 事件循环（冻结 SSE、状态查询、停止与定时调度）最长 2 分钟。
  2. `webui/server.py:1439-1444` 缺少启动清扫，服务崩溃后 `webui/runs/runs.json` 永久停在 `status='running'`，含明文 `api_key` 的 `webui/runs/task_config.json`（`:852, 883-886`）不会清理。
  3. `TaskManager._reader()`（`:1136-1185`）回收子进程后未将 `self.pid`/`self.proc` 归 `None`，`/api/task/status` 持续暴露已退出 PID；`TaskManager._reader()`（`:1129-1136`）与 `DocumentJobManager._reader()`（`job_manager.py:419-433`）异常进入 `finally` 后直接 `proc.wait()` 而不排空/关闭 stdout 管道，管道满时可能死锁。

---

## ③ 涉及的文件和函数

| 文件路径 | 行号范围 | 涉及类/函数/区域 | 关联问题 | 对应阶段 |
| --- | --- | --- | --- | --- |
| `document_processing/proofread_llm.py` | 119-126 | LLM 校对 OpenAI 客户端创建 | NET-01 | 阶段 1 |
| `book_maker/translator/custom_api_translator.py` | 27 | `CustomAPI` HTTP 请求（`requests.post`） | NET-02 | 阶段 1 |
| `book_maker/translator/groq_translator.py` | 24 | `GroqClient` 初始化 | NET-03 | 阶段 1 |
| `book_maker/translator/litellm_translator.py` | 33, 40 | `liteLLM` 翻译调用（`litellm.completion`） | NET-03 | 阶段 1 |
| `book_maker/cli.py` | 365-370, 511-514, 627-628, 701-705 | `--proxy` 环境变量设置、`translate_tags` 解析、成书入口 | NET-04, EPUB-06, EPUB-08 | 阶段 1, 3 |
| `book_maker/loader/epub_loader.py` | 74, 102-124, 142-146, 208-330, 351-368, 416-417, 477, 560-577, 623, 652, 746-872 | `_write_items_patch`、`_extract_paragraph`、`_process_paragraph`、`_process_combined_paragraph`、`translate_paragraphs_acc`、`process_item`、`make_bilingual_book`、`retranslate_book`、`load_state`、`_save_temp_book`、`_save_progress` | CKP-01~05, EPUB-04~06, EPUB-08~09, RUN-05 | 阶段 2, 3, 4 |
| `book_maker/loader/helper.py` | 46, 62-103, 123-174, 178-311 | `_make_wrapper`、`insert_trans`、`insert_segment_pairs`、`split_paragraph_html`、`EPUBBookLoaderHelper`（`translate_with_backoff`/`deal_new`/`deal_old`） | CKP-01, CKP-02, EPUB-01~04, EPUB-07~09 | 阶段 2, 3 |
| `book_maker/text_segmenter.py` | 350-352, 519-525 | `_Unit`、`split_long_text`（输出偏移信息） | CKP-01 | 阶段 2 |
| `book_maker/loader/txt_loader.py` | 103-107, 171-176 | TXT 翻译空译文处理与进度保存 | CKP-04, RUN-05 | 阶段 2, 4 |
| `book_maker/loader/srt_loader.py` | 222-262, 299-304 | SRT 翻译空译文处理与进度保存 | CKP-04, RUN-05 | 阶段 2, 4 |
| `book_maker/translator/chatgptapi_translator.py` | 106-107, 290-342 | `ChatGPTAPI.translate()` 重试、退避与空串熔断 | CKP-05, RUN-05 | 阶段 2, 4 |
| `book_maker/translator/claude_translator.py` | 52-70 | `Claude.translate()` 异常重试缺失 | CKP-05 | 阶段 2 |
| `recover_progress.py` / `extract_progress.py` | 25-39, 77-96 / 58-89, 123-125 | 离线进度提取/恢复脚本 | CKP-06 | 阶段 2 |
| `book_maker/epub_validator.py`（拟新增） | — | 产后 EPUB 结构校验器（XML/ID/内链/文本与媒体守恒） | EPUB-06 | 阶段 3 |
| `webui/local_llm/runtime.py` | 41-50, 56-75, 81-153, 167-206, 222-271, 280-282 | `_read_log`、`log_tail`、`pick_port`、`_pid_alive`、`_pid_cmdline`、`_is_ours`、`running_healthy`、`build_args`、`start`、`wait_health`、`stop_managed`、`verify_offload` | RUN-01, RUN-02, RUN-03, RUN-07 | 阶段 4 |
| `webui/local_llm/__init__.py` | 87-118, 176-207 | `reuse`、`_start_and_verify` | RUN-07 | 阶段 4 |
| `bootstrap.py` | 398-416, 446-455 | `run_local_stage`、`launch` | RUN-03 | 阶段 4 |
| `webui/server.py` | 203-215, 516-598, 852, 883-895, 926-938, 1123-1185, 1439-1455, 1813, 2488-2517, 2658-2677 | `read_bin_count`、`snapshot_version`、`local_model_state`、`resolve_model_profile`、`TaskManager._reader`、`_startup`、`_shutdown`、`outputs_export`、缓存清理 | CKP-03, CKP-04, EPUB-06, EPUB-08, RUN-03, RUN-04, RUN-08 | 阶段 2, 3, 4 |
| `document_processing/job_manager.py` | 324-325, 414-434, 610-661, 689-719, 751-789 | `DocumentJobManager._reader`、`_finish`、`stop`、`recover`、`_unfinished_job` | RUN-04, RUN-08 | 阶段 4 |
| `make_ebook.py` / `document_processing/pipeline.py` | 1-4 / 1509-1515 | Windows `SIGBREAK` 优雅中断信号处理 | RUN-04 | 阶段 4 |
| `book_maker/keep_awake.py` | 26-92 | `KeepAwake.start`、`KeepAwake.stop` | RUN-06 | 阶段 4 |
| `tests/test_epub_segments.py`、`tests/test_epub_bilingual_layout.py`、`tests/test_text_segmenter.py` | 全文 | 既有测试与新增回归测试矩阵 | CKP-07, EPUB-10 | 阶段 2, 3, 4 |

---

## ④ 修复方案（对应阶段 1–4）

### 阶段 1：网络代理加固与远程访问规范
1. **接入 `safe_httpx_kwargs`（P0）**：
   - `document_processing/proofread_llm.py:119-126`：复用 `book_maker.utils.safe_httpx_kwargs(timeout=120.0, api_base=api_base)` 构造 `httpx.Client`；若显式传入 `proxy`，仅对非回环 `api_base` 挂载并设置 `trust_env=False`（解决 NET-01）。
2. **修复 `CustomAPI` 与边缘翻译器代理隔离（P1）**：
   - `book_maker/translator/custom_api_translator.py:27`：当 `is_loopback_api_base(custom_api)` 为真时显式传入 `proxies={"http": None, "https": None}` 或使用 `trust_env=False` 的 `requests.Session`（解决 NET-02）。
   - `book_maker/translator/groq_translator.py:24`：注入基于 `safe_httpx_kwargs` 的 `http_client`；`book_maker/translator/litellm_translator.py:33,40`：若保留该翻译器，指向本机端点时确保 `NO_PROXY` 包含回环地址（解决 NET-03）。
3. **统一 `--proxy` 环境变量大小写（P2）**：
   - `book_maker/cli.py:511-514`：同步写入 `HTTP_PROXY`/`HTTPS_PROXY` 与 `http_proxy`/`https_proxy`（解决 NET-04）。
4. **Tailscale 远程访问运维规范（文档项，不引入强依赖）**：
   - Linux 服务器通过 `BBM_WEBUI_HOST=<tailscale-ip>`（避免 `0.0.0.0` 暴露公网网卡）或 `tailscale serve` 反代 `127.0.0.1:8723` 访问 WebUI，`llama-server` 保持 `127.0.0.1:8724` 不变；在运维文档中明确注明 WebUI 无内建鉴权、依赖 Tailscale 私有网络与 ACL 保护。

### 阶段 2：检查点结构升级、原子持久化与续译可靠性
1. **P0 止血**：
   - 修复 `epub_loader.py:_save_temp_book()`（`:802-862`）：复用与 `process_item` 一致的 `only_filelist`/`exclude_filelist`/`filter_nest_list` 过滤逻辑；禁止原地复用已插入切段 DOM 的缓存 `item.content`（改为基于干净原文副本重建，或标注原段索引避免切段重复递增 `index`），并将写出改为 `.epub.tmp` + `replace()` 原子写（解决 CKP-02/EPUB-05、CKP-04 部分）。
   - 修复 `load_state()`（`epub_loader.py:795-800`）与 WebUI 检查点判定（`webui/server.py:203-215, 931-938`）：校验反序列化数据结构与条目 schema、区分缺失与损坏并保留原异常链（优先尝试 `.bak` 恢复）；WebUI 明确区分“无 `.bin`”与“`.bin` 损坏”，损坏时阻断静默覆写并提示恢复或清理（解决 CKP-03）。
2. **P1 检查点结构升级**：
   - 为 `.temp.bin` 引入带文件头的容器结构（向后兼容旧版裸 `list[str | V1/V2 dict]` 读取），包含 `schema_version`、EPUB 摘要、`config_fingerprint`（`model`/`language`/`source_language`/`max_segment_chars`/`segmenter_version`/`translate_tags`/`only_filelist`/`exclude_filelist` 等）；每条记录增加 `source_hash`、`item_file` 与 `segment_spans`（从 `text_segmenter.py` 暴露偏移）。
   - `--resume` 时对比配置指纹给出明确告警/策略选择；按 `source_hash` 校验段落对位，失配时拒绝静默覆盖原文，转为重译或显式报错（解决 CKP-01）。
3. **P1 持久性与备份**：
   - `_save_progress()`（`epub_loader.py:864-872`）补齐 `f.flush()` + `os.fsync(f.fileno())`、Windows `replace()` 短暂退避重试及单代 `.temp.bin.bak` 轮转备份；调整 `"Progress saved"` 日志至落盘成功后输出并在落盘异常时告警；同步为 `txt_loader.py:171-176`、`srt_loader.py:299-304` 补齐原子替换（解决 CKP-04）。
4. **P2 边界路径与离线脚本**：
   - 将 `epub_loader.py:236` 列表推导改为循环，首子段空译文即短路抛出；续译回放时按 `context_paragraph_limit` 回填上下文窗口；`finally` 中关闭 `pbar`；修补 `_process_combined_paragraph` 的 `p_to_save` 写入与 V1/V2 dict 兼容（解决 CKP-05）。
   - 更新或废弃 `recover_progress.py` 与 `extract_progress.py`，使其适配双语容器与 V2 切段或明确标注仅适用旧布局，转由核心 `.bak` 机制承担恢复（解决 CKP-06）。

### 阶段 3：EPUB DOM/XHTML 结构安全与产后校验
1. **第 1 步（止血崩溃）**：
   - 将 `book_maker/loader/helper.py:178-274` 的 `_NON_TEXT_STRING_TYPES` 与 `split_paragraph_html` 移出 `class EPUBBookLoaderHelper` 定义体，使 `translate_with_backoff`、`deal_new`、`deal_old` 恢复为类方法（解决 EPUB-04）。
2. **第 2 步（核心 DOM 安全）**：
   - 在 `helper.py` 封装 `_clone_tag(tag, *, keep_id: bool, strip_dropcap_class: bool = False)` 并深拷贝多值 `list` 属性：`<p>` 的 `id`/`xml:id` 仅保留在首段源文（或 `single_translate` 首段译文），译文段与后续分段一律剥离；跨切点行内标签仅首次出现保留 `id`/`xml:id`/`name`；对译文 `<p>` 及后续拆分段妥善处理首字下沉类/内联样式；`single_translate=True` 跳过无谓的 `split_paragraph_html`（解决 EPUB-01、EPUB-07）。
   - 抽取 `is_text=True`/`False` 公共的 `stack`/`cur_path` 按 `anc` 同步逻辑，杜绝 `<a>` 嵌 `<a>` 与 `<img/>` 脱出 `<em>`（解决 EPUB-03）。
   - 重写零宽自包含标签归属区间覆盖全轴（`s < spans[0][1]` 归首段，`spans[k-1][1] <= s < spans[k][1]` 归对应段，`s >= spans[-1][0]` 归末段），确保零丢弃（解决 EPUB-02）。
   - 在上述修复基础上评估对 `epub:type="noteref"` 与无可见文本 `<sup>` 的保护策略（解决 EPUB-09）。
3. **第 3 步（临时书对齐与 XHTML 健壮性）**：
   - 联动阶段 2 完成 `_save_temp_book` 修复（解决 EPUB-05）。
   - 对非块级自由容器的父元素（`ul/ol/tr/dl` 等）避免套外层 `<div>`；含 SVG/MathML 的 XHTML 优先使用 `lxml-xml` 解析并回退 `html.parser`；将 `EpubWriter`/`EpubReader` 进程级 monkey-patch 收敛为局部子类或上下文（解决 EPUB-08）。
4. **第 4 步（内置产后结构校验器）**：
   - 基于 `.venv` 已有的 `lxml 5.2.1` 与标准库 `zipfile` 新增轻量 `book_maker/epub_validator.py`，校验每个 XHTML 的 XML 良构性、唯一 `id`/`xml:id`、文档内及跨文件 `href="#..."` 锚点目标存在性、原文纯文本与媒体/锚点数量守恒；接入 `make_bilingual_book` 替换成书前（`epub_loader.py:757` 前）执行校验与告警/阻断（解决 EPUB-06）。

### 阶段 4：运行时生命周期、进程隔离与电源管理
1. **P0 防误杀、防日志 OOM 与 `DOCTASK` 优雅收尾**：
   - `webui/local_llm/runtime.py`：Windows 下 `_pid_alive`/`_pid_cmdline`/`_is_ours` 改用 `ctypes` `OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION)` + `GetExitCodeProcess` / `QueryFullProcessImageNameW` / `GetProcessTimes`（或正确解析 CSV 并加超时）；`pid.json` 记录进程创建时间戳与 `--port`/`argv[0]`；`stop_managed()` 升级强杀前复验进程身份与创建时间，所有外部命令补充 `timeout`（解决 RUN-01）。
   - `webui/local_llm/runtime.py`：降低 GPU 模式运行期 `--verbosity`（确认保留 `device`/`offloaded` 检测行）或引入日志轮转/截断；改造 `log_tail()` 为从文件尾 `seek` 读取最后若干 KB、`verify_offload()` 仅扫描启动前若干 KB，禁止整文件 `read_text()`（解决 RUN-02）。
   - `webui/server.py:_shutdown()` 补齐 `await DOCTASK.stop()` 与等待 `_reader_task`；`make_ebook.py` / `document_processing/pipeline.py` 注册 Windows `SIGBREAK` 处理对齐 `SIGINT`；`DOCTASK._finish()` 删除 `doc_job_config.json`；`DOCTASK.recover()` 将 reconciled 的 `stopped`/`failed` 状态传给 `storage.finish_job()`（解决 RUN-04）。
2. **P1 电源管理、进程隔离、真实健康探测与服务健壮性**：
   - `book_maker/keep_awake.py`：Windows 改为仅设 `_ES_CONTINUOUS | _ES_SYSTEM_REQUIRED` 并复用已声明 `DWORD` `argtypes`/`restype` 的 helper；Linux 新增 `systemd-inhibit` / logind D-Bus sleep inhibitor；macOS 改为 `caffeinate -is -w <pid>`（解决 RUN-06）。
   - `webui/local_llm/runtime.py` & `webui/server.py`：Windows 启动 `llama-server` 优先尝试 `CREATE_BREAKAWAY_FROM_JOB`（无权限时平滑回退）；`local_model_state()` 或翻译启动前对本地端点做短超时无代理 `/health` 探测（解决 RUN-03）。
   - `webui/local_llm/__init__.py` & `runtime.py`：将 `Popen` 传入 `wait_health()` 每次轮询查 `proc.poll()` 消除 180s 盲等；`_start_and_verify()` 捕获 `BaseException`/`KeyboardInterrupt` 兜底 `stop_managed()`；端口绑定失败重试换端口；`reuse()` 尊重 `BBM_LLM_PORT`（解决 RUN-07）。
   - `book_maker/loader/epub_loader.py`、`txt_loader.py`、`srt_loader.py`、`chatgptapi_translator.py`：异常分支先 `_save_progress()` 再受保护地 `print()`（忽略 `BrokenPipeError`）；`ChatGPTAPI.translate()` 末次失败去掉多余 32s sleep 并对连接拒绝/空译文快速失败；EPUB 分段循环逐段判空立即中止，TXT/SRT 同步拒绝写入空译文（解决 RUN-05）。
   - `webui/server.py` & `document_processing/job_manager.py`：`outputs_export` 迁入 `run_in_executor` 或 `asyncio.create_subprocess_exec`；`server` 启动时清扫 `runs.json` 残留 `running` 条目与遗留 `task_config.json`；`TaskManager._reader()` 结束清空 `self.pid`/`self.proc`；两处 `_reader()` 异常退出先排空/关闭管道或终止子进程后再 `wait()`（解决 RUN-08）。

---

## ⑤ 潜在兼容性风险

1. **旧版 `.temp.bin` 检查点兼容（阶段 2）**：现有书库目录（如审查发现的 `test_books/`）中存有旧版裸 `list[str | V1/V2 dict]` 检查点文件。引入带文件头的新格式时，读取端必须完整支持旧裸列表平滑反序列化与升级，不得把合法旧检查点误判为损坏；配置指纹不匹配时建议先给出明确告警与策略选项而非直接删除旧进度。
2. **自定义 `translate_tags` 与非 `<p>` 排版变更（阶段 3）**：对 `ul/ol/tr/dl` 子项改为避免外层 `<div>` 包裹后，依赖旧 `.bilingual-source > li` CSS 选择器的自定义样式可能需要同步调整；剥离译文 `<p>` 上的首字下沉类时需避免误删合法语义排版类（如对齐、缩进类）。
3. **`single_translate=True` 行为界定（阶段 3）**：单译文模式丢弃原文 `<p>` 后，段内行内链接/锚点的处理需在保留段级唯一锚点与明确剥离语义之间约定清晰行为，防止下游脚本或阅读器目录跳转失效。
4. **XHTML 解析器切换差异（阶段 3）**：对含 SVG/MathML 的文档优先使用 `lxml-xml` 解析时，部分制作不规范、存在非良构 HTML 片段的野生 EPUB 可能解析失败，必须保留向 `html.parser` 的安全回退路径。
5. **移除 `EpubWriter` 全局 monkey-patch（阶段 3）**：改为局部子类化 `EpubWriter` 时，需确保所有写入入口（`make_bilingual_book`、`retranslate_book`、`_save_temp_book`、`accumulated_num > 1`）均使用同一子类，避免部分路径退回 ebooklib 原生 `_write_items` 行为差异。
6. **离线恢复脚本弃用或变更（阶段 2）**：`recover_progress.py` 与 `extract_progress.py` 若废弃或改写，需在脚本头部与文档中明示适用范围，避免用户沿用旧操作破坏双语容器布局进度。
7. **Windows 权限与跨平台差异（阶段 4）**：
   - `CREATE_BREAKAWAY_FROM_JOB` 在部分受限 Job Object（未授予 `JOB_OBJECT_LIMIT_BREAKAWAY_OK`）中会返回 `Access Denied`，必须捕获异常并平滑回退到原 `creationflags`；
   - Linux 下非 systemd/容器环境可能无 `logind` D-Bus 或 `systemd-inhibit`，电源抑制需静默降级而非阻断翻译；
   - `pid.json` 增加字段后，需兼容读取旧版不含进程创建时间的 `pid.json`。
8. **代理与远程访问安全边界（阶段 1）**：
   - 同步设置大小写 `HTTP_PROXY`/`HTTPS_PROXY` 会覆盖子进程内父环境原有大写变量，符合显式 `--proxy` 预期，但需注意本机回环地址仍由 `NO_PROXY`/`safe_httpx_kwargs` 豁免；
   - WebUI 无内建认证机制，放开至非 `127.0.0.1` 地址时若未限制在 Tailscale 私有网络与 ACL 内，将直接暴露配置与本地文件操作接口。

---

## ⑥ 测试计划

### 6.1 现有基线（引用 Phase 0 审查实测记录；本报告编写阶段未重复运行）
- **EPUB 分段与排版测试**（EPUB 结构审查记录）：运行 `.venv/Scripts/python.exe -m pytest tests/test_epub_segments.py tests/test_text_segmenter.py tests/test_epub_bilingual_layout.py -v` -> `56 passed in 1.05s`（其中 `tests/test_epub_segments.py` 单独实跑为 `16 passed, 33 warnings in 0.62s`）。
- **运行时单项实测**（运行时审查记录）：已通过 `.venv/Scripts/python.exe` 验证 `runtime._pid_alive(999999) == True`、`llama-server.log` 大小 1.52 GB、`KeepAwake.stop()` 返回 `-2147483648`。

### 6.2 各阶段新增与回归测试矩阵

| 阶段 | 测试类型 | 核心用例与断言 |
| --- | --- | --- |
| **阶段 1（网络代理）** | 离线单元测试 | 1) 设置 `http_proxy=http://127.0.0.1:7890`（无 `NO_PROXY`）+ `socks://` / 裸 IPv6 `no_proxy`：`proofread_llm.py`（Ollama/本机 `api_base`）、`custom_api_translator.py`（回环地址）、`groq_translator.py` 构造不崩溃且不走代理；<br>2) `proofread_llm.py` 显式传 `proxy` 时非回环走代理、回环不走代理；<br>3) `cli.py --proxy` 同时写入大小写 `HTTP_PROXY`/`HTTPS_PROXY`/`http_proxy`/`https_proxy`。 |
| **阶段 2（检查点续译）** | 离线确定性单元测试 | 覆盖审查指出的 7 类缺失场景：<br>1) `--resume` 更换分段档位（如 `12 -> 320` 或 `0`）与配置指纹冲突告警/策略；<br>2) 原文或过滤参数（`translate_tags`/`only_filelist`/`exclude_filelist`）变更时的 `source_hash` 错位拦截（禁止覆写原文）；<br>3) 损坏/截断/空/非 `list` `.temp.bin` 下 `load_state()` 保留根因、自动尝试 `.bak` 回退，以及 WebUI `read_bin_count` 不静默覆写；<br>4) 第 N 段失败（空串/异常）落盘 `.temp.bin` + `_bilingual_temp.epub` 后再 `--resume` 跑通且前 N-1 段模型调用为 0；<br>5) 含切段段落跨越 >400 段多次 `_save_temp_book()` 对齐测试；<br>6) 含行内标签与 `<sup>` 段落经旧裸 list / V1 / V2 检查点回放；<br>7) `_save_progress` 原子替换失败保留原文件与 `.bak` 回退；补充 `context_flag=True` 续译上下文回填与多子段首段空译文短路测试。 |
| **阶段 3（EPUB 结构）** | 结构安全单元测试 + 外部工具冒烟 | 1) `EPUBBookLoaderHelper` 具备 `translate_with_backoff`/`deal_new`/`deal_old` 且 `accumulated_num > 1` 路径不抛 `AttributeError`；<br>2) `<p id>` 与跨切点 `<span id>`/`<a id name xml:id>` 的全文档 ID 唯一性断言，以及 `copy(p)["class"]` 不共享可变列表；<br>3) 5 类空白间隙位置下的 `<a id>`、`pagebreak`、`<br/>`（后带空格/换行）、`<img/>` 零丢失及 `href="#..."` 目标全部存在；<br>4) 祖先栈同步测试：不产生 `<a>` 嵌 `<a>` 与 `<img/>` 脱出 `<em>`；<br>5) 含图片/空锚点 `<sup>` 与 `epub:type="noteref"` 变体测试；<br>6) SVG/MathML 驼峰属性保留与非 `<p>` `translate_tags`（如 `<li>`）合法 DOM 测试；<br>7) `epub_validator` 对输出 EPUB 做 `lxml.etree.fromstring` 良构性、唯一 ID、内链与文本/媒体守恒强断言；<br>8) 外部工具抽检：使用本机 Calibre `ebook-convert` / `ebook-polish`（已装 9.13.0）做兼容冒烟，后续引入 `epubcheck.jar` 配合已装 JDK 17.0.1 做标准合规校验。 |
| **阶段 4（运行时）** | 平台单元测试 + 故障注入集成测试 | 1) Windows `_pid_alive(999999) == False`、真实子进程存活/退出判定、`pid.json` 创建时间与端口不匹配时 `stop_managed()` 拒绝误杀；<br>2) `log_tail()` / `verify_offload()` 在大日志文件上按尾/头部有界字节读取不触发全量加载；<br>3) `wait_health()` 在模拟 `llama-server` 立即退出时秒级报错而非等 180s；加载期中断触发 `stop_managed()` 清理；<br>4) `local_model_state()` 在模拟 `/health` 失败时准确返回不可用；<br>5) `webui/server.py:_shutdown()` 停止运行中的 `DOCTASK` 并清理 `doc_job_config.json`；Windows `CTRL_BREAK_EVENT` 触发 `make_ebook.py` 优雅退出；`DOCTASK.recover()` 将状态更新为 `stopped`/`failed`；<br>6) `epub_loader` 在模拟 stdout 断管（`BrokenPipeError`）时仍成功落盘 `.temp.bin`；`ChatGPTAPI` 故障时 TXT/SRT 不写入空译文；<br>7) `KeepAwake` 在 Windows 仅传 `ES_CONTINUOUS \| ES_SYSTEM_REQUIRED` 且 `stop()` 声明 `DWORD` 类型，macOS 命令含 `-is -w <pid>`，Linux inhibitor 获取与释放；<br>8) `outputs_export` 并发请求期间 `/api/task/status` 不阻塞；`TaskManager` 启动清扫残留 `running` 记录与 `task_config.json`、退出后 `pid` 归 `None`。 |

---

## ⑦ 已正确无须修改清单

以下实现经 Phase 0 审查确认已符合可靠性与安全要求，后续改造应复用而非推倒重写：

### 7.1 网络代理
- `book_maker/utils.py:178-367`：`safe_httpx_kwargs`、`is_loopback_api_base`、`_env_proxy_map` 已统一处理本机回环绕过代理、大小写回退、`socks://` 与裸 IPv6 归一化。
- `book_maker/translator/chatgptapi_translator.py:94-103, 517-526`、`claude_translator.py:26-34`、`xai_translator.py:21-28` 及 `webui/server.py:2049-2053, 2063-2067, 2084-2088, 2392-2399`：均已接入 `safe_httpx_kwargs`，存在 `http_proxy` 时不会劫持 `127.0.0.1:8724`。
- `webui/local_llm/runtime.py:27, 212, 334, 358`：使用 `ProxyHandler({})` 构造 `_LOCAL_OPENER`，对本机 `llama-server` 的 `/health`、`/chat/completions`、`/models` 请求免疫代理劫持。
- `webui/server.py:1032-1036`：启动翻译子进程且 `api_base` 为本机回环时已合并写入 `NO_PROXY` 与 `no_proxy`。
- 监听地址默认安全：WebUI 默认 `127.0.0.1:8723`，`llama-server` 固定 `127.0.0.1`；代码库中无 `subprocess` 调用 `curl`/`wget` 访问 URL 的逻辑；`webui/server.py:652-659` 的 `local_open_state()` 已在非回环/容器环境自动关闭「本机打开所在文件夹」。

### 7.2 检查点续译
- `epub_loader.py:218-227, 240-251, 272-290`：单段级 V1/V2 切段回放不重切、不发生段内旧译文错配新分段。
- `epub_loader.py:237-238, 256-260, 787-793`：默认模式（`accumulated_num == 1`）空译文在入库前拦截，第 N 段连续失败时前 N-1 段完整落盘、第 N 段不污染检查点。
- `helper.py:123-135, 181-274`：`split_paragraph_html` 对含可见文本 `<sup>` 等无法切分段落可安全回退整段 `insert_trans`，不丢原文与标签。
- `epub_loader.py:751-759, 864-872`：`_save_progress()` 与成品 `_bilingual.epub` 已具备 `.tmp` + `Path.replace()` 原子替换骨架与 `finally` 清理，只需在其上增量增强。
- `epub_loader.py:220-227`：分段诊断统计仅在 `_process_paragraph` 写入 `self.segment_lengths`，`_save_temp_book` 不重复统计。
- `webui/server.py:516-550, 919-929, 934-936, 2646-2677`：成品正本版本快照、`restart` 前快照、运行中拒绝清缓存、永不删正本及已有成品默认不自动续译机制已就位。

### 7.3 EPUB 结构
- `helper.py:61-68`（`_make_wrapper`）：显式重置 `wrapper.attrs = {"class": [class_name]}` 并 `clear()`，不会将原 `<p>` 的 `id`/`style`/`class` 泄漏到外层 `<div>`。
- `epub_loader.py:74, 208-215, 623` 与 `helper.py:126-134, 228-233`：`_extract_paragraph(copy(p))` 剥离默认 `sup` 不污染原 `p`，含可见文本 `<sup>` 稳定回退整段并完整保留脚注链接。
- `helper.py:249-267`：段首单字符行内 drop-cap（`<span class="drop-f">T</span>`）仅保留在首段 `source_tags[0]`，不复制到后续段或译文段；落在单段内的 `<a href>` 正常保留。
- `helper.py:220-234, 271-272`：具备 `raw.startswith` 对位、尾部非空白检查与 `out.get_text() == seg.strip()` 终检。
- `bs4 4.12.3` `html.parser` + `soup.encode()` 基础 XML 序列化良构（void 标签自闭合、布尔属性标准化、实体与特殊字符正确转义、`<?xml ...?>` 保留）。
- `epub_loader.py:517-547`（`_ensure_bilingual_styling`）：`posixpath.relpath` 相对路径计算与幂等 `<link>` 去重正确。

### 7.4 运行时
- `webui/local_llm/manifest.py:60`、`__init__.py:93,98,163,181,210`、`runtime.py:163`：`llama-server` 始终固定绑定 `127.0.0.1`。
- `runtime.py:27, 209-219, 280-305, 311-363`：本地模型 `/health`、`/v1/models` 别名校验、`/chat/completions` 短试译与 `verify_offload()` GPU 卸载核验均走真实无代理调用，不静默回退 CPU。
- `runtime.py:56-75, 133-134, 233-271`：无 `killall`/按进程名/按端口盲杀逻辑，端口冲突自动换端口，`_is_ours()` 读不到命令行时保守拒绝触碰。
- `bootstrap.py:406, 451, 454`、`webui/server.py:1043-1050, 1236-1240`、`make_book.py:6-7`：常规 WebUI 停止翻译任务通过独立进程组与 `SIGBREAK` 仅作用于翻译子进程，不连带杀掉 `llama-server`。
- `book_maker/cli.py:6, 702-703`、`keep_awake.py:55-56`：`KeepAwake` 已接入主翻译入口并在退出时触发 `__exit__()`；Windows `start()` 已正确声明 `DWORD` `argtypes`/`restype`。
- 无无限自动重启风险：`bootstrap.py:398-416` 本地模型仅启动一次；`webui/server.py` 与 `job_manager.py` 无自启守护；`ScheduleManager.tick()` 通过 `attempted_window` 防紧密重启环；`ChatGPTAPI.translate()` 具备单段 5 次、连续 50 次有界熔断。
- `webui/server.py:883-886, 1100-1101` 与 `document_processing/job_manager.py:85-99, 286-306`：`TaskManager` 密钥不进 argv 且日志脱敏；`DocumentJobManager` 具备原子写、独立 SSE 队列、SQLite 短连接及启动孤儿扫描基础骨架。

---

## ⑧ 版本管理现状（非 Git 仓库的说明与建议）

### 8.1 现状
四份专项审查均一致确认：项目根目录 `C:/Users/19693/Desktop/Mollibrary-main` **不存在 `.git` 目录，不是 Git 仓库**。
- **直接影响**：
  1. 无法通过 `git log` / `git blame` 追溯历史演进（例如无法查明检查点 V1 -> V2 的变更动机，或 `split_paragraph_html` 被误插入 `class EPUBBookLoaderHelper` 中间的引入节点）；
  2. 后续分阶段实施可靠性改造（阶段 1–4）时，缺少基线 commit、阶段标签、变更 diff 审阅与一键回滚能力，一旦多文件联动改造引入回归，排障和回退成本较高。

### 8.2 建议
1. **改造前建立基线快照**：在开始阶段 1 编码前，建议在 `C:/Users/19693/Desktop/Mollibrary-main` 初始化本地 Git 仓库（`git init`），配置合理的 `.gitignore`（排除 `.venv/`、`webui/.llm-cache/`、`webui/runs/`、`test_books/*.temp.bin`、`*_bilingual*.epub`、`__pycache__/` 等运行产物与 1.5GB 级日志），并提交 `phase-0-baseline` 初始提交。
2. **按阶段原子提交**：阶段 1（网络代理）、阶段 2（检查点续译）、阶段 3（EPUB 结构）、阶段 4（运行时）分别在独立分支或独立提交序列中推进，每个阶段完成对应回归测试后再打标签或合并，确保任一子系统可独立回滚与对比验证。
3. **如暂不引入 Git 的替代方案**：至少在每个阶段改动前，将待改源码目录打包归档至项目外备份目录（不含 `.venv` 与 `.llm-cache`），并在阶段验收文档中登记改动文件清单与校验和。
