"""Optional PDF text-layer parsers: pymupdf4llm (primary) + docling (fallback).

本模块是「解析器后端」切片的核心。两条硬规矩：

* **惰性能力探测** —— pymupdf4llm / docling 都可能没装；这里只做
  ``find_spec``/``importlib.metadata`` 级别的探测（零开销、零网络），真正
  ``import`` 只发生在 :func:`parse_pages_with_pymupdf4llm` /
  :func:`parse_page_with_docling` 被调用时。缺席**永不抛异常**，一律返回
  ``(False, 原因字符串)``，由调用方降级并告警。
* **stdout 是协议**（DESIGN §5.3）—— pymupdf4llm/rapidocr 会往 stdout 打横幅，
  所有重 IO 都在 :func:`_capture_stdout` 里执行，噪声转交 ``logging``（stderr）。

文字保真（硬性要求 #5）：pymupdf4llm 的产物是 markdown，先剥掉标记再与
**原生文字层**做双向字符覆盖率校验；覆盖率不达 :data:`CLEAN_COVERAGE`
的页面一律保留原生块（extractor 的 ``get_text("dict")`` 结果）并记一条
anomaly —— markdown 映射不干净时**永远**退回原生块，几何与阅读顺序随之保留。

异常对象（面向前端契约）::

    {"page": 3, "reason": "pymupdf4llm_mapping_unclean", "severity": "warning",
     "chosen_backend": "legacy", "confidence": 0.42,
     "suggested_action": "已回退原生文字层块；如需结构化解析请安装 docling"}

No network module is imported anywhere in this file (hard requirement #15);
docling itself is only ever invoked locally.
"""

from __future__ import annotations

import contextlib
import io
import logging
import re
import sys
from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Union

try:
    from . import analyzer, extractor, models
except ImportError:  # 直接以脚本方式运行（python document_processing/page_parsers.py）
    import analyzer  # type: ignore[no-redef]
    import extractor  # type: ignore[no-redef]
    import models  # type: ignore[no-redef]

logger = logging.getLogger("document_processing.page_parsers")

PathLike = Union[str, "os.PathLike[str]"]

#: 双向字符覆盖率 ≥ 此值才算「markdown 能干净映射」；低于则整页回退原生块
CLEAN_COVERAGE = 0.9
#: 单页解析噪声（stdout 横幅）最多保留多少字符进 debug 日志
_NOISE_SAMPLE = 400


# ---------------------------------------------------------------------------
# 惰性能力探测（零 import 开销；/api/doc/info 与 validate() 都走这里）
# ---------------------------------------------------------------------------

def _spec_installed(module: str) -> bool:
    try:
        import importlib.util
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def _dist_version(dist: str) -> Optional[str]:
    try:
        from importlib.metadata import version
        return version(dist)
    except Exception:  # noqa: BLE001 - 元数据缺失/损坏只影响版本号显示
        return None


def pymupdf4llm_info(*, deep: bool = False) -> dict:
    """pymupdf4llm 能力信息：installed/available/version/reason。

    ``deep=True`` 才真正 import（解析前用）；默认只查 spec + 元数据，
    ``/api/doc/info`` 的「整体 < 1s」契约不受影响。
    """
    installed = _spec_installed("pymupdf4llm")
    info: dict[str, Any] = {
        "installed": installed,
        "available": False,
        "version": _dist_version("pymupdf4llm") if installed else None,
        "reason": None,
        "role": "可靠文字层页面的首选解析器（markdown 映射，带几何与结构标注）",
    }
    if not installed:
        info["reason"] = "pymupdf4llm 未安装。安装：pip install -r requirements-pdf.txt"
        return info
    if not analyzer.pymupdf_available():
        info["reason"] = "pymupdf4llm 已安装，但其依赖 PyMuPDF 不可用"
        return info
    if deep:
        try:
            with _capture_stdout() as noise:
                import pymupdf4llm  # noqa: F401
            _log_noise(noise, "pymupdf4llm")
        except Exception as exc:  # noqa: BLE001 - 装了但 import 失败（依赖损坏）
            info["reason"] = f"pymupdf4llm 导入失败：{exc}"
            return info
    info["available"] = True
    return info


