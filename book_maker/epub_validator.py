"""Lightweight post-generation EPUB structure validator.

Uses only Python standard library + already-installed ``lxml`` to verify:
1. Strict XML well-formedness of container/OPF and all XHTML content documents;
2. Document-level uniqueness of ``id`` and ``xml:id`` (plus ``<a name>``);
3. Absence of illegal nested ``<a>`` and invalid ``<div>`` children inside
   list/table containers (``<ul>``/``<ol>``/``<tr>``/``<table>``);
4. Resolution of all internal links (``href="#..."`` and ``file.xhtml#...``),
   including footnote references;
5. When compared against the source EPUB (bilingual output):
   * preservation of footnote references (``<sup>`` / ``noteref`` / footnote links);
   * preservation of original anchors (``id``/``xml:id``) and media (``<img>``/``<svg>``);
   * character-for-character and spacing integrity of the original source text.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
import posixpath
import re
from urllib.parse import unquote, urldefrag, urlsplit
import zipfile

from lxml import etree

from book_maker.text_segmenter import join_segments

# Keep this literal in sync with book_maker.loader.helper
# (importing the helper module here would create a circular import through
# book_maker.loader.__init__ -> epub_loader -> epub_validator).
BILINGUAL_TRANSLATION_CLASS = "bilingual-translation"

XML_ID_ATTR = "{http://www.w3.org/XML/1998/namespace}id"
EPUB_TYPE_ATTR = "{http://www.idpf.org/2007/ops}type"
_XHTML_EXTS = (".xhtml", ".html", ".htm")
_BLOCK_TAGS = frozenset(
    {
        "p",
        "div",
        "li",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "td",
        "th",
        "dt",
        "dd",
        "tr",
        "blockquote",
        "section",
        "article",
        "aside",
        "header",
        "footer",
        "pre",
        "figcaption",
        "br",
        "hr",
        "title",
    }
)
_NO_DIRECT_DIV_PARENTS = frozenset(
    {"ul", "ol", "menu", "tr", "table", "thead", "tbody", "tfoot"}
)
_WHITESPACE_RE = re.compile(r"\s+")


@dataclass
class ValidationIssue:
    code: str
    severity: str  # "error" | "warning"
    file_name: str
    message: str


@dataclass
class EpubValidationReport:
    epub_path: str
    ok: bool
    documents_checked: int = 0
    total_ids: int = 0
    total_internal_links: int = 0
    footnote_refs_checked: int = 0
    issues: list[ValidationIssue] = field(default_factory=list)

    @property
    def errors(self) -> list[ValidationIssue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self) -> list[ValidationIssue]:
        return [i for i in self.issues if i.severity == "warning"]

    def summary(self) -> str:
        status = "PASS" if self.ok else "FAIL"
        header = (
            f"EPUB validation {status}: {self.epub_path} "
            f"(docs={self.documents_checked}, ids={self.total_ids}, "
            f"internal_links={self.total_internal_links}, "
            f"footnote_refs={self.footnote_refs_checked}, "
            f"errors={len(self.errors)}, warnings={len(self.warnings)})"
        )
        if not self.issues:
            return header
        lines = [header]
        for issue in self.issues:
            lines.append(
                f"  [{issue.severity.upper()}:{issue.code}] {issue.file_name}: {issue.message}"
            )
        return "\n".join(lines)


def _local_name(tag) -> str:
    if not isinstance(tag, str):
        return ""
    if "}" in tag:
        return tag.rsplit("}", 1)[1].lower()
    return tag.lower()


def _strict_xml_parser() -> etree.XMLParser:
    return etree.XMLParser(resolve_entities=False, no_network=True, recover=False)


def _is_noteref_element(el) -> bool:
    for attr_name in (EPUB_TYPE_ATTR, "epub:type"):
        val = el.get(attr_name)
        if val and "noteref" in val.lower().split():
            return True
    role = el.get("role")
    if role and "doc-noteref" in role.lower().split():
        return True
    return False


def _is_nav_document(root) -> bool:
    for el in root.iter():
        if _local_name(el.tag) == "nav":
            for attr_name in (EPUB_TYPE_ATTR, "epub:type"):
                val = el.get(attr_name)
                if val and "toc" in val.lower().split():
                    return True
    return False


def _has_ancestor_tag(el, target_local_name: str) -> bool:
    parent = el.getparent()
    while parent is not None:
        if _local_name(parent.tag) == target_local_name:
            return True
        parent = parent.getparent()
    return False


def _is_translation_element(el, translation_style: str = "") -> bool:
    cls = el.get("class") or ""
    if BILINGUAL_TRANSLATION_CLASS in cls.split():
        return True
    if translation_style and (el.get("style") or "") == translation_style:
        return True
    return False


def compact_text(text: str) -> str:
    """Strip all whitespace for punctuation/character-level completeness check."""
    return _WHITESPACE_RE.sub("", text)


_MOLLIBRARY_RUBY_CLASSES = frozenset({"mollibrary-kana", "mollibrary-loan"})


def extract_source_chunks(root, *, translation_style: str = "") -> list[str]:
    """Extract normalized block-level original text chunks, excluding translations.

    Walks ``<body>`` (or ``root`` if no ``<body>`` exists), skips inserted
    translation nodes (``.bilingual-translation`` or legacy ``translation_style``)
    and Mollibrary-generated ruby annotations (``rt``/``rp``/``rtc`` inside
    ``ruby.mollibrary-kana`` / ``ruby.mollibrary-loan``), and groups inline
    text runs within block boundaries.
    """
    body = None
    for el in root.iter():
        if _local_name(el.tag) == "body":
            body = el
            break
    start = body if body is not None else root

    chunks: list[str] = []
    buf: list[str] = []

    def _flush():
        if not buf:
            return
        joined = _WHITESPACE_RE.sub(" ", "".join(buf)).strip()
        buf.clear()
        if joined:
            chunks.append(joined)

    def _walk(node, in_mollibrary_ruby: bool = False):
        if not isinstance(node.tag, str):
            return
        if _is_translation_element(node, translation_style):
            return
        lname = _local_name(node.tag)
        if lname in ("script", "style"):
            return
        if in_mollibrary_ruby and lname in ("rt", "rp", "rtc"):
            return
        next_in_ruby = in_mollibrary_ruby or (
            lname == "ruby"
            and bool(_MOLLIBRARY_RUBY_CLASSES.intersection((node.get("class") or "").split()))
        )
        is_block = lname in _BLOCK_TAGS
        if is_block:
            _flush()
        if node.text:
            buf.append(node.text)
        for child in node:
            _walk(child, next_in_ruby)
            if child.tail:
                buf.append(child.tail)
        if is_block:
            _flush()

    _walk(start)
    _flush()
    return chunks


def extract_source_text(root, *, translation_style: str = "") -> str:
    """Extract normalized original text from an XHTML tree, excluding translations."""
    return join_segments(
        extract_source_chunks(root, translation_style=translation_style)
    )


def _chunks_spacing_compatible(
    src_chunks: list[str], out_chunks: list[str]
) -> bool:
    """Return True if ``out_chunks`` is an exact in-order refinement of ``src_chunks``.

    Each output chunk must match a verbatim slice of the corresponding source
    chunk, allowing only whitespace that already existed in the source chunk to
    be elided at newly introduced split boundaries (e.g. between English
    punctuation and accented Latin letters like ``Émile`` or CJK characters).
    Spurious spaces injected inside a chunk (such as inside CJK text) or
    dropped intra-chunk spaces fail immediately.
    """
    si = 0
    spos = 0
    for chunk in out_chunks:
        while si < len(src_chunks) and spos >= len(src_chunks[si]):
            si += 1
            spos = 0
        if si >= len(src_chunks):
            return False
        cur = src_chunks[si]
        if spos > 0:
            while spos < len(cur) and cur[spos].isspace():
                spos += 1
        if not cur.startswith(chunk, spos):
            return False
        spos += len(chunk)
        if spos >= len(cur):
            si += 1
            spos = 0
    while si < len(src_chunks) and spos >= len(src_chunks[si]):
        si += 1
        spos = 0
    return si == len(src_chunks)


def validate_xhtml_bytes(
    content: bytes, file_name: str = "<memory>"
) -> tuple[etree._Element | None, list[ValidationIssue]]:
    """Parse and validate a single XHTML document's XML & DOM structural invariants."""
    issues: list[ValidationIssue] = []
    try:
        root = etree.fromstring(content, parser=_strict_xml_parser())
    except etree.XMLSyntaxError as exc:
        issues.append(
            ValidationIssue(
                code="XML_PARSE_ERROR",
                severity="error",
                file_name=file_name,
                message=f"XHTML is not well-formed XML: {exc}",
            )
        )
        return None, issues

    seen_ids: set[str] = set()
    seen_a_names: set[str] = set()

    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        lname = _local_name(el.tag)

        id_val = el.get("id")
        xml_id_val = el.get(XML_ID_ATTR)
        if id_val is not None and id_val != "":
            if id_val in seen_ids:
                issues.append(
                    ValidationIssue(
                        code="DUPLICATE_ID",
                        severity="error",
                        file_name=file_name,
                        message=f"Duplicate id={id_val!r} on <{lname}>",
                    )
                )
            else:
                seen_ids.add(id_val)
        if xml_id_val is not None and xml_id_val != "" and xml_id_val != id_val:
            if xml_id_val in seen_ids:
                issues.append(
                    ValidationIssue(
                        code="DUPLICATE_ID",
                        severity="error",
                        file_name=file_name,
                        message=f"Duplicate xml:id={xml_id_val!r} on <{lname}>",
                    )
                )
            else:
                seen_ids.add(xml_id_val)

        if lname == "a":
            name_val = el.get("name")
            if name_val:
                if name_val in seen_a_names:
                    issues.append(
                        ValidationIssue(
                            code="DUPLICATE_ANCHOR_NAME",
                            severity="error",
                            file_name=file_name,
                            message=f"Duplicate <a name={name_val!r}>",
                        )
                    )
                else:
                    seen_a_names.add(name_val)
            if _has_ancestor_tag(el, "a"):
                issues.append(
                    ValidationIssue(
                        code="ILLEGAL_NESTED_A",
                        severity="error",
                        file_name=file_name,
                        message="Illegal nested <a> inside <a>",
                    )
                )

        if lname == "div":
            parent = el.getparent()
            if parent is not None and _local_name(parent.tag) in _NO_DIRECT_DIV_PARENTS:
                issues.append(
                    ValidationIssue(
                        code="ILLEGAL_CONTAINER_CHILD",
                        severity="error",
                        file_name=file_name,
                        message=f"Illegal direct <div> child inside <{_local_name(parent.tag)}>",
                    )
                )

    return root, issues


