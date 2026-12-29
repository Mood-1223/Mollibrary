"""Tests for prefix output naming (Plan B/A/C), rename endpoint, and task progress stages."""
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

import pytest
from ebooklib import epub
from fastapi import HTTPException

from book_maker import layout_export
from book_maker.bilingual_outputs import (
    build_output_filename,
    build_source_study_filename,
    classify_bilingual_output,
    find_canonical_output,
    find_preview_output,
    parse_bilingual_output,
    strip_layout_tails,
)
from webui import server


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
    isolated_log = logging.Logger("webui.isolated.naming", level=logging.INFO)
    isolated_log.addHandler(logging.NullHandler())
    isolated_log.propagate = False
    monkeypatch.setattr(server, "LOG", isolated_log)
    return books


def _make_epub(path: Path, *, lang: str = "en", title: str = "Sample", body: str = "<p>Hello world.</p>") -> None:
    book = epub.EpubBook()
    book.set_identifier("mollibrary-naming-test")
    book.set_title(title)
    book.set_language(lang)
    chapter = epub.EpubHtml(title="Ch 1", file_name="c1.xhtml", lang=lang)
    chapter.content = (
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Ch 1</title>'
        '<link rel="stylesheet" type="text/css" href="style/bilingual.css" /></head>'
        f"<body>{body}</body></html>"
    )
    book.add_item(chapter)
    book.add_item(epub.EpubItem(
        uid="bilingual-css", file_name="style/bilingual.css", media_type="text/css",
        content=b"body { color: #222; }\n",
    ))
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", chapter]
    book.toc = [chapter]
    epub.write_epub(str(path), book, {})


def test_build_and_classify_all_three_prefix_plans():
    # Plan B (en, default)
    assert build_output_filename("ノルウェイの森", ".epub", style="en", src_lang="ja", tgt_lang="zh-hans") == "[ja-zh] ノルウェイの森.epub"
    assert build_output_filename("ノルウェイの森", ".epub", style="en", src_lang="ja", tgt_lang="zh", study="ja-reading") == "[ja-zh][ruby] ノルウェイの森.epub"
    assert build_output_filename("ノルウェイの森", ".azw3", style="en", src_lang="ja", tgt_lang="zh", study="ja-short") == "[ja-zh][ruby-s] ノルウェイの森.azw3"
    assert build_output_filename("ノルウェイの森", ".epub", style="en", edition="preview", src_lang="ja", tgt_lang="zh") == "[test][ja-zh] ノルウェイの森.epub"
    assert build_output_filename("mini_test", ".epub", style="en", src_lang="en", tgt_lang="zh", layout_id="5325a7") == "[en-zh][layout-5325a7] mini_test.epub"

    # Plan A (mixed)
    assert build_output_filename("ノルウェイの森", ".epub", style="mixed", src_lang="ja", tgt_lang="zh", study="ja-short") == "[ja-zh][短段注音] ノルウェイの森.epub"
    assert build_output_filename("mini_test", ".epub", style="mixed", src_lang="en", tgt_lang="zh", layout_id="5325a7") == "[en-zh][排版-5325a7] mini_test.epub"

    # Plan C (zh)
    assert build_output_filename("ノルウェイの森", ".epub", style="zh", src_lang="ja", tgt_lang="zh") == "[日中][双语] ノルウェイの森.epub"
    assert build_output_filename("ノルウェイの森", ".epub", style="zh", src_lang="ja", tgt_lang="zh", study="ja-short") == "[日中][短段注音] ノルウェイの森.epub"
    assert build_output_filename("ノルウェイの森", ".epub", style="zh", edition="preview", src_lang="ja", tgt_lang="zh") == "[test][日中][双语] ノルウェイの森.epub"
    assert build_output_filename("Alice", ".epub", style="zh", src_lang="en", tgt_lang="zh") == "[英中][双语] Alice.epub"
    assert build_output_filename("Unknown", ".epub", style="zh", src_lang=None, tgt_lang="zh") == "[双语] Unknown.epub"
    assert build_output_filename("Unknown", ".epub", style="en", src_lang=None, tgt_lang="zh") == "[bi-zh] Unknown.epub"

    # Temp files always keep CLI suffix
    assert build_output_filename("Book", ".epub", style="en", edition="temp", src_lang="en", tgt_lang="zh") == "Book_bilingual_temp.epub"

    # Round-trip classification
    assert classify_bilingual_output("[ja-zh] ノルウェイの森.epub") == {
        "edition": "canonical", "locale": None, "layout": False, "src_stem": "ノルウェイの森",
    }
    assert classify_bilingual_output("[test][日中][短段注音] ノルウェイの森.azw3") == {
        "edition": "preview", "locale": None, "layout": False, "study": "ja-short", "src_stem": "ノルウェイの森",
    }
    assert classify_bilingual_output("[en-zh][layout-5325a7] mini_test.epub") == {
        "edition": "canonical", "locale": None, "layout": True, "src_stem": "mini_test",
    }
    assert classify_bilingual_output("[ja-zh] [Vol.1] Novel.epub") == {
        "edition": "canonical", "locale": None, "layout": False, "src_stem": "[Vol.1] Novel",
    }
    assert strip_layout_tails("[ja-zh][ruby-s][排版-5325a7] Novel") == "[ja-zh][ruby-s] Novel"
    assert build_source_study_filename("Novel", ".epub", style="en") == "[ruby] Novel.epub"
    assert build_source_study_filename("Novel", ".epub", style="zh") == "[注音] Novel.epub"

    # False positives must NEVER classify as bilingual outputs
    for normal in ("[2024] History.epub", "[test] Draft.epub", "[en-us] Guide.epub", "[ruby] Novel.epub", "[ja-zh].epub"):
        assert classify_bilingual_output(normal) is None, normal


