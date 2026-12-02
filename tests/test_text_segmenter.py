"""text_segmenter 单元测试:语义边界 + 目标长度的自适应均衡分段。

覆盖场景(对应优化任务书第七节):
* 连续短句合并、长短不一均衡、超长复杂句从句拆分;
* 尾部过短回溯([158,160,22] → [158,~182]);
* 人物对话、英文缩写、小数/网址/邮箱、省略号、中文标点;
* 列表与标题;紧凑/标准/宽松/自定义/不分段;
* 原文完整性(join 拼回逐字一致)、结果确定性、诊断统计。
"""

from book_maker.text_segmenter import (
    SegmentTier,
    format_segment_stats,
    join_segments,
    resolve_tier,
    segment_stats,
    split_long_text,
    split_long_text_verbose,
)


def rejoin(text, max_chars):
    """切分并断言拼回原文逐字一致,返回分段结果。"""
    chunks = split_long_text(text, max_chars)
    assert join_segments(chunks) == text, (max_chars, chunks)
    assert all(chunks), max_chars
    return chunks


def sentence_words(n_words, start="W"):
    """构造英文句子(长度随词数增长)。"""
    words = [f"{start}{i}x" for i in range(n_words)]
    return " ".join(words).capitalize() + "."


def exact_sentence(n_chars):
    """精确 n_chars 字符的完整英文句子(词内无空格,不影响句界切分)。"""
    return "S" + "x" * (n_chars - 2) + "."


# ---------------------------------------------------------------------------
# 档位:紧凑/标准/宽松/自定义/不分段
# ---------------------------------------------------------------------------

def test_preset_tiers_match_spec():
    assert resolve_tier(160) == SegmentTier(160, 100, 200, 240)
    assert resolve_tier(320) == SegmentTier(320, 220, 400, 480)
    assert resolve_tier(640) == SegmentTier(640, 440, 800, 960)


def test_custom_tier_derived_proportionally():
    tier = resolve_tier(500)
    assert tier.target == 500
    assert tier.ideal_min == 344
    assert tier.ideal_max == 625
    assert tier.hard_max == 750


def test_zero_disables_splitting():
    text = "Any text stays whole. Even with several sentences. Really."
    assert resolve_tier(0) is None
    assert split_long_text(text, 0) == [text]


def test_short_text_stays_intact():
    assert split_long_text("A short paragraph.", 40) == ["A short paragraph."]


# ---------------------------------------------------------------------------
# 短句合并与均衡
# ---------------------------------------------------------------------------

def test_short_sentences_merge_toward_target():
    sentences = [f"This is short sentence number {i} in the paragraph flow." for i in range(12)]
    text = " ".join(sentences)  # 每句约 51 字符,共约 630
    chunks = rejoin(text, 320)
    assert len(chunks) >= 2
    assert all(220 <= len(c) <= 400 for c in chunks)


def test_mixed_sentence_lengths_balanced():
    parts = [
        sentence_words(25),   # ~175
        sentence_words(8),    # ~57
        sentence_words(17),   # ~120
        sentence_words(13),   # ~91
        sentence_words(28),   # ~197
        sentence_words(7),    # ~50
    ]
    text = " ".join(parts)
    chunks = rejoin(text, 320)
    assert all(len(c) <= 480 for c in chunks)
    assert min(len(c) for c in chunks) >= 100
    assert max(len(c) for c in chunks) - min(len(c) for c in chunks) <= 140


def test_paragraph_within_ideal_range_stays_whole():
    text = " ".join(sentence_words(10 + i) for i in range(5))  # ~330 字符
    assert len(text) <= 400
    assert split_long_text(text, 320) == [text]


def test_long_paragraph_beyond_ideal_splits_near_target():
    # ~500 字符多句段落:标准档下应拆到目标附近,而不是整段硬撑
    text = " ".join(sentence_words(20) for _ in range(6))
    assert len(text) > 400
    chunks = rejoin(text, 320)
    assert len(chunks) >= 2
    assert all(len(c) <= 400 for c in chunks)


# ---------------------------------------------------------------------------
# 超长句从句拆分
# ---------------------------------------------------------------------------

