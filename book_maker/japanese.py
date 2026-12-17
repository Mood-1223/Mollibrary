"""Offline Japanese study editions. Only text in reading-order documents changes."""

from __future__ import annotations

import html
import os
import re
import shutil
from copy import copy
from pathlib import Path
from threading import local
from zipfile import ZipFile

from lxml import etree

from book_maker.epub_merge import _spine, _xml


_thread = local()
_HAN = re.compile(r"[々〇㐀-鿿豈-﫿𠀀-𯿿]")
_KATA = re.compile(r"[ァ-ヺー]+")
# Common compounds are sometimes split into unrelated UniDic entries.
_COMPOUNDS = {
    "コーヒー": "koffie",
    "スマートフォン": "smartphone", "スマートホン": "smartphone", "スマホ": "smartphone",
    "アイスクリーム": "ice cream", "オンライン": "online", "ホームページ": "home page",
    "コンビニ": "convenience store", "メールアドレス": "mail address",
    "エアコン": "air conditioner", "ノートパソコン": "notebook computer",
    "ソフトウェア": "software", "インターネット": "internet",
    "パソコン": "personal computer", "テレビ": "television",
}
_SKIP = {"ruby", "rt", "rp", "script", "style", "pre", "code", "math", "svg", "textarea", "nav"}
_BLOCKS = {"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "br", "section", "tr"}


def _tagger():
    if not hasattr(_thread, "tagger"):
        import fugashi
        import unidic_lite
        _thread.tagger = fugashi.Tagger(f'-r "{os.devnull}" -d "{unidic_lite.DICDIR}"')
    return _thread.tagger


def _katakana(text: str) -> str:
    return "".join(chr(ord(c) + 96) if "ぁ" <= c <= "ゖ" else c for c in text)


def _readings(surface: str, reading: str):
    """Keep okurigana in the base text, e.g. 食べる → 食(タ)べる."""
    parts = re.findall(r"[々〇㐀-鿿豈-﫿𠀀-𯿿]+|[^々〇㐀-鿿豈-﫿𠀀-𯿿]+", surface)
    pattern = "".join("(.+?)" if _HAN.search(s) else re.escape(_katakana(s)) for s in parts)
    match = re.fullmatch(pattern, reading)
    if not match:
        yield surface, "", ""
        return
    kana = iter(match.groups())
    for part in parts:
        if _HAN.search(part):
            yield part, next(kana), "kana"
        else:
            yield part, "", ""


def annotate(text: str, kana=True, loans=True):
    """Yield (unchanged base, ruby text, kind). Never reconstruct whitespace from tokens."""
    if not text or not ((_HAN.search(text) and kana) or (loans and _KATA.search(text))):
        yield text, "", ""
        return
    cursor = scanned = 0
    for word in _tagger()(text):
        surface = word.surface
        start = text.find(surface, scanned)
        if start < 0:
            continue
        scanned = start + len(surface)
        if start < cursor:  # A previous compound consumed this token.
            continue
        if start > cursor:
            yield text[cursor:start], "", ""
        cursor = scanned
        f = word.feature
        reading = getattr(f, "kana", None)
        if kana and _HAN.search(surface) and reading and _KATA.fullmatch(reading):
            if surface == "日本" and text.startswith("語", cursor):
                reading = "ニホン"
            yield from _readings(surface, reading)
        elif loans and _KATA.fullmatch(surface):
            compound = next((s for s in _COMPOUNDS if s.startswith(surface) and text.startswith(s, start)), None)
            if compound:
                cursor = start + len(compound)
                yield compound, _COMPOUNDS[compound], "loan"
                continue
            lemma = getattr(f, "lemma", "") or ""
            origin = lemma.partition("-")[2] if getattr(f, "goshu", "") == "外" else ""
            if surface == "パン" and origin == "pao":
                origin = "pão"
            if not re.fullmatch(r"[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ .’'&-]*", origin):
                origin = ""
            yield surface, origin, "loan" if origin else ""
        else:
            yield surface, "", ""
    if cursor < len(text):
        yield text[cursor:], "", ""


def _tag(node):
    return etree.QName(node).localname if isinstance(node.tag, str) else ""


def _insert(parent, after, text, kana, loans):
    if not text:
        return
    parts = list(annotate(text, kana, loans))
    if not any(label for _, label, _ in parts):
        return
    namespace = etree.QName(parent).namespace
    prefix = f"{{{namespace}}}" if namespace else ""
    if after is None:
        parent.text = ""
    else:
        after.tail = ""
    for base, label, kind in parts:
        if label:
            ruby = etree.Element(prefix + "ruby", {"class": "mollibrary-" + kind})
            ruby.text = base
            etree.SubElement(ruby, prefix + "rt").text = label
            if after is not None:
                after.addnext(ruby)
            else:
                parent.insert(0, ruby)
            after = ruby
        elif after is None:
            parent.text += base
        elif base:
            after.tail = (after.tail or "") + base


def _mark(node, kana, loans, side, enabled):
    if not _tag(node) or _tag(node) in _SKIP:
        return
    classes = node.get("class", "").split()
    if "bilingual-source" in classes or "bilingual-translation" in classes:
        enabled = "bilingual-" + side in classes
    children = list(node)
    if enabled:
        _insert(node, None, node.text, kana, loans)
    for child in children:
        _mark(child, kana, loans, side, enabled)
        if enabled:
            _insert(node, child, child.tail, kana, loans)


def _preview(node):
    """Return data for Vue text interpolation, never uploaded HTML."""
    tag = _tag(node)
    if not tag or tag in {"script", "style", "svg", "math", "rt", "rp", "nav"}:
        return
    if tag == "ruby":
        kind = {"mollibrary-kana": "kana", "mollibrary-loan": "loan"}.get(node.get("class"), "existing")
        base = node.text or ""
        for child in node:
            if _tag(child) == "rt" and base:
                yield base, "".join(child.itertext()), kind
                base = ""
            elif _tag(child) not in {"rt", "rp", "rtc"}:
                base += "".join(child.itertext())
            base += child.tail or ""
        if base:
            yield base, "", ""
        return
    if node.text and (node.text.strip() or "\n" not in node.text):
        yield node.text, "", ""
    for child in node:
        yield from _preview(child)
        if child.tail and (child.tail.strip() or "\n" not in child.tail):
            yield child.tail, "", ""
    if tag in _BLOCKS:
        yield "\n", "", ""


def _chapter(book, name, kana, loans, side):
    tree = _xml(book, name)
    body = tree.find(".//{*}body")
    if body is None:
        raise ValueError("缺少章节正文 / Missing chapter body")
    _mark(body, kana, loans, side, side == "source")
    return tree, body


def preview(path: Path, chapter: int, side: str) -> dict:
    with ZipFile(path) as book:
        names = _spine(book)
        if not names or chapter >= len(names):
            raise ValueError("没有可用章节 / No readable chapters")
        for index in ([chapter] if chapter >= 0 else range(len(names))):
            _, body = _chapter(book, names[index], True, True, side)
            tokens = []
            for token in _preview(body):
                if token[0] == "\n" and (not tokens or tokens[-1][0].endswith("\n")):
                    continue
                tokens.append(token)
            if tokens and tokens[-1][0] == "\n":
                tokens.pop()
            if any(base.strip() for base, _, _ in tokens):
                break
        return {"chapters": names, "chapter": index, "tokens": tokens}


def export(path: Path, target: Path, kana: bool, loans: bool, side: str) -> None:
    with ZipFile(path) as book, ZipFile(target, "w") as output:
        names = set(_spine(book))
        if not names:
            raise ValueError("没有可用章节 / No readable chapters")
        for member in book.infolist():
            if member.filename in names:
                tree, body = _chapter(book, member.filename, kana, loans, side)
                if body.xpath('.//*[@class="mollibrary-kana" or @class="mollibrary-loan"]'):
                    data = etree.tostring(tree, encoding="utf-8", xml_declaration=True)
                    output.writestr(copy(member), data)
                    continue
            with book.open(member) as src, output.open(copy(member), "w") as dest:
                shutil.copyfileobj(src, dest)


def text_epub(source: Path, path: Path) -> None:
    from ebooklib import epub
    raw = source.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp932")
    book = epub.EpubBook()
    book.set_title(source.stem)
    book.set_language("ja")
    pages = []
    lines = text.splitlines()
    for i in range(0, len(lines), 100):
        page = epub.EpubHtml(title=str(i // 100 + 1), file_name=f"part-{i}.xhtml", lang="ja")
        page.content = "<html><body>" + "".join(f"<p>{html.escape(line)}</p>" for line in lines[i:i+100]) + "</body></html>"
        pages.append(page)
        book.add_item(page)
    book.toc = pages
    book.spine = pages
    book.add_item(epub.EpubNav())
    book.add_item(epub.EpubNcx())
    epub.write_epub(str(path), book, {})
