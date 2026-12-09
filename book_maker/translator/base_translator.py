import itertools
from abc import ABC, abstractmethod

from book_maker.simplified_chinese import is_simplified_chinese_target


# 仅对简体目标追加的字形约束。中文句是真实本地模型实测能从英文源稳定输出
# 简体的措辞；繁体/其他语言返回 ""，提示完全不变。
# （is_simplified_chinese_target 唯一真源在 book_maker.simplified_chinese，
# 这里 re-export 维持既有导入路径；EPUB 写出侧的第二道防线也用同一判别。）
SIMPLIFIED_CHINESE_DIRECTIVE = (
    "[Target Language Requirement] The target language is Simplified Chinese as "
    "used in mainland China: use ONLY simplified Chinese characters, never "
    "traditional Chinese characters（输出中国大陆使用的简体中文，只使用简体汉字，"
    "不要使用繁体字）。"
)


def target_language_directive(language) -> str:
    return SIMPLIFIED_CHINESE_DIRECTIVE if is_simplified_chinese_target(language) else ""


class Base(ABC):
    def __init__(self, key, language) -> None:
        self.keys = itertools.cycle(key.split(","))
        self.language = language
        # per-book terminology list (list[dict] with src/dst/note/count),
        # populated by the loaders via set_glossary() after the prescan
        self.glossary = None

    @abstractmethod
    def rotate_key(self):
        pass

    @abstractmethod
    def translate(self, text):
        pass

    def set_deployment_id(self, deployment_id):
        pass

    def set_glossary(self, terms):
        """Attach (or clear, with an empty value) the per-book glossary."""
        self.glossary = terms or None

    def build_glossary_block(self, text):
        """Return the glossary prompt block for terms matching ``text``.

        Returns "" when no glossary is set or nothing matches. The import
        is lazy so glossary.py never has to import the translators.
        """
        if not getattr(self, "glossary", None):
            return ""
        from book_maker.glossary import format_glossary_block, select_terms

        matched = select_terms(self.glossary, text)
        if not matched:
            return ""
        return format_glossary_block(matched)

    def build_target_language_directive(self):
        """Return the simplified-Chinese glyph constraint, "" for other targets."""
        return target_language_directive(self.language)

    def apply_target_language_directive(self, content, before_source=False):
        """Frame the glyph constraint around an already-formatted user prompt.

        Default (``before_source=False``) keeps the historical placement:
        appended after the prompt — fine for instruction-tuned cloud models.
        Small local models (Hy-MT2) instead echo a trailing directive back as
        if it were part of the payload (real 5-chapter run leaked 57 literal
        ``[Target Language Requirement]`` fragments), so the official Hy-MT
        prompt paths pass ``before_source=True`` to frame it as an
        instruction BEFORE the source text and never after it.
        """
        directive = self.build_target_language_directive()
        if not directive:
            return content
        if before_source:
            return f"{directive}\n\n{content}"
        return f"{content}\n\n{directive}"
