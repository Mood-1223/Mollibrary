"""Focused tests for the parser routing slice (pymupdf4llm / docling / legacy).

Covers: config validation & defaults for processing_profile / parser_backend /
visual_mode, TextBlock provenance backward-compat, availability probing with
docling absent, pymupdf4llm mapping validation (clean vs fallback to native
blocks), page-level routing (native text vs scanned→OCR), auto-mode never
pausing on low confidence, anomaly schema, and the additive capability /
parse_info API surfaces.

**Offline contract:** fixtures only, no OCR run (engine stubbed where needed),
no network, no docling install.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sqlite3
from pathlib import Path

import pytest

from document_processing import extractor, models, page_parsers, pipeline, storage
from document_processing import parser_router
from document_processing.config import DocConfig

pytestmark = [
    pytest.mark.filterwarnings("ignore::UserWarning"),
    pytest.mark.filterwarnings("ignore::FutureWarning"),
]

DOC = "parser-doc"
#: 与 test_doc_pipeline 同一口径：事件名白名单是冻结契约
PROTOCOL_EVENTS = frozenset({
    "stage", "progress", "log", "page", "qc", "await_review", "result", "fatal",
})
ANOMALY_KEYS = {"page", "reason", "severity", "chosen_backend", "confidence",
                "suggested_action"}
DOCLING_INSTALLED = importlib.util.find_spec("docling") is not None


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def make_cfg(root: Path, pdf: str, **kw) -> DocConfig:
    defaults = dict(pdf=str(pdf), doc_root=str(root / "library"), doc_id=DOC,
                    formats=["epub"], ocr="off")
    defaults.update(kw)
    return DocConfig(**defaults)


def run_capture(cfg: DocConfig) -> tuple[int, list[dict]]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = pipeline.run(cfg)
    events = []
    for line in buf.getvalue().splitlines():
        if not line.strip():
            continue
        assert line.lstrip().startswith("{"), f"stdout 混入非协议行：{line!r}"
        events.append(json.loads(line))
    return code, events


def stage_events(events: list[dict]) -> dict[str, str]:
    out: dict[str, str] = {}
    for ev in events:
        if ev["event"] == "stage":
            out[ev["stage"]] = ev["state"]
    return out


def logs(events: list[dict], level: str | None = None) -> list[str]:
    return [e["msg"] for e in events
            if e["event"] == "log" and (level is None or e.get("level") == level)]


def parse_reports(events: list[dict]) -> list[dict]:
    """解析报告挂在 result 事件的附加键 ``parse`` 上（协议白名单不扩名）。"""
    return [e["parse"] for e in events
            if e["event"] == "result" and isinstance(e.get("parse"), dict)]


def open_conn(cfg: DocConfig) -> sqlite3.Connection:
    return storage.open_db(cfg.db_path())


class Page:
    """Minimal PageInfo stand-in for router tests."""

    def __init__(self, kind, conf=None, images=False, number=0):
        self.page_number = number
        self.page_kind = kind
        self.order_confidence = conf
        self.has_images = images


# ---------------------------------------------------------------------------
# 1. config：缺省 / 校验 / 序列化 / 旧客户端兼容
# ---------------------------------------------------------------------------


def test_new_options_defaults_are_old_behaviour():
    cfg = DocConfig()
    assert cfg.processing_profile == "auto"
    assert cfg.parser_backend == "auto"
    assert cfg.visual_mode == "ignore"
    assert models.PROCESSING_PROFILES == ("auto", "text", "layout", "scan")
    assert models.PARSER_BACKENDS == ("auto", "pymupdf4llm", "docling", "legacy")
    assert models.VISUAL_MODES == ("ignore", "images", "structured")
    assert models.ANOMALY_SEVERITIES == ("info", "warning", "error")


def test_invalid_parser_options_rejected():
    cfg = DocConfig(pdf="x.pdf", processing_profile="nuclear",
                    parser_backend="gpt", visual_mode="3d")
    msgs = " | ".join(cfg.validate())
    assert "processing_profile" in msgs
    assert "parser_backend" in msgs
    assert "visual_mode" in msgs


def test_config_json_roundtrip_with_new_keys(tmp_path):
    cfg = make_cfg(tmp_path, "book.pdf", processing_profile="layout",
                   parser_backend="pymupdf4llm", visual_mode="images")
    cfg.doc_id = DOC
    snap = tmp_path / "cfg.json"
    cfg.save(snap)
    loaded = DocConfig.load(snap)
    assert loaded.processing_profile == "layout"
    assert loaded.parser_backend == "pymupdf4llm"
    assert loaded.visual_mode == "images"
    d = cfg.to_dict()
    assert d["processing_profile"] == "layout"


def test_old_payload_without_new_keys_still_loads():
    cfg = DocConfig.from_dict({"pdf": "book.pdf", "formats": ["epub"],
                               "future_unknown_key": 1})
    assert cfg.processing_profile == "auto"
    assert cfg.parser_backend == "auto"
    assert cfg.visual_mode == "ignore"


@pytest.mark.skipif(DOCLING_INSTALLED, reason="docling 已安装，缺席路径不适用")
def test_explicit_docling_fails_actionably(monkeypatch, tmp_path):
    pdf = tmp_path / "book.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    monkeypatch.setattr("document_processing.config._docling_installed", lambda: False)
    cfg = DocConfig(pdf=str(pdf), parser_backend="docling")
    msgs = cfg.validate()
    assert any("docling" in m and "pip install docling" in m for m in msgs), msgs
    # auto 档绝不因 docling 缺席而报错（只降级）
    assert DocConfig(pdf=str(pdf), processing_profile="layout").validate() == []


def test_docling_selected_ok_when_installed(monkeypatch, tmp_path):
    pdf = tmp_path / "book.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    monkeypatch.setattr("document_processing.config._docling_installed", lambda: True)
    cfg = DocConfig(pdf=str(pdf), parser_backend="docling")
    assert not [m for m in cfg.validate() if "docling" in m]


# ---------------------------------------------------------------------------
# 2. models：TextBlock 溯源字段向后兼容（无 DB 迁移）
# ---------------------------------------------------------------------------


def test_textblock_provenance_backward_compatible():
    b = models.TextBlock(page_number=1, block_id="p0001b000", original_text="t",
                         bbox=(0, 0, 1, 1), confidence=1.0, source_type="textlayer")
    assert b.parser is None and b.parser_confidence is None
    row = b.to_row("doc")
    assert len(row) == 12                       # to_row 列序契约不变
    assert not any(isinstance(v, dict) for v in row)
    # json/asdict 往返带溯源字段
    b2 = models.TextBlock(page_number=1, block_id="p0001b001", original_text="x",
                          parser="pymupdf4llm", parser_confidence=0.97)
    from dataclasses import asdict
    d = asdict(b2)
    assert d["parser"] == "pymupdf4llm" and d["parser_confidence"] == 0.97
    json.dumps(d, ensure_ascii=False)           # 可序列化


# ---------------------------------------------------------------------------
# 3. page_parsers：能力探测 / markdown 剥离 / 覆盖率 / anomaly
# ---------------------------------------------------------------------------


def test_availability_probes_are_lazy_and_actionable():
    avail = page_parsers.availability()
    assert set(avail) == {"pymupdf4llm", "docling", "legacy", "ocr"}
    assert avail["pymupdf4llm"]["installed"] is True
    assert avail["pymupdf4llm"]["available"] is True
    assert avail["legacy"]["available"] is True
    if not DOCLING_INSTALLED:
        info = avail["docling"]
        assert info["installed"] is False and info["available"] is False
        assert "pip install docling" in (info["reason"] or "")
    # 每个能力对象都带前端要用的字段
    for name, info in avail.items():
        assert {"installed", "available", "version", "reason", "role"} <= set(info), name


def test_markdown_to_text_strips_markup_not_content():
    assert page_parsers.markdown_to_text("## **第一章**") == "第一章"
    assert page_parsers.markdown_to_text("![图](x.png)正文") == " 正文"
    assert page_parsers.markdown_to_text("[链接文字](http://x)") == "链接文字"
    assert "|" not in page_parsers.markdown_to_text("| a | b |\n|---|---|\n| 1 | 2 |")
    assert "字" in page_parsers.markdown_to_text("*字*")


def test_coverage_ratio_whitespace_insensitive():
    assert page_parsers.coverage_ratio("ABC", "A B C") == 1.0
    assert page_parsers.coverage_ratio("", "abc") == 0.0
    assert page_parsers.coverage_ratio("abc", "xyz") == 0.0
    assert 0.0 < page_parsers.coverage_ratio("共同部分", "共同部分加别的内容") < 1.0


def test_make_anomaly_schema():
    a = page_parsers.make_anomaly(3, "demo", severity="info",
                                  chosen_backend="pymupdf4llm", confidence=0.5,
                                  suggested_action="do x")
    assert set(a) == ANOMALY_KEYS
    assert a["page"] == 3 and a["severity"] == "info"
    bad = page_parsers.make_anomaly(1, "r", severity="bogus")
    assert bad["severity"] == "warning"         # 非法级别回落，绝不外泄坏形状


def test_parse_pymupdf4llm_fixture_clean_and_provenanced(sample_text_pdf, capsys):
    pages = [1, 2]
    result = page_parsers.parse_pages_with_pymupdf4llm(sample_text_pdf, pages)
    out = capsys.readouterr().out
    assert out == "", f"stdout 被解析器污染（协议破坏）：{out[:120]!r}"
    assert set(result) == set(pages)
    for pn, pp in result.items():
        assert pp.clean is True
        assert pp.coverage is not None and pp.coverage >= page_parsers.CLEAN_COVERAGE
        assert pp.blocks, f"第 {pn} 页没有产出块"
        for b in pp.blocks:
            assert b.parser == "pymupdf4llm"
            assert b.parser_confidence == b.confidence
            assert b.source_type == "textlayer"
            assert "**" not in b.original_text and "\n#" not in b.original_text
            assert b.bbox is not None           # 几何保留
        assert pp.classes, "结构标注（class）应随块保留"


def test_parse_pymupdf4llm_absent_degrades_without_crash(sample_text_pdf, monkeypatch):
    monkeypatch.setattr(page_parsers, "pymupdf4llm_info", lambda **k: {
        "installed": False, "available": False, "version": None,
        "reason": "pymupdf4llm 未安装", "role": "x"})
    result = page_parsers.parse_pages_with_pymupdf4llm(sample_text_pdf, [0])
    assert result[0].clean is False
    assert result[0].blocks == []
    assert result[0].warnings and "未安装" in result[0].warnings[0]


# ---------------------------------------------------------------------------
# 4. parser_router：页级路由决策
# ---------------------------------------------------------------------------


def _avail(p4llm=True, docling=False):
    return {
        "pymupdf4llm": {"available": p4llm, "reason": None if p4llm else "未安装"},
        "docling": {"available": docling, "reason": None if docling else "未安装"},
        "legacy": {"available": True, "reason": None},
        "ocr": {"available": True, "reason": None},
    }


def test_router_auto_routes_reliable_text_pages_to_pymupdf4llm():
    r = parser_router.ParserRouter(DocConfig(), _avail())
    d = r.route_extract_page(Page("text", number=1))
    assert d.backend == "pymupdf4llm" and not d.degraded
    d = r.route_extract_page(Page("text", number=2))
    assert d.backend == "pymupdf4llm"


def test_router_legacy_explicit_never_routes_to_parsers():
    r = parser_router.ParserRouter(DocConfig(parser_backend="legacy"), _avail())
    assert r.route_extract_page(Page("text")).backend == "legacy"


def test_router_pymupdf4llm_unavailable_degrades_to_native():
    r = parser_router.ParserRouter(DocConfig(), _avail(p4llm=False))
    d = r.route_extract_page(Page("text"))
    assert d.backend == "legacy" and d.degraded


def test_router_layout_profile_wants_docling_but_degrades_when_absent():
    cfg = DocConfig(processing_profile="layout")
    r = parser_router.ParserRouter(cfg, _avail(p4llm=True, docling=False))
    d = r.route_extract_page(Page("mixed", images=True))
    assert d.backend == "pymupdf4llm" and d.degraded and d.wanted_backend == "docling"
    # docling 可用时才是 docling
    r2 = parser_router.ParserRouter(cfg, _avail(p4llm=True, docling=True))
    assert r2.route_extract_page(Page("mixed", images=True)).backend == "docling"


def test_router_explicit_docling_unavailable_degrades_defensively():
    r = parser_router.ParserRouter(DocConfig(parser_backend="docling"),
                                   _avail(docling=False))
    d = r.route_extract_page(Page("text"))
    assert d.backend == "legacy" and d.degraded


def test_router_auto_uses_docling_for_low_confidence_pages():
    r = parser_router.ParserRouter(DocConfig(), _avail(p4llm=True, docling=True))
    d = r.route_extract_page(Page("text", conf=0.2))
    assert d.backend == "docling"


def test_router_visual_structured_prefers_docling_for_image_pages():
    cfg = DocConfig(visual_mode="structured")
    r = parser_router.ParserRouter(cfg, _avail(docling=True))
    assert r.route_extract_page(Page("text", images=True)).backend == "docling"
    # 缺席 → 降级 + 想要 docling 的痕迹（anomaly 的来源）
    r2 = parser_router.ParserRouter(cfg, _avail(docling=False))
    d = r2.route_extract_page(Page("text", images=True))
    assert d.degraded and d.wanted_backend == "docling"


def test_router_ocr_targets_auto_vs_scan():
    pages = [Page("scanned", number=0), Page("mixed", number=1),
             Page("empty", number=2, images=True), Page("empty", number=3),
             Page("text", number=4)]
    auto = parser_router.ParserRouter(DocConfig())
    targets, _ = auto.route_ocr_targets(pages, "auto")
    assert [p.page_kind for p in targets] == ["scanned", "mixed"]
    scan = parser_router.ParserRouter(DocConfig(processing_profile="scan"))
    targets, _ = scan.route_ocr_targets(pages, "auto")
    assert [p.page_kind for p in targets] == ["scanned", "mixed", "empty"]
    targets, _ = scan.route_ocr_targets(pages, "off")
    assert [p.page_kind for p in targets] == ["scanned", "mixed", "empty"]  # off 也强制


# ---------------------------------------------------------------------------
# 5. pipeline：auto 全程不阻塞 / 回退原生块 / anomaly 形状 / native vs scan
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def text_pdf():
    p = Path(__file__).resolve().parent / "fixtures" / "sample_text.pdf"
    if not p.is_file():
        pytest.skip(f"测试夹具缺失: {p}")
    return str(p)


@pytest.fixture(scope="module")
def scanned_pdf():
    p = Path(__file__).resolve().parent / "fixtures" / "sample_scanned.pdf"
    if not p.is_file():
        pytest.skip(f"测试夹具缺失: {p}")
    return str(p)


@pytest.fixture(scope="module")
def auto_built(tmp_path_factory, text_pdf):
    root = tmp_path_factory.mktemp("parser-auto")
    code, events = run_capture(make_cfg(root, text_pdf))
    return {"root": root, "code": code, "events": events, "pdf": text_pdf}


def test_auto_pipeline_completes_and_reports_routing(auto_built):
    code, events = auto_built["code"], auto_built["events"]
    assert code == 0, events
    for ev in events:
        assert ev["event"] in PROTOCOL_EVENTS, ev   # 协议白名单没有被破坏
    assert "await_review" not in {e["event"] for e in events}
    reports = parse_reports(events)
    assert reports, "result 事件缺少 parse 解析报告"
    report = reports[-1]
    assert report["processing_profile"] == "auto"
    assert report["parser_backend"] == "auto"
    assert report["counts"].get("pymupdf4llm", 0) >= 1
    assert report["counts"].get("ocr_routed", 0) == 0   # 纯文字层夹具没有扫描页
    conn = open_conn(make_cfg(auto_built["root"], auto_built["pdf"]))
    try:
        doc = storage.get_document(conn, DOC)
        assert doc["state"] in ("completed", "completed_with_warnings")
        assert doc["state"] != "awaiting_review"
        assert storage.block_count(conn, DOC) > 0
    finally:
        conn.close()


def test_auto_fallback_to_native_blocks_when_mapping_unclean(tmp_path, text_pdf,
                                                             monkeypatch):
    from document_processing.page_parsers import PageParse
    seen: list[list[int]] = []

    def fake_parse(pdf_path, pages, native_texts=None):
        seen.append(list(pages))
        return {pn: PageParse(page_number=pn, backend="pymupdf4llm", blocks=[],
                              coverage=0.4, clean=False,
                              warnings=["markdown 与原生文字层覆盖率过低"])
                for pn in pages}

    monkeypatch.setattr(page_parsers, "parse_pages_with_pymupdf4llm", fake_parse)
    cfg = make_cfg(tmp_path, text_pdf)
    code, events = run_capture(cfg)
    assert code == 0, events
    assert seen and seen[0], "pymupdf4llm 没有被当作首选路由"
    reports = parse_reports(events)
    assert reports and reports[-1]["fallbacks"], "映射不干净却没回退"
    fb = reports[-1]["fallbacks"][0]
    assert {"page", "from", "to", "reason"} <= set(fb)
    assert any("降级" in m or "回退" in m for m in logs(events, "warn"))
    # 回退后库里必须是**原生块**（逐字符等于 extractor 的产物；要求 #5）
    conn = open_conn(cfg)
    try:
        for pn in (1, 2):
            native = extractor.extract_page_blocks(text_pdf, pn)
            rows = storage.page_blocks(conn, DOC, pn)
            assert len(rows) == len(native)
            for row, nb in zip(rows, native):
                assert row["original_text"] == nb.original_text
                assert row["confidence"] == 1.0
    finally:
        conn.close()


def test_anomaly_schema_from_pipeline(auto_built):
    reports = parse_reports(auto_built["events"])
    anomalies = reports[-1].get("anomalies") or []
    for a in anomalies:
        assert set(a) == ANOMALY_KEYS, a
        assert a["severity"] in models.ANOMALY_SEVERITIES
        assert isinstance(a["page"], int)


def test_scanned_pages_route_to_ocr_and_never_block(tmp_path, scanned_pdf):
    cfg = make_cfg(tmp_path, scanned_pdf)          # auto 档 + ocr off
    code, events = run_capture(cfg)
    assert code == 0, events
    assert "await_review" not in {e["event"] for e in events}
    report = parse_reports(events)[-1]
    conn = open_conn(cfg)
    try:
        page_count = storage.get_document(conn, DOC)["page_count"]
    finally:
        conn.close()
    assert report["counts"].get("ocr_routed") == page_count
    assert report["counts"].get("pymupdf4llm", 0) == 0  # 扫描页绝不走文字层解析器
    assert stage_events(events)["ocr"] == "skip"
    assert any("识别文本" in m for m in logs(events, "warn"))


def test_profile_text_skips_ocr_and_flags_omitted_scans(tmp_path, scanned_pdf):
    cfg = make_cfg(tmp_path, scanned_pdf, processing_profile="text")
    code, events = run_capture(cfg)
    assert code == 0, events
    assert stage_events(events)["ocr"] == "skip"
    assert any("processing_profile=text" in m for m in logs(events))
    report = parse_reports(events)[-1]
    assert report["processing_profile"] == "text"
    reasons = {a["reason"] for a in report["anomalies"]}
    assert "profile_text_omits_scanned_page" in reasons


def test_profile_scan_overrides_ocr_off(tmp_path, scanned_pdf, monkeypatch):
    # 不跑真 OCR：把引擎探测定格为「没有引擎」，只验证目标集合与告警路径
    import document_processing.ocr_engine as ocr_engine
    monkeypatch.setattr(ocr_engine, "get_engine", lambda cfg: None)
    monkeypatch.setattr("document_processing.pipeline.lazy_layer",
                        lambda name: ocr_engine if name == "ocr_engine" else None)
    cfg = make_cfg(tmp_path, scanned_pdf, processing_profile="scan", ocr="off")
    code, events = run_capture(cfg)
    assert code == 0, events
    assert any("processing_profile=scan" in m and "--ocr off" in m
               for m in logs(events)), events
    assert any("OCR 引擎" in m or "OCR 阶段" in m for m in logs(events, "warn"))


def test_auto_keeps_native_block_text_but_reports_pymupdf4llm(tmp_path, text_pdf):
    """auto 档：库里的文字层块必须逐字符等于原生提取（既有契约），同时解析
    报告如实显示 pymupdf4llm 是选中的后端（溯源只在内存对象上）。"""
    cfg = make_cfg(tmp_path, text_pdf)
    code, events = run_capture(cfg)
    assert code == 0, events
    report = parse_reports(events)[-1]
    assert report["counts"].get("pymupdf4llm", 0) >= 1
    conn = open_conn(cfg)
    try:
        for pn in range(0, 4):
            native = extractor.extract_page_blocks(text_pdf, pn)
            rows = storage.page_blocks(conn, DOC, pn)
            assert [r["original_text"] for r in rows] == \
                   [b.original_text for b in native]
    finally:
        conn.close()


def test_explicit_pymupdf4llm_adopts_parser_blocks(tmp_path, text_pdf):
    """显式 parser_backend=pymupdf4llm：clean 页整体采用解析器块（带溯源、
    markdown 已剥离），文案与原生分块不同 —— 这是显式选型的差异点。"""
    cfg = make_cfg(tmp_path, text_pdf, parser_backend="pymupdf4llm")
    code, events = run_capture(cfg)
    assert code == 0, events
    report = parse_reports(events)[-1]
    assert report["parser_backend"] == "pymupdf4llm"
    assert report["counts"].get("pymupdf4llm", 0) >= 1
    assert not report["fallbacks"], report["fallbacks"]
    conn = open_conn(cfg)
    try:
        rows = storage.page_blocks(conn, DOC, 1)
        native = extractor.extract_page_blocks(text_pdf, 1)
        assert rows and len(rows) != len(native)      # 分块粒度确实是解析器的
        for r in rows:
            assert "**" not in r["original_text"]
    finally:
        conn.close()


def test_parser_scope_change_invalidates_extract_checkpoint(tmp_path, text_pdf):
    cfg = make_cfg(tmp_path, text_pdf)
    code, _ = run_capture(cfg)
    assert code == 0
    # 改 parser_backend 后 extract 必须重跑（范围指纹失效），且全程自洽完成
    cfg2 = make_cfg(tmp_path, text_pdf, parser_backend="legacy")
    code2, events2 = run_capture(cfg2)
    assert code2 == 0
    states = [e for e in events2 if e["event"] == "stage" and e["stage"] == "extract"]
    assert states[-1]["state"] == "done"
    assert not any("已完成（checkpoint）" in m and "extract" in m
                   for m in logs(events2))


# ---------------------------------------------------------------------------
# 6. API：capability / start 载荷 / parse_info（additive）
# ---------------------------------------------------------------------------


@pytest.fixture
def client(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from document_processing import api as doc_api
    import os
    old = os.environ.get("MOL_DOC_DIR")
    os.environ["MOL_DOC_DIR"] = str(tmp_path / "doc_library")
    (tmp_path / "doc_library").mkdir(parents=True, exist_ok=True)
    try:
        app = FastAPI()
        app.include_router(doc_api.router)
        with TestClient(app) as c:
            yield c
    finally:
        if old is None:
            os.environ.pop("MOL_DOC_DIR", None)
        else:
            os.environ["MOL_DOC_DIR"] = old


#: 旧契约键（test_doc_api.INFO_KEYS 同口径）—— 新增键**不得**挤掉它们
LEGACY_INFO_KEYS = {
    "pymupdf", "rapidocr", "onnxruntime", "tesseract", "calibre", "calibre_version",
    "ollama_reachable", "ebooklib", "doc_root", "ocr_langs", "formats",
    "max_upload_mb", "stages", "proofread",
}


def test_doc_info_parser_capabilities_additive(client):
    r = client.get("/api/doc/info")
    assert r.status_code == 200, r.text
    body = r.json()
    assert LEGACY_INFO_KEYS <= set(body), f"旧契约键丢失: {sorted(LEGACY_INFO_KEYS - set(body))}"
    assert body["profiles"] == list(models.PROCESSING_PROFILES)   # 前端 metaItems 读这个键
    assert body["processing_profiles"] == list(models.PROCESSING_PROFILES)
    assert body["parser_backends"] == list(models.PARSER_BACKENDS)
    assert body["visual_modes"] == list(models.VISUAL_MODES)
    assert body["parser_defaults"] == {"processing_profile": "auto",
                                       "parser_backend": "auto",
                                       "visual_mode": "ignore"}
    # 前端契约：parsers 是对象数组（value/available/reason），不是字典
    parsers = body["parsers"]
    assert isinstance(parsers, list)
    by_name = {p["value"]: p for p in parsers}
    # ocr 是 OCR 阶段的引擎能力，不是 parser_backend 选项 —— 不进 parsers
    assert set(by_name) == {"pymupdf4llm", "docling", "legacy"}
    assert "ocr" not in by_name
    for name, info in by_name.items():
        assert {"value", "installed", "available", "reason"} <= set(info), name
    assert by_name["pymupdf4llm"]["available"] is True
    routing = body["effective_routing"]
    assert {"processing_profile", "parser_backend", "visual_mode",
            "primary_text_parser", "docling_fallback", "ocr_scope"} <= set(routing)
    assert routing["primary_text_parser"] == "pymupdf4llm"
    if not DOCLING_INSTALLED:
        assert routing["docling_fallback"] is False
        assert by_name["docling"]["available"] is False


def test_doc_status_route_adds_parser_strip_fields(client, tmp_path):
    """状态路由在固定形状之上追加解析条字段；无解析历史时不加键。"""
    doc_id = "c" * 32
    import os
    db_path = Path(os.environ["MOL_DOC_DIR"]) / "documents.db"
    conn = storage.open_db(db_path)
    try:
        storage.create_document(conn, doc_id=doc_id, source_pdf="",
                                workdir="w", output_dir="o")
    finally:
        conn.close()
    r0 = client.get(f"/api/doc/status?id={doc_id}")
    assert r0.status_code == 200
    assert "parser_route" not in r0.json()
    cfg = DocConfig()
    cfg.doc_id = doc_id
    cfg.run_log_path().parent.mkdir(parents=True, exist_ok=True)
    report = {"processing_profile": "auto", "parser_backend": "auto",
              "visual_mode": "ignore", "coverage": 0.97,
              "counts": {"pymupdf4llm": 11, "legacy": 3, "ocr_routed": 0},
              "fallbacks": [], "warnings": [],
              "anomalies": [{"page": 3, "reason": "pymupdf4llm_mapping_unclean",
                             "severity": "warning", "chosen_backend": "legacy",
                             "confidence": 0.56, "suggested_action": "x"}]}
    cfg.run_log_path().write_text(json.dumps(
        {"event": "result", "outputs": [], "parse": report}, ensure_ascii=False),
        encoding="utf-8")
    body = client.get(f"/api/doc/status?id={doc_id}").json()
    assert body["processing_profile"] == "auto"
    assert body["parser_route"] == "pymupdf4llm"
    assert body["text_coverage"] == 0.97
    assert body["exceptions"][0]["reason"] == "pymupdf4llm_mapping_unclean"
    # 固定形状键一个不少
    for key in ("state", "stage", "outputs", "warnings", "pages_flagged"):
        assert key in body


def test_start_payload_accepts_parser_fields(tmp_path):
    from document_processing import api as doc_api
    p = doc_api.DocStartPayload(doc_id="a" * 32, processing_profile="scan",
                                parser_backend="pymupdf4llm", visual_mode="images")
    row = {"id": "a" * 32, "source_pdf": "", "workdir": "", "output_dir": "",
           "mode": "auto", "title": None}
    cfg = doc_api._cfg_from_start_payload(p, row)
    assert cfg.processing_profile == "scan"
    assert cfg.parser_backend == "pymupdf4llm"
    assert cfg.visual_mode == "images"


def test_start_payload_defaults_preserved(tmp_path):
    from document_processing import api as doc_api
    p = doc_api.DocStartPayload(doc_id="a" * 32)      # 旧客户端：不传新字段
    row = {"id": "a" * 32, "source_pdf": "", "workdir": "", "output_dir": "",
           "mode": "auto", "title": None}
    cfg = doc_api._cfg_from_start_payload(p, row)
    assert (cfg.processing_profile, cfg.parser_backend, cfg.visual_mode) == \
        ("auto", "auto", "ignore")


def test_parse_info_endpoint(client, tmp_path):
    doc_id = "b" * 32
    r = client.get(f"/api/doc/parse_info?id={doc_id}")
    assert r.status_code == 200
    assert r.json()["report"] is None
    # 手工写一条带 parse 附加键的 result 事件进 run.jsonl
    cfg = DocConfig()
    cfg.doc_id = doc_id
    cfg.run_log_path().parent.mkdir(parents=True, exist_ok=True)
    report = {"processing_profile": "auto", "parser_backend": "auto",
              "visual_mode": "ignore", "counts": {"pymupdf4llm": 2, "ocr_routed": 1},
              "fallbacks": [], "warnings": [],
              "anomalies": [{"page": 3, "reason": "docling_unavailable_degrade",
                             "severity": "warning", "chosen_backend": "pymupdf4llm",
                             "confidence": None, "suggested_action": "install docling"}]}
    cfg.run_log_path().write_text(json.dumps(
        {"event": "result", "outputs": [], "parse": report}, ensure_ascii=False),
        encoding="utf-8")
    r2 = client.get(f"/api/doc/parse_info?id={doc_id}")
    assert r2.status_code == 200
    assert r2.json()["report"] == report
