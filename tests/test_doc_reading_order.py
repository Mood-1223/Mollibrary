"""Tests for reading_order.py（含 layout_analyzer 的分栏判定）。

覆盖 DESIGN.md §7.3 的四档置信度 1.0 / 0.8 / 0.5 / 0.2 与 §7.6 的四种断行情形。
全部为纯几何/纯文本用例，离线、无 OCR、无网络。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from document_processing import (  # noqa: E402
    analyzer, extractor, header_footer, layout_analyzer, models, reading_order, storage,
)

PAGE_W, PAGE_H = 500.0, 700.0


def mk(idx, y0, y1, text, page_no=0, x0=40.0, x1=440.0, **kw):
    return models.TextBlock(
        page_number=page_no,
        block_id=models.TextBlock.make_block_id(page_no, idx),
        original_text=text,
        bbox=(x0, y0, x1, y1),
        confidence=1.0,
        source_type="textlayer",
        lang_hint=models.guess_lang(text),
        **kw,
    )


def single_column_page(n=6, page_no=0):
    """行高 20pt、自上而下排列的单栏页面。"""
    return [mk(i, 40 + i * 30, 60 + i * 30, f"这是第{i}行正文文字内容。", page_no=page_no)
            for i in range(n)]


def two_column_page():
    """左栏 5 块 + 右栏 5 块，中间 80pt 沟（页宽 500 → 16%）。"""
    left = [mk(i, 40 + i * 40, 60 + i * 40, f"左栏第{i}段。", page_no=0, x0=30, x1=210)
            for i in range(5)]
    right = [mk(10 + i, 40 + i * 40, 60 + i * 40, f"右栏第{i}段。", page_no=0, x0=290, x1=470)
             for i in range(5)]
    return left + right


# ---------------------------------------------------------------------------
# 分栏检测
# ---------------------------------------------------------------------------

def test_detect_columns_single_column():
    layout = layout_analyzer.detect_columns(single_column_page(), PAGE_W)
    assert layout.columns == 1
    assert layout.gutter_x is None
    assert layout.column_bounds == [(0.0, PAGE_W)]
    assert layout.confidence == 1.0
    assert layout.median_line_height == pytest.approx(20.0)
    assert layout.has_overlap is False
    assert layout.block_count == 6


def test_detect_columns_two_columns():
    layout = layout_analyzer.detect_columns(two_column_page(), PAGE_W)
    assert layout.columns == 2
    assert layout.gutter_x == pytest.approx(250.0, abs=10)
    assert layout.confidence == 0.8
    assert layout.column_bounds[0][0] == 0.0
    assert layout.column_bounds[1][1] == PAGE_W
    assert layout.column_bounds[0][1] == layout.gutter_x == layout.column_bounds[1][0]


def test_detect_columns_needs_blocks_on_both_sides():
    """一侧不足 min_blocks_per_side → 不得判双栏（DESIGN 7.3）。"""
    blocks = [mk(i, 40 + i * 40, 60 + i * 40, f"左{i}段文字。", x0=30, x1=210) for i in range(5)]
    blocks += [mk(9 + i, 60 + i * 40, 80 + i * 40, f"右{i}。", x0=290, x1=470) for i in range(2)]
    layout = layout_analyzer.detect_columns(blocks, PAGE_W, min_blocks_per_side=3)
    assert layout.columns == 1
    assert layout_analyzer.detect_columns(two_column_page(), PAGE_W,
                                          min_blocks_per_side=6).columns == 1


def test_detect_columns_gutter_must_be_wide_enough():
    """min_gutter_ratio 确实参与判定：阈值抬到超过空 bin 连续带宽就不判双栏。

    注意阈值作用在「x 中心直方图的连续空 bin 宽度」上（DESIGN 7.3 的原始定义），
    它衡量的是左右两簇中心之间的跨度，比栏间物理缝隙大得多；物理缝隙上「没有
    文字跨过」由 _gutter_is_vertically_clear 单独把关（见下两条用例）。
    """
    left = [mk(i, 40 + i * 40, 60 + i * 40, f"左{i}段。", x0=30, x1=230) for i in range(5)]
    right = [mk(10 + i, 40 + i * 40, 60 + i * 40, f"右{i}段。", x0=270, x1=470) for i in range(5)]
    blocks = left + right
    assert layout_analyzer.detect_columns(blocks, PAGE_W, min_gutter_ratio=0.03).columns == 2
    # 空 bin 连续带 = 40% 页宽，阈值 0.39 仍在带内、0.5 就超出
    assert layout_analyzer.detect_columns(blocks, PAGE_W, min_gutter_ratio=0.39).columns == 2
    assert layout_analyzer.detect_columns(blocks, PAGE_W, min_gutter_ratio=0.5).columns == 1


def test_detect_columns_rejects_fake_gutter_from_short_lines():
    """单栏页面里段末短行会造出「空 bin」，但块横跨该 x → 不是沟。

    这正是 tests/fixtures/sample_text.pdf 第 2 页的真实形状。
    """
    blocks = [
        mk(0, 40, 60, "整行宽度一直到右边距的正文一。", x0=30, x1=470),
        mk(1, 70, 90, "整行宽度一直到右边距的正文二。", x0=30, x1=470),
        mk(2, 100, 120, "整行宽度一直到右边距的正文三。", x0=30, x1=470),
        mk(3, 130, 150, "短。", x0=30, x1=90),
        mk(4, 160, 180, "也短。", x0=30, x1=110),
        mk(5, 190, 210, "还是短。", x0=30, x1=130),
    ]
    layout = layout_analyzer.detect_columns(blocks, PAGE_W)
    assert layout.columns == 1, "段末短行不得被当成右栏"


def test_detect_columns_allows_full_width_heading_over_two_columns():
    """双栏页顶端的整幅大标题不算「跨栏」，仍应判双栏。"""
    blocks = [mk(0, 20, 45, "双栏排版的章节大标题占满整行宽度", x0=30, x1=470)]
    blocks += two_column_page()
    layout = layout_analyzer.detect_columns(blocks, PAGE_W)
    assert layout.columns == 2


def test_detect_columns_asymmetric_columns_narrow_right_heading():
    """不对称列宽 + 右栏窄标题截短空 bin 游程，仍必须判出双栏。

    真实书形状（Springer 双栏，页宽 595.3）：左栏 51..294.5（中心 172.8，
    在 30% 窗口外），右栏 303.3..546.8（中心 425.0，在 70% 窗口外），右栏两条
    窄标题 303.3..505.9 / 303.3..502.8 的中心 ≈404 落在窗口内，把空游程右端
    截到 bin 32。旧逻辑取游程 bin 中点 = 285.7，落进左栏体内（左栏 x1=294.5
    穿越 5 次）→ 整页误判单栏且置信度 1.0。候选必须取真实空白走廊
    (294.5, 303.3) 的中点。
    """
    W = 595.3
    left = [mk(i, 40 + i * 30, 58 + i * 30, f"左栏正文第{i}段。", x0=51.0, x1=294.5)
            for i in range(7)]
    right = [mk(10 + i, 40 + i * 54, 58 + i * 54, f"右栏正文第{i}段。", x0=303.3, x1=546.8)
             for i in range(5)]
    headings = [
        mk(20, 67, 85, "Schneiderian Symptoms in Trauma Model", x0=303.3, x1=505.9),
        mk(21, 121, 139, "Sociocognitive or Non-Trauma-Related Model", x0=303.3, x1=502.8),
    ]
    blocks = left + right + headings
    layout = layout_analyzer.detect_columns(blocks, W)
    assert layout.columns == 2, "窄标题截短空游程不得让双栏页误判单栏"
    assert 294.5 < layout.gutter_x < 303.3, "沟槽必须落在两栏物理边缘之间"
    assert layout.confidence == 0.8

    rects = [layout_analyzer._rect(b) for b in blocks]
    narrow = [r for r in rects if (r[2] - r[0]) <= layout_analyzer.SPAN_BLOCK_RATIO * W]
    centres = [(r[0] + r[2]) / 2.0 for r in narrow]
    candidates = layout_analyzer._gutter_candidates(centres, W, layout_analyzer.HIST_BINS, narrow)
    assert 294.5 < candidates[0][0] < 303.3
    # 兜底路径：不给块框时保持旧的 bin 中点行为
    assert layout_analyzer._gutter_candidates(centres, W, layout_analyzer.HIST_BINS)[0][0] \
        == pytest.approx(285.7, abs=0.1)


def test_detect_columns_narrow_right_heading_on_plain_asymmetric_page():
    """同一 bug 的纯几何最小形：右栏窄标题中心落入中部窗口截短游程。"""
    left = [mk(i, 40 + i * 30, 58 + i * 30, f"左{i}段正文。", x0=30.0, x1=260.0)
            for i in range(5)]
    right = [mk(10 + i, 40 + i * 40, 58 + i * 40, f"右{i}段正文。", x0=320.0, x1=470.0)
             for i in range(5)]
    heading = mk(20, 62, 80, "短标题截断空带", x0=320.0, x1=350.0)  # 中心 335 → bin 33
    blocks = left + right + [heading]
    layout = layout_analyzer.detect_columns(blocks, PAGE_W)
    assert layout.columns == 2, "窄标题截短空游程不得让双栏页误判单栏"
    assert 260.0 < layout.gutter_x < 320.0
    assert layout.confidence == 0.8


def references_page_blocks():
    """真实样书 0 基 219 页的几何（Springer 参考文献，页宽 595.3）。

    全页只有 4 块：左右各**一个** 670pt+ 高的参考文献大块、一条横穿沟槽上方
    的页眉、一个右下角页码 —— min_blocks_per_side=3 的块数门槛永远够不到。
    """
    refs_l = "\n".join(
        f"{10 + i}.\tBucci W. Varieties of dissociative experience. "
        f"J Trauma Dissociation, 2020; 21(3): {250 + i}-{260 + i}."
        for i in range(73))
    refs_r = "\n".join(
        f"{83 + i}.\tHornstein NL, Putnam FW. Clinical phenomenology of "
        f"dissociative disorders. 2021; 15(2): {310 + i}-{320 + i}."
        for i in range(67))
    return [
        mk(0, 34.8, 45.0, "229", page_no=219, x0=531.2, x1=544.3),
        mk(1, 56.0, 735.5, refs_l, page_no=219, x0=55.1, x1=294.1),
        mk(2, 56.0, 725.5, refs_r, page_no=219, x0=303.3, x1=546.4),
        mk(3, 34.8, 45.0, "36  Psychotherapy and Non-Pharmacologic Treatments",
           page_no=219, x0=51.0, x1=364.6),
    ]


def test_detect_columns_few_block_references_page_is_two_column():
    """★ 真实书 0 基 219 页：每栏一整块的参考文献页必须判双栏。

    主路径块数门槛（左右各 ≥3 块）对这种页永远不满足；回退路径要求左右各一个
    「大正文块」（足够宽/高/多文字）勾出真实空白走廊、且无大正文块跨沟（页眉
    跨沟由 tol 放行）。沟槽必须落在两栏物理边缘 (294.1, 303.3) 之间。
    """
    layout = layout_analyzer.detect_columns(references_page_blocks(), 595.3)
    assert layout.columns == 2
    assert 294.1 < layout.gutter_x < 303.3, layout.gutter_x
    assert layout.confidence == 0.8
    assert layout.table_suspicion is False
    assert layout.has_overlap is False


def test_reading_order_few_block_references_page_is_left_then_right():
    """0 基 219 页判双栏后，阅读顺序必须左栏全部在前（L*R*，不得交错）。"""
    blocks = references_page_blocks()
    layout = layout_analyzer.detect_columns(blocks, 595.3)
    assert layout.columns == 2
    ordered = reading_order.assign_order(blocks, layout)
    seq = "".join("L" if layout.column_index_for_x(
        (b.bbox[0] + b.bbox[2]) / 2.0) == 0 else "R" for b in ordered)
    assert re.fullmatch(r"L*R*", seq), f"参考文献页阅读顺序不得左右交错: {seq}"
    assert reading_order.order_confidence(ordered, layout) == 0.8


def test_detect_columns_few_block_short_bodies_stay_single_column():
    """反例：同样的左右两块，但太矮、行数/文字太少（普通信息页）→ 单栏。

    大正文块判据（高 ≥35% 页面文本高度、行数 ≥8、字符数 ≥200）必须全部挡住，
    否则顶部左右两个短信息条就会被当成双栏。"""
    blocks = [
        mk(0, 60.0, 120.0, "左侧短信息块。", x0=55.1, x1=294.1),
        mk(1, 60.0, 130.0, "右侧短信息块。", x0=303.3, x1=546.4),
        mk(2, 34.8, 45.0, "页眉文字", x0=51.0, x1=364.6),
    ]
    layout = layout_analyzer.detect_columns(blocks, 595.3)
    assert layout.columns == 1
    assert layout.gutter_x is None


def test_detect_columns_editor_info_page_stays_single_column():
    """真实书 0 基 3 页：顶部左右编辑信息 + 下方整幅版权段 → 保持单栏。

    该页左右两个编辑块确实并排，但都太矮（h≈30-50pt vs 阈值 251pt），
    下方的版权段 x0 全部从左边界起排 —— 判单栏是可接受的正确结局。"""
    blocks = [
        mk(0, 57.7, 107.6, "Editors\nHassaan Tohid\nCalifornia Institute Of "
           "Behavioral Neurosciences\nUSA\nHassaan Tohid", x0=51.0, x1=229.6),
        mk(1, 67.6, 97.6, "Ian Hunter Rutkofsky\nHCA - Aventura Hospital and "
           "Healthcare System\nUSA", x0=243.8, x1=408.5),
        mk(2, 527.1, 547.1, "ISBN 978-3-031-39853-7 ISBN 978-3-031-39854-4 "
           "(eBook)\nhttps://doi.org/10.1007/978-3-031-39854-4", x0=51.0, x1=312.0),
        mk(3, 556.0, 672.9, "© The Editor(s) (if applicable) and The Author(s), "
           "under exclusive license to Springer Nature Switzerland AG. " * 8,
           x0=51.0, x1=427.3),
        mk(4, 682.0, 699.9, "This Springer imprint is published by the registered "
           "company, part of Springer Nature.", x0=51.0, x1=353.5),
        mk(5, 709.0, 717.9, "Paper in this product is recyclable.", x0=51.0, x1=161.4),
    ]
    layout = layout_analyzer.detect_columns(blocks, 595.3)
    assert layout.columns == 1
    assert layout.gutter_x is None
    assert layout.confidence == 1.0


def test_detect_columns_single_column_with_full_width_body_rejected():
    """反例：普通单栏页整幅段块横跨假沟 —— 大正文块跨沟，回退必须否决。

    即使把页宽/块高调到能让段块满足「大正文块」，它 centre 落在候选沟一侧
    但身体横贯整页，走廊不存在（edge_l ≥ edge_r）→ 仍单栏。"""
    body = mk(0, 60.0, 700.0, "\n".join(f"第{i}行整幅正文一直排到右边距。" for i in range(64)),
              x0=51.0, x1=546.4)
    tail = mk(1, 706.0, 720.0, "段末短行。", x0=51.0, x1=130.0)
    blocks = [body, tail]
    layout = layout_analyzer.detect_columns(blocks, 595.3)
    assert layout.columns == 1


def test_reading_order_no_interleave_on_asymmetric_two_column():
    """双栏判定恢复后，阅读顺序必须是完整的左栏在前、右栏在后。"""
    left = [mk(i, 40 + i * 30, 58 + i * 30, f"左{i}段正文。", x0=30.0, x1=260.0)
            for i in range(5)]
    right = [mk(10 + i, 40 + i * 40, 58 + i * 40, f"右{i}段正文。", x0=320.0, x1=470.0)
             for i in range(5)]
    heading = mk(20, 62, 80, "短标题截断空带", x0=320.0, x1=350.0)
    blocks = left + right + [heading]
    layout = layout_analyzer.detect_columns(blocks, PAGE_W)
    assert layout.columns == 2
    ordered = reading_order.assign_order(blocks, layout)
    seq = "".join("L" if layout.column_index_for_x(
        (b.bbox[0] + b.bbox[2]) / 2.0) == 0 else "R" for b in ordered)
    assert seq == "L" * 5 + "R" * 6, f"阅读顺序不得左右交错: {seq}"
    assert reading_order.order_confidence(ordered, layout) == 0.8


def test_detect_columns_empty_page():
    layout = layout_analyzer.detect_columns([], PAGE_W)
    assert layout.columns == 1
    assert layout.confidence == 1.0
    assert layout.median_line_height > 0
    assert layout.block_count == 0


def test_detect_columns_without_page_width():
    layout = layout_analyzer.detect_columns(two_column_page(), 0.0)
    assert layout.page_width == pytest.approx(470.0)  # 由块右边距推得
    assert layout.columns in (1, 2)


def test_column_index_for_x_clamps():
    layout = layout_analyzer.detect_columns(two_column_page(), PAGE_W)
    assert layout.column_index_for_x(50) == 0
    assert layout.column_index_for_x(450) == 1
    assert layout.is_multi_column is True
    single = layout_analyzer.detect_columns(single_column_page(), PAGE_W)
    assert single.column_index_for_x(450) == 0
    assert single.is_multi_column is False


def test_detect_vertical_cjk_rule():
    """height/width > 3 且 CJK 占比 > 0.5 → 竖排嫌疑（DESIGN 7.3）。"""
    vertical = [mk(0, 40, 340, "竖排文字的版面示例", x0=420, x1=440)]
    assert layout_analyzer.detect_vertical_cjk(vertical) is True
    # 同样高窄但全是拉丁 → 不算竖排
    assert layout_analyzer.detect_vertical_cjk([mk(0, 40, 340, "aaaa", x0=420, x1=440)]) is False
    # 宽高比不足 3 → 不算
    assert layout_analyzer.detect_vertical_cjk([mk(0, 40, 90, "竖排文字的版面示例", x0=420, x1=440)]) is False
    assert layout_analyzer.detect_vertical_cjk([mk(0, 40, 340, "正文")]) is False


def test_overlap_pairs_and_area():
    a, b = (0.0, 0.0, 10.0, 10.0), (5.0, 5.0, 15.0, 15.0)
    assert layout_analyzer.overlap_area(a, b) == pytest.approx(25.0)
    assert layout_analyzer.overlap_area(a, (20.0, 20.0, 30.0, 30.0)) == 0.0
    blocks = [mk(0, 0, 10, "甲", x0=0, x1=10), mk(1, 5, 15, "乙", x0=5, x1=15)]
    assert layout_analyzer.overlapping_pairs(blocks) == [(0, 1)]
    assert layout_analyzer.has_bbox_overlap(blocks) is True
    assert layout_analyzer.has_bbox_overlap(single_column_page()) is False


def test_analyze_layout_uses_pageinfo_size():
    page = models.PageInfo(page_number=0, page_kind="text", width=PAGE_W, height=PAGE_H)
    layout = layout_analyzer.analyze_layout(two_column_page(), page)
    assert (layout.page_width, layout.page_height) == (PAGE_W, PAGE_H)
    assert layout.columns == 2
    assert layout.confidence == 0.8
    assert layout.has_vertical_cjk is False


def test_analyze_layout_empty_page_with_blocks_is_unreliable():
    """分类为 empty 却有块 → 版面判读不可信（0.2）。"""
    page = models.PageInfo(page_number=0, page_kind="empty", width=PAGE_W, height=PAGE_H)
    layout = layout_analyzer.analyze_layout(single_column_page(2), page)
    assert layout.confidence == layout_analyzer.CONF_UNRELIABLE == 0.2


# ---------------------------------------------------------------------------
# assign_order
# ---------------------------------------------------------------------------

def test_assign_order_single_column_is_y_order():
    blocks = single_column_page()
    shuffled = list(reversed(blocks))
    layout = layout_analyzer.detect_columns(blocks, PAGE_W)
    ordered = reading_order.assign_order(shuffled, layout)
    assert [b.order_index for b in ordered] == list(range(6))
    # 返回的就是同一批对象（原地写回），只是顺序被纠正
    assert [id(b) for b in ordered] == [id(b) for b in reversed(shuffled)]
    assert [b.original_text for b in ordered] == [f"这是第{i}行正文文字内容。" for i in range(6)]
    assert reading_order.order_confidence(ordered, layout) == 1.0
    # 写回是连续的 0-based
    assert sorted(b.order_index for b in blocks) == list(range(6))


def test_assign_order_two_column_left_then_right():
    blocks = two_column_page()
    layout = layout_analyzer.detect_columns(blocks, PAGE_W)
    assert layout.columns == 2
    ordered = reading_order.assign_order(blocks, layout)
    texts = [b.original_text for b in ordered]
    assert texts == [f"左栏第{i}段。" for i in range(5)] + [f"右栏第{i}段。" for i in range(5)]
    assert [b.order_index for b in ordered] == list(range(10))
    assert reading_order.order_confidence(ordered, layout) == 0.8


def test_assign_order_same_band_sorts_by_x_left():
    """同一 y 带内按左边界排序。"""
    blocks = [mk(0, 100, 120, "丙", x0=300, x1=400),
              mk(1, 100, 120, "甲", x0=40, x1=140),
              mk(2, 100, 120, "乙", x0=170, x1=270)]
    layout = layout_analyzer.LayoutInfo(columns=1, column_bounds=[(0.0, PAGE_W)],
                                        median_line_height=20.0, page_width=PAGE_W,
                                        page_height=PAGE_H)
    ordered = reading_order.assign_order(blocks, layout)
    assert [b.original_text for b in ordered] == ["甲", "乙", "丙"]
    assert [b.order_index for b in ordered] == [0, 1, 2]


def test_assign_order_blocks_without_bbox_go_last():
    blocks = [models.TextBlock(page_number=0, block_id="p0000b000", original_text="无坐标块"),
              mk(1, 40, 60, "有坐标块")]
    layout = layout_analyzer.detect_columns(blocks, PAGE_W)
    ordered = reading_order.assign_order(blocks, layout)
    assert [b.order_index for b in ordered] == [0, 1]
    assert ordered[1].original_text == "无坐标块"


def test_y_band_uses_median_line_height_times_06():
    layout = layout_analyzer.detect_columns(single_column_page(), PAGE_W)
    assert reading_order.band_height(layout) == pytest.approx(layout.median_line_height * 0.6)
    # 同一行内的两块落在同一带
    assert reading_order.sort_key(mk(0, 100, 120, "甲"), layout)[1] == \
        reading_order.sort_key(mk(1, 105, 125, "乙"), layout)[1]


# ---------------------------------------------------------------------------
# order_confidence 四档（DESIGN §7.3 第 4 步）
# ---------------------------------------------------------------------------

def test_confidence_10_single_column_no_overlap():
    blocks = single_column_page()
    layout = layout_analyzer.detect_columns(blocks, PAGE_W)
    reading_order.assign_order(blocks, layout)
    assert reading_order.order_confidence(blocks, layout) == 1.0


def test_confidence_08_two_columns_with_clear_gutter():
    blocks = two_column_page()
    layout = layout_analyzer.detect_columns(blocks, PAGE_W)
    assert reading_order.order_confidence(blocks, layout) == 0.8


def test_confidence_05_overlapping_bboxes():
    blocks = [mk(0, 40, 70, "重叠块甲", x0=40, x1=300),
              mk(1, 55, 85, "重叠块乙", x0=60, x1=320),
              mk(2, 120, 140, "正文一"), mk(3, 160, 180, "正文二"),
              mk(4, 200, 220, "正文三"), mk(5, 240, 260, "正文四")]
    layout = layout_analyzer.detect_columns(blocks, PAGE_W)
    assert layout.confidence == 0.5
    assert reading_order.order_confidence(blocks, layout) == 0.5
    # 即使 layout 没带重叠信息，order_confidence 也要自己查出来
    naive = layout_analyzer.LayoutInfo(columns=1, column_bounds=[(0.0, PAGE_W)],
                                       median_line_height=20.0, page_width=PAGE_W,
                                       page_height=PAGE_H, confidence=1.0)
    assert reading_order.order_confidence(blocks, naive) == 0.5


def test_confidence_05_columns_inconsistent_across_pages():
    layout = layout_analyzer.detect_columns(two_column_page(), PAGE_W)
    assert reading_order.order_confidence(two_column_page(), layout) == 0.8
    assert reading_order.order_confidence(two_column_page(), layout,
                                          column_consistent=False) == 0.5


def test_confidence_05_table_suspicion():
    """同一水平带里三块并排、又没有沟 → 表格嫌疑。"""
    blocks = [mk(i, 100, 120, f"单元格{i}", x0=40 + i * 150, x1=140 + i * 150) for i in range(3)]
    blocks += [mk(10 + i, 160, 180, f"单元格{i}", x0=40 + i * 150, x1=140 + i * 150) for i in range(3)]
    layout = layout_analyzer.detect_columns(blocks, PAGE_W)
    assert layout.table_suspicion is True
    assert layout.confidence == 0.5
    assert reading_order.order_confidence(blocks, layout) == 0.5


def test_confidence_02_vertical_cjk_and_needs_review():
    blocks = [mk(i, 40, 340, f"竖排第{i}列文字示例内容", x0=420 - i * 30, x1=440 - i * 30)
              for i in range(5)]
    page = models.PageInfo(page_number=0, page_kind="text", width=PAGE_W, height=PAGE_H)
    layout = layout_analyzer.analyze_layout(blocks, page)
    assert layout.has_vertical_cjk is True
    assert layout.confidence == 0.2
    assert reading_order.order_confidence(blocks, layout) == 0.2
    assert reading_order.needs_review(0.2) is True
    reading_order.assign_order(blocks, layout)
    page = reading_order.apply_confidence(page, blocks, layout)
    assert page.order_confidence == 0.2
    assert page.needs_review is True                      # DESIGN 7.3 第 5 步


def test_confidence_02_abnormal_block_count():
    blocks = single_column_page(80)
    layout = layout_analyzer.detect_columns(blocks, PAGE_W)
    assert layout.confidence == 0.2
    assert reading_order.order_confidence(blocks, layout) == 0.2
    assert reading_order.needs_review(reading_order.order_confidence(blocks, layout)) is True


@pytest.mark.parametrize("confidence,expected", [
    (1.0, False), (0.8, False), (0.6, False), (0.5, True), (0.2, True), (0.0, True),
])
def test_needs_review_threshold(confidence, expected):
    assert reading_order.NEEDS_REVIEW_THRESHOLD == 0.6
    assert reading_order.needs_review(confidence) is expected


def test_apply_confidence_logs_low_confidence_pages(capsys):
    page = models.PageInfo(page_number=3, page_kind="text", width=PAGE_W, height=PAGE_H)
    blocks = [mk(i, 40, 340, f"竖排第{i}列文字示例", x0=420 - i * 30, x1=440 - i * 30)
              for i in range(4)]
    layout = layout_analyzer.analyze_layout(blocks, page)
    reading_order.apply_confidence(page, blocks, layout)
    out = capsys.readouterr().out
    assert '"event": "log"' in out and "待人工检查" in out
    assert page.needs_review is True


# ---------------------------------------------------------------------------
# join_lines（DESIGN §7.6 四种情形）
# ---------------------------------------------------------------------------

def test_join_lines_cjk_no_space():
    out = reading_order.join_lines("雾从河面上升起来，像一匹缓慢展开的\n灰布，把对岸的灯火裹进去。", "zh")
    assert out == "雾从河面上升起来，像一匹缓慢展开的灰布，把对岸的灯火裹进去。"
    assert " " not in out


def test_join_lines_cjk_after_sentence_end_still_no_space():
    """CJK 句末标点后仍是同一段，直接相连、不加空格。"""
    out = reading_order.join_lines("他站了很久。\n然后转身走了。", "zh")
    assert out == "他站了很久。然后转身走了。"


def test_join_lines_latin_uses_space():
    out = reading_order.join_lines("The quick brown fox\njumps over the lazy\ndog.", "en")
    assert out == "The quick brown fox jumps over the lazy dog."


def test_join_lines_hyphen_is_removed():
    assert reading_order.join_lines("hypo-\nthesis is stated here.", "en") == "hypothesis is stated here."
    assert reading_order.join_lines("under-\nstanding", "en") == "understanding"
    # 行尾是真正的连字符词（数字/短横线分隔）时只在拉丁语境去连字符
    assert reading_order.join_lines("ISBN 1234-\n5678", "en") == "ISBN 12345678"


def test_join_lines_blank_line_keeps_paragraphs_apart():
    out = reading_order.join_lines("第一段结束。\n\n第二段开始。", "zh")
    assert out == "第一段结束。\n\n第二段开始。"
    assert len(re.split(r"\n\s*\n", out)) == 2
    # 多个连续空行仍只算一个段落分隔
    assert reading_order.join_lines("甲\n\n\n\n乙", "zh") == "甲\n\n乙"


def test_join_lines_uses_lang_hint_when_lang_is_none():
    assert reading_order.join_lines("中文换行\n继续中文", None) == "中文换行继续中文"
    assert reading_order.join_lines("english wrap\nnext line", None) == "english wrap next line"


def test_join_lines_mixed_script_boundary_gets_one_space():
    """中文句末之后紧跟拉丁行 → 加一个空格，避免两种文字粘成一个词。"""
    out = reading_order.join_lines("这是中文句子。\nThe bridge was dark.", "zh")
    assert out == "这是中文句子。 The bridge was dark."
    assert reading_order.ends_sentence("这是中文句子。") is True
    assert reading_order.ends_sentence("这是中文句子") is False


@pytest.mark.parametrize("mark", list("。！？；…”）)】>》") + [".", "!", "?", ";", ":"])
def test_sentence_endings_cover_the_specified_set(mark):
    assert reading_order.ends_sentence(f"一句话{mark}"), mark


def test_join_lines_latin_inside_a_cjk_block_gets_spaces():
    """中文书里引一段英文：两个拉丁行之间按拉丁规则加空格，不能粘成单词。"""
    out = reading_order.join_lines("他念道：\nSome English line\ncontinues further.", "zh")
    assert "Some English line continues further." in out
    # 拉丁行之后回到中文仍然不加空格
    assert reading_order.join_lines("结尾是English\n词语。", "zh") == "结尾是English词语。"


def test_join_lines_edge_cases():
    assert reading_order.join_lines("", "zh") == ""
    assert reading_order.join_lines("", None) == ""
    assert reading_order.join_lines("只有一行", "zh") == "只有一行"
    assert reading_order.join_lines("   \n  \n", "zh") == ""
    assert reading_order.join_lines("\n\n甲\n", "zh") == "甲"


# ---------------------------------------------------------------------------
# blocks_to_paragraphs / paragraphs_with_anchors
# ---------------------------------------------------------------------------

def test_blocks_to_paragraphs_follows_order_index():
    blocks = single_column_page(4)
    layout = layout_analyzer.detect_columns(blocks, PAGE_W)
    reading_order.assign_order(blocks, layout)
    blocks.reverse()                       # 打乱输入顺序，输出仍须按 order_index
    paras = reading_order.blocks_to_paragraphs(blocks)
    assert paras == [f"这是第{i}行正文文字内容。" for i in range(4)]


def test_blocks_to_paragraphs_splits_on_blank_lines():
    blocks = [mk(0, 40, 120, "第一段甲\n第一段乙\n\n第二段丙", order_index=0)]
    assert reading_order.blocks_to_paragraphs(blocks) == ["第一段甲第一段乙", "第二段丙"]
    assert reading_order.blocks_to_paragraphs(blocks, join=False) == ["第一段甲\n第一段乙", "第二段丙"]


def test_blocks_to_paragraphs_skips_empty_blocks():
    blocks = [mk(0, 40, 60, "真实段落", order_index=0),
              models.TextBlock(page_number=0, block_id="p0000b001", original_text="   \n  ",
                               bbox=(40, 80, 200, 100), order_index=1)]
    assert reading_order.blocks_to_paragraphs(blocks) == ["真实段落"]


def test_paragraphs_with_anchors_format():
    blocks = single_column_page(3)
    layout = layout_analyzer.detect_columns(blocks, PAGE_W)
    reading_order.assign_order(blocks, layout)
    pairs = reading_order.paragraphs_with_anchors(blocks)
    assert len(pairs) == 3
    for para, anchor in pairs:
        assert re.fullmatch(r"\d+:p\d{4}b\d{3}", anchor), anchor
        page_no, block_id = anchor.split(":", 1)
        assert int(page_no) == 0
        assert block_id.startswith("p0000b")
    assert [a for _p, a in pairs] == ["0:p0000b000", "0:p0000b001", "0:p0000b002"]
    assert pairs[0][0] == "这是第0行正文文字内容。"


def test_paragraph_anchor_matches_chapter_first_block_convention():
    block = mk(7, 40, 60, "第三章开头", page_no=12)
    assert reading_order.paragraph_anchor(block) == "12:p0012b007"


def test_paragraphs_are_grouped_by_page_then_order_index():
    """assign_order 是逐页调用的（pipeline 的 order 阶段）；跨页串联由
    blocks_to_paragraphs 按 (page_number, order_index) 负责。"""
    blocks = [mk(i, 40 + i * 30, 60 + i * 30, f"p{page}#{i}", page_no=page, order_index=i)
              for page in (1, 0, 2) for i in range(2)]
    pairs = reading_order.paragraphs_with_anchors(blocks)
    assert [t for t, _a in pairs] == ["p0#0", "p0#1", "p1#0", "p1#1", "p2#0", "p2#1"]
    assert [a for _t, a in pairs] == [
        "0:p0000b000", "0:p0000b001", "1:p0001b000", "1:p0001b001",
        "2:p0002b000", "2:p0002b001"]


def test_assign_order_is_per_page():
    """把两页的块混在一起调用 assign_order 会按 y 带交叉排序——这是约定外用法，
    本用例固化「逐页调用」的边界。"""
    blocks = [mk(0, 40, 60, "页1首行", page_no=1, order_index=0),
              mk(0, 300, 320, "页0末行", page_no=0, order_index=0)]
    layout = layout_analyzer.detect_columns(blocks, PAGE_W)
    ordered = reading_order.assign_order(blocks, layout)
    assert [b.page_number for b in ordered] == [1, 0]  # 纯按几何，跨页不重排


def test_body_only_flag_filters_non_body_blocks():
    blocks = [mk(0, 20, 34, "测试书眉", order_index=0),
              mk(1, 300, 320, "正文段落。", order_index=1),
              mk(2, 660, 674, "- 1 -", order_index=2)]
    for b in blocks:
        b.block_kind = "header" if b is blocks[0] else ("page_number" if b is blocks[2] else "body")
    assert reading_order.blocks_to_paragraphs(blocks, body_only=True) == ["正文段落。"]
    assert len(reading_order.blocks_to_paragraphs(blocks, body_only=False)) == 3


def test_page_paragraph_index_maps_pages_to_paragraphs():
    blocks = single_column_page(2, page_no=0) + single_column_page(3, page_no=1) + \
        single_column_page(1, page_no=3)
    index = reading_order.page_paragraph_index(blocks)
    assert index == [0, 2, 5, 5], index   # 第 2 页无段落，沿用前一位
    paras = reading_order.blocks_to_paragraphs(blocks)
    assert len(paras) == 6
    assert reading_order.page_paragraph_index([]) == []


# ---------------------------------------------------------------------------
# 真实夹具端到端（analyze → extract → layout → order → header_footer）
# ---------------------------------------------------------------------------

def test_full_analysis_chain_on_fixture(sample_text_pdf):
    pages = analyzer.classify_pages(sample_text_pdf)
    per_page = [extractor.extract_page_blocks(sample_text_pdf, i) for i in range(len(pages))]
    headers, footers = header_footer.detect_header_footer(
        per_page, min_ratio=0.6, page_heights=[p.height for p in pages])

    all_blocks = []
    for i, blocks in enumerate(per_page):
        layout = layout_analyzer.analyze_layout(blocks, pages[i])
        ordered = reading_order.assign_order(blocks, layout)
        header_footer.classify_block_kinds(blocks, pages[i], headers, footers)
        reading_order.apply_confidence(pages[i], blocks, layout)
        assert [b.order_index for b in ordered] == list(range(len(blocks)))
        assert layout.columns == 1, "样张是单栏排版，不得被拆成两栏"
        assert pages[i].needs_review is False, "干净的单栏文字页不该进人工检查队列"
        all_blocks.extend(blocks)

    assert len(all_blocks) == 40                       # 打标没有删块
    body = header_footer.body_blocks(all_blocks)
    assert len(body) == 34
    assert all(b.block_kind == "body" for b in body)

    paragraphs = reading_order.blocks_to_paragraphs(body)
    assert len(paragraphs) == 34
    assert paragraphs[0] == "雾中来信"                  # 封面题名
    assert "《雾中来信》 · 测试版" not in paragraphs      # 页眉已排除
    assert not any(p.strip() in {"- 2 -", "- 3 -", "- 4 -"} for p in paragraphs)
    assert any("雾从河面上升起来" in p for p in paragraphs)
    # anchor 可反查到位
    anchors = dict(reading_order.paragraphs_with_anchors(body))
    first = reading_order.paragraphs_with_anchors(body)[0][1]
    page_no, block_id = first.split(":")
    assert int(page_no) == 0
    assert any(b.block_id == block_id for b in per_page[0])


def test_storage_round_trip_of_order_index(sample_text_pdf, db):
    """order_index/block_kind 只能通过 update_block_layout 落库（非 original_text）。"""
    doc_id = "ro-db"
    storage.create_document(db, doc_id=doc_id, source_pdf=sample_text_pdf,
                           workdir="/tmp/w", output_dir="/tmp/o")
    pages = analyzer.classify_pages(sample_text_pdf)
    per_page = [extractor.extract_page_blocks(sample_text_pdf, i) for i in range(len(pages))]
    # 页眉模式必须由多页统计得出（单页没有「跨页重复」可言）
    headers, footers = header_footer.detect_header_footer(
        per_page, min_ratio=0.6, page_heights=[p.height for p in pages])
    blocks = per_page[1]
    layout = layout_analyzer.analyze_layout(blocks, pages[1])
    ordered = reading_order.assign_order(blocks, layout)
    header_footer.classify_block_kinds(ordered, pages[1], headers, footers)
    storage.insert_blocks(db, ordered, doc_id)
    for b in ordered:
        storage.update_block_layout(db, doc_id, 1, b.block_id,
                                    order_index=b.order_index, block_kind=b.block_kind)

    rows = storage.effective_blocks(db, doc_id, 1)
    assert [r["order_index"] for r in rows] == sorted(r["order_index"] for r in rows)
    assert [r["order_index"] for r in rows] == list(range(len(rows)))
    assert rows[0]["block_kind"] == "header"
    assert rows[-1]["block_kind"] == "page_number"
    assert rows[0]["original_text"] == "《雾中来信》 · 测试版"
    # 原文逐字节不变（要求 #5/#6）
    assert [r["original_text"] for r in rows] == [b.original_text for b in ordered]


# ---------------------------------------------------------------------------
# 跨块段落缝合（stitch）—— build 期排版决策，默认关闭、由 cfg 打开
# ---------------------------------------------------------------------------
# 背景：很多 PDF（fpdf2 生成物、部分扫描书）一个「块」就是一行。严格执行
# 「块内合并、块间只排序」会得到**每行一段**，成书在 Kindle 上不可读
# （夹具 sample_text.pdf 实测 34 段/4 页）。缝合把「明显被排版折断的一句」
# 接回去，判据全部来自几何 + 标点，一个字都不改（硬性要求 #7）。

def one_line_blocks(specs):
    """``[(text, x1), ...]`` 或 ``[(text, x1, x0), ...]`` → 每块一行的块列表。

    order_index = 位置，x0 默认 40（版心左边界）。"""
    out = []
    for i, spec in enumerate(specs):
        text, x1 = spec[0], spec[1]
        x0 = spec[2] if len(spec) > 2 else 40.0
        out.append(mk(i, 40 + i * 20, 54 + i * 20, text,
                      x0=x0, x1=x1, order_index=i))
    return out


def _stitched(blocks):
    return reading_order.blocks_to_paragraphs(blocks, body_only=True, stitch=True)


def _plain(blocks):
    return reading_order.blocks_to_paragraphs(blocks, body_only=True, stitch=False)


# 8 块 = STITCH_MIN_BLOCKS 下限；每块一行。0/1/3 排满右边距(440)且无句号 => 应缝。
HAPPY = one_line_blocks([
    ("第一段第一行排满右边距说明它是被排版折断的而不是新段落", 440.0),
    ("第一段第二行同样排满右边距句子还没有写完要继续往下走", 440.0),
    ("第一段最后一行到这里结束。", 200.0),
    ("第二段第一行有缩进但它排满了右边距", 440.0, 64.0),
    ("第二段第二行结束。", 160.0),
    ("第三段只有一行而且以句号结束。", 300.0),
    ("第四段也只有一行同样以句号结束。", 310.0),
    ("第五段仍然是一行就结束。", 250.0),
])


def test_stitch_is_opt_in_and_default_off():
    """默认不缝：分析层保持「块内合并、块间只排序」的原语义（向后兼容）。"""
    assert len(_plain(HAPPY)) == 8
    assert len(reading_order.blocks_to_paragraphs(HAPPY, body_only=True)) == 8


def test_stitch_joins_wrapped_lines_into_paragraphs():
    paras = _stitched(HAPPY)
    # 0+1+2 缝成一段，3+4 缝成一段，5/6/7 各自成段 => 8 块 → 5 段
    assert len(paras) == 5, paras
    assert paras[0].startswith("第一段第一行排满右边距")
    assert paras[0].endswith("第一段最后一行到这里结束。")
    assert "第一段第二行" in paras[0]
    assert paras[1].startswith("第二段第一行有缩进")
    assert paras[1].endswith("第二段第二行结束。")
    assert paras[2:] == ["第三段只有一行而且以句号结束。",
                         "第四段也只有一行同样以句号结束。",
                         "第五段仍然是一行就结束。"]


def test_stitch_never_rewrites_or_drops_a_character():
    """硬性要求 #7：缝合只是把片段接起来，去掉空白后必须逐字符相同。"""
    strip = lambda ps: "".join("".join(p.split()) for p in ps)  # noqa: E731
    assert strip(_stitched(HAPPY)) == strip(_plain(HAPPY))


