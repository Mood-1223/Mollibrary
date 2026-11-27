"""OCR engine abstraction + RapidOCR / tesseract-CLI implementations.

Phase 2 core.  The pipeline (``pipeline.py::_st_ocr``) drives everything
through three things only: :func:`get_engine`, ``engine.name`` and
``engine.ocr_page`` — plus the page cache in ``ocr_cache.py``.  Everything the
recognition layer must NOT do (enforced by pipeline behavior, see CONTRACT
「C · OCR 层」and rulings R14/R17):

* no database access — the pipeline owns ``insert_blocks`` / ``upsert_page_state``;
* no event emission from per-page paths — only :func:`ocr_pages` (the
  convenience batch entry the pipeline does *not* use) emits progress;
* no ``block_kind`` tagging (``superseded`` marking is the order stage's job);
* ``block_id``/``order_index`` are *provisional* here (dense ``p{page:04d}b{idx:03d}``
  over (y0, x0)-sorted blocks) — the pipeline's ``_renumber_blocks`` rewrites
  them per page using the text-layer count as base, which is what makes
  re-runs idempotent via ``INSERT OR IGNORE``.

``engine.name`` must be exactly one of ``"rapidocr" | "pymupdf" | "tesseract"``:
the pipeline keys its language choice off it (``tesseract``/``pymupdf`` get
``cfg.tesseract_lang`` like ``chi_sim+eng``; everything else gets
``cfg.ocr_lang`` like ``chinese+english``).

Coordinate contract: measured on rapidocr 3.10.0, the recognition output
``boxes`` are **pixel coordinates of the rendered image**.  The renderer ran
at ``dpi``, so a page-space point is ``clip_origin + px * 72/dpi``.  All
engines therefore hand back bboxes in **PDF points** (rounded to 2 decimals
for JSON round-tripping through the cache), aligned with the text layer and
with ``page_states.width/height``.

No network library is imported anywhere in this file (hard requirement #15):
recognition is fully local (RapidOCR ships its models; tesseract is a local
binary driven through ``subprocess``).
"""

from __future__ import annotations

import abc
import importlib.util
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Union

try:
    from . import analyzer, models
    from .ocr_cache import OcrCache
except ImportError:  # 直接以脚本方式运行（python document_processing/ocr_engine.py）
    import analyzer  # type: ignore[no-redef]
    import models  # type: ignore[no-redef]
    from ocr_cache import OcrCache  # type: ignore[no-redef]

try:
    from .config import DocConfig
except ImportError:  # 脚本模式
    from config import DocConfig  # type: ignore[no-redef]

PathLike = Union[str, "os.PathLike[str]"]
Rect = tuple[float, float, float, float]

logger = logging.getLogger("document_processing.ocr_engine")

_INSTALL_HINT = "pip install -r requirements-pdf.txt"

#: 引擎名 → 语言串走 cfg.tesseract_lang 还是 cfg.ocr_lang（pipeline 同款规则）
_TESSERACT_STYLE_ENGINES = ("tesseract", "pymupdf")


# ---------------------------------------------------------------------------
# 小工具：bbox / 文本块装配（所有引擎共用）
# ---------------------------------------------------------------------------

def _round_pt(v: float) -> float:
    """页坐标 point，保留 2 位小数 —— bbox 要能干净地 JSON 往返进 ocr_cache。"""
    return round(float(v), 2)


def _poly_rect(points: Any) -> Optional[Rect]:
    """任意四点多边形 / [[x,y],...] → 外接矩形 (minx, miny, maxx, maxy)。

    rapidocr 给的是 ``numpy.ndarray`` 形状的 (4,2)（甚至 (N,2) 多边形），逐点
    迭代对 numpy 同样成立；解析不动就返回 None（调用方视为「几何未知」）。
    """
    if points is None:
        return None
    xs: list[float] = []
    ys: list[float] = []
    try:
        for pt in points:
            xs.append(float(pt[0]))
            ys.append(float(pt[1]))
    except (TypeError, ValueError, IndexError):
        return None
    if not xs or not ys:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def _clamp_conf(value: Any) -> Optional[float]:
    if value is None:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if v != v:  # NaN
        return None
    return min(max(v, 0.0), 1.0)


