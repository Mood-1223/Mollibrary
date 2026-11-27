"""Running header / footer / page-number recognition — **tagging only**.

Hard requirement #7 in DESIGN.md: nothing in this subsystem may rewrite or drop
recognized text.  So the output of this module is a ``block_kind`` label
(``header`` / ``footer`` / ``page_number`` / ``caption`` / ``body``) written onto
the *same* :class:`models.TextBlock` objects; the blocks stay in
``ocr_blocks`` untouched and :func:`body_blocks` merely filters the *view* the
EPUB builder reads.

Detection method (DESIGN 7.4): normalise each candidate line with
``models.normalize_for_match`` (digits → ``#``, whitespace removed, lowercased)
and count how many pages repeat it.  A page-number footer like ``- 12 -``
normalises to ``-#-`` and therefore matches across the whole book even though
the digits differ.
"""

from __future__ import annotations

import os
import re
import sys
from collections import Counter
from typing import Iterable, Optional, Sequence

try:
    from . import models
except ImportError:  # 直接以脚本方式运行（python document_processing/header_footer.py）
    import models  # type: ignore[no-redef]

Rect = tuple[float, float, float, float]

# 页面上/下各 15% 高度以内才考虑页眉/页脚（DESIGN 7.4）
ZONE_RATIO = 0.15
# 至少两页才谈得上「跨页重复」
MIN_PAGES_FOR_PATTERN = 2
# caption 启发式：短行阈值（字符数，去掉空白后）
CAPTION_MAX_CHARS = 60
# caption 与图像下边缘的最大间距（占页高比例 / 绝对 pt 取较大者）
CAPTION_GAP_RATIO = 0.03
CAPTION_GAP_MIN_PT = 12.0
CAPTION_MIN_X_OVERLAP = 0.3

# 图/表 类前缀（中日文）与拉丁前缀
CAPTION_PREFIXES_CJK = ("图", "圖", "表", "畫", "图注", "圖注", "注释")
CAPTION_PREFIXES_LATIN = ("fig", "figure", "table", "chart", "illus", "illustration", "plate")

# 「图 3-2」「表1」「Figure 7」「Fig. 3」——前缀 + 编号，最强的图注信号
_CAPTION_CJK_NUM_RE = re.compile(
    r"^[《【]?\s*[图圖表畫]\s*[0-9０-９一二三四五六七八九十百千〇ivxIVX]{1,6}"
)
_CAPTION_LATIN_NUM_RE = re.compile(
    r"^\s*(?:fig(?:ure)?\.?|table|chart|plate|illus(?:tration)?\.?)\s*[\-–—#]?\s*"
    r"[0-9ivxIVX]+",
    re.IGNORECASE,
)
# 前缀后可以出现的分隔标点（图 3-2 / 表1：说明 / Figure 7.）
_LABEL_PUNCT_RE = re.compile(
    r"[ \t\-–—_．.、:：;；,，)）(（【《》〉」』“”‘’'\"/\\]"
)


def _rect(block: models.TextBlock) -> Optional[Rect]:
    bb = getattr(block, "bbox", None)
    if not bb:
        return None
    try:
        x0, y0, x1, y1 = (float(v) for v in bb[:4])
    except (TypeError, ValueError, IndexError):
        return None
    return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))


def _zone_bounds(page_height: float) -> tuple[float, float]:
    """(top_limit, bottom_start) — the y thresholds of the header/footer zones."""
    h = float(page_height)
    if h <= 0:
        return 0.0, 0.0  # 未知页高：不考察任何块
    return h * ZONE_RATIO, h * (1.0 - ZONE_RATIO)


def estimate_page_height(
    pages_blocks: Sequence[Sequence[models.TextBlock]],
    page_heights: Optional[Sequence[float]] = None,
) -> float:
    """Per-page height used for zone maths: given value, else the deepest y1 seen.

    ``detect_header_footer`` is specified to take only block lists, so without
    ``page_heights`` we fall back to the global maximum content bottom, which
    is a stable estimate for the uniform page boxes a PDF converter produces.
    """
    if page_heights is not None:
        values = [float(v) for v in page_heights if v and float(v) > 0]
        if values:
            return max(values)
    bottoms = [r[3] for page in pages_blocks for b in page for r in [_rect(b)] if r]
    return float(max(bottoms)) if bottoms else 0.0


