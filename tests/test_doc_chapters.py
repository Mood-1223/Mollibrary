"""Tests for document_processing.chapter_detector — pure, offline, no analysis layer.

Hard assertions (task spec):
* every mode conserves paragraphs: concatenation of all chapters == input texts;
* bookmark path keeps outline levels, splits same-page bookmarks, clamps
  out-of-range pages with a warn event;
* heuristic guards (length / sentence-ending punctuation / following paragraph)
  reject false positives;
* chapters_from_llm never raises — bad complete_fn ⇒ None.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from document_processing import chapter_detector as cd
from document_processing.models import Chapter

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def mkparas(texts, per_page=2):
    """[(text, anchor)] with anchors like '0:p0000b000' (contract format)."""
    out = []
    for i, t in enumerate(texts):
        page = i // per_page
        idx = i % per_page
        out.append((t, f"{page}:p{page:04d}b{idx:03d}"))
    return out


def assert_conservation(chapters, para_anchors):
    """段落无遗漏无重复：拼接所有章节段落必须逐段等于输入文本。"""
    flat = [p for ch in chapters for p in ch.paragraphs]
    assert flat == [t for t, _ in para_anchors]
    assert sum(len(ch.paragraphs) for ch in chapters) == len(para_anchors)


def stdout_events(capsys):
    events = []
    for line in capsys.readouterr().out.splitlines():
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict) and obj.get("event"):
            events.append(obj)
    return events


# ---------------------------------------------------------------------------
# 1. bookmarks
# ---------------------------------------------------------------------------


def test_bookmarks_basic_three_chapters():
    paras = mkparas([f"内容{i}" for i in range(30)], per_page=2)  # 15 页 × 2 段
    page_para_index = [2 * p for p in range(15)]
    bms = [(1, "第一章 起", 0), (1, "第二章 承", 5), (1, "第三章 转", 12)]
    chs = cd.chapters_from_bookmarks(paras, bms, page_para_index)

    assert len(chs) == 3
    assert [c.title for c in chs] == ["第一章 起", "第二章 承", "第三章 转"]
    assert all(c.source == "bookmark" for c in chs)
    assert [c.level for c in chs] == [1, 1, 1]
    assert [c.page_start for c in chs] == [0, 5, 12]
    # 切点：页 0→段 0，页 5→段 10，页 12→段 24
    assert [len(c.paragraphs) for c in chs] == [10, 14, 6]
    # anchor 为该章首个段落
    assert [c.first_block for c in chs] == [paras[0][1], paras[10][1], paras[24][1]]
    assert_conservation(chs, paras)


def test_bookmarks_levels_and_front_matter_preface():
    paras = mkparas(["书名页文字", "题辞", "第一章 甲", "正文A", "1.1 小节", "正文B"], per_page=2)
    page_para_index = [0, 2, 4]
    bms = [(1, "第一章 甲", 1), (2, "1.1 小节", 2)]
    chs = cd.chapters_from_bookmarks(paras, bms, page_para_index)
    assert [c.title for c in chs] == ["前言", "第一章 甲", "1.1 小节"]
    assert [c.level for c in chs] == [1, 1, 2]
    assert chs[0].paragraphs == ["书名页文字", "题辞"]
    assert_conservation(chs, paras)


def test_bookmarks_same_page_splits_in_order():
    paras = mkparas(["p0a", "p0b", "p0c", "p0d",
                     "p1a", "乙部标题", "p1c", "p1d",
                     "p2a", "p2b", "p2c", "p2d"], per_page=4)
    page_para_index = [0, 4, 8]  # 3 页
    bms = [(1, "甲部", 0), (2, "乙部", 1), (2, "丙部", 1)]
    # 第 1 页两个书签：按出现顺序，用标题文本在该页段落里定位切点
    paras[5] = ("乙部 详细记录", paras[5][1])
    paras[6] = ("丙部 后续发展", paras[6][1])
    chs = cd.chapters_from_bookmarks(paras, bms, page_para_index)
    assert len(chs) == 3
    assert [c.title for c in chs] == ["甲部", "乙部", "丙部"]
    assert [c.page_start for c in chs] == [0, 1, 1]
    assert_conservation(chs, paras)
    # 书签 2/3 在同页 → 切到各自的标题段
    assert chs[1].paragraphs[:2] == ["p1a", "乙部 详细记录"]
    assert chs[2].paragraphs[0] == "丙部 后续发展"


def test_bookmarks_page_clamped_with_warn(capsys):
    paras = mkparas([f"x{i}" for i in range(10)], per_page=2)
    page_para_index = [0, 2, 4, 6, 8]
    chs = cd.chapters_from_bookmarks(paras, [(1, "越界章", 99)], page_para_index)
    # 越界书签钳到最后一页（page 4 → 段 8），之前内容进「前言」（守恒）
    assert [c.title for c in chs] == ["前言", "越界章"]
    assert chs[1].page_start == 4
    assert chs[1].paragraphs == ["x8", "x9"]
    assert_conservation(chs, paras)
    warns = [e for e in stdout_events(capsys) if e.get("level") == "warn"]
    assert any("钳制" in e.get("msg", "") for e in warns)


# ---------------------------------------------------------------------------
# 2. heuristics
# ---------------------------------------------------------------------------

HEURIS_TEXTS = [
    "这是一本回忆录，以下内容按原稿整理。",   # 0 → 前言内容
    "第一章 起源",                          # 1
    "故事起源于一次偶然的相遇。",              # 2
    "第二章 发展",                          # 3
    "后来事情逐渐发生了变化。",                # 4
    "1.1 小节",                             # 5  → level 2，嵌套在第二章下
    "小节里补充了两份档案。",                  # 6
    "Chapter 3",                            # 7
    "The story moves on.",                  # 8
    "PART IV",                              # 9
    "最后是尾声，一切归于平静。",              # 10
]


def test_heuristics_titles_recognized_and_nested():
    paras = mkparas(HEURIS_TEXTS, per_page=4)
    chs = cd.chapters_from_heuristics(paras)
    titles = [c.title for c in chs]
    assert "前言" in titles
    for want in ("第一章 起源", "第二章 发展", "1.1 小节", "Chapter 3", "PART IV"):
        assert want in titles, f"{want} 未被识别"
    by_title = {c.title: c for c in chs}
    assert by_title["第一章 起源"].level == 1
    assert by_title["第二章 发展"].level == 1
    assert by_title["1.1 小节"].level == 2          # 嵌套
    assert by_title["Chapter 3"].level == 1
    assert by_title["PART IV"].level == 1           # 罗马数字 PART
    assert all(c.source == "heuristic" for c in chs)
    # 首个标题之前的内容进了「前言」
    assert by_title["前言"].paragraphs == [HEURIS_TEXTS[0]]
    assert_conservation(chs, paras)


def test_heuristics_consecutive_titles_nest():
    paras = mkparas(["第一章 总论", "1.1 引论", "第一段正文。", "第二段正文。"], per_page=2)
    chs = cd.chapters_from_heuristics(paras)
    assert [c.title for c in chs] == ["第一章 总论", "1.1 引论"]
    assert [c.level for c in chs] == [1, 2]
    # 守恒：标题段落本身也是输入段落，留在各章段落列表首位；
    # 「总论」章除标题外没有其它正文，内容全部归小节。
    assert chs[0].paragraphs == ["第一章 总论"]
    assert chs[1].paragraphs == ["1.1 引论", "第一段正文。", "第二段正文。"]
    assert_conservation(chs, paras)


# ---------------------------------------------------------------------------
# 3. 误判防护
# ---------------------------------------------------------------------------


def test_heuristics_rejects_false_positives():
    body_like = "他说了一句「第三章」这样的话。"          # 引用、以句号结尾、非行首
    longish = "第一章 " + "很长的正文续写内容" * 5        # ≥30 字符 → 长度守卫
    texts = ["正文开头。", body_like, longish, "正文中段。", "结语部分慢慢收尾。"]
    paras = mkparas(texts, per_page=3)
    chs = cd.build_chapters(paras, "heuristics")   # 无任何真标题 → 全文单章兜底
    assert len(chs) == 1 and chs[0].title == "全文" and chs[0].source == "single"
    flat = [p for c in chs for p in c.paragraphs]
    assert flat == texts                             # 被误判为标题就「消失」了，这里必须都在
    assert_conservation(chs, paras)


def test_heuristics_false_positive_with_one_real_title():
    paras = mkparas([
        "第一章 真标题",
        "正文里说：他说了一句「第三章」这样的话。",
        "而且这段超过三十个字符所以它肯定不能被当作标题因为守卫条件规定了长度上限必须小于三十。",
        "收尾。",
    ], per_page=2)
    chs = cd.chapters_from_heuristics(paras)
    assert [c.title for c in chs] == ["第一章 真标题"]
    assert_conservation(chs, paras)


def test_heuristics_last_paragraph_title_rejected():
    # 「后面至少跟 1 个正文段落」守卫：末段是标题形态 → 不作候选
    paras = mkparas(["正文铺垫。", "第二章 独行"], per_page=2)
    assert cd.chapters_from_heuristics(paras) == []


def test_classify_title_guards():
    assert cd.classify_title("第三章 桥") == 1
    assert cd.classify_title("1.2 方法") == 2
    assert cd.classify_title("第2节 材料") == 2
    assert cd.classify_title("PART IV") == 1
    assert cd.classify_title("Chapter 12") == 1
    assert cd.classify_title("第三章 桥。") is None          # 句末标点
    assert cd.classify_title("第一章 " + "字" * 30) is None   # 过长
    assert cd.classify_title("他说第三章来着") is None          # 非行首
    assert cd.classify_title("12 34") is None                # 数字+数字（无词）
    assert cd.classify_title("") is None


# ---------------------------------------------------------------------------
# 4/6. build_chapters：模式分派 + 段落守恒
# ---------------------------------------------------------------------------


def _bms_for(texts, per_page=2):
    paras = mkparas(texts, per_page=per_page)
    n_pages = (len(texts) + per_page - 1) // per_page
    page_para_index = [min(per_page * p, len(texts) - 1) for p in range(n_pages)]
    return paras, page_para_index


def test_build_none_mode_single_chapter():
    paras = mkparas(HEURIS_TEXTS, per_page=4)
    chs = cd.build_chapters(paras, mode="none")
    assert len(chs) == 1
    assert chs[0].title == "全文" and chs[0].source == "single"
    assert chs[0].paragraphs == HEURIS_TEXTS
    assert_conservation(chs, paras)


def test_build_auto_prefers_bookmarks_when_three_plus():
    paras, ppi = _bms_for(HEURIS_TEXTS)
    bms = [(1, "第一章 起源", 0), (1, "第二章 发展", 2), (1, "Chapter 3", 4)]
    chs = cd.build_chapters(paras, "auto", bookmarks=bms, page_para_index=ppi)
    assert all(c.source == "bookmark" for c in chs)
    assert_conservation(chs, paras)


def test_build_auto_falls_to_heuristics_below_three_bookmarks():
    paras, ppi = _bms_for(HEURIS_TEXTS)
    bms = [(1, "第一章 起源", 0), (1, "第二章 发展", 2)]  # 只有 2 条 → 不可信
    chs = cd.build_chapters(paras, "auto", bookmarks=bms, page_para_index=ppi)
    assert all(c.source == "heuristic" for c in chs)
    assert [c.title for c in chs] == \
        ["前言", "第一章 起源", "第二章 发展", "1.1 小节", "Chapter 3", "PART IV"]
    assert_conservation(chs, paras)


def test_build_single_heuristic_chapter_is_kept():
    paras = mkparas(["唯一一章的开篇。", "第一章 独行", "正文内容。"], per_page=2)
    chs = cd.build_chapters(paras, "heuristics")
    assert len(chs) == 2  # 前言 + 一章；启发式只切出 1 章时保留该章，不坍缩
    assert chs[1].title == "第一章 独行"
    assert_conservation(chs, paras)


def test_build_no_titles_falls_back_to_single():
    paras = mkparas(["平静的段落一。", "平静的段落二。", "平静的段落三。"], per_page=2)
    chs = cd.build_chapters(paras, "auto")
    assert len(chs) == 1 and chs[0].source == "single" and chs[0].title == "全文"
    assert_conservation(chs, paras)


@pytest.mark.parametrize("mode", ["auto", "bookmarks", "heuristics", "llm", "none"])
def test_paragraph_conservation_all_modes(mode):
    paras = mkparas(HEURIS_TEXTS, per_page=4)
    bms = [(1, "第一章 起源", 0), (1, "第二章 发展", 1), (1, "PART IV", 2)]
    ppi = [0, 4, 8, 11]
    chs = cd.build_chapters(
        paras, mode, bookmarks=bms, page_para_index=ppi,
        complete_fn=lambda msgs: "#1, #3, #9",
    )
    assert chs, f"{mode} 模式必须至少产出一章"
    assert_conservation(chs, paras)


def test_unknown_mode_behaves_like_auto(capsys):
    paras = mkparas(HEURIS_TEXTS, per_page=4)
    chs = cd.build_chapters(paras, "nonsense-mode")
    assert_conservation(chs, paras)
    assert any(e.get("level") == "warn" for e in stdout_events(capsys))


# ---------------------------------------------------------------------------
# 5. LLM（全部注入 complete_fn，无任何网络调用）
# ---------------------------------------------------------------------------

LLM_TEXTS = [
    "封面与献词。",            # 0
    "第一章 开船",             # 1
    "正文甲。",                # 2
    "第二章 出海",             # 3
    "正文乙。",                # 4
    "1.1 风向",                # 5
    "正文丙。",                # 6
]
LLM_PARAS = mkparas(LLM_TEXTS, per_page=3)


def test_llm_exception_returns_none(capsys):
    def boom(messages):
        raise RuntimeError("模拟超时")
    assert cd.chapters_from_llm(LLM_PARAS, boom) is None
    assert any(e.get("level") == "warn" for e in stdout_events(capsys))


def test_llm_garbage_returns_none():
    assert cd.chapters_from_llm(LLM_PARAS, lambda m: "抱歉，我无法完成任务") is None


def test_llm_valid_indices_splits_chapters():
    seen = {}

    def ok(messages):
        seen["messages"] = messages
        return "1, 3"          # #1 #3 是真标题
    chs = cd.chapters_from_llm(LLM_PARAS, ok)
    assert chs is not None
    assert [c.title for c in chs] == ["前言", "第一章 开船", "第二章 出海"]
    assert all(c.source == "llm" for c in chs)
    assert [len(c.paragraphs) for c in chs] == [1, 2, 4]
    assert_conservation(chs, LLM_PARAS)
    # prompt 里必须带候选编号与文本（供调试，且证明没走网络）
    prompt = seen["messages"][0]["content"]
    assert "#1 第一章 开船" in prompt and "#5 1.1 风向" in prompt


def test_llm_respects_max_candidates():
    texts = [f"第{i}章 标题" if i % 2 else f"正文{i}。" for i in range(10)]
    paras = mkparas(texts, per_page=3)
    captured = {}

    def spy(messages):
        captured["prompt"] = messages[0]["content"]
        return "1"
    chs = cd.chapters_from_llm(paras, spy, max_candidates=2)
    assert chs is not None
    # 候选被截到前 2 个（#1 #3），后面的候选不进入 prompt
    assert "#1 第1章 标题" in captured["prompt"]
    assert "#3 第3章 标题" in captured["prompt"]
    assert "#5" not in captured["prompt"] and "#7" not in captured["prompt"]
    assert_conservation(chs, paras)


def test_llm_mode_falls_back_when_fn_fails():
    def boom(messages):
        raise TimeoutError
    chs = cd.build_chapters(LLM_PARAS, "llm", complete_fn=boom)
    assert any(c.source == "heuristic" for c in chs)   # 回退启发式
    assert_conservation(chs, LLM_PARAS)


def test_llm_no_openai_import():
    src = Path(cd.__file__).read_text(encoding="utf-8")
    for banned in ("import openai", "from openai", "import requests", "urllib.request"):
        assert banned not in src


# ---------------------------------------------------------------------------
# 7. split_long_chapter
# ---------------------------------------------------------------------------


def test_split_disabled_returns_same():
    ch = Chapter("长章", paragraphs=["甲" * 500, "乙" * 500])
    assert cd.split_long_chapter(ch, 0) == [ch]
    assert cd.split_long_chapter(ch, -5) == [ch]


def test_split_never_cuts_paragraph():
    p80 = "字" * 80
    p10 = "句" * 10
    ch = Chapter("章名", paragraphs=[p80, p80, p10], source="heuristic")
    parts = cd.split_long_chapter(ch, 100)
    assert len(parts) == 2
    assert all(len(p) in (80, 10) for part in parts for p in part.paragraphs)  # 无截断
    assert parts[0].paragraphs == [p80]
    assert parts[1].paragraphs == [p80, p10]
    assert [p.title for p in parts] == ["章名（1/2）", "章名（2/2）"]
    assert [p.level for p in parts] == [ch.level, ch.level]


def test_split_single_oversized_paragraph_untouched():
    p = "独" * 300
    ch = Chapter("巨段", paragraphs=[p])
    parts = cd.split_long_chapter(ch, 100)   # 段落不可截断 → 原样返回
    assert len(parts) == 1 and parts[0].paragraphs == [p]


def test_split_short_chapter_untouched():
    ch = Chapter("短章", paragraphs=["80字的段" + "×" * 76])   # 80 字 < 100
    assert cd.split_long_chapter(ch, 100) == [ch]