def _normalize_rect(rect: Optional[Rect]) -> Optional[Rect]:
    if rect is None:
        return None
    x0, y0, x1, y1 = rect
    return (_round_pt(min(x0, x1)), _round_pt(min(y0, y1)),
            _round_pt(max(x0, x1)), _round_pt(max(y0, y1)))


def _finalize_blocks(rows: Iterable[tuple[str, Optional[Rect], Optional[float]]],
                     page_number: int, engine_name: str) -> list[models.TextBlock]:
    """Assemble TextBlocks from ``(text, bbox_page_pt, confidence)`` rows.

    丢弃空文本/纯空白；按 (y0, x0) 排序（与 pipeline ``_renumber_blocks`` 同一
    口径，它随后会按「该页文字层块数」为基数重编 id——我们给的编号只是占位）。
    """
    cleaned: list[tuple[str, Optional[Rect], Optional[float]]] = []
    for text, bbox, conf in rows:
        t = "" if text is None else str(text)
        if not t.strip():
            continue
        cleaned.append((t, _normalize_rect(bbox), _clamp_conf(conf)))
    cleaned.sort(key=lambda r: ((r[1][1] if r[1] else 0.0), (r[1][0] if r[1] else 0.0)))
    out: list[models.TextBlock] = []
    for i, (t, bbox, conf) in enumerate(cleaned):
        out.append(models.TextBlock(
            page_number=int(page_number),
            block_id=models.TextBlock.make_block_id(page_number, i),
            original_text=t,
            bbox=bbox,
            confidence=conf,
            source_type="ocr",
            ocr_engine=engine_name,
            block_kind="body",        # ★ R17：superseded 标注是 order 阶段的事
            order_index=i,            # 临时顺序，order 阶段 assign_order 会重写
            lang_hint=models.guess_lang(t),
        ))
    return out


# ---------------------------------------------------------------------------
# 渲染：复用 analyzer，绝不自写渲染逻辑
# ---------------------------------------------------------------------------

class _RenderedImage:
    """One rendered rasterization of a (whole) page, plus its page mapping."""

    __slots__ = ("path", "origin", "scale")

    def __init__(self, path: Path, origin: tuple[float, float], scale: float) -> None:
        self.path = path
        self.origin = origin      # 图像 (0,0) 像素对应的 PDF point
        self.scale = scale        # 1 像素 = scale 个 point（= 72/dpi）


def _render_for_ocr(pdf_path: PathLike, page_number: int, dpi: int,
                    clip: Optional[Rect], tmpdir: str) -> _RenderedImage:
    dpi = max(10, int(dpi))
    img_path = Path(tmpdir) / f"p{int(page_number):04d}.png"
    origin = (0.0, 0.0)
    if clip is None:
        analyzer.render_page_png(pdf_path, page_number, dpi, img_path)
    else:
        x0, y0, x1, y1 = (float(v) for v in clip)
        rect = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
        analyzer.page_clip_png(pdf_path, page_number, rect, dpi, img_path)
        origin = (rect[0], rect[1])
    return _RenderedImage(img_path, origin, 72.0 / float(dpi))


def _pixel_rect_to_page(rect: Optional[Rect], img: _RenderedImage) -> Optional[Rect]:
    """图像像素矩形 → PDF point（clip 原点平移 + 72/dpi 缩放），四舍五入 2 位。"""
    if rect is None:
        return None
    ox, oy = img.origin
    s = img.scale
    return (_round_pt(ox + rect[0] * s), _round_pt(oy + rect[1] * s),
            _round_pt(ox + rect[2] * s), _round_pt(oy + rect[3] * s))


# ---------------------------------------------------------------------------
# tesseract 二进制发现（env → 显式参数 → which；绝不硬编码绝对路径）
# ---------------------------------------------------------------------------

