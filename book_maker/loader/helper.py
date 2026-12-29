import re
import backoff
import logging
from copy import copy

from bs4 import (
    CData,
    Comment,
    Declaration,
    Doctype,
    NavigableString,
    ProcessingInstruction,
    Tag,
)

from book_maker.simplified_chinese import is_simplified_chinese_target, to_simplified
from book_maker.text_segmenter import join_segments

logging.basicConfig(level=logging.WARNING)
logger = logging.getLogger(__name__)

BILINGUAL_SOURCE_CLASS = "bilingual-source"
BILINGUAL_TRANSLATION_CLASS = "bilingual-translation"
BILINGUAL_CSS_FILE_NAME = "style/bilingual.css"

BILINGUAL_CSS = """\
.bilingual-source {
  display: block;
  line-height: 1.6;
  margin: 0.8em 0 0.15em;
}
.bilingual-translation {
  display: block;
  color: #444;
  font-size: 0.95em;
  font-style: normal;
  line-height: 1.7;
  margin: 0 0 1em;
}
.bilingual-source > p,
.bilingual-translation > p {
  margin: 0;
  padding: 0;
  text-indent: 0;
}
.bilingual-source sup,
.bilingual-source sub,
.bilingual-translation sup,
.bilingual-translation sub {
  line-height: 0;
}
.bilingual-source ruby {
  ruby-position: over;
}
.bilingual-source rt {
  font-size: 0.55em;
  line-height: 1;
}
"""


# 不参与纯文本长度计算的字符串类型（注释等），切开时直接丢弃（不可见内容）
_NON_TEXT_STRING_TYPES = (Comment, CData, ProcessingInstruction, Doctype, Declaration)
_ID_ATTR_NAMES = frozenset({"id", "xml:id"})
_DROPCAP_CLASS_RE = re.compile(
    r"(?:^|[-_])(drop[-_]?cap|dropcap|drop|first[-_]?letter|firstletter|lettrine|initial[-_]?cap|initialcap)(?:$|[-_])",
    re.IGNORECASE,
)
# 父元素内容模型禁止直接放 <div> 子节点时，改在当前元素内部包裹双语容器
_RESTRICTED_DIV_PARENTS = frozenset(
    {"ul", "ol", "menu", "tr", "table", "thead", "tbody", "tfoot", "dl"}
)
# 自身或父元素仅允许短语（行内）内容时，使用 <span> 而非 <div> 作为双语容器
_INLINE_ONLY_TAGS = frozenset(
    {
        "dt",
        "span",
        "a",
        "em",
        "strong",
        "i",
        "b",
        "u",
        "s",
        "small",
        "sub",
        "sup",
        "label",
        "abbr",
        "cite",
        "code",
        "q",
        "p",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
    }
)


def _strip_dropcap_classes(value):
    """Remove drop-cap class tokens from a list or whitespace-separated string."""
    if isinstance(value, list):
        return [tok for tok in value if not _DROPCAP_CLASS_RE.search(str(tok))]
    tokens = [tok for tok in str(value).split() if not _DROPCAP_CLASS_RE.search(tok)]
    return " ".join(tokens)


def _clone_tag(tag, *, keep_id=True, strip_dropcap_class=False):
    """Return an empty shallow clone of ``tag`` with isolated attribute copies.

    * When ``keep_id`` is False, strips ``id`` and ``xml:id`` (and ``name`` on
      ``<a>``) so cloned paragraphs and straddling inline tags never emit
      duplicate HTML/XHTML identifiers.
    * Deep-copies list-valued attributes (such as ``class`` under html.parser)
      so mutating one clone cannot silently pollute another.
    * When ``strip_dropcap_class`` is True, removes drop-cap class tokens so
      paragraph-level ``::first-letter`` drop-caps do not repeat on subsequent
      split fragments or translation paragraphs.
    """
    clone = copy(tag)
    clone.clear()
    tag_name = (tag.name or "").lower()
    new_attrs = {}
    for k, v in tag.attrs.items():
        k_lower = str(k).lower()
        if not keep_id and (
            k_lower in _ID_ATTR_NAMES or (k_lower == "name" and tag_name == "a")
        ):
            continue
        if isinstance(v, list):
            v = list(v)
        if strip_dropcap_class and k_lower == "class":
            v = _strip_dropcap_classes(v)
            if not v:
                continue
        new_attrs[k] = v
    clone.attrs = new_attrs
    return clone