def test_stitch_never_swallows_a_chapter_title():
    """上一行没写完 + 下一块是章标题 => 绝不能缝（否则目录直接烂掉）。"""
    blocks = one_line_blocks([
        ("这一行排满右边距而且没有句号所以看起来是被折断的一行", 440.0),
        ("第三章 归航", 140.0),
        ("归航这一章的第一行正文以句号结束。", 300.0),
        ("第二行正文也以句号结束。", 280.0),
        ("第三行正文也以句号结束。", 290.0),
        ("第四行正文也以句号结束。", 270.0),
        ("第五行正文也以句号结束。", 260.0),
        ("第六行正文也以句号结束。", 250.0),
    ])
    paras = _stitched(blocks)
    assert "第三章 归航" in paras, paras          # 标题独立成段
    assert paras[0].endswith("被折断的一行")      # 上一行没被标题污染


def test_stitch_respects_first_line_indent():
    """下一块首行明显缩进 = 新段落的强信号，不缝。"""
    blocks = one_line_blocks([
        ("这一行排满右边距而且没有句号结尾", 440.0),
        ("缩进的新段落开头。", 300.0, 80.0),
        ("第三块。", 200.0), ("第四块。", 200.0), ("第五块。", 200.0),
        ("第六块。", 200.0), ("第七块。", 200.0), ("第八块。", 200.0),
    ])
    paras = _stitched(blocks)
    assert paras[0] == "这一行排满右边距而且没有句号结尾", paras
    assert paras[1] == "缩进的新段落开头。", paras