def find_tesseract(override: Optional[str] = None) -> Optional[str]:
    """Locate the tesseract CLI: ``override`` → env ``MOL_TESSERACT_CMD`` →
    ``shutil.which("tesseract")`` → ``shutil.which("tesseract.exe")``."""
    for cand in (override, os.environ.get("MOL_TESSERACT_CMD")):
        if not cand:
            continue
        text = str(cand).strip()
        if not text:
            continue
        p = Path(text).expanduser()
        if p.is_file():
            return str(p)
        found = shutil.which(text)
        if found:
            return found
    for name in ("tesseract", "tesseract.exe"):
        found = shutil.which(name)
        if found:
            return found
    return None


# ---------------------------------------------------------------------------
# 引擎抽象
# ---------------------------------------------------------------------------

class OcrEngine(abc.ABC):
    """Base class.  Concrete engines implement :meth:`_rows_from_image`
    (recognition on one PNG, bbox in *image pixel* coordinates) and get
    :meth:`ocr_page` for free: render via analyzer → recognize → map pixels
    back to PDF points.  ``ocr_pymupdf.PyMuPdfOcrEngine`` overrides the whole
    page path because fitz OCRs the page itself without a raster detour."""

    #: 引擎名 —— 必须是 rapidocr/pymupdf/tesseract 之一（pipeline 靠它选语言串）
    name = "generic"

    # -- 子类必须实现 ---------------------------------------------------------

    @abc.abstractmethod
    def _rows_from_image(self, img_path: Path,
                         lang: Optional[str] = None) -> list[tuple[str, Optional[Rect], Optional[float]]]:
        """Return ``(text, pixel_bbox, confidence)`` rows for one PNG."""
        raise NotImplementedError

    def ocr_page(self, pdf_path: PathLike, page_number: int, *, dpi: int = 200,
                 lang: Optional[str] = None,
                 clip: Optional[Rect] = None) -> list[models.TextBlock]:
        """Recognize one PDF page (or one clip rectangle of it).

        ``clip`` is in **PDF points**; ``None`` means the whole page.  Empty
        list when nothing was recognized — never raise for a blank page (the
        pipeline marks a page ``failed`` on exceptions).
        """
        page_number = int(page_number)
        with tempfile.TemporaryDirectory(prefix="mol-ocr-") as td:
            img = _render_for_ocr(pdf_path, page_number, dpi, clip, td)
            rows = self._rows_from_image(img.path, lang)
            mapped = [
                (text, None if rect is None else _pixel_rect_to_page(rect, img), conf)
                for text, rect, conf in rows
            ]
        return _finalize_blocks(mapped, page_number, self.name)

    # -- 独立图片入口（bbox 为图像像素坐标，page_number 记 0） ------------------

    def ocr_image_file(self, img_path: PathLike,
                       lang: Optional[str] = None) -> list[models.TextBlock]:
        """Recognize a standalone image file.  Blocks carry **pixel** bboxes
        (there is no page to map onto); :meth:`ocr_page` is what the pipeline
        uses and it does the point conversion."""
        rows = self._rows_from_image(Path(str(img_path)).expanduser(), lang)
        return _finalize_blocks(
            [(t, rect, c) for t, rect, c in rows], 0, self.name)


# ---------------------------------------------------------------------------
# RapidOCR（3.x 优先，兼容 1.x 的 rapidocr_onnxruntime）
# ---------------------------------------------------------------------------

#: 模块级单例：模型加载发生在第一次识别调用，进程内只发生一次。
_RAPID_LOCK = threading.Lock()
_RAPID_SINGLETON: Any = None


def _find_spec(name: str) -> Any:
    """indirection so tests can simulate a missing package without
    uninstalling it (monkeypatch this function)."""
    return importlib.util.find_spec(name)


def rapidocr_available() -> bool:
    """True when a RapidOCR package is importable *by name* — probing here
    deliberately never imports (``RapidOCR()`` would load onnx models)."""
    try:
        if _find_spec("rapidocr") is not None:
            return True
        return _find_spec("rapidocr_onnxruntime") is not None
    except (ImportError, ValueError):
        return False


