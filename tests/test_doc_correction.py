"""Tests for the correction / review / proofread layer (agent D, phase 3 backend).

**Offline by construction:** every LLM call is an injected fake ``complete_fn``
— this file never touches Ollama or the network.

What these tests are really guarding:

* ★ hard requirement #5/#6 — ``ocr_blocks.original_text`` is byte-identical
  after any amount of correcting, and reverting restores the original view;
* ★ hard requirement #7 — an LLM pass may never overwrite a human correction
  (``text_origin == 'human'`` blocks are filtered out before the prompt);
* unparseable LLM output loses **no text** (the batch keeps the original);
* the review state machine refuses illegal edges instead of silently drifting;
* ``correction`` / ``review_store`` contain no write path to ``ocr_blocks`` and
  no network import (AST-checked, mirroring ``tests/test_doc_no_network.py``).
"""

from __future__ import annotations

import ast
import io
import json
import contextlib
from pathlib import Path

import pytest

from document_processing import correction, models, proofread_llm, review_store, storage
from document_processing.config import DocConfig, ProofreadConfig

DOC = "corr-doc"

DP_DIR = Path(__file__).resolve().parent.parent / "document_processing"


# ---------------------------------------------------------------------------
# helpers / fixtures
# ---------------------------------------------------------------------------


def make_doc(conn, *, mode: str = "auto", doc_id: str = DOC) -> dict:
    return storage.create_document(conn, doc_id=doc_id, source_pdf="s.pdf",
                                   workdir="work", output_dir="out", mode=mode)


def add_block(conn, *, page: int, idx: int, text: str, kind: str = "body",
              confidence: float = 0.9, doc_id: str = DOC) -> str:
    block_id = models.TextBlock.make_block_id(page, idx)
    storage.insert_blocks(conn, [models.TextBlock(
        page_number=page, block_id=block_id, original_text=text,
        confidence=confidence, source_type="ocr", block_kind=kind)], doc_id)
    return block_id


def raw_original(conn, doc_id: str, page: int, block_id: str) -> str:
    """Read the immutable column straight from the table (bypasses every view)."""
    row = conn.execute(
        "SELECT original_text FROM ocr_blocks WHERE document_id = ? "
        "AND page_number = ? AND block_id = ?", (doc_id, page, block_id)).fetchone()
    return row["original_text"] if row else None


def row_of(rows: list[dict], block_id: str) -> dict:
    return next(r for r in rows if r["block_id"] == block_id)


@pytest.fixture
def doc(db):
    make_doc(db)
    return db


@pytest.fixture
def proofread_cfg(tmp_path):
    """A DocConfig with a real (throwaway) workdir so checkpoints have a home."""
    cfg = DocConfig(pdf="", doc_root=str(tmp_path / "library"), doc_id=DOC, ocr="off")
    cfg.proofread = ProofreadConfig(enabled=True, batch_paragraphs=2, batch_chars=1000)
    cfg.ensure_dirs()
    return cfg


def numbered_mutator(suffix: str = "修"):
    """Fake LLM: keeps every line number, appends ``suffix`` to each line's text."""

    def complete_fn(messages, temperature=None):
        user = messages[-1]["content"]
        body = user.split("\n\n", 1)[1] if "\n\n" in user else user
        out = []
        for line in body.splitlines():
            m = proofread_llm.NUMBER_PREFIX_RE.match(line)
            if not m:
                continue
            out.append(f"{m.group(1)}. {line[m.end():]}{suffix}")
        return "\n".join(out)

    return complete_fn


def counting_mutator(sink: list):
    inner = numbered_mutator()

    def complete_fn(messages, temperature=None):
        sink.append(messages)
        return inner(messages, temperature)

    return complete_fn


# ---------------------------------------------------------------------------
# ★ 1. 原文不可变（要求 #5/#6 的落地点）
# ---------------------------------------------------------------------------


def test_correction_never_touches_original_text(doc):
    conn = doc
    text = "雾从河面上升起来，像一匹缓慢展开的灰布。"
    bid = add_block(conn, page=0, idx=0, text=text)

    res = correction.save_correction(conn, document_id=DOC, page_number=0,
                                     block_id=bid, text="雾从河面上升起来，像一匹灰布。")
    assert res["origin"] == "human" and res["reverted"] is False
    assert res["before"] == text and res["after"] == "雾从河面上升起来，像一匹灰布。"

    # 表里那一列一个字节都没动
    assert raw_original(conn, DOC, 0, bid) == text
    rows = storage.effective_blocks(conn, DOC, 0)
    assert rows[0]["effective_text"] == "雾从河面上升起来，像一匹灰布。"
    assert rows[0]["text_origin"] == "human"
    assert rows[0]["original_text"] == text

    # 再改一次，原文仍然不动
    correction.save_correction(conn, document_id=DOC, page_number=0,
                               block_id=bid, text="第二次校正。")
    assert raw_original(conn, DOC, 0, bid) == text
    assert storage.effective_blocks(conn, DOC, 0)[0]["effective_text"] == "第二次校正。"

    # 回退 → 视图自动回到原文，且原文仍可逐字节复原
    assert correction.revert_correction(conn, DOC, 0, bid) is True
    assert storage.effective_blocks(conn, DOC, 0)[0]["effective_text"] == text
    assert storage.effective_blocks(conn, DOC, 0)[0]["text_origin"] == "original"
    assert raw_original(conn, DOC, 0, bid) == text


def test_save_correction_is_idempotent_and_keeps_provenance_note(doc):
    conn = doc
    bid = add_block(conn, page=0, idx=1, text="第一段。")
    for _ in range(2):
        correction.save_correction(conn, document_id=DOC, page_number=0,
                                   block_id=bid, text="改过的第一段。", note="OCR 串行")
    rows = storage.effective_blocks(conn, DOC, 0)
    assert rows[0]["corrected_by"] == "human"
    prov = json.loads(rows[0]["provenance"])
    assert prov["note"] == "OCR 串行"
    assert conn.execute("SELECT COUNT(*) AS n FROM corrections").fetchone()["n"] == 1


# ---------------------------------------------------------------------------
# 2. 不存在的块 / 写回原文
# ---------------------------------------------------------------------------


