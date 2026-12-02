# 阶段 3：EPUB HTML 拆分结构安全实施报告

## 1. 目标与边界

在不改动翻译 Prompt、不改动 `book_maker/text_segmenter.py`（`PRESET_TIERS` 与代价函数保持原样）、不动云端翻译质量架构、不动 `document_processing/` 子系统的前提下，保留既有 `split_paragraph_html` 切分算法，对其及 EPUB 读写链路进行结构安全加固，并补齐生成侧产后校验器与离线验收测试。

涉及改动与新增文件：
- 修改：`book_maker/loader/helper.py`
- 新增：`book_maker/epub_validator.py`
- 修改：`book_maker/loader/epub_loader.py`
- 新增：`tests/test_epub_structure.py`

---

## 2. 重复 ID 检查与去重策略

### 2.1 修复策略
统一封装 `_clone_tag(tag, *, keep_id=True, strip_dropcap_class=False)`（`book_maker/loader/helper.py:96-126`）与 `_deepcopy_tag(tag)`（`book_maker/loader/helper.py:129-136`）：
1. **属性剥离规则**：当 `keep_id=False` 时，移除 `id`、`xml:id`（兼容 `html.parser` 字符串键与 `lxml-xml` 的 `NamespacedAttribute`），并在 `<a>` 标签上同步移除传统锚点属性 `name`；其余安全属性（`class`、`href`、`title`、`lang`、`data-*`、`style` 等）完整保留。
2. **多值属性深拷贝隔离**：克隆时对所有 `list` 类型属性（如 `html.parser` 下的 `class`）做独立浅拷贝，消除 bs4 `copy(tag)["class"] is tag["class"]` 的共享可变列表隐患。
3. **保留位置原则（同一原始 ID 全文档只出现一次）**：
   - **整段插入（`insert_trans`，`helper.py:407-465`）**：双语模式（默认容器与 legacy `translation_style`）下原文 `<p>` 保留原 `id`/`xml:id`，译文 `new_p` 设 `keep_id=False`；`single_translate=True` 替换原 `<p>` 时，译文 `new_p` 设 `keep_id=True` 继承段级锚点，并通过 `_preserve_descendant_anchors`（`helper.py:164-186`）为原段内带 `id`/`xml:id` 的后代锚点插入零宽 `<span id="..."></span>` 占位，保证内部链接不悬空且 `get_text()` 不变。
   - **纯文本分段（`insert_segment_pairs`，`helper.py:467-574`）**：双语模式下仅首个源文段 `i == 0` 保留原 `<p>` 的 `id`/`xml:id`，后续源文段及全部译文段均 `keep_id=False`；`single_translate=True` 下跳过无谓的 `split_paragraph_html`，仅首个译文段 `i == 0` 保留段级 `id` 及后代锚点占位。
   - **含标签分段（`split_paragraph_html`，`helper.py:248-380`）**：外层 `<p>` 仅 `seg_idx == 0` 保留 `id`/`xml:id`；跨切点的行内祖先标签（`<span>`、`<a>`、`<strong>`、`<em>` 等）通过 `emitted_ancestors` 按对象身份记录，**仅在首次出现的片段保留 `id`/`xml:id`/`name`**，后续跨越片段克隆时剥离唯一标识但保留 `href`/`class`/`title`/`data-*` 等业务属性。
   - **零宽自包含标签**：按全轴区间分配唯一归属分段（见 §3.3），只发射一次，不存在重复复制。

### 2.2 校验覆盖
- `book_maker/epub_validator.py:225-315`（`validate_xhtml_bytes`）扫描每个 XHTML 文档的全部 `id`、`xml:id` 与 `<a name>`，任何重复即报 `DUPLICATE_ID` / `DUPLICATE_ANCHOR_NAME`。
- `tests/test_epub_structure.py` 覆盖 `<p id>`、跨切点 `<span id/xml:id>`、跨切点 `<a id/name/xml:id/href>`、`single_translate` 拆分及产后校验器反例（`test_validator_flags_duplicate_id`）。

---

## 3. HTML 标签与 DOM 结构检查

### 3.1 类体恢复（解决 EPUB-04）
将 `_NON_TEXT_STRING_TYPES`、`split_paragraph_html` 及其辅助函数全部移出 `class EPUBBookLoaderHelper` 定义体之外（置于类定义前，`helper.py:46-380`），恢复 `translate_with_backoff`、`deal_new`、`deal_old` 为 `EPUBBookLoaderHelper` 的正式类方法（`helper.py:576-612`）。`test_helper_methods_restored` 与 `test_accumulated_num_gt_1_works_without_attribute_error` 已验证 `accumulated_num > 1` 路径不再抛出 `AttributeError`。