def _import_rapidocr() -> tuple[Any, bool]:
    """Return ``(RapidOCR class, is_3x)`` or raise RuntimeError with hints."""
    try:
        if _find_spec("rapidocr") is not None:
            from rapidocr import RapidOCR  # 3.x
            return RapidOCR, True
    except (ImportError, AttributeError):
        pass
    try:
        if _find_spec("rapidocr_onnxruntime") is not None:
            from rapidocr_onnxruntime import RapidOCR  # 1.x 发行形态
            return RapidOCR, False
    except (ImportError, AttributeError):
        pass
    raise RuntimeError(
        f"未检测到 RapidOCR，请执行: {_INSTALL_HINT}；或改用 --ocr tesseract"
    )


def _silence_rapidocr_logger() -> None:
    """rapidocr 的 logger（名 ``RapidOCR``）默认 INFO 打到 **stderr**，共 9 行。
    我们的事件协议走 stdout 所以协议安全，但 ``DocumentJobManager`` 用
    ``stderr=STDOUT`` 合并读，这些行会混进事件流当垃圾日志。

    做法（按实测优先级，两层都做）：
    ① 构造时用 ``params={"Global.log_level": "warning"}``（3.x 会在 ``__init__``
       里 ``logger.setLevel(cfg.Global.log_level)`` —— 先 setLevel 后构造会被它
       翻回去，这是唯一可靠的入口）；
    ② 构造完成后再 setLevel 一次作兜底（1.x 没有 ①），并挂 NullHandler +
       ``propagate=False`` 防泄漏到 root。**绝不改 root logger 级别**，那会吃掉
       pipeline 自己的 warn。"""
    try:
        lg = logging.getLogger("RapidOCR")
        lg.setLevel(logging.WARNING)
        lg.propagate = False
        if not lg.handlers:
            lg.addHandler(logging.NullHandler())
    except Exception:  # pragma: no cover - logging 配置失败不该影响识别
        logger.debug("RapidOCR logger 静音失败（忽略）", exc_info=True)


def _get_rapidocr_singleton() -> Any:
    """Lazy module-level singleton; construction itself is cheap (models are
    loaded on the first ``eng(image)`` call)."""
    global _RAPID_SINGLETON
    if _RAPID_SINGLETON is not None:
        return _RAPID_SINGLETON
    with _RAPID_LOCK:
        if _RAPID_SINGLETON is None:
            cls, is_3x = _import_rapidocr()
            engine_obj: Any = None
            if is_3x:
                try:
                    # 3.10.0 实测：位置参数签名 (config_path=None, params=None)
                    engine_obj = cls(params={"Global.log_level": "warning"})
                except TypeError:
                    engine_obj = cls()
            else:
                engine_obj = cls()
            _silence_rapidocr_logger()
            _RAPID_SINGLETON = engine_obj
    return _RAPID_SINGLETON


def _rapid_rows(res: Any) -> list[tuple[str, Optional[Rect], Optional[float]]]:
    """Normalize a RapidOCR result into (text, pixel_rect, score) rows.

    3.10.0 实测返回 ``rapidocr.utils.output.RapidOCROutput`` 对象：
    ``boxes`` 是 ``(N,4,2)`` numpy 四点多边形（**图像像素坐标**）、
    ``txts`` tuple[str]、``scores`` tuple[float]（0..1）；空白页时
    ``boxes`` 为 ``None``。1.x 的 ``(result, elapse)`` 元组形态也一并兼容。
    """
    if res is None:
        return []
    txts = getattr(res, "txts", None)
    if txts is not None:                       # 3.x RapidOCROutput
        boxes = getattr(res, "boxes", None)
        if boxes is None:
            return []
        scores = getattr(res, "scores", None)
        try:
            n_box = len(boxes)
        except TypeError:
            return []
        n = min(n_box, len(txts), len(scores) if scores is not None else 0)
        rows: list[tuple[str, Optional[Rect], Optional[float]]] = []
        for i in range(n):
            rows.append((str(txts[i]), _poly_rect(boxes[i]), _clamp_conf(scores[i])))
        return rows
    if isinstance(res, (tuple, list)) and res:  # 1.x: (result|None, elapse)
        result = res[0]
        out = []
        for item in result or []:
            try:
                box, text, score = item[0], item[1], item[2]
            except (TypeError, IndexError, KeyError):
                continue
            out.append((str(text), _poly_rect(box), _clamp_conf(score)))
        return out
    return []