def test_save_correction_rejects_unknown_block(doc):
    conn = doc
    add_block(conn, page=0, idx=0, text="真实存在的块。")
    with pytest.raises(KeyError) as exc:
        correction.save_correction(conn, document_id=DOC, page_number=0,
                                   block_id="p0000b500", text="凭空造块")
    assert "p0000b500" in str(exc.value)
    # 拒绝写入 ⇒ corrections 表里不会留下看不见的孤儿行
    assert conn.execute("SELECT COUNT(*) AS n FROM corrections").fetchone()["n"] == 0


def test_saving_original_text_back_reverts_the_correction(doc):
    conn = doc
    text = "桥灯的第七盏灭了。"
    bid = add_block(conn, page=1, idx=0, text=text)
    correction.save_correction(conn, document_id=DOC, page_number=1,
                               block_id=bid, text="改过的。")
    assert storage.effective_blocks(conn, DOC, 1)[0]["text_origin"] == "human"

    res = correction.save_correction(conn, document_id=DOC, page_number=1,
                                     block_id=bid, text=text)
    assert res["reverted"] is True and res["origin"] == "original"
    assert res["after"] == text
    assert conn.execute("SELECT COUNT(*) AS n FROM corrections").fetchone()["n"] == 0
    assert storage.effective_blocks(conn, DOC, 1)[0]["text_origin"] == "original"

    # 本来就没有校正时写回原文也不报错（幂等）
    again = correction.save_correction(conn, document_id=DOC, page_number=1,
                                       block_id=bid, text=text)
    assert again["reverted"] is True and again["deleted"] is False


def test_save_correction_rejects_non_string_text(doc):
    conn = doc
    bid = add_block(conn, page=0, idx=0, text="一段文本。")
    with pytest.raises(TypeError):
        correction.save_correction(conn, document_id=DOC, page_number=0,
                                   block_id=bid, text=12345)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 3. 批量保存
# ---------------------------------------------------------------------------


def test_save_corrections_bulk_skips_missing_blocks_without_raising(doc):
    conn = doc
    a = add_block(conn, page=0, idx=0, text="甲段原文。")
    b = add_block(conn, page=0, idx=1, text="乙段原文。")
    result = correction.save_corrections_bulk(conn, DOC, [
        {"page_number": 0, "block_id": a, "text": "甲段改过。"},
        {"page_number": 0, "block_id": "p0000b999", "text": "不存在的块"},
        {"page_number": 0, "block_id": b, "text": "乙段改过。"},
    ])
    assert result["saved"] == 2
    assert len(result["skipped"]) == 1
    assert result["skipped"][0]["block_id"] == "p0000b999"
    assert "不存在" in result["skipped"][0]["reason"]
    rows = {r["block_id"]: r for r in storage.effective_blocks(conn, DOC, 0)}
    assert rows[a]["effective_text"] == "甲段改过。"
    assert rows[b]["effective_text"] == "乙段改过。"


def test_save_corrections_bulk_tolerates_odd_rows(doc):
    conn = doc
    a = add_block(conn, page=0, idx=0, text="甲段原文。")
    result = correction.save_corrections_bulk(conn, DOC, [
        {"page_number": 0, "block_id": a, "text": "甲段改过。"},
        {"block_id": a, "text": "少了页号"},
        {"page_number": 0, "text": "少了块号"},
        {"page_number": 0, "block_id": a, "text": None},
        "不是对象的一行",
    ])
    assert result["saved"] == 1
    assert len(result["skipped"]) == 4
    assert all("reason" in s for s in result["skipped"])


def test_save_corrections_bulk_writes_nothing_when_validation_fails_midway(doc):
    """校验在读阶段完成 → 写入阶段才出错就是整批回滚，不会留下半页改动。"""
    conn = doc
    a = add_block(conn, page=0, idx=0, text="甲段原文。")
    rows = [{"page_number": 0, "block_id": a, "text": "甲段改过。"}]
    real = storage.upsert_corrections_bulk

    def boom(_conn, _rows):
        real(_conn, _rows)               # 先写一条，模拟事务中途失败
        raise RuntimeError("模拟写入中途失败")

    monkey_storage = pytest.MonkeyPatch()
    monkey_storage.setattr(storage, "upsert_corrections_bulk", boom)
    try:
        with pytest.raises(RuntimeError):
            correction.save_corrections_bulk(conn, DOC, rows)
    finally:
        monkey_storage.undo()
    # 事务回滚：那条已经执行的写入也一起消失
    assert conn.execute("SELECT COUNT(*) AS n FROM corrections").fetchone()["n"] == 0
    assert storage.effective_blocks(conn, DOC, 0)[0]["text_origin"] == "original"


def test_save_corrections_bulk_reverts_rows_matching_original(doc):
    conn = doc
    a = add_block(conn, page=0, idx=0, text="甲段原文。")
    correction.save_correction(conn, document_id=DOC, page_number=0,
                               block_id=a, text="改过的甲。")
    result = correction.save_corrections_bulk(conn, DOC, [
        {"page_number": 0, "block_id": a, "text": "甲段原文。"}])
    assert result["saved"] == 0 and result["reverted"] == 1
    assert storage.effective_blocks(conn, DOC, 0)[0]["text_origin"] == "original"


# ---------------------------------------------------------------------------
# 4. 回退 LLM 校正（要求 #7 的「一键回退」）
# ---------------------------------------------------------------------------


def test_revert_llm_keeps_human_corrections(doc):
    conn = doc
    a = add_block(conn, page=0, idx=0, text="甲段原文。")
    b = add_block(conn, page=1, idx=0, text="乙段原文。")
    c = add_block(conn, page=1, idx=1, text="丙段原文。")
    for bid, page, by, text in ((a, 0, "human", "人工改的甲。"),
                                (b, 1, "llm", "机器改的乙。"),
                                (c, 1, "llm", "机器改的丙。")):
        storage.upsert_correction(conn, document_id=DOC, page_number=page,
                                  block_id=bid, corrected_text=text, corrected_by=by)

    assert correction.revert_llm_page(conn, DOC, 1) == 2
    assert storage.effective_blocks(conn, DOC, 1)[0]["text_origin"] == "original"
    # 人工校正一行没少
    assert storage.effective_blocks(conn, DOC, 0)[0]["text_origin"] == "human"

    storage.upsert_correction(conn, document_id=DOC, page_number=1, block_id=c,
                              corrected_text="又机器改的丙。", corrected_by="llm")
    assert correction.revert_all_llm(conn, DOC) == 1
    assert correction.correction_summary(conn, DOC)["by_human"] == 1
    assert correction.correction_summary(conn, DOC)["by_llm"] == 0


