"""语言变体双语成品（如 *_bilingual_zh-hans.epub）全链路验收。

纪律（与 test_webui_books_flow.py 相同）：
* 不用 TestClient 起整个 webui app——直接调用路由函数 / 内部方法；
* 只用 tmp_path 构造文件名与最小 EPUB 夹具，绝不触碰真实书库/配置/日志；
* BOOKS_DIR / RUNS_DIR / CONFIG_PATH / SCHEDULE_PATH / LOG 全部 monkeypatch 到 tmp。

覆盖：分类单一来源（book_maker.bilingual_outputs）、/api/outputs 归属与变体元数据、
源清单过滤（/api/books 与缓存清单）、成品定位、导出与排版接受度、
/api/task/start 与调度队列在模型解析前拒绝成品作源、真实排版导出离线发布。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from pathlib import Path

import pytest
from ebooklib import epub
from fastapi import HTTPException

from book_maker import layout_export
from book_maker.bilingual_outputs import classify_bilingual_output
from webui import server

_PROXY_ENV_VARS = (
    "ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy",
    "HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy",
)

VARIANT = "sample_bilingual_zh-hans.epub"
VARIANT_LAYOUT = "sample_bilingual_zh-hans_layout_a1b2c3d4e5f6.epub"


@pytest.fixture(autouse=True)
def isolated_server_env(tmp_path, monkeypatch):
    cfg = tmp_path / "config.json"
    cfg.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(server, "CONFIG_PATH", cfg)
    books = tmp_path / "books"
    books.mkdir()
    monkeypatch.setattr(server, "BOOKS_DIR", books)
    runs = tmp_path / "runs"
    runs.mkdir()
    monkeypatch.setattr(server, "RUNS_DIR", runs)
    monkeypatch.setattr(server, "SCHEDULE_PATH", tmp_path / "schedule.json")
    for name in _PROXY_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    isolated_log = logging.Logger("webui.isolated.bilingual", level=logging.INFO)
    isolated_log.addHandler(logging.NullHandler())
    isolated_log.propagate = False
    monkeypatch.setattr(server, "LOG", isolated_log)
    return books


def make_minimal_epub(path: Path) -> None:
    book = epub.EpubBook()
    book.set_identifier("mollibrary-bilingual-variant-test")
    book.set_title("Variant test")
    book.set_language("en")
    chapter = epub.EpubHtml(title="Chapter 1", file_name="c1.xhtml", lang="en")
    chapter.content = (
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Chapter</title>'
        '<link rel="stylesheet" type="text/css" href="style/bilingual.css" /></head>'
        "<body><div class=\"bilingual-source\"><p>Source one.</p></div>"
        "<div class=\"bilingual-translation\"><p>译文一。</p></div></body></html>"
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


def populate_variant_library(books: Path) -> None:
    make_minimal_epub(books / "sample.epub")
    for name in ("sample_bilingual.epub", VARIANT, VARIANT_LAYOUT,
                 "sample_bilingual_temp.epub", "sample_bilingual_preview.epub",
                 "sample_bilingual_layout_123456789abc.epub",
                 "other.epub"):
        (books / name).write_bytes(b"placeholder bytes")


# ---------------- 分类单一来源 ----------------

def test_classifier_recognizes_all_derivative_shapes():
    canonical = classify_bilingual_output("X_bilingual.epub")
    assert canonical == {"edition": "canonical", "locale": None,
                         "layout": False, "src_stem": "X"}

    variant = classify_bilingual_output("X_bilingual_zh-hans.epub")
    assert variant == {"edition": "canonical", "locale": "zh-hans",
                       "layout": False, "src_stem": "X"}

    variant_layout = classify_bilingual_output(
        "X_bilingual_zh-hans_layout_a1b2c3d4e5f6.epub")
    assert variant_layout == {"edition": "canonical", "locale": "zh-hans",
                              "layout": True, "src_stem": "X"}

    temp = classify_bilingual_output("X_bilingual_temp.epub")
    assert temp["edition"] == "temp" and temp["locale"] is None

    preview_layout = classify_bilingual_output(
        "X_bilingual_preview_layout_a1b2c3d4e5f6.epub")
    assert preview_layout["edition"] == "preview"
    assert preview_layout["layout"] is True

    # 语言标签大小写不敏感，统一归一为小写；分隔符 - / _ 均可
    assert classify_bilingual_output("X_bilingual_en_US.epub")["locale"] == "en_us"
    assert classify_bilingual_output("X_bilingual_zh-Hans-TW.epub")["locale"] == "zh-hans-tw"
    assert classify_bilingual_output(
        "X_bilingual_en-u-ca-gregory-x-extra.epub")["locale"] == "en-u-ca-gregory-x-extra"

    for name in ("X.epub", "X_bilingualx.epub", "X_bilingual_.epub",
                 "bilingual.epub", "X_layout_a1b2c3d4e5f6.epub"):
        assert classify_bilingual_output(name) is None, name


# ---------------- /api/outputs 归属与变体元数据 ----------------

def test_outputs_associate_variant_and_layout_to_source_with_canonical_false(isolated_server_env):
    books = isolated_server_env
    populate_variant_library(books)

    rows = {row["name"]: row for row in asyncio.run(server.outputs())}

    variant = rows[VARIANT]
    assert variant["book"] == "sample.epub"
    assert variant["canonical"] is False
    assert variant["locale"] == "zh-hans"
    assert variant["temp"] is False and variant["preview"] is False and variant["layout"] is False

    variant_layout = rows[VARIANT_LAYOUT]
    assert variant_layout["book"] == "sample.epub"
    assert variant_layout["canonical"] is False
    assert variant_layout["locale"] == "zh-hans"
    assert variant_layout["layout"] is True

    canonical = rows["sample_bilingual.epub"]
    assert canonical["canonical"] is True and canonical["locale"] is None
    assert canonical["book"] == "sample.epub"

    assert "other.epub" not in rows


def test_books_listing_excludes_all_derivatives(isolated_server_env):
    books = isolated_server_env
    populate_variant_library(books)

    names = [row["name"] for row in asyncio.run(server.list_books())]

    assert names == ["other.epub", "sample.epub"]


def test_cache_inventory_excludes_derivatives_even_with_sidecar_bin(isolated_server_env):
    books = isolated_server_env
    populate_variant_library(books)
    (books / ".sample_bilingual_zh-hans.temp.bin").write_bytes(b"bin")
    (books / ".sample_bilingual_preview.temp.bin").write_bytes(b"bin")
    (books / ".sample_bilingual_zh-hans_layout_a1b2c3d4e5f6.temp.bin").write_bytes(b"bin")
    (books / ".sample.temp.bin").write_bytes(b"bin")

    inventory = server._cache_inventory()

    # 成品/变体/排版版本一律不算源书；sample.epub 的缓存 = 自身 bin + 中间文件
    names = [row["name"] for row in inventory["books"]]
    assert names == ["sample.epub"]
    sample_row = inventory["books"][0]
    assert sample_row["bin"]["name"] == ".sample.temp.bin"
    assert [t["name"] for t in sample_row["temp"]] == ["sample_bilingual_temp.epub"]
    expected = ((books / ".sample.temp.bin").stat().st_size
                + (books / "sample_bilingual_temp.epub").stat().st_size)
    assert inventory["grand_total"] == expected


# ---------------- 成品定位 / 导出 / 排版接受度 ----------------

def test_translation_output_location_accepts_variant_and_rejects_source(isolated_server_env):
    books = isolated_server_env
    populate_variant_library(books)

    assert server._translation_output_path(VARIANT) == (books / VARIANT).resolve()
    assert server._translation_output_path(VARIANT_LAYOUT) == (books / VARIANT_LAYOUT).resolve()

    with pytest.raises(HTTPException) as exc:
        server._translation_output_path("other.epub")
    assert exc.value.status_code == 400
    with pytest.raises(HTTPException) as missing:
        server._translation_output_path("absent_bilingual.epub")
    assert missing.value.status_code == 404


def test_export_accepts_locale_variant_and_layout_of_variant(isolated_server_env, monkeypatch):
    books = isolated_server_env
    populate_variant_library(books)
    monkeypatch.setattr(server.shutil, "which", lambda name: None)

    for name in (VARIANT, VARIANT_LAYOUT, "sample_bilingual_layout_123456789abc.epub"):
        response = asyncio.run(server.outputs_export(
            server.ExportPayload(name=name, format="pdf")))
        payload = json.loads(response.body)
        assert payload["cause"] == "calibre_missing", (name, payload)


def test_export_still_rejects_temp_and_plain_preview(isolated_server_env):
    books = isolated_server_env
    populate_variant_library(books)

    for name in ("sample_bilingual_temp.epub", "sample_bilingual_preview.epub"):
        response = asyncio.run(server.outputs_export(
            server.ExportPayload(name=name, format="pdf")))
        assert response.status_code == 400
        assert json.loads(response.body)["cause"] == "unsupported_conversion"


def test_layout_api_accepts_locale_variant_source(isolated_server_env, monkeypatch):
    books = isolated_server_env
    populate_variant_library(books)
    seen: list[str] = []

    def fake_export(source_path, books_dir, settings):
        seen.append(Path(source_path).name)
        name = VARIANT_LAYOUT
        (Path(books_dir) / name).write_bytes(b"validated layout")
        return {"name": name, "size": 16, "source_sha256": "h",
                "validation": {"ok": True}, "bilingual_pairs": 1, "reordered_pairs": 1}

    monkeypatch.setattr(server, "export_layout_epub", fake_export)
    actual_get_running_loop = asyncio.get_running_loop

    class InlineLoop:
        def run_in_executor(self, _executor, function):
            future = actual_get_running_loop().create_future()
            try:
                future.set_result(function())
            except Exception as exc:
                future.set_exception(exc)
            return future

    monkeypatch.setattr(server.asyncio, "get_running_loop", lambda: InlineLoop())

    response = asyncio.run(server.outputs_layout(server.LayoutExportPayload(
        name=VARIANT, settings={"readingOrder": "source-first"})))

    assert response.status_code == 200
    assert json.loads(response.body)["ok"] is True
    assert seen == [VARIANT]


def test_layout_api_still_rejects_temp_and_source(isolated_server_env):
    books = isolated_server_env
    populate_variant_library(books)

    for name, expected in (("sample_bilingual_temp.epub", 400),
                           ("other.epub", 400),
                           ("absent_bilingual.epub", 404)):
        response = asyncio.run(server.outputs_layout(server.LayoutExportPayload(
            name=name, settings={"readingOrder": "source-first"})))
        assert response.status_code == expected, (name, response.status_code)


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


def test_layout_export_publishes_locale_variant_sibling_offline(isolated_server_env):
    books = isolated_server_env
    make_minimal_epub(books / VARIANT)
    source = books / VARIANT
    original_hash = hashlib.sha256(source.read_bytes()).hexdigest()

    result = layout_export.export_layout_epub(source, books, layout_settings())

    output = books / result["name"]
    assert output.is_file() and output != source
    assert result["bilingual_pairs"] == 1
    assert output.stem.startswith("sample_bilingual_zh-hans_layout_")
    classified = classify_bilingual_output(result["name"])
    assert classified["layout"] is True
    assert classified["locale"] == "zh-hans"
    assert classified["src_stem"] == "sample"
    assert hashlib.sha256(source.read_bytes()).hexdigest() == original_hash


# ---------------- 任务启动与调度队列：成品绝不作源 ----------------

@pytest.mark.parametrize("name", [
    "sample_bilingual.epub", VARIANT, VARIANT_LAYOUT,
    "sample_bilingual_temp.epub", "sample_bilingual_preview.epub",
    "sample_bilingual_layout_123456789abc.epub",
])
def test_task_start_rejects_derivative_before_model_resolution(isolated_server_env, monkeypatch, name):
    books = isolated_server_env
    populate_variant_library(books)
    resolved: list[str] = []

    def spy_resolve(model_source):
        resolved.append(model_source)
        return {"model_source": model_source, "api_base": "", "model_name": ""}

    monkeypatch.setattr(server, "resolve_model_profile", spy_resolve)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(server.task_start(server.StartPayload(book=name, model_source="cloud")))

    assert exc.value.status_code == 400
    assert "翻译源" in str(exc.value.detail)
    assert resolved == [], "成品拒绝必须发生在模型解析之前"


def test_task_manager_start_guard_blocks_scheduler_path(isolated_server_env):
    books = isolated_server_env
    populate_variant_library(books)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(server.TASK.start({"book": VARIANT, "model_source": "cloud"}))

    assert exc.value.status_code == 400
    assert VARIANT in str(exc.value.detail)
    assert server.TASK.state == "idle"
    assert server.TASK.book is None


def test_put_schedule_rejects_derivative_and_accepts_source(isolated_server_env, monkeypatch):
    books = isolated_server_env
    populate_variant_library(books)
    monkeypatch.setattr(server, "SCHEDULER", server.ScheduleManager())

    with pytest.raises(HTTPException) as exc:
        asyncio.run(server.put_schedule(server.SchedulePayload(
            queue=[{"book": VARIANT}])))

    assert exc.value.status_code == 400
    assert "定时队列" in str(exc.value.detail)
    assert server.SCHEDULER.queue == []

    status = asyncio.run(server.put_schedule(server.SchedulePayload(
        queue=[{"book": "other.epub"}])))
    assert [item["book"] for item in status["queue"]] == ["other.epub"]
    assert status["queue"][0]["state"] == "current"