class RapidOcrEngine(OcrEngine):
    """Local neural OCR via RapidOCR (onnxruntime, models ship in the wheel)."""

    name = "rapidocr"

    def __init__(self) -> None:
        if not rapidocr_available():
            raise RuntimeError(
                f"未检测到 RapidOCR，请执行: {_INSTALL_HINT}；或改用 --ocr tesseract"
            )

    def _rows_from_image(self, img_path: Path,
                         lang: Optional[str] = None) -> list[tuple[str, Optional[Rect], Optional[float]]]:
        eng = _get_rapidocr_singleton()
        # rapidocr 自带 ch 系列模型，中英文混排直接可用；lang 入参保留给接口统一，
        # 3.x 若要换语言需要传 config/params，留待真有需求时再说。
        res = eng(str(img_path))
        return _rapid_rows(res)


# ---------------------------------------------------------------------------
# tesseract 命令行引擎
# ---------------------------------------------------------------------------

_TESS_TIMEOUT = 300  # 秒；一页 150dpi 远用不完，纯防御


def _run_tesseract(exe: str, args: list[str]) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        [exe, *args],
        capture_output=True,
        timeout=_TESS_TIMEOUT,
    )
    out = (proc.stdout or b"").decode("utf-8", errors="replace")
    err = (proc.stderr or b"").decode("utf-8", errors="replace")
    return subprocess.CompletedProcess(proc.args, proc.returncode, out, err)


def _is_cjk_char_lite(ch: str) -> bool:
    return models.cjk_ratio(ch) > 0.0


def _join_ocr_words(words: list[str]) -> str:
    """词与词之间：两侧都是 CJK 不加空格（tesseract 中文按字切词，加空格会
    把「雾 中 来 信」写进正文），其余用单个空格。"""
    text = ""
    for w in words:
        if not text:
            text = w
            continue
        if _is_cjk_char_lite(text[-1]) and _is_cjk_char_lite(w[0]):
            text += w
        else:
            text += " " + w
    return text


def _parse_tesseract_tsv(raw: str) -> Optional[list[tuple[str, Rect, float]]]:
    """Parse ``tesseract ... tsv`` output into per-block (text, pixel_rect,
    confidence 0..1) rows.  Returns ``None`` when the output is not TSV at all
    (caller then falls back to plain text); returns ``[]`` for a genuinely
    blank page.

    列（tab 分隔）: level page_num block_num par_num line_num word_num left top
    width height conf text。level 5 = word；conf 为 -1 表示 tesseract 没有识别
    出内容（非文本噪声），丢弃。坐标是该图像的**像素**，与 rapidocr 同一口径，
    由 :meth:`OcrEngine.ocr_page` 统一换算回 PDF point。
    """
    lines = raw.splitlines()
    if not lines:
        return None
    header = lines[0].split("\t")
    if len(header) < 12 or header[0].strip().lower() != "level":
        return None
    groups: dict[tuple[str, str], list[tuple[int, int, int, int, float, str]]] = {}
    order: list[tuple[str, str]] = []
    seen_words = 0
    for line in lines[1:]:
        parts = line.split("\t")
        if len(parts) < 12:
            continue
        if parts[0].strip() != "5":          # 只要 word 级
            continue
        word = parts[11].strip()
        if not word:
            continue
        try:
            conf = float(parts[10])
        except ValueError:
            continue
        seen_words += 1
        if conf < 0:                          # -1 = tesseract 不认识，丢弃
            continue
        try:
            left, top = int(float(parts[6])), int(float(parts[7]))
            width, height = int(float(parts[8])), int(float(parts[9]))
        except ValueError:
            continue
        key = (parts[1], parts[2])            # (page, block)
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append((left, top, width, height, conf, word))
    if not seen_words:
        return None if len(lines) <= 1 else []  # 表头后全空行 → 当没 TSV 能力
    rows: list[tuple[str, Rect, float]] = []
    for key in order:
        words = groups[key]
        if not words:
            continue
        x0 = min(w[0] for w in words)
        y0 = min(w[1] for w in words)
        x1 = max(w[0] + w[2] for w in words)
        y1 = max(w[1] + w[3] for w in words)
        conf = sum(w[4] for w in words) / len(words) / 100.0
        text = _join_ocr_words([w[5] for w in words])
        rows.append((text, (x0, y0, x1, y1), conf))
    return rows