def _zone_patterns(
    pages_blocks: Sequence[Sequence[models.TextBlock]],
    page_height: float,
    zone: str,
) -> list[set[str]]:
    """One set of normalized patterns per page, restricted to *zone*."""
    top_limit, bottom_start = _zone_bounds(page_height)
    per_page: list[set[str]] = []
    for blocks in pages_blocks:
        found: set[str] = set()
        for b in blocks:
            rect = _rect(b)
            if rect is None:
                continue
            if zone == "top":
                if rect[1] >= top_limit:
                    continue
            else:
                if rect[3] <= bottom_start:
                    continue
            norm = models.normalize_for_match(b.original_text)
            if norm:
                found.add(norm)
        per_page.append(found)
    return per_page


def _repeat_ratio(per_page: Iterable[set[str]]) -> tuple[dict[str, float], int]:
    """pattern → share of pages carrying it (only pages that have candidates)."""
    pages = [p for p in per_page if p]
    if len(pages) < MIN_PAGES_FOR_PATTERN:
        return {}, len(pages)
    counts: Counter[str] = Counter()
    for p in pages:
        counts.update(p)
    total = len(pages)
    return {pattern: n / total for pattern, n in counts.items()}, total


def detect_header_footer(
    pages_blocks: Sequence[Sequence[models.TextBlock]],
    min_ratio: float = 0.6,
    *,
    page_heights: Optional[Sequence[float]] = None,
) -> tuple[set[str], set[str]]:
    """Find the running header/footer patterns of a document.

    Returns ``(header_patterns, footer_patterns)`` — sets of
    ``models.normalize_for_match`` strings, ready to hand to
    :func:`classify_block_kinds`.  Only blocks inside the top/bottom
    ``ZONE_RATIO`` of the page box are considered, and a pattern must repeat on
    at least ``min_ratio`` of the pages that have *any* block in that zone
    (title pages without a header simply do not vote).

    ``page_heights`` is an optional per-page height list (from
    ``PageInfo.height``); when omitted the page height is estimated from the
    deepest block.
    """
    pages_blocks = list(pages_blocks)
    if len(pages_blocks) < MIN_PAGES_FOR_PATTERN:
        return set(), set()
    page_height = estimate_page_height(pages_blocks, page_heights)
    if page_height <= 0:
        return set(), set()

    out: list[set[str]] = []
    for zone in ("top", "bottom"):
        ratios, _n = _repeat_ratio(_zone_patterns(pages_blocks, page_height, zone))
        out.append({
            pattern
            for pattern, ratio in ratios.items()
            if ratio >= float(min_ratio)
        })
    return out[0], out[1]


def is_caption_line(text: str) -> bool:
    """True when a *short* line reads like a figure/table caption.

    DESIGN 7.4's heuristic is「短行 (< 60 字符) 且以 图/表/圖/Fig/Figure/Table/
    Chart 开头」.  Taken literally that also catches an ordinary sentence that
    happens to begin with 图 (「图就在眼前。」), so the prefix must sit at a
    **label boundary** — followed by a number or by punctuation/space, never by
    another letter.  ``图 3-2 …``, ``表1 …``, ``Figure 7. …`` all pass; prose
    does not.
    """
    stripped = (text or "").strip()
    if not stripped:
        return False
    # 只取首行判断：多行块是正文段落，不是图注
    first = stripped.split("\n", 1)[0].strip()
    if len(models.normalize_for_match(first)) >= CAPTION_MAX_CHARS:
        return False
    if _CAPTION_CJK_NUM_RE.match(first) or _CAPTION_LATIN_NUM_RE.match(first):
        return True
    for prefix in sorted(CAPTION_PREFIXES_CJK, key=len, reverse=True):
        if first.startswith(prefix) and _is_label_boundary(first, len(prefix), cjk=True):
            return True
    low = first.lower()
    for prefix in sorted(CAPTION_PREFIXES_LATIN, key=len, reverse=True):
        if low.startswith(prefix) and _is_label_boundary(first, len(prefix), cjk=False):
            return True
    return False


