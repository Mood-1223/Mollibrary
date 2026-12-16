"""Offline unit tests for the pure functions in ``book_maker.glossary``.

No network, no translator, no subprocess — just JSON repair, dedup / merge,
case-insensitive word-boundary matching, prompt formatting and the terms-file
round trip.
"""

import json
import sys
from pathlib import Path

# make the repo root importable regardless of how pytest is invoked
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from book_maker import glossary
from book_maker.glossary import (
    GLOSSARY_BLOCK_MAX_CHARS,
    MAX_TERMS,
    MAX_TERMS_PER_REQUEST,
    format_glossary_block,
    load_terms,
    merge_terms,
    parse_terms_json,
    save_terms,
    select_terms,
    term_appears,
    terms_path_for,
)


# ---------------------------------------------------------------------------
# parse_terms_json
# ---------------------------------------------------------------------------


def test_parse_terms_json_plain_array():
    raw = '[{"src": "Alice", "dst": "爱丽丝"}, {"src": "Queen", "dst": "女王"}]'
    assert parse_terms_json(raw) == [
        {"src": "Alice", "dst": "爱丽丝"},
        {"src": "Queen", "dst": "女王"},
    ]


def test_parse_terms_json_with_code_fence():
    raw = '```json\n[{"src": "Alice", "dst": "爱丽丝", "note": "人物"}]\n```'
    terms = parse_terms_json(raw)
    assert terms == [{"src": "Alice", "dst": "爱丽丝", "note": "人物"}]


def test_parse_terms_json_fence_without_language_tag():
    raw = '```\n[{"src": "Wonderland", "dst": "仙境"}]\n```'
    assert parse_terms_json(raw) == [{"src": "Wonderland", "dst": "仙境"}]


def test_parse_terms_json_surrounding_prose():
    raw = (
        "Here are the terms I found:\n"
        '[{"src": "White Rabbit", "dst": "白兔"}]\n'
        "Hope that helps!"
    )
    assert parse_terms_json(raw) == [{"src": "White Rabbit", "dst": "白兔"}]


def test_parse_terms_json_garbage_returns_empty():
    assert parse_terms_json("no json here at all") == []
    assert parse_terms_json("[this is not valid json]") == []
    assert parse_terms_json("") == []
    assert parse_terms_json(None) == []
    assert parse_terms_json('{"src": "not a list"}') == []


def test_parse_terms_json_drops_invalid_and_dedupes():
    raw = json.dumps(
        [
            {"src": "Alice", "dst": "爱丽丝"},
            {"src": "alice", "dst": "OTHER"},  # case-insensitive duplicate
            {"src": "NoDst"},  # missing dst -> dropped
            {"src": "  ", "dst": "空白"},  # blank src -> dropped
            "not a dict",  # wrong type -> dropped
        ]
    )
    assert parse_terms_json(raw) == [{"src": "Alice", "dst": "爱丽丝"}]


# ---------------------------------------------------------------------------
# merge_terms
# ---------------------------------------------------------------------------


def test_merge_terms_dedup_case_insensitive():
    merged = merge_terms(
        [{"src": "Alice", "dst": "爱丽丝"}],
        [{"src": "alice", "dst": "爱丽丝"}, {"src": "Queen", "dst": "女王"}],
    )
    srcs = [t["src"] for t in merged]
    assert srcs.count("Alice") == 1
    assert "Queen" in srcs


def test_merge_terms_existing_translation_wins():
    merged = merge_terms(
        [{"src": "Alice", "dst": "爱丽丝"}],
        [{"src": "alice", "dst": "爱丽斯(新)"}],
    )
    assert len(merged) == 1
    assert merged[0]["dst"] == "爱丽丝"  # existing dst kept


def test_merge_terms_count_accumulates():
    merged = merge_terms(
        [{"src": "Alice", "dst": "爱丽丝", "count": 5}],
        [{"src": "alice", "dst": "x", "count": 3}],
    )
    assert merged[0]["count"] == 8
    assert merged[0]["dst"] == "爱丽丝"


def test_merge_terms_new_entries_default_count_one():
    merged = merge_terms([], [{"src": "Queen", "dst": "女王"}])
    assert merged[0]["count"] == 1


def test_merge_terms_cap_truncates():
    new = [{"src": f"Term{i}", "dst": f"译{i}"} for i in range(MAX_TERMS + 50)]
    merged = merge_terms([], new, cap=MAX_TERMS)
    assert len(merged) == MAX_TERMS


# ---------------------------------------------------------------------------
# term_appears / select_terms
# ---------------------------------------------------------------------------


def test_term_appears_case_insensitive():
    assert term_appears("Alice", "then alice spoke")
    assert term_appears("alice", "ALICE walked")


