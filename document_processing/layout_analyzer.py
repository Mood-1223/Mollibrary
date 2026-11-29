"""Page layout analysis: column detection, line-height estimate, vertical CJK.

Implements DESIGN.md section 7.3 steps 1–2 (the geometric half).  The ordering
half lives in ``reading_order.py`` — the split is deliberate:

* :attr:`LayoutInfo.confidence` — how much we trust the **layout reading**
  (columns / gutter / vertical text) for this one page.
* ``reading_order.order_confidence`` — how much we trust the **final sequence**
  of blocks, which additionally weighs bbox overlap, cross-page column
  inconsistency and abnormal block counts.

Pure geometry on :class:`models.TextBlock` bboxes: no PDF access, no heavy
imports, so the OCR layer can feed it OCR blocks too.
"""

from __future__ import annotations

import os
import statistics
import sys
from dataclasses import dataclass, field
from typing import Optional, Sequence

try:
    from . import models
except ImportError:  # 直接以脚本方式运行（python document_processing/layout_analyzer.py）
    import models  # type: ignore[no-redef]

# --- 分栏直方图参数（DESIGN §7.3）-------------------------------------------
HIST_BINS = 50            # x 中心直方图 bin 数 → bin 宽 = 页宽 / 50
MIDDLE_FRACTION = 0.4     # 只在页面中部 40% 宽度范围内找沟 → [0.3W, 0.7W]
DEFAULT_LINE_HEIGHT = 12.0        # 无 bbox 时的兜底行高（pt）
MAX_BLOCKS_PER_PAGE = 60          # 超过即「块数异常」，版面判读不可信
SPAN_BLOCK_RATIO = 0.6            # 宽于页宽 60% 的块视为跨栏块（大标题等）
MIN_BAND_BLOCKS = 3               # 同一水平带内并排块数 ≥ 此值 → 表格嫌疑

# --- 少块双栏回退：判据阈值（detect_columns 尾部）---------------------------
# 参考文献/索引一类页面每栏常被合并成一两个大块，min_blocks_per_side 永远够
# 不到；只要证据足够强（真实空白走廊 + 两侧各一个大正文块 + 无大块跨沟），
# 仍允许判双栏。三个比例同时卡住「普通单栏页」的假沟。
FEW_BLOCK_BODY_MIN_WIDTH_FRAC = 0.25   # 大正文块宽 ≥ 25% 页宽（排除窄注记/页眉）
FEW_BLOCK_BODY_MIN_HEIGHT_FRAC = 0.35  # 大正文块高 ≥ 35% 页面文本高度（足够高）
FEW_BLOCK_BODY_MIN_LINES = 8           # 且行数 ≥ 8（足够多文字）
FEW_BLOCK_BODY_MIN_CHARS = 200         # 且字符数 ≥ 200

# --- 置信度档位（DESIGN §7.3 第 4 步）---------------------------------------
CONF_SINGLE_COLUMN = 1.0
CONF_TWO_COLUMN = 0.8
CONF_AMBIGUOUS = 0.5
CONF_UNRELIABLE = 0.2


@dataclass
class LayoutInfo:
    """One page's layout verdict (DESIGN 7.3)."""

    columns: int                                  # 1 | 2
    column_bounds: list[tuple[float, float]] = field(default_factory=list)
    gutter_x: Optional[float] = None
    median_line_height: float = DEFAULT_LINE_HEIGHT
    page_width: float = 0.0
    page_height: float = 0.0
    has_vertical_cjk: bool = False
    confidence: float = CONF_SINGLE_COLUMN

    # 附加诊断信息（不影响契约字段，供 pipeline/日志使用）
    has_overlap: bool = False
    table_suspicion: bool = False
    block_count: int = 0

    def column_index_for_x(self, x: float) -> int:
        """Which column a horizontal position belongs to (0-based, clamped)."""
        if self.columns <= 1 or not self.column_bounds:
            return 0
        for i, (x0, x1) in enumerate(self.column_bounds):
            if x < x0 or x > x1:
                continue
            return i
        # 落在栏框之外（少见，例如跨栏大标题）：按沟的位置归入较近的一侧
        if self.gutter_x is not None:
            return 0 if x < self.gutter_x else 1
        return min(self.columns - 1, max(0, int(x / max(1.0, self.page_width)) * self.columns))

    @property
    def is_multi_column(self) -> bool:
        return self.columns > 1


