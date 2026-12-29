import contextlib
import os
import pickle
import posixpath
import re
import string
import sys
import time
from copy import copy
from pathlib import Path
from urllib.parse import unquote, urldefrag, urlsplit

from bs4 import BeautifulSoup as bs
from bs4 import Tag
from bs4.element import NavigableString
from ebooklib import ITEM_DOCUMENT, epub
from lxml import etree
from rich import print
from tqdm import tqdm

from book_maker.book_paths import bin_path_for
from book_maker.checkpoint import (
    SEGMENTER_VERSION,
    CheckpointCorruptedError,
    CheckpointError,
    CheckpointNotFoundError,
    atomic_replace_with_retry,
    build_config_fingerprint,
    compute_epub_document_fingerprint,
    compute_segment_spans,
    compute_source_hash,
    create_timestamped_backup,
    diff_config_fingerprints,
    inspect_checkpoint,
    load_checkpoint,
    rolling_backup_path,
    save_checkpoint_safely,
)
from book_maker.epub_validator import validate_epub
from book_maker.errors import SERVICE_UNAVAILABLE_MARK, ServiceUnavailableError
from book_maker.partial_export import (
    PARTIAL_MARKER_FILE_NAME,
    PARTIAL_MARKER_ITEM_ID,
    PARTIAL_MARKER_MEDIA_TYPE,
    marker_payload,
)
from book_maker.utils import num_tokens_from_text, prompt_config_to_kwargs
from book_maker.text_segmenter import (
    format_segment_stats,
    join_segments,
    segment_stats,
    split_long_text,
)

from .base_loader import BaseBookLoader
from .helper import (
    BILINGUAL_CSS,
    BILINGUAL_CSS_FILE_NAME,
    BILINGUAL_SOURCE_CLASS,
    BILINGUAL_TRANSLATION_CLASS,
    EPUBBookLoaderHelper,
    _is_noteref_tag,
    is_text_link,
    not_trans,
)

_SVG_OR_MATH_RE = re.compile(rb"<\s*(?:[a-zA-Z0-9_-]+:)?(?:svg|math)[\s>/]", re.IGNORECASE)


def _safe_print(*args, **kwargs):
    """stdout 管道断裂（父进程崩溃/被杀）时静默放弃打印，绝不因 print 抛
    BrokenPipeError 中断调用方的检查点保存等收尾工作。"""
    try:
        print(*args, **kwargs)
    except (BrokenPipeError, OSError, ValueError):
        with contextlib.suppress(Exception):
            try:
                sys.stderr.flush()
            except Exception:
                pass


class _RawContentEpubWriter(epub.EpubWriter):
    """Write stored XHTML while normalizing EPUB 2 input for EPUB 3 output."""

    _OPF_NS = epub.NAMESPACES["OPF"]
    _DC_NS = epub.NAMESPACES["DC"]
    _XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"
    _EPUB2_OPF_ATTRS = {"scheme", "file-as", "role", "event"}
    # ebooklib 0.18 的读取端把 EPUB 2 的 <meta name="calibre:xxx"
    # content="..."/> 按冒号拆成伪命名空间 "calibre"（部分书写器会声明
    # xmlns:calibre="https://calibre-ebook.com"），写出时变成
    # <ns0:xxx xmlns:ns0="calibre"> 这种 EPUB 3 metadata 不允许的元素
    # （EPUBCheck RSC-005）。写出时统一还原成 EPUB 3 仍接受的旧式
    # name/content meta 形式。
    _LEGACY_META_NAMESPACES = {"calibre", "https://calibre-ebook.com"}
    _HTTP_EQUIV_VALUES = {
        "content-type", "content-security-policy", "default-style", "refresh",
        "x-ua-compatible",
    }

    def _write_opf_metadata(self, root):
        super()._write_opf_metadata(root)
        metadata = next(
            (child for child in root if etree.QName(child).localname == "metadata"),
            None,
        )
        if metadata is None:
            return

        # EbookLib 0.18 always writes an EPUB 3 package, even when its input
        # package was EPUB 2. Convert EPUB 2-only metadata attributes instead
        # of serializing them into an invalid EPUB 3 package.
        generated_ids = set(root.xpath("//@id"))

        def fresh_id(prefix):
            index = 1
            while f"mollibrary-{prefix}-{index}" in generated_ids:
                index += 1
            value = f"mollibrary-{prefix}-{index}"
            generated_ids.add(value)
            return value

        for element in list(metadata):
            if not isinstance(element.tag, str) or not element.tag.startswith(
                f"{{{self._DC_NS}}}"
            ):
                continue
            legacy = {
                etree.QName(name).localname: value
                for name, value in element.attrib.items()
                if etree.QName(name).namespace == self._OPF_NS
            }
            file_as = legacy.get("file-as")
            role = legacy.get("role")
            for name in list(element.attrib):
                namespace = etree.QName(name).namespace
                if namespace == self._XSI_NS or (
                    namespace == self._OPF_NS
                    and etree.QName(name).localname in self._EPUB2_OPF_ATTRS
                ):
                    del element.attrib[name]

            if file_as or role:
                target_id = element.get("id")
                if not target_id:
                    target_id = fresh_id("metadata")
                    element.set("id", target_id)
            if file_as:
                refined = etree.SubElement(
                    metadata,
                    f"{{{self._OPF_NS}}}meta",
                    {"refines": f"#{target_id}", "property": "file-as"},
                )
                refined.text = file_as
            if role:
                refined = etree.SubElement(
                    metadata,
                    f"{{{self._OPF_NS}}}meta",
                    {
                        "refines": f"#{target_id}",
                        "property": "role",
                        "scheme": "marc:relators",
                    },
                )
                refined.text = role

        # EPUB 3 permits one dc:date, which denotes the publication date.
        # Keep the EPUB 2 publication value there and retain extra dates as
        # Dublin Core Terms properties.
        date_elements = metadata.findall(f"{{{self._DC_NS}}}date")
        if len(date_elements) > 1:
            publication = next(
                (node for node in date_elements
                 if node.get(f"{{{self._OPF_NS}}}event") == "publication"),
                date_elements[0],
            )
            for date in date_elements:
                if date is publication:
                    date.attrib.pop(f"{{{self._OPF_NS}}}event", None)
                    continue
                extra = etree.Element(
                    f"{{{self._OPF_NS}}}meta", {"property": "dcterms:date"}
                )
                extra.text = date.text
                metadata.replace(date, extra)
        else:
            for date in date_elements:
                date.attrib.pop(f"{{{self._OPF_NS}}}event", None)

        for element in list(metadata):
            if not isinstance(element.tag, str):
                continue
            qname = etree.QName(element)
            if qname.namespace not in self._LEGACY_META_NAMESPACES:
                continue
            meta = etree.Element("meta")
            for attr, value in element.attrib.items():
                meta.set(attr, value)
            if not meta.get("name"):
                meta.set("name", f"calibre:{qname.localname}")
            if element.text:
                meta.text = element.text
            metadata.replace(element, meta)

    def _ensure_nav_document(self):
        if any(isinstance(item, epub.EpubNav) for item in self.book.get_items()):
            return None

        names = {item.file_name for item in self.book.get_items()}
        ids = {item.id for item in self.book.get_items()}
        filename = "nav.xhtml"
        index = 1
        while filename in names:
            filename = f"mollibrary-nav-{index}.xhtml"
            index += 1
        uid = "mollibrary-nav"
        index = 1
        while uid in ids:
            uid = f"mollibrary-nav-{index}"
            index += 1
        nav = epub.EpubNav(uid=uid, file_name=filename)
        self.book.add_item(nav)
        return nav

    def _get_nav(self, item):
        nav_bytes = super()._get_nav(item)
        # ebooklib uses os.path.relpath() on Windows, emitting backslashes in
        # nav.xhtml hrefs (e.g. "text\\c1.xhtml"), which breaks EPUB URI resolution.
        try:
            root = etree.fromstring(nav_bytes)
            changed = False
            for el in root.iter():
                href = el.get("href")
                if href and "\\" in href:
                    el.set("href", href.replace("\\", "/"))
                    changed = True
            if changed:
                return etree.tostring(
                    root, pretty_print=True, encoding="utf-8", xml_declaration=True
                )
        except Exception:
            pass
        return nav_bytes

    def _get_ncx(self):
        ncx_bytes = super()._get_ncx()
        identifier = next(
            (
                value
                for value, attrs in self.book.get_metadata("DC", "identifier")
                if attrs and attrs.get("id") == self.book.IDENTIFIER_ID
            ),
            None,
        )
        if not identifier:
            return ncx_bytes
        try:
            root = etree.fromstring(ncx_bytes)
            for meta in root.iter():
                if meta.get("name") == "dtb:uid":
                    meta.set("content", identifier)
                    break
            return etree.tostring(
                root, pretty_print=True, encoding="utf-8", xml_declaration=True
            )
        except Exception:
            return ncx_bytes

    def _write_items(self):
        for item in self.book.get_items():
            if isinstance(item, epub.EpubNcx):
                self.out.writestr(
                    "%s/%s" % (self.book.FOLDER_NAME, item.file_name), self._get_ncx()
                )
            elif isinstance(item, epub.EpubNav):
                self.out.writestr(
                    "%s/%s" % (self.book.FOLDER_NAME, item.file_name),
                    self._get_nav(item),
                )
            elif item.manifest:
                content = item.content
                if isinstance(item, epub.EpubHtml):
                    content = _normalize_epub3_xhtml(content, self._HTTP_EQUIV_VALUES)
                self.out.writestr(
                    "%s/%s" % (self.book.FOLDER_NAME, item.file_name), content
                )
            else:
                self.out.writestr("%s" % item.file_name, item.content)


