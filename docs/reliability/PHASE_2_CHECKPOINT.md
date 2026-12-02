# 阶段 2：检查点结构升级与断点续译可靠性实施报告

> **核心原则**：用户译文安全高于一切——宁可拒绝自动恢复并保留备份，绝不静默错位或覆盖用户已有检查点。  
> **实施范围**：基于 `docs/reliability/PHASE_0_AUDIT.md` 阶段 0 审计结果（`CKP-01`–`CKP-07`），不改动翻译 Prompt、`text_segmenter.py` 的 `PRESET_TIERS` 与代价函数、云端翻译质量架构及 `document_processing/` 子系统，零新增第三方依赖（纯 Python 标准库实现）。

---

## 1. 核心架构与变更总览

新增独立模块 `book_maker/checkpoint.py` 统一承载检查点容器协议、哈希/偏移计算、完整性校验、备份策略与原子持久化，并接入 `EPUBBookLoader`、`TXTBookLoader`、`SRTBookLoader`、CLI 与 WebUI：

| 文件 | 关键改动（含位置） | 对应审计项 |
|---|---|---|
| `book_maker/checkpoint.py`（新增） | V2 容器协议（`build_v2_container:235`）、规范 JSON SHA-256 校验和（`compute_container_checksum:210`）、段落 `source_hash`（`:88`）与 `segment_spans`（`:94`）、任务配置指纹（`build_config_fingerprint:132`）、EPUB 内容指纹（`:181`）、结构校验与损坏识别（`validate_entry:258` / `validate_raw_checkpoint:327` / `load_checkpoint:382` / `inspect_checkpoint:402`）、`fsync` + Windows `PermissionError` 退避重试替换（`atomic_replace_with_retry:439`）、带时间戳 `.bak` 备份（`create_timestamped_backup:495`）与安全迁移提交（`save_checkpoint_safely:525`） | CKP-01, CKP-03, CKP-04 |
| `book_maker/loader/epub_loader.py` | 增强 V2 段落记录（`_process_paragraph:566`）、启动期 `load_state:1231` 损坏防护、执行前 `_validate_resume_checkpoint:337` 配置指纹与逐段哈希核对、多子段空译文循环短路（`:592-598`）、回放期上下文窗口回填（`:577-580`）、`_process_combined_paragraph` 进度写入与 dict 兼容、`_save_temp_book:1284` 基于干净原书副本 + 章节/嵌套过滤 + `.epub.tmp` 原子替换、`make_bilingual_book:1042` 异常分支“先落盘后打印 + `finally` 关 `pbar`” | CKP-01, CKP-02, CKP-03, CKP-04, CKP-05 |
| `book_maker/cli.py` | 透传显式 `e.model_identifier`（`:704-713`）；捕获 `CheckpointCorruptedError`（`:719-721`）优雅提示后退出，避免裸 traceback 崩溃 | CKP-01, CKP-03 |
| `book_maker/loader/txt_loader.py`<br>`book_maker/loader/srt_loader.py` | `_save_progress()` 改为 `atomic_write_text`（`.tmp` + `flush` + `fsync` + 重试替换），消除直接截断写 | CKP-04 |
| `webui/server.py` | 新增 `inspect_bin:212` 统一识别 V2 容器、旧版裸 list 与损坏 `.bin`；升级 `read_bin_count:228` 读取 V2 容器真实条数（而非容器 dict 键数）；`book_row:1536` 暴露 `bin_corrupted`/`bin_error`；`TaskManager.start:946-963` 遇坏 `.bin` 保留原文件 + 创建 `.corrupt.<ts>.bak` 并返回 `409` 阻断静默覆写 | CKP-03, CKP-04 |
| `recover_progress.py`<br>`extract_progress.py` | 标注旧脚本已废弃于现代双语容器/V2 分段布局；检测到 `bilingual-source`/`bilingual-translation` 时拒绝提取并引导使用内置 `.bak` 机制；写出前先备份已有 `.temp.bin` 并原子写入 | CKP-06 |
| `tests/test_checkpoint_reliability.py`（新增） | 22 项离线确定性回归测试，覆盖 27/136 中断续译、第 N 段失败短路与异常退出保存、换档位/换模型/换语言拒绝复用与 `.bak` 保留、6 类损坏 `.bin` 防护（含 WebUI 409 拦截）、V1 旧边界回放、迁移失败回滚、>400 切段段落多次 `_save_temp_book` 对齐与上下文回填 | CKP-07 |

