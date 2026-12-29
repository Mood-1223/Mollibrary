"""End-to-end tests for one-click Japanese translation + ruby annotation + AZW3 export."""
from __future__ import annotations

import asyncio
import json
import logging
import shutil
import subprocess
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import pytest
from ebooklib import epub
from fastapi import FastAPI
from fastapi.testclient import TestClient
from lxml import etree

from book_maker import japanese
from book_maker.bilingual_outputs import classify_bilingual_output
from book_maker.epub_validator import validate_epub
from book_maker.glossary import save_terms, terms_path_for
from webui import book_workspace, library_storage, server


class FakeProc:
    def __init__(self, lines: list[str], returncode: int = 0, on_start=None):
        self._lines = list(lines)
        self._rc = returncode
        self.pid = 43210
        if on_start is not None:
            on_start()
        self.stdout = self._Reader(self._lines)

    class _Reader:
        def __init__(self, lines):
            self._it = iter(lines)

        def readline(self):
            return next(self._it, "")

        def close(self):
            pass

    def poll(self):
        return self._rc

    def wait(self):
        return self._rc


def make_japanese_epub(path: Path, *, language: str = "en", title: str = "Norwegian Wood",
                       bilingual: bool = False) -> None:
    book = epub.EpubBook()
    book.set_identifier("mollibrary-ja-azw3-test")
    book.set_title(title)
    book.add_author("村上春樹")
    book.set_language(language)
    chapter = epub.EpubHtml(title="第一章", file_name="ch1.xhtml", lang=language)
    src_p1 = "僕は三十七歳で、そのときボーイング747のシートに座っていた。ハンブルク空港に着陸しようとしているところだった。" * 2
    zh_p1 = "我三十七岁，当时正坐在波音747的座位上，飞机正准备在汉堡机场降落。" * 2
    src_p2 = "直子はドイツのコーヒーを飲みながら、静かに窓の外を見た。"
    zh_p2 = "直子一边喝着德国咖啡，一边静静地看着窗外。"
    if bilingual:
        body = (
            f'<div class="bilingual-source"><p>{src_p1}</p></div>'
            f'<div class="bilingual-translation"><p>{zh_p1}</p></div>'
            f'<div class="bilingual-source"><p>{src_p2}</p></div>'
            f'<div class="bilingual-translation"><p>{zh_p2}</p></div>'
        )
    else:
        body = f"<p>{src_p1}</p><p>{src_p2}</p>"
    chapter.content = (
        f'<html xmlns="http://www.w3.org/1999/xhtml"><head><title>第一章</title>'
        f'<link rel="stylesheet" type="text/css" href="style/bilingual.css" /></head>'
        f"<body>{body}</body></html>"
    )
    book.add_item(chapter)
    book.add_item(epub.EpubItem(
        uid="bilingual-css", file_name="style/bilingual.css", media_type="text/css",
        content=b".bilingual-source { display: block; }\n.bilingual-translation { display: block; }\n",
    ))
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", chapter]
    book.toc = [chapter]
    epub.write_epub(str(path), book, {})


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    cfg = tmp_path / "config.json"
    cfg.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(server, "CONFIG_PATH", cfg)
    books = tmp_path / "books"
    books.mkdir()
    monkeypatch.setattr(server, "BOOKS_DIR", books)
    runs = tmp_path / "runs"
    runs.mkdir()
    monkeypatch.setattr(server, "RUNS_DIR", runs)
    monkeypatch.setattr(server, "LAST_TASK_PATH", tmp_path / "last_task.json")
    monkeypatch.setattr(server, "SCHEDULE_PATH", tmp_path / "schedule.json")
    monkeypatch.setattr(server, "_COVER_CACHE_DIR", tmp_path / "covers")
    monkeypatch.setattr(server, "TASK", server.TaskManager())
    isolated_log = logging.Logger("webui.isolated.ja_azw3", level=logging.INFO)
    isolated_log.addHandler(logging.NullHandler())
    isolated_log.propagate = False
    monkeypatch.setattr(server, "LOG", isolated_log)
    return books


def test_classifier_handles_study_editions_and_preserves_legacy_shape():
    assert classify_bilingual_output("X_bilingual.epub") == {
        "edition": "canonical", "locale": None, "layout": False, "src_stem": "X",
    }
    assert classify_bilingual_output("X_bilingual_ja-reading.epub") == {
        "edition": "canonical", "locale": None, "layout": False,
        "study": "ja-reading", "src_stem": "X",
    }
    assert classify_bilingual_output("X_bilingual_ja-short.azw3") == {
        "edition": "canonical", "locale": None, "layout": False,
        "study": "ja-short", "src_stem": "X",
    }
    assert classify_bilingual_output("X_bilingual_preview_ja-short.epub") == {
        "edition": "preview", "locale": None, "layout": False,
        "study": "ja-short", "src_stem": "X",
    }
    assert classify_bilingual_output("X_bilingual_ja-short_layout_a1b2c3d4e5f6.epub") == {
        "edition": "canonical", "locale": None, "layout": True,
        "study": "ja-short", "src_stem": "X",
    }
    assert classify_bilingual_output("X_ja-reading.epub") is None