class _SafeEpubReader(epub.EpubReader):
    """Local EpubReader subclass skipping the deprecation check (issue #173)
    without globally monkey-patching ``ebooklib.epub.EpubReader``."""

    def _check_deprecated(self):
        pass


class _FallbackSpineEpubReader(_SafeEpubReader):
    """Fallback EpubReader subclass for non-standard spine entries (issue #71)."""

    def _load_spine(self):
        spine = self.container.find("{%s}%s" % (epub.NAMESPACES["OPF"], "spine"))

        self.book.spine = [
            (t.get("idref"), t.get("linear", "yes")) for t in spine
        ]
        self.book.set_direction(spine.get("page-progression-direction", None))


def _read_epub_safe(name, options=None):
    """read_epub with the local reader subclasses instead of global patches."""
    try:
        reader = _SafeEpubReader(name, options)
        book = reader.load()
        reader.process()
        return book
    except Exception:
        # tricky fallback for #71; when upstream change will TODO fix this
        reader = _FallbackSpineEpubReader(name, options)
        book = reader.load()
        reader.process()
        return book


def _write_epub_raw(name, book, options=None):
    """write_epub with the local writer subclass instead of global patches."""
    writer = _RawContentEpubWriter(name, book, options or {})
    temporary_nav = writer._ensure_nav_document()
    try:
        writer.process()
        writer.write()
    finally:
        if temporary_nav is not None:
            book.items.remove(temporary_nav)
            temporary_nav.book = None


_XHTML_NS = "http://www.w3.org/1999/xhtml"

# HTML4/EPUB 2 时代表格元素上的展示属性在 EPUB 3（HTML5/XHTML5）里一律
# 非法（EPUBCheck RSC-005: "attribute ... not allowed here"），必须迁移成
# 等价的内联 CSS。valign 在 td/th/tr/tbody/thead/tfoot 上可由 HTML5 UA
# 样式表（td { vertical-align: inherit }）传导给单元格；col/colgroup 没有
# CSS 对应物，只能放弃该属性。width 在整个表格家族上都有 CSS 对应物。
_OBSOLETE_VALIGN = {"col", "colgroup", "tbody", "td", "tfoot", "th", "thead", "tr"}
_OBSOLETE_WIDTH = {"col", "colgroup", "table", "td", "th"}
_VALIGN_CSS_VALUES = {"top", "middle", "bottom", "baseline"}
_CSS_LENGTH_RE = re.compile(
    r"^(?:\d+(?:\.\d+)?%|\d+(?:\.\d+)?(?:em|rem|px|pt|ex|ch|vw|vh|cm|mm|in|pc|q))$",
    re.IGNORECASE,
)


def _css_length(value):
    """把 HTML4 width 属性值映射成 CSS 长度；无法安全映射时返回 None。"""
    value = value.strip().rstrip(";").strip()
    if re.fullmatch(r"\d+", value):
        return f"{value}px"
    if _CSS_LENGTH_RE.fullmatch(value):
        return value
    return None


def _merge_inline_css(element, prop, value):
    """把 ``prop: value`` 合并进元素内联 style；已有的同名声明优先（内联
    CSS 本来就压过展示属性，此时只删属性即保持渲染不变）。"""
    style = element.get("style") or ""
    declarations = [d.strip() for d in style.split(";") if d.strip()]
    prop = prop.lower()
    for declaration in declarations:
        name, sep, _ = declaration.partition(":")
        if sep and name.strip().lower() == prop:
            return
    declarations.append(f"{prop}: {value}")
    element.set("style", "; ".join(declarations))


def _local_name(element):
    if not isinstance(element.tag, str):
        return ""
    qname = etree.QName(element)
    if qname.namespace not in (None, _XHTML_NS):
        return ""
    return qname.localname.lower()


def _repair_epub2_table_markup(root):
    """把 EPUB 2 遗留的展示属性迁移为 EPUB 3 合法的内联 CSS。"""
    changed = False
    for element in root.iter():
        valign = element.get("valign")
        if valign is not None:
            local = _local_name(element)
            del element.attrib["valign"]
            changed = True
            css = valign.strip().lower()
            if local in _OBSOLETE_VALIGN and local not in ("col", "colgroup"):
                if css in _VALIGN_CSS_VALUES:
                    _merge_inline_css(element, "vertical-align", css)
        width = element.get("width")
        if width is not None and _local_name(element) in _OBSOLETE_WIDTH:
            del element.attrib["width"]
            changed = True
            css = _css_length(width)
            if css is not None:
                _merge_inline_css(element, "width", css)
    return changed


def _wrap_stray_col_elements(root):
    """HTML5 的 table 内容模型只允许 colgroup（col 不能直接是 table 的
    子元素，EPUBCheck RSC-005: "element col not allowed"）。把 table 下
    连续的 <col/> 兄弟节点各自包进 <colgroup/>，保持位置与顺序不变。"""
    changed = False
    for table in list(root.iter()):
        if _local_name(table) != "table":
            continue
        ns = etree.QName(table).namespace
        colgroup_tag = f"{{{ns}}}colgroup" if ns else "colgroup"
        children = list(table)
        index = 0
        while index < len(children):
            child = children[index]
            if _local_name(child) != "col":
                index += 1
                continue
            run_end = index
            while run_end < len(children) and _local_name(children[run_end]) == "col":
                run_end += 1
            colgroup = table.makeelement(colgroup_tag, {})
            table.insert(table.index(child), colgroup)
            for col in children[index:run_end]:
                colgroup.append(col)
            changed = True
            index = run_end
    return changed


def _normalize_epub3_xhtml(content, http_equiv_values):
    """Normalize EPUB 2-era XHTML for an EPUB 3 package at write time.

    覆盖全部写盘文档（选中章节、--only_filelist 链接依赖文档与
    --exclude_filelist 未译文档）：剔除非法 http-equiv meta、统一
    HTML5 doctype，并把 EPUB 2 遗留的表格展示属性（valign/width）与
    table 直下的裸 <col> 迁移成 EPUB 3 合法形式（EPUBCheck RSC-005）。
    无法严格 XML 解析的文档保持原字节不动。
    """
    if isinstance(content, str):
        raw = content.encode("utf-8")
    elif isinstance(content, bytearray):
        raw = bytes(content)
    else:
        raw = content or b""
    if not raw:
        return raw

    # EbookLib may prepend its default HTML doctype while retaining the
    # original EPUB 2 XHTML doctype. Strip all declarations before parsing so
    # the document can be repaired without resolving an external DTD.
    doctypes = []
    while True:
        match = re.search(rb"<!DOCTYPE\b", raw, re.IGNORECASE)
        if not match:
            break
        start = match.start()
        quote = None
        subset_depth = 0
        end = None
        for index in range(match.end(), len(raw)):
            char = raw[index]
            if quote:
                if char == quote:
                    quote = None
            elif char in (ord('"'), ord("'")):
                quote = char
            elif char == ord("["):
                subset_depth += 1
            elif char == ord("]") and subset_depth:
                subset_depth -= 1
            elif char == ord(">") and not subset_depth:
                end = index + 1
                break
        if end is None:
            return raw
        doctypes.append(raw[start:end])
        raw = raw[:start] + raw[end:]

    parser = etree.XMLParser(resolve_entities=False, no_network=True, recover=False)
    try:
        root = etree.fromstring(raw, parser=parser)
    except (etree.XMLSyntaxError, ValueError):
        # 无法严格解析时保持原字节（含命名实体等 XML 无法处理的文档），
        # 只保证写出的 doctype 是单一 HTML5 声明。
        return _insert_html5_doctype(raw) if doctypes else raw

    changed = False
    for meta in list(root.iter()):
        if etree.QName(meta).localname.lower() != "meta":
            continue
        equiv = meta.get("http-equiv")
        if equiv and equiv.strip().lower() not in http_equiv_values:
            parent = meta.getparent()
            if parent is not None:
                parent.remove(meta)
                changed = True

    changed |= _repair_epub2_table_markup(root)
    changed |= _wrap_stray_col_elements(root)

    if not changed:
        if doctypes:
            return _insert_html5_doctype(raw)
        return raw
    has_xml_declaration = raw.lstrip().startswith(b"<?xml")
    return etree.tostring(
        root.getroottree(),
        encoding="utf-8",
        xml_declaration=has_xml_declaration,
        doctype="<!DOCTYPE html>" if doctypes else None,
    )


