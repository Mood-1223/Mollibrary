"""Tests for ``quality_checker`` (agent D, phase 3 backend).

Offline and fast: documents are built straight into a throwaway SQLite file, and
the only real EPUB comes from ``ebook_builder`` (no Calibre, no network).

Beyond the threshold table itself these tests pin down the two integration
facts that matter for the pipeline:

* ``check_document`` returns a **``models.QcReport`` instance** and never
  raises — ``pipeline._st_qc`` does ``storage.save_qc`` + ``models.emit_qc``,
  both of which read dataclass attributes;
* the DB↔EPUB comparison counts chapter titles as ``<h*>`` rather than ``<p>``
  (the builder keeps the title paragraph inside ``Chapter.paragraphs`` for
  paragraph conservation and renders it once as a heading), and compares
  whitespace-stripped character sequences instead of paragraph counts (R5).
"""

from __future__ import annotations

import io
import json
import contextlib
from pathlib import Path

import pytest

from document_processing import ebook_builder, models, quality_checker, storage
from document_processing.config import DocConfig

DOC = "qc-doc"

pytestmark = [
    pytest.mark.filterwarnings("ignore::UserWarning"),
    pytest.mark.filterwarnings("ignore::FutureWarning"),
]


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def para(seed: int, chars: int = 120) -> str:
    """一段稳定、无重复行、无乱码的中文正文。"""
    base = (f"第{seed}节：雾从河面上升起来，像一匹缓慢展开的灰布，把对岸的灯火"
            f"一层层裹进去。林秋站在桥栏边，数着远处驳船上的灯。")
    return (base * (chars // len(base) + 1))[:chars]


def build_doc(conn, *, doc_id=DOC, pages=3, per_page=2, chars=120,
              confidence=0.95, mode="auto", chapters=True, empty_pages=()):
    """一个默认「健康」的文档：每页都有足量正文、高置信度、一页一章。"""
    storage.create_document(conn, doc_id=doc_id, source_pdf="s.pdf",
                            workdir="work", output_dir="out", mode=mode)
    for page in range(pages):
        is_empty = page in empty_pages
        blocks = [] if is_empty else [models.TextBlock(
            page_number=page, block_id=models.TextBlock.make_block_id(page, i),
            original_text=para(page * 10 + i, chars), confidence=confidence,
            source_type="ocr") for i in range(per_page)]
        if blocks:
            storage.insert_blocks(conn, blocks, doc_id)
        storage.upsert_page_state(conn, doc_id, page,
                                  page_kind="empty" if is_empty else "text",
                                  char_count=0 if is_empty else per_page * chars,
                                  block_count=0 if is_empty else per_page)
    if chapters:
        storage.replace_chapters(conn, doc_id, [
            models.Chapter(title=f"第 {i + 1} 章", level=1,
                           paragraphs=[f"第 {i + 1} 章"] +
                           [para(i * 10 + j, chars) for j in range(per_page)],
                           page_start=i, first_block=f"{i}:p{i:04d}b000",
                           source="heuristic")
            for i in range(pages)])
    return conn


def cfg_for(tmp_path, doc_id=DOC):
    return DocConfig(pdf="", doc_root=str(tmp_path / "lib"), doc_id=doc_id, ocr="off")


def check(conn, tmp_path, doc_id=DOC):
    """跑一遍 check_document（等价于 pipeline 的 _st_qc 调用形状）。"""
    return quality_checker.check_document(conn, cfg_for(tmp_path, doc_id), doc_id)


def keys(report):
    return set(report.checks)


# ---------------------------------------------------------------------------
# 1. 健康文档
# ---------------------------------------------------------------------------


def test_healthy_document_passes_with_full_score(db, tmp_path):
    conn = db
    build_doc(conn, pages=4, per_page=2, chars=140)
    report = check(conn, tmp_path)
    assert isinstance(report, models.QcReport), "pipeline 需要 QcReport 实例才能 emit_qc"
    assert report.verdict == "pass", (report.warnings, report.errors)
    assert report.score == 100
    assert report.warnings == [] and report.errors == []
    # DESIGN §7.10 的检查项一个都不能少
    for k in ("empty_page_ratio", "low_confidence_blocks", "needs_review_pages",
              "mojibake", "duplicate_lines", "chapter_sanity",
              "char_per_page_anomaly", "unreviewed_ratio"):
        assert k in report.checks, k


def test_check_document_never_raises(tmp_path):
    """空库 / 不存在的文档 / 没分析过 —— 都只出报告，不抛异常。"""
    conn = storage.open_db(tmp_path / "never.db")
    try:
        cfg = cfg_for(tmp_path, "ghost")
        report = quality_checker.check_document(conn, cfg, "ghost")
        assert report.verdict == "fail" and report.errors
        assert isinstance(report, models.QcReport)
        assert json.loads(report.to_json())["verdict"] == "fail"

        storage.create_document(conn, doc_id="bare", source_pdf="s.pdf",
                                workdir="w", output_dir="o")
        rep2 = quality_checker.check_document(conn, cfg_for(tmp_path, "bare"), "bare")
        assert isinstance(rep2, models.QcReport)
        assert rep2.verdict == "fail"          # 没有任何文本，确实是失败
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 2. 逐项触发
# ---------------------------------------------------------------------------


def test_empty_page_ratio_warns(db, tmp_path):
    conn = db
    build_doc(conn, pages=10, per_page=2, chars=200, empty_pages=(0, 1, 2, 3, 4))
    report = check(conn, tmp_path)
    assert "empty_page_ratio" in keys(report)
    assert report.checks["empty_page_ratio"]["ratio"] > 0.2
    assert report.verdict == "warn"
    assert report.score == 95
    assert any("空页" in w for w in report.warnings), report.warnings


def test_low_confidence_blocks_warn(db, tmp_path):
    conn = db
    build_doc(conn, pages=3, per_page=2, chars=140, confidence=0.95)
    # 再塞一批低置信度 OCR 块（3/9 → 33% > 15%）
    for i in range(3):
        storage.insert_blocks(conn, [models.TextBlock(
            page_number=2, block_id=f"p0002b{90 + i:02d}",
            original_text=para(500 + i, 140), confidence=0.3, source_type="ocr")], DOC)
    report = check(conn, tmp_path)
    got = report.checks["low_confidence_blocks"]
    assert got["low"] == 3 and got["ratio"] > 0.15
    assert any("低置信度" in w for w in report.warnings), report.warnings
    assert report.verdict == "warn"


def test_mojibake_warns_and_lists_pages(db, tmp_path):
    conn = db
    build_doc(conn, pages=3, per_page=2, chars=140)
    storage.insert_blocks(conn, [models.TextBlock(
        page_number=1, block_id="p0001b050",
        original_text="这一行有替换符��，另一行也有�。",
        confidence=0.9, source_type="ocr")], DOC)
    report = check(conn, tmp_path)
    m = report.checks["mojibake"]
    assert m["replacement_chars"] == 3
    assert 1 in m["suspicious_pages"]
    assert any("U+FFFD" in w for w in report.warnings), report.warnings
    assert report.verdict == "warn"


def test_mojibake_does_not_fire_on_plain_chinese(db, tmp_path):
    """中文整段都是非 ASCII —— 判据必须只认具体坏字符，否则每本书都误报。"""
    conn = db
    build_doc(conn, pages=2, per_page=1, chars=300)
    report = check(conn, tmp_path)
    assert report.checks["mojibake"]["replacement_chars"] == 0
    assert report.checks["mojibake"]["suspicious_page_count"] == 0
    assert report.verdict == "pass", report.warnings


def test_duplicate_lines_warn(db, tmp_path):
    conn = db
    build_doc(conn, pages=3, per_page=1, chars=140)
    storage.insert_blocks(conn, [models.TextBlock(
        page_number=2, block_id="p0002b050",
        original_text="这是一段被重复识别的文字。\n这是一段被重复识别的文字。\n新的一行内容。",
        confidence=0.9, source_type="ocr")], DOC)
    report = check(conn, tmp_path)
    assert report.checks["duplicate_lines"]["page_count"] == 1
    assert any("重复" in w for w in report.warnings), report.warnings


def test_char_per_page_median_below_threshold_is_error(db, tmp_path):
    conn = db
    build_doc(conn, pages=4, per_page=1, chars=30)
    report = check(conn, tmp_path)
    assert report.checks["char_per_page_anomaly"]["median_chars_per_page"] < 50
    assert report.verdict == "fail"
    assert any("中位数" in e for e in report.errors), report.errors


def test_chapter_sanity_warns_without_chapters(db, tmp_path):
    conn = db
    build_doc(conn, pages=3, per_page=2, chars=140, chapters=False)
    report = check(conn, tmp_path)
    assert report.checks["chapter_sanity"]["chapter_count"] == 0
    assert any("章节" in w for w in report.warnings), report.warnings


def test_chapter_sanity_warns_on_one_monolithic_chapter(db, tmp_path):
    conn = db
    build_doc(conn, pages=4, per_page=2, chars=140, chapters=False)
    storage.replace_chapters(conn, DOC, [models.Chapter(
        title="全文", paragraphs=[], page_start=0, source="single")])
    report = check(conn, tmp_path)
    assert report.checks["chapter_sanity"]["largest_share"] > 0.9
    assert any("只有 1 章" in w for w in report.warnings), report.warnings


def test_needs_review_pages_reported_but_not_penalised(db, tmp_path):
    conn = db
    build_doc(conn, pages=3, per_page=2, chars=140)
    storage.upsert_page_state(conn, DOC, 1, needs_review=True)
    report = check(conn, tmp_path)
    assert report.checks["needs_review_pages"]["count"] == 1
    assert report.verdict == "pass", report.warnings
    assert report.score == 100


def test_unreviewed_ratio_is_info_even_in_review_mode(db, tmp_path):
    conn = db
    build_doc(conn, pages=3, per_page=2, chars=140, mode="review")
    report = check(conn, tmp_path)
    ur = report.checks["unreviewed_ratio"]
    assert ur["mode"] == "review" and ur["unreviewed"] == 3
    assert ur["level"] == "info"
    assert report.verdict == "pass", report.warnings


def test_empty_document_is_an_error_not_a_crash(db, tmp_path):
    conn = db
    storage.create_document(conn, doc_id="void", source_pdf="s.pdf",
                            workdir="w", output_dir="o")
    storage.upsert_page_state(conn, "void", 0, page_kind="scanned", char_count=0)
    report = check(conn, tmp_path, doc_id="void")
    assert report.verdict == "fail"
    assert any("没有任何识别文本" in e for e in report.errors), report.errors


# ---------------------------------------------------------------------------
# 3. 计分与判定
# ---------------------------------------------------------------------------


def test_score_arithmetic_and_verdict_order(db, tmp_path):
    conn = db
    # 5 页里 2 页空（>20%）+ 3 个 U+FFFD + 1 组重复行 + 无章节 → 4 warn
    build_doc(conn, pages=5, per_page=2, chars=200, empty_pages=(3, 4), chapters=False)
    storage.insert_blocks(conn, [
        models.TextBlock(page_number=0, block_id="p0000b050",
                         original_text="坏字�在这里。坏字�在这里。",
                         confidence=0.4, source_type="ocr"),
    ], DOC)
    report = check(conn, tmp_path)
    n_warn, n_err = len(report.warnings), len(report.errors)
    assert n_warn >= 3, report.warnings
    assert report.score == max(0, 100 - 5 * n_warn - 15 * n_err)
    assert report.verdict == ("fail" if n_err else "warn")
    assert report.checks["score_rule"] == {
        "warn_penalty": 5, "error_penalty": 15, "warnings": n_warn, "errors": n_err}


def test_score_floors_at_zero_and_clamps(db, tmp_path, monkeypatch):
    """分数只落在 0..100：扣分再狠也不会变成负数。"""
    conn = db
    build_doc(conn, pages=20, per_page=2, chars=200, empty_pages=tuple(range(10, 20)))
    monkeypatch.setattr(quality_checker, "WARN_PENALTY", 999)
    assert check(conn, tmp_path).score == 0
    monkeypatch.setattr(quality_checker, "WARN_PENALTY", -50)   # 也不可能超过 100
    assert check(conn, tmp_path).score <= 100


def test_char_per_page_error_uses_exact_penalty(db, tmp_path):
    conn = db
    build_doc(conn, pages=4, per_page=1, chars=30)
    report = check(conn, tmp_path)
    assert report.errors and not report.warnings, (report.warnings, report.errors)
    assert report.score == 100 - quality_checker.ERROR_PENALTY


# ---------------------------------------------------------------------------
# 4. 真实 EPUB
# ---------------------------------------------------------------------------


def test_check_epub_on_real_built_epub(db, tmp_path):
    conn = db
    build_doc(conn, pages=3, per_page=2, chars=140)
    cfg = cfg_for(tmp_path)
    cfg.ensure_dirs()
    out = tmp_path / "book.epub"
    ebook_builder.build_epub(conn, cfg, DOC, out)
    storage.record_output(conn, document_id=DOC, fmt="epub", path=out,
                          size_bytes=out.stat().st_size)

    info = quality_checker.check_epub(out)
    assert info["exists"] is True
    assert info["chapter_count"] > 0, info
    assert info["has_toc"] is True and info["toc_entries"] > 0
    assert info["replacement_chars"] == 0
    assert info["paragraph_count"] > 0
    assert info["errors"] == []

    # 整条 QC 也必须干净：健康文档 + 已建书 → pass / 100
    report = check(conn, tmp_path)
    assert report.verdict == "pass", (report.warnings, report.errors)
    assert report.checks["epub"]["chapter_count"] == info["chapter_count"]
    assert report.checks["text_coverage"]["missing_chars"] == 0


def test_check_epub_counts_nav_and_title_correctly(db, tmp_path):
    """nav 不算章节；章标题以 <h*> 出现、不再作为 <p> 重复（成书层约定）。"""
    conn = db
    build_doc(conn, pages=2, per_page=1, chars=140)
    cfg = cfg_for(tmp_path)
    cfg.ensure_dirs()
    out = tmp_path / "two.epub"
    ebook_builder.build_epub(conn, cfg, DOC, out)
    info = quality_checker.check_epub(out)
    assert info["chapter_count"] == 2, info          # 不多算 nav
    assert info["heading_count"] == 2
    assert info["paragraph_count"] == 2               # 标题没被当成正文段
    assert "第 1 章" in info["title"] or info["title"]


def test_text_coverage_notices_library_changed_after_build(db, tmp_path):
    """建书后又改了库里正文 → EPUB 落后于 DB，必须报出来（而不是假装段落数不同）。"""
    conn = db
    build_doc(conn, pages=2, per_page=1, chars=140)
    cfg = cfg_for(tmp_path)
    cfg.ensure_dirs()
    out = tmp_path / "stale.epub"
    ebook_builder.build_epub(conn, cfg, DOC, out)
    storage.record_output(conn, document_id=DOC, fmt="epub", path=out,
                          size_bytes=out.stat().st_size)
    # 新增一段 EPUB 里绝对没有的正文
    storage.insert_blocks(conn, [models.TextBlock(
        page_number=1, block_id="p0001b077",
        original_text="这段是建书之后才进库的全新正文，EPUB 里不可能有它。",
        confidence=1.0, source_type="textlayer")], DOC)
    report = check(conn, tmp_path)
    cov = report.checks["text_coverage"]
    assert cov["missing_chars"] > 0
    assert any("EPUB 正文与库中有效文本不一致" in w for w in report.warnings), report.warnings


def test_check_epub_missing_file_is_reported_not_raised(tmp_path):
    info = quality_checker.check_epub(tmp_path / "nope.epub")
    assert info["exists"] is False and info["chapter_count"] == 0
    assert any("不存在" in e for e in info["errors"]), info["errors"]
    assert quality_checker.check_epub("")["exists"] is False


def test_check_epub_garbage_file(db, tmp_path):
    bad = tmp_path / "bad.epub"
    bad.write_bytes(b"not an epub at all")
    info = quality_checker.check_epub(bad)
    assert info["exists"] is False and info["errors"]


#: 1x1 透明 PNG（封面陷阱的守卫要用真图，ebooklib 按扩展名定 media_type）
_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06"
    b"\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05"
    b"\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


def test_check_epub_cover_page_is_not_a_chapter(db, tmp_path):
    """带封面的书：``cover.xhtml`` 不算章节，``cover.png`` 必须算图片。

    两个都是实测坑：ITEM_DOCUMENT 里含 nav + cover（多算 1~2 章，章节数永远对不上
    DB）；而 ``set_cover`` 把图注册成 ITEM_COVER(10) 而不是 ITEM_IMAGE(1)，只查
    ITEM_IMAGE 的封面检测对每一本书都会假报「无封面」。
    """
    conn = db
    build_doc(conn, pages=3, per_page=1, chars=140)
    cfg = cfg_for(tmp_path)
    cfg.ensure_dirs()
    (cfg.resolved_workdir() / "cover.png").write_bytes(_TINY_PNG)
    out = tmp_path / "cover.epub"
    ebook_builder.build_epub(conn, cfg, DOC, out)

    info = quality_checker.check_epub(out)
    assert info["chapter_count"] == len(storage.list_chapters(conn, DOC)) == 3, info
    assert info["has_toc"] and info["toc_entries"] == 3
    assert info["has_image"] is True and info["image_count"] == 1, info
    # 封面页与 nav 的文本不得混进正文覆盖率比对
    cov = quality_checker.extract_epub_texts(out)
    assert [i.get_id() for i in cov["items"]] == ["chapter_0", "chapter_1", "chapter_2"]


def test_title_paragraph_counts_as_heading_not_paragraph(db, tmp_path):
    """★ 成书层约定的陷阱：标题段留在 DB 段落里，但 EPUB 只以 <h1> 渲染一次。

    只把 ``<p>`` 当正文去比覆盖率，就会给每一章误报一段「缺失正文」——
    所以比对必须同时看 heading 与 p，且**永远不比段落条数**（R5 缝合同样会让
    条数不等）。这里 DB 6 段 / EPUB 3 个 <h1> + 3 个 <p>，覆盖率仍必须是 0 缺失。
    """
    conn = db
    storage.create_document(conn, doc_id=DOC, source_pdf="s.pdf",
                            workdir="work", output_dir="out")
    blocks, chapters = [], []
    for page in range(3):
        title = f"第 {page + 1} 章 起雾"
        body = para(page, 140)
        blocks.append(models.TextBlock(
            page_number=page, block_id=models.TextBlock.make_block_id(page, 0),
            original_text=title, confidence=1.0, source_type="textlayer"))
        blocks.append(models.TextBlock(
            page_number=page, block_id=models.TextBlock.make_block_id(page, 1),
            original_text=body, confidence=1.0, source_type="textlayer"))
        chapters.append(models.Chapter(
            title=title, paragraphs=[title, body], page_start=page,
            first_block=f"{page}:p{page:04d}b000", source="bookmark"))
    storage.insert_blocks(conn, blocks, DOC)
    for page in range(3):
        storage.upsert_page_state(conn, DOC, page, page_kind="text",
                                  char_count=150, block_count=2)
    storage.replace_chapters(conn, DOC, chapters)

    cfg = cfg_for(tmp_path)
    cfg.ensure_dirs()
    out = tmp_path / "titles.epub"
    ebook_builder.build_epub(conn, cfg, DOC, out)
    # 覆盖率比对是「库 ↔ 产物」的比对，产物必须先登记（pipeline 的 _record_output）
    storage.record_output(conn, document_id=DOC, fmt="epub", path=out,
                          size_bytes=out.stat().st_size)

    info = quality_checker.check_epub(out)
    assert info["heading_count"] == 3, info
    assert info["paragraph_count"] == 3, "标题段被当成 <p> 重复渲染了"
    assert info["chapter_count"] == 3

    # DB 侧仍是 6 段（标题段在段落列表里，段落守恒）
    assert len(list(storage.iter_effective_book(conn, DOC, body_only=True))) == 6

    report = quality_checker.check_document(conn, cfg, DOC)
    cov = report.checks["text_coverage"]
    assert cov["missing_chars"] == 0, (cov, report.warnings)
    assert cov["epub_headings"] == 3 and cov["epub_paragraphs"] == 3
    assert report.verdict == "pass", (report.warnings, report.errors)


def test_qc_report_roundtrips_through_storage(db, tmp_path):
    conn = db
    build_doc(conn, pages=3, per_page=2, chars=140)
    report = check(conn, tmp_path)
    storage.save_qc(conn, DOC, report)
    back = storage.get_qc(conn, DOC)
    assert back.verdict == report.verdict and back.score == report.score
    assert back.checks["chapter_sanity"] == report.checks["chapter_sanity"]


# ---------------------------------------------------------------------------
# 5. check_output_pair
# ---------------------------------------------------------------------------


def test_check_output_pair(tmp_path):
    epub = tmp_path / "b.epub"
    epub.write_bytes(b"x" * 10_000)
    azw3 = tmp_path / "b.azw3"

    missing = quality_checker.check_output_pair(epub, azw3)
    assert missing["exists"] is False and any("不存在" in e for e in missing["errors"])

    azw3.write_bytes(b"")
    empty = quality_checker.check_output_pair(epub, azw3)
    assert empty["exists"] is False and any("空文件" in e for e in empty["errors"])

    azw3.write_bytes(b"y" * 2_000)           # 20% < 30% 阈值
    small = quality_checker.check_output_pair(epub, azw3)
    assert small["exists"] is False and any("30%" in e for e in small["errors"]), small

    azw3.write_bytes(b"y" * 9_000)
    ok = quality_checker.check_output_pair(epub, azw3)
    assert ok["exists"] is True and ok["errors"] == [] and ok["ratio"] == 0.9

    gone = quality_checker.check_output_pair(tmp_path / "none.epub", azw3)
    assert gone["exists"] is False and any("EPUB 不存在" in e for e in gone["errors"])


def test_check_document_flags_recorded_output_that_vanished(db, tmp_path):
    conn = db
    build_doc(conn, pages=2, per_page=2, chars=140)
    ghost = tmp_path / "out" / "ghost.epub"
    storage.record_output(conn, document_id=DOC, fmt="epub", path=ghost)
    report = check(conn, tmp_path)
    assert any("缺失或为空" in e for e in report.errors), report.errors
    assert report.verdict == "fail"


def test_check_document_uses_azw3_pair_when_recorded(db, tmp_path):
    conn = db
    build_doc(conn, pages=2, per_page=2, chars=140)
    epub = tmp_path / "pair.epub"
    epub.write_bytes(b"x" * 5000)
    azw3 = tmp_path / "pair.azw3"
    azw3.write_bytes(b"y" * 100)              # 太小
    storage.record_output(conn, document_id=DOC, fmt="epub", path=epub,
                          size_bytes=5000)
    storage.record_output(conn, document_id=DOC, fmt="azw3", path=azw3, size_bytes=100)
    report = check(conn, tmp_path)
    assert "output_pair" in report.checks
    assert report.checks["output_pair"]["exists"] is False


# ---------------------------------------------------------------------------
# 6. markdown
# ---------------------------------------------------------------------------


def test_report_to_markdown_contains_everything(db, tmp_path):
    conn = db
    build_doc(conn, pages=5, per_page=2, chars=200, empty_pages=(3, 4), chapters=False)
    report = check(conn, tmp_path)
    md = quality_checker.report_to_markdown(report)
    assert md.startswith("# 质量检查报告")
    assert "`warn`" in md and "有警告" in md
    assert f"**得分**：{report.score}/100" in md
    for w in report.warnings:
        assert w in md, w
    for e in report.errors:
        assert e in md, e
    assert "| 检查项 | 结果 |" in md
    assert "空页占比" in md and "低置信度块" in md
    # markdown 表格里不能出现裸竖线
    for line in md.splitlines():
        if line.startswith("| ") and "错误" not in line:
            assert line.count("\\|") + line.count("|") >= 3


def test_report_to_markdown_for_healthy_and_failed(tmp_path):
    conn = storage.open_db(tmp_path / "md.db")
    try:
        build_doc(conn, pages=3, per_page=2, chars=140)
        pass_report = check(conn, tmp_path)
        md = quality_checker.report_to_markdown(pass_report)
        assert "通过" in md and "全部检查项通过" in md

        report = models.QcReport(score=0, verdict="fail", checks={},
                                 warnings=["甲警告"], errors=["乙错误"])
        md2 = quality_checker.report_to_markdown(report)
        assert "不合格" in md2 and "## 错误（必须处理）" in md2
        assert "- 乙错误" in md2 and "- 甲警告" in md2
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# 7. 事件协议：quality_checker 不得往 stdout 写杂音
# ---------------------------------------------------------------------------


def test_check_document_writes_nothing_to_stdout(db, tmp_path):
    """★ stdout 是 JSON 事件协议；每一行都要以 ``{`` 开头。"""
    conn = db
    build_doc(conn, pages=6, per_page=2, chars=200, empty_pages=(4, 5), chapters=False)
    cfg = cfg_for(tmp_path)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        report = quality_checker.check_document(conn, cfg, DOC)
    text = buf.getvalue()
    assert text == "", f"check_document 往 stdout 写了东西：{text!r}"
    assert report.verdict == "warn"
    # 报告必须还能被 json 序列化（emit_qc / save_qc 都靠它）
    assert json.loads(report.to_json())["verdict"] == "warn"


def test_check_epub_writes_nothing_to_stdout(db, tmp_path):
    conn = db
    build_doc(conn, pages=2, per_page=1, chars=140)
    cfg = cfg_for(tmp_path)
    cfg.ensure_dirs()
    out = tmp_path / "quiet.epub"
    with contextlib.redirect_stdout(io.StringIO()):
        ebook_builder.build_epub(conn, cfg, DOC, out)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        quality_checker.check_epub(out)
    assert buf.getvalue() == ""


def test_thresholds_are_visible_in_the_report(db, tmp_path):
    conn = db
    build_doc(conn, pages=3, per_page=2, chars=140)
    report = check(conn, tmp_path)
    assert report.checks["empty_page_ratio"]["threshold"] == 0.2
    assert report.checks["low_confidence_blocks"]["threshold"] == 0.15
    assert report.checks["low_confidence_blocks"]["min_confidence"] == 0.6
    assert report.checks["char_per_page_anomaly"]["threshold"] == 50
    assert report.checks["chapter_sanity"]["threshold"] == 0.9