def test_term_appears_ascii_word_boundary_no_false_hit():
    # the short term "in" must NOT match inside "interesting"
    assert not term_appears("in", "this is interesting")
    assert not term_appears("in", "interest")
    # ... but DOES match as a standalone word
    assert term_appears("in", "in the garden")
    assert term_appears("Queen", "the Queen smiled")
    assert not term_appears("Queen", "the Queens gambit")


def test_term_appears_cjk_substring():
    assert term_appears("爱丽丝", "然后爱丽丝走进了花园")
    assert not term_appears("爱丽丝", "这里没有那个名字")


def test_select_terms_matches_and_caps():
    terms = [
        {"src": "Alice", "dst": "爱丽丝", "count": 10},
        {"src": "Queen", "dst": "女王", "count": 4},
        {"src": "Wonderland", "dst": "仙境", "count": 7},
        {"src": "Absent", "dst": "缺席", "count": 99},  # not in text
    ]
    text = "Alice met the Queen in Wonderland."
    selected = select_terms(terms, text)
    srcs = [t["src"] for t in selected]
    assert "Absent" not in srcs
    assert set(srcs) == {"Alice", "Wonderland", "Queen"}
    # sorted by count descending
    assert srcs == ["Alice", "Wonderland", "Queen"]


def test_select_terms_respects_max_terms_cap():
    terms = [
        {"src": f"name{i}", "dst": f"译{i}", "count": i}
        for i in range(1, 30)
    ]
    text = " ".join(f"name{i}" for i in range(1, 30))
    selected = select_terms(terms, text)
    assert len(selected) == MAX_TERMS_PER_REQUEST
    # highest counts win the capped slots
    assert selected[0]["src"] == "name29"


def test_select_terms_empty_inputs():
    assert select_terms([], "anything") == []
    assert select_terms([{"src": "Alice", "dst": "x"}], "") == []


# ---------------------------------------------------------------------------
# format_glossary_block
# ---------------------------------------------------------------------------


def test_format_glossary_block_empty_returns_empty_string():
    assert format_glossary_block([]) == ""
    assert format_glossary_block(None) == ""


def test_format_glossary_block_contains_pairs():
    block = format_glossary_block(
        [{"src": "Alice", "dst": "爱丽丝"}, {"src": "Queen", "dst": "女王"}]
    )
    assert "Alice→爱丽丝" in block
    assert "Queen→女王" in block


def test_format_glossary_block_length_capped():
    many = [{"src": f"LongSourceTerm{i}" * 5, "dst": f"很长的译文{i}" * 5} for i in range(200)]
    block = format_glossary_block(many)
    assert len(block) <= GLOSSARY_BLOCK_MAX_CHARS


# ---------------------------------------------------------------------------
# load_terms / save_terms IO
# ---------------------------------------------------------------------------


def test_terms_path_for():
    p = terms_path_for("/some/dir/animal_farm.epub")
    assert p == Path("/some/dir/.animal_farm.epub.glossary.json")


def test_load_terms_missing_file_returns_empty(tmp_path):
    assert load_terms(tmp_path / "does_not_exist.json") == []


def test_load_terms_corrupt_file_returns_empty(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{ this is not valid json", encoding="utf-8")
    assert load_terms(bad) == []


def test_load_terms_unknown_version_returns_empty(tmp_path):
    p = tmp_path / "v.json"
    p.write_text(
        json.dumps({"version": 999, "terms": [{"src": "A", "dst": "甲"}]}),
        encoding="utf-8",
    )
    assert load_terms(p) == []


def test_load_terms_non_dict_and_bad_terms_tolerated(tmp_path):
    p = tmp_path / "list.json"
    p.write_text(json.dumps([1, 2, 3]), encoding="utf-8")
    assert load_terms(p) == []

    p2 = tmp_path / "noterms.json"
    p2.write_text(json.dumps({"version": 1}), encoding="utf-8")
    assert load_terms(p2) == []


def test_save_load_roundtrip(tmp_path):
    path = tmp_path / ".book.terms.json"
    terms = [
        {"src": "Alice", "dst": "爱丽丝", "note": "人物", "count": 3},
        {"src": "Wonderland", "dst": "仙境"},
    ]
    save_terms(path, "book.epub", "simplified chinese", terms, source="prescan")
    loaded = load_terms(path)
    assert loaded == [
        {"src": "Alice", "dst": "爱丽丝", "note": "人物", "count": 3},
        {"src": "Wonderland", "dst": "仙境"},
    ]


def test_save_terms_normalizes_and_dedupes(tmp_path):
    path = tmp_path / ".book.terms.json"
    save_terms(
        path,
        "book.epub",
        "zh",
        [
            {"src": "Alice", "dst": "爱丽丝"},
            {"src": "alice ", "dst": "duplicate"},  # dup by src.lower()
            {"src": "NoDestination"},  # dropped
        ],
    )
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["version"] == 1
    assert data["source"] == "prescan"
    assert len(data["terms"]) == 1
    assert data["terms"][0]["dst"] == "爱丽丝"
