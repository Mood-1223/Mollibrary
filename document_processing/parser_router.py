"""Page-level parser routing: which backend extracts which page's text layer.

决策只吃**已有信号**（analyzer 的 PageInfo、历史 order_confidence、能力探测），
绝不重开第三遍 PDF。产出 :class:`RouteDecision`（backend + reason），由
pipeline 的 extract 阶段执行；scanned 页在这里被路由给**现有 OCR 阶段**
（auto 档 OCR 只用于 scanned/no-text 页 —— 任务口径）。

降级纪律（任务书）：docling 显式选中 → validate() 已拦截缺席；auto/layout/
structured 在 docling 缺席时**降级 + 警告 + anomaly**，永不中断；pymupdf4llm
缺席/映射不干净 → legacy 原生块（几何与阅读顺序随之保留）。
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import Any, Optional

try:
    from . import models, page_parsers, reading_order
except ImportError:  # 直接以脚本方式运行
    import models  # type: ignore[no-redef]
    import page_parsers  # type: ignore[no-redef]
    import reading_order  # type: ignore[no-redef]


@dataclass
class RouteDecision:
    """One page's extract-stage verdict."""

    backend: str          # "pymupdf4llm" | "docling" | "legacy" | "ocr"
    reason: str
    #: 决策即降级时（想要 A、实际给了 B），调用方据此补一条 anomaly
    degraded: bool = False
    wanted_backend: Optional[str] = None


