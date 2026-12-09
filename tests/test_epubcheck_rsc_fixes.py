# -*- coding: utf-8 -*-
"""EPUBCheck 5.4.0 报错根因修复的离线回归测试（RSC-005 / RSC-011）。

真实样书（EPUB 2 遗留源书 → 双语五章节选输出）曾报 808 个错误：
* RSC-005 ×618：EPUB 2 遗留展示属性 <td valign="top">（584）、
  <table/col width>（28）、table 直下的裸 <col>（5），以及 ebooklib
  0.18 读取端把 <meta name="calibre:title_sort"> 按冒号拆成伪命名空间、
  写出成 <ns0:title_sort xmlns:ns0="calibre"> 非法元素（1）；
* RSC-011 ×190：--only_filelist 只把选中章节放进 spine，而 EPUB 3 要求
  超链接目标内容文档一律是 spine 成员。

本文件按 EPUBCheck 语义离线复检每个错误类别（不依赖 Java/EPUBCheck）：
* 写盘路径 _normalize_epub3_xhtml 必须把遗留属性迁移成等价内联 CSS、
  把裸 <col> 包进 <colgroup>；干净文档保持字节不变；无法严格解析的
  文档保持原字节（不引入新的损坏）；
* _write_epub_raw 必须还原 calibre:title_sort 为 EPUB 3 仍接受的旧式
  name/content meta 形式；
* --only_filelist 产物中每一条跨文档链接的目标都必须是 spine 成员：
  选中章节 linear="yes"（阅读顺序不变），依赖文档 linear="no"。

不联网：翻译模型由确定性 FakeModel 顶替（与 test_epub_structure.py 同一手法）。
"""

from __future__ import annotations

import sys
import zipfile
from collections import OrderedDict
from posixpath import dirname, join, normpath
from urllib.parse import unquote, urldefrag, urlsplit

