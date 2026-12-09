# -*- coding: utf-8 -*-
"""--only_filelist 试译 EPUB 结构一致性 离线回归测试。

历史缺陷（验收报告记录）：--only_filelist 产物直接复制原书 spine/toc，
输出 EPUB 的 spine、TOC(nav+NCX)、manifest 引用了未选中的章节，造成
缺失文档与内部断链。

本文件验证：
* spine 的线性阅读顺序只含选中章节（保持原顺序），且每个 idref 都能在
  manifest 解析；仅作链接依赖保留的文档以 linear="no" 进入 spine
  （EPUB 3 要求超链接目标内容文档必须是 spine 成员，EPUBCheck RSC-011）；
* manifest 与实际保留文档一致（选中章节 + 内部链接依赖 + 重新生成的 nav）；
* 选中章节内部链接指向的文档（脚注页、相邻章节）被传递闭包保留，链接可用；
* nav.xhtml / toc.ncx 由裁剪后的 book.toc 重新生成，不再引用被裁掉的章节，
  且只列出用户选中的章节——仅作链接依赖保留的文档（脚注页、相邻章节等）
  留在 manifest/正文/spine(linear="no") 中，但不出现在可见目录
  （nav/NCX/guide）里，目录第一项可导航且位于 spine 线性部分中
  （阅读器 epub.js 取首个 TOC 项 display）；
* 选中章节所需的图片、CSS 与脚注锚点仍存在；
* 只有选中章节被翻译（FakeModel 调用次数受控）；
* 产后校验 validate_epub（整书对比按 keep_only_docs 裁剪）通过；
* origin_book 的 EpubNav 对象不被裁剪流程改写（输出用副本，nav 带双语样式引用）；
* 输入文件字节不被覆盖。

不联网：翻译模型由确定性 FakeModel 顶替（与 test_epub_structure.py 同一手法）。
"""

from __future__ import annotations

