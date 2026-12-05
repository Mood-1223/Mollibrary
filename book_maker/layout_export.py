"""Zero-retranslation layout updates for existing bilingual EPUB files."""

from __future__ import annotations

import hashlib
import io
import math
import os
import posixpath
import re
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from ebooklib import ITEM_DOCUMENT, epub
from lxml import etree

from book_maker.epub_validator import EpubValidationReport, validate_epub
from book_maker.loader.epub_loader import (
    BILINGUAL_CSS_FILE_NAME,
    BILINGUAL_SOURCE_CLASS,
    BILINGUAL_TRANSLATION_CLASS,
    _read_epub_safe,
    _write_epub_raw,
)

_CSS_START = "/* mollibrary-layout:start */"
_CSS_END = "/* mollibrary-layout:end */"
_CSS_BLOCK_RE = re.compile(re.escape(_CSS_START) + r".*?" + re.escape(_CSS_END), re.S)
_LAYOUT_TAIL = re.compile(r"_layout_[0-9a-f]{12}$")


def _strip_layout_tails(stem: str) -> str:
    while _LAYOUT_TAIL.search(stem):
        stem = _LAYOUT_TAIL.sub("", stem)
    return stem


class LayoutExportError(ValueError):
    """Expected, user-correctable error while creating a layout EPUB."""

    def __init__(self, message: str, *, cause: str = "layout_failed",
                 issues: list[dict[str, str]] | None = None):
        super().__init__(message)
        self.cause = cause
        self.issues = issues or []


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _integer(value: Any, key: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise LayoutExportError(f"Invalid layout value: {key}", cause="invalid_layout")
    return value


def _number(value: Any, key: str, minimum: float, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise LayoutExportError(f"Invalid layout value: {key}", cause="invalid_layout")
    try:
        number = float(value)
    except (OverflowError, ValueError):
        raise LayoutExportError(f"Invalid layout value: {key}", cause="invalid_layout") from None
    if not math.isfinite(number) or not minimum <= number <= maximum:
        raise LayoutExportError(f"Invalid layout value: {key}", cause="invalid_layout")
    return number


def normalize_layout_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """Validate the shared browser/export settings again at the file boundary."""
    if not isinstance(settings, dict):
        raise LayoutExportError("Layout settings are required", cause="invalid_layout")
    normalized: dict[str, Any] = {}
    for side in ("source", "translation"):
        raw = settings.get(side)
        if not isinstance(raw, dict):
            raise LayoutExportError(f"Missing {side} layout settings", cause="invalid_layout")
        font = raw.get("fontFamily")
        alignment = raw.get("alignment")
        weight = raw.get("fontWeight")
        if not isinstance(font, str) or font not in {"original", "serif", "sans"}:
            raise LayoutExportError(f"Invalid {side} font family", cause="invalid_layout")
        if not isinstance(alignment, str) or alignment not in {"left", "justify"}:
            raise LayoutExportError(f"Invalid {side} alignment", cause="invalid_layout")
        if not isinstance(weight, str) or weight not in {"normal", "bold"}:
            raise LayoutExportError(f"Invalid {side} font weight", cause="invalid_layout")
        indent = raw.get("indent")
        if not isinstance(indent, bool):
            raise LayoutExportError(f"Invalid {side} indent setting", cause="invalid_layout")
        normalized[side] = {
            "fontFamily": font,
            "fontSize": _integer(raw.get("fontSize"), f"{side}.fontSize", 12, 28),
            "fontWeight": weight,
            "inkGray": _integer(raw.get("inkGray"), f"{side}.inkGray", 0, 180),
            "lineHeight": _number(raw.get("lineHeight"), f"{side}.lineHeight", 1.2, 2.2),
            "paragraphGap": _integer(raw.get("paragraphGap"), f"{side}.paragraphGap", 0, 32),
            "alignment": alignment,
            "indent": indent,
        }

    order = settings.get("readingOrder")
    if not isinstance(order, str) or order not in {
            "source-first", "translation-first", "source-only", "translation-only"}:
        raise LayoutExportError("Invalid reading order", cause="invalid_layout")
    normalized["pageMargin"] = _integer(settings.get("pageMargin"), "pageMargin", 16, 80)
    normalized["readingOrder"] = order
    return normalized


def _font_family(value: str) -> str:
    return {"original": "inherit", "serif": "serif", "sans": "sans-serif"}[value]


def build_layout_css(settings: dict[str, Any]) -> str:
    settings = normalize_layout_settings(settings)
    rules: list[str] = [
        f"body {{ margin: {settings['pageMargin']}px !important; }}",
    ]
    for side, class_name in (
        ("source", BILINGUAL_SOURCE_CLASS),
        ("translation", BILINGUAL_TRANSLATION_CLASS),
    ):
        value = settings[side]
        indent = "1.4em" if value["indent"] else "0"
        gray = value["inkGray"]
        rules.append(
            f".{class_name} {{\n"
            f"  display: block;\n"
            f"  font-family: {_font_family(value['fontFamily'])};\n"
            f"  font-size: {value['fontSize']}px;\n"
            f"  font-weight: {value['fontWeight']};\n"
            f"  font-style: normal;\n"
            f"  color: rgb({gray}, {gray}, {gray});\n"
            f"  line-height: {value['lineHeight']};\n"
            f"  text-align: {value['alignment']};\n"
            f"  text-indent: {indent};\n"
            f"  margin: 0 0 {value['paragraphGap']}px;\n"
            "}"
        )
    rules.append(
        ".bilingual-source > p, .bilingual-translation > p {\n"
        "  margin: 0;\n  padding: 0;\n}"
    )
    if settings["readingOrder"] == "source-only":
        rules.append(".bilingual-translation { display: none !important; }")
    elif settings["readingOrder"] == "translation-only":
        rules.append(".bilingual-source { display: none !important; }")
    return f"{_CSS_START}\n" + "\n\n".join(rules) + f"\n{_CSS_END}"


def _class_has(element: etree._Element, class_name: str) -> bool:
    return class_name in (element.get("class") or "").split()


def _reorder_document(root: etree._Element, order: str, file_name: str) -> int:
    sources = [node for node in root.iter() if _class_has(node, BILINGUAL_SOURCE_CLASS)]
    translations = [node for node in root.iter() if _class_has(node, BILINGUAL_TRANSLATION_CLASS)]
    if len(sources) != len(translations):
        raise LayoutExportError(
            f"Unpaired bilingual blocks in {file_name}", cause="unknown_layout",
        )
    if not sources:
        return 0

    first_pair_node = next(
        node for node in root.iter()
        if _class_has(node, BILINGUAL_SOURCE_CLASS)
        or _class_has(node, BILINGUAL_TRANSLATION_CLASS)
    )
    source_first = _class_has(first_pair_node, BILINGUAL_SOURCE_CLASS)
    pairs: list[tuple[etree._Element, etree._Element]] = []
    used: set[etree._Element] = set()
    for source in sources:
        translation = source.getnext() if source_first else source.getprevious()
        if (translation is None
                or not _class_has(translation, BILINGUAL_TRANSLATION_CLASS)
                or translation in used):
            raise LayoutExportError(
                f"Cannot safely identify the source/translation pair in {file_name}",
                cause="unknown_layout",
            )
        used.add(translation)
        pairs.append((source, translation))

    if len(used) != len(translations):
        raise LayoutExportError(
            f"Unpaired bilingual blocks in {file_name}", cause="unknown_layout",
        )

    moved = 0
    for source, translation in pairs:
        if order == "translation-first" and source.getnext() is translation:
            source.addprevious(translation)
            moved += 1
        elif order == "source-first" and source.getprevious() is translation:
            source.addnext(translation)
            moved += 1
    return moved


def _document_tree(content: bytes, file_name: str) -> etree._ElementTree:
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, recover=False)
    try:
        return etree.parse(io.BytesIO(content), parser)
    except (etree.XMLSyntaxError, ValueError) as exc:
        raise LayoutExportError(
            f"Cannot safely update invalid XHTML: {file_name}", cause="unknown_layout",
        ) from exc


def _stylesheet_href(document_name: str) -> str:
    return posixpath.relpath(BILINGUAL_CSS_FILE_NAME, posixpath.dirname(document_name))


def _has_stylesheet(root: etree._Element, document_name: str) -> bool:
    for link in root.iter():
        if link.tag.rsplit("}", 1)[-1].lower() != "link":
            continue
        rel = (link.get("rel") or "").lower().split()
        href = link.get("href") or ""
        if "stylesheet" not in rel:
            continue
        target = unquote(urlsplit(href).path)
        if not target or ":" in target:
            continue
        if target.startswith("/"):
            resolved = posixpath.normpath(target.lstrip("/"))
        else:
            resolved = posixpath.normpath(posixpath.join(posixpath.dirname(document_name), target))
        if resolved == BILINGUAL_CSS_FILE_NAME:
            return True
    return False


def _add_stylesheet_link(root: etree._Element, document_name: str) -> None:
    heads = [node for node in root.iter() if node.tag.rsplit("}", 1)[-1].lower() == "head"]
    if heads:
        head = heads[0]
    else:
        namespace = etree.QName(root).namespace
        head = etree.Element(f"{{{namespace}}}head" if namespace else "head")
        body = next((node for node in root if node.tag.rsplit("}", 1)[-1].lower() == "body"), None)
        root.insert(root.index(body) if body is not None else 0, head)
    namespace = etree.QName(root).namespace
    link = etree.SubElement(head, f"{{{namespace}}}link" if namespace else "link")
    link.set("rel", "stylesheet")
    link.set("type", "text/css")
    link.set("href", _stylesheet_href(document_name))


def _css_item(book):
    matches = [entry for entry in book.get_items()
               if getattr(entry, "file_name", None) == BILINGUAL_CSS_FILE_NAME]
    if len(matches) > 1:
        raise LayoutExportError("Duplicate bilingual stylesheet paths", cause="unknown_layout")
    if matches:
        item = matches[0]
        if getattr(item, "media_type", "") != "text/css":
            raise LayoutExportError("The bilingual stylesheet path is occupied", cause="unknown_layout")
        return item
    used_ids = {getattr(entry, "id", "") for entry in book.get_items()}
    uid = "mollibrary-layout-css"
    suffix = 1
    while uid in used_ids:
        suffix += 1
        uid = f"mollibrary-layout-css-{suffix}"
    item = epub.EpubItem(
        uid=uid,
        file_name=BILINGUAL_CSS_FILE_NAME,
        media_type="text/css",
        content=b"",
    )
    book.add_item(item)
    return item


def _layout_css_content(existing: bytes, settings: dict[str, Any]) -> bytes:
    try:
        text = existing.decode("utf-8") if existing else ""
    except UnicodeDecodeError as exc:
        raise LayoutExportError("The bilingual stylesheet is not UTF-8", cause="unknown_layout") from exc
    if text.count(_CSS_START) != text.count(_CSS_END):
        raise LayoutExportError("The existing layout override is incomplete", cause="unknown_layout")
    text = _CSS_BLOCK_RE.sub("", text).rstrip()
    block = build_layout_css(settings)
    return ((text + "\n\n" if text else "") + block + "\n").encode("utf-8")


def _issue_payload(report: EpubValidationReport) -> list[dict[str, str]]:
    return [
        {"code": issue.code, "severity": issue.severity,
         "file_name": issue.file_name, "message": issue.message}
        for issue in report.issues
    ]


def export_layout_epub(source_path: str | Path, books_dir: str | Path,
                       settings: dict[str, Any]) -> dict[str, Any]:
    """Create and validate a sibling EPUB; never mutate the selected input."""
    source = Path(source_path).resolve()
    root = Path(books_dir).resolve()
    base_stem = _strip_layout_tails(source.stem)
    if (not source.is_relative_to(root) or not source.is_file()
            or source.suffix.lower() != ".epub"
            or not (base_stem.endswith("_bilingual")
                    or base_stem.endswith("_bilingual_preview"))):
        raise LayoutExportError("The selected EPUB is unavailable", cause="source_unavailable")
    normalized = normalize_layout_settings(settings)
    source_hash = _sha256(source)

    input_report = validate_epub(source)
    if not input_report.ok:
        raise LayoutExportError(
            "The selected EPUB failed structural validation",
            cause="input_validation_failed", issues=_issue_payload(input_report),
        )

    try:
        book = _read_epub_safe(str(source))
    except Exception as exc:
        raise LayoutExportError("The selected EPUB could not be read", cause="source_unavailable") from exc

    css_item = _css_item(book)
    css_item.content = _layout_css_content(css_item.get_content() or b"", normalized)
    pair_count = 0
    moved_count = 0
    for item in book.get_items_of_type(ITEM_DOCUMENT):
        file_name = str(getattr(item, "file_name", "") or "")
        content = item.get_content()
        if not file_name or not content:
            continue
        tree = _document_tree(content, file_name)
        root_element = tree.getroot()
        has_source = any(_class_has(node, BILINGUAL_SOURCE_CLASS) for node in root_element.iter())
        has_translation = any(_class_has(node, BILINGUAL_TRANSLATION_CLASS) for node in root_element.iter())
        if not has_source and not has_translation:
            continue
        moved_count += _reorder_document(root_element, normalized["readingOrder"], file_name)
        pairs_here = sum(1 for node in root_element.iter()
                         if _class_has(node, BILINGUAL_SOURCE_CLASS))
        pair_count += pairs_here
        if not _has_stylesheet(root_element, file_name):
            _add_stylesheet_link(root_element, file_name)
        docinfo = tree.docinfo
        serialized = etree.tostring(
            tree,
            encoding="utf-8",
            xml_declaration=True,
            doctype=docinfo.doctype or None,
        )
        item.content = serialized

    if pair_count == 0:
        raise LayoutExportError(
            "This EPUB has no recognized bilingual source/translation blocks",
            cause="unknown_layout",
        )

    output_name = f"{base_stem}_layout_{uuid.uuid4().hex[:12]}.epub"
    output_path = (root / output_name).resolve()
    if not output_path.is_relative_to(root):
        raise LayoutExportError("Invalid generated output name", cause="invalid_output")
    temp_path = root / f".{output_name}.{uuid.uuid4().hex}.tmp.epub"
    published = False
    try:
        _write_epub_raw(str(temp_path), book, {})
        report = validate_epub(temp_path, source_epub_path=source)
        if not report.ok:
            raise LayoutExportError(
                "The generated EPUB failed structural validation",
                cause="validation_failed", issues=_issue_payload(report),
            )
        if _sha256(source) != source_hash:
            raise LayoutExportError("The source EPUB changed during export", cause="source_changed")
        try:
            os.link(temp_path, output_path)
        except FileExistsError as exc:
            raise LayoutExportError("The generated output already exists", cause="output_collision") from exc
        published = True
        if _sha256(source) != source_hash:
            raise LayoutExportError("The source EPUB changed during export", cause="source_changed")
        temp_path.unlink()
    except Exception:
        if published:
            try:
                output_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise
    finally:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass

    return {
        "name": output_name,
        "size": output_path.stat().st_size,
        "source_sha256": source_hash,
        "validation": {
            "ok": True,
            "documents_checked": report.documents_checked,
            "total_ids": report.total_ids,
            "total_internal_links": report.total_internal_links,
            "footnote_refs_checked": report.footnote_refs_checked,
        },
        "bilingual_pairs": pair_count,
        "reordered_pairs": moved_count,
    }
