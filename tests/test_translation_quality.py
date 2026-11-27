from book_maker.translation_quality import inspect_translation


def test_quality_accepts_normal_translation():
    report = inspect_translation("Alice opened the door.", "爱丽丝打开了门。")
    assert report.issues == ()
    assert not report.hard_failure
    assert not report.should_polish


def test_quality_detects_empty_and_unchanged_results():
    assert inspect_translation("A meaningful sentence.", "").hard_failure
    assert "unchanged" in inspect_translation(
        "This sentence was never translated.",
        "This sentence was never translated.",
    ).issues


def test_quality_detects_missing_numbers():
    report = inspect_translation("Chapter 12 was written in 1984.", "第十二章写于那一年。")
    assert "missing_numbers" in report.issues
    assert report.hard_failure


def test_long_prose_is_selected_for_literary_polish():
    source = "A long literary sentence with atmosphere and dialogue. " * 5
    report = inspect_translation(source, "一段保留了气氛与对话的长篇文学译文。" * 5)
    assert report.should_polish

