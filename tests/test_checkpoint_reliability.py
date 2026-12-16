"""Phase 2 reliability tests for EPUB checkpoints and resume safety.

Covers:
1. Enhanced V2 checkpoint schema (segmenter_version, config_fingerprint,
   epub_fingerprint, checksum, per-entry source_hash / segment_spans / item_file).
2. 27/136 interruption + resume: zero duplicate translation of completed paragraphs,
   final output equals fresh uninterrupted run.
3. N-th paragraph failure (empty translation short-circuit & consecutive-failure
   RuntimeError): progress preserved on disk, failed paragraph never pollutes
   checkpoint, resume completes seamlessly.
4. Segmentation tier / model / language / chapter-filter change: old checkpoint
   rejected, preserved verbatim as timestamped ``.bak``, fresh run succeeds with
   no mixed tiers.
5. Source EPUB text mutation: ``source_hash`` mismatch detected, old checkpoint
   backed up to ``.bak``, never silently overwrites source paragraphs.
6. Corrupted ``.temp.bin`` protection (truncated pickle, bad pickle, 0-byte file,
   wrong root type, tampered checksum): recognized, load refused, original file
   preserved verbatim + backed up, CLI/WebUI block silent overwrite.
7. V1 legacy checkpoint replay (including distinct V1 greedy split boundaries)
   plus inline ``<em>`` / excluded ``<sup>`` resume alignment.
8. Safe migration protocol (backup -> verify -> commit -> rollback on failure)
   and Windows ``PermissionError`` retry on atomic replace.
9. Repeated ``_save_temp_book()`` across >400 split paragraphs with chapter
   exclusion stays strictly aligned.
10. Context window backfill on resume replay and legacy script safety guard.
"""

from __future__ import annotations

import asyncio
import pickle
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from ebooklib import ITEM_DOCUMENT, epub
from fastapi import HTTPException

from book_maker import checkpoint as ckpt_mod
from book_maker.checkpoint import (
    CHECKPOINT_MAGIC,
    CHECKPOINT_SCHEMA_VERSION,
    SEGMENTER_VERSION,
    CheckpointCorruptedError,
    compute_container_checksum,
    compute_source_hash,
    inspect_checkpoint,
    load_checkpoint,
    save_checkpoint_safely,
)
from book_maker.loader.epub_loader import EPUBBookLoader
from book_maker.text_segmenter import split_long_text
from webui import server


# ---------------------------------------------------------------------------
# Deterministic offline test fixtures & helpers
# ---------------------------------------------------------------------------


class RecordingModel:
    """Offline deterministic translator that records every translate() call."""

    def __init__(self, key, language, **kwargs):
        self.language = language
        self.calls: list[str] = []
        self.context_list: list[str] = []
        self.context_translated_list: list[str] = []
        self.context_paragraph_limit = kwargs.get("context_paragraph_limit", 0) or 3
        self.glossary = None

    def translate(self, text, *args, **kwargs):
        self.calls.append(text)
        out = f"ZH：{text}"
        if kwargs.get("save_ctx", False):
            self.save_context(text, out)
        return out

    def save_context(self, text, t_text):
        self.context_list.append(text)
        self.context_translated_list.append(t_text)
        if len(self.context_list) > self.context_paragraph_limit:
            self.context_list.pop(0)
            self.context_translated_list.pop(0)

    def translate_list(self, text_list, *args, **kwargs):
        return [self.translate(t) for t in text_list]

    def set_glossary(self, terms):
        self.glossary = terms or None


class AltRecordingModel(RecordingModel):
    """Distinct model class for testing model fingerprint mismatch."""


def build_multi_chapter_epub(
    path: Path,
    chapters: dict[str, list[str]],
    *,
    lang: str = "zh",
) -> None:
    """Write an EPUB with explicit raw HTML paragraph items per chapter."""
    book = epub.EpubBook()
    book.set_identifier("mollibrary-checkpoint-reliability")
    book.set_title("Checkpoint Reliability Test Book")
    book.set_language(lang)
    spine: list = ["nav"]
    toc: list = []
    for file_name, html_paras in chapters.items():
        ch = epub.EpubHtml(title=file_name, file_name=file_name, lang=lang)
        ch.content = "<html><body>" + "".join(html_paras) + "</body></html>"
        book.add_item(ch)
        spine.append(ch)
        toc.append(ch)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = spine
    book.toc = toc
    epub.write_epub(str(path), book, {})


def build_136_paragraphs() -> list[str]:
    """Generate 136 realistic mixed paragraphs (long split + regular + inline <em>)."""
    html_paras: list[str] = []
    for i in range(136):
        if i % 4 == 0:
            # Long multi-sentence paragraph guaranteed to split under compact/small tier
            text = (
                f"第{i + 1}段第一句讲述了一个关于可靠性的具体背景故事。"
                f"第{i + 1}段第二句补充了断点续译与分段对齐的工程细节。"
                f"第{i + 1}段第三句收束这段内容并引出接下来的讨论。"
            )
            html_paras.append(f"<p>{text}</p>")
        elif i % 4 == 1:
            html_paras.append(
                f"<p>第{i + 1}段包含<em>行内强调内容</em>以及普通叙述文字，用于验证带标签段落。</p>"
            )
        else:
            html_paras.append(f"<p>第{i + 1}段是一句简短的普通正文句子。</p>")
    return html_paras


def read_chapter_p_texts(epub_path: Path, file_name: str = "c1.xhtml") -> list[str]:
    book = epub.read_epub(str(epub_path))
    item = next(
        i for i in book.get_items_of_type(ITEM_DOCUMENT) if i.file_name == file_name
    )
    soup = BeautifulSoup(item.content, "html.parser")
    return [p.get_text() for p in soup.find_all("p")]