### 3.2 跨切点嵌套行内标签与祖先栈同步（解决 EPUB-03）
在 `split_paragraph_html`（`helper.py:349-374`）中统一 `is_text=True` 与 `is_text=False` 的祖先栈 `stack`/`cur_path` 对齐逻辑：
- 任意节点（无论文本切片还是零宽自包含标签）追加前均先计算公共祖先前缀 `common`、关闭已退出标签、再打开新进入祖先标签；
- 消除前驱 `<a>`/`<em>` 闭合后将后续 `<a id="after"></a>` 或 `<br/>` 吸入内部导致的非法 `<a>` 嵌套 `<a>`（`test_no_illegal_nested_a_via_direct_split`）；
- 消除段首行内标签内 `<img/>` 因栈为空被弹出 `<em>` 外部的问题（`test_img_inside_em_stays_inside`）；
- 嵌套 `<strong><em>...</em></strong>` 跨切点时每侧均正确闭合、属性逐一保留（`test_nested_inline_tags_close_correctly`、`test_split_nested_strong_em_unit`、`test_split_straddling_span_and_link_attrs_checked_both_sides`）。

### 3.3 零宽自包含标签全轴归属（解决 EPUB-02）
新增 `_assign_zero_width_segment(s, anc, spans, tag_first_seg, tag_last_seg)`（`helper.py:207-245`），覆盖完整偏移轴 `[0, total]`：
- 段首空白前（`s < spans[0][0]`）归首段 `0`；
- 段尾空白前后（`s >= spans[-1][1]`）归末段 `n - 1`；
- 段间空白间隙（`b_k <= s < a_{k+1}`）：紧贴前段尾且不专属于后段祖先标签时归段 `k`，空白之后归段 `k + 1`；若零宽标签位于仅在前段结束的行内标签边界，归前段而不重开空壳标签；
- 确保 `<a id="page10"></a>`、`<span epub:type="pagebreak">`、`<br/>` 后带空格/换行、`<img/>` 全部**零丢弃、零重复**（`test_zero_width_anchor_survives_whitespace_gaps`、`test_zero_width_anchor_via_direct_split`）。

### 3.4 Drop-cap 防重复（解决 EPUB-07）
- 段落级 drop-cap 类（`dropcap`、`drop-cap`、`drop-f`、`first-letter`、`lettrine`、`initial-cap` 等，`_DROPCAP_CLASS_RE`，`helper.py:48-51`）：在后续拆分源文段（`seg_idx > 0`）、跨切点后续克隆及译文段中通过 `_strip_dropcap_classes` 自动剥离，普通版式类（如 `class="c"`、`class="body"`）保持不变（`test_dropcap_appears_once_after_split`）；
- 行内单字符 drop-cap（`<span class="drop-f">W</span>`）：仅随偏移 `[0, 1)` 保留在首段源文容器内（`test_dropcap_inline_span_appears_once`）。

### 3.5 非 `<p>` 容器包裹、SVG/MathML 与局部 Writer/Reader 子类（解决 EPUB-08、EPUB-05）
- **非块级自由容器保护**：当父元素为 `ul`/`ol`/`menu`/`tr`/`table`/`thead`/`tbody`/`tfoot`/`dl`（`_needs_inner_bilingual_wrap`，`helper.py:189-193`）时，不再在外层套 `<div>` 破坏内容模型（杜绝 `<ul><div><li>`），改为保留原容器标签并在其内部插入 `.bilingual-source` / `.bilingual-translation`（`dt`/行内标签则改用 `<span>`）；同时更新 `EPUBBookLoader._is_already_translated`（`epub_loader.py:498-548`）识别内容器布局（`test_li_translate_tag_wraps_legally`）。
- **SVG/MathML 大小写保留**：新增 `_parse_xhtml`（`epub_loader.py:145-161`），检测到 `<svg`/`<math` 且通过严格 `lxml.etree.XMLParser` 校验时改用 `BeautifulSoup(..., "xml")`，保留 `viewBox`、`<linearGradient/>` 等驼峰标签/属性；非严格 XML 时自动回退 `html.parser`（`test_svg_markup_preserved_roundtrip`）。
- **收敛全局 monkey-patch 与修复 Windows `nav.xhtml` 反斜杠 URI**：新增局部子类 `_RawContentEpubWriter`、`_SafeEpubReader`、`_FallbackSpineEpubReader`（`epub_loader.py:60-142`），不再覆写进程级 `epub.EpubWriter._write_items` 与 `epub.EpubReader._check_deprecated`（`test_global_epub_monkeypatch_removed`）；并在 `_RawContentEpubWriter._get_nav` 中修正 `ebooklib` 在 Windows 下调用 `os.path.relpath` 写出 `text\c1.xhtml` 反斜杠路径的缺陷（`test_cross_file_anchor_link_validates_after_split`）。
- **`_save_temp_book` 对齐修复**：改为每次从干净原书副本重放并补齐 `filter_nest_list`（`epub_loader.py:1284-1334`），消除拆分段落导致多次临时保存 `index` 重复递增错位的问题（`test_repeated_temp_saves_with_split_paragraphs_aligned`）。