def test_stitch_stops_at_sentence_end():
    """上一片段已有句末标点 => 段落已完整，不缝。"""
    blocks = one_line_blocks([
        ("这一段的第一行就已经写完了。", 440.0),
        ("下一段的第一行排满右边距。", 440.0),
        ("第三块。", 200.0), ("第四块。", 200.0), ("第五块。", 200.0),
        ("第六块。", 200.0), ("第七块。", 200.0), ("第八块。", 200.0),
    ])
    assert len(_stitched(blocks)) == 8


def test_stitch_glues_orphan_punctuation_line():
    """中文排版会把句末标点单独挤成一行；它一定属于上一段，且不检查缩进。"""
    blocks = one_line_blocks([
        ("这一行排满右边距没有句号", 440.0),
        ("。", 210.0, 200.0),          # x0 远离左边界：孤儿标点要跳过缩进判据
        ("下一段的第一行。", 200.0), ("第四块。", 200.0), ("第五块。", 200.0),
        ("第六块。", 200.0), ("第七块。", 200.0), ("第八块。", 200.0),
    ])
    paras = _stitched(blocks)
    assert paras[0] == "这一行排满右边距没有句号。", paras


def test_stitch_glues_short_wrapped_tail():
    """被折断的尾巴常常很短（'天回来的人。'）——短不是拒绝缝合的理由。"""
    blocks = one_line_blocks([
        ("他在等一个人一个说过会在雾最大的那", 440.0),
        ("天回来的人。", 120.0),
        ("第三块。", 200.0), ("第四块。", 200.0), ("第五块。", 200.0),
        ("第六块。", 200.0), ("第七块。", 200.0), ("第八块。", 200.0),
    ])
    paras = _stitched(blocks)
    assert paras[0] == "他在等一个人一个说过会在雾最大的那天回来的人。", paras


