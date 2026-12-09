"""Reading order, order confidence, and line/paragraph re-flow.

The geometric half lives in ``layout_analyzer.py``; this module turns a page's
blocks into a **sequence** and turns each block's hard-wrapped lines back into
flowing text (DESIGN 7.3 step 3-5 and 7.6).

Two confidence numbers on purpose:

* ``LayoutInfo.confidence`` — how believable the *column/vertical* reading is.
* :func:`order_confidence` — how believable the *final sequence* is, which also
  weighs bbox overlap, cross-page column inconsistency and block-count
  explosions.  ``< NEEDS_REVIEW_THRESHOLD`` marks the page for human review
  (DESIGN 7.3 step 5) instead of silently producing a garbled book.

Everything here is a pure function over ``TextBlock`` lists: the re-flowed
paragraphs are a **derived view** computed at build time and are never written
back to ``ocr_blocks.original_text`` (DESIGN 7.6, hard requirement #7).
"""

from __future__ import annotations

import os
import re
import sys
from typing import Iterable, Optional, Sequence

try:
    from . import layout_analyzer, models
except ImportError:  # 直接以脚本方式运行（python document_processing/reading_order.py）
    import layout_analyzer  # type: ignore[no-redef]
    import models  # type: ignore[no-redef]

LayoutInfo = layout_analyzer.LayoutInfo

# DESIGN 7.3 step 5：order_confidence 低于此值的页面必须进人工检查队列
NEEDS_REVIEW_THRESHOLD = 0.6
# y 分带高度 = 行高中位数 × 此系数（DESIGN 7.3 step 3）
Y_BAND_FACTOR = 0.6
# 单页块数超过此值视为「块数异常」（与 layout_analyzer 同档）
MAX_BLOCKS_PER_PAGE = layout_analyzer.MAX_BLOCKS_PER_PAGE

# 句末标点（DESIGN 7.6：CJK 行尾没有它们就直接相连）
SENTENCE_ENDINGS_CJK = '。！？；…”’"\'）)】>》」〉'
SENTENCE_ENDINGS_LATIN = ".!?;:"
_SENTENCE_END_RE = re.compile(
    f"[{re.escape(SENTENCE_ENDINGS_CJK + SENTENCE_ENDINGS_LATIN)}]$",
)
# 段落分隔：join_lines 之后一个块内的段落用空行表示
_PARA_SPLIT_RE = re.compile(r"\n[ \t　]*\n")
# 行尾断字连字符（ASCII 连字符 / en-dash / U+2010 / U+2011）+ 软连字符 U+00AD。
# PDF 提取把排版断词落成「词干\xad\n词尾」，连回整词时软连字符必须摘掉，
# 否则 join 出「cen\xad trality」这种不可见断字点+真空格的伪词界。
_TRAILING_HYPHEN_RE = re.compile(r"[-–‐‑‑\xad]\s*$")


def _rect(block: models.TextBlock) -> Optional[tuple[float, float, float, float]]:
    bb = getattr(block, "bbox", None)
    if not bb:
        return None
    try:
        x0, y0, x1, y1 = (float(v) for v in bb[:4])
    except (TypeError, ValueError, IndexError):
        return None
    return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))


def ends_sentence(text: str) -> bool:
    """True when *text* stops on sentence-final punctuation (DESIGN 7.6 set)."""
    s = (text or "").rstrip()
    return bool(s) and bool(_SENTENCE_END_RE.search(s))


# ---------------------------------------------------------------------------
# Ordering
# ---------------------------------------------------------------------------


def band_height(layout: LayoutInfo) -> float:
    """y-band size for the sort key — never zero, even for empty pages."""
    line_h = float(getattr(layout, "median_line_height", 0.0) or 0.0)
    if line_h <= 0:
        line_h = layout_analyzer.DEFAULT_LINE_HEIGHT
    return max(1e-6, line_h * Y_BAND_FACTOR)


