from functools import partial
from zipfile import ZipFile

import numpy as np
import pytest
from lxml import etree

from book_maker import auto_alignment as align, auto_merge, epub_merge as epub
from book_maker.bilingual_outputs import classify_bilingual_output
from test_epub_merge import ONE, TWO, make_book

ENGLISH = (
    "The caretaker lowered the lamp and waited beside the door.",
    "The orchestra began to play while the audience settled into their seats.",
    "The wind scattered the documents across the empty courtyard.",
    "The gardener painted his greenhouse a bright shade of green.",
    "The abandoned station reappeared at the end of the valley.",
    "The physician recorded the result after the patient finished the test.",
)
CHINESE = (
    "看门人把灯放低，站在门旁等候。",
    "观众陆续落座，乐团奏响了音乐。",
    "一阵风把文件吹散在空荡荡的院子里。",
    "园丁把他的温室刷成了亮绿色。",
    "那座废弃车站又出现在山谷尽头。",
    "病人做完检查，医生把结果记了下来。",
)


def encoder(texts):
    rows = []
    for value in texts:
        concepts = {i for i, pair in enumerate(zip(ENGLISH, CHINESE)) if any(part in value for part in pair)}
        row = np.zeros(len(ENGLISH)+1, dtype=np.float32)
        for i in concepts or {len(ENGLISH)}:
            row[i] = 1.
        rows.append(row / np.linalg.norm(row))
    return np.asarray(rows)


def make_units(values):
    return [align.Unit("chapter", i+1, text, "paragraph", 0, 0) for i, text in enumerate(values)]


def test_reorders_local_ranges_without_reusing_reference_ids():
    left = make_units(ENGLISH[:5])
    right = make_units([CHINESE[1], CHINESE[0], CHINESE[2], CHINESE[4]])
    search = align.Search(left, right, encoder, "e5")
    ordered = search.align()
    assert len(ordered) == 3
    repaired = search.repair(ordered)
    assert [(pair.source, pair.target) for pair in repaired] == [(0, 1), (1, 0), (2, 2), (4, 3)]
    assert search.issues["local_reorder"] == 1
    assert sum(pair.method == "search" for pair in repaired) == 1


def test_duplicated_candidate_is_reported_and_not_reused_twice():
    search = align.Search(make_units(ENGLISH[:4]),
                          make_units([CHINESE[0], CHINESE[1], CHINESE[1], CHINESE[3]]), encoder, "e5")
    repaired = search.repair(search.align())
    assert [(pair.source, pair.target) for pair in repaired] == [(0, 0), (3, 3)]
    assert search.issues["duplicate_candidates"] == 1


def test_multito_multi_and_missing_detail_detection():
    search = align.Search(make_units(ENGLISH[:2]), make_units(CHINESE[:2]), encoder, "labse")
    # A 2:2 bead is admissible when each constituent has semantic coverage.
    assert search.pair(0, 0, 2, 2).source_count == 2
    assert search.pair(0, 0, 2, 1) is None
    source = [align.Unit("ch", 1, ENGLISH[0] + " Then they waited 27 minutes.", "paragraph", 0, 0)]
    partial_match = align.Search(source, make_units(CHINESE[:1]), encoder, "e5")
    assert partial_match.pair(0, 0, 1, 1) is None


