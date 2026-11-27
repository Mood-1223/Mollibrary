"""OCR layer tests (phase 2): engine detection, page cache, real recognition.

标记口径（DESIGN §8）：整个模块挂 ``@pytest.mark.ocr``；真正需要跑识别的用例
再用 ``needs_engine`` 守卫——本机 ``detect_engines()["preferred"] is None``
（rapidocr / pymupdf / tesseract 全不可用）时逐用例 skip，纯逻辑用例
（缓存、参数换算、失败隔离）照跑不误。

识别实测只跑 `tests/fixtures/sample_scanned.pdf` 的**前 2 页、dpi=150**，
整个文件应远小于 3 分钟（本机实测 < 30s）。
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from document_processing import analyzer, models, ocr_cache, ocr_engine  # noqa: E402
from document_processing.config import DocConfig  # noqa: E402

pytestmark = pytest.mark.ocr

# 探测一次，模块共享（探测不加载模型，很快）
try:
    _ENGINE_INFO = ocr_engine.detect_engines()
except Exception:  # pragma: no cover - 探测本身炸了也当无引擎
    _ENGINE_INFO = {"rapidocr": False, "pymupdf_ocr": False,
                    "tesseract": None, "preferred": None}

needs_engine = pytest.mark.skipif(
    _ENGINE_INFO["preferred"] is None,
    reason="本机无可用 OCR 引擎（rapidocr/pymupdf/tesseract 都没有），跳过实测")
needs_rapid = pytest.mark.skipif(
    not _ENGINE_INFO["rapidocr"], reason="本机没有 RapidOCR，跳过 rapidocr 实测")
needs_pymupdf = pytest.mark.skipif(
    not _ENGINE_INFO["pymupdf_ocr"],
    reason="本机 PyMuPDF 无法执行 OCR（未编译 Tesseract 或缺 tessdata）")
needs_tesseract_cli = pytest.mark.skipif(
    _ENGINE_INFO["tesseract"] is None,
    reason="本机 tesseract 二进制不可发现（PATH 无且未设 MOL_TESSERACT_CMD）")


def _events(capsys) -> list[dict]:
    """Parse JSON event lines the module wrote to stdout."""
    out = capsys.readouterr().out
    events = []
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                events.append(json.loads(line))
            except ValueError:
                pass
    return events


# ---------------------------------------------------------------------------
# detect_engines / get_engine（纯逻辑，不需引擎）
# ---------------------------------------------------------------------------

def test_detect_engines_shape_and_no_model_load() -> None:
    t0 = time.monotonic()
    info = ocr_engine.detect_engines()
    dt = time.monotonic() - t0
    assert set(info) == {"rapidocr", "pymupdf_ocr", "tesseract", "preferred"}
    assert isinstance(info["rapidocr"], bool)
    assert isinstance(info["pymupdf_ocr"], bool)
    assert info["tesseract"] is None or isinstance(info["tesseract"], str)
    assert info["preferred"] in (None, "rapidocr", "pymupdf", "tesseract")
    # ★ 探测不得真正加载 OCR 模型（加载要 ~2s+）；<2s 是硬上界
    assert dt < 2.0, f"detect_engines 耗时 {dt:.2f}s，疑似加载了模型"
    # 二次调用命中 pymupdf 探测缓存，只会更快
    assert time.monotonic() - t0 < 4.0


def test_detect_engines_preferred_priority() -> None:
    fake = {"rapidocr": False, "pymupdf_ocr": False, "tesseract": "/x/tesseract"}
    assert ocr_engine._preferred_from(
        {"rapidocr": True, "pymupdf_ocr": True, "tesseract": "/x"}) == "rapidocr"
    assert ocr_engine._preferred_from(
        {"rapidocr": False, "pymupdf_ocr": True, "tesseract": "/x"}) == "pymupdf"
    assert ocr_engine._preferred_from(fake) == "tesseract"
    assert ocr_engine._preferred_from(
        {"rapidocr": False, "pymupdf_ocr": False, "tesseract": None}) is None


def test_get_engine_off_returns_none() -> None:
    assert ocr_engine.get_engine(DocConfig(ocr="off")) is None


def test_get_engine_rapidocr_missing_raises_with_hint(monkeypatch) -> None:
    """模拟 RapidOCR 未安装：monkeypatch _find_spec，**不真的卸载包**。"""
    monkeypatch.setattr(ocr_engine, "_find_spec", lambda name: None)
    with pytest.raises(RuntimeError) as excinfo:
        ocr_engine.get_engine(DocConfig(ocr="rapidocr"))
    assert "requirements-pdf.txt" in str(excinfo.value)
    # 引擎缺失时 --ocr auto 不应抛，返回 None 让 pipeline warn+DEFERRED
    monkeypatch.setattr(ocr_engine, "find_tesseract", lambda override=None: None)
    monkeypatch.setattr(ocr_engine, "_pymupdf_probe", lambda tesseract_cmd=None: False)
    assert ocr_engine.get_engine(DocConfig(ocr="auto")) is None


def test_get_engine_unknown_mode_raises() -> None:
    with pytest.raises(RuntimeError):
        ocr_engine.get_engine(DocConfig(ocr="nonexistent-engine"))


def test_get_engine_auto_and_force_use_engine_names() -> None:
    if _ENGINE_INFO["preferred"] is None:
        pytest.skip("无可用引擎")
    for mode in ("auto", "force"):
        eng = ocr_engine.get_engine(DocConfig(ocr=mode))
        assert eng is not None and eng.name in ("rapidocr", "pymupdf", "tesseract")


def test_pick_lang_matches_pipeline_rule() -> None:
    cfg = DocConfig(ocr_lang="chinese+english", tesseract_lang="chi_sim+eng")
    assert ocr_engine.pick_lang(cfg, "rapidocr") == "chinese+english"
    assert ocr_engine.pick_lang(cfg, "tesseract") == "chi_sim+eng"
    assert ocr_engine.pick_lang(cfg, "pymupdf") == "chi_sim+eng"


# ---------------------------------------------------------------------------
# OcrCache（纯文件系统，不需引擎）
# ---------------------------------------------------------------------------

def _tb(page: int, idx: int, text: str, bbox=None, conf=None) -> models.TextBlock:
    return models.TextBlock(
        page_number=page, block_id=models.TextBlock.make_block_id(page, idx),
        original_text=text, bbox=bbox, confidence=conf,
        source_type="ocr", ocr_engine="rapidocr", lang_hint=models.guess_lang(text))


@pytest.fixture
def cache(tmp_path) -> ocr_cache.OcrCache:
    return ocr_cache.OcrCache(tmp_path / "ocr_cache",
                              pdf_sha256_prefix="0123456789abcdef")


def _blocks() -> list[models.TextBlock]:
    return [_tb(7, 0, "雾中来信", (363.4, 339.5, 566.9, 413.1), 0.9961),
            _tb(7, 1, "测试作者著", (390.0, 444.7, 537.8, 486.1), 0.9998)]


def test_cache_put_get_roundtrip(cache) -> None:
    sent = _blocks()
    path = cache.put(7, "rapidocr", 150, "chinese+english", sent)
    assert path.is_file() and path.name == "page_0007.json"
    got = cache.get(7, "rapidocr", 150, "chinese+english")
    assert got is not None and len(got) == 2
    for a, b in zip(sent, got):
        assert a.block_id == b.block_id and a.original_text == b.original_text
        assert a.bbox == b.bbox and isinstance(b.bbox, tuple)   # JSON list → tuple
        assert a.confidence == pytest.approx(b.confidence)
        assert a.source_type == b.source_type == "ocr"
        assert a.ocr_engine == b.ocr_engine
        assert a.lang_hint == b.lang_hint
    assert cache.stats()["hits"] == 1 and cache.stats()["misses"] == 0


def test_cache_key_change_misses_but_keeps_file(cache) -> None:
    cache.put(7, "rapidocr", 150, "chinese+english", _blocks())
    for kwargs in (dict(engine="tesseract", dpi=150, lang="chinese+english"),
                   dict(engine="rapidocr", dpi=200, lang="chinese+english"),
                   dict(engine="rapidocr", dpi=150, lang="chi_sim+eng")):
        assert cache.get(7, kwargs["engine"], kwargs["dpi"], kwargs["lang"]) is None
    assert cache.path_for(7).is_file(), "参数不符不得删除旧文件（让 put 覆盖）"
    assert cache.stats()["misses"] == 3


def test_cache_sha_prefix_change_misses(tmp_path) -> None:
    other = ocr_cache.OcrCache(tmp_path / "ocr_cache",
                               pdf_sha256_prefix="ffffffffffffffff")
    cache = ocr_cache.OcrCache(tmp_path / "ocr_cache",
                               pdf_sha256_prefix="0000000000000000")
    # 两个实例指向同目录、不同 PDF 指纹：互相不得命中（同名 PDF 换文件场景）
    cache.put(1, "rapidocr", 150, "chinese+english", _blocks())
    assert other.get(1, "rapidocr", 150, "chinese+english") is None
    assert cache.get(1, "rapidocr", 150, "chinese+english") is not None


def test_cache_corrupt_file_miss_and_deleted(cache) -> None:
    cache.put(7, "rapidocr", 150, "chinese+english", _blocks())
    p = cache.path_for(7)
    p.write_text("{这不是 JSON", encoding="utf-8")
    assert cache.get(7, "rapidocr", 150, "chinese+english") is None
    assert not p.exists(), "损坏缓存必须删除而不是抛异常"
    assert cache.stats()["misses"] >= 1


def test_cache_missing_fields_miss_and_deleted(cache) -> None:
    cache.path_for(9).parent.mkdir(parents=True, exist_ok=True)
    bad = cache.path_for(9)
    bad.write_text(json.dumps({"page_number": 9}), encoding="utf-8")  # 缺字段
    assert cache.get(9, "rapidocr", 150, "chinese+english") is None
    assert not bad.exists()


def test_cache_zero_block_hit_is_empty_list_not_none(cache) -> None:
    """★ 契约：pipeline 用 `is not None` 判命中；「这页本来就无字」必须是 []。"""
    cache.put(3, "rapidocr", 150, "chinese+english", [])
    hit = cache.get(3, "rapidocr", 150, "chinese+english")
    assert hit is not None and hit == []
    assert cache.stats()["hits"] == 1


def test_cache_atomic_write_leaves_no_partial(cache, monkeypatch) -> None:
    cache.put(7, "rapidocr", 150, "chinese+english", _blocks())
    old = cache.path_for(7).read_bytes()
    real_write_text = Path.write_text

    def half_then_boom(self, payload, *a, **kw):     # type: ignore[override]
        real_write_text(self, str(payload)[: len(payload) // 2], *a, **kw)
        raise OSError("模拟写一半时崩溃")

    monkeypatch.setattr(Path, "write_text", half_then_boom)
    with pytest.raises(OSError):
        cache.put(7, "rapidocr", 150, "chinese+english",
                  [_tb(7, 0, "新一轮识别", None, None)])
    monkeypatch.undo()
    assert cache.path_for(7).read_bytes() == old, "正式文件绝不能被写坏"
    strays = [p.name for p in cache.path_for(7).parent.glob("*.tmp*")]
    assert strays == [], f"失败的 put 留下了临时文件：{strays}"
    # 旧内容仍可按同参数命中
    assert cache.get(7, "rapidocr", 150, "chinese+english") is not None


def test_cache_clear_and_stats(cache) -> None:
    cache.put(1, "rapidocr", 150, "chinese+english", _blocks())
    cache.put(2, "rapidocr", 150, "chinese+english", _blocks())
    s = cache.stats()
    assert s["entries"] == 2 and s["bytes"] > 0
    assert cache.clear() == 2
    assert cache.stats()["entries"] == 0
    assert cache.get(1, "rapidocr", 150, "chinese+english") is None


def test_cache_deserializes_rough_bboxes_via_parse_bbox(cache) -> None:
    """★ R2：缓存可能是旧引擎写的——bbox 写成字符串/坏值都要兜住而不是抛。"""
    row = {"page_number": 4, "block_id": "p0004b000", "original_text": "文",
           "bbox": "[1, 2, 3, 4]", "confidence": "0.5", "source_type": "ocr",
           "ocr_engine": "rapidocr", "block_kind": "body", "order_index": 0}
    entry = ocr_cache.CacheEntry(page_number=4, engine="rapidocr", dpi=150,
                                 lang="chinese+english",
                                 pdf_sha256_prefix="0123456789abcdef",
                                 blocks=[row], created_at=time.time())
    cache.path_for(4).parent.mkdir(parents=True, exist_ok=True)
    cache.path_for(4).write_text(json.dumps(entry.to_dict()), encoding="utf-8")
    got = cache.get(4, "rapidocr", 150, "chinese+english")
    assert got is not None
    assert got[0].bbox == (1.0, 2.0, 3.0, 4.0)
    assert got[0].confidence == pytest.approx(0.5)
    bad_row = dict(row, bbox="不是坐标")
    entry2 = ocr_cache.CacheEntry(page_number=5, engine="rapidocr", dpi=150,
                                  lang="chinese+english",
                                  pdf_sha256_prefix="0123456789abcdef",
                                  blocks=[bad_row], created_at=time.time())
    cache.path_for(5).write_text(json.dumps(entry2.to_dict()), encoding="utf-8")
    got5 = cache.get(5, "rapidocr", 150, "chinese+english")
    assert got5 is not None and got5[0].bbox is None  # 几何未知 ≠ 0


# ---------------------------------------------------------------------------
# RapidOCR 实测（sample_scanned.pdf 前 2 页，dpi=150）
# ---------------------------------------------------------------------------

@needs_engine
@needs_rapid
def test_rapidocr_ocr_page0_real(sample_scanned_pdf) -> None:
    eng = ocr_engine.RapidOcrEngine()
    assert eng.name == "rapidocr"          # ★ pipeline 靠名字选语言串
    pages = analyzer.classify_pages(sample_scanned_pdf)
    p0 = next(p for p in pages if p.page_number == 0)
    blocks = eng.ocr_page(sample_scanned_pdf, 0, dpi=150, lang="chinese+english")
    assert blocks, "扫描页第 0 页应识别出内容"
    joined = "".join(b.original_text for b in blocks)
    for b in blocks:
        assert b.source_type == "ocr"
        assert b.ocr_engine == "rapidocr"
        assert re.fullmatch(r"p\d{4}b\d{3}", b.block_id), b.block_id
        assert b.confidence is None or 0.0 <= b.confidence <= 1.0
        assert b.block_kind == "body"      # ★ R17：OCR 层不标 superseded
        assert b.bbox is not None
        # ★ bbox 必须是 PDF point：页面是 930x1315.5pt，dpi=150 的像素坐标会到
        #   1938x2741 —— 越界即证明像素→point 换算丢失
        assert -1.0 <= b.bbox[0] <= b.bbox[2] <= p0.width + 1.0
        assert -1.0 <= b.bbox[1] <= b.bbox[3] <= p0.height + 1.0
    assert models.cjk_ratio(joined) > 0.3, f"应识别出中文，实际 {joined[:80]!r}"
    ys = [b.bbox[1] for b in blocks]
    assert ys == sorted(ys), "同页结果应按 (y0, x0) 排序（与 _renumber_blocks 同口径）"


@needs_engine
@needs_rapid
def test_rapidocr_blank_page_returns_empty_not_raise(sample_scanned_pdf,
                                                     monkeypatch) -> None:
    """识别不到文字 → []（抛异常会让 pipeline 把该页标 failed）。"""
    monkeypatch.setattr(ocr_engine, "_rapid_rows", lambda res: [])
    eng = ocr_engine.RapidOcrEngine()
    blocks = eng.ocr_page(sample_scanned_pdf, 0, dpi=150, lang="chinese+english")
    assert blocks == []


@needs_engine
def test_clip_coordinates_mapped_back_to_page_points(sample_scanned_pdf,
                                                     monkeypatch) -> None:
    """mixed 页 clip（PDF point）→ 渲染图识别 → 结果 bbox 必须回到页面坐标。

    用桩替换识别本体（固定像素框），断言纯几何换算：
    origin=(50,40)，scale=72/150=0.48 → (150,300,300,360)px → (122,184,194,212.8)pt。
    """
    def fake_rows(self, img_path, lang=None):
        return [("区域内文字", (150.0, 300.0, 300.0, 360.0), 0.9)]

    monkeypatch.setattr(ocr_engine.RapidOcrEngine, "_rows_from_image", fake_rows)
    eng = ocr_engine.RapidOcrEngine()
    blocks = eng.ocr_page(sample_scanned_pdf, 1, dpi=150,
                          lang="chinese+english", clip=(50.0, 40.0, 250.0, 140.0))
    assert len(blocks) == 1
    assert blocks[0].bbox == (122.0, 184.0, 194.0, 212.8)


class _FlakyEngine:
    """第 2 页（page 1）必炸的假引擎——验证单页失败不中断整本书。"""

    name = "rapidocr"

    def ocr_page(self, pdf_path, page_number, *, dpi=200, lang=None, clip=None):
        if page_number == 1:
            raise RuntimeError("模拟识别崩溃")
        return [models.TextBlock(page_number=page_number,
                                 block_id=models.TextBlock.make_block_id(page_number, 0),
                                 original_text=f"第{page_number}页文本",
                                 source_type="ocr", ocr_engine=self.name)]


def test_ocr_pages_single_failure_does_not_abort(capsys) -> None:
    cfg = DocConfig(ocr="auto", ocr_dpi=150)
    result = ocr_engine.ocr_pages("dummy.pdf", [0, 1, 2], _FlakyEngine(), cfg)
    assert set(result) == {0, 1, 2}
    assert [b.original_text for b in result[0]] == ["第0页文本"]
    assert result[1] == [], "失败页返回空列表，不抛"
    assert [b.original_text for b in result[2]] == ["第2页文本"]
    events = _events(capsys)
    errs = [e for e in events
            if e.get("event") == "log" and e.get("level") == "error"]
    assert any("第 2 页" in e.get("msg", "") for e in errs), events
    prog = [e for e in events if e.get("event") == "progress"]
    assert [p["done"] for p in prog] == [1, 2, 3]


def test_ocr_pages_progress_and_lang_choice(capsys) -> None:
    eng = _FlakyEngine()
    cfg = DocConfig(ocr="auto", ocr_dpi=150, ocr_lang="chinese+english",
                    tesseract_lang="chi_sim+eng")
    seen: dict[int, tuple] = {}
    orig = eng.ocr_page

    def spy(pdf, page, *, dpi=200, lang=None, clip=None):
        seen[page] = (dpi, lang)
        return orig(pdf, page, dpi=dpi, lang=lang, clip=clip)

    eng.ocr_page = spy  # type: ignore[method-assign]
    ocr_engine.ocr_pages("x.pdf", [0], eng, cfg)
    assert seen[0] == (150, "chinese+english")


@needs_engine
def test_ocr_pages_cache_second_run_100pct_hit(sample_scanned_pdf, tmp_path) -> None:
    cfg = DocConfig(pdf=sample_scanned_pdf, ocr="auto", ocr_dpi=150)
    eng = ocr_engine.get_engine(cfg)
    assert eng is not None
    lang = ocr_engine.pick_lang(cfg, eng.name)
    cache_dir = tmp_path / "ocr_cache"
    prefix = analyzer.pdf_sha256(sample_scanned_pdf)[:16]

    cache1 = ocr_cache.OcrCache(cache_dir, pdf_sha256_prefix=prefix)
    first = ocr_engine.ocr_pages(sample_scanned_pdf, [0, 1], eng, cfg, cache=cache1)
    assert cache1.stats()["misses"] == 2 and cache1.stats()["hits"] == 0

    cache2 = ocr_cache.OcrCache(cache_dir, pdf_sha256_prefix=prefix)
    t0 = time.monotonic()
    second = ocr_engine.ocr_pages(sample_scanned_pdf, [0, 1], eng, cfg, cache=cache2)
    dt = time.monotonic() - t0
    s = cache2.stats()
    assert s["hits"] == 2 and s["misses"] == 0, f"缓存应全命中：{s}"
    assert dt < 5.0, f"缓存命中路径不该重识别（耗时 {dt:.2f}s）"
    for page in (0, 1):
        assert [b.original_text for b in first[page]] == \
               [b.original_text for b in second[page]]


@needs_engine
@needs_rapid
def test_rapidocr_id_format_and_deterministic_ids(sample_scanned_pdf) -> None:
    """同页重识别得到**完全相同**的文本与顺序——pipeline._renumber_blocks
    据此（配合 INSERT OR IGNORE）保证重跑不翻倍。"""
    eng = ocr_engine.RapidOcrEngine()
    a = eng.ocr_page(sample_scanned_pdf, 1, dpi=150, lang="chinese+english")
    b = eng.ocr_page(sample_scanned_pdf, 1, dpi=150, lang="chinese+english")
    assert [x.original_text for x in a] == [x.original_text for x in b]
    assert [x.bbox for x in a] == [x.bbox for x in b]
    assert all(re.fullmatch(r"p\d{4}b\d{3}", x.block_id) for x in a)


@needs_engine
@needs_pymupdf
def test_pymupdf_engine_real(sample_scanned_pdf) -> None:
    from document_processing import ocr_pymupdf
    eng = ocr_pymupdf.PyMuPdfOcrEngine()
    assert eng.name == "pymupdf"
    blocks = eng.ocr_page(sample_scanned_pdf, 0, dpi=150, lang="chi_sim+eng")
    assert isinstance(blocks, list)
    for b in blocks:
        assert b.source_type == "ocr" and b.ocr_engine == "pymupdf"
        assert b.confidence is None      # fitz 不提供逐块置信度
        assert b.bbox is None or len(b.bbox) == 4


@needs_engine
@needs_tesseract_cli
def test_tesseract_cli_engine_real(sample_scanned_pdf) -> None:
    eng = ocr_engine.TesseractCliEngine(_ENGINE_INFO["tesseract"])
    blocks = eng.ocr_page(sample_scanned_pdf, 0, dpi=150, lang="chi_sim+eng")
    joined = "".join(b.original_text for b in blocks)
    assert joined.strip(), "tesseract 应至少给出整页文本"
    for b in blocks:
        assert b.source_type == "ocr" and b.ocr_engine == "tesseract"


def test_tesseract_tsv_parser_synthetic() -> None:
    """TSV 解析（词→块、conf/100、-1 丢弃、bbox 并集）——不需要 tesseract 二进制。"""
    tsv = "\t".join(["level", "page_num", "block_num", "par_num", "line_num",
                     "word_num", "left", "top", "width", "height", "conf", "text"])
    rows = [
        "1\t1\t0\t0\t0\t0\t0\t0\t1000\t800\t-1\t",
        "5\t1\t1\t1\t1\t1\t10\t10\t40\t20\t92.5\t雾中",
        "5\t1\t1\t1\t1\t2\t60\t10\t40\t20\t87.5\t来信",
        "5\t1\t1\t1\t2\t1\t10\t40\t40\t20\t-1\t",          # conf=-1 丢弃
        "5\t1\t2\t1\t1\t1\t200\t300\t50\t20\t80.0\tHello",
        "5\t1\t2\t1\t1\t2\t260\t300\t50\t20\t60.0\tworld",
    ]
    out = ocr_engine._parse_tesseract_tsv("\n".join([tsv, *rows]))
    assert out is not None and len(out) == 2
    text0, rect0, conf0 = out[0]
    assert text0 == "雾中来信"           # CJK 词间不加空格
    assert rect0 == (10, 10, 100, 30)    # 词框并集
    assert conf0 == pytest.approx((92.5 + 87.5) / 2 / 100)
    assert out[1][0] == "Hello world"    # Latin 加空格
    assert ocr_engine._parse_tesseract_tsv("not a tsv\nat all") is None
    assert ocr_engine._parse_tesseract_tsv("") is None


def test_finalize_blocks_drops_blank_and_sorts() -> None:
    rows = [("  ", (0, 0, 1, 1), 0.9),
            ("下", (0, 50, 10, 60), 0.8),
            ("上", (0, 10, 10, 20), None),
            ("左", (5, 50, 9, 60), 1.4)]      # 置信度越界 → 夹到 1.0
    blocks = ocr_engine._finalize_blocks(rows, 12, "rapidocr")
    # (y0, x0) 排序：上(y10) → 下(y50,x0) → 左(y50,x5)；纯空白被丢弃
    assert [b.original_text for b in blocks] == ["上", "下", "左"]
    assert [b.order_index for b in blocks] == [0, 1, 2]
    assert [b.block_id for b in blocks] == [
        models.TextBlock.make_block_id(12, i) for i in range(3)]
    assert blocks[0].confidence is None
    assert blocks[2].confidence == 1.0
    assert all(b.source_type == "ocr" and b.ocr_engine == "rapidocr"
               and b.block_kind == "body" for b in blocks)


def test_rapid_rows_handles_3x_output_shapes() -> None:
    """3.10.0 的 RapidOCROutput 形态（boxes 可为 None/空）必须全容错。"""
    class Fake:
        def __init__(self, boxes, txts, scores):
            self.boxes, self.txts, self.scores = boxes, txts, scores
    assert ocr_engine._rapid_rows(None) == []
    assert ocr_engine._rapid_rows(Fake(None, ("字",), (0.5,))) == []
    assert ocr_engine._rapid_rows(Fake([], (), ())) == []
    box = [[0.0, 0.0], [10.0, 0.0], [10.0, 8.0], [0.0, 8.0]]
    # boxes/txts/scores 长度不一致时按最短截断（防御性）
    rows = ocr_engine._rapid_rows(Fake([box, box, box], ("字", "  ", "英"), (0.9, 0.8, 2.0)))
    assert len(rows) == 3
    assert rows[0][1] == (0.0, 0.0, 10.0, 8.0)
    short = ocr_engine._rapid_rows(Fake([box], ("字", "英"), (0.9, 0.8)))
    assert len(short) == 1
    blocks = ocr_engine._finalize_blocks(
        [(t, r, c) for t, r, c in rows], 0, "rapidocr")
    assert [b.original_text for b in blocks] == ["字", "英"]   # 纯空白被丢弃
    assert blocks[1].confidence == 1.0                          # 越界夹回
    # 1.x 元组形态 (result, elapse)，result 是 [box, text, score] 三元组的列表
    box4 = [[0, 0], [4, 0], [4, 3], [0, 3]]
    legacy = ([(box4, "旧", 0.5)], 1.2)
    got = ocr_engine._rapid_rows(legacy)
    assert got and got[0][0] == "旧" and got[0][2] == 0.5
    assert got[0][1] == (0, 0, 4, 3)
    assert ocr_engine._rapid_rows((None, 0.1)) == []   # 1.x 空结果 result=None


# ---------------------------------------------------------------------------
# 与 pipeline 的契约面（不导入 pipeline，只对齐它读过的形状）
# ---------------------------------------------------------------------------

@needs_engine
def test_pipeline_contract_surface() -> None:
    cfg = DocConfig(pdf="x.pdf", ocr="auto", ocr_dpi=150,
                    ocr_lang="chinese+english", tesseract_lang="chi_sim+eng")
    eng = ocr_engine.get_engine(cfg)
    assert eng is not None
    import inspect
    sig = inspect.signature(eng.ocr_page)
    params = sig.parameters
    # pipeline 调用形态：engine.ocr_page(pdf, page_number, dpi=…, lang=…, clip=…)
    assert {"pdf_path", "page_number"} <= set(params)
    for kw in ("dpi", "lang", "clip"):
        assert params[kw].kind == inspect.Parameter.KEYWORD_ONLY
    # OcrCache 构造形态：OcrCache(dir, pdf_sha256_prefix=…)
    c2 = ocr_cache.OcrCache(Path("."), pdf_sha256_prefix="x" * 16)
    assert c2.path_for(1).name == "page_0001.json"
    # get/put 位置参数形态
    sig2 = inspect.signature(c2.get)
    assert list(sig2.parameters)[1:4] == ["engine", "dpi", "lang"]
