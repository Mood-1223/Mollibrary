from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from pathlib import Path
from types import SimpleNamespace

from ebooklib import ITEM_DOCUMENT, epub
from lxml import etree

from book_maker import layout_export
from book_maker.epub_validator import validate_epub
from webui import server


def layout_settings(**changes):
    settings = {
        "source": {
            "fontFamily": "serif", "fontSize": 18, "fontWeight": "normal",
            "inkGray": 30, "lineHeight": 1.7, "paragraphGap": 8,
            "alignment": "left", "indent": False,
        },
        "translation": {
            "fontFamily": "sans", "fontSize": 20, "fontWeight": "bold",
            "inkGray": 65, "lineHeight": 1.8, "paragraphGap": 10,
            "alignment": "justify", "indent": True,
        },
        "pageMargin": 40,
        "readingOrder": "translation-first",
    }
    settings.update(changes)
    return settings


def build_bilingual_epub(path: Path, body: str | None = None) -> None:
    book = epub.EpubBook()
    book.set_identifier("mollibrary-layout-test")
    book.set_title("Layout test")
    book.set_language("en")

    chapter = epub.EpubHtml(title="Chapter 1", file_name="c1.xhtml", lang="en")
    chapter.content = body or (
        '<html xmlns="http://www.w3.org/1999/xhtml" '
        'xmlns:epub="http://www.idpf.org/2007/ops"><head><title>Chapter</title>'
        '<link rel="stylesheet" type="text/css" href="style/bilingual.css" />'
        '</head><body>'
        '<div class="bilingual-source"><p id="src1">Source paragraph '
        '<a epub:type="noteref" href="#fn1" id="ref1">1</a></p></div>'
        '<div class="bilingual-translation"><p>译文段落。</p></div>'
        '<div class="bilingual-source"><p id="src2">Second source paragraph.</p></div>'
        '<div class="bilingual-translation"><p>第二段译文。</p></div>'
        '<p id="fn1" epub:type="footnote">Footnote body '
        '<a href="#ref1">back</a></p></body></html>'
    )
    book.add_item(chapter)
    book.add_item(epub.EpubItem(
        uid="bilingual-css", file_name="style/bilingual.css", media_type="text/css",
        content=b"body { color: #222; }\n.user-note { letter-spacing: 0.1em; }\n",
    ))
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", chapter]
    book.toc = [chapter]
    epub.write_epub(str(path), book, {})


def chapter_tree(path: Path):
    book = epub.read_epub(str(path))
    item = next(item for item in book.get_items_of_type(ITEM_DOCUMENT)
                if item.file_name == "c1.xhtml")
    return book, etree.fromstring(item.get_content())


def test_layout_export_preserves_source_and_links_and_applies_settings(tmp_path):
    source = tmp_path / "sample_bilingual.epub"
    build_bilingual_epub(source)
    original_hash = hashlib.sha256(source.read_bytes()).hexdigest()

    result = layout_export.export_layout_epub(source, tmp_path, layout_settings())
    output = tmp_path / result["name"]

    assert output.is_file() and output != source
    assert output.stem.startswith("sample_bilingual_layout_")
    assert result["bilingual_pairs"] == 2
    assert result["reordered_pairs"] == 2
    assert result["source_sha256"] == original_hash
    assert hashlib.sha256(source.read_bytes()).hexdigest() == original_hash
    report = validate_epub(output, source_epub_path=source)
    assert report.ok, report.summary()

    second = layout_export.export_layout_epub(
        output, tmp_path, layout_settings(readingOrder="source-first"))
    assert second["name"].startswith("sample_bilingual_layout_")
    assert second["name"].count("_layout_") == 1
    assert second["reordered_pairs"] == 2
    assert validate_epub(tmp_path / second["name"], source_epub_path=output).ok

    book, root = chapter_tree(output)
    body = next(node for node in root.iter() if etree.QName(node).localname == "body")
    classes = [node.get("class") for node in body]
    assert classes[:4] == ["bilingual-translation", "bilingual-source",
                           "bilingual-translation", "bilingual-source"]
    assert "fn1" in {node.get("id") for node in root.iter()}
    assert book.get_item_with_href("style/bilingual.css") is not None
    css = book.get_item_with_href("style/bilingual.css").get_content().decode("utf-8")
    assert ".user-note { letter-spacing: 0.1em; }" in css
    assert "font-size: 20px" in css and "rgb(65, 65, 65)" in css
    assert "display: none" not in css


def test_layout_export_rejects_unknown_pairs_without_publishing(tmp_path):
    source = tmp_path / "sample_bilingual.epub"
    build_bilingual_epub(source, (
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>x</title></head><body>'
        '<div class="bilingual-source">Source</div><aside>Unknown node</aside>'
        '<div class="bilingual-translation">译文</div></body></html>'
    ))
    before = source.read_bytes()

    try:
        layout_export.export_layout_epub(source, tmp_path, layout_settings())
    except layout_export.LayoutExportError as exc:
        assert exc.cause == "unknown_layout"
    else:
        raise AssertionError("unpaired layout must be rejected")

    assert source.read_bytes() == before
    assert not list(tmp_path.glob("*_layout_*.epub"))


