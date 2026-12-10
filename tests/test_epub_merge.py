from pathlib import Path
from zipfile import ZIP_STORED, ZipFile

import pytest

from book_maker import epub_merge
from book_maker.bilingual_outputs import classify_bilingual_output
from book_maker.layout_export import export_layout_epub


def make_book(path: Path, chapters: tuple[str, str], lang: str = "en") -> None:
    container = """<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
        <rootfiles><rootfile full-path="OPS/book.opf" media-type="application/oebps-package+xml"/></rootfiles>
        </container>"""
    package = f"""<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">
      <metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Book</dc:title>
      <dc:identifier id="uid">urn:test:book</dc:identifier><dc:language>{lang}</dc:language>
      <meta property="dcterms:modified">2026-12-10T01:00:00Z</meta></metadata>
      <manifest><item id="nav" href="navigation.xhtml" properties="nav" media-type="application/xhtml+xml"/>
      <item id="one" href="text/one.xhtml" media-type="application/xhtml+xml"/>
      <item id="two" href="text/two.xhtml" media-type="application/xhtml+xml"/></manifest>
      <spine><itemref idref="one"/><itemref idref="two"/></spine></package>"""
    navigation = """<nav epub:type="toc" id="toc"><ol><li><a href="text/one.xhtml#title">Chapter 1</a></li>
      <li><a href="text/two.xhtml#title">Chapter 2</a></li></ol></nav>"""

    def xhtml(body):
        return (f'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" '
                f'xml:lang="{lang}"><head><title>Book</title></head><body>{body}</body></html>')

    with ZipFile(path, "w") as book:
        book.writestr("mimetype", "application/epub+zip", compress_type=ZIP_STORED)
        book.writestr("META-INF/container.xml", container)
        book.writestr("OPS/book.opf", package)
        book.writestr("OPS/navigation.xhtml", xhtml(navigation))
        for index, body in zip(("one", "two"), chapters):
            book.writestr(f"OPS/text/{index}.xhtml", xhtml(f'<h1 id="title">Chapter {index}</h1>{body}'))


ONE = "OPS/text/one.xhtml"
TWO = "OPS/text/two.xhtml"


@pytest.fixture
def books(tmp_path):
    source = tmp_path / "original.epub"
    translation = tmp_path / "translation.epub"
    make_book(source, (
        '<p id="orig">Sunrise<a epub:type="noteref" href="two.xhtml#note"><sup>1</sup></a></p>'
        '<p>Birds sang.</p><p>Nothing else changed.</p>',
        '<p id="note">The original footnote.</p>',
    ))
    make_book(translation, ("<p>日出了，鸟儿唱歌。</p><p>此外一切照旧。</p>", "<p>原书脚注。</p>"), "zh-CN")
    return source, translation


def test_grouped_export_preserves_original_package_and_works_in_layout_studio(books):
    source, translation = books
    before = source.read_bytes(), translation.read_bytes()
    result = epub_merge.export_merged(
        source, translation, epub_merge.revision(source), epub_merge.revision(translation),
        [(ONE, ONE, [epub_merge.Pair(1, 2, 1, 1)])],
    )
    assert (result["paired"], result["unpaired"]) == (2, 2)
    merged = source.with_name(result["name"])
    assert classify_bilingual_output(merged)["src_stem"] == source.stem
    assert (source.read_bytes(), translation.read_bytes()) == before
    with ZipFile(source) as a, ZipFile(merged) as b:
        assert b.infolist()[0].filename == "mimetype"
        assert b.infolist()[0].compress_type == ZIP_STORED
        for path in (TWO, "OPS/book.opf", "OPS/navigation.xhtml"):
            assert a.read(path) == b.read(path)
        chapter = b.read(ONE).decode()
        assert 'href="two.xhtml#note"' in chapter
        assert 'id="orig"' in chapter
        assert "日出了，鸟儿唱歌。" in chapter
        assert "此外一切照旧。" not in chapter
    assert result["unpaired_chapters"] == [
        {"chapter": ONE, "title": "Chapter one", "ranges": [[3, 3]]},
        {"chapter": TWO, "title": "Chapter two", "ranges": [[1, 1]]},
    ]
    side = {"fontFamily": "serif", "fontSize": 18, "fontWeight": "normal",
            "inkGray": 30, "lineHeight": 1.7, "paragraphGap": 8, "alignment": "left", "indent": False}
    settings = {"source": side, "translation": side, "readingOrder": "translation-first", "pageMargin": 32}
    assert export_layout_epub(merged, source.parent, settings)["bilingual_pairs"] == 1


def test_bilingual_anchors_are_reused_without_matching_translation_text(books):
    source, _ = books
    translation = source.with_name("existing_bilingual.epub")
    make_book(translation, (
        '<div class="bilingual-translation"><p>鸟儿唱歌。</p></div>'
        '<div class="bilingual-source"><p>Birds sang.</p></div>',
        '<p>Extra.</p>',
    ), "zh-CN")
    s, t, data = epub_merge.preview(source, translation, ONE, ONE, 0, 0)
    assert data["pairs"] == [epub_merge.Pair(2, 2, 1, 1)]
    assert data["translation"][0]["text"] == "鸟儿唱歌。"
    assert epub_merge.model_pairs("[[1,2,1,1]]", s, t, data["source"], data["translation"]) == (
        [epub_merge.Pair(1, 2, 1, 1)], 0,
    )
    assert epub_merge.model_pairs("[[1,2,1,1],[2,3,1,1]]", s, t, data["source"], data["translation"]) == ([], 2)
    with pytest.raises(epub_merge.MergeError, match="changed"):
        epub_merge.export_merged(source, translation, "stale", epub_merge.revision(translation), [])