class TesseractCliEngine(OcrEngine):
    """Local tesseract binary via subprocess.  TSV output is tried first to
    get per-block bboxes + confidence; when unavailable, the whole page text
    comes back as a single block with ``bbox=None, confidence=None``."""

    name = "tesseract"

    def __init__(self, tesseract_cmd: Optional[str] = None) -> None:
        exe = find_tesseract(tesseract_cmd)
        if not exe:
            raise RuntimeError(
                "未检测到 tesseract，请安装 tesseract（或用 MOL_TESSERACT_CMD / "
                "--tesseract-cmd 指定可执行文件路径），或改用 --ocr rapidocr"
            )
        self.exe = exe

    def _rows_from_image(self, img_path: Path,
                         lang: Optional[str] = None) -> list[tuple[str, Optional[Rect], Optional[float]]]:
        lang = str(lang or "eng")
        target = str(img_path)
        try:
            proc = _run_tesseract(self.exe, [target, "stdout", "-l", lang, "--psm", "6", "tsv"])
            rows = _parse_tesseract_tsv(proc.stdout) if proc.returncode == 0 else None
            if rows is not None:
                return rows
        except (subprocess.TimeoutExpired, OSError):
            pass  # TSV 路径失败不致命，退回纯文本
        proc = _run_tesseract(self.exe, [target, "stdout", "-l", lang, "--psm", "6"])
        if proc.returncode != 0:
            raise RuntimeError(
                f"tesseract 识别失败（退出码 {proc.returncode}）："
                f"{(proc.stderr or '').strip()[:200]}"
            )
        text = proc.stdout.strip()
        if not text:
            return []
        return [(text, None, None)]           # 整页一个块，几何/置信度未知


# ---------------------------------------------------------------------------
# 引擎选择
# ---------------------------------------------------------------------------

def _pymupdf_probe(tesseract_cmd: Optional[str] = None) -> bool:
    """ocr_pymupdf 的可用性探测（延迟导入避免循环依赖：ocr_pymupdf 继承本模块
    的 OcrEngine）。任何异常都按「不可用」处理，探测绝不抛。"""
    try:
        try:
            from . import ocr_pymupdf as _mod
        except ImportError:
            import ocr_pymupdf as _mod  # type: ignore[no-redef]
        return bool(_mod.pymupdf_ocr_available(tesseract_cmd=tesseract_cmd))
    except Exception as exc:  # pragma: no cover - 探测层的失败不值得致命
        logger.debug("pymupdf OCR 探测异常（按不可用处理）: %s", exc)
        return False


def _pymupdf_engine(tesseract_cmd: Optional[str] = None) -> OcrEngine:
    try:
        try:
            from . import ocr_pymupdf as _mod
        except ImportError:
            import ocr_pymupdf as _mod  # type: ignore[no-redef]
    except ImportError as exc:
        raise RuntimeError(
            f"PyMuPDF OCR 模块不可用（{exc}），请执行: {_INSTALL_HINT}；"
            "或改用 --ocr rapidocr"
        ) from exc
    return _mod.PyMuPdfOcrEngine(tesseract_cmd=tesseract_cmd)


