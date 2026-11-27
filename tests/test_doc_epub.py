"""Tests for document_processing 成书层（cover + ebook_builder）。

**Offline contract:** no OCR, no Calibre, no network, and — crucially — the
tests never depend on 分析层 being delivered yet: ``reading_order`` is
monkeypatched with a minimal local stand-in (1 block → 1 paragraph), so this
file passes before ``analyzer/extractor/reading_order`` exist and after.

Cover the hard requirements end-to-end:
* EPUB text comes from ``v_effective_blocks`` (corrections visible,
  original_text byte-immutable);
* header/footer/page_number blocks excluded (tagging, not deletion);
* all text html-escaped; Chinese survives the round-trip;
* cover present/absent both build fine; failures → None, never raise.
"""

from __future__ import annotations

import sys
import types
import zipfile

import pytest
from lxml import html as lhtml

from document_processing import cover as cover_mod
from document_processing import ebook_builder
from document_processing import models, storage
from document_processing.config import DocConfig

pytestmark = [
    pytest.mark.filterwarnings("ignore::UserWarning"),
    pytest.mark.filterwarnings("ignore::FutureWarning"),
]

DOC = "doc-epub"

HDR = "《雾中来信》 · 测试版"       # 页眉文本，绝不应出现在 EPUB 里
FTR = "雾中来信 · 第三章"           # 页脚文本
PGN = "- 42 -"                     # 页码文本
T1 = "第一章 起风"
P1 = "风从河面刮过来，带着湿气。"
P2 = "旧信躺在桌上，边角已经磨圆了。"
T2 = "第二章 落雨"
P3 = "雨点敲在窗上，像有人在试探。"
P4 = "远处的灯塔把水面切成两半。"

# 正文段落（含标题段，共 6 段）+ 页眉/页脚/页码块
BODY_SEQ = [T1, P1, P2, T2, P3, P4]


# ---------------------------------------------------------------------------
# fixtures / helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_ro(monkeypatch):
    """分析层替身：blocks_to_paragraphs / paragraphs_with_anchors /
    page_index_from_anchors。

    最小实现：每块 = 一段（去空白、按 (page_number, order_index) 排序），
    anchor = f"{page}:{block_id}" —— 与 CONTRACT「A」段签名一致。
    ★ 排序必须页优先：paragraphs_from_db 现在一次把全书的块交给分析层
      （跨块缝合需要全书版心统计），而 order_index 是**每页从 0 重新计数**的，
      只按 order_index 排会把不同页的块交错起来。真实 reading_order._ordered
      就是 (page_number, order_index)。"""
    mod = types.ModuleType("document_processing.reading_order")

    def _ordered(blocks):
        return sorted(blocks, key=lambda b: (int(b.page_number), int(b.order_index),
                                             b.block_id))

    def blocks_to_paragraphs(blocks, *, join=True, body_only=False, stitch=False):
        out = []
        for b in _ordered(blocks):
            t = " ".join(str(b.original_text).split())
            if t:
                out.append(t)
        return out

    def paragraphs_with_anchors(blocks, *, join=True, body_only=False, stitch=False):
        out = []
        for b in _ordered(blocks):
            t = " ".join(str(b.original_text).split())
            if t:
                out.append((t, f"{b.page_number}:{b.block_id}"))
        return out

    def page_index_from_anchors(pairs):
        per_page: dict[int, int] = {}
        for _t, a in pairs:
            p = int(str(a).split(":", 1)[0])
            per_page[p] = per_page.get(p, 0) + 1
        index, running = [], 0
        for p in range(max(per_page) + 1) if per_page else []:
            index.append(running)
            running += per_page.get(p, 0)
        return index

    mod.blocks_to_paragraphs = blocks_to_paragraphs
    mod.paragraphs_with_anchors = paragraphs_with_anchors
    mod.page_index_from_anchors = page_index_from_anchors
    # 两个键都注入：包路径（正常）+ 顶层名（脚本回退）
    monkeypatch.setitem(sys.modules, "document_processing.reading_order", mod)
    monkeypatch.setitem(sys.modules, "reading_order", mod)
    return mod


def mkblk(page, idx, text, kind="body"):
    return models.TextBlock(
        page_number=page,
        block_id=models.TextBlock.make_block_id(page, idx),
        original_text=text,
        confidence=1.0,
        block_kind=kind,
        order_index=idx,
    )