# ---------------------------------------------------------------------------
# 5. diff
# ---------------------------------------------------------------------------


def test_diff_block_produces_all_four_ops(doc):
    ops = correction.diff_block("一二三四五", "一三四五")
    assert [o["op"] for o in ops] == ["equal", "delete", "equal"]
    assert ops[1]["text"] == "二"

    ops = correction.diff_block("一二三", "一二二三")
    assert [o["op"] for o in ops] == ["equal", "insert", "equal"]
    assert any(o["op"] == "insert" and o["text"] == "二" for o in ops)

    ops = correction.diff_block("甲乙丙", "甲丁丙")
    assert [o["op"] for o in ops] == ["equal", "replace", "equal"]
    rep = ops[1]
    assert rep["text"] == "丁" and rep["before"] == "乙"

    ops = correction.diff_block("相同文本", "相同文本")
    assert [o["op"] for o in ops] == ["equal"] and ops[0]["text"] == "相同文本"


def test_diff_block_is_character_level_for_cjk():
    ops = correction.diff_block("雾从河面上升起来", "雾从河面上升起来。")
    assert [o["op"] for o in ops] == ["equal", "insert"]
    assert ops[0]["text"] == "雾从河面上升起来"      # 逐字符，而不是按词切
    assert ops[1]["text"] == "。"


def test_page_diff_lists_only_corrected_blocks(doc):
    conn = doc
    a = add_block(conn, page=0, idx=0, text="甲段原文。")
    add_block(conn, page=0, idx=1, text="乙段原文。")
    correction.save_correction(conn, document_id=DOC, page_number=0,
                               block_id=a, text="甲段改过。")
    diffs = correction.page_diff(conn, DOC, 0)
    assert len(diffs) == 1
    assert diffs[0]["block_id"] == a
    assert diffs[0]["corrected_by"] == "human"
    assert [o["op"] for o in diffs[0]["ops"]][0] == "equal"
    assert correction.page_diff(conn, DOC, 3) == []


# ---------------------------------------------------------------------------
# 6. review_store 状态机
# ---------------------------------------------------------------------------


def pages(conn, count, *, needs=(), doc_id=DOC):
    for p in range(count):
        storage.upsert_page_state(conn, doc_id, p, page_kind="text",
                                  char_count=200, block_count=2,
                                  needs_review=(p in needs))


def test_review_state_machine_allows_legal_edges(doc):
    conn = doc
    pages(conn, 3)
    review_store.set_page_review_status(conn, DOC, 0, "in_progress")
    assert storage.get_page_state(conn, DOC, 0)["review_status"] == "in_progress"
    review_store.approve_page(conn, DOC, 0)
    assert storage.get_page_state(conn, DOC, 0)["review_status"] == "approved"
    # approved → in_progress（重新打开一页）与 任意状态 → flagged 都合法
    review_store.mark_page_in_progress(conn, DOC, 0)
    review_store.flag_page(conn, DOC, 0, reason="分栏错乱")
    assert storage.get_page_state(conn, DOC, 0)["review_status"] == "flagged"
    review_store.set_page_review_status(conn, DOC, 0, "in_progress")
    review_store.approve_page(conn, DOC, 0)
    assert storage.get_page_state(conn, DOC, 0)["review_status"] == "approved"
    # 同状态重复提交 = 幂等（REST 重试）
    review_store.approve_page(conn, DOC, 0)
    # 未审页直接批准也合法（UI 的「整页通过」）
    review_store.approve_page(conn, DOC, 1)


def test_review_state_machine_refuses_illegal_edges(doc):
    conn = doc
    pages(conn, 2)
    review_store.approve_page(conn, DOC, 0)
    with pytest.raises(ValueError) as exc:
        review_store.set_page_review_status(conn, DOC, 0, "unreviewed")
    assert "approved" in str(exc.value) and "unreviewed" in str(exc.value)
    with pytest.raises(ValueError):
        review_store.set_page_review_status(conn, DOC, 1, "approved-but-typo")
    with pytest.raises(ValueError):
        review_store.set_page_review_status(conn, DOC, -1, "flagged")
    with pytest.raises(KeyError):
        review_store.set_page_review_status(conn, DOC, 99, "approved")


def test_review_status_does_not_clobber_machine_needs_review(doc):
    conn = doc
    pages(conn, 2, needs=(1,))
    assert storage.get_page_state(conn, DOC, 1)["needs_review"] == 1
    review_store.approve_page(conn, DOC, 1)
    state = storage.get_page_state(conn, DOC, 1)
    assert state["review_status"] == "approved"
    assert state["needs_review"] == 1, "needs_review 是机器判定，人工进度不得覆盖它"


def test_flag_page_persists_review_note(doc):
    """CCR-D1（SCHEMA v3）：flag_page 的 reason 落库到 page_states.review_note，
    供审核 UI 显示「为什么标记」；它与机器 needs_review、人工 review_status 三者独立。"""
    conn = doc
    pages(conn, 3, needs=(1,))
    review_store.flag_page(conn, DOC, 1, reason="分栏错乱，疑似串行")
    state = storage.get_page_state(conn, DOC, 1)
    assert state["review_status"] == "flagged"
    assert state["review_note"] == "分栏错乱，疑似串行"
    assert state["needs_review"] == 1, "写 review_note 不得动机器判定"
    # 不带 reason 的 flag 只置状态，不写注记（保持 None）
    review_store.flag_page(conn, DOC, 2)
    assert storage.get_page_state(conn, DOC, 2)["review_note"] is None
    # page_review_bundle 把 review_note 透传给前端
    bundle = review_store.page_review_bundle(conn, DOC, 1)
    assert bundle["page_state"]["review_note"] == "分栏错乱，疑似串行"


def test_review_progress_counts(doc):
    conn = doc
    pages(conn, 4, needs=(2, 3))
    review_store.approve_page(conn, DOC, 0)
    review_store.mark_page_in_progress(conn, DOC, 1)
    review_store.flag_page(conn, DOC, 2)
    prog = review_store.review_progress(conn, DOC)
    assert set(prog) == {"total", "unreviewed", "in_progress", "approved",
                         "flagged", "pct_approved", "needs_review_auto"}
    assert prog["total"] == 4
    assert (prog["approved"], prog["in_progress"], prog["flagged"],
            prog["unreviewed"]) == (1, 1, 1, 1)
    assert prog["pct_approved"] == 25.0
    assert prog["needs_review_auto"] == 2

    empty = review_store.review_progress(conn, "no-such-doc")
    assert empty["total"] == 0 and empty["pct_approved"] == 0.0