@dataclass
class _ParsedBookInfo:
    zip_names: set[str]
    xhtml_paths: list[str]
    nav_paths: set[str]
    opf_rel_by_doc: dict[str, str]
    roots: dict[str, etree._Element]
    ids_by_doc: dict[str, set[str]]
    targets_by_doc: dict[str, set[str]]
    links_by_doc: dict[str, list[tuple[str, bool]]]
    sup_counts: dict[str, int]
    noteref_counts: dict[str, int]
    footnote_hrefs: dict[str, set[str]]
    img_counts: dict[str, Counter]
    svg_counts: dict[str, int]
    issues: list[ValidationIssue]


def _discover_xhtml_and_nav(
    zf: zipfile.ZipFile,
) -> tuple[list[str], set[str], dict[str, str], list[ValidationIssue]]:
    issues: list[ValidationIssue] = []
    zip_names = set(zf.namelist())
    manifest_xhtml: list[str] = []
    nav_paths: set[str] = set()
    opf_rel_by_doc: dict[str, str] = {}
    opf_paths: list[str] = []

    if "META-INF/container.xml" in zip_names:
        try:
            container_root = etree.fromstring(
                zf.read("META-INF/container.xml"), parser=_strict_xml_parser()
            )
            for el in container_root.iter():
                if _local_name(el.tag) == "rootfile":
                    full_path = el.get("full-path")
                    if full_path:
                        opf_paths.append(posixpath.normpath(full_path))
        except etree.XMLSyntaxError as exc:
            issues.append(
                ValidationIssue(
                    code="XML_PARSE_ERROR",
                    severity="error",
                    file_name="META-INF/container.xml",
                    message=f"container.xml is not well-formed XML: {exc}",
                )
            )

    if not opf_paths:
        opf_paths = [n for n in sorted(zip_names) if n.lower().endswith(".opf")]

    for opf_path in opf_paths:
        if opf_path not in zip_names:
            continue
        opf_dir = posixpath.dirname(opf_path)
        try:
            opf_root = etree.fromstring(zf.read(opf_path), parser=_strict_xml_parser())
        except etree.XMLSyntaxError as exc:
            issues.append(
                ValidationIssue(
                    code="XML_PARSE_ERROR",
                    severity="error",
                    file_name=opf_path,
                    message=f"OPF package is not well-formed XML: {exc}",
                )
            )
            continue
        for el in opf_root.iter():
            if _local_name(el.tag) != "item":
                continue
            href = el.get("href")
            media_type = (el.get("media-type") or "").lower()
            props = (el.get("properties") or "").lower().split()
            if not href:
                continue
            rel_href = posixpath.normpath(unquote(href).replace("\\", "/"))
            resolved = posixpath.normpath(posixpath.join(opf_dir, rel_href))
            if media_type == "application/xhtml+xml" or resolved.lower().endswith(_XHTML_EXTS):
                if resolved in zip_names and resolved not in manifest_xhtml:
                    manifest_xhtml.append(resolved)
                if resolved in zip_names and resolved not in opf_rel_by_doc:
                    opf_rel_by_doc[resolved] = rel_href
                if "nav" in props:
                    nav_paths.add(resolved)

    # Also include any .xhtml/.html/.htm in zip not listed in manifest
    for name in sorted(zip_names):
        if name.lower().endswith(_XHTML_EXTS) and name not in manifest_xhtml:
            manifest_xhtml.append(name)

    return manifest_xhtml, nav_paths, opf_rel_by_doc, issues


