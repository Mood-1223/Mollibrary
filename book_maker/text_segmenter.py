"""Sentence-aware splitting for readable bilingual ebook paragraphs."""

from __future__ import annotations

import re


_SENTENCE_END = re.compile(r"(?<=[.!?。！？…])\s+")
_CJK_END = re.compile(r"(?<=[。！？…])(?=[^。！？…])")


def _needs_space(left: str, right: str) -> bool:
    """接缝是否补空格：仅当两侧都是 ASCII 字符时补。
    中文等无空格文字的接缝直接拼接，避免向原书文本注入多余空格。"""
    if not left or not right:
        return False
    return ord(left) < 128 and ord(right) < 128


def join_segments(segments) -> str:
    """把切分的句子拼回一段文本，接缝空格与原文保持一致。"""
    out = ""
    for seg in segments:
        seg = (seg or "").strip()
        if not seg:
            continue
        if out and _needs_space(out[-1], seg[0]):
            out += " "
        out += seg
    return out


def _hard_split(text: str, limit: int) -> list[str]:
    chunks: list[str] = []
    remaining = text.strip()
    while len(remaining) > limit:
        window = remaining[: limit + 1]
        cut = max(
            window.rfind(" "),
            window.rfind("，"),
            window.rfind(","),
            window.rfind("；"),
            window.rfind(";"),
            window.rfind("："),
            window.rfind(":"),
        )
        if cut < limit // 2:
            cut = limit
        else:
            cut += 1
        chunks.append(remaining[:cut].strip())
        remaining = remaining[cut:].strip()
    if remaining:
        chunks.append(remaining)
    return chunks


def split_long_text(text: str, max_chars: int = 320) -> list[str]:
    """Split text at sentence boundaries while keeping chunks near a limit."""
    text = (text or "").strip()
    if not text or max_chars <= 0 or len(text) <= max_chars:
        return [text] if text else []

    sentences: list[str] = []
    for block in text.splitlines():
        block = block.strip()
        if not block:
            continue
        for part in _SENTENCE_END.split(block):
            sentences.extend(piece.strip() for piece in _CJK_END.split(part) if piece.strip())

    chunks: list[str] = []
    current = ""
    for sentence in sentences:
        if len(sentence) > max_chars:
            if current:
                chunks.append(current)
                current = ""
            chunks.extend(_hard_split(sentence, max_chars))
            continue
        candidate = join_segments([current, sentence]) if current else sentence
        if current and len(candidate) > max_chars:
            chunks.append(current)
            current = sentence
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks or [text]