def test_merge_http_workflow_with_existing_translation(books, monkeypatch):
    from fastapi.testclient import TestClient
    from webui import server

    source, translation = books
    monkeypatch.setattr(server, "BOOKS_DIR", source.parent)
    monkeypatch.setattr(server, "_ask_local_alignment", lambda _: "[[1,2,1,1],[3,3,2,2]]")
    client = TestClient(server.app)
    a = client.get("/api/books/merge/chapters", params={"name": source.name}).json()
    b = client.get("/api/books/merge/chapters", params={"name": translation.name, "translated": True}).json()
    inputs = {"source": source.name, "translation": translation.name,
              "source_revision": a["revision"], "translation_revision": b["revision"]}
    selection = {"source_chapter": ONE, "translation_chapter": ONE}
    preview = client.post("/api/books/merge/preview", json={**inputs, **selection, "use_local_model": True})
    assert preview.status_code == 200
    assert preview.json()["method"] == "local_model"
    result = client.post("/api/books/merge/export", json={
        **inputs, "chapters": [{**selection, "pairs": preview.json()["pairs"]}],
    })
    assert result.status_code == 200
    assert result.json()["paired"] == 3
    assert {row["name"] for row in client.get("/api/outputs").json()} == {result.json()["name"]}
    download = client.get("/api/download", params={"name": result.json()["name"]})
    assert download.content.startswith(b"PK")


def test_reference_export_reuses_verse_and_only_infers_selected_blocks(tmp_path, monkeypatch):
    from book_maker import reference_merge
    from book_maker.reference_translate import TranslationRun

    source = tmp_path / "source.epub"
    translation = tmp_path / "reference.epub"
    make_book(source, ("<p>Keep this.</p><blockquote>Dear friend,<br/>Please write.</blockquote>"
                       "<p>They lived in London.</p><p>A new sentence.</p>", "<p>Leave this alone.</p>"))
    make_book(translation, ("<p>保留。</p><blockquote>朋友：<br/>务必写信。</blockquote>"
                            "<p>他们住在巴黎。</p>", "<p>附录。</p>"), "zh-CN")
    sent = []

    def respond(base, model, language, units, callback):
        sent.extend(units)
        return TranslationRun({units[0].key: "他们住在伦敦。", units[1].key: "一个新句子。"}, 2.5, 1)

    monkeypatch.setattr(reference_merge, "translate_units", respond)
    decision = reference_merge.Decision
    chapter = reference_merge.ChapterDecisions(ONE, ONE, [
        decision(1, 1, 1, 1, "reuse"),
        decision(2, 2, 2, 2, "reuse"),
        decision(3, 3, 3, 3, "reference"),
        decision(4, 4, None, None, "translate"),
    ])
    result = reference_merge.assisted_export(
        source, translation, epub_merge.revision(source), epub_merge.revision(translation),
        [chapter], "zh-hans", "简体中文", {"api_base": "", "model_name": ""}, lambda *args: None,
    )
    assert (result["reused"], result["referenced"], result["translated"]) == (2, 1, 1)
    assert (result["model_seconds"], result["model_units"]) == (2.5, 2)
    assert [(u.original, u.reference) for u in sent] == [
        ("They lived in London.", "他们住在巴黎。"), ("A new sentence.", ""),
    ]
    with ZipFile(tmp_path / result["name"]) as book:
        text = book.read(ONE).decode()
        assert "朋友：<br/>务必写信。" in text
        assert "他们住在伦敦。" in text
        assert "他们住在巴黎。" not in text
        assert b"bilingual-translation" not in book.read(TWO)


def test_monotonic_alignment_allows_reference_insertions():
    pytest.importorskip("numpy")
    from book_maker.reference_align import _optimal

    allowed = {(0, 1): (1, 1, 1.0), (1, 2): (1, 2, 1.0), (2, 4): (1, 1, 1.0)}
    assert _optimal(3, 5, lambda i, j: [allowed[i, j]] if (i, j) in allowed else []) == [
        (0, 1, 1, 1), (1, 2, 1, 2), (2, 4, 1, 1),
    ]


def test_referenced_translation_requests_are_sent_one_at_a_time():
    import httpx
    import json
    from book_maker import reference_translate

    one = reference_translate.TranslationUnit("one", "She went to London.", "她去了那里。")
    two = reference_translate.TranslationUnit("two", "She came back.", "她回来了。")
    assert list(reference_translate._batches([one, two], 4)) == [[one], [two]]

    def complete(request):
        payload = json.loads(request.content)
        assert "response_format" not in payload
        assert "London" in payload["messages"][0]["content"]
        assert "她去了那里。" in payload["messages"][0]["content"]
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": "她去了伦敦。"}}]})

    with httpx.Client(transport=httpx.MockTransport(complete)) as client:
        assert reference_translate._request(client, "http://127.0.0.1:8724/v1", "test", "中文", [one]) == {
            "one": "她去了伦敦。",
        }
