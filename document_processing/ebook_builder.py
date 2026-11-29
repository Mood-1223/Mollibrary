"""EPUB/TXT packaging for the document_processing pipeline (DESIGN §7.8).

All text comes from ``storage.iter_effective_book`` — the ``v_effective_blocks``
view — so human/LLM corrections take effect without ever touching
``ocr_blocks.original_text`` (hard requirements #5/#6).  Paragraph rebuilding
delegates to ``reading_order.paragraphs_with_anchors`` (analysis layer); the
import is *function-level* so tests can run before that layer ships (and so
``import document_processing.ebook_builder`` stays light).

Kindle/e-ink friendly CSS only: relative sizes, no fixed widths, no absolute
positioning; reflow is guaranteed.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

try:
    from . import chapter_detector, models, storage
    from . import reflow_output
except ImportError:  # 直接以脚本方式运行（python document_processing/ebook_builder.py）
    import chapter_detector  # type: ignore[no-redef]
    import models  # type: ignore[no-redef]
    import reflow_output  # type: ignore[no-redef]
    import storage  # type: ignore[no-redef]

Chapter = models.Chapter

# ---------------------------------------------------------------------------
# Language mapping (DESIGN §7.8): unknown → None → 不写 dc:language（避免 Calibre 报错）
# ---------------------------------------------------------------------------

_LANG_MAP = {
    "zh": "zh-CN",
    "zh-cn": "zh-CN",
    "zh-hans": "zh-CN",
    "zh-tw": "zh-TW",
    "zh-hant": "zh-TW",
    "zh-hk": "zh-TW",
    "en": "en",
    "ja": "ja",
}


def language_to_epub(lang: Optional[str]) -> Optional[str]:
    """Map a config/DB language tag to an EPUB dc:language value (case-insensitive)."""
    if not lang:
        return None
    return _LANG_MAP.get(str(lang).strip().lower())


# ---------------------------------------------------------------------------
# DB → paragraphs
# ---------------------------------------------------------------------------


def _import_reading_order():
    """Lazily import the ``reading_order`` **module** (not a single symbol).

    函数级 import：① 包内（正常调用路径）→ ``document_processing.reading_order``；
    ② 脚本直跑 → 顶层 ``reading_order``。测试可在调用前向 sys.modules 注入最小
    替身，使本模块在分析层尚未交付时也能独立测试。返回模块而非函数，是因为
    这里要用到 ``paragraphs_with_anchors`` 和 ``page_index_from_anchors`` 两个
    入口，而它们必须作用在**同一个**段落列表上才不会算错章节边界。"""
    try:
        from . import reading_order
    except ImportError:
        import reading_order  # type: ignore[no-redef]
    return reading_order


def paragraphs_from_db(conn, document_id: str, *, join: bool = True,
                       stitch: bool = False) -> list[tuple[str, str]]:
    """Read ``block_kind='body'`` blocks (corrections applied!) from the
    ``v_effective_blocks`` view and rebuild paragraphs in reading order.

    Returns ``[(paragraph_text, anchor), ...]`` with anchor
    ``f"{page}:{block_id}"`` pointing at the paragraph's first block.
    ★ 只走 storage.iter_effective_book / 视图，绝不自行 JOIN —— 视图是
    「校正不覆盖原文」的唯一权威（要求 #6）。effective_text 只在内存中
    填进 TextBlock.original_text 供重组，不回写 DB（DESIGN §7.6：重组是
    build 期派生视图，不落库）。

    ``stitch`` 打开跨块段落缝合（见 ``reading_order.should_stitch``）：很多 PDF
    一个块就是一行，不缝的话成书是「每行一段」，在 Kindle 上不可读。缝合需要
    bbox，所以这里把 ``ocr_blocks.bbox`` 一并读出来交给分析层。
    一次调用覆盖全书（而非逐页），版心左右边界的分位统计才可信。

    ★ 派生输出清洗：返回文本统一过
      :func:`reflow_output.sanitize_derived_text`（U+FFFD / 非法控制字符 →
      空格，原文在库里保持原样）。QC 的正文覆盖率与空章统计走同一入口，
      所以「库里源文本有坏字符」与「成书里有坏字符」从此是两件事。"""
    ro = _import_reading_order()
    blocks: list[models.TextBlock] = []
    for row in storage.iter_effective_book(conn, document_id, body_only=True):
        page = int(row["page_number"])
        blocks.append(models.TextBlock(
            page_number=page,
            block_id=row["block_id"],
            original_text=row["effective_text"],
            bbox=models.TextBlock.parse_bbox(row.get("bbox")),
            confidence=row["confidence"],
            source_type=row["source_type"] or "textlayer",
            block_kind=row["block_kind"] or "body",
            order_index=int(row["order_index"] or 0),
            lang_hint=row["lang_hint"],
        ))
    pairs = ro.paragraphs_with_anchors(blocks, join=join, stitch=stitch)
    out: list[tuple[str, str]] = []
    for text, anchor in pairs:
        text = reflow_output.sanitize_derived_text(text)
        if text:
            out.append((text, anchor))
    return out


def chapters_from_db(conn, document_id: str, para_anchors: list[tuple[str, str]],
                     *, mode: str = "auto") -> list[models.Chapter]:
    """Split *para_anchors* into chapters, using the persisted PDF outline.

    ★ 书签必须从 DB 读（``storage.get_bookmarks``，analyze 阶段落的快照），
      不能省 —— 省了 ``build_chapters`` 就永远走启发式，有书签的书会分错章。
    ★ ``page_para_index`` 必须用 :func:`reading_order.page_index_from_anchors`
      从**这一份** para_anchors 反推，不能拿原始块再算一遍：段落缝合/合并行数
      会改变段落条数，两份算法一旦不一致，每个章节边界都会错位。"""
    ro = _import_reading_order()
    bookmarks = storage.get_bookmarks(conn, document_id)
    page_para_index = ro.page_index_from_anchors(para_anchors) if bookmarks else None
    return chapter_detector.build_chapters(
        para_anchors, mode=mode, bookmarks=bookmarks or None,
        page_para_index=page_para_index)


# ---------------------------------------------------------------------------
# EPUB
# ---------------------------------------------------------------------------

# Kindle / 水墨屏友好：只用相对单位；无固定宽度、无绝对定位。
# 首章标题用 .chapter-first-heading 取消 page-break-before（否则阅读器首页前插空页）。
# CSS 本体挪到 reflow_output.KINDLE_CSS（与段落 ID / 视觉模式同层维护），
# 这里保留旧常量名做别名，老调用方不受影响。
_CSS_TEXT = reflow_output.KINDLE_CSS

_COVER_CANDIDATES = ("cover.jpg", "cover.png")  # cover.py 的两种落盘名

#: structured 模式下整页图像 appendix 的文件名（不算章节，QC/桥接都会跳过它）
_VISUAL_FILE_NAME = "visual.xhtml"


def _heading_tag(level: int) -> str:
    return f"h{min(3, max(1, int(level or 1)))}"


def _oneline(text: str) -> str:
    return " ".join((text or "").split())


def _chapter_xhtml(ch: Chapter, first: bool, base_title: Optional[str] = None, *,
                   ids: Optional[list[str]] = None,
                   pages: Optional[list[Optional[int]]] = None,
                   page_images: Optional[dict[int, str]] = None) -> str:
    """One chapter's body HTML — every text node passes html.escape.

    章节守恒要求标题段落仍留在 ``ch.paragraphs`` 里（它是输入段落之一），
    但渲染时若首个段落就是章标题本身，则跳过它——标题已经以 ``<h1>`` 形式
    呈现，避免重复行（不影响 DB/章节守恒，只影响这一层派生排版）。
    ``base_title`` 用于 split_long_chapter 之后的子章：它们的标题带
    「（i/n）」后缀，但正文首段仍是原标题。

    ``ids`` / ``pages`` 与 ``ch.paragraphs`` 平行（reflow_output 分配的稳定
    段落 ID / 0 基页号）；``page_images`` 是「页 → 相对 href」，在页界插图。
    渲染本体在 :func:`reflow_output.render_chapter_xhtml`。"""
    return reflow_output.render_chapter_xhtml(
        ch, first, base_title=base_title, ids=ids, pages=pages,
        page_images=page_images)


def _build_toc(entries: list[tuple[object, Chapter]]) -> tuple:
    """Turn (EpubHtml, Chapter) pairs into ebooklib's nested toc tuple.

    ★ 导航树**最多两层**（reflow_output.build_toc 硬上限）：一级章置顶，
      level ≥ 2 全部折进最近一个一级章的子层；level 3+ 的标题仍以 ``<h3>``
      留在正文里，只是不再下钻导航树。"""
    return reflow_output.build_toc(entries)


def _chapters_from_rows(rows: list[dict],
                        para_anchors: list[tuple[str, str]], *,
                        prune: bool = True) -> list[Chapter]:
    """Rebuild ``Chapter`` objects from persisted chapter rows (缺陷 1 / R10).

    章节表只存标题/层级/页号/**锚点**，正文段落从不落库（DESIGN §7.6：段落重组
    是 build 期派生视图）。所以复原章节必须拿**当前**这份段落列表按 ``first_block``
    锚点重新定位切点：

    * 锚点命中 → 该段落下标；
    * 锚点失效（块被重新提取过、或 ``stitch`` 开关换了导致段落数变化）→
      钳制到「锚点所在页的首段」，再退化为前一章的起点，并 ``emit_log(..., "warn")``；
    * 起点序列强制单调不减且落在 ``[0, n]`` → 每个段落恰好属于一章，
      **段落守恒**（无遗漏、无重复）。

    这条路径让 ``--from-review`` 只跑 epub 阶段时也能拿到正确章节，并且尊重
    用户手工调整过的章节（``source='manual'``）——直接重算会把它丢掉。
    """
    if not rows or not para_anchors:
        return []

    def _to_int(value: object, default: int = 0) -> int:
        """SQLite 是动态类型：脏值按默认值处理，绝不让建书因为一行坏数据崩掉。"""
        try:
            return int(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return default

    n = len(para_anchors)
    pos: dict[str, int] = {}
    for i, (_text, anchor) in enumerate(para_anchors):
        pos.setdefault(str(anchor), i)
    # 页→段落映射必须由这一份列表反推（R6），另算一遍会让每个章节边界错位
    page_index = _import_reading_order().page_index_from_anchors(para_anchors)

    def _locate(anchor: object, page_start: object, prev: int) -> tuple[int, bool]:
        key = str(anchor or "")
        if key in pos:
            return pos[key], True
        head = key.split(":", 1)[0].strip()
        try:
            page = int(head)
        except ValueError:
            page = _to_int(page_start, 0)
        if 0 <= page < len(page_index):
            return int(page_index[page]), False
        return prev, False

    starts: list[int] = []
    prev = 0
    for k, row in enumerate(rows):
        start, exact = _locate(row.get("first_block"), row.get("page_start"), prev)
        if not exact:
            models.emit_log(
                f"章节「{row.get('title') or '?'}」的锚点 "
                f"{row.get('first_block')!r} 在当前段落列表中找不到，"
                f"已钳制到最近位置", "warn")
        if k == 0 and start > 0:
            # 首章必须从第 0 段开始：锚点若落在更后面，para_anchors[:start] 就没人承接，
            # 头部段落会被**静默丢掉**（页号合法但块已不存在的失效锚点最容易踩到）。
            models.emit_log(
                f"首章「{row.get('title') or '?'}」的锚点落在第 {start} 段，"
                f"已改从第 1 段起以保证段落全部保留", "warn")
            start = 0
        prev = min(max(int(start), prev), n)  # 单调不减 + 范围钳制
        starts.append(prev)

    chapters: list[Chapter] = []
    for k, row in enumerate(rows):
        begin, end = starts[k], (starts[k + 1] if k + 1 < len(starts) else n)
        chapters.append(Chapter(
            title=reflow_output.sanitize_derived_text(str(row.get("title") or "")),
            level=max(1, _to_int(row.get("level"), 1) or 1),
            paragraphs=[t for t, _a in para_anchors[begin:end]],
            page_start=max(0, _to_int(row.get("page_start"), 0)),
            first_block=row.get("first_block"),
            source=str(row.get("source") or "heuristic"),
        ))
    # 行里有空章（旧库/锚点重合的相邻行）也折叠——渲染层与 QC 用同一规则，
    # 「EPUB 不生成空 XHTML」的守恒保证不依赖 chapters 表是否新鲜。
    # QC 统计传 prune=False：空章必须先留痕（empty_chapters）再由渲染层折叠。
    return chapter_detector.prune_empty_chapters(chapters) if prune else chapters


def _chapters_preferring_rows(conn, document_id: str,
                              para_anchors: list[tuple[str, str]], *,
                              mode: str = "auto") -> list[Chapter]:
    """DB ``chapters`` 表 vs 按 ``mode`` 重算 —— 谁赢（R15）。

    规则只有两条，且必须对 :func:`build_epub` / :func:`build_txt` **完全一致**，
    否则同一本书的 EPUB 与 TXT 会章节不同：

    * 行里有 ``source='manual'`` → **无条件**沿用 DB（人工调整过的章节绝不能被
      一次重算悄悄丢掉，``--from-review`` 只跑 epub 阶段就靠这条，缺陷 1）。
    * 否则 ``mode=='auto'`` → 沿用 DB（auto 的语义就是「用 pipeline 已经定下来的结果」）。
    * 否则（用户显式给了 ``none``/``bookmark``/``heuristic`` 之类）→ **按 mode 重算**。
      显式模式是用户指令，不能被库里上一次跑的残留静默覆盖 —— 覆盖的表现是
      「我明明传了 --chapters none，出来的书还是 4 章」。
    """
    rows = storage.list_chapters(conn, document_id)
    if rows and (any(str(r.get("source")) == "manual" for r in rows)
                 or str(mode or "auto") == "auto"):
        # 不在这里折叠：空章导航要归首个有效后代，折叠统一由 build_epub/
        # build_txt 的渲染层做（同一过滤规则，EPUB 与 TXT 章节仍一致）。
        chapters = _chapters_from_rows(rows, para_anchors, prune=False)
        if chapters:
            models.emit_log(f"沿用库中已存章节：{len(chapters)} 章", "info")
            return chapters
    return chapters_from_db(conn, document_id, para_anchors, mode=mode)


def build_epub(conn, cfg, document_id: str, out_path, *,
               chapters: Optional[list[Chapter]] = None) -> Path:
    """Build an EPUB from the DB (effective text) → ``out_path``; returns Path.

    ``cfg`` is a :class:`document_processing.config.DocConfig` (duck-typed:
    title/author/language/chapters/join_lines/stitch_paragraphs/
    chapter_split_chars/pdf/resolved_workdir).  Metadata mapping per DESIGN
    §7.8; cover picked up from ``<workdir>/cover.jpg|png`` when present
    (missing → silently skipped).

    章节来源优先级（缺陷 1 / R15）：
      ① 显式传入 ``chapters``（pipeline 的 chapters 阶段产物，避免算两遍）；
      ② DB ``chapters`` 表（:func:`_chapters_preferring_rows`，含 ``source='manual'``
         的人工章节，``--stage epub`` / ``--from-review`` 续跑走这条）；
      ③ :func:`chapters_from_db`（读书签快照按 ``cfg.chapters`` 重新分章）。
      ②/③ 谁赢由 :func:`_chapters_preferring_rows` 决定，``build_txt`` 用同一函数。

    视觉模式（``cfg.visual_mode``，旧配置缺属性 = ignore，行为与历史版本一致）：
      * ``ignore`` —— 纯文字（默认）；
      * ``images`` —— 有插图的页在页界嵌入渲染图（``workdir/render/page_*.png``）；
      * ``structured`` —— 再补整页扫描页（无正文的页落到 ``visual.xhtml`` appendix）。
    稳定段落 ID：``chapters=None`` 路径手里有锚点 → ``pa-{page}-{block_id}``；
    显式传入 chapters 的路径不为 ID 重读全书 → 内容派生 ``px-{sha1[:10]}``。
    两组 ID 都只依赖内容/源块，重建必得同一结果（book_maker 双语对齐、QC 用）。
    """
    from ebooklib import epub  # 核心依赖，但保持模块导入轻量

    out = Path(str(out_path)).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)

    doc_row = storage.get_document(conn, document_id) or {}

    para_anchors: Optional[list[tuple[str, str]]] = None
    if chapters is None:
        # 只有自己算章节时才需要全书段落；编排层传进来时它们已经在内存里了，
        # 再读一遍全书既浪费也可能与 chapters 阶段用了不同的 join/stitch 设置。
        para_anchors = paragraphs_from_db(
            conn, document_id, join=bool(cfg.join_lines),
            stitch=bool(getattr(cfg, "stitch_paragraphs", True)))
        if not para_anchors:
            models.emit_log("文档正文为空，EPUB 将只含占位章节", "warn")
        chapters = _chapters_preferring_rows(
            conn, document_id, para_anchors, mode=cfg.chapters)
    elif not any(ch.paragraphs for ch in chapters):
        models.emit_log("文档正文为空，EPUB 将只含占位章节", "warn")
    # (章, 原标题) 对：split_long_chapter 会把标题改成「原（i/n）」，渲染去重需要原标题
    render_all: list[tuple[Chapter, str]] = [(ch, ch.title) for ch in chapters]
    # spine 硬保证：零段落空章不进渲染列表（调用方传入的 chapters 也一样）。
    # 空章折叠不减任何段落，守恒与稳定 ID 都不受影响；导航条目保留，
    # 指向首个有效后代（其后第一个非空章）的文件。
    pruned = [(ch, base) for ch, base in render_all if ch.paragraphs]
    if len(pruned) != len(render_all):
        models.emit_log(
            f"渲染层折叠 {len(render_all) - len(pruned)} 个零段落空章"
            "（导航归首个有效后代，不生成空 XHTML）", "info")
    first_nonempty_after: list[int] = []
    pi = 0
    for ch, _base in render_all:
        first_nonempty_after.append(pi)
        if ch.paragraphs:
            pi += 1
    render = pruned
    first_part: list[int] = []
    if int(cfg.chapter_split_chars or 0) > 0:
        split: list[tuple[Chapter, str]] = []
        for ch, base in render:
            first_part.append(len(split))
            for part in chapter_detector.split_long_chapter(ch, int(cfg.chapter_split_chars)):
                split.append((part, base))
        render = split
    else:
        first_part = list(range(len(render)))
    if not render:  # 极端兜底：空书也要是可打开的合法 EPUB
        only = Chapter(title="全文", source="single")
        render = [(only, only.title)]
        first_part = [0]
    chapters = [ch for ch, _ in render]
    # 稳定段落 ID + 每段页号（锁步对不上时 reflow_output 会整体退回内容派生 ID）
    para_ids, para_pages = reflow_output.assign_paragraph_ids(chapters, para_anchors)

    book = epub.EpubBook()
    book.set_identifier(document_id)
    title = cfg.title or doc_row.get("title") or (
        Path(str(cfg.pdf)).stem if getattr(cfg, "pdf", "") else "") or document_id
    book.set_title(title)
    lang = language_to_epub(cfg.language or doc_row.get("language"))
    if lang:  # 未知语言 → 不调 set_language（DESIGN §7.8：避免 Calibre 报错）
        book.set_language(lang)
    author = cfg.author or doc_row.get("author")
    if author:
        book.add_author(author)

    css = epub.EpubItem(uid="main_css", file_name="style/main.css",
                        media_type="text/css", content=_CSS_TEXT.encode("utf-8"))
    book.add_item(css)

    try:
        workdir = Path(str(cfg.resolved_workdir()))
    except Exception:
        workdir = None
    if workdir is not None:
        for name in _COVER_CANDIDATES:
            cp = workdir / name
            if cp.is_file():
                try:
                    book.set_cover(name, cp.read_bytes())
                    models.emit_log(f"已嵌入封面：{cp.name}", "info")
                except Exception as exc:
                    models.emit_log(f"封面嵌入失败（跳过，不影响成书）：{exc}", "warn")
                break

    # -- 视觉模式：页级渲染图嵌入（ignore 模式零开销，旧行为） ----------------
    visual_mode = reflow_output.resolve_visual_mode(cfg)
    page_entries: list[dict] = []
    if visual_mode in ("images", "structured") and workdir is not None:
        page_entries = reflow_output.collect_page_images(
            conn, document_id, workdir, visual_mode)
        missing = [e for e in page_entries if not e["exists"]]
        if missing:
            models.emit_log(
                f"视觉模式 {visual_mode}：{len(missing)} 页的渲染图尚未生成"
                f"（workdir/render/page_*.png），这些页暂不入书", "warn")
    for e in page_entries:
        if not e["exists"]:
            continue
        media = reflow_output.media_type_for(e["path"])
        if media is None:
            continue
        try:
            book.add_item(epub.EpubItem(
                uid=f"img-p{int(e['page']):04d}", file_name=e["href"],
                media_type=media, content=Path(str(e["path"])).read_bytes()))
            e["embedded"] = True
        except OSError as exc:
            models.emit_log(f"插图读取失败（跳过第 {e['page'] + 1} 页）：{exc}", "warn")
    covered_pages = {p for row in para_pages for p in row if p is not None}
    inline_images = {e["page"]: e["href"] for e in page_entries
                     if e.get("embedded") and e["page"] in covered_pages}

    entries: list[tuple[object, Chapter]] = []
    for i, (ch, base_title) in enumerate(render):
        item = epub.EpubHtml(title=ch.title, file_name=f"chap_{i:04d}.xhtml",
                             media_type="application/xhtml+xml")
        item.content = _chapter_xhtml(
            ch, first=(i == 0), base_title=base_title,
            ids=para_ids[i], pages=para_pages[i],
            page_images=inline_images or None).encode("utf-8")
        item.add_item(css)
        book.add_item(item)
        entries.append((item, ch))
    appendix = [e for e in page_entries
                if e.get("embedded") and e["page"] not in covered_pages]
    if appendix:
        # 没有正文覆盖的页（整页扫描/纯图页）无法插进正文流 → visual.xhtml appendix
        item = epub.EpubHtml(title="图像页", file_name=_VISUAL_FILE_NAME,
                             media_type="application/xhtml+xml")
        item.content = reflow_output.render_visual_pages_xhtml(
            "图像页", appendix).encode("utf-8")
        item.add_item(css)
        book.add_item(item)
        entries.append((item, Chapter(title="图像页", level=1, source="single")))
        models.emit_log(f"视觉模式 {visual_mode}：{len(appendix)} 页整页图像入 appendix",
                        "info")

    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav"] + [item for item, _ in entries]
    # TOC 在原章序上重建：非空章照常；被折叠的空章标题保留，链接归首个有效后代
    toc_entries: list[tuple[object, Chapter]] = []
    for k, (ch, _base) in enumerate(render_all):
        desc = first_nonempty_after[k]
        if desc >= len(pruned):
            continue  # 其后已无非空章可承接，无导航目标
        if ch.paragraphs:
            toc_entries.append(entries[first_part[desc]])
        else:
            # 不能复用后代的 EpubHtml 条目（nav/NCX 直接读 item.title，
            # 标题会变成后代的）；用独立 Link 保留空章自己的标题。
            href = entries[first_part[desc]][0].file_name
            toc_entries.append((epub.Link(href, ch.title, uid=f"folded-{k:04d}"), ch))
    if appendix:
        toc_entries.append(entries[-1])  # 图像页 appendix 照常入导航
    book.toc = _build_toc(toc_entries or entries)   # 导航树硬上限两层；更深标题留在正文

    epub.write_epub(str(out), book)
    models.emit_log(
        f"EPUB 已生成：{out.name}（{len(chapters)} 章，"
        f"{sum(len(c.paragraphs) for c in chapters)} 段，视觉模式 {visual_mode}）",
        "info")
    return out


# ---------------------------------------------------------------------------
# TXT
# ---------------------------------------------------------------------------


def build_txt(conn, document_id: str, out_path, *, join: bool = True,
              stitch: bool = True, mode: str = "auto",
              chapters: Optional[list[Chapter]] = None) -> Path:
    """Plain-text export (no Calibre needed).  Chapter titles get a blank line
    before them; paragraphs are separated by blank lines; UTF-8.

    ★ R15：``join`` / ``stitch`` / ``mode`` / ``chapters`` 必须与建 EPUB 时**一致**，
    否则同一本书的 TXT 与 EPUB 会分段不同、章节不同。pipeline 一律显式传
    ``cfg.join_lines`` / ``cfg.stitch_paragraphs`` / ``cfg.chapters`` 以及 chapters
    阶段的产物；``chapters=None`` 时才自己从 DB 复原 —— 走与 :func:`build_epub`
    同一个 :func:`_chapters_preferring_rows`，所以显式 ``mode`` 一定会生效
    （不会被库里上一次的残留章节静默覆盖）。
    （``chapter_split_chars`` 的长章切分是 EPUB 导航层的事，TXT 保持未切分的整章。）
    """
    para_anchors = paragraphs_from_db(conn, document_id, join=join, stitch=stitch)
    if chapters is None:
        chapters = _chapters_preferring_rows(conn, document_id, para_anchors,
                                             mode=mode)
    chapters = [ch for ch in chapters if ch.paragraphs]  # 与 EPUB 同一空章折叠规则
    if not chapters:
        chapters = [Chapter(title="全文", source="single",
                            paragraphs=[t for t, _ in para_anchors])]
    chunks: list[str] = []
    for ch in chapters:
        paras = ch.paragraphs
        # 与 _chapter_xhtml 相同：首段若就是章标题，只保留标题行，避免重复
        if paras and _oneline(paras[0]) == _oneline(ch.title):
            paras = paras[1:]
        body = "\n\n".join(paras)
        chunks.append(f"{ch.title}\n\n{body}" if body else ch.title)
    out = Path(str(out_path)).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n\n".join(chunks) + "\n", encoding="utf-8")
    models.emit_log(f"TXT 已生成：{out.name}（{len(chunks)} 节）", "info")
    return out


# ---------------------------------------------------------------------------
# Self-test entry (run: python document_processing/ebook_builder.py)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import tempfile
    import warnings
    warnings.simplefilter("ignore")

    print("# ebook_builder.py self-test", file=sys.stderr)

    # 分析层可能尚未交付 → 注入最小替身（生产路径不使用这段；脚本模式下
    # _import_reading_order 的后备分支查找顶层 'reading_order'）
    try:
        import reading_order  # noqa: F401
        print("#   reading_order 已存在，使用真实实现", file=sys.stderr)
    except ImportError:
        import types as _types

        fake = _types.ModuleType("reading_order")

        def blocks_to_paragraphs(blocks, *, join=True, stitch=False):  # noqa: D103
            return [" ".join(str(b.original_text).split())
                    for b in sorted(blocks, key=lambda x: (x.order_index, x.block_id))
                    if str(b.original_text).strip()]

        def paragraphs_with_anchors(blocks, *, join=True, stitch=False):  # noqa: D103
            return [(t, f"{b.page_number}:{b.block_id}")
                    for t, b in zip(blocks_to_paragraphs(blocks, join=join),
                                    [b for b in sorted(blocks, key=lambda x: (x.order_index, x.block_id))
                                     if str(b.original_text).strip()])]

        def page_index_from_anchors(pairs):  # noqa: D103
            per_page: dict[int, int] = {}
            for _t, a in pairs:
                p = int(str(a).split(":", 1)[0])
                per_page[p] = per_page.get(p, 0) + 1
            out, running = [], 0
            for p in range(max(per_page) + 1) if per_page else []:
                out.append(running)
                running += per_page.get(p, 0)
            return out

        fake.blocks_to_paragraphs = blocks_to_paragraphs
        fake.paragraphs_with_anchors = paragraphs_with_anchors
        fake.page_index_from_anchors = page_index_from_anchors
        sys.modules.setdefault("reading_order", fake)
        sys.modules.setdefault("document_processing.reading_order", fake)
        print("#   reading_order 未就绪，本次自测使用最小替身", file=sys.stderr)

    from config import DocConfig  # 脚本模式；包模式为 .config

    with tempfile.TemporaryDirectory() as td:
        cfg = DocConfig(doc_root=td, doc_id="selftest-doc", title="雾中来信（自测）",
                        author="测试作者", language="zh", chapters="auto")
        cfg.ensure_dirs()
        conn = storage.open_db(cfg.db_path())
        storage.create_document(conn, doc_id="selftest-doc", source_pdf="x.pdf",
                                workdir=cfg.resolved_workdir(),
                                output_dir=cfg.resolved_output_dir())
        blocks = [
            models.TextBlock(0, "p0000b000", "第一章 起风", confidence=1.0),
            models.TextBlock(0, "p0000b001", "风从河面刮过来，带着湿气。", confidence=1.0),
            models.TextBlock(0, "p0000b002", "《雾中来信》 · 测试版", confidence=1.0, block_kind="header"),
            models.TextBlock(1, "p0001b000", "第二章 落雨", confidence=1.0),
            models.TextBlock(1, "p0001b001", "雨点敲在窗上，像有人在试探。", confidence=1.0),
            models.TextBlock(1, "p0001b002", "- 2 -", confidence=1.0, block_kind="footer"),
        ]
        storage.insert_blocks(conn, blocks, "selftest-doc")
        for page in (0, 1):
            storage.upsert_page_state(conn, "selftest-doc", page, page_kind="text")

        out = build_epub(conn, cfg, "selftest-doc", cfg.resolved_output_dir() / "self.epub")
        txt = build_txt(conn, "selftest-doc", cfg.resolved_output_dir() / "self.txt")
        print(f"#   built: {out} ({out.stat().st_size} bytes), {txt}", file=sys.stderr)

        from ebooklib import epub, ITEM_DOCUMENT
        from lxml import html as _lhtml

        def _collect(path):
            book = epub.read_epub(str(path))
            got_titles, got_ids = [], []
            for it in book.get_items_of_type(ITEM_DOCUMENT):
                if not it.get_name().startswith("chap_"):
                    continue
                # 注意：get_body_content() 返回无编码声明的 UTF-8 字节 → 先 decode 再 parse
                tree = _lhtml.fromstring(it.get_body_content().decode("utf-8"))
                h = tree.xpath("//*[local-name()='h1' or local-name()='h2' or local-name()='h3']")
                got_titles.append(h[0].text_content() if h else "")
                got_ids.append([p.get("id") for p in tree.xpath("//*[local-name()='p']")])
            return got_titles, got_ids, len(book.toc)

        titles, para_ids, toc_count = _collect(out)
        print(f"#   反读章节标题: {titles}", file=sys.stderr)
        print(f"#   反读段落 ID: {para_ids}", file=sys.stderr)
        print(f"#   反读目录数: {toc_count}", file=sys.stderr)
        assert titles == ["第一章 起风", "第二章 落雨"], titles
        assert toc_count == 2, toc_count
        flat = [i for row in para_ids for i in row]
        assert flat and all(i and i.startswith("pa-") for i in flat), flat
        assert len(set(flat)) == len(flat), "段落 ID 必须唯一"
        # 重建必得同一批 ID（稳定可重复）
        build_epub(conn, cfg, "selftest-doc", cfg.resolved_output_dir() / "self.epub")
        _t2, para_ids2, _n2 = _collect(out)
        assert para_ids2 == para_ids, "重建后的段落 ID 必须完全一致"
        print("#   段落 ID 稳定可重复 ✓", file=sys.stderr)
        conn.close()
    print("# OK", file=sys.stderr)