def test_stitch_skips_short_previous_line():
    """上一片段太短 => 标题/标签/诗句/表格单元，不往后缝。"""
    blocks = one_line_blocks([
        ("雾中来信", 200.0),
        ("测试作者 著", 220.0),
        ("第三块。", 200.0), ("第四块。", 200.0), ("第五块。", 200.0),
        ("第六块。", 200.0), ("第七块。", 200.0), ("第八块。", 200.0),
    ])
    assert _stitched(blocks)[:2] == ["雾中来信", "测试作者 著"]


def test_stitch_noop_when_too_few_blocks():
    """块数 < STITCH_MIN_BLOCKS 时版心分位不可信 => 宁可不缝。"""
    blocks = one_line_blocks([
        ("这一行排满右边距没有句号", 440.0),
        ("接着排到右边距", 440.0),
        ("最后结束。", 200.0),
    ])
    assert len(blocks) < reading_order.STITCH_MIN_BLOCKS
    assert reading_order.text_margins(blocks) is None
    assert len(_stitched(blocks)) == 3


def test_stitch_noop_without_bbox():
    """没有几何信息就无从判断折行 => 不缝（也不能崩）。"""
    blocks = [models.TextBlock(page_number=0,
                               block_id=models.TextBlock.make_block_id(0, i),
                               original_text=f"第{i}行没有句号一直排下去",
                               confidence=1.0, source_type="textlayer",
                               order_index=i)
              for i in range(10)]
    assert reading_order.text_margins(blocks) is None
    assert len(_stitched(blocks)) == 10


