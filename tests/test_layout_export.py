from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from ebooklib import ITEM_DOCUMENT, epub
from lxml import etree

from book_maker import epubcheck as epubcheck_mod
from book_maker import layout_export
from book_maker.epub_validator import validate_epub
from book_maker.loader.epub_loader import _read_epub_safe, _write_epub_raw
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


def _stub_exe(path: Path, body: str) -> str:
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def _stub_epubcheck_tools(tmp_path: Path, monkeypatch, check_body: str) -> None:
    """PATH 上的 epubcheck 桩：--version 走真实探测，文件检查按用例脚本执行。"""
    exe = _stub_exe(tmp_path / "epubcheck", (
        '#!/bin/sh\n'
        'if [ "$1" = "--version" ]; then echo "epubcheck version 5.2.1"; exit 0; fi\n'
        + check_body))
    java = _stub_exe(tmp_path / "java", '#!/bin/sh\nexit 0\n')
    monkeypatch.setattr(
        epubcheck_mod.shutil, "which",
        lambda name: {"java": java, "epubcheck": exe}.get(name))


def _assert_no_layout_artifacts(tmp_path: Path) -> None:
    assert not list(tmp_path.glob("*_layout_*.epub"))
    assert not list(tmp_path.glob(".*.tmp*"))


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


def test_layout_export_preserves_unmodeled_head_links_and_ids(tmp_path):
    source = tmp_path / "head-link_bilingual.epub"
    build_bilingual_epub(source)

    # EbookLib's EpubHtml model omits arbitrary HEAD markup on read/write. Add
    # a valid source-level favicon link exactly as it appears in many existing
    # publisher EPubs, then require the raw-content exporter to retain it.
    temporary = tmp_path / ".head-link-source.tmp.epub"
    with zipfile.ZipFile(source, "r") as original, zipfile.ZipFile(
        temporary, "w"
    ) as rewritten:
        for info in original.infolist():
            data = original.read(info.filename)
            if info.filename.endswith("c1.xhtml"):
                data = data.replace(
                    b"<head>",
                    b'<head><link rel="icon" href="images/cover.png" '
                    b'id="publisher-head-icon"/>',
                    1,
                )
            rewritten.writestr(info, data)
    temporary.replace(source)

    original_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    result = layout_export.export_layout_epub(
        source, tmp_path, layout_settings())
    output = tmp_path / result["name"]

    with zipfile.ZipFile(output, "r") as zf:
        chapter = etree.fromstring(zf.read("EPUB/c1.xhtml"))
        link = chapter.xpath(
            '//*[local-name()="link" and @id="publisher-head-icon"]')
        assert len(link) == 1
        assert link[0].get("rel") == "icon"

    assert hashlib.sha256(source.read_bytes()).hexdigest() == original_hash
    assert validate_epub(output, source_epub_path=source).ok


