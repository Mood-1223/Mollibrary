"""Page review state machine + the per-page payload the proofreading UI renders.

Two independent notions of "this page needs attention" live here and **must
not be conflated**:

``page_states.needs_review``
    **Machine** verdict — ``reading_order.needs_review`` set it during the
    ``order`` stage because the reading-order confidence was low.  Written by
    the pipeline, read by the UI as "机器觉得可疑".

``page_states.review_status``
    **Human** progress — ``unreviewed → in_progress → approved``, plus
    ``flagged`` reachable from anywhere.  Written only by this module.

``set_page_review_status`` therefore never touches ``needs_review`` (and vice
versa: nothing in the pipeline writes ``review_status``), so a page can be
"machine-suspicious and already approved" or "machine-clean and flagged by a
human" without either signal clobbering the other.

Transition table (``_ALLOWED``): anything that is not listed raises
:class:`ValueError`.  In particular ``approved → unreviewed`` is illegal —
``unreviewed`` is the initial state the analyze stage produces, and letting a
click reset it would silently erase review progress from ``review_progress``.
"""

from __future__ import annotations

import bisect
import logging
import sys
from typing import Any, Optional

try:
    from . import models, storage
except ImportError:  # 直接以脚本方式运行（python document_processing/review_store.py）
    import models  # type: ignore[no-redef]
    import storage  # type: ignore[no-redef]

logger = logging.getLogger(__name__)

#: 合法的人工审核状态迁移（同状态重复提交视为幂等，见 _check_transition）
_ALLOWED: dict[str, frozenset[str]] = {
    "unreviewed": frozenset({"in_progress", "approved", "flagged"}),
    "in_progress": frozenset({"approved", "flagged"}),
    "approved": frozenset({"in_progress", "flagged"}),
    "flagged": frozenset({"in_progress", "approved", "flagged"}),
}


def _validate_status(status: str) -> str:
    if status not in models.REVIEW_STATES:
        raise ValueError(
            f"未知审核状态：{status!r}（可选：{list(models.REVIEW_STATES)}）")
    return str(status)


def _check_transition(current: str, target: str) -> None:
    """Raise ``ValueError`` unless ``current → target`` is legal (same = idempotent)."""
    if current == target:
        return  # REST 重试 / 重复点击必须幂等，不能报错
    allowed = _ALLOWED.get(current, frozenset())
    if target not in allowed:
        hint = "（unreviewed 是分析阶段产出的初始态，不允许由人工回退）" if target == "unreviewed" else ""
        raise ValueError(
            f"非法的审核状态迁移：{current} → {target}{hint}。"
            f"{current} 只能迁到：{sorted(allowed)}")


def _page_numbers(conn, document_id: str) -> list[int]:
    """All page numbers of the document, ascending (page_states is the page set)."""
    rows = storage.list_page_states(conn, document_id, limit=None)
    return sorted(int(r["page_number"]) for r in rows)


# ---------------------------------------------------------------------------
# Writes
# ---------------------------------------------------------------------------


def set_page_review_status(conn, document_id: str, page_number: int, status: str) -> None:
    """Move one page through the review state machine (validates the edge).

    Raises :class:`ValueError` for an unknown status or an illegal transition,
    :class:`KeyError` for a page the document does not have.  ``needs_review``
    is deliberately left alone (machine vs. human, see module docstring).
    """
    status = _validate_status(status)
    page_number = int(page_number)
    if page_number < 0:
        raise ValueError(f"页号不能为负：{page_number}")
    current = storage.get_page_state(conn, document_id, page_number)
    if current is None:
        raise KeyError(
            f"文档 {document_id} 没有第 {page_number} 页的分析记录，无法设置审核状态"
            f"（请先跑 analyze/order 阶段）")
    _check_transition(str(current.get("review_status") or "unreviewed"), status)
    storage.upsert_page_state(conn, document_id, page_number, review_status=status)


def mark_page_in_progress(conn, document_id: str, page_number: int) -> None:
    """``unreviewed``/``approved``/``flagged`` → ``in_progress``."""
    set_page_review_status(conn, document_id, page_number, "in_progress")


def approve_page(conn, document_id: str, page_number: int) -> None:
    """Mark the page as reviewed by a human."""
    set_page_review_status(conn, document_id, page_number, "approved")