def test_stitch_anchor_points_at_first_block():
    """缝合后 anchor 必须指向**第一个**块 —— 校正 UI 靠它回跳到原文位置。"""
    pairs = reading_order.paragraphs_with_anchors(HAPPY, body_only=True, stitch=True)
    assert len(pairs) == 5
    assert pairs[0][1] == reading_order.paragraph_anchor(HAPPY[0])
    assert pairs[1][1] == reading_order.paragraph_anchor(HAPPY[3])


def test_stitch_does_not_cross_author_paragraph_breaks_inside_a_block():
    """块内用空行分出的段落是作者意图，永远不缝（条件 ⑥）。

    第 0 块内部有两段：第一段没写句号且顶到右边距，但它**不是块末片段**，
    所以不许往后缝到第二段上。后面 7 个填充块保证 text_margins 可信；
    填充首块故意缩进，好让第 0 块的末片段也不会缝出去（隔离被测行为）。"""
    head = mk(0, 40, 80, "块内第一段排满右边距没有句号\n\n块内第二段也没有句号",
              x0=40.0, x1=440.0, order_index=0)
    filler = one_line_blocks([
        ("填充一。", 200.0, 80.0), ("填充二。", 200.0), ("填充三。", 200.0),
        ("填充四。", 200.0), ("填充五。", 200.0), ("填充六。", 200.0),
        ("填充七。", 200.0),
    ])
    for i, b in enumerate(filler, start=1):
        b.block_id = models.TextBlock.make_block_id(0, i)
        b.order_index = i
        b.bbox = (b.bbox[0], 100 + i * 20, 200.0, 114 + i * 20)
    paras = _stitched([head] + filler)
    assert paras[0] == "块内第一段排满右边距没有句号", paras
    assert paras[1] == "块内第二段也没有句号", paras
    assert len(paras) == 9, paras