def test_layout_export_upgrades_epub2_package_metadata_nav_and_xhtml(tmp_path):
    source = tmp_path / "legacy_bilingual.epub"
    build_bilingual_epub(source)

    # Exercise the common EPUB 2 -> EbookLib EPUB 3 write path, including the
    # metadata attributes and old XHTML head markup that EbookLib preserves.
    temporary = tmp_path / ".legacy-source.tmp.epub"
    with zipfile.ZipFile(source, "r") as original, zipfile.ZipFile(
        temporary, "w"
    ) as rewritten:
        for info in original.infolist():
            data = original.read(info.filename)
            if info.filename == "EPUB/content.opf":
                package = etree.fromstring(data)
                package.set("version", "2.0")
                package.attrib.pop("prefix", None)
                metadata = package.find("{*}metadata")
                identifier = metadata.find("{*}identifier")
                identifier.set("{%s}scheme" % epub.NAMESPACES["OPF"], "URI")
                creator = metadata.find("{*}creator")
                if creator is None:
                    creator = etree.SubElement(
                        metadata, "{%s}creator" % epub.NAMESPACES["DC"]
                    )
                    creator.text = "Test Author"
                creator.set("{%s}file-as" % epub.NAMESPACES["OPF"], "Author, Test")
                creator.set("{%s}role" % epub.NAMESPACES["OPF"], "aut")
                language = metadata.find("{*}language")
                language.set(
                    "{http://www.w3.org/2001/XMLSchema-instance}type",
                    "dcterms:RFC4646",
                )
                for value, event in (("2000-01-01", "publication"),
                                     ("2026-01-02", "conversion")):
                    date = etree.SubElement(metadata, "{%s}date" % epub.NAMESPACES["DC"])
                    date.set("{%s}event" % epub.NAMESPACES["OPF"], event)
                    date.text = value
                manifest = package.find("{*}manifest")
                for item in list(manifest):
                    if item.get("properties") == "nav":
                        manifest.remove(item)
                spine = package.find("{*}spine")
                for itemref in list(spine):
                    if itemref.get("idref") == "nav":
                        spine.remove(itemref)
                data = etree.tostring(
                    package, encoding="utf-8", xml_declaration=True
                )
            elif info.filename == "EPUB/nav.xhtml":
                continue
            elif info.filename == "EPUB/c1.xhtml":
                data = data.replace(
                    b"<html ",
                    b'<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.1//EN" '
                    b'"http://www.w3.org/TR/xhtml11/DTD/xhtml11.dtd">\n<html ',
                    1,
                ).replace(
                    b"<head>",
                    b'<head><meta http-equiv="Content-Style-Type" '
                    b'content="text/css"/>',
                    1,
                )
            rewritten.writestr(info, data)
    temporary.replace(source)

    book = _read_epub_safe(str(source))
    output = tmp_path / "legacy-upgraded.epub"
    _write_epub_raw(output, book, {})
    with zipfile.ZipFile(output, "r") as zf:
        package = etree.fromstring(zf.read("EPUB/content.opf"))
        ns = {"opf": epub.NAMESPACES["OPF"], "dc": epub.NAMESPACES["DC"]}
        metadata = package.find("opf:metadata", ns)
        assert package.get("version") == "3.0"
        assert len(metadata.findall("dc:date", ns)) == 1
        assert metadata.find("opf:meta[@property='dcterms:date']", ns).text == "2026-01-02"
        creator = metadata.find("dc:creator", ns)
        assert creator.get("{%s}file-as" % epub.NAMESPACES["OPF"]) is None
        file_as = metadata.find("opf:meta[@property='file-as']", ns)
        assert file_as.get("refines") == "#" + creator.get("id")
        assert file_as.text == "Author, Test"
        role = metadata.find("opf:meta[@property='role']", ns)
        assert role.get("refines") == "#" + creator.get("id")
        assert role.get("scheme") == "marc:relators"
        assert role.text == "aut"
        assert not any(
            etree.QName(name).namespace in {
                epub.NAMESPACES["OPF"],
                "http://www.w3.org/2001/XMLSchema-instance",
            }
            for element in metadata.findall("dc:*", ns)
            for name in element.attrib
        )
        nav_items = package.xpath(
            "//opf:manifest/opf:item[contains(concat(' ', @properties, ' '), ' nav ')]",
            namespaces=ns,
        )
        assert len(nav_items) == 1
        assert "EPUB/" + nav_items[0].get("href") in zf.namelist()
        identifier = metadata.find("dc:identifier", ns).text
        ncx = etree.fromstring(zf.read("EPUB/toc.ncx"))
        ncx_uid = next(node for node in ncx.iter() if node.get("name") == "dtb:uid")
        assert ncx_uid.get("content") == identifier

        chapter = etree.fromstring(zf.read("EPUB/c1.xhtml"))
        assert chapter.getroottree().docinfo.doctype == "<!DOCTYPE html>"
        assert not any(
            node.get("http-equiv", "").lower() == "content-style-type"
            for node in chapter.iter()
        )

    assert validate_epub(output, source_epub_path=source).ok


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