def _deepcopy_tag(tag):
    """Clone a Tag subtree with independent copies of all list-valued attributes."""
    clone = copy(tag)
    for el in (clone, *clone.find_all(True)):
        el.attrs = {
            k: list(v) if isinstance(v, list) else v for k, v in el.attrs.items()
        }
    return clone


def _is_noteref_tag(tag):
    """Return True if ``tag`` is an EPUB 3 / DPUB-ARIA footnote reference."""
    if not isinstance(tag, Tag):
        return False
    for k, v in tag.attrs.items():
        k_lower = str(k).lower()
        tokens = v if isinstance(v, list) else str(v).split()
        tokens_lower = {str(t).lower() for t in tokens}
        if k_lower == "epub:type" and "noteref" in tokens_lower:
            return True
        if k_lower == "role" and "doc-noteref" in tokens_lower:
            return True
    return False


def _collect_tag_ids(tag):
    """Collect (attr_key, id_value) anchor pairs on ``tag`` itself (excluding empty).

    Covers ``id``/``xml:id`` on any tag plus legacy ``<a name>`` anchors, so
    single_translate placeholder preservation keeps every link target alive.
    """
    found = []
    tag_name = (tag.name or "").lower()
    for k, v in tag.attrs.items():
        k_lower = str(k).lower()
        if v and (
            k_lower in _ID_ATTR_NAMES or (k_lower == "name" and tag_name == "a")
        ):
            found.append((k, str(v)))
    return found


def _preserve_descendant_anchors(src_tag, target_tag):
    """Preserve zero-width anchor placeholders for descendant IDs in single_translate.

    When ``single_translate=True`` discards ``src_tag``, internal links
    (``href="#..."``) targeting an inline anchor inside ``src_tag`` would
    otherwise break. Inserting empty placeholder tags keeps every target
    resolvable without altering ``target_tag.get_text()``.

    ``id``/``xml:id`` anchors become empty ``<span id="...">`` placeholders;
    legacy ``<a name>`` anchors keep their original ``<a name="...">`` tag so
    name-based link resolution keeps working.
    """
    existing_ids = {val for _, val in _collect_tag_ids(target_tag)}
    anchors = []
    for desc in src_tag.find_all(True):
        desc_ids = []
        for k, val in _collect_tag_ids(desc):
            if val not in existing_ids:
                existing_ids.add(val)
                desc_ids.append((k, val))
        if desc_ids:
            anchor = _clone_tag(src_tag, keep_id=False, strip_dropcap_class=True)
            # Keep <a> as <a> so legacy name anchors stay resolvable; any other
            # element becomes a neutral inline <span> placeholder.
            anchor.name = "a" if (desc.name or "").lower() == "a" else "span"
            anchor.attrs = {k: val for k, val in desc_ids}
            anchors.append(anchor)
    for anchor in reversed(anchors):
        target_tag.insert(0, anchor)


def _needs_inner_bilingual_wrap(p):
    """Return True if wrapping ``p`` externally in a <div> would violate parent HTML model."""
    parent = getattr(p, "parent", None)
    parent_name = (getattr(parent, "name", None) or "").lower()
    return parent_name in _RESTRICTED_DIV_PARENTS


def _wrapper_tag_name(p, *, inside=False):
    """Choose a valid wrapper tag ('div' or 'span') for bilingual containers."""
    if inside:
        return "span" if (p.name or "").lower() in _INLINE_ONLY_TAGS else "div"
    parent = getattr(p, "parent", None)
    parent_name = (getattr(parent, "name", None) or "").lower()
    if parent_name in _INLINE_ONLY_TAGS or (p.name or "").lower() == "span":
        return "span"
    return "div"


