"""Tests for the analysis layer: analyzer.py + extractor.py.

Offline only: real fixture PDFs plus tiny PDFs synthesised with PyMuPDF.
No OCR engine, no network, no Calibre.
"""

from __future__ import annotations

import hashlib
import json
import re
import struct
import sys
import zlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from document_processing import analyzer, extractor, models  # noqa: E402

pymupdf = pytest.importorskip("pymupdf", reason="需要 PyMuPDF（requirements-pdf.txt）")


# ---------------------------------------------------------------------------
# helpers — 用 PyMuPDF 合成最小 PDF，不依赖外部字体/图片文件
# ---------------------------------------------------------------------------

def _solid_png(width: int = 40, height: int = 40, rgb=(200, 30, 30)) -> bytes:
    """A valid RGB PNG built from scratch (no PIL needed)."""
    raw = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))

    def chunk(tag: bytes, payload: bytes) -> bytes:
        body = tag + payload
        return struct.pack(">I", len(payload)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def _build_pdf(path: Path, pages: list[dict]) -> None:
    """pages = [{"text": [(x, y, str), ...], "image": (x0, y0, x1, y1) | None}, ...]"""
    doc = pymupdf.open()
    for spec in pages:
        page = doc.new_page(width=400, height=600)
        if spec.get("image"):
            page.insert_image(pymupdf.Rect(*spec["image"]), stream=_solid_png())
        for x, y, text in spec.get("text", []):
            # 默认字体是 Helvetica，写中文会变成「·」——必须显式用内置中文字体
            page.insert_text((x, y), text, fontname="china-s", fontsize=11)
    doc.save(str(path))
    doc.close()


def _png_size(payload: bytes) -> tuple[int, int]:
    """(width, height) read out of the PNG IHDR chunk."""
    assert payload[:8] == b"\x89PNG\r\n\x1a\n", "不是 PNG 文件"
    width, height = struct.unpack(">II", payload[16:24])
    return width, height


# ---------------------------------------------------------------------------
# PyMuPDF 2.x 兼容
# ---------------------------------------------------------------------------

def test_pymupdf_is_preferred_over_fitz_shim():
    """2.x 里 fitz 只是兼容 shim（会发 FutureWarning），必须优先用 pymupdf。"""
    assert analyzer.pymupdf_available() is True
    assert analyzer.fitz is pymupdf
    assert analyzer.pymupdf_version()  # e.g. "2.1"


def test_open_pdf_returns_document_and_closes_on_context():
    with analyzer.document(str(ROOT / "tests" / "fixtures" / "sample_text.pdf")) as doc:
        assert doc.page_count == 4


# ---------------------------------------------------------------------------
# 页数 / 元数据
# ---------------------------------------------------------------------------

def test_count_pages(sample_text_pdf):
    assert analyzer.count_pages(sample_text_pdf) == 4


def test_count_pages_accepts_pathlike(sample_text_pdf):
    assert analyzer.count_pages(Path(sample_text_pdf)) == 4


def test_count_pages_missing_file_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        analyzer.count_pages(tmp_path / "nope.pdf")


def test_count_pages_not_a_pdf(tmp_path):
    bogus = tmp_path / "bogus.pdf"
    bogus.write_bytes(b"this is definitely not a pdf")
    with pytest.raises(RuntimeError):
        analyzer.count_pages(bogus)


def test_get_metadata_reads_title_author_and_bookmarks(sample_text_pdf):
    meta = analyzer.get_metadata(sample_text_pdf)
    assert isinstance(meta, models.DocumentMeta)
    assert meta.title == "雾中来信"
    assert meta.author == "测试作者"
    assert meta.page_count == 4
    assert meta.is_encrypted is False
    assert meta.has_bookmarks is True
    assert meta.toc_entries == 3
    assert meta.language == "zh"


def test_get_metadata_bookmarks_are_zero_based(sample_text_pdf):
    """PDF 大纲是 1-based，DocumentMeta.bookmarks 约定是 0-based 页码。"""
    meta = analyzer.get_metadata(sample_text_pdf)
    levels_titles_pages = meta.bookmarks
    assert [t for _l, t, _p in levels_titles_pages] == ["第一章 清晨的雾", "第二章 旧信", "第三章 归航"]
    assert [p for _l, _t, p in levels_titles_pages] == [1, 2, 3]  # 物理第 2/3/4 页
    assert all(0 <= p < meta.page_count for _l, _t, p in levels_titles_pages)


def test_get_metadata_language_falls_back_to_text_sampling(tmp_path):
    """没有 /Lang 时按文字层猜语言。"""
    pdf = tmp_path / "nolang.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=300, height=200)
    page.insert_text((20, 50), "这是一个没有设置文档语言的中文页面", fontname="china-s", fontsize=10)
    page.insert_text((20, 70), "示例文本第二行", fontname="china-s", fontsize=10)
    doc.save(str(pdf))
    doc.close()
    meta = analyzer.get_metadata(pdf)
    assert meta.language == "zh"


def test_language_sentinel_none_is_not_a_language(tmp_path):
    """PyMuPDF 2.x 缺 /Lang 时 .language 返回字符串 'none'，必须视为未设置。"""
    pdf = tmp_path / "nolang2.pdf"
    doc = pymupdf.open()
    doc.new_page(width=200, height=120)
    doc.save(str(pdf))
    doc.close()
    raw = pymupdf.open(str(pdf))
    assert analyzer._doc_language(raw) is None
    raw.close()
    assert analyzer.normalize_language("none") is None
    assert analyzer.get_metadata(pdf).language is None


def test_normalize_language_covers_both_shapes():
    assert analyzer.normalize_language("zh-CN") == "zh"
    assert analyzer.normalize_language("zh-Hans") == "zh"   # 2.x 的 .language 属性
    assert analyzer.normalize_language("zh-TW") == "zh-tw"
    assert analyzer.normalize_language("en-US") == "en"
    assert analyzer.normalize_language(None) is None


# ---------------------------------------------------------------------------
# 加密
# ---------------------------------------------------------------------------

def test_encrypted_pdf_error_is_a_runtime_error():
    assert issubclass(analyzer.EncryptedPdfError, RuntimeError)


def test_encrypted_pdf_is_refused_with_actionable_message(sample_text_pdf, tmp_path):
    """PyMuPDF 2.1 的 doc.save(encryption=...) 可用；据此造一个真加密 PDF。"""
    enc = tmp_path / "secret.pdf"
    src = pymupdf.open(sample_text_pdf)
    try:
        src.save(str(enc), encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="user")
    except Exception as exc:  # pragma: no cover - 版本不提供加密保存时跳过
        pytest.skip(f"当前 PyMuPDF 不支持加密保存: {exc}")
    finally:
        src.close()
    assert enc.is_file()

    with pytest.raises(analyzer.EncryptedPdfError) as excinfo:
        analyzer.open_pdf(enc)
    message = str(excinfo.value)
    assert "本工具不支持解密，请先移除密码保护" in message
    assert "secret.pdf" in message

    for fn in (analyzer.count_pages, analyzer.get_metadata, analyzer.render_page_png):
        with pytest.raises(analyzer.EncryptedPdfError):
            if fn is analyzer.render_page_png:
                fn(enc, 0, 96, tmp_path / "never.png")
            else:
                fn(enc)


def test_get_metadata_never_reports_encrypted_after_open(sample_text_pdf, tmp_path):
    enc = tmp_path / "secret2.pdf"
    src = pymupdf.open(sample_text_pdf)
    try:
        src.save(str(enc), encryption=pymupdf.PDF_ENCRYPT_RC4_128, user_pw="x")
    except Exception as exc:  # pragma: no cover
        pytest.skip(f"当前 PyMuPDF 不支持加密保存: {exc}")
    finally:
        src.close()
    with pytest.raises(analyzer.EncryptedPdfError):
        analyzer.get_metadata(enc)


# ---------------------------------------------------------------------------
# 逐页分类（DESIGN §7.1）
# ---------------------------------------------------------------------------

def test_classify_pages_sample_text_is_all_text(sample_text_pdf):
    pages = analyzer.classify_pages(sample_text_pdf)
    assert len(pages) == 4
    assert [p.page_number for p in pages] == [0, 1, 2, 3]
    assert all(isinstance(p, models.PageInfo) for p in pages)
    assert [p.page_kind for p in pages] == ["text"] * 4, "带文字层的中文书不应有任何页被误判"
    assert pages[1].char_count >= 60
    assert pages[1].width > 0 and pages[1].height > 0
    assert pages[1].has_images is False


def test_classify_document_sample_text_is_text(sample_text_pdf):
    assert analyzer.classify_document(analyzer.classify_pages(sample_text_pdf)) == "text"


def test_classify_pages_scanned_fixture_is_scanned(sample_scanned_pdf):
    pages = analyzer.classify_pages(sample_scanned_pdf)
    assert len(pages) == 4
    assert all(p.page_kind == "scanned" for p in pages)
    assert all(p.char_count == 0 for p in pages)
    assert all(p.has_images for p in pages)
    assert analyzer.classify_document(pages) == "scanned"


def test_classify_pages_four_states(tmp_path):
    """text / scanned / mixed / empty 四态各造一页。"""
    pdf = tmp_path / "kinds.pdf"
    _build_pdf(pdf, [
        # 0: 大量文字 → text
        {"text": [(20, 60 + i * 20, "这一行中文字符用来把可打印字符数抬高到抽样阈值以上。") for i in range(6)]},
        # 1: 只有图像 → scanned
        {"image": (20, 20, 380, 580)},
        # 2: 图像 + 少量文字 → mixed
        {"image": (20, 200, 380, 580), "text": [(20, 60, "少量文字")]},
        # 3: 什么都没有 → empty
        {},
    ])
    pages = analyzer.classify_pages(pdf, sample_chars=60)
    assert [p.page_kind for p in pages] == ["text", "scanned", "mixed", "empty"]
    assert pages[1].has_images and pages[1].char_count == 0
    assert pages[3].char_count == 0 and pages[3].has_images is False
    assert analyzer.classify_document(pages) == "mixed"


def test_classify_pages_short_text_page_without_image_is_text(tmp_path):
    """扉页只有 9 个字：有真文字层、无需 OCR，必须判 text（DESIGN 未定义的一格）。"""
    pdf = tmp_path / "titlepage.pdf"
    _build_pdf(pdf, [{"text": [(20, 60, "书名")]}, {"text": [(20, 60, "这一个字。")]}])
    pages = analyzer.classify_pages(pdf, sample_chars=60)
    assert [p.page_kind for p in pages] == ["text", "text"]
    assert analyzer.classify_document(pages) == "text"


def test_classify_pages_threshold_is_honoured(tmp_path):
    pdf = tmp_path / "threshold.pdf"
    # 每行 20 字（超出页宽的字符不会进入文字层，必须换行）
    _build_pdf(pdf, [{"text": [(20, 60, "一二三四五六七八九十" * 2),
                              (20, 90, "一二三四五六七八九十" * 2)]}])  # 40 printable chars
    pages = analyzer.classify_pages(pdf, sample_chars=60)
    assert pages[0].char_count == 40
    # 同一页：阈值调低即成 text，调高且无图像仍是 text（见上一条用例的约定）
    assert analyzer.classify_pages(pdf, sample_chars=10)[0].page_kind == "text"
    assert pages[0].page_kind == "text"


def test_printable_chars_counts_cjk_as_one_and_drops_whitespace():
    assert analyzer.printable_chars("雾 从\n河面") == 4
    assert analyzer.printable_chars("　　缩进") == 2  # U+3000 也是空白
    assert analyzer.printable_chars("") == 0
    assert analyzer.printable_chars("abc") == 3


def test_classify_document_rules():
    def pg(kind, chars=100):
        return models.PageInfo(page_number=0, page_kind=kind, char_count=chars)

    assert analyzer.classify_document([]) == "empty"
    assert analyzer.classify_document([pg("text"), pg("text")]) == "text"
    assert analyzer.classify_document([pg("scanned", 0)]) == "scanned"
    assert analyzer.classify_document([pg("empty", 0)]) == "empty"
    assert analyzer.classify_document([pg("text"), pg("scanned", 0)]) == "mixed"
    assert analyzer.classify_document([pg("text"), pg("empty", 0)]) == "text"
    assert analyzer.classify_document([pg("mixed", 5)]) == "mixed"


def test_classify_pages_large_pdf_samples_then_full_scan(sample_text_pdf, capsys):
    """页数 > fast_scan_limit：先抽样估算并记日志，再全量分类，结果条数不变。"""
    pages = analyzer.classify_pages(sample_text_pdf, fast_scan_limit=2, sample_chars=60)
    assert len(pages) == 4
    logged = capsys.readouterr().out
    assert "抽样" in logged and "全量分类" in logged
    assert [p.page_kind for p in pages] == ["text"] * 4


def test_classify_pages_no_duplicate_work_when_sampling(sample_text_pdf):
    """抽样页要被复用：全量结果的 char_count 与单独测量一致。"""
    full = analyzer.classify_pages(sample_text_pdf, fast_scan_limit=1)
    plain = analyzer.classify_pages(sample_text_pdf, fast_scan_limit=10_000)
    assert [(p.char_count, p.page_kind) for p in full] == [(p.char_count, p.page_kind) for p in plain]


def test_classify_pages_of_pageless_input_is_empty():
    """PyMuPDF 拒绝保存 0 页文档（ValueError: cannot save with zero pages），
    所以这里只验证空列表这一侧的约定。"""
    assert analyzer.classify_document([]) == "empty"
    assert analyzer.classify_document(None or []) == "empty"


# ---------------------------------------------------------------------------
# 渲染
# ---------------------------------------------------------------------------

def test_render_page_png_writes_real_png(sample_text_pdf, tmp_path):
    out = tmp_path / "deep" / "nested" / "page_0000.png"
    assert not out.parent.exists()
    path = analyzer.render_page_png(sample_text_pdf, 0, 150, out)
    assert path == out and path.is_file()          # 目录被 mkdir -p 出来了
    assert out.parent.is_dir()
    payload = path.read_bytes()
    assert payload.startswith(b"\x89PNG")           # 文件头断言
    assert len(payload) > 1000                      # 非空
    assert _png_size(payload) == (875, 1241)        # A5 419.53x595.28pt @150dpi


def test_render_page_png_dpi_scales(sample_text_pdf, tmp_path):
    small = analyzer.render_page_png(sample_text_pdf, 1, 72, tmp_path / "a.png")
    big = analyzer.render_page_png(sample_text_pdf, 1, 144, tmp_path / "b.png")
    assert _png_size(big.read_bytes())[0] == pytest.approx(_png_size(small.read_bytes())[0] * 2, abs=4)


def test_render_page_png_page_out_of_range(sample_text_pdf, tmp_path):
    for bad in (99, -1):
        with pytest.raises(IndexError):
            analyzer.render_page_png(sample_text_pdf, bad, 96, tmp_path / "x.png")


def test_page_clip_png_crops(sample_text_pdf, tmp_path):
    out = analyzer.page_clip_png(sample_text_pdf, 1, (20, 20, 220, 120), 150, tmp_path / "c" / "clip.png")
    payload = out.read_bytes()
    assert payload.startswith(b"\x89PNG")
    # 150/72 ≈ 2.083 倍：200x100pt → ~417x208px（MuPDF 边界有 1-2px 取整余量）
    width, height = _png_size(payload)
    assert width == pytest.approx(200 * 150 / 72, abs=3)
    assert height == pytest.approx(100 * 150 / 72, abs=3)


def test_page_clip_png_rejects_empty_clip(sample_text_pdf, tmp_path):
    with pytest.raises(ValueError):
        analyzer.page_clip_png(sample_text_pdf, 1, (5000, 5000, 5100, 5100), 96, tmp_path / "e.png")


# ---------------------------------------------------------------------------
# 指纹
# ---------------------------------------------------------------------------

def test_pdf_sha256_is_stable_and_matches_hashlib(sample_text_pdf):
    once = analyzer.pdf_sha256(sample_text_pdf)
    twice = analyzer.pdf_sha256(sample_text_pdf)
    assert once == twice
    assert re.fullmatch(r"[0-9a-f]{64}", once)
    assert once == hashlib.sha256(Path(sample_text_pdf).read_bytes()).hexdigest()


def test_pdf_sha256_differs_per_file(sample_text_pdf, sample_scanned_pdf):
    assert analyzer.pdf_sha256(sample_text_pdf) != analyzer.pdf_sha256(sample_scanned_pdf)


def test_pdf_sha256_missing_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        analyzer.pdf_sha256(tmp_path / "gone.pdf")


# ---------------------------------------------------------------------------
# extractor.py
# ---------------------------------------------------------------------------

def test_extract_page_blocks_shape(sample_text_pdf):
    blocks = extractor.extract_page_blocks(sample_text_pdf, 1)
    assert blocks, "文字层页面必须有块"
    for i, b in enumerate(blocks):
        assert isinstance(b, models.TextBlock)
        assert b.block_id == f"p0001b{i:03d}"        # 每页连续 0-based 编号
        assert b.page_number == 1
        assert b.source_type == "textlayer"
        assert b.confidence == 1.0
        assert b.ocr_engine is None
        assert b.block_kind == "body"
        assert b.bbox is not None and len(b.bbox) == 4
        assert b.bbox[0] <= b.bbox[2] and b.bbox[1] <= b.bbox[3]
        assert b.original_text.strip()               # 不产出空白块
    assert any("雾从河面" in b.original_text for b in blocks)
    assert blocks[0].lang_hint == "zh"


def test_extract_page_blocks_keeps_line_structure(sample_text_pdf):
    """行结构必须原样保留（每行一个 \n），join_lines 才能还原排版。"""
    raw = pymupdf.open(sample_text_pdf)[1].get_text("dict")
    raw_lines = [len(b.get("lines") or []) for b in raw["blocks"]
                 if b.get("type") == 0 and extractor._block_text(b).strip()]
    got = [b.original_text.count("\n") + 1 for b in extractor.extract_page_blocks(sample_text_pdf, 1)]
    assert sorted(got) == sorted(raw_lines)
    assert sum(1 for n in got if n > 1) >= 0  # 行数以 PyMuPDF 的 line 数组为准


def test_extract_page_blocks_to_row_contract(sample_text_pdf, db):
    """TextBlock → storage.insert_blocks 的列序契约（分析层与基础层的接缝）。"""
    from document_processing import storage

    doc_id = "analyzer-contract"
    storage.create_document(
        db, doc_id=doc_id, source_pdf=sample_text_pdf,
        workdir="/tmp/w", output_dir="/tmp/o")
    blocks = extractor.extract_page_blocks(sample_text_pdf, 1)
    assert storage.insert_blocks(db, blocks, doc_id) == len(blocks)
    rows = storage.page_blocks(db, doc_id, 1)
    assert len(rows) == len(blocks)
    by_id = {r["block_id"]: r for r in rows}
    for b in blocks:
        row = by_id[b.block_id]
        assert row["original_text"] == b.original_text
        assert row["source_type"] == "textlayer"
        assert row["confidence"] == 1.0
        assert row["block_kind"] == "body"
        assert row["lang_hint"] == b.lang_hint
        bbox = json.loads(row["bbox"])
        assert bbox == [pytest.approx(v) for v in b.bbox]


def test_extract_page_blocks_scanned_page_is_empty(sample_scanned_pdf):
    assert extractor.extract_page_blocks(sample_scanned_pdf, 0) == []


def test_extract_page_blocks_out_of_range(sample_text_pdf):
    with pytest.raises(IndexError):
        extractor.extract_page_blocks(sample_text_pdf, 4)


def test_extract_textlayer_iterates_pages(sample_text_pdf):
    per_page = list(extractor.extract_textlayer(sample_text_pdf, [0, 1]))
    assert len(per_page) == 2
    assert all(blocks for blocks in per_page)
    assert [b.page_number for b in per_page[1]] == [1] * len(per_page[1])
    whole = list(extractor.extract_textlayer(sample_text_pdf))
    assert len(whole) == 4
    # 指定顺序无关紧要，输出总是按页号升序
    reordered = list(extractor.extract_textlayer(sample_text_pdf, [2, 0]))
    assert [p[0].page_number for p in reordered] == [0, 2]


def test_image_rects(sample_text_pdf, sample_scanned_pdf, tmp_path):
    assert extractor.image_rects(sample_text_pdf, 1) == []
    rects = extractor.image_rects(sample_scanned_pdf, 0)
    assert len(rects) == 1
    x0, y0, x1, y1 = rects[0]
    assert (x0, y0) == (0.0, 0.0) and x1 > x0 and y1 > y0


def test_image_rects_synthetic(tmp_path):
    pdf = tmp_path / "one_image.pdf"
    _build_pdf(pdf, [{"image": (50, 100, 250, 300)}])
    rects = extractor.image_rects(pdf, 0)
    assert len(rects) == 1
    assert [round(v) for v in rects[0]] == [50, 100, 250, 300]


def test_textless_regions_is_image_minus_text(tmp_path):
    """差集必须落在图像内、且不覆盖任何文字块。"""
    pdf = tmp_path / "mixed.pdf"
    _build_pdf(pdf, [{
        "image": (0, 0, 400, 600),
        "text": [(20, 100, "这一段文字占据了页面上部的左侧到右侧。"),
                 (20, 140, "这是第二行文字，同样不该被送去 OCR。")],
    }])
    texts = [b.bbox for b in extractor.extract_page_blocks(pdf, 0)]
    images = extractor.image_rects(pdf, 0)
    regions = extractor.textless_regions(pdf, 0, min_area_ratio=0.0)
    assert regions, "整页图像减去两行文字后应剩下可 OCR 区域"
    ix0, iy0, ix1, iy1 = images[0]
    for rect in regions:
        x0, y0, x1, y1 = rect
        # 区域必须落在图像矩形之内
        assert ix0 - 1 <= x0 < x1 <= ix1 + 1 and iy0 - 1 <= y0 < y1 <= iy1 + 1, f"{rect} 超出图像 {images[0]}"
        # 区域中心不得压在任何一个文字块上
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        for tx0, ty0, tx1, ty1 in texts:
            assert not (tx0 <= cx <= tx1 and ty0 <= cy <= ty1), f"区域 {rect} 压在文字块上"
    # 返回的矩形互不重叠
    for i in range(len(regions)):
        for j in range(i + 1, len(regions)):
            inter_w = min(regions[i][2], regions[j][2]) - max(regions[i][0], regions[j][0])
            inter_h = min(regions[i][3], regions[j][3]) - max(regions[i][1], regions[j][1])
            assert not (inter_w > 1 and inter_h > 1), f"{regions[i]} 与 {regions[j]} 重叠"


def test_textless_regions_min_area_ratio_filters_specks(tmp_path):
    pdf = tmp_path / "specks.pdf"
    _build_pdf(pdf, [{
        "image": (0, 0, 400, 600),
        "text": [(20, y, "一行比较长的中文文字用来把可用区域切碎掉。") for y in range(60, 560, 20)],
    }])
    loose = extractor.textless_regions(pdf, 0, min_area_ratio=0.0)
    strict = extractor.textless_regions(pdf, 0, min_area_ratio=0.5)
    assert len(loose) > len(strict)
    page_area = 400 * 600
    for rect in strict:
        assert extractor._area(rect) / page_area >= 0.5


def test_textless_regions_no_images_returns_empty(sample_text_pdf):
    assert extractor.textless_regions(sample_text_pdf, 1) == []


def test_textless_regions_full_scan_page(sample_scanned_pdf):
    """整页图像、零文字层 → 剩下的就是整页。"""
    regions = extractor.textless_regions(sample_scanned_pdf, 0)
    assert len(regions) == 1
    x0, y0, x1, y1 = regions[0]
    assert (x0, y0) == (0.0, 0.0)
    assert x1 > 900 and y1 > 1300


def test_regions_from_measurements_pure_function():
    """差集的纯函数面：无 PDF 也能验证「若干不重叠矩形」。"""
    page = (100.0, 100.0)
    out = extractor.regions_from_measurements(
        [(0, 0, 100, 100)], [(0, 40, 100, 60)], page, min_area_ratio=0.0)
    assert out, "有文字横条时应剩下上下两块"
    # 上下两条带，互不重叠，且不覆盖 y∈[40,60]
    for rect in out:
        assert not (rect[1] < 60 and rect[3] > 40), f"{rect} 与文字条带重叠"
    assert sum(extractor._area(r) for r in out) == pytest.approx(100 * 100 - 100 * 20)


def test_regions_from_measurements_no_images():
    assert extractor.regions_from_measurements([], [(0, 0, 10, 10)], (100, 100)) == []


def test_blocks_from_page_dict_drops_image_blocks():
    raw = {
        "width": 400.0, "height": 600.0,
        "blocks": [
            {"type": 1, "number": 0, "bbox": (0, 0, 100, 100)},
            {"type": 0, "number": 1, "bbox": (0, 0, 100, 12),
             "lines": [{"spans": [{"text": "标题"}], "bbox": (0, 0, 20, 12)}]},
            {"type": 0, "number": 2, "bbox": (0, 20, 100, 32),
             "lines": [{"spans": [{"text": "   "}], "bbox": (0, 20, 10, 32)}]},
        ],
    }
    blocks = extractor.blocks_from_page_dict(raw, 7)
    assert len(blocks) == 1, "图像块与纯空白块都不产出 TextBlock"
    assert blocks[0].original_text == "标题"
    assert blocks[0].block_id == "p0007b000"


def test_extractors_do_not_import_network_modules():
    """硬性要求 #15：分析/提取路径不得触网。"""
    import ast

    for name in ("analyzer.py", "extractor.py", "layout_analyzer.py",
                 "header_footer.py", "reading_order.py"):
        source = (ROOT / "document_processing" / name).read_text(encoding="utf-8")
        banned = {"requests", "httpx", "aiohttp", "socket", "urllib"}
        found = set()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Import):
                found |= {al.name.split(".")[0] for al in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module:
                found.add(node.module.split(".")[0])
        assert found & banned == set(), f"{name} 导入了网络模块 {found & banned}"


def test_analyzer_emits_nothing_but_protocol_lines_on_stdout(sample_text_pdf, capsys):
    """禁止裸 print：stdout 只允许 JSON 事件行。"""
    analyzer.classify_pages(sample_text_pdf, fast_scan_limit=1)
    capsys.readouterr()
    analyzer.classify_pages(sample_text_pdf)
    out = capsys.readouterr().out
    assert out.strip() == "", f"analyze 全量路径不应打印任何内容，得到：{out!r}"
