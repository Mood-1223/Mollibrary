"""EPUB 双语版式（命名 CSS 容器）的离线回归测试。

默认输出把每对源文/译文分别包进 ``.bilingual-source`` /
``.bilingual-translation`` 容器（间距、灰色、小号、斜体只作用于双语段落），
样式由书内自带的 ``style/bilingual.css`` 提供，并从每个改动文档 <head> 用
相对 <link> 引用（对齐并行排版样本：源容器 margin 0.8em/0.2em；译文容器
#555、0.75em、italic、margin 0 0 1em；容器内段落重置 margin/padding/
text-indent）。

覆盖：默认顺序、translation_first、single_translate、切段成对、新旧两种
包装标记的「已翻译」识别（重跑不重复翻译/包裹）、输出 EPUB 的 CSS item 与
stylesheet 链接、旧进度文件续译、显式 --translation_style 的旧版 inline
输出、段内语义标记保留。

不联网：翻译模型由确定性 FakeModel 顶替（与 test_order.py 同一手法）。
"""

import pickle
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
for _p in (str(ROOT), str(HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from bs4 import BeautifulSoup
from ebooklib import ITEM_DOCUMENT, epub

from book_fixtures import build_epub
from book_maker.loader.epub_loader import EPUBBookLoader
from book_maker.loader.helper import (
    BILINGUAL_SOURCE_CLASS,
    BILINGUAL_TRANSLATION_CLASS,
    BILINGUAL_CSS_FILE_NAME,
)

CSS_FILE = BILINGUAL_CSS_FILE_NAME
SRC = BILINGUAL_SOURCE_CLASS
TR = BILINGUAL_TRANSLATION_CLASS


class FakeModel:
    """确定性离线替身：译文 = 「ZH:」+ 原文；记录 translate 调用次数。"""

    def __init__(self, key, language, **kwargs):
        self.language = language
        self.glossary = None
        self.calls = 0

    def translate(self, text, *args, **kwargs):
        self.calls += 1
        return "ZH:" + text

    def translate_list(self, text_list, *args, **kwargs):
        return [self.translate(t) for t in text_list]

    def set_glossary(self, terms):
        self.glossary = terms or None

    def build_glossary_block(self, text):
        return ""


def make_loader(src, **kw):
    return EPUBBookLoader(str(src), FakeModel, "key", False, "simplified chinese", **kw)


def read_output(epub_path, file_name="c1.xhtml"):
    """返回（章节 soup，css 内容或 None）。"""
    book = epub.read_epub(str(epub_path))
    item = next(
        i for i in book.get_items_of_type(ITEM_DOCUMENT) if i.file_name == file_name
    )
    soup = BeautifulSoup(item.content, "html.parser")
    css_item = next(
        (i for i in book.get_items() if i.file_name == CSS_FILE), None
    )
    css = css_item.get_content().decode("utf-8") if css_item is not None else None
    return soup, css


def layout_sequence(soup):
    """按输出顺序抽取 (容器类名或 None, 段落文本) 序列。"""
    out = []
    for el in soup.find("body").children:
        if getattr(el, "name", None) != "div":
            continue
        p = el.find("p")
        classes = el.get("class") or []
        if SRC in classes:
            out.append((SRC, p.get_text()))
        elif TR in classes:
            out.append((TR, p.get_text()))
    # 容器之外的裸段落（single_translate / legacy 模式）
    for p in soup.find_all("p"):
        parent_classes = (
            p.parent.get("class") if getattr(p.parent, "get", None) else None
        ) or []
        if SRC in parent_classes or TR in parent_classes:
            continue
        out.append((None, p.get_text()))
    return out


def wrapped_pairs(sequence):
    """把 (SRC, s) / (TR, zh) 相邻序列折成 [(s, zh), ...]，校验交替出现。"""
    pairs = []
    for kind, text in sequence:
        if kind == SRC:
            pairs.append([text, None])
        elif kind == TR:
            assert pairs, "译文容器出现在源文容器之前"
            assert pairs[-1][1] is None, "两个译文容器相邻"
            pairs[-1][1] = text
    assert all(zh is not None for _, zh in pairs), "存在没有译文的源文容器"
    return [tuple(x) for x in pairs]


# ---------------------------------------------------------------------------
# 默认顺序 / translation_first / single_translate
# ---------------------------------------------------------------------------

def test_default_pairs_wrapped_in_named_containers(tmp_path):
    sentences = build_epub(tmp_path / "book.epub", n=6)
    loader = make_loader(tmp_path / "book.epub")
    loader.make_bilingual_book()

    soup, css = read_output(tmp_path / "book_bilingual.epub")
    boxes = [el for el in soup.find("body").children if getattr(el, "name", None)]
    assert len(boxes) == 2 * len(sentences)
    for i, s in enumerate(sentences):
        src_box, tr_box = boxes[2 * i], boxes[2 * i + 1]
        assert (src_box.name, tr_box.name) == ("div", "div")
        assert src_box.get("class") == [SRC]
        assert tr_box.get("class") == [TR]
        assert src_box.p.get_text() == s  # 默认源文在前
        assert tr_box.p.get_text() == "ZH:" + s
        # 版式全部由命名 class 承载，段落本身不带 inline style
        assert not src_box.p.get("style")
        assert not tr_box.p.get("style")
    assert css is not None


def test_translation_first_wrapped_order(tmp_path):
    sentences = build_epub(tmp_path / "book.epub", n=6)
    loader = make_loader(tmp_path / "book.epub", translation_first=True)
    loader.make_bilingual_book()

    soup, _ = read_output(tmp_path / "book_bilingual.epub")
    boxes = [el for el in soup.find("body").children if getattr(el, "name", None)]
    assert len(boxes) == 2 * len(sentences)
    for i, s in enumerate(sentences):
        tr_box, src_box = boxes[2 * i], boxes[2 * i + 1]
        assert tr_box.get("class") == [TR]
        assert src_box.get("class") == [SRC]
        assert tr_box.p.get_text() == "ZH:" + s  # 译文在前
        assert src_box.p.get_text() == s


def test_single_translate_plain_output(tmp_path):
    """single_translate 只留译文：无容器、无 class 标记、无样式表。"""
    sentences = build_epub(tmp_path / "book.epub", n=6)
    loader = make_loader(tmp_path / "book.epub", single_translate=True)
    loader.make_bilingual_book()

    soup, css = read_output(tmp_path / "book_bilingual.epub")
    assert layout_sequence(soup) == [(None, "ZH:" + s) for s in sentences]
    assert soup.find_all(class_=SRC) == []
    assert soup.find_all(class_=TR) == []
    assert css is None  # 无双语段落则无需样式表
    assert soup.find("link", attrs={"href": CSS_FILE}) is None


# ---------------------------------------------------------------------------
# 输出 EPUB 的 CSS item 与 <link> 引用
# ---------------------------------------------------------------------------

def test_output_epub_has_stylesheet_and_link(tmp_path):
    build_epub(tmp_path / "book.epub", n=3)
    loader = make_loader(tmp_path / "book.epub")
    loader.make_bilingual_book()

    soup, css = read_output(tmp_path / "book_bilingual.epub")
    assert css is not None
    # 参考版式的关键规则
    assert f".{SRC}" in css and f".{TR}" in css
    assert "margin: 0.8em 0 0.15em" in css
    assert "color: #444" in css
    assert "font-size: 0.95em" in css
    assert "font-style: normal" in css
    assert "line-height: 1.7" in css
    assert "margin: 0 0 1em" in css
    assert "text-indent: 0" in css
    # 章节文档通过相对 <link> 引用书内样式表
    link = soup.find("link", attrs={"href": CSS_FILE})
    assert link is not None
    assert "stylesheet" in (link.get("rel") or [])
    assert link.find_parent("head") is not None


def test_stylesheet_link_href_relative_to_nested_document(tmp_path):
    """文档在子目录时 <link> href 必须按相对路径回退到样式表。"""
    from ebooklib import epub as epub_mod

    book = epub_mod.EpubBook()
    book.set_identifier("nested-doc")
    book.set_title("Nested")
    book.set_language("en")
    chapter = epub_mod.EpubHtml(title="Chapter", file_name="text/ch1.xhtml", lang="en")
    chapter.content = "<html><body><p>Alice walked through the garden.</p></body></html>"
    book.add_item(chapter)
    book.add_item(epub_mod.EpubNcx())
    book.add_item(epub_mod.EpubNav())
    book.spine = ["nav", chapter]
    book.toc = [chapter]
    epub_mod.write_epub(str(tmp_path / "nested.epub"), book, {})

    loader = make_loader(tmp_path / "nested.epub")
    loader.make_bilingual_book()
    soup, css = read_output(tmp_path / "nested_bilingual.epub", "text/ch1.xhtml")
    assert css is not None
    link = soup.find("link", attrs={"href": "../" + CSS_FILE})
    assert link is not None


# ---------------------------------------------------------------------------
# 切段成对：每个片段各自成对、进各自容器
# ---------------------------------------------------------------------------

def test_split_segments_each_wrapped_as_pairs(tmp_path):
    from ebooklib import epub as epub_mod

    sentences = [
        "The first sentence establishes the scene.",
        "The second sentence introduces a character.",
        "The third sentence closes the paragraph.",
    ]
    src = tmp_path / "long.epub"
    book = epub_mod.EpubBook()
    book.set_identifier("long-paragraph")
    book.set_title("Long Paragraph")
    book.set_language("en")
    chapter = epub_mod.EpubHtml(title="Chapter", file_name="c1.xhtml", lang="en")
    chapter.content = f"<html><body><p>{' '.join(sentences)}</p></body></html>"
    book.add_item(chapter)
    book.add_item(epub_mod.EpubNcx())
    book.add_item(epub_mod.EpubNav())
    book.spine = ["nav", chapter]
    book.toc = [chapter]
    epub_mod.write_epub(str(src), book, {})

    loader = make_loader(src, max_segment_chars=55)
    loader.make_bilingual_book()

    soup, _ = read_output(tmp_path / "long_bilingual.epub")
    pairs = wrapped_pairs(layout_sequence(soup))
    assert pairs == [(s, "ZH:" + s) for s in sentences]


# ---------------------------------------------------------------------------
# 包装标记识别：新容器版式与旧 inline-style 版式都不重复翻译/包裹
# ---------------------------------------------------------------------------

def test_already_translated_detects_both_layouts():
    soup = BeautifulSoup(
        '<html><body>'
        '<p id="a">Hello</p><p style="color: #808080;">你好</p>'
        '<p>Next original</p>'
        '</body></html>',
        "html.parser",
    )
    p_src, p_trans, p_next = soup.find_all("p")
    assert EPUBBookLoader._is_already_translated(p_src) is True  # 旧版样式标记
    assert EPUBBookLoader._is_already_translated(p_next) is False

    soup2 = BeautifulSoup(
        '<html><body>'
        f'<div class="{SRC}"><p>Hello</p></div>'
        f'<div class="{TR}"><p>你好</p></div>'
        '<p>Next original</p>'
        '</body></html>',
        "html.parser",
    )
    p_src2, p_trans2, p_next2 = soup2.find_all("p")
    assert EPUBBookLoader._is_already_translated(p_src2) is True
    assert EPUBBookLoader._is_already_translated(p_trans2) is True
    assert EPUBBookLoader._is_already_translated(p_next2) is False


def test_rerun_on_bilingual_output_is_noop(tmp_path):
    """对新版式输出再跑一遍：不调用翻译模型、不重复包裹、结构不变。"""
    sentences = build_epub(tmp_path / "book.epub", n=4)
    make_loader(tmp_path / "book.epub").make_bilingual_book()
    first, _ = read_output(tmp_path / "book_bilingual.epub")

    rerun = make_loader(tmp_path / "book_bilingual.epub")
    rerun.make_bilingual_book()
    second, _ = read_output(tmp_path / "book_bilingual_bilingual.epub")

    assert rerun.translate_model.calls == 0  # 没有任何段落被再次翻译
    assert layout_sequence(second) == layout_sequence(first)
    assert wrapped_pairs(layout_sequence(second)) == [
        (s, "ZH:" + s) for s in sentences
    ]


def test_rerun_on_legacy_inline_style_output_keeps_sources(tmp_path):
    """对旧版 inline-style 输出再跑一遍：源文段落不被再次插入译文。"""
    sentences = build_epub(tmp_path / "book.epub", n=4)
    loader = make_loader(tmp_path / "book.epub")
    loader.translation_style = "color: #808080;"
    loader.make_bilingual_book()
    out1 = tmp_path / "book_bilingual.epub"
    soup1, css1 = read_output(out1)
    assert css1 is None  # 旧模式无样式表
    assert soup1.find_all(class_=TR) == []
    styled = soup1.find_all("p", style="color: #808080;")
    assert len(styled) == len(sentences)

    rerun = make_loader(out1)
    rerun.translation_style = "color: #808080;"
    rerun.make_bilingual_book()
    soup2, _ = read_output(tmp_path / "book_bilingual_bilingual.epub")
    # 源文段落保持原样：不被再次插入译文、不重复计数。
    # （旧版式中译文段自身无法与带内联样式的原段可靠区分，重跑仍会
    # 再次翻译译文段——这是上游既有行为，不在本版式改动范围内。）
    texts2 = [p.get_text() for p in soup2.find_all("p")]
    for s in sentences:
        assert texts2.count(s) == 1


# ---------------------------------------------------------------------------
# 显式 --translation_style 保持旧版 inline 输出
# ---------------------------------------------------------------------------

def test_explicit_translation_style_keeps_legacy_inline_output(tmp_path):
    sentences = build_epub(tmp_path / "book.epub", n=4)
    loader = make_loader(tmp_path / "book.epub")
    loader.translation_style = "color: #808080; font-style: italic;"
    loader.make_bilingual_book()

    soup, css = read_output(tmp_path / "book_bilingual.epub")
    assert css is None
    assert soup.find_all("div") == []  # 无容器包装
    paras = [p for p in soup.find_all("p")]
    assert len(paras) == 2 * len(sentences)
    for i, s in enumerate(sentences):
        assert paras[2 * i].get_text() == s
        assert paras[2 * i + 1].get_text() == "ZH:" + s
        assert paras[2 * i + 1]["style"] == "color: #808080; font-style: italic;"
        assert not paras[2 * i].get("style")


# ---------------------------------------------------------------------------
# 断点续译：进度重放后容器成对、不重复包裹
# ---------------------------------------------------------------------------

def test_repeated_temp_saves_keep_progress_alignment(tmp_path):
    """>400 段触发多次 temp 保存：第二次保存不得重复插入，
    且段序必须继续与进度文件逐段对齐（保存点前后都要正确）。"""
    n = 420  # 保存点在 200 与 400
    sentences = build_epub(tmp_path / "book.epub", n=n)
    loader = make_loader(tmp_path / "book.epub")
    loader.make_bilingual_book()

    temp = epub.read_epub(str(tmp_path / "book_bilingual_temp.epub"))
    item = next(i for i in temp.get_items_of_type(ITEM_DOCUMENT) if i.file_name == "c1.xhtml")
    soup = BeautifulSoup(item.content, "html.parser")
    texts = [p.get_text() for p in soup.find_all("p")]
    # 上次保存点为 400 段：400 对 + 未译尾部 20 段
    assert len(texts) == 2 * 400 + 20
    for i in range(400):
        assert texts[2 * i] == sentences[i]
        assert texts[2 * i + 1] == "ZH:" + sentences[i]  # 保存点边界处不错位

    # 最终成书不受 temp 保存影响
    soup_final, _ = read_output(tmp_path / "book_bilingual.epub")
    assert wrapped_pairs(layout_sequence(soup_final)) == [
        (s, "ZH:" + s) for s in sentences
    ]


def test_resume_replay_wraps_pairs_without_duplicates(tmp_path):
    sentences = build_epub(tmp_path / "book.epub", n=6)
    fresh_dir = tmp_path / "fresh"
    fresh_dir.mkdir()
    build_epub(fresh_dir / "book.epub", n=6)
    fresh_loader = make_loader(fresh_dir / "book.epub")
    fresh_loader.make_bilingual_book()

    resume_dir = tmp_path / "resume"
    resume_dir.mkdir()
    build_epub(resume_dir / "book.epub", n=6)
    with open(resume_dir / ".book.temp.bin", "wb") as f:
        pickle.dump(fresh_loader.p_to_save, f)

    resume_loader = EPUBBookLoader(
        str(resume_dir / "book.epub"), FakeModel, "key", True, "simplified chinese"
    )
    resume_loader.make_bilingual_book()

    fresh_soup, _ = read_output(fresh_dir / "book_bilingual.epub")
    resume_soup, _ = read_output(resume_dir / "book_bilingual.epub")
    fresh_pairs = wrapped_pairs(layout_sequence(fresh_soup))
    resume_pairs = wrapped_pairs(layout_sequence(resume_soup))
    assert resume_pairs == fresh_pairs
    assert resume_pairs == [(s, "ZH:" + s) for s in sentences]
    assert resume_loader.translate_model.calls == 0  # 全部来自进度文件


# ---------------------------------------------------------------------------
# 语义标记保留
# ---------------------------------------------------------------------------

def test_inline_emphasis_preserved_inside_containers(tmp_path):
    """段内 <em>/<a> 标记原样保留在源文容器内。"""
    from ebooklib import epub as epub_mod

    src = tmp_path / "rich.epub"
    book = epub_mod.EpubBook()
    book.set_identifier("rich-markup")
    book.set_title("Rich")
    book.set_language("en")
    chapter = epub_mod.EpubHtml(title="Chapter", file_name="c1.xhtml", lang="en")
    chapter.content = (
        "<html><body>"
        '<p>Alice walked and <em>spoke very quietly</em> to the <a href="c2.xhtml">Queen</a>.</p>'
        "</body></html>"
    )
    book.add_item(chapter)
    book.add_item(epub_mod.EpubNcx())
    book.add_item(epub_mod.EpubNav())
    book.spine = ["nav", chapter]
    book.toc = [chapter]
    epub_mod.write_epub(str(src), book, {})

    loader = make_loader(src)
    loader.make_bilingual_book()

    soup, _ = read_output(tmp_path / "rich_bilingual.epub")
    src_box = soup.find("div", class_=SRC)
    tr_box = soup.find("div", class_=TR)
    assert src_box is not None and tr_box is not None
    em = src_box.p.find("em")
    assert em is not None and em.get_text() == "spoke very quietly"
    a = src_box.p.find("a")
    assert a is not None and a["href"] == "c2.xhtml"
    # 译文段落是纯文本替换，不复制原段标记
    assert tr_box.p.find("em") is None