def _assign_zero_width_segment(s, anc, spans, tag_first_seg, tag_last_seg):
    """Assign a zero-width self-contained tag at offset ``s`` to a unique segment.

    Partitions the full offset axis [0, total] so no zero-width tag (<a id>,
    pagebreak, <br/>, <img/>) in leading, inter-segment, or trailing whitespace
    is ever silently dropped or duplicated.
    """
    n = len(spans)
    if s < spans[0][0]:
        return 0
    if s >= spans[-1][1]:
        return n - 1

    innermost_id = id(anc[-1]) if anc else None
    for k, (a, b) in enumerate(spans):
        if a <= s < b:
            # If the zero-width tag sits right at segment k's start boundary (s == a)
            # inside an inline tag whose visible text ended in an earlier segment,
            # keep it with that inline tag instead of reopening an empty inline wrapper.
            if (
                s == a
                and innermost_id is not None
                and innermost_id in tag_last_seg
                and tag_last_seg[innermost_id] < k
            ):
                return tag_last_seg[innermost_id]
            return k
        if k + 1 < n and b <= s < spans[k + 1][0]:
            # Whitespace gap between segment k and segment k + 1.
            if (
                innermost_id is not None
                and innermost_id in tag_first_seg
                and tag_first_seg[innermost_id] >= k + 1
            ):
                return k + 1
            if s == b:
                return k
            return k + 1
    return n - 1


