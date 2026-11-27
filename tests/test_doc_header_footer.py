"""Tests for header_footer.py — 页眉/页脚/页码识别，**只打标不删块**。

DESIGN.md 硬性要求 #7 的可执行守卫：任何一次分类之后块总数必须不变。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from document_processing import analyzer, extractor, header_footer, models, storage  # noqa: E402

PAGE_W, PAGE_H = 595.0, 800.0


def mk(idx, y0, y1, text, page_no=0, x0=60.0, x1=520.0, kind="body"):
    return models.TextBlock(
        page_number=page_no,
        block_id=models.TextBlock.make_block_id(page_no, idx),
        original_text=text,
        bbox=(x0, y0, x1, y1),
        confidence=1.0,
        source_type="textlayer",
        lang_hint=models.guess_lang(text),
        block_kind=kind,
    )


def ten_pages_with_running_head():
    """10 页合成文档：首行「测试书眉」，末行「- N -」，中间两行正文。"""
    pages = []
    for p in range(10):
        pages.append([
            mk(0, 18, 32, "测试书眉", page_no=p),
            mk(1, 200 + p, 260, f"第{p}页的第一段正文，内容是唯一的。", page_no=p),
            mk(2, 300 + p, 360, "另一些正文文字，跨页并不重复。", page_no=p, x0=60, x1=400),
            mk(3, PAGE_H - 40, PAGE_H - 26, f"- {p + 1} -", page_no=p, x0=280, x1=320),
        ])
    return pages


# ---------------------------------------------------------------------------
# detect_header_footer
# ---------------------------------------------------------------------------

def test_detect_finds_synthetic_running_header_and_footer():
    pages = ten_pages_with_running_head()
    headers, footers = header_footer.detect_header_footer(pages, min_ratio=0.6)
    assert headers == {"测试书眉"}, headers
    # '- 1 -' / '- 10 -' 规范化（数字→#、去空白、小写）后是同一个模式
    assert footers == {"-#-"}, footers


def test_detect_uses_normalization_to_match_across_page_numbers():
    """normalize_for_match 是跨页比对的基础：数字「串」→ 单个 '#'、空白全删、转小写。"""
    assert models.normalize_for_match("- 7 -") == "-#-"
    assert models.normalize_for_match("-   7   -") == "-#-"
    assert models.normalize_for_match("第 12 页") == "第#页"
    assert models.normalize_for_match("Page 3") == "page#"
    # ★ 位数不同的页码必须归一到同一模式，否则几百页的书会把同一个页脚
    #   拆成 2~3 组，跨页重复率永远达不到 min_ratio（页脚漏判 -> 混进正文）。
    assert models.normalize_for_match("- 7 -") == models.normalize_for_match("- 77 -")
    assert models.normalize_for_match("- 7 -") == models.normalize_for_match("- 105 -")
    assert models.normalize_for_match("第 3 页") == models.normalize_for_match("第 340 页")


def test_detect_finds_page_number_footer_across_varying_digit_widths():
    """'- 1 -' … '- 38 -' … '- 334 -' 混排也要判成同一个页脚模式（\\d+ -> #）。

    旧实现逐字符替换数字，位数不同的页码归一到不同模式（-#- / -##- / -###-），
    几百页的书永远达不到 min_ratio —— 页脚漏判后会整页整页地混进正文。
    """
    pages = []
    for p in range(10):
        pages.append([
            mk(0, 200 + p, 260, f"第{p}页的第一段正文，内容是唯一的。", page_no=p),
            mk(1, 300 + p, 360, "另一些正文文字，跨页并不重复。", page_no=p, x0=60, x1=400),
            mk(2, PAGE_H - 40, PAGE_H - 26, f"- {p * 37 + 1} -", page_no=p, x0=280, x1=320),
        ])
    headers, footers = header_footer.detect_header_footer(
        pages, min_ratio=0.6, page_heights=[PAGE_H] * 10)
    assert footers == {"-#-"}, footers
    assert headers == set(), headers


def test_detect_no_false_positive_below_min_ratio():
    """每页首行/末行都互不相同 → 达不到 min_ratio，不得误判。"""
    words = ("甲", "乙", "丙", "丁", "戊", "己", "庚", "辛")
    pages = [[mk(0, 18, 32, f"{w}章标题不重复", page_no=i),
              mk(1, PAGE_H - 40, PAGE_H - 26, f"{w}段脚注不重复", page_no=i)]
             for i, w in enumerate(words)]
    headers, footers = header_footer.detect_header_footer(pages, min_ratio=0.6)
    assert headers == set()
    assert footers == set()


def test_detect_min_ratio_boundary():
    """重复率正好落在阈值两侧：4/8 = 0.5，min_ratio=0.6 不成立、0.4 成立。"""
    distinct = ("甲", "乙", "丙", "丁")           # 与重复模式互不干扰的汉字
    pages = []
    for p in range(8):
        head = "只有半数页面重复的书眉" if p < 4 else f"{distinct[p - 4]}页独有书眉内容"
        pages.append([mk(0, 18, 32, head, page_no=p),
                      mk(1, 400, 460, f"正文{p}", page_no=p)])
    heights = [PAGE_H] * 8
    assert header_footer.detect_header_footer(pages, min_ratio=0.6, page_heights=heights)[0] == set()
    assert header_footer.detect_header_footer(pages, min_ratio=0.4, page_heights=heights)[0] == {
        "只有半数页面重复的书眉"}


def test_detect_ignores_blocks_outside_the_zones():
    """页面中部重复出现的行不是页眉——即便 100% 跨页重复。"""
    pages = [[mk(0, PAGE_H * 0.4, PAGE_H * 0.45, "每页都一样的水印", page_no=p),
              mk(1, PAGE_H * 0.5, PAGE_H * 0.55, "每页都一样的第二行水印", page_no=p),
              mk(2, PAGE_H * 0.6, PAGE_H * 0.65, "收尾正文行", page_no=p)]
             for p in range(10)]
    headers, footers = header_footer.detect_header_footer(
        pages, min_ratio=0.6, page_heights=[PAGE_H] * 10)
    assert headers == set() and footers == set()


def test_detect_zone_is_15_percent_of_page_height():
    """上 15% / 下 15% 的边界：界内要被看见，界外不要。"""
    limit = PAGE_H * header_footer.ZONE_RATIO          # 120.0
    inside = mk(0, limit - 8, limit - 2, "每页书眉内容", page_no=0)
    outside = mk(0, limit + 8, limit + 14, "每页书眉内容", page_no=0)
    assert inside.bbox[1] < limit <= outside.bbox[1]
    pages_in = [[mk(0, limit - 8, limit - 2, "每页书眉内容", page_no=p),
                 mk(1, 400, 420, f"正文{p}", page_no=p)] for p in range(6)]
    pages_out = [[mk(0, limit + 8, limit + 14, "每页书眉内容", page_no=p),
                  mk(1, 400, 420, f"正文{p}", page_no=p)] for p in range(6)]
    heights = [PAGE_H] * 6
    assert header_footer.detect_header_footer(pages_in, min_ratio=0.6, page_heights=heights)[0] == {
        "每页书眉内容"}
    assert header_footer.detect_header_footer(pages_out, min_ratio=0.6, page_heights=heights)[0] == set()


def test_detect_needs_at_least_two_pages():
    """单页文档没有「跨页重复」可言，不得判出页眉。"""
    pages = [[mk(0, 18, 32, "测试书眉"), mk(1, PAGE_H - 40, PAGE_H - 26, "- 1 -")]]
    assert header_footer.detect_header_footer(pages, min_ratio=0.6) == (set(), set())


def test_detect_without_page_heights_estimates_from_blocks():
    """契约签名只给块列表；页高必须由内容下沿推算出来。"""
    pages = ten_pages_with_running_head()
    headers, footers = header_footer.detect_header_footer(pages, min_ratio=0.6)
    assert headers and footers, "无 page_heights 时也应识别出来"
    assert header_footer.estimate_page_height(pages) >= max(
        b.bbox[3] for page in pages for b in page)


# ---------------------------------------------------------------------------
# classify_block_kinds — ★ 只打标，绝不删块 ★
# ---------------------------------------------------------------------------

def test_classify_tags_header_and_page_number(sample_text_pdf):
    pages = analyzer.classify_pages(sample_text_pdf)
    per_page = [extractor.extract_page_blocks(sample_text_pdf, i) for i in range(len(pages))]
    headers, footers = header_footer.detect_header_footer(
        per_page, min_ratio=0.6, page_heights=[p.height for p in pages])
    assert "《雾中来信》·测试版" in headers, headers
    assert "-#-" in footers, footers

    kinds_per_page = []
    for i, blocks in enumerate(per_page):
        header_footer.classify_block_kinds(blocks, pages[i], headers, footers)
        kinds_per_page.append(header_footer.kind_summary(blocks))
    # 封面（第 0 页）没有页眉页脚
    assert kinds_per_page[0]["header"] == 0 and kinds_per_page[0]["page_number"] == 0
    # 正文页：1 个页眉 + 1 个页码
    for kinds in kinds_per_page[1:]:
        assert kinds["header"] == 1
        assert kinds["page_number"] == 1


def test_classify_never_deletes_blocks():
    """硬性要求 #7 的核心断言：打标前后块数量与身份完全一致。"""
    pages = ten_pages_with_running_head()
    headers, footers = header_footer.detect_header_footer(pages, min_ratio=0.6)
    snapshot = [[id(b) for b in page] for page in pages]
    original_text = [[b.original_text for b in page] for page in pages]
    total_before = sum(len(p) for p in pages)

    for p, blocks in enumerate(pages):
        returned = header_footer.classify_block_kinds(
            blocks, models.PageInfo(page_number=p, page_kind="text", width=PAGE_W, height=PAGE_H),
            headers, footers)
        assert returned is blocks  # 原地修改

    assert sum(len(p) for p in pages) == total_before == 40
    assert [[id(b) for b in page] for page in pages] == snapshot
    assert [[b.original_text for b in page] for page in pages] == original_text