def _preferred_from(info: dict) -> Optional[str]:
    """rapidocr > pymupdf > tesseract（本地 NN 引擎对中文扫描书质量最好且零
    外部依赖；pymupdf 需要 tessdata，tesseract 需要本机二进制）。"""
    if info.get("rapidocr"):
        return "rapidocr"
    if info.get("pymupdf_ocr"):
        return "pymupdf"
    if info.get("tesseract"):
        return "tesseract"
    return None


def detect_engines(tesseract_cmd: Optional[str] = None) -> dict:
    """Capability snapshot (no model is ever loaded — only ``find_spec`` and
    a tiny in-memory fitz probe; keeps ``--capabilities`` fast).

    Keys: ``rapidocr`` (bool), ``pymupdf_ocr`` (bool), ``tesseract``
    (str path | None), ``preferred`` (``"rapidocr"|"pymupdf"|"tesseract"|None``).
    """
    info = {
        "rapidocr": rapidocr_available(),
        "pymupdf_ocr": _pymupdf_probe(tesseract_cmd),
        "tesseract": find_tesseract(tesseract_cmd),
    }
    info["preferred"] = _preferred_from(info)
    return info


def pick_lang(cfg: Any, engine_name: str) -> str:
    """与 pipeline ``_st_ocr`` 完全一致的语言串规则（R 契约）。"""
    if engine_name in _TESSERACT_STYLE_ENGINES:
        return str(getattr(cfg, "tesseract_lang", None) or "chi_sim+eng")
    return str(getattr(cfg, "ocr_lang", None) or "chinese+english")


def get_engine(cfg: Any) -> Optional[OcrEngine]:
    """Instantiate the engine ``cfg.ocr`` asks for.

    ``off`` → ``None``; ``auto``/``force`` → best available (``None`` when
    nothing is usable — the pipeline then warns and DEFERREDs); an explicitly
    requested but missing engine raises ``RuntimeError`` with install guidance
    (the pipeline catches exactly ImportError/RuntimeError/AttributeError).
    """
    mode = str(getattr(cfg, "ocr", "auto") or "auto").strip().lower()
    if mode == "off":
        return None
    tess_cmd = getattr(cfg, "tesseract_cmd", None)
    if mode in ("auto", "force"):
        name = detect_engines(tess_cmd)["preferred"]
        if name is None:
            return None
        return _make_engine(name, tess_cmd)
    if mode in ("rapidocr", "pymupdf", "tesseract"):
        return _make_engine(mode, tess_cmd)
    raise RuntimeError(
        f"未知的 OCR 模式：{mode}（可选 auto/rapidocr/pymupdf/tesseract/off/force；"
        f"缺依赖时执行: {_INSTALL_HINT}）"
    )


def _make_engine(name: str, tesseract_cmd: Optional[str]) -> OcrEngine:
    if name == "rapidocr":
        return RapidOcrEngine()               # __init__ 只查包名，构造很轻
    if name == "pymupdf":
        return _pymupdf_engine(tesseract_cmd)
    if name == "tesseract":
        return TesseractCliEngine(tesseract_cmd)
    raise RuntimeError(f"未知 OCR 引擎：{name}")


# ---------------------------------------------------------------------------
# 批量便利入口（pipeline 不调用它——它自己逐页跑以夹带页级断点）
# ---------------------------------------------------------------------------