def split_paragraph_html(p, segments):
    """把含行内标签的段落按分段文本切开，返回与 segments 等长的 Tag 列表。

    * 文本节点按纯文本偏移切片；跨越切点的行内标签在前段闭合、后段重新
      打开（两侧各一份克隆），保证每段的纯文本与对应 segment 完全一致；
    * 唯一标识（id/xml:id 及 <a> 的 name）仅保留在首次出现的片段，后续
      克隆自动剥离，避免全文重复 ID；
    * 无文本的自包含标签（<a id>、pagebreak、<br/>、<img/> 等）覆盖全轴
      唯一归属并按祖先栈准确挂接，零丢弃、不产生非法嵌套；
    * 含 <sup> 或 EPUB 3 noteref 脚注结构、或纯文本与分段拼接对不上时，
      返回 None，由调用方回退整段插入。
    """
    if not segments:
        return None
    if p.find("sup") is not None or any(
        _is_noteref_tag(t) for t in p.find_all(True)
    ):
        return None

    # 1) 深度优先收集条目：文本节点（含祖先链）与自包含标签（按位置克隆）
    items = []  # (start, end, node, ancestors, is_text)
    offset = 0

    def _has_visible_text(tag):
        return any(
            isinstance(d, NavigableString)
            and not isinstance(d, _NON_TEXT_STRING_TYPES)
            and str(d).strip()
            for d in tag.descendants
        )

    def _walk(node, ancestors):
        nonlocal offset
        for child in node.children:
            if isinstance(child, Tag):
                if _has_visible_text(child):
                    _walk(child, ancestors + (child,))
                else:
                    items.append((offset, offset, child, ancestors, False))
            elif isinstance(child, NavigableString) and not isinstance(
                child, _NON_TEXT_STRING_TYPES
            ):
                text = str(child)
                items.append((offset, offset + len(text), child, ancestors, True))
                offset += len(text)
            # 注释等不占长度，切开时丢弃

    _walk(p, ())

    # 2) 分段文本与段落纯文本对位；对不上则放弃（回退整段）
    raw = "".join(str(item[2]) for item in items if item[4])
    spans = []
    pos = 0
    for seg in segments:
        seg = seg.strip()
        while pos < len(raw) and raw[pos].isspace():
            pos += 1
        if not seg or not raw.startswith(seg, pos):
            return None
        spans.append((pos, pos + len(seg)))
        pos += len(seg)
    if raw[pos:].strip():
        return None

    # 统计每个祖先标签覆盖的首末分段，用于间隙零宽标签就近归属
    tag_first_seg = {}
    tag_last_seg = {}
    for seg_idx, (a, b) in enumerate(spans):
        for s, e, _node, anc, is_text in items:
            if is_text and e > a and s < b:
                for tag in anc:
                    tid = id(tag)
                    if tid not in tag_first_seg:
                        tag_first_seg[tid] = seg_idx
                    tag_last_seg[tid] = seg_idx

    zero_width_owner = {}
    for item_idx, (s, _e, _node, anc, is_text) in enumerate(items):
        if not is_text:
            zero_width_owner[item_idx] = _assign_zero_width_segment(
                s, anc, spans, tag_first_seg, tag_last_seg
            )

    # 3) 逐分段重建片段
    result = []
    emitted_ancestors = set()
    for seg_idx, (a, b) in enumerate(spans):
        out = _clone_tag(
            p,
            keep_id=(seg_idx == 0),
            strip_dropcap_class=(seg_idx > 0),
        )
        stack = []      # 当前打开的克隆标签栈，与 cur_path 一一对应
        cur_path = ()   # 栈对应的原始标签路径
        for item_idx, (s, e, node, anc, is_text) in enumerate(items):
            if is_text:
                if e <= a or s >= b:
                    continue
            elif zero_width_owner.get(item_idx) != seg_idx:
                continue

            common = 0
            while (
                common < len(anc)
                and common < len(cur_path)
                and anc[common] is cur_path[common]
            ):
                common += 1
            del stack[common:]
            cur_path = cur_path[:common]
            parent = stack[-1] if stack else out
            for tag in anc[len(cur_path) :]:
                tid = id(tag)
                first_time = tid not in emitted_ancestors
                clone = _clone_tag(
                    tag,
                    keep_id=first_time,
                    strip_dropcap_class=not first_time,
                )
                emitted_ancestors.add(tid)
                parent.append(clone)
                stack.append(clone)
                parent = clone
                cur_path = cur_path + (tag,)

            if is_text:
                parent.append(str(node)[max(0, a - s) : min(b, e) - s])
            else:
                parent.append(_deepcopy_tag(node))
        if out.get_text() != segments[len(result)].strip():
            return None
        result.append(out)
    return result


