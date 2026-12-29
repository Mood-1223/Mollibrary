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

from book_maker import epubcheck
from book_maker.bilingual_outputs import (
    build_output_filename,
    classify_bilingual_output,
    parse_bilingual_output,
    strip_layout_tails,
)
from book_maker.epub_validator import EpubValidationReport, validate_epub
from book_maker.epubcheck import EpubcheckFailure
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

# 内置可再分发 Noto CJK 字体（完整静态 OpenType Collection，未做子集化/转格式）。
# bundled_path 相对仓库根（webui/frontend-next/public/fonts/）；浏览器/阅读器通过
# URL 片段标识符（PostScript 名）选择 TTC 内的 SC 面，不支持片段选择的老引擎会
# 退回集合首个字面（JP）或通用回退，见 docs/PROGRESS.md 的兼容性说明。
FONT_ASSET_DIR = Path(__file__).resolve().parents[1] / "webui" / "frontend-next" / "public" / "fonts"
NOTO_FONTS: dict[str, dict[str, str]] = {
    "noto-sans-sc": {
        "family": "Noto Sans CJK SC",
        "postscript": "NotoSansCJKsc-Regular",
        "bundled_file": "NotoSansCJK-Regular.ttc",
        "book_path": "fonts/NotoSansCJK-Regular.ttc",
        "media_type": "font/collection",
    },
    "noto-serif-sc": {
        "family": "Noto Serif CJK SC",
        "postscript": "NotoSerifCJKsc-Regular",
        "bundled_file": "NotoSerifCJK-Regular.ttc",
        "book_path": "fonts/NotoSerifCJK-Regular.ttc",
        "media_type": "font/collection",
    },
}
_FONT_FAMILIES = frozenset({"original", "serif", "sans", *NOTO_FONTS})
_STALE_FONT_ITEM_RE = re.compile(
    r"^fonts/Noto(?:Sans|Serif)CJK-Regular(?:-[0-9]+)?\.ttc$")
_FONT_ITEM_ID_RE = re.compile(r"mollibrary-font(?:-\d+)?")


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
        if not isinstance(font, str) or font not in _FONT_FAMILIES:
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
    embed_fonts = settings.get("embedFonts", False)
    if not isinstance(embed_fonts, bool):
        raise LayoutExportError("Invalid embedFonts setting", cause="invalid_layout")
    normalized["pageMargin"] = _integer(settings.get("pageMargin"), "pageMargin", 16, 80)
    normalized["readingOrder"] = order
    normalized["embedFonts"] = embed_fonts
    return normalized


def _font_family(value: str) -> str:
    if value in NOTO_FONTS:
        return f'"{NOTO_FONTS[value]["family"]}", {"serif" if value == "noto-serif-sc" else "sans-serif"}'
    return {"original": "inherit", "serif": "serif", "sans": "sans-serif"}[value]


def build_layout_css(settings: dict[str, Any],
                     font_references: dict[str, str] | None = None) -> str:
    settings = normalize_layout_settings(settings)
    rules: list[str] = [
        f"body {{ margin: {settings['pageMargin']}px !important; }}",
    ]
    for value in dict.fromkeys(settings[side]["fontFamily"]
                               for side in ("source", "translation")):
        asset = NOTO_FONTS.get(value)
        if not asset or not settings["embedFonts"]:
            continue
        in_book = (font_references or {}).get(value, asset["book_path"])
        rules.append(
            "@font-face {\n"
            f"  font-family: \"{asset['family']}\";\n"
            f"  src: url(\"../{in_book}#{asset['postscript']}\") format(\"collection\");\n"
            "}"
        )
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
    mixed = [node for node in root.iter()
             if _class_has(node, BILINGUAL_SOURCE_CLASS)
             and _class_has(node, BILINGUAL_TRANSLATION_CLASS)]
    if mixed:
        # 同一节点身兼源文与译文会被配对逻辑误当成另一侧，必须在配对前拒绝。
        raise LayoutExportError(
            f"A bilingual block in {file_name} is both source and translation",
            cause="unknown_layout",
        )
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


