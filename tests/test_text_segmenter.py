from book_maker.text_segmenter import split_long_text


def test_short_text_stays_intact():
    assert split_long_text("A short paragraph.", 40) == ["A short paragraph."]


def test_english_sentences_split_near_limit():
    text = "First sentence is here. Second sentence follows. Third sentence ends."
    chunks = split_long_text(text, 42)
    assert chunks == ["First sentence is here.", "Second sentence follows.", "Third sentence ends."]
    assert " ".join(chunks) == text


def test_chinese_sentences_split_without_spaces():
    text = "这是第一句话。这里是第二句话！最后还有第三句话？"
    assert split_long_text(text, 12) == ["这是第一句话。", "这里是第二句话！", "最后还有第三句话？"]


def test_single_long_sentence_uses_safe_fallback():
    chunks = split_long_text("one two three four five six seven", 12)
    assert all(len(chunk) <= 12 for chunk in chunks)
    assert " ".join(chunks) == "one two three four five six seven"


def test_zero_disables_splitting():
    text = "Sentence one. Sentence two."
    assert split_long_text(text, 0) == [text]

