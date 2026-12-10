"""Apply reviewed references to an original EPUB and translate only the rest."""
from __future__ import annotations

from dataclasses import dataclass
from time import perf_counter
from typing import Callable, Literal
from zipfile import ZipFile

from book_maker import epub_merge as merge
from book_maker.reference_translate import TranslationUnit, translate_units


@dataclass(frozen=True)
class Decision:
    source_from: int
    source_to: int
    translation_from: int | None
    translation_to: int | None
    action: Literal["reuse", "reference", "translate"]


@dataclass
class ChapterDecisions:
    source_chapter: str
    translation_chapter: str
    rows: list[Decision]


def assisted_export(source, translation, source_revision, translation_revision,
                    chapters: list[ChapterDecisions], target_language: str, prompt_language: str,
                    model: dict, progress: Callable[[str, int, int], None]) -> dict:
    started = perf_counter()
    merge.check_revisions(source, translation, source_revision, translation_revision)
    references = [c.translation_chapter for c in chapters if c.translation_chapter]
    if len({c.source_chapter for c in chapters}) != len(chapters) or len(set(references)) != len(references):
        raise merge.MergeError("Each chapter must appear at most once in this export.")
    editions: dict[str, list[merge.EditionBlock]] = {}
    pending: dict[str, merge.EditionBlock] = {}
    units: list[TranslationUnit] = []
    reused = referenced = new = 0
    with ZipFile(source) as original, ZipFile(translation) as translated:
        edition_language = merge.book_language(translated)
        output_family = target_language.lower().replace("_", "-").split("-")[0]
        for chapter_number, spec in enumerate(chapters, 1):
            sc = merge.get_chapter(original, spec.source_chapter, False)
            tc = merge.get_chapter(translated, spec.translation_chapter, True) if spec.translation_chapter else None
            records = []
            reference_language = (merge.chapter_language(tc) or edition_language) if tc else None
            position, last_reference = 1, 0
            for row in spec.rows:
                a, b, c, d = row.source_from, row.source_to, row.translation_from, row.translation_to
                if a != position:
                    raise merge.MergeError("Review one decision for every original block in the selected chapters.")
                merge._source_group(sc, a, b)
                position = b + 1
                reference = []
                if row.action in {"reuse", "reference"}:
                    if tc is None:
                        raise merge.MergeError("此章没有参考译本章节，请选择直接补译。")
                    if (row.action == "reuse" and not tc.bilingual and reference_language
                            and reference_language.lower().replace("_", "-").split("-")[0] != output_family):
                        raise merge.MergeError("直接复用要求参考译本和目标语言一致。请检查目标语言，或改为参考后补译。")
                    if c is None or d is None or not last_reference < c <= d <= len(tc.paragraphs):
                        raise merge.MergeError("参考译文编号必须按阅读顺序递增，且不能重叠。")
                    reference = [text for item in tc.paragraphs[c-1:d] for text in item.translation_texts()]
                    if not reference:
                        raise merge.MergeError("参考译文为空，请改为直接补译。")
                    last_reference = d
                original_text = "\n\n".join(item.words for item in sc.paragraphs[a-1:b])
                block = merge.EditionBlock(a, b, reference if row.action == "reuse" else [], target_language)
                records.append(block)
                span = b - a + 1
                if row.action == "reuse":
                    reused += span
                else:
                    key = f"c{chapter_number}p{a}"
                    pending[key] = block
                    units.append(TranslationUnit(key, original_text, "\n".join(reference)))
                    if row.action == "reference":
                        referenced += span
                    else:
                        new += span
            if position != len(sc.paragraphs) + 1:
                raise merge.MergeError("Review one decision for every original block in the selected chapters.")
            editions[spec.source_chapter] = records
    progress("translating", 0, len(units))
    generated = translate_units(model["api_base"], model["model_name"], prompt_language, units,
                                lambda done, total: progress("translating", done, total))
    for key, words in generated.translations.items():
        pending[key].texts = [words]
    progress("exporting", len(units), len(units))
    result = merge.export_edition(source, translation, source_revision, translation_revision, editions)
    result.update({"reused": reused, "referenced": referenced, "translated": new,
                   "model_seconds": round(generated.seconds, 3), "model_calls": generated.calls,
                   "model_units": len(units), "seconds": round(perf_counter() - started, 3)})
    return result