def sort_key(block: models.TextBlock, layout: LayoutInfo, tie: int = 0):
    """``(column_index, y_band, x_left, tie)`` — DESIGN 7.3 step 3.

    ``tie`` keeps the sort stable for identical geometry, and blocks **without**
    a bbox (some OCR engines) are pushed to the end of the page rather than
    guessed a position at (0, 0), which would put them above everything.
    """
    rect = _rect(block)
    if rect is None:
        return (sys.maxsize, sys.maxsize, 0.0, tie)
    column = layout.column_index_for_x((rect[0] + rect[2]) / 2.0)
    band = int(max(0.0, rect[1]) // band_height(layout))
    return (column, band, rect[0], tie)


def assign_order(
    blocks: list[models.TextBlock], layout: LayoutInfo,
) -> list[models.TextBlock]:
    """Rewrite ``order_index`` to a contiguous 0-based sequence (in place).

    Returns the same block objects sorted in reading order, so callers can use
    either the return value or the mutated input list.
    """
    ordered = sorted(
        enumerate(blocks), key=lambda pair: sort_key(pair[1], layout, pair[0]))
    for new_index, (_old_index, block) in enumerate(ordered):
        block.order_index = new_index
    return [block for _old_index, block in ordered]


def order_confidence(
    blocks: Sequence[models.TextBlock],
    layout: LayoutInfo,
    *,
    column_consistent: bool = True,
) -> float:
    """Confidence in the final block sequence, one of 1.0 / 0.8 / 0.5 / 0.2.

    * ``1.0`` single column, nothing overlapping
    * ``0.8`` two columns with a verified gutter
    * ``0.5`` columns inconsistent across pages / overlapping bboxes / table
      suspicion
    * ``0.2`` vertical CJK detected or an abnormal block count
    """
    placed = [b for b in blocks if _rect(b) is not None]
    if getattr(layout, "has_vertical_cjk", False) or layout_analyzer.detect_vertical_cjk(placed):
        return layout_analyzer.CONF_UNRELIABLE
    if len(placed) > MAX_BLOCKS_PER_PAGE:
        return layout_analyzer.CONF_UNRELIABLE
    if layout_analyzer.has_bbox_overlap(placed):
        return layout_analyzer.CONF_AMBIGUOUS
    if not column_consistent or getattr(layout, "table_suspicion", False):
        return layout_analyzer.CONF_AMBIGUOUS
    columns = int(getattr(layout, "columns", 1) or 1)
    best = (
        layout_analyzer.CONF_TWO_COLUMN
        if columns > 1 and getattr(layout, "gutter_x", None) is not None
        else layout_analyzer.CONF_SINGLE_COLUMN
    )
    # 版面本身已判读可疑时取更差的一档
    return float(min(best, float(getattr(layout, "confidence", best) or best)))


def needs_review(confidence: float) -> bool:
    """DESIGN 7.3 step 5 — pages below the threshold go to the review queue."""
    try:
        return float(confidence) < NEEDS_REVIEW_THRESHOLD
    except (TypeError, ValueError):
        return True


def apply_confidence(
    page: models.PageInfo,
    blocks: Sequence[models.TextBlock],
    layout: LayoutInfo,
    *,
    column_consistent: bool = True,
) -> models.PageInfo:
    """Write ``order_confidence`` / ``needs_review`` onto ``page`` (in place).

    Convenience for the pipeline's ``order`` stage: one call, both fields set,
    ready for ``storage.upsert_page_state``.
    """
    confidence = order_confidence(blocks, layout, column_consistent=column_consistent)
    page.order_confidence = confidence
    page.needs_review = needs_review(confidence)
    if page.needs_review:
        models.emit_log(
            f"第 {page.page_number + 1} 页阅读顺序置信度 {confidence:.1f} "
            f"低于 {NEEDS_REVIEW_THRESHOLD}，已标记为待人工检查",
            level="warn",
        )
    return page


# ---------------------------------------------------------------------------
# Line joining (DESIGN 7.6)
# ---------------------------------------------------------------------------


def _is_cjk_lang(lang: Optional[str]) -> bool:
    """True for the CJK codes models.guess_lang produces (plus ja/ko)."""
    return (lang or "").lower().split("-")[0] in ("zh", "ja", "ko", "zh-tw", "zht")


def _line_prefers_cjk(line: str, lang: Optional[str]) -> bool:
    """Script of a line: explicit ``lang_hint`` wins, else ``cjk_ratio`` decides."""
    if lang:
        return _is_cjk_lang(lang)
    return models.cjk_ratio(line) >= 0.5


def join_lines(text: str, lang: Optional[str] = None) -> str:
    """Un-wrap hard line breaks inside one block.

    Rules (DESIGN 7.6):

    * **CJK** — a line not ending in sentence punctuation is glued straight onto
      the next one with **no space** (Chinese has no word spaces).
    * **Latin** — lines are glued with one space.
    * **trailing hyphen** — the hyphen is dropped and the word re-joined
      (``hypo-`` + ``thesis`` → ``hypothesis``).
    * **blank line** — kept as a paragraph separator (``\\n\\n``); content is
      never discarded.

    ``lang`` accepts the ``models.guess_lang`` codes (``zh`` / ``zh-tw`` / ``en``
    / ``None``).  In CJK text a CJK sentence end followed by a Latin-initial
    line gets one space, so the two scripts do not fuse into one word.
    """
    if text is None:
        return ""
    raw_lines = str(text).split("\n")
    paragraphs: list[list[str]] = [[]]
    for line in raw_lines:
        stripped = line.strip()
        if not stripped:
            if paragraphs[-1]:
                paragraphs.append([])
            continue
        paragraphs[-1].append(stripped)
    paragraphs = [p for p in paragraphs if p]
    if not paragraphs:
        return ""

    out: list[str] = []
    for group in paragraphs:
        buf = group[0]
        for nxt in group[1:]:
            # 逐行判断脚本：中文书里引一段英文时，两个拉丁行之间仍要按拉丁规则加空格
            cjk = _line_prefers_cjk(buf, lang) and not (_ends_latin_word(buf) and _starts_latin(nxt))
            if not cjk and _TRAILING_HYPHEN_RE.search(buf):
                buf = _TRAILING_HYPHEN_RE.sub("", buf) + nxt
                continue
            if cjk:
                boundary = " " if (
                    ends_sentence(buf)
                    and models.cjk_ratio(buf) >= 0.5
                    and _starts_latin(nxt)
                ) else ""
                buf += boundary + nxt
            else:
                buf = buf.rstrip() + " " + nxt
        out.append(buf)
    return "\n\n".join(out)


def _starts_latin(text: str) -> bool:
    """First non-space character is an ASCII letter."""
    for ch in (text or ""):
        if ch.isspace():
            continue
        return ch.isascii() and ch.isalpha()
    return False


def _ends_latin_word(text: str) -> bool:
    """Last character is an ASCII letter or digit (i.e. not a CJK glyph)."""
    s = (text or "").rstrip()
    return bool(s) and s[-1].isascii() and (s[-1].isalpha() or s[-1].isdigit())


# ---------------------------------------------------------------------------
# Paragraphs
# ---------------------------------------------------------------------------


def _ordered(blocks: Iterable[models.TextBlock]) -> list[models.TextBlock]:
    """Blocks sorted by (page_number, order_index) — the storage read order."""
    return sorted(blocks, key=lambda b: (int(getattr(b, "page_number", 0) or 0),
                                        int(getattr(b, "order_index", 0) or 0)))


def _block_paragraphs(text: str, join: bool) -> list[str]:
    body = join_lines(text, None) if join else (text or "")
    parts = _PARA_SPLIT_RE.split(body) if body.strip() else []
    return [p.strip() for p in parts if p and p.strip()]


# ---------------------------------------------------------------------------
# 跨块段落缝合（build 期排版决策，opt-in；分析层语义不变）
# ---------------------------------------------------------------------------
# 为什么要有：相当多 PDF（fpdf2 生成物、部分扫描书）一个「块」就是一行。
# 严格执行「块内合并、块间只排序」会得到**每行一段**，成书在 Kindle 上不可读
# （夹具 sample_text.pdf 实测 34 段/页）。缝合只把「明显是被排版折断的一句话」
# 接回去：判据全部来自几何 + 标点，一个字都不改（硬性要求 #7），也不落库
# （DESIGN §7.6：重组是 build 期派生视图）。
#
# 缝合的充分条件（全部满足才缝）：
#   ① 上一片段不以句末标点结束            —— 句子没写完，是被折断的
#   ② 上一片段的块顶到右边距              —— 排版折行，不是作者分段
#   ③ 下一片段的块首行没有明显缩进        —— 缩进 = 新段落的强信号
#      （纯标点的「孤儿行」例外：它可能被排版挤到行中任意位置）
#   ④ 下一片段不是章标题                  —— 绝不把标题吞进上一段
#   ⑤ 上一片段不短于 STITCH_MIN_CHARS     —— 短行（标题/标签/诗句）不往后缝
#   ⑥ 只发生在「上一块的末片段」与「下一块的首片段」之间
#      —— 块内的空行分段是作者意图，永远不缝
# 注意 ⑤ 只约束上一片段：下一片段短恰恰是「被折断的尾巴」（'天回来的人。'），
# 是必须缝的情形，所以对它只做 ④ 的标题检查，不做长度检查。

STITCH_MIN_CHARS = 8          # 短于此的片段视为标题/标签/诗句，不缝
STITCH_MARGIN_FRAC = 0.03     # 右边距容差 = 版心宽 × 此系数（下限 4pt）
STITCH_INDENT_FRAC = 0.04     # 首行缩进阈值 = 版心宽 × 此系数（下限 6pt）
STITCH_MIN_BLOCKS = 8         # 块数少于此不做缝合（边距分位不可信）

# 纯标点片段：中文书排版把句末标点单独挤到下一行时会产生「。」「”」「）」这种
# 一行一块的孤儿。它一定属于上一段 —— 既不是标题也不是新段落。
_PUNCT_ONLY_RE = re.compile(
    "^[{0}\\s]+$".format(re.escape(
        SENTENCE_ENDINGS_CJK + SENTENCE_ENDINGS_LATIN
        + "，,、：:—–-…‥·\"“”'‘’（()）【[]{}《》〈〉「」『』~～!！?？.．"
    ))
)


def is_punctuation_only(text: str) -> bool:
    """True for fragments made entirely of punctuation/whitespace (``'。'``)."""
    t = (text or "").strip()
    return bool(t) and bool(_PUNCT_ONLY_RE.match(t))


def _quantile(values: Sequence[float], q: float) -> float:
    """Nearest-rank quantile (stdlib only; 列表已排序或很短，不必上 statistics)."""
    if not values:
        return 0.0
    xs = sorted(values)
    idx = min(len(xs) - 1, max(0, int(round(q * (len(xs) - 1)))))
    return float(xs[idx])


def text_margins(blocks: Sequence[models.TextBlock]) -> Optional[tuple[float, float]]:
    """``(left_margin, right_margin)`` = 版心左右边界（x0 的 2% / x1 的 98% 分位）。

    块太少（< ``STITCH_MIN_BLOCKS``）或没有可用 bbox 时返回 ``None`` —— 宁可
    不缝，也不要在边距不可信时乱缝。"""
    rects = [r for r in (_rect(b) for b in blocks) if r is not None]
    if len(rects) < STITCH_MIN_BLOCKS:
        return None
    left = _quantile([r[0] for r in rects], 0.02)
    right = _quantile([r[2] for r in rects], 0.98)
    if right - left < 20.0:      # 版心窄到不合理 => 不可信
        return None
    return left, right


def _title_classifier():
    """``chapter_detector.classify_title`` 的惰性转发（拿不到就返回 None）。

    惰性 import 是为了不让 reading_order 在模块加载期依赖 chapter_detector
    （后者是 build 期才用得到的上层模块）。"""
    try:
        try:
            from . import chapter_detector
        except ImportError:
            import chapter_detector  # type: ignore[no-redef]
        return chapter_detector.classify_title
    except Exception:
        return None


def looks_like_heading(text: str) -> bool:
    """True when *text* must never be swallowed into the previous paragraph."""
    t = (text or "").strip()
    if not t:
        return True
    classify = _title_classifier()
    if classify is not None:
        return classify(t) is not None
    # 兜底（chapter_detector 不可用时）：短且不以句末标点结束 => 当标题看待
    return len(t) <= 30 and not ends_sentence(t)


def should_stitch(
    prev: str, nxt: str, *,
    prev_rect: Optional[tuple[float, float, float, float]],
    nxt_rect: Optional[tuple[float, float, float, float]],
    margins: Optional[tuple[float, float]],
) -> bool:
    """Judge one candidate seam — see the ⑥ conditions in the block comment."""
    if margins is None or prev_rect is None or nxt_rect is None:
        return False
    if not prev or not nxt:
        return False
    # 孤儿标点：中文排版会把句末标点单独挤成一行（'。' / '”' / '的眼睛。'）。
    # 它一定属于上一段，而且它的 x0 可能落在行中任意位置，所以对它跳过缩进判据。
    orphan_punct = is_punctuation_only(nxt)
    if len(prev) < STITCH_MIN_CHARS:
        return False                      # ⑤ 上一片段太短 => 标题/标签/诗句/表格单元
    if ends_sentence(prev):
        return False                      # ①
    if looks_like_heading(nxt):
        return False                      # ④（不论长短都查，短标题也在内）
    left, right = margins
    width = max(1.0, right - left)
    if prev_rect[2] < right - max(4.0, width * STITCH_MARGIN_FRAC):
        return False                      # ②
    if not orphan_punct and nxt_rect[0] > left + max(6.0, width * STITCH_INDENT_FRAC):
        return False                      # ③
    return True


def paragraphs_with_source(
    blocks: Sequence[models.TextBlock],
    *,
    join: bool = True,
    body_only: bool = False,
    stitch: bool = False,
) -> list[tuple[str, models.TextBlock]]:
    """``(paragraph, source_block)`` pairs — the raw material for anchors.

    ``body_only`` drops everything the header/footer pass labelled as
    non-body; it defaults to ``False`` because filtering is the caller's call
    (``ebook_builder`` uses ``iter_effective_book(body_only=True)``).

    ``stitch`` glues a block's tail fragment onto the next block's head
    fragment when the seam is clearly a typographic line wrap rather than an
    author's paragraph break (see :func:`should_stitch`).  The pair keeps the
    **first** block as its source, so anchors still resolve to a real page/block.
    """
    ordered = [b for b in _ordered(blocks)
               if not (body_only and getattr(b, "block_kind", "body") != "body")]
    margins = text_margins(ordered) if stitch else None
    out: list[list] = []        # [text, block, rect] — text 可被就地缝合
    pending: Optional[list] = None   # 上一条目，且它必须是所在块的末片段（条件 ⑥）
    for block in ordered:
        frags = _block_paragraphs(block.original_text, join)
        if not frags:
            continue
        rect = _rect(block)
        last = len(frags) - 1
        for i, para in enumerate(frags):
            if (pending is not None and i == 0 and should_stitch(
                    pending[0], para, prev_rect=pending[2], nxt_rect=rect, margins=margins)):
                lang = getattr(pending[1], "lang_hint", None) or getattr(block, "lang_hint", None)
                pending[0] = join_lines(pending[0] + "\n" + para, lang)
                # 缝进来的这一块如果本身只有这一段，缝完仍是「块末」，可继续往后缝
                pending = pending if i == last else None
                continue
            entry = [para, block, rect]
            out.append(entry)
            pending = entry if i == last else None
    return [(text, block) for text, block, _rect in out]


def blocks_to_paragraphs(
    blocks: Sequence[models.TextBlock], *, join: bool = True, body_only: bool = False,
    stitch: bool = False,
) -> list[str]:
    """Paragraph texts in reading order (one block = one paragraph group,
    unless ``stitch`` glues typographic line wraps back together)."""
    return [para for para, _block in paragraphs_with_source(
        blocks, join=join, body_only=body_only, stitch=stitch)]


def paragraph_anchor(block: models.TextBlock) -> str:
    """``"{page_number}:{block_id}"`` — the ``chapters.first_block`` anchor form."""
    return f"{int(getattr(block, 'page_number', 0) or 0)}:{block.block_id}"


def paragraphs_with_anchors(
    blocks: Sequence[models.TextBlock], *, join: bool = True, body_only: bool = False,
    stitch: bool = False,
) -> list[tuple[str, str]]:
    """``[(paragraph, first_block_anchor), ...]`` for the chapter detector.

    Anchors point at the block the paragraph came from, so a chapter title can
    be resolved back to a page/block even after re-flowing.  With ``stitch`` a
    glued paragraph keeps the anchor of its **first** block.
    """
    return [(para, paragraph_anchor(block)) for para, block in paragraphs_with_source(
        blocks, join=join, body_only=body_only, stitch=stitch)]


def page_index_from_anchors(para_anchors: Sequence[tuple[str, str]]) -> list[int]:
    """``[i]`` = index of the first paragraph of page *i*, derived **from the
    anchors of an already-assembled paragraph list**.

    ``chapters_from_bookmarks`` needs a page→paragraph mapping.  Deriving it
    from the very list that will be split into chapters is what keeps the two
    consistent no matter how that list was produced (line-join on/off,
    paragraph stitching on/off, body_only filtering).  Computing it a second
    time from the raw blocks — the old ``page_paragraph_index`` route — could
    silently disagree and put every chapter boundary in the wrong place.

    Pages that contribute no paragraph repeat the previous entry, so the list
    is always as long as the highest page number seen and index math on a
    bookmark's page never breaks.
    """
    per_page: dict[int, int] = {}
    for _para, anchor in para_anchors:
        page = _anchor_page_no(anchor)
        if page < 0:
            continue
        per_page[page] = per_page.get(page, 0) + 1
    if not per_page:
        return []
    index: list[int] = []
    running = 0
    for page in range(max(per_page) + 1):
        index.append(running)             # 该页第一个段落在列表中的下标
        running += per_page.get(page, 0)  # 无段落的页（纯图/空页）与前页同位
    return index


def _anchor_page_no(anchor: Optional[str]) -> int:
    """``"7:b3"`` -> ``7``; anything unparseable -> ``-1``."""
    head = str(anchor or "").split(":", 1)[0].strip()
    try:
        return int(head)
    except (TypeError, ValueError):
        return -1


def page_paragraph_index(
    blocks: Sequence[models.TextBlock], *, join: bool = True, body_only: bool = True,
    stitch: bool = False,
) -> list[int]:
    """``[i]`` = index of the first paragraph of page *i* in the paragraph list.

    Thin wrapper over :func:`page_index_from_anchors` so the mapping can never
    drift from the list built with the same flags.
    """
    return page_index_from_anchors(paragraphs_with_anchors(
        blocks, join=join, body_only=body_only, stitch=stitch))


# ---------------------------------------------------------------------------
# Self-test entry (run: python document_processing/reading_order.py)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    _root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    _pdf = os.path.join(_root, "tests", "fixtures", "sample_text.pdf")
    say = lambda s: print(s, file=sys.stderr)  # noqa: E731

    def mk(idx, y0, y1, text, page_no=0, x0=40.0, x1=400.0):
        return models.TextBlock(page_number=page_no,
                                block_id=models.TextBlock.make_block_id(page_no, idx),
                                original_text=text, bbox=(x0, y0, x1, y1),
                                confidence=1.0, source_type="textlayer",
                                lang_hint=models.guess_lang(text))

    say("# reading_order.py self-test")
    _r1 = join_lines('雾从河面上升起来，像一匹缓慢展开的\n灰布，把对岸的灯火裹进去。\n第二段。', 'zh')
    say(f"# CJK 断行: {_r1!r}")
    _r2 = join_lines('The quick brown fox\njumps over the lazy dog.', 'en')
    say(f"# Latin 断行: {_r2!r}")
    _r3 = join_lines('hypo-\nthesis is stated', 'en')
    say(f"# 连字符: {_r3!r}")
    _r4 = join_lines('第一段。\n\n第二段。', 'zh')
    say(f"# 空行分段: {_r4!r}")

    single = [mk(i, 40 + i * 30, 60 + i * 30, f"第{i}段正文内容") for i in range(5)]
    lay1 = layout_analyzer.detect_columns(single, 500.0)
    ordered = assign_order(single, lay1)
    say(f"# 单栏: order={[b.order_index for b in ordered]} conf={order_confidence(ordered, lay1)}")

    dual = [mk(i, 40 + i * 40, 60 + i * 40, f"左{i}", x0=30, x1=220) for i in range(5)] + \
           [mk(10 + i, 40 + i * 40, 60 + i * 40, f"右{i}", x0=300, x1=470) for i in range(5)]
    lay2 = layout_analyzer.detect_columns(dual, 500.0)
    ordered2 = assign_order(dual, lay2)
    say(f"# 双栏: columns={lay2.columns} 顺序={[b.original_text for b in ordered2]} "
        f"conf={order_confidence(ordered2, lay2)}")

    if os.path.isfile(_pdf):
        sys.path.insert(0, os.path.join(_root, "document_processing"))
        import analyzer  # noqa: E402
        import extractor  # noqa: E402
        import header_footer  # noqa: E402
        pages = analyzer.classify_pages(_pdf)
        per_page = [extractor.extract_page_blocks(_pdf, i) for i in range(len(pages))]
        heads, foots = header_footer.detect_header_footer(
            per_page, page_heights=[p.height for p in pages])
        for i, blocks in enumerate(per_page):
            lay = layout_analyzer.analyze_layout(blocks, pages[i])
            assign_order(blocks, lay)
            header_footer.classify_block_kinds(blocks, pages[i], heads, foots)
            pages[i] = apply_confidence(pages[i], blocks, lay)
        paras = blocks_to_paragraphs(
            [b for page_blocks in per_page for b in page_blocks], body_only=True)
        anchors = paragraphs_with_anchors(
            [b for page_blocks in per_page for b in page_blocks], body_only=True)
        say(f"# 夹具正文段落数={len(paras)}（已排除页眉/页码）")
        for p in paras[:3]:
            say(f"#   ¶ {p[:34]!r}")
        say(f"# 前 3 个 anchor={anchors[:3]}")
        say(f"# page_paragraph_index={page_paragraph_index([b for pb in per_page for b in pb])}")

    models.emit_log("reading_order.py 自测完成", level="info")