def test_layout_export_validation_failure_never_publishes(tmp_path, monkeypatch):
    source = tmp_path / "sample_bilingual.epub"
    build_bilingual_epub(source)
    real_validate = layout_export.validate_epub

    def fail_output_validation(path, **kwargs):
        if kwargs.get("source_epub_path") is not None:
            return SimpleNamespace(
                ok=False,
                issues=[SimpleNamespace(code="CHECK", severity="error",
                                        file_name="c1.xhtml", message="forced failure")],
            )
        return real_validate(path, **kwargs)

    monkeypatch.setattr(layout_export, "validate_epub", fail_output_validation)
    try:
        layout_export.export_layout_epub(source, tmp_path, layout_settings())
    except layout_export.LayoutExportError as exc:
        assert exc.cause == "validation_failed"
        assert exc.issues[0]["code"] == "CHECK"
    else:
        raise AssertionError("invalid output must not be published")
    assert not list(tmp_path.glob("*_layout_*.epub"))


def test_layout_export_removes_output_if_source_changes_at_publish(tmp_path, monkeypatch):
    source = tmp_path / "sample_bilingual.epub"
    build_bilingual_epub(source)
    real_sha256 = layout_export._sha256
    source_hash_checks = 0

    def change_on_final_check(path):
        nonlocal source_hash_checks
        if Path(path).resolve() == source.resolve():
            source_hash_checks += 1
            if source_hash_checks == 3:
                return "changed-during-publication"
        return real_sha256(path)

    monkeypatch.setattr(layout_export, "_sha256", change_on_final_check)
    try:
        layout_export.export_layout_epub(source, tmp_path, layout_settings())
    except layout_export.LayoutExportError as exc:
        assert exc.cause == "source_changed"
    else:
        raise AssertionError("source changes during publication must abort export")

    assert source_hash_checks == 3
    assert not list(tmp_path.glob("*_layout_*.epub"))


def test_layout_api_indexes_new_output_as_noncanonical(tmp_path, monkeypatch):
    books = tmp_path / "books"
    books.mkdir()
    source = books / "sample_bilingual.epub"
    build_bilingual_epub(source)
    (books / "sample.epub").write_bytes(b"source")
    runs = tmp_path / "runs"
    runs.mkdir()
    isolated_log = logging.Logger("layout-test", level=logging.INFO)
    isolated_log.addHandler(logging.NullHandler())
    isolated_log.propagate = False
    monkeypatch.setattr(server, "BOOKS_DIR", books)
    monkeypatch.setattr(server, "RUNS_DIR", runs)
    monkeypatch.setattr(server, "LOG", isolated_log)
    seen = {}

    def fake_export(source_path, books_dir, settings):
        seen["source"] = Path(source_path).name
        seen["settings"] = settings
        name = "sample_bilingual_layout_a1b2c3d4e5f6.epub"
        (Path(books_dir) / name).write_bytes(b"validated layout")
        return {"name": name, "size": 16, "source_sha256": "source-hash",
                "validation": {"ok": True}, "bilingual_pairs": 1,
                "reordered_pairs": 1}

    monkeypatch.setattr(server, "export_layout_epub", fake_export)
    actual_get_running_loop = asyncio.get_running_loop

    class InlineLoop:
        def run_in_executor(self, _executor, function):
            future = actual_get_running_loop().create_future()
            try:
                future.set_result(function())
            except Exception as exc:  # mirror executor future error delivery
                future.set_exception(exc)
            return future

    monkeypatch.setattr(server.asyncio, "get_running_loop", lambda: InlineLoop())
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()

    response = asyncio.run(server.outputs_layout(server.LayoutExportPayload(
        name=source.name, settings=layout_settings())))
    result = json.loads(response.body)
    assert response.status_code == 200 and result["ok"] is True
    assert seen["source"] == source.name
    assert seen["settings"] == layout_settings()
    assert hashlib.sha256(source.read_bytes()).hexdigest() == source_hash

    rows = {row["name"]: row for row in asyncio.run(server.outputs())}
    layout_row = rows[result["name"]]
    assert layout_row["layout"] is True
    assert layout_row["canonical"] is False
    assert layout_row["book"] == "sample.epub"
    assert server._translation_output_path(result["name"]) == books / result["name"]


def test_layout_api_rejects_non_bilingual_source(tmp_path, monkeypatch):
    books = tmp_path / "books"
    books.mkdir()
    (books / "plain.epub").write_bytes(b"not used")
    monkeypatch.setattr(server, "BOOKS_DIR", books)

    response = asyncio.run(server.outputs_layout(server.LayoutExportPayload(
        name="plain.epub", settings=layout_settings())))
    result = json.loads(response.body)
    assert response.status_code == 400
    assert result["cause"] == "source_unavailable"


def test_layout_api_rejects_intermediate_bilingual_source(tmp_path, monkeypatch):
    books = tmp_path / "books"
    books.mkdir()
    (books / "plain_bilingual_temp.epub").write_bytes(b"not used")
    monkeypatch.setattr(server, "BOOKS_DIR", books)

    response = asyncio.run(server.outputs_layout(server.LayoutExportPayload(
        name="plain_bilingual_temp.epub", settings=layout_settings())))
    result = json.loads(response.body)
    assert response.status_code == 400
    assert result["cause"] == "source_unavailable"


def test_layout_settings_are_range_checked():
    for change in (
        {"source": {**layout_settings()["source"], "fontSize": 1000}},
        {"source": {**layout_settings()["source"], "fontFamily": []}},
        {"readingOrder": []},
    ):
        bad = layout_settings(**change)
        try:
            layout_export.normalize_layout_settings(bad)
        except layout_export.LayoutExportError as exc:
            assert exc.cause == "invalid_layout"
        else:
            raise AssertionError("unsafe setting must be rejected")