@pytest.fixture
def seeded(db, fake_ro):
    """一条文档：2 页正文 + 每页页眉/页脚/页码；page_states 已写。"""
    storage.create_document(db, doc_id=DOC, source_pdf="fixture.pdf",
                            workdir="/tmp/w", output_dir="/tmp/o")
    storage.insert_blocks(db, [
        mkblk(0, 0, T1), mkblk(0, 1, P1), mkblk(0, 2, P2),
        mkblk(0, 3, HDR, kind="header"), mkblk(0, 4, PGN, kind="page_number"),
        mkblk(1, 0, T2), mkblk(1, 1, P3), mkblk(1, 2, P4),
        mkblk(1, 3, HDR, kind="header"), mkblk(1, 4, FTR, kind="footer"),
    ], DOC)
    for page in (0, 1):
        storage.upsert_page_state(db, DOC, page, page_kind="text")
    return db


def make_cfg(tmp_path, doc_id=DOC, **kw) -> DocConfig:
    cfg = DocConfig(doc_root=str(tmp_path / "lib"), doc_id=doc_id,
                    title="雾中来信", author="测试作者", language="zh",
                    chapters="auto", **kw)
    cfg.ensure_dirs()
    return cfg


def read_book(epub_path):
    from ebooklib import epub
    return epub.read_epub(str(epub_path), options={"ignore_ncx": True})


def chapter_items(book):
    from ebooklib import ITEM_DOCUMENT
    return sorted((i for i in book.get_items_of_type(ITEM_DOCUMENT)
                   if i.get_name().startswith("chap_")), key=lambda x: x.get_name())


def doc_tree(item):
    """get_body_content() 返回无编码声明的 UTF-8 字节 → 先 decode 再 parse。"""
    return lhtml.fromstring(item.get_body_content().decode("utf-8"))


def doc_paragraphs(item):
    return [p.text_content() for p in doc_tree(item).xpath("//p")]


def doc_headings(item):
    tree = doc_tree(item)
    return [h.text_content() for h in tree.xpath("//h1 | //h2 | //h3")]


# ---------------------------------------------------------------------------
# 1. 端到端：build_epub → 反读
# ---------------------------------------------------------------------------


def test_build_epub_end_to_end(seeded, tmp_path):
    conn = seeded
    cfg = make_cfg(tmp_path)
    out = ebook_builder.build_epub(conn, cfg, DOC, cfg.resolved_output_dir() / "book.epub")

    assert out.is_file() and out.stat().st_size > 0
    assert zipfile.is_zipfile(str(out))

    book = read_book(out)
    chs = chapter_items(book)
    # 章节数 = 2（启发式在「auto」无书签时按标题切分）
    assert len(chs) == 2
    assert [doc_headings(c) for c in chs] == [[T1], [T2]]
    assert [doc_paragraphs(c) for c in chs] == [[P1, P2], [P3, P4]]

    # 目录非空且指向章节文件
    assert len(book.toc) == 2
    assert {t.href for t in book.toc} == {"chap_0000.xhtml", "chap_0001.xhtml"}

    # 页眉/页脚/页码一律不进 EPUB（按 block_kind 过滤生效）
    all_bytes = b"".join(i.get_content() for i in book.get_items())
    for banned in (HDR, FTR, PGN):
        assert banned.encode("utf-8") not in all_bytes

    # 中文不乱码：反读文本 == 插入原文（标题以 h1 呈现，正文以 p 呈现）
    texts = [t for c in chs for t in doc_headings(c) + doc_paragraphs(c)]
    assert texts == BODY_SEQ

    # metadata
    assert book.get_metadata("DC", "title")[0][0] == "雾中来信"
    assert book.get_metadata("DC", "language")[0][0] == "zh-CN"
    assert book.get_metadata("DC", "creator")[0][0] == "测试作者"
    assert book.get_metadata("DC", "identifier")[0][0] == DOC


def test_epub_contains_kindle_css(seeded, tmp_path):
    conn = seeded
    cfg = make_cfg(tmp_path)
    out = ebook_builder.build_epub(conn, cfg, DOC, cfg.resolved_output_dir() / "b.epub")
    css = zipfile.ZipFile(str(out)).read("EPUB/style/main.css").decode("utf-8")
    assert "line-height: 1.6" in css and "text-indent: 2em" in css
    assert "page-break-before: always" in css
    assert "chapter-first-heading" in css  # 首章除外机制
    for banned in ("position: absolute", "px"):
        assert banned not in css, f"CSS 不应包含 {banned!r}（重排设备）"


def test_chapter_split_chars(seeded, tmp_path):
    conn = seeded
    cfg = make_cfg(tmp_path, chapter_split_chars=25)  # 每章 >25 字 → 拆
    out = ebook_builder.build_epub(conn, cfg, DOC, cfg.resolved_output_dir() / "s.epub")
    chs = chapter_items(read_book(out))
    titles = [doc_headings(c)[0] for c in chs]
    assert any("（1/" in t for t in titles), titles
    # 段落在拆分后仍守恒（标题段除外——标题只渲染一次，见 _chapter_xhtml 注释）
    flat = [p for c in chs for p in doc_paragraphs(c)]
    assert flat == [P1, P2, P3, P4]


