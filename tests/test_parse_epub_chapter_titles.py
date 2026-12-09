# -*- coding: utf-8 -*-
"""parse_epub 章节标题（TOC 匹配）回归测试。

历史缺陷（用户真实书复现）：Translation Studio 章节选择器里全部章节
标题都显示成整书标题——各章节文档的 XHTML <title> 均为书名且无 h1-h3，
旧逻辑回退到 <title>，把书名冒充了每个章节名。

本文件验证（全部合成 EPUB，不含任何用户书籍内容）：
* 章节标题优先取 TOC（nav/NCX）对应条目的真实标题；
* TOC href 指向带 #fragment 的嵌套章节（Section 下的子条目）仍能匹配；
* 相对 href（nav 与 OPF 不同目录）与百分号编码 href（%20）正常解码匹配；
* 同一文档被多个 TOC 条目指向时取首个（章级标题，非文内锚点条目）；
* TOC 未覆盖的文档：有 h1-h3 用 heading；<title> 与书名不同则用之；
  否则回退章节文件名 stem——绝不把整书标题冒充章节名；
* chapters[].file_name 与 manifest href（unquote 后）逐字一致
  （该值是章节选择/only_filelist 的文件值，不允许被本修复改变）；
* EPUB2（NCX，无 nav）路径：raw src 含 fragment 亦可匹配。

不联网、不起完整 WebUI app；/api/books/toc 只挂载生产路由处理函数。
"""

from __future__ import annotations