def test_config_persists_output_naming_style_with_plan_b_default(isolated_env):
    cfg = asyncio.run(server.get_config())
    assert cfg["output_naming_style"] == "en"

    updated = asyncio.run(server.put_config({"output_naming_style": "zh"}))
    assert updated["output_naming_style"] == "zh"
    assert asyncio.run(server.get_config())["output_naming_style"] == "zh"

    updated_a = asyncio.run(server.put_config({"output_naming_style": "mixed"}))
    assert updated_a["output_naming_style"] == "mixed"

    with pytest.raises(HTTPException) as exc:
        asyncio.run(server.put_config({"output_naming_style": "invalid"}))
    assert exc.value.status_code == 400


def test_config_persists_cloud_peak_hours_and_validates(isolated_env):
    cfg = asyncio.run(server.get_config())
    assert cfg["cloud_peak_avoidance"] is False
    assert cfg["cloud_peak_start"] == "09:00"
    assert cfg["cloud_peak_end"] == "23:00"

    saved = asyncio.run(server.put_config({
        "cloud_peak_avoidance": True,
        "cloud_peak_start": "08:30",
        "cloud_peak_end": "00:30",
    }))
    assert saved["cloud_peak_avoidance"] is True
    assert saved["cloud_peak_start"] == "08:30"
    assert saved["cloud_peak_end"] == "00:30"

    with pytest.raises(HTTPException) as bad_fmt:
        asyncio.run(server.put_config({"cloud_peak_start": "25:00", "cloud_peak_end": "23:00"}))
    assert bad_fmt.value.status_code == 400

    with pytest.raises(HTTPException) as same_time:
        asyncio.run(server.put_config({"cloud_peak_start": "10:00", "cloud_peak_end": "10:00"}))
    assert same_time.value.status_code == 400