def test_layout_export_rejects_node_with_both_bilingual_classes(tmp_path):
    source = tmp_path / "sample_bilingual.epub"
    build_bilingual_epub(source, (
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>x</title></head><body>'
        '<div class="bilingual-source bilingual-translation">Both roles</div>'
        '<div class="bilingual-translation">译文</div>'
        '<div class="bilingual-source">Source</div></body></html>'
    ))
    before = source.read_bytes()

    try:
        layout_export.export_layout_epub(source, tmp_path, layout_settings())
    except layout_export.LayoutExportError as exc:
        assert exc.cause == "unknown_layout"
    else:
        raise AssertionError("node with both bilingual classes must be rejected")

    assert source.read_bytes() == before
    _assert_no_layout_artifacts(tmp_path)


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


def test_layout_export_skips_epubcheck_without_tools_and_stays_published(
        tmp_path, monkeypatch):
    """没有 Java/EPUBCheck 时跳过外部校验，内部校验照常，成品照常发布。"""
    source = tmp_path / "sample_bilingual.epub"
    build_bilingual_epub(source)
    before = source.read_bytes()
    monkeypatch.setattr(epubcheck_mod.shutil, "which", lambda name: None)

    def no_run(argv, **kwargs):
        raise AssertionError("EPUBCheck must not run without Java")

    monkeypatch.setattr(epubcheck_mod.subprocess, "run", no_run)

    result = layout_export.export_layout_epub(source, tmp_path, layout_settings())
    assert (tmp_path / result["name"]).is_file()
    assert source.read_bytes() == before
    assert result["epubcheck"] == {"available": False, "checked": False,
                                   "ok": None, "version": None,
                                   "source": None, "reason": "java_missing"}


def test_layout_export_reports_epubcheck_version_when_check_passes(tmp_path, monkeypatch):
    """可用且通过时报告版本/来源；warning-only 输出 + exit 0 锁定默认阈值语义。"""
    source = tmp_path / "sample_bilingual.epub"
    build_bilingual_epub(source)
    _stub_epubcheck_tools(tmp_path, monkeypatch, (
        'echo "WARNING(ACC-007): minor accessibility note" >&2\n'
        'exit 0\n'))

    result = layout_export.export_layout_epub(source, tmp_path, layout_settings())
    assert result["epubcheck"] == {"available": True, "checked": True, "ok": True,
                                   "version": "5.2.1", "source": "exe", "reason": ""}
    assert (tmp_path / result["name"]).is_file()


def test_layout_export_epubcheck_errors_abort_and_clean_up(tmp_path, monkeypatch):
    source = tmp_path / "sample_bilingual.epub"
    build_bilingual_epub(source)
    before = source.read_bytes()
    # $1 是被检文件绝对路径，模拟真实 EPUBCheck 把绝对路径写进消息的行为
    _stub_epubcheck_tools(tmp_path, monkeypatch, (
        'echo "ERROR(RSC-005): $1/OEBPS/c1.xhtml(3,1): Element bad is not allowed here" >&2\n'
        'echo "ERROR(OPF-048): $1: The EPUB contains zero rendered pages" >&2\n'
        'exit 1\n'))

    try:
        layout_export.export_layout_epub(source, tmp_path, layout_settings())
    except layout_export.LayoutExportError as exc:
        assert exc.cause == "epubcheck_failed"
        assert exc.issues[0]["code"] == "RSC-005"
        assert exc.issues[0]["file_name"] == "OEBPS/c1.xhtml"
        assert exc.issues[1]["file_name"] == "(package)"
        assert str(tmp_path) not in json.dumps(exc.issues)
    else:
        raise AssertionError("EPUBCheck errors must abort the export")
    assert source.read_bytes() == before
    _assert_no_layout_artifacts(tmp_path)


