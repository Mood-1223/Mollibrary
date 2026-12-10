"""Chapter-level orchestration for unattended reference-assisted EPUB merges."""
from __future__ import annotations

from collections import Counter, defaultdict
from pathlib import Path
from time import perf_counter
from urllib.parse import unquote, urlsplit
from zipfile import ZipFile
import posixpath
import re

from book_maker import auto_alignment as alignment, epub_merge as epub, reference_align
from book_maker.reference_translate import TranslationUnit


def _toc_titles(book: ZipFile) -> dict[str, str]:
    package_path, package = epub._package(book)
    titles = {}
    for item in package.findall(".//{*}manifest/{*}item"):
        is_nav = "nav" in item.get("properties", "").split()
        if not is_nav and item.get("media-type") != "application/x-dtbncx+xml":
            continue
        path = posixpath.normpath(posixpath.join(posixpath.dirname(package_path),
                                                unquote(item.get("href", ""))))
        if path not in book.namelist():
            continue
        root = epub._xml(book, path)
        if is_nav:
            nav = next((node for node in root.iter("{*}nav")
                        if "toc" in node.get("{http://www.idpf.org/2007/ops}type", "").split()), None)
            links = [(node.get("href"), epub._text(node)) for node in nav.iter("{*}a")] if nav is not None else []
        else:
            links = [(node.get("src"), label) for point in root.iter("{*}navPoint")
                     if (node := point.find("./{*}content")) is not None
                     and (label := point.findtext("./{*}navLabel/{*}text"))]
        for href, title in links:
            if href and title:
                url = urlsplit(href)
                if not url.scheme and not url.netloc:
                    key = posixpath.normpath(posixpath.join(posixpath.dirname(path), unquote(url.path)))
                    titles.setdefault(key, title)
    return titles


_CHAPTER_NUMBER = re.compile(r"^\s*chapter\s+([a-z]+|\d+)\b|^\s*第\s*([一二三四五六七八九十百零〇\d]+)\s*[章回节]", re.I)
_EN_NUMBERS = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split()
_ZH_NUMBERS = "零一二三四五六七八九"


def _chapter_number(title: str) -> int | None:
    match = _CHAPTER_NUMBER.match(title)
    if not match:
        return None
    value = (match[1] or match[2]).lower().replace("〇", "零")
    if value.isdecimal():
        return int(value)
    if value in _EN_NUMBERS:
        return _EN_NUMBERS.index(value)
    if all(char in _ZH_NUMBERS + "十〇" for char in value):
        high, separator, low = value.partition("十")
        if separator:
            return (_ZH_NUMBERS.index(high) if len(high) == 1 else 1)*10 + (
                _ZH_NUMBERS.index(low) if len(low) == 1 else 0)
        return _ZH_NUMBERS.index(value) if len(value) == 1 and value in _ZH_NUMBERS else None
    roman = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100}
    if value and all(char in roman for char in value):
        amounts = [roman[char] for char in value]
        return sum(-a if a < b else a for a, b in zip(amounts, amounts[1:] + [0]))
    return None


def _body_chapters(book: ZipFile, translated: bool, toc: dict) -> list[epub.Chapter]:
    _, package = epub._package(book)
    title = (package.findtext(".//{*}metadata/{*}title") or "").casefold().strip()
    output = []
    for path in epub._spine(book):
        chapter = epub._chapter(book, path, translated, extended=True)
        label = toc.get(path, chapter.title).casefold().strip()
        if not chapter.paragraphs or label in {"contents", "table of contents", "目录", "目錄"}:
            continue
        if (not output and label == title and sum(len(row.words) for row in chapter.paragraphs) < 1400):
            continue
        output.append(chapter)
    return output