import sys
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
for _p in (str(ROOT), str(HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from webui import server  # noqa: E402

BOOK_TITLE = "Sample Anthology"
CONTAINER_XML = '''<?xml version="1.0" encoding="UTF-8"?>
<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">
  <rootfiles><rootfile full-path="OPS/content.opf"
    media-type="application/oebps-package+xml"/></rootfiles>
</container>'''


def _doc(title_tag: str, body: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>'
        + title_tag
        + "</title></head><body>"
        + body
        + "</body></html>"
    )


def build_nav_epub(path: Path) -> Path:
    """EPUB3：nav 在 Text/ 子目录（OPF 在 OPS/），章节 <title> 全部重复书名。

    TOC 覆盖 ch01/ch02/附录；guide/colophon/backmatter 与 nav 自身不在 TOC。
    """
    opf = f'''<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="book-id">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="book-id">urn:uuid:parse-epub-titles-fixture</dc:identifier>
    <dc:title>{BOOK_TITLE}</dc:title>
    <dc:creator>Sample Editor</dc:creator>
    <dc:language>en</dc:language>
  </metadata>
  <manifest>
    <item id="nav" href="Text/nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>
    <item id="ch01" href="Text/ch01.xhtml" media-type="application/xhtml+xml"/>
    <item id="ch02" href="Text/ch02.xhtml" media-type="application/xhtml+xml"/>
    <item id="apx" href="Text/Appendix%20Notes.xhtml" media-type="application/xhtml+xml"/>
    <item id="guide" href="Text/guide.xhtml" media-type="application/xhtml+xml"/>
    <item id="colophon" href="Text/colophon.xhtml" media-type="application/xhtml+xml"/>
    <item id="back" href="Text/backmatter.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine>
    <itemref idref="nav"/><itemref idref="ch01"/><itemref idref="ch02"/>
    <itemref idref="apx"/><itemref idref="guide"/><itemref idref="colophon"/>
    <itemref idref="back"/>
  </spine>
</package>'''
    # href 相对 nav 自身（Text/）而非 OPF 所在的 OPS/
    nav = f'''<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">
<head><title>{BOOK_TITLE}</title></head>
<body><nav epub:type="toc"><ol>
  <li><a href="ch01.xhtml">Chapter One: Departures</a></li>
  <li><span>Part Two</span><ol>
    <li><a href="ch02.xhtml#scene-two">Chapter Two: Crossings</a></li>
  </ol></li>
  <li><a href="Appendix%20Notes.xhtml">Appendix: Notes on the Tales</a></li>
  <li><a href="ch01.xhtml#recap">Recap of Chapter One</a></li>
</ol></nav></body>
</html>'''
    with ZipFile(path, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip", compress_type=ZIP_STORED)
        zf.writestr("META-INF/container.xml", CONTAINER_XML)
        zf.writestr("OPS/content.opf", opf)
        zf.writestr("OPS/Text/nav.xhtml", nav)
        zf.writestr("OPS/Text/ch01.xhtml", _doc(
            BOOK_TITLE,
            '<p id="recap">The travellers packed their bags at dawn.</p>'
            "<p>Another paragraph follows here.</p>",
        ))
        zf.writestr("OPS/Text/ch02.xhtml", _doc(
            BOOK_TITLE,
            '<p id="scene-two">The ferry crossed the narrow strait.</p>'
            "<p>Waves struck the hull without pause.</p>",
        ))
        zf.writestr("OPS/Text/Appendix Notes.xhtml", _doc(
            BOOK_TITLE,
            "<p>These notes gather sources for every tale.</p>",
        ))
        zf.writestr("OPS/Text/guide.xhtml", _doc(
            BOOK_TITLE,
            "<h2>How to Read This Anthology</h2><p>Begin anywhere you like.</p>",
        ))
        zf.writestr("OPS/Text/colophon.xhtml", _doc(
            "Colophon",
            "<p>Set in a small town far away.</p>",
        ))
        zf.writestr("OPS/Text/backmatter.xhtml", _doc(
            BOOK_TITLE,
            "<p>The end of the matter.</p>",
        ))
    return path


def build_ncx_epub(path: Path) -> Path:
    """EPUB2：无 nav，仅 NCX；NCX src 原样保留（含 fragment），章节 <title> 重复书名。"""
    opf = '''<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="book-id">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="book-id">urn:uuid:parse-epub-ncx-fixture</dc:identifier>
    <dc:title>NCX Sample Book</dc:title>
    <dc:language>en</dc:language>
  </metadata>
  <manifest>
    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
    <item id="ch01" href="Text/ch01.xhtml" media-type="application/xhtml+xml"/>
    <item id="ch02" href="Text/ch02.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine toc="ncx"><itemref idref="ch01"/><itemref idref="ch02"/></spine>
</package>'''
    ncx = '''<?xml version="1.0" encoding="UTF-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
  <head><meta name="dtb:uid" content="urn:uuid:parse-epub-ncx-fixture"/></head>
  <docTitle><text>NCX Sample Book</text></docTitle>
  <navMap>
    <navPoint id="np1" playOrder="1">
      <navLabel><text>Chapter One: NCX Path</text></navLabel>
      <content src="Text/ch01.xhtml"/>
    </navPoint>
    <navPoint id="np2" playOrder="2">
      <navLabel><text>Chapter Two: NCX Fragment</text></navLabel>
      <content src="Text/ch02.xhtml#scene-two"/>
    </navPoint>
  </navMap>
</ncx>'''
    with ZipFile(path, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip", compress_type=ZIP_STORED)
        zf.writestr("META-INF/container.xml", CONTAINER_XML)
        zf.writestr("OPS/content.opf", opf)
        zf.writestr("OPS/toc.ncx", ncx)
        zf.writestr("OPS/Text/ch01.xhtml", _doc(
            "NCX Sample Book",
            "<p>The first tale begins here.</p>",
        ))
        zf.writestr("OPS/Text/ch02.xhtml", _doc(
            "NCX Sample Book",
            '<p id="scene-two">The second tale begins here.</p>',
        ))
    return path


EXPECTED_NAV_TITLES = {
    "Text/nav.xhtml": "nav",
    "Text/ch01.xhtml": "Chapter One: Departures",
    "Text/ch02.xhtml": "Chapter Two: Crossings",
    "Text/Appendix Notes.xhtml": "Appendix: Notes on the Tales",
    "Text/guide.xhtml": "How to Read This Anthology",
    "Text/colophon.xhtml": "Colophon",
    "Text/backmatter.xhtml": "backmatter",
}


def test_nav_titles_win_over_duplicated_xhtml_titles(tmp_path):
    info = server.parse_epub(build_nav_epub(tmp_path / "nav.epub"))

    assert info["title"] == BOOK_TITLE
    chapters = {c["file_name"]: c for c in info["chapters"]}

    # file_name（章节选择 / only_filelist 的文件值）逐字不变
    assert set(chapters) == set(EXPECTED_NAV_TITLES)
    assert all(isinstance(c["paragraphs"], int) for c in chapters.values())

    # TOC 命中的章节：标题取目录条目，即使 <title> 全部重复整书标题
    assert chapters["Text/ch01.xhtml"]["title"] == "Chapter One: Departures"
    assert chapters["Text/ch02.xhtml"]["title"] == "Chapter Two: Crossings"
    assert chapters["Text/Appendix Notes.xhtml"]["title"] == (
        "Appendix: Notes on the Tales"
    )

    # 嵌套 TOC 条目（Section 下的 #fragment 链接）与百分号编码 href 均已匹配；
    # 同一文档多个条目（ch01 另有 #recap）取 TOC 顺序首个
    assert BOOK_TITLE not in {
        chapters["Text/ch01.xhtml"]["title"],
        chapters["Text/ch02.xhtml"]["title"],
        chapters["Text/Appendix Notes.xhtml"]["title"],
    }

    # 无 TOC 覆盖的文档按优先级回退：heading > 不同的 <title> > 文件名 stem，
    # 且绝不回退到重复的整书标题
    assert chapters["Text/guide.xhtml"]["title"] == "How to Read This Anthology"
    assert chapters["Text/colophon.xhtml"]["title"] == "Colophon"
    assert chapters["Text/backmatter.xhtml"]["title"] == "backmatter"
    assert chapters["Text/nav.xhtml"]["title"] == "nav"
    for fn in ("Text/guide.xhtml", "Text/backmatter.xhtml", "Text/nav.xhtml"):
        assert chapters[fn]["title"].casefold() != BOOK_TITLE.casefold()

    # toc 树本身不被改写（嵌套 Section 保留层级，两条 ch01 条目均在）
    assert [e["title"] for e in info["toc"]] == [
        "Chapter One: Departures",
        "Part Two",
        "Appendix: Notes on the Tales",
        "Recap of Chapter One",
    ]
    assert info["toc"][0]["href"] == "Text/ch01.xhtml"
    assert info["toc"][1]["children"] == [
        {"title": "Chapter Two: Crossings",
         "href": "Text/ch02.xhtml#scene-two", "children": []}
    ]


def test_ncx_src_with_fragment_matches_chapters(tmp_path):
    info = server.parse_epub(build_ncx_epub(tmp_path / "ncx.epub"))

    chapters = {c["file_name"]: c for c in info["chapters"]}
    assert set(chapters) == {"Text/ch01.xhtml", "Text/ch02.xhtml"}
    assert chapters["Text/ch01.xhtml"]["title"] == "Chapter One: NCX Path"
    # NCX raw src 带 #fragment 仍能按文档路径匹配
    assert chapters["Text/ch02.xhtml"]["title"] == "Chapter Two: NCX Fragment"
    for c in chapters.values():
        assert c["title"] != "NCX Sample Book"


@pytest.fixture
def toc_api(tmp_path, monkeypatch):
    books = tmp_path / "books"
    books.mkdir()
    monkeypatch.setattr(server, "BOOKS_DIR", books)
    monkeypatch.setattr(server, "_COVER_CACHE_DIR", tmp_path / "covers")
    app = FastAPI()
    app.add_api_route("/api/books/toc", server.book_toc, methods=["GET"])
    with TestClient(app) as client:
        yield books, client


def test_books_toc_endpoint_returns_fixed_titles_and_stable_file_values(
    toc_api,
):
    books, client = toc_api
    src = build_nav_epub(books.parent / "src-titles.epub")
    (books / "titles.epub").write_bytes(src.read_bytes())

    response = client.get("/api/books/toc", params={"name": "titles.epub"})
    assert response.status_code == 200, response.text
    info = response.json()

    chapters = {c["file_name"]: c for c in info["chapters"]}
    assert set(chapters) == set(EXPECTED_NAV_TITLES)
    assert {c["title"] for c in chapters.values()} == set(EXPECTED_NAV_TITLES.values())