def test_rename_outputs_converts_legacy_to_plan_b_c_a_and_preserves_temp(isolated_env):
    books = isolated_env
    ja_dir = books / "Norwegian"
    ja_dir.mkdir()
    _make_epub(
        ja_dir / "norwegian.epub",
        lang="en",
        title="ノルウェイの森",
        body="<p>僕は三十七歳で、ボーイング747のシートに座っていた。</p>",
    )
    (ja_dir / "norwegian_bilingual.epub").write_bytes(b"base")
    (ja_dir / "norwegian_bilingual_ja-short.epub").write_bytes(b"ruby")
    (ja_dir / "norwegian_bilingual_ja-short.azw3").write_bytes(b"azw3")
    (ja_dir / "norwegian_bilingual_preview.epub").write_bytes(b"prev")
    (ja_dir / "norwegian_bilingual_temp.epub").write_bytes(b"temp")

    en_dir = books / "Alice"
    en_dir.mkdir()
    _make_epub(en_dir / "alice.epub", lang="en", title="Alice")
    (en_dir / "alice_bilingual.epub").write_bytes(b"en-base")
    (en_dir / "alice_bilingual_layout_5325a7b44c5d.epub").write_bytes(b"en-layout")

    # Rename legacy -> Plan B (en)
    res_b = asyncio.run(server.rename_book_outputs(server.RenameOutputsPayload(style="en")))
    assert res_b["ok"] is True
    assert res_b["renamed"] == 6
    assert (ja_dir / "[ja-zh] norwegian.epub").is_file()
    assert (ja_dir / "[ja-zh][ruby-s] norwegian.epub").is_file()
    assert (ja_dir / "[ja-zh][ruby-s] norwegian.azw3").is_file()
    assert (ja_dir / "[test][ja-zh] norwegian.epub").is_file()
    assert (ja_dir / "norwegian_bilingual_temp.epub").is_file()  # temp untouched!
    assert (en_dir / "[en-zh] alice.epub").is_file()
    assert (en_dir / "[en-zh][layout-5325a7] alice.epub").is_file()
    assert find_canonical_output(ja_dir / "norwegian.epub") == ja_dir / "[ja-zh] norwegian.epub"
    assert find_preview_output(ja_dir / "norwegian.epub") == ja_dir / "[test][ja-zh] norwegian.epub"

    # Switch Plan B -> Plan C (zh)
    res_c = asyncio.run(server.rename_book_outputs(server.RenameOutputsPayload(style="zh")))
    assert res_c["renamed"] == 6
    assert (ja_dir / "[日中][双语] norwegian.epub").is_file()
    assert (ja_dir / "[日中][短段注音] norwegian.epub").is_file()
    assert (ja_dir / "[test][日中][双语] norwegian.epub").is_file()
    assert (en_dir / "[英中][双语] alice.epub").is_file()
    assert (en_dir / "[英中][排版-5325a7] alice.epub").is_file()

    # Switch Plan C -> Plan A (mixed)
    res_a = asyncio.run(server.rename_book_outputs(server.RenameOutputsPayload(style="mixed")))
    assert res_a["renamed"] == 6
    assert (ja_dir / "[ja-zh] norwegian.epub").is_file()
    assert (ja_dir / "[ja-zh][短段注音] norwegian.epub").is_file()
    assert (en_dir / "[en-zh][排版-5325a7] alice.epub").is_file()


def test_layout_export_uses_prefix_naming_when_style_provided(isolated_env):
    books = isolated_env
    src = books / "[ja-zh] novel.epub"
    _make_epub(
        src,
        lang="ja",
        title="Novel",
        body='<div class="bilingual-source"><p>日本語の文。</p></div><div class="bilingual-translation"><p>日语句子。</p></div>',
    )
    settings = {
        "source": {
            "fontFamily": "serif", "fontSize": 18, "fontWeight": "normal",
            "inkGray": 30, "lineHeight": 1.7, "paragraphGap": 8,
            "alignment": "left", "indent": False,
        },
        "translation": {
            "fontFamily": "sans", "fontSize": 20, "fontWeight": "normal",
            "inkGray": 60, "lineHeight": 1.8, "paragraphGap": 10,
            "alignment": "justify", "indent": True,
        },
        "pageMargin": 40,
        "readingOrder": "source-first",
    }
    res = layout_export.export_layout_epub(src, books, settings, naming_style="en")
    assert res["name"].startswith("[ja-zh][layout-")
    assert res["name"].endswith("] novel.epub")
    parsed = parse_bilingual_output(res["name"])
    assert parsed is not None and parsed["layout"] is True and parsed["src_stem"] == "novel"


def test_task_manager_stage_and_history_sampling(isolated_env):
    tm = server.TaskManager()
    tm.state = "running"
    tm.stage = "preparing"
    tm.total = 100
    tm.plan = {"trial": False, "ja_ruby": True, "auto_export_azw3": True}

    tm._ingest(" 10%|#         | 10/100 [00:05<00:45,  2.00it/s]\n")
    st = tm.status()
    assert st["stage"] == "translating"
    assert st["done"] == 10
    assert st["total"] == 100
    assert st["plan"]["ja_ruby"] is True
    assert len(tm.history) == 1
    assert tm.history[0]["pct"] == 10.0

    # Non-progress log lines immediately afterward should not spam duplicate flat samples
    tm._ingest("normal log line 1\n")
    tm._ingest("normal log line 2\n")
    assert len(tm.history) == 1

    # Preserves prefix tags in logged filenames
    tm.push_log("[webui] ✓ 已生成：[ja-zh][ruby-s] ノルウェイの森.epub")
    assert "[ja-zh][ruby-s]" in tm.logs[-1]
