"""Offline tests for the 原文在前 / 译文在前 / 仅译文 output-order switches.

A deterministic ``FakeModel`` is injected as the translator *class* (the loader
constructors take a class and instantiate it), so no network is needed.  Each
format (txt / srt / epub) is exercised in all three modes; the txt resume path
is checked separately to prove the "续译丢前半本" defect is fixed.

Fixtures are generated in ``tmp_path`` via ``book_fixtures``; persistent
samples also live under ``test_books/``.
"""

import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
for _p in (str(ROOT), str(HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def _force_utf8_stdio():
    """Keep rich/print happy on legacy Windows (GBK) consoles.

    The EPUB loader prints a ``✓`` via rich; on a real GBK console that raises
    UnicodeEncodeError.  Under pytest capture stdout is not a legacy console so
    this is usually a no-op, but reconfiguring makes the tests robust when run
    directly too.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            enc = (getattr(stream, "encoding", "") or "").lower().replace("-", "")
            if enc != "utf8" and hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8")
        except Exception:
            pass


_force_utf8_stdio()

from book_fixtures import build_epub, build_srt, build_txt, make_sentences
from book_maker.loader.epub_loader import EPUBBookLoader
from book_maker.loader.srt_loader import SRTBookLoader
from book_maker.loader.txt_loader import TXTBookLoader


class FakeModel:
    """Deterministic offline stand-in for a translation model.

    ``translate`` marks every translated content line with a ``ZH:`` prefix.
    Pure SRT cue-number lines (all digits) are passed through unchanged so the
    ``number\\ntranslated_text`` protocol the SRT loader relies on stays intact
    (otherwise the prefix would corrupt the cue number).
    """

    def __init__(self, key, language, **kwargs):
        self.language = language
        self.glossary = None

    def translate(self, text, *args, **kwargs):
        lines = text.split("\n")
        return "\n".join(
            line if line.strip().isdigit() else "ZH:" + line for line in lines
        )

    def translate_list(self, text_list, *args, **kwargs):
        return [self.translate(t) for t in text_list]

    def set_glossary(self, terms):
        self.glossary = terms or None

    def build_glossary_block(self, text):
        return ""


MODES = [
    ("original_first", False, False),
    ("translation_first", True, False),
    ("single_translate", False, True),
]


# ---------------------------------------------------------------------------
# TXT
# ---------------------------------------------------------------------------


def _run_txt(directory, *, resume=False, single_translate=False, translation_first=False):
    src = directory / "book.txt"
    sentences = build_txt(src, n=8)
    loader = TXTBookLoader(
        str(src),
        FakeModel,
        "key",
        resume,
        "simplified chinese",
        single_translate=single_translate,
        translation_first=translation_first,
    )
    # one line per batch -> clean per-line ordering assertions (the ordering
    # branches are independent of batch_size)
    loader.batch_size = 1
    loader.make_bilingual_book()
    out = (directory / "book_bilingual.txt").read_text(encoding="utf-8")
    return sentences, out.splitlines(), loader


def test_txt_original_first(tmp_path):
    sentences, lines, _ = _run_txt(tmp_path)
    expected = []
    for s in sentences:
        expected.extend([s, "ZH:" + s])
    assert lines == expected


def test_txt_translation_first(tmp_path):
    sentences, lines, _ = _run_txt(tmp_path, translation_first=True)
    expected = []
    for s in sentences:
        expected.extend(["ZH:" + s, s])
    assert lines == expected


def test_txt_single_translate(tmp_path):
    sentences, lines, _ = _run_txt(tmp_path, single_translate=True)
    assert lines == ["ZH:" + s for s in sentences]


def test_txt_resume_output_equals_fresh(tmp_path):
    """Regression: a resumed run must contain the WHOLE book.

    Pre-seeds the resume ``.bin`` with the first half of the translations, then
    runs with ``resume=True``; the final output must be byte-for-byte identical
    to a fresh full translation (the old code skipped already-translated batches
    and emitted only the second half).
    """
    fresh_dir = tmp_path / "fresh"
    fresh_dir.mkdir()
    sentences, fresh_out, fresh_loader = _run_txt(fresh_dir)
    all_translations = fresh_loader.p_to_save  # one entry per line (batch_size=1)
    half = len(all_translations) // 2
    assert half > 0

    resume_dir = tmp_path / "resume"
    resume_dir.mkdir()
    build_txt(resume_dir / "book.txt", n=8)
    (resume_dir / ".book.temp.bin").write_text(
        "\n".join(all_translations[:half]), encoding="utf-8"
    )

    _, resume_out, _ = _run_txt(resume_dir, resume=True)

    assert resume_out == fresh_out
    # the first half must NOT have been dropped
    for s in sentences[:half]:
        assert s in resume_out
        assert "ZH:" + s in resume_out


# ---------------------------------------------------------------------------
# SRT
# ---------------------------------------------------------------------------

SRT_TIME_RE = re.compile(r"^\d{2}:\d{2}:\d{2},\d{3} --> \d{2}:\d{2}:\d{2},\d{3}$")
# a whole SRT file: blocks of (number / time / text...) separated by blank lines
SRT_BLOCK_RE = re.compile(
    r"^\d+\n\d{2}:\d{2}:\d{2},\d{3} --> \d{2}:\d{2}:\d{2},\d{3}\n[^\n]+(?:\n[^\n]+)*$"
)


def _run_srt(directory, *, single_translate=False, translation_first=False):
    src = directory / "book.srt"
    sentences = build_srt(src, n=6)
    loader = SRTBookLoader(
        str(src),
        FakeModel,
        "key",
        False,
        "simplified chinese",
        single_translate=single_translate,
        translation_first=translation_first,
    )
    loader.make_bilingual_book()
    out = (directory / "book_bilingual.srt").read_text(encoding="utf-8")
    return sentences, out, loader


def _assert_valid_srt(out, loader, expected_blocks):
    blocks = loader._parse_srt(out)
    assert len(blocks) == expected_blocks
    # sequence numbers increment from 1
    assert [int(b["number"]) for b in blocks] == list(range(1, expected_blocks + 1))
    for b in blocks:
        assert SRT_TIME_RE.match(b["time"]), f"bad time line: {b['time']!r}"
        assert b["text"].strip()
    # whole-file grammar check
    for block in out.strip().split("\n\n"):
        assert SRT_BLOCK_RE.match(block), f"invalid SRT block:\n{block}"
    return blocks


def test_srt_original_first(tmp_path):
    sentences, out, loader = _run_srt(tmp_path)
    blocks = _assert_valid_srt(out, loader, len(sentences))
    for i, b in enumerate(blocks):
        assert b["text"].splitlines() == [sentences[i], "ZH:" + sentences[i]]


def test_srt_translation_first(tmp_path):
    sentences, out, loader = _run_srt(tmp_path, translation_first=True)
    blocks = _assert_valid_srt(out, loader, len(sentences))
    for i, b in enumerate(blocks):
        assert b["text"].splitlines() == ["ZH:" + sentences[i], sentences[i]]


def test_srt_single_translate(tmp_path):
    sentences, out, loader = _run_srt(tmp_path, single_translate=True)
    blocks = _assert_valid_srt(out, loader, len(sentences))
    for i, b in enumerate(blocks):
        assert b["text"].splitlines() == ["ZH:" + sentences[i]]


# ---------------------------------------------------------------------------
# EPUB
# ---------------------------------------------------------------------------


def _read_chapter_paragraphs(epub_path, file_name="c1.xhtml"):
    from bs4 import BeautifulSoup
    from ebooklib import ITEM_DOCUMENT, epub

    book = epub.read_epub(str(epub_path))
    item = next(
        i for i in book.get_items_of_type(ITEM_DOCUMENT) if i.file_name == file_name
    )
    soup = BeautifulSoup(item.content, "html.parser")
    return [p.get_text() for p in soup.find_all("p")]


def _run_epub(directory, *, single_translate=False, translation_first=False):
    src = directory / "book.epub"
    sentences = build_epub(src, n=12)
    loader = EPUBBookLoader(
        str(src),
        FakeModel,
        "key",
        False,
        "simplified chinese",
        single_translate=single_translate,
        translation_first=translation_first,
    )
    loader.make_bilingual_book()
    paras = _read_chapter_paragraphs(directory / "book_bilingual.epub")
    return sentences, paras


def test_epub_original_first(tmp_path):
    sentences, paras = _run_epub(tmp_path)
    assert len(paras) == 2 * len(sentences)
    for i, s in enumerate(sentences):
        assert paras[2 * i] == s  # original first
        assert paras[2 * i + 1] == "ZH:" + s  # translation after


def test_epub_translation_first(tmp_path):
    sentences, paras = _run_epub(tmp_path, translation_first=True)
    assert len(paras) == 2 * len(sentences)
    for i, s in enumerate(sentences):
        assert paras[2 * i] == "ZH:" + s  # translation before
        assert paras[2 * i + 1] == s  # original after


def test_epub_single_translate(tmp_path):
    sentences, paras = _run_epub(tmp_path, single_translate=True)
    # no originals remain, only translations
    assert len(paras) == len(sentences)
    assert all(p.startswith("ZH:") for p in paras)
    assert [p[3:] for p in paras] == sentences


def test_epub_splits_long_plain_paragraph_into_aligned_pairs(tmp_path):
    from ebooklib import epub

    src = tmp_path / "long.epub"
    sentences = [
        "The first sentence establishes the scene.",
        "The second sentence introduces a character.",
        "The third sentence closes the paragraph.",
    ]
    book = epub.EpubBook()
    book.set_identifier("long-paragraph")
    book.set_title("Long Paragraph")
    book.set_language("en")
    chapter = epub.EpubHtml(title="Chapter", file_name="c1.xhtml", lang="en")
    chapter.content = f"<html><body><p>{' '.join(sentences)}</p></body></html>"
    book.add_item(chapter)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", chapter]
    book.toc = [chapter]
    epub.write_epub(src, book, {})

    loader = EPUBBookLoader(
        str(src), FakeModel, "key", False, "simplified chinese",
        max_segment_chars=55,
    )
    loader.make_bilingual_book()
    paragraphs = _read_chapter_paragraphs(tmp_path / "long_bilingual.epub")
    assert paragraphs == [value for sentence in sentences for value in (sentence, "ZH:" + sentence)]