def test_body_blocks_only_body():
    pages = ten_pages_with_running_head()
    headers, footers = header_footer.detect_header_footer(pages, min_ratio=0.6)
    page = pages[3]
    header_footer.classify_block_kinds(
        page, models.PageInfo(page_number=3, page_kind="text", width=PAGE_W, height=PAGE_H),
        headers, footers)
    body = header_footer.body_blocks(page)
    assert len(body) == 2
    assert all(b.block_kind == "body" for b in body)
    assert [b.block_kind for b in page] == ["header", "body", "body", "page_number"]
    assert page[3].original_text == "- 4 -"
    assert {b.block_kind for b in page} <= set(models.BLOCK_KINDS)


@pytest.mark.parametrize("shape", ["12", "- 12 -", "— 12 —", "第12页", "第 12 页",
                                   "Page 12", "12 / 340", "-12-", "12页"])
def test_page_number_shapes_are_tagged_page_number(shape):
    """DESIGN 7.4：纯数字 / -#- / 第#页 归 page_number，优先级高于 footer。"""
    H = 1000.0
    assert models.is_page_number_line(shape), shape
    blocks = [mk(0, H - 40, H - 26, shape, x0=280, x1=320)]
    # 即使页脚模式集里含它，也应打成更具体的 page_number
    norm = models.normalize_for_match(shape)
    header_footer.classify_block_kinds(
        blocks, models.PageInfo(page_number=0, page_kind="text", width=PAGE_W, height=H),
        set(), {norm})
    assert blocks[0].block_kind == "page_number"
    assert len(blocks) == 1


