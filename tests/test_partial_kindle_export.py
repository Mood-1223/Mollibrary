# -*- coding: utf-8 -*-
"""局部章节试译 EPUB → AZW3/MOBI 导出的离线与真机回归测试。

历史缺陷：--only_filelist 双语 EPUB 为满足 EPUBCheck 把内部链接闭包里的
未选文档以 linear="no" 挂进 spine；Calibre 转 AZW3 时把它们拍平进线性
阅读流，未选章节的原文正文出现在 Kindle 成品里（回转 EPUB 可见原书
Chapter 6-23 等）。

本文件验证：
* 写侧：局部试译产物在 manifest 携带 mollibrary-partial-translation 标记
  （JSON 资源项，记录选中章节文件名）；完整书不带标记；整书重译不继承
  旧标记；标记经 ebooklib 重读重写（layout_export 的路径）不损坏；
  origin book 对象与源文件字节不被改写。
* 读侧：build_partial_kindle_input 只保留选中章节 + nav/封面 + 资源；
  被移除文档的 <a>/<area> 入链去掉 href 但保留锚文本；同页锚点、外部
  链接、资源链接、图片/CSS/字体/NCX 原样保留；OPF manifest/spine/guide
  同步裁剪；源文件哈希不变。例外：选中章节直接引用、目标元素带明确
  脚注/尾注语义（epub:type=footnote/endnote、role=doc-footnote/doc-endnote、
  noteref 配对）的文档连同正文与回链保留（不做传递闭包），仅引用侧
  noteref 标记不足以保留；标记为空/章节名映射不到 manifest+spine 时
  结构化失败（fail-closed），绝不回退整本书。
* 端点：/api/outputs/export 对带标记 EPUB 的 azw3/mobi 走专用临时输入
  （转换后清理、失败不留半成品）；无标记 EPUB 与其它格式维持原行为；
  空选择/坏引用直接拒绝，ebook-convert 不启动。
* 真机（@pytest.mark.calibre，无 Calibre 自动跳过）：AZW3 回转 EPUB 不含
  未选章节正文、TOC 只指向选中内容、脚注正文保留；无标记完整书行为
  不变（对照证明缺陷确实来自 Calibre 对 linear="no" 的拍平）。

不联网：翻译模型由确定性 FakeModel 顶替；Calibre 用例只在真机跑。
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from ebooklib import epub

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
for _p in (str(ROOT), str(HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from book_maker import partial_export as pe
from book_maker.loader.epub_loader import EPUBBookLoader

# ---------------------------------------------------------------------------
# 测试素材
# ---------------------------------------------------------------------------

import base64

PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ"
    "AAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)

# 每章一句哨兵句：选中（保留）/ 未选与依赖（Kindle 输入必须消失）
SENT_C1 = "Apple blossom opened in the orchard at dawn."
SENT_C2 = "Blue whales migrate across the open ocean."
SENT_NOTES = "Curious notes about the migrating whales."
SENT_FN2 = "Pairing note kept through ARIA semantics."
SENT_TOC = "Detailed contents of the whole volume."
SENT_C6 = "Extra chapter that nobody selected."

SELECTED_DOCS = ("text/c1.xhtml", "text/c2.xhtml")


def _chapter(book, uid, file_name, title, body_html):
    ch = epub.EpubHtml(title=title, file_name=file_name, lang="en", uid=uid)
    ch.content = (
        '<html xmlns="http://www.w3.org/1999/xhtml" '
        'xmlns:epub="http://www.idpf.org/2007/ops"><head><title>'
        + title
        + "</title></head><body>"
        + body_html
        + "</body></html>"
    )
    book.add_item(ch)
    return ch


def build_marked_bilingual(path, *, marked=True, with_cover_meta=False):
    """合成一本仿 --only_filelist 产物的双语 EPUB。

    * c1/c2 为用户选中章节（spine linear=yes），带图片、CSS、字体引用；
    * notes/tocpage/c6 是链接依赖或未选章节（spine linear=no）——正是
      Calibre 会拍平进 Kindle 线性阅读流的对象；其中 notes 带明确脚注
      语义（epub:type=footnote / role=doc-footnote），必须随选中章节一起
      进 Kindle 输入，tocpage 的 fragment 锚点无任何脚注语义，仍要排除；
    * nav 由 book.toc 生成（只含选中章节），NCX 同源；
    * marked=False 时不含包级标记（对照：完整书/普通 EPUB）。
    """
    book = epub.EpubBook()
    book.set_identifier("mollibrary-partial-sample")
    book.set_title("Partial Sample")
    book.set_language("en")

    book.add_item(epub.EpubItem(
        uid="book-css", file_name="style/book.css", media_type="text/css",
        content=b"@font-face { font-family: 'F'; src: url('../fonts/f.woff'); }"
                b"body { color: black; }",
    ))
    book.add_item(epub.EpubItem(
        uid="book-font", file_name="fonts/f.woff", media_type="font/woff",
        content=b"\x77OFF\x00fake",
    ))
    book.add_item(epub.EpubImage(uid="pic", file_name="images/pic.png",
                                 content=PNG_1PX))

    c1 = _chapter(
        book, "c1", "text/c1.xhtml", "Chapter One",
        "<p>" + SENT_C1 + "</p>"
        '<img src="../images/pic.png" alt="pic"/>'
        '<p>Go to <a href="c2.xhtml">chapter two</a>; '
        '<a href="tocpage.xhtml#d1">detailed contents</a> are available; '
        '<a href="https://example.com/out">outside</a>; '
        '<a href="#here">same page</a>; '
        '<a href="../images/pic.png">the picture</a>. '
        '<span id="here">anchor target</span></p>',
    )
    c2 = _chapter(
        book, "c2", "text/c2.xhtml", "Chapter Two",
        "<p>" + SENT_C2 + "</p>"
        '<p>Soon<sup><a epub:type="noteref" href="notes.xhtml#fn1">1</a>'
        "</sup> gone.</p>"
        '<p>Pair<sup><a role="doc-noteref" href="notes.xhtml#fn2">2</a>'
        "</sup> too.</p>",
    )
    notes = _chapter(
        book, "notes", "text/notes.xhtml", "Notes",
        '<p id="fn1" epub:type="footnote">' + SENT_NOTES + "</p>"
        '<p id="fn2" role="doc-footnote">' + SENT_FN2 + "</p>"
        '<p><a href="c2.xhtml">Back</a></p>'
        '<p>Compare <a href="c6.xhtml">the far chapter</a> directly.</p>',
    )
    tocpage = _chapter(
        book, "tocpage", "text/tocpage.xhtml", "Contents",
        '<p id="d1">' + SENT_TOC + "</p>"
        '<p><a href="c6.xhtml">Far chapter</a></p>',
    )
    c6 = _chapter(
        book, "c6", "text/c6.xhtml", "Chapter Six",
        "<p>" + SENT_C6 + "</p>",
    )

    book.toc = [
        epub.Link("text/c1.xhtml", "Chapter One", "c1l"),
        epub.Link("text/c2.xhtml", "Chapter Two", "c2l"),
    ]
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = [c1, c2, (notes, "no"), (tocpage, "no"), (c6, "no")]

    if with_cover_meta:
        _chapter(
            book, "coverdoc", "text/cover.xhtml", "Cover",
            '<p><img src="../images/pic.png" alt="cover"/></p>',
        )
        book.add_metadata(None, "meta", None,
                          {"name": "cover", "content": "coverdoc"})

    if marked:
        book.add_item(epub.EpubItem(
            uid=pe.PARTIAL_MARKER_ITEM_ID,
            file_name=pe.PARTIAL_MARKER_FILE_NAME,
            media_type=pe.PARTIAL_MARKER_MEDIA_TYPE,
            content=pe.marker_payload(SELECTED_DOCS),
        ))

    epub.write_epub(str(path), book, {})
    return path


def zip_names(zf):
    return set(zf.namelist())


def zip_docs(zf):
    return {n for n in zf.namelist()
            if n.lower().endswith((".xhtml", ".html", ".htm"))}


def zip_doc_text(zf, name):
    return BeautifulSoup(zf.read(name), "html.parser").get_text()


def marker_payload_bytes(selected):
    return json.dumps(
        {"schema": pe.PARTIAL_MARKER_SCHEMA, "selected": selected},
        ensure_ascii=False).encode("utf-8")


def rebuild_with_marker(src, payload, dest):
    """把 src 的标记资源内容替换成 payload 后重打包到 dest。"""
    with zipfile.ZipFile(src) as zf:
        members = {i.filename: zf.read(i.filename) for i in zf.infolist()}
    members["EPUB/" + pe.PARTIAL_MARKER_FILE_NAME] = payload
    with zipfile.ZipFile(dest, "w") as out:
        for name, data in members.items():
            out.writestr(name, data)
    return dest


# ---------------------------------------------------------------------------
# 写侧：loader 产物的包级标记
# ---------------------------------------------------------------------------


class FakeModel:
    def __init__(self, key, language, **kwargs):
        self.language = language
        self.glossary = None
        self.calls = 0

    def translate(self, text, *args, **kwargs):
        self.calls += 1
        return "ZH:" + text

    def translate_list(self, text_list, *args, **kwargs):
        return [self.translate(getattr(t, "text", t)) for t in text_list]

    def set_glossary(self, terms):
        self.glossary = terms or None

    def build_glossary_block(self, text):
        return ""


def make_loader(src, only_filelist=""):
    loader = EPUBBookLoader(str(src), FakeModel, "key", False,
                            "simplified chinese")
    loader.only_filelist = only_filelist
    return loader


def manifest_hrefs(zf):
    import posixpath
    from lxml import etree

    opf = next(n for n in zf.namelist() if n.endswith(".opf"))
    root = etree.fromstring(
        zf.read(opf), parser=etree.XMLParser(resolve_entities=False,
                                             no_network=True))
    base = posixpath.dirname(opf)
    return [
        posixpath.normpath(posixpath.join(base, el.get("href")))
        for el in root.iter() if etree.QName(el).localname == "item"
    ]


def test_partial_bilingual_carries_marker_with_selected_docs(tmp_path):
    src = build_marked_bilingual(tmp_path / "sample.epub", marked=False)
    src_bytes = src.read_bytes()
    loader = make_loader(src, "text/c2.xhtml")
    loader.make_bilingual_book()

    output = tmp_path / "sample_bilingual.epub"
    assert output.is_file()
    assert loader.last_validation_report.ok, \
        loader.last_validation_report.summary()
    with zipfile.ZipFile(output) as zf:
        assert "EPUB/" + pe.PARTIAL_MARKER_FILE_NAME in zip_names(zf)
        payload = json.loads(
            zf.read("EPUB/" + pe.PARTIAL_MARKER_FILE_NAME).decode("utf-8"))
        assert payload["schema"] == pe.PARTIAL_MARKER_SCHEMA
        assert payload["selected"] == ["text/c2.xhtml"]
    # 读侧 API 也能读回来
    assert pe.read_partial_selection(output) == ["text/c2.xhtml"]
    # 源文件字节不动；origin book 内存对象不带标记项
    assert src.read_bytes() == src_bytes
    assert not [
        i for i in loader.origin_book.get_items()
        if getattr(i, "id", None) == pe.PARTIAL_MARKER_ITEM_ID
    ]


def test_full_book_has_no_marker(tmp_path):
    """完整书（不带 --only_filelist）不得被误判为局部试译。"""
    src = build_marked_bilingual(tmp_path / "sample.epub", marked=False)
    loader = make_loader(src)
    loader.make_bilingual_book()
    output = tmp_path / "sample_bilingual.epub"
    assert output.is_file()
    assert pe.read_partial_selection(output) is None
    with zipfile.ZipFile(output) as zf:
        assert "EPUB/" + pe.PARTIAL_MARKER_FILE_NAME not in zip_names(zf)


def test_full_retranslate_drops_stale_marker(tmp_path):
    """带标记的双语 EPUB 整书重译：新产物不得继承旧章节集合的标记。"""
    partial_src = build_marked_bilingual(tmp_path / "marked.epub",
                                         marked=True)
    loader = make_loader(partial_src)
    loader.make_bilingual_book()
    full_out = tmp_path / "marked_bilingual.epub"
    assert full_out.is_file()
    assert pe.read_partial_selection(full_out) is None


def test_marker_survives_ebooklib_roundtrip(tmp_path):
    """layout_export 的重读重写路径（ebooklib read→write）不得损坏标记。"""
    src = build_marked_bilingual(tmp_path / "sample.epub", marked=False)
    loader = make_loader(src, "text/c2.xhtml")
    loader.make_bilingual_book()
    output = tmp_path / "sample_bilingual.epub"

    book = epub.read_epub(str(output))
    repacked = tmp_path / "repacked.epub"
    epub.write_epub(str(repacked), book, {})
    assert pe.read_partial_selection(repacked) == ["text/c2.xhtml"]


# ---------------------------------------------------------------------------
# 读侧：Kindle 专用输入构建
# ---------------------------------------------------------------------------


def test_read_partial_selection_absent_and_corrupt(tmp_path):
    plain = build_marked_bilingual(tmp_path / "plain.epub", marked=False)
    assert pe.read_partial_selection(plain) is None

    corrupt = tmp_path / "corrupt.epub"
    corrupt.write_bytes(b"not a zip")
    with pytest.raises(Exception):
        pe.read_partial_selection(corrupt)

    # id 相符但 schema 不认识的标记：当作无标记
    book = epub.read_epub(str(build_marked_bilingual(
        tmp_path / "base.epub", marked=False)))
    book.add_item(epub.EpubItem(
        uid=pe.PARTIAL_MARKER_ITEM_ID,
        file_name=pe.PARTIAL_MARKER_FILE_NAME,
        media_type="application/json",
        content=b'{"schema": "someone-else/9", "selected": ["text/c1.xhtml"]}',
    ))
    bogus = tmp_path / "bogus.epub"
    epub.write_epub(str(bogus), book, {})
    assert pe.read_partial_selection(bogus) is None


def test_read_partial_selection_empty_marker_fails_closed(tmp_path):
    """有标记但 selected 为空：结构化失败，绝不返回空列表。"""
    src = build_marked_bilingual(tmp_path / "base.epub", marked=True)
    empty = rebuild_with_marker(src, marker_payload_bytes([]),
                                tmp_path / "empty.epub")
    with pytest.raises(ValueError):
        pe.read_partial_selection(empty)
    dest = tmp_path / "kindle-input.epub"
    with pytest.raises(ValueError):
        pe.build_partial_kindle_input(empty, dest)
    assert not dest.exists()


def test_read_partial_selection_unmappable_marker_fails_closed(tmp_path):
    """章节名映射不到真实 XHTML manifest/spine 成员：结构化失败。

    即使混着一个能映射的好名字，坏引用也必须整体拒绝——不允许静默
    丢章后继续导出。
    """
    src = build_marked_bilingual(tmp_path / "base.epub", marked=True)
    ghost = rebuild_with_marker(
        src, marker_payload_bytes(["text/c1.xhtml", "text/ghost.xhtml"]),
        tmp_path / "ghost.epub")
    with pytest.raises(ValueError):
        pe.read_partial_selection(ghost)
    dest = tmp_path / "kindle-input.epub"
    with pytest.raises(ValueError):
        pe.build_partial_kindle_input(ghost, dest)
    assert not dest.exists()


def test_read_partial_selection_non_object_payload_fails(tmp_path):
    """标记 JSON 不是对象（如数组）也是结构错误，而非 AttributeError。"""
    src = build_marked_bilingual(tmp_path / "base.epub", marked=True)
    weird = rebuild_with_marker(src, b"[1, 2]", tmp_path / "weird.epub")
    with pytest.raises(ValueError):
        pe.read_partial_selection(weird)


def test_kindle_input_keeps_only_selected_docs_and_strips_links(tmp_path):
    src = build_marked_bilingual(tmp_path / "sample.epub", marked=True)
    src_hash = src.read_bytes()
    dest = tmp_path / "kindle-input.epub"

    removed = pe.build_partial_kindle_input(src, dest)
    assert removed == ["text/c6.xhtml", "text/tocpage.xhtml"]

    with zipfile.ZipFile(src) as zf:
        ncx_before = zf.read("EPUB/toc.ncx")
        css_before = zf.read("EPUB/style/book.css")
    with zipfile.ZipFile(dest) as zf:
        # 正文文档：选中章节 + nav + 被选中章节引用的脚注目标文档；
        # 未选章节（c6）与无脚注语义的目录页（tocpage）仍全部移除
        assert zip_docs(zf) == {
            "EPUB/nav.xhtml", "EPUB/text/c1.xhtml", "EPUB/text/c2.xhtml",
            "EPUB/text/notes.xhtml"}
        assert SENT_C1 in zip_doc_text(zf, "EPUB/text/c1.xhtml")
        assert SENT_C2 in zip_doc_text(zf, "EPUB/text/c2.xhtml")
        whole_text = "\n".join(zip_doc_text(zf, n) for n in zip_docs(zf))
        assert SENT_C6 not in whole_text
        assert SENT_TOC not in whole_text
        # 脚注/尾注正文随目标文档保留（epub:type 与 ARIA role 两条路径）
        assert SENT_NOTES in whole_text
        assert SENT_FN2 in whole_text

        # 选中章节内资源与合法链接全部保留
        c1 = BeautifulSoup(zf.read("EPUB/text/c1.xhtml"), "html.parser")
        hrefs = {a.get("href") for a in c1.find_all("a", href=True)}
        assert "c2.xhtml" in hrefs                    # 选中章节之间的链接
        assert "https://example.com/out" in hrefs     # 外部链接
        assert "#here" in hrefs                       # 同页锚点
        assert "../images/pic.png" in hrefs           # 资源链接
        assert c1.find("img", src="../images/pic.png") is not None
        assert "EPUB/style/book.css" in zip_names(zf)
        assert zf.read("EPUB/style/book.css") == css_before
        assert "EPUB/fonts/f.woff" in zip_names(zf)
        assert "EPUB/images/pic.png" in zip_names(zf)
        # NCX 原样保留（loader 产物只列选中章节）
        assert zf.read("EPUB/toc.ncx") == ncx_before

        # 指向脚注目标的 noteref 链接原样保留（引用 + 跳转可用）
        c2 = BeautifulSoup(zf.read("EPUB/text/c2.xhtml"), "html.parser")
        c2_hrefs = {a.get("href") for a in c2.find_all("a", href=True)}
        assert "notes.xhtml#fn1" in c2_hrefs
        assert "notes.xhtml#fn2" in c2_hrefs

        # 被移除文档的入链去掉 href，锚文本保留（目录页 fragment 亦然）
        toc_links = [a for a in c1.find_all("a")
                     if "tocpage.xhtml" in (a.get("href") or "")]
        assert toc_links == []
        assert "detailed contents" in c1.get_text().lower()

        # note 文档：回链（指向选中章节）保留；指向未选章节的普通外链
        # 去 href、锚文本保留——脚注保留不引入传递闭包，c6 依然不在
        notes = BeautifulSoup(zf.read("EPUB/text/notes.xhtml"),
                              "html.parser")
        assert notes.find(id="fn1") is not None
        assert notes.find(id="fn2") is not None
        assert notes.find("a", href="c2.xhtml") is not None
        c6_links = [a for a in notes.find_all("a")
                    if "c6.xhtml" in (a.get("href") or "")]
        assert c6_links == []
        assert "the far chapter" in notes.get_text().lower()

        # OPF 同步裁剪：manifest 无被移除文档，spine 只剩选中章节+脚注文档
        from lxml import etree
        opf = next(n for n in zf.namelist() if n.endswith(".opf"))
        root = etree.fromstring(
            zf.read(opf),
            parser=etree.XMLParser(resolve_entities=False, no_network=True))
        hrefs_manifest = {
            el.get("href") for el in root.iter()
            if etree.QName(el).localname == "item"
        }
        assert hrefs_manifest == {
            "mollibrary-partial-translation.json",
            "nav.xhtml", "toc.ncx",
            "style/book.css", "fonts/f.woff", "images/pic.png",
            "text/c1.xhtml", "text/c2.xhtml", "text/notes.xhtml",
        }
        idrefs = [el.get("idref") for el in root.iter()
                  if etree.QName(el).localname == "itemref"]
        assert idrefs == ["c1", "c2", "notes"]
        spine_ids = {el.get("id") for el in root.iter()
                     if etree.QName(el).localname == "item"}
        assert set(idrefs) <= spine_ids

    # 源文件哈希不变
    assert src.read_bytes() == src_hash


def test_kindle_input_requires_note_semantics_on_target(tmp_path):
    """仅引用侧标记（noteref/doc-noteref）不足以保留文档。

    目标元素没有明确脚注/尾注语义时，即使 <a> 自带 noteref 标记，
    目标文档也照常移除、href 去掉锚文本保留——防止误标把目录页等
    无关文档带进 Kindle。
    """
    src = build_marked_bilingual(tmp_path / "sample.epub", marked=True)
    # c1 加一条 epub:type="noteref" 但指向 tocpage 无语义锚点的链接
    with zipfile.ZipFile(src) as zf:
        members = {i.filename: zf.read(i.filename) for i in zf.infolist()}
    c1_soup = BeautifulSoup(members["EPUB/text/c1.xhtml"], "html.parser")
    c1_soup.find("a", href="tocpage.xhtml#d1")["epub:type"] = "noteref"
    members["EPUB/text/c1.xhtml"] = c1_soup.encode()
    with zipfile.ZipFile(src, "w") as out:
        for name, data in members.items():
            out.writestr(name, data)
    dest = tmp_path / "kindle-input.epub"
    removed = pe.build_partial_kindle_input(src, dest)
    assert "text/tocpage.xhtml" in removed
    with zipfile.ZipFile(dest) as zf:
        assert "EPUB/text/tocpage.xhtml" not in zip_names(zf)
        c1 = BeautifulSoup(zf.read("EPUB/text/c1.xhtml"), "html.parser")
        assert [a for a in c1.find_all("a")
                if "tocpage.xhtml" in (a.get("href") or "")] == []
        assert "detailed contents" in c1.get_text().lower()


def test_kindle_input_keeps_cover_doc(tmp_path):
    src = build_marked_bilingual(tmp_path / "sample.epub", marked=True,
                                 with_cover_meta=True)
    dest = tmp_path / "kindle-input.epub"
    removed = pe.build_partial_kindle_input(src, dest)
    assert "text/cover.xhtml" not in removed
    with zipfile.ZipFile(dest) as zf:
        assert "EPUB/text/cover.xhtml" in zip_names(zf)


def test_kindle_input_rejects_unmarked_epub(tmp_path):
    src = build_marked_bilingual(tmp_path / "plain.epub", marked=False)
    dest = tmp_path / "kindle-input.epub"
    with pytest.raises(ValueError):
        pe.build_partial_kindle_input(src, dest)
    assert not dest.exists()


# ---------------------------------------------------------------------------
# 端点：/api/outputs/export（ebook-convert 全程 mock）
# ---------------------------------------------------------------------------

PROXY_ENV_VARS = ("ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy",
                  "HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy")


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    cfg = tmp_path / "config.json"
    cfg.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(server, "CONFIG_PATH", cfg)
    monkeypatch.setattr(server, "LOCAL_MODEL_PATH", tmp_path / "local_model.json")
    runs = tmp_path / "runs"
    runs.mkdir()
    monkeypatch.setattr(server, "RUNS_DIR", runs)
    books = tmp_path / "books"
    books.mkdir()
    monkeypatch.setattr(server, "BOOKS_DIR", books)
    monkeypatch.setattr(server, "LAST_TASK_PATH", tmp_path / "last_task.json")
    for name in PROXY_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    isolated_log = logging.Logger("webui.partial", level=logging.INFO)
    isolated_log.addHandler(logging.NullHandler())
    isolated_log.propagate = False
    monkeypatch.setattr(server, "LOG", isolated_log)
    return tmp_path


def body(resp):
    assert resp.media_type == "application/json"
    return json.loads(resp.body)


def stub_converter(monkeypatch, fail=False, stderr=""):
    monkeypatch.setattr(server.shutil, "which",
                        lambda name: "/usr/bin/ebook-convert")
    calls = []

    def fake_run(cmd, **kw):
        calls.append({"cmd": cmd, "kw": kw})
        if not fail:
            Path(cmd[2]).write_bytes(b"converted")
        return subprocess.CompletedProcess(cmd, 1 if fail else 0,
                                           stdout="", stderr=stderr)

    monkeypatch.setattr(server.subprocess, "run", fake_run)
    return calls


from webui import server  # noqa: E402  (夹具需要 server.BOOKS_DIR 可重绑)


def test_export_azw3_uses_temp_input_for_marked_epub(isolated_env,
                                                     monkeypatch):
    src = isolated_env / "books" / "sample_bilingual.epub"
    build_marked_bilingual(src, marked=True)
    src_bytes = src.read_bytes()
    monkeypatch.setattr(server.shutil, "which",
                        lambda name: "/usr/bin/ebook-convert")
    calls = []

    def fake_run(cmd, **kw):
        calls.append({"cmd": cmd, "kw": kw})
        # Calibre 收到的输入必须是裁剪过的临时 EPUB：不含未选章节，
        # 但包含被选中章节引用的脚注目标文档
        with zipfile.ZipFile(cmd[1]) as zf:
            assert zip_docs(zf) == {
                "EPUB/nav.xhtml", "EPUB/text/c1.xhtml", "EPUB/text/c2.xhtml",
                "EPUB/text/notes.xhtml"}
            text = "\n".join(zip_doc_text(zf, n) for n in zip_docs(zf))
            assert SENT_C6 not in text
            assert SENT_NOTES in text
        Path(cmd[2]).write_bytes(b"converted")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(server.subprocess, "run", fake_run)
    resp = asyncio.run(server.outputs_export(server.ExportPayload(
        name=src.name, format="azw3")))
    assert resp.status_code == 200
    r = body(resp)
    assert r["ok"] is True and r["name"] == "sample_bilingual.azw3"
    assert calls, "转换应已被调用"
    assert calls[0]["cmd"][1] != str(src)  # 专用临时输入，不是正本
    assert Path(calls[0]["cmd"][1]).suffix == ".epub"
    # 临时输入用完即清，不留半成品
    exports_dir = server.RUNS_DIR / "exports"
    assert list(exports_dir.glob("*.kindle-input-*")) == []
    # 正本字节与内容未动
    assert src.read_bytes() == src_bytes
    with zipfile.ZipFile(src) as zf:
        assert "EPUB/text/c6.xhtml" in zip_names(zf)


def test_export_azw3_direct_for_unmarked_epub(isolated_env, monkeypatch):
    src = isolated_env / "books" / "full_bilingual.epub"
    build_marked_bilingual(src, marked=False)
    calls = stub_converter(monkeypatch)
    resp = asyncio.run(server.outputs_export(server.ExportPayload(
        name=src.name, format="azw3")))
    assert resp.status_code == 200 and body(resp)["ok"] is True
    assert calls[0]["cmd"][1] == str(src)  # 无标记：维持原行为，直接转正本


def test_export_pdf_keeps_original_behavior(isolated_env, monkeypatch):
    src = isolated_env / "books" / "sample_bilingual.epub"
    build_marked_bilingual(src, marked=True)
    calls = stub_converter(monkeypatch)
    resp = asyncio.run(server.outputs_export(server.ExportPayload(
        name=src.name, format="pdf")))
    assert resp.status_code == 200 and body(resp)["ok"] is True
    assert calls[0]["cmd"][1] == str(src)  # Kindle 之外的格式不换输入


def test_export_failure_cleans_temp_input(isolated_env, monkeypatch):
    src = isolated_env / "books" / "sample_bilingual.epub"
    build_marked_bilingual(src, marked=True)
    target = src.with_suffix(".azw3")
    target.write_bytes(b"stale")
    stub_converter(monkeypatch, fail=True, stderr="Error: cannot convert")
    resp = asyncio.run(server.outputs_export(server.ExportPayload(
        name=src.name, format="azw3")))
    assert resp.status_code == 200
    r = body(resp)
    assert r["ok"] is False and r["cause"] == "conversion_failed"
    assert not target.exists()
    exports_dir = server.RUNS_DIR / "exports"
    assert list(exports_dir.glob("*.kindle-input-*")) == []


def test_export_corrupt_marker_fails_before_conversion(isolated_env,
                                                       monkeypatch):
    src = isolated_env / "books" / "sample_bilingual.epub"
    build_marked_bilingual(src, marked=True)
    # 破坏标记内容：manifest item 还在，JSON 损坏
    with zipfile.ZipFile(src) as zf:
        members = {i.filename: zf.read(i.filename) for i in zf.infolist()}
    members["EPUB/" + pe.PARTIAL_MARKER_FILE_NAME] = b"{not json"
    with zipfile.ZipFile(src, "w") as out:
        for name, data in members.items():
            out.writestr(name, data)
    calls = stub_converter(monkeypatch)
    target = src.with_suffix(".azw3")
    target.write_bytes(b"stale")
    resp = asyncio.run(server.outputs_export(server.ExportPayload(
        name=src.name, format="azw3")))
    r = body(resp)
    assert r["ok"] is False and r["cause"] == "conversion_failed"
    assert calls == []  # 转换根本没启动
    assert not target.exists()
    exports_dir = server.RUNS_DIR / "exports"
    assert list(exports_dir.glob("*.kindle-input-*")) == []


def test_export_garbage_epub_azw3_fails_clean(isolated_env, monkeypatch):
    src = isolated_env / "books" / "garbage_bilingual.epub"
    src.write_bytes(b"definitely not an epub")
    stub_converter(monkeypatch)
    resp = asyncio.run(server.outputs_export(server.ExportPayload(
        name=src.name, format="azw3")))
    r = body(resp)
    assert r["ok"] is False and r["cause"] == "conversion_failed"


def test_export_empty_selection_fails_closed(isolated_env, monkeypatch):
    """有标记但 selected 为空：结构化失败，转换器绝不启动。

    fail-open 旧缺陷：空列表被 if selection 吞掉后把原 EPUB 整本交给
    Calibre，未选章节会重新进入局部试译的 Kindle 成品。
    """
    src = isolated_env / "books" / "sample_bilingual.epub"
    build_marked_bilingual(src, marked=True)
    rebuild_with_marker(src, marker_payload_bytes([]), src)
    calls = stub_converter(monkeypatch)
    target = src.with_suffix(".azw3")
    target.write_bytes(b"stale")
    resp = asyncio.run(server.outputs_export(server.ExportPayload(
        name=src.name, format="azw3")))
    r = body(resp)
    assert r["ok"] is False and r["cause"] == "conversion_failed"
    assert calls == []  # ebook-convert 一次都没被调用：没有回退到原 EPUB
    assert not target.exists()
    exports_dir = server.RUNS_DIR / "exports"
    assert list(exports_dir.glob("*.kindle-input-*")) == []


def test_export_unmappable_selection_fails_closed(isolated_env, monkeypatch):
    """标记混着映射不到 manifest/spine 的章节名：整体拒绝，转换不启动。"""
    src = isolated_env / "books" / "sample_bilingual.epub"
    build_marked_bilingual(src, marked=True)
    rebuild_with_marker(
        src, marker_payload_bytes(["text/c1.xhtml", "text/ghost.xhtml"]),
        src)
    calls = stub_converter(monkeypatch)
    resp = asyncio.run(server.outputs_export(server.ExportPayload(
        name=src.name, format="azw3")))
    r = body(resp)
    assert r["ok"] is False and r["cause"] == "conversion_failed"
    assert calls == []
    exports_dir = server.RUNS_DIR / "exports"
    assert list(exports_dir.glob("*.kindle-input-*")) == []


# ---------------------------------------------------------------------------
# 真机集成：Calibre AZW3 回转验证（无 ebook-convert 自动跳过）
# ---------------------------------------------------------------------------


@pytest.fixture
def calibre_exe():
    exe = shutil.which("ebook-convert") or shutil.which("ebook-convert.exe")
    if not exe:
        pytest.skip("本机没有 Calibre ebook-convert，跳过真机实测")
    return exe


def convert(exe, src: Path, dest: Path):
    proc = subprocess.run([exe, str(src), str(dest)],
                          capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0, proc.stderr[-500:]
    assert dest.is_file() and dest.stat().st_size > 0
    return proc


def reverse_epub_text(path: Path) -> str:
    with zipfile.ZipFile(path) as zf:
        chunks = []
        for name in zf.namelist():
            if name.lower().endswith((".xhtml", ".html", ".htm")):
                chunks.append(zip_doc_text(zf, name))
        return "\n".join(chunks)


@pytest.mark.calibre
def test_real_calibre_marked_partial_azw3_roundtrip(tmp_path, calibre_exe):
    """带标记局部试译 EPUB → AZW3：线性阅读流只含选中章节 + 其脚注。

    回转 EPUB 不得出现未选章节正文与无脚注语义的目录页；脚注正文
    （目标元素带明确语义）必须随选中章节一起出现在 Kindle 内容里。
    """
    src = build_marked_bilingual(tmp_path / "sample_bilingual.epub",
                                 marked=True)
    temp_input = tmp_path / "kindle-input.epub"
    removed = pe.build_partial_kindle_input(src, temp_input)
    assert "text/c6.xhtml" in removed
    assert "text/tocpage.xhtml" in removed
    assert "text/notes.xhtml" not in removed

    azw3 = tmp_path / "out.azw3"
    convert(calibre_exe, temp_input, azw3)
    reverse = tmp_path / "reverse.epub"
    convert(calibre_exe, azw3, reverse)

    text = reverse_epub_text(reverse)
    assert SENT_C1 in text and SENT_C2 in text          # 选中内容完好
    assert SENT_NOTES in text and SENT_FN2 in text      # 脚注正文保留
    assert SENT_C6 not in text                           # 未选章节不出现
    assert SENT_TOC not in text
    with zipfile.ZipFile(reverse) as zf:
        ncx = next(n for n in zf.namelist()
                   if n.lower().endswith(".ncx"))
        from lxml import etree
        root = etree.fromstring(
            zf.read(ncx),
            parser=etree.XMLParser(resolve_entities=False, no_network=True))
        srcs = [el.get("src") for el in root.iter()
                if etree.QName(el).localname == "content"]
        assert srcs, "回转 EPUB 的 NCX 不应为空"


@pytest.mark.calibre
def test_real_calibre_endpoint_azw3_export(tmp_path, isolated_env,
                                           calibre_exe):
    """端到端：带标记 EPUB 经 /api/outputs/export 真转 AZW3 并回转验证。"""
    src = isolated_env / "books" / "sample_bilingual.epub"
    build_marked_bilingual(src, marked=True)
    src_hash = src.read_bytes()
    resp = asyncio.run(server.outputs_export(server.ExportPayload(
        name=src.name, format="azw3")))
    assert resp.status_code == 200
    r = body(resp)
    assert r["ok"] is True, r
    assert src.read_bytes() == src_hash                  # 正本字节不变
    target = src.with_suffix(".azw3")
    reverse = isolated_env / "reverse.epub"
    convert(calibre_exe, target, reverse)
    text = reverse_epub_text(reverse)
    assert SENT_C1 in text and SENT_C2 in text
    assert SENT_NOTES in text                            # 脚注正文保留
    assert SENT_C6 not in text
    assert SENT_TOC not in text
    exports_dir = server.RUNS_DIR / "exports"
    assert list(exports_dir.glob("*.kindle-input-*")) == []


@pytest.mark.calibre
def test_real_calibre_loader_produced_partial_bilingual(tmp_path,
                                                        calibre_exe):
    """真机全链路：loader 真实产物（--only_filelist 双语 EPUB）→ 端点 AZW3。

    锁定生产路径：标记由 epub_loader 写入、nav/NCX 由 ebooklib writer 按
    裁剪后 TOC 生成，Kindle 回转只见选中章节。
    """
    src = build_marked_bilingual(tmp_path / "origin.epub", marked=False)
    loader = make_loader(src, "text/c2.xhtml")
    loader.make_bilingual_book()
    bilingual = tmp_path / "origin_bilingual.epub"
    assert bilingual.is_file()

    temp_input = tmp_path / "kindle-input.epub"
    removed = pe.build_partial_kindle_input(bilingual, temp_input)
    # notes（脚注目标，语义明确）保留；loader 链接闭包经 notes 普通外链
    # 带进来的未选章节 c6 仍被排除——脚注保留不做传递闭包
    assert removed == ["text/c6.xhtml"]
    # c1 未被任何链接引用，loader 产物里本来就不存在
    with zipfile.ZipFile(bilingual) as zf:
        assert "EPUB/text/c1.xhtml" not in zip_names(zf)

    azw3 = tmp_path / "out.azw3"
    convert(calibre_exe, temp_input, azw3)
    reverse = tmp_path / "reverse.epub"
    convert(calibre_exe, azw3, reverse)
    text = reverse_epub_text(reverse)
    assert SENT_C2 in text                        # 选中章节保留
    assert SENT_NOTES in text                     # 脚注正文随目标文档保留
    assert SENT_C1 not in text                    # 未选章节不出现
    assert SENT_C6 not in text
    assert SENT_TOC not in text


@pytest.mark.calibre
def test_real_calibre_unmarked_full_book_behavior_unchanged(
        tmp_path, isolated_env, calibre_exe):
    """对照：无标记完整书直接转 AZW3，回转仍含全部章节（原行为不变）。"""
    src = isolated_env / "books" / "full_bilingual.epub"
    build_marked_bilingual(src, marked=False)
    resp = asyncio.run(server.outputs_export(server.ExportPayload(
        name=src.name, format="azw3")))
    assert resp.status_code == 200 and body(resp)["ok"] is True
    target = src.with_suffix(".azw3")
    reverse = isolated_env / "reverse.epub"
    convert(calibre_exe, target, reverse)
    text = reverse_epub_text(reverse)
    assert SENT_C1 in text and SENT_C2 in text
    assert SENT_C6 in text                               # 未选章节仍在（原行为）