def test_review_progress_pct_approved_one_decimal(doc):
    conn = doc
    pages(conn, 3)
    review_store.approve_page(conn, DOC, 0)
    assert review_store.review_progress(conn, DOC)["pct_approved"] == 33.3


def test_next_unreviewed_page_prefers_machine_suspicious(doc):
    conn = doc
    pages(conn, 5, needs=(3,))
    assert review_store.next_unreviewed_page(conn, DOC) == 3      # 可疑页排最前
    assert review_store.next_unreviewed_page(conn, DOC, after=3) == 4
    for p in (0, 1, 3):
        review_store.approve_page(conn, DOC, p)
    assert review_store.next_unreviewed_page(conn, DOC) == 2
    assert review_store.next_unreviewed_page(conn, DOC, after=3) == 4
    for p in (2, 4):
        review_store.approve_page(conn, DOC, p)
    assert review_store.next_unreviewed_page(conn, DOC) is None
    assert review_store.next_unreviewed_page(conn, DOC, after=4) is None


def test_page_review_bundle_shape(doc):
    conn = doc
    pages(conn, 3, needs=(1,))
    a = add_block(conn, page=1, idx=0, text="甲段原文。")
    add_block(conn, page=1, idx=1, text="乙段原文。")
    correction.save_correction(conn, document_id=DOC, page_number=1,
                               block_id=a, text="人工改的甲。")
    storage.upsert_correction(conn, document_id=DOC, page_number=1,
                              block_id="p0001b001", corrected_text="机器改的乙。",
                              corrected_by="llm")

    bundle = review_store.page_review_bundle(conn, DOC, 1)
    assert set(bundle) >= {"page_state", "blocks", "prev_page", "next_page", "stats"}
    assert bundle["prev_page"] == 0 and bundle["next_page"] == 2
    assert bundle["page_state"]["page_number"] == 1
    assert len(bundle["blocks"]) == 2
    # v_effective_blocks 的列都在（前端逐块渲染要用）
    for key in ("block_id", "original_text", "corrected_text", "corrected_by",
                "effective_text", "text_origin", "order_index", "confidence",
                "block_kind", "bbox", "provenance", "lang_hint", "source_type"):
        assert key in bundle["blocks"][0], key
    assert bundle["stats"] == {"total": 2, "corrected": 2, "by_human": 1, "by_llm": 1}
    # 原文仍然在视图里可见（要求 #6）
    assert bundle["blocks"][0]["original_text"] == "甲段原文。"

    first = review_store.page_review_bundle(conn, DOC, 0)
    assert first["prev_page"] is None and first["next_page"] == 1
    assert first["blocks"] == [] and first["stats"]["total"] == 0
    last = review_store.page_review_bundle(conn, DOC, 2)
    assert last["next_page"] is None and last["prev_page"] == 1


def test_page_review_bundle_handles_unknown_page(doc):
    """页号越界 / 库里有空洞：不抛异常，且 prev/next 不能整体错位。"""
    conn = doc
    pages(conn, 5)                       # 0..4
    assert review_store.page_review_bundle(conn, DOC, 99)["prev_page"] == 4
    assert review_store.page_review_bundle(conn, DOC, 99)["next_page"] is None
    assert review_store.page_review_bundle(conn, DOC, 99)["page_state"] is None
    assert review_store.page_review_bundle(conn, DOC, 99)["stats"]["total"] == 0

    # 挖掉中间第 2 页（续跑只分析到一半就会这样），邻居必须跳过空洞
    conn.execute("DELETE FROM page_states WHERE document_id = ? AND page_number = 2", (DOC,))
    gap = review_store.page_review_bundle(conn, DOC, 2)
    assert gap["prev_page"] == 1 and gap["next_page"] == 3
    assert review_store.page_review_bundle(conn, DOC, 1)["next_page"] == 3
    assert review_store.page_review_bundle(conn, DOC, 3)["prev_page"] == 1


def test_revert_correction_reports_nothing_to_revert(doc):
    conn = doc
    bid = add_block(conn, page=0, idx=0, text="一段话。")
    assert correction.revert_correction(conn, DOC, 0, bid) is False
    correction.save_correction(conn, document_id=DOC, page_number=0,
                               block_id=bid, text="改过。")
    assert correction.revert_correction(conn, DOC, 0, bid) is True
    assert correction.revert_correction(conn, DOC, 0, bid) is False


def test_list_pages_for_review_filters_and_pages(doc):
    conn = doc
    pages(conn, 6, needs=(1, 4))
    review_store.approve_page(conn, DOC, 0)
    review_store.flag_page(conn, DOC, 5)
    assert [r["page_number"] for r in
            review_store.list_pages_for_review(conn, DOC, filter="needs_review")] == [1, 4]
    assert [r["page_number"] for r in
            review_store.list_pages_for_review(conn, DOC, filter="approved")] == [0]
    assert [r["page_number"] for r in
            review_store.list_pages_for_review(conn, DOC, filter="flagged")] == [5]
    assert len(review_store.list_pages_for_review(conn, DOC, limit=2)) == 2
    assert len(review_store.list_pages_for_review(conn, DOC, limit=None)) == 6
    assert [r["page_number"] for r in
            review_store.list_pages_for_review(conn, DOC, offset=4, limit=None)] == [4, 5]
    with pytest.raises(ValueError):
        review_store.list_pages_for_review(conn, DOC, filter="nonsense")