def _is_label_boundary(text: str, cut: int, *, cjk: bool) -> bool:
    """True when position *cut* is not in the middle of a word."""
    if cut >= len(text):
        return True  # 前缀独占一行（「图」「Table」）
    nxt = text[cut]
    if nxt.isspace():
        return True
    if _LABEL_PUNCT_RE.match(nxt):
        return True
    if nxt.isdigit():
        return True
    return False


def _looks_like_page_number(text: str) -> bool:
    """Every non-empty line of the block must be a bare page number."""
    parts = [p.strip() for p in (text or "").split("\n") if p.strip()]
    if not parts:
        return False
    return all(models.is_page_number_line(p) for p in parts)


def _under_image(rect: Rect, images: Sequence[Rect], page_height: float) -> bool:
    """True when *rect* hugs the bottom edge of one of the image rectangles."""
    gap = max(page_height * CAPTION_GAP_RATIO, CAPTION_GAP_MIN_PT)
    block_w = max(1e-6, rect[2] - rect[0])
    for img in images:
        if img is None:
            continue
        vertical_ok = img[3] - gap <= rect[1] <= img[3] + gap
        if not vertical_ok:
            continue
        overlap = min(rect[2], img[2]) - max(rect[0], img[0])
        if overlap / block_w >= CAPTION_MIN_X_OVERLAP:
            return True
    return False


def classify_block_kinds(
    blocks: list[models.TextBlock],
    page: models.PageInfo,
    headers: set[str],
    footers: set[str],
    *,
    image_rects: Optional[Sequence[Rect]] = None,
) -> list[models.TextBlock]:
    """Label each block's ``block_kind`` **in place**; nothing is removed.

    Priority: page number > header > footer > caption > body.  Page numbers win
    over the footer label because DESIGN 7.4 lists ``- # -`` / ``第#页`` as its
    own kind, and EPUB builders may keep page numbers while dropping headers.

    ``len(result) == len(blocks)`` always holds (asserted by the test suite) —
    the requirement 「不自动改写/删除原文」 is structural here, not a convention.
    """
    headers = set(headers or ())
    footers = set(footers or ())
    images = [r for r in (image_rects or []) if r is not None]
    page_height = float(getattr(page, "height", 0.0) or 0.0)
    if page_height <= 0 and blocks:
        page_height = estimate_page_height([blocks])
    top_limit, bottom_start = _zone_bounds(page_height)

    for b in blocks:
        rect = _rect(b)
        norm = models.normalize_for_match(b.original_text)
        in_top = rect is not None and rect[1] < top_limit
        in_bottom = rect is not None and rect[3] > bottom_start
        if rect is None:
            b.block_kind = "body"  # 没有坐标就无法判断区域，保守留在正文
            continue
        if (in_top or in_bottom) and _looks_like_page_number(b.original_text):
            b.block_kind = "page_number"
        elif in_top and norm and norm in headers:
            b.block_kind = "header"
        elif in_bottom and norm and norm in footers:
            b.block_kind = "footer"
        elif is_caption_line(b.original_text) or (images and _under_image(rect, images, page_height)):
            b.block_kind = "caption"
        else:
            b.block_kind = "body"
    return blocks


def body_blocks(blocks: Sequence[models.TextBlock]) -> list[models.TextBlock]:
    """The blocks that belong in the book (``block_kind == 'body'``).

    Filtering happens here, at read time — the header/footer rows keep living in
    ``ocr_blocks`` with their original text (DESIGN requirement #7).
    """
    return [b for b in blocks if getattr(b, "block_kind", "body") == "body"]