def test_partial_paragraph_restores_only_missing_text_and_preserves_epub(tmp_path):
    source, translation = tmp_path / "source.epub", tmp_path / "translation.epub"
    make_book(source, (
        f'<p id="original">{ENGLISH[0]} {ENGLISH[1]} {ENGLISH[2]}</p>'
        f'<ul><li id="item">{ENGLISH[3]}</li></ul>'
        '<p>Refer to the <a epub:type="noteref" href="two.xhtml#foot">note.</a></p>',
        f'<aside epub:type="footnote" id="foot"><p>{ENGLISH[5]}</p></aside>',
    ))
    make_book(translation, (
        f'<p>{CHINESE[0]}{CHINESE[2]}</p><ul><li>{CHINESE[3]}</li></ul>',
        f'<aside epub:type="footnote"><p>{CHINESE[5]}</p></aside>',
    ), "zh")
    state = {"plan": [([0], [0]), ([1], [1])], "completed": []}
    request = dict(source_revision=epub.revision(source), translation_revision=epub.revision(translation),
                   embedding="e5", granularity="paragraph", chapter_limit=0)
    translated = []

    def fill(units):
        values = {}
        for unit in units:
            translated.append(unit.original)
            if unit.original == ENGLISH[1]:
                values[unit.key] = CHINESE[1]
        return values

    run = partial(auto_merge.merge_books, source, translation, request, encoder, state,
                  lambda *_: None, translator=fill, run_id="controlled")
    result = run()
    assert result["report"]["source_blocks"] == 4
    assert result["report"]["translated_blocks"] == 1
    assert result["report"]["original_only_blocks"] == 1
    assert result["report"]["manual_interventions"] == 0
    assert ENGLISH[0] not in translated and ENGLISH[1] in translated
    # A restarted worker rebuilds the result solely from stable checkpoints.
    before = translated[:]
    assert run()["name"] == result["name"]
    assert translated == before

    with ZipFile(source) as original, ZipFile(tmp_path / result["path"]) as output:
        assert original.read("OPS/navigation.xhtml") == output.read("OPS/navigation.xhtml")
        assert original.read("OPS/book.opf") == output.read("OPS/book.opf")
        body = etree.fromstring(output.read(ONE))
        translation_text = body.xpath('//*[contains(@class,"bilingual-translation")]//text()')
        assert "".join(translation_text) == "".join(CHINESE[i] for i in (0, 1, 2, 3))
        assert body.xpath('//*[@id="item"]/*[@class="bilingual-translation"]')
        assert body.xpath('//*[@href="two.xhtml#foot"]')
        assert etree.fromstring(output.read(TWO)).xpath('//*[@id="foot"]')
        assert body.xpath('//*[@id="original"]/text()') == [f"{ENGLISH[0]} {ENGLISH[1]} {ENGLISH[2]}"]


def test_all_unresolved_exports_a_valid_copy_without_model_as_fallback(tmp_path):
    source, translation = tmp_path / "source.epub", tmp_path / "translation.epub"
    make_book(source, (f"<p>{ENGLISH[0]}</p>", f"<p>{ENGLISH[1]}</p>"))
    make_book(translation, ("<p>完全无关的一段中文。</p>", "<p>还有另一段。</p>"), "zh")
    request = dict(source_revision=epub.revision(source), translation_revision=epub.revision(translation),
                   embedding="e5", granularity="paragraph", chapter_limit=0)
    state = {"plan": [([0], []), ([1], [])], "completed": []}

    def unexpected(_):
        pytest.fail("Chapter mismatch must not be silently replaced with all-new translation")

    result = auto_merge.merge_books(source, translation, request, encoder, state, lambda *_: None,
                                    translator=unexpected, run_id="unmatched")
    assert result["report"]["issues"]["unmatched_chapters"] == 2
    assert result["report"]["original_only_blocks"] == 2
    assert result["report"]["epub_valid"]
    with ZipFile(source) as a, ZipFile(tmp_path / result["name"]) as b:
        assert [a.read(member) for member in a.namelist()] == [b.read(member) for member in b.namelist()]


def test_short_chapters_sample_both_editions_without_matching_unrelated_text(tmp_path):
    source, target = tmp_path / "short.en.epub", tmp_path / "short.zh.epub"
    left = ("A quiet room.", "Rain tapped gently at the library window.", "The old map.")
    right = ("安静的房间。", "雨点轻轻敲打图书馆的窗户。", "旧地图。")
    make_book(source, ("".join(f"<p>{line}</p>" for line in left), f"<p>{ENGLISH[1]}</p>"))
    make_book(target, ("".join(f"<p>{line}</p>" for line in right), f"<p>{CHINESE[2]}</p>"), "zh")

    concepts = dict(zip(left + right + (ENGLISH[1], CHINESE[2]), [0, 1, 2, 0, 1, 2, 3, 4]))

    def short_encoder(texts):
        return np.eye(6)[[concepts.get(text, 5) for text in texts]]

    with ZipFile(source) as original, ZipFile(target) as translated:
        left_toc, right_toc = map(auto_merge._toc_titles, (original, translated))
        originals = auto_merge._body_chapters(original, False, left_toc)
        translations = auto_merge._body_chapters(translated, True, right_toc)
        assert auto_merge._signature(originals[0]) == list(left)
        assert auto_merge._signature(translations[0]) == list(right)
        assert auto_merge.chapter_ranges(originals, translations, left_toc, right_toc,
                                         short_encoder, "e5") == [(0, 0, 1, 1)]