def test_can_build_three_cases(tmp_path):
    conn = storage.open_db(tmp_path / "cb.db")
    try:
        # ① auto 模式：有块即可建
        make_doc(conn, mode="auto", doc_id="auto-doc")
        for p in range(2):
            storage.upsert_page_state(conn, "auto-doc", p, page_kind="text")
        add_block(conn, page=0, idx=0, text="正文。", doc_id="auto-doc")
        review_store.flag_page(conn, "auto-doc", 0)      # auto 模式不看 flagged
        assert review_store.can_build(conn, "auto-doc") == (True, [])

        # ② review 模式 + flagged → 拒绝并点名页码
        make_doc(conn, mode="review", doc_id="rev-doc")
        for p in range(2):
            storage.upsert_page_state(conn, "rev-doc", p, page_kind="text")
        add_block(conn, page=0, idx=0, text="正文。", doc_id="rev-doc")
        assert review_store.can_build(conn, "rev-doc") == (True, [])
        review_store.flag_page(conn, "rev-doc", 1)
        ok, reasons = review_store.can_build(conn, "rev-doc")
        assert ok is False and len(reasons) == 1
        assert "第 2 页" in reasons[0] and "标记" in reasons[0]
        review_store.set_page_review_status(conn, "rev-doc", 1, "in_progress")
        review_store.approve_page(conn, "rev-doc", 1)
        assert review_store.can_build(conn, "rev-doc") == (True, [])

        # ③ 没有任何块 → 一律拒绝
        make_doc(conn, mode="auto", doc_id="empty-doc")
        storage.upsert_page_state(conn, "empty-doc", 0, page_kind="empty")
        ok, reasons = review_store.can_build(conn, "empty-doc")
        assert ok is False and "尚无" in reasons[0]

        # ④ 文档不存在
        ok, reasons = review_store.can_build(conn, "ghost")
        assert ok is False and "不存在" in reasons[0]
    finally:
        conn.close()


def test_review_snapshot_shape(doc):
    conn = doc
    pages(conn, 2)
    add_block(conn, page=0, idx=0, text="甲段。")
    snap = review_store.review_snapshot(conn, DOC)
    assert set(snap) == {"progress", "corrections", "can_build",
                         "build_blockers", "next_page"}
    assert snap["progress"]["total"] == 2
    assert snap["corrections"]["total"] == 1
    assert snap["can_build"] is True


# ---------------------------------------------------------------------------
# ★ 7. proofread 跳过人工已校正块（要求 #7 的核心）
# ---------------------------------------------------------------------------


def test_proofread_skips_human_corrected_blocks(proofread_cfg, db):
    conn = db
    cfg = proofread_cfg
    make_doc(conn, doc_id=cfg.doc_id)
    a = add_block(conn, page=0, idx=0, text="甲段原文。", doc_id=cfg.doc_id)
    b = add_block(conn, page=0, idx=1, text="乙段原文。", doc_id=cfg.doc_id)
    human_text = "这是人工逐字校过的甲段。"
    storage.upsert_correction(conn, document_id=cfg.doc_id, page_number=0,
                              block_id=a, corrected_text=human_text, corrected_by="human")

    st = proofread_llm.proofread_blocks(conn, cfg, cfg.doc_id,
                                        complete_fn=numbered_mutator())

    # 只有 B 产生 corrected_by='llm' 的校正；A 的 human 行原样保留
    llm_rows = {r["block_id"] for r in conn.execute(
        "SELECT block_id FROM corrections WHERE corrected_by = 'llm'")}
    assert llm_rows == {b}
    by_source = {(r["block_id"], r["corrected_by"]) for r in conn.execute(
        "SELECT block_id, corrected_by FROM corrections")}
    assert by_source == {(a, "human"), (b, "llm")}
    rows = {r["block_id"]: r for r in storage.effective_blocks(conn, cfg.doc_id, 0)}
    assert rows[a]["text_origin"] == "human"
    assert rows[a]["corrected_text"] == human_text, "人工校正被 LLM 覆盖了！"
    assert rows[b]["text_origin"] == "llm"
    assert rows[b]["corrected_text"].endswith("修")
    assert st["skipped"] == 1 and st["changed"] == 1
    assert st["pages"] == [0]
    # 原文一字未动
    assert raw_original(conn, cfg.doc_id, 0, a) == "甲段原文。"
    assert raw_original(conn, cfg.doc_id, 0, b) == "乙段原文。"


def test_proofread_input_is_effective_text_and_writes_llm_provenance(proofread_cfg, db):
    conn, cfg = db, proofread_cfg
    make_doc(conn, doc_id=cfg.doc_id)
    bid = add_block(conn, page=0, idx=0, text="先前机器改过的一段。", doc_id=cfg.doc_id)
    storage.upsert_correction(conn, document_id=cfg.doc_id, page_number=0,
                              block_id=bid, corrected_text="机器第一版。",
                              corrected_by="llm")
    seen: list = []

    def spy(messages, temperature=None):
        seen.append(messages[-1]["content"])
        return "1. 机器第二版"

    proofread_llm.proofread_blocks(conn, cfg, cfg.doc_id, complete_fn=spy)
    assert "机器第一版" in seen[0], "输入必须是 effective_text，不是 original_text"
    prov = json.loads(storage.effective_blocks(conn, cfg.doc_id, 0)[0]["provenance"])
    assert prov["backend"] == "ollama" and prov["prompt_ver"] == "v1"
    assert prov["batch"] == 0 and "ts" in prov and prov["model"] is None


def test_proofread_does_not_write_when_output_equals_input(proofread_cfg, db):
    conn, cfg = db, proofread_cfg
    make_doc(conn, doc_id=cfg.doc_id)
    add_block(conn, page=0, idx=0, text="本来就没错的一段。", doc_id=cfg.doc_id)

    def echo(messages, temperature=None):
        return "1. 本来就没错的一段。"

    st = proofread_llm.proofread_blocks(conn, cfg, cfg.doc_id, complete_fn=echo)
    assert st["unchanged"] == 1 and st["changed"] == 0
    assert conn.execute("SELECT COUNT(*) AS n FROM corrections").fetchone()["n"] == 0


def test_proofread_refuses_to_blank_a_paragraph(proofread_cfg, db):
    """模型把整段判成空白 → 保留原文（绝不丢字）。"""
    conn, cfg = db, proofread_cfg
    make_doc(conn, doc_id=cfg.doc_id)
    bid = add_block(conn, page=0, idx=0, text="重要正文，绝对不能消失。",
                    doc_id=cfg.doc_id)

    def blanker(messages, temperature=None):
        return "1.    "

    st = proofread_llm.proofread_blocks(conn, cfg, cfg.doc_id, complete_fn=blanker)
    assert st["changed"] == 0 and st["unchanged"] == 1
    assert conn.execute("SELECT COUNT(*) AS n FROM corrections").fetchone()["n"] == 0
    assert storage.effective_blocks(conn, cfg.doc_id, 0)[0]["effective_text"] == \
        "重要正文，绝对不能消失。"
    assert bid