def read_bilingual_pairs(epub_path: Path, file_name: str = "c1.xhtml") -> list[tuple[str, str]]:
    book = epub.read_epub(str(epub_path))
    item = next(
        i for i in book.get_items_of_type(ITEM_DOCUMENT) if i.file_name == file_name
    )
    soup = BeautifulSoup(item.content, "html.parser")
    divs = [
        d
        for d in soup.find_all("div")
        if any(
            c in ("bilingual-source", "bilingual-translation")
            for c in (d.get("class") or [])
        )
    ]
    assert len(divs) % 2 == 0
    pairs = []
    for i in range(0, len(divs), 2):
        assert "bilingual-source" in (divs[i].get("class") or [])
        assert "bilingual-translation" in (divs[i + 1].get("class") or [])
        pairs.append((divs[i].get_text(), divs[i + 1].get_text()))
    return pairs


# ---------------------------------------------------------------------------
# 1. Enhanced V2 Checkpoint Schema
# ---------------------------------------------------------------------------


def test_v2_checkpoint_records_fingerprint_hashes_and_spans(tmp_path):
    src = tmp_path / "book.epub"
    p1 = (
        "第一句话在这里完整展开，用于触发切段。"
        "第二句话紧随其后补充细节。"
        "第三句话完成段落结尾。"
    )
    p2 = "简短的未切段正文。"
    p3 = "第二章的第一句话也足够长，用来验证跨章节记录。第二句话跟在后面收尾。"
    build_multi_chapter_epub(
        src,
        {
            "c1.xhtml": [f"<p>{p1}</p>", f"<p>{p2}</p>"],
            "c2.xhtml": [f"<p>{p3}</p>"],
        },
    )

    loader = EPUBBookLoader(
        str(src),
        RecordingModel,
        "key",
        False,
        "simplified chinese",
        max_segment_chars=18,
        source_language="en",
    )
    loader.make_bilingual_book()

    bin_path = Path(loader.bin_path)
    assert bin_path.is_file()

    info = inspect_checkpoint(bin_path)
    assert info["status"] == "ok"
    assert info["format"] == "v2_container"
    assert info["schema_version"] == CHECKPOINT_SCHEMA_VERSION
    assert info["segmenter_version"] == SEGMENTER_VERSION
    assert info["count"] == 3

    loaded = load_checkpoint(bin_path)
    assert loaded.header is not None
    assert loaded.header["magic"] == CHECKPOINT_MAGIC
    assert loaded.header["checksum"] == compute_container_checksum(
        {**loaded.header, "entries": loaded.entries}
    )

    fp = loaded.header["config_fingerprint"]
    assert fp["model"] == "RecordingModel"
    assert fp["language"] == "simplified chinese"
    assert fp["source_language"] == "en"
    assert fp["max_segment_chars"] == 18
    assert fp["segmenter_version"] == SEGMENTER_VERSION
    assert fp["translate_tags"] == "p"
    # 2 chapters + nav.xhtml = 3 ITEM_DOCUMENT items
    assert loaded.header["epub_fingerprint"]["document_count"] == 3
    assert loaded.header["epub_fingerprint"]["documents_sha256"]

    sources = [p1, p2, p3]
    expected_files = ["c1.xhtml", "c1.xhtml", "c2.xhtml"]
    for idx, (entry, src_text, item_file) in enumerate(
        zip(loaded.entries, sources, expected_files)
    ):
        assert isinstance(entry, dict)
        assert entry["version"] == 2
        assert entry["segmenter_version"] == SEGMENTER_VERSION
        assert entry["paragraph_index"] == idx
        assert entry["item_file"] == item_file
        assert entry["source_hash"] == compute_source_hash(src_text)
        assert entry["segment_spans"] is not None
        reconstructed = [src_text[a:b] for a, b in entry["segment_spans"]]
        assert reconstructed == entry["source_segments"]
        assert entry["translations"] == [f"ZH：{s}" for s in entry["source_segments"]]


def test_single_sentence_mode_is_fingerprinted_without_changing_legacy_default():
    common = {
        "model": "RecordingModel",
        "language": "simplified chinese",
        "source_language": None,
        "max_segment_chars": 320,
    }
    default = ckpt_mod.build_config_fingerprint(**common)
    sentence_mode = ckpt_mod.build_config_fingerprint(**common, single_sentence=True)

    assert "single_sentence" not in default
    assert sentence_mode["single_sentence"] is True
    assert ckpt_mod.diff_config_fingerprints(default, sentence_mode)
    assert not ckpt_mod.diff_config_fingerprints(
        sentence_mode, ckpt_mod.build_config_fingerprint(**common, single_sentence=True)
    )


# ---------------------------------------------------------------------------
# 2. 27/136 Interruption + Resume without Retranslation
# ---------------------------------------------------------------------------


