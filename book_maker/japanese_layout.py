"""Reflow adjacent Japanese/Chinese blocks after translation and ruby generation."""
from __future__ import annotations

import math
import re
from copy import deepcopy
from itertools import pairwise

from lxml import etree

# A short dialogue stays in its paragraph. Never move text between original pairs.
_MIN, _TARGET, _MAX = 60, 90, 120
_HAN = re.compile(r"[一-鿿0-9]")
_BOUNDARY = re.compile(r'([。！？!?；;、，]+)[」』”’）】]*|[」』”’](?=[^、，。！？])')
_INLINE = {"ruby", "a", "em", "i", "strong", "b", "span", "small", "sup", "sub"}
_ID = {"id", "{http://www.w3.org/XML/1998/namespace}id"}


def _tag(node):
    return etree.QName(node).localname if isinstance(node.tag, str) else ""


def _base(node):
    """Text offsets count base characters, never ruby labels or fallback marks."""
    if _tag(node) in ("rt", "rp", "rtc", ""):
        return ""
    return (node.text or "") + "".join(_base(c) + (c.tail or "") for c in node)


def _boundaries(text):
    cuts = {0: 0}
    weak = []
    depth = 0
    start = 0
    for match in _BOUNDARY.finditer(text):
        end = match.end()
        piece = text[start:end]
        depth += piece.count("（") - piece.count("）") + piece.count("(") - piece.count(")")
        start = end
        if depth > 0 or end == len(text):
            continue
        if match.group(1) in ("、", "，", "；", ";"):
            weak.append(end)
        else:
            cuts[end] = 0 if match.group(1) else 1
    cuts[len(text)] = 0
    return cuts, weak


def _aligned_stops(src, dst, a, b):
    """Align sentences first. A translated sentence may combine or expand a few originals."""
    xs, ys = sorted(a), sorted(b)
    scale = len(dst) / len(src)
    costs = {(0, 0): 0.0}
    prev = {}
    for i in range(1, len(xs)):
        for j in range(1, len(ys)):
            for left, right in ((1, 1), (1, 2), (2, 1), (1, 3), (3, 1)):
                key = (i - left, j - right)
                if key not in costs:
                    continue
                s = src[xs[key[0]]:xs[i]]
                t = dst[ys[key[1]]:ys[j]]
                ratio = (len(t) + 5) / (len(s) * scale + 5)
                shared = set(_HAN.findall(s)) & set(_HAN.findall(t))
                score = (costs[key] + abs(left - right) * 1.4 + 4 * math.log(ratio) ** 2
                         - min(5, len(shared)) * .45)
                if score < costs.get((i, j), math.inf):
                    costs[i, j] = score
                    prev[i, j] = key
    point = len(xs) - 1, len(ys) - 1
    stops = set()
    while point in prev:
        stops.add((xs[point[0]], ys[point[1]]))
        point = prev[point]
    return stops


def _breaks(src, dst):
    """Optimize a monotone path over paired punctuation, not two separate splits."""
    n, m = len(src), len(dst)
    if n <= _MAX or not m or max(n, m) > 4000:
        return []
    a, weak_a = _boundaries(src)
    b, weak_b = _boundaries(dst)
    if len(a) * len(b) > 12000:
        return []
    stops = _aligned_stops(src, dst, a, b)
    if not stops:
        return []
    # Allow clause breaks for an unusually long sentence, never a raw character cut.
    if any(j - i > _MAX for i, j in pairwise(a)):
        # Keep clause search bounded even in punctuation-heavy input.
        if len(weak_a) * len(weak_b) > 1500:
            return []
        a.update((k, 3) for k in weak_a)
        b.update((k, 3) for k in weak_b)
    if len(a) * len(b) > 12000:
        return []
    scale = m / n
    shared = set(_HAN.findall(src)) & set(_HAN.findall(dst))
    anchors = [(src.index(c), dst.index(c)) for c in shared if src.count(c) == dst.count(c) == 1]
    questions_a = {x: src.count("？", 0, x) + src.count("?", 0, x) for x in a}
    questions_b = {y: dst.count("？", 0, y) + dst.count("?", 0, y) for y in b}
    costs = {(0, 0): 0.0}
    prev = {}
    for x in sorted(a):
        if not x:
            continue
        candidates = [(pt, cost) for pt, cost in costs.items() if 24 <= x - pt[0] <= 240]
        for y in sorted(b):
            if not y or (x == n) != (y == m) or abs(y - x * scale) > max(38, m * .14):
                continue
            if (x, y) not in stops and not (a[x] == b[y] == 3):
                continue
            crossing = sum((i < x) != (j < y) for i, j in anchors)
            boundary = a[x] + b[y] + 3 * crossing + abs(y - x * scale) / 15
            if src[x-1] in "！？?" and dst[y-1] not in "！？?":
                boundary += 4
            if questions_a[n] == questions_b[m] and questions_a[x] != questions_b[y]:
                boundary += 12
            best = math.inf
            for (i, j), cost in candidates:
                length, translated = x - i, y - j
                if translated < 8:
                    continue
                ratio = translated / (length * scale)
                if not .38 <= ratio <= 2.2:
                    continue
                outside = max((_MIN - length) / 13, (length - _MAX) / 1.4, 0)
                score = (cost + boundary + (6 if length > _MAX else 1) + ((length - _TARGET) / 40) ** 2
                         + outside ** 2 + 9 * math.log(ratio) ** 2)
                if score < best:
                    prev[x, y] = (i, j)
                    best = score
            if best < math.inf:
                costs[x, y] = best
    point = (n, m)
    if point not in prev:
        return []
    path = [point]
    while point != (0, 0):
        point = prev[point]
        path.append(point)
    return path[::-1] if len(path) > 2 else []


