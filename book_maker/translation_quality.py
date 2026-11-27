"""Deterministic checks used by the local translation profiles.

The checks deliberately avoid language-specific scoring models.  They catch
structural failures cheaply, then let the configured translation model repair
only the paragraphs that need another pass.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


_NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")
_SPACE_RE = re.compile(r"\s+")
_PAIRS = (("(", ")"), ("[", "]"), ("{", "}"), ("“", "”"), ("‘", "’"))


@dataclass(frozen=True)
class QualityReport:
    issues: tuple[str, ...]
    hard_failure: bool
    should_polish: bool


def _compact(text: str) -> str:
    return _SPACE_RE.sub("", (text or "")).casefold()


def inspect_translation(source: str, translation: str) -> QualityReport:
    """Inspect one paragraph without making a model request."""
    source = source or ""
    translation = translation or ""
    compact_source = _compact(source)
    compact_translation = _compact(translation)
    issues: list[str] = []

    if not compact_translation:
        issues.append("empty")
    elif compact_source == compact_translation and len(compact_source) >= 12:
        issues.append("unchanged")

    if compact_source and compact_translation:
        ratio = len(compact_translation) / len(compact_source)
        if len(compact_source) >= 40 and ratio < 0.2:
            issues.append("too_short")
        elif len(compact_source) >= 40 and ratio > 5:
            issues.append("too_long")

    missing_numbers = sorted(set(_NUMBER_RE.findall(source)) - set(_NUMBER_RE.findall(translation)))
    if missing_numbers:
        issues.append("missing_numbers")

    if any(source.count(left) != translation.count(left) or source.count(right) != translation.count(right)
           for left, right in _PAIRS):
        issues.append("punctuation_mismatch")

    hard = any(issue in {"empty", "unchanged", "too_short", "too_long", "missing_numbers"}
               for issue in issues)
    # Literary mode spends a second pass on structurally suspicious text and
    # on longer prose where sentence-level fluency benefits most.
    polish = bool(issues) or len(compact_source) >= 180
    return QualityReport(tuple(issues), hard, polish)

