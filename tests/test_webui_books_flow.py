"""书库真实书籍链路的验收测试（Library UI 依赖的 /api/books* 路由）。

纪律（与 test_webui_server_endpoints.py 相同）：
* 不用 TestClient 起整个 webui app（会拉起 scheduler、依赖 dist）；只挂载书库路由；
* 只用 tmp_path + 合成 EPUB 夹具，绝不触碰真实书库/配置/日志；
* BOOKS_DIR / _COVER_CACHE_DIR / CONFIG_PATH / LOG 全部 monkeypatch 到 tmp。

链路：upload → list → toc → cover（轻量 ASGI app 挂载生产路由处理函数）。
"""

from __future__ import annotations

import asyncio
import io
import logging
import os
import struct
import zlib
from zipfile import ZIP_STORED, ZipFile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from webui import server

_PROXY_ENV_VARS = (
    "ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy",
    "HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy",
)


@pytest.fixture(autouse=True)
def isolated_server_env(tmp_path, monkeypatch):
    cfg = tmp_path / "config.json"
    cfg.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(server, "CONFIG_PATH", cfg)
    books = tmp_path / "books"
    books.mkdir()
    monkeypatch.setattr(server, "BOOKS_DIR", books)
    monkeypatch.setattr(server, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setattr(server, "_COVER_CACHE_DIR", tmp_path / "covers")
    for name in _PROXY_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    isolated_log = logging.Logger("webui.isolated.booksflow", level=logging.INFO)
    isolated_log.addHandler(logging.NullHandler())
    isolated_log.propagate = False
    monkeypatch.setattr(server, "LOG", isolated_log)
    return books


@pytest.fixture
def books_api(isolated_server_env):
    """只挂载书库生产路由；不启动主 app 的 scheduler / lifespan。"""
    app = FastAPI()
    app.add_api_route("/api/books/upload", server.upload_book, methods=["POST"])
    app.add_api_route("/api/books", server.list_books, methods=["GET"])
    app.add_api_route("/api/books", server.delete_book, methods=["DELETE"])
    app.add_api_route("/api/books/terms", server.put_book_terms, methods=["PUT"])
    app.add_api_route("/api/books/terms", server.get_book_terms, methods=["GET"])
    app.add_api_route("/api/cache", server.clear_cache, methods=["DELETE"])
    app.add_api_route("/api/books/toc", server.book_toc, methods=["GET"])
    app.add_api_route("/api/books/cover", server.book_cover, methods=["GET"])
    app.add_api_route("/api/download", server.download, methods=["GET"])
    with TestClient(app) as client:
        yield isolated_server_env, client


# ---------------- 合成夹具：1x1 PNG + 最小 EPUB3 ----------------

def _png_bytes(rgb: tuple[int, int, int] = (0, 255, 0)) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00" + bytes(rgb))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def make_library_epub(path, *, title: str = "Fixture Book",
                      author: str = "Fixture Author", with_cover: bool = True,
                      cover_rgb: tuple[int, int, int] = (0, 255, 0)) -> bytes:
    cover_item = ('<item id="cover-img" href="images/cover.png" media-type="image/png"'
                  ' properties="cover-image"/>') if with_cover else ""
    opf = f'''<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="book-id">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="book-id">urn:uuid:phase2-fixture</dc:identifier>
    <dc:title>{title}</dc:title>
    <dc:creator>{author}</dc:creator>
    <dc:language>en</dc:language>
  </metadata>
  <manifest>
    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
    <item id="ch1" href="chapter1.xhtml" media-type="application/xhtml+xml"/>{cover_item}
  </manifest>
  <spine><itemref idref="nav"/><itemref idref="ch1"/></spine>
</package>'''
    nav = '''<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">
<head><title>Contents</title></head>
<body><nav epub:type="toc"><ol><li><a href="chapter1.xhtml">Chapter One</a></li></ol></nav></body>
</html>'''
    chapter = '''<html xmlns="http://www.w3.org/1999/xhtml">
<head><title>Chapter One</title></head>
<body><h1>Chapter One</h1><p>First paragraph.</p><p>Second paragraph.</p></body>
</html>'''
    with ZipFile(path, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip", compress_type=ZIP_STORED)
        archive.writestr("META-INF/container.xml", '''<?xml version="1.0" encoding="UTF-8"?>
<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">
  <rootfiles><rootfile full-path="OPS/package.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>''')
        archive.writestr("OPS/package.opf", opf)
        archive.writestr("OPS/nav.xhtml", nav)
        archive.writestr("OPS/chapter1.xhtml", chapter)
        if with_cover:
            archive.writestr("OPS/images/cover.png", _png_bytes(cover_rgb))


def upload_fixture_epub(client, books, name: str = "phase2_fixture.epub", **kw) -> tuple[bytes, dict]:
    source = books.parent / f"src-{name}"
    make_library_epub(source, **kw)
    payload = source.read_bytes()
    response = client.post(
        "/api/books/upload",
        files={"file": (name, io.BytesIO(payload), "application/epub+zip")},
    )
    assert response.status_code == 200, response.text
    return payload, response.json()


# ---------------- 验收用例 ----------------

def test_upload_then_list_shows_synthetic_book(books_api, tmp_path):
    books, client = books_api
    payload, row = upload_fixture_epub(client, books)

    stored = books / "phase2_fixture" / "phase2_fixture.epub"
    assert stored.read_bytes() == payload
    assert row["name"] == "phase2_fixture.epub"
    assert row["folder"] == "phase2_fixture"
    assert row["type"] == "epub"
    assert row["size"] == len(payload)
    assert row["has_bilingual"] is False and row["has_temp"] is False and row["has_preview"] is False
    assert row["bin_done"] is None and row["terms_count"] is None

    response = client.get("/api/books")
    assert response.status_code == 200
    rows = response.json()
    assert [r["name"] for r in rows] == ["phase2_fixture.epub"]


def test_duplicate_upload_returns_409_preserves_bytes_and_leaves_no_temp(books_api, tmp_path):
    books, client = books_api
    original_payload, _ = upload_fixture_epub(client, books)
    before = sorted(p.name for p in books.iterdir())

    other = books.parent / "src-other.epub"
    make_library_epub(other, title="Different Book")
    response = client.post(
        "/api/books/upload",
        files={"file": ("phase2_fixture.epub", io.BytesIO(other.read_bytes()), "application/epub+zip")},
    )

    assert response.status_code == 409
    assert (books / "phase2_fixture" / "phase2_fixture.epub").read_bytes() == original_payload
    assert sorted(p.name for p in books.iterdir()) == before


def test_concurrent_duplicate_upload_does_not_replace_winner(books_api, tmp_path, monkeypatch):
    books, client = books_api
    destination = books / "race" / "race.epub"
    winner = b"file created by the concurrent request"

    def concurrent_link(source, target):
        destination.write_bytes(winner)
        raise FileExistsError(str(target))

    monkeypatch.setattr(server.os, "link", concurrent_link)
    incoming = tmp_path / "different.epub"
    make_library_epub(incoming, title="Concurrent Upload")
    response = client.post(
        "/api/books/upload",
        files={"file": ("race.epub", io.BytesIO(incoming.read_bytes()), "application/epub+zip")},
    )

    assert response.status_code == 409
    assert destination.read_bytes() == winner
    assert sorted(p.name for p in destination.parent.iterdir()) == ["race.epub"]


def test_toc_reports_metadata_toc_tree_and_chapter_paragraphs(books_api):
    books, client = books_api
    upload_fixture_epub(client, books)

    response = client.get("/api/books/toc", params={"name": "phase2_fixture.epub"})
    assert response.status_code == 200
    info = response.json()

    assert info["title"] == "Fixture Book"
    assert info["author"] == "Fixture Author"
    assert info["language"] == "en"
    assert info["toc"] == [{"title": "Chapter One", "href": "chapter1.xhtml", "children": []}]
    chapters = {c["file_name"]: c for c in info["chapters"]}
    assert chapters["chapter1.xhtml"]["title"] == "Chapter One"
    assert chapters["chapter1.xhtml"]["paragraphs"] == 2
    assert info["paragraphs"] >= 2


def test_cover_serves_png_bytes_and_caches_inside_tmp(books_api, tmp_path):
    books, client = books_api
    upload_fixture_epub(client, books)
    expected = _png_bytes()

    first = client.get("/api/books/cover", params={"name": "phase2_fixture.epub"})
    assert first.status_code == 200
    assert first.content == expected
    assert first.headers["content-type"] == "image/png"
    assert "private, max-age=3600" in first.headers["cache-control"]

    cache_dir = server._COVER_CACHE_DIR
    assert cache_dir.is_relative_to(tmp_path)
    cached = list(cache_dir.glob("*.png"))
    assert len(cached) == 1 and cached[0].read_bytes() == expected

    second = client.get("/api/books/cover", params={"name": "phase2_fixture.epub"})
    assert second.status_code == 200
    assert second.content == expected and second.headers["content-type"] == "image/png"


def test_cover_cache_invalidates_same_size_book_changed_within_one_second(books_api, tmp_path):
    books, client = books_api
    upload_fixture_epub(client, books)
    source = books / "phase2_fixture" / "phase2_fixture.epub"
    first = client.get("/api/books/cover", params={"name": source.name})
    assert first.content == _png_bytes()

    replacement = tmp_path / "replacement.epub"
    make_library_epub(replacement, cover_rgb=(255, 0, 0))
    replacement_bytes = replacement.read_bytes()
    before = source.stat()
    assert len(replacement_bytes) == before.st_size
    source.write_bytes(replacement_bytes)

    second_in_ns = 900_000_000 if before.st_mtime_ns % 1_000_000_000 < 900_000_000 else 100_000_000
    changed_mtime_ns = (before.st_mtime_ns // 1_000_000_000) * 1_000_000_000 + second_in_ns
    assert changed_mtime_ns != before.st_mtime_ns
    os.utime(source, ns=(before.st_atime_ns, changed_mtime_ns))

    refreshed = client.get("/api/books/cover", params={"name": source.name})
    assert refreshed.status_code == 200
    assert refreshed.content == _png_bytes((255, 0, 0))
    assert refreshed.content != first.content
    assert len(list(server._COVER_CACHE_DIR.glob("*.png"))) == 1


def test_missing_book_toc_and_cover_return_404(books_api):
    _, client = books_api
    toc = client.get("/api/books/toc", params={"name": "absent.epub"})
    cover = client.get("/api/books/cover", params={"name": "absent.epub"})
    assert toc.status_code == 404
    assert cover.status_code == 404


def test_download_blocks_path_traversal_outside_books(books_api, tmp_path):
    books, client = books_api
    sentinel = b"SENTINEL-OUTSIDE-LIBRARY-EPUB"
    outside = tmp_path / "outside.epub"
    outside.write_bytes(sentinel)
    assert not outside.is_relative_to(books)

    response = client.get("/api/download", params={"name": "../../outside.epub"})

    assert response.status_code == 404
    assert sentinel not in response.content


def test_download_rejects_symlink_escape_outside_books(books_api, tmp_path):
    books, client = books_api
    sentinel = b"SENTINEL-OUTSIDE-LIBRARY-EPUB"
    outside = tmp_path / "outside.epub"
    outside.write_bytes(sentinel)

    escape = books / "escape.epub"
    try:
        escape.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("platform does not support symlinks")

    response = client.get("/api/download", params={"name": "escape.epub"})

    assert response.status_code == 400
    assert sentinel not in response.content


def test_same_stem_books_keep_independent_state(books_api):
    books, client = books_api
    upload_fixture_epub(client, books, name="A.epub")
    folder = books / "A"
    for ext in ("txt", "srt"):
        assert client.post("/api/books/upload", files={"file": (f"A.{ext}", b"text")}).is_success
    for ext in ("epub", "txt", "srt"):
        name = f"A.{ext}"
        assert client.put("/api/books/terms", json={
            "name": name, "terms": [{"src": "Test", "dst": ext}]}).is_success
        server.bin_path_for(folder / name).write_bytes(ext.encode())
        (folder / f"A_bilingual_temp.{ext}").write_bytes(ext.encode())
        (folder / f"A_bilingual.{ext}").write_bytes(ext.encode())
    for ext in ("epub", "txt", "srt"):
        assert client.get("/api/books/terms", params={"name": f"A.{ext}"}).json()[
            "terms"][0]["dst"] == ext
    cleared = client.delete("/api/cache?name=A.srt")
    assert {row["name"] for row in cleared.json()["books"]} == {"A.epub", "A.txt"}
    assert not (folder / "A_bilingual_temp.srt").exists()
    assert client.delete("/api/books?name=A.txt").is_success
    assert (folder / "A_bilingual_temp.epub").read_bytes() == b"epub"
    assert server.bin_path_for(folder / "A.epub").read_bytes() == b"epub"
    assert client.get("/api/books/terms?name=A.epub").json()["terms"][0]["dst"] == "epub"
    assert not (folder / "A_bilingual.txt").exists()
    assert (folder / "A_bilingual.epub").exists() and (folder / "A_bilingual.srt").exists()


def test_second_import_preserves_existing_legacy_owner(books_api):
    books, client = books_api
    source = books / "A.txt"
    source.write_bytes(b"text")
    (books / ".A.temp.bin").write_bytes(b"previous progress")
    (books / ".A.temp.bin.bak").write_bytes(b"backup")
    server.save_terms(books / ".A.terms.json", source.name, "en", [{"src": "x", "dst": "y"}])
    assert server.bin_path_for(source).name == ".A.temp.bin"
    upload_fixture_epub(client, books, name="A.epub")
    assert client.get("/api/books/terms?name=A.epub").json()["count"] == 0
    assert client.delete("/api/books?name=A.epub").is_success
    assert server.bin_path_for(source).read_bytes() == b"previous progress"
    assert (books / ".A.txt.progress.bin.bak").read_bytes() == b"backup"
    assert client.get("/api/books/terms?name=A.txt").json()["count"] == 1


def test_ambiguous_old_progress_not_reassigned_on_delete(books_api):
    books, client = books_api
    for name in ("A.txt", "A.srt"):
        (books / name).write_bytes(b"text")
    (books / ".A.temp.bin").write_bytes(b"unknown")
    assert not server.bin_path_for(books / "A.srt").exists()
    assert client.delete("/api/books?name=A.txt").is_success
    assert not server.bin_path_for(books / "A.srt").exists()
    assert next(books.glob(".legacy-recovery-*/.A.temp.bin")).read_bytes() == b"unknown"


def test_book_toc_runs_off_the_event_loop(isolated_server_env, monkeypatch):
    from threading import get_ident

    (isolated_server_env / "A.epub").touch()
    monkeypatch.setattr(server, "parse_epub", lambda p: get_ident())
    assert asyncio.run(server.book_toc("A.epub")) != get_ident()


def test_bilingual_upload_reports_layout_destination(books_api):
    books, client = books_api
    _, row = upload_fixture_epub(client, books, name="Alice_bilingual.epub")
    assert row["layout_output"] is True
    assert client.get("/api/books").json() == []
    assert (books / "Alice" / "Alice_bilingual.epub").is_file()


@pytest.mark.parametrize("query,name", [
    ("?source_only=true", "Alice_bilingual.epub"),
    ("", "Alice_bilingual_temp.epub"),
    ("", "Alice_bilingual.txt"),
])
def test_upload_rejects_hidden_sources_before_writing(books_api, query, name):
    books, client = books_api
    r = client.post("/api/books/upload" + query, files={"file": (name, b"test")})
    assert r.status_code == 400 and "改名" in r.json()["detail"]
    assert not (books / name).exists()