class ParserRouter:
    """``cfg.processing_profile × cfg.parser_backend × cfg.visual_mode`` 的路由器。"""

    def __init__(self, cfg: Any, availability: Optional[dict[str, dict]] = None) -> None:
        self.profile = str(getattr(cfg, "processing_profile", "auto") or "auto")
        self.backend = str(getattr(cfg, "parser_backend", "auto") or "auto")
        self.visual = str(getattr(cfg, "visual_mode", "ignore") or "ignore")
        self.avail = availability if availability is not None else page_parsers.availability(cfg)

    # -- helpers ------------------------------------------------------------

    def _installed(self, backend: str) -> bool:
        info = self.avail.get(backend) or {}
        return bool(info.get("available"))

    def docling_unavailable_reason(self) -> str:
        return (self.avail.get("docling") or {}).get("reason") or "docling 不可用"

    def wants_docling_fallback(self) -> bool:
        """auto/layout 档 + structured 模式都想在「复杂/低置信页」上用 docling。"""
        if self.backend == "docling":
            return True
        if self.backend in ("legacy", "pymupdf4llm"):
            return False          # 显式指定单一解析器：不做 docling 回退
        return self.profile in ("auto", "layout") or self.visual == "structured"

    # -- routing ------------------------------------------------------------

    def route_extract_page(self, page: Any) -> RouteDecision:
        """文字层页（page_kind ∈ text/mixed）该由谁提取。scanned/empty 不走这里。"""
        kind = str(getattr(page, "page_kind", "text") or "text")
        order_conf = getattr(page, "order_confidence", None)
        low_confidence = (order_conf is not None
                          and reading_order.needs_review(order_conf))
        complex_page = bool(getattr(page, "has_images", False)) or kind == "mixed"

        # -- 显式 backend：pymupdf4llm / legacy / docling --------------------
        if self.backend == "legacy":
            return RouteDecision("legacy", "parser_backend=legacy（显式指定原生提取）")
        if self.backend == "pymupdf4llm":
            if self._installed("pymupdf4llm"):
                return RouteDecision("pymupdf4llm", "parser_backend=pymupdf4llm（显式指定）")
            return RouteDecision("legacy", "parser_backend=pymupdf4llm 但未安装，降级原生提取",
                                 degraded=True, wanted_backend="pymupdf4llm")
        if self.backend == "docling":
            # validate() 已在缺席时拦下；这里只是防御（如安装损坏）
            if self._installed("docling"):
                return RouteDecision("docling", "parser_backend=docling（显式指定）")
            return RouteDecision("legacy", "parser_backend=docling 但本地不可用，降级原生提取",
                                 degraded=True, wanted_backend="docling")

        # -- auto ------------------------------------------------------------
        # 低置信页 / layout 档的复杂页 / structured 模式的带图页 → docling 优先
        if self.wants_docling_fallback() and (low_confidence or
                                              (complex_page and (self.profile == "layout" or self.visual == "structured"))):
            why = ("阅读顺序置信度偏低" if low_confidence
                   else "复杂版面（" + ("profile=layout" if self.profile == "layout" else "visual_mode=structured") + "）")
            if self._installed("docling"):
                return RouteDecision("docling", f"{why}，路由到 docling 结构化解析")
            # 缺席 → 降级（每页一条 degraded 决策，pipeline 据此写 anomaly）：
            fallback = "pymupdf4llm" if self._installed("pymupdf4llm") else "legacy"
            return RouteDecision(fallback, f"{why}，docling 未安装，降级为 {fallback} 提取",
                                 degraded=True, wanted_backend="docling")
        # 其余文字页：pymupdf4llm 可用即首选（「可靠文字层页面的 fast primary」）
        if self._installed("pymupdf4llm"):
            return RouteDecision("pymupdf4llm", "auto：文字层页交给 pymupdf4llm（映射不干净会回退原生块）")
        return RouteDecision("legacy", "auto：pymupdf4llm 未安装，使用原生文字层提取",
                             degraded=True, wanted_backend="pymupdf4llm")

    def route_ocr_targets(self, pages: list[Any], ocr_mode: str) -> tuple[list[Any], str]:
        """OCR 阶段的目标页集合（不动 engine 选择，只改「哪些页需要 OCR」）。

        * ``force`` —— 全部页（原行为，supersede 语义在 order 阶段）。
        * ``scan`` 档 —— scanned + mixed + 有图的 empty 页（即使 ``--ocr off``
          也强制，仅改目标、不改引擎；``off`` 时引擎侧仍会 DEFERRED 并告警）。
        * 其余（auto 档）—— scanned + mixed（原行为：auto 档 OCR 只用于
          scanned/no-text 页）。
        """
        profile = self.profile
        if ocr_mode == "force":
            return list(pages), "ocr=force"
        if profile == "scan":
            targets = [p for p in pages
                       if str(getattr(p, "page_kind", "")) in ("scanned", "mixed")
                       or (str(getattr(p, "page_kind", "")) == "empty"
                           and bool(getattr(p, "has_images", False)))]
            return targets, "processing_profile=scan（扫描件档：无文字层页全部 OCR）"
        return [p for p in pages if str(getattr(p, "page_kind", "")) in ("scanned", "mixed")], "auto"


# ---------------------------------------------------------------------------
# Self-test entry (run: python document_processing/parser_router.py)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    say = lambda s: print(s, file=sys.stderr)  # noqa: E731
    say("# parser_router.py self-test")

    class _Cfg:
        processing_profile = "auto"
        parser_backend = "auto"
        visual_mode = "ignore"

    class _Page:
        def __init__(self, kind, conf=None, images=False):
            self.page_kind, self.order_confidence, self.has_images = kind, conf, images

    avail_no_docling = page_parsers.availability()
    r = ParserRouter(_Cfg(), avail_no_docling)
    say(f"# text 页      → {r.route_extract_page(_Page('text')).backend}")
    targets, why = r.route_ocr_targets([_Page('scanned')], 'auto')
    say(f"# scanned 页   → OCR 阶段目标 {len(targets)} 页（{why}）")
    cfg_layout = type("_C2", (), {"processing_profile": "layout", "parser_backend": "auto",
                                  "visual_mode": "ignore"})()
    d = ParserRouter(cfg_layout, avail_no_docling).route_extract_page(_Page("mixed", images=True))
    say(f"# layout+mixed → {d.backend}（docling 缺席降级：{d.degraded}）")