def _leaf(box):
    if _tag(box) not in ("p", "div", "span"):
        return None
    if len(box) == 1 and _tag(box[0]) == "p" and not (box.text or "").strip() and not (box[0].tail or "").strip():
        box = box[0]
    return box if all(_tag(child) in _INLINE for child in box) else None


def _shell(node, first):
    attrs = {k: v for k, v in node.attrib.items() if first or k not in _ID}
    return node.makeelement(node.tag, attrib=attrs)


def _split(box, leaf, ends):
    """Slice only text/tails. Each inline subtree belongs wholly to one part."""
    parts, targets = [], []
    pos = 0
    for index in range(len(ends)):
        node = _shell(leaf, not index)
        if leaf is box:
            wrapper = node
        else:
            wrapper = _shell(box, not index)
            wrapper.append(node)
            if not index:
                wrapper.text = box.text
        parts.append(wrapper)
        targets.append(node)
    index = 0
    for child in [None, *leaf]:
        target = targets[index]
        if child is not None:
            size = len(_base(child))
            if pos + size > ends[index]:
                return []
            item = deepcopy(child)
            item.tail = None
            target.append(item)
            pos += size
        text = (leaf.text if child is None else child.tail) or ""
        while text:
            if pos == ends[index]:
                index += 1
                target = targets[index]
            count = min(len(text), ends[index] - pos)
            if len(target):
                target[-1].tail = text[:count]
            else:
                target.text = text[:count]
            text = text[count:]
            pos += count
        if pos == ends[index] and index + 1 < len(ends):
            index += 1
    if leaf is not box:
        targets[-1].tail = leaf.tail
    parts[-1].tail = box.tail
    return parts


def _first_bilingual_role(body):
    """Detect whether this document uses source-first or translation-first pairs."""
    for node in body.iter():
        if not isinstance(node.tag, str):
            continue
        classes = node.get("class", "").split()
        is_src = "bilingual-source" in classes
        is_dst = "bilingual-translation" in classes
        if is_src and not is_dst:
            return "source"
        if is_dst and not is_src:
            return "translation"
    return None


def reflow(body):
    """Respect source-first and translation-first order. Skip unsafe or ambiguous markup."""
    first_role = _first_bilingual_role(body)
    if first_role is None:
        return 0
    second_role = "translation" if first_role == "source" else "source"
    first_cls = "bilingual-" + first_role
    second_cls = "bilingual-" + second_role

    count = 0
    consumed = set()
    for first in list(body.iter()):
        if not isinstance(first.tag, str) or first.getparent() is None or first in consumed:
            continue
        c0 = first.get("class", "").split()
        if first_cls not in c0 or second_cls in c0:
            continue
        second = first.getnext()
        if second is None or second in consumed or (first.tail or "").strip():
            continue
        c1 = second.get("class", "").split()
        if second_cls not in c1 or first_cls in c1:
            continue
        consumed.add(first)
        consumed.add(second)
        src, dst = (first, second) if first_role == "source" else (second, first)
        a, b = _leaf(src), _leaf(dst)
        if a is None or b is None:
            continue
        source = _base(a)
        if not re.search("[ぁ-ゖァ-ヶ]", source):
            continue
        path = _breaks(source, _base(b))
        if not path:
            continue
        sources = _split(src, a, [x for x, _ in path[1:]])
        translations = _split(dst, b, [y for _, y in path[1:]])
        if not sources or not translations:
            continue
        if ("".join(map(_base, sources)) != _base(src)
                or "".join(map(_base, translations)) != _base(dst)):
            continue
        parent = first.getparent()
        paired = (_tag(parent) == "div" and parent.getparent() is not None and len(parent) == 2
                  and "pair" in parent.get("class", "").split())
        if paired and (parent.text or "").strip():
            continue
        for i, (s, t) in enumerate(zip(sources, translations)):
            left, right = (s, t) if first is src else (t, s)
            if paired:
                box = _shell(parent, i == 0)
                if i == 0:
                    box.text = parent.text
                box.extend((left, right))
                parent.addprevious(box)
            else:
                first.addprevious(left)
                first.addprevious(right)
        if paired:
            box.tail = parent.tail
            parent.getparent().remove(parent)
        else:
            parent.remove(first)
            parent.remove(second)
        count += len(sources) - 1
    return count