def _layout_css_content(existing: bytes, settings: dict[str, Any],
                        font_references: dict[str, str] | None = None) -> bytes:
    try:
        text = existing.decode("utf-8") if existing else ""
    except UnicodeDecodeError as exc:
        raise LayoutExportError("The bilingual stylesheet is not UTF-8", cause="unknown_layout") from exc
    if text.count(_CSS_START) != text.count(_CSS_END):
        raise LayoutExportError("The existing layout override is incomplete", cause="unknown_layout")
    text = _CSS_BLOCK_RE.sub("", text).rstrip()
    block = build_layout_css(settings, font_references)
    return ((text + "\n\n" if text else "") + block + "\n").encode("utf-8")


def _bundled_font_path(asset: dict[str, str]) -> Path:
    path = FONT_ASSET_DIR / asset["bundled_file"]
    if not path.is_file():
        raise LayoutExportError(
            f"Bundled font asset is missing: {asset['bundled_file']}",
            cause="font_asset_missing")
    return path


def _asset_font_path_re(asset: dict[str, str]) -> re.Pattern[str]:
    stem, _, extension = asset["book_path"].rpartition(".")
    return re.compile(rf"^{re.escape(stem)}(?:-[0-9]+)?\.{re.escape(extension)}$")


def _own_embedded_font_item(book, asset: dict[str, str], content: bytes):
    """识别此前由 Mollibrary 嵌入的同一字体：ID、路径、媒体类型与字节须全部吻合。"""
    path_re = _asset_font_path_re(asset)
    for entry in book.get_items():
        if not path_re.match(str(getattr(entry, "file_name", "") or "")):
            continue
        if getattr(entry, "media_type", "") != asset["media_type"]:
            continue
        if not _FONT_ITEM_ID_RE.fullmatch(str(getattr(entry, "id", "") or "")):
            continue
        item_content = entry.get_content()
        if isinstance(item_content, bytes) and item_content == content:
            return entry
    return None


def _add_embedded_font(book, value: str) -> str:
    """Copy the bundled font into the book byte-for-byte; return the in-book path."""
    asset = NOTO_FONTS[value]
    font_path = _bundled_font_path(asset)
    content = font_path.read_bytes()
    matches = [entry for entry in book.get_items()
               if getattr(entry, "file_name", None) == asset["book_path"]]
    if matches:
        item = matches[0]
        if (getattr(item, "media_type", "") == asset["media_type"]
                and item.get_content() == content):
            return asset["book_path"]
        # Canonical path被不同类型或不同字节内容占用时改用编号旁路名，保留原资源。
    own = _own_embedded_font_item(book, asset, content)
    if own is not None:
        return str(getattr(own, "file_name"))
    used_names = {str(getattr(entry, "file_name", "") or "") for entry in book.get_items()}
    used_ids = {getattr(entry, "id", "") for entry in book.get_items()}
    book_path = asset["book_path"]
    suffix = 1
    while book_path in used_names:
        suffix += 1
        book_path = asset["book_path"].replace(".ttc", f"-{suffix}.ttc")
    uid = "mollibrary-font"
    while uid in used_ids:
        suffix += 1
        uid = f"mollibrary-font-{suffix}"
    item = epub.EpubItem(
        uid=uid,
        file_name=book_path,
        media_type=asset["media_type"],
        content=content,
    )
    book.add_item(item)
    return book_path


def _remove_stale_embedded_fonts(book, keep_contents: set[bytes] | None = None) -> int:
    """Drop embedded bundled fonts (exact byte match) that are not in keep_contents."""
    candidates = [
        entry for entry in book.get_items()
        if _STALE_FONT_ITEM_RE.match(str(getattr(entry, "file_name", "") or ""))
        and getattr(entry, "media_type", "") == "font/collection"
        and _FONT_ITEM_ID_RE.fullmatch(str(getattr(entry, "id", "") or ""))
    ]
    if not candidates:
        return 0
    bundled = {path.read_bytes() for path in
               (_bundled_font_path(asset) for asset in NOTO_FONTS.values())}
    keep = keep_contents or set()
    stale = []
    for entry in candidates:
        content = entry.get_content()
        if isinstance(content, bytes) and content in bundled and content not in keep:
            stale.append(entry)
    for entry in stale:
        book.items.remove(entry)
    return len(stale)


