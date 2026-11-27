"""PDF structure analysis: open/encrypt check, metadata, per-page classification.

This is the first stage of the pipeline (DESIGN.md section 7.1).  Everything
here is **read-only** — no block is ever modified or deleted; classification
only produces :class:`models.PageInfo` values.

PyMuPDF compatibility (measured on the pinned version, see module docstring of
``_load_fitz``): the import prefers ``pymupdf`` (the official name since
1.24 / all 2.x wheels) and falls back to the legacy ``fitz`` alias.  On 2.x
``import fitz`` still works but is a deprecation shim that emits a
``FutureWarning`` and returns a *different* module object, so ``fitz is
pymupdf`` is **False** there — never rely on object identity.

The import happens at module level inside a ``try`` (allowed by CONTRACT 通用
规则 #2) so that a missing dependency only raises when a function is actually
called, and the message points at ``requirements-pdf.txt``.
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
from pathlib import Path
from typing import Any, Optional, Union

try:
    from . import models
except ImportError:  # 直接以脚本方式运行（python document_processing/analyzer.py）
    import models  # type: ignore[no-redef]

PathLike = Union[str, "os.PathLike[str]"]

_INSTALL_HINT = "pip install -r requirements-pdf.txt"

# ---------------------------------------------------------------------------
# 惰性 + 双名兼容导入（pymupdf 优先，退回 1.x 的 fitz）
# ---------------------------------------------------------------------------

fitz: Any = None
_FITZ_IMPORT_ERROR: Optional[BaseException] = None

try:  # pragma: no cover - 取决于安装
    import pymupdf as fitz  # type: ignore[no-redef]
except ImportError:
    try:
        import fitz  # type: ignore[no-redef]
    except ImportError as _exc:
        fitz = None
        _FITZ_IMPORT_ERROR = _exc


def _require_fitz() -> Any:
    """Return the pymupdf module or raise a copy-pasteable install hint."""
    if fitz is None:
        raise RuntimeError(
            f"缺少 PyMuPDF（pymupdf），无法解析 PDF，请执行: {_INSTALL_HINT}"
            + (f"（原始错误: {_FITZ_IMPORT_ERROR}）" if _FITZ_IMPORT_ERROR else "")
        )
    return fitz


def pymupdf_available() -> bool:
    """True when PyMuPDF can be imported (capability probe for /api/doc/info)."""
    return fitz is not None


def pymupdf_version() -> Optional[str]:
    """Binding version string, e.g. ``'2.1'``; None when pymupdf is absent."""
    if fitz is None:
        return None
    return getattr(fitz, "VersionBind", None) or getattr(fitz, "__version__", None)


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class EncryptedPdfError(RuntimeError):
    """Raised for password-protected PDFs.

    We deliberately do **not** try to decrypt (DESIGN 7.1: 「不做破解」); the
    message tells the user how to proceed.
    """


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

_WS_RE = re.compile(r"\s")


def _as_path(pdf_path: PathLike) -> Path:
    p = Path(str(pdf_path)).expanduser()
    return p if p.is_absolute() else (Path.cwd() / p)


def printable_chars(text: str) -> int:
    """Printable character count of a text layer (DESIGN 7.1).

    All whitespace (including U+3000 IDEOGRAPHIC SPACE, which CJK PDFs use for
    paragraph indents) is removed first, so **every CJK glyph counts as 1** —
    the same counting basis as ``models.cjk_ratio``.
    """
    return len(_WS_RE.sub("", text or ""))


def _needs_pass(doc: Any) -> bool:
    """``Document.needs_pass`` is an int flag on both 1.x and 2.x.

    ``is_encrypted`` was a *method* on 1.x and is a *property* on 2.x, so it is
    only used as a secondary signal, guarded by callability.
    """
    try:
        if getattr(doc, "needs_pass", 0):
            return True
    except Exception:  # pragma: no cover - 极端版本差异
        pass
    enc = getattr(doc, "is_encrypted", False)
    if callable(enc):  # PyMuPDF 1.x
        try:
            return bool(enc())
        except Exception:  # pragma: no cover
            return False
    return bool(enc)


#: PyMuPDF 2.x 的 ``Document.language`` 在缺少 ``/Lang`` 时返回哨兵字符串 ``'none'``
#: （不是 None），必须过滤掉，否则会把「未设置语言」当成一门语言。
_LANG_SENTINELS = {"none", "auto", "null", "undefined"}


def _doc_language(doc: Any) -> Optional[str]:
    """Catalog ``/Lang``.  ``Document.language`` is a property on 2.x but was a
    method on 1.x — handle both shapes."""
    lang = getattr(doc, "language", None)
    if callable(lang):  # PyMuPDF 1.x
        try:
            lang = lang()
        except Exception:
            lang = None
    if not _meaningful_language(lang):
        lang = None
        try:
            kind, value = doc.xref_get_key(doc.pdf_catalog(), "Lang")
            if kind == "string" and _meaningful_language(value):
                lang = value.strip("<>()/")
        except Exception:
            lang = None
    return str(lang).strip() if lang else None


def _meaningful_language(value: Any) -> bool:
    """False for None/empty and for PyMuPDF's 'none' sentinel."""
    if not value:
        return False
    text = str(value).strip().strip("<>()/").lower()
    return bool(text) and text not in _LANG_SENTINELS