def docling_info(*, deep: bool = False) -> dict:
    """docling 能力信息 —— **本地**复杂版面回退，永远不联网、不代装。"""
    installed = _spec_installed("docling")
    info: dict[str, Any] = {
        "installed": installed,
        "available": False,
        "version": _dist_version("docling") if installed else None,
        "reason": None,
        "role": "复杂/低置信页面的本地结构化回退（可选）",
    }
    if not installed:
        info["reason"] = ("docling 未安装（本地复杂版面解析的可选回退）。"
                          "安装：pip install docling；未安装时 auto/layout/structured "
                          "档自动降级到文字层/OCR 路径并给出警告，不会失败")
        return info
    if deep:
        try:
            with _capture_stdout() as noise:
                import docling  # noqa: F401
            _log_noise(noise, "docling")
        except Exception as exc:  # noqa: BLE001
            info["reason"] = f"docling 导入失败：{exc}"
            return info
    info["available"] = True
    return info


def legacy_info() -> dict:
    """legacy（PyMuPDF 原生文字层）—— 与 PyMuPDF 同生共死。"""
    ok = analyzer.pymupdf_available()
    return {
        "installed": ok,
        "available": ok,
        "version": analyzer.pymupdf_version(),
        "reason": None if ok else "PyMuPDF 未安装。安装：pip install -r requirements-pdf.txt",
        "role": "原生文字层提取（get_text dict，默认/兜底路径）",
    }


def ocr_info(cfg: Any = None) -> dict:
    """OCR 能力（探测已有引擎模块，绝不加载模型）。"""
    rapid = _spec_installed("rapidocr") or _spec_installed("rapidocr_onnxruntime")
    tess = False
    if cfg is not None:
        import shutil
        import os
        tess = bool(getattr(cfg, "tesseract_cmd", None)
                    or os.environ.get("MOL_TESSERACT_CMD") or shutil.which("tesseract"))
    else:
        tess = _spec_installed("pytesseract")
    installed = bool(rapid or tess)
    return {
        "installed": installed,
        "available": installed,
        "version": None,
        "reason": None if installed else "未检测到 rapidocr / tesseract（扫描页 OCR 不可用）",
        "role": "扫描页/无文字层页面识别（auto 档仅用于 scanned/no-text 页）",
    }


def availability(cfg: Any = None, *, deep: bool = False) -> dict[str, dict]:
    """``{backend: info}`` —— capability API 与路由器共用的快照。"""
    return {
        "pymupdf4llm": pymupdf4llm_info(deep=deep),
        "docling": docling_info(deep=deep),
        "legacy": legacy_info(),
        "ocr": ocr_info(cfg),
    }


# ---------------------------------------------------------------------------
# stdout 捕获（协议保护）
# ---------------------------------------------------------------------------

class _capture_stdout:
    """``with _capture_stdout() as buf:`` —— 第三方库的 stdout 横幅绝不进协议。"""

    def __enter__(self) -> io.StringIO:
        self._buffer = io.StringIO()
        self._original = sys.stdout
        sys.stdout = self._buffer
        return self._buffer

    def __exit__(self, *exc_info: Any) -> bool:
        sys.stdout = self._original
        return False


def _log_noise(buffer: io.StringIO, who: str) -> None:
    noise = (buffer.getvalue() or "").strip()
    if noise:
        logger.debug("%s stdout 噪声（已截流，不进协议）：%s", who, noise[:_NOISE_SAMPLE])


# ---------------------------------------------------------------------------
# 异常对象 / 解析报告（前端契约形状）
# ---------------------------------------------------------------------------