def flag_page(conn, document_id: str, page_number: int, *,
              reason: Optional[str] = None) -> None:
    """Flag a page for later attention — legal from **every** state.

    ``reason`` 落库到 ``page_states.review_note``（CCR-D1，SCHEMA v3）：它是人工
    「为什么标记」的自由文本，与机器判定的 ``needs_review``、人工进度的 ``review_status``
    三者语义独立、互不覆盖（``upsert_page_state`` 是部分字段 UPDATE，不会动 review_status）。
    审核 UI 据此显示标记原因；同时 echo 到日志便于运维。``reason=None`` 时只置 flagged、不清旧注记。
    """
    set_page_review_status(conn, document_id, page_number, "flagged")
    if reason is not None:
        storage.upsert_page_state(conn, document_id, page_number, review_note=reason)
        logger.warning("第 %s 页标记待处理：%s", page_number, reason)


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


def review_progress(conn, document_id: str) -> dict:
    """Review bar payload: page counts per state + machine-suspicion count."""
    counts = storage.count_pages_by_review(conn, document_id)
    unreviewed = int(counts.get("unreviewed") or 0)
    in_progress = int(counts.get("in_progress") or 0)
    approved = int(counts.get("approved") or 0)
    flagged = int(counts.get("flagged") or 0)
    total = unreviewed + in_progress + approved + flagged
    needs_review_auto = len(storage.list_page_states(
        conn, document_id, filter="needs_review", limit=None))
    pct = round(approved * 100.0 / total, 1) if total else 0.0
    return {
        "total": total,
        "unreviewed": unreviewed,
        "in_progress": in_progress,
        "approved": approved,
        "flagged": flagged,
        "pct_approved": pct,
        "needs_review_auto": needs_review_auto,
    }


def next_unreviewed_page(conn, document_id: str, after: int = -1) -> Optional[int]:
    """Next page that still wants a human, or ``None`` when the book is done.

    Machine-suspicious pages (``needs_review = 1``) are served **first**: the
    reviewer's time is best spent where the layout/OCR analysis was least
    confident, so a suspicious page anywhere after ``after`` outranks a plain
    one.  Ties break by page number, and ``approved`` pages are never returned.
    """
    after = int(after)
    todo: list[tuple[int, int]] = []
    for row in storage.list_page_states(conn, document_id, limit=None):
        page = int(row["page_number"])
        if page <= after:
            continue
        if str(row.get("review_status") or "unreviewed") == "approved":
            continue
        todo.append((page, 1 if int(row.get("needs_review") or 0) == 1 else 0))
    if not todo:
        return None
    # 先按「机器判定可疑」分组，组内再按页号升序（min 对 (page, sus) 元组排序
    # 会变成先比页号，所以这里显式分两步）
    sus = [page for page, flag in todo if flag]
    return min(sus) if sus else min(page for page, _flag in todo)


def _neighbors(pages: list[int], page_number: int) -> tuple[Optional[int], Optional[int]]:
    """Adjacent existing pages (``None`` at either boundary — page 0 has no prev).

    ★ 目标页**不在**列表里时（续跑没分析到这一页 / 页号越界）二分给出的是插入点
    而不是命中位置，``pages[i]`` 已经是「下一页」了 —— 不加这个分支，prev/next
    会整体错一位，UI 的「下一页」会跳回当前页。
    """
    page_number = int(page_number)
    i = bisect.bisect_left(pages, page_number)
    prev_page = pages[i - 1] if i > 0 else None
    if i < len(pages) and pages[i] == page_number:
        next_page = pages[i + 1] if i + 1 < len(pages) else None
    else:
        next_page = pages[i] if i < len(pages) else None
    return prev_page, next_page


def page_review_bundle(conn, document_id: str, page_number: int) -> dict:
    """Everything ``DocumentReview.vue`` needs to render one page in one call.

    ``stats`` is computed from the view rows of *this page*
    (``text_origin ∈ original|human|llm``) rather than from
    ``storage.correction_stats``, which is document-scoped and returns a
    different shape (``{human, llm, pages_touched}``).
    """
    page_number = int(page_number)
    blocks = storage.effective_blocks(conn, document_id, page_number)
    human = sum(1 for b in blocks if b.get("text_origin") == "human")
    llm = sum(1 for b in blocks if b.get("text_origin") == "llm")
    prev_page, next_page = _neighbors(_page_numbers(conn, document_id), page_number)
    return {
        "page_state": storage.get_page_state(conn, document_id, page_number),
        "blocks": blocks,
        "prev_page": prev_page,
        "next_page": next_page,
        "stats": {"total": len(blocks), "corrected": human + llm,
                  "by_human": human, "by_llm": llm},
    }


def list_pages_for_review(conn, document_id: str, *, filter: Optional[str] = None,
                          offset: int = 0, limit: int = 50) -> list[dict]:
    """Paged page-state list for the review sidebar.

    ``filter`` is passed straight to ``storage.list_page_states`` and accepts
    ``needs_review`` (machine), any of ``models.REVIEW_STATES`` (human), or a
    ``page_kind``; ``limit=None`` returns everything.
    """
    return storage.list_page_states(conn, document_id, filter=filter,
                                    offset=int(offset),
                                    limit=None if limit is None else int(limit))