---

## 2. 增强 V2 检查点结构与 V1/V2 兼容情况

### 2.1 磁盘容器结构（`.<书名>.temp.bin`）

新版 `_save_progress()` 统一写出带文件头与校验和的 V2 容器（`book_maker/checkpoint.py:235-255`）：

```python
{
    "magic": "mollibrary.epub.checkpoint",
    "schema_version": 2,
    "segmenter_version": "v2.balanced-dp",
    "saved_at": "2026-12-02T16:00:00+08:00",
    "config_fingerprint": {
        "model": "...",
        "language": "...",
        "source_language": None | "...",
        "max_segment_chars": 320,
        "segmenter_version": "v2.balanced-dp",
        "translation_profile": "standard",
        "translate_tags": "p",
        "exclude_translate_tags": "sup",
        "only_filelist": "",
        "exclude_filelist": "",
        "allow_navigable_strings": False,
        "single_translate": False,
    },
    "epub_fingerprint": {
        "file_name": "book.epub",
        "document_count": 3,
        "documents_sha256": "<sha256 of document items>",
    },
    "entries": [ ... ],                # 与内存 self.p_to_save 同构
    "entry_count": N,
    "replayed_source_hashes": { ... }, # 兼容旧裸 str 迁移时补充记录的段落原文 hash
    "checksum": "<sha256 of canonical sorted JSON payload>",
}
```

每条新翻译的 V2 段落记录（`epub_loader.py:604-614`）包含：
- `version`: `2`
- `segmenter_version`: `"v2.balanced-dp"`
- `paragraph_index`: 段落全局序号（0-based）
- `item_file`: 所属章节 XHTML 文件名（如 `"c1.xhtml"`）
- `source_hash`: 段落剥离排除标签后的规范纯文本 SHA-256
- `source_segments`: 实际送翻的原文分段列表
- `segment_spans`: 每个分段在段落原文中的精确 `(start, end)` 字符偏移
- `translations`: 与 `source_segments` 一一对应的译文列表
- `split_output`: `bool`（多段且非 `NavigableString` 时为 `True`，单段为 `False`）

> 注：`compute_container_checksum()` 采用 `json.dumps(..., sort_keys=True, separators=(",", ":"))` 计算规范 JSON 摘要，彻底避免 Python `pickle` 对象引用记忆（`MEMOIZE/BINGET`）导致序列化前后摘要漂移的问题。

### 2.2 V1 / V2 向后兼容矩阵