# --- 缝合用到的纯函数 --------------------------------------------------------

@pytest.mark.parametrize("text,expected", [
    ("。", True), ("…”", True), ("）」", True), ("  ，、  ", True), ("——", True),
    ("", False), ("天回来的人。", False), ("第三章", False), ("a", False),
])
def test_is_punctuation_only(text, expected):
    assert reading_order.is_punctuation_only(text) is expected


def test_text_margins_quantiles():
    margins = reading_order.text_margins(HAPPY)
    assert margins is not None
    left, right = margins
    assert left == 40.0, left          # x0 的 2% 分位（7 个 40 + 1 个 64）
    assert right == 440.0, right       # x1 的 98% 分位


@pytest.mark.parametrize("prev,nxt,expected", [
    # (上一片段, 下一片段, 是否该缝) —— 全部用 HAPPY 的版心 (40, 440)
    ("这一行排满右边距没有句号", "接着往下写。", True),
    ("这一行已经写完了。", "接着往下写。", False),        # ① 已有句号
    ("短行", "接着往下写。", False),                      # ⑤ 上一片段太短
    ("这一行排满右边距没有句号", "第三章 归航", False),   # ④ 下一块是标题
])
def test_should_stitch_decision_table(prev, nxt, expected):
    m = reading_order.text_margins(HAPPY)
    full = (40.0, 0.0, 440.0, 10.0)     # 顶到右边距、不缩进
    assert reading_order.should_stitch(
        prev, nxt, prev_rect=full, nxt_rect=full, margins=m) is expected