---

## 4. 脚注和内部链接检查

### 4.1 脚注整段回退策略（解决 EPUB-09）
- `split_paragraph_html`（`helper.py:262-265`）入口即检查 `p.find("sup") is not None` 以及 `_is_noteref_tag`（EPUB 3 `epub:type="noteref"` 与 DPUB-ARIA `role="doc-noteref"`，`helper.py:139-151`），命中即返回 `None` 回退整段 `insert_trans`，覆盖：
  - 常规脚注 `<sup>1</sup>`、`<sup><a href="#fn1">1</a></sup>`、`<a href="#fn1"><sup>1</sup></a>`；
  - 无可见文本的 `<sup><img src="star.png" alt="*"/></sup>`、`<sup><a id="r2" href="#fn9"></a></sup>`；
  - 无 `<sup>` 包裹的 EPUB 3 `<a id="r1" href="#fn1" epub:type="noteref">[1]</a>`。
- `EPUBBookLoader._extract_paragraph`（`epub_loader.py:550-563`）在默认排除 `sup` 时同步排除 `noteref` 副本节点，避免将脚注标号 `[1]` 送入翻译模型（不影响原 `p` DOM）。
- 普通内部链接 `<a href="#fn1">`（非 `sup`/非 `noteref`）及脚注正文段 `<p id="fn1">...</p>` 允许正常拆分，且拆分后引用链接与目标锚点均保持可解析。

### 4.2 生成侧产后结构校验器（`book_maker/epub_validator.py`，解决 EPUB-06）
基于标准库 `zipfile`/`posixpath`/`urllib.parse` 与既有 `lxml.etree`，无需新增第三方依赖，提供 `validate_xhtml_bytes` 与 `validate_epub(epub_path, *, source_epub_path=None, single_translate=False, translation_style="")`：
1. **XHTML / XML 良构性**：严格模式 `XMLParser(resolve_entities=False, no_network=True, recover=False)` 解析 `META-INF/container.xml`、OPF 与全部 XHTML 文档（`XML_PARSE_ERROR`）。
2. **文档内 ID 唯一性**：检查全部 `id`、`xml:id` 及 `<a name>` 无重复（`DUPLICATE_ID`、`DUPLICATE_ANCHOR_NAME`）。
3. **非法嵌套拦截**：检测 `<a>` 内嵌 `<a>`（`ILLEGAL_NESTED_A`）与 `<ul>/<ol>/<tr>/<table>` 直接子 `<div>`（`ILLEGAL_CONTAINER_CHILD`）。
4. **内部链接与脚注链接解析**：检查文档内 `href="#..."` 与相对跨文件 `href="other.xhtml#..."` 的文件与锚点目标存在性（`BROKEN_INTERNAL_LINK`、`BROKEN_FOOTNOTE_LINK`）。
5. **与源 EPUB 对比守恒（提供 `source_epub_path` 时）**：
   - 脚注引用（`<sup>`、 `noteref` 计数与脚注 `href` 集合）守恒（`MISSING_FOOTNOTE_REF`）；
   - 原文锚点（全部被引锚点；双语模式下全部原始 `id`/`xml:id`）与媒体（`<img>`/`<svg>`）守恒（`MISSING_ANCHOR_TARGET`、`MISSING_MEDIA`）；
   - 双语模式下剔除 `.bilingual-translation`（或 legacy `translation_style`）后，原文文本按块边界 + `join_segments` 重组与源书逐字一致、标点不变、无多余或丢失空格（`SOURCE_TEXT_MISMATCH`、`SOURCE_TEXT_WHITESPACE_MISMATCH`）。
