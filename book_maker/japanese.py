"""Offline Japanese study editions. Only text in reading-order documents changes."""

from __future__ import annotations

import hashlib
import html
import os
import re
import shutil
from copy import copy
from pathlib import Path
from threading import local
from zipfile import ZipFile

from lxml import etree

from book_maker.glossary import normalize_reading
from book_maker.japanese_layout import reflow
from book_maker.epub_merge import _spine, _xml


_thread = local()
_HAN = re.compile(r"[々〇㐀-鿿豈-﫿𠀀-𯿿]")
_KATA = re.compile(r"[ァ-ヺー]+")
# Common compounds are sometimes split into unrelated UniDic entries.
_COMPOUNDS = {
    "シートベルト": "seat belt", "ドイツ": "Deutschland",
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

# Extra CSS injected during Kindle/PDF conversion when an EPUB carries
# Mollibrary ruby annotations, keeping furigana readable even when source CSS
# sets tight line-heights (e.g. Calibre-converted Japanese novels).
RUBY_EXPORT_CSS = """\
ruby { ruby-position: over; }
rt { font-size: 0.55em; line-height: 1; }
ruby.mollibrary-kana rt { color: #334155; }
ruby.mollibrary-loan rt { color: #4338ca; }
.bilingual-source, .bilingual-source > p { line-height: 1.9 !important; }
"""


def study_suffix(short_pairs: bool) -> str:
    return "ja-short" if short_pairs else "ja-reading"


def has_mollibrary_ruby(path: Path) -> bool:
    """Return True when an EPUB contains Mollibrary-generated ruby markup."""
    if path.suffix.lower() != ".epub" or not path.is_file():
        return False
    try:
        with ZipFile(path) as book:
            for name in _spine(book):
                data = book.read(name)
                if b"mollibrary-kana" in data or b"mollibrary-loan" in data:
                    return True
    except Exception:
        return False
    return False


def _tagger():
    directory = os.environ.get("MOLLIBRARY_UNIDIC_DIR", "").strip()
    if getattr(_thread, "directory", None) != directory:
        import fugashi
        import unidic_lite
        path = Path(directory or unidic_lite.DICDIR)
        if '"' in str(path) or not (path / "sys.dic").is_file():
            raise ValueError("Invalid UniDic directory")
        _thread.tagger = fugashi.Tagger(f'-r "{os.devnull}" -d "{path}"')
        _thread.directory = directory
    return _thread.tagger


def _hiragana(text: str) -> str:
    return "".join(chr(ord(c) - 96) if "ァ" <= c <= "ヶ" else c for c in text)


def _readings(surface: str, reading: str):
    """Leave okurigana on the baseline, e.g. 食べる → 食(た)べる."""
    parts = re.findall(r"[々〇㐀-鿿豈-﫿𠀀-𯿿]+|[^々〇㐀-鿿豈-﫿𠀀-𯿿]+", surface)
    pattern = "".join("(.+?)" if _HAN.search(s) else re.escape(_hiragana(s)) for s in parts)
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


def _origin(feature):
    if getattr(feature, "goshu", "") not in {"外", "固"}:
        return ""
    value = (getattr(feature, "lemma", "") or "").partition("-")[2]
    return value if re.fullmatch(r"[A-Za-zÀ-ÖØ-öø-ÿ][A-Za-zÀ-ÖØ-öø-ÿ .’'&-]*", value) else ""


def _loan_candidates(surface):
    """Only consider whole-word dictionary entries with an actual foreign spelling."""
    options = []
    for nodes in _tagger().nbestToNodeList(surface, 8):
        if len(nodes) == 1 and nodes[0].surface == surface:
            origin = _origin(nodes[0].feature)
            if origin and origin not in options:
                options.append(origin)
    return options


# Restrict contextual review to ambiguous readings that change the meaning.
# N-best also returns many archaic, dialectal and voiced variants.
_READINGS = {
    "一行": ("いっこう", "いちぎょう"), "人気": ("にんき", "ひとけ"),
    "市場": ("しじょう", "いちば"), "明日": ("あした", "あす", "みょうにち"),
    "最中": ("さいちゅう", "もなか"), "今日": ("きょう", "こんにち"),
    "上手": ("じょうず", "かみて", "うわて"), "下手": ("へた", "しもて"),
    "十分": ("じゅうぶん", "じゅっぷん"), "一日": ("いちにち", "ついたち"),
    "生物": ("せいぶつ", "なまもの"), "大人": ("おとな", "だいにん"),
    "風": ("かぜ", "ふう"), "方": ("ほう", "かた"),
}
_FIXED = {
    "井戸": "いど", "野井戸": "のいど", "一人前": "いちにんまえ",
    "二十歳": "はたち", "二十日": "はつか", "一人": "ひとり", "二人": "ふたり",
    "一分": "いっぷん", "一歩": "いっぽ", "一度": "いちど", "一部": "いちぶ",
    "何度": "なんど", "何日": "なんにち", "二羽": "にわ", "三歩": "さんぽ",
    "雑木林": "ぞうきばやし", "一面": "いちめん", "世界中": "せかいじゅう",
    "一章": "いっしょう", "一対": "いっつい", "闇夜": "やみよ", "盲滅法": "めくらめっぽう",
}
_MONTHS = ("いち", "に", "さん", "し", "ご", "ろく", "しち", "はち", "く", "じゅう", "じゅういち", "じゅうに")
_FIXED.update({n + "月": r + "がつ" for n, r in zip("一 二 三 四 五 六 七 八 九 十 十一 十二".split(), _MONTHS)})


_DIGITS = "〇一二三四五六七八九"
_DIGIT_READINGS = ("", "いち", "に", "さん", "よん", "ご", "ろく", "なな", "はち", "きゅう")
_YEAR = re.compile(r"[一二][〇零一二三四五六七八九]{3}年")


def _year_reading(year):
    digits = [_DIGITS.index(c) for c in year[:-1].replace("零", "〇")]
    result = "せん" if digits[0] == 1 else "にせん"
    for digit, unit, special in (
        (digits[1], "ひゃく", {3: "さんびゃく", 6: "ろっぴゃく", 8: "はっぴゃく"}),
        (digits[2], "じゅう", {}),
    ):
        if digit:
            result += special.get(digit, ("" if digit == 1 else _DIGIT_READINGS[digit]) + unit)
    return result + ("よ" if digits[3] == 4 else _DIGIT_READINGS[digits[3]]) + "ねん"


def _standard_reading(text, start, end, word, previous):
    f, surface = word.feature, word.surface
    reading = _hiragana(f.kana)
    # Use the standard adjective reading only for uninflected forms.
    base = getattr(f, "kanaBase", None)
    if (f.pos1 == "形容詞" and surface == f.orthBase and base
            and _KATA.fullmatch(base) and reading.endswith("ちい") and base.endswith("ツイ")):
        return _hiragana(base)
    if surface == "日本" and text.startswith(("語", "人"), end):
        return "にほん"
    if surface == "人" and previous and previous.feature.pos3 == "地名":
        return "じん"
    if surface == "何" and text.startswith(("も", "か", "を", "が", "に", "は"), end):
        return "なに"
    if surface == "私" and f.pos1 == "代名詞":
        return "わたし"
    if surface == "気味" and previous and previous.feature.pos1 == "動詞":
        return "ぎみ"
    if surface == "力" and text.startswith("を", end) and (not previous or previous.feature.pos1 != "名詞"):
        return "ちから"
    if surface == "放っ" and text.startswith(("てお", "て置"), end):
        return "ほうっ"
    if f.lemma == "言う" and reading.startswith("ゆ"):
        return "い" + reading[1:]
    if f.lemma == "深い" and reading.startswith("ぶ") and (not previous or previous.feature.pos1 != "名詞"):
        return "ふ" + reading[1:]
    return reading


class ReadingGuide:
    """One book. Decisions are indexed by context, never by a bare ambiguous word."""
    def __init__(self, terms=(), *, decisions=None, collect=False):
        self.decisions = dict(decisions or {})
        self.collect = collect
        self.questions = {}
        self.loans = {}
        self.matches = {}
        self.custom = set()
        rules = {**_COMPOUNDS, **_FIXED}
        for term in terms:
            key = term.get("src", "")
            value = normalize_reading(term.get("reading"))
            if key and value:
                rules[key] = value
                self.custom.add(key)
        for key in sorted(rules, key=len, reverse=True):
            self.matches.setdefault(key[0], []).append((key, rules[key]))

    def choose(self, text, start, surface, options, fallback):
        if not self.collect and not self.decisions:
            return fallback
        context = text[max(0, start - 24):start] + "【" + surface + "】" + text[start + len(surface):start + len(surface) + 24]
        key = hashlib.sha256(repr((context, tuple(options))).encode()).hexdigest()[:24]
        choice = self.decisions.get(key)
        if type(choice) is int and 0 <= choice < len(options):
            return options[choice]
        if self.collect:
            self.questions[key] = (context, options)
        return fallback

    def tokens(self, text, kana, loans):
        if not text or not ((_HAN.search(text) and kana) or (loans and _KATA.search(text))):
            yield text, "", ""
            return
        words = []
        offset = 0
        for word in _tagger()(text):
            start = text.find(word.surface, offset)
            if start < 0:
                raise ValueError("Japanese token alignment failed")
            offset = start + len(word.surface)
            words.append((start, offset, word))
        ends = {end for _, end, _ in words}
        cursor = 0
        for index, (start, end, word) in enumerate(words):
            if start < cursor:
                continue
            if start > cursor:
                yield text[cursor:start], "", ""
            cursor = end
            surface = word.surface
            f = word.feature
            previous = words[index-1][2] if index and words[index-1][1] == start else None
            year = _YEAR.match(text, start) if kana else None
            if year and year.end() in ends and not any(text.startswith(k, start) for k in self.custom):
                cursor = year.end()
                yield year.group(), _year_reading(year.group()), "kana"
                continue
            # A rule must consume complete tokens, including the last token.
            for key, value in self.matches.get(surface[0], ()):
                boundary = start + len(key)
                if boundary not in ends or not text.startswith(key, start):
                    continue
                if (key in _FIXED and key not in self.custom and previous and
                        previous.feature.pos2 == "数詞" and key[0] in _DIGITS):
                    continue
                kind = "kana" if re.match("[ぁ-ゖ]", value) else "loan"
                if (kind == "kana" and kana) or (kind == "loan" and loans):
                    cursor = boundary
                    yield key, value, kind
                    break
            else:
                reading = getattr(f, "kana", None)
                if kana and _HAN.search(surface) and reading and _KATA.fullmatch(reading):
                    reading = _standard_reading(text, start, end, word, previous)
                    if surface == "風" and text[max(0, start-3):start].endswith(("んな", "いう", "言う")):
                        reading = "ふう"
                    elif surface in _READINGS and f.pos1 != "接尾辞":
                        reading = self.choose(text, start, surface, _READINGS[surface], reading)
                    yield from _readings(surface, reading)
                elif loans and _KATA.fullmatch(surface):
                    origin = _origin(f)
                    if surface == "パン" and origin == "pao":
                        origin = "pão"
                    elif origin and f.goshu == "固" and len(surface) <= 2:
                        # Short names can be sound effects. Abstain when uncertain.
                        before = text[max(0, start - 10):start]
                        sound = re.search(r"([ぁ-ゖァ-ヶー])\1{2,}[、，,！!…]$", before)
                        if sound and text.startswith(("、", "！", "。", "…", "!", ","), end):
                            origin = ""
                        else:
                            origin = self.choose(text, start, surface, ("", origin), "")
                    elif origin and f.goshu == "外":
                        if surface not in self.loans:
                            self.loans[surface] = _loan_candidates(surface)
                        options = list(dict.fromkeys([origin, *self.loans[surface]]))
                        if len(options) > 1:
                            origin = self.choose(text, start, surface, options, "")
                    yield surface, origin, "loan" if origin else ""
                else:
                    yield surface, "", ""
        if cursor < len(text):
            yield text[cursor:], "", ""


def annotate(text: str, kana=True, loans=True, *, guide=None):
    parts = list((guide or ReadingGuide()).tokens(text, kana, loans))
    if "".join(token[0] for token in parts) != text:
        raise ValueError("Japanese annotation changed source text")
    yield from parts


def suggest_readings(terms, sample):
    """Suggest only single proper nouns with a consistent reading in the sample."""
    candidates = {t["src"]: set() for t in terms}
    if not candidates or not re.search("[ぁ-ゖァ-ヶ]", sample):
        return
    for word in _tagger()(sample):
        f, key = word.feature, word.surface
        if key not in candidates or f.pos2 != "固有名詞":
            continue
        if _HAN.search(key) and f.kana:
            candidates[key].add(normalize_reading(f.kana))
        elif _KATA.fullmatch(key) and len(key) > 2:
            candidates[key].add(_COMPOUNDS.get(key) or _origin(f))
    for term in terms:
        values = candidates[term["src"]]
        if len(values) == 1 and "" not in values:
            term.setdefault("reading", next(iter(values)))


def _tag(node):
    return etree.QName(node).localname if isinstance(node.tag, str) else ""


def _insert(parent, after, text, kana, loans, guide):
    if not text:
        return
    parts = list(annotate(text, kana, loans, guide=guide))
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


def _mark(node, kana, loans, side, enabled, guide):
    if not _tag(node) or _tag(node) in _SKIP:
        return
    language = node.get("{http://www.w3.org/XML/1998/namespace}lang") or node.get("lang", "")
    if side == "source" and language.lower().split("-")[0] in {"zh", "zho", "ko", "kor"}:
        enabled = False
    classes = node.get("class", "").split()
    if "bilingual-source" in classes or "bilingual-translation" in classes:
        enabled = "bilingual-" + side in classes
    children = list(node)
    if enabled:
        _insert(node, None, node.text, kana, loans, guide)
    for child in children:
        _mark(child, kana, loans, side, enabled, guide)
        if enabled:
            _insert(node, child, child.tail, kana, loans, guide)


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


def _chapter(book, name, kana, loans, side, guide, short_pairs):
    tree = _xml(book, name)
    body = tree.find(".//{*}body")
    if body is None:
        raise ValueError("缺少章节正文 / Missing chapter body")
    _mark(body, kana, loans, side, side == "source", guide)
    return tree, body, reflow(body) if short_pairs else 0


def preview(path: Path, chapter: int, side: str, *, guide=None, short_pairs=False) -> dict:
    guide = guide or ReadingGuide()
    with ZipFile(path) as book:
        names = _spine(book)
        if not names or chapter >= len(names):
            raise ValueError("没有可用章节 / No readable chapters")
        for index in ([chapter] if chapter >= 0 else range(len(names))):
            _, body, added = _chapter(book, names[index], True, True, side, guide, short_pairs)
            tokens = []
            for token in _preview(body):
                if token[0] == "\n" and (not tokens or tokens[-1][0].endswith("\n")):
                    continue
                tokens.append(token)
            if tokens and tokens[-1][0] == "\n":
                tokens.pop()
            if any(base.strip() for base, _, _ in tokens):
                break
        return {"chapters": names, "chapter": index, "tokens": tokens, "added_pairs": added}


def export(path: Path, target: Path, kana: bool, loans: bool, side: str, *, guide=None, short_pairs=False) -> None:
    guide = guide or ReadingGuide()
    with ZipFile(path) as book, ZipFile(target, "w") as output:
        names = set(_spine(book))
        if not names:
            raise ValueError("没有可用章节 / No readable chapters")
        for member in book.infolist():
            if member.filename in names:
                tree, body, added = _chapter(book, member.filename, kana, loans, side, guide, short_pairs)
                if added or body.xpath('.//*[@class="mollibrary-kana" or @class="mollibrary-loan"]'):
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