def _inspect_epub_zip(epub_path: Path) -> _ParsedBookInfo:
    issues: list[ValidationIssue] = []
    empty = _ParsedBookInfo(
        zip_names=set(),
        xhtml_paths=[],
        nav_paths=set(),
        opf_rel_by_doc={},
        roots={},
        ids_by_doc={},
        targets_by_doc={},
        links_by_doc={},
        sup_counts={},
        noteref_counts={},
        footnote_hrefs={},
        img_counts={},
        svg_counts={},
        issues=issues,
    )
    try:
        zf_ctx = zipfile.ZipFile(epub_path, "r")
    except (zipfile.BadZipFile, OSError) as exc:
        issues.append(
            ValidationIssue(
                code="EPUB_ZIP_ERROR",
                severity="error",
                file_name=str(epub_path),
                message=f"Cannot open EPUB archive: {exc}",
            )
        )
        return empty

    with zf_ctx as zf:
        empty.zip_names = set(zf.namelist())
        xhtml_paths, nav_paths, opf_rel_by_doc, meta_issues = _discover_xhtml_and_nav(zf)
        issues.extend(meta_issues)
        empty.xhtml_paths = xhtml_paths
        empty.nav_paths = nav_paths
        empty.opf_rel_by_doc = opf_rel_by_doc

        for doc_path in xhtml_paths:
            raw = zf.read(doc_path)
            root, doc_issues = validate_xhtml_bytes(raw, file_name=doc_path)
            issues.extend(doc_issues)
            if root is None:
                continue
            empty.roots[doc_path] = root
            if _is_nav_document(root):
                nav_paths.add(doc_path)

            doc_ids: set[str] = set()
            doc_targets: set[str] = set()
            doc_links: list[tuple[str, bool]] = []
            sup_count = 0
            noteref_count = 0
            fn_hrefs: set[str] = set()
            imgs: Counter = Counter()
            svg_count = 0

            for el in root.iter():
                if not isinstance(el.tag, str):
                    continue
                lname = _local_name(el.tag)
                id_val = el.get("id")
                xml_id_val = el.get(XML_ID_ATTR)
                if id_val:
                    doc_ids.add(id_val)
                    doc_targets.add(id_val)
                if xml_id_val:
                    doc_ids.add(xml_id_val)
                    doc_targets.add(xml_id_val)

                if lname == "sup":
                    sup_count += 1
                if _is_noteref_element(el):
                    noteref_count += 1
                if lname == "img":
                    imgs[el.get("src") or ""] += 1
                if lname == "svg":
                    svg_count += 1

                if lname == "a":
                    name_val = el.get("name")
                    if name_val:
                        doc_targets.add(name_val)
                if lname in ("a", "area"):
                    href = el.get("href")
                    if href is not None and href.strip():
                        is_fn = (
                            _is_noteref_element(el)
                            or _has_ancestor_tag(el, "sup")
                            or any(_local_name(c.tag) == "sup" for c in el.iter())
                        )
                        doc_links.append((href.strip(), is_fn))
                        if is_fn:
                            fn_hrefs.add(href.strip())

            empty.ids_by_doc[doc_path] = doc_ids
            empty.targets_by_doc[doc_path] = doc_targets
            empty.links_by_doc[doc_path] = doc_links
            empty.sup_counts[doc_path] = sup_count
            empty.noteref_counts[doc_path] = noteref_count
            empty.footnote_hrefs[doc_path] = fn_hrefs
            empty.img_counts[doc_path] = imgs
            empty.svg_counts[doc_path] = svg_count

    return empty