# BCP47-ish /Lang values → our short lang_hint codes (models.guess_lang shape)
_LANG_MAP = (
    ("zh-hant", "zh-tw"), ("zh-tw", "zh-tw"), ("zh-hk", "zh-tw"), ("zh-mo", "zh-tw"),
    ("zh-cn", "zh"), ("zh-hans", "zh"), ("zh", "zh"),
    ("ja", "ja"), ("ko", "ko"), ("en", "en"),
)


def normalize_language(tag: Optional[str]) -> Optional[str]:
    """'zh-CN' / 'zh-Hans' / 'en-US' → 'zh' / 'zh-tw' / 'en' (None passthrough)."""
    if not tag or not _meaningful_language(tag):
        return None
    low = str(tag).strip().lower().replace("_", "-")
    for prefix, code in _LANG_MAP:
        if low == prefix or low.startswith(prefix + "-"):
            return code
    return low.split("-")[0] or None


# ---------------------------------------------------------------------------
# Opening
# ---------------------------------------------------------------------------


def open_pdf(pdf_path: PathLike) -> Any:
    """Open a PDF for reading; refuse encrypted files.

    Caller owns the returned ``Document`` and should ``close()`` it.  Use the
    :func:`document` context manager for anything that can raise.
    """
    fz = _require_fitz()
    path = _as_path(pdf_path)
    if not path.is_file():
        raise FileNotFoundError(f"PDF 文件不存在：{path}")
    try:
        doc = fz.open(str(path))
    except Exception as exc:  # pymupdf raises FileError/ValueError on garbage
        raise RuntimeError(f"无法打开 PDF：{path}（{exc}）；请执行: {_INSTALL_HINT}") from exc
    if doc is None:
        raise RuntimeError(f"无法打开 PDF：{path}")
    if _needs_pass(doc):
        doc.close()
        raise EncryptedPdfError(
            f"PDF 已加密，无法读取：{path}。本工具不支持解密，请先移除密码保护"
            "（例如用「打印为 PDF」或 qpdf --decrypt）后再转换。"
        )
    return doc


class document:  # noqa: N801 - 小写名更贴近 with 语句的阅读习惯
    """``with document(path) as doc: ...`` — always closes, even on error."""

    def __init__(self, pdf_path: PathLike) -> None:
        self.pdf_path = pdf_path
        self.doc: Any = None

    def __enter__(self) -> Any:
        self.doc = open_pdf(self.pdf_path)
        return self.doc

    def __exit__(self, *exc_info: Any) -> bool:
        if self.doc is not None:
            try:
                self.doc.close()
            except Exception:
                pass
        return False


# ---------------------------------------------------------------------------
# Metadata / page count
# ---------------------------------------------------------------------------


