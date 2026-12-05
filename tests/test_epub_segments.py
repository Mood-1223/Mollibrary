"""智能分段（max_segment_chars）与 EPUB 对齐的离线验收测试。

覆盖（TaskCenter「智能分段」预设对应的底层行为）：
* 中文/英文长段落按句切段后，原文与译文严格成对、按序合回原位；
* translation_first / single_translate 下切段的成对顺序；
* 断点续译：切段的进度以 dict 存进 .bin，恢复后产物与全新翻译逐段一致；
* 段内含标签时回退为整段插入（不破坏标签）。

不联网：翻译模型由确定性 FakeModel 顶替（与 test_order.py 同一手法）。
"""

from __future__ import annotations

import pickle
from pathlib import Path

from book_fixtures import build_epub
from book_maker.loader.epub_loader import EPUBBookLoader
from book_maker.text_segmenter import join_segments, split_long_text, split_sentences


class FakeModel:
    """每段译文 = 「ZH：」+ 原段，保证对齐断言可以逐段精确比对。"""

    def __init__(self, key, language, **kwargs):
        self.language = language
        self.glossary = None

    def translate(self, text, *args, **kwargs):
        return "ZH：" + text

    def translate_list(self, text_list, *args, **kwargs):
        return [self.translate(t) for t in text_list]

    def set_glossary(self, terms):
        self.glossary = terms or None

    def build_glossary_block(self, text):
        return ""


CJK_SENTENCES = [
    "这是测试用的第一句话，讲了一点事情。",
    "紧接着是第二句话，稍微再长一点点。",
    "最后是第三句话，用来收束整段。",
]