def test_layout_export_epubcheck_timeout_aborts_and_cleans_up(tmp_path, monkeypatch):
    source = tmp_path / "sample_bilingual.epub"
    build_bilingual_epub(source)
    before = source.read_bytes()
    _stub_epubcheck_tools(tmp_path, monkeypatch, 'sleep 5\nexit 0\n')
    monkeypatch.setattr(epubcheck_mod, "EPUBCHECK_TIMEOUT_SECONDS", 1)

    try:
        layout_export.export_layout_epub(source, tmp_path, layout_settings())
    except layout_export.LayoutExportError as exc:
        assert exc.cause == "epubcheck_error"
        assert "1 seconds" in str(exc)
    else:
        raise AssertionError("EPUBCheck timeout must abort the export")
    assert source.read_bytes() == before
    _assert_no_layout_artifacts(tmp_path)


@pytest.mark.parametrize("cause,status", [
    ("epubcheck_failed", 422),
    ("epubcheck_error", 500),
])
def test_layout_api_maps_epubcheck_causes(tmp_path, monkeypatch, cause, status):
    books = tmp_path / "books"
    books.mkdir()
    source = books / "sample_bilingual.epub"
    build_bilingual_epub(source)
    monkeypatch.setattr(server, "BOOKS_DIR", books)
    issues = [{"severity": "ERROR", "code": "RSC-005",
               "file_name": "OEBPS/c1.xhtml", "message": "Element bad"}]

    def fake_export(source_path, books_dir, settings):
        raise layout_export.LayoutExportError(
            "EPUBCheck reported 1 problem message(s) in the generated EPUB",
            cause=cause, issues=issues)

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
    response = asyncio.run(server.outputs_layout(server.LayoutExportPayload(
        name=source.name, settings=layout_settings())))
    result = json.loads(response.body)
    assert response.status_code == status
    assert result["ok"] is False and result["cause"] == cause
    assert result["issues"] == issues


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


def noto_settings(**changes):
    settings = layout_settings()
    settings["source"]["fontFamily"] = "noto-sans-sc"
    settings["translation"]["fontFamily"] = "noto-serif-sc"
    settings.update(changes)
    return settings


def test_layout_settings_accept_noto_families_and_backwards_compat_embed():
    normalized = layout_export.normalize_layout_settings(noto_settings())
    assert normalized["source"]["fontFamily"] == "noto-sans-sc"
    assert normalized["translation"]["fontFamily"] == "noto-serif-sc"
    # 历史保存的设置不含 embedFonts：缺省视为 False
    assert normalized["embedFonts"] is False
    assert layout_export.normalize_layout_settings(
        noto_settings(embedFonts=True))["embedFonts"] is True

    for bad in (noto_settings(embedFonts="yes"), noto_settings(embedFonts=None)):
        try:
            layout_export.normalize_layout_settings(bad)
        except layout_export.LayoutExportError as exc:
            assert exc.cause == "invalid_layout"
        else:
            raise AssertionError("non-bool embedFonts must be rejected")

    bad_font = noto_settings()
    bad_font["source"]["fontFamily"] = "noto-mono-sc"
    try:
        layout_export.normalize_layout_settings(bad_font)
    except layout_export.LayoutExportError as exc:
        assert exc.cause == "invalid_layout"
    else:
        raise AssertionError("unknown font family must be rejected")


def test_layout_css_maps_noto_families_and_only_emits_fontface_when_embedding():
    css = layout_export.build_layout_css(noto_settings())
    assert '"Noto Sans CJK SC", sans-serif' in css
    assert '"Noto Serif CJK SC", serif' in css
    assert "@font-face" not in css

    css = layout_export.build_layout_css(
        noto_settings(embedFonts=True),
        font_references={"noto-sans-sc": "fonts/NotoSansCJK-Regular-2.ttc"})
    assert css.count("@font-face") == 2
    assert 'url("../fonts/NotoSansCJK-Regular-2.ttc#NotoSansCJKsc-Regular")' in css
    assert 'url("../fonts/NotoSerifCJK-Regular.ttc#NotoSerifCJKsc-Regular")' in css
    assert css.count('format("collection")') == 2

    # 通用/系统字体即使开启嵌入也不产生 @font-face
    assert "@font-face" not in layout_export.build_layout_css(
        layout_settings(embedFonts=True))