def _insert_html5_doctype(raw):
    declaration = b"<!DOCTYPE html>"
    if raw.lstrip().startswith(b"<?xml"):
        end = raw.find(b"?>")
        if end >= 0:
            return raw[:end + 2] + b"\n" + declaration + raw[end + 2:]
    return declaration + b"\n" + raw


def _parse_xhtml(content):
    """Parse XHTML bytes preferring strict XML so SVG/MathML camelCase markup
    (e.g. ``viewBox``, ``<linearGradient/>``) survives the round-trip; falls
    back to html.parser when the content is not well-formed XML."""
    raw = content if isinstance(content, (bytes, bytearray)) else str(content).encode("utf-8")
    if _SVG_OR_MATH_RE.search(raw):
        try:
            etree.fromstring(
                raw,
                parser=etree.XMLParser(
                    resolve_entities=False, no_network=True, recover=False
                ),
            )
            return bs(raw, "xml")
        except Exception:
            pass
    return bs(content, "html.parser")


def iter_glossary_texts(book, tags="p", only_filelist="", exclude_filelist=""):
    """Use the same chapter selection for interactive drafts and the CLI prescan."""
    included = set(filter(None, (only_filelist or "").split(",")))
    excluded = set((exclude_filelist or "").split(","))
    tag_names = [tag.strip() for tag in tags.split(",") if tag.strip()]
    for item in book.get_items_of_type(ITEM_DOCUMENT):
        if isinstance(item, epub.EpubNav):
            continue
        if included and item.file_name not in included:
            continue
        if not included and item.file_name in excluded:
            continue
        soup = _parse_xhtml(item.content)
        for p in soup.find_all(tag_names):
            if p.find(tag_names):
                continue
            for annotation in p.find_all(["rt", "rp"]):
                annotation.decompose()
            text = p.get_text().strip()
            if text and not EPUBBookLoader._is_special_text(text):
                yield text