class EPUBBookLoaderHelper:
    def __init__(
        self,
        translate_model,
        accumulated_num,
        translation_style,
        context_flag,
        translation_first=False,
    ):
        self.translate_model = translate_model
        self.accumulated_num = accumulated_num
        self.translation_style = translation_style
        self.context_flag = context_flag
        self.translation_first = translation_first
        # zh-hans 目标：在统一写出点对译文做 OpenCC t2s 字形规范化
        # （从翻译模型的 language 判别，构造点无需各自传参）。
        self._simplify_translations = is_simplified_chinese_target(
            getattr(translate_model, "language", None)
        )

    def normalize_translation(self, text):
        """规范化即将写出的译文；非 zh-hans 目标或非字符串逐字原样返回。"""
        if not self._simplify_translations or not isinstance(text, str):
            return text
        return to_simplified(text)

    @staticmethod
    def _make_wrapper(p, class_name, *, tag_name="div"):
        """A container tag carrying the named bilingual layout class."""
        wrapper = copy(p)
        wrapper.name = tag_name
        wrapper.attrs = {"class": [class_name]}
        wrapper.clear()
        return wrapper

    def insert_trans(self, p, text, translation_style="", single_translate=False):
        if text is None:
            text = ""
        text = self.normalize_translation(text)
        if (
            p.string is not None
            and p.string.replace(" ", "").strip() == text.replace(" ", "").strip()
        ):
            return
        new_p = _clone_tag(
            p,
            keep_id=single_translate,
            strip_dropcap_class=not single_translate,
        )
        new_p.string = text
        if single_translate:
            _preserve_descendant_anchors(p, new_p)
        if translation_style != "":
            # legacy --translation_style mode: inline style marker, no wrapper
            new_p["style"] = translation_style
            if self.translation_first and not single_translate:
                p.insert_before(new_p)
            else:
                p.insert_after(new_p)
            if single_translate:
                p.extract()
            return
        if single_translate:
            # the translation IS the whole book: keep it plain, no bilingual wrapper
            p.insert_before(new_p)
            p.extract()
            return
        if _needs_inner_bilingual_wrap(p):
            wtag = _wrapper_tag_name(p, inside=True)
            source_box = self._make_wrapper(p, BILINGUAL_SOURCE_CLASS, tag_name=wtag)
            for child in list(p.contents):
                source_box.append(child)
            translation_box = self._make_wrapper(
                p, BILINGUAL_TRANSLATION_CLASS, tag_name=wtag
            )
            translation_box.string = text
            if self.translation_first:
                p.append(translation_box)
                p.append(source_box)
            else:
                p.append(source_box)
                p.append(translation_box)
            return
        wtag = _wrapper_tag_name(p, inside=False)
        translation_box = self._make_wrapper(
            p, BILINGUAL_TRANSLATION_CLASS, tag_name=wtag
        )
        translation_box.append(new_p)
        source_box = self._make_wrapper(p, BILINGUAL_SOURCE_CLASS, tag_name=wtag)
        p.replace_with(source_box)
        source_box.append(p)
        if self.translation_first:
            source_box.insert_before(translation_box)
        else:
            source_box.insert_after(translation_box)

    def insert_segment_pairs(
        self,
        p,
        source_segments,
        translated_segments,
        translation_style="",
        single_translate=False,
    ):
        """Replace one paragraph with shorter aligned paragraph pairs.

        段内含行内标签（<em>/<span>/<a>/<br/> 等）时，用
        split_paragraph_html 按分段边界切开原段，行内格式随文本保留；
        切不开（结构对不上，如段内残留脚注 <sup>）则回退为整段插入，
        保证原文内容不丢。
        """
        if len(source_segments) != len(translated_segments):
            raise ValueError("source and translation segment counts differ")
        translated_segments = [
            self.normalize_translation(segment) for segment in translated_segments
        ]

        source_tags = None
        if not single_translate and p.find(True):
            source_tags = split_paragraph_html(p, source_segments)
            if source_tags is None:
                # 无法按分段切开：整段一条译文（旧行为），原文原样保留
                self.insert_trans(
                    p,
                    join_segments(translated_segments),
                    translation_style,
                    single_translate,
                )
                return

        if not single_translate and not translation_style and _needs_inner_bilingual_wrap(p):
            wtag = _wrapper_tag_name(p, inside=True)
            boxes = []
            for i, (source, translated) in enumerate(
                zip(source_segments, translated_segments)
            ):
                source_box = self._make_wrapper(
                    p, BILINGUAL_SOURCE_CLASS, tag_name=wtag
                )
                if source_tags is not None:
                    for child in list(source_tags[i].contents):
                        source_box.append(child)
                else:
                    source_box.string = source
                translation_box = self._make_wrapper(
                    p, BILINGUAL_TRANSLATION_CLASS, tag_name=wtag
                )
                translation_box.string = translated
                if self.translation_first:
                    boxes.extend((translation_box, source_box))
                else:
                    boxes.extend((source_box, translation_box))
            p.clear()
            for box in boxes:
                p.append(box)
            return

        wtag = _wrapper_tag_name(p, inside=False)
        for i, (source, translated) in enumerate(
            zip(source_segments, translated_segments)
        ):
            if not single_translate:
                if source_tags is not None:
                    source_p = source_tags[i]
                else:
                    source_p = _clone_tag(
                        p,
                        keep_id=(i == 0),
                        strip_dropcap_class=(i > 0),
                    )
                    source_p.string = source
            translated_p = _clone_tag(
                p,
                keep_id=(single_translate and i == 0),
                strip_dropcap_class=not (single_translate and i == 0),
            )
            translated_p.string = translated
            if single_translate and i == 0:
                _preserve_descendant_anchors(p, translated_p)
            if translation_style:
                translated_p["style"] = translation_style
                if single_translate:
                    p.insert_before(translated_p)
                elif self.translation_first:
                    p.insert_before(translated_p)
                    translated_p.insert_after(source_p)
                else:
                    p.insert_before(source_p)
                    source_p.insert_after(translated_p)
                continue

            if single_translate:
                p.insert_before(translated_p)
                continue

            source_box = self._make_wrapper(p, BILINGUAL_SOURCE_CLASS, tag_name=wtag)
            source_box.append(source_p)
            translation_box = self._make_wrapper(
                p, BILINGUAL_TRANSLATION_CLASS, tag_name=wtag
            )
            translation_box.append(translated_p)
            if self.translation_first:
                p.insert_before(translation_box)
                translation_box.insert_after(source_box)
            else:
                p.insert_before(source_box)
                source_box.insert_after(translation_box)
        p.extract()

    @backoff.on_exception(
        backoff.expo,
        Exception,
        on_backoff=lambda details: logger.warning(f"retry backoff: {details}"),
        on_giveup=lambda details: logger.warning(f"retry abort: {details}"),
        jitter=None,
    )
    def translate_with_backoff(self, text, context_flag=False):
        return self.translate_model.translate(text, context_flag)

    def deal_new(self, p, wait_p_list, single_translate=False):
        self.deal_old(wait_p_list, single_translate, self.context_flag)
        self.insert_trans(
            p,
            shorter_result_link(self.translate_with_backoff(p.text, self.context_flag)),
            self.translation_style,
            single_translate,
        )

    def deal_old(self, wait_p_list, single_translate=False, context_flag=False):
        if not wait_p_list:
            return

        result_txt_list = self.translate_model.translate_list(wait_p_list)

        for i in range(len(wait_p_list)):
            if i < len(result_txt_list):
                p = wait_p_list[i]
                self.insert_trans(
                    p,
                    shorter_result_link(result_txt_list[i]),
                    self.translation_style,
                    single_translate,
                )

        wait_p_list.clear()