6. **接入成书链路**：`EPUBBookLoader.make_bilingual_book`（`epub_loader.py:1149-1163`）在写入 `.epub.tmp` 后、原子替换最终 EPUB 前自动调用 `validate_epub`，将报告记录在 `self.last_validation_report` 并打印摘要（可选开启 `self.strict_validation = True` 在校验失败时阻断替换）。

---

## 5. EPUBCheck 与外部兼容验证结果

### 5.1 官方 EPUBCheck：**未执行**
- **原因**：本机未安装官方 `epubcheck`（实测 `which epubcheck` 无输出；Phase 0 审计已核实用户目录、Program Files 与 `.venv` 均无 `epubcheck` 可执行文件或 jar）。
- **结论**：官方 W3C EPUBCheck **未执行**，不宣称通过 EPUBCheck 规范认证。后续如需接入，本机已有 JDK 17（`/c/Program Files/Java/jdk-17.0.1/bin/java`），放入 `epubcheck.jar` 即可直接调用。

### 5.2 本机 Calibre（9.13.0）兼容校验：已执行并通过
对由修复后的 `EPUBBookLoader` 生成的综合双语 EPUB 样本（含跨章节双语拆分、`<p id>`/`<span id>` 跨切点、`<strong><em>` 嵌套、`<a href="../notes/notes.xhtml#fn1">`、`#page10` 间隙空锚点、`<br/> `、段落/行内 drop-cap、`<sup><a>` 与 `epub:type="noteref"` 回退、`<ul><li>` 内包裹、内嵌驼峰 `<svg viewBox><linearGradient/>`）执行了以下校验：

1. **内置产后校验器**（`book_maker.epub_validator.validate_epub`）：
   - 结果：`EPUB validation PASS ... (docs=3, ids=15, internal_links=8, footnote_refs=2, errors=0, warnings=0)`。
2. **Calibre `ebook-convert.exe`**（`C:/Program Files/Calibre2/ebook-convert.exe sample_bilingual.epub converted.epub`，calibre 9.13.0）：
   - 返回码：`0`，无报错，成功解析并重写全部 3 个 XHTML 文档（`EPUB/text/ch1.xhtml`、`EPUB/notes/notes.xhtml`、`EPUB/nav.xhtml`）。
3. **Calibre `ebook-polish.exe`**（`C:/Program Files/Calibre2/ebook-polish.exe --upgrade-book sample_bilingual.epub polished.epub`，calibre 9.13.0）：
   - 返回码：`0`，报告"不需要升级"，0.1 秒完成。
4. **Calibre 内置书籍检查**（`calibre-debug.exe` 调用 `calibre.ebooks.oeb.polish.check.main.run_checks`）：
   - 返回码：`0`，输出 `CALIBRE_CHECK_COUNT: 0`（0 错误、0 警告）。

---

## 6. 自动化测试验收记录

测试解释器：`C:/Users/19693/Desktop/Mollibrary-main/.venv/Scripts/python.exe`

执行命令：
```bash
C:/Users/19693/Desktop/Mollibrary-main/.venv/Scripts/python.exe -m pytest \
  C:/Users/19693/Desktop/Mollibrary-main/tests/test_epub_structure.py \
  C:/Users/19693/Desktop/Mollibrary-main/tests/test_epub_segments.py \
  C:/Users/19693/Desktop/Mollibrary-main/tests/test_epub_bilingual_layout.py \
  C:/Users/19693/Desktop/Mollibrary-main/tests/test_order.py \
  C:/Users/19693/Desktop/Mollibrary-main/tests/test_text_segmenter.py -v
```

覆盖矩阵：
- `tests/test_epub_structure.py`（32 个用例）：重复 ID 去重与跨切点两侧属性核对、`<a href="#fn1">` 与跨文件 `#id` 有效解析、空白间隙零宽锚点/`<br/>`、嵌套 `strong>em` 闭合、无非法嵌套 `<a>`、`<img/>` 留于 `<em>` 内、段落/行内 drop-cap 仅一次、`<sup>`/无文本 `<sup>`/EPUB 3 `noteref` 整段回退、中英文原文逐字完整性与无多余空格、`single_translate` 锚点保护、产后校验器正反例、`EPUBBookLoaderHelper` 类方法恢复与 `accumulated_num > 1`、移除全局 monkey-patch、拆分段落 400+ 多次 `_save_temp_book` 对齐、SVG 驼峰保留、`<li>` 合法内容器包裹。
- 既有回归套件：`tests/test_epub_segments.py`（16 个）、`tests/test_epub_bilingual_layout.py`（13 个）、`tests/test_order.py`（11 个）、`tests/test_text_segmenter.py`（27 个）全部通过。
- 合计：**99 passed, 0 failed**。

