"""Bounded page images and conservative text-layer routing for PDF translation."""

from __future__ import annotations

import math
import re

import pymupdf as fitz


def page_numbers(spec: str, count: int) -> list[int]:
    """Parse a one-based inclusive selection, returning physical page indices."""
    if not spec.strip():
        return list(range(count))
    numbers = set()
    for item in spec.split(","):
        match = re.fullmatch(r"\s*([0-9]{1,9})(?:\s*-\s*([0-9]{1,9}))?\s*", item)
        if not match:
            raise ValueError("页码范围格式应为 1-5 或 1,3-5")
        start, end = int(match[1]), int(match[2] or match[1])
        if not 1 <= start <= end <= count:
            raise ValueError(f"页码范围须在 1–{count} 内")
        numbers.update(range(start - 1, end))
    return sorted(numbers)


def render(page, clip, dpi: int = 150) -> bytes:
    scale = min(dpi / 72, 1566 / max(clip.width, clip.height),
                math.sqrt(1_796_000 / (clip.width * clip.height)))
    pixmap = page.get_pixmap(matrix=fitz.Matrix(scale, scale),
                             clip=clip, colorspace=fitz.csRGB, alpha=False)
    return pixmap.tobytes("jpeg", jpg_quality=85)


def regions(page, split: bool) -> list[tuple[int, fitz.Rect]]:
    rect = page.rect
    if not split or rect.width / rect.height <= 1.25:
        return [(0, rect)]
    sample = page.get_pixmap(matrix=fitz.Matrix(160 / rect.width, 160 / rect.width),
                             colorspace=fitz.csGRAY, alpha=False)
    center = sample.width // 2
    span = int(sample.width * 0.03)
    samples = sample.samples
    gutter = min(range(center - span, center + span + 1),
                 key=lambda x: (sum(255 - p for p in samples[x::sample.stride]), abs(x - center)))
    x = rect.x0 + rect.width * gutter / sample.width
    return [(1, fitz.Rect(rect.x0, rect.y0, x, rect.y1)),
            (2, fitz.Rect(x, rect.y0, rect.x1, rect.y1))]


def blank(page, clip) -> bool:
    scale = min(1, 240 / max(clip.width, clip.height))
    sample = page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=clip,
                             colorspace=fitz.csGRAY, alpha=False).samples
    return bool(sample) and sum(p < 240 for p in sample) / len(sample) < 0.0015


def halves(clip) -> tuple[fitz.Rect, fitz.Rect]:
    return (fitz.Rect(clip.x0, clip.y0, clip.x1, clip.y0 + clip.height * .54),
            fitz.Rect(clip.x0, clip.y0 + clip.height * .46, clip.x1, clip.y1))


def readable_text(page, clip) -> str:
    # Pages with illustrations, rotated coordinates or vector layouts go through vision.
    if page.rotation or page.get_image_info() or page.get_drawings():
        return ""
    # Single-column body only: multi-column blocks may have ambiguous reading order.
    blocks = [b for b in page.get_text("blocks", clip=clip, sort=True) if b[6] == 0]
    if any(min(a[3], b[3]) - max(a[1], b[1]) > 5
           and (a[2] <= b[0] or b[2] <= a[0])
           for i, a in enumerate(blocks) for b in blocks[i + 1:]):
        return ""
    text = "\n\n".join(b[4].strip() for b in blocks if b[4].strip())
    chars = [c for c in text if not c.isspace()]
    if sum(c.isalpha() for c in chars) < 80:
        return ""
    if sum(c == "\ufffd" or not c.isprintable() for c in chars) / len(chars) >= .01:
        return ""
    return text
