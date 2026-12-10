"""Propose bilingual ranges without changing either edition's text."""
from __future__ import annotations

from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass, replace
from functools import lru_cache
from math import log
import re

import numpy as np

from book_maker import epub_merge as epub, reference_align

_SENTENCE = re.compile(r'[。！？；]+[”’」』）》】"]*|[.!?;]+["”’\')\]]*(?=\s+(?:["“‘(]*[A-Z0-9])|$)')
_ABBREVIATION = re.compile(r'\b(?:Mr|Mrs|Ms|Dr|Prof|St|No|e\.g|i\.e|[A-Z])\.$', re.I)
_DIGITS = re.compile(r'\d+(?:[.,]\d+)*')
_CHINESE = re.compile(r'[\u3400-\u9fff]')
_SHAPES = ((1, 1), (1, 2), (2, 1), (2, 2), (1, 3), (3, 1), (2, 3), (3, 2), (3, 3))


def sentences(text: str) -> list[str]:
    parts, start = [], 0
    for match in _SENTENCE.finditer(text):
        end = match.end()
        if _ABBREVIATION.search(text[max(start, end - 12):end]):
            continue
        if part := text[start:end].strip():
            parts.append(part)
        start = end
    if part := text[start:].strip():
        parts.append(part)
    return parts


@dataclass(frozen=True)
class Unit:
    chapter: str
    block: int
    text: str
    kind: str
    scope: int
    part: int


def units(chapters: list[epub.Chapter], split: bool) -> list[Unit]:
    output = []
    scope = 0
    for chapter in chapters:
        scope += 1
        previous = None
        for index, paragraph in enumerate(chapter.paragraphs, 1):
            node = paragraph.node
            if previous is not None and (previous.getnext() is not node or (previous.tail or "").strip()):
                scope += 1
            kind = paragraph.kind
            if node.tag.rsplit("}", 1)[-1] == "pre" and (
                    node.find(".//{*}code") is not None
                    or any("code" in name or "listing" in name for name in node.get("class", "").split())):
                kind = "verbatim"
            parts = sentences(paragraph.words) if split and kind == "paragraph" else [paragraph.words]
            output.extend(Unit(chapter.path, index, text, kind, scope, part)
                          for part, text in enumerate(parts))
            previous = node
    return output


@dataclass(frozen=True)
class Pair:
    source: int
    target: int
    source_count: int
    target_count: int
    score: float
    method: str = "embedding"


def _span_ok(rows: list[Unit], index: int, count: int) -> bool:
    first, last = rows[index], rows[index + count - 1]
    return first.scope == last.scope and all(row.kind == first.kind for row in rows[index:index + count])