def test_interrupt_at_27_of_136_resumes_without_retranslating_completed(tmp_path):
    paras_html = build_136_paragraphs()
    plain_texts = [
        BeautifulSoup(h, "html.parser").find("p").get_text() for h in paras_html
    ]
    max_seg = 24

    # Baseline fresh uninterrupted run
    fresh_dir = tmp_path / "fresh"
    fresh_dir.mkdir()
    build_multi_chapter_epub(fresh_dir / "book.epub", {"c1.xhtml": paras_html})
    fresh_loader = EPUBBookLoader(
        str(fresh_dir / "book.epub"),
        RecordingModel,
        "key",
        False,
        "simplified chinese",
        max_segment_chars=max_seg,
    )
    fresh_loader.make_bilingual_book()
    fresh_output = read_chapter_p_texts(fresh_dir / "book_bilingual.epub")

    # Interrupted run: complete 27 paragraphs (indices 0..26), interrupt on 28th
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    src = run_dir / "book.epub"
    build_multi_chapter_epub(src, {"c1.xhtml": paras_html})

    completed_27_segments = {
        seg
        for text in plain_texts[:27]
        for seg in split_long_text(text, max_seg)
    }
    p28_first_seg = split_long_text(plain_texts[27], max_seg)[0]

    class InterruptOn28Model(RecordingModel):
        def translate(self, text, *args, **kwargs):
            if text == p28_first_seg:
                raise KeyboardInterrupt("simulated user stop at 27/136")
            return super().translate(text, *args, **kwargs)

    loader1 = EPUBBookLoader(
        str(src),
        InterruptOn28Model,
        "key",
        False,
        "simplified chinese",
        max_segment_chars=max_seg,
    )
    loader1.model_identifier = "offline-model"
    with pytest.raises(SystemExit) as exc_info:
        loader1.make_bilingual_book()
    assert exc_info.value.code == 0

    bin_path = Path(loader1.bin_path)
    info = inspect_checkpoint(bin_path)
    assert info["status"] == "ok"
    assert info["format"] == "v2_container"
    assert info["count"] == 27

    # Temp book must have the 27 translated paragraphs + 109 untouched tail
    temp_epub = run_dir / "book_bilingual_temp.epub"
    assert temp_epub.is_file()
    temp_pairs = read_bilingual_pairs(temp_epub)
    expected_27_pairs = sum(len(split_long_text(t, max_seg)) for t in plain_texts[:27])
    assert len(temp_pairs) == expected_27_pairs

    # Resume run: must NOT retranslate any segment from paragraphs 0..26
    loader2 = EPUBBookLoader(
        str(src),
        RecordingModel,
        "key",
        True,
        "simplified chinese",
        max_segment_chars=max_seg,
    )
    loader2.model_identifier = "offline-model"
    assert loader2.checkpoint_status == "loaded"
    loader2.make_bilingual_book()

    assert loader2.checkpoint_status == "loaded"
    called_set = set(loader2.translate_model.calls)
    assert called_set.isdisjoint(completed_27_segments)
    expected_remaining_calls = sum(
        len(split_long_text(t, max_seg)) for t in plain_texts[27:]
    )
    assert len(loader2.translate_model.calls) == expected_remaining_calls
    assert read_chapter_p_texts(run_dir / "book_bilingual.epub") == fresh_output
    assert inspect_checkpoint(bin_path)["count"] == 136


# ---------------------------------------------------------------------------
# 3. N-th Paragraph Failure (Empty Short-Circuit & Consecutive Retry RuntimeError)
# ---------------------------------------------------------------------------


def test_nth_paragraph_empty_failure_short_circuits_and_preserves_progress(tmp_path):
    """When sub-segment 1 of paragraph N returns empty text, remaining sub-segments
    are NOT called (short-circuit), paragraph N does not pollute the checkpoint,
    N-1 paragraphs are persisted, and resume finishes cleanly."""
    paras_html = [
        f"<p>第{i + 1}段第一句足够长用来切分。第{i + 1}段第二句继续展开内容。第{i + 1}段第三句收尾。</p>"
        for i in range(30)
    ]
    plain_texts = [
        BeautifulSoup(h, "html.parser").find("p").get_text() for h in paras_html
    ]
    max_seg = 18
    p21_segs = split_long_text(plain_texts[20], max_seg)
    assert len(p21_segs) >= 2

    src = tmp_path / "book.epub"
    build_multi_chapter_epub(src, {"c1.xhtml": paras_html})

    class EmptyOn21Model(RecordingModel):
        def translate(self, text, *args, **kwargs):
            self.calls.append(text)
            if text == p21_segs[0]:
                return ""
            return f"ZH：{text}"

    loader1 = EPUBBookLoader(
        str(src),
        EmptyOn21Model,
        "key",
        False,
        "simplified chinese",
        max_segment_chars=max_seg,
    )
    loader1.model_identifier = "offline-model"
    with pytest.raises(SystemExit) as exc_info:
        loader1.make_bilingual_book()
    assert exc_info.value.code == 1

    # Short-circuit check: sub-segments 2..K of paragraph 21 were never requested
    for later_seg in p21_segs[1:]:
        assert later_seg not in loader1.translate_model.calls

    # Exactly 20 paragraphs saved; paragraph 21 excluded
    bin_path = Path(loader1.bin_path)
    assert inspect_checkpoint(bin_path)["count"] == 20
    assert (tmp_path / "book_bilingual_temp.epub").is_file()

    # Resume with healthy model
    loader2 = EPUBBookLoader(
        str(src),
        RecordingModel,
        "key",
        True,
        "simplified chinese",
        max_segment_chars=max_seg,
    )
    loader2.model_identifier = "offline-model"
    loader2.make_bilingual_book()

    expected_calls = sum(len(split_long_text(t, max_seg)) for t in plain_texts[20:])
    assert len(loader2.translate_model.calls) == expected_calls
    assert len(loader2.p_to_save) == 30
    assert (tmp_path / "book_bilingual.epub").is_file()