def test_repeated_non_numeric_footer_becomes_footer_not_page_number():
    H = 1000.0
    pages = [[mk(0, H - 40, H - 26, "本书纯属虚构请勿当真", page_no=p, x0=100, x1=480)]
             for p in range(6)]
    _h, footers = header_footer.detect_header_footer(pages, min_ratio=0.6)
    assert footers == {"本书纯属虚构请勿当真"}
    for p, blocks in enumerate(pages):
        header_footer.classify_block_kinds(
            blocks, models.PageInfo(page_number=p, page_kind="text", width=PAGE_W, height=H),
            set(), footers)
        assert blocks[0].block_kind == "footer"


def test_body_text_is_never_tagged_even_when_repeated():
    """正文区（15%~85%）的块一律保持 body。"""
    H = 1000.0
    pages = [[mk(0, 400, 430, "每页都一样的句子", page_no=p),
              mk(1, 600, 640, f"正文{p}", page_no=p)] for p in range(6)]
    heads, foots = header_footer.detect_header_footer(pages, min_ratio=0.6,
                                                     page_heights=[H] * 6)
    assert heads == set() and foots == set()
    for p, blocks in enumerate(pages):
        header_footer.classify_block_kinds(
            blocks, models.PageInfo(page_number=p, page_kind="text", width=PAGE_W, height=H),
            {"每页都一样的句子"}, {"每页都一样的句子"})
        assert blocks[0].block_kind == "body"