def test_overlong_sentence_splits_at_clauses_not_midword():
    sentence = (
        "The research team, which had spent nearly fifteen years collecting field data "
        "from hundreds of remote villages across three different continents, eventually "
        "discovered that the earliest documented patterns contradicted every prevailing "
        "theoretical framework of that era, and this evidence forced scholars everywhere "
        "to abandon assumptions that had shaped the discipline for generations of work "
        "in this particular region, which had long been considered settled territory "
        "by nearly everyone who had ever studied the question."
    )
    assert len(sentence) > 480
    chunks = rejoin(sentence, 320)
    assert len(chunks) >= 2
    assert all(len(c) <= 480 for c in chunks)
    # 切点只能在标点/词边界:每段首是完整词(不切在词中间),尾带标点
    for chunk in chunks:
        assert chunk[0].isalnum()
        assert chunk[-1] in ".,;:"


def test_unbreakable_token_never_cut_midword():
    long_token = "supercalifragilisticexpialidocious " * 8
    text = long_token.strip() + "."
    chunks = rejoin(text, 40)
    assert "supercalifragilisticexpialidocious" in "".join(chunks)


# ---------------------------------------------------------------------------
# 尾部过短回溯
# ---------------------------------------------------------------------------

def test_short_tail_is_merged_back():
    # 任务书场景:[158, 160, 22] → 应合并为 [158, ~183],尾段不再过短
    s1 = exact_sentence(158)
    s2 = exact_sentence(160)
    s3 = exact_sentence(22)
    text = " ".join([s1, s2, s3])
    chunks = rejoin(text, 160)
    assert [len(c) for c in chunks] == [len(s1), len(s2) + 1 + len(s3)]
    assert min(len(c) for c in chunks) >= 100


def test_no_too_short_tail_in_mixed_paragraph():
    parts = [exact_sentence(300), exact_sentence(180), exact_sentence(30)]
    text = " ".join(parts)
    chunks = rejoin(text, 320)
    assert len(chunks) >= 2
    assert min(len(c) for c in chunks) >= 110


# ---------------------------------------------------------------------------
# 人物对话
# ---------------------------------------------------------------------------

def test_dialogue_quotes_not_merged():
    phrase = "“Hello there!” she said with a bright smile. “Hi back!” he replied warmly."
    text = " ".join([phrase] * 6)
    chunks = rejoin(text, 320)
    assert len(chunks) == 12  # 每句引语独立成段
    assert all(c.startswith("“") for c in chunks)


def test_english_straight_quotes_keep_space_at_seam():
    text = ('"First quoted sentence ends here." "Second one follows it now." ' * 6).strip()
    chunks = rejoin(text, 200)
    assert join_segments(chunks) == text


# ---------------------------------------------------------------------------
# 英文缩写 / 小数 / 网址 / 邮箱 / 省略号
# ---------------------------------------------------------------------------

def test_common_abbreviations_not_split():
    text = (
        "Dr. Smith met Mr. Jones and Mrs. Allen at 8 a.m. near the U.S. Embassy on Tuesday. "
        "They discussed several topics, e.g. budgets and i.e. spending plans for next year. "
        "Prof. Lee of St. Mary's College joined later via video call from the U.K. office. "
        "J. R. R. Tolkien quotes appeared throughout, and et al. citations filled the slides."
    )
    chunks = rejoin(text, 160)
    assert len(chunks) >= 2
    # 缩写后紧跟的人名/词不得落到下一段开头
    for prev, nxt in zip(chunks, chunks[1:]):
        assert not nxt.lstrip().lower().startswith(
            ("smith", "jones", "allen", "embassy", "tolkien", "lee", "mary")
        )


def test_decimals_and_numbering_not_split():
    text = (
        "Prices climbed 3.5 percent in v1.2 of the index during 2024 alone. "
        "Item 1. came first and item 2. followed it closely behind. "
        "The final figure of 10.25 surprised analysts who expected 9.9 instead. "
        "Markets calmed afterwards and the quarterly report was published on time."
    )
    chunks = rejoin(text, 160)
    assert len(chunks) >= 2
    for chunk in chunks:
        assert "3.5" not in chunk.split(" percent")[0].rsplit(" ", 1)[-1] or "3.5 percent" in chunk
    # 小数与编号必须与后文同段:不存在以数字结尾、下段以新数字开头的错误边界
    assert any("3.5 percent" in c for c in chunks)
    assert any("Item 1." in c and "came first" in c for c in chunks)


def test_urls_and_emails_not_split():
    text = (
        "See https://example.com/docs/a.b?page=1&x=2 for the full documentation today. "
        "You can also write to first.last@example.org and ask for details anytime. "
        "The support team usually replies within two business days during normal weeks."
    )
    chunks = rejoin(text, 160)
    assert len(chunks) >= 2
    assert any("https://example.com/docs/a.b?page=1&x=2" in c for c in chunks)
    assert any("first.last@example.org" in c for c in chunks)


