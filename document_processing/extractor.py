"""Text-layer extraction: PDF page → :class:`models.TextBlock` list.

Only pages that actually carry a text layer end up here (DESIGN 7.2: ``text``
and the text-bearing part of ``mixed`` pages); scanned pages go through the OCR
layer instead.

Measured PyMuPDF shape (2.1) for ``page.get_text("dict")``::

    {"width": float, "height": float, "blocks": [block, ...]}
    block(text)  keys: type=0, number, flags, bbox(x0,y0,x1,y1), lines
    block(image) keys: type=1, number, bbox, width, height, ext, colorspace,
                       xres, yres, bpc, transform, size, mask  ← no "text"/"lines"
    line   keys: bbox, dir, wmode (0=horizontal, 1=vertical), spans
    span   keys: size, flags, bidi, char_flags, font, color, alpha, ascender,
                 descender, text, origin, bbox

Image blocks are dropped from the returned text blocks, but their rectangles
are still available — see :func:`image_rects` — so ``mixed`` pages can be
partially OCR-ed via :func:`textless_regions`.

No network module is imported anywhere in this file (hard requirement #15).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Iterator, Optional, Union

try:
    from . import analyzer, models
except ImportError:  # 直接以脚本方式运行（python document_processing/extractor.py）
    import analyzer  # type: ignore[no-redef]
    import models  # type: ignore[no-redef]

PathLike = Union[str, "os.PathLike[str]"]

Rect = tuple[float, float, float, float]

# 判定「两个矩形是否同一块图像」时允许的误差（PDF 坐标单位为 point）
_EPS = 0.5


def _rect(raw: Any) -> Optional[Rect]:
    """Coerce anything rect-shaped (tuple / pymupdf.Rect) into a clean 4-tuple."""
    if raw is None:
        return None
    try:
        if hasattr(raw, "x0"):  # pymupdf.Rect
            x0, y0, x1, y1 = raw.x0, raw.y0, raw.x1, raw.y1
        else:
            x0, y0, x1, y1 = (float(v) for v in raw[:4])
    except (TypeError, ValueError, IndexError):
        return None
    if min(x0, x1) == min(y0, y1) and max(x0, x1) == max(y0, y1):
        return None  # 零面积
    return (float(min(x0, x1)), float(min(y0, y1)), float(max(x0, x1)), float(max(y0, y1)))


def _line_text(line: dict) -> str:
    """Concatenate spans of one line without inserting separators.

    Spans are contiguous style runs of the same line (font/size changes only),
    so the characters they carry — including spaces — are already complete.
    """
    out: list[str] = []
    for span in line.get("spans") or []:
        text = span.get("text")
        if text:
            out.append(str(text))
    return "".join(out)


def _block_text(block: dict) -> str:
    """Rebuild one text block preserving its line structure with ``\\n``.

    Keeping the raw line breaks is what lets :func:`reading_order.join_lines`
    undo the wrapping later, and is why a block's ``original_text`` stays a
    faithful copy of the text layer (hard requirement #5/#7).
    """
    lines: list[str] = []
    for line in block.get("lines") or []:
        lines.append(_line_text(line))
    return "\n".join(lines)


def _iter_text_blocks(page_dict: dict) -> Iterator[tuple[str, Rect, dict]]:
    """Yield (text, bbox, raw_block) for every *non-empty* text block."""
    for block in page_dict.get("blocks") or []:
        if int(block.get("type", 0) or 0) != 0:
            continue  # type==1 是图像块，没有 text/lines，交由 image_rects() 报告
        text = _block_text(block)
        # 只含空白（例如 CJK 段首缩进 U+3000 独占一块）的块没有任何可保留文本
        if not text.strip():
            continue
        bbox = _rect(block.get("bbox")) or (0.0, 0.0, 0.0, 0.0)
        yield text, bbox, block


def blocks_from_page_dict(
    page_dict: dict, page_number: int, *, start_index: int = 0,
) -> list[models.TextBlock]:
    """Pure conversion helper (also reused by tests / mixed-page pipelines).

    ``block_id`` is dense per page (``p{page:04d}b{idx:03d}``), which keeps the
    primary key stable across re-runs because ``get_text("dict")`` returns
    blocks in a deterministic document order.
    """
    blocks: list[models.TextBlock] = []
    idx = int(start_index)
    for text, bbox, _raw in _iter_text_blocks(page_dict):
        blocks.append(
            models.TextBlock(
                page_number=int(page_number),
                block_id=models.TextBlock.make_block_id(page_number, idx),
                original_text=text,
                bbox=bbox,
                confidence=1.0,          # 文字层 = 无识别误差（DESIGN 7.2）
                source_type="textlayer",
                ocr_engine=None,
                block_kind="body",
                order_index=idx,         # 临时顺序，order 阶段由 assign_order 重写
                lang_hint=models.guess_lang(text),
            )
        )
        idx += 1
    return blocks


# ---------------------------------------------------------------------------
# Public API (CONTRACT A · 分析层)
# ---------------------------------------------------------------------------


def extract_page_blocks(pdf_path: PathLike, page_no: int) -> list[models.TextBlock]:
    """Extract the text layer of one page as TextBlocks (``source_type='textlayer'``)."""
    page_no = int(page_no)
    with analyzer.document(pdf_path) as doc:
        total = int(doc.page_count)
        if not 0 <= page_no < total:
            raise IndexError(f"页码越界：{page_no}（文档共 {total} 页，页码从 0 开始）")
        return blocks_from_page_dict(doc[page_no].get_text("dict"), page_no)


def extract_textlayer(
    pdf_path: PathLike, pages: Optional[list[int]] = None,
) -> Iterator[list[models.TextBlock]]:
    """Yield one block list per page, ascending page order (single open document).

    ``pages=None`` walks the whole document.  Only ``text``/``mixed`` pages are
    worth requesting; ``scanned`` pages yield an empty list rather than raising.
    """
    with analyzer.document(pdf_path) as doc:
        total = int(doc.page_count)
        wanted = list(range(total)) if pages is None else sorted({int(p) for p in pages})
        for page_no in wanted:
            if not 0 <= page_no < total:
                models.emit_log(f"跳过越界页码 {page_no}（文档共 {total} 页）", level="warn")
                continue
            try:
                yield blocks_from_page_dict(doc[page_no].get_text("dict"), page_no)
            except Exception as exc:
                models.emit_log(f"第 {page_no + 1} 页文字层提取失败：{exc}", level="warn")
                yield []


def image_rects(pdf_path: PathLike, page_no: int) -> list[Rect]:
    """Bounding boxes of every image drawn on a page (PDF point coordinates).

    Three sources, merged and de-duplicated, because none of them is complete
    on every producer's output:

    1. ``get_text("dict")`` blocks with ``type == 1`` — what was actually drawn.
    2. ``page.get_image_info()`` — sees images reached through form XObjects.
    3. ``page.get_images(full=True)`` + ``page.get_image_rects(xref)`` — the
       resource list.  NOTE: on PyMuPDF 2.x the keyword is ``transform=``
       (singular); 1.x used ``transforms=``, so we always call it positionally
       without keyword args.
    """
    page_no = int(page_no)
    with analyzer.document(pdf_path) as doc:
        total = int(doc.page_count)
        if not 0 <= page_no < total:
            raise IndexError(f"页码越界：{page_no}（文档共 {total} 页，页码从 0 开始）")
        return page_image_rects(doc[page_no])


def page_image_rects(page: Any) -> list[Rect]:
    """Same as :func:`image_rects` but for an already-open ``Page`` object."""
    found: list[Rect] = []

    def add(rect: Optional[Rect]) -> None:
        if rect is None:
            return
        for existing in found:
            if all(abs(existing[i] - rect[i]) <= _EPS for i in range(4)):
                return
        found.append(rect)

    try:
        for block in page.get_text("dict").get("blocks") or []:
            if int(block.get("type", 0) or 0) == 1:
                add(_rect(block.get("bbox")))
    except Exception:
        pass
    try:
        for info in page.get_image_info(xrefs=True) or []:
            add(_rect(info.get("bbox")))
    except Exception:
        pass
    if not found:
        try:
            for item in page.get_images(full=True) or []:
                xref = item[0]
                for rect in page.get_image_rects(xref) or []:
                    add(_rect(rect))
        except Exception:
            pass
    return found


def page_text_rects(pdf_path: PathLike, page_no: int) -> list[Rect]:
    """Convenience: just the text-block rectangles of a page."""
    rects = [b.bbox for b in extract_page_blocks(pdf_path, page_no) if b.bbox is not None]
    return [r for r in rects if isinstance(r, tuple)]


# ---------------------------------------------------------------------------
# Textless regions (mixed pages: OCR only what the text layer does not cover)
# ---------------------------------------------------------------------------


def _area(rect: Rect) -> float:
    return max(0.0, rect[2] - rect[0]) * max(0.0, rect[3] - rect[1])


def _covered(rect: Rect, blockers: list[Rect]) -> bool:
    """True when the rect *center* sits inside any blocker rectangle."""
    cx, cy = (rect[0] + rect[2]) / 2.0, (rect[1] + rect[3]) / 2.0
    for b in blockers:
        if b[0] - _EPS <= cx <= b[2] + _EPS and b[1] - _EPS <= cy <= b[3] + _EPS:
            return True
    return False


def _subtract(img: Rect, text_rects: list[Rect]) -> list[Rect]:
    """Split *img* on the text rectangles' edges and keep the uncovered cells.

    A full polygon difference is deliberately not attempted: the grid cells
    produced by all distinct x/y edges are **non-overlapping by construction**
    and clip cleanly with ``page.get_pixmap(clip=...)``, which is all the OCR
    stage needs (DESIGN 7.2).
    """
    x0, y0, x1, y1 = img
    xs = {x0, x1}
    ys = {y0, y1}
    for t in text_rects:
        # 只取与图像有交集的文字框，并把边界夹紧到图像内
        if t[2] <= x0 or t[0] >= x1 or t[3] <= y0 or t[1] >= y1:
            continue
        xs.update((max(x0, t[0]), min(x1, t[2])))
        ys.update((max(y0, t[1]), min(y1, t[3])))
    xs = sorted(xs)
    ys = sorted(ys)
    if len(xs) > 120 or len(ys) > 120:  # 极端页面：退化为行带网格，避免 O(n²) 爆炸
        xs = sorted({x0, x1})
        ys = sorted(ys)
    cells: list[Rect] = []
    for iy in range(len(ys) - 1):
        for ix in range(len(xs) - 1):
            cell = (xs[ix], ys[iy], xs[ix + 1], ys[iy + 1])
            if cell[2] - cell[0] <= _EPS or cell[3] - cell[1] <= _EPS:
                continue
            if _covered(cell, text_rects):
                continue
            cells.append(cell)
    return _merge_rows(cells)


def _merge_rows(cells: list[Rect]) -> list[Rect]:
    """Glue cells that share a horizontal band into one row-wide rectangle.

    Keeps the region list small (one clip per visual row band instead of one
    per text-block gap) without introducing overlap.
    """
    bands: dict[tuple[float, float], list[Rect]] = {}
    for c in cells:
        bands.setdefault((c[1], c[3]), []).append(c)
    out: list[Rect] = []
    for (y0, y1), group in sorted(bands.items(), key=lambda kv: (kv[0][0], kv[0][1])):
        group.sort(key=lambda r: r[0])
        cur = list(group[0])
        for nxt in group[1:]:
            if nxt[0] - cur[2] <= _EPS:  # 紧贴/重叠 → 合并
                cur[2] = max(cur[2], nxt[2])
            else:
                out.append((cur[0], cur[1], cur[2], cur[3]))
                cur = list(nxt)
        out.append((cur[0], cur[1], cur[2], cur[3]))
    return out


def regions_from_measurements(
    image_rects: list[Rect],
    text_rects: list[Rect],
    page_size: tuple[float, float],
    min_area_ratio: float = 0.02,
) -> list[Rect]:
    """Pure function behind :func:`textless_regions` (unit-testable without a PDF).

    ``min_area_ratio`` is measured against the **page area**, per DESIGN 7.2's
    intent of ignoring specks that would cost an OCR call for nothing.
    """
    page_rect = (0.0, 0.0, float(max(1.0, page_size[0])), float(max(1.0, page_size[1])))
    page_area = _area(page_rect)
    if not image_rects:
        return []
    min_area = max(0.0, float(min_area_ratio)) * page_area
    out: list[Rect] = []
    for img in image_rects:
        for rect in _subtract(img, text_rects):
            if _area(rect) < min_area:
                continue
            out.append(rect)
    # 面积降序：大图优先 OCR，小碎片排在后面便于分批截断
    out.sort(key=lambda r: (-_area(r), r[1], r[0]))
    return out


def textless_regions(
    pdf_path: PathLike, page_no: int, min_area_ratio: float = 0.02,
) -> list[Rect]:
    """Image areas of a page **not** covered by the text layer.

    This is the mixed-page OCR plan: keep the (perfect) text layer and only
    rasterize/recognize what the file cannot give us directly (DESIGN 7.2).
    Returns non-overlapping rectangles; empty list when the page has no images
    or every image sits under text.
    """
    page_no = int(page_no)
    with analyzer.document(pdf_path) as doc:
        total = int(doc.page_count)
        if not 0 <= page_no < total:
            raise IndexError(f"页码越界：{page_no}（文档共 {total} 页，页码从 0 开始）")
        page = doc[page_no]
        imgs = page_image_rects(page)
        texts: list[Rect] = []
        for _text, bbox, _raw in _iter_text_blocks(page.get_text("dict")):
            texts.append(bbox)
        # 页宽必须在文档关闭前取（Page 对象在 close() 后失效）
        size = (float(page.rect.width), float(page.rect.height))
    return regions_from_measurements(imgs, texts, size, min_area_ratio)


# ---------------------------------------------------------------------------
# Self-test entry (run: python document_processing/extractor.py)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    _root = Path(__file__).resolve().parent.parent
    _text_pdf = _root / "tests" / "fixtures" / "sample_text.pdf"
    _scan_pdf = _root / "tests" / "fixtures" / "sample_scanned.pdf"
    say = lambda s: print(s, file=sys.stderr)  # noqa: E731

    if not _text_pdf.is_file():
        say("# 夹具缺失，跳过")
        raise SystemExit(0)

    say(f"# extractor.py self-test — pymupdf={analyzer.pymupdf_version()!r}")
    blocks = extract_page_blocks(_text_pdf, 1)
    say(f"# page 1 → {len(blocks)} blocks")
    for b in blocks[:4]:
        say(f"#   {b.block_id} conf={b.confidence} src={b.source_type} lang={b.lang_hint} "
            f"bbox=({b.bbox[0]:.0f},{b.bbox[1]:.0f},{b.bbox[2]:.0f},{b.bbox[3]:.0f}) "
            f"text={b.original_text[:18]!r}")
    say(f"# 总字数 = {sum(len(b.original_text) for b in blocks)}")

    all_pages = list(extract_textlayer(_text_pdf))
    say(f"# extract_textlayer 页数={len(all_pages)} 每页块数={[len(p) for p in all_pages]}")
    say(f"# page 1 image_rects = {image_rects(_text_pdf, 1)}")
    say(f"# page 1 textless_regions = {textless_regions(_text_pdf, 1)}")

    if _scan_pdf.is_file():
        rects = image_rects(_scan_pdf, 0)
        say(f"# scanned page 0 image_rects = {[(round(r[0]), round(r[1]), round(r[2]), round(r[3])) for r in rects]}")
        say(f"# scanned page 0 blocks = {len(extract_page_blocks(_scan_pdf, 0))} (应为 0)")
        reg = textless_regions(_scan_pdf, 0)
        say(f"# scanned page 0 textless_regions = {len(reg)} → {[(round(r[2]-r[0]), round(r[3]-r[1])) for r in reg[:3]]}pt")

    models.emit_log("extractor.py 自测完成", level="info")
