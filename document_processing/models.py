"""Data classes + JSON-lines event protocol for the document_processing pipeline.

**Pure stdlib on purpose.**  Every other module (server, CLI, subprocess entry,
OCR engines) imports this file, so it must never pull pymupdf / ebooklib /
rapidocr / openai.  Keep it that way.

Event protocol (DESIGN.md section 5.3): the pipeline subprocess talks to the
FastAPI server over **stdout only**, one JSON object per line.  The ``emit_*``
functions below are the *only* legal stdout writers; any stray ``print`` would
corrupt the protocol (diagnostics go to stderr via ``logging`` instead).
"""

from __future__ import annotations

import json
import re
import sys
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Optional

# ---------------------------------------------------------------------------
# Enumerations (single source of truth; storage/config validate against these)
# ---------------------------------------------------------------------------

BLOCK_KINDS = ("body", "header", "footer", "page_number", "caption", "unknown",
               "superseded")
# ★ "superseded"（R17）：`--ocr force` 时同一页会同时有文字层块与 OCR 块，两者都进
#   正文就会成对重复。删除或改写文字层块违反硬性要求 #5/#7，所以改成**改标注**：
#   被 OCR 取代的文字层块标为 superseded —— `body_only=True` 的读取路径
#   （iter_effective_book / paragraphs_from_db）会把它排除，但 original_text 与
#   该行记录都原样留在库里，把 block_kind 改回 'body' 即可完全回退。
PAGE_KINDS = ("text", "scanned", "mixed", "empty")
SOURCE_TYPES = ("textlayer", "ocr", "empty")
DOC_KINDS = ("text", "scanned", "mixed", "empty")
REVIEW_STATES = ("unreviewed", "in_progress", "approved", "flagged")
DOC_STATES = (
    "pending", "running", "awaiting_review", "building",
    "completed", "completed_with_warnings", "failed", "stopped",
)
OUTPUT_FORMATS = ("epub", "azw3", "mobi", "txt")
OCR_ENGINES = ("auto", "rapidocr", "pymupdf", "tesseract", "off", "force")
CHAPTER_MODES = ("auto", "bookmarks", "heuristics", "llm", "none")
# ★ 解析器路由（新增，全部可选；缺省值 == 旧版行为兼容）：
#   processing_profile —— 页面级路由立场：auto=按 analyzer 信号；
#     text=只取文字层（OCR 阶段整体不适用）；layout=复杂版面优先 Docling 回退；
#     scan=按扫描件处理（可强制走现有 OCR）。
#   parser_backend —— 文字层解析器：auto=可靠文字页用 pymupdf4llm（装了才用），
#     复杂/低置信页回退 docling（装了才用），映射不干净/依赖缺失一律退 legacy 原生块。
#   visual_mode —— 图像信息如实披露级别：ignore=完全不记录（旧默认）；
#     images=只登记图像区域元数据（不造任何文本）；structured=优先 Docling 结构化，
#     缺席时降级并告警。三档都绝不虚构 pipeline 不支持的视觉内容。
PROCESSING_PROFILES = ("auto", "text", "layout", "scan")
PARSER_BACKENDS = ("auto", "pymupdf4llm", "docling", "legacy")
VISUAL_MODES = ("ignore", "images", "structured")
# 解析异常严重级别（parse 事件 anomalies[].severity 的取值域）
ANOMALY_SEVERITIES = ("info", "warning", "error")
# Fixed pipeline order — checkpoints/resume rely on this exact sequence.
STAGES = (
    "analyze", "extract", "layout", "ocr", "order", "chapters",
    "proofread", "epub", "convert", "qc",
)

# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass
class TextBlock:
    """One recognized text block (from the PDF text layer or from OCR).

    ``original_text`` is IMMUTABLE once persisted (hard requirement #5):
    ``storage.insert_blocks`` uses ``INSERT OR IGNORE`` and the schema keeps
    human/LLM edits in the separate ``corrections`` table.
    """

    page_number: int                      # 0-based
    block_id: str                         # f"p{page_number:04d}b{idx:03d}"
    original_text: str
    bbox: Optional[tuple[float, float, float, float]] = None
    confidence: Optional[float] = None    # textlayer => 1.0
    source_type: str = "textlayer"        # SOURCE_TYPES
    ocr_engine: Optional[str] = None
    block_kind: str = "body"              # BLOCK_KINDS
    order_index: int = 0
    lang_hint: Optional[str] = None       # "zh" | "en" | "zh-tw" | None
    # ★ 可选解析器溯源（只存在于内存对象，**不入库**——to_row 列序契约不变，
    #   无需 DB 迁移；缺省 None 与旧数据/旧构造完全兼容）：
    parser: Optional[str] = None          # PARSER_BACKENDS 的实际产出者（"pymupdf4llm"/"docling"）；None=legacy 原生
    parser_confidence: Optional[float] = None  # 解析器自评 0..1（pymupdf4llm=与原生文字层的字符覆盖率）

    @staticmethod
    def make_block_id(page_number: int, idx: int) -> str:
        """Canonical block id format, shared by extractor/OCR/header_footer."""
        return f"p{int(page_number):04d}b{int(idx):03d}"

    def to_row(self, document_id: str, *, created_at: Optional[float] = None) -> tuple:
        """Flatten to the exact tuple consumed by ``storage.insert_blocks``.

        列序契约 —— 必须与 ``storage._SQL_INSERT_BLOCK`` 的列清单**逐位一致**，
        两处同步修改，否则静默错位：

        (document_id, page_number, block_id, original_text, bbox, confidence,
         source_type, ocr_engine, block_kind, order_index, lang_hint, created_at)
        """
        bbox_json = (
            None
            if self.bbox is None
            else json.dumps([float(x) for x in self.bbox], separators=(",", ":"))
        )
        return (
            document_id,                    # 1
            int(self.page_number),          # 2
            self.block_id,                  # 3
            self.original_text,             # 4  ★ immutable in DB ★
            bbox_json,                      # 5  json [x0,y0,x1,y1] | None
            self.confidence,                # 6
            self.source_type,               # 7
            self.ocr_engine,                # 8
            self.block_kind,                # 9
            int(self.order_index),          # 10
            self.lang_hint,                 # 11
            time.time() if created_at is None else float(created_at),  # 12
        )

    @staticmethod
    def parse_bbox(raw) -> Optional[tuple[float, float, float, float]]:
        """Inverse of ``to_row``'s bbox encoding (JSON ``[x0,y0,x1,y1]``).

        Tolerates ``None`` / ``''`` / an already-decoded sequence / malformed
        JSON, returning ``None`` in every unusable case — callers that need
        geometry (reading-order stitching, header/footer zoning) must treat
        ``None`` as "unknown", never as 0.
        """
        if raw is None:
            return None
        if isinstance(raw, str):
            raw = raw.strip()
            if not raw:
                return None
            try:
                raw = json.loads(raw)
            except (ValueError, TypeError):
                return None
        try:
            vals = [float(x) for x in raw]
        except (TypeError, ValueError):
            return None
        if len(vals) != 4:
            return None
        return (vals[0], vals[1], vals[2], vals[3])


@dataclass
class PageInfo:
    """Per-page classification produced by the analyze stage."""

    page_number: int
    page_kind: str                  # PAGE_KINDS
    char_count: int = 0             # printable chars in the text layer (CJK counts as 1)
    has_images: bool = False
    width: float = 0.0
    height: float = 0.0
    order_confidence: Optional[float] = None
    needs_review: bool = False      # True when layout/order is unreliable (DESIGN 7.3)


@dataclass
class Chapter:
    """A chapter (or front/back-matter section) of the rebuilt book."""

    title: str
    level: int = 1
    paragraphs: list[str] = field(default_factory=list)
    page_start: int = 0
    first_block: Optional[str] = None   # anchor "{page}:{block_id}"
    source: str = "heuristic"           # bookmark|heuristic|llm|manual|single

    def word_count(self) -> int:
        return sum(len(p) for p in self.paragraphs)


@dataclass
class DocumentMeta:
    """PDF metadata gathered by analyzer.get_metadata."""

    title: Optional[str] = None
    author: Optional[str] = None
    page_count: int = 0
    is_encrypted: bool = False
    has_bookmarks: bool = False
    toc_entries: int = 0
    bookmarks: list[tuple[int, str, int]] = field(default_factory=list)  # (level, title, page0)
    producer: Optional[str] = None
    creation_date: Optional[str] = None
    language: Optional[str] = None