def make_anomaly(page: int, reason: str, *, severity: str = "warning",
                 chosen_backend: str = "legacy", confidence: Optional[float] = None,
                 suggested_action: Optional[str] = None) -> dict:
    """统一形状：``{page, reason, severity, chosen_backend, confidence, suggested_action}``。"""
    if severity not in models.ANOMALY_SEVERITIES:
        severity = "warning"
    return {
        "page": int(page),
        "reason": str(reason),
        "severity": severity,
        "chosen_backend": str(chosen_backend),
        "confidence": (round(float(confidence), 4) if confidence is not None else None),
        "suggested_action": suggested_action,
    }


@dataclass
class PageParse:
    """One page's parser output（blocks 已按解析器阅读顺序排好）。"""

    page_number: int
    backend: str                       # 实际产出者
    blocks: list = field(default_factory=list)          # models.TextBlock
    confidence: Optional[float] = None                  # 解析器自评 0..1
    coverage: Optional[float] = None                    # 与原生文字层的双向覆盖率
    clean: bool = False
    warnings: list[str] = field(default_factory=list)
    classes: list[str] = field(default_factory=list)    # pymupdf4llm 结构标注（visual/structured 披露用）


# ---------------------------------------------------------------------------
# markdown → 纯文本（保真校验用）
# ---------------------------------------------------------------------------

_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_MD_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+", re.M)
_MD_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}.*\|.*$", re.M)
_MD_EMPH_RE = re.compile(r"\*\*|__|[*`]")
_MD_PIPE_RE = re.compile(r"\|")


def markdown_to_text(md: str) -> str:
    """Strip common markdown markers so the text can be compared with the
    native PDF text layer (whitespace-insensitive).  永不增删正文文字本身。"""
    s = md or ""
    s = _MD_IMAGE_RE.sub(" ", s)          # 图片占位不算文字
    s = _MD_LINK_RE.sub(r"\1", s)         # [text](url) -> text
    s = _MD_TABLE_SEP_RE.sub(" ", s)      # |---|---| 分隔行整行去掉
    s = _MD_HEADING_RE.sub("", s)         # 行首 #.. 去掉
    s = _MD_PIPE_RE.sub(" ", s)           # 表格竖线 → 空格
    s = _MD_EMPH_RE.sub("", s)            # ** * ` __ 强调标记
    return s


def _norm(text: str) -> str:
    """比较口径：去掉全部空白（与 analyzer.printable_chars 一致）。"""
    return "".join((text or "").split())


def coverage_ratio(parser_text: str, native_text: str) -> float:
    """双向字符覆盖率（多重集交集 / 各自总量，取较小者），0..1。"""
    from collections import Counter
    a, b = Counter(_norm(parser_text)), Counter(_norm(native_text))
    if not a or not b:
        return 0.0
    inter = sum((a & b).values())
    return min(inter / sum(a.values()), inter / sum(b.values()))


# ---------------------------------------------------------------------------
# pymupdf4llm —— 可靠文字层页面的首选解析器
# ---------------------------------------------------------------------------

#: pymupdf4llm 结构标注 → 初始 block_kind（order 阶段的跨页判定仍是权威，会复核）
_CLASS_KIND_MAP = {
    "page-header": "header",
    "page_footer": "footer",
    "page-footer": "footer",
    "page-number": "page_number",
    "footer": "footer",
    "header": "header",
}


def _to_call_kwargs(pages: list[int]) -> list[dict]:
    """pymupdf4llm 不同版本/路径（layout|rag）接受的参数有差异：
    逐级降级尝试，全部失败交由调用方兜底。``use_ocr=False`` 必须尽量带上 ——
    OCR 只属于本流水线的 ocr 阶段（auto 档仅 scanned/no-text 页），绝不让
    pymupdf4llm 静默调用 rapidocr。"""
    base = {"pages": list(pages), "page_chunks": True, "show_progress": False}
    return [
        {**base, "use_ocr": False},
        dict(base),
    ]