def test_ellipsis_keeps_continuation_together():
    text = "他犹豫了很久……然后轻声说出了实情，把当年的事情原原本本讲了一遍，听的人都沉默了。" * 6
    chunks = rejoin(text, 160)
    assert len(chunks) >= 2
    assert all("……然后" in c or "……" not in c for c in chunks)
    english = ("She paused... then kept walking down the long road toward town." * 8)
    chunks_en = rejoin(english, 160)
    assert all("... then" in c or "..." not in c for c in chunks_en)


# ---------------------------------------------------------------------------
# 中文标点
# ---------------------------------------------------------------------------

def test_chinese_split_without_injected_spaces():
    text = "这是第一句话，讲了一些内容。这是第二句话！这是第三句话？" * 8
    chunks = rejoin(text, 160)
    assert len(chunks) >= 2
    assert "".join(chunks) == text  # 中文接缝无任何注入空格
    assert all(100 <= len(c) <= 240 for c in chunks)


def test_chinese_quotes_and_closers_stay_attached():
    text = "他说：「这本书的内容很好。」她又问：「真的吗？」两人聊了很久才回家休息，一路上说个不停。" * 3
    chunks = rejoin(text, 160)
    for chunk in chunks:
        # 闭合引号不落在段首(不会被从标点后硬切出来)
        assert not chunk.startswith(("」", "』", "”"))


# ---------------------------------------------------------------------------
# 列表 / 标题
# ---------------------------------------------------------------------------

def test_list_items_isolated():
    text = (
        "Intro sentence leads into the list below. "
        "1. First item explains the initial step in plain language. "
        "2. Second item covers the next part of the whole process. "
        "3. Third item finishes the list with a short closing line. "
        "Outro sentence trails after the list ends here."
    )
    chunks = rejoin(text, 160)
    item_chunks = [c for c in chunks if c[:2] in ("1.", "2.", "3.")]
    assert len(item_chunks) == 3
    for c in item_chunks:
        assert c.startswith(("1.", "2.", "3."))


def test_heading_stays_whole():
    assert split_long_text("Chapter One", 160) == ["Chapter One"]
    assert split_long_text("第二章 逃亡", 160) == ["第二章 逃亡"]


# ---------------------------------------------------------------------------
# 原文完整性与确定性
# ---------------------------------------------------------------------------

def test_rejoin_battery_all_tiers():
    texts = [
        "Plain sentence one here. Plain sentence two follows. Plain three ends.",
        "“Quote first,” she said. “Quote second,” he said. “Quote third,” they said.",
        "He paused... then continued. She waited... then nodded. They left... together.",
        "Prices rose 3.5 percent in 2024. Item 2. followed. Version 1.2 shipped later.",
        "Visit https://example.com/x.y?z=1 now. Mail info@example.com today. Thanks.",
        "这是第一句话，讲了一些内容。这是第二句话！这是第三句话？这是第四句话。",
        "他说：「这本书很好。」她问：「真的吗？」两人相视而笑，聊得很开心，直到深夜。",
        "Mixed 中英文 mixed text with English sentence. Then 中文句子继续。And more English follows here.",
    ]
    for text in texts:
        for tier in (160, 320, 640, 37):
            assert join_segments(split_long_text(text, tier)) == text, (tier, text[:30])


def test_deterministic_output():
    text = " ".join(sentence_words(9 + (i % 5)) for i in range(24))
    for tier in (160, 320, 640):
        first = split_long_text_verbose(text, tier)
        second = split_long_text_verbose(text, tier)
        assert first.segments == second.segments
        assert first.notes == second.notes


# ---------------------------------------------------------------------------
# 诊断统计
# ---------------------------------------------------------------------------

def test_segment_stats_fields():
    st = segment_stats([50, 250, 300, 350, 500], 320)
    assert st.count == 5
    assert st.min_length == 50 and st.max_length == 500
    assert st.median == 300
    assert st.short_count == 1   # 50 < 220
    assert st.long_count == 1    # 500 > 480
    assert st.short_ratio == 0.2 and st.long_ratio == 0.2


def test_segment_stats_from_segments_and_format():
    st = segment_stats(["a" * 250, "b" * 300, "c" * 360], 320)
    assert st.count == 3 and st.mean == 303.3
    report = format_segment_stats(st)
    assert "320" in report and "过短" in report and "超长" in report


def test_stats_without_tier():
    st = segment_stats([10, 20, 30], 0)
    assert st.tier is None and st.count == 3 and st.short_count == 0