@dataclass
class QcReport:
    """Quality-check summary persisted in ``qc_reports.report_json``."""

    score: int = 100                       # 0..100
    verdict: str = "pass"                  # pass | warn | fail
    checks: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, sort_keys=True)

    @classmethod
    def from_json(cls, raw: str) -> "QcReport":
        d = json.loads(raw)
        known = set(cls.__dataclass_fields__)  # tolerate future fields
        return cls(**{k: v for k, v in d.items() if k in known})


# ---------------------------------------------------------------------------
# Event protocol (DESIGN.md section 5.3) — the ONLY legal stdout writers
# ---------------------------------------------------------------------------


def emit_event(event: str, **data: Any) -> None:
    """Print one protocol line.  json.dumps + flush so the parent pipe sees it
    immediately (subprocess pipes are block-buffered without flush)."""
    print(json.dumps({"event": event, **data}, ensure_ascii=False), flush=True)


def emit_stage(stage: str, state: str, total: Optional[int] = None) -> None:
    emit_event("stage", stage=stage, state=state, total=total)


def emit_progress(
    stage: str, done: int, total: int,
    rate: Optional[float] = None, msg: Optional[str] = None,
) -> None:
    emit_event("progress", stage=stage, done=done, total=total, rate=rate, msg=msg)


def emit_log(msg: str, level: str = "info") -> None:
    emit_event("log", level=level, msg=msg)


def emit_page(
    page_number: int, state: str, blocks: int = 0,
    confidence: Optional[float] = None, needs_review: bool = False,
    chars: int = 0,
) -> None:
    emit_event(
        "page", page_number=page_number, state=state, blocks=blocks,
        confidence=confidence, needs_review=needs_review, chars=chars,
    )


def emit_qc(report: QcReport) -> None:
    emit_event("qc", report=asdict(report))


def emit_result(outputs: list[dict], **extra: Any) -> None:
    """``result`` 事件。``extra`` 只允许**附加**键（如 ``parse`` 解析器路由报告），
    ``outputs`` 的形状永不改变 —— job_manager/前端只认 ``outputs``。"""
    emit_event("result", outputs=list(outputs), **extra)


def emit_await_review(msg: str, pages_flagged: int = 0) -> None:
    emit_event("await_review", msg=msg, pages_flagged=pages_flagged)


def emit_fatal(msg: str, stage: Optional[str] = None) -> None:
    emit_event("fatal", msg=msg, stage=stage)


# ---------------------------------------------------------------------------
# Shared text utilities (pure, stdlib; live here to avoid import cycles)
# ---------------------------------------------------------------------------

_WS_RE = re.compile(r"\s")
# ★ 数字「串」→ 单个 '#'，不是逐字符替换 ★
# 逐字符会让 '- 7 -' -> '-#-' 而 '- 105 -' -> '-###-'，几百页的书会把同一个
# 页脚模式拆成 2~3 组，跨页重复率永远达不到 min_ratio，detect_header_footer
# 直接失效（页眉页脚漏判 -> 混进正文）。改成 \d+ 后所有页码归一到同一模式。
_DIGIT_RE = re.compile(r"[0-9]+")


def _is_cjk_char(ch: str) -> bool:
    """CJK ideographs (incl. ext-A, compat), kana, CJK punctuation/fullwidth."""
    o = ord(ch)
    return (
        0x3000 <= o <= 0x303F     # CJK punctuation 。、（）
        or 0x3040 <= o <= 0x30FF  # hiragana + katakana
        or 0x3400 <= o <= 0x4DBF  # ext A
        or 0x4E00 <= o <= 0x9FFF  # unified
        or 0xF900 <= o <= 0xFAFF  # compatibility ideographs
        or 0xFF00 <= o <= 0xFF60  # fullwidth forms
        or 0x20000 <= o <= 0x2FA1F  # ext B..F
    )


def cjk_ratio(text: str) -> float:
    """Share of non-whitespace chars that are CJK, 0.0..1.0 (empty => 0.0)."""
    chars = [c for c in (text or "") if not c.isspace()]
    if not chars:
        return 0.0
    hit = sum(1 for c in chars if _is_cjk_char(c))
    return hit / len(chars)