HERE = __import__("pathlib").Path(__file__).resolve().parent
ROOT = HERE.parent
for _p in (str(ROOT), str(HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from bs4 import BeautifulSoup
from ebooklib import epub
from lxml import etree

from book_maker.loader.epub_loader import (
    EPUBBookLoader,
    _RawContentEpubWriter,
    _normalize_epub3_xhtml,
    _read_epub_safe,
    _write_epub_raw,
)

HTTP_EQUIV_VALUES = _RawContentEpubWriter._HTTP_EQUIV_VALUES
XML_PARSER = etree.XMLParser(resolve_entities=False, no_network=True)


def parse_html(body_html):
    return (
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>t</title>'
        "</head><body>" + body_html + "</body></html>"
    ).encode("utf-8")


def parse_bytes(raw):
    return etree.fromstring(raw, parser=XML_PARSER)


# ---------------------------------------------------------------------------
# RSC-005：valign 属性 → 内联 vertical-align
# ---------------------------------------------------------------------------

def test_valign_converted_to_inline_css():
    raw = parse_html(
        '<table><tr>'
        '<td valign="top"><p>a</p></td>'
        '<td valign="bottom" style="padding:0.2em"><p>b</p></td>'
        '<td valign="top" style="vertical-align:bottom"><p>c</p></td>'
        '</tr></table>'
    )
    out = _normalize_epub3_xhtml(raw, HTTP_EQUIV_VALUES)
    assert b"valign" not in out
    root = parse_bytes(out)
    tds = [el for el in root.iter() if etree.QName(el).localname == "td"]
    assert tds[0].get("style") == "vertical-align: top"
    assert tds[1].get("style") == "padding:0.2em; vertical-align: bottom"
    # 已有同名内联声明优先：只删属性，不覆盖既有渲染
    assert tds[2].get("style") == "vertical-align:bottom"


def test_valign_on_col_and_unknown_element_dropped_without_css():
    raw = parse_html(
        '<table><colgroup><col valign="top"/></colgroup>'
        '<tr><td><p>a</p></td></tr></table><p valign="top">x</p>'
    )
    out = _normalize_epub3_xhtml(raw, HTTP_EQUIV_VALUES)
    assert b"valign" not in out
    root = parse_bytes(out)
    for el in root.iter():
        if isinstance(el.tag, str) and etree.QName(el).localname in ("col", "p"):
            assert el.get("style") is None


# ---------------------------------------------------------------------------
# RSC-005：width 属性 → 内联 width（表格家族）；img width 是合法 HTML5，不动
# ---------------------------------------------------------------------------

def test_width_converted_to_inline_css_on_table_family():
    raw = parse_html(
        '<table width="100%;" style="border-collapse:collapse;"><tr>'
        '<td width="120"><p>a</p></td>'
        '</tr></table>'
        '<table width="600"><tr><td><p>b</p></td></tr></table>'
    )
    out = _normalize_epub3_xhtml(raw, HTTP_EQUIV_VALUES)
    root = parse_bytes(out)
    tables = [el for el in root.iter() if etree.QName(el).localname == "table"]
    assert b'width="' not in out
    # 尾随分号的 EPUB 2 遗留写法（width="100%;"）也要还原成 100%
    assert tables[0].get("style") == "border-collapse:collapse; width: 100%"
    # 纯数字按 HTML4 语义是像素
    assert tables[1].get("style") == "width: 600px"
    tds = [el for el in root.iter() if etree.QName(el).localname == "td"]
    assert tds[0].get("style") == "width: 120px"


def test_img_width_attribute_untouched():
    raw = parse_html('<p><img src="../images/pic.png" width="300" alt="x"/></p>')
    out = _normalize_epub3_xhtml(raw, HTTP_EQUIV_VALUES)
    root = parse_bytes(out)
    img = next(el for el in root.iter() if etree.QName(el).localname == "img")
    assert img.get("width") == "300"
    assert out == raw  # 无可修复项时保持字节不变


# ---------------------------------------------------------------------------
# RSC-005：table 直下的裸 <col> → 包进 <colgroup>
# ---------------------------------------------------------------------------

def test_stray_col_runs_wrapped_into_colgroup():
    raw = parse_html(
        '<table width="100%;">'
        '<col width="30%"/><col width="40%"/><col width="30%"/>'
        '<tr><td><p>a</p></td></tr>'
        '</table>'
    )
    out = _normalize_epub3_xhtml(raw, HTTP_EQUIV_VALUES)
    root = parse_bytes(out)
    table = next(el for el in root.iter() if etree.QName(el).localname == "table")
    children = [etree.QName(c).localname for c in table]
    assert children == ["colgroup", "tr"]
    colgroup = table[0]
    cols = [c for c in colgroup if etree.QName(c).localname == "col"]
    assert [c.get("style") for c in cols] == [
        "width: 30%",
        "width: 40%",
        "width: 30%",
    ]


def test_separate_col_runs_get_separate_colgroups():
    raw = parse_html(
        '<table>'
        '<col width="50%"/><tr><td><p>a</p></td></tr>'
        '<col width="50%"/><tr><td><p>b</p></td></tr>'
        '</table>'
    )
    out = _normalize_epub3_xhtml(raw, HTTP_EQUIV_VALUES)
    root = parse_bytes(out)
    table = next(el for el in root.iter() if etree.QName(el).localname == "table")
    children = [etree.QName(c).localname for c in table]
    assert children == ["colgroup", "tr", "colgroup", "tr"]
    for colgroup in [c for c in table if etree.QName(c).localname == "colgroup"]:
        assert len(colgroup) == 1
        assert etree.QName(colgroup[0]).localname == "col"


def test_existing_colgroup_left_alone():
    raw = parse_html(
        '<table><colgroup span="2"></colgroup>'
        '<tr><td><p>a</p></td></tr></table>'
    )
    out = _normalize_epub3_xhtml(raw, HTTP_EQUIV_VALUES)
    assert out == raw  # 已符合 HTML5：零改动、字节不变


# ---------------------------------------------------------------------------
# 快速路径：干净文档与不可解析文档都保持原字节
# ---------------------------------------------------------------------------

def test_clean_document_stays_byte_identical():
    raw = parse_html('<p>plain <a href="c2.xhtml">link</a> text</p>')
    assert _normalize_epub3_xhtml(raw, HTTP_EQUIV_VALUES) == raw


def test_unparseable_document_falls_back_to_raw_bytes():
    raw = (
        b'<html xmlns="http://www.w3.org/1999/xhtml"><head><title>t</title>'
        b"</head><body><p>oops&nbsp;entity</p></body></html>"
    )
    assert _normalize_epub3_xhtml(raw, HTTP_EQUIV_VALUES) == raw


# ---------------------------------------------------------------------------
# RSC-005：ebooklib 读取端把 calibre:title_sort 拆成伪命名空间元素，
# 写出时必须还原成 EPUB 3 仍接受的旧式 <meta name=... content=.../>
# ---------------------------------------------------------------------------

def test_write_restores_calibre_title_sort_legacy_meta(tmp_path):
    src = tmp_path / "calibre-meta.epub"
    book = epub.EpubBook()
    book.set_identifier("mollibrary-calibre-meta")
    book.set_title("Meta Sample")
    book.set_language("en")
    ch = epub.EpubHtml(title="C1", file_name="c1.xhtml", lang="en", uid="c1")
    ch.content = parse_html("<p>hello</p>").decode("utf-8")
    book.add_item(ch)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.toc = [epub.Link("c1.xhtml", "C1", "c1l")]
    book.spine = [ch]
    book.add_metadata(
        None,
        "meta",
        "",
        OrderedDict(
            [
                ("name", "calibre:title_sort"),
                ("content", "Meta Sample, A"),
            ]
        ),
    )
    epub.write_epub(str(src), book, {})

    # 读取端把 name="calibre:title_sort" 按冒号拆成伪命名空间（缺陷源头），
    # 我们的写出端必须把它还原成旧式 meta 元素
    origin = _read_epub_safe(str(src))
    assert any("calibre" in ns for ns in origin.metadata), "前提：读取端拆出伪命名空间"

    out = tmp_path / "calibre-meta_out.epub"
    new_book = epub.EpubBook()
    new_book.metadata = origin.metadata
    new_book.uid = origin.uid
    new_book.IDENTIFIER_ID = origin.IDENTIFIER_ID
    new_book.title = origin.title
    new_book.language = origin.language
    new_book.spine = origin.spine
    new_book.toc = origin.toc
    for item in origin.get_items():
        new_book.add_item(item)
    _write_epub_raw(str(out), new_book, {})

    with zipfile.ZipFile(str(out)) as zf:
        opf_name = next(n for n in zf.namelist() if n.endswith(".opf"))
        root = etree.fromstring(zf.read(opf_name), parser=XML_PARSER)
    metadata = next(
        el
        for el in root
        if isinstance(el.tag, str) and etree.QName(el).localname == "metadata"
    )
    tagged = [
        el
        for el in metadata
        if isinstance(el.tag, str) and etree.QName(el).localname == "meta"
    ]
    # calibre 伪命名空间元素绝不能再出现（EPUB 3 metadata 只允许
    # dc:* / link / meta）
    assert not [
        el
        for el in metadata
        if isinstance(el.tag, str)
        and etree.QName(el).namespace in _RawContentEpubWriter._LEGACY_META_NAMESPACES
    ]
    title_sort = [
        el for el in tagged if el.get("name") == "calibre:title_sort"
    ]
    assert len(title_sort) == 1
    assert title_sort[0].get("content") == "Meta Sample, A"
    assert title_sort[0].text is None


# ---------------------------------------------------------------------------
# RSC-011：--only_filelist 产物中每条跨文档链接的目标都必须是 spine 成员
# ---------------------------------------------------------------------------

class FakeModel:
    """确定性离线替身：译文 = 「ZH:」+ 原文。"""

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


def _make_loader(src, only_filelist):
    loader = EPUBBookLoader(str(src), FakeModel, "key", False, "simplified chinese")
    loader.only_filelist = only_filelist
    return loader


def _opf_spine_and_manifest(zf, opf_name="EPUB/content.opf"):
    root = etree.fromstring(zf.read(opf_name), parser=XML_PARSER)
    OPF = "{http://www.idpf.org/2007/opf}"
    manifest = {el.get("id"): el.get("href") for el in root.iter(f"{OPF}item")}
    spine = [
        (el.get("idref"), el.get("linear", "yes"))
        for el in root.iter(f"{OPF}itemref")
    ]
    return manifest, spine


def _assert_all_links_target_spine_docs(zf, opf_name="EPUB/content.opf"):
    """EPUBCheck RSC-011 的离线镜像：跨文档 href 目标必须是 spine 成员。"""
    manifest, spine = _opf_spine_and_manifest(zf, opf_name)
    spine_docs = {manifest[idref] for idref, _ in spine}
    opf_dir = opf_name.rsplit("/", 1)[0] + "/" if "/" in opf_name else ""
    doc_names = [
        n
        for n in zf.namelist()
        if n.lower().endswith((".xhtml", ".html", ".htm")) and n != opf_name
    ]
    checked = 0
    for name in doc_names:
        doc_rel = name[len(opf_dir):] if opf_dir and name.startswith(opf_dir) else name
        root = etree.fromstring(zf.read(name), parser=XML_PARSER)
        for tag in root.iter():
            if not isinstance(tag.tag, str):
                continue
            if etree.QName(tag).localname not in ("a", "area"):
                continue
            href = tag.get("href") or ""
            path_part = urldefrag(href)[0]
            if not path_part.strip() or urlsplit(path_part).scheme:
                continue
            checked += 1
            target = normpath(join(dirname(doc_rel), unquote(path_part)))
            assert target in spine_docs, (
                f"{doc_rel} -> {target} 不是 spine 成员（RSC-011）"
            )
    assert checked > 0


def test_only_filelist_hyperlink_closure_in_spine_linear_no(tmp_path):
    """选中 c2：线性 spine 只含 c2；c3/notes 以 linear="no" 进 spine；
    全部跨文档链接目标都是 spine 成员；可见目录仍只有 c2。"""
    from test_epub_only_filelist import build_sample_epub, nav_hrefs, ncx_content_srcs

    src = build_sample_epub(tmp_path / "sample.epub")
    loader = _make_loader(src, "text/c2.xhtml")
    loader.make_bilingual_book()
    output = tmp_path / "sample_bilingual.epub"

    assert loader.last_validation_report.ok, loader.last_validation_report.summary()

    with zipfile.ZipFile(str(output)) as zf:
        manifest, spine = _opf_spine_and_manifest(zf)
        linear = [manifest[i] for i, lin in spine if lin == "yes"]
        non_linear = [manifest[i] for i, lin in spine if lin != "yes"]
        assert linear == ["text/c2.xhtml"]
        assert sorted(non_linear) == ["text/c3.xhtml", "text/notes.xhtml"]
        _assert_all_links_target_spine_docs(zf)
        # 用户可见行为不变：目录/NCX 仍只暴露选中章节，链接保持可达
        assert nav_hrefs(zf) == ["text/c2.xhtml"]
        assert ncx_content_srcs(zf) == ["text/c2.xhtml"]
        c2 = BeautifulSoup(zf.read("EPUB/text/c2.xhtml"), "html.parser")
        assert c2.find("a", href="c3.xhtml") is not None
        assert c2.find(href="notes.xhtml#fn2") is not None


def test_legacy_markup_fixed_in_selected_and_dependency_docs(tmp_path):
    """EPUB 2 遗留表格标记在选中章节与依赖文档里都要被写盘路径修复。"""
    from test_epub_only_filelist import build_sample_epub
    from bs4 import BeautifulSoup as _bs

    src = build_sample_epub(tmp_path / "sample.epub")
    # 向 c2（选中）与 c3（依赖）注入 EPUB 2 遗留标记
    book = epub.read_epub(str(src))
    for file_name, body in (
        ("text/c2.xhtml", '<table width="100%;"><tr><td valign="top">'
         '<p>legacy c2</p></td></tr></table>'),
        ("text/c3.xhtml", '<table><col width="30%"/><col width="70%"/>'
         '<tr><td valign="bottom"><p>legacy c3</p></td></tr></table>'),
    ):
        item = next(
            i for i in book.get_items() if getattr(i, "file_name", None) == file_name
        )
        soup = _bs(item.content, "html.parser")
        soup.find("body").append(_bs(body, "html.parser"))
        item.content = soup.encode()
    epub.write_epub(str(src), book, {})

    loader = _make_loader(src, "text/c2.xhtml")
    loader.make_bilingual_book()
    output = tmp_path / "sample_bilingual.epub"
    assert loader.last_validation_report.ok, loader.last_validation_report.summary()

    with zipfile.ZipFile(str(output)) as zf:
        doc_names = [
            n for n in zf.namelist() if n.lower().endswith(".xhtml")
        ]
        for name in doc_names:
            root = etree.fromstring(zf.read(name), parser=XML_PARSER)
            for el in root.iter():
                if not isinstance(el.tag, str):
                    continue
                local = etree.QName(el).localname
                assert el.get("valign") is None, f"{name} 残留 valign"
                if local in ("table", "td", "th", "col", "colgroup"):
                    assert el.get("width") is None, f"{name} 残留 width"
                if local == "table":
                    for child in el:
                        assert etree.QName(child).localname != "col", (
                            f"{name} 残留 table 直下的裸 col"
                        )
        c2 = zf.read("EPUB/text/c2.xhtml").decode("utf-8")
        c3 = zf.read("EPUB/text/c3.xhtml").decode("utf-8")
        assert "vertical-align: top" in c2 and "width: 100%" in c2
        assert "vertical-align: bottom" in c3 and "<colgroup>" in c3
        assert "width: 30%" in c3
