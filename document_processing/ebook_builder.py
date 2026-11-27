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

import html
import sys
from pathlib import Path
from typing import Optional

try:
    from . import chapter_detector, models, storage
except ImportError:  # 直接以脚本方式运行（python document_processing/ebook_builder.py）
    import chapter_detector  # type: ignore[no-redef]
    import models  # type: ignore[no-redef]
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
    一次调用覆盖全书（而非逐页），版心左右边界的分位统计才可信。"""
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
    return ro.paragraphs_with_anchors(blocks, join=join, stitch=stitch)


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
_CSS_TEXT = """body { margin: 0; padding: 0; }
p { line-height: 1.6; margin: 0.8em 0; text-indent: 2em; }
h1, h2, h3 { line-height: 1.2; page-break-before: always; page-break-after: avoid; }
h1.chapter-first-heading, h2.chapter-first-heading, h3.chapter-first-heading { page-break-before: avoid; }
img { max-width: 100%; }
"""

_COVER_CANDIDATES = ("cover.jpg", "cover.png")  # cover.py 的两种落盘名


def _heading_tag(level: int) -> str:
    return f"h{min(3, max(1, int(level or 1)))}"


def _oneline(text: str) -> str:
    return " ".join((text or "").split())


def _chapter_xhtml(ch: Chapter, first: bool, base_title: Optional[str] = None) -> str:
    """One chapter's body HTML — every text node passes html.escape.

    章节守恒要求标题段落仍留在 ``ch.paragraphs`` 里（它是输入段落之一），
    但渲染时若首个段落就是章标题本身，则跳过它——标题已经以 ``<h1>`` 形式
    呈现，避免重复行（不影响 DB/章节守恒，只影响这一层派生排版）。
    ``base_title`` 用于 split_long_chapter 之后的子章：它们的标题带
    「（i/n）」后缀，但正文首段仍是原标题。"""
    tag = _heading_tag(ch.level)
    cls = f' class="{tag} chapter-first-heading"' if first else ""
    esc_title = html.escape(ch.title, quote=False)
    parts = [f"<{tag}{cls}>{esc_title}</{tag}>"]
    paras = ch.paragraphs
    title_forms = {_oneline(ch.title)}
    if base_title:
        title_forms.add(_oneline(base_title))
    if paras and _oneline(paras[0]) in title_forms:
        paras = paras[1:]
    for p in paras:
        parts.append(f"<p>{html.escape(p, quote=False)}</p>")
    return "<html><body>" + "".join(parts) + "</body></html>"


def _build_toc(entries: list[tuple[object, Chapter]]) -> tuple:
    """Turn (EpubHtml, Chapter) pairs into ebooklib's nested toc tuple.

    Level-1 items are top-level; the first level-≥2 item folds its parent
    into ``(parent, [children...])`` (ebooklib's nested-toc convention,
    verified against 0.18's ``_create_section``)."""
    nodes: list[list] = []  # [item, children|None]
    for item, ch in entries:
        level = int(ch.level or 1)
        if level <= 1 or not nodes:
            nodes.append([item, None])
        else:
            if nodes[-1][1] is None:
                nodes[-1][1] = []
            nodes[-1][1].append(item)
    return tuple(n[1] and (n[0], n[1]) or n[0] for n in nodes)


def _chapters_from_rows(rows: list[dict],
                        para_anchors: list[tuple[str, str]]) -> list[Chapter]:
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
            title=str(row.get("title") or ""),
            level=max(1, _to_int(row.get("level"), 1) or 1),
            paragraphs=[t for t, _a in para_anchors[begin:end]],
            page_start=max(0, _to_int(row.get("page_start"), 0)),
            first_block=row.get("first_block"),
            source=str(row.get("source") or "heuristic"),
        ))
    return chapters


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
        chapters = _chapters_from_rows(rows, para_anchors)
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
    """
    from ebooklib import epub  # 核心依赖，但保持模块导入轻量

    out = Path(str(out_path)).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)

    doc_row = storage.get_document(conn, document_id) or {}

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
    render: list[tuple[Chapter, str]] = [(ch, ch.title) for ch in chapters]
    if int(cfg.chapter_split_chars or 0) > 0:
        split: list[tuple[Chapter, str]] = []
        for ch, base in render:
            for part in chapter_detector.split_long_chapter(ch, int(cfg.chapter_split_chars)):
                split.append((part, base))
        render = split
    if not render:  # 极端兜底：空书也要是可打开的合法 EPUB
        only = Chapter(title="全文", source="single")
        render = [(only, only.title)]
    chapters = [ch for ch, _ in render]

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

    entries: list[tuple[object, Chapter]] = []
    for i, (ch, base_title) in enumerate(render):
        item = epub.EpubHtml(title=ch.title, file_name=f"chap_{i:04d}.xhtml",
                             media_type="application/xhtml+xml")
        item.content = _chapter_xhtml(ch, first=(i == 0), base_title=base_title).encode("utf-8")
        item.add_item(css)
        book.add_item(item)
        entries.append((item, ch))

    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav"] + [item for item, _ in entries]
    book.toc = _build_toc(entries)

    epub.write_epub(str(out), book)
    models.emit_log(
        f"EPUB 已生成：{out.name}（{len(chapters)} 章，{sum(len(c.paragraphs) for c in chapters)} 段）",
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
        back = epub.read_epub(str(out))
        # 注意：get_body_content() 返回无编码声明的 UTF-8 字节 → 必须先 decode 再 parse
        titles = []
        for it in back.get_items_of_type(ITEM_DOCUMENT):
            if it.get_name().startswith("chap_"):
                tree = _lhtml.fromstring(it.get_body_content().decode("utf-8"))
                h = tree.xpath("//*[local-name()='h1' or local-name()='h2' or local-name()='h3']")
                titles.append(h[0].text_content() if h else "")
        print(f"#   反读章节标题: {titles}", file=sys.stderr)
        print(f"#   反读目录数: {len(back.toc)}", file=sys.stderr)
        assert titles == ["第一章 起风", "第二章 落雨"], titles
        assert len(back.toc) == 2
        conn.close()
    print("# OK", file=sys.stderr)
