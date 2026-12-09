"""Rebuild safe EPUB content from a vision job's reviewed Markdown."""

from __future__ import annotations

import re

from ebooklib import epub
from lxml import etree

from book_maker.loader.helper import BILINGUAL_CSS, BILINGUAL_CSS_FILE_NAME

from . import ebook_builder, vlm_renderer
from .models import Chapter
from .vlm_translator import bilingual_pairs, replace_drawing_code

_HEADING = re.compile(r"^(#{1,4})\s+(.+)$")
_CHAPTER = re.compile(r"^(?:第[一二三四五六七八九十百0-9]+[章节部篇]|Chapter\s+\d+)", re.I)
_LIST = re.compile(r"^([-*+] |\d+\. )(.+)$")
_END = re.compile(r"""[。！？.!?…；;:：]["'”’』」）)]*$""")
_INLINE_MATH = re.compile(r"(?<![\\$])\$(?!\$)([^$\n]+)\$(?!\$)")
_SIMPLE_MATH = re.compile(r"[\w\s+−=×·<>≤≥≠∞∈∑√.,()/\-]+")
_SCRIPT = re.compile(r"([_^])(?:\{([+\-0-9]+)\}|([0-9]))")
_FIGURE_CAPTION = re.compile(r"^(?:图|Figure|Fig\.)\s*\d+(?:[.\-]\d+)*\s*(?:[:：.]\s*|[—–]\s*)(?=\S)", re.I)
_SUPER = str.maketrans("0123456789+-", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻")
_SUB = str.maketrans("0123456789+-", "₀₁₂₃₄₅₆₇₈₉₊₋")


def _readable_inline_math(match: re.Match) -> str:
    value = match[1]
    for command, symbol in {"mathbb": "ℝ", "times": "×", "cdot": "·", "leq": "≤",
                            "geq": "≥", "neq": "≠", "infty": "∞", "in": "∈"}.items():
        pattern = r"\\mathbb\s*\{R\}" if command == "mathbb" else rf"\\{command}\b"
        value = re.sub(pattern, symbol, value)
    value = _SCRIPT.sub(lambda m: (m[2] or m[3]).translate(_SUPER if m[1] == "^" else _SUB), value)
    if value == match[1] or "_" in value or not _SIMPLE_MATH.fullmatch(value):
        return match[0]
    return value


def clean(text: str) -> str:
    # XML 1.0 excludes control characters; all markup comes from our own elements.
    return "".join(c for c in text if c in "\n\t\r" or 32 <= ord(c) <= 0xD7FF
                   or 0xE000 <= ord(c) <= 0xFFFD or 0x10000 <= ord(c) <= 0x10FFFF)


def literal(parent, tag: str, text: str):
    node = etree.SubElement(parent, tag)
    node.text = clean(text if tag == "code" else _INLINE_MATH.sub(_readable_inline_math, text))
    return node


def _figure_lines(text: str) -> str:
    return "\n".join(
        f"[FIGURE: {line.strip()}]" if _FIGURE_CAPTION.match(line.strip()) else line
        for line in replace_drawing_code(text).splitlines()
    )


def markdown(parent, text: str, image: str | None = None) -> None:
    lines = _figure_lines(text).splitlines()
    pos = 0
    while pos < len(lines):
        line = lines[pos].strip()
        pos += 1
        if not line:
            continue
        heading = _HEADING.match(line)
        bullet = _LIST.match(line)
        if heading:
            literal(parent, f"h{len(heading[1])}", heading[2])
        elif bullet:
            ordered = bullet[1][0].isdigit()
            group = etree.SubElement(parent, "ol" if ordered else "ul")
            literal(group, "li", bullet[2])
            while pos < len(lines):
                following = _LIST.match(lines[pos].strip())
                if not following or following[1][0].isdigit() != ordered:
                    break
                literal(group, "li", following[2])
                pos += 1
        elif line.startswith("[FIGURE:") and line.endswith("]"):
            figure = etree.SubElement(parent, "figure")
            if image:
                etree.SubElement(figure, "img", src=image, alt="PDF page image")
            literal(figure, "figcaption", line[8:-1].strip())
        elif line.startswith(("```", "$$")):
            fence = line[:3] if line.startswith("```") else "$$"
            body = []
            while pos < len(lines) and not lines[pos].strip().startswith(fence):
                body.append(lines[pos])
                pos += 1
            if pos < len(lines):
                pos += 1
            literal(etree.SubElement(parent, "pre"), "code",
                    "\n".join(body) if body else line)
        elif (line.startswith("|") and pos < len(lines)
              and re.fullmatch(r"[| :\-]+", lines[pos].strip()) and "-" in lines[pos]):
            table = etree.SubElement(parent, "table")
            header = etree.SubElement(etree.SubElement(table, "thead"), "tr")
            for cell in line.strip("|").split("|"):
                literal(header, "th", cell.strip())
            pos += 1
            tbody = etree.SubElement(table, "tbody")
            while pos < len(lines) and lines[pos].strip().startswith("|"):
                row = etree.SubElement(tbody, "tr")
                for cell in lines[pos].strip().strip("|").split("|"):
                    literal(row, "td", cell.strip())
                pos += 1
        elif line.startswith("> "):
            literal(etree.SubElement(parent, "blockquote"), "p", line[2:])
        else:
            body = [line]
            while pos < len(lines):
                following = lines[pos].strip()
                if (not following or _HEADING.match(following) or _LIST.match(following)
                        or following.startswith(("|", ">", "```", "$$", "[FIGURE:"))):
                    break
                body.append(following)
                pos += 1
            literal(parent, "p", " ".join(body))


def _merge(previous, current) -> None:
    if not len(previous) or not len(current):
        return
    left, right = previous[-1], current[0]
    if left.tag == right.tag == "p" and not _END.search(left.text or ""):
        if not left.text or not right.text:
            return
        if re.match(r"^[A-Z0-9]", right.text):
            return
        gap = " " if left.text[-1:].isascii() and right.text[:1].isascii() else ""
        left.text += gap + right.text
        current.remove(right)


def _heading(text: str) -> str:
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("# "):
            return line[2:].strip()
        if _CHAPTER.match(line.lstrip("# ")):
            return line.lstrip("# ")
    return ""


def build(cfg, pdf, rows, target, cover_path=None) -> None:
    book = epub.EpubBook()
    book.set_identifier(f"{cfg.doc_id}:{cfg.vlm_scope}")
    book.set_language(cfg.vlm_target)
    fallback = cfg.title or pdf.metadata.get("title") or "PDF"
    book.set_title(fallback)
    author = cfg.author or pdf.metadata.get("author")
    if author:
        book.add_author(author)
    if cover_path:
        book.set_cover(cover_path.name, cover_path.read_bytes())
    css = epub.EpubItem(uid="bilingual_css", file_name=BILINGUAL_CSS_FILE_NAME,
                       media_type="text/css", content=BILINGUAL_CSS.encode("utf-8"))
    book.add_item(css)
    selected = {row["page_number"] for row in rows}
    marks = [(level, title, page) for level, title, page in pdf.get_toc()
             if page in selected and title]
    bookmarks = {}
    for level, title, page in marks:
        bookmarks.setdefault(page, (level, title))

    entries = []
    chapter = etree.Element("div")
    title, level = fallback, 1
    previous_page = None
    previous_region = None
    chapter_start = rows[0]["page_number"]

    def flush():
        if not len(chapter):
            return
        item = epub.EpubHtml(title=title, file_name=f"ch{len(entries) + 1:03d}.xhtml",
                            lang=cfg.vlm_target)
        item.content = etree.tostring(chapter, encoding="utf-8")
        item.add_item(css)
        book.add_item(item)
        entries.append((item, Chapter(title=title, level=level, source="vlm")))

    for row in rows:
        number, part = row["page_number"], row["split_part"]
        if row["status"] == "skipped_blank" and not row["edited_md"]:
            continue
        text = row["edited_md"] if row["edited_md"] is not None else row["raw_markdown"]
        failed = (row["status"] not in ("done", "skipped_blank") and row["edited_md"] is None
                  and row.get("finish_reason") != "drawing_code")
        pairs = bilingual_pairs(text) if cfg.vlm_output == "bilingual" and not failed and text.strip() else []
        structure = "\n".join(tr for _, tr in pairs) if pairs else text
        discovered = _heading(structure) if not failed and not bookmarks else ""
        bookmark = bookmarks.get(number) if number != previous_page else None
        if bookmark or discovered or number - chapter_start >= 20 and not bookmarks:
            flush()
            chapter = etree.Element("div")
            level, title = bookmark or (1, discovered or f"{number}")
            chapter_start = number
            previous_region = None
        region = etree.SubElement(chapter, "div", id=f"page-{number}-{part}")
        image = None
        if cfg.vlm_embed_figures and "[FIGURE:" in _figure_lines(structure) and not failed:
            image = f"images/page-{number}-{part}.jpg"
            page = pdf[number - 1]
            clip = dict(vlm_renderer.regions(page, cfg.vlm_split)).get(part, page.rect)
            book.add_item(epub.EpubItem(uid=f"img-{number}-{part}", file_name=image,
                                        media_type="image/jpeg", content=vlm_renderer.render(page, clip)))
        if failed:
            literal(region, "p", f"[Page {number} · 待校对 / Needs review]")
            previous_region = None
        elif pairs:
            for source, translation in pairs:
                markdown(etree.SubElement(region, "div", {"class": "bilingual-source"}), source)
                markdown(etree.SubElement(region, "div", {"class": "bilingual-translation"}), translation, image)
            if previous_region is not None and cfg.stitch_paragraphs and number == previous_page + 1:
                if (len(previous_region) >= 2 and len(region) >= 2
                        and all(len(n) == 1 and n[0].tag == "p"
                                for n in (previous_region[-2], previous_region[-1], region[0], region[1]))
                        and all(not _END.search(n[0].text or "") for n in (previous_region[-2], previous_region[-1]))
                        and not any(re.match(r"^[A-Z0-9]", n[0].text or "") for n in (region[0], region[1]))):
                    _merge(previous_region[-2], region[0])
                    _merge(previous_region[-1], region[1])
                    region.remove(region[0])
                    region.remove(region[0])
            previous_region = region
        else:
            markdown(region, text, image)
            if previous_region is not None and cfg.stitch_paragraphs and number == previous_page + 1:
                _merge(previous_region, region)
            previous_region = region
        previous_page = number
    flush()
    if not entries:
        raise ValueError("没有可打包的译文")
    book.add_item(epub.EpubNav())
    book.add_item(epub.EpubNcx())
    book.toc = ebook_builder._build_toc(entries)
    book.spine = ["nav"] + [item for item, _ in entries]
    epub.write_epub(str(target), book)