def _order_anchors(options: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Longest increasing subset of unambiguous source/target anchors."""
    tails, positions = [], []
    previous = [-1] * len(options)
    for index, (_, target) in enumerate(options):
        place = bisect_left(tails, target)
        if place:
            previous[index] = positions[place - 1]
        if place == len(tails):
            tails.append(target)
            positions.append(index)
        else:
            tails[place], positions[place] = target, index
    result = []
    cursor = positions[-1] if positions else -1
    while cursor >= 0:
        result.append(options[cursor])
        cursor = previous[cursor]
    return result[::-1]


def _runner_up(values: np.ndarray, axis: int) -> np.ndarray:
    if values.shape[axis] == 1:
        return np.zeros(values.shape[1 - axis])
    return np.partition(values, -2, axis=axis).take(-2, axis=axis)


class Search:
    def __init__(self, source: list[Unit], target: list[Unit], encode, model: str):
        self.source, self.target = source, target
        self.minimum, self.anchor, self.review_floor = (
            (.86, .925, .77) if model == "e5" else (.69, .84, .53)
        )
        self.issues: Counter = Counter()
        if source and target:
            vectors = encode([unit.text for unit in source + target])
            self.left, self.right = vectors[:len(source)], vectors[len(source):]
            self.scores = self.left @ self.right.T
            np.nan_to_num(self.scores, copy=False, nan=-1)
            self.row_second = _runner_up(self.scores, 1)
            self.col_second = _runner_up(self.scores, 0)

    def pair(self, i: int, j: int, a: int, b: int, *, reviewed: bool = False) -> Pair | None:
        left, right = self.source[i:i+a], self.target[j:j+b]
        if (len(left) != a or len(right) != b or not a or not b
                or not _span_ok(self.source, i, a) or not _span_ok(self.target, j, b)):
            return None
        source_text = " ".join(row.text for row in left)
        target_text = " ".join(row.text for row in right)
        if ("verbatim" in (left[0].kind, right[0].kind)
                or (left[0].kind == "note") != (right[0].kind == "note")
                or not _CHINESE.search(target_text) or max(len(source_text), len(target_text)) > 950):
            return None
        ratio = len(target_text) / max(1, len(source_text))
        if not .12 <= ratio <= 1.8:
            return None
        # Written-out Chinese numbers can be confirmed by the semantic reviewer.
        source_numbers, target_numbers = set(_DIGITS.findall(source_text)), set(_DIGITS.findall(target_text))
        if target_numbers - source_numbers and source_numbers:
            return None
        if source_numbers - target_numbers and not reviewed:
            return None
        sub = self.scores[i:i+a, j:j+b]
        coverage = min(float(sub.max(axis=0).min()), float(sub.max(axis=1).min()))
        if b > 1 and len({row.text for row in right}) != b:
            return None
        if a == b == 1:
            score = coverage
            near_tie = max(self.row_second[i], self.col_second[j])
            if not reviewed and score - near_tie < .009:
                return None
        else:
            u = self.left[i:i+a].sum(axis=0)
            v = self.right[j:j+b].sum(axis=0)
            score = float(u @ v / max(float(np.linalg.norm(u) * np.linalg.norm(v)), 1e-9))
            if not reviewed and coverage < self.minimum - .023:
                return None
        if score < (self.review_floor if reviewed else self.minimum):
            return None
        return Pair(i, j, a, b, score, "llm" if reviewed else "embedding")

    def anchors(self) -> list[tuple[int, int]]:
        row_best = self.scores.argmax(axis=1)
        col_best = self.scores.argmax(axis=0)
        return _order_anchors([
            (i, int(j)) for i, j in enumerate(row_best)
            if col_best[j] == i and self.scores[i, j] >= self.anchor
            and self.scores[i, j] - max(self.row_second[i], self.col_second[j]) >= .025
            and self.pair(i, j, 1, 1) is not None
        ])

    def framed(self, frames: list[tuple[int, int, int, int, float]]) -> list[Pair]:
        """Use reliable paragraph ranges to bound the finer sentence search."""
        if not frames:
            return self.align()
        output, i, j = [], 0, 0
        for x, y, a, b, score in frames:
            output.extend(self.window(i, x, j, y))
            whole = self.pair(x, y, a, b, reviewed=True)
            if whole is not None and self._frame_covered(whole, score):
                output.append(replace(whole, score=score, method="embedding"))
            else:
                output.extend(self.window(x, x+a, y, y+b))
            i, j = x+a, y+b
        output.extend(self.window(i, len(self.source), j, len(self.target)))
        return output

    def _frame_covered(self, pair: Pair, score: float) -> bool:
        i, j, a, b = pair.source, pair.target, pair.source_count, pair.target_count
        if score < (.842 if self.minimum == .86 else .72):
            return False
        left = self.source[i:i+a]
        right = self.target[j:j+b]
        source_text = " ".join(row.text for row in left)
        target_text = " ".join(row.text for row in right)
        if set(_DIGITS.findall(source_text)) - set(_DIGITS.findall(target_text)):
            return False
        similarities = self.scores[i:i+a, j:j+b]
        min_row, min_col = self.minimum-.042, self.minimum-.060
        return (all(len(row.text) < 24 or value >= min_row
                    for row, value in zip(left, similarities.max(axis=1)))
                and all(len(row.text) < 12 or value >= min_col
                        for row, value in zip(right, similarities.max(axis=0))))

    def align(self) -> list[Pair]:
        n, m = len(self.source), len(self.target)
        if not n or not m:
            return []
        output, i, j = [], 0, 0

        def window(end_i, end_j):
            # Large regions without anchors still have independent gaps. Search
            # only near the diagonal here; the repair pass searches around
            # each unmatched unit independently.
            size_i, size_j = end_i - i, end_j - j
            if not size_i or not size_j:
                return []
            if max(size_i, size_j) > 175:
                matched = []
                for row in range(i, end_i, 120):
                    edge = min(end_i, row + 120)
                    start = j + round((row - i) * size_j / size_i)
                    stop = j + round((edge - i) * size_j / size_i)
                    if start < stop:
                        # A very disproportionate remainder is left to repair.
                        matched.extend(self.window(row, edge, start, min(stop, start + 175)))
                return matched
            return self.window(i, end_i, j, end_j)

        for x, y in [*self.anchors(), (n, m)]:
            output.extend(window(x, y))
            if x < n:
                output.append(Pair(x, y, 1, 1, float(self.scores[x, y])))
            i, j = x + 1, y + 1
        return output

    def window(self, i: int, end_i: int, j: int, end_j: int) -> list[Pair]:
        if i == end_i or j == end_j or max(end_i-i, end_j-j) > 175:
            return []

        @lru_cache(maxsize=None)
        def candidate(x, y, a, b):
            return self.pair(x, y, a, b)

        def steps(x, y):
            x, y = x + i, y + j
            if self.scores[x, y] < self.minimum - .055:
                return
            for a, b in _SHAPES:
                if x + a <= end_i and y + b <= end_j and (pair := candidate(x, y, a, b)):
                    ratio = sum(len(row.text) for row in self.target[y:y+b]) / max(
                        1, sum(len(row.text) for row in self.source[x:x+a]))
                    reward = (pair.score - self.minimum + .025) * min(a, b)
                    yield a, b, reward - .009 * (a + b - 2) - .012 * abs(log(ratio / .42))

        return [candidate(i+x, j+y, a, b)
                for x, y, a, b in reference_align._optimal(end_i-i, end_j-j, steps)]

    def repair(self, pairs: list[Pair], reviewer=None) -> list[Pair]:
        n, m = len(self.source), len(self.target)
        if not n or not m:
            return pairs
        calls = 0
        rejected = set()

        def span_key(pair: Pair) -> tuple[int, int, int, int]:
            return (pair.source, pair.target, pair.source_count, pair.target_count)

        if reviewer:
            checked = {}
            uncertain = sorted(
                (pair for pair in pairs if pair.score < self.minimum + .022
                 and (pair.source_count != 1 or pair.target_count != 1)),
                key=lambda pair: pair.score,
            )
            for pair in uncertain[:3]:
                left = list(range(pair.source, pair.source+pair.source_count))
                right = list(range(pair.target, pair.target+pair.target_count))
                if reviewer.window(self.source, self.target, left, right) != (left, right):
                    continue
                calls += 1
                try:
                    response = reviewer.pairs(self.source, self.target, left, right)
                except (ValueError, OSError):
                    self.issues["review_failed"] += 1
                    continue
                whole = [left[0], left[-1], right[0], right[-1]]
                if whole in response:
                    checked[pair] = replace(pair, method="verified")
                else:
                    rejected.add(span_key(pair))
                    self.issues["review_rejected_pairs"] += 1
            pairs = [checked.get(pair, pair) for pair in pairs if span_key(pair) not in rejected]

        used_source = {i for p in pairs for i in range(p.source, p.source + p.source_count)}
        used_target = {j for p in pairs for j in range(p.target, p.target + p.target_count)}
        target_fingerprints = Counter(row.text for row in self.target if row.kind != "verbatim")
        self.issues["duplicate_candidates"] += sum(count - 1 for count in target_fingerprints.values())
        added = []
        locations = [pair.source for pair in pairs]

        def expected(i):
            where = bisect_left(locations, i)
            if not locations:
                return round(i * m / n)
            if where == 0:
                following = pairs[0]
                return following.target - (following.source - i)
            before = pairs[where - 1]
            if where < len(pairs):
                following = pairs[where]
                return round(before.target + (i-before.source) * (following.target-before.target)
                             / (following.source-before.source))
            return before.target + (i - before.source)

        def take(candidate):
            if any(i in used_source for i in range(candidate.source, candidate.source + candidate.source_count)):
                return False
            if any(j in used_target for j in range(candidate.target, candidate.target + candidate.target_count)):
                return False
            used_source.update(range(candidate.source, candidate.source + candidate.source_count))
            used_target.update(range(candidate.target, candidate.target + candidate.target_count))
            added.append(candidate)
            return True

        # One independent, wider search for each gap. Crossing the ordered
        # path is fine here; claiming a passage twice is never fine.
        for i in range(n):
            if i in used_source or self.source[i].kind == "verbatim":
                continue
            center = expected(i)
            options = []
            for j in range(max(0, center - 16), min(m, center + 17)):
                if j in used_target:
                    continue
                for a, b in _SHAPES:
                    if (i+a <= n and j+b <= m
                            and not any(k in used_source for k in range(i, i+a))
                            and not any(k in used_target for k in range(j, j+b))
                            and (candidate := self.pair(i, j, a, b)) and span_key(candidate) not in rejected):
                        options.append((candidate.score - .013*(a+b-2), candidate))
            options.sort(key=lambda item: item[0], reverse=True)
            if options and options[0][0] >= self.minimum + .008 and (
                    len(options) == 1 or options[0][0] - options[1][0] >= .009):
                best = options[0][1]
                take(Pair(best.source, best.target, best.source_count, best.target_count, best.score, "search"))

        if reviewer:
            covered = set()
            for i in range(n):
                if i in used_source or i in covered or self.source[i].kind == "verbatim":
                    continue
                if calls >= 12 or getattr(reviewer, "unavailable", False):
                    self.issues["review_budget_exhausted"] += 1
                    break
                center = expected(i)
                left = [k for k in range(i, min(n, i+5))
                        if k not in used_source and self.source[k].kind != "verbatim"]
                right = [k for k in range(max(0, center-16), min(m, center+17))
                         if k not in used_target and self.target[k].kind != "verbatim"]
                right.sort(key=lambda k: float(self.scores[left, k].max()), reverse=True)
                right = sorted(k for k in right[:10] if float(self.scores[left, k].max()) >= self.review_floor)
                if not right:
                    continue
                left, right = reviewer.window(self.source, self.target, left, right)
                if not left or not right:
                    continue
                covered.update(left)
                calls += 1
                try:
                    proposals = reviewer.pairs(self.source, self.target, left, right)
                except (ValueError, OSError):
                    self.issues["review_failed"] += 1
                    continue
                for i1, i2, j1, j2 in proposals:
                    a, b = i2-i1+1, j2-j1+1
                    if (0 < a <= 5 and 0 < b <= 5
                            and all(k in left for k in range(i1, i2+1))
                            and all(k in right for k in range(j1, j2+1))
                            and (candidate := self.pair(i1, j1, a, b, reviewed=True))):
                        if span_key(candidate) not in rejected:
                            take(candidate)
        result = sorted(pairs + added, key=lambda row: row.source)
        last = -1
        for pair in result:
            if pair.target < last:
                self.issues["local_reorder"] += 1
            last = max(last, pair.target)
        return result