| 检查点格式 | 读取支持 | 校验规则 | 回放/迁移行为 |
|---|---|---|---|
| **增强 V2 容器**（`magic == "mollibrary.epub.checkpoint"`, `schema_version == 2`） | 完全支持 | 校验 `checksum`、条目 schema、全量 `config_fingerprint`、每段 `source_hash`/`item_file`/`paragraph_index`/`segment_spans` 及当前 `split_long_text` 一致性 | 全部通过才复用，已完成段 0 次调用模型；任一项失配则拒绝复用并备份为时间戳 `.bak` |
| **旧版裸列表 V2 dict**（历史测试/旧版本写出的 `list[dict(version=2)]`） | 完全支持 | 校验条目 schema、每段 `source_segments` 覆盖当前原文、`source_hash`（如有）及当前 `split_long_text` 与 `source_segments` 一致 | 匹配则原样回放且不篡改内存中已有条目（确保 `test_epub_segments.py` 断言通过）；后续产生新译文落盘时走安全迁移升级为 V2 容器 |
| **旧版 V1 检查点**（`list[dict(version=1)]`，旧贪心分段算法产出） | 完全支持 | 校验条目 schema、`source_hash`（如有），并通过 `compute_segment_spans` / 规范文本比对**证明 `source_segments` 与当前段落原文一致**；不强制要求与 V2 DP 边界相同 | 原样按存档的 `source_segments` 与 `translations` 回放，不重切、不重译、不把 `version=1` 改写为 `2`；若原文已被修改导致 `source_segments` 对不上，则拒绝复用并备份 `.bak` |
| **旧版裸字符串列表**（`list[str]`，如未切段历史进度或 `test_webui_translation_flow.py`） | 兼容支持 | 校验条目非空、条数不超过当前书段落数、且当前档位下该段不会拆为多段（`len(split_long_text) <= 1`）；如已迁移有 `replayed_source_hashes` 则额外核对哈希 | 兼容模式回放并打印提示；首次落盘迁移时先备份旧文件为 `.pre-v2.<ts>.bak`，同时在容器头 `replayed_source_hashes` 补记已回放段原文 hash |

---

## 3. 旧任务恢复策略与新旧分段映射规则

### 3.1 恢复校验与拒绝复用策略（`epub_loader.py:_validate_resume_checkpoint:337-479`）

1. **校验时机**：在 `make_bilingual_book()` 启动阶段、所有 CLI/调用方参数（`only_filelist`、`exclude_filelist`、`translate_tags`、`model_identifier`、`max_segment_chars` 等）就绪后冻结 `_active_config_fingerprint`，再执行全量前置核对（不等到翻译中途才报错）。
2. **严格证明原则**：仅当以下条件**全部成立**时允许复用：
   - V2 容器的 `config_fingerprint` 与当前任务完全一致（包括 `max_segment_chars`、`segmenter_version`、`model`、`language`、`source_language`、`translation_profile`、`translate_tags`、`exclude_translate_tags`、`only_filelist`、`exclude_filelist`、`allow_navigable_strings`、`single_translate`）；
   - 检查点条目数 `<=` 当前过滤后段落总数；
   - 第 `0 .. len(p_to_save)-1` 段逐段通过 `source_hash`、`item_file`、`paragraph_index`、`segment_spans` 与分段映射核验。
3. **拒绝复用后的安全处置**：
   - 任何一项不能证明完全对应时，**拒绝自动复用**；
   - **先**调用 `create_timestamped_backup(bin_path)` 将旧 `.temp.bin` 原样原子复制为 `.<stem>.temp.bin.<YYYYMMDD-HHMMSS>.bak`（同秒冲突自动加 `.1`/`.2` 序号，绝不覆盖已有 `.bak`）；
   - 明确打印全部失配原因与备份路径；
   - 重置本次任务状态（`p_to_save = []`, `resume = False`, `checkpoint_status = "rejected_mismatch"`），按**全新任务**从第 1 段开始翻译。

### 3.2 新旧分段映射规则