def _plain_blocks_from_page(page_dict: dict, page_number: int,
                            native_text: str) -> tuple[list, Optional[float], list[str]]:
    """一个 page_chunks 条目 → (TextBlocks, coverage, classes)。

    ``page_boxes`` 是 pymupdf4llm（layout 路径）的结构标注：
    ``{index, class, bbox:[x0,y0,x1,y1], pos:[start,end]}``，``pos`` 指向该页
    markdown 文本的字符区间 —— 切片、剥标记、按 box 顺序成块（几何与阅读顺序
    都来自解析器）。没有 page_boxes 的旧路径（rag）退化为「整页一块」。
    """
    md_text = str(page_dict.get("text") or "")
    boxes = page_dict.get("page_boxes") or []
    blocks: list = []
    classes: list[str] = []
    pieces: list[str] = []
    if boxes:
        for box in boxes:
            cls = str(box.get("class") or "text")
            classes.append(cls)
            start, end = box.get("pos") or [0, 0]
            try:
                seg = md_text[int(start):int(end)]
            except (TypeError, ValueError):
                seg = ""
            plain = markdown_to_text(seg).strip()
            if not plain:
                continue  # 纯图片/空白 chunk：不造文字块
            bbox = None
            raw_bbox = box.get("bbox")
            if isinstance(raw_bbox, (list, tuple)) and len(raw_bbox) == 4:
                try:
                    x0, y0, x1, y1 = (float(v) for v in raw_bbox)
                    if x1 > x0 and y1 > y0:
                        bbox = (x0, y0, x1, y1)
                except (TypeError, ValueError):
                    bbox = None
            idx = len(blocks)
            blocks.append(models.TextBlock(
                page_number=int(page_number),
                block_id=models.TextBlock.make_block_id(page_number, idx),
                original_text=plain,
                bbox=bbox,
                confidence=None,               # 由整页覆盖率统一填写
                source_type="textlayer",
                ocr_engine=None,
                block_kind=_CLASS_KIND_MAP.get(cls, "body"),
                order_index=idx,
                lang_hint=models.guess_lang(plain),
                parser="pymupdf4llm",
            ))
            pieces.append(plain)
    else:
        plain = markdown_to_text(md_text).strip()
        if plain:
            blocks.append(models.TextBlock(
                page_number=int(page_number),
                block_id=models.TextBlock.make_block_id(page_number, 0),
                original_text=plain,
                bbox=None,
                source_type="textlayer",
                order_index=0,
                lang_hint=models.guess_lang(plain),
                parser="pymupdf4llm",
            ))
            pieces.append(plain)
    if not pieces:
        return [], None, classes
    cov = coverage_ratio("\n".join(pieces), native_text)
    for b in blocks:
        b.confidence = round(cov, 4)
        b.parser_confidence = round(cov, 4)
    return blocks, cov, classes