# ---------------------------------------------------------------------------
# Geometry helpers
# ---------------------------------------------------------------------------


def _rect(block: models.TextBlock) -> Optional[tuple[float, float, float, float]]:
    bb = getattr(block, "bbox", None)
    if not bb:
        return None
    try:
        x0, y0, x1, y1 = (float(v) for v in bb[:4])
    except (TypeError, ValueError, IndexError):
        return None
    return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))


def _line_count(block: models.TextBlock) -> int:
    """Line count implied by the preserved ``\\n`` of the text layer."""
    return max(1, (block.original_text or "").count("\n") + 1)


def _block_line_height(block: models.TextBlock) -> Optional[float]:
    rect = _rect(block)
    if rect is None:
        return None
    height = rect[3] - rect[1]
    if height <= 0:
        return None
    return height / _line_count(block)


def estimate_median_line_height(blocks: Sequence[models.TextBlock]) -> float:
    """Median per-line height in PDF points; drives the y-band in assign_order."""
    heights = [h for h in (_block_line_height(b) for b in blocks) if h and h > 0]
    if not heights:
        return DEFAULT_LINE_HEIGHT
    return float(statistics.median(heights))


def estimate_page_height(blocks: Sequence[models.TextBlock], fallback: float = 0.0) -> float:
    """Largest y1 seen on the page — used when a caller has no PageInfo."""
    ys = [r[3] for r in (_rect(b) for b in blocks) if r is not None]
    return float(max(ys)) if ys else float(fallback)


def overlap_area(a: tuple[float, float, float, float],
                 b: tuple[float, float, float, float]) -> float:
    """Intersection area of two rectangles (0 when disjoint)."""
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return float(w) * float(h) if (w > 0 and h > 0) else 0.0


def overlapping_pairs(blocks: Sequence[models.TextBlock],
                      share: float = 0.15) -> list[tuple[int, int]]:
    """Indices of blocks whose bboxes genuinely overlap one another.

    ``share`` guards against false positives from touching line boxes: the
    intersection must eat at least this fraction of the *smaller* box.
    """
    rects = [_rect(b) for b in blocks]
    pairs: list[tuple[int, int]] = []
    for i in range(len(rects)):
        ri = rects[i]
        if ri is None:
            continue
        area_i = max(1e-9, (ri[2] - ri[0]) * (ri[3] - ri[1]))
        for j in range(i + 1, len(rects)):
            rj = rects[j]
            if rj is None:
                continue
            area_j = max(1e-9, (rj[2] - rj[0]) * (rj[3] - rj[1]))
            inter = overlap_area(ri, rj)
            if inter <= 0:
                continue
            if inter / min(area_i, area_j) >= share:
                pairs.append((i, j))
    return pairs


def has_bbox_overlap(blocks: Sequence[models.TextBlock], share: float = 0.15) -> bool:
    """True when any two blocks meaningfully overlap (DESIGN 7.3 → 0.5)."""
    return bool(overlapping_pairs(blocks, share=share))