def test_consecutive_retry_failure_runtime_error_preserves_progress(tmp_path):
    """Simulates server/API consecutive-retry exhaustion (RuntimeError on paragraph 15/30):
    first 14 paragraphs are atomically persisted to .temp.bin and _bilingual_temp.epub."""
    paras_html = [f"<p>Paragraph number {i + 1} has clear content.</p>" for i in range(30)]
    src = tmp_path / "book.epub"
    build_multi_chapter_epub(src, {"c1.xhtml": paras_html})

    class ServerDownOn15Model(RecordingModel):
        def translate(self, text, *args, **kwargs):
            if "Paragraph number 15 " in text:
                raise RuntimeError(
                    "Too many consecutive translation failures (50). "
                    "You can resume later with --resume flag."
                )
            return super().translate(text, *args, **kwargs)

    loader1 = EPUBBookLoader(
        str(src),
        ServerDownOn15Model,
        "key",
        False,
        "simplified chinese",
        max_segment_chars=320,
    )
    loader1.model_identifier = "offline-model"
    with pytest.raises(SystemExit) as exc_info:
        loader1.make_bilingual_book()
    assert exc_info.value.code == 1

    bin_path = Path(loader1.bin_path)
    assert inspect_checkpoint(bin_path)["count"] == 14
    assert (tmp_path / "book_bilingual_temp.epub").is_file()

    # Resume finishes remaining 16 paragraphs with zero duplicates
    loader2 = EPUBBookLoader(
        str(src),
        RecordingModel,
        "key",
        True,
        "simplified chinese",
        max_segment_chars=320,
    )
    loader2.model_identifier = "offline-model"
    loader2.make_bilingual_book()
    assert len(loader2.translate_model.calls) == 16
    assert len(loader2.p_to_save) == 30


# ---------------------------------------------------------------------------
# 4. Tier / Config Fingerprint Mismatch -> Reject, Backup to .bak, Fresh Run
# ---------------------------------------------------------------------------


def test_tier_change_rejects_checkpoint_backups_to_bak_and_starts_fresh(tmp_path):
    paras_html = [
        f"<p>这是第{i + 1}段的第一句话，包含足够长的描述文本用于测试档位切换。"
        f"这是第二句话，用于确保在紧凑档位下会拆成多段，而在宽松或标准档位下分段不同。"
        f"这是第三句话，用来收束整段并确保长度超过两百字以产生不同切分方案。"
        f"这是第四句话，继续补足字符数以便标准档位和紧凑档位切法明显区分。</p>"
        for i in range(10)
    ]

    # Reference fresh compact-tier (160) output
    ref_dir = tmp_path / "ref_160"
    ref_dir.mkdir()
    build_multi_chapter_epub(ref_dir / "book.epub", {"c1.xhtml": paras_html})
    EPUBBookLoader(
        str(ref_dir / "book.epub"),
        RecordingModel,
        "key",
        False,
        "simplified chinese",
        max_segment_chars=160,
    ).make_bilingual_book()
    expected_160 = read_chapter_p_texts(ref_dir / "book_bilingual.epub")

    # Run 1: standard tier (320), interrupted after 5 paragraphs
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    src = run_dir / "book.epub"
    build_multi_chapter_epub(src, {"c1.xhtml": paras_html})

    class StopAt6Model(RecordingModel):
        def translate(self, text, *args, **kwargs):
            if "第6段" in text:
                raise KeyboardInterrupt("stop at 6")
            return super().translate(text, *args, **kwargs)

    loader1 = EPUBBookLoader(
        str(src),
        StopAt6Model,
        "key",
        False,
        "simplified chinese",
        max_segment_chars=320,
    )
    loader1.model_identifier = "offline-model"
    with pytest.raises(SystemExit):
        loader1.make_bilingual_book()

    bin_path = Path(loader1.bin_path)
    old_bin_bytes = bin_path.read_bytes()
    assert inspect_checkpoint(bin_path)["count"] == 5

    # Run 2: resume with compact tier (160) -> MUST reject old checkpoint & preserve .bak
    loader2 = EPUBBookLoader(
        str(src),
        RecordingModel,
        "key",
        True,
        "simplified chinese",
        max_segment_chars=160,
    )
    loader2.model_identifier = "offline-model"
    loader2.make_bilingual_book()

    assert loader2.checkpoint_status == "rejected_mismatch"
    assert any("max_segment_chars" in r for r in loader2.checkpoint_mismatch_reasons)
    assert all("model" not in r for r in loader2.checkpoint_mismatch_reasons)
    assert loader2.checkpoint_backup_path is not None
    assert loader2.checkpoint_backup_path.is_file()
    assert loader2.checkpoint_backup_path.name.endswith(".bak")
    assert loader2.checkpoint_backup_path.read_bytes() == old_bin_bytes

    # Output must match fresh 160-tier run (no mixed 320/160 segments)
    assert read_chapter_p_texts(run_dir / "book_bilingual.epub") == expected_160
    # All 10 paragraphs were retranslated under 160 tier
    assert len(loader2.p_to_save) == 10
    assert inspect_checkpoint(bin_path)["config_fingerprint"]["max_segment_chars"] == 160


def test_language_and_model_change_rejects_checkpoint_and_backs_up(tmp_path):
    paras_html = [f"<p>Short sentence number {i + 1}.</p>" for i in range(6)]
    src = tmp_path / "book.epub"
    build_multi_chapter_epub(src, {"c1.xhtml": paras_html}, lang="en")

    # Run 1: FakeModel / simplified chinese, completes all 6
    loader1 = EPUBBookLoader(
        str(src),
        RecordingModel,
        "key",
        False,
        "simplified chinese",
        max_segment_chars=320,
    )
    loader1.make_bilingual_book()
    bin_path = Path(loader1.bin_path)
    orig_bytes = bin_path.read_bytes()

    # Run 2: Different model AND different target language
    loader2 = EPUBBookLoader(
        str(src),
        AltRecordingModel,
        "key",
        True,
        "japanese",
        max_segment_chars=320,
    )
    loader2.make_bilingual_book()

    assert loader2.checkpoint_status == "rejected_mismatch"
    assert any("model" in r for r in loader2.checkpoint_mismatch_reasons)
    assert any("language" in r for r in loader2.checkpoint_mismatch_reasons)
    assert loader2.checkpoint_backup_path is not None
    assert loader2.checkpoint_backup_path.read_bytes() == orig_bytes
    assert len(loader2.translate_model.calls) == 6


# ---------------------------------------------------------------------------
# 5. Source Content Mutation -> source_hash Mismatch Rejects Silent Overwrite
# ---------------------------------------------------------------------------


