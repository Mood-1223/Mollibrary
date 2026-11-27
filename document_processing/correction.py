"""Human/LLM correction storage for the proofreading UI (DESIGN §2 #5/#6, §4).

Structural guarantee, not a discipline: ``ocr_blocks.original_text`` is
immutable (requirement #5) and every edit lands in the **separate**
``corrections`` table (requirement #6).  What the reader sees is
``v_effective_blocks.effective_text = COALESCE(corrected_text, original_text)``,
so deleting a correction row is a complete, lossless revert — the original
bytes were never touched.

This module therefore:

* reads blocks only through ``storage.page_blocks`` / ``storage.effective_blocks``
  (never by hand-writing SQL against ``ocr_blocks``);
* writes only through ``storage.upsert_correction*`` / ``storage.delete_correction*``;
* contains **no** write path to the block table at all (the accompanying test
  walks the AST of every ``execute`` call to prove it).

``corrected_by`` is decided here, not by the caller: everything this module
writes is ``human`` (the UI's own edits); ``llm`` rows come from
``proofread_llm`` and are removable in one click by ``revert_llm_page``.
"""

from __future__ import annotations

import difflib
import sys
import time
from typing import Any, Optional

try:
    from . import models, storage
except ImportError:  # 直接以脚本方式运行（python document_processing/correction.py）
    import models  # type: ignore[no-redef]
    import storage  # type: ignore[no-redef]


# ---------------------------------------------------------------------------
# Internal readers（只读，全部走 storage 的公开口）
# ---------------------------------------------------------------------------


def _blocks_by_id(conn, document_id: str, page_number: int) -> dict[str, dict]:
    """``block_id -> ocr_blocks 行``（原文视图，用于「块是否存在」的校验）。"""
    page_number = int(page_number)
    rows = storage.page_blocks(conn, document_id, page_number)
    return {str(r["block_id"]): r for r in rows}


def _effective_by_id(conn, document_id: str, page_number: int) -> dict[str, dict]:
    """``block_id -> v_effective_blocks 行``（原文 + 校正合并视图）。"""
    page_number = int(page_number)
    rows = storage.effective_blocks(conn, document_id, page_number)
    return {str(r["block_id"]): r for r in rows}


# ---------------------------------------------------------------------------
# Single / bulk save
# ---------------------------------------------------------------------------


def save_correction(conn, *, document_id: str, page_number: int, block_id: str,
                    text: str, note: Optional[str] = None) -> dict:
    """Persist one human correction; returns ``{before, after, origin, ...}``.

    ``corrected_by`` is always ``"human"`` (UI edits).  Rules:

    * the block **must exist** in ``ocr_blocks`` — inventing a block id would
      create a ``corrections`` row that the ``LEFT JOIN`` view can never show,
      so a typo'd id raises :class:`KeyError` instead of silently vanishing;
    * writing the same text twice is fine (idempotent upsert);
    * writing back exactly ``original_text`` **deletes** the correction — the
      effective text is identical either way, and keeping a row whose content
      equals the original would make the block look "corrected" forever
      (``text_origin`` would stay ``human``, and ``revert_llm`` / the UI badge
      would lie).  The result is flagged ``reverted: True``.
    """
    if not isinstance(text, str):
        raise TypeError(f"校正文本必须是字符串，收到 {type(text).__name__}")
    block_id = str(block_id)
    page_number = int(page_number)

    block = _blocks_by_id(conn, document_id, page_number).get(block_id)
    if block is None:
        raise KeyError(
            f"块不存在：document={document_id} page={page_number} block_id={block_id}"
            f"（校正只能落在已识别的块上，不允许凭空造块）")
    original = str(block["original_text"] or "")
    view = _effective_by_id(conn, document_id, page_number).get(block_id) or {}
    before = view.get("effective_text")

    if text == original:
        removed = storage.delete_correction(conn, document_id, page_number, block_id)
        return {
            "before": before, "after": text, "origin": "original",
            "reverted": True, "deleted": bool(removed),
            "document_id": document_id, "page_number": page_number, "block_id": block_id,
        }

    provenance: dict[str, Any] = {"by": "human", "ts": time.time()}
    if note:
        provenance["note"] = str(note)
    storage.upsert_correction(conn, document_id=document_id, page_number=page_number,
                              block_id=block_id, corrected_text=text,
                              corrected_by="human", provenance=provenance)
    return {
        "before": before, "after": text, "origin": "human",
        "reverted": False, "deleted": False,
        "document_id": document_id, "page_number": page_number, "block_id": block_id,
    }