def count_pages(pdf_path: PathLike) -> int:
    """Number of pages (0-based indexing; encrypted PDFs raise)."""
    with document(pdf_path) as doc:
        return int(doc.page_count)


def get_metadata(pdf_path: PathLike, *, lang_sample_pages: int = 5) -> models.DocumentMeta:
    """Title/author/producer/bookmarks + a best-effort language guess.

    ``doc.metadata`` is ``None`` for some encrypted/damaged files, so every
    access is guarded.  Bookmarks are converted to **0-based** pages because
    ``DocumentMeta.bookmarks`` is ``(level, title, page0)`` while PDF outlines
    carry 1-based page numbers.
    """
    with document(pdf_path) as doc:
        raw: dict = doc.metadata or {}
        try:
            toc = doc.get_toc(simple=True) or []
        except Exception:
            toc = []
        bookmarks = [
            (int(level), str(title), max(0, int(page) - 1))
            for level, title, page in toc
            if str(title).strip()
        ]
        language = normalize_language(_doc_language(doc))
        if not language:
            language = _sample_language(doc, lang_sample_pages)

        return models.DocumentMeta(
            title=(str(raw["title"]).strip() or None) if raw.get("title") else None,
            author=(str(raw["author"]).strip() or None) if raw.get("author") else None,
            page_count=int(doc.page_count),
            is_encrypted=False,  # open_pdf 已挡下加密文件，能走到这里必定未加密
            has_bookmarks=bool(bookmarks),
            toc_entries=len(bookmarks),
            bookmarks=bookmarks,
            producer=(str(raw["producer"]).strip() or None) if raw.get("producer") else None,
            creation_date=(str(raw["creationDate"]).strip() or None)
            if raw.get("creationDate") else None,
            language=language,
        )


def _sample_language(doc: Any, pages: int) -> Optional[str]:
    """Fallback: run ``models.guess_lang`` over the first *pages* text layers."""
    texts: list[str] = []
    total = min(int(doc.page_count), max(1, int(pages)))
    for i in range(total):
        try:
            texts.append(doc[i].get_text("text") or "")
        except Exception:
            continue
    return models.guess_lang("\n".join(texts))


# ---------------------------------------------------------------------------
# Page classification (DESIGN §7.1)
# ---------------------------------------------------------------------------


def _page_measures(doc: Any, page_number: int) -> tuple[int, bool, float, float]:
    """(printable char count, has_images, width, height) for one page."""
    page = doc[page_number]
    try:
        text = page.get_text("text") or ""
    except Exception as exc:  # 损坏页：视为无文字层，交由调用方归类
        models.emit_log(f"第 {page_number + 1} 页文字层读取失败：{exc}", level="warn")
        text = ""
    has_images = _page_has_images(page)
    rect = page.rect
    return printable_chars(text), has_images, float(rect.width), float(rect.height)


def _page_has_images(page: Any) -> bool:
    """Image presence check, with two independent APIs as belt-and-braces.

    ``get_images`` reads page resources (cheap); ``get_image_info`` also sees
    images drawn via form XObjects that are not listed in ``/XObject``.
    """
    try:
        if page.get_images(full=True):
            return True
    except Exception:
        pass
    try:
        if page.get_image_info():
            return True
    except Exception:
        pass
    return False


def _kind_for(chars: int, has_images: bool, sample_chars: int) -> str:
    """One of ``models.PAGE_KINDS`` for a page's measurements.

    DESIGN 7.1 spells out four cases; a page with **few printable chars and no
    image** (title page, colophon, a short chapter end) is left undefined.  We
    classify it as ``text``: it has a real text layer, so nothing needs OCR —
    calling it ``empty`` would lose its content and ``mixed`` would imply an
    image region to recognize (CONTRACT's ``mixed`` rule requires 有图像).
    """
    if chars <= 0:
        return "scanned" if has_images else "empty"
    if chars >= sample_chars:
        return "text"
    if has_images:
        return "mixed"
    return "text"