def test_source_content_change_rejects_checkpoint_prevents_silent_overwrite(tmp_path):
    original_paras = [
        "<p>第一段原文第一句。第一段原文第二句。</p>",
        "<p>第二段旧原文第一句。第二段旧原文第二句。</p>",
        "<p>第三段原文内容。</p>",
    ]
    modified_paras = [
        "<p>第一段原文第一句。第一段原文第二句。</p>",
        "<p>第二段已修改的新原文第一句。第二段已修改的新原文第二句。</p>",
        "<p>第三段原文内容。</p>",
    ]
    src = tmp_path / "book.epub"
    build_multi_chapter_epub(src, {"c1.xhtml": original_paras})

    loader1 = EPUBBookLoader(
        str(src), RecordingModel, "key", False, "simplified chinese", max_segment_chars=12
    )
    loader1.make_bilingual_book()
    bin_path = Path(loader1.bin_path)
    old_bytes = bin_path.read_bytes()

    # Replace EPUB with modified paragraph 2 (same filename, same config)
    build_multi_chapter_epub(src, {"c1.xhtml": modified_paras})

    loader2 = EPUBBookLoader(
        str(src), RecordingModel, "key", True, "simplified chinese", max_segment_chars=12
    )
    loader2.make_bilingual_book()

    assert loader2.checkpoint_status == "rejected_mismatch"
    assert any("source_hash mismatch" in r for r in loader2.checkpoint_mismatch_reasons)
    assert loader2.checkpoint_backup_path is not None
    assert loader2.checkpoint_backup_path.read_bytes() == old_bytes

    out_texts = read_chapter_p_texts(tmp_path / "book_bilingual.epub")
    assert any("已修改的新原文" in t for t in out_texts)
    assert all("旧原文" not in t for t in out_texts)


# ---------------------------------------------------------------------------
# 6. Corrupted .bin Protection (Loader + WebUI)
# ---------------------------------------------------------------------------


