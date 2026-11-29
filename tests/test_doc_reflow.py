"""可重排 EPUB / 稳定段落 ID / 两层目录 / visual_mode / 翻译桥接（离线 focused tests）。

覆盖面（全部不联网、不依赖 Calibre）：

* 稳定可重复段落 ID：锚点派生（``pa-{page}-{block_id}``）与内容派生
  （``px-{sha1[:10]}``）两条路径，重建必得同一批 ID；
* 导航目录硬上限两层，更深层级标题保留在正文；
* ``visual_mode`` ignore / images / structured，旧配置（无该属性）= ignore；
* 质量报告新增项：章节段落/空章、段落 ID 缺失/重复、视觉内容对账；
* 翻译桥接：机器可读 manifest + 拒绝直接翻译 AZW3。
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from document_processing import ebook_builder, models, quality_checker, reflow_output, storage
from document_processing.config import DocConfig

DOC = "reflow-doc"

T1 = "第一章 起风"
P1 = "风从河面刮过来，带着湿气。"
P2 = "旧信躺在桌上，边角已经磨圆了。"
T2 = "第二章 落雨"
P3 = "雨点敲在窗上，像有人在试探。"
P4 = "远处的灯塔把水面切成两半。"

pytestmark = [
    pytest.mark.filterwarnings("ignore::UserWarning"),
    pytest.mark.filterwarnings("ignore::FutureWarning"),
]


# ---------------------------------------------------------------------------
# fixtures / helpers
# ---------------------------------------------------------------------------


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
def seeded(db):
    """两页正文（每页一个章标题段 + 两段正文），page_states 已写。"""
    storage.create_document(db, doc_id=DOC, source_pdf="fixture.pdf",
                            workdir="w", output_dir="o")
    storage.insert_blocks(db, [
        mkblk(0, 0, T1), mkblk(0, 1, P1), mkblk(0, 2, P2),
        mkblk(1, 0, T2), mkblk(1, 1, P3), mkblk(1, 2, P4),
    ], DOC)
    for page in (0, 1):
        storage.upsert_page_state(db, DOC, page, page_kind="text")
    return db


def make_cfg(tmp_path, doc_id=DOC, **kw) -> DocConfig:
    defaults = dict(doc_root=str(tmp_path / "lib"), doc_id=doc_id,
                    title="雾中来信", author="测试作者", language="zh",
                    chapters="auto")
    defaults.update(kw)
    cfg = DocConfig(**defaults)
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
    from lxml import html as lhtml
    return lhtml.fromstring(item.get_body_content().decode("utf-8"))


def para_ids_of(item) -> list[str]:
    return [p.get("id") for p in doc_tree(item).xpath("//*[local-name()='p']")]


def toc_depth(toc) -> int:
    """ebooklib 嵌套 toc 的最大深度（tuple = 有子层）。"""
    depth, best = 0, 1
    for entry in toc or []:
        if isinstance(entry, tuple):
            best = max(best, 1 + toc_depth(entry[1]))
        else:
            best = max(best, 1)
    return max(depth, best)


def flat_ids(book) -> list[str]:
    return [i for it in chapter_items(book) for i in para_ids_of(it)]


# ---------------------------------------------------------------------------
# 1. 稳定可重复段落 ID
# ---------------------------------------------------------------------------


def test_paragraph_ids_are_anchor_based_and_unique(seeded, tmp_path):
    cfg = make_cfg(tmp_path)
    out = ebook_builder.build_epub(seeded, cfg, DOC, cfg.resolved_output_dir() / "a.epub")
    ids = flat_ids(read_book(out))
    assert ids, "正文 <p> 必须带稳定 ID"
    assert all(i.startswith("pa-") for i in ids), ids  # chapters=None 路径 → 锚点派生
    assert "pa-0000-p0000b001" in ids, ids             # 锚点指向源块
    assert len(set(ids)) == len(ids), "段落 ID 必须全书唯一"


def test_paragraph_ids_reproducible_across_rebuilds(seeded, tmp_path):
    cfg = make_cfg(tmp_path)
    out = cfg.resolved_output_dir() / "r.epub"
    ebook_builder.build_epub(seeded, cfg, DOC, out)
    first = flat_ids(read_book(out))
    ebook_builder.build_epub(seeded, cfg, DOC, out)   # 同库同配置重建
    assert flat_ids(read_book(out)) == first, "重建后的段落 ID 必须完全一致"
    # 换输出路径再建一次（排除文件残留影响）
    other = cfg.resolved_output_dir() / "r2.epub"
    ebook_builder.build_epub(seeded, cfg, DOC, other)
    assert flat_ids(read_book(other)) == first


def test_paragraph_ids_survive_chapter_split(seeded, tmp_path):
    """长章切分只动导航层：切分前后的段落 ID 集合必须一致。"""
    cfg_plain = make_cfg(tmp_path)
    plain = ebook_builder.build_epub(seeded, cfg_plain, DOC,
                                     cfg_plain.resolved_output_dir() / "p.epub")
    cfg_split = make_cfg(tmp_path, doc_id=DOC + "s", chapter_split_chars=20)
    seeded2 = seeded  # 同一库；doc_id 无关紧要，章节由启发式重算
    split = ebook_builder.build_epub(seeded2, cfg_split, DOC,
                                     cfg_split.resolved_output_dir() / "s.epub")
    assert sorted(flat_ids(read_book(plain))) == sorted(flat_ids(read_book(split)))


def test_paragraph_ids_fall_back_to_digest_on_mismatch(seeded):
    """显式传入与锚点对不上的章节 → 不猜锚点，整体退回内容派生 ID。"""
    bogus = models.Chapter(title="全部", paragraphs=["别的文本"], source="single")
    ids, pages = reflow_output.assign_paragraph_ids([bogus], [("T1", "0:p0000b000")])
    assert ids[0][0].startswith("px-"), ids
    assert pages[0] == [None], "内容派生路径没有页号"


def test_assign_paragraph_ids_lockstep(seeded):
    chapters = [
        models.Chapter(title=T1, paragraphs=[T1, P1, P2], first_block="0:p0000b000"),
        models.Chapter(title=T2, paragraphs=[T2, P3, P4], first_block="1:p0001b000"),
    ]
    anchors = [(T1, "0:p0000b000"), (P1, "0:p0000b001"), (P2, "0:p0000b002"),
               (T2, "1:p0001b000"), (P3, "1:p0001b001"), (P4, "1:p0001b002")]
    ids, pages = reflow_output.assign_paragraph_ids(chapters, anchors)
    assert ids == [["pa-0000-p0000b000", "pa-0000-p0000b001", "pa-0000-p0000b002"],
                   ["pa-0001-p0001b000", "pa-0001-p0001b001", "pa-0001-p0001b002"]]
    assert pages == [[0, 0, 0], [1, 1, 1]]
    # 文本错位（条数巧合相等）必须被拒绝 → 全部退回 px-
    shuffled = [(T1, "0:p0000b000"), (P2, "0:p0000b001"), (P1, "0:p0000b002"),
                (T2, "1:p0001b000"), (P3, "1:p0001b001"), (P4, "1:p0001b002")]
    ids2, _pages2 = reflow_output.assign_paragraph_ids(chapters, shuffled)
    assert all(i.startswith("px-") for row in ids2 for i in row)


def test_chapter_xhtml_stays_compatible_without_ids(seeded):
    """旧签名调用（不传 ids）→ 输出无 id 属性，其余字节与历史行为一致。"""
    ch = models.Chapter(title=T1, paragraphs=[T1, P1], source="heuristic")
    html_out = ebook_builder._chapter_xhtml(ch, first=True)
    assert 'id="' not in html_out
    assert '<h1 class="h1 chapter-first-heading">' in html_out
    assert f"<p>{P1}</p>" in html_out
    assert ebook_builder._CSS_TEXT is reflow_output.KINDLE_CSS


# ---------------------------------------------------------------------------
# 2. 导航目录最多两层，正文保留更深标题
# ---------------------------------------------------------------------------


def test_toc_capped_two_levels_and_deep_headings_kept(seeded, tmp_path):
    chapters = [
        models.Chapter(title=T1, level=1, paragraphs=[T1, P1], source="heuristic"),
        models.Chapter(title="第 1.1 节", level=2, paragraphs=["第 1.1 节", P2], source="heuristic"),
        models.Chapter(title="第 1.1.1 小节", level=3, paragraphs=["第 1.1.1 小节", P3], source="heuristic"),
        models.Chapter(title=T2, level=2, paragraphs=[T2, P4], source="heuristic"),
    ]
    cfg = make_cfg(tmp_path, chapters="none")
    out = ebook_builder.build_epub(seeded, cfg, DOC, cfg.resolved_output_dir() / "t.epub",
                                   chapters=chapters)
    book = read_book(out)
    assert toc_depth(book.toc) <= 2, book.toc
    # 深层级标题仍在正文里（<h3>），没有丢
    body = "".join(i.get_body_content().decode("utf-8")
                   for i in chapter_items(book))
    assert "第 1.1.1 小节" in body
    assert "<h3 " in body          # level 3 → h3（深层级标题保留在正文）
    # level≥2 的全部条目都折进一级章的子层（仍是可点的导航成员）
    assert len(book.toc) == 1 and isinstance(book.toc[0], tuple), book.toc


def test_build_toc_delegates_to_reflow(seeded):
    entries = [("a", models.Chapter(title="一", level=1)),
               ("b", models.Chapter(title="二", level=2))]
    assert ebook_builder._build_toc(entries) == reflow_output.build_toc(entries)
    # 单层模式：level≥2 不再折叠，全部置顶
    assert reflow_output.build_toc(entries, max_levels=1) == ("a", "b")


# ---------------------------------------------------------------------------
# 3. visual_mode：ignore / images / structured，旧配置兼容
# ---------------------------------------------------------------------------


def test_visual_mode_default_and_legacy_config_are_ignore(seeded, tmp_path):
    """旧配置兼容：JSON 里没有 visual_mode 键 → dataclass 默认 ignore；
    手工构造的 duck-typed cfg 没有该属性 → resolve 兜底 ignore。"""
    assert DocConfig().visual_mode == "ignore"
    cfg = make_cfg(tmp_path)
    assert reflow_output.resolve_visual_mode(cfg) == "ignore"
    class _LegacyCfg:            # 旧版调用方（config 层还没有这个字段的年代）
        join_lines = True
    assert reflow_output.resolve_visual_mode(_LegacyCfg()) == "ignore"
    out = ebook_builder.build_epub(seeded, cfg, DOC, cfg.resolved_output_dir() / "l.epub")
    book = read_book(out)
    from ebooklib import ITEM_IMAGE
    assert list(book.get_items_of_type(ITEM_IMAGE)) == [], "ignore 模式不得嵌图"


def test_visual_mode_unknown_value_degrades_to_ignore(seeded, tmp_path, capsys):
    cfg = make_cfg(tmp_path)
    cfg.visual_mode = "改不掉的值"
    assert reflow_output.resolve_visual_mode(cfg) == "ignore"
    out = ebook_builder.build_epub(seeded, cfg, DOC, cfg.resolved_output_dir() / "u.epub")
    assert read_book(out)  # 降级后照常成书
    assert any("visual_mode" in line for line in capsys.readouterr().out.splitlines())


def _seed_figure_page(conn, page, png: Path):
    storage.upsert_page_state(conn, DOC, page, page_kind="text", has_images=1)
    png.parent.mkdir(parents=True, exist_ok=True)
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)  # 最小 PNG 头即可（嵌入不做解码）


def test_visual_mode_images_embeds_page_figure(seeded, tmp_path):
    cfg = make_cfg(tmp_path)
    cfg.visual_mode = "images"
    workdir = cfg.resolved_workdir()
    _seed_figure_page(seeded, 1, workdir / "render" / "page_0001.png")
    out = ebook_builder.build_epub(seeded, cfg, DOC, cfg.resolved_output_dir() / "i.epub")
    zf = zipfile.ZipFile(str(out))
    names = zf.namelist()
    assert any(n.endswith("render/page_0001.png") for n in names), names
    chapter_html = "".join(
        zf.read(f"EPUB/{i.get_name()}").decode("utf-8")
        for i in chapter_items(read_book(out)))
    assert '<img src="render/page_0001.png"' in chapter_html
    assert 'class="page-image"' in chapter_html  # Kindle 友好的页内插图样式


def test_visual_mode_images_skips_missing_render_files(seeded, tmp_path, capsys):
    """页标了 has_images 但渲染图没生成 → 跳过 + warn，绝不让建书失败。"""
    cfg = make_cfg(tmp_path)
    cfg.visual_mode = "images"
    storage.upsert_page_state(seeded, DOC, 0, page_kind="text", has_images=1)
    out = ebook_builder.build_epub(seeded, cfg, DOC, cfg.resolved_output_dir() / "m.epub")
    assert read_book(out)
    assert any("渲染图" in line for line in capsys.readouterr().out.splitlines())


def test_visual_mode_structured_embeds_scanned_appendix(seeded, tmp_path):
    """structured：无正文的整页扫描页落到 visual.xhtml appendix（spine 有、章节不算）。"""
    cfg = make_cfg(tmp_path)
    cfg.visual_mode = "structured"
    # 第 3 页：纯扫描页（无任何正文块）
    storage.upsert_page_state(seeded, DOC, 2, page_kind="scanned")
    workdir = cfg.resolved_workdir()
    png = workdir / "render" / "page_0002.png"
    png.parent.mkdir(parents=True, exist_ok=True)
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
    out = ebook_builder.build_epub(seeded, cfg, DOC, cfg.resolved_output_dir() / "st.epub")
    book = read_book(out)
    names = [i.get_name() for i in book.get_items()]
    assert "visual.xhtml" in names, names
    visual = next(i for i in book.get_items() if i.get_name() == "visual.xhtml")
    assert 'class="visual-page' in visual.get_content().decode("utf-8")
    # appendix 不是章节：QC 的 chapter_count 不被它抬高
    assert all(i.get_name() != "visual.xhtml" for i in
               quality_checker._chapter_items(book))


def test_visual_mode_ignore_vs_structured_qc_payload(seeded, tmp_path):
    cfg = make_cfg(tmp_path)
    report = quality_checker.check_document(seeded, cfg, DOC)
    assert report.checks["visual_content"]["mode"] == "ignore"
    assert report.checks["visual_content"]["pages_with_images"] == 0
    cfg2 = make_cfg(tmp_path, doc_id=DOC + "x")
    cfg2.visual_mode = "structured"
    storage.upsert_page_state(seeded, DOC, 0, page_kind="text", has_images=1)
    report2 = quality_checker.check_document(seeded, cfg2, DOC)
    assert report2.checks["visual_content"]["mode"] == "structured"
    assert report2.checks["visual_content"]["pages_with_images"] == 1
    assert report2.checks["visual_content"]["expected_embed_pages"] == 1


# ---------------------------------------------------------------------------
# 4. 质量报告：章节段落 / 空章 / 段落 ID
# ---------------------------------------------------------------------------


def _persist_heuristic_chapters(conn):
    """与 pipeline 的 chapters 阶段同一入口：算出章节并落库（QC 读 chapters 表）。"""
    pairs = ebook_builder.paragraphs_from_db(conn, DOC)
    chapters = ebook_builder.chapters_from_db(conn, DOC, pairs, mode="auto")
    storage.replace_chapters(conn, DOC, chapters)
    return chapters


def test_qc_reports_per_chapter_paragraph_counts(seeded, tmp_path):
    cfg = make_cfg(tmp_path)
    chapters = _persist_heuristic_chapters(seeded)
    assert len(chapters) == 2, chapters
    out = ebook_builder.build_epub(seeded, cfg, DOC, cfg.resolved_output_dir() / "q.epub")
    storage.record_output(seeded, document_id=DOC, fmt="epub", path=out,
                          size_bytes=out.stat().st_size)
    report = quality_checker.check_document(seeded, cfg, DOC)
    cp = report.checks["chapter_paragraphs"]
    assert cp["chapter_count"] == 2, cp
    assert cp["total_paragraphs"] == 6, cp       # 标题段 + 正文段，章节守恒
    assert cp["empty_chapters"] == [], cp
    assert [c["paragraphs"] for c in cp["chapters"]] == [3, 3]
    assert cp["chapters"][0]["title"] == T1


def test_qc_flags_empty_chapter_when_text_exists_in_range(seeded, tmp_path):
    """两个章节行锚在同一处：建书层钳制后**前一章**拿不到任何段落，
    而它 page_start 页上明明有正文 → suspicious_empty 告警。"""
    storage.replace_chapters(seeded, DOC, [
        models.Chapter(title="真章", paragraphs=[T1, P1], page_start=0,
                       first_block="0:p0000b000", source="manual"),
        models.Chapter(title="影子章", paragraphs=[], page_start=0,
                       first_block="0:p0000b000", source="manual"),
    ])
    cfg = make_cfg(tmp_path)
    report = quality_checker.check_document(seeded, cfg, DOC)
    cp = report.checks["chapter_paragraphs"]
    assert cp["empty_chapters"] == ["真章"], cp   # 同锚时挨饿的是前一章
    assert cp["suspicious_empty"] == ["真章"], cp
    assert any("空章" in w for w in report.warnings), report.warnings


def test_qc_empty_chapter_from_empty_pages_does_not_double_penalize(seeded, tmp_path):
    """空页造成的空章与 empty_page_ratio 同根因：留痕（payload）但不告警。"""
    storage.replace_chapters(seeded, DOC, [
        models.Chapter(title="空页章", paragraphs=[], page_start=5,
                       first_block="5:p0005b000", source="manual"),
        models.Chapter(title="正文章", paragraphs=[T1, P1], page_start=0,
                       first_block="0:p0000b000", source="manual"),
    ])
    cfg = make_cfg(tmp_path)
    report = quality_checker.check_document(seeded, cfg, DOC)
    cp = report.checks["chapter_paragraphs"]
    assert "空页章" in cp["empty_chapters"], cp
    assert cp["suspicious_empty"] == [], cp       # 页 5 没有正文 → 不算真异常
    assert not any("空章" in w for w in report.warnings), report.warnings


def test_qc_paragraph_ids_clean_build_has_no_warnings(seeded, tmp_path):
    cfg = make_cfg(tmp_path)
    _persist_heuristic_chapters(seeded)
    out = ebook_builder.build_epub(seeded, cfg, DOC, cfg.resolved_output_dir() / "pid.epub")
    storage.record_output(seeded, document_id=DOC, fmt="epub", path=out,
                          size_bytes=out.stat().st_size)
    report = quality_checker.check_document(seeded, cfg, DOC)
    pid = report.checks["paragraph_ids"]
    assert pid["paragraph_count"] == 4, pid       # 标题段以 <h*> 渲染，不算 <p>
    assert pid["missing_paragraph_ids"] == 0, pid
    assert pid["duplicate_count"] == 0, pid
    assert not any("稳定 ID" in w or "重复段落 ID" in w for w in report.warnings)


def _rewrite_epub(src: Path, dst: Path, transform) -> Path:
    """复制 EPUB 并对 chap_*.xhtml 应用文本变换（制造坏产物用）。

    ``transform(file_name, text) -> str``；只对章节文件调用。"""
    with zipfile.ZipFile(str(src)) as zin, \
            zipfile.ZipFile(str(dst), "w") as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            base = info.filename.rsplit("/", 1)[-1]
            if base.startswith("chap_"):
                data = transform(base, data.decode("utf-8")).encode("utf-8")
            zout.writestr(info, data)
    return dst


def test_qc_detects_duplicate_and_missing_paragraph_ids(seeded, tmp_path):
    cfg = make_cfg(tmp_path)
    out = ebook_builder.build_epub(seeded, cfg, DOC, cfg.resolved_output_dir() / "pid0.epub")
    broken = _rewrite_epub(
        out, cfg.resolved_output_dir() / "pid1.epub",
        lambda name, text: text.replace("<p id=", "<p data-id=", 1)
        if name == "chap_0000.xhtml" else text)          # 首章 1 个 <p> 丢 ID
    storage.record_output(seeded, document_id=DOC, fmt="epub", path=broken,
                          size_bytes=broken.stat().st_size)
    report = quality_checker.check_document(seeded, cfg, DOC)
    pid = report.checks["paragraph_ids"]
    assert pid["missing_paragraph_ids"] == 1, pid
    assert any("缺少稳定 ID" in w for w in report.warnings), report.warnings

    storage.record_output(seeded, document_id=DOC, fmt="epub", path=out,
                          size_bytes=out.stat().st_size)
    duped = _rewrite_epub(
        out, cfg.resolved_output_dir() / "pid2.epub",
        lambda name, text: text.replace('<p id="', '<p id="pa-0000-p0000b001"><x/><p id="', 1)
        if name == "chap_0000.xhtml" else text)
    storage.record_output(seeded, document_id=DOC, fmt="epub", path=duped,
                          size_bytes=duped.stat().st_size)
    report2 = quality_checker.check_document(seeded, cfg, DOC)
    assert report2.checks["paragraph_ids"]["duplicate_count"] >= 1
    assert any("重复段落 ID" in w for w in report2.warnings), report2.warnings


def test_qc_visual_leak_warns_when_ignore_mode_sees_images(seeded, tmp_path):
    """ignore 配置 + 带插图的 EPUB = 视觉内容泄漏，QC 必须点名。"""
    cfg_build = make_cfg(tmp_path)
    cfg_build.visual_mode = "images"
    storage.upsert_page_state(seeded, DOC, 0, page_kind="text", has_images=1)
    png = cfg_build.resolved_workdir() / "render" / "page_0000.png"
    png.parent.mkdir(parents=True, exist_ok=True)
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
    out = ebook_builder.build_epub(seeded, cfg_build, DOC,
                                   cfg_build.resolved_output_dir() / "leak.epub")
    storage.record_output(seeded, document_id=DOC, fmt="epub", path=out,
                          size_bytes=out.stat().st_size)
    cfg_qc = make_cfg(tmp_path, doc_id=DOC + "qc")  # ignore（无 visual_mode 属性）
    report = quality_checker.check_document(seeded, cfg_qc, DOC)
    vc = report.checks["visual_content"]
    assert vc["mode"] == "ignore" and vc["embedded_image_refs"] >= 1, vc
    assert any("泄漏" in w for w in report.warnings), report.warnings


# ---------------------------------------------------------------------------
# 5. 翻译桥接：manifest + 拒绝直接翻译 AZW3
# ---------------------------------------------------------------------------


def test_bridge_rejects_non_epub_inputs():
    for bad in ("book.azw3", "book.mobi", "AZW3", "scan.pdf", "x.kfx"):
        with pytest.raises(reflow_output.TranslationBridgeError) as info:
            reflow_output.reject_non_epub_input(bad)
        assert info.value.reason == "non_epub_input"
        assert info.value.suggestion, "必须有中文可操作建议"
    reflow_output.reject_non_epub_input("book.epub")   # 不抛
    reflow_output.reject_non_epub_input("")


def test_bridge_manifest_is_complete_and_serializable(seeded, tmp_path):
    cfg = make_cfg(tmp_path)
    out = ebook_builder.build_epub(seeded, cfg, DOC, cfg.resolved_output_dir() / "b.epub")
    storage.record_output(seeded, document_id=DOC, fmt="epub", path=out,
                          size_bytes=out.stat().st_size)
    manifest = reflow_output.write_translation_bridge(seeded, cfg, DOC)
    # 机器可读：全部值可 json.dumps；落盘文件能原样读回
    raw = Path(manifest["bridge_path"]).read_text(encoding="utf-8")
    loaded = json.loads(raw)
    assert loaded["schema"] == reflow_output.BRIDGE_SCHEMA
    assert loaded["flow"] == ["pdf", "epub", "translate", "azw3"]
    assert loaded["translate_input"]["format"] == "epub"
    assert Path(loaded["translate_input"]["path"]) == out
    assert loaded["translate_input"]["sha256"], "EPUB 指纹必须带上"
    assert loaded["chapter_count"] == 2 and loaded["paragraph_count"] == 4
    assert len(loaded["paragraph_ids"]) == 4
    assert loaded["paragraph_ids"] == flat_ids(read_book(out)), \
        "manifest 的段落 ID 必须与 EPUB 实况一致（book_maker 对齐靠它）"
    assert loaded["target_formats"] == ["azw3"]
    assert loaded["paragraph_id_issues"]["duplicate_ids"] == []
    assert all(isinstance(c["paragraphs"], int) for c in loaded["chapters"])


def test_bridge_refuses_without_recorded_epub(seeded, tmp_path):
    cfg = make_cfg(tmp_path)
    with pytest.raises(reflow_output.TranslationBridgeError) as info:
        reflow_output.write_translation_bridge(seeded, cfg, DOC)
    assert info.value.reason == "epub_missing"
    assert "epub 阶段" in info.value.suggestion


def test_bridge_refuses_stale_epub_record(seeded, tmp_path):
    cfg = make_cfg(tmp_path)
    out = ebook_builder.build_epub(seeded, cfg, DOC, cfg.resolved_output_dir() / "g.epub")
    out.unlink()  # 登记过但文件已被清理
    storage.record_output(seeded, document_id=DOC, fmt="epub", path=out,
                          size_bytes=1)
    with pytest.raises(reflow_output.TranslationBridgeError) as info:
        reflow_output.build_translation_manifest(seeded, cfg, DOC)
    assert info.value.reason == "epub_missing"


# ---------------------------------------------------------------------------
# 6. Kindle 友好 CSS / 产物异常检查
# ---------------------------------------------------------------------------


def test_kindle_css_stays_reflow_safe(seeded, tmp_path):
    cfg = make_cfg(tmp_path)
    out = ebook_builder.build_epub(seeded, cfg, DOC, cfg.resolved_output_dir() / "css.epub")
    css = zipfile.ZipFile(str(out)).read("EPUB/style/main.css").decode("utf-8")
    assert "line-height: 1.6" in css and "text-indent: 2em" in css
    assert "page-break-before: always" in css
    assert "chapter-first-heading" in css
    for banned in ("position: absolute", "px", "pt;", "cm;"):
        assert banned not in css, f"CSS 不应包含 {banned!r}（重排设备）"
    assert ".page-image" in css and "max-width: 100%" in css


def test_qc_flags_suspiciously_small_output(seeded, tmp_path):
    cfg = make_cfg(tmp_path)
    storage.record_output(seeded, document_id=DOC, fmt="azw3",
                          path=str(tmp_path / "tiny.azw3"), size_bytes=7)
    Path(tmp_path / "tiny.azw3").write_bytes(b"t")
    report = quality_checker.check_document(seeded, cfg, DOC)
    assert report.checks["outputs"]["suspicious_small"], report.checks["outputs"]
    assert any("异常偏小" in w for w in report.warnings), report.warnings


# ---------------------------------------------------------------------------
# 7. sanitize_derived_text：U+FFFD / 非法控制字符清洗（纯合成，不触 DB）
# ---------------------------------------------------------------------------


def test_sanitize_pdf_word_break_fffd_between_letters_is_removed():
    # PDF 断词处字形无法映射 → FFFD 恰好夹在拉丁字母间，删除恢复整词
    assert reflow_output.sanitize_derived_text("pro�posing") == "proposing"
    assert reflow_output.sanitize_derived_text("A�B") == "AB"


def test_sanitize_consecutive_fffd_runs_between_letters_are_removed():
    assert reflow_output.sanitize_derived_text("pro���posing") == "proposing"
    assert reflow_output.sanitize_derived_text("A��B") == "AB"


def test_sanitize_fffd_between_accented_latin_letters_is_removed():
    # 拉丁扩展字母（é à ñ）同样视为断词夹持；×÷ 等非字母不算
    assert reflow_output.sanitize_derived_text("na��ve") == "nave"
    assert reflow_output.sanitize_derived_text("caf��normal") == "cafnormal"
    assert reflow_output.sanitize_derived_text("ni�os") == "nios"


def test_sanitize_fffd_at_string_boundaries_folds_to_space_and_strips():
    assert reflow_output.sanitize_derived_text("�posing") == "posing"
    assert reflow_output.sanitize_derived_text("proposing�") == "proposing"
    assert reflow_output.sanitize_derived_text("��") == ""


def test_sanitize_fffd_next_to_whitespace_or_punctuation_folds_not_glues():
    # 一侧不是拉丁字母 → 折叠为空格；原有空格逐字保留（可审计），词不粘连
    assert reflow_output.sanitize_derived_text("pro� posing") == "pro  posing"
    assert reflow_output.sanitize_derived_text("pro �posing") == "pro  posing"
    assert reflow_output.sanitize_derived_text("end�.Next") == "end .Next"
    assert reflow_output.sanitize_derived_text("well�known") == "wellknown"


def test_sanitize_fffd_around_non_latin_folds_to_space():
    assert reflow_output.sanitize_derived_text("风�刮") == "风 刮"
    assert reflow_output.sanitize_derived_text("汉字�english") == "汉字 english"
    assert reflow_output.sanitize_derived_text("слово�еще") == "слово еще"
    assert reflow_output.sanitize_derived_text("v2�3") == "v2 3"


def test_sanitize_illegal_control_chars_still_fold_to_space():
    # 控制字符不做删除特判——即使夹在字母间也折叠成空格
    assert reflow_output.sanitize_derived_text("pro\x07posing") == "pro posing"
    assert reflow_output.sanitize_derived_text("x\x00\x1f\x7fy") == "x y"
    assert reflow_output.sanitize_derived_text("领� line\x07\x08下一行\ttab") == "领  line 下一行 tab"


def test_sanitize_keeps_clean_text_verbatim():
    assert reflow_output.sanitize_derived_text("clean text\nline2") == "clean text\nline2"
    assert reflow_output.sanitize_derived_text("") == ""
    assert reflow_output.sanitize_derived_text("ordinary words here") == "ordinary words here"


# ---------------------------------------------------------------------------
# 7b. sanitize_derived_text：软连字符 U+00AD 断词点（纯合成，不触 DB）
# ---------------------------------------------------------------------------


def test_sanitize_derived_text_soft_hyphen_between_latin_letters_joins_word():
    # 无空白隔断：夹在拉丁字母间的 U+00AD 直接删除恢复整词
    assert reflow_output.sanitize_derived_text("pro­posing") == "proposing"
    assert reflow_output.sanitize_derived_text("A­B") == "AB"
    # 拉丁扩展字母同样参与夹持（é 在后侧作前瞻）
    assert reflow_output.sanitize_derived_text("ca­fé") == "café"


def test_sanitize_derived_text_soft_hyphen_with_trailing_whitespace_joins_word():
    # 断词点后的换行/空白属断词残留，随软连字符一并删除
    assert reflow_output.sanitize_derived_text("pro­ posing") == "proposing"
    assert reflow_output.sanitize_derived_text("pro­\nposing") == "proposing"
    assert reflow_output.sanitize_derived_text("pro­\tposing") == "proposing"


def test_sanitize_derived_text_soft_hyphen_surrounded_by_whitespace_joins_word():
    assert reflow_output.sanitize_derived_text("pro ­ posing") == "proposing"
    assert reflow_output.sanitize_derived_text("pro\n­\tposing") == "proposing"
    assert reflow_output.sanitize_derived_text("pro­ \n posing") == "proposing"


def test_sanitize_derived_text_ascii_and_non_breaking_hyphens_unchanged():
    # 真连字符是内容，必须逐字保留——包括紧跟换行与 U+2011 不换行连字符
    assert reflow_output.sanitize_derived_text("well-known") == "well-known"
    assert reflow_output.sanitize_derived_text("well‑known") == "well‑known"
    assert reflow_output.sanitize_derived_text("well-\nknown") == "well-\nknown"
    assert reflow_output.sanitize_derived_text("co‑op") == "co‑op"


def test_sanitize_derived_text_soft_hyphen_non_latin_or_standalone_removed_verbatim():
    # 一侧非拉丁字母/串边界：仅删 U+00AD 本身，不插入空格、不动周边字符
    assert reflow_output.sanitize_derived_text("风­刮") == "风刮"
    assert reflow_output.sanitize_derived_text("风­ 刮") == "风 刮"
    assert reflow_output.sanitize_derived_text("слово­еще") == "словоеще"
    assert reflow_output.sanitize_derived_text("3­4") == "34"
    assert reflow_output.sanitize_derived_text("­posing") == "posing"
    assert reflow_output.sanitize_derived_text("proposing­") == "proposing"
    assert reflow_output.sanitize_derived_text("­") == ""