def test_proofread_batches_by_count_and_chars(proofread_cfg, db):
    conn, cfg = db, proofread_cfg
    make_doc(conn, doc_id=cfg.doc_id)
    cfg.proofread.batch_paragraphs = 2
    for i in range(5):
        add_block(conn, page=i // 2, idx=i, text=f"第{i}段内容。", doc_id=cfg.doc_id)
    calls: list = []
    st = proofread_llm.proofread_blocks(conn, cfg, cfg.doc_id,
                                        complete_fn=counting_mutator(calls))
    assert st["batches"] == 3 and len(calls) == 3
    assert st["changed"] == 5
    assert st["pages"] == [0, 1, 2]

    # batch_chars 同样能切开（每段 60 字，限 100 → 一批只装得下 1 段）
    conn2 = storage.open_db(cfg.db_path())
    cfg2 = DocConfig(pdf="", doc_root=cfg.doc_root, doc_id="char-batch", ocr="off")
    cfg2.proofread = ProofreadConfig(batch_paragraphs=99, batch_chars=100)
    cfg2.ensure_dirs()
    make_doc(conn2, doc_id="char-batch")
    long_text = "雾" * 60
    for i in range(3):
        add_block(conn2, page=0, idx=i, text=long_text, doc_id="char-batch")
    calls2: list = []
    st2 = proofread_llm.proofread_blocks(conn2, cfg2, "char-batch",
                                         complete_fn=counting_mutator(calls2))
    assert st2["batches"] == 3, "超过 batch_chars 必须另起一批"
    conn2.close()


def test_proofread_page_numbers_filter(proofread_cfg, db):
    conn, cfg = db, proofread_cfg
    make_doc(conn, doc_id=cfg.doc_id)
    cfg.proofread.batch_paragraphs = 10
    a = add_block(conn, page=0, idx=0, text="第 0 页的段落。", doc_id=cfg.doc_id)
    b = add_block(conn, page=1, idx=0, text="第 1 页的段落。", doc_id=cfg.doc_id)
    proofread_llm.proofread_blocks(conn, cfg, cfg.doc_id, page_numbers=[1],
                                   complete_fn=numbered_mutator())
    rows = {r["block_id"]: r["text_origin"] for r in conn.execute(
        "SELECT block_id, corrected_by AS text_origin FROM corrections")}
    assert rows == {b: "llm"}
    assert a not in rows


def test_proofread_skips_non_body_blocks(proofread_cfg, db):
    conn, cfg = db, proofread_cfg
    make_doc(conn, doc_id=cfg.doc_id)
    add_block(conn, page=0, idx=0, text="正文段落。", doc_id=cfg.doc_id)
    add_block(conn, page=0, idx=1, text="页眉段落", kind="header", doc_id=cfg.doc_id)
    seen: list = []

    def spy(messages, temperature=None):
        seen.append(messages[-1]["content"])
        return "1. 正文段落修"

    proofread_llm.proofread_blocks(conn, cfg, cfg.doc_id, complete_fn=spy)
    assert "页眉段落" not in seen[0]


# ---------------------------------------------------------------------------
# 8. parse_numbered_output
# ---------------------------------------------------------------------------


def test_parse_numbered_output_accepts_good_shapes():
    assert proofread_llm.parse_numbered_output("1. 甲\n2. 乙", 2) == ["甲", "乙"]
    assert proofread_llm.parse_numbered_output("```text\n1. 甲\n2. 乙\n```", 2) == ["甲", "乙"]
    assert proofread_llm.parse_numbered_output("```\n1. 甲\n2. 乙\n```", 2) == ["甲", "乙"]
    assert proofread_llm.parse_numbered_output("1、甲\n2）乙", 2) == ["甲", "乙"]
    assert proofread_llm.parse_numbered_output("  1.  甲 \n2. 乙", 2) == ["甲", "乙"]
    assert proofread_llm.parse_numbered_output("1. 甲\n\n2. 乙\n", 2) == ["甲", "乙"]
    assert proofread_llm.parse_numbered_output("", 0) == []


def test_parse_numbered_output_rejects_everything_else():
    bad = [
        ("1. 甲", 2),                      # 行数不足
        ("1. 甲\n1. 乙", 2),               # 行号重复
        ("抱歉，我无法完成。", 2),            # 完全垃圾
        ("这是修改结果：\n1. 甲\n2. 乙", 2),   # 前置散文
        ("1. 甲\n2. 乙\n额外的一行", 2),       # 尾部散文
        ("1. 甲\n2. 乙\n3. 丙", 2),        # 行号越界
        ("0. 甲\n1. 乙", 2),               # 行号从 0 起
        ("1. 甲\n2. 乙\n3. 丙\n4. 丁", 3),   # 多余行号
        ("", 2),                          # 空回复
        ("   \n\n", 2),                    # 只有空白
        (None, 2),                        # None
    ]
    for raw, expected in bad:
        assert proofread_llm.parse_numbered_output(raw, expected) is None, (raw, expected)


# ---------------------------------------------------------------------------
# 9. 失败与断点
# ---------------------------------------------------------------------------


def test_proofread_call_failure_keeps_every_word(proofread_cfg, db):
    conn, cfg = db, proofread_cfg
    make_doc(conn, doc_id=cfg.doc_id)
    originals = {}
    for i in range(4):
        originals[add_block(conn, page=0, idx=i, text=f"第{i}段正文。",
                            doc_id=cfg.doc_id)] = f"第{i}段正文。"
    cfg.proofread.batch_paragraphs = 2

    def boom(messages, temperature=None):
        raise RuntimeError("模拟网络故障")

    st = proofread_llm.proofread_blocks(conn, cfg, cfg.doc_id, complete_fn=boom)
    assert st["failed_batches"] == 2 and st["changed"] == 0
    assert conn.execute("SELECT COUNT(*) AS n FROM corrections").fetchone()["n"] == 0
    for row in storage.iter_effective_book(conn, cfg.doc_id, body_only=False):
        assert row["effective_text"] == originals[row["block_id"]], "丢字了"
        assert row["text_origin"] == "original"


def test_proofread_unparsable_response_counts_and_keeps_text(proofread_cfg, db):
    conn, cfg = db, proofread_cfg
    make_doc(conn, doc_id=cfg.doc_id)
    bid = add_block(conn, page=0, idx=0, text="唯一的一段。", doc_id=cfg.doc_id)

    st = proofread_llm.proofread_blocks(
        conn, cfg, cfg.doc_id,
        complete_fn=lambda messages, temperature=None: "我想这段应该这样改。")
    assert st["failed_batches"] == 1 and st["batches"] == 0
    assert storage.effective_blocks(conn, cfg.doc_id, 0)[0]["effective_text"] == "唯一的一段。"
    assert storage.effective_blocks(conn, cfg.doc_id, 0)[0]["text_origin"] == "original"
    assert bid


def test_proofread_checkpoint_resume_skips_calls(proofread_cfg, db):
    conn, cfg = db, proofread_cfg
    make_doc(conn, doc_id=cfg.doc_id)
    for i in range(3):
        add_block(conn, page=0, idx=i, text=f"第{i}段。", doc_id=cfg.doc_id)
    calls: list = []
    proofread_llm.proofread_blocks(conn, cfg, cfg.doc_id, complete_fn=counting_mutator(calls))
    ck = cfg.checkpoint_dir()
    assert (ck / "proofread_batch_0000.json").is_file()
    assert (ck / "proofread_batch_0001.json").is_file()
    first = len(calls)
    assert first == 2

    st2 = proofread_llm.proofread_blocks(conn, cfg, cfg.doc_id,
                                        complete_fn=counting_mutator(calls))
    assert len(calls) == first, "resume 之后不得再调用模型"
    assert st2["batches"] == 0 and st2["resumed"] == 2 and st2["changed"] == 0

    # 关掉 resume 就要重跑
    cfg.resume = False
    proofread_llm.proofread_blocks(conn, cfg, cfg.doc_id,
                                   complete_fn=counting_mutator(calls))
    assert len(calls) > first

    # 换了模型 → 批断点作废（否则新模型永远不会被用上）
    cfg.resume = True
    cfg.proofread.model_name = "qwen3-4b"
    payload = json.loads((ck / "proofread_batch_0000.json").read_text(encoding="utf-8"))
    assert payload["signature"]["model"] == ""
    before = len(calls)
    proofread_llm.proofread_blocks(conn, cfg, cfg.doc_id,
                                   complete_fn=counting_mutator(calls))
    assert len(calls) > before, "配置变了必须重跑"


def test_proofread_failed_batch_marker_is_retried(proofread_cfg, db):
    conn, cfg = db, proofread_cfg
    make_doc(conn, doc_id=cfg.doc_id)
    add_block(conn, page=0, idx=0, text="一段话。", doc_id=cfg.doc_id)
    calls: list = []

    def boom(messages, temperature=None):
        calls.append(1)
        raise RuntimeError("模拟失败")

    proofread_llm.proofread_blocks(conn, cfg, cfg.doc_id, complete_fn=boom)
    assert len(calls) == 1
    proofread_llm.proofread_blocks(conn, cfg, cfg.doc_id, complete_fn=counting_mutator(calls))
    assert len(calls) == 2, "失败的批次必须重试，不能被断点永久跳过"


def test_proofread_empty_document_is_a_noop(proofread_cfg, db):
    conn, cfg = db, proofread_cfg
    make_doc(conn, doc_id=cfg.doc_id)
    calls: list = []
    st = proofread_llm.proofread_blocks(conn, cfg, cfg.doc_id,
                                        complete_fn=counting_mutator(calls))
    assert st["batches"] == 0 and st["pages"] == [] and calls == []


def test_proofread_on_progress_callback(proofread_cfg, db):
    conn, cfg = db, proofread_cfg
    make_doc(conn, doc_id=cfg.doc_id)
    for i in range(4):
        add_block(conn, page=0, idx=i, text=f"第{i}段。", doc_id=cfg.doc_id)
    seen: list = []
    proofread_llm.proofread_blocks(conn, cfg, cfg.doc_id,
                                   complete_fn=numbered_mutator(),
                                   on_progress=lambda done, total: seen.append((done, total)))
    assert seen == [(1, 2), (2, 2)]


# ---------------------------------------------------------------------------
# 10. prompt 内容与配置默认值（要求 #7/#8 的纪律）
# ---------------------------------------------------------------------------


def test_prompt_carries_the_discipline():
    msgs = proofread_llm.build_prompt(["雾从河面上升起来。", "第二段。"], "zh")
    assert msgs[0]["role"] == "system" and msgs[1]["role"] == "user"
    system = msgs[0]["content"]
    for kw in ("错字", "禁止改写", "润色", "翻译", "行数必须与输入完全一致", "N. "):
        assert kw in system, kw
    assert msgs[1]["content"].count("1. 雾从河面上升起来。") == 1
    assert "2. 第二段。" in msgs[1]["content"]

    en = proofread_llm.build_prompt(["The fog rose over the river.", "Second line."], None)
    en_sys = en[0]["content"]
    for kw in ("OCR correction tool", "same number of lines", "no preamble"):
        assert kw in en_sys, kw
    assert proofread_llm.SYSTEM_PROMPT_VER == "v1"


def test_proofread_is_off_by_default_and_points_at_loopback():
    p = ProofreadConfig()
    assert p.enabled is False
    assert p.backend == "ollama" and p.api_base is None and p.api_key is None
    # 真正用起来的缺省端点只能是回环（要求 #8/#15：绝不上传）
    assert proofread_llm.OLLAMA_DEFAULT_API_BASE.startswith("http://127.0.0.1")


def test_make_complete_fn_ollama_defaults_build_offline():
    """ollama 后端的缺省解析：只构造客户端，**不发请求**（所以这条测试不碰网络）。"""
    fn = proofread_llm.make_complete_fn(ProofreadConfig(model_name="qwen3:4b"))
    assert callable(fn)
    # 端点与哨兵 key 都指向回环，且没有把 proxy 写进任何默认值
    assert proofread_llm.OLLAMA_SENTINEL_KEY == "ollama"
    assert proofread_llm.OLLAMA_DEFAULT_API_BASE == "http://127.0.0.1:11434/v1"


def test_make_complete_fn_api_backend_requires_full_config():
    p = ProofreadConfig(backend="api", api_base="https://example.invalid/v1",
                        api_key="k")          # 缺 model_name
    with pytest.raises(RuntimeError) as exc:
        proofread_llm.make_complete_fn(p)
    assert "model_name" in str(exc.value) or "proofread-model" in str(exc.value)

    p2 = ProofreadConfig(backend="api")
    with pytest.raises(RuntimeError) as exc2:
        proofread_llm.make_complete_fn(p2)
    assert "api_base" in str(exc2.value)

    with pytest.raises(RuntimeError):
        proofread_llm.make_complete_fn(ProofreadConfig(backend="carrier-pigeon"))


# ---------------------------------------------------------------------------
# 11. 静态红线：无写原文路径 / 无网络 import / 无裸 print
# ---------------------------------------------------------------------------

_WRITE_VERBS = ("INSERT", "UPDATE", "DELETE", "REPLACE")


@pytest.mark.parametrize("name", ["correction.py", "review_store.py", "proofread_llm.py",
                                  "quality_checker.py"])
def test_no_sql_statements_at_all_in_layer_d(name):
    """这四层根本不碰 conn.execute 写库；只允许读到 ocr_blocks 的 SELECT。"""
    tree = ast.parse((DP_DIR / name).read_text(encoding="utf-8"))
    offenders = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        if not (isinstance(fn, ast.Attribute) and fn.attr in ("execute", "executemany",
                                                              "executescript")):
            continue
        if not node.args:
            continue
        sql = node.args[0]
        if isinstance(sql, ast.Constant) and isinstance(sql.value, str):
            head = sql.value.strip().upper().split()[0] if sql.value.strip() else ""
            if head in _WRITE_VERBS:
                offenders.append(f"{name}:{node.lineno} {sql.value[:40]!r}")
        if isinstance(sql, (ast.JoinedStr, ast.BinOp)):
            offenders.append(f"{name}:{node.lineno} 拼出来的 SQL（只允许常量 SELECT）")
    assert offenders == [], offenders


@pytest.mark.parametrize("name", ["correction.py", "review_store.py", "quality_checker.py"])
def test_no_network_imports(name):
    tree = ast.parse((DP_DIR / name).read_text(encoding="utf-8"))
    banned = {"requests", "httpx", "aiohttp", "urllib3", "socket", "urllib", "http"}
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [a.name.split(".")[0] for a in node.names if a.name.split(".")[0] in banned]
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            if node.module.split(".")[0] in banned:
                found.append(node.module)
    assert found == [], f"{name} 导入了网络库：{found}"


@pytest.mark.parametrize("name", ["correction.py", "review_store.py",
                                  "proofread_llm.py", "quality_checker.py"])
def test_openai_import_is_lazy(name):
    """openai（若存在）只能在函数内部 import —— 模块导入必须是轻量的。"""
    src = (DP_DIR / name).read_text(encoding="utf-8")
    tree = ast.parse(src)
    top = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
    for node in top:
        mods = ([a.name for a in node.names] if isinstance(node, ast.Import)
                else [node.module or ""])
        assert not any(m.split(".")[0] in {"openai", "httpx", "ebooklib", "fitz"}
                       for m in mods), f"{name} 顶层导入了 {mods}"


@pytest.mark.parametrize("name", ["correction.py", "review_store.py",
                                  "proofread_llm.py", "quality_checker.py"])
def test_no_bare_print_outside_self_test(name):
    """stdout 是 JSON 事件协议；print 只许出现在 ``__main__`` 自测块里。"""
    src = (DP_DIR / name).read_text(encoding="utf-8")
    tree = ast.parse(src)
    guard = next((n for n in tree.body
                  if isinstance(n, ast.If) and getattr(n.test.left, "id", "") == "__name__"),
                 None)
    guarded_ids = {id(n) for sub in (guard.body if guard else []) for n in ast.walk(sub)}
    bad = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "print" and id(node) not in guarded_ids):
            bad.append(node.lineno)
    assert bad == [], f"{name} 在自测入口之外裸 print：{bad}"