def _resolve_internal_link(doc_path: str, href: str) -> tuple[str | None, str]:
    """Return (resolved_zip_path, fragment) for internal links, or (None, '') for external."""
    parsed = urlsplit(href)
    if parsed.scheme or parsed.netloc:
        # 协议相对外链（如 //example.invalid/path）scheme 为空但 netloc 非空，同样是外链
        return None, ""
    path_part, fragment = urldefrag(href)
    fragment = unquote(fragment)
    if not path_part:
        return doc_path, fragment
    target_path = posixpath.normpath(
        posixpath.join(posixpath.dirname(doc_path), unquote(path_part))
    )
    return target_path, fragment


def _match_source_doc(
    src_path: str, src_info: _ParsedBookInfo, out_info: _ParsedBookInfo
) -> str | None:
    if src_path in out_info.roots:
        return src_path

    # 1) Prefer OPF-relative path matching (handles root-OPF text/ch1.xhtml ->
    # EPUB/text/ch1.xhtml as well as OEBPS/text/ch1.xhtml -> EPUB/text/ch1.xhtml).
    src_rel = src_info.opf_rel_by_doc.get(src_path)
    if src_rel is not None:
        for candidate in out_info.roots:
            if out_info.opf_rel_by_doc.get(candidate) == src_rel:
                return candidate

    # 2) Fallback: handle single top-level container folder added/removed/renamed
    # (e.g. text/ch1.xhtml <-> EPUB/text/ch1.xhtml or OEBPS/c1.xhtml <-> EPUB/c1.xhtml).
    parts = src_path.split("/", 1)
    suffix = parts[1] if len(parts) == 2 else src_path
    for candidate in out_info.roots:
        cparts = candidate.split("/", 1)
        csuffix = cparts[1] if len(cparts) == 2 else candidate
        if csuffix == src_path or suffix == candidate or csuffix == suffix:
            return candidate
    return None