def test_library_detects_japanese_even_when_opf_language_is_en(tmp_path):
    book = tmp_path / "norwegian.epub"
    make_japanese_epub(book, language="en", title="Norwegian Wood")
    info = library_storage.metadata(book)
    assert info["language"] == "en"
    assert info["is_japanese"] is True


def test_validator_accepts_mollibrary_ruby_without_relaxing_base_text(tmp_path):
    source = tmp_path / "novel.epub"
    bilingual = tmp_path / "novel_bilingual.epub"
    annotated = tmp_path / "novel_bilingual_ja-short.epub"
    make_japanese_epub(source, language="ja", bilingual=False)
    make_japanese_epub(bilingual, language="ja", bilingual=True)
    japanese.export(bilingual, annotated, kana=True, loans=True, side="source", short_pairs=True)

    report = validate_epub(annotated, source_epub_path=source)
    assert report.ok, report.summary()


def test_task_post_process_creates_ruby_epub_and_azw3_while_keeping_canonical_clean(isolated_env, monkeypatch):
    books = isolated_env
    source = books / "norwegian.epub"
    make_japanese_epub(source, language="en", title="ノルウェーの森", bilingual=False)
    save_terms(terms_path_for(source), source.name, "Chinese (Simplified)",
               [{"src": "直子", "dst": "直子", "reading": "なおこ"}])

    def fake_popen(cmd, **kw):
        def emit_bilingual():
            book_arg = Path(cmd[cmd.index("--book_name") + 1])
            out = book_arg.with_name(f"{book_arg.stem}_bilingual.epub")
            make_japanese_epub(out, language="en", title="ノルウェーの森", bilingual=True)

        return FakeProc(["Done\n"], 0, on_start=emit_bilingual)

    monkeypatch.setattr(server.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(server.shutil, "which", lambda name: "/usr/bin/ebook-convert")
    convert_cmds = []

    def fake_run(cmd, **kw):
        convert_cmds.append(list(cmd))
        Path(cmd[2]).write_bytes(b"FAKE-AZW3-DATA")
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    monkeypatch.setattr(server.subprocess, "run", fake_run)

    async def scenario():
        await server.task_start(server.StartPayload(
            book=source.name,
            model_source="cloud",
            api_key="sk-test",
            api_base="http://127.0.0.1:9/v1",
            ja_ruby=True,
            ja_kana=True,
            ja_loans=True,
            ja_short_pairs=True,
            auto_export_azw3=True,
        ))
        await asyncio.wait_for(server.TASK._reader_task, timeout=15)
        assert server.TASK.state == "completed"
        return await server.outputs(), await server.list_books()

    output_rows, book_rows = asyncio.run(scenario())

    # Clean canonical bilingual EPUB stays untouched (no mollibrary ruby tags).
    canonical = books / "norwegian_bilingual.epub"
    study_epub = books / "norwegian_bilingual_ja-short.epub"
    study_azw3 = books / "norwegian_bilingual_ja-short.azw3"
    assert canonical.is_file() and not japanese.has_mollibrary_ruby(canonical)
    assert study_epub.is_file() and japanese.has_mollibrary_ruby(study_epub)
    assert study_azw3.is_file() and study_azw3.read_bytes() == b"FAKE-AZW3-DATA"

    # Custom glossary reading was honored in the auto-annotated EPUB.
    with ZipFile(study_epub) as z:
        html = z.read("EPUB/ch1.xhtml").decode("utf-8")
        assert "<rt>なおこ</rt>" in html
        assert "mollibrary-loan" in html

    # ebook-convert received the ruby EPUB and --extra-css for Kindle spacing.
    assert len(convert_cmds) == 1
    assert convert_cmds[0][1] == str(study_epub.resolve())
    assert "--extra-css" in convert_cmds[0]

    # Library listing still sees only the single source book, marked as Japanese.
    assert [b["name"] for b in book_rows] == ["norwegian.epub"]
    assert book_rows[0]["is_japanese"] is True

    # Outputs include canonical, ruby EPUB (study='ja-short'), and AZW3.
    by_name = {r["name"]: r for r in output_rows}
    assert by_name["norwegian_bilingual.epub"]["canonical"] is True
    assert by_name["norwegian_bilingual_ja-short.epub"]["study"] == "ja-short"
    assert by_name["norwegian_bilingual_ja-short.epub"]["canonical"] is False
    assert by_name["norwegian_bilingual_ja-short.azw3"]["study"] == "ja-short"
    assert by_name["norwegian_bilingual_ja-short.azw3"]["format"] == "azw3"


def test_study_router_preview_save_and_azw3_export(isolated_env, monkeypatch):
    books = isolated_env
    source = books / "norwegian.epub"
    preview = books / "norwegian_bilingual_preview.epub"
    make_japanese_epub(source, language="en", title="ノルウェーの森", bilingual=False)
    make_japanese_epub(preview, language="en", title="ノルウェーの森", bilingual=True)

    monkeypatch.setattr(server.shutil, "which", lambda name: "/usr/bin/ebook-convert")

    def fake_run(cmd, **kw):
        assert "--extra-css" in cmd
        Path(cmd[2]).write_bytes(b"AZW3-STREAM")
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    monkeypatch.setattr(server.subprocess, "run", fake_run)

    app = FastAPI()
    app.include_router(server.study_router(server._source_book, None, server._save_japanese_study))

    with TestClient(app) as client:
        # Preview of trial edition works and computes kana/loan tokens.
        page = client.post("/api/books/japanese", json={
            "name": source.name, "edition": "preview", "short_pairs": True,
        }).json()
        assert any(kind == "kana" for _, _, kind in page["tokens"])

        # Save trial study EPUB + AZW3 to library.
        saved = client.post("/api/books/japanese", json={
            "name": source.name, "edition": "preview", "short_pairs": True,
            "save": True, "format": "azw3",
        }).json()
        assert saved["ok"] is True
        assert saved["epub_name"] == "norwegian_bilingual_preview_ja-short.epub"
        assert saved["name"] == "norwegian_bilingual_preview_ja-short.azw3"
        assert (books / saved["epub_name"]).is_file()
        assert (books / saved["name"]).is_file()

        # Source book direct AZW3 download works without polluting BOOKS_DIR.
        dl = client.post("/api/books/japanese", json={
            "name": source.name, "edition": "source", "download": True, "format": "azw3",
        })
        assert dl.status_code == 200
        assert dl.headers["content-type"].startswith("application/vnd.amazon.ebook")
        assert dl.content == b"AZW3-STREAM"


def test_real_norwegian_wood_epub_to_ruby_azw3_roundtrip(isolated_env):
    """Real end-to-end verification using Norwegian Wood EPUB + Calibre ebook-convert."""
    exe = shutil.which("ebook-convert") or shutil.which("ebook-convert.exe")
    if not exe:
        pytest.skip("Calibre ebook-convert not installed")
    sample_src = book_workspace.find_file(
        Path("test_books"),
        "ノルウェイの森 (村上 春樹) (z-library.sk, 1lib.sk, z-lib.sk).epub",
    )
    sample_bi = book_workspace.find_file(
        Path("test_books"),
        "ノルウェイの森 (村上 春樹) (z-library.sk, 1lib.sk, z-lib.sk)_bilingual_preview.epub",
    )
    if sample_src is None or sample_bi is None:
        pytest.skip("Norwegian Wood sample EPUBs not present in test_books/")

    books = isolated_env
    src_copy = books / sample_src.name
    bi_copy = books / sample_bi.name
    shutil.copyfile(sample_src, src_copy)
    shutil.copyfile(sample_bi, bi_copy)

    # 1. Mis-tagged OPF (dc:language=en) is still accurately detected as Japanese.
    meta = library_storage.metadata(src_copy)
    assert meta["is_japanese"] is True

    # 2. Save study EPUB + convert to real AZW3 via the exact WebUI route.
    app = FastAPI()
    app.include_router(server.study_router(server._source_book, None, server._save_japanese_study))
    with TestClient(app) as client:
        res = client.post("/api/books/japanese", json={
            "name": src_copy.name,
            "edition": "preview",
            "kana": True,
            "loans": True,
            "short_pairs": True,
            "save": True,
            "format": "azw3",
        })
    assert res.status_code == 200, res.text
    payload = res.json()
    assert payload["ok"] is True, payload
    epub_path = books / payload["epub_name"]
    azw3_path = books / payload["name"]
    assert epub_path.is_file() and azw3_path.is_file()
    assert azw3_path.stat().st_size > 100_000

    # 3. Structural + base-text validation passes against the original Norwegian Wood EPUB.
    report = validate_epub(epub_path, source_epub_path=src_copy)
    assert report.ok, report.summary()

    # 4. Round-trip AZW3 -> EPUB to prove ruby, bilingual blocks, and ruby CSS survived in Kindle format.
    check_epub = books / "roundtrip_check.epub"
    proc = subprocess.run([exe, str(azw3_path), str(check_epub)],
                          capture_output=True, text=True, errors="replace", timeout=120)
    assert proc.returncode == 0, proc.stderr
    with ZipFile(check_epub) as z:
        html_docs = [z.read(n).decode("utf-8", "ignore")
                     for n in z.namelist() if n.endswith((".html", ".xhtml"))]
        css_docs = [z.read(n).decode("utf-8", "ignore")
                    for n in z.namelist() if n.endswith(".css")]
    all_html = "\n".join(html_docs)
    all_css = "\n".join(css_docs)
    assert all_html.count("<rt") > 1000
    assert "bilingual-source" in all_html and "bilingual-translation" in all_html
    assert "ruby-position" in all_css or "1.9" in all_css