def _signature(chapter: epub.Chapter) -> list[str]:
    prose = [p.words for p in chapter.paragraphs if p.kind not in {"note", "list"}]
    rows = [text for text in prose if len(text) > 28]
    # A length filter can keep most of a short English chapter while dropping
    # its Chinese sentences. Use the full prose sample when evidence is sparse.
    if len(prose) <= 5 or len(rows) < 3:
        rows = prose or [p.words for p in chapter.paragraphs]
    indexes = sorted({0, len(rows)//5, len(rows)//2, len(rows)*4//5, len(rows)-1})
    return [rows[index][:340] for index in indexes]


def chapter_ranges(left, right, left_toc, right_toc, encode, model):
    if not left or not right:
        return []
    # A table-of-contents label and an XHTML heading can both be misleading.
    # Body samples distributed through the chapter supply independent evidence.
    def records(chapters, toc):
        return [[c.title, toc.get(c.path, c.title), *_signature(c)] for c in chapters]

    a, b = records(left, left_toc), records(right, right_toc)
    vectors = encode([text for row in a+b for text in row])
    cursor, parts = 0, []
    for row in a+b:
        parts.append(vectors[cursor:cursor+len(row)])
        cursor += len(row)
    n, m = len(a), len(b)
    import numpy as np
    body_min = .80 if model == "e5" else .47
    body = np.empty((n, m), dtype=float)
    reward = np.empty((n, m), dtype=float)
    left_titles = Counter(row[1] for row in a)
    right_titles = Counter(row[1] for row in b)
    num_a = [_chapter_number(row[1]) or _chapter_number(row[0]) for row in a]
    num_b = [_chapter_number(row[1]) or _chapter_number(row[0]) for row in b]
    size_a = [sum(len(p.words) for p in chapter.paragraphs) for chapter in left]
    size_b = [sum(len(p.words) for p in chapter.paragraphs) for chapter in right]
    for i, x in enumerate(parts[:n]):
        for j, y in enumerate(parts[n:]):
            scores = x[2:] @ y[2:].T
            body[i, j] = min(scores.max(axis=0).mean(), scores.max(axis=1).mean())
            heading = float((x[:2] @ y[:2].T).max())
            title_weight = .70 if left_titles[a[i][1]] == right_titles[b[j][1]] == 1 else .15
            heading_baseline = .81 if model == "e5" else .55
            ordinal = .0
            if num_a[i] and num_b[j]:
                ordinal = .04 if num_a[i] == num_b[j] else -.035
            reward[i, j] = float(body[i, j]) + title_weight * (heading - heading_baseline) + ordinal

    def candidates(i, j):
        for u, v in ((1, 1), (1, 2), (2, 1), (2, 2)):
            if i+u <= n and j+v <= m:
                scores = body[i:i+u, j:j+v]
                evidence = min(float(scores.max(axis=0).min()), float(scores.max(axis=1).min()))
                if evidence < body_min:
                    continue
                score = float(reward[i:i+u, j:j+v].mean())
                # Prefer distinct 1:1 chapters unless both halves of a
                # split/merged chapter have supporting body anchors.
                if u > 1 or v > 1:
                    sizes = size_a[i:i+u] if u > 1 else size_b[j:j+v]
                    if min(sizes) < .24 * max(sizes) or evidence < body_min + .017:
                        continue
                    if (u == v and min(body[i, j], body[i+1, j+1]) >= body_min + .01):
                        continue
                yield u, v, (score - body_min + .020) * max(u, v) - .056 * (u+v-2)

    return reference_align._optimal(n, m, candidates)


_LANG_ALIASES = {"en": "en", "eng": "en", "zh": "zh", "zho": "zh", "chi": "zh"}


def _paragraph_frames(source, target, lrows, rrows, encode, model):
    if len(source) != 1 or len(target) != 1 or max(
            len(source[0].paragraphs), len(target[0].paragraphs)) > reference_align.MAX_CHAPTER_BLOCKS:
        return []
    minimum = .84 if model == "e5" else .62
    try:
        plan = reference_align.align_chapter(None, source[0], target[0], encode=encode,
                                             floor=.77 if model == "e5" else .51)
    except epub.MergeError:
        return []
    first, second = defaultdict(list), defaultdict(list)
    for index, row in enumerate(lrows):
        first[row.block].append(index)
    for index, row in enumerate(rrows):
        second[row.block].append(index)
    return [(first[row["source_from"]][0], second[row["translation_from"]][0],
             first[row["source_to"]][-1] - first[row["source_from"]][0] + 1,
             second[row["translation_to"]][-1] - second[row["translation_from"]][0] + 1,
             row["score"]) for row in plan["rows"]
            if row["score"] is not None and row["score"] >= minimum]


def _group_blocks(chapter: epub.Chapter, left, pairs, granularity):
    """Project sentence ranges back to the smallest legal original XHTML range."""
    spans = [(left[p.source].block, left[p.source + p.source_count - 1].block)
             for p in pairs if left[p.source].chapter == chapter.path]
    grouped = []
    for start, stop in sorted(spans):
        if grouped and start <= grouped[-1][1]:
            grouped[-1][1] = max(stop, grouped[-1][1])
        else:
            grouped.append([start, stop])
    bounds, start = [], 1
    for first, last in grouped:
        bounds.extend((i, i) for i in range(start, first))
        bounds.append((first, last))
        start = last+1
    bounds.extend((i, i) for i in range(start, len(chapter.paragraphs)+1))
    if granularity == "paragraph":
        return bounds
    result = []
    for first, last in bounds:
        if result and last-result[-1][0] < 3:
            try:
                epub._source_group(chapter, result[-1][0], last)
            except epub.MergeError:
                pass
            else:
                if all(p.kind == "paragraph" for p in chapter.paragraphs[result[-1][0]-1:last]):
                    result[-1] = (result[-1][0], last)
                    continue
        result.append((first, last))
    return result


def _published(rows):
    passages = []
    previous = None
    for row in rows:
        key = row.chapter, row.block
        if key == previous:
            gap = " " if passages[-1][-1:].isascii() and row.text[:1].isascii() else ""
            passages[-1] += gap + row.text
        else:
            passages.append(row.text)
        previous = key
    return passages


def _apply(chapters, left, right, pairs, granularity, translate, issues):
    editions, audit = {}, []
    by_index = {}
    for pair in pairs:
        for i in range(pair.source, pair.source+pair.source_count):
            by_index[i] = pair
    per_block = defaultdict(list)
    for index, row in enumerate(left):
        per_block[row.chapter, row.block].append(index)
    missing = [index for index, row in enumerate(left)
               if index not in by_index and row.kind != "verbatim"]
    missing_set = set(missing)
    issues["missing_units"] += len(missing)
    issues["unused_reference_units"] += sum(row.kind != "verbatim" for row in right) - sum(
        p.target_count for p in pairs)
    groups, units = {}, []
    for i in missing:
        row = left[i]
        if i-1 in missing_set and left[i-1].chapter == row.chapter and left[i-1].block == row.block:
            continue
        end = i+1
        while end in missing_set and left[end].chapter == row.chapter and left[end].block == row.block:
            end += 1
        groups[i] = end
        units.append(TranslationUnit(str(i), " ".join(part.text for part in left[i:end])))
    # A weak or missing chapter mapping is reported. Translating it all
    # would hide a chapter matching failure and could translate an unrelated edition.
    generated = translate(units) if translate and units and pairs else {}
    if translate and pairs:
        issues["unfilled_translation_units"] += sum(
            groups[int(unit.key)]-int(unit.key) for unit in units if unit.key not in generated)
    for chapter in chapters:
        output = []
        for start, stop in _group_blocks(chapter, left, pairs, granularity):
            indexes = [i for block in range(start, stop+1) for i in per_block[chapter.path, block]]
            decisions, chunks = [], []
            published = sorted({by_index[i] for i in indexes if i in by_index}, key=lambda row: row.source)
            # One display block follows the published edition's reading order.
            # Across display blocks, the source spine/paragraph order wins.
            ordered = sorted(published, key=lambda row: row.target)
            replacements = dict(zip((row.source for row in published), ordered))
            for i in indexes:
                if pair := replacements.get(i):
                    refs = right[pair.target:pair.target+pair.target_count]
                    decisions.append({"from": pair.source, "to": pair.source+pair.source_count-1,
                                      "method": pair.method, "score": round(pair.score, 4),
                                      "reference": [[row.chapter, row.block, row.part] for row in refs]})
                    chunks.append((i, refs))
                elif left[i].kind == "verbatim":
                    decisions.append({"from": i, "to": i, "method": "verbatim"})
                elif i in groups:
                    words = generated.get(str(i))
                    method = "translation" if words else "original_only"
                    decisions.append({"from": i, "to": groups[i]-1, "method": method})
                    if words:
                        chunks.append((i, words))
            methods = {d["method"] for d in decisions}
            if "original_only" in methods and len(methods) > 1:
                issues["partially_covered_blocks"] += stop-start+1
            if sum(1 for d in decisions if d["method"] in {"embedding", "search", "llm", "verified"}) and (
                    "translation" in methods or "original_only" in methods):
                issues["partial_reference_blocks"] += stop-start+1
            texts = []
            consecutive = []
            for _, item in chunks:
                if isinstance(item, str):
                    texts.extend(_published(consecutive))
                    texts.append(item)
                    consecutive = []
                else:
                    consecutive.extend(item)
            texts.extend(_published(consecutive))
            if texts:
                try:
                    epub._source_group(chapter, start, stop)
                except epub.MergeError:
                    issues["unsupported_layout_blocks"] += stop-start+1
                    decisions = [{"from": indexes[0], "to": indexes[-1], "method": "original_only"}]
                else:
                    output.append({"start": start, "end": stop, "texts": texts, "language": "zh"})
            for decision in decisions:
                decision["source"] = [[row.chapter, row.block, row.part]
                                      for row in left[decision["from"]:decision["to"]+1]]
            audit.append({"chapter": chapter.path, "start": start, "end": stop, "ranges": decisions})
        editions[chapter.path] = output
    return editions, audit


def merge_books(source: Path, translation: Path, request: dict, encode, checkpoint: dict,
                save, *, reviewer=None, translator=None, run_id: str) -> dict:
    started = perf_counter()
    versions = request["source_revision"], request["translation_revision"]
    epub.check_revisions(source, translation, *versions)
    model, granularity = request["embedding"], request["granularity"]
    with ZipFile(source) as original, ZipFile(translation) as published:
        left_toc, right_toc = _toc_titles(original), _toc_titles(published)
        left = _body_chapters(original, False, left_toc)
        right = _body_chapters(published, True, right_toc)
        if not left or not right:
            raise epub.MergeError("无法从原版或译本提取正文 / No usable body text found.")
        languages = (epub.book_language(original), epub.book_language(published))
        if any(lang and _LANG_ALIASES.get(lang.lower().replace("_", "-").split("-")[0]) != expected
               for lang, expected in zip(languages, ("en", "zh"))):
            raise epub.MergeError("请选择英文原版和中文译本 / Select the English original and Chinese edition.")
        if any(c.bilingual for c in left):
            raise epub.MergeError("请选择未合并的英文原版 / Select the original English edition.")
        if "plan" not in checkpoint:
            save("chapters", 0, len(left))
            ranges = chapter_ranges(left, right, left_toc, right_toc, encode, model)
            limit = min(request["chapter_limit"] or len(left), len(left))
            plan, cursor = [], 0
            for i, j, a, b in ranges:
                if i >= limit:
                    break
                plan.extend(([index], []) for index in range(cursor, i))
                plan.append((list(range(i, min(i+a, limit))), list(range(j, j+b))))
                cursor = i+a
            plan.extend(([i], []) for i in range(cursor, limit))
            checkpoint["plan"] = plan
            checkpoint["completed"] = []
            save("aligning", 0, limit)

    total = sum(len(indices) for indices, _ in checkpoint["plan"])
    for job, (src, ref) in enumerate(checkpoint["plan"]):
        if job < len(checkpoint["completed"]):
            continue
        done = sum(len(indices) for indices, _ in checkpoint["plan"][:job])
        save("aligning", done, total)
        epub.check_revisions(source, translation, *versions)
        lc, rc = [left[i] for i in src], [right[i] for i in ref]
        lrows = alignment.units(lc, request.get("split", True))
        rrows = alignment.units(rc, request.get("split", True))
        issues = Counter()
        if not ref:
            issues["unmatched_chapters"] = len(src)
        if len(lrows)*len(rrows) > 14_000_000:
            # Process very large XHTML files in bounded regions. The fallback
            # preserves text instead of guessing a distant chapter pairing.
            issues["alignment_too_large"] += 1
            rrows = []
        search = alignment.Search(lrows, rrows, encode, model)
        frames = []
        if lrows and rrows and request.get("framing", request.get("mode") == "quality"):
            frames = _paragraph_frames(lc, rc, lrows, rrows, encode, model)
        pairs = search.framed(frames) if frames else search.align()
        if request.get("repair", True):
            save("repairing", done, total)
            pairs = search.repair(pairs, reviewer)
        issues.update(search.issues)
        save("translating", done, total)
        editions, audit = _apply(lc, lrows, rrows, pairs, granularity, translator, issues)
        checkpoint["completed"].append({"editions": editions, "audit": audit,
                                        "issues": dict(issues), "seconds": perf_counter()-started})
        started = perf_counter()
        save("aligning", done+len(src), total)

    save("exporting", total, total)
    issues, counts, units = Counter(), Counter(), Counter()
    editions, audit = {}, []
    for chapter in checkpoint["completed"]:
        issues.update(chapter["issues"])
        editions.update({key: [epub.EditionBlock(**block) for block in blocks]
                         for key, blocks in chapter["editions"].items()})
        audit.extend(chapter["audit"])
    origins = {"embedding", "search", "llm", "verified"}
    for block in audit:
        methods = defaultdict(set)
        for entry in block["ranges"]:
            method = entry["method"]
            units[method] += len(entry["source"])
            for _, number, _ in entry["source"]:
                methods[number].add(method)
        for number in range(block["start"], block["end"]+1):
            count = methods[number]
            counts["source"] += 1
            if count & origins:
                counts["reused"] += 1
            if count and not count - origins:
                counts["fully_reused"] += 1
            if "translation" in count:
                counts["translated"] += 1
            if not count - {"original_only", "verbatim"}:
                counts["original_only"] += 1
            if count & {"llm", "verified"}:
                counts["verified"] += 1
            if count & {"llm", "search"}:
                counts["repaired"] += 1
    result = epub.export_edition(source, translation, *versions, editions, extended=True, run_id=run_id)
    result["path"] = result["name"]
    result["report"] = {
        **{f"{key}_blocks": counts[key] for key in ("source", "reused", "fully_reused", "translated", "original_only", "verified", "repaired")},
        "issues": {key: value for key, value in issues.items() if value},
        "source_units": sum(units.values()), "unit_origins": dict(units), "manual_interventions": 0,
        "seconds": round(sum(chapter["seconds"] for chapter in checkpoint["completed"]) + perf_counter()-started, 3),
        "epub_valid": True, "chapter_limit": request["chapter_limit"], "embedding": model,
    }
    return result