| 场景 | 判定结论 | 处理规则 |
|---|---|---|
| 同档位 / 同算法 V2 续译（如 `320 -> 320`） | `config_fingerprint` 与每段 `source_segments`/`segment_spans`/`source_hash` 精确一致 | 直接按 V2 检查点回放已完成段（0 次翻译请求），从第 `N+1` 段继续翻译 |
| 换档位续译（如 `320 -> 160`、`320 -> 640`、`320 -> 0`、`12 -> 320`） | `config_fingerprint["max_segment_chars"]` 失配（旧裸 list 则由 `split_long_text != saved_segments` 捕获） | **拒绝混装**：旧 `.temp.bin` 备份为带时间戳 `.bak`，按新档位全书重译 |
| 换模型 / 换目标语言 / 换章节或标签过滤 | `config_fingerprint` 对应字段失配（以及 `item_file`/`source_hash` 失配） | **拒绝错位与混装**：旧 `.temp.bin` 备份为带时间戳 `.bak`，按新配置全新翻译 |
| 原书内容增删改（同文件名同配置） | `source_hash` 或段落数失配 | **禁止用旧 `source_segments` 覆盖新原文**：备份旧 `.temp.bin` 为 `.bak`，按新原文全新翻译 |
| 旧 V1 分段检查点（`version=1`）遇同书原文 | 虽 V1 贪心切点与 V2 DP 切点不同，但 `source_segments` 经 span 校验完整覆盖当前原文且与 `translations` 逐段配对 | 允许 V1 段按自身存档切分原样回放（段内 1:1 对应、不重切），剩余未译段按当前 V2 算法切分；若原书段落已改动导致 `source_segments` 对不上，则拒绝并备份 `.bak` |
| 含行内标签（`<em>`/`<span>`）及 `<sup>` 脚注段 | V2 记录的是剥离排除标签后的 `new_p.text` 哈希与分段；插入阶段仍由 `helper.split_paragraph_html` 校验并在无法安全切分（如 `<sup>`）时整段回退 | 断点回放与全新翻译走同一 `_insert_saved_translation` 路径，格式与回退行为完全一致 |

---

## 4. 损坏防护与安全迁移协议

### 4.1 损坏 `.bin` 防护（`load_state:1231-1282` & `webui/server.py:212-230, 946-963`）

覆盖全部 6 类损坏形态：截断 pickle（`EOFError`）、坏字节流（`UnpicklingError`）、0 字节空文件、非法根对象（如非 list/非 V2 容器 dict/int）、非法条目 schema、V2 payload checksum 篡改。

- **`EPUBBookLoader.load_state()`**：识别损坏后设置 `checkpoint_status = "corrupted"`、`p_to_save = []`，**原样保留原 `.temp.bin` 不动**，额外复制一份带时间戳备份 `.<stem>.temp.bin.corrupt.<ts>.bak`，打印清晰中文提示（若存在健康的上一代滚动备份 `.<stem>.temp.bin.bak`，一并提示用户可人工核对后恢复，但不越权静默替换）。构造阶段不抛出未处理崩溃；调用 `make_bilingual_book()` 时在进入翻译循环前抛出 `CheckpointCorruptedError`，0 次调用翻译模型、绝不覆写 `.temp.bin`；CLI 捕获该异常并以退出码 `1` 优雅结束。
- **WebUI**：`inspect_bin()` 精确区分 `missing` / `ok` / `corrupted`；`book_row()` 透出 `bin_corrupted` 与 `bin_error`；`TaskManager.start()` 在非 `restart` 且非试译模式下遇到损坏检查点时，保留原文件并创建 `.corrupt.<ts>.bak`，直接返回 HTTP `409` 阻断静默从头覆写。

### 4.2 迁移安全与原子持久化协议（`save_checkpoint_safely:525-605`）

每次落盘严格遵循 **先备份 → 写临时文件并 `fsync` → 读回校验 → 原子提交 → 失败恢复原状态**：
1. **先备份**：已有健康 V2 文件刷新单代滚动备份 `.<stem>.temp.bin.bak`（原子写）；已有旧版裸 list 文件创建带时间戳迁移备份 `.<stem>.temp.bin.pre-v2.<ts>.bak`。
2. **写 `.tmp` + `fsync`**：写入 `.<stem>.temp.bin.tmp`，执行 `f.flush()` 与 `os.fsync(f.fileno())`。
3. **再校验**：在提交前通过 `inspect_checkpoint(temporary)` 读回反序列化并核对 `status == "ok"`、`format == "v2_container"`、`checksum` 与 `count == len(entries)`。
4. **后提交**：调用 `atomic_replace_with_retry()` 执行 `os.replace`，对 Windows 并发读取导致的 `PermissionError` / WinError 5/32 做指数退避重试（最多 8 次）。
5. **失败恢复**：若提交异常且目标文件受损或缺失，自动从第 1 步备份原子恢复原状态；`finally` 清理残留 `.tmp`。