def can_build(conn, document_id: str) -> tuple[bool, list[str]]:
    """Gate the build for ``mode == "review"`` documents.

    * no blocks at all → refuse (a book made of nothing is never what the
      user meant, whatever the mode);
    * ``mode == "review"`` with flagged pages → refuse and name each page;
    * ``mode == "auto"`` → never blocked by review state.
    """
    reasons: list[str] = []
    doc: Optional[dict] = storage.get_document(conn, document_id)
    if doc is None:
        return False, [f"文档不存在：{document_id}"]
    if storage.block_count(conn, document_id) == 0:
        return False, ["文档尚无 OCR/提取结果"]
    if str(doc.get("mode") or "auto") == "review":
        for row in storage.list_page_states(conn, document_id, filter="flagged",
                                            limit=None):
            reasons.append(f"第 {int(row['page_number']) + 1} 页被标记为待处理")
    if reasons:
        return False, reasons
    return True, []


def review_snapshot(conn, document_id: str) -> dict:
    """Compact summary for ``GET /api/doc/status`` style endpoints."""
    progress: dict[str, Any] = review_progress(conn, document_id)
    summary: dict[str, Any] = {}
    try:
        from . import correction  # 仅取全书校正计数；避免顶层循环依赖
    except ImportError:  # 脚本模式
        import correction  # type: ignore[no-redef]
    summary = correction.correction_summary(conn, document_id)
    ok, reasons = can_build(conn, document_id)
    return {"progress": progress, "corrections": summary,
            "can_build": ok, "build_blockers": reasons,
            "next_page": next_unreviewed_page(conn, document_id)}


# ---------------------------------------------------------------------------
# Self-test entry (run: python document_processing/review_store.py)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import tempfile
    from pathlib import Path

    say = lambda s: print(s, file=sys.stderr)  # noqa: E731

    say("# review_store.py self-test")
    with tempfile.TemporaryDirectory() as td:
        conn = storage.open_db(Path(td) / "documents.db")
        storage.create_document(conn, doc_id="selftest", source_pdf=Path(td) / "s.pdf",
                                workdir=td, output_dir=td, mode="review")
        for p in range(4):
            storage.upsert_page_state(conn, "selftest", p, page_kind="text",
                                      char_count=120, block_count=3,
                                      needs_review=(p == 2))
        storage.insert_blocks(conn, [models.TextBlock(
            page_number=2, block_id=models.TextBlock.make_block_id(2, 0),
            original_text="这一页阅读顺序可疑。", confidence=0.4)], "selftest")

        mark_page_in_progress(conn, "selftest", 0)
        approve_page(conn, "selftest", 0)
        say(f"# 第 0 页 approved，needs_review 仍由机器决定 = "
            f"{storage.get_page_state(conn, 'selftest', 0)['needs_review']}")
        try:
            set_page_review_status(conn, "selftest", 0, "unreviewed")
            say("# ★ approved → unreviewed 竟然通过了")
        except ValueError as exc:
            say(f"# 非法迁移被拒：{str(exc)[:60]}…")
        flag_page(conn, "selftest", 1, reason="双栏顺序错乱")

        say(f"# next_unreviewed_page() = {next_unreviewed_page(conn, 'selftest')} "
            f"(机器可疑的第 3 页优先)")
        say(f"# next_unreviewed_page(after=2) = {next_unreviewed_page(conn, 'selftest', after=2)}")
        say(f"# review_progress = {review_progress(conn, 'selftest')}")
        bundle = page_review_bundle(conn, "selftest", 0)
        say(f"# bundle keys = {sorted(bundle)} | prev={bundle['prev_page']} "
            f"next={bundle['next_page']} stats={bundle['stats']}")
        say(f"# 第 0 页 prev 边界 = {bundle['prev_page'] is None}")
        say(f"# pages(filter='needs_review') = "
            f"{[r['page_number'] for r in list_pages_for_review(conn, 'selftest', filter='needs_review')]}")
        say(f"# can_build (有 flagged) = {can_build(conn, 'selftest')}")
        set_page_review_status(conn, "selftest", 1, "in_progress")
        approve_page(conn, "selftest", 1)
        for p in (2, 3):
            approve_page(conn, "selftest", p)
        say(f"# can_build (全部通过) = {can_build(conn, 'selftest')}")
        say(f"# review_snapshot = {review_snapshot(conn, 'selftest')}")
        conn.close()

    models.emit_log("review_store.py 自测完成", level="info")