url_pattern = r"(http[s]?://|www\.)+(?:[a-zA-Z]|[0-9]|[$-_@.&+]|[!*\(\),]|(?:%[0-9a-fA-F][0-9a-fA-F]))+"


def is_text_link(text):
    return bool(re.compile(url_pattern).match(text.strip()))


def is_text_tail_link(text, num=80):
    text = text.strip()
    pattern = r".*" + url_pattern + r"$"
    return bool(re.compile(pattern).match(text)) and len(text) < num


def shorter_result_link(text, num=20):
    match = re.search(url_pattern, text)

    if not match or len(match.group()) < num:
        return text

    return re.compile(url_pattern).sub("...", text)


def is_text_source(text):
    return text.strip().startswith("Source: ")


def is_text_list(text, num=80):
    text = text.strip()
    return re.match(r"^Listing\s*\d+", text) and len(text) < num


def is_text_figure(text, num=80):
    text = text.strip()
    return re.match(r"^Figure\s*\d+", text) and len(text) < num


def is_text_digit_and_space(s):
    for c in s:
        if not c.isdigit() and not c.isspace():
            return False
    return True


def is_text_isbn(s):
    pattern = r"^[Ee]?ISBN\s*\d[\d\s]*$"
    return bool(re.match(pattern, s))


def not_trans(s):
    return any(
        [
            is_text_link(s),
            is_text_tail_link(s),
            is_text_source(s),
            is_text_list(s),
            is_text_figure(s),
            is_text_digit_and_space(s),
            is_text_isbn(s),
        ]
    )