def _make_corrupted_payloads() -> list[tuple[str, bytes]]:
    valid_list = pickle.dumps(["ZH：第一段", "ZH：第二段"], protocol=4)
    tampered_container = ckpt_mod.build_v2_container(
        ["ZH：第一段"],
        config_fingerprint=ckpt_mod.build_config_fingerprint(
            model="RecordingModel",
            language="simplified chinese",
            source_language=None,
            max_segment_chars=320,
        ),
    )
    tampered_container["entries"] = ["ZH：被篡改"]  # checksum now invalid
    bytes_entry_container = {
        "magic": CHECKPOINT_MAGIC,
        "schema_version": CHECKPOINT_SCHEMA_VERSION,
        "segmenter_version": SEGMENTER_VERSION,
        "config_fingerprint": {"model": "RecordingModel"},
        "epub_fingerprint": {},
        "entries": [b"raw-bytes-not-json-serializable"],
        "entry_count": 1,
        "replayed_source_hashes": {},
        "checksum": "0" * 64,
    }
    list_replayed_container = {
        "magic": CHECKPOINT_MAGIC,
        "schema_version": CHECKPOINT_SCHEMA_VERSION,
        "segmenter_version": SEGMENTER_VERSION,
        "config_fingerprint": {"model": "RecordingModel"},
        "epub_fingerprint": {},
        "entries": ["ZH：第一段"],
        "entry_count": 1,
        "replayed_source_hashes": ["not-a-dict"],
        "checksum": "0" * 64,
    }
    mixed_key_fp_container = {
        "magic": CHECKPOINT_MAGIC,
        "schema_version": CHECKPOINT_SCHEMA_VERSION,
        "segmenter_version": SEGMENTER_VERSION,
        "config_fingerprint": {"model": "RecordingModel", 1: "mixed-int-key"},
        "epub_fingerprint": {},
        "entries": ["ZH：第一段"],
        "entry_count": 1,
        "replayed_source_hashes": {},
        "checksum": "0" * 64,
    }
    return [
        ("truncated_pickle", valid_list[: max(1, len(valid_list) // 2)]),
        ("garbage_bytes", b"\x80\x04NOT_A_VALID_PICKLE_STREAM!!!"),
        ("empty_file", b""),
        ("wrong_root_dict", pickle.dumps({"unexpected": 123}, protocol=4)),
        ("wrong_root_int", pickle.dumps(42, protocol=4)),
        ("checksum_mismatch", pickle.dumps(tampered_container, protocol=4)),
        ("v2_entries_with_bytes", pickle.dumps(bytes_entry_container, protocol=4)),
        ("v2_replayed_hashes_list", pickle.dumps(list_replayed_container, protocol=4)),
        ("v2_mixed_key_fingerprint", pickle.dumps(mixed_key_fp_container, protocol=4)),
    ]


@pytest.mark.parametrize("label,bad_bytes", _make_corrupted_payloads())
def test_corrupted_bin_variants_rejected_and_original_preserved(tmp_path, label, bad_bytes):
    src = tmp_path / "book.epub"
    build_multi_chapter_epub(src, {"c1.xhtml": ["<p>第一段测试文本。</p>", "<p>第二段测试文本。</p>"]})
    bin_path = tmp_path / ".book.temp.bin"
    bin_path.write_bytes(bad_bytes)

    # Construction with resume=True must NOT crash and must preserve original file
    loader = EPUBBookLoader(
        str(src), RecordingModel, "key", True, "simplified chinese", max_segment_chars=320
    )
    assert loader.checkpoint_status == "corrupted", label
    assert loader.p_to_save == []
    assert bin_path.is_file()
    assert bin_path.read_bytes() == bad_bytes
    assert loader.checkpoint_backup_path is not None
    assert loader.checkpoint_backup_path.is_file()
    assert loader.checkpoint_backup_path.name.endswith(".bak")
    assert loader.checkpoint_backup_path.read_bytes() == bad_bytes

    # make_bilingual_book() must refuse to proceed or overwrite .temp.bin
    with pytest.raises(CheckpointCorruptedError):
        loader.make_bilingual_book()

    assert loader.translate_model.calls == []
    assert bin_path.read_bytes() == bad_bytes
    assert not (tmp_path / "book_bilingual.epub").exists()


def test_webui_corrupted_bin_blocks_silent_overwrite_and_preserves_file(tmp_path, monkeypatch):
    books_dir = tmp_path / "books"
    runs_dir = tmp_path / "runs"
    books_dir.mkdir()
    runs_dir.mkdir()
    monkeypatch.setattr(server, "BOOKS_DIR", books_dir)
    monkeypatch.setattr(server, "RUNS_DIR", runs_dir)
    monkeypatch.setattr(server, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(server, "TASK", server.TaskManager())

    book = books_dir / "sample.epub"
    build_multi_chapter_epub(book, {"c1.xhtml": ["<p>Hello world.</p>", "<p>Second line.</p>"]})

    # First verify V2 container count is read accurately (NOT container dict key count!)
    loader = EPUBBookLoader(str(book), RecordingModel, "key", False, "simplified chinese")
    loader.make_bilingual_book()
    assert server.inspect_bin(book)["status"] == "ok"
    assert server.read_bin_count(book) == 2
    assert server.book_row(book)["bin_done"] == 2
    assert server.book_row(book)["bin_corrupted"] is False

    # Now corrupt the .temp.bin
    bp = server.bin_path_for(book)
    bad_bytes = b"\x80\x04corrupted-truncated-bin"
    bp.write_bytes(bad_bytes)

    info = server.inspect_bin(book)
    assert info["status"] == "corrupted"
    assert server.read_bin_count(book) is None
    row = server.book_row(book)
    assert row["bin_done"] is None
    assert row["bin_corrupted"] is True
    assert row["bin_error"]

    # Starting a normal task (without restart=True) MUST block with 409 and preserve file + create .bak
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(
            server.TASK.start(
                {
                    "book": book.name,
                    "model_name": "offline-test",
                    "api_base": "http://127.0.0.1:11434/v1",
                }
            )
        )
    assert exc_info.value.status_code == 409
    assert bp.read_bytes() == bad_bytes
    corrupt_baks = list(books_dir.glob(".sample.epub.progress.bin.corrupt.*.bak"))
    assert len(corrupt_baks) == 1
    assert corrupt_baks[0].read_bytes() == bad_bytes

    # Also verify a malformed V2 container with non-JSON-serializable entries
    # yields corrupted status + 409 rather than unhandled TypeError (500)
    malformed_v2 = pickle.dumps(
        {
            "magic": CHECKPOINT_MAGIC,
            "schema_version": CHECKPOINT_SCHEMA_VERSION,
            "segmenter_version": SEGMENTER_VERSION,
            "config_fingerprint": {"model": "RecordingModel", 1: "mixed"},
            "epub_fingerprint": {},
            "entries": [b"bytes-entry"],
            "entry_count": 1,
            "replayed_source_hashes": ["not-a-dict"],
            "checksum": "0" * 64,
        },
        protocol=4,
    )
    bp.write_bytes(malformed_v2)
    row2 = server.book_row(book)
    assert row2["bin_done"] is None
    assert row2["bin_corrupted"] is True
    with pytest.raises(HTTPException) as exc_info2:
        asyncio.run(
            server.TASK.start(
                {
                    "book": book.name,
                    "model_name": "offline-test",
                    "api_base": "http://127.0.0.1:11434/v1",
                }
            )
        )
    assert exc_info2.value.status_code == 409
    assert bp.read_bytes() == malformed_v2


# ---------------------------------------------------------------------------
# 7. V1 Legacy Checkpoint Replay & Inline Tags / <sup> Resume
# ---------------------------------------------------------------------------


def test_v1_checkpoint_with_different_split_boundaries_replays_verbatim(tmp_path):
    """A genuine V1 checkpoint whose greedy split boundaries differ from V2 balanced-DP
    still replays verbatim without retranslation, while remaining paragraphs use V2
    and the legacy file is backed up before V2 upgrade."""
    p0 = "第一句稍微短一点。第二句也稍微短一点。第三句最后用来收尾。"
    p1 = "简短第二段。"
    p2 = "第三段是未翻译的新内容，用来验证续译继续推进。"
    src = tmp_path / "book.epub"
    build_multi_chapter_epub(src, {"c1.xhtml": [f"<p>{p0}</p>", f"<p>{p1}</p>", f"<p>{p2}</p>"]})

    # Construct genuine V1 entries with old greedy 2-way split (different from 3-way V2 at max=12)
    v2_segs = split_long_text(p0, 12)
    v1_segs = ["第一句稍微短一点。第二句也稍微短一点。", "第三句最后用来收尾。"]
    assert v1_segs != v2_segs  # Confirm boundaries truly differ from V2

    v1_checkpoint = [
        {
            "version": 1,
            "source_segments": v1_segs,
            "translations": ["旧译A", "旧译B"],
            "split_output": True,
        },
        "旧译第二段",  # Legacy bare string for unsplit paragraph
    ]
    bin_path = tmp_path / ".book.temp.bin"
    orig_v1_bytes = pickle.dumps(v1_checkpoint)
    bin_path.write_bytes(orig_v1_bytes)

    loader = EPUBBookLoader(
        str(src), RecordingModel, "key", True, "simplified chinese", max_segment_chars=12
    )
    loader.make_bilingual_book()

    # Completed paragraphs 0 and 1 were NOT retranslated
    assert all("第一句" not in c and "简短第二段" not in c for c in loader.translate_model.calls)
    assert any("第三段" in c for c in loader.translate_model.calls)

    # V1 split pairs preserved verbatim in output
    out_texts = read_chapter_p_texts(tmp_path / "book_bilingual.epub")
    assert out_texts[:6] == [
        v1_segs[0],
        "旧译A",
        v1_segs[1],
        "旧译B",
        p1,
        "旧译第二段",
    ]
    # Pre-migration backup of the original V1 file was created before upgrading to V2
    pre_v2_baks = list(tmp_path.glob(".book.temp.bin.pre-v2.*.bak"))
    assert len(pre_v2_baks) == 1
    assert pre_v2_baks[0].read_bytes() == orig_v1_bytes
    assert inspect_checkpoint(bin_path)["format"] == "v2_container"


def test_v1_checkpoint_with_altered_source_rejected(tmp_path):
    src = tmp_path / "book.epub"
    build_multi_chapter_epub(src, {"c1.xhtml": ["<p>已经完全改写的新正文句子。另一句新正文。</p>"]})

    stale_v1 = [
        {
            "version": 1,
            "source_segments": ["旧书的第一句。", "旧书的第二句。"],
            "translations": ["旧译1", "旧译2"],
            "split_output": True,
        }
    ]
    bin_path = tmp_path / ".book.temp.bin"
    stale_bytes = pickle.dumps(stale_v1)
    bin_path.write_bytes(stale_bytes)

    loader = EPUBBookLoader(
        str(src), RecordingModel, "key", True, "simplified chinese", max_segment_chars=12
    )
    loader.make_bilingual_book()

    assert loader.checkpoint_status == "rejected_mismatch"
    assert loader.checkpoint_backup_path is not None
    assert loader.checkpoint_backup_path.read_bytes() == stale_bytes
    out_texts = read_chapter_p_texts(tmp_path / "book_bilingual.epub")
    assert all("旧书" not in t and "旧译" not in t for t in out_texts)
    assert any("已经完全改写" in t for t in out_texts)


def test_v2_resume_with_inline_em_and_sup_paragraphs(tmp_path):
    paras_html = [
        "<p>第一句包含<em>斜体强调</em>内容。第二句紧随其后完成段落。</p>",
        "<p>带脚注的第一句内容。<sup>注1</sup>带脚注的第二句内容。</p>",
        "<p>最后一段待续译的正文。</p>",
    ]
    src = tmp_path / "book.epub"
    build_multi_chapter_epub(src, {"c1.xhtml": paras_html})

    class StopAt3Model(RecordingModel):
        def translate(self, text, *args, **kwargs):
            if "最后一段" in text:
                raise KeyboardInterrupt("stop before p3")
            return super().translate(text, *args, **kwargs)

    loader1 = EPUBBookLoader(
        str(src), StopAt3Model, "key", False, "simplified chinese", max_segment_chars=14
    )
    loader1.model_identifier = "offline-model"
    with pytest.raises(SystemExit):
        loader1.make_bilingual_book()
    assert inspect_checkpoint(Path(loader1.bin_path))["count"] == 2

    loader2 = EPUBBookLoader(
        str(src), RecordingModel, "key", True, "simplified chinese", max_segment_chars=14
    )
    loader2.model_identifier = "offline-model"
    loader2.make_bilingual_book()
    assert loader2.checkpoint_status == "loaded"
    assert loader2.translate_model.calls == ["最后一段待续译的正文。"]
    out_texts = read_chapter_p_texts(tmp_path / "book_bilingual.epub")
    assert any("斜体强调" in t for t in out_texts)
    assert any("注1" in t for t in out_texts)


# ---------------------------------------------------------------------------
# 8. Safe Migration Commit & Rollback + Windows Replace Retry
# ---------------------------------------------------------------------------


def test_migration_failure_preserves_backup_and_original_checkpoint(tmp_path, monkeypatch):
    cp = tmp_path / ".book.temp.bin"
    legacy_entries = ["ZH：第一段", "ZH：第二段"]
    legacy_bytes = pickle.dumps(legacy_entries)
    cp.write_bytes(legacy_bytes)

    real_replace = ckpt_mod.atomic_replace_with_retry
    fail_once = {"armed": True}

    def flaky_replace(src: Path, dst: Path, **kwargs):
        # Fail only on committing the final checkpoint target, not on backup writes
        if dst == cp and fail_once["armed"]:
            fail_once["armed"] = False
            # Simulate partial damage to target before raising so rollback is also exercised
            cp.unlink(missing_ok=True)
            raise OSError("simulated disk commit failure")
        return real_replace(src, dst, **kwargs)

    monkeypatch.setattr(ckpt_mod, "atomic_replace_with_retry", flaky_replace)

    fp = ckpt_mod.build_config_fingerprint(
        model="RecordingModel",
        language="simplified chinese",
        source_language=None,
        max_segment_chars=320,
    )
    with pytest.raises(OSError, match="simulated disk commit failure"):
        save_checkpoint_safely(cp, legacy_entries + ["ZH：第三段"], config_fingerprint=fp)

    # Backup was created BEFORE commit, temp file cleaned up, original state restored!
    pre_v2_baks = list(tmp_path.glob(".book.temp.bin.pre-v2.*.bak"))
    assert len(pre_v2_baks) == 1
    assert pre_v2_baks[0].read_bytes() == legacy_bytes
    assert not (tmp_path / ".book.temp.bin.tmp").exists()
    assert cp.is_file()
    assert cp.read_bytes() == legacy_bytes


def test_atomic_replace_retries_transient_permission_error(tmp_path, monkeypatch):
    src = tmp_path / "a.tmp"
    dst = tmp_path / "a.bin"
    src.write_bytes(b"new-content")
    dst.write_bytes(b"old-content")

    attempts = {"n": 0}
    real_os_replace = ckpt_mod.os.replace

    def flaky_os_replace(s, d):
        attempts["n"] += 1
        if attempts["n"] <= 2:
            raise PermissionError("simulated Windows concurrent reader lock")
        return real_os_replace(s, d)

    monkeypatch.setattr(ckpt_mod.os, "replace", flaky_os_replace)
    ckpt_mod.atomic_replace_with_retry(src, dst, max_attempts=5, base_delay=0.001)
    assert attempts["n"] == 3
    assert dst.read_bytes() == b"new-content"
    assert not src.exists()


# ---------------------------------------------------------------------------
# 9. _save_temp_book() Repeated Saves Across >400 Split Paragraphs + Filter
# ---------------------------------------------------------------------------


def test_repeated_temp_saves_with_split_paragraphs_and_chapter_filter(tmp_path):
    """Regression for CKP-02: >400 split paragraphs trigger _save_temp_book() at
    200 and 400. Second save must NOT double-count split paragraphs or misalign
    translations, and exclude_filelist must be respected identically to process_item."""
    n = 410
    c1_html = [
        f"<p>第{i + 1}段首句测试切段对齐。第{i + 1}段尾句用于验证保存点不漂移。</p>"
        for i in range(n)
    ]
    c2_html = ["<p>排除章节原文，绝不应被翻译或计入进度。</p>"]
    src = tmp_path / "book.epub"
    build_multi_chapter_epub(src, {"c1.xhtml": c1_html, "c2.xhtml": c2_html})

    loader = EPUBBookLoader(
        str(src),
        RecordingModel,
        "key",
        False,
        "simplified chinese",
        max_segment_chars=14,
    )
    loader.exclude_filelist = "c2.xhtml"
    loader.make_bilingual_book()

    temp_path = tmp_path / "book_bilingual_temp.epub"
    assert temp_path.is_file()

    # Excluded chapter stayed completely untouched
    c2_temp = read_chapter_p_texts(temp_path, "c2.xhtml")
    assert c2_temp == ["排除章节原文，绝不应被翻译或计入进度。"]

    # Last temp save occurred at paragraph 400: paragraphs 0..399 strictly aligned,
    # especially across the 200-paragraph boundary (198..205) and near 400 (395..399)!
    temp_pairs = read_bilingual_pairs(temp_path, "c1.xhtml")
    expected_pairs_400 = [
        (seg, f"ZH：{seg}")
        for h in c1_html[:400]
        for seg in split_long_text(BeautifulSoup(h, "html.parser").find("p").get_text(), 14)
    ]
    assert len(temp_pairs) == len(expected_pairs_400)
    assert temp_pairs == expected_pairs_400

    # Tail 10 untranslated paragraphs preserved in temp book
    all_temp_p = read_chapter_p_texts(temp_path, "c1.xhtml")
    tail_expected = [
        BeautifulSoup(h, "html.parser").find("p").get_text() for h in c1_html[400:]
    ]
    assert all_temp_p[-10:] == tail_expected


# ---------------------------------------------------------------------------
# 10. Context Backfill on Resume + Legacy Recovery Script Guard
# ---------------------------------------------------------------------------


def test_resume_replay_backfills_context_window(tmp_path):
    paras_html = [f"<p>Context paragraph {i + 1}.</p>" for i in range(6)]
    src = tmp_path / "book.epub"
    build_multi_chapter_epub(src, {"c1.xhtml": paras_html}, lang="en")

    class StopAt5Model(RecordingModel):
        def translate(self, text, *args, **kwargs):
            if "Context paragraph 5" in text:
                raise KeyboardInterrupt("stop at 5")
            return super().translate(text, *args, **kwargs)

    loader1 = EPUBBookLoader(
        str(src),
        StopAt5Model,
        "key",
        False,
        "simplified chinese",
        context_flag=True,
        context_paragraph_limit=3,
    )
    with pytest.raises(SystemExit):
        loader1.make_bilingual_book()

    captured_ctx_before_p5: dict[str, list[str]] = {}

    class InspectContextModel(RecordingModel):
        def translate(self, text, *args, **kwargs):
            if "Context paragraph 5" in text:
                captured_ctx_before_p5["src"] = list(self.context_list)
                captured_ctx_before_p5["tr"] = list(self.context_translated_list)
            return super().translate(text, *args, **kwargs)

    # Note: model class must match saved config_fingerprint; align via model_identifier
    loader1_fp = inspect_checkpoint(Path(loader1.bin_path))["config_fingerprint"]
    loader2 = EPUBBookLoader(
        str(src),
        InspectContextModel,
        "key",
        True,
        "simplified chinese",
        context_flag=True,
        context_paragraph_limit=3,
    )
    loader2.model_identifier = loader1_fp["model"]
    loader2.make_bilingual_book()

    assert captured_ctx_before_p5["src"] == [
        "Context paragraph 2.",
        "Context paragraph 3.",
        "Context paragraph 4.",
    ]
    assert captured_ctx_before_p5["tr"] == [
        "ZH：Context paragraph 2.",
        "ZH：Context paragraph 3.",
        "ZH：Context paragraph 4.",
    ]


def test_legacy_recovery_scripts_refuse_modern_wrapper_layout(tmp_path):
    import extract_progress
    import recover_progress

    src = tmp_path / "book.epub"
    build_multi_chapter_epub(src, {"c1.xhtml": ["<p>第一段测试。</p>", "<p>第二段测试。</p>"]})
    loader = EPUBBookLoader(str(src), RecordingModel, "key", False, "simplified chinese")
    loader.make_bilingual_book()
    bilingual = tmp_path / "book_bilingual.epub"

    assert recover_progress._has_modern_bilingual_wrappers(str(bilingual)) is True
    with pytest.raises(RuntimeError, match="bilingual-source"):
        extract_progress.extract_and_clean(bilingual)