def guess_lang(text: str) -> Optional[str]:
    """Very coarse language hint used for ``lang_hint`` columns."""
    if not text or not text.strip():
        return None
    return "zh" if cjk_ratio(text) > 0.2 else "en"


def normalize_for_match(text: str) -> str:
    """Canonical form for header/footer pattern comparison (DESIGN 7.4):
    each *run* of digits -> one '#', remove ALL whitespace, lowercase.

    ``'- 7 -'`` and ``'- 105 -'`` both become ``'-#-'`` so a running footer is
    seen as one pattern across hundreds of pages.
    """
    s = _DIGIT_RE.sub("#", text or "")
    s = _WS_RE.sub("", s)
    return s.lower()


# Accepted page-number shapes: '12' / '- 12 -' / '— 12 —' / '第12页' /
# '第 12 页' / 'Page 12' / 'P.12' / '-12-' / '12 / 340' / '12页'.
_PAGE_NUMBER_PATTERNS = (
    re.compile(r"\d{1,5}"),                                        # 12
    re.compile(r"[-–—~·.]{1,2}\s*\d{1,5}\s*[-–—~·.]{1,2}"),        # - 12 -, — 12 —, -12-
    re.compile(r"第\s*\d{1,5}\s*[页頁节節卷章]"),                    # 第12页 / 第 12 页
    re.compile(r"\d{1,5}\s*[页頁]"),                               # 12页
    re.compile(r"[pP](?:age)?\.?\s*\d{1,5}"),                      # Page 12 / P.12 / p 12
    re.compile(r"\d{1,5}\s*/\s*\d{1,5}"),                          # 12 / 340
)


def is_page_number_line(text: str) -> bool:
    """True when *text* (a single line/short block) looks like a bare page
    number.  Only used to TAG blocks (block_kind='page_number') — blocks are
    never deleted (hard requirement #7)."""
    s = re.sub(r"\s+", " ", (text or "").strip())
    if not s:
        return False
    return any(p.fullmatch(s) for p in _PAGE_NUMBER_PATTERNS)


# ---------------------------------------------------------------------------
# Self-test entry (run: python document_processing/models.py)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    print("# models.py self-test", file=sys.stderr)
    print(f"# STAGES = {len(STAGES)} stages: {', '.join(STAGES)}", file=sys.stderr)
    print(f"# PARSER_BACKENDS = {PARSER_BACKENDS}; PROCESSING_PROFILES = {PROCESSING_PROFILES}; "
          f"VISUAL_MODES = {VISUAL_MODES}", file=sys.stderr)
    tb_prov = TextBlock(page_number=0, block_id="p0000b000", original_text="x",
                        parser="pymupdf4llm", parser_confidence=0.99)
    assert tb_prov.to_row("d")[3] == "x" and len(tb_prov.to_row("d")) == 12
    assert TextBlock(page_number=0, block_id="b", original_text="y").parser is None
    print("# TextBlock 溯源字段缺省 None、to_row 列数不变 ✓", file=sys.stderr)
    samples = ["12", "- 12 -", "— 12 —", "第12页", "第 12 页", "Page 12", "P.12", "-12-",
               "第三章 启程", "hello world"]
    for s in samples:
        print(f"#   is_page_number_line({s!r:>16}) = {is_page_number_line(s)}", file=sys.stderr)
    tb = TextBlock(page_number=3, block_id=TextBlock.make_block_id(3, 7),
                   original_text="示例文本", bbox=(0.0, 1.0, 2.0, 3.0),
                   confidence=0.98, source_type="ocr", ocr_engine="rapidocr")
    print(f"# to_row -> {tb.to_row('demo-doc')}", file=sys.stderr)
    print(f"# normalize_for_match('Page 12') = {normalize_for_match('Page 12')!r}", file=sys.stderr)
    # stdout 只允许协议 JSON 行：
    emit_log("models.py 自测事件", level="info")
    emit_page(3, "ocr_done", blocks=1, confidence=0.98, needs_review=False, chars=4)
    print("# (上面两行 stdout 即协议样例)", file=sys.stderr)