class EPUBBookLoader(BaseBookLoader):
    def __init__(
        self,
        epub_name,
        model,
        key,
        resume,
        language,
        model_api_base=None,
        is_test=False,
        test_num=5,
        prompt_config=None,
        single_translate=False,
        context_flag=False,
        temperature=1.0,
        context_paragraph_limit=0,
        translation_first=False,
        translation_profile="standard",
        max_segment_chars=320,
        single_sentence=False,
        source_language=None,
    ):
        self.epub_name = epub_name
        self.new_epub = epub.EpubBook()
        self.language = language
        self.source_language = (source_language or "").strip() or None
        if self.source_language and self.source_language.lower() == "auto":
            self.source_language = None
        self.translation_profile = translation_profile or "standard"
        self.model_class_name = (
            model.__name__ if isinstance(model, type) else type(model).__name__
        )
        self.model_identifier = None
        self.translate_model = model(
            key,
            language,
            api_base=model_api_base,
            context_flag=context_flag,
            context_paragraph_limit=context_paragraph_limit,
            temperature=temperature,
            translation_profile=translation_profile,
            source_language=source_language,
            **prompt_config_to_kwargs(prompt_config),
        )
        self.is_test = is_test
        self.test_num = test_num
        self.translate_tags = "p"
        self.exclude_translate_tags = "sup"
        self.allow_navigable_strings = False
        self.accumulated_num = 1
        self.translation_style = ""
        self.context_flag = context_flag
        self.translation_first = translation_first
        self.max_segment_chars = max(0, int(max_segment_chars or 0))
        self.single_sentence = bool(single_sentence)
        self.helper = EPUBBookLoaderHelper(
            self.translate_model,
            self.accumulated_num,
            self.translation_style,
            self.context_flag,
            self.translation_first,
        )
        self.retranslate = None
        self.exclude_filelist = ""
        self.only_filelist = ""
        # --only_filelist 试译时实际保留在输出书中的文档集合
        # （选中章节 + 内部链接依赖），None 表示非 only_filelist 模式
        self._only_filelist_retained_docs = None
        self.single_translate = single_translate
        self.block_size = -1
        self.batch_use_flag = False
        self.batch_flag = False
        # glossary prescan switches, set by cli.py after construction
        self.glossary_flag = False
        self.glossary_refresh = False
        # 分段诊断：本 run 实际送翻的原文分段长度
        self.segment_lengths = []
        self.last_validation_report = None
        self.strict_validation = False

        # Local reader/writer subclasses replace the old process-global
        # monkey patches (issue #173 / #71) so other modules in the same
        # process keep vanilla ebooklib behaviour.
        try:
            self.origin_book = _read_epub_safe(self.epub_name)
        except Exception:
            self.origin_book = epub.read_epub(self.epub_name)

        self.p_to_save = []
        self.resume = resume
        self.bin_path = str(bin_path_for(epub_name))
        self.checkpoint_status = "none"
        self.checkpoint_error = None
        self.checkpoint_backup_path = None
        self.checkpoint_mismatch_reasons = []
        self._checkpoint_header = None
        self._checkpoint_format = "v2_container"
        self._replayed_source_hashes = {}
        self._active_config_fingerprint = None
        self._epub_fingerprint = None
        self._migrated_from_legacy = False
        self._new_translations_count = 0
        if self.resume:
            self.load_state()

    def _resolve_model_fingerprint(self):
        if self.model_identifier:
            return str(self.model_identifier)
        for attr in ("model_name", "model"):
            val = getattr(self.translate_model, attr, None)
            if isinstance(val, str) and val.strip():
                return f"{self.model_class_name}:{val.strip()}"
        return self.model_class_name

    def _build_config_fingerprint(self):
        return build_config_fingerprint(
            model=self._resolve_model_fingerprint(),
            language=self.language,
            source_language=self.source_language,
            max_segment_chars=self.max_segment_chars,
            segmenter_version=SEGMENTER_VERSION,
            translation_profile=self.translation_profile,
            translate_tags=self.translate_tags,
            exclude_translate_tags=self.exclude_translate_tags,
            only_filelist=self.only_filelist,
            exclude_filelist=self.exclude_filelist,
            allow_navigable_strings=self.allow_navigable_strings,
            single_translate=self.single_translate,
            single_sentence=self.single_sentence,
        )

    def _get_active_config_fingerprint(self):
        if self._active_config_fingerprint is None:
            self._active_config_fingerprint = self._build_config_fingerprint()
        return self._active_config_fingerprint

    def _get_epub_fingerprint(self):
        if self._epub_fingerprint is None:
            self._epub_fingerprint = compute_epub_document_fingerprint(
                self.epub_name, self.origin_book
            )
        return self._epub_fingerprint

    @staticmethod
    def _entry_to_plain_translation(saved):
        if isinstance(saved, dict) and saved.get("version") in (1, 2):
            translations = saved.get("translations") or []
            if len(translations) == 1:
                return str(translations[0])
            return join_segments(str(value) for value in translations if value)
        return str(saved)

    def _iter_translatable_paragraphs(self, book=None):
        """Yield (item_file, index, extracted_text) matching process_item filtering."""
        target_book = book or self.origin_book
        trans_taglist = self.translate_tags.split(",")
        only_files = self.only_filelist.split(",") if self.only_filelist else []
        exclude_files = (
            self.exclude_filelist.split(",") if self.exclude_filelist else []
        )
        idx = 0
        for item in target_book.get_items_of_type(ITEM_DOCUMENT):
            if self.only_filelist != "" and item.file_name not in only_files:
                continue
            if self.only_filelist == "" and item.file_name in exclude_files:
                continue
            soup = _parse_xhtml(item.content)
            p_list = self.filter_nest_list(soup.findAll(trans_taglist), trans_taglist)
            if self.allow_navigable_strings:
                p_list.extend(soup.findAll(string=True))
            for p in p_list:
                if not p.text or self._is_special_text(p.text):
                    continue
                if self._is_already_translated(p):
                    continue
                new_p = self._extract_paragraph(copy(p))
                yield item.file_name, idx, new_p.text
                idx += 1

    def _validate_resume_checkpoint(self):
        """Verify config fingerprint, source hashes, and segmentation before reusing a checkpoint.

        Only when every saved entry can be proven to align with the current book
        and segmentation is automatic reuse allowed. Otherwise the existing
        checkpoint is backed up to a timestamped ``.bak`` file and the run
        restarts cleanly as a fresh task (never silently misaligning or deleting
        the old checkpoint).
        """
        if not self.resume or self.checkpoint_status != "loaded" or not self.p_to_save:
            return True
        if self.retranslate or self.accumulated_num > 1 or self.batch_flag:
            return True

        current_fp = self._get_active_config_fingerprint()
        reasons = []

        if self._checkpoint_header and isinstance(
            self._checkpoint_header.get("config_fingerprint"), dict
        ):
            reasons.extend(
                diff_config_fingerprints(
                    self._checkpoint_header["config_fingerprint"], current_fp
                )
            )

        current_paragraphs = list(self._iter_translatable_paragraphs())
        if len(self.p_to_save) > len(current_paragraphs):
            reasons.append(
                f"checkpoint entry count ({len(self.p_to_save)}) exceeds book "
                f"paragraph count ({len(current_paragraphs)})"
            )

        check_limit = min(len(self.p_to_save), len(current_paragraphs))
        for i in range(check_limit):
            item_file, _, cur_text = current_paragraphs[i]
            cur_hash = compute_source_hash(cur_text)
            entry = self.p_to_save[i]

            if isinstance(entry, dict):
                ver = entry.get("version")
                saved_hash = entry.get("source_hash")
                if saved_hash and saved_hash != cur_hash:
                    reasons.append(f"paragraph {i}: source_hash mismatch")
                    break
                saved_file = entry.get("item_file")
                if saved_file and saved_file != item_file:
                    reasons.append(
                        f"paragraph {i}: item_file mismatch ({saved_file!r} != {item_file!r})"
                    )
                    break
                saved_p_idx = entry.get("paragraph_index")
                if saved_p_idx is not None and saved_p_idx != i:
                    reasons.append(
                        f"paragraph {i}: paragraph_index mismatch ({saved_p_idx} != {i})"
                    )
                    break
                saved_segments = entry.get("source_segments") or []
                spans = compute_segment_spans(cur_text, saved_segments)
                if ver == 1:
                    if spans is None:
                        joined_norm = " ".join(join_segments(saved_segments).split())
                        cur_norm = " ".join((cur_text or "").split())
                        if joined_norm != cur_norm:
                            reasons.append(
                                f"paragraph {i}: v1 source_segments do not match current paragraph text"
                            )
                            break
                else:
                    if spans is None:
                        reasons.append(
                            f"paragraph {i}: v2 source_segments do not match current paragraph text"
                        )
                        break
                    saved_spans = entry.get("segment_spans")
                    if saved_spans is not None:
                        if [tuple(s) for s in saved_spans] != spans:
                            reasons.append(f"paragraph {i}: segment_spans mismatch")
                            break
                    cur_segments = split_long_text(
                        cur_text, self.max_segment_chars, single_sentence=self.single_sentence)
                    if cur_segments != saved_segments:
                        reasons.append(
                            f"paragraph {i}: segmentation changed "
                            f"({len(saved_segments)} -> {len(cur_segments)} segments, "
                            f"max_segment_chars={self.max_segment_chars})"
                        )
                        break
            else:
                # Legacy bare-string entry
                if i in self._replayed_source_hashes and self._replayed_source_hashes[i] != cur_hash:
                    reasons.append(f"paragraph {i}: legacy source_hash mismatch")
                    break
                if not str(entry).strip():
                    reasons.append(f"paragraph {i}: empty legacy translation entry")
                    break
                if not self.batch_use_flag:
                    cur_segments = split_long_text(
                        cur_text, self.max_segment_chars, single_sentence=self.single_sentence)
                    if len(cur_segments) > 1:
                        reasons.append(
                            f"paragraph {i}: legacy unsplit entry cannot align to "
                            f"{len(cur_segments)} segments (max_segment_chars={self.max_segment_chars})"
                        )
                        break

        if reasons:
            if os.environ.get("BBM_STRICT_RESUME") == "1":
                raise ValueError("续译设置或原文已变化，已中止并保留原进度。"
                                 "请核对分段、模型和所选章节，或选择从头重译。"
                                 + " / ".join(reasons[:3]))
            cp = Path(self.bin_path)
            if cp.is_file():
                self.checkpoint_backup_path = create_timestamped_backup(cp)
            self.checkpoint_status = "rejected_mismatch"
            self.checkpoint_mismatch_reasons = reasons
            self.p_to_save = []
            self.resume = False
            self._checkpoint_header = None
            self._checkpoint_format = "v2_container"
            self._replayed_source_hashes = {}
            print(
                "[yellow]Warning: Checkpoint does not match current task configuration "
                "or source content; refusing automatic reuse to prevent misalignment.[/yellow]"
            )
            for reason in reasons:
                print(f"  [yellow]- {reason}[/yellow]")
            if self.checkpoint_backup_path is not None:
                print(
                    f"[yellow]Old checkpoint preserved at: {self.checkpoint_backup_path}[/yellow]"
                )
            print("[yellow]Starting fresh translation from paragraph 1.[/yellow]")
            return False

        # Validated: record source hashes for any legacy bare-string entries so
        # subsequent V2 migration protects them as well (without mutating p_to_save).
        has_bare_str = False
        for i in range(len(self.p_to_save)):
            if isinstance(self.p_to_save[i], str):
                has_bare_str = True
                self._replayed_source_hashes.setdefault(
                    i, compute_source_hash(current_paragraphs[i][2])
                )
        if self._checkpoint_format == "legacy_list" and has_bare_str:
            print(
                "[yellow]Notice: Replaying legacy bare-string checkpoint in compatibility mode; "
                "will back up and upgrade to V2 format on next save.[/yellow]"
            )
        return True

    @staticmethod
    def _is_special_text(text):
        return (
            text.isdigit()
            or text.isspace()
            or is_text_link(text)
            or all(char in string.punctuation for char in text)
        )

    def _make_new_book(self, book):
        new_book = epub.EpubBook()
        new_book.metadata = book.metadata
        new_book.uid = book.uid
        new_book.IDENTIFIER_ID = book.IDENTIFIER_ID
        new_book.title = book.title
        new_book.language = book.language
        new_book.direction = book.direction
        new_book.spine = book.spine
        new_book.toc = book.toc
        return new_book

    def _linked_document_names(self, item):
        """Return in-book document file names referenced by ``item``'s links.

        Only cross-document ``<a>``/``<area>`` hrefs matter (--only_filelist
        keeps every non-document resource, so images/CSS/fonts need no
        tracking). The EPUB 3 nav document is excluded: its content is
        regenerated from the pruned TOC at write time, and following its
        links would pull the whole book back into the trial output.
        """
        if isinstance(item, epub.EpubNav):
            return set()
        names = set()
        try:
            soup = _parse_xhtml(item.content)
        except Exception:
            return names
        base_dir = posixpath.dirname(item.file_name or "")
        for tag in soup.find_all(["a", "area"]):
            href = tag.get("href") or ""
            path_part = urldefrag(href)[0]
            if not path_part.strip() or urlsplit(path_part).scheme:
                continue
            names.add(
                posixpath.normpath(posixpath.join(base_dir, unquote(path_part)))
            )
        return names

    @staticmethod
    def _resolve_toc_doc_name(href, doc_items):
        """Resolve a TOC/guide href to a known document file name, or None."""
        if not href:
            return None
        path_part = urldefrag(str(href))[0]
        if not path_part.strip() or urlsplit(path_part).scheme:
            return None
        path = unquote(path_part)
        candidates = [posixpath.normpath(path)]
        if path.startswith("/"):
            candidates.append(posixpath.normpath(path.lstrip("/")))
        while candidates[-1].startswith("../"):
            candidates.append(posixpath.normpath(candidates[-1][3:]))
        for candidate in candidates:
            if candidate in doc_items:
                return candidate
        return None

    def _toc_entry_doc_name(self, entry, doc_items):
        if isinstance(entry, (epub.Link, epub.Section)):
            return self._resolve_toc_doc_name(entry.href, doc_items)
        file_name = getattr(entry, "file_name", None)
        return file_name if file_name in doc_items else None

    def _prune_toc_list(self, toc, visible, doc_items):
        """Keep only entries whose target document is in ``visible``.

        ``visible`` is the set of user-selected chapters: documents kept only
        as internal-link dependencies (footnote pages, adjacent chapters, ...)
        must not surface in nav/NCX, otherwise readers land on a TOC entry
        outside the spine. A section whose own target was cropped but which
        still has surviving children is flattened: its children are hoisted
        one level up. This keeps both nav and NCX generation valid (NCX
        forbids empty content src), never leaves a TOC link pointing at a
        dropped document.
        """
        kept = []
        for entry in toc:
            if isinstance(entry, (list, tuple)):
                head, children = entry[0], entry[1]
                kept_children = self._prune_toc_list(children or [], visible, doc_items)
                if self._toc_entry_doc_name(head, doc_items) in visible:
                    kept.append((head, kept_children))
                elif kept_children:
                    kept.extend(kept_children)
            elif self._toc_entry_doc_name(entry, doc_items) in visible:
                kept.append(entry)
        return kept

    def _prune_new_book_to_only_filelist(self, new_book):
        """Align spine / TOC(nav+NCX) / manifest with --only_filelist output.

        ``process_item`` already decides which documents get translated and
        added to ``new_book``; this method fixes the rest of the package.
        Two distinct sets are tracked:

        * ``selected`` — the chapters the user explicitly chose. They form
          the spine AND the only visible TOC/nav/NCX/guide entries, so the
          first TOC item is always a navigable spine document (epub.js
          opens the book from there);
        * the internal-link closure of ``selected`` — dependency documents
          (footnote pages, adjacent chapters, ...) kept verbatim in the
          manifest/body so no internal link dangles. EPUB 3 requires every
          hyperlinked content document to be a spine item (EPUBCheck
          RSC-011), so they join the spine with linear="no": reachable via
          links and structurally valid, but outside the linear reading
          order. They are never exposed in the visible TOC.

        The EPUB 3 nav document is re-attached (regenerated from the pruned
        TOC at write time). The origin book itself is never mutated.
        """
        selected = {f for f in self.only_filelist.split(",") if f}
        doc_items = {}
        for item in self.origin_book.get_items_of_type(ITEM_DOCUMENT):
            doc_items[item.file_name] = item
        retained = {f for f in selected if f in doc_items}
        if not retained:
            # 文件名都不匹配：不做任何裁剪，让产后校验按整书对比如实报错
            return
        selected_docs = set(retained)

        # 内部链接依赖做传递闭包（脚注页、相邻章节等），保证不留断链
        queue = [doc_items[f] for f in retained]
        while queue:
            for name in self._linked_document_names(queue.pop()):
                if name in doc_items and name not in retained:
                    retained.add(name)
                    queue.append(doc_items[name])
        self._only_filelist_retained_docs = retained

        # 局部试译包级标记：manifest 里的 JSON 资源项（不进 spine/TOC，
        # 未引用的 foreign resource 无需 fallback）。Kindle 导出（azw3/mobi）
        # 据此构建仅含选中章节的 Calibre 专用临时输入——否则 Calibre 会把
        # 下面这些 linear="no" 依赖文档拍平进 Kindle 线性阅读流，未选章节
        # 的原文正文就会出现在 AZW3/MOBI 成品里
        new_book.add_item(
            epub.EpubItem(
                uid=PARTIAL_MARKER_ITEM_ID,
                file_name=PARTIAL_MARKER_FILE_NAME,
                media_type=PARTIAL_MARKER_MEDIA_TYPE,
                content=marker_payload(selected_docs),
            )
        )

        # 未选中但被引用的依赖文档原样加入新书（不翻译），保证链接可用
        for name in sorted(retained - selected):
            new_book.add_item(doc_items[name])

        # EPUB 3 的 nav.xhtml 必须随书保留：往新书挂一份导航副本，原书对象
        # 保持只读。写盘时 _get_nav 会按裁剪后的 book.toc 重新生成 nav 内容
        # （item.content 不落盘），所以双语样式链接要挂到副本的 links 上，
        # 由 _get_nav 渲染进 <head>；样式内容仍经 _ensure_bilingual_styling
        # 与其他章节保持一致
        for item in self.origin_book.get_items():
            if isinstance(item, epub.EpubNav) and item.file_name not in selected:
                nav_copy = epub.EpubNav(
                    uid=item.id, file_name=item.file_name, title=item.title
                )
                nav_copy.lang = item.lang
                nav_copy.direction = item.direction
                nav_copy.content = item.content
                try:
                    soup = _parse_xhtml(nav_copy.content)
                    self._ensure_bilingual_styling(new_book, soup, nav_copy)
                    nav_copy.content = soup.encode()
                except Exception:
                    pass
                # 仅当双语样式确实进了新书（默认双语模式）才在 nav <head>
                # 里引用它，避免遗留模式/解析失败时留下悬空样式链接
                if any(
                    getattr(i, "file_name", None) == BILINGUAL_CSS_FILE_NAME
                    for i in new_book.get_items()
                ):
                    nav_copy.links.append(
                        {
                            "href": posixpath.relpath(
                                BILINGUAL_CSS_FILE_NAME,
                                posixpath.dirname(item.file_name or ""),
                            ),
                            "type": "text/css",
                            "rel": "stylesheet",
                        }
                    )
                new_book.add_item(nav_copy)
                break

        # spine：选中章节保持原有顺序与 linear 属性，构成线性阅读顺序；
        # 仅作链接依赖保留的文档也必须是 spine 成员——EPUB 3 要求超链接
        # 目标内容文档一律在 spine 中（EPUBCheck RSC-011），因此以
        # linear="no" 挂入：链接可达、包结构合法，但不进入线性阅读顺序，
        # 阅读器里用户看到的阅读流仍然只有选中的章节。
        kept_spine = []
        placed_ids = set()
        for entry in new_book.spine:
            idref = entry[0] if isinstance(entry, tuple) else entry
            target = self.origin_book.get_item_with_id(idref)
            name = getattr(target, "file_name", None) if target is not None else None
            if name in selected:
                kept_spine.append(entry)
                placed_ids.add(idref)
            elif name in retained:
                kept_spine.append((idref, "no"))
                placed_ids.add(idref)
        # 原书 spine 之外的保留文档（未在阅读顺序中的脚注页等）同样补齐
        for name in sorted(retained):
            item = doc_items[name]
            if item.id not in placed_ids:
                kept_spine.append((item.id, "yes" if name in selected else "no"))
                placed_ids.add(item.id)
        new_book.spine = kept_spine

        # toc（nav 与 NCX 的共同来源）与 guide：只保留指向用户明确选中章节的
        # 条目。仅作链接依赖保留的文档（脚注页、相邻章节等）虽继续留在
        # manifest/正文中，但不得进入可见目录——阅读器（epub.js）会从目录
        # 第一项 display，指向 spine 之外页面的目录会让整本书打不开。
        new_book.toc = self._prune_toc_list(new_book.toc, selected, doc_items)
        new_book.guide = [
            g
            for g in new_book.guide
            if self._resolve_toc_doc_name(g.get("href"), doc_items) in selected
        ]

    @staticmethod
    def _is_already_translated(p):
        """Check if a paragraph already has a translation inserted after it.

        Recognizes both output layouts:
        * the default classed layout — the paragraph lives inside a
          ``bilingual-source`` / ``bilingual-translation`` wrapper div
          (this also skips the translation paragraph itself);
        * the legacy ``--translation_style`` layout — the next sibling
          <p> carries a style attribute.
        Without a recognizable marker we cannot reliably distinguish
        translated paragraphs from normal consecutive paragraphs in the
        original book, so we err on the side of translating rather than
        skipping.
        """
        parent = getattr(p, "parent", None)
        if parent is not None and getattr(parent, "name", None) in ("div", "span"):
            classes = parent.get("class") or []
            if isinstance(classes, str):
                classes = classes.split()
            if (
                BILINGUAL_SOURCE_CLASS in classes
                or BILINGUAL_TRANSLATION_CLASS in classes
            ):
                return True
        # Inner-wrap layout (non-block translate tags such as li/td): the
        # bilingual containers live INSIDE the paragraph itself.
        if hasattr(p, "find") and (
            p.find("div", class_=BILINGUAL_SOURCE_CLASS) is not None
            or p.find("div", class_=BILINGUAL_TRANSLATION_CLASS) is not None
            or p.find("span", class_=BILINGUAL_SOURCE_CLASS) is not None
            or p.find("span", class_=BILINGUAL_TRANSLATION_CLASS) is not None
        ):
            return True
        if hasattr(p, 'next_sibling') and p.next_sibling:
            next_sib = p.next_sibling
            # Skip whitespace/navigable strings between elements
            while next_sib and isinstance(next_sib, NavigableString) and not next_sib.strip():
                next_sib = next_sib.next_sibling
            # Only skip if the next tag has a *style* attribute — that is how
            # insert_trans() marks inserted translations.  Without a style we
            # cannot tell a translation apart from the next original paragraph.
            if (
                next_sib
                and hasattr(next_sib, 'name')
                and next_sib.name == p.name
                and hasattr(next_sib, 'get')
            ):
                style = next_sib.get('style', '')
                if style:
                    return True
        return False

    def _extract_paragraph(self, p):
        if type(p) == NavigableString:
            return p
        exclude_tags = [
            tag.strip() for tag in self.exclude_translate_tags.split(",") if tag.strip()
        ]
        for p_exclude in exclude_tags:
            for pt in p.find_all(p_exclude):
                pt.extract()
        if "sup" in exclude_tags:
            # Protect EPUB 3 / DPUB-ARIA footnote references alongside <sup>
            for pt in list(p.find_all(True)):
                if _is_noteref_tag(pt):
                    pt.extract()
        for annotation in p.find_all(["rt", "rp"]):
            annotation.extract()
        return p

    def _process_paragraph(self, p, new_p, index, p_to_save_len, item_file=None):
        is_replayed = bool(self.resume and index < p_to_save_len)
        if is_replayed:
            saved = self.p_to_save[index]
            # 断点回放的段落同样计入分段诊断（只在此处计，避免 temp book
            # 重放时重复统计）
            if isinstance(saved, dict) and saved.get("source_segments"):
                self.segment_lengths.extend(
                    len(segment) for segment in saved["source_segments"]
                )
            elif isinstance(saved, str):
                self.segment_lengths.append(len(new_p.text))
            if self.context_flag and hasattr(self.translate_model, "save_context"):
                self.translate_model.save_context(
                    new_p.text, self._entry_to_plain_translation(saved)
                )
        else:
            t_text = ""
            if self.batch_flag:
                self.translate_model.add_to_batch_translate_queue(index, new_p.text)
            elif self.batch_use_flag:
                t_text = self.translate_model.batch_translate(index)
            else:
                source_segments = split_long_text(
                    new_p.text, self.max_segment_chars, single_sentence=self.single_sentence)
                if not source_segments:
                    raise ValueError(f"第 {index + 1} 段原文为空，已保留此前的翻译进度")
                translations = []
                for seg_idx, segment in enumerate(source_segments):
                    translated = self.translate_model.translate(segment)
                    if not translated or not translated.strip():
                        raise ValueError(
                            f"第 {index + 1} 段（子段 {seg_idx + 1}/{len(source_segments)}）未收到完整译文，已保留此前的翻译进度"
                        )
                    translations.append(translated)
                self.segment_lengths.extend(len(segment) for segment in source_segments)
                segment_spans = compute_segment_spans(new_p.text, source_segments)
                # version 2（增强检查点）：除 source_segments/translations 外，
                # 同步记录分段算法版本、段落序号、章节文件名、原文 hash 与
                # segment 起止偏移；resume 时核对配置指纹与内容 hash，
                # 能证明完全对应才复用，否则备份为 .bak 并从头开始。
                saved = {
                    "version": 2,
                    "segmenter_version": SEGMENTER_VERSION,
                    "paragraph_index": index,
                    "item_file": item_file,
                    "source_hash": compute_source_hash(new_p.text),
                    "source_segments": source_segments,
                    "segment_spans": segment_spans,
                    "translations": translations,
                    "split_output": len(source_segments) > 1 and type(p) != NavigableString,
                }
            if self.batch_flag:
                return index + 1
            if self.batch_use_flag and (not t_text or not t_text.strip()):
                raise ValueError(f"第 {index + 1} 段未收到译文，已保留此前的翻译进度")
            if self.batch_use_flag:
                saved = t_text
            self.p_to_save.append(saved)
            self._new_translations_count += 1

        self._insert_saved_translation(p, saved)
        index += 1

        # 阶段4：每完成一段新译文即原子持久化检查点（fsync + replace），
        # 即使遭遇系统意外重启或强杀，也能从最后成功位置续译；回放期不重复写盘。
        if not is_replayed and not self.is_test:
            self._save_progress()
        # Save temp book every 200 paragraphs so we don't lose work
        if index % 200 == 0:
            self._save_temp_book()
        return index

    def _insert_saved_translation(self, p, saved):
        if isinstance(saved, dict) and saved.get("version") in (1, 2):
            source_segments = saved.get("source_segments") or []
            translations = saved.get("translations") or []
            if saved.get("split_output") and source_segments and len(source_segments) == len(translations):
                self.helper.insert_segment_pairs(
                    p,
                    source_segments,
                    translations,
                    self.translation_style,
                    self.single_translate,
                )
                return
            if len(translations) == 1:
                translated = str(translations[0])
            else:
                translated = join_segments(str(value) for value in translations if value)
        else:
            translated = str(saved)
        self.helper.insert_trans(
            p, translated, self.translation_style, self.single_translate
        )

    def _process_combined_paragraph(self, p_block, index, p_to_save_len):
        text = []

        for p in p_block:
            if self.resume and index < p_to_save_len:
                p.string = self.helper.normalize_translation(
                    self._entry_to_plain_translation(self.p_to_save[index])
                )
            else:
                p_text = p.text.rstrip()
                text.append(p_text)

            if self.is_test and index >= self.test_num:
                break

            index += 1

        if len(text) > 0:
            translated_raw = self.translate_model.translate("\n".join(text))
            if not translated_raw or not translated_raw.strip():
                raise ValueError(f"合并段落未收到完整译文，已保留此前的翻译进度")
            # 合并路径的译文会先写进 p.string 再进 insert_trans（两者相等时
            # insert_trans 早退），规范化必须发生在赋值之前；
            # normalize_translation 由 helper 按 zh-hans 目标门控。
            translated_raw = self.helper.normalize_translation(translated_raw)
            translated_text = translated_raw.split("\n")
            text_len = len(translated_text)

            for i in range(text_len):
                t = translated_text[i]

                if i >= len(p_block):
                    p = p_block[-1]
                else:
                    p = p_block[i]

                if type(p) == NavigableString:
                    p = t
                else:
                    p.string = t

                self.helper.insert_trans(
                    p, p.string, self.translation_style, self.single_translate
                )
                self.p_to_save.append(t)
                self._new_translations_count += 1

        if self.p_to_save:
            self._save_progress()
        return index

    def translate_paragraphs_acc(self, p_list, send_num):
        count = 0
        wait_p_list = []
        for i in range(len(p_list)):
            p = p_list[i]
            print(f"translating {i}/{len(p_list)}")
            temp_p = copy(p)

            for p_exclude in self.exclude_translate_tags.split(","):
                # for issue #280
                if type(p) == NavigableString:
                    continue
                for pt in temp_p.find_all(p_exclude):
                    pt.extract()

            if any(
                [not p.text, self._is_special_text(temp_p.text), not_trans(temp_p.text)]
            ):
                if i == len(p_list) - 1:
                    self.helper.deal_old(wait_p_list, self.single_translate)
                continue
            length = num_tokens_from_text(temp_p.text)
            if length > send_num:
                self.helper.deal_new(p, wait_p_list, self.single_translate)
                continue
            if i == len(p_list) - 1:
                if count + length < send_num:
                    wait_p_list.append(p)
                    self.helper.deal_old(wait_p_list, self.single_translate)
                else:
                    self.helper.deal_new(p, wait_p_list, self.single_translate)
                break
            if count + length < send_num:
                count += length
                wait_p_list.append(p)
            else:
                self.helper.deal_old(wait_p_list, self.single_translate)
                wait_p_list.append(p)
                count = length

    def get_item(self, book, name):
        for item in book.get_items():
            if item.file_name == name:
                return item

    def find_items_containing_string(self, book, search_string):
        matching_items = []

        for item in book.get_items_of_type(ITEM_DOCUMENT):
            content = item.get_content().decode("utf-8")
            if search_string in content:
                matching_items.append(item)

        return matching_items

    def retranslate_book(self, index, p_to_save_len, pbar, trans_taglist, retranslate):
        complete_book_name = retranslate[0]
        fixname = retranslate[1]
        fixstart = retranslate[2]
        fixend = retranslate[3]

        if fixend == "":
            fixend = fixstart

        name_fix = complete_book_name

        complete_book = _read_epub_safe(complete_book_name)

        if fixname == "":
            fixname = self.find_items_containing_string(complete_book, fixstart)[
                0
            ].file_name
            print(f"auto find fixname: {fixname}")

        new_book = self._make_new_book(complete_book)

        complete_item = self.get_item(complete_book, fixname)
        if complete_item is None:
            return

        ori_item = self.get_item(self.origin_book, fixname)
        if ori_item is None:
            return

        soup_complete = _parse_xhtml(complete_item.content)
        soup_ori = _parse_xhtml(ori_item.content)

        p_list_complete = soup_complete.findAll(trans_taglist)
        p_list_ori = soup_ori.findAll(trans_taglist)

        target = None
        tagl = []

        # extract from range
        find_end = False
        find_start = False
        for tag in p_list_complete:
            if find_end:
                tagl.append(tag)
                break

            if fixend in tag.text:
                find_end = True
            if fixstart in tag.text:
                find_start = True

            if find_start:
                if not target:
                    target = tag.previous_sibling
                tagl.append(tag)

        for t in tagl:
            t.extract()

        flag = False
        extract_p_list_ori = []
        for p in p_list_ori:
            if fixstart in p.text:
                flag = True
            if flag:
                extract_p_list_ori.append(p)
            if fixend in p.text:
                break

        for t in extract_p_list_ori:
            if target:
                target.insert_after(t)
                target = t

        for item in complete_book.get_items():
            if item.file_name != fixname:
                new_book.add_item(item)
        if soup_complete:
            complete_item.content = soup_complete.encode()

        index = self.process_item(
            complete_item,
            index,
            p_to_save_len,
            pbar,
            new_book,
            trans_taglist,
            fixstart,
            fixend,
        )
        _write_epub_raw(f"{name_fix}", new_book, {})

    def has_nest_child(self, element, trans_taglist):
        if isinstance(element, Tag):
            for child in element.children:
                if child.name in trans_taglist:
                    return True
                if self.has_nest_child(child, trans_taglist):
                    return True
        return False

    def filter_nest_list(self, p_list, trans_taglist):
        filtered_list = [p for p in p_list if not self.has_nest_child(p, trans_taglist)]
        return filtered_list

    def _iter_glossary_paragraph_texts(self):
        return iter_glossary_texts(
            self.origin_book, self.translate_tags, self.only_filelist, self.exclude_filelist
        )

    def _ensure_bilingual_styling(self, book, soup, item):
        """Attach the bilingual stylesheet to ``book`` and link it from this
        document (href computed relative to the document's own path)."""
        if self.translation_style or self.single_translate:
            # legacy inline-style mode / translation-only book: plain output,
            # no named classes and no stylesheet needed
            return
        if not any(i.file_name == BILINGUAL_CSS_FILE_NAME for i in book.get_items()):
            book.add_item(
                epub.EpubItem(
                    uid="bilingual-css",
                    file_name=BILINGUAL_CSS_FILE_NAME,
                    media_type="text/css",
                    content=BILINGUAL_CSS.encode("utf-8"),
                )
            )
        href = posixpath.relpath(
            BILINGUAL_CSS_FILE_NAME, posixpath.dirname(item.file_name or "")
        )
        if soup.find("link", attrs={"href": href}) is not None:
            return
        head = soup.find("head")
        if head is None:
            head = soup.new_tag("head")
            body = soup.find("body")
            if body is not None:
                body.insert_before(head)
            else:
                soup.insert(0, head)
        link = soup.new_tag("link", rel="stylesheet", type="text/css", href=href)
        head.append(link)

    def process_item(
        self,
        item,
        index,
        p_to_save_len,
        pbar,
        new_book,
        trans_taglist,
        fixstart=None,
        fixend=None,
    ):
        if self.only_filelist != "" and not item.file_name in self.only_filelist.split(
            ","
        ):
            return index
        elif self.only_filelist == "" and item.file_name in self.exclude_filelist.split(
            ","
        ):
            new_book.add_item(item)
            return index

        if not os.path.exists("log"):
            os.makedirs("log")

        soup = _parse_xhtml(item.content)
        p_list = soup.findAll(trans_taglist)

        p_list = self.filter_nest_list(p_list, trans_taglist)

        if self.retranslate:
            new_p_list = []

            if fixstart is None or fixend is None:
                return

            start_append = False
            for p in p_list:
                text = p.get_text()
                if fixstart in text or fixend in text or start_append:
                    start_append = True
                    new_p_list.append(p)
                if fixend in text:
                    p_list = new_p_list
                    break

        if self.allow_navigable_strings:
            p_list.extend(soup.findAll(text=True))

        send_num = self.accumulated_num
        if send_num > 1:
            with open("log/buglog.txt", "a") as f:
                print(f"------------- {item.file_name} -------------", file=f)

            print("------------------------------------------------------")
            print(f"dealing {item.file_name} ...")
            self.translate_paragraphs_acc(p_list, send_num)
        else:
            is_test_done = self.is_test and index >= self.test_num
            p_block = []
            block_len = 0
            skipped_already_translated = 0
            for p in p_list:
                if is_test_done:
                    break
                if not p.text or self._is_special_text(p.text):
                    pbar.update(1)
                    continue

                # Skip paragraphs that already have a translation inserted
                if self._is_already_translated(p):
                    skipped_already_translated += 1
                    pbar.update(1)
                    continue

                new_p = self._extract_paragraph(copy(p))
                if self.single_translate and self.block_size > 0:
                    p_len = num_tokens_from_text(new_p.text)
                    block_len += p_len
                    if block_len > self.block_size:
                        index = self._process_combined_paragraph(
                            p_block, index, p_to_save_len
                        )
                        p_block = [p]
                        block_len = p_len
                        print()
                    else:
                        p_block.append(p)
                else:
                    index = self._process_paragraph(
                        p, new_p, index, p_to_save_len, item_file=item.file_name
                    )
                    print()

                # pbar.update(delta) not pbar.update(index)?
                pbar.update(1)

                if self.is_test and index >= self.test_num:
                    break
            if skipped_already_translated > 0:
                print(f"[dim]Skipped {skipped_already_translated} already-translated paragraphs in {item.file_name}[/dim]")
            if self.single_translate and self.block_size > 0 and len(p_block) > 0:
                index = self._process_combined_paragraph(p_block, index, p_to_save_len)

        if soup:
            self._ensure_bilingual_styling(new_book, soup, item)
            item.content = soup.encode()
        new_book.add_item(item)

        return index

    def batch_init_then_wait(self):
        name, _ = os.path.splitext(self.epub_name)
        if self.batch_flag or self.batch_use_flag:
            self.translate_model.batch_init(name)
            if self.batch_use_flag:
                start_time = time.time()
                while not self.translate_model.is_completed_batch():
                    print("Batch translation is not completed yet")
                    time.sleep(2)
                    if time.time() - start_time > 300:  # 5 minutes
                        raise Exception("Batch translation timed out after 5 minutes")

    def make_bilingual_book(self):
        if self.checkpoint_status == "corrupted":
            raise CheckpointCorruptedError(
                self.bin_path,
                self.checkpoint_error or "checkpoint file is corrupted",
                backup_path=self.checkpoint_backup_path,
            )

        self.helper = EPUBBookLoaderHelper(
            self.translate_model,
            self.accumulated_num,
            self.translation_style,
            self.context_flag,
            self.translation_first,
        )
        # Freeze task configuration & EPUB content fingerprint once all CLI /
        # caller options have been applied, then verify any loaded checkpoint.
        self._active_config_fingerprint = self._build_config_fingerprint()
        self._epub_fingerprint = compute_epub_document_fingerprint(
            self.epub_name, self.origin_book
        )
        self._new_translations_count = 0
        self._validate_resume_checkpoint()

        if getattr(self, "glossary_flag", False):
            from book_maker.glossary import ensure_glossary

            terms = ensure_glossary(
                Path(self.epub_name),
                self.translate_model,
                self._iter_glossary_paragraph_texts(),
                refresh=getattr(self, "glossary_refresh", False),
            )
            self.translate_model.set_glossary(terms)
        self.batch_init_then_wait()
        new_book = self._make_new_book(self.origin_book)
        all_items = list(self.origin_book.get_items())
        trans_taglist = self.translate_tags.split(",")
        all_p_length = sum(
            (
                0
                if (
                    (i.get_type() != ITEM_DOCUMENT)
                    or (i.file_name in self.exclude_filelist.split(","))
                    or (
                        self.only_filelist
                        and i.file_name not in self.only_filelist.split(",")
                    )
                )
                else len(_parse_xhtml(i.content).findAll(trans_taglist))
            )
            for i in all_items
        )
        all_p_length += self.allow_navigable_strings * sum(
            (
                0
                if (
                    (i.get_type() != ITEM_DOCUMENT)
                    or (i.file_name in self.exclude_filelist.split(","))
                    or (
                        self.only_filelist
                        and i.file_name not in self.only_filelist.split(",")
                    )
                )
                else len(_parse_xhtml(i.content).findAll(string=True))
            )
            for i in all_items
        )
        pbar = tqdm(total=self.test_num) if self.is_test else tqdm(total=all_p_length)
        print()
        index = 0
        p_to_save_len = len(self.p_to_save)
        if p_to_save_len > 0:
            print(f"[info] Resuming from paragraph {p_to_save_len}/{all_p_length}")
        start_time = time.time()
        try:
            if self.retranslate:
                self.retranslate_book(
                    index, p_to_save_len, pbar, trans_taglist, self.retranslate
                )
                exit(0)
            # Add the things that don't need to be translated first, so that you can see the img after the interruption
            for item in self.origin_book.get_items():
                if item.get_type() != ITEM_DOCUMENT:
                    new_book.add_item(item)
            # 输入若是带局部试译标记的双语 EPUB（整书重译场景），不得继承旧
            # 标记：它只描述当时用户点选的章节集合，新产物的标记由裁剪流程
            # 按当前 --only_filelist 重新写入；完整书输出则必须没有标记
            for existing in list(new_book.get_items()):
                if getattr(existing, "id", None) == PARTIAL_MARKER_ITEM_ID:
                    new_book.items.remove(existing)

            # Add source resources before pruning/copying nav: the nav styling
            # helper may add bilingual.css, and must see a same-named stylesheet
            # already present in a previously bilingual source EPUB.
            if self.only_filelist:
                self._prune_new_book_to_only_filelist(new_book)

            for item in self.origin_book.get_items_of_type(ITEM_DOCUMENT):
                index = self.process_item(
                    item, index, p_to_save_len, pbar, new_book, trans_taglist
                )

                if self.accumulated_num > 1:
                    name, _ = os.path.splitext(self.epub_name)
                    _write_epub_raw(f"{name}_bilingual.epub", new_book, {})
            name, _ = os.path.splitext(self.epub_name)
            if self.batch_flag:
                self.translate_model.batch()
            else:
                output = Path(f"{name}_bilingual.epub")
                temporary = output.with_suffix(".epub.tmp")
                try:
                    _write_epub_raw(temporary, new_book, {})
                    # Post-generation structural validation before the temp
                    # file is promoted to the final book (record at minimum;
                    # errors are reported loudly but never silently ignored).
                    report = validate_epub(
                        temporary,
                        source_epub_path=self.epub_name,
                        single_translate=self.single_translate,
                        translation_style=self.translation_style,
                        keep_only_docs=self._only_filelist_retained_docs,
                    )
                    self.last_validation_report = report
                    print(report.summary())
                    if not report.ok:
                        print(
                            "[red]Warning: EPUB structural validation found "
                            f"{len(report.errors)} error(s); details above.[/red]"
                        )
                        if self.strict_validation:
                            raise ValueError(report.summary())
                    atomic_replace_with_retry(temporary, output)
                finally:
                    temporary.unlink(missing_ok=True)
            if (
                self.accumulated_num == 1
                and not self.batch_flag
                and not self.is_test
                and self._new_translations_count > 0
                and self.checkpoint_status != "corrupted"
            ):
                self._save_progress()

            # Print summary
            elapsed = time.time() - start_time
            stats = self.translate_model.get_stats() if hasattr(self.translate_model, 'get_stats') else {}
            print(f"\n[bold green]✓ Translation completed![/bold green]")
            print(f"  Total translated: {stats.get('total_translated', 'N/A')}")
            print(f"  Total failures: {stats.get('total_failures', 0)}")
            print(f"  Time elapsed: {elapsed/60:.1f} minutes")
            print(f"  Output: {name}_bilingual.epub")
            if self.max_segment_chars > 0 and self.segment_lengths:
                print(
                    "[dim]\n"
                    + format_segment_stats(
                        segment_stats(self.segment_lengths, self.max_segment_chars)
                    )
                    + "[/dim]"
                )

        except KeyboardInterrupt:
            # 先落盘检查点，再尝试打印：stdout 管道断裂时绝不能丢进度
            if (
                self.accumulated_num == 1
                and self.checkpoint_status != "corrupted"
                and len(self.p_to_save) > 0
            ):
                try:
                    self._save_progress()
                    self._save_temp_book()
                    _safe_print(
                        f"Progress saved ({len(self.p_to_save)} paragraphs). "
                        f"You can resume later with: --resume --book_name \"{self.epub_name}\""
                    )
                except Exception as save_err:
                    _safe_print(f"[red]Warning: Failed to save progress cleanly: {save_err}[/red]")
            _safe_print(f"\n[yellow]Interrupted by user[/yellow]")
            sys.exit(0)
        except ServiceUnavailableError as e:
            # 服务错误（本地模型崩溃/被停、网络不通）：与翻译错误明确区分，
            # 先保存检查点（绝不把空译文写进检查点），再打印可读提示。
            if (
                self.accumulated_num == 1
                and self.checkpoint_status != "corrupted"
                and len(self.p_to_save) > 0
            ):
                try:
                    self._save_progress()
                    self._save_temp_book()
                    _safe_print(
                        f"Progress saved ({len(self.p_to_save)} paragraphs). "
                        f"You can resume later once the service is back: "
                        f"--resume --book_name \"{self.epub_name}\""
                    )
                except Exception as save_err:
                    _safe_print(f"[red]Warning: Failed to save progress cleanly: {save_err}[/red]")
            _safe_print(
                f"\n[red]Error: 翻译服务不可用（进度已保存，可恢复续译）：{str(e).replace(SERVICE_UNAVAILABLE_MARK, '')}[/red]"
            )
            sys.exit(1)
        except Exception as e:
            # 先落盘检查点，再打印：任何 print 的 BrokenPipeError 都不能丢进度
            if (
                self.accumulated_num == 1
                and self.checkpoint_status != "corrupted"
                and len(self.p_to_save) > 0
            ):
                try:
                    self._save_progress()
                    self._save_temp_book()
                    _safe_print(
                        f"Progress saved ({len(self.p_to_save)} paragraphs). "
                        f"You can resume later with: --resume --book_name \"{self.epub_name}\""
                    )
                except Exception as save_err:
                    _safe_print(f"[red]Warning: Failed to save progress cleanly: {save_err}[/red]")
            _safe_print(f"\n[red]Error: {e}[/red]")
            sys.exit(1)
        finally:
            if self.accumulated_num == 1:
                pbar.close()

    def load_state(self):
        try:
            loaded = load_checkpoint(self.bin_path)
        except CheckpointNotFoundError:
            self.checkpoint_status = "missing"
            raise
        except CheckpointCorruptedError as exc:
            # 损坏防护：拒绝加载、原样保留原文件并备份为带时间戳的 .bak、提示用户，
            # 绝不崩溃或静默清零。
            self.p_to_save = []
            self.checkpoint_status = "corrupted"
            self.checkpoint_error = exc.reason
            try:
                self.checkpoint_backup_path = create_timestamped_backup(
                    self.bin_path, tag="corrupt"
                )
            except (CheckpointError, OSError):
                self.checkpoint_backup_path = None
            print(
                f"[red]Error: 检测到损坏的续译检查点 '{self.bin_path}' ({exc.reason})。[/red]"
            )
            print(
                "[yellow]已拒绝加载并原样保留原文件，绝不会静默清零或覆盖。[/yellow]"
            )
            if self.checkpoint_backup_path is not None:
                print(
                    f"[yellow]已将损坏文件备份至: {self.checkpoint_backup_path}[/yellow]"
                )
            rbak = rolling_backup_path(self.bin_path)
            if rbak.is_file():
                rbak_info = inspect_checkpoint(rbak)
                if rbak_info["status"] == "ok":
                    print(
                        f"[yellow]提示: 检测到可用的上一代备份 '{rbak}' "
                        f"（{rbak_info['count']} 段）；确认无误后可手动替换回 {self.bin_path} 再续译。[/yellow]"
                    )
            return False

        self.p_to_save = loaded.entries
        self._checkpoint_header = loaded.header
        self._checkpoint_format = loaded.format
        self._replayed_source_hashes = dict(
            (loaded.header or {}).get("replayed_source_hashes") or {}
        )
        self.checkpoint_status = "loaded"
        if loaded.format == "legacy_list":
            print(
                "[yellow]Notice: loaded legacy checkpoint "
                f"({len(loaded.entries)} entries); it will be verified and "
                "upgraded to the versioned V2 format on the next save.[/yellow]"
            )
        return True

    def _save_temp_book(self):
        """Save current progress as a bilingual epub.

        Re-reads a pristine copy of the original book on every save instead of
        reusing a mutated cached copy: a paragraph split into K fragments only
        owns ONE ``p_to_save`` entry, so replaying insertions on an already
        rewritten DOM would advance the progress index K times and silently
        misalign (or drop) all following translations. Mirrors ``process_item``
        chapter/nested-tag filters and writes atomically via ``.epub.tmp`` +
        retryable replace.
        """
        p_to_save_len = len(self.p_to_save)
        trans_taglist = self.translate_tags.split(",")
        only_files = self.only_filelist.split(",") if self.only_filelist else []
        exclude_files = (
            self.exclude_filelist.split(",") if self.exclude_filelist else []
        )
        index = 0

        try:
            cached_book = _read_epub_safe(self.epub_name)
        except Exception:
            cached_book = self.origin_book

        new_temp_book = self._make_new_book(cached_book)
        try:
            for item in cached_book.get_items():
                if item.get_type() != ITEM_DOCUMENT:
                    new_temp_book.add_item(item)
                    continue
                if self.only_filelist != "" and item.file_name not in only_files:
                    new_temp_book.add_item(item)
                    continue
                if self.only_filelist == "" and item.file_name in exclude_files:
                    new_temp_book.add_item(item)
                    continue
                soup = _parse_xhtml(item.content)
                p_list = soup.findAll(trans_taglist)
                p_list = self.filter_nest_list(p_list, trans_taglist)
                if self.allow_navigable_strings:
                    p_list.extend(soup.findAll(string=True))
                for p in p_list:
                    if not p.text or self._is_special_text(p.text):
                        continue
                    if self._is_already_translated(p):
                        continue
                    # The pristine copy never holds insertions from an
                    # earlier temp save in this run, so each translatable
                    # paragraph maps to exactly one p_to_save entry (a
                    # split paragraph replays all its fragments at once
                    # inside _insert_saved_translation).
                    if (
                        self.translation_style
                        and p.get("style") == self.translation_style
                    ):
                        # legacy layout: the translation paragraph itself
                        continue
                    if index < p_to_save_len:
                        self._insert_saved_translation(p, self.p_to_save[index])
                        index += 1
                    else:
                        break
                if soup:
                    self._ensure_bilingual_styling(new_temp_book, soup, item)
                    temp_item = copy(item)
                    temp_item.content = soup.encode()
                    item = temp_item
                new_temp_book.add_item(item)
            name, _ = os.path.splitext(self.epub_name)
            output = Path(f"{name}_bilingual_temp.epub")
            temporary = output.with_suffix(".epub.tmp")
            try:
                _write_epub_raw(temporary, new_temp_book, {})
                atomic_replace_with_retry(temporary, output)
            finally:
                temporary.unlink(missing_ok=True)
        except Exception as e:
            print(f"[yellow]Warning: Could not save temp book: {e}[/yellow]")

    def _save_progress(self):
        if self.checkpoint_status == "corrupted":
            return
        try:
            migration_bak = save_checkpoint_safely(
                self.bin_path,
                self.p_to_save,
                config_fingerprint=self._get_active_config_fingerprint(),
                epub_fingerprint=self._get_epub_fingerprint(),
                replayed_source_hashes=self._replayed_source_hashes,
            )
        except CheckpointError as e:
            print(f"[red]Warning: 保存进度文件失败（原检查点保持不动）: {e}[/red]")
            raise
        if migration_bak is not None:
            self._migrated_from_legacy = True
            self._checkpoint_format = "v2_container"
            self.checkpoint_backup_path = migration_bak