def validate_epub(
    epub_path: str | Path,
    *,
    source_epub_path: str | Path | None = None,
    single_translate: bool = False,
    translation_style: str = "",
    keep_only_docs: set[str] | None = None,
) -> EpubValidationReport:
    """Validate structural integrity of a generated EPUB file.

    Parameters
    ----------
    epub_path:
        Path to the generated EPUB file to inspect.
    source_epub_path:
        Optional path to the original source EPUB; when given, additionally
        verifies original text completeness, footnote reference conservation,
        media preservation, and referenced anchor conservation.
    single_translate:
        When True, original text is expected to have been replaced by
        translations so bilingual source-text / media equality checks are
        skipped while XML, unique ID, link, and anchor checks still run.
    translation_style:
        Legacy ``--translation_style`` marker string, if used, so inserted
        translation paragraphs can be excluded when checking source text.
    keep_only_docs:
        OPF-relative document names intentionally kept by a cropped trial run
        (``--only_filelist``); source documents outside this set skip the
        MISSING_DOCUMENT and whole-book comparison checks. The output's own
        internal-link checks still cover every remaining document. ``None``
        (default) compares the whole source book as before.
    """
    epub_path = Path(epub_path)
    out_info = _inspect_epub_zip(epub_path)
    issues = list(out_info.issues)

    total_ids = sum(len(ids) for ids in out_info.ids_by_doc.values())
    total_internal_links = 0
    footnote_refs_checked = 0

    # 1) Check every internal link target (same-document #id and cross-file path#id)
    for doc_path, links in out_info.links_by_doc.items():
        for href, is_fn in links:
            target_path, fragment = _resolve_internal_link(doc_path, href)
            if target_path is None:
                continue
            total_internal_links += 1
            if is_fn:
                footnote_refs_checked += 1

            code = "BROKEN_FOOTNOTE_LINK" if is_fn else "BROKEN_INTERNAL_LINK"
            if target_path not in out_info.zip_names:
                issues.append(
                    ValidationIssue(
                        code=code,
                        severity="error",
                        file_name=doc_path,
                        message=f"Link href={href!r} targets missing file {target_path!r}",
                    )
                )
            elif fragment:
                if target_path in out_info.targets_by_doc:
                    if fragment not in out_info.targets_by_doc[target_path]:
                        issues.append(
                            ValidationIssue(
                                code=code,
                                severity="error",
                                file_name=doc_path,
                                message=(
                                    f"Link href={href!r} targets missing anchor "
                                    f"#{fragment} in {target_path}"
                                ),
                            )
                        )

    # 2) Comparative checks against the source EPUB
    if source_epub_path is not None:
        src_info = _inspect_epub_zip(Path(source_epub_path))

        # Collect all internal anchor targets referenced in the source book
        src_referenced_anchors: dict[str, set[str]] = {}
        for src_doc, links in src_info.links_by_doc.items():
            for href, _is_fn in links:
                target_path, fragment = _resolve_internal_link(src_doc, href)
                if target_path is not None and fragment:
                    if fragment in src_info.targets_by_doc.get(target_path, set()):
                        src_referenced_anchors.setdefault(target_path, set()).add(
                            fragment
                        )

        for src_doc, src_root in src_info.roots.items():
            if src_doc in src_info.nav_paths:
                continue
            if keep_only_docs is not None:
                src_rel = src_info.opf_rel_by_doc.get(src_doc)
                if src_rel not in keep_only_docs:
                    continue
            out_doc = _match_source_doc(src_doc, src_info, out_info)
            if out_doc is None:
                issues.append(
                    ValidationIssue(
                        code="MISSING_DOCUMENT",
                        severity="error",
                        file_name=src_doc,
                        message="Source XHTML document is missing from output EPUB",
                    )
                )
                continue

            out_root = out_info.roots[out_doc]
            out_targets = out_info.targets_by_doc.get(out_doc, set())

            # Referenced anchors must survive even in single_translate mode
            for frag in sorted(src_referenced_anchors.get(src_doc, set())):
                if frag not in out_targets:
                    issues.append(
                        ValidationIssue(
                            code="MISSING_ANCHOR_TARGET",
                            severity="error",
                            file_name=out_doc,
                            message=f"Referenced anchor #{frag} from source disappeared in output",
                        )
                    )

            if single_translate:
                continue

            # All original IDs must remain present in bilingual output
            missing_ids = sorted(
                src_info.ids_by_doc.get(src_doc, set())
                - out_info.ids_by_doc.get(out_doc, set())
            )
            for mid in missing_ids:
                issues.append(
                    ValidationIssue(
                        code="MISSING_ANCHOR_TARGET",
                        severity="error",
                        file_name=out_doc,
                        message=f"Source id={mid!r} disappeared in bilingual output",
                    )
                )

            # Footnote references conservation
            src_sups = src_info.sup_counts.get(src_doc, 0)
            out_sups = out_info.sup_counts.get(out_doc, 0)
            if out_sups < src_sups:
                issues.append(
                    ValidationIssue(
                        code="MISSING_FOOTNOTE_REF",
                        severity="error",
                        file_name=out_doc,
                        message=f"<sup> count dropped from {src_sups} to {out_sups}",
                    )
                )
            src_nr = src_info.noteref_counts.get(src_doc, 0)
            out_nr = out_info.noteref_counts.get(out_doc, 0)
            if out_nr < src_nr:
                issues.append(
                    ValidationIssue(
                        code="MISSING_FOOTNOTE_REF",
                        severity="error",
                        file_name=out_doc,
                        message=f"noteref count dropped from {src_nr} to {out_nr}",
                    )
                )
            missing_fn_hrefs = sorted(
                src_info.footnote_hrefs.get(src_doc, set())
                - out_info.footnote_hrefs.get(out_doc, set())
            )
            for mhref in missing_fn_hrefs:
                issues.append(
                    ValidationIssue(
                        code="MISSING_FOOTNOTE_REF",
                        severity="error",
                        file_name=out_doc,
                        message=f"Footnote link href={mhref!r} disappeared in output",
                    )
                )

            # Media conservation (<img> and <svg>)
            src_imgs = src_info.img_counts.get(src_doc, Counter())
            out_imgs = out_info.img_counts.get(out_doc, Counter())
            for img_src, count in src_imgs.items():
                if out_imgs.get(img_src, 0) < count:
                    issues.append(
                        ValidationIssue(
                            code="MISSING_MEDIA",
                            severity="error",
                            file_name=out_doc,
                            message=(
                                f"<img src={img_src!r}> count dropped from "
                                f"{count} to {out_imgs.get(img_src, 0)}"
                            ),
                        )
                    )
            src_svgs = src_info.svg_counts.get(src_doc, 0)
            out_svgs = out_info.svg_counts.get(out_doc, 0)
            if out_svgs < src_svgs:
                issues.append(
                    ValidationIssue(
                        code="MISSING_MEDIA",
                        severity="error",
                        file_name=out_doc,
                        message=f"<svg> count dropped from {src_svgs} to {out_svgs}",
                    )
                )

            # Source text completeness (character-level & spacing fidelity)
            src_chunks = extract_source_chunks(src_root)
            out_chunks = extract_source_chunks(
                out_root, translation_style=translation_style
            )
            src_compact = compact_text("".join(src_chunks))
            out_compact = compact_text("".join(out_chunks))
            if src_compact != out_compact:
                issues.append(
                    ValidationIssue(
                        code="SOURCE_TEXT_MISMATCH",
                        severity="error",
                        file_name=out_doc,
                        message=(
                            f"Source text characters changed "
                            f"(source_len={len(src_compact)}, "
                            f"output_len={len(out_compact)})"
                        ),
                    )
                )
            elif not _chunks_spacing_compatible(src_chunks, out_chunks):
                issues.append(
                    ValidationIssue(
                        code="SOURCE_TEXT_WHITESPACE_MISMATCH",
                        severity="error",
                        file_name=out_doc,
                        message="Source text spacing altered after splitting",
                    )
                )

    ok = not any(i.severity == "error" for i in issues)
    return EpubValidationReport(
        epub_path=str(epub_path),
        ok=ok,
        documents_checked=len(out_info.xhtml_paths),
        total_ids=total_ids,
        total_internal_links=total_internal_links,
        footnote_refs_checked=footnote_refs_checked,
        issues=issues,
    )