def classify_pages(
    pdf_path: PathLike,
    sample_chars: int = 60,
    *,
    fast_scan_limit: int = 200,
) -> list[models.PageInfo]:
    """Classify every page of the PDF (0-based, one PageInfo per page).

    Rules (DESIGN 7.1) use the whitespace-stripped character count, CJK glyphs
    counting 1 each::

        chars >= sample_chars                     -> "text"
        chars == 0 and page has images            -> "scanned"
        chars == 0 and no images                  -> "empty"
        0 < chars < sample_chars and has images   -> "mixed"
        0 < chars < sample_chars and no images    -> "text"   (see _kind_for)

    Large documents: when ``page_count > fast_scan_limit`` a first pass samples
    ``fast_scan_limit // 10`` evenly spaced pages, logs the estimated document
    kind, and only then walks every page — sampled pages are **cached**, so the
    full pass never measures the same page twice.
    """
    sample_chars = max(0, int(sample_chars))
    fast_scan_limit = max(1, int(fast_scan_limit))
    with document(pdf_path) as doc:
        total = int(doc.page_count)
        if total <= 0:
            return []

        measured: dict[int, tuple[int, bool, float, float]] = {}
        if total > fast_scan_limit:
            probe = max(1, min(fast_scan_limit // 10, total))
            step = max(1, total // probe)
            picks = sorted({min(total - 1, i * step) for i in range(probe)})
            for pn in picks:
                try:
                    measured[pn] = _page_measures(doc, pn)
                except Exception as exc:
                    models.emit_log(f"抽样页 {pn + 1} 读取失败：{exc}", level="warn")
            preview = [
                models.PageInfo(
                    page_number=pn,
                    page_kind=_kind_for(measured[pn][0], measured[pn][1], sample_chars),
                    char_count=measured[pn][0],
                    has_images=measured[pn][1],
                    width=measured[pn][2],
                    height=measured[pn][3],
                )
                for pn in sorted(measured)
            ]
            models.emit_log(
                f"大文档：共 {total} 页，已抽样 {len(preview)} 页估算文档类型="
                f"{classify_document(preview)}，继续全量分类",
                level="info",
            )

        pages: list[models.PageInfo] = []
        for pn in range(total):
            if pn not in measured:
                try:
                    measured[pn] = _page_measures(doc, pn)
                except Exception as exc:
                    models.emit_log(f"第 {pn + 1} 页分析失败：{exc}", level="warn")
                    measured[pn] = (0, False, 0.0, 0.0)
            chars, has_images, width, height = measured[pn]
            pages.append(
                models.PageInfo(
                    page_number=pn,
                    page_kind=_kind_for(chars, has_images, sample_chars),
                    char_count=int(chars),
                    has_images=bool(has_images),
                    width=float(width),
                    height=float(height),
                )
            )
        return pages


def classify_document(pages: list[models.PageInfo]) -> str:
    """Whole-document kind (``models.DOC_KINDS``) from per-page kinds.

    ``mixed`` means the document contains **both** text-layer pages and pages
    that need OCR; ``empty`` means nothing readable anywhere.
    """
    if not pages:
        return "empty"
    kinds = {p.page_kind for p in pages}
    has_text = bool({"text", "mixed"} & kinds)
    has_scanned = bool({"scanned", "mixed"} & kinds)
    if has_text and has_scanned:
        return "mixed"
    if has_scanned:
        return "scanned"
    if has_text:
        return "text"
    return "empty"


# ---------------------------------------------------------------------------
# Rendering (page previews + local OCR clips)
# ---------------------------------------------------------------------------


def _render_png(
    pdf_path: PathLike, page_no: int, dpi: int, out_path: PathLike,
    clip: Optional[tuple[float, float, float, float]],
) -> Path:
    fz = _require_fitz()
    out = Path(str(out_path)).expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)  # mkdir -p，渲染前保证目录存在
    page_no = int(page_no)
    dpi = max(10, int(dpi))
    with document(pdf_path) as doc:
        total = int(doc.page_count)
        if not 0 <= page_no < total:
            raise IndexError(f"页码越界：{page_no}（文档共 {total} 页，页码从 0 开始）")
        page = doc[page_no]
        matrix = fz.Matrix(dpi / 72.0, dpi / 72.0)  # PDF 基准 72dpi
        kwargs: dict[str, Any] = {"matrix": matrix, "alpha": False}
        if clip is not None:
            x0, y0, x1, y1 = (float(v) for v in clip)
            rect = fz.Rect(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
            # 夹紧到页面范围，避免空 clip 导致空 pixmap
            rect.intersect(page.rect)
            if rect.is_empty or rect.get_area() <= 0:
                raise ValueError(f"clip 区域与页面无交集：{clip}")
            kwargs["clip"] = rect
        pix = page.get_pixmap(**kwargs)
        # 显式取 PNG 字节：与文件扩展名无关，永远是 PNG（.tobytes("png") 头=\x89PNG）
        out.write_bytes(pix.tobytes("png"))
    return out


def render_page_png(pdf_path: PathLike, page_no: int, dpi: int, out_path: PathLike) -> Path:
    """Render one whole page to a PNG file, creating parent dirs. Returns path."""
    return _render_png(pdf_path, page_no, dpi, out_path, None)


def page_clip_png(
    pdf_path: PathLike,
    page_no: int,
    clip: tuple[float, float, float, float],
    dpi: int,
    out_path: PathLike,
) -> Path:
    """Render a page *sub-rectangle* (PDF coordinates) to PNG.

    Used by the OCR layer for mixed pages: only textless image regions get
    clipped and recognized (DESIGN 7.2).
    """
    return _render_png(pdf_path, page_no, dpi, out_path, clip)


# ---------------------------------------------------------------------------
# Fingerprint
# ---------------------------------------------------------------------------


def pdf_sha256(pdf_path: PathLike) -> str:
    """Hex SHA-256 of the file bytes (chunked, so a 500MB upload is fine).

    Feeds ``documents.source_sha256`` and the OCR cache key: renaming a
    different PDF to the same name cannot reuse stale recognition results.
    """
    path = _as_path(pdf_path)
    if not path.is_file():
        raise FileNotFoundError(f"PDF 文件不存在：{path}")
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ---------------------------------------------------------------------------
# Self-test entry (run: python document_processing/analyzer.py)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    _here = Path(__file__).resolve().parent.parent
    _pdf = os.environ.get("MOL_SELFTEST_PDF") or str(_here / "tests" / "fixtures" / "sample_text.pdf")
    say = lambda s: print(s, file=sys.stderr)  # noqa: E731 - 自测输出走 stderr

    say(f"# analyzer.py self-test — pymupdf={pymupdf_version()!r} available={pymupdf_available()}")
    say(f"# fixture: {_pdf}")
    if not Path(_pdf).is_file():
        say("# 夹具缺失，跳过")
        raise SystemExit(0)

    say(f"# sha256      = {pdf_sha256(_pdf)[:16]}…")
    say(f"# count_pages = {count_pages(_pdf)}")
    meta = get_metadata(_pdf)
    say(f"# title={meta.title!r} author={meta.author!r} lang={meta.language!r}")
    say(f"# producer={meta.producer!r} created={meta.creation_date!r} "
        f"bookmarks={meta.toc_entries} {meta.bookmarks[:2]}")
    pages = classify_pages(_pdf, sample_chars=60)
    for p in pages:
        say(f"#   page {p.page_number}: kind={p.page_kind:<8} chars={p.char_count:<5} "
            f"img={p.has_images!s:<5} {p.width:.1f}x{p.height:.1f}")
    say(f"# classify_document = {classify_document(pages)}")

    import tempfile

    with tempfile.TemporaryDirectory() as td:
        png = render_page_png(_pdf, 0, 150, Path(td) / "nested" / "page_0000.png")
        say(f"# render_page_png -> {png.name} {png.stat().st_size} bytes "
            f"head={png.read_bytes()[:4]!r}")
        c = page_clip_png(_pdf, 1, (20, 20, 200, 120), 150, Path(td) / "clip.png")
        say(f"# page_clip_png   -> {c.stat().st_size} bytes")
    models.emit_log("analyzer.py 自测完成", level="info")  # stdout 只允许协议 JSON 行