def parse_pages_with_pymupdf4llm(
    pdf_path: PathLike,
    pages: list[int],
    native_texts: Optional[dict[int, str]] = None,
) -> dict[int, PageParse]:
    """批量解析 *pages*（0 基），返回 ``{page_number: PageParse}``。

    * 一次 ``to_markdown`` 调用解析全部目标页（layout 引擎只加载一次）。
    * 每页与原生文字层做覆盖率校验；不干净 → ``clean=False``（调用方回退
      原生块，几何/阅读顺序由原生块保留）。
    * 任一异常（包损坏、参数不兼容、页面损坏）→ 返回空 dict + 每目标页一条
      ``pymupdf4llm_failed`` PageParse 的 warnings，绝不抛出。
    """
    wanted = sorted({int(p) for p in pages})
    out: dict[int, PageParse] = {}
    if not wanted:
        return out
    info = pymupdf4llm_info(deep=True)
    if not info["available"]:
        reason = info.get("reason") or "pymupdf4llm 不可用"
        for pn in wanted:
            out[pn] = PageParse(page_number=pn, backend="pymupdf4llm",
                                warnings=[reason], clean=False, coverage=0.0)
        return out
    if native_texts is None:
        native_texts = _native_texts(pdf_path, wanted)
    try:
        import pymupdf4llm
    except Exception as exc:  # noqa: BLE001
        logger.warning("pymupdf4llm 导入失败：%s", exc)
        for pn in wanted:
            out[pn] = PageParse(page_number=pn, backend="pymupdf4llm",
                                warnings=[f"pymupdf4llm 导入失败：{exc}"],
                                clean=False, coverage=0.0)
        return out

    page_dicts: Optional[list[dict]] = None
    last_error: Optional[Exception] = None
    for kwargs in _to_call_kwargs(wanted):
        try:
            with _capture_stdout() as noise:
                page_dicts = pymupdf4llm.to_markdown(str(pdf_path), **kwargs)
            _log_noise(noise, "pymupdf4llm")
            last_error = None
            break
        except TypeError as exc:  # 参数不被当前路径接受 → 降级重试
            last_error = exc
            continue
        except Exception as exc:  # noqa: BLE001 - 解析失败 → 全体回退
            logger.warning("pymupdf4llm 解析失败：%s", exc)
            for pn in wanted:
                out[pn] = PageParse(page_number=pn, backend="pymupdf4llm",
                                    warnings=[f"pymupdf4llm 解析失败：{exc}"],
                                    clean=False, coverage=0.0)
            return out
    if page_dicts is None:
        reason = f"pymupdf4llm 接口不兼容：{last_error}"
        for pn in wanted:
            out[pn] = PageParse(page_number=pn, backend="pymupdf4llm",
                                warnings=[reason], clean=False, coverage=0.0)
        return out

    # metadata.page_number 是 1 基；对齐失败按调用顺序兜底
    by_page: dict[int, dict] = {}
    for i, pd in enumerate(page_dicts or []):
        try:
            pn_1 = int((pd.get("metadata") or {}).get("page_number", i + 1))
            pn = pn_1 - 1
        except (TypeError, ValueError):
            pn = i
        by_page[pn] = pd

    for pn in wanted:
        native = native_texts.get(pn, "")
        pd = by_page.get(pn)
        if pd is None:
            out[pn] = PageParse(page_number=pn, backend="pymupdf4llm", clean=False,
                                coverage=0.0,
                                warnings=[f"pymupdf4llm 未返回第 {pn + 1} 页的结果"])
            continue
        blocks, cov, classes = _plain_blocks_from_page(pd, pn, native)
        clean = bool(blocks) and cov is not None and cov >= CLEAN_COVERAGE
        warnings: list[str] = []
        if not clean:
            if not blocks:
                warnings.append("pymupdf4llm 未产出任何文字块")
            else:
                warnings.append(f"markdown 与原生文字层覆盖率过低（{cov:.2f} < {CLEAN_COVERAGE}）")
        out[pn] = PageParse(page_number=pn, backend="pymupdf4llm", blocks=blocks,
                            confidence=(round(cov, 4) if cov is not None else None),
                            coverage=(round(cov, 4) if cov is not None else None),
                            clean=clean, warnings=warnings, classes=classes)
    return out


def _native_texts(pdf_path: PathLike, pages: list[int]) -> dict[int, str]:
    """原生文字层全文（校验基准；绝对不改写任何块 —— 要求 #5/#7）。"""
    out: dict[int, str] = {}
    try:
        with analyzer.document(pdf_path) as doc:
            total = int(doc.page_count)
            for pn in pages:
                if 0 <= pn < total:
                    try:
                        out[pn] = doc[pn].get_text("text") or ""
                    except Exception:  # noqa: BLE001 - 损坏页 → 空基准 → 必然回退原生
                        out[pn] = ""
    except Exception as exc:  # noqa: BLE001
        logger.warning("读取原生文字层失败（校验基准为空，将全部回退原生块）：%s", exc)
    return out


# ---------------------------------------------------------------------------
# docling —— 本地复杂版面回退（可选；缺席时绝不 crash）
# ---------------------------------------------------------------------------

_DOC_LABEL_KIND_MAP = {
    "page_header": "header", "page-header": "header",
    "page_footer": "footer", "page-footer": "footer",
    "page_number": "page_number", "caption": "caption",
}


class DoclingUnavailableError(RuntimeError):
    """docling 被显式选中但本地不可用 —— 消息自带可操作的安装指引。"""