def ocr_pages(
    pdf_path: PathLike,
    page_nos: list[int],
    engine: OcrEngine,
    cfg: Any,
    cache: Optional[OcrCache] = None,
    on_page: Optional[Callable[[int, list[models.TextBlock]], None]] = None,
) -> dict[int, list[models.TextBlock]]:
    """Recognize ``page_nos`` whole pages, page cache first, one page's
    failure never aborts the book (that page maps to ``[]`` and an error log
    event is emitted).  Progress events are emitted here and *only* here —
    the per-page engine methods stay event-silent for the pipeline's sake."""
    dpi = int(getattr(cfg, "ocr_dpi", 200) or 200)
    lang = pick_lang(cfg, str(getattr(engine, "name", "") or ""))
    results: dict[int, list[models.TextBlock]] = {}
    total = len(page_nos)
    t_start = time.monotonic()
    for i, raw_no in enumerate(page_nos, start=1):
        n = int(raw_no)
        try:
            blocks: Optional[list[models.TextBlock]] = None
            if cache is not None:
                blocks = cache.get(n, engine.name, dpi, lang)
            if blocks is None:
                blocks = engine.ocr_page(pdf_path, n, dpi=dpi, lang=lang)
                if cache is not None:
                    cache.put(n, engine.name, dpi, lang, blocks)
            else:
                blocks = list(blocks)
            results[n] = blocks
            if on_page is not None:
                try:
                    on_page(n, blocks)
                except Exception as cb_exc:
                    models.emit_log(f"第 {n + 1} 页回调异常（不影响识别）：{cb_exc}", "warn")
        except Exception as exc:
            models.emit_log(f"第 {n + 1} 页 OCR 失败：{exc}", "error")
            results[n] = []
        elapsed = max(1e-6, time.monotonic() - t_start)
        models.emit_progress("ocr", i, total, rate=round(i / elapsed, 3),
                             msg=f"第 {n + 1} 页")
    return results


# ---------------------------------------------------------------------------
# Self-test entry (run: python document_processing/ocr_engine.py)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    say = lambda s: print(s, file=sys.stderr)  # noqa: E731 - 自测输出走 stderr
    say("# ocr_engine.py self-test")

    t0 = time.monotonic()
    info = detect_engines()
    say(f"# detect_engines ({time.monotonic() - t0:.2f}s，不加载模型): {info}")
    say(f"# find_tesseract(): {find_tesseract()}")

    _root = Path(__file__).resolve().parent.parent
    _pdf = os.environ.get("MOL_SELFTEST_PDF") or str(
        _root / "tests" / "fixtures" / "sample_scanned.pdf")
    if not Path(_pdf).is_file():
        say("# 夹具缺失，跳过识别自测")
        raise SystemExit(0)

    cfg = DocConfig(pdf=_pdf, ocr="auto", ocr_dpi=150)
    eng = get_engine(cfg)
    if eng is None:
        say("# 无可用 OCR 引擎（rapidocr/pymupdf/tesseract 都没装），跳过识别自测")
    else:
        say(f"# engine={eng.name} lang={pick_lang(cfg, eng.name)}")
        pages = analyzer.classify_pages(cfg.pdf, sample_chars=cfg.sample_chars)
        targets = [p.page_number for p in pages
                   if p.page_kind in ("scanned", "mixed", "empty")][:2]
        with tempfile.TemporaryDirectory() as td:
            cache = OcrCache(Path(td) / "ocr_cache",
                             pdf_sha256_prefix=analyzer.pdf_sha256(cfg.pdf)[:16])
            t1 = time.monotonic()
            res = ocr_pages(cfg.pdf, targets, eng, cfg, cache=cache)
            dt = time.monotonic() - t1
            for n, blocks in res.items():
                joined = "".join(b.original_text for b in blocks)
                say(f"#   page {n}: {len(blocks)} blocks, {dt / max(1, len(res)):.2f}s/页, "
                    f"前 60 字={joined[:60]!r}")
            say(f"# cache stats: {cache.stats()}")
            t2 = time.monotonic()
            res2 = ocr_pages(cfg.pdf, targets, eng, cfg, cache=cache)
            say(f"# 二次（缓存）耗时 {time.monotonic() - t2:.2f}s；"
                f"文本一致={all([b.original_text for b in res[k]] == [b.original_text for b in res2[k]] for k in res)}")
            say(f"# cache stats after rerun: {cache.stats()}")
    models.emit_log("ocr_engine.py 自测完成", level="info")
