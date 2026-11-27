"""PyMuPDF-native OCR (``page.get_textpage_ocr``) — the third engine option.

Measured facts (pymupdf 2.1, this machine):

* ``Page.get_textpage_ocr(full=True, language="chi_sim+eng", dpi=150)`` is
  **compiled with Tesseract support** — the bundled tesseract library runs.
  ``hasattr(page, "get_textpage_ocr")`` alone proves nothing: without usable
  tessdata the call raises (``FzErrorLibrary: Tesseract language
  initialisation failed``) while *still* writing tesseract's own complaints
  to fd-level stderr.  So availability is probed by an actual tiny in-memory
  call, cached per (language, tessdata) at module level.
* The call also accepts an explicit ``tessdata=`` directory parameter — we
  prefer that over mutating ``os.environ`` (TESSDATA_PREFIX is only read,
  never set, by this module).
* Block bboxes from ``page.get_text("dict", textpage=tp)`` are already in
  **PDF points** (verified against ``page.rect``), unlike rapidocr's pixel
  coordinates — no rescaling here, only the shared (y0, x0) sorting/id pass.
* No per-block confidence is exposed by this API → ``confidence=None``.

Tessdata discovery (hard requirement #12 — zero absolute-path defaults):
env ``TESSDATA_PREFIX`` → directories derived from the *discovered* tesseract
binary (``<bin>/../share/tessdata`` etc., the conda layout) → ``sys.prefix``
sibling.  Language strings pass through as-is (``chi_sim+eng``).

This module never touches the database and never imports a network library.
"""

from __future__ import annotations

import contextlib
import logging
import os
import sys
import threading
from pathlib import Path
from typing import Any, Optional, Union

try:
    from . import analyzer, models, ocr_engine
except ImportError:  # 直接以脚本方式运行（python document_processing/ocr_pymupdf.py）
    import analyzer  # type: ignore[no-redef]
    import models  # type: ignore[no-redef]
    import ocr_engine  # type: ignore[no-redef]

PathLike = Union[str, "os.PathLike[str]"]
Rect = tuple[float, float, float, float]

logger = logging.getLogger("document_processing.ocr_pymupdf")

_INSTALL_HINT = "pip install -r requirements-pdf.txt"

# 探测结果缓存：(language, tessdata|"" ) → bool。detect_engines 会被反复调用，
# 真跑一次 get_textpage_ocr 是唯一可靠的可用性判据。
_PROBE_CACHE: dict[tuple[str, str], bool] = {}
_PROBE_LOCK = threading.Lock()

_UNUSABLE_MSG = (
    "当前 PyMuPDF 无法执行 OCR（未编译 Tesseract 支持，或缺少可用的 tessdata）。"
    f"请安装 tessdata（或设置 TESSDATA_PREFIX / MOL_TESSERACT_CMD 指向包含"
    f" *.traineddata 的目录），或改用 --ocr rapidocr / --ocr tesseract；"
    f"缺依赖时执行: {_INSTALL_HINT}"
)


# ---------------------------------------------------------------------------
# tessdata 发现（env → 由 tesseract 二进制位置推导 → sys.prefix；绝无硬编码）
# ---------------------------------------------------------------------------

def _has_traineddata(directory: Any) -> Optional[str]:
    """Return the directory path when it holds ``*.traineddata`` (possibly
    one extra ``tessdata`` hop down, since distros point TESSDATA_PREFIX at
    either level)."""
    try:
        d = Path(str(directory)).expanduser()
        if not d.is_dir():
            return None
        if next(d.glob("*.traineddata"), None) is not None:
            return str(d)
        inner = d / "tessdata"
        if inner.is_dir() and next(inner.glob("*.traineddata"), None) is not None:
            return str(inner)
    except OSError:
        return None
    return None