import base64
from copy import deepcopy
import posixpath
import sys
import zipfile
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from ebooklib import epub
from lxml import etree

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
for _p in (str(ROOT), str(HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from book_maker.epub_validator import validate_epub
from book_maker.loader.epub_loader import EPUBBookLoader

# 标准 1x1 PNG
PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ"
    "AAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


class FakeModel:
    """确定性离线替身：译文 = 「ZH:」+ 原文；记录调用次数。"""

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


def _chapter(book, uid, file_name, title, body_html):
    ch = epub.EpubHtml(title=title, file_name=file_name, lang="en", uid=uid)
    # 注意：内容不能带 <?xml ...?> 声明——ebooklib 0.18.1 的
    # get_body_content 遇到声明会返回空，写盘时页码统计直接崩溃
    ch.content = (
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>'
        + title
        + "</title></head><body>"
        + body_html
        + "</body></html>"
    )
    book.add_item(ch)
    return ch


def build_sample_epub(path, *, toc_style="flat"):
    """写一本四章样本书：c1/c2/c3 + 脚注页 notes，含跨章链接与资源。

    * c1 -> 链接 c2（下一章）
    * c2 -> 脚注 notes.xhtml#fn2、图片 ../images/pic.png、链接 c3
    * notes -> 回链 c2
    toc_style="nested" 时用两层 Section 包裹，用于验证裁剪后的层级处理。
    """
    book = epub.EpubBook()
    book.set_identifier("mollibrary-only-filelist")
    book.set_title("Only Filelist Sample")
    book.set_language("en")

    book.add_item(
        epub.EpubItem(
            uid="book-css",
            file_name="style/book.css",
            media_type="text/css",
            content=b"body { color: black; }",
        )
    )
    book.add_item(
        epub.EpubImage(uid="pic", file_name="images/pic.png", content=PNG_1PX)
    )

    c1 = _chapter(
        book,
        "c1",
        "text/c1.xhtml",
        "Chapter One",
        "<p>Alice walked through the garden with care.</p>"
        '<p>See <a href="c2.xhtml">the next chapter</a> for more.</p>',
    )
    c2 = _chapter(
        book,
        "c2",
        "text/c2.xhtml",
        "Chapter Two",
        "<p>The Queen was not afraid at all, and the "
        '<img src="../images/pic.png" alt="picture"/> stayed nearby.</p>'
        '<p>Soon she disappeared again<sup><a href="notes.xhtml#fn2">2</a>'
        "</sup> without a sound.</p>"
        '<p>Continue to <a href="c3.xhtml">chapter three</a>.</p>',
    )
    c3 = _chapter(
        book,
        "c3",
        "text/c3.xhtml",
        "Chapter Three",
        "<p>Then the White Rabbit spoke very quietly indeed.</p>",
    )
    notes = _chapter(
        book,
        "notes",
        "text/notes.xhtml",
        "Notes",
        '<p id="fn2">Note two: the Queen was not afraid at all. '
        '<a href="c2.xhtml">Back to chapter two</a>.</p>',
    )

    if toc_style == "nested":
        # "Part One" 指向会被裁掉的 c1：选中 c2 时其选中子条目 c2 被提升到
        # 顶层、nav 不残留死标题；notes 仅作链接依赖保留在书中，不进可见目录
        book.toc = [
            (
                epub.Section("Part One", "text/c1.xhtml"),
                [
                    epub.Link("text/c2.xhtml", "Chapter Two", "c2l"),
                    epub.Link("text/notes.xhtml", "Notes", "notesl"),
                ],
            ),
            epub.Link("text/c3.xhtml", "Chapter Three", "c3l"),
        ]
    else:
        book.toc = [
            epub.Link("text/c1.xhtml", "Chapter One", "c1l"),
            epub.Link("text/c2.xhtml", "Chapter Two", "c2l"),
            epub.Link("text/c3.xhtml", "Chapter Three", "c3l"),
            epub.Link("text/notes.xhtml", "Notes", "notesl"),
        ]

    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", c1, c2, c3, notes]
    epub.write_epub(str(path), book, {})
    return path


def make_loader(src, only_filelist):
    loader = EPUBBookLoader(
        str(src), FakeModel, "key", False, "simplified chinese"
    )
    loader.only_filelist = only_filelist
    return loader


def zip_read(zf, name):
    return zf.read(name)


def opf_manifest_and_spine(zf, opf_name="EPUB/content.opf"):
    root = etree.fromstring(
        zip_read(zf, opf_name),
        parser=etree.XMLParser(resolve_entities=False, no_network=True),
    )
    ns = {"opf": "http://www.idpf.org/2007/ops"}
    manifest = {}
    for el in root.iter():
        if etree.QName(el).localname == "item" and el.get("id"):
            manifest[el.get("id")] = el.get("href")
    spine = []
    for el in root.iter():
        if etree.QName(el).localname == "itemref":
            spine.append(el.get("idref"))
    return manifest, spine


def opf_spine_linear(zf, opf_name="EPUB/content.opf"):
    """返回 [(idref, linear)]，linear 缺省按规范视为 yes。"""
    root = etree.fromstring(
        zip_read(zf, opf_name),
        parser=etree.XMLParser(resolve_entities=False, no_network=True),
    )
    return [
        (el.get("idref"), el.get("linear", "yes"))
        for el in root.iter()
        if etree.QName(el).localname == "itemref"
    ]


def all_xhtml_names(zf):
    return {
        n for n in zf.namelist() if n.lower().endswith((".xhtml", ".html", ".htm"))
    }


def nav_hrefs(zf, nav_name="EPUB/nav.xhtml"):
    soup = BeautifulSoup(zip_read(zf, nav_name), "html.parser")
    return [a.get("href") for a in soup.find_all("a", href=True)]


def ncx_content_srcs(zf, ncx_name="EPUB/toc.ncx"):
    root = etree.fromstring(
        zip_read(zf, ncx_name),
        parser=etree.XMLParser(resolve_entities=False, no_network=True),
    )
    return [
        el.get("src")
        for el in root.iter()
        if etree.QName(el).localname == "content"
    ]


# ---------------------------------------------------------------------------
# 1) 选中 c2：spine/TOC/manifest 一致，脚注与相邻章节依赖保留，链接无断链
# ---------------------------------------------------------------------------

def test_only_filelist_structure_consistent_and_links_kept(tmp_path):
    src = build_sample_epub(tmp_path / "sample.epub")
    src_bytes = src.read_bytes()

    loader = make_loader(src, "text/c2.xhtml")
    loader.make_bilingual_book()

    # 输入文件不被覆盖
    assert src.read_bytes() == src_bytes
    output = tmp_path / "sample_bilingual.epub"
    assert output.is_file()
    assert loader.last_validation_report is not None
    assert loader.last_validation_report.ok, loader.last_validation_report.summary()

    # 闭包：c2 -> notes（脚注）、c2 -> c3（相邻章节）；c1 被裁掉
    assert loader._only_filelist_retained_docs == {
        "text/c2.xhtml",
        "text/c3.xhtml",
        "text/notes.xhtml",
    }

    with zipfile.ZipFile(str(output)) as zf:
        names = set(zf.namelist())
        docs = all_xhtml_names(zf)
        assert docs == {
            "EPUB/nav.xhtml",
            "EPUB/text/c2.xhtml",
            "EPUB/text/c3.xhtml",
            "EPUB/text/notes.xhtml",
        }
        # 选中章节所需资源仍存在（图片、原书 CSS、双语 CSS）
        assert "EPUB/images/pic.png" in names
        assert "EPUB/style/book.css" in names
        assert "EPUB/style/bilingual.css" in names

        # manifest 与 spine 一致：每个 spine idref 都能解析；线性阅读顺序
        # 只含选中章节，依赖文档（c3/notes）以 linear="no" 成为 spine 成员
        # （EPUB 3 要求超链接目标必须是 spine item，EPUBCheck RSC-011）
        manifest, spine = opf_manifest_and_spine(zf)
        assert spine, "spine 不应为空"
        for idref in spine:
            assert idref in manifest, f"spine 引用了 manifest 缺失的 id {idref!r}"
        spine_linear = opf_spine_linear(zf)
        assert {manifest[i] for i, lin in spine_linear if lin == "yes"} == {
            "text/c2.xhtml"
        }
        assert {manifest[i] for i, lin in spine_linear if lin == "no"} == {
            "text/c3.xhtml",
            "text/notes.xhtml",
        }

        # nav.xhtml 只暴露选中章节：c3/notes 仅作链接依赖留在包内，
        # 不进可见目录（目录第一项必须是 spine 中的 c2）
        hrefs = nav_hrefs(zf)
        assert hrefs == ["text/c2.xhtml"]
        targets = {
            "EPUB/" + h.split("#")[0] for h in hrefs if h and not h.startswith("#")
        }
        assert targets <= names

        # toc.ncx 同样只列 c2，content src 全部存在
        srcs = ncx_content_srcs(zf)
        assert srcs == ["text/c2.xhtml"]
        assert {"EPUB/" + s.split("#")[0] for s in srcs} <= names

        # c2 的脚注引用与锚点仍可用；相邻章节链接保留
        c2_soup = BeautifulSoup(zip_read(zf, "EPUB/text/c2.xhtml"), "html.parser")
        fn_links = [
            a["href"] for a in c2_soup.find_all("a", href=True)
            if "notes.xhtml#fn2" in a["href"]
        ]
        assert fn_links, "脚注引用不应丢失"
        notes_soup = BeautifulSoup(
            zip_read(zf, "EPUB/text/notes.xhtml"), "html.parser"
        )
        assert notes_soup.find(id="fn2") is not None

    # 只有选中章节被翻译（c2 共 3 个段落）
    assert loader.translate_model.calls == 3


def test_only_filelist_does_not_duplicate_existing_bilingual_css(tmp_path):
    """Repackaging a bilingual EPUB keeps its existing CSS as one ZIP item."""
    src = build_sample_epub(tmp_path / "sample.epub")
    loader = make_loader(src, "text/c2.xhtml")
    loader.origin_book.add_item(
        epub.EpubItem(
            uid="existing-bilingual-css",
            file_name="style/bilingual.css",
            media_type="text/css",
            content=b"/* existing bilingual stylesheet */",
        )
    )

    loader.make_bilingual_book()
    output = tmp_path / "sample_bilingual.epub"

    with zipfile.ZipFile(str(output)) as zf:
        names = zf.namelist()
        assert names.count("EPUB/style/bilingual.css") == 1
        opf = next(n for n in names if n.endswith(".opf"))
        root = etree.fromstring(
            zip_read(zf, opf),
            parser=etree.XMLParser(resolve_entities=False, no_network=True),
        )
        css_items = [
            el for el in root.iter()
            if etree.QName(el).localname == "item"
            and el.get("href") == "style/bilingual.css"
        ]
        assert len(css_items) == 1


def test_only_filelist_only_selected_chapter_translated(tmp_path):
    src = build_sample_epub(tmp_path / "sample.epub")
    loader = make_loader(src, "text/c2.xhtml")
    loader.make_bilingual_book()
    output = tmp_path / "sample_bilingual.epub"
    with zipfile.ZipFile(str(output)) as zf:
        c2 = zip_read(zf, "EPUB/text/c2.xhtml").decode("utf-8")
        c3 = zip_read(zf, "EPUB/text/c3.xhtml").decode("utf-8")
        notes = zip_read(zf, "EPUB/text/notes.xhtml").decode("utf-8")
    assert "ZH:" in c2
    assert "ZH:" not in c3
    assert "ZH:" not in notes


# ---------------------------------------------------------------------------
# 2) 选中 c1：链接闭包经 c2 传递到 c3/notes，整链保留且校验通过
# ---------------------------------------------------------------------------

def test_only_filelist_closure_keeps_transitive_dependencies(tmp_path):
    src = build_sample_epub(tmp_path / "sample.epub")
    loader = make_loader(src, "text/c1.xhtml")
    loader.make_bilingual_book()

    assert loader._only_filelist_retained_docs == {
        "text/c1.xhtml",
        "text/c2.xhtml",
        "text/c3.xhtml",
        "text/notes.xhtml",
    }
    assert loader.last_validation_report.ok, loader.last_validation_report.summary()

    output = tmp_path / "sample_bilingual.epub"
    with zipfile.ZipFile(str(output)) as zf:
        manifest, spine = opf_manifest_and_spine(zf)
        spine_linear = opf_spine_linear(zf)
        assert {manifest[i] for i, lin in spine_linear if lin == "yes"} == {
            "text/c1.xhtml"
        }
        assert {manifest[i] for i, lin in spine_linear if lin == "no"} == {
            "text/c2.xhtml",
            "text/c3.xhtml",
            "text/notes.xhtml",
        }
        # c1 译文写入，其余文档保持原文
        assert b"ZH:" in zip_read(zf, "EPUB/text/c1.xhtml")
        assert b"ZH:" not in zip_read(zf, "EPUB/text/c3.xhtml")


# ---------------------------------------------------------------------------
# 3) toc 层级：Section 自身被裁但仍有选中子条目时提升子级，nav 无断链；
#    仅依赖保留的子条目（notes）不进可见目录但文档保留
# ---------------------------------------------------------------------------

def test_only_filelist_toc_section_flattened_when_head_cropped(tmp_path):
    src = build_sample_epub(tmp_path / "sample.epub", toc_style="nested")
    loader = make_loader(src, "text/c2.xhtml")
    loader.make_bilingual_book()

    assert loader.last_validation_report.ok, loader.last_validation_report.summary()
    output = tmp_path / "sample_bilingual.epub"
    with zipfile.ZipFile(str(output)) as zf:
        hrefs = nav_hrefs(zf)
        assert all("text/c1.xhtml" not in (h or "") for h in hrefs)
        joined = " ".join(h or "" for h in hrefs)
        assert "text/c2.xhtml" in joined
        # notes 仅作链接依赖保留：文档仍在包内，但不再出现在可见目录
        assert "text/notes.xhtml" not in joined
        assert "EPUB/text/notes.xhtml" in zf.namelist()
        assert ncx_content_srcs(zf) == ["text/c2.xhtml"]
        # 被 Section 头裁掉后存活的选中子条目被提升，目录只暴露 c2
        assert hrefs == ["text/c2.xhtml"]
        nav_text = BeautifulSoup(
            zip_read(zf, "EPUB/nav.xhtml"), "html.parser"
        ).get_text()
        assert "Part One" not in nav_text, "被裁 Section 的标题不应残留在 nav 中"


# ---------------------------------------------------------------------------
# 4) 原书对象不被污染：origin_book 的 EpubNav 在产出后保持原样，
#    输出 nav 仍合法且带双语样式引用
# ---------------------------------------------------------------------------

def test_only_filelist_nav_copy_leaves_origin_book_nav_untouched(tmp_path):
    src = build_sample_epub(tmp_path / "sample.epub")
    src_bytes = src.read_bytes()
    loader = make_loader(src, "text/c2.xhtml")

    orig_nav = next(
        i for i in loader.origin_book.get_items() if isinstance(i, epub.EpubNav)
    )
    orig_nav_bytes = bytes(orig_nav.content)
    orig_nav_links = deepcopy(orig_nav.links)

    loader.make_bilingual_book()

    # 原书内存中的 nav 对象没有被裁剪流程改写（曾按引用直接改 content）
    assert isinstance(orig_nav, epub.EpubNav)
    assert orig_nav.content == orig_nav_bytes
    assert orig_nav.links == orig_nav_links
    # 源文件字节同样不被覆盖
    assert src.read_bytes() == src_bytes

    output = tmp_path / "sample_bilingual.epub"
    assert output.is_file()
    assert loader.last_validation_report.ok, loader.last_validation_report.summary()

    with zipfile.ZipFile(str(output)) as zf:
        nav_raw = zip_read(zf, "EPUB/nav.xhtml")
        # 输出 nav 仍是合法 XML（lxml 严格解析，禁外部实体/网络）
        nav_root = etree.fromstring(
            nav_raw, parser=etree.XMLParser(resolve_entities=False, no_network=True)
        )
        assert etree.QName(nav_root).localname == "html"

        nav_soup = BeautifulSoup(nav_raw, "html.parser")
        # 双语样式引用真实落在 nav 的 <head> 里（经 item.links 渲染）
        style_links = [
            link.get("href")
            for link in nav_soup.find_all("link", rel=["stylesheet"])
            if "bilingual.css" in (link.get("href") or "")
        ]
        assert style_links, "输出 nav 应引用双语样式表"
        for href in style_links:
            assert ("EPUB/" + posixpath.normpath(href)) in zf.namelist()

        # nav 链接仍只指向保留文档，全部可解析
        names = set(zf.namelist())
        hrefs = [a.get("href") for a in nav_soup.find_all("a", href=True)]
        assert hrefs
        assert all("text/c1.xhtml" not in (h or "") for h in hrefs)
        targets = {
            "EPUB/" + h.split("#")[0] for h in hrefs if h and not h.startswith("#")
        }
        assert targets <= names


# ---------------------------------------------------------------------------
# 5) 产后校验门禁：整书对比在裁剪模式下按保留集合检查，输出自身链接全检
# ---------------------------------------------------------------------------

def test_only_filelist_output_passes_validation_with_keep_set(tmp_path):
    src = build_sample_epub(tmp_path / "sample.epub")
    loader = make_loader(src, "text/c2.xhtml")
    loader.make_bilingual_book()
    output = tmp_path / "sample_bilingual.epub"

    report = validate_epub(
        output,
        source_epub_path=src,
        keep_only_docs=loader._only_filelist_retained_docs,
    )
    assert report.ok, report.summary()
    assert report.errors == []

    # 不带 keep_only_docs 时整书对比必须如实报出被裁章节（防止误当完整书）
    full_report = validate_epub(output, source_epub_path=src)
    assert not full_report.ok
    assert any(i.code == "MISSING_DOCUMENT" for i in full_report.issues)


# ---------------------------------------------------------------------------
# 6) 目录暴露缺陷回归：c2 链到未选中 c3 与脚注页，依赖文档只在 manifest，
#    nav/NCX 只暴露选中章节且第一项在 spine 中（epub.js 取首项 display）
# ---------------------------------------------------------------------------

def test_only_filelist_toc_exposes_only_selected_spine_chapter(tmp_path):
    """真实缺陷回归：仅作链接依赖保留的文档不得进入用户可见目录。

    产物曾把依赖闭包文档（相邻章节、Contents/Preface 等被选中章节内部
    链接引用的页面）保留在 nav/NCX 中，阅读器从目录第一项进入 spine 之外
    的页面导致整本书无法打开。现在：依赖文档继续留在 manifest/正文保证
    链接可达，但可见目录只列用户明确选择的章节。
    """
    src = build_sample_epub(tmp_path / "sample.epub")
    loader = make_loader(src, "text/c2.xhtml")
    loader.make_bilingual_book()
    output = tmp_path / "sample_bilingual.epub"

    assert loader.last_validation_report.ok, loader.last_validation_report.summary()

    with zipfile.ZipFile(str(output)) as zf:
        names = set(zf.namelist())
        manifest, spine = opf_manifest_and_spine(zf)

        # spine 线性部分只有选中的 c2；依赖文档是 linear="no" 成员
        spine_linear = opf_spine_linear(zf)
        assert [i for i, lin in spine_linear if lin == "yes"] == ["c2"]
        assert {i for i, lin in spine_linear if lin == "no"} == {"c3", "notes"}

        # nav/NCX 只暴露 c2：依赖文档（c3/notes）绝不进入可见目录
        hrefs = nav_hrefs(zf)
        srcs = ncx_content_srcs(zf)
        assert hrefs == ["text/c2.xhtml"]
        assert srcs == ["text/c2.xhtml"]
        for entry in hrefs + srcs:
            assert "text/c1.xhtml" not in (entry or "")
            assert "text/c3.xhtml" not in (entry or "")
            assert "text/notes.xhtml" not in (entry or "")

        # 目录第一项可导航且在 spine 中（epub.js 从首项 display 打开全书）
        first_target = "EPUB/" + hrefs[0].split("#")[0]
        assert first_target in names
        assert manifest.get(spine[0]) == hrefs[0].split("#")[0] == srcs[0]

        # 依赖文档仍在 manifest 与包内，c2 内部链接保持可达
        assert {"text/c3.xhtml", "text/notes.xhtml"} <= set(manifest.values())
        assert "EPUB/text/c3.xhtml" in names
        assert "EPUB/text/notes.xhtml" in names
        c2_soup = BeautifulSoup(zip_read(zf, "EPUB/text/c2.xhtml"), "html.parser")
        resolved = {
            posixpath.normpath(
                posixpath.join("text", (a["href"] or "").split("#")[0])
            )
            for a in c2_soup.find_all("a", href=True)
            if (a.get("href") or "").split("#")[0]
        }
        assert {"text/c3.xhtml", "text/notes.xhtml"} <= resolved