同步修复：
- `_save_temp_book()` 改为基于干净原书副本逐章重建、补齐 `only_filelist`/`exclude_filelist`/`filter_nest_list` 过滤，并通过 `.epub.tmp` + `atomic_replace_with_retry` 原子落盘，根除 `CKP-02` 切段段落跨 >200 段多次保存时的 `index` 漂移 bug；
- `make_bilingual_book()` 异常退出分支调整为**先落盘成功、再打印 `"Progress saved"`**，落盘异常时显式报错且不覆盖空/损坏检查点，`finally` 中保证关闭 `pbar`；
- `TXTBookLoader._save_progress()` 与 `SRTBookLoader._save_progress()` 统一升级为 `atomic_write_text` 原子写入。

---

## 5. 异常退出恢复与回归测试结果

所有测试均在本地使用项目虚拟环境解释器实跑验证，**无联网、全确定性**：

### 5.1 专项与兼容性门禁测试（实跑命令与输出）

执行命令：
```bash
C:/Users/19693/Desktop/Mollibrary-main/.venv/Scripts/python.exe -m pytest \
  C:/Users/19693/Desktop/Mollibrary-main/tests/test_checkpoint_reliability.py \
  C:/Users/19693/Desktop/Mollibrary-main/tests/test_epub_segments.py \
  C:/Users/19693/Desktop/Mollibrary-main/tests/test_epub_bilingual_layout.py \
  C:/Users/19693/Desktop/Mollibrary-main/tests/test_epub_structure.py \
  C:/Users/19693/Desktop/Mollibrary-main/tests/test_order.py \
  C:/Users/19693/Desktop/Mollibrary-main/tests/test_text_segmenter.py \
  C:/Users/19693/Desktop/Mollibrary-main/tests/test_webui_translation_flow.py \
  C:/Users/19693/Desktop/Mollibrary-main/tests/test_webui_scheduler.py -v
```

实测结果：**`140 passed, 124 warnings in 90.94s (0:01:30)`（0 failed）**。

### 5.2 新增 `tests/test_checkpoint_reliability.py`（22 项全部通过）覆盖明细