---

## 7. 独立复审修复（第二轮）

复审提出 4 项缺陷，均已修复并补入回归测试（`tests/test_epub_structure.py` 扩至 37 个用例）：

1. **root-OPF + 子目录章节误报 MISSING_DOCUMENT（high）**：`_match_source_doc` 原先对源/输出路径同时按 `split("/", 1)` 去首段目录，root-OPF（`text/ch1.xhtml` → `EPUB/text/ch1.xhtml`）时 suffix 不等返回 `None`，整章守恒校验被跳过。修复（`book_maker/epub_validator.py`）：`_inspect_epub_zip`/`_discover_xhtml_and_nav` 记录每文档的 OPF 清单相对路径 `opf_rel_by_doc`，匹配优先按 OPF 相对路径对齐（同时兼容 `OEBPS/text/ch1.xhtml` → `EPUB/text/ch1.xhtml`），退化为单层容器目录增删匹配并额外接受 `csuffix == src_path` / `suffix == candidate`。回归：`test_root_opf_subdir_document_still_validated`。
2. **重音拉丁/CJK 拆分边界误报 SOURCE_TEXT_WHITESPACE_MISMATCH（medium）**：`extract_source_text` 用 `join_segments` 重拼，`text_segmenter._needs_space` 仅在 ASCII 侧补空格，`detail! Émile` / `bang! 中文` 在新拆分块边界合法丢格被误判为错误。修复（`book_maker/epub_validator.py`）：拆出 `extract_source_chunks` 返回块级原文列表，新增 `_chunks_spacing_compatible(src_chunks, out_chunks)`——输出块序列必须是源块序列的**逐字保序切分**（每块只能是某源块的连续子串），仅允许在新块边界处省略源块中本已存在的空白；块内空格注入/丢失/超出源文本仍然报错。字符级 `SOURCE_TEXT_MISMATCH` 校验改基于压缩拼接比对。回归：`test_accented_latin_and_cjk_split_boundary_not_flagged`、`test_chunks_spacing_compatible_rejects_real_damage`。
3. **single_translate 丢后代 `<a name>` 锚点（medium）**：`_collect_tag_ids` 只收集 `id`/`xml:id`，遗漏 `<a name>`，跨章 `href="c1.xhtml#sec1"` 断链。修复（`book_maker/loader/helper.py`）：`_collect_tag_ids` 对 `<a>` 追加收集 `name` 属性；`_preserve_descendant_anchors` 为 `<a>` 后代生成**原标签名** `<a name="...">` 占位（其余元素仍为 `<span id>` 占位），保持 name 锚点解析语义。回归：`test_single_translate_preserves_a_name_anchors`。
4. **外部 `<span class="bilingual-...">` 容器重跑重复翻译（low）**：`_wrapper_tag_name(..., inside=False)` 对行内上下文产出 `<span>` 容器后，`_is_already_translated` 外层判断只认 `parent.name == "div"`。修复（`book_maker/loader/epub_loader.py:528`）：判断改为 `in ("div", "span")`。回归：`test_rerun_on_span_container_output_is_noop`（重跑 `translate_model.calls == 0`）。

复审修复后门禁（本轮实际执行）：

```bash
C:/Users/19693/Desktop/Mollibrary-main/.venv/Scripts/python.exe -m pytest \
  C:/Users/19693/Desktop/Mollibrary-main/tests/test_epub_structure.py \
  C:/Users/19693/Desktop/Mollibrary-main/tests/test_epub_segments.py \
  C:/Users/19693/Desktop/Mollibrary-main/tests/test_epub_bilingual_layout.py \
  C:/Users/19693/Desktop/Mollibrary-main/tests/test_order.py \
  C:/Users/19693/Desktop/Mollibrary-main/tests/test_text_segmenter.py -v
# 结果：104 passed, 0 failed（37 + 16 + 13 + 11 + 27）
```