def save_corrections_bulk(conn, document_id: str, rows: list[dict]) -> dict:
    """Apply many UI edits in **one transaction**; bad rows are skipped, not fatal.

    ``rows`` items look like ``{"page_number", "block_id", "text"}``
    (``corrected_text`` is accepted as an alias — the frontend already uses
    that name in one place).  A batch save must never lose the edits the user
    made on the *other* pages of a long book, which is why a missing block is
    reported in ``skipped`` rather than raising halfway through.

    Atomicity: everything that survived validation is written inside a single
    ``storage._transaction`` (DESIGN §4 mandates that helper for every write;
    it nests safely and is what ``upsert_corrections_bulk`` itself uses), so a
    failure mid-batch rolls the whole batch back instead of leaving half the
    page edited.

    Returns ``{"saved": int, "reverted": int, "skipped": [{"block_id", "reason", ...}]}``.
    """
    saved = 0
    reverted = 0
    skipped: list[dict] = []
    prepared: list[dict] = []
    reverts: list[tuple[int, str]] = []
    page_cache: dict[int, dict[str, dict]] = {}

    for raw in rows or []:
        if not isinstance(raw, dict):
            skipped.append({"block_id": None, "reason": "行必须是对象（dict）"})
            continue
        block_id = raw.get("block_id")
        page_raw = raw.get("page_number")
        text = raw.get("text")
        if text is None:
            text = raw.get("corrected_text")
        note = raw.get("note")
        ident = {"block_id": None if block_id is None else str(block_id),
                 "page_number": page_raw}
        if block_id is None or str(block_id) == "" or page_raw is None or text is None:
            skipped.append({**ident, "reason": "缺少 page_number / block_id / text"})
            continue
        try:
            page_number = int(page_raw)
        except (TypeError, ValueError):
            skipped.append({**ident, "reason": f"page_number 不是整数：{page_raw!r}"})
            continue
        if not isinstance(text, str):
            skipped.append({**ident, "reason": f"校正文本必须是字符串，收到 {type(text).__name__}"})
            continue
        block_id = str(block_id)
        if page_number not in page_cache:
            page_cache[page_number] = _blocks_by_id(conn, document_id, page_number)
        block = page_cache[page_number].get(block_id)
        if block is None:
            skipped.append({"block_id": block_id, "page_number": page_number,
                            "reason": "块不存在（未识别到该 block_id）"})
            continue
        ident = {"block_id": block_id, "page_number": page_number}
        original = str(block["original_text"] or "")
        if text == original:
            reverts.append((page_number, block_id))
            continue
        prov: dict[str, Any] = {"by": "human", "ts": time.time(), "bulk": True}
        if note:
            prov["note"] = str(note)
        prepared.append({"document_id": document_id, "page_number": page_number,
                         "block_id": block_id, "corrected_text": text,
                         "corrected_by": "human", "provenance": prov})

    with storage._transaction(conn):  # noqa: SLF001 — DESIGN §4 规定的唯一写事务入口
        saved += storage.upsert_corrections_bulk(conn, prepared)
        for page_number, block_id in reverts:
            if storage.delete_correction(conn, document_id, page_number, block_id):
                reverted += 1

    return {"saved": saved, "reverted": reverted, "skipped": skipped,
            "requested": len(rows or [])}


# ---------------------------------------------------------------------------
# Reverting
# ---------------------------------------------------------------------------


def revert_correction(conn, document_id: str, page_number: int, block_id: str) -> bool:
    """Drop one correction → the block falls back to ``original_text`` via the view."""
    return storage.delete_correction(conn, document_id, int(page_number), str(block_id))


def revert_llm_page(conn, document_id: str, page_number: int) -> int:
    """Undo every LLM suggestion on one page (requirement #7's "一键回退")."""
    return storage.delete_corrections_by(conn, document_id, int(page_number), "llm")


def revert_all_llm(conn, document_id: str) -> int:
    """Undo all LLM corrections in the whole document; human edits are untouched."""
    return storage.delete_corrections_by(conn, document_id, None, "llm")


# ---------------------------------------------------------------------------
# Diffs (character level — CJK has no word boundaries)
# ---------------------------------------------------------------------------


def diff_block(original: str, corrected: str) -> list[dict]:
    """Character-level diff for the two-pane highlight in ``DocumentReview.vue``.

    ``SequenceMatcher(None, a, b)`` compares **characters**, which is exactly
    what Chinese needs (splitting Latin into words here would make CJK/Latin
    mixed books inconsistent).  ``text`` is always the *display* side: the new
    content for ``insert``/``replace`` and the removed content for ``delete``;
    ``replace`` additionally carries ``before`` so the UI can show both sides.
    """
    a = "" if original is None else str(original)
    b = "" if corrected is None else str(corrected)
    out: list[dict] = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b).get_opcodes():
        if tag == "equal":
            out.append({"op": "equal", "text": a[i1:i2]})
        elif tag == "insert":
            out.append({"op": "insert", "text": b[j1:j2]})
        elif tag == "delete":
            out.append({"op": "delete", "text": a[i1:i2]})
        else:  # replace
            out.append({"op": "replace", "text": b[j1:j2], "before": a[i1:i2]})
    return out