def parse_page_with_docling(pdf_path: PathLike, page_number: int,
                            page_height_hint: float = 0.0) -> PageParse:
    """用 docling 解析**一页**（本地推理）。任何失败都变成 ``clean=False`` 的
    PageParse，由调用方回退原生块 —— docling 缺席/损坏永不打断流水线。"""
    info = docling_info(deep=True)
    if not info["available"]:
        return PageParse(page_number=page_number, backend="docling", clean=False,
                         coverage=0.0, warnings=[info.get("reason") or "docling 不可用"])
    try:
        with _capture_stdout() as noise:
            from docling.document_converter import DocumentConverter
            converter = DocumentConverter()
            result = converter.convert(str(pdf_path),
                                       page_range=(page_number + 1, page_number + 1))
            ddoc = result.document
            height = float(page_height_hint or 0.0)
            blocks: list = []
            for item in (getattr(ddoc, "texts", None) or []):
                text = str(getattr(item, "text", "") or "").strip()
                if not text:
                    continue
                label = str(getattr(item, "label", "text") or "text")
                bbox = None
                prov = getattr(item, "prov", None)
                if prov:
                    p0 = prov[0] if isinstance(prov, (list, tuple)) else prov
                    bb = getattr(p0, "bbox", None)
                    if bb is not None:
                        try:
                            l, t = float(bb.l), float(bb.t)
                            r, b = float(bb.r), float(bb.b)
                            # docling 用左上原点；PDF/PyMuPDF 用左下原点
                            if height > 0:
                                t, b = height - t, height - b
                            if r > l and b > t:
                                bbox = (l, min(t, b), r, max(t, b))
                        except (TypeError, ValueError):
                            bbox = None
                idx = len(blocks)
                blocks.append(models.TextBlock(
                    page_number=int(page_number),
                    block_id=models.TextBlock.make_block_id(page_number, idx),
                    original_text=text,
                    bbox=bbox,
                    confidence=None,
                    source_type="textlayer",
                    block_kind=_DOC_LABEL_KIND_MAP.get(label, "body"),
                    order_index=idx,
                    lang_hint=models.guess_lang(text),
                    parser="docling",
                ))
        _log_noise(noise, "docling")
    except Exception as exc:  # noqa: BLE001 - 本地推理失败 → 回退
        logger.warning("docling 解析第 %d 页失败：%s", page_number + 1, exc)
        return PageParse(page_number=page_number, backend="docling", clean=False,
                         coverage=0.0,
                         warnings=[f"docling 解析失败：{exc}"])
    native = (_native_texts(pdf_path, [page_number]).get(page_number, ""))
    pieces = [b.original_text for b in blocks]
    cov = coverage_ratio("\n".join(pieces), native) if pieces else 0.0
    if not blocks:
        return PageParse(page_number=page_number, backend="docling", blocks=[],
                         clean=False, coverage=round(cov, 4),
                         warnings=["docling 未产出任何文字块"])
    for b in blocks:
        b.confidence = round(cov, 4)
        b.parser_confidence = round(cov, 4)
    return PageParse(page_number=page_number, backend="docling", blocks=blocks,
                     confidence=round(cov, 4), coverage=round(cov, 4),
                     clean=cov >= CLEAN_COVERAGE,
                     classes=[str(getattr(t, "label", "")) for t in (getattr(ddoc, "texts", None) or [])])


# ---------------------------------------------------------------------------
# Self-test entry (run: python document_processing/page_parsers.py)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    say = lambda s: print(s, file=sys.stderr)  # noqa: E731
    say("# page_parsers.py self-test")
    for name, info in availability().items():
        say(f"#   {name:<12} installed={info['installed']!s:<5} "
            f"available={info['available']!s:<5} reason={info['reason']}")
    say(f"# markdown_to_text('## **标题**') = {markdown_to_text('## **标题**')!r}")
    say(f"# coverage('ABC', 'A B C') = {coverage_ratio('ABC', 'A B C'):.3f}")
    say(f"# anomaly = {make_anomaly(3, 'demo_reason', confidence=0.42)}")