def test_web_job_state_persists_and_resumes_without_book_text_in_status(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from webui import server
    from book_maker import reference_align

    source, target = tmp_path / "a.epub", tmp_path / "b.epub"
    make_book(source, (f"<p>{ENGLISH[0]}</p>", f"<p>{ENGLISH[1]}</p>"))
    make_book(target, (f"<p>{CHINESE[0]}</p>", f"<p>{CHINESE[1]}</p>"), "zh")
    monkeypatch.setattr(server, "BOOKS_DIR", tmp_path)
    monkeypatch.setattr(server, "_auto_embedding_available", lambda _: True)
    monkeypatch.setattr(server, "_auto_merge_model", lambda _: None)
    monkeypatch.setattr(reference_align, "vectors", lambda _, texts, **kw: encoder(texts))
    with TestClient(server.app) as client:
        start = {
            "source": source.name, "translation": target.name,
            "source_revision": epub.revision(source), "translation_revision": epub.revision(target),
            "mode": "fast", "chapter_limit": 1, "job_id": "a" * 32,
        }
        response = client.post("/api/book-merge/auto/start", json=start)
        assert response.status_code == 202
        job = response.json()["job_id"]
        assert job == start["job_id"]
        status = client.get("/api/book-merge/auto/status", params={"job_id": job}).json()
        assert status["status"] == "completed"
        assert status["result"]["report"]["reused_blocks"] == 1
        assert classify_bilingual_output(status["result"]["name"]) == {
            "edition": "canonical", "locale": None, "layout": True, "src_stem": "a",
        }
        assert status["result"]["name"] in {row["name"] for row in client.get("/api/outputs").json()}
        assert "checkpoint" not in status and ENGLISH[0] not in str(status)
        repeated = client.post("/api/book-merge/auto/start", json=start)
        assert repeated.status_code == 202 and repeated.json() == status
        conflict = client.post("/api/book-merge/auto/start", json={**start, "chapter_limit": 2})
        assert conflict.status_code == 409
        invalid = client.post("/api/book-merge/auto/start", json={**start, "job_id": "../wrong"})
        assert invalid.status_code == 422
        file = server._auto_merge_file(job)
        state = server._auto_merge_state(file)
        state.update(status="running")
        state.pop("result")
        server._save_auto_merge(file, state)
        assert client.get("/api/book-merge/auto/status", params={"job_id": job}).json()["status"] == "paused"
        assert client.post("/api/book-merge/auto/resume", json={"job_id": job}).status_code == 202
        assert client.get("/api/book-merge/auto/status", params={"job_id": job}).json()["status"] == "completed"


def test_starting_same_job_while_queued_keeps_one_background_task(tmp_path, monkeypatch):
    from fastapi import BackgroundTasks
    from webui import server

    monkeypatch.setattr(server, "BOOKS_DIR", tmp_path)
    monkeypatch.setattr(server, "_AUTO_MERGE_RUNNING", set())
    monkeypatch.setattr(server, "_merge_inputs", lambda _: (tmp_path / "a.epub", tmp_path / "b.epub"))
    monkeypatch.setattr(server, "_auto_embedding_available", lambda _: True)
    monkeypatch.setattr(server, "_auto_merge_model", lambda _: None)
    payload = server.AutoMergeStartPayload(
        source="a.epub", translation="b.epub", source_revision="a",
        translation_revision="b", job_id="e" * 32,
    )
    first, again = BackgroundTasks(), BackgroundTasks()
    started = server.start_auto_merge(payload, first)
    assert started["status"] == "running"
    assert server.auto_merge_status(payload.job_id) == started
    assert server.start_auto_merge(payload, again) == started
    assert len(first.tasks) == 1 and not again.tasks


def test_only_selected_cloud_profile_is_resolved(monkeypatch):
    from webui import server

    def broken_auto_default():
        pytest.fail("Explicit cloud selection must resolve only the selected profile")

    monkeypatch.setattr(server, "local_model_state", lambda **_: broken_auto_default())
    monkeypatch.setattr(server, "_load_cloud_profiles", lambda: {"profiles": [
        {"id": "cloud-a", "name": "A", "api_base": "https://example.test/v1", "model_name": "A",
         "api_style": "openai", "api_key": "mock-a"},
        {"id": "cloud-b", "name": "B", "api_base": "https://example.test/anthropic", "model_name": "B",
         "api_style": "anthropic", "api_key": "mock-b"},
    ]})
    payload = server.AutoMergePayload(
        source="en.epub", translation="zh.epub",
        source_revision="original", translation_revision="reference", cloud_profile="cloud-b",
    )
    assert server._auto_merge_model(payload)["model_name"] == "B"
    assert server._auto_merge_model(payload)["cloud"]


def test_review_discards_out_of_window_and_overlapping_model_assignments():
    class Reviewer:
        def window(self, source, target, left, right):
            return left, right

        def pairs(self, source, target, left, right):
            return [[0, 0, 101, 101], [0, 0, 0, 0], [1, 1, 0, 0], [1, 1, 1, 1]]

    search = align.Search(make_units(ENGLISH[:2]), make_units(CHINESE[:2]), encoder, "e5")
    # Make the normal similarity too weak for reuse but acceptable as
    # independent corroboration after a model confirms the candidate.
    search.scores[0, 0] = .83
    search.scores[1, 1] = .83
    result = search.repair(search.align(), Reviewer())
    assert [(r.source, r.target, r.method) for r in result] == [(0, 0, "llm"), (1, 1, "llm")]


def test_code_listing_is_never_sent_for_retranslation(tmp_path):
    source, translation = tmp_path / "source.epub", tmp_path / "translation.epub"
    snippet = '<pre><code>git status --short</code></pre>'
    make_book(source, (f'<p>{ENGLISH[0]}</p>{snippet}', f'<p>{ENGLISH[1]}</p>'))
    make_book(translation, (f'<p>{CHINESE[0]}</p>{snippet}', f'<p>{CHINESE[1]}</p>'), "zh")
    state = {"plan": [([0], [0])], "completed": []}
    request = dict(source_revision=epub.revision(source), translation_revision=epub.revision(translation),
                   embedding="e5", granularity="paragraph", chapter_limit=1)

    def unexpected(_):
        pytest.fail("Verbatim code is excluded from translation gaps")

    result = auto_merge.merge_books(source, translation, request, encoder, state, lambda *_: None,
                                    translator=unexpected, run_id="code")
    assert result["report"]["unit_origins"]["verbatim"] == 1
    assert "missing_units" not in result["report"]["issues"]
    with ZipFile(tmp_path / result["path"]) as book:
        content = etree.fromstring(book.read(ONE))
        assert content.find(".//{*}pre/{*}code").text == "git status --short"


def test_quality_mode_handles_iso639_2_languages_and_unwrappable_blocks(tmp_path):
    source, translation = tmp_path / "source.epub", tmp_path / "translation.epub"
    make_book(source, (
        f'<p>{ENGLISH[0]}</p><details><p>{ENGLISH[1]}</p></details>',
        f'<p>{ENGLISH[2]}</p>',
    ), "eng")
    make_book(translation, (
        f'<p>{CHINESE[0]}</p><p>{CHINESE[1]}</p>',
        f'<p>{CHINESE[2]}</p>',
    ), "zho")
    state = {"plan": [([0], [0])], "completed": []}
    request = dict(source_revision=epub.revision(source), translation_revision=epub.revision(translation),
                   embedding="e5", mode="quality", granularity="paragraph", chapter_limit=1)
    result = auto_merge.merge_books(source, translation, request, encoder, state, lambda *_: None,
                                    run_id="0123456789abcdef0123456789abcdef")
    assert result["report"]["reused_blocks"] == 1
    assert result["report"]["issues"]["unsupported_layout_blocks"] == 1
    assert classify_bilingual_output(result["name"])["layout"] is True


def test_rejected_frame_pair_is_not_reaccepted_despite_score_difference():
    class RejectOnceThenPropose:
        def __init__(self):
            self.calls = 0

        def window(self, source, target, left, right):
            return left, right

        def pairs(self, source, target, left, right):
            self.calls += 1
            return [] if self.calls == 1 else [[0, 1, 0, 1]]

    search = align.Search(make_units(ENGLISH[:2]), make_units(CHINESE[:2]), encoder, "e5")
    # Simulate a framed pair whose rounded paragraph score differs from unit-level pair score.
    framed_pair = align.Pair(0, 0, 2, 2, 0.875, "embedding")
    repaired = search.repair([framed_pair], RejectOnceThenPropose())
    assert search.issues["review_rejected_pairs"] == 1
    assert all((p.source, p.target, p.source_count, p.target_count) != (0, 0, 2, 2) for p in repaired)