def test_layout_export_without_embed_has_no_fonts_and_keeps_css_clean(tmp_path):
    source = tmp_path / "sample_bilingual.epub"
    build_bilingual_epub(source)
    original_hash = hashlib.sha256(source.read_bytes()).hexdigest()

    result = layout_export.export_layout_epub(source, tmp_path, noto_settings())
    output = tmp_path / result["name"]

    with zipfile.ZipFile(output) as bundle:
        assert not [name for name in bundle.namelist() if name.endswith(".ttc")]
    book = epub.read_epub(str(output))
    css = book.get_item_with_href("style/bilingual.css").get_content().decode("utf-8")
    assert "@font-face" not in css
    assert '"Noto Sans CJK SC", sans-serif' in css
    assert result["embedded_fonts"] == []
    assert result["embedded_fonts_size"] == 0
    assert hashlib.sha256(source.read_bytes()).hexdigest() == original_hash


def test_layout_export_embeds_selected_noto_fonts_byte_identically(tmp_path):
    source = tmp_path / "sample_bilingual.epub"
    build_bilingual_epub(source)
    original_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    settings = noto_settings(embedFonts=True)

    result = layout_export.export_layout_epub(source, tmp_path, settings)
    output = tmp_path / result["name"]

    assert [entry["family"] for entry in result["embedded_fonts"]] == [
        "Noto Sans CJK SC", "Noto Serif CJK SC"]
    assert all(entry["media_type"] == "font/collection"
               for entry in result["embedded_fonts"])
    assert result["embedded_fonts_size"] == sum(
        entry["size"] for entry in result["embedded_fonts"])
    # 来源文件字节不变
    assert hashlib.sha256(source.read_bytes()).hexdigest() == original_hash
    assert result["source_sha256"] == original_hash

    with zipfile.ZipFile(output) as bundle:
        for entry in result["embedded_fonts"]:
            bundled = layout_export.FONT_ASSET_DIR / Path(entry["file_name"]).name
            assert bundle.read(f"EPUB/{entry['file_name']}") == bundled.read_bytes()
        opf_name = next(name for name in bundle.namelist() if name.endswith(".opf"))
        opf_text = bundle.read(opf_name).decode("utf-8")
    assert 'media-type="font/collection"' in opf_text
    assert result["embedded_fonts"][0]["file_name"] in opf_text
    assert result["embedded_fonts"][1]["file_name"] in opf_text

    book = epub.read_epub(str(output))
    css = book.get_item_with_href("style/bilingual.css").get_content().decode("utf-8")
    assert 'url("../fonts/NotoSansCJK-Regular.ttc#NotoSansCJKsc-Regular")' in css
    assert 'url("../fonts/NotoSerifCJK-Regular.ttc#NotoSerifCJKsc-Regular")' in css
    assert css.count('format("collection")') == 2
    assert validate_epub(output, source_epub_path=source).ok


def test_layout_export_preserves_foreign_ttc_at_canonical_font_path(tmp_path):
    source = tmp_path / "sample_bilingual.epub"
    build_bilingual_epub(source)
    book = epub.read_epub(str(source))
    foreign_content = b"a different collection already owned by this publication"
    book.add_item(epub.EpubItem(
        uid="user-font",
        file_name="fonts/NotoSansCJK-Regular.ttc",
        media_type="font/collection",
        content=foreign_content,
    ))
    epub.write_epub(str(source), book)

    result = layout_export.export_layout_epub(
        source, tmp_path, noto_settings(embedFonts=True))
    output = tmp_path / result["name"]

    with zipfile.ZipFile(output) as bundle:
        assert bundle.read("EPUB/fonts/NotoSansCJK-Regular.ttc") == foreign_content
        assert bundle.read("EPUB/fonts/NotoSansCJK-Regular-2.ttc") == (
            layout_export.FONT_ASSET_DIR / "NotoSansCJK-Regular.ttc").read_bytes()
    book = epub.read_epub(str(output))
    css = book.get_item_with_href("style/bilingual.css").get_content().decode("utf-8")
    assert 'url("../fonts/NotoSansCJK-Regular-2.ttc#NotoSansCJKsc-Regular")' in css
    assert validate_epub(output, source_epub_path=source).ok