def _tessdata_candidates(exe: Optional[str]) -> list[Path]:
    out: list[Path] = []
    if exe:
        try:
            bindir = Path(str(exe)).resolve().parent
        except OSError:
            bindir = None
        if bindir is not None:
            prefix = bindir.parent
            out += [prefix / "share" / "tessdata",
                    prefix / "tessdata",
                    prefix / "local" / "share" / "tessdata"]
            try:  # <prefix>/share/tesseract-ocr/<ver>/tessdata（Debian 布局）
                out += sorted((prefix / "share" / "tesseract-ocr").glob("*/tessdata"))
            except OSError:
                pass
    out += [Path(sys.prefix) / "share" / "tessdata",
            Path(sys.prefix) / "Library" / "share" / "tessdata"]  # Windows conda
    return out


def find_tessdata(tesseract_cmd: Optional[str] = None) -> Optional[str]:
    """Best-effort tessdata directory for the bundled fitz tesseract.

    ``None`` means "let tesseract use its own default" — the subsequent
    failure (if any) is what the availability probe measures.
    """
    env = os.environ.get("TESSDATA_PREFIX")
    if env:
        hit = _has_traineddata(env)
        if hit:
            return hit
    exe = ocr_engine.find_tesseract(tesseract_cmd)
    for cand in _tessdata_candidates(exe):
        hit = _has_traineddata(cand)
        if hit:
            return hit
    return None


# ---------------------------------------------------------------------------
# 可用性探测
# ---------------------------------------------------------------------------

@contextlib.contextmanager
def _silence_fd_stderr() -> Any:
    """Redirect OS-level fd 2 to ``os.devnull`` for the block's duration.

    Only used around the one-shot capability probe.  Fail-soft: if the
    descriptor dance is impossible (closed stderr etc.) we just yield
    normally rather than losing the probe.
    """
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
    except OSError:
        yield
        return
    saved = -1
    try:
        try:
            sys.stderr.flush()
            saved = os.dup(2)
            os.dup2(devnull, 2)
        except OSError:  # pragma: no cover - fd 2 已关闭等极端环境：不静音也要探测
            pass
        yield
    finally:
        # 注意：except 里绝不 yield——body 抛出的异常会传播到上面的 yield 行，
        # 再 yield 会让 contextmanager 报 "generator didn't stop after throw"。
        try:
            if saved >= 0:
                os.dup2(saved, 2)
        except OSError:
            pass
        for fd in (saved, devnull):
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass

def pymupdf_ocr_available(tesseract_cmd: Optional[str] = None,
                          language: str = "eng") -> bool:
    """True when ``get_textpage_ocr`` actually runs right now.

    Probing = build a throwaway one-page PDF in memory and OCR it.  ``hasattr``
    is not enough (the method exists even when tesseract support is broken);
    we catch **any** exception and report False — this function must never
    raise, ``detect_engines`` depends on that.  Results are cached per
    (language, tessdata); call :func:`reset_probe_cache` after changing the
    environment mid-process.
    """
    fitz = getattr(analyzer, "fitz", None)
    if fitz is None:
        return False
    tessdata = find_tessdata(tesseract_cmd)
    key = (str(language or "eng"), tessdata or "")
    with _PROBE_LOCK:
        if key in _PROBE_CACHE:
            return _PROBE_CACHE[key]
    ok = False
    try:
        doc = fitz.open()
        try:
            page = doc.new_page(width=120, height=60)
            kwargs: dict[str, Any] = {"full": True, "language": key[0], "dpi": 100}
            if tessdata:
                kwargs["tessdata"] = tessdata
            # tessdata 缺失时 tesseract 的 C 库会往 fd 2 直写 3 行报错
            # （Python 层的 redirect_stderr 拦不住）。探测是纯读能力，不该
            # 把垃圾喷进 DocumentJobManager 的合并日志流——只在探测这一小段
            # 里把 fd 2 接到 devnull，try/finally 保证必然还原。
            with _silence_fd_stderr():
                page.get_textpage_ocr(**kwargs)
            ok = True
        finally:
            try:
                doc.close()
            except Exception:
                pass
    except Exception as exc:
        # tessdata 缺失时 bundled tesseract 会往 stderr 打几行自己的错误；
        # 这里是探测，不是识别，吞掉异常按不可用处理即可。
        logger.debug("PyMuPDF OCR 探测失败（按不可用处理）: %s", exc)
        ok = False
    with _PROBE_LOCK:
        _PROBE_CACHE[key] = ok
    return ok


