"""阶段3 EPUB HTML 拆分结构安全的离线验收测试。

覆盖（任务要求的测试矩阵）：
* 含 id 的 <span>/<p> 被拆分后全文档 id/xml:id/name 唯一（不重复）；
* 含 <a href="#fn1"> 与对应锚点的段落拆分后内部链接仍有效；
* 嵌套行内标签（strong>em）跨切点正确闭合、无非法 <a> 嵌套；
* drop-cap 只出现一次（不扩散到后续拆分段与译文段）；
* <sup> 脚注段落维持整段回退、脚注引用不丢失；
* XHTML 可被 lxml XML 解析（良构）；
* 原文逐字完整（拼回一致、无空格注入）；
* 零宽自包含标签（<a id> / <br/> / <img/>）在段间/段首/段尾空白间隙不丢失；
* split_paragraph_html 类体修复：EPUBBookLoaderHelper.deal_old/deal_new 为类方法；
* _save_temp_book 对拆分段落多次保存不错位；
* 产后校验器 epub_validator 对正常输出报 PASS、对损坏结构报 FAIL。

不联网：翻译模型由确定性 FakeModel 顶替（与 test_order.py 同一手法）。
"""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path

from lxml import etree

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
for _p in (str(ROOT), str(HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from bs4 import BeautifulSoup
from ebooklib import ITEM_DOCUMENT, epub

from book_fixtures import build_epub
from book_maker.epub_validator import validate_epub
from book_maker.loader.epub_loader import EPUBBookLoader, _write_epub_raw
from book_maker.loader.helper import split_paragraph_html
from book_maker.text_segmenter import join_segments, split_long_text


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


def make_loader(src, **kw):
    return EPUBBookLoader(
        str(src), FakeModel, "key", False, "simplified chinese", **kw
    )


def read_document(epub_path, file_name="c1.xhtml"):
    """返回输出 EPUB 中指定 XHTML 文档的字节与 BeautifulSoup 解析结果。"""
    book = epub.read_epub(str(epub_path))
    item = next(
        i for i in book.get_items_of_type(ITEM_DOCUMENT) if i.file_name == file_name
    )
    return item.content, BeautifulSoup(item.content, "html.parser")


def iter_xhtml_names(epub_path):
    with zipfile.ZipFile(str(epub_path)) as zf:
        return [
            n
            for n in zf.namelist()
            if n.lower().endswith((".xhtml", ".html", ".htm"))
        ]


def assert_all_xhtml_well_formed(epub_path):
    """输出 EPUB 中每个 XHTML 都必须能通过严格 lxml XML 解析。"""
    with zipfile.ZipFile(str(epub_path)) as zf:
        for name in iter_xhtml_names(epub_path):
            data = zf.read(name)
            root = etree.fromstring(
                data,
                parser=etree.XMLParser(resolve_entities=False, no_network=True),
            )  # 语法错误会直接抛 XMLSyntaxError 使断言失败
            assert root is not None, name


def collect_ids(soup):
    ids = []
    for el in soup.find_all(True):
        if el.get("id"):
            ids.append(el.get("id"))
        if el.get("xml:id"):
            ids.append(el.get("xml:id"))
    return ids


def assert_no_duplicate_ids(soup):
    ids = collect_ids(soup)
    dupes = {i for i in ids if ids.count(i) > 1}
    assert not dupes, f"重复 HTML id/xml:id: {sorted(dupes)}"


def assert_internal_links_resolve(soup, doc_ids=None):
    """文档内全部 href="#..." 与已有 <a name> 锚点都必须存在。"""
    targets = set(collect_ids(soup))
    targets |= {a.get("name") for a in soup.find_all("a") if a.get("name")}
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if href.startswith("#"):
            frag = href[1:]
            assert frag in targets, f"悬空内部链接 href={href!r}"


def build_rich_epub(path, body_html, *, file_name="c1.xhtml"):
    """写一本单章 EPUB，body_html 直接嵌入 <body> 内。"""
    book = epub.EpubBook()
    book.set_identifier("mollibrary-structure")
    book.set_title("Structure")
    book.set_language("en")
    chapter = epub.EpubHtml(title="Chapter", file_name=file_name, lang="en")
    chapter.content = f"<html><body>{body_html}</body></html>"
    book.add_item(chapter)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", chapter]
    book.toc = [chapter]
    epub.write_epub(str(path), book, {})


S3 = (
    "The first sentence of the passage sets out the scene with care. "
    "The second sentence introduces the main character of the tale. "
    "The third sentence closes the opening with a quiet resolve."
)
SEG3 = [
    "The first sentence of the passage sets out the scene with care.",
    "The second sentence introduces the main character of the tale.",
    "The third sentence closes the opening with a quiet resolve.",
]


# ---------------------------------------------------------------------------
# 1) 含 id 的 span/p 被拆分后全文档 id 唯一
# ---------------------------------------------------------------------------

def test_split_span_id_unique_across_document(tmp_path):
    body = (
        f'<p id="p1" class="body">Preface text before the span runs long enough here. '
        f'<span id="mark1" class="note">Marked text continues into the second part.</span> '
        f'Trailing text wraps up the paragraph nicely.</p>'
    )
    src = tmp_path / "book.epub"
    build_rich_epub(src, body)
    loader = make_loader(src, max_segment_chars=60)
    loader.make_bilingual_book()

    _, soup = read_document(tmp_path / "book_bilingual.epub")
    assert_no_duplicate_ids(soup)
    # 原始 id 仍存在（保留在首个包含它的片段）
    ids = collect_ids(soup)
    assert "p1" in ids and "mark1" in ids
    assert_all_xhtml_well_formed(tmp_path / "book_bilingual.epub")


def test_straddling_link_id_unique_and_href_kept(tmp_path):
    body = (
        '<p id="p1">The story opens quietly enough and then a '
        '<a id="a1" name="n1" href="#fn1" class="ref">footnote link spans across</a> '
        "the cut point and keeps going for a while afterwards.</p>"
        '<p id="fn1">Target footnote explanation lives here.</p>'
    )
    src = tmp_path / "book.epub"
    build_rich_epub(src, body)
    loader = make_loader(src, max_segment_chars=60)
    loader.make_bilingual_book()

    _, soup = read_document(tmp_path / "book_bilingual.epub")
    assert_no_duplicate_ids(soup)
    ids = collect_ids(soup)
    assert ids.count("a1") == 1
    assert ids.count("p1") == 1
    assert ids.count("fn1") == 1
    # href 必须原样保留（拆分不破坏链接目标）
    hrefs = [a.get("href") for a in soup.find_all("a", href=True)]
    assert "#fn1" in hrefs
    assert_internal_links_resolve(soup)
    assert_all_xhtml_well_formed(tmp_path / "book_bilingual.epub")
    report = validate_epub(tmp_path / "book_bilingual.epub", source_epub_path=src)
    assert report.ok, report.summary()


def test_split_straddling_span_and_link_attrs_checked_both_sides():
    """跨切点标签两侧属性逐一核对：首段留 id/xml:id/name，后续段去重并深拷贝 class。"""
    html = (
        '<p id="p1" xml:id="xp1" class="body dropcap">'
        'Intro <span id="sp1" xml:id="xsp1" class="hl" data-k="v">'
        '<a id="a1" name="n1" xml:id="xa1" href="#fn1" class="ref" title="Note">'
        "first half and second half</a></span> tail.</p>"
    )
    p = BeautifulSoup(html, "html.parser").find("p")
    segs = ["Intro first half", "and second half tail."]
    pieces = split_paragraph_html(p, segs)
    assert pieces is not None and len(pieces) == 2
    assert [t.get_text() for t in pieces] == segs

    # 外层 <p>：首段留 id/xml:id/dropcap，第二段剥离 id/xml:id 与 dropcap，仅留 body
    assert pieces[0].get("id") == "p1"
    assert pieces[0].get("xml:id") == "xp1"
    assert pieces[0].get("class") == ["body", "dropcap"]
    assert pieces[1].get("id") is None
    assert pieces[1].get("xml:id") is None
    assert pieces[1].get("class") == ["body"]
    assert pieces[0]["class"] is not pieces[1]["class"]

    # 跨切点 <span>：首段留 id/xml:id，第二段剥离，双方均保留 class/data-k 且不共享 list
    sp0, sp1 = pieces[0].find("span"), pieces[1].find("span")
    assert sp0.get("id") == "sp1" and sp0.get("xml:id") == "xsp1"
    assert sp1.get("id") is None and sp1.get("xml:id") is None
    assert sp0.get("class") == ["hl"] and sp1.get("class") == ["hl"]
    assert sp0["class"] is not sp1["class"]
    assert sp0.get("data-k") == "v" and sp1.get("data-k") == "v"

    # 跨切点 <a>：首段留 id/name/xml:id，第二段剥离，双方均保留 href/class/title
    a0, a1 = pieces[0].find("a"), pieces[1].find("a")
    assert a0.get("id") == "a1" and a0.get("name") == "n1" and a0.get("xml:id") == "xa1"
    assert a1.get("id") is None and a1.get("name") is None and a1.get("xml:id") is None
    assert a0.get("href") == "#fn1" and a1.get("href") == "#fn1"
    assert a0.get("title") == "Note" and a1.get("title") == "Note"
    assert a0.get("class") == ["ref"] and a1.get("class") == ["ref"]
    assert a0["class"] is not a1["class"]


# ---------------------------------------------------------------------------
# 2) <a href="#fn1"> 与对应锚点：拆分后链接仍有效
# ---------------------------------------------------------------------------

def test_internal_footnote_link_still_resolves_after_split(tmp_path):
    body = (
        '<p id="p1">First part of the narrative introduces the scene. '
        'A reference <a href="#fn1">[1]</a> sits right in the middle of it all. '
        "Second part of the narrative continues the thread at length.</p>"
        '<p id="fn1">Footnote number one explains the reference in detail.</p>'
    )
    src = tmp_path / "book.epub"
    build_rich_epub(src, body)
    loader = make_loader(src, max_segment_chars=60)
    loader.make_bilingual_book()

    _, soup = read_document(tmp_path / "book_bilingual.epub")
    assert_internal_links_resolve(soup)
    assert soup.find(id="fn1") is not None  # 锚点仍在
    report = validate_epub(
        tmp_path / "book_bilingual.epub", source_epub_path=src
    )
    assert report.ok, report.summary()


def test_zero_width_anchor_survives_whitespace_gaps(tmp_path):
    """空锚点 <a id> 位于段间/段首/段尾空白间隙时不得丢失。"""
    body = (
        '<p id="p1">Opening words of the paragraph come first. '
        '<a id="page10"></a> '
        "Closing words of the paragraph follow after the anchor mark.</p>"
        '<p id="p2">Another paragraph starts here and continues for a bit. '
        "More text follows to round out the second paragraph fully.</p>"
    )
    src = tmp_path / "book.epub"
    build_rich_epub(src, body)
    loader = make_loader(src, max_segment_chars=60)
    loader.make_bilingual_book()

    _, soup = read_document(tmp_path / "book_bilingual.epub")
    assert_no_duplicate_ids(soup)
    assert soup.find(id="page10") is not None, "空锚点 <a id=page10> 被静默丢弃"
    assert_internal_links_resolve(soup)


def test_zero_width_anchor_via_direct_split(tmp_path):
    """split_paragraph_html 单元级：段间/段首/段尾空白间隙的空锚点全保留。"""
    cases = [
        '<p id="x">First.<a id="a1"></a> Second part of the text goes here.</p>',
        '<p id="x">First. <a id="page10"></a> Second part of the text goes here.</p>',
        '<p id="x"><a id="a0"></a> First. Second part of the text goes here.</p>',
        '<p id="x">First. Second part of the text goes here.<a id="a9"></a> </p>',
        '<p id="x">First. Second part of the text goes here. <a id="a9"></a></p>',
        '<p id="x">First.<br/> Second part of the text goes here.</p>',
    ]
    segs = ["First.", "Second part of the text goes here."]
    expected_anchors = [
        "a1", "page10", "a0", "a9", "a9", None,
    ]
    for html, want in zip(cases, expected_anchors):
        p = BeautifulSoup(html, "html.parser").find("p")
        pieces = split_paragraph_html(p, segs)
        assert pieces is not None, html
        assert [t.get_text() for t in pieces] == segs, html
        if want is None:  # <br/> 用例：断言 br 保留
            brs = [t for t in pieces if t.find("br") is not None]
            assert len(brs) == 1, html
        else:
            found = [t for t in pieces if t.find(id=want) is not None]
            assert len(found) == 1, f"锚点 {want} 丢失或重复: {html}"
            # 锚点不得被错误吸入其它标签（非法嵌套检查）
            holder = found[0].find(id=want).parent.name
            assert holder == "p", f"锚点 {want} 挂在 <{holder}> 下: {found[0]}"


# ---------------------------------------------------------------------------
# 3) 嵌套行内标签（strong>em）跨切点闭合正确、无非法 <a> 嵌套
# ---------------------------------------------------------------------------

def test_nested_inline_tags_close_correctly(tmp_path):
    body = (
        '<p>Plain opening text comes before the markup begins. '
        "<strong>bold text with <em>nested emphasis spanning across</em> "
        "the cut point continues boldly</strong> and then plain text resumes.</p>"
    )
    src = tmp_path / "book.epub"
    build_rich_epub(src, body)
    loader = make_loader(src, max_segment_chars=60)
    loader.make_bilingual_book()

    content, soup = read_document(tmp_path / "book_bilingual.epub")
    assert_all_xhtml_well_formed(tmp_path / "book_bilingual.epub")
    # 无非法嵌套 <a>
    for a in soup.find_all("a"):
        assert a.find_parent("a") is None, "出现非法嵌套 <a>"
    # strong 内的 em 完整闭合（lxml 良构性已证明闭合，再验证内容随段保留）
    sources = [
        p.get_text()
        for box in soup.find_all("div", class_="bilingual-source")
        for p in box.find_all("p")
    ]
    expected_text = (
        "Plain opening text comes before the markup begins. "
        "bold text with nested emphasis spanning across "
        "the cut point continues boldly and then plain text resumes."
    )
    assert join_segments(sources) == expected_text
    # 拆分确实发生
    assert len(sources) >= 2
    report = validate_epub(tmp_path / "book_bilingual.epub", source_epub_path=src)
    assert report.ok, report.summary()


def test_split_nested_strong_em_unit():
    html = (
        "<p>Plain opening text comes before the markup begins. "
        "<strong>bold text with <em>nested emphasis spanning across</em> "
        "the cut point continues boldly</strong> and then plain text resumes.</p>"
    )
    p = BeautifulSoup(html, "html.parser").find("p")
    segs = [
        "Plain opening text comes before the markup begins.",
        "bold text with nested emphasis spanning across the cut point",
        "continues boldly and then plain text resumes.",
    ]
    pieces = split_paragraph_html(p, segs)
    assert pieces is not None and len(pieces) == 3
    assert [t.get_text() for t in pieces] == segs
    # 每个片段序列化后都是平衡的 XML 片段（包一层后可解析）
    parser = etree.XMLParser(resolve_entities=False)
    for piece in pieces:
        wrapped = f'<w xmlns="http://www.w3.org/1999/xhtml">{piece.decode()}</w>'
        etree.fromstring(wrapped.encode(), parser)  # 不平衡会抛异常
    # 中段 strong>em 都在；首尾段无 em
    assert pieces[1].find("strong") is not None
    assert pieces[1].find("em") is not None
    assert pieces[0].find("strong") is None
    assert pieces[2].find("em") is None


def test_no_illegal_nested_a_via_direct_split():
    """前驱 <a> 闭合后的空锚点不得吸入前一个 <a> 内。"""
    html = (
        '<p><a href="#fn1">Link text</a><a id="after"></a> more text follows '
        "the anchors here. Second sentence ends the paragraph.</p>"
    )
    p = BeautifulSoup(html, "html.parser").find("p")
    segs = ["Link text more text follows the anchors here.", "Second sentence ends the paragraph."]
    pieces = split_paragraph_html(p, segs)
    assert pieces is not None
    first_a = pieces[0].find("a", href="#fn1")
    assert first_a is not None
    assert first_a.find("a") is None, "非法 <a> 嵌套 <a>"
    after = pieces[0].find(id="after")
    assert after is not None and after.parent.name == "p"


def test_img_inside_em_stays_inside(tmp_path):
    """段首行内标签内的 <img/> 不得脱出到标签外。"""
    body = (
        '<p>Opening words of this paragraph run along here. '
        '<em><img src="star.png" alt="*"/>emphasised words continue onward.</em> '
        "Final plain text closes the paragraph properly.</p>"
    )
    src = tmp_path / "book.epub"
    build_rich_epub(src, body)
    loader = make_loader(src, max_segment_chars=60)
    loader.make_bilingual_book()

    _, soup = read_document(tmp_path / "book_bilingual.epub")
    imgs = soup.find_all("img", src="star.png")
    assert len(imgs) == 1, "<img> 丢失或重复"
    assert imgs[0].find_parent("em") is not None, "<img/> 脱出了 <em>"


# ---------------------------------------------------------------------------
# 4) drop-cap 只出现一次
# ---------------------------------------------------------------------------

def test_dropcap_appears_once_after_split(tmp_path):
    body = (
        '<p class="dropcap">Whispered secrets of the old house drifted down the '
        "stairs. Shadows gathered beneath the doorway in silent watch.</p>"
    )
    src = tmp_path / "book.epub"
    build_rich_epub(src, body)
    loader = make_loader(src, max_segment_chars=60)
    loader.make_bilingual_book()

    _, soup = read_document(tmp_path / "book_bilingual.epub")
    with_dropcap = [
        p for p in soup.find_all("p", class_="dropcap")
    ]
    assert len(with_dropcap) == 1, (
        f"drop-cap class 扩散到 {len(with_dropcap)} 个段落"
    )
    # 源文首段保留 class；其余拆分段与译文段不得再有
    assert_all_xhtml_well_formed(tmp_path / "book_bilingual.epub")


def test_dropcap_inline_span_appears_once(tmp_path):
    """行内 drop-cap <span class="drop-f">W</span> 只留在首段源文。"""
    body = (
        '<p><span class="drop-f">W</span>hispered secrets of the old house '
        "drifted down the stairs. Shadows gathered beneath the doorway.</p>"
    )
    src = tmp_path / "book.epub"
    build_rich_epub(src, body)
    loader = make_loader(src, max_segment_chars=60)
    loader.make_bilingual_book()

    _, soup = read_document(tmp_path / "book_bilingual.epub")
    spans = soup.find_all("span", class_="drop-f")
    assert len(spans) == 1, f"drop-cap span 出现 {len(spans)} 次"
    # 必须在源文容器内（不在译文段）
    parent_classes = spans[0].find_parent("div").get("class") or []
    assert "bilingual-source" in parent_classes


# ---------------------------------------------------------------------------
# 5) <sup> 脚注：整段回退 + 脚注引用完整
# ---------------------------------------------------------------------------

def test_sup_paragraph_falls_back_whole(tmp_path):
    """含可见文本 <sup> 的段落不拆分：整段回退，sup 与脚注链接保留。"""
    body = (
        '<p id="p1">Opening narration of the chapter flows along calmly. '
        'A note arrives<sup><a id="r1" href="#fn1">1</a></sup> and the '
        "narration keeps moving forward past it for a while.</p>"
        '<p id="fn1">Footnote text explains everything in detail here.</p>'
    )
    src = tmp_path / "book.epub"
    build_rich_epub(src, body)
    loader = make_loader(src, max_segment_chars=40)
    loader.make_bilingual_book()

    _, soup = read_document(tmp_path / "book_bilingual.epub")
    # 整段回退：原文段完整保留（含 sup 与链接）
    src_boxes = soup.find_all("div", class_="bilingual-source")
    target = None
    for box in src_boxes:
        p = box.find("p", id="p1")
        if p is not None:
            target = p
    assert target is not None, "原文段丢失"
    sup = target.find("sup")
    assert sup is not None, "<sup> 脚注丢失"
    a = sup.find("a", href="#fn1")
    assert a is not None and a.get_text() == "1", "脚注引用链接损坏"
    assert soup.find(id="fn1") is not None
    assert_no_duplicate_ids(soup)
    report = validate_epub(tmp_path / "book_bilingual.epub", source_epub_path=src)
    assert report.ok, report.summary()


def test_empty_sup_and_noteref_paragraph_falls_back_whole(tmp_path):
    """无可见文本 <sup><img/></sup> 与 EPUB3 noteref 段落同样整段回退。"""
    body = (
        '<p id="p1">Narration flows calmly along the quiet river bank here. '
        "<sup><img src=\"star.png\" alt=\"*\"/></sup> "
        "Narration continues past the star marker for a good while.</p>"
        '<p id="p2">Another paragraph mentions a place<sup><a id="r2" href="#fn9"></a></sup> '
        "and then keeps going for a long stretch of text.</p>"
        '<p id="fn9">Another footnote target lives here.</p>'
    )
    src = tmp_path / "book.epub"
    build_rich_epub(src, body)
    loader = make_loader(src, max_segment_chars=40)
    loader.make_bilingual_book()

    _, soup = read_document(tmp_path / "book_bilingual.epub")
    assert_no_duplicate_ids(soup)
    # 空锚点 sup 链接与 img sup 均不得丢失
    assert soup.find(id="r2") is not None, "空锚点脚注引用丢失"
    assert soup.find("img", src="star.png") is not None, "图片脚注丢失"
    report = validate_epub(tmp_path / "book_bilingual.epub", source_epub_path=src)
    assert report.ok, report.summary()


def test_split_paragraph_html_rejects_sup():
    html = '<p>First half of the sentence goes along here.<sup>1</sup> Second half continues after the note.</p>'
    p = BeautifulSoup(html, "html.parser").find("p")
    assert split_paragraph_html(p, ["First half of the sentence goes along here.", "Second half continues after the note."]) is None


def test_split_paragraph_html_rejects_noteref():
    html = (
        '<p>First half of the sentence goes along here. '
        '<a id="r1" href="#fn1" epub:type="noteref">[1]</a> '
        "Second half continues after the reference.</p>"
    )
    p = BeautifulSoup(html, "html.parser").find("p")
    assert split_paragraph_html(
        p, ["First half of the sentence goes along here.", "Second half continues after the reference."]
    ) is None


# ---------------------------------------------------------------------------
# 6) XHTML 良构 + 产后校验器
# ---------------------------------------------------------------------------

def test_output_epub_passes_builtin_validation(tmp_path):
    sentences = build_epub(tmp_path / "book.epub", n=6)
    loader = make_loader(tmp_path / "book.epub")
    loader.make_bilingual_book()

    out = tmp_path / "book_bilingual.epub"
    assert_all_xhtml_well_formed(out)
    report = validate_epub(out, source_epub_path=tmp_path / "book.epub")
    assert report.ok, report.summary()
    assert report.errors == []
    assert report.documents_checked >= 1
    assert report.total_ids >= 1


def test_validator_flags_duplicate_id():
    from book_maker.epub_validator import validate_xhtml_bytes

    bad = (
        '<html xmlns="http://www.w3.org/1999/xhtml"><body>'
        '<p id="p1">One</p><p id="p1">Two</p>'
        "</body></html>"
    )
    _, issues = validate_xhtml_bytes(bad.encode("utf-8"), file_name="t.xhtml")
    codes = {i.code for i in issues}
    assert "DUPLICATE_ID" in codes


def test_validator_flags_broken_internal_link():
    from book_maker.epub_validator import validate_epub

    src = Path("/nonexistent-source.epub")  # 只做单文件校验
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "bad.epub"
        build_rich_epub(path, '<p><a href="#missing">x text</a> and more words here.</p>')
        report = validate_epub(path)  # 无 source → 只查结构
        assert not report.ok
        assert any(i.code == "BROKEN_INTERNAL_LINK" for i in report.issues)


def test_validator_ignores_protocol_relative_external_link(tmp_path):
    from book_maker.epub_validator import validate_epub

    path = tmp_path / "ext.epub"
    build_rich_epub(
        path,
        '<p><a href="//example.invalid/path">external link text</a> and more words here.</p>',
    )
    report = validate_epub(path)  # 无 source → 只查结构
    assert not any(
        i.code in ("BROKEN_INTERNAL_LINK", "BROKEN_FOOTNOTE_LINK")
        for i in report.issues
    )
    # 内部断链检测本身仍有效：同一校验器应能抓到悬空 fragment
    bad = tmp_path / "bad.epub"
    build_rich_epub(
        bad,
        '<p><a href="#missing">dangling anchor text</a> and more words here.</p>',
    )
    assert not validate_epub(bad).ok


def test_validator_flags_illegal_nesting_and_div():
    from book_maker.epub_validator import validate_xhtml_bytes

    bad = (
        '<html xmlns="http://www.w3.org/1999/xhtml"><body>'
        '<a href="#a">outer<a href="#b">inner</a></a>'
        "<ul><div><li>item</li></div></ul>"
        "</body></html>"
    )
    _, issues = validate_xhtml_bytes(bad.encode("utf-8"), file_name="t.xhtml")
    codes = {i.code for i in issues}
    assert "ILLEGAL_NESTED_A" in codes
    assert "ILLEGAL_CONTAINER_CHILD" in codes


def test_validator_flags_xml_parse_error():
    from book_maker.epub_validator import validate_xhtml_bytes

    _, issues = validate_xhtml_bytes(b"<p>unclosed</body>", file_name="t.xhtml")
    assert any(i.code == "XML_PARSE_ERROR" for i in issues)


# ---------------------------------------------------------------------------
# 7) 原文逐字完整（拼回一致、无空格注入、标点不变）
# ---------------------------------------------------------------------------

def test_source_text_verbatim_integrity(tmp_path):
    body = (
        '<p id="p1">Opening text with, punctuation; stays intact! '
        '<em>emphasis words travel safely</em> across every single cut. '
        "Trailing words close the whole paragraph out.</p>"
    )
    src = tmp_path / "book.epub"
    build_rich_epub(src, body)
    loader = make_loader(src, max_segment_chars=45)
    loader.make_bilingual_book()

    _, soup = read_document(tmp_path / "book_bilingual.epub")
    sources = [
        p.get_text()
        for box in soup.find_all("div", class_="bilingual-source")
        for p in box.find_all("p")
    ]
    assert len(sources) >= 2, "前置确认：段落确实被拆分"
    joined = join_segments(sources)
    original = (
        "Opening text with, punctuation; stays intact! "
        "emphasis words travel safely across every single cut. "
        "Trailing words close the whole paragraph out."
    )
    assert joined == original, f"原文逐字不完整:\n got={joined!r}\n want={original!r}"
    report = validate_epub(tmp_path / "book_bilingual.epub", source_epub_path=src)
    assert report.ok, report.summary()


def test_cjk_source_text_verbatim_without_injected_spaces(tmp_path):
    """中文含标点与嵌套行内标签拆分后，原文逐字拼回完全一致、不注入任何空格。"""
    body = (
        '<p id="zh1">这是第一句话，带着逗号与顿号、用来检查标点。'
        '<strong id="st1"><em id="em1">紧接着是第二句强调内容，跨越分段切点。</em></strong>'
        "最后第三句话收束全段，不得出现多余空格！</p>"
    )
    src = tmp_path / "zh.epub"
    build_rich_epub(src, body)
    loader = make_loader(src, max_segment_chars=18)
    loader.make_bilingual_book()

    _, soup = read_document(tmp_path / "zh_bilingual.epub")
    assert_no_duplicate_ids(soup)
    sources = [
        p.get_text()
        for box in soup.find_all("div", class_="bilingual-source")
        for p in box.find_all("p")
    ]
    assert len(sources) >= 2
    original = (
        "这是第一句话，带着逗号与顿号、用来检查标点。"
        "紧接着是第二句强调内容，跨越分段切点。"
        "最后第三句话收束全段，不得出现多余空格！"
    )
    assert "".join(sources) == original
    report = validate_epub(tmp_path / "zh_bilingual.epub", source_epub_path=src)
    assert report.ok, report.summary()


def test_single_translate_preserves_anchors_and_unique_ids(tmp_path):
    """single_translate 拆分后不撞 ID，且原段落及段内锚点目标仍可解析。"""
    body = (
        '<p id="p1">First sentence of a longer paragraph here. '
        '<a id="anchor1"></a>Second sentence follows right after it here. '
        '<a href="#p1">back</a> and <a href="#anchor1">anchor</a>.</p>'
    )
    src = tmp_path / "single.epub"
    build_rich_epub(src, body)
    loader = make_loader(src, max_segment_chars=45, single_translate=True)
    loader.make_bilingual_book()

    _, soup = read_document(tmp_path / "single_bilingual.epub")
    assert_no_duplicate_ids(soup)
    assert soup.find(id="p1") is not None
    assert soup.find(id="anchor1") is not None
    report = validate_epub(
        tmp_path / "single_bilingual.epub",
        source_epub_path=src,
        single_translate=True,
    )
    assert report.ok, report.summary()


# ---------------------------------------------------------------------------
# 8) 类体修复：EPUBBookLoaderHelper 方法恢复 + accumulated_num>1 不再 AttributeError
# ---------------------------------------------------------------------------

def test_helper_methods_restored():
    from book_maker.loader.helper import EPUBBookLoaderHelper

    assert hasattr(EPUBBookLoaderHelper, "translate_with_backoff")
    assert hasattr(EPUBBookLoaderHelper, "deal_new")
    assert hasattr(EPUBBookLoaderHelper, "deal_old")


def test_global_epub_monkeypatch_removed(tmp_path):
    """构造 loader 前后 ebooklib 的类不被进程级覆写。"""
    from ebooklib import epub as epub_mod

    src = tmp_path / "plain.epub"
    build_epub(src, n=3)
    original_writer = epub_mod.EpubWriter._write_items
    original_check = epub_mod.EpubReader._check_deprecated
    loader = make_loader(src)
    loader.make_bilingual_book()
    assert epub_mod.EpubWriter._write_items is original_writer
    assert epub_mod.EpubReader._check_deprecated is original_check


def test_accumulated_num_gt_1_works_without_attribute_error(tmp_path):
    """类体恢复后 accumulated_num > 1 路径可正常调用 deal_old/deal_new 并写出良构 EPUB。"""
    src = tmp_path / "acc.epub"
    build_epub(src, n=4)
    loader = make_loader(src)
    loader.accumulated_num = 50
    loader.make_bilingual_book()

    out = tmp_path / "acc_bilingual.epub"
    assert out.is_file()
    assert_all_xhtml_well_formed(out)
    _, soup = read_document(out)
    assert_no_duplicate_ids(soup)


# ---------------------------------------------------------------------------
# 9) 拆分段落 + 多次 _save_temp_book：不错位、不重复计数
# ---------------------------------------------------------------------------

def test_repeated_temp_saves_with_split_paragraphs_aligned(tmp_path):
    """首段拆分 + >400 段触发两次 temp 保存（200 与 400）：第二次保存不得漏译或错位。"""
    n = 410  # 保存点在 200 与 400
    sentences = build_epub(tmp_path / "book.epub", n=n)
    para0 = f"{SEG3[0]} {SEG3[1]} {SEG3[2]}"
    segs0 = split_long_text(para0, 65)
    assert len(segs0) >= 2  # 前置确认：首段确实触发拆分

    body = f"<p>{para0}</p>" + "".join(f"<p>{s}</p>" for s in sentences[1:n])
    build_rich_epub(tmp_path / "book2.epub", body)
    loader2 = make_loader(tmp_path / "book2.epub", max_segment_chars=65)
    loader2.make_bilingual_book()

    temp = epub.read_epub(str(tmp_path / "book2_bilingual_temp.epub"))
    item = next(
        i for i in temp.get_items_of_type(ITEM_DOCUMENT) if i.file_name == "c1.xhtml"
    )
    soup = BeautifulSoup(item.content, "html.parser")
    texts = [p.get_text() for p in soup.find_all("p")]
    # 第 2 次保存点在 400 段：首段拆为 len(segs0) 对 + 399 对 + 未译尾部 10 段
    expected_tail = n - 400
    assert len(texts) == 2 * len(segs0) + 2 * 399 + expected_tail, (
        f"temp 书段落数不对: {len(texts)}"
    )
    for idx, seg in enumerate(segs0):
        assert texts[2 * idx] == seg
        assert texts[2 * idx + 1] == "ZH:" + seg
    # 拆分段之后跨 200 保存点到 400 保存点的所有段落均严格对齐
    base = 2 * len(segs0)
    for i in range(399):
        assert texts[base + 2 * i] == sentences[1 + i]
        assert texts[base + 2 * i + 1] == "ZH:" + sentences[1 + i]


def test_cross_file_anchor_link_validates_after_split(tmp_path):
    """跨章节链接 href="notes.xhtml#fn1" 在两章都拆分后依然全部有效。"""
    src = tmp_path / "multi.epub"
    book = epub.EpubBook()
    book.set_identifier("mollibrary-crossfile")
    book.set_title("CrossFile")
    book.set_language("en")
    c1 = epub.EpubHtml(title="Ch1", file_name="text/c1.xhtml", lang="en")
    c1.content = (
        '<html><body><p id="p1">First sentence sets up the context in chapter one. '
        'See <a href="../notes/notes.xhtml#fn1">detailed note one</a> for proof. '
        "Another sentence closes the opening chapter cleanly.</p></body></html>"
    )
    c2 = epub.EpubHtml(title="Notes", file_name="notes/notes.xhtml", lang="en")
    c2.content = (
        '<html><body><p id="fn1">This note explains the proof across multiple sentences. '
        "Second sentence of the note gives an extra citation for the reader. "
        'Back to <a href="../text/c1.xhtml#p1">chapter one</a>.</p></body></html>'
    )
    book.add_item(c1)
    book.add_item(c2)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", c1, c2]
    book.toc = [c1, c2]
    epub.write_epub(str(src), book, {})

    loader = make_loader(src, max_segment_chars=60)
    loader.make_bilingual_book()

    out = tmp_path / "multi_bilingual.epub"
    report = validate_epub(out, source_epub_path=src)
    assert report.ok, report.summary()
    assert loader.last_validation_report is not None and loader.last_validation_report.ok


def test_validator_catches_source_text_tampering_and_missing_footnote(tmp_path):
    """产后校验器能捕获被篡改的原文文本与丢失的脚注引用。"""
    src = tmp_path / "src.epub"
    tampered = tmp_path / "tampered.epub"
    build_rich_epub(
        src,
        '<p id="p1">Original sentence one<sup><a href="#fn1">1</a></sup>.</p>'
        '<p id="fn1">Footnote body.</p>',
    )
    build_rich_epub(
        tampered,
        '<p id="p1">Original sentence altered.</p>'
        '<p id="fn1">Footnote body.</p>',
    )
    report = validate_epub(tampered, source_epub_path=src)
    assert not report.ok
    codes = {i.code for i in report.issues}
    assert "SOURCE_TEXT_MISMATCH" in codes
    assert "MISSING_FOOTNOTE_REF" in codes


def test_svg_markup_preserved_roundtrip(tmp_path):
    """含 SVG 的章节经翻译写回后，camelCase 标签/属性不被小写化。"""
    src = tmp_path / "book.epub"
    book = epub.EpubBook()
    book.set_identifier("mollibrary-svg")
    book.set_title("SVG")
    book.set_language("en")
    raw_xhtml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<html xmlns="http://www.w3.org/1999/xhtml">'
        "<head><title>SVG</title></head>"
        "<body>"
        '<p id="p1">Text paragraph about the diagram below goes right here. '
        "More words follow to give the paragraph a proper length overall.</p>"
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">'
        '<linearGradient id="g1"><stop offset="0"/></linearGradient></svg>'
        "</body></html>"
    ).encode("utf-8")
    chapter = epub.EpubHtml(title="Chapter", file_name="c1.xhtml", lang="en")
    chapter.content = raw_xhtml
    book.add_item(chapter)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", chapter]
    book.toc = [chapter]
    # 用 _write_epub_raw 写出原样 XML，确保输入样本本身携带真实的 camelCase SVG
    _write_epub_raw(str(src), book, {})
    src_bytes, _ = read_document(src)
    assert b"viewBox" in src_bytes and b"linearGradient" in src_bytes

    loader = make_loader(src, max_segment_chars=320)
    loader.make_bilingual_book()

    content, soup = read_document(tmp_path / "book_bilingual.epub")
    assert b"viewBox" in content, "SVG viewBox 属性被小写化"
    assert b"linearGradient" in content, "SVG linearGradient 标签被小写化"
    assert_all_xhtml_well_formed(tmp_path / "book_bilingual.epub")
    report = validate_epub(tmp_path / "book_bilingual.epub", source_epub_path=src)
    assert report.ok, report.summary()


def test_li_translate_tag_wraps_legally(tmp_path):
    """translate_tags 含 li 时不得生成非法 <ul><div><li>（改为 li 内容器）。"""
    src = tmp_path / "book.epub"
    book = epub.EpubBook()
    book.set_identifier("mollibrary-li")
    book.set_title("ListBook")
    book.set_language("en")
    chapter = epub.EpubHtml(title="Chapter", file_name="c1.xhtml", lang="en")
    chapter.content = (
        '<html><body><ul>'
        '<li id="li1">The first list item says something useful here.</li>'
        '<li id="li2">The second list item adds more useful details.</li>'
        "</ul></body></html>"
    )
    book.add_item(chapter)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", chapter]
    book.toc = [chapter]
    epub.write_epub(str(src), book, {})

    loader = make_loader(src)
    loader.translate_tags = "p,li"
    loader.make_bilingual_book()

    content, soup = read_document(tmp_path / "book_bilingual.epub")
    assert_all_xhtml_well_formed(tmp_path / "book_bilingual.epub")
    # ul 的直接子元素中不得出现 div
    for ul in soup.find_all("ul"):
        for child in ul.find_all("div", recursive=False):
            raise AssertionError("ul 内出现非法 <div> 直接子元素")
    # 双语容器仍在（li 内部）
    boxes = soup.find_all("div", class_="bilingual-source")
    assert len(boxes) == 2, f"li 双语容器数量不对: {len(boxes)}"


# ---------------------------------------------------------------------------
# 复审修复回归：root-OPF 子目录文档匹配、重音拉丁/CJK 边界空白、
# <a name> 锚点保留、span 容器重跑不重复翻译
# ---------------------------------------------------------------------------

def test_root_opf_subdir_document_still_validated(tmp_path):
    """源 EPUB 为根目录 OPF + text/ch1.xhtml（写出为 EPUB/text/ch1.xhtml）时，
    不得误报 MISSING_DOCUMENT，且该章守恒校验照常执行。"""
    src = tmp_path / "rootopf.epub"
    book = epub.EpubBook()
    book.set_identifier("rootopf")
    book.set_title("RootOPF")
    book.set_language("en")
    c1 = epub.EpubHtml(title="Ch1", file_name="text/ch1.xhtml", lang="en")
    c1.content = (
        '<html><body><p id="p1">The first sentence sets the scene here. '
        'A footnote<sup><a href="#fn1">1</a></sup> appears mid paragraph. '
        "The second sentence closes the chapter with care.</p>"
        '<p id="fn1">Footnote body text lives here.</p></body></html>'
    ).encode("utf-8")
    book.add_item(c1)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", c1]
    book.toc = [c1]
    _write_epub_raw(str(src), book, {})

    loader = make_loader(src, max_segment_chars=60)
    loader.make_bilingual_book()

    report = validate_epub(tmp_path / "rootopf_bilingual.epub", source_epub_path=src)
    codes = {i.code for i in report.issues}
    assert "MISSING_DOCUMENT" not in codes, report.summary()
    assert report.ok, report.summary()


def test_accented_latin_and_cjk_split_boundary_not_flagged(tmp_path):
    """英文终结标点与重音拉丁大写字母 / 中文之间的合法拆分边界不得误报
    SOURCE_TEXT_WHITESPACE_MISMATCH。"""
    cases = [
        "The intro ends with detail! Émile walked through the garden quietly afterwards.",
        "The intro ends with a bang! 紧接着是一句中文并且还要足够长才可以触发切分操作。",
    ]
    for idx, text in enumerate(cases):
        src = tmp_path / f"acc{idx}.epub"
        build_rich_epub(src, f'<p id="p1">{text}</p>')
        loader = make_loader(src, max_segment_chars=30)
        loader.make_bilingual_book()
        report = validate_epub(
            tmp_path / f"acc{idx}_bilingual.epub", source_epub_path=src
        )
        codes = {i.code for i in report.issues}
        assert "SOURCE_TEXT_WHITESPACE_MISMATCH" not in codes, report.summary()
        assert report.ok, report.summary()


def test_chunks_spacing_compatible_rejects_real_damage():
    """边界允许丢格，但块内空格注入/丢失仍然要拦截。"""
    from book_maker.epub_validator import _chunks_spacing_compatible

    # 允许：新拆分边界处丢掉原有空格（Émile / CJK 场景）
    assert _chunks_spacing_compatible(
        ["The intro ends with detail! Émile walked on."],
        ["The intro ends with detail!", "Émile walked on."],
    )
    assert _chunks_spacing_compatible(
        ["前半句结束!后半句继续还有一段内容。"],
        ["前半句结束!", "后半句继续还有一段内容。"],
    )
    # 拦截：拆分段内部注入了原文没有的空格
    assert not _chunks_spacing_compatible(
        ["中文句子内部原本没有空格且内容足够长。"],
        ["中文句子内部原 本没有空格且内容足够长。"],
    )
    # 拦截：块内空格被删除
    assert not _chunks_spacing_compatible(
        ["Words inside a chunk must keep their spaces intact."],
        ["Words inside a chunk mustkeep their spaces intact."],
    )
    # 拦截：输出块超出源块集合
    assert not _chunks_spacing_compatible(
        ["Only one source chunk exists here."],
        ["Only one source chunk exists here.", "extra"],
    )


def test_single_translate_preserves_a_name_anchors(tmp_path):
    """single_translate 拆分后，后代 <a name> 锚点以原标签名保留，跨章链接不断。"""
    src = tmp_path / "names.epub"
    book = epub.EpubBook()
    book.set_identifier("names")
    book.set_title("Names")
    book.set_language("en")
    ca = epub.EpubHtml(title="C1", file_name="c1.xhtml", lang="en")
    ca.content = (
        "<html><body><p>First sentence of the section marker paragraph. "
        '<a name="sec1"></a>Second sentence keeps going for a while here.</p></body></html>'
    )
    cb = epub.EpubHtml(title="C2", file_name="c2.xhtml", lang="en")
    cb.content = (
        "<html><body><p>Referencing paragraph mentions the section. "
        '<a href="c1.xhtml#sec1">see section</a> and continues afterwards.</p></body></html>'
    )
    book.add_item(ca)
    book.add_item(cb)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", ca, cb]
    book.toc = [ca, cb]
    epub.write_epub(str(src), book, {})

    loader = make_loader(src, max_segment_chars=40, single_translate=True)
    loader.make_bilingual_book()

    _, soup = read_document(tmp_path / "names_bilingual.epub")
    named = soup.find_all("a", attrs={"name": "sec1"})
    assert len(named) == 1, f"<a name=sec1> 保留数量不对: {len(named)}"
    report = validate_epub(
        tmp_path / "names_bilingual.epub",
        source_epub_path=src,
        single_translate=True,
    )
    codes = {i.code for i in report.issues}
    assert "MISSING_ANCHOR_TARGET" not in codes, report.summary()
    assert report.ok, report.summary()


def test_rerun_on_span_container_output_is_noop(tmp_path):
    """外部 <span class='bilingual-...'> 容器输出重跑：不重复翻译、不重复包裹。"""
    src = tmp_path / "span.epub"
    build_rich_epub(
        src,
        "<p>Outer paragraph text one way here.</p>"
        "<span>Inline span text another way there.</span>",
    )
    loader = make_loader(src)
    loader.translate_tags = "p,span"
    loader.make_bilingual_book()
    first_calls = loader.translate_model.calls
    assert first_calls == 2  # 前置确认：p 与 span 各翻译一次

    rerun = make_loader(tmp_path / "span_bilingual.epub")
    rerun.translate_tags = "p,span"
    rerun.make_bilingual_book()
    assert rerun.translate_model.calls == 0, "span 容器输出被重复翻译"