def detect_vertical_cjk(blocks: Sequence[models.TextBlock]) -> bool:
    """Vertical-writing suspicion (DESIGN 7.3 → 置信度 0.2).

    Heuristic from the task spec: a **tall and narrow** box (height/width > 3)
    holding mostly CJK (> 0.5) is a vertical column of text.  A real vertical
    line in PyMuPDF also reports ``line["wmode"] == 1`` / ``dir == (0, 1)``, but
    that flag is only present on raw text-layer blocks — never on OCR blocks,
    which is why the shape test alone is the contract rule.
    """
    for b in blocks:
        rect = _rect(b)
        if rect is None:
            continue
        width, height = rect[2] - rect[0], rect[3] - rect[1]
        if width <= 0 or height <= 0:
            continue
        if height / width > 3.0 and models.cjk_ratio(b.original_text) > 0.5:
            return True
    return False


def _horizontal_bands(blocks: Sequence[models.TextBlock],
                      line_height: float) -> list[list[int]]:
    """Group blocks whose y-ranges touch — side-by-side blocks share a band."""
    rects = _rect_list(blocks)
    order = sorted(range(len(rects)), key=lambda i: rects[i][1])
    bands: list[list[int]] = []
    active: list[int] = []
    for i in order:
        y0, y1 = rects[i][1], rects[i][3]
        if active and y0 > max(rects[j][3] for j in active) + max(1.0, line_height * 0.5):
            bands.append(active)
            active = []
        active.append(i)
    if active:
        bands.append(active)
    return bands


def _rect_list(blocks: Sequence[models.TextBlock]) -> list[tuple[float, float, float, float]]:
    """Bboxes of the blocks that have one (others are dropped, order preserved)."""
    out = []
    for b in blocks:
        r = _rect(b)
        if r is not None:
            out.append(r)
    return out


def table_suspicion(blocks: Sequence[models.TextBlock], line_height: float) -> bool:
    """>=3 blocks side-by-side in one band and no clean gutter → likely a table.

    Tables defeat both linear reading order and column splitting, so DESIGN 7.3
    wants them flagged as ambiguous (0.5) rather than confidently ordered.
    """
    placed = [b for b in blocks if _rect(b) is not None]
    if len(placed) < MIN_BAND_BLOCKS:
        return False
    all_rects = _rect_list(placed)
    for band in _horizontal_bands(placed, line_height):
        if len(band) < MIN_BAND_BLOCKS:
            continue
        rects = [all_rects[i] for i in band]
        # 同一带内的块必须真的横向并排（各自的 x 中心互不重合）
        centres = [(r[0] + r[2]) / 2.0 for r in rects]
        if len(set(round(c) for c in centres)) == len(centres):
            return True
    return False


# ---------------------------------------------------------------------------
# Column detection
# ---------------------------------------------------------------------------


def _corridor_gutter(
    start: int, end: int, bin_width: float,
    rects: Optional[Sequence[tuple[float, float, float, float]]],
) -> float:
    """Empty-run 内「真实空白走廊」的中点：左簇块最右缘 ↔ 右簇块最左缘。

    游程的 bin 中点只衡量「x 中心没有块」，并不衡量「块的身体不在」：右栏一条
    窄标题的中心把空游程右端截短后，中点会落进左栏体内，随后被
    ``_gutter_is_vertically_clear`` 否决，整页误判单栏。块的边缘才勾出真正的
    沟 —— 两栏正文边缘之间的空隙中点对两侧留量最大，最可能通过 vertical-clear。
    走廊求不出来（一侧无块或左右块边缘交叠）时回退为旧 bin 中点，保持原行为。
    """
    midpoint = (start + end) * 0.5 * bin_width
    if not rects:
        return midpoint
    run_lo, run_hi = start * bin_width, end * bin_width
    left_edges = [r[2] for r in rects if (r[0] + r[2]) / 2.0 < run_lo]
    right_edges = [r[0] for r in rects if (r[0] + r[2]) / 2.0 > run_hi]
    if not left_edges or not right_edges:
        return midpoint
    edge_l, edge_r = max(left_edges), min(right_edges)
    if edge_l >= edge_r:
        return midpoint
    return (edge_l + edge_r) / 2.0