def test_layout_export_does_not_remove_user_owned_bundled_font(tmp_path):
    source = tmp_path / "sample_bilingual.epub"
    build_bilingual_epub(source)
    book = epub.read_epub(str(source))
    sans_bytes = (layout_export.FONT_ASSET_DIR / "NotoSansCJK-Regular.ttc").read_bytes()
    book.add_item(epub.EpubItem(
        uid="user-font",
        file_name="fonts/NotoSansCJK-Regular.ttc",
        media_type="font/collection",
        content=sans_bytes,
    ))
    epub.write_epub(str(source), book)

    first = layout_export.export_layout_epub(
        source, tmp_path, noto_settings(embedFonts=True))
    embedded_output = tmp_path / first["name"]
    second = layout_export.export_layout_epub(
        embedded_output, tmp_path, noto_settings())
    output = tmp_path / second["name"]

    with zipfile.ZipFile(output) as bundle:
        assert bundle.read("EPUB/fonts/NotoSansCJK-Regular.ttc") == sans_bytes
        assert not any(name.endswith("NotoSerifCJK-Regular.ttc")
                       for name in bundle.namelist())
    assert second["embedded_fonts"] == []


def test_layout_export_embed_with_generic_fonts_adds_nothing(tmp_path):
    source = tmp_path / "sample_bilingual.epub"
    build_bilingual_epub(source)

    result = layout_export.export_layout_epub(
        source, tmp_path, layout_settings(embedFonts=True))
    output = tmp_path / result["name"]

    with zipfile.ZipFile(output) as bundle:
        assert not [name for name in bundle.namelist() if name.endswith(".ttc")]
    book = epub.read_epub(str(output))
    css = book.get_item_with_href("style/bilingual.css").get_content().decode("utf-8")
    assert "@font-face" not in css
    assert result["embedded_fonts"] == []


def test_layout_export_drops_stale_embedded_fonts_when_embedding_disabled(tmp_path):
    """对已嵌入字体的排版成果再做一次不嵌入的重排：字体项与 @font-face 一并移除。"""
    source = tmp_path / "sample_bilingual.epub"
    build_bilingual_epub(source)
    settings = noto_settings()
    settings["source"]["fontFamily"] = "noto-sans-sc"
    settings["translation"]["fontFamily"] = "noto-sans-sc"
    first = layout_export.export_layout_epub(source, tmp_path, noto_settings(embedFonts=True))
    embedded_output = tmp_path / first["name"]
    with zipfile.ZipFile(embedded_output) as bundle:
        assert any(name.endswith("NotoSansCJK-Regular.ttc")
                   for name in bundle.namelist())

    second = layout_export.export_layout_epub(embedded_output, tmp_path, settings)
    re_export = tmp_path / second["name"]

    with zipfile.ZipFile(re_export) as bundle:
        assert not [name for name in bundle.namelist() if name.endswith(".ttc")]
    book = epub.read_epub(str(re_export))
    css = book.get_item_with_href("style/bilingual.css").get_content().decode("utf-8")
    assert "@font-face" not in css
    assert '"Noto Sans CJK SC", sans-serif' in css
    assert second["embedded_fonts"] == []
    assert validate_epub(re_export, source_epub_path=embedded_output).ok