def _embedded_font_payload(value: str, in_book: str) -> dict[str, Any]:
    asset = NOTO_FONTS[value]
    return {
        "family": asset["family"],
        "file_name": in_book,
        "size": _bundled_font_path(asset).stat().st_size,
        "media_type": asset["media_type"],
    }


def _issue_payload(report: EpubValidationReport) -> list[dict[str, str]]:
    return [
        {"code": issue.code, "severity": issue.severity,
         "file_name": issue.file_name, "message": issue.message}
        for issue in report.issues
    ]


def export_layout_epub(
    source_path: str | Path,
    books_dir: str | Path,
    settings: dict[str, Any],
    *,
    naming_style: str | None = None,
    src_lang: str | None = None,
    tgt_lang: str | None = None,
) -> dict[str, Any]:
    """Create and validate a sibling EPUB; never mutate the selected input."""
    source = Path(source_path).resolve()
    root = Path(books_dir).resolve()
    classified = classify_bilingual_output(source.name)
    parsed = parse_bilingual_output(source.name)
    if (not source.is_relative_to(root) or not source.is_file()
            or source.suffix.lower() != ".epub"
            or classified is None or parsed is None or classified["edition"] == "temp"):
        raise LayoutExportError("The selected EPUB is unavailable", cause="source_unavailable")
    base_stem = strip_layout_tails(source.stem)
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
    font_references: dict[str, str] = {}
    embedded_fonts: list[dict[str, Any]] = []
    selected_fonts = [value for value in dict.fromkeys(
        normalized[side]["fontFamily"] for side in ("source", "translation"))
        if value in NOTO_FONTS]
    if normalized["embedFonts"]:
        keep = {_bundled_font_path(NOTO_FONTS[value]).read_bytes()
                for value in selected_fonts}
        _remove_stale_embedded_fonts(book, keep)
        for value in selected_fonts:
            font_references[value] = _add_embedded_font(book, value)
    else:
        _remove_stale_embedded_fonts(book)
    css_item.content = _layout_css_content(
        css_item.get_content() or b"", normalized, font_references)
    embedded_fonts = [_embedded_font_payload(value, in_book)
                      for value, in_book in font_references.items()]
    pair_count = 0
    moved_count = 0
    for item in book.get_items_of_type(ITEM_DOCUMENT):
        file_name = str(getattr(item, "file_name", "") or "")
        # EpubHtml.get_content() rebuilds a fresh document from its parsed BODY
        # and drops source HEAD markup that EbookLib does not model (for
        # example Project Gutenberg's <link rel="icon" id="...">).  Preserve
        # the original XHTML bytes when editing a layout so IDs, metadata and
        # publisher links survive a zero-translation export.
        content = getattr(item, "content", None)
        if isinstance(content, str):
            content = content.encode("utf-8")
        elif isinstance(content, bytearray):
            content = bytes(content)
        if not content:
            content = item.get_content()
            if isinstance(content, str):
                content = content.encode("utf-8")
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

    if naming_style:
        output_name = build_output_filename(
            str(parsed["src_stem"]),
            ".epub",
            style=naming_style,
            edition=str(parsed["edition"]),
            src_lang=src_lang or (str(parsed["src_lang"]) if parsed["src_lang"] else None),
            tgt_lang=tgt_lang or (str(parsed["tgt_lang"]) if parsed["tgt_lang"] else "zh"),
            study=str(parsed["study"]) if parsed["study"] else None,
            locale=str(parsed["locale"]) if parsed["locale"] else None,
            layout_id=uuid.uuid4().hex[:6],
        )
    else:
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
        try:
            external = epubcheck.check_file(
                temp_path, timeout=epubcheck.EPUBCHECK_TIMEOUT_SECONDS)
        except EpubcheckFailure as exc:
            # 外部校验失败/超时：转成用户可读错误，由下方统一清理临时文件，
            # 绝不发布或覆盖任何 EPUB；来源保持不变。
            raise LayoutExportError(
                str(exc), cause=exc.reason, issues=exc.issues) from exc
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
        "embedded_fonts": embedded_fonts,
        "embedded_fonts_size": sum(entry["size"] for entry in embedded_fonts),
        "epubcheck": external,
    }