def reset_probe_cache() -> None:
    """Forget cached availability verdicts (tests / env changes)."""
    with _PROBE_LOCK:
        _PROBE_CACHE.clear()


# ---------------------------------------------------------------------------
# 识别
# ---------------------------------------------------------------------------

def _dict_rows(page_dict: dict) -> list[tuple[str, Optional[Rect], None]]:
    """(text, bbox_page_pt, confidence) rows from ``get_text("dict")``.

    fitz 的 OCR textpage 不暴露逐块置信度 → confidence 一律 None（pipeline 的
    ``ocr_done`` 事件对 None 置信度会跳过阈值判断，不误报 needs_review）。
    """
    rows: list[tuple[str, Optional[Rect], None]] = []
    for block in page_dict.get("blocks") or []:
        if int(block.get("type", 0) or 0) != 0:
            continue
        lines: list[str] = []
        for line in block.get("lines") or []:
            text = "".join(str(span.get("text") or "")
                           for span in (line.get("spans") or []))
            lines.append(text)
        joined = "\n".join(lines)
        if not joined.strip():
            continue
        raw_bbox = block.get("bbox")
        bbox: Optional[Rect] = None
        try:
            if raw_bbox is not None:
                vals = [float(v) for v in raw_bbox[:4]]
                bbox = (vals[0], vals[1], vals[2], vals[3])
        except (TypeError, ValueError, IndexError):
            bbox = None
        rows.append((joined, bbox, None))
    return rows


def _intersects(a: Optional[Rect], clip: Rect) -> bool:
    if a is None:
        return True          # 无几何信息的块不猜，保留它比丢内容安全
    return not (a[2] <= clip[0] or a[0] >= clip[2]
                or a[3] <= clip[1] or a[1] >= clip[3])


def ocr_page_via_pymupdf(pdf_path: PathLike, page_no: int, *, dpi: int = 200,
                         language: str = "chi_sim+eng",
                         clip: Optional[Rect] = None,
                         tesseract_cmd: Optional[str] = None) -> list[models.TextBlock]:
    """Recognize one page through ``fitz`` and return TextBlocks (PDF points).

    ``get_textpage_ocr`` has no clip parameter, so a clip request recognizes
    the whole page and keeps only blocks intersecting the rectangle — the
    coordinates are page-space either way, and mixed pages pay one fitz OCR
    instead of the pipeline's per-region loop.
    """
    fitz = getattr(analyzer, "fitz", None)
    if fitz is None:
        raise RuntimeError(f"缺少 PyMuPDF（pymupdf），请执行: {_INSTALL_HINT}")
    page_no = int(page_no)
    tessdata = find_tessdata(tesseract_cmd)
    with analyzer.document(pdf_path) as doc:
        total = int(doc.page_count)
        if not 0 <= page_no < total:
            raise IndexError(f"页码越界：{page_no}（文档共 {total} 页，页码从 0 开始）")
        page = doc[page_no]
        kwargs: dict[str, Any] = {"full": True, "language": str(language or "eng"),
                                  "dpi": max(10, int(dpi))}
        if tessdata:
            kwargs["tessdata"] = tessdata
        try:
            textpage = page.get_textpage_ocr(**kwargs)
        except (ImportError, RuntimeError, AttributeError):
            raise
        except Exception as exc:  # FzError* 等 mupdf 内部异常
            raise RuntimeError(f"{_UNUSABLE_MSG}（原始错误: {exc}）") from exc
        page_dict = page.get_text("dict", textpage=textpage)
    rows = _dict_rows(page_dict)
    if clip is not None:
        c = (min(float(clip[0]), float(clip[2])), min(float(clip[1]), float(clip[3])),
             max(float(clip[0]), float(clip[2])), max(float(clip[1]), float(clip[3])))
        rows = [r for r in rows if _intersects(r[1], c)]
    return ocr_engine._finalize_blocks(rows, page_no, "pymupdf")


