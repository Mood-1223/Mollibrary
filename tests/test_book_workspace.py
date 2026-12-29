"""Tests for object-oriented per-book workspace folders and library organization."""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import pytest
from ebooklib import epub
from fastapi import FastAPI
from fastapi.testclient import TestClient

from webui import book_workspace, server


def _make_epub(path: Path, title: str = "ノルウェーの森") -> None:
    book = epub.EpubBook()
    book.set_identifier("mollibrary-workspace-test")
    book.set_title(title)
    book.set_language("ja")
    ch = epub.EpubHtml(title="第一章", file_name="c1.xhtml", lang="ja")
    ch.content = (
        '<html xmlns="http://www.w3.org/1999/xhtml"><body>'
        '<div class="bilingual-source"><p>僕は森を歩いた。</p></div>'
        '<div class="bilingual-translation"><p>我走在森林里。</p></div>'
        "</body></html>"
    )
    book.add_item(ch)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", ch]
    epub.write_epub(str(path), book, {})


@pytest.fixture
def workspace_app(tmp_path, monkeypatch):
    cfg = tmp_path / "config.json"
    cfg.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(server, "CONFIG_PATH", cfg)
    books = tmp_path / "books"
    books.mkdir()
    monkeypatch.setattr(server, "BOOKS_DIR", books)
    runs = tmp_path / "runs"
    runs.mkdir()
    monkeypatch.setattr(server, "RUNS_DIR", runs)
    monkeypatch.setattr(server, "_COVER_CACHE_DIR", tmp_path / "covers")
    monkeypatch.setattr(server, "TASK", server.TaskManager())
    isolated_log = logging.Logger("webui.isolated.workspace", level=logging.INFO)
    isolated_log.addHandler(logging.NullHandler())
    isolated_log.propagate = False
    monkeypatch.setattr(server, "LOG", isolated_log)

    app = FastAPI()
    for method, route, handler in [
        ("GET", "books", server.list_books),
        ("POST", "books/organize", server.organize_books),
        ("POST", "books/trash", server.delete_book),
        ("GET", "books/trash", server.list_trash),
        ("POST", "books/trash/{key}/restore", server.restore_book),
        ("GET", "outputs", server.outputs),
        ("GET", "cache", server.cache_inventory),
        ("GET", "download", server.download),
    ]:
        app.add_api_route("/api/" + route, handler, methods=[method])
    with TestClient(app) as client:
        yield books, client


def test_clean_folder_name_strips_download_noise_and_caps_length():
    assert book_workspace.clean_folder_name(
        "ノルウェイの森 (村上 春樹) (z-library.sk, 1lib.sk, z-lib.sk)"
    ) == "ノルウェイの森 (村上 春樹)"
    long_stem = (
        "Decline and Fall of the Roman Empire The Modern Library Collection "
        "(Complete and Unabridged) (Edward Gibbon) (z-library.sk, 1lib.sk, z-lib.sk)"
    )
    cleaned = book_workspace.clean_folder_name(long_stem)
    assert len(cleaned) <= 40
    assert cleaned.startswith("Decline and Fall")
    assert "(" not in cleaned or ")" in cleaned
    # Windows reserved names fall back safely.
    assert book_workspace.clean_folder_name("CON").startswith("book-")


def test_organize_groups_loose_books_outputs_sidecars_and_orphans(workspace_app):
    books, client = workspace_app
    stem = "ノルウェイの森 (村上 春樹) (z-library.sk, 1lib.sk, z-lib.sk)"
    _make_epub(books / f"{stem}.epub")
    _make_epub(books / f"{stem}_bilingual.epub")
    _make_epub(books / f"{stem}_bilingual_ja-short.epub")
    (books / f"{stem}_bilingual_ja-short.azw3").write_bytes(b"azw3")
    (books / f".{stem}.temp.bin").write_bytes(b"bin")
    (books / f".{stem}.temp.bin.bak").write_bytes(b"bak")
    # Orphan outputs with no source file.
    (books / "haunted_bilingual.epub").write_bytes(b"orphan-epub")
    (books / "haunted_bilingual.azw3").write_bytes(b"orphan-azw3")

    assert book_workspace.count_loose_files(books) == 6

    res = client.post("/api/books/organize").json()
    assert res["ok"] is True
    assert res["moved_books"] == 2
    assert res["moved_files"] == 8
    assert res["loose_remaining"] == 0
    assert not [p for p in books.iterdir() if p.is_file()]

    folder = books / "ノルウェイの森 (村上 春樹)"
    assert (folder / f"{stem}.epub").is_file()
    assert (folder / f"{stem}_bilingual_ja-short.azw3").is_file()
    assert (folder / f".{stem}.temp.bin").is_file()
    assert (books / "haunted" / "haunted_bilingual.azw3").is_file()

    # Listing, outputs, cache, and downloads all keep working seamlessly by basename.
    book_rows = client.get("/api/books").json()
    assert len(book_rows) == 1
    assert book_rows[0]["name"] == f"{stem}.epub"
    assert book_rows[0]["folder"] == "ノルウェイの森 (村上 春樹)"
    assert book_rows[0]["has_bilingual"] is True

    out_rows = {r["name"]: r for r in client.get("/api/outputs").json()}
    assert out_rows[f"{stem}_bilingual_ja-short.azw3"]["folder"] == "ノルウェイの森 (村上 春樹)"
    assert out_rows["haunted_bilingual.azw3"]["folder"] == "haunted"
    assert client.get("/api/download", params={"name": f"{stem}_bilingual_ja-short.azw3"}).content == b"azw3"

    # Trash removes the empty book folder; restore brings everything back into the same folder.
    trash_id = client.post("/api/books/trash", params={"name": f"{stem}.epub"}).json()["trash_id"]
    assert not folder.exists()
    assert client.post(f"/api/books/trash/{trash_id}/restore").is_success
    assert (folder / f"{stem}.epub").is_file()
    assert (folder / f"{stem}_bilingual_ja-short.azw3").is_file()
    # delete_book normalizes legacy .<stem>.temp.bin into .<full-name>.progress.bin before trashing.
    assert (folder / f".{stem}.epub.progress.bin").read_bytes() == b"bin"