def test_should_stitch_requires_geometry():
    full = (40.0, 0.0, 440.0, 10.0)
    assert reading_order.should_stitch(
        "这一行排满右边距没有句号", "接着往下写。",
        prev_rect=full, nxt_rect=full, margins=None) is False
    assert reading_order.should_stitch(
        "这一行排满右边距没有句号", "接着往下写。",
        prev_rect=None, nxt_rect=full, margins=(40.0, 440.0)) is False


# --- page_index_from_anchors：页→段落映射必须与段落列表同源 -------------------

def test_page_index_from_anchors_matches_the_list_it_came_from():
    """★ 章节边界的正确性依赖这一条：page_para_index 必须由**同一份**段落列表
    反推。缝合会改变段落条数，拿原始块再算一遍就会让每章都错位。"""
    blocks = single_column_page(3, page_no=0) + single_column_page(2, page_no=1)
    pairs_off = reading_order.paragraphs_with_anchors(blocks, stitch=False)
    pairs_on = reading_order.paragraphs_with_anchors(blocks, stitch=True)
    idx_off = reading_order.page_index_from_anchors(pairs_off)
    idx_on = reading_order.page_index_from_anchors(pairs_on)
    assert idx_off == [0, 3], idx_off
    # 缝合后条数只会变少或不变，索引必须仍然自洽（末位 == 总段数）
    assert idx_on[-1] + sum(1 for _p, a in pairs_on
                            if reading_order._anchor_page_no(a) == 1) == len(pairs_on)
    assert idx_on[0] == 0


def test_page_index_from_anchors_edge_cases():
    assert reading_order.page_index_from_anchors([]) == []
    # 缺页（第 1 页没有段落）沿用前一位
    pairs = [("a", "0:b0"), ("b", "0:b1"), ("c", "2:b0")]
    assert reading_order.page_index_from_anchors(pairs) == [0, 2, 2]
    # 坏 anchor 不炸，直接跳过
    assert reading_order.page_index_from_anchors([("a", "not-a-number")]) == []


