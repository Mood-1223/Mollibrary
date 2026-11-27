"""Shared tiny book fixtures for the offline order / glossary tests.

The builders write small public-domain-style samples that repeatedly mention a
handful of proper nouns (Alice / the Queen / Wonderland / the White Rabbit) so
the bilingual-order assertions and glossary matching have something to bite on.

These same builders are used to (re)generate the persistent samples kept under
``test_books/`` (run this module as a script, see ``__main__``).
"""

from pathlib import Path

PROPER_NOUNS = ["Alice", "the Queen", "Wonderland", "the White Rabbit"]

_TEMPLATES = [
    "{name} walked through the garden.",
    "Then {name} spoke very quietly.",
    "{name} was not afraid at all.",
    "Soon {name} disappeared again.",
]


def make_sentences(n):
    """Return ``n`` English sentences cycling through the recurring names."""
    out = []
    for i in range(n):
        name = PROPER_NOUNS[i % len(PROPER_NOUNS)]
        out.append(_TEMPLATES[i % len(_TEMPLATES)].format(name=name))
    return out


def build_txt(path, n=40):
    """Write an ``n``-line txt book; return the list of sentences."""
    path = Path(path)
    sentences = make_sentences(n)
    path.write_text("\n".join(sentences) + "\n", encoding="utf-8")
    return sentences


def build_srt(path, n=6):
    """Write an ``n``-block standard SRT file; return the cue sentences."""
    path = Path(path)
    sentences = make_sentences(n)
    blocks = []
    for i, sentence in enumerate(sentences, start=1):
        start = i
        end = i + 2
        timestamp = f"00:00:{start:02d},000 --> 00:00:{end:02d},000"
        blocks.append(f"{i}\n{timestamp}\n{sentence}")
    path.write_text("\n\n".join(blocks) + "\n", encoding="utf-8")
    return sentences


def build_epub(path, n=40):
    """Write a one-chapter epub with ``n`` <p> paragraphs; return the sentences."""
    from ebooklib import epub

    path = Path(path)
    sentences = make_sentences(n)
    book = epub.EpubBook()
    book.set_identifier("mollibrary-test-small")
    book.set_title("Test Small")
    book.set_language("en")

    body = "".join(f"<p>{sentence}</p>" for sentence in sentences)
    chapter = epub.EpubHtml(title="Chapter 1", file_name="c1.xhtml", lang="en")
    chapter.content = f"<html><body>{body}</body></html>"
    book.add_item(chapter)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", chapter]
    book.toc = [chapter]
    epub.write_epub(str(path), book, {})
    return sentences


def build_all(dirpath):
    """Create the three persistent ``test_small.*`` samples in ``dirpath``."""
    dirpath = Path(dirpath)
    dirpath.mkdir(parents=True, exist_ok=True)
    build_epub(dirpath / "test_small.epub")
    build_txt(dirpath / "test_small.txt")
    build_srt(dirpath / "test_small.srt")
    return dirpath


if __name__ == "__main__":
    target = Path(__file__).resolve().parent.parent / "test_books"
    build_all(target)
    print(f"fixtures written to {target}")
