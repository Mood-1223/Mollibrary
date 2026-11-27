import itertools
from abc import ABC, abstractmethod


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