def build_cjk_epub(path, paragraphs, tagged=None):
    """写一本一章的中文 epub；paragraphs 为每段的完整文本，tagged 指定在
    第几段插入 <em> 标签（测含标签回退路径）。"""
    from ebooklib import epub

    book = epub.EpubBook()
    book.set_identifier("mollibrary-segments")
    book.set_title("Segments")
    book.set_language("zh")
    parts = []
    for i, text in enumerate(paragraphs):
        if tagged is not None and i == tagged:
            head, tail = text[: len(text) // 2], text[len(text) // 2:]
            parts.append(f"<p>{head}<em>强调</em>{tail}</p>")
        else:
            parts.append(f"<p>{text}</p>")
    chapter = epub.EpubHtml(title="Chapter", file_name="c1.xhtml", lang="zh")
    chapter.content = "<html><body>" + "".join(parts) + "</body></html>"
    book.add_item(chapter)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", chapter]
    book.toc = [chapter]
    epub.write_epub(str(path), book, {})


def read_chapter_paragraphs(epub_path, file_name="c1.xhtml"):
    from bs4 import BeautifulSoup
    from ebooklib import ITEM_DOCUMENT, epub

    book = epub.read_epub(str(epub_path))
    item = next(i for i in book.get_items_of_type(ITEM_DOCUMENT) if i.file_name == file_name)
    soup = BeautifulSoup(item.content, "html.parser")
    return [p.get_text() for p in soup.find_all("p")]


def make_loader(src, tmp_path, **kw):
    return EPUBBookLoader(str(src), FakeModel, "key", False, "simplified chinese", **kw)


def paired(segments, first="source"):
    """按预期成对展开：原文在前 / 译文在前。"""
    out = []
    for seg in segments:
        out.extend([seg, "ZH：" + seg] if first == "source" else ["ZH：" + seg, seg])
    return out


# ---------------------------------------------------------------------------
# 切段器：预设口径与重组不变量
# ---------------------------------------------------------------------------

def test_cjk_text_reassembles_without_seams():
    text = "。".join(["这一句有二十个字左右的样子"] * 30) + "。"
    for limit in (160, 320, 640, 12, 1):  # 预设值 + 极端值
        chunks = split_long_text(text, limit)
        assert join_segments(chunks) == text, limit  # 无字词丢失、顺序不变
        assert all(chunks), limit


def test_cjk_merges_never_inject_spaces():
    """中文句子合并进同一块时不引入空格，原文文本保持原样。"""
    short = "第一句讲了一件事。第二句讲了另一件。第三句收尾。"
    assert split_long_text(short, 320) == [short]  # 未超限时整段原样返回
    text = short * 30
    chunks = split_long_text(text, 160)
    assert len(chunks) > 1
    assert "".join(chunks) == text  # 接缝处没有任何注入的空格


def test_english_text_reassembles_with_single_spaces():
    text = " ".join(f"Sentence number {i} says something." for i in range(20))
    chunks = split_long_text(text, 60)
    assert join_segments(chunks) == text


def test_zero_limit_and_empty_inputs():
    assert split_long_text("", 320) == []
    assert split_long_text("一句话", 0) == ["一句话"]
    assert split_long_text("一句话", 320) == ["一句话"]


def test_sentence_mode_splits_without_merging_or_breaking_sentences():
    english = "Dr. Smith wrote e.g. this note. Then he left."
    chinese = "这是第一句。第二句！“第三句？”"
    long_sentence = "This is one unusually long sentence, " * 30 + "and it stays intact."

    assert split_sentences(english) == [
        "Dr. Smith wrote e.g. this note.", "Then he left.",
    ]
    assert split_sentences(chinese) == ["这是第一句。", "第二句！", "“第三句？”"]
    assert join_segments(split_sentences(english)) == english
    assert join_segments(split_sentences(chinese)) == chinese
    assert split_long_text("One. Two. Three.", 640, single_sentence=True) == [
        "One.", "Two.", "Three.",
    ]
    assert split_long_text(long_sentence, 12, single_sentence=True) == [long_sentence]


# ---------------------------------------------------------------------------
# EPUB 对齐：切段的原文/译文成对合回原位
# ---------------------------------------------------------------------------

def test_cjk_paragraph_splits_into_aligned_pairs(tmp_path):
    long_text = "".join(CJK_SENTENCES)
    src = tmp_path / "book.epub"
    build_cjk_epub(src, [long_text])

    loader = make_loader(src, tmp_path, max_segment_chars=12)  # 每句一切
    loader.make_bilingual_book()

    segments = split_long_text(long_text, 12)
    assert len(segments) > 1  # 前置确认：这本书确实触发了切段
    assert read_chapter_paragraphs(tmp_path / "book_bilingual.epub") == paired(segments)


def test_split_pairs_translation_first(tmp_path):
    long_text = "".join(CJK_SENTENCES)
    src = tmp_path / "book.epub"
    build_cjk_epub(src, [long_text])

    loader = make_loader(src, tmp_path, max_segment_chars=12, translation_first=True)
    loader.make_bilingual_book()

    segments = split_long_text(long_text, 12)
    assert read_chapter_paragraphs(tmp_path / "book_bilingual.epub") == paired(segments, "translation")


def test_split_pairs_single_translate(tmp_path):
    long_text = "".join(CJK_SENTENCES)
    src = tmp_path / "book.epub"
    build_cjk_epub(src, [long_text])

    loader = make_loader(src, tmp_path, max_segment_chars=12, single_translate=True)
    loader.make_bilingual_book()

    segments = split_long_text(long_text, 12)
    assert read_chapter_paragraphs(tmp_path / "book_bilingual.epub") == ["ZH：" + s for s in segments]


def test_unsplit_paragraph_stays_one_pair(tmp_path):
    """未超长的段落保持一对原文/译文，不受分段长度影响。"""
    sentences = build_epub(tmp_path / "book.epub", n=4)
    loader = make_loader(tmp_path / "book.epub", tmp_path, max_segment_chars=640)
    loader.make_bilingual_book()
    paras = read_chapter_paragraphs(tmp_path / "book_bilingual.epub")
    expected = [v for s in sentences for v in (s, "ZH：" + s)]
    assert paras == expected


def test_epub_single_sentence_mode_keeps_short_sentences_separate(tmp_path):
    text = "第一句很短。第二句也很短！最后一句。"
    src = tmp_path / "book.epub"
    build_cjk_epub(src, [text])

    loader = make_loader(src, tmp_path, max_segment_chars=640, single_sentence=True)
    loader.make_bilingual_book()

    segments = ["第一句很短。", "第二句也很短！", "最后一句。"]
    assert read_chapter_paragraphs(tmp_path / "book_bilingual.epub") == paired(segments)


def test_tagged_paragraph_splits_with_inline_format(tmp_path):
    """段内带标签（如 <em>）时同样拆分成对插入：原文按分段切开、
    行内标签随文本保留，译文与分段一一对应。"""
    long_text = "".join(CJK_SENTENCES)
    src = tmp_path / "book.epub"
    build_cjk_epub(src, [long_text], tagged=0)

    loader = make_loader(src, tmp_path, max_segment_chars=12)
    loader.make_bilingual_book()

    paras = read_chapter_paragraphs(tmp_path / "book_bilingual.epub")
    full_text = long_text[: len(long_text) // 2] + "强调" + long_text[len(long_text) // 2:]
    segments = split_long_text(full_text, 12)
    assert len(segments) > 1  # 前置确认：确实触发了切段
    assert len(paras) == 2 * len(segments)
    sources = paras[0::2]
    translations = paras[1::2]
    assert "".join(sources) == full_text      # 原文逐字拼回（含「强调」）
    assert any("强调" in s for s in sources)   # 行内标签文本随所在分段保留
    assert translations == ["ZH：" + s for s in segments]


def test_tagged_paragraph_unsplittable_falls_back(tmp_path):
    """分段文本与段落纯文本对不上（如段内残留 <sup> 脚注被排除翻译）时，
    回退为整段一条合并译文，原文原样保留。"""
    from ebooklib import epub as epub_lib

    long_text = "".join(CJK_SENTENCES)
    src = tmp_path / "book.epub"
    book = epub_lib.EpubBook()
    book.set_identifier("mollibrary-sup")
    book.set_title("Sup")
    book.set_language("zh")
    half = len(long_text) // 2
    chapter = epub_lib.EpubHtml(title="Chapter", file_name="c1.xhtml", lang="zh")
    chapter.content = (
        "<html><body><p>"
        + long_text[:half]
        + "<sup>注1</sup>"
        + long_text[half:]
        + "</p></body></html>"
    )
    book.add_item(chapter)
    book.add_item(epub_lib.EpubNcx())
    book.add_item(epub_lib.EpubNav())
    book.spine = ["nav", chapter]
    book.toc = [chapter]
    epub_lib.write_epub(str(src), book, {})

    loader = make_loader(src, tmp_path, max_segment_chars=12)
    loader.make_bilingual_book()

    paras = read_chapter_paragraphs(tmp_path / "book_bilingual.epub")
    full_text = long_text[:half] + "注1" + long_text[half:]
    assert paras[0] == full_text  # 原文段保持完整
    assert len(paras) == 2        # 整段一条译文


# ---------------------------------------------------------------------------
# split_paragraph_html：行内标签切分单元测试
# ---------------------------------------------------------------------------

def test_split_paragraph_html_preserves_inline_tags():
    from bs4 import BeautifulSoup

    from book_maker.loader.helper import split_paragraph_html

    html = (
        '<p class="c"><span class="drop">T</span>his is the opening part of a longer '
        "paragraph <em>with emphasis inside it somewhere</em> and then trailing text "
        "continues after the tag ends.</p>"
    )
    p = BeautifulSoup(html, "html.parser").find("p")
    segs = [
        "This is the opening part of a longer paragraph",
        "with emphasis inside it somewhere",
        "and then trailing text continues after the tag ends.",
    ]
    pieces = split_paragraph_html(p, segs)
    assert pieces is not None and len(pieces) == 3
    assert [t.get_text() for t in pieces] == segs
    assert pieces[0].find("span", class_="drop") is not None  # drop-cap 保留在首段
    assert pieces[1].find("em") is not None                    # <em> 落在所在分段
    assert pieces[2].find("em") is None
    assert all(t.get("class") == ["c"] for t in pieces)        # 段落属性保留


def test_split_paragraph_html_straddling_tag_duplicated():
    from bs4 import BeautifulSoup

    from book_maker.loader.helper import split_paragraph_html

    html = "<p>First half of the text runs <em>into this emphasis which crosses</em> the cut point here.</p>"
    p = BeautifulSoup(html, "html.parser").find("p")
    segs = ["First half of the text runs into this emphasis", "which crosses the cut point here."]
    pieces = split_paragraph_html(p, segs)
    assert pieces is not None
    # 跨切点的 <em> 在两侧各保留一份克隆
    assert pieces[0].find("em") is not None
    assert pieces[1].find("em") is not None
    assert [t.get_text() for t in pieces] == segs


def test_split_paragraph_html_br_kept_in_place():
    from bs4 import BeautifulSoup

    from book_maker.loader.helper import split_paragraph_html

    html = "<p>Line one of the paragraph is quite long here.<br/>Line two continues on after the break.</p>"
    p = BeautifulSoup(html, "html.parser").find("p")
    segs = ["Line one of the paragraph is quite long here.", "Line two continues on after the break."]
    pieces = split_paragraph_html(p, segs)
    assert pieces is not None
    # <br/> 位于两段交界处：恰好保留一份(随所在位置的分段),不丢失
    br_pieces = [t for t in pieces if t.find("br") is not None]
    assert len(br_pieces) == 1
    assert [t.get_text() for t in pieces] == segs


# ---------------------------------------------------------------------------
# 断点续译：切段进度（dict 检查点）恢复后产物与全新翻译一致
# ---------------------------------------------------------------------------

def _run_fresh(directory, texts, **kw):
    src = directory / "book.epub"
    build_cjk_epub(src, texts)
    loader = make_loader(src, directory, **kw)
    loader.make_bilingual_book()
    return loader


def test_resume_with_split_checkpoint_equals_fresh(tmp_path):
    texts = [
        "".join(CJK_SENTENCES),          # 会切段 → p_to_save 存 dict
        "单独的普通一段话。",              # 不切段 → 存 str
        "".join(CJK_SENTENCES),          # 再来一段切段的
    ]
    fresh_dir = tmp_path / "fresh"
    fresh_dir.mkdir()
    fresh_loader = _run_fresh(fresh_dir, texts, max_segment_chars=12)
    fresh_out = read_chapter_paragraphs(fresh_dir / "book_bilingual.epub")
    assert any(isinstance(e, dict) for e in fresh_loader.p_to_save)  # 前置确认

    # 中途截断进度（一半），模拟「译到一半停了」
    resume_dir = tmp_path / "resume"
    resume_dir.mkdir()
    build_cjk_epub(resume_dir / "book.epub", texts)
    half = len(fresh_loader.p_to_save) // 2
    assert half > 0
    with open(resume_dir / ".book.temp.bin", "wb") as f:
        pickle.dump(fresh_loader.p_to_save[:half], f)

    resume_loader = EPUBBookLoader(
        str(resume_dir / "book.epub"), FakeModel, "key", True,
        "simplified chinese", max_segment_chars=12,
    )
    resume_loader.make_bilingual_book()
    assert read_chapter_paragraphs(resume_dir / "book_bilingual.epub") == fresh_out


def test_resume_replays_dict_checkpoint_without_retranslation(tmp_path):
    """恢复时切段段落的译文直接来自检查点，不再调用翻译模型。"""
    texts = ["".join(CJK_SENTENCES), "单独的普通一段话。"]
    fresh_dir = tmp_path / "fresh"
    fresh_dir.mkdir()
    fresh_loader = _run_fresh(fresh_dir, texts, max_segment_chars=12)

    resume_dir = tmp_path / "resume"
    resume_dir.mkdir()
    build_cjk_epub(resume_dir / "book.epub", texts)
    all_entries = fresh_loader.p_to_save
    with open(resume_dir / ".book.temp.bin", "wb") as f:
        pickle.dump(all_entries, f)  # 全部进度都在 → 不应再翻译

    resume_loader = EPUBBookLoader(
        str(resume_dir / "book.epub"), FakeModel, "key", True,
        "simplified chinese", max_segment_chars=12,
    )
    resume_loader.make_bilingual_book()
    # 检查点完整时，没有任何新译文产生
    assert resume_loader.p_to_save == all_entries
    assert read_chapter_paragraphs(resume_dir / "book_bilingual.epub") == \
        read_chapter_paragraphs(fresh_dir / "book_bilingual.epub")


def test_resume_v1_checkpoint_replays_without_retranslation(tmp_path):
    """旧版 version 1 检查点恢复时按存档分段原样回放：不重译、
    不按新算法重新切段，产物与原版一致（新旧算法不互相污染）。"""
    texts = ["".join(CJK_SENTENCES), "单独的普通一段话。"]
    fresh_dir = tmp_path / "fresh"
    fresh_dir.mkdir()
    fresh_loader = _run_fresh(fresh_dir, texts, max_segment_chars=12)
    all_entries = fresh_loader.p_to_save
    assert any(isinstance(e, dict) for e in all_entries)  # 前置确认

    # 构造 v1 检查点：dict 条目降级 version=1（旧版格式）
    v1_entries = [dict(e, version=1) if isinstance(e, dict) else e for e in all_entries]

    resume_dir = tmp_path / "resume_v1"
    resume_dir.mkdir()
    build_cjk_epub(resume_dir / "book.epub", texts)
    with open(resume_dir / ".book.temp.bin", "wb") as f:
        pickle.dump(v1_entries, f)

    resume_loader = EPUBBookLoader(
        str(resume_dir / "book.epub"), FakeModel, "key", True,
        "simplified chinese", max_segment_chars=12,
    )
    resume_loader.make_bilingual_book()
    # v1 条目原样回放，未被改写成 v2
    assert resume_loader.p_to_save == v1_entries
    assert read_chapter_paragraphs(resume_dir / "book_bilingual.epub") == \
        read_chapter_paragraphs(fresh_dir / "book_bilingual.epub")