def kind_summary(blocks: Sequence[models.TextBlock]) -> dict[str, int]:
    """Block counts per kind — handy for logs and the QC report."""
    summary: dict[str, int] = {k: 0 for k in models.BLOCK_KINDS}
    for b in blocks:
        summary[getattr(b, "block_kind", "body")] = summary.get(
            getattr(b, "block_kind", "body"), 0) + 1
    return summary


# ---------------------------------------------------------------------------
# Self-test entry (run: python document_processing/header_footer.py)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    _root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    _pdf = os.path.join(_root, "tests", "fixtures", "sample_text.pdf")
    say = lambda s: print(s, file=sys.stderr)  # noqa: E731

    def mk(idx, y0, y1, text, page_no=0, x0=40.0, x1=400.0):
        return models.TextBlock(page_number=page_no,
                                block_id=models.TextBlock.make_block_id(page_no, idx),
                                original_text=text, bbox=(x0, y0, x1, y1),
                                confidence=1.0, source_type="textlayer")

    say("# header_footer.py self-test")

    # 合成：10 页，每页首行「测试书眉」、末行「- N -」
    H = 800.0
    synth = []
    for p in range(10):
        synth.append([
            mk(0, 20, 34, "测试书眉", page_no=p),
            mk(1, 200 + p, 300, f"第{p}页的正文内容，这一段不该被判为页眉。", page_no=p),
            mk(2, 760, 774, f"- {p + 1} -", page_no=p),
        ])
    heads, foots = detect_header_footer(synth, min_ratio=0.6, page_heights=[H] * 10)
    say(f"# 合成 10 页 → headers={heads} footers={foots}")
    before = sum(len(p) for p in synth)
    for p, blocks in enumerate(synth):
        classify_block_kinds(blocks, models.PageInfo(page_number=p, page_kind="text", height=H,
                                                     width=595.0), heads, foots)
    say(f"# 打标后块数 {before} → {sum(len(p) for p in synth)}（不得变化）")
    say(f"# 第 3 页分类={[ (b.original_text[:8], b.block_kind) for b in synth[3] ]}")
    say(f"# body_blocks 第 3 页={[b.original_text[:8] for b in body_blocks(synth[3])]}")

    # 每页文字都不同 → 达不到 min_ratio，不得误判
    # 注意：normalize_for_match 会把数字变成 '#'，所以「第{i}页」其实是同一个模式，
    # 这里用完全不同的汉字来构造真正的无重复序列。
    words = ("甲", "乙", "丙", "丁", "戊", "己")
    noisy = [[mk(0, 20, 34, f"{words[i]}章标题各不相同", page_no=i),
              mk(1, 760, 774, f"{words[i]}段脚注各不相同", page_no=i)] for i in range(6)]
    say(f"# 无重复模式 → {detect_header_footer(noisy, min_ratio=0.6, page_heights=[H] * 6)}（应为空集）")
    say(f"# caption 启发式 → {is_caption_line('图 3-2 河面的雾')!r} / {is_caption_line('Figure 7. The bridge')} / "
        f"{is_caption_line('图就在眼前，他一句话也说不出来，只能看着那一片灰白慢慢漫过来。')}")

    if os.path.isfile(_pdf):
        sys.path.insert(0, os.path.join(_root, "document_processing"))
        import analyzer  # noqa: E402
        import extractor  # noqa: E402
        pages = analyzer.classify_pages(_pdf)
        per_page = [extractor.extract_page_blocks(_pdf, i) for i in range(len(pages))]
        heads, foots = detect_header_footer(
            per_page, min_ratio=0.6, page_heights=[p.height for p in pages])
        say(f"# 夹具 sample_text.pdf → headers={heads} footers={foots}")
        total_before = sum(len(p) for p in per_page)
        for i, blocks in enumerate(per_page):
            classify_block_kinds(blocks, pages[i], heads, foots)
            say(f"#   页 {i}: {kind_summary(blocks)}")
            for b in blocks:
                if b.block_kind != "body":
                    say(f"#     [{b.block_kind}] {b.original_text[:20]!r}")
        say(f"# 夹具块数 {total_before} → {sum(len(p) for p in per_page)}（不得变化）")

    models.emit_log("header_footer.py 自测完成", level="info")