| 测试用例 | 验证场景 | 结果 |
|---|---|---|
| `test_v2_checkpoint_records_fingerprint_hashes_and_spans` | V2 容器头、配置指纹、EPUB 文档摘要、SHA-256 checksum、逐段 `source_hash`/`segment_spans`/`item_file`/`paragraph_index` | PASSED |
| `test_interrupt_at_27_of_136_resumes_without_retranslating_completed` | 136 段混排书（切段 + 行内 `<em>` + 短段）在第 27/136 段中断落盘后 `--resume`：前 27 段 0 次重译，仅译剩余 109 段，成书与全新翻译逐段一致 | PASSED |
| `test_nth_paragraph_empty_failure_short_circuits_and_preserves_progress` | 多子段第 21/30 段首子段返回空串：立即短路不再请求后续子段，第 21 段不入检查点，前 20 段完整落盘并 `--resume` 跑通 | PASSED |
| `test_consecutive_retry_failure_runtime_error_preserves_progress` | 模拟翻译侧连续重试失败抛 `RuntimeError`（第 15/30 段）：前 14 段原子落盘 `.temp.bin` + `_bilingual_temp.epub`，退出码 1，`--resume` 仅补译 16 段完成 | PASSED |
| `test_tier_change_rejects_checkpoint_backups_to_bak_and_starts_fresh` | 分段档位从 `320` 改为 `160`：拒绝自动复用，旧检查点字节级完整保留为带时间戳 `.bak`，按新档位全量重译且成书与全新 `160` 档一致 | PASSED |
| `test_language_and_model_change_rejects_checkpoint_and_backs_up` | 模型或目标语言变更：拒绝混装，旧文件备份为 `.bak` 后全新翻译 | PASSED |
| `test_source_content_change_rejects_checkpoint_prevents_silent_overwrite` | 同文件名原书正文被修改：`source_hash` 失配拦截，备份旧检查点，绝不用旧 `source_segments` 静默覆盖新原文 | PASSED |
| `test_corrupted_bin_variants_rejected_and_original_preserved`（6 组参数化） | 截断 pickle / 坏字节流 / 0 字节 / 非法 dict / 非法 int / 篡改 checksum：全部识别，拒绝加载，原 `.temp.bin` 字节级原样保留且额外备份 `.corrupt.*.bak`，`make_bilingual_book()` 抛 `CheckpointCorruptedError` 且 0 次调用模型 | PASSED (6/6) |
| `test_webui_corrupted_bin_blocks_silent_overwrite_and_preserves_file` | WebUI 精确读取 V2 容器段数；遇损坏 `.bin` 标记 `bin_corrupted=True`、`TaskManager.start` 返回 `409` 并保留原文件与 `.corrupt.*.bak` | PASSED |
| `test_v1_checkpoint_with_different_split_boundaries_replays_verbatim` | 旧 V1 检查点（贪心切点不同于 V2 DP、无 `source_hash`）原样回放且不重译，迁移升级前自动生成 `.pre-v2.*.bak` | PASSED |
| `test_v1_checkpoint_with_altered_source_rejected` | V1 检查点遭遇改写后的原书文本时被识别并拒绝，备份 `.bak` 后全新翻译 | PASSED |
| `test_v2_resume_with_inline_em_and_sup_paragraphs` | 含 `<em>` 行内标签与 `<sup>` 脚注段落经 V2 检查点中断恢复无重译、无标签丢失 | PASSED |
| `test_migration_failure_preserves_backup_and_original_checkpoint` | 模拟旧版迁移提交阶段磁盘失败并破坏目标：`.pre-v2.*.bak` 先行落盘、`.tmp` 清理、原 `.temp.bin` 完整回滚恢复 | PASSED |
| `test_atomic_replace_retries_transient_permission_error` | 模拟 Windows 并发读导致的瞬时 `PermissionError`：自动退避重试并在第 3 次成功替换 | PASSED |
| `test_repeated_temp_saves_with_split_paragraphs_and_chapter_filter` | 410 段切段段落 + `exclude_filelist` 触发第 200/400 段两次 `_save_temp_book()`：临时书前后 400 段严格对齐无漂移、排除章节原样保留 | PASSED |
| `test_resume_replay_backfills_context_window` | `context_flag=True` 断点回放按 `context_paragraph_limit` 回填上下文窗口，续译段不再丢失前文语境 | PASSED |
| `test_legacy_recovery_scripts_refuse_modern_wrapper_layout` | 旧离线脚本 `recover_progress.py` / `extract_progress.py` 检测到新版双语容器后拒绝误提 | PASSED |

### 5.3 既有测试基线回归情况

- `tests/test_epub_segments.py`：**16 passed**（含既有 V1/V2 断点回放用例全部保持通过）
- `tests/test_epub_bilingual_layout.py`：**13 passed**
- `tests/test_epub_structure.py`：**32 passed**（与阶段 3 DOM 结构与产后校验完全兼容）
- `tests/test_order.py`：**11 passed**（覆盖 TXT/SRT/EPUB 续译与顺序）
- `tests/test_text_segmenter.py`：**27 passed**（`PRESET_TIERS` 与代价函数未修改）
- `tests/test_webui_translation_flow.py`：**1 passed**（真实子进程夜间中断 + 续译端到端验收通过）
- `tests/test_webui_scheduler.py`：**18 passed**

---

## 6. 范围边界与延迟项说明

- `accumulated_num > 1` 合批翻译路径（`translate_paragraphs_acc`）当前未建立逐段检查点映射，不在本阶段单段续译主路径内；文档及代码保持原分支隔离，不错误写入不一致进度。
- `claude_translator.py` 的翻译器级重试策略属于翻译模型客户端层，未在本阶段改动，避免影响云端翻译架构。
- `test_books/` 目录下的用户数据（原书、成品 EPUB、既有 `.temp.bin`）全程零修改、零删除。