# ---------------------------------------------------------------------------
# 2. 校正生效 + 原文逐字节不变
# ---------------------------------------------------------------------------


def test_correction_visible_and_original_immutable(seeded, tmp_path):
    conn = seeded
    corrected = "旧信躺在桌上，边角磨圆了，露出邮戳。"
    page, block = 0, models.TextBlock.make_block_id(0, 2)  # P2 所在块
    before = conn.execute(
        "SELECT original_text FROM ocr_blocks WHERE document_id=? AND page_number=? AND block_id=?",
        (DOC, page, block)).fetchone()["original_text"]

    storage.upsert_correction(conn, document_id=DOC, page_number=page,
                              block_id=block, corrected_text=corrected,
                              corrected_by="human")

    cfg = make_cfg(tmp_path)
    out = ebook_builder.build_epub(conn, cfg, DOC, cfg.resolved_output_dir() / "c.epub")
    flat = [p for c in chapter_items(read_book(out)) for p in doc_paragraphs(c)]
    assert corrected in flat          # EPUB 用校正后文本（走视图）
    assert P2 not in flat             # 原文不再是正文来源

    # ★ 硬性要求 #5 #6：original_text 逐字节未动
    after = conn.execute(
        "SELECT original_text FROM ocr_blocks WHERE document_id=? AND page_number=? AND block_id=?",
        (DOC, page, block)).fetchone()["original_text"]
    assert after.encode("utf-8") == before.encode("utf-8") == P2.encode("utf-8")
    origin = conn.execute(
        "SELECT text_origin FROM v_effective_blocks WHERE document_id=? AND page_number=? AND block_id=?",
        (DOC, page, block)).fetchone()["text_origin"]
    assert origin == "human"


def test_paragraphs_from_db_uses_view_and_anchors(seeded):
    conn = seeded
    paras = ebook_builder.paragraphs_from_db(conn, DOC)
    assert [t for t, _ in paras] == BODY_SEQ       # header/footer/page_number 不在
    assert [a for _, a in paras] == [
        "0:p0000b000", "0:p0000b001", "0:p0000b002",
        "1:p0001b000", "1:p0001b001", "1:p0001b002"]


# ---------------------------------------------------------------------------
# 3. html.escape
# ---------------------------------------------------------------------------


def test_html_escape_roundtrip(db, fake_ro, tmp_path):
    conn = db
    doc_id = "doc-xss"
    evil = "系统报错：<script>alert('xss')</script> 已 & 被处理。"
    storage.create_document(conn, doc_id=doc_id, source_pdf="x.pdf",
                            workdir="/tmp/w", output_dir="/tmp/o")
    storage.insert_blocks(conn, [mkblk(0, 0, evil), mkblk(0, 1, "正常段落。")], doc_id)
    cfg = DocConfig(doc_root=str(tmp_path / "lib"), doc_id=doc_id, language="zh")
    cfg.ensure_dirs()
    out = ebook_builder.build_epub(conn, cfg, doc_id, cfg.resolved_output_dir() / "x.epub")

    item = chapter_items(read_book(out))[0]
    tree = doc_tree(item)
    assert tree.xpath("//script") == []                      # 不产生额外元素
    assert doc_paragraphs(item)[0] == evil                   # & 与 <> 正确还原
    raw = item.get_body_content().decode("utf-8")
    assert "&lt;script&gt;" in raw and "<script>" not in raw  # 源码层面仍是转义形态


# ---------------------------------------------------------------------------
# 4. 封面
# ---------------------------------------------------------------------------


def test_cover_embedded_when_present(seeded, tmp_path):
    import io

    from PIL import Image
    conn = seeded
    cfg = make_cfg(tmp_path)
    buf = io.BytesIO()
    Image.new("RGB", (60, 40), (20, 90, 200)).save(buf, "JPEG")
    jpg_bytes = buf.getvalue()
    (cfg.resolved_workdir() / "cover.jpg").write_bytes(jpg_bytes)
    out = ebook_builder.build_epub(conn, cfg, DOC, cfg.resolved_output_dir() / "cv.epub")
    zf = zipfile.ZipFile(str(out))
    names = zf.namelist()
    assert any(n.endswith("cover.jpg") for n in names), names
    opf = zf.read("EPUB/content.opf")
    assert b'name="cover"' in opf and b"cover-img" in opf   # set_cover 的 meta 标记
    cover_items = [i for i in read_book(out).get_items()
                   if i.get_name().endswith("cover.jpg")]
    assert cover_items and cover_items[0].get_content() == jpg_bytes


def test_build_ok_without_cover(seeded, tmp_path):
    conn = seeded
    cfg = make_cfg(tmp_path)  # workdir 里没有任何 cover 文件
    out = ebook_builder.build_epub(conn, cfg, DOC, cfg.resolved_output_dir() / "nc.epub")
    assert out.is_file() and out.stat().st_size > 0
    assert len(chapter_items(read_book(out))) == 2