def test_page_paragraph_index_is_anchor_derived():
    """page_paragraph_index 现在只是 page_index_from_anchors 的薄封装。"""
    blocks = single_column_page(2, page_no=0) + single_column_page(3, page_no=1)
    assert reading_order.page_paragraph_index(blocks) == \
        reading_order.page_index_from_anchors(
            reading_order.paragraphs_with_anchors(blocks, body_only=True))


# ---------------------------------------------------------------------------
# 真实夹具：缝合对成书质量的端到端影响
# ---------------------------------------------------------------------------

def test_stitch_on_real_fixture_makes_a_readable_book(sample_text_pdf):
    """★ 这条守住用户的核心场景（Kindle 水墨屏阅读）。

    sample_text.pdf 是 fpdf2 生成物，**一块一行**：不缝合时 4 页会排出 34 段
    （几乎每行一段），在 Kindle 上完全不可读。缝合后应显著减少，且：
      · 一个字符都不许丢/改（要求 #7）
      · 三个章标题必须仍然各自独立成段（不能被上一行吞掉）
      · 每个缝合出来的段落都必须以句末标点收尾（说明缝合点选对了）
    """
    pages = analyzer.classify_pages(sample_text_pdf)
    per_page = [extractor.extract_page_blocks(sample_text_pdf, i) for i in range(len(pages))]
    headers, footers = header_footer.detect_header_footer(
        per_page, min_ratio=0.6, page_heights=[p.height for p in pages])
    all_blocks = []
    for i, blocks in enumerate(per_page):
        layout = layout_analyzer.analyze_layout(blocks, pages[i])
        reading_order.assign_order(blocks, layout)
        header_footer.classify_block_kinds(blocks, pages[i], headers, footers)
        all_blocks.extend(blocks)

    off = reading_order.blocks_to_paragraphs(all_blocks, body_only=True, stitch=False)
    on = reading_order.blocks_to_paragraphs(all_blocks, body_only=True, stitch=True)

    assert len(on) < len(off), (len(off), len(on))
    assert len(on) <= len(off) * 0.75, (len(off), len(on))   # 至少省掉 1/4 的碎段

    strip = lambda ps: "".join("".join(p.split()) for p in ps)  # noqa: E731
    assert strip(on) == strip(off)                              # 逐字符守恒（要求 #7）

    titles = [t for _lv, t, _pg in analyzer.get_metadata(sample_text_pdf).bookmarks]
    assert titles, "夹具应当带书签，否则这条测试失去意义"
    for t in titles:
        assert t in on, (t, on)          # 章标题独立成段，没有被缝合吞掉

    # 缝合出来的长段落必须收尾于句末标点：说明「上一片段没写完」的判据是对的
    long_ones = [p for p in on if len(p) > 30]
    assert long_ones
    assert all(reading_order.ends_sentence(p) for p in long_ones), long_ones


# ---------------------------------------------------------------------------
# DB 往返：bbox 必须活着回到 build 层，缝合才可能生效
# ---------------------------------------------------------------------------

def test_paragraphs_from_db_stitches_using_persisted_bbox(db):
    """``ocr_blocks.bbox`` 存成 JSON 文本；``paragraphs_from_db`` 必须把它解析回
    TextBlock，否则 build 层拿不到几何、缝合静默失效（成书退回「每行一段」）。"""
    from document_processing import ebook_builder, storage

    doc = "doc-stitch"
    storage.create_document(db, doc_id=doc, source_pdf="/x.pdf",
                            workdir="/tmp/w", output_dir="/tmp/o")
    specs = [
        ("第一段第一行排满右边距说明它是被排版折断的而不是新段落", 440.0),
        ("第一段第二行同样排满右边距句子还没有写完要继续往下走", 440.0),
        ("第一段最后一行到这里结束。", 200.0),
        ("第二段第一行有缩进但它排满了右边距", 440.0),
        ("第二段第二行结束。", 160.0),
        ("第三段只有一行而且以句号结束。", 300.0),
        ("第四段也只有一行同样以句号结束。", 310.0),
        ("第五段仍然是一行就结束。", 250.0),
    ]
    blocks = [mk(i, 40 + i * 20, 54 + i * 20, text, x0=40.0, x1=x1, order_index=i)
              for i, (text, x1) in enumerate(specs)]
    storage.insert_blocks(db, blocks, doc)
    for b in blocks:                      # order_index 落库（视图按它排序）
        storage.update_block_layout(db, doc, 0, b.block_id, order_index=b.order_index)

    off = ebook_builder.paragraphs_from_db(db, doc, join=True, stitch=False)
    on = ebook_builder.paragraphs_from_db(db, doc, join=True, stitch=True)
    assert [t for t, _a in off] == [s[0] for s in specs]      # 不缝：一块一段
    assert len(on) == 5, on                                   # 缝：8 块 → 5 段
    assert on[0][0].startswith("第一段第一行排满右边距")
    assert on[0][0].endswith("第一段最后一行到这里结束。")
    # anchor 指向缝合前的第一个块（校正 UI 靠它回跳）
    assert on[0][1] == f"0:{blocks[0].block_id}"
    assert on[1][1] == f"0:{blocks[3].block_id}"
    # 原文一字未改（要求 #5/#6）：DB 里仍是 8 块
    assert storage.block_count(db, doc) == 8
    assert [r["original_text"] for r in storage.effective_blocks(db, doc, 0)] == \
        [s[0] for s in specs]


def test_chapters_from_db_uses_persisted_bookmarks(db):
    """★ 书签必须走 DB 快照：build_epub 拿不到 PDF 句柄，漏了这一步有书签的
    书就永远只能启发式分章。"""
    from document_processing import ebook_builder, storage

    doc = "doc-bm"
    storage.create_document(db, doc_id=doc, source_pdf="/x.pdf",
                            workdir="/tmp/w", output_dir="/tmp/o")
    texts = ["第一章 清晨的雾", "正文一。", "第二章 旧信", "正文二。",
             "第三章 归航", "正文三。"]
    # 全部落在第 0 页：书签的 page 也就都是 0，page_para_index 靠段落序号区分
    blocks = [mk(i, i * 20, i * 20 + 14, t, order_index=i)
              for i, t in enumerate(texts)]
    storage.insert_blocks(db, blocks, doc)
    for i, b in enumerate(blocks):
        storage.update_block_layout(db, doc, 0, b.block_id, order_index=i)
    storage.set_bookmarks(db, doc, [(1, "第一章 清晨的雾", 0),
                                    (1, "第二章 旧信", 0),
                                    (1, "第三章 归航", 0)])

    para_anchors = ebook_builder.paragraphs_from_db(db, doc, join=True, stitch=False)
    assert [t for t, _a in para_anchors] == texts

    chapters = ebook_builder.chapters_from_db(db, doc, para_anchors, mode="bookmarks")
    assert [c.title for c in chapters] == ["第一章 清晨的雾", "第二章 旧信", "第三章 归航"], \
        [c.title for c in chapters]
    assert all(c.source == "bookmark" for c in chapters)
    # 章节守恒：每段恰好归属一章，拼回去 == 输入
    assert [p for c in chapters for p in c.paragraphs] == texts
    # 没有书签快照时必须回落启发式，而不是崩
    storage.set_bookmarks(db, doc, None)
    fallback = ebook_builder.chapters_from_db(db, doc, para_anchors, mode="bookmarks")
    assert fallback and [p for c in fallback for p in c.paragraphs] == texts
