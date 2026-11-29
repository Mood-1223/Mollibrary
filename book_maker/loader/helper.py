import re
import backoff
import logging
from copy import copy

logging.basicConfig(level=logging.WARNING)
logger = logging.getLogger(__name__)

BILINGUAL_SOURCE_CLASS = "bilingual-source"
BILINGUAL_TRANSLATION_CLASS = "bilingual-translation"
BILINGUAL_CSS_FILE_NAME = "style/bilingual.css"

BILINGUAL_CSS = """\
.bilingual-source {
  display: block;
  margin: 0.8em 0 0.2em;
}
.bilingual-translation {
  display: block;
  color: #555;
  font-size: 0.75em;
  font-style: italic;
  margin: 0 0 1em;
}
.bilingual-source > p,
.bilingual-translation > p {
  margin: 0;
  padding: 0;
  text-indent: 0;
}
"""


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

    @staticmethod
    def _make_wrapper(p, class_name):
        """A display-block container div carrying the named layout class."""
        wrapper = copy(p)
        wrapper.name = "div"
        wrapper.attrs = {"class": [class_name]}
        wrapper.clear()
        return wrapper

    def insert_trans(self, p, text, translation_style="", single_translate=False):
        if text is None:
            text = ""
        if (
            p.string is not None
            and p.string.replace(" ", "").strip() == text.replace(" ", "").strip()
        ):
            return
        new_p = copy(p)
        new_p.string = text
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
        translation_box = self._make_wrapper(p, BILINGUAL_TRANSLATION_CLASS)
        translation_box.append(new_p)
        source_box = self._make_wrapper(p, BILINGUAL_SOURCE_CLASS)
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
        """Replace one plain paragraph with shorter aligned paragraph pairs."""
        if len(source_segments) != len(translated_segments):
            raise ValueError("source and translation segment counts differ")

        for source, translated in zip(source_segments, translated_segments):
            source_p = copy(p)
            source_p.clear()
            source_p.string = source
            translated_p = copy(source_p)
            translated_p.string = translated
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

            source_box = self._make_wrapper(p, BILINGUAL_SOURCE_CLASS)
            source_box.append(source_p)
            translation_box = self._make_wrapper(p, BILINGUAL_TRANSLATION_CLASS)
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