def test_stdout_stays_pure_json_protocol(doc, tmp_path):
    """跑一遍校正 + 审核 + 校对：stdout 只允许出现可解析的协议行。

    ``run_capture`` 对 pipeline 逐行断言 ``startswith("{")``，校对层将来一定会
    被它扫到，所以这里用同样的标准测这一层自己的 emit。
    """
    conn = doc
    cfg = DocConfig(pdf="", doc_root=str(tmp_path / "lib"), doc_id=DOC, ocr="off")
    cfg.proofread = ProofreadConfig(enabled=True)
    cfg.ensure_dirs()
    storage.upsert_page_state(conn, DOC, 0, page_kind="text")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        human = add_block(conn, page=0, idx=0, text="人工那段。")
        add_block(conn, page=0, idx=1, text="机器还能改的那段。")
        correction.save_correction(conn, document_id=DOC, page_number=0,
                                   block_id=human, text="人工改过的。")
        review_store.mark_page_in_progress(conn, DOC, 0)
        review_store.approve_page(conn, DOC, 0)
        # 只有未被人工校正的那一段会成为候选 → 一批 → 有进度事件
        proofread_llm.proofread_blocks(conn, cfg, DOC,
                                       complete_fn=numbered_mutator())
        # 失败路径也要发事件（warn），且仍然只能是 JSON
        cfg.resume = False
        proofread_llm.proofread_blocks(
            conn, cfg, DOC,
            complete_fn=lambda messages, temperature=None: "无法解析的散文")

    lines = [ln for ln in buf.getvalue().splitlines() if ln.strip()]
    assert lines, "校对层应当至少发出进度/日志事件"
    events = []
    for line in lines:
        assert line.lstrip().startswith("{"), f"stdout 混入非协议行：{line!r}"
        events.append(json.loads(line))
    for ev in events:
        assert ev["event"] in {
            "stage", "progress", "log", "page", "qc", "await_review", "result", "fatal"}, ev
        if ev["event"] == "progress":
            assert ev["stage"] == "proofread", ev
    assert any(e["event"] == "log" and e["level"] == "warn" and "无法解析" in e["msg"]
               for e in events), events


def test_revert_helpers_reach_storage(doc, monkeypatch):
    conn = doc
    calls: list = []
    real = storage.delete_corrections_by

    def spy(c, d, p, by):
        calls.append((d, p, by))
        return real(c, d, p, by)

    monkeypatch.setattr(storage, "delete_corrections_by", spy)
    add_block(conn, page=0, idx=0, text="一段话。")
    correction.revert_llm_page(conn, DOC, 0)
    correction.revert_all_llm(conn, DOC)
    assert calls == [(DOC, 0, "llm"), (DOC, None, "llm")], "回退必须只删 llm 行"