# ---------------------------------------------------------------------------
# 5. language_to_epub 全分支
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("raw,expect", [
    ("zh", "zh-CN"), ("ZH", "zh-CN"), ("zh-CN", "zh-CN"), ("zh-Hans", "zh-CN"),
    ("zh-tw", "zh-TW"), ("zh-Hant", "zh-TW"), ("ZH-HK", "zh-TW"),
    ("en", "en"), ("EN", "en"), ("ja", "ja"),
    ("de", None), ("fr", None), ("", None), ("   ", None), (None, None),
])
def test_language_to_epub(raw, expect):
    assert ebook_builder.language_to_epub(raw) == expect


def test_unknown_language_skips_set_language(db, fake_ro, tmp_path):
    conn = db
    doc_id = "doc-de"
    storage.create_document(conn, doc_id=doc_id, source_pdf="x.pdf",
                            workdir="/tmp/w", output_dir="/tmp/o")
    storage.insert_blocks(conn, [mkblk(0, 0, "Ein normaler Absatz.")], doc_id)
    cfg = DocConfig(doc_root=str(tmp_path / "lib"), doc_id=doc_id, language="de")
    cfg.ensure_dirs()
    out = ebook_builder.build_epub(conn, cfg, doc_id, cfg.resolved_output_dir() / "d.epub")
    book = read_book(out)
    assert book.get_metadata("DC", "language") == []   # 未知语言 → 不写 dc:language


# ---------------------------------------------------------------------------
# 6. build_txt
# ---------------------------------------------------------------------------


def test_build_txt(seeded, tmp_path):
    conn = seeded
    out = ebook_builder.build_txt(conn, DOC, tmp_path / "book" / "novel.txt")
    assert out.is_file()
    text = out.read_text(encoding="utf-8")   # UTF-8 可解码
    assert text.rstrip("\n").split("\n\n") == BODY_SEQ   # 标题前空行、段落间空行、顺序正确
    assert HDR not in text and FTR not in text and PGN not in text


# ---------------------------------------------------------------------------
# 7. cover.py 对真实 PDF 的行为
# ---------------------------------------------------------------------------


def test_extract_cover_renders_when_no_image(sample_text_pdf, tmp_path):
    """sample_text.pdf 无内嵌图 → 必须渲染第 0 页兜底，且返回存在的非空文件。"""
    got = cover_mod.extract_cover(sample_text_pdf, tmp_path, fallback_dpi=96)
    assert got is not None and got.is_file()
    assert got.suffix == ".png" and got.stat().st_size > 0
    assert got.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_extract_cover_prefers_embedded_image(tmp_path):
    pytest.importorskip("pymupdf")
    import pymupdf as fitz
    pdf = tmp_path / "img.pdf"
    doc = fitz.open()
    page = doc.new_page(width=240, height=320)
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 120, 160))
    pix.set_rect(pix.irect, (200, 30, 30))
    page.insert_image(fitz.Rect(20, 20, 140, 180), pixmap=pix)
    big = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 40, 40))
    big.set_rect(big.irect, (0, 200, 0))
    page.insert_image(fitz.Rect(150, 150, 190, 190), pixmap=big)  # 小的第二张
    doc.save(str(pdf))
    doc.close()

    got = cover_mod.extract_cover(pdf, tmp_path / "out")
    assert got is not None and got.is_file()
    assert got.suffix in (".jpg", ".png")
    from PIL import Image
    with Image.open(got) as im:
        assert max(im.size) <= 3000


def test_extract_cover_shrinks_oversized(tmp_path):
    """任一边 > 3000px 的封面必须等比缩到 ≤3000（Kindle 不需要更大）。"""
    pytest.importorskip("pymupdf")
    import pymupdf as fitz
    from PIL import Image
    pdf = tmp_path / "big.pdf"
    doc = fitz.open()
    page = doc.new_page(width=240, height=320)
    pix = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 3600, 1500))
    pix.set_rect(pix.irect, (30, 60, 180))
    page.insert_image(fitz.Rect(0, 0, 240, 320), pixmap=pix)
    doc.save(str(pdf))
    doc.close()

    got = cover_mod.extract_cover(pdf, tmp_path / "out", fallback_dpi=72)
    assert got is not None
    with Image.open(got) as im:
        w, h = im.size
    assert max(w, h) <= 3000
    assert abs(w / h - 3600 / 1500) < 0.02   # 等比


@pytest.mark.parametrize("bad", ["/nowhere/does-not-exist.pdf"])
def test_extract_cover_missing_pdf_returns_none(bad, tmp_path):
    assert cover_mod.extract_cover(bad, tmp_path) is None   # 不抛异常