def test_layout_export_reuses_own_font_across_conflicted_reruns(tmp_path):
    """canonical 被用户项占用时，重复排版复用 -2 旁路名，不再累加 -3/-4。"""
    source = tmp_path / "sample_bilingual.epub"
    build_bilingual_epub(source)
    foreign_content = b"user-owned collection that happens to sit on the canonical path"
    book = epub.read_epub(str(source))
    book.add_item(epub.EpubItem(
        uid="user-font",
        file_name="fonts/NotoSansCJK-Regular.ttc",
        media_type="font/collection",
        content=foreign_content,
    ))
    epub.write_epub(str(source), book)

    settings = noto_settings(embedFonts=True)
    settings["translation"]["fontFamily"] = "noto-sans-sc"
    sans_size = (layout_export.FONT_ASSET_DIR / "NotoSansCJK-Regular.ttc").stat().st_size
    expected_payload = {
        "family": "Noto Sans CJK SC",
        "file_name": "fonts/NotoSansCJK-Regular-2.ttc",
        "size": sans_size,
        "media_type": "font/collection",
    }

    first = layout_export.export_layout_epub(source, tmp_path, settings)
    first_output = tmp_path / first["name"]
    assert first["embedded_fonts"] == [expected_payload]

    second = layout_export.export_layout_epub(first_output, tmp_path, settings)
    output = tmp_path / second["name"]

    assert second["embedded_fonts"] == [expected_payload]
    assert second["embedded_fonts_size"] == sans_size
    with zipfile.ZipFile(output) as bundle:
        ttc_names = sorted(name for name in bundle.namelist()
                           if name.endswith(".ttc"))
        assert ttc_names == ["EPUB/fonts/NotoSansCJK-Regular-2.ttc",
                             "EPUB/fonts/NotoSansCJK-Regular.ttc"]
        assert bundle.read("EPUB/fonts/NotoSansCJK-Regular.ttc") == foreign_content
        assert bundle.read("EPUB/fonts/NotoSansCJK-Regular-2.ttc") == (
            layout_export.FONT_ASSET_DIR / "NotoSansCJK-Regular.ttc").read_bytes()
    book = epub.read_epub(str(output))
    css = book.get_item_with_href("style/bilingual.css").get_content().decode("utf-8")
    assert css.count("@font-face") == 1
    assert 'url("../fonts/NotoSansCJK-Regular-2.ttc#NotoSansCJKsc-Regular")' in css
    own_ids = [entry.id for entry in book.get_items()
               if str(entry.id).startswith("mollibrary-font")]
    assert own_ids == ["mollibrary-font"]
    assert validate_epub(output, source_epub_path=first_output).ok


def test_layout_export_switching_to_subset_keeps_only_selected_own_fonts(tmp_path):
    """双字体嵌入后再改为仅 Sans 且保持嵌入：未选中的自有 Serif 被清除。"""
    source = tmp_path / "sample_bilingual.epub"
    build_bilingual_epub(source)
    first = layout_export.export_layout_epub(
        source, tmp_path, noto_settings(embedFonts=True))
    embedded_output = tmp_path / first["name"]
    assert [entry["family"] for entry in first["embedded_fonts"]] == [
        "Noto Sans CJK SC", "Noto Serif CJK SC"]

    sans_only = noto_settings(embedFonts=True)
    sans_only["translation"]["fontFamily"] = "noto-sans-sc"
    sans_size = (layout_export.FONT_ASSET_DIR / "NotoSansCJK-Regular.ttc").stat().st_size

    second = layout_export.export_layout_epub(embedded_output, tmp_path, sans_only)
    output = tmp_path / second["name"]

    assert second["embedded_fonts"] == [{
        "family": "Noto Sans CJK SC",
        "file_name": "fonts/NotoSansCJK-Regular.ttc",
        "size": sans_size,
        "media_type": "font/collection",
    }]
    assert second["embedded_fonts_size"] == sans_size
    with zipfile.ZipFile(output) as bundle:
        ttc_names = [name for name in bundle.namelist() if name.endswith(".ttc")]
        assert ttc_names == ["EPUB/fonts/NotoSansCJK-Regular.ttc"]
        assert bundle.read(ttc_names[0]) == (
            layout_export.FONT_ASSET_DIR / "NotoSansCJK-Regular.ttc").read_bytes()
    book = epub.read_epub(str(output))
    css = book.get_item_with_href("style/bilingual.css").get_content().decode("utf-8")
    assert css.count("@font-face") == 1
    assert "NotoSerifCJK" not in css
    assert validate_epub(output, source_epub_path=embedded_output).ok