def _gutter_candidates(
    centres: Sequence[float], page_width: float, bins: int,
    rects: Optional[Sequence[tuple[float, float, float, float]]] = None,
) -> list[tuple[float, float]]:
    """Empty runs inside the middle window, as (gutter_x, run_width), widest first.

    ``gutter_x`` 取游程内真实空白走廊的中点（见 :func:`_corridor_gutter`）；
    ``rects`` 是与 ``centres`` 同一群体的块框，用于求走廊，缺省时退回 bin 中点。
    """
    if page_width <= 0 or not centres:
        return []
    bin_width = page_width / float(bins)
    counts = [0] * bins
    for cx in centres:
        if not (0.0 <= cx <= page_width):
            continue
        idx = min(bins - 1, max(0, int(cx // bin_width)))
        counts[idx] += 1
    lo = int(bins * (0.5 - MIDDLE_FRACTION / 2.0))   # 15 / 50 → 30% 页宽
    hi = int(bins * (0.5 + MIDDLE_FRACTION / 2.0))   # 35 / 50 → 70% 页宽
    hi = max(lo + 1, min(bins, hi))
    runs: list[tuple[float, float]] = []
    start = None
    for i in range(lo, hi + 1):
        empty = i < hi and counts[i] == 0
        if empty and start is None:
            start = i
        elif not empty and start is not None:
            width = (i - start) * bin_width
            runs.append((_corridor_gutter(start, i, bin_width, rects), width))
            start = None
    runs.sort(key=lambda r: (-r[1], abs(r[0] - page_width / 2.0)))
    return runs


def _gutter_is_vertically_clear(
    rects: Sequence[tuple[float, float, float, float]],
    gutter_x: float,
    tol: int,
) -> bool:
    """Reject gutters that blocks actually run through.

    The x-centre histogram alone has a known failure mode: a single-column page
    whose paragraphs end in short fragments (``。``, a trailing clause) leaves a
    wide band of empty bins in the middle of the page — exactly where a gutter
    is looked for.  On ``tests/fixtures/sample_text.pdf`` that produced a bogus
    2-column split, which would have scrambled the reading order.

    A real gutter is a **vertical line no text crosses**, so we count the blocks
    whose x-range strictly contains it (by more than a point, to ignore blocks
    that stop exactly on the line).  ``tol`` exceptions are allowed so a
    full-width heading above two columns — very common in books and journals —
    does not veto the detection.

    The empty-run *width* is deliberately not part of the test: on a legitimate
    two-column page the run of empty x-centre bins is far wider than the physical
    gap between the column edges, and treating the whole run as a forbidden
    strip would reject real columns too.
    """
    crossings = 0
    for x0, _y0, x1, _y1 in rects:
        if x0 < gutter_x - 1.0 and x1 > gutter_x + 1.0:
            crossings += 1
            if crossings > tol:
                return False
    return True


def _is_large_body_block(
    block: models.TextBlock,
    rect: tuple[float, float, float, float],
    page_width: float,
    page_height: float,
    line_height: float,
) -> bool:
    """少块双栏判据里的「大正文块」：足够宽、足够高、足够多文字。

    高度以页面文本高度（本页块的最大 y1）为基准 —— 参考文献页每栏一整块时
    接近满页；普通单栏页的段块再长也只占版面一部分。行数与字符数双门槛把
    页眉、页码、编辑信息条这类小块挡在外面。
    """
    if page_height <= 0 or line_height <= 0:
        return False
    x0, y0, x1, y1 = rect
    text = block.original_text or ""
    return (
        (x1 - x0) >= FEW_BLOCK_BODY_MIN_WIDTH_FRAC * page_width
        and (y1 - y0) >= FEW_BLOCK_BODY_MIN_HEIGHT_FRAC * page_height
        and (text.count("\n") + 1) >= FEW_BLOCK_BODY_MIN_LINES
        and len(text) >= FEW_BLOCK_BODY_MIN_CHARS
    )


def _few_block_two_column_gutter(
    placed: Sequence[models.TextBlock],
    rects: Sequence[tuple[float, float, float, float]],
    gx: float, *,
    page_width: float, page_height: float, line_height: float, tol: int,
) -> Optional[float]:
    """少块双栏回退：候选沟两侧各有大正文块时返回精化沟槽 x，否则 ``None``。

    与主路径的两点不同：块数门槛从 ``min_blocks_per_side`` 降为「每侧至少
    1 个大正文块」；沟槽 x 不取直方图游程中点，而取两侧大正文块勾出的
    **真实空白走廊**中点 —— 页眉横在游程上方时其 x1 会把游程中点拉进栏体
    （0 基 219 页：游程中点 315.5 落进右栏，走廊中点 298.7 才是真沟）。
    大正文块绝不允许跨沟；页眉/页码等小块仍由 :func:`_gutter_is_vertically_clear`
    按 ``tol`` 放行，普通单栏页的整幅段块会在这里被跨沟检查否决。
    """
    large = [(b, r) for b, r in zip(placed, rects)
             if _is_large_body_block(b, r, page_width, page_height, line_height)]
    left_edges = [r[2] for _b, r in large if (r[0] + r[2]) / 2.0 < gx]
    right_edges = [r[0] for _b, r in large if (r[0] + r[2]) / 2.0 > gx]
    if not left_edges or not right_edges:
        return None
    edge_l, edge_r = max(left_edges), min(right_edges)
    if edge_l >= edge_r:            # 大正文块交叠或跨沟 —— 走廊不存在
        return None
    refined = (edge_l + edge_r) / 2.0
    if not (0.3 * page_width <= refined <= 0.7 * page_width):
        return None
    for _b, (x0, _y0, x1, _y1) in large:
        if x0 < refined - 1.0 and x1 > refined + 1.0:
            return None
    if not _gutter_is_vertically_clear(rects, refined, tol):
        return None
    return refined


def _score(
    *, columns: int, overlap: bool, table: bool,
    vertical: bool, abnormal: bool, gutter_ok: bool,
) -> float:
    """DESIGN §7.3 step 4 的四档版面置信度（取最差的一条命中）。"""
    if vertical or abnormal:
        return CONF_UNRELIABLE
    if overlap or table or (columns > 1 and not gutter_ok):
        return CONF_AMBIGUOUS
    return CONF_TWO_COLUMN if columns > 1 else CONF_SINGLE_COLUMN


def detect_columns(
    blocks: Sequence[models.TextBlock],
    page_width: float,
    min_blocks_per_side: int = 3,
    min_gutter_ratio: float = 0.03,
) -> LayoutInfo:
    """Detect a 1- or 2-column layout from block x-centres (DESIGN 7.3 step 2).

    Algorithm: histogram the x-centres into ``HIST_BINS`` bins of width
    ``page_width / 50``; inside the **middle 40%** of the page width look for a
    run of consecutive empty bins wider than ``min_gutter_ratio * page_width``;
    accept it only when

    * **both** sides hold at least ``min_blocks_per_side`` blocks, and
    * the candidate really is an empty vertical strip — no more than a couple of
      blocks cross it (see :func:`_gutter_is_vertically_clear`; without it,
      short paragraph-final fragments fake a gutter on ordinary single-column
      pages).

    Anything else stays single-column.  The widest qualifying run wins.

    少块双栏回退：参考文献/索引一类页面每栏常被合并成一两个大块，上面的块数
    门槛永远够不到（真实样书 0 基 219 页：左右各一个 670pt 高的参考文献块）。
    当某个候选沟槽两侧各有一个「大正文块」（:func:`_is_large_body_block`：
    足够宽、足够高、足够多文字），且它们勾出一条真实空白走廊、没有任何大正文
    块跨沟时，也接受双栏 —— 沟槽 x 取走廊中点。页眉/页码等小块跨沟仍受 ``tol``
    约束，普通单栏页的整幅段块会被跨沟检查否决。
    """
    page_width = float(page_width)
    placed = [b for b in blocks if _rect(b) is not None]
    line_height = estimate_median_line_height(placed)
    if page_width <= 0:
        rects = _rect_list(placed)
        page_width = float(max((r[2] for r in rects), default=0.0))

    rects = [_rect(b) for b in placed]
    # 整幅宽块（跨栏大标题、通栏图注）的中心落在页面正中，会把空 bin 连续带
    # 从中间截断，导致真正的沟找不到 —— 直方图只用「窄块」，跨栏检查仍用全部块。
    narrow = [r for r in rects
              if page_width <= 0 or (r[2] - r[0]) <= SPAN_BLOCK_RATIO * page_width]
    centres = [(r[0] + r[2]) / 2.0 for r in narrow]
    overlap = has_bbox_overlap(placed)
    # 重叠块本身就会造出假的并排带，表格判定只在无重叠时才有意义
    table = False if overlap else table_suspicion(placed, line_height)
    abnormal = len(placed) > MAX_BLOCKS_PER_PAGE

    columns, gutter_x, bounds, gutter_ok = 1, None, [(0.0, page_width)], False
    tol = max(1, len(rects) // 20)  # 允许极少量跨栏块（整页宽标题等）
    per_side = int(min_blocks_per_side)
    candidates = []
    if page_width > 0:
        candidates = [
            (gx, width)
            for gx, width in _gutter_candidates(centres, page_width, HIST_BINS, narrow)
            if width > min_gutter_ratio * page_width
            # 单栏排版里段末短行也会造出「空 bin」：沟必须够靠中间
            and 0.3 * page_width <= gx <= 0.7 * page_width
        ]
    if len(narrow) >= 2 * per_side:
        for gx, _width in candidates:
            left = sum(1 for c in centres if c < gx)
            right = sum(1 for c in centres if c > gx)
            if left >= per_side and right >= per_side and \
                    _gutter_is_vertically_clear(rects, gx, tol):
                columns, gutter_x, bounds, gutter_ok = 2, gx, [(0.0, gx), (gx, page_width)], True
                break
    if columns == 1:
        # 少块双栏回退：每栏一两个大块的参考文献/索引页够不到块数门槛（见下）
        page_height_est = float(max((r[3] for r in rects), default=0.0))
        for gx, _width in candidates:
            refined = _few_block_two_column_gutter(
                placed, rects, gx, page_width=page_width,
                page_height=page_height_est, line_height=line_height, tol=tol)
            if refined is not None:
                columns, gutter_x, bounds, gutter_ok = 2, refined, \
                    [(0.0, refined), (refined, page_width)], True
                break
    if columns == 2 and table:
        table = False  # 已经确认是双栏，同带并排块是左右栏本身，不是表格

    return LayoutInfo(
        columns=columns,
        column_bounds=bounds,
        gutter_x=gutter_x,
        median_line_height=line_height,
        page_width=page_width,
        page_height=estimate_page_height(placed),
        has_vertical_cjk=detect_vertical_cjk(placed),
        confidence=_score(
            columns=columns, overlap=overlap, table=table,
            vertical=detect_vertical_cjk(placed), abnormal=abnormal, gutter_ok=gutter_ok,
        ),
        has_overlap=overlap,
        table_suspicion=table,
        block_count=len(placed),
    )


def analyze_layout(blocks: Sequence[models.TextBlock], page: models.PageInfo) -> LayoutInfo:
    """Full per-page layout read, using the real page box from ``PageInfo``.

    Adds what :func:`detect_columns` cannot know from geometry alone: the true
    page height and the vertical-CJK verdict (both feed ``confidence``).
    """
    width = float(getattr(page, "width", 0.0) or 0.0)
    height = float(getattr(page, "height", 0.0) or 0.0)
    layout = detect_columns(blocks, width or 0.0)
    if height > 0:
        layout.page_height = height
    if width > 0:
        layout.page_width = width
        if layout.columns == 1 and layout.column_bounds:
            layout.column_bounds = [(0.0, width)]
        elif layout.columns == 2 and layout.gutter_x is not None:
            layout.column_bounds = [(0.0, layout.gutter_x), (layout.gutter_x, width)]
    vertical = detect_vertical_cjk(blocks)
    layout.has_vertical_cjk = vertical
    layout.confidence = _score(
        columns=layout.columns,
        overlap=layout.has_overlap,
        table=layout.table_suspicion,
        vertical=vertical,
        # 空页（分类为 empty 却收到块）或块数爆炸都算版面判读不可信
        abnormal=layout.block_count > MAX_BLOCKS_PER_PAGE
        or (getattr(page, "page_kind", "") == "empty" and layout.block_count > 0),
        gutter_ok=layout.columns == 1 or layout.gutter_x is not None,
    )
    return layout


# ---------------------------------------------------------------------------
# Self-test entry (run: python document_processing/layout_analyzer.py)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    _root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tests", "fixtures")
    _pdf = os.path.join(_root, "sample_text.pdf")
    say = lambda s: print(s, file=sys.stderr)  # noqa: E731

    say("# layout_analyzer.py self-test")

    def mk(idx, x0, y0, x1, y1, text="正文"):
        return models.TextBlock(page_number=0, block_id=models.TextBlock.make_block_id(0, idx),
                                original_text=text, bbox=(x0, y0, x1, y1))

    W, H = 500.0, 700.0
    single = [mk(i, 40, 40 + i * 30, W - 40, 60 + i * 30) for i in range(6)]
    lo = detect_columns(single, W)
    say(f"# 单栏: columns={lo.columns} gutter={lo.gutter_x} conf={lo.confidence} "
        f"line_h={lo.median_line_height:.1f} overlap={lo.has_overlap}")

    dual = [mk(i, 30, 40 + i * 40, 220, 60 + i * 40) for i in range(5)] + \
           [mk(10 + i, 300, 40 + i * 40, 470, 60 + i * 40) for i in range(5)]
    ld = detect_columns(dual, W)
    say(f"# 双栏: columns={ld.columns} gutter={ld.gutter_x:.1f} conf={ld.confidence} "
        f"bounds={[(round(a), round(b)) for a, b in ld.column_bounds]}")

    overlapped = [mk(0, 30, 40, 400, 100), mk(1, 60, 60, 420, 130)] + \
                 [mk(i, 30, 160 + i * 40, 400, 180 + i * 40) for i in range(4)]
    lv = detect_columns(overlapped, W)
    say(f"# 重叠: conf={lv.confidence} overlap={lv.has_overlap}")

    vert = [mk(i, 420 - i * 30, 40, 440 - i * 30, 300, "竖排文字的版面测试") for i in range(3)]
    lvt = detect_columns(vert, W)
    say(f"# 竖排: vertical={lvt.has_vertical_cjk} conf={lvt.confidence}")

    if os.path.isfile(_pdf):
        # 脚本方式运行：把本模块所在目录加进 sys.path 后按顶层模块导入
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import analyzer  # noqa: E402
        import extractor  # noqa: E402
        blocks = extractor.extract_page_blocks(_pdf, 1)
        pages = analyzer.classify_pages(_pdf)
        lay = analyze_layout(blocks, pages[1])
        say(f"# 夹具第 1 页: {len(blocks)} 块 → columns={lay.columns} gutter={lay.gutter_x} "
            f"line_h={lay.median_line_height:.1f} conf={lay.confidence} "
            f"page={lay.page_width:.1f}x{lay.page_height:.1f} vertical={lay.has_vertical_cjk}")

    models.emit_log("layout_analyzer.py 自测完成", level="info")