def page_diff(conn, document_id: str, page_number: int) -> list[dict]:
    """Diffs of every corrected block on one page, in reading order."""
    out: list[dict] = []
    for row in storage.effective_blocks(conn, document_id, int(page_number)):
        corrected = row.get("corrected_text")
        if corrected is None:
            continue
        original = str(row.get("original_text") or "")
        out.append({
            "page_number": int(row["page_number"]),
            "block_id": str(row["block_id"]),
            "order_index": int(row.get("order_index") or 0),
            "block_kind": row.get("block_kind"),
            "corrected_by": row.get("corrected_by"),
            "provenance": row.get("provenance"),
            "original": original,
            "corrected": str(corrected),
            "ops": diff_block(original, str(corrected)),
        })
    return out


def correction_summary(conn, document_id: str) -> dict:
    """Doc-level counts in the shape the UI/stats bar expects.

    ``storage.correction_stats`` returns ``{human, llm, pages_touched}``; the
    review bundle / stats bar wants ``{total, corrected, by_human, by_llm}``,
    and the conversion is done here so no caller has to remember it.
    """
    raw = storage.correction_stats(conn, document_id)
    human = int(raw.get("human") or 0)
    llm = int(raw.get("llm") or 0)
    return {"total": storage.block_count(conn, document_id),
            "corrected": human + llm, "by_human": human, "by_llm": llm,
            "pages_touched": int(raw.get("pages_touched") or 0)}


# ---------------------------------------------------------------------------
# Self-test entry (run: python document_processing/correction.py)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import tempfile
    from pathlib import Path

    say = lambda s: print(s, file=sys.stderr)  # noqa: E731 — 人读诊断走 stderr，stdout 只留协议

    say("# correction.py self-test")
    with tempfile.TemporaryDirectory() as td:
        conn = storage.open_db(Path(td) / "documents.db")
        storage.create_document(conn, doc_id="selftest", source_pdf=Path(td) / "s.pdf",
                                workdir=td, output_dir=td)
        blocks = [
            models.TextBlock(page_number=0, block_id=models.TextBlock.make_block_id(0, 0),
                         original_text="雾从河面上升起来，像一匹缓慢展开的灰布。",
                         confidence=0.71, source_type="ocr"),
            models.TextBlock(page_number=0, block_id=models.TextBlock.make_block_id(0, 1),
                         original_text="林秋站在桥栏边。", confidence=1.0),
        ]
        say(f"# insert_blocks = {storage.insert_blocks(conn, blocks, 'selftest')}")

        res = save_correction(conn, document_id="selftest", page_number=0,
                              block_id=blocks[0].block_id,
                              text="雾从河面上升起来，像一匹缓慢展开的灰布。 ",
                              note="补一个空格")
        say(f"# save → {res['origin']} / reverted={res['reverted']}")
        eb = storage.effective_blocks(conn, "selftest", 0)
        say(f"# effective_text[0] = {eb[0]['effective_text']!r} origin={eb[0]['text_origin']!r}")
        say(f"# original_text[0] 未被改动 = "
            f"{eb[0]['original_text'] == blocks[0].original_text}")

        try:
            save_correction(conn, document_id="selftest", page_number=0,
                            block_id="p9999b999", text="凭空造块")
            say("# ★ 未抛 KeyError（不符合预期）")
        except KeyError as exc:
            say(f"# 不存在的块 → KeyError: {str(exc)[:48]}…")

        back = save_correction(conn, document_id="selftest", page_number=0,
                               block_id=blocks[0].block_id, text=blocks[0].original_text)
        say(f"# 写回原文 → reverted={back['reverted']} origin={back['origin']}")

        bulk = save_corrections_bulk(conn, "selftest", [
            {"page_number": 0, "block_id": blocks[1].block_id, "text": "林秋倚着桥栏。"},
            {"page_number": 0, "block_id": "p0000b500", "text": "不存在的块"},
        ])
        say(f"# bulk saved={bulk['saved']} skipped={len(bulk['skipped'])} "
            f"reason={bulk['skipped'][0]['reason'] if bulk['skipped'] else ''}")

        d = diff_block("林秋站在桥栏边。", "林秋倚着桥栏边。")
        say(f"# diff_block ops = {[x['op'] for x in d]} → {d}")
        say(f"# page_diff 条数 = {len(page_diff(conn, 'selftest', 0))}")
        say(f"# summary = {correction_summary(conn, 'selftest')}")
        say(f"# revert_all_llm = {revert_all_llm(conn, 'selftest')} (人工校正不受影响)")
        conn.close()

    models.emit_log("correction.py 自测完成", level="info")