def test_blocks_without_bbox_stay_body():
    page = models.PageInfo(page_number=0, page_kind="text", width=PAGE_W, height=PAGE_H)
    block = models.TextBlock(page_number=0, block_id="p0000b000", original_text="测试书眉")
    out = header_footer.classify_block_kinds([block], page, {"测试书眉"}, set())
    assert out == [block] and block.block_kind == "body"


# ---------------------------------------------------------------------------
# caption 启发式
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text,expected", [
    ("图 3-2 河面上的雾", True),
    ("图3 A bridge", True),
    ("表 1：人员清单", True),
    ("Figure 7. The bridge", True),
    ("Fig. 12 Sample", True),
    ("Table 2 Results", True),
    ("Chart 3 Sales", True),
    ("圖 5 山與河", True),
    ("图就在眼前，他一句话也说不出来。", False),   # 以「图」开头的正文
    ("图表目录收录了全部插图标题的列表内容。", False),
    ("这是一段完全正常的正文，不含图注前缀。", False),
    ("", False),
])
def test_is_caption_line(text, expected):
    assert header_footer.is_caption_line(text) is expected, text


def test_caption_requires_a_short_line():
    long = "图 3-2 " + "说" * 70
    assert header_footer.is_caption_line(long) is False
    assert header_footer.is_caption_line("图 3-2 简短说明") is True


def test_caption_block_is_tagged():
    H = 1000.0
    page = models.PageInfo(page_number=0, page_kind="mixed", width=PAGE_W, height=H)
    blocks = [mk(0, 500, 520, "图 3-2 河面上的雾"), mk(1, 300, 340, "正文内容若干字")]
    header_footer.classify_block_kinds(blocks, page, set(), set())
    assert [b.block_kind for b in blocks] == ["caption", "body"]
    assert len(blocks) == 2


def test_caption_detected_under_an_image():
    H = 1000.0
    page = models.PageInfo(page_number=0, page_kind="mixed", width=PAGE_W, height=H)
    blocks = [mk(0, 605, 625, "河面上的雾与桥", x0=100, x1=480)]
    header_footer.classify_block_kinds(
        blocks, page, set(), set(), image_rects=[(60, 200, 520, 600)])
    assert blocks[0].block_kind == "caption"


def test_no_caption_when_the_line_is_far_below_the_image():
    blocks = [mk(0, 760, 780, "河面上的雾与桥", x0=100, x1=480)]
    header_footer.classify_block_kinds(
        blocks, models.PageInfo(page_number=0, page_kind="mixed", width=PAGE_W, height=1000.0),
        set(), set(), image_rects=[(60, 200, 520, 600)])
    assert blocks[0].block_kind == "body"


# ---------------------------------------------------------------------------
# 与基础层落库对接（证明「打标不删块」在 DB 层同样成立）
# ---------------------------------------------------------------------------

def test_tagging_persists_via_update_block_layout(sample_text_pdf, db):
    doc_id = "hf-db"
    storage.create_document(db, doc_id=doc_id, source_pdf=sample_text_pdf,
                            workdir="/tmp/w", output_dir="/tmp/o")
    pages = analyzer.classify_pages(sample_text_pdf)
    per_page = [extractor.extract_page_blocks(sample_text_pdf, i) for i in range(len(pages))]
    headers, footers = header_footer.detect_header_footer(
        per_page, min_ratio=0.6, page_heights=[p.height for p in pages])

    total = 0
    for i, blocks in enumerate(per_page):
        before_texts = [b.original_text for b in blocks]
        storage.insert_blocks(db, blocks, doc_id)
        total += len(blocks)
        header_footer.classify_block_kinds(blocks, pages[i], headers, footers)
        assert [b.original_text for b in blocks] == before_texts  # 原文逐字不变
        for b in blocks:
            assert storage.update_block_layout(
                db, doc_id, i, b.block_id, order_index=b.order_index, block_kind=b.block_kind)

    assert storage.block_count(db, doc_id) == total == 40
    rows = storage.page_blocks(db, doc_id, 1)
    assert len(rows) == len(per_page[1])          # 行数没少
    kinds = {r["block_id"]: r["block_kind"] for r in rows}
    assert "header" in kinds.values()
    assert "page_number" in kinds.values()
    # 正文视图仍能读到页眉原文（数据仍在库里，只是建书时被排除）
    header_row = [r for r in rows if r["block_kind"] == "header"][0]
    assert header_row["original_text"] == "《雾中来信》 · 测试版"
    body_only = [r for r in storage.effective_blocks(db, doc_id, 1) if r["block_kind"] == "body"]
    assert len(body_only) == len(rows) - 2