class PyMuPdfOcrEngine(ocr_engine.OcrEngine):
    """fitz-driven engine; ``name='pymupdf'`` makes the pipeline feed it
    ``cfg.tesseract_lang`` (``chi_sim+eng`` style) — same spelling tesseract
    uses, passed through verbatim."""

    name = "pymupdf"

    def __init__(self, tesseract_cmd: Optional[str] = None,
                 language: str = "eng") -> None:
        if not pymupdf_ocr_available(tesseract_cmd=tesseract_cmd, language=language):
            raise RuntimeError(_UNUSABLE_MSG)
        self.tesseract_cmd = tesseract_cmd

    def ocr_page(self, pdf_path: PathLike, page_number: int, *, dpi: int = 200,
                 lang: Optional[str] = None,
                 clip: Optional[Rect] = None) -> list[models.TextBlock]:
        return ocr_page_via_pymupdf(pdf_path, page_number, dpi=dpi,
                                    language=lang or "chi_sim+eng", clip=clip,
                                    tesseract_cmd=self.tesseract_cmd)

    def _rows_from_image(self, img_path: Path,
                         lang: Optional[str] = None) -> list[tuple[str, Optional[Rect], Optional[float]]]:
        # 独立图片：装进 1px=1pt 的一次性页面再走 fitz OCR，
        # 这样块 bbox 数值上就是像素坐标（与 RapidOCR/tesseract 引擎同口径）。
        fitz = getattr(analyzer, "fitz", None)
        if fitz is None:
            raise RuntimeError(f"缺少 PyMuPDF（pymupdf），请执行: {_INSTALL_HINT}")
        tessdata = find_tessdata(self.tesseract_cmd)
        doc = fitz.open()
        try:
            pix = fitz.Pixmap(str(img_path))
            page = doc.new_page(width=float(pix.width), height=float(pix.height))
            page.insert_image(page.rect, filename=str(img_path))
            kwargs: dict[str, Any] = {"full": True, "language": str(lang or "eng"),
                                      "dpi": 200}
            if tessdata:
                kwargs["tessdata"] = tessdata
            tp = page.get_textpage_ocr(**kwargs)
            rows = _dict_rows(page.get_text("dict", textpage=tp))
        finally:
            try:
                doc.close()
            except Exception:
                pass
        return [(t, bbox, conf) for t, bbox, conf in rows]


# ---------------------------------------------------------------------------
# Self-test entry (run: python document_processing/ocr_pymupdf.py)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    say = lambda s: print(s, file=sys.stderr)  # noqa: E731 - 自测输出走 stderr
    say(f"# ocr_pymupdf.py self-test — pymupdf={analyzer.pymupdf_version()!r}")
    say(f"# find_tessdata(): {find_tessdata()}")
    t0 = __import__("time").monotonic()
    avail = pymupdf_ocr_available()
    say(f"# pymupdf_ocr_available(): {avail} ({__import__('time').monotonic() - t0:.2f}s)")
    if not avail:
        say(f"# 不可用：{_UNUSABLE_MSG}")
        say("# （本机 rapidocr 优先，pymupdf 不可用不影响 --ocr auto）")
    else:
        _root = Path(__file__).resolve().parent.parent
        _pdf = os.environ.get("MOL_SELFTEST_PDF") or str(
            _root / "tests" / "fixtures" / "sample_scanned.pdf")
        if Path(_pdf).is_file():
            blocks = ocr_page_via_pymupdf(_pdf, 0, dpi=150, language="chi_sim+eng")
            say(f"# page 0 -> {len(blocks)} blocks")
            for b in blocks[:6]:
                say(f"#   {b.block_id} conf={b.confidence} bbox={b.bbox} "
                    f"text={b.original_text[:24]!r}")
        else:
            say("# 夹具缺失，跳过识别")
    models.emit_log("ocr_pymupdf.py 自测完成", level="info")
