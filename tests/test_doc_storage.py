"""Tests for document_processing.storage — schema, immutability, view semantics.

The heavy-hitters (DESIGN.md hard requirements #5/#6/#9):
* ocr_blocks.original_text is byte-immutable (INSERT OR IGNORE + source scan).
* corrections live in their own table; v_effective_blocks COALESCEs them.
* WAL + busy_timeout let two writers interleave without "database is locked".
"""

from __future__ import annotations

import ast
import json
import re
import sqlite3
from pathlib import Path

import pytest

from document_processing import config as dp_config
from document_processing import models, storage

DOC = "doc-a"


def mkdoc(conn, doc_id: str = DOC):
    storage.create_document(conn, doc_id=doc_id, source_pdf="/nowhere/x.pdf",
                            workdir="/tmp/w", output_dir="/tmp/o")
    return doc_id


def blk(page: int, idx: int, text: str, **kw) -> models.TextBlock:
    return models.TextBlock(
        page_number=page,
        block_id=models.TextBlock.make_block_id(page, idx),
        original_text=text,
        confidence=kw.pop("confidence", 1.0),
        source_type=kw.pop("source_type", "textlayer"),
        **kw,
    )


# ---------------------------------------------------------------------------
# 1. schema
# ---------------------------------------------------------------------------


def test_init_db_idempotent_and_complete(db):
    storage.init_db(db)  # 第二次（fixture 已跑过一次）
    storage.init_db(db)
    names = {r["name"] for r in db.execute(
        "SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
    for expected in ("documents", "jobs", "page_states", "ocr_blocks", "corrections",
                     "chapters", "outputs", "qc_reports", "v_effective_blocks"):
        assert expected in names
    assert db.execute("PRAGMA user_version").fetchone()[0] == storage.SCHEMA_VERSION
    assert db.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert db.execute("PRAGMA busy_timeout").fetchone()[0] == 10000


def test_connect_creates_parent_dirs(tmp_path):
    conn = storage.connect(tmp_path / "deep" / "nest" / "documents.db")
    assert (tmp_path / "deep" / "nest").is_dir()
    conn.close()


# ---------------------------------------------------------------------------
# 2. original_text immutability（硬性要求 #5 的落地点）
# ---------------------------------------------------------------------------


def test_insert_blocks_returns_added_count(db):
    mkdoc(db)
    blocks = [blk(0, 0, "第一段"), blk(0, 1, "第二段"), blk(1, 0, "第二页")]
    assert storage.insert_blocks(db, blocks, DOC) == 3
    assert storage.block_count(db, DOC) == 3


def test_original_text_is_immutable(db):
    mkdoc(db)
    first = [blk(0, 0, "原始识别文本 ✓", confidence=0.91)]
    assert storage.insert_blocks(db, first, DOC) == 1
    # 再次插入同一 block_id、文本/置信度/坐标全不同 → 必须被忽略
    dup = [blk(0, 0, "篡改后的文本 ✗", confidence=0.1, bbox=(9, 9, 9, 9))]
    assert storage.insert_blocks(db, dup, DOC) == 0
    row = storage.page_blocks(db, DOC, 0)[0]
    assert row["original_text"] == "原始识别文本 ✓"          # 逐字节不变
    assert row["confidence"] == pytest.approx(0.91)          # 其余列也不变
    assert row["bbox"] is None
    assert storage.block_count(db, DOC) == 1
    # 部分重复 + 部分新增：只统计新增
    mixed = [blk(0, 0, "再来一次"), blk(0, 1, "新块")]
    assert storage.insert_blocks(db, mixed, DOC) == 1
    assert storage.page_blocks(db, DOC, 0)[0]["original_text"] == "原始识别文本 ✓"


def test_to_row_column_order_matches_insert_sql():
    """to_row 与 _SQL_INSERT_BLOCK 的列序契约（防以后错位）。"""
    sql = storage._SQL_INSERT_BLOCK
    cols = re.search(r"INTO ocr_blocks \(([^)]+)\)", sql).group(1)
    col_list = [c.strip() for c in cols.split(",")]
    placeholders = sql.count("?")
    b = blk(7, 2, "文字", confidence=0.5, bbox=(1.0, 2.0, 3.0, 4.0),
            ocr_engine="rapidocr", lang_hint="zh")
    row = b.to_row(DOC)
    assert len(col_list) == placeholders == len(row) == 12
    expected = ["document_id", "page_number", "block_id", "original_text", "bbox",
                "confidence", "source_type", "ocr_engine", "block_kind",
                "order_index", "lang_hint", "created_at"]
    assert col_list == expected
    assert row[0] == DOC and row[2] == "p0007b002" and row[3] == "文字"
    assert json.loads(row[4]) == [1.0, 2.0, 3.0, 4.0]


# ---------------------------------------------------------------------------
# 3. 源码级红线扫描
# ---------------------------------------------------------------------------

_STORAGE_SRC = Path(storage.__file__).read_text(encoding="utf-8")


def _string_constants(src: str) -> list[str]:
    """全部「可执行」字符串常量；跳过 docstring（它们不会成为 SQL）。"""
    tree = ast.parse(src)
    skip_ids = set()
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(body, list) and body:
            first = body[0]
            if (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
                    and isinstance(first.value.value, str)):
                skip_ids.add(id(first.value))
    out: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if id(node) not in skip_ids:
                out.append(node.value)
        elif isinstance(node, ast.JoinedStr):  # f-string 的字面片段也算进来
            for part in node.values:
                if isinstance(part, ast.Constant) and isinstance(part.value, str):
                    out.append(part.value)
    return out


def _function_constants(src: str, func_name: str) -> list[str]:
    """某函数体内出现的全部字符串常量（跳过其 docstring）。"""
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == func_name:
            doc_node: ast.AST | None = None
            if (node.body and isinstance(node.body[0], ast.Expr)
                    and isinstance(node.body[0].value, ast.Constant)
                    and isinstance(node.body[0].value.value, str)):
                doc_node = node.body[0].value
            consts: list[str] = []
            for sub in ast.walk(node):
                if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                    if sub is not doc_node:
                        consts.append(sub.value)
                elif isinstance(sub, ast.JoinedStr):
                    consts.extend(p.value for p in sub.values
                                  if isinstance(p, ast.Constant) and isinstance(p.value, str))
            return consts
    raise AssertionError(f"storage.py 缺少函数 {func_name}")


def test_no_sql_assigns_original_text():
    """不存在任何把 original_text = 赋值的 SQL/代码行（逐行扫描）。"""
    for i, line in enumerate(_STORAGE_SRC.splitlines(), 1):
        assert not re.search(r"original_text\s*=(?!=)", line), f"storage.py:{i} 出现 original_text 赋值"


def test_original_text_only_in_create_insert_select():
    """含 original_text 的（可执行）字符串常量只能是 CREATE / INSERT 列清单 / SELECT。"""
    seen = 0
    for s in _string_constants(_STORAGE_SRC):
        if "original_text" in s:
            seen += 1
            assert re.search(r"CREATE TABLE|INSERT (?:OR IGNORE )?INTO|SELECT", s, re.I), \
                f"original_text 出现在非法上下文中: {s[:80]!r}"
    assert seen >= 2  # DDL + INSERT 至少两处，防止扫描逻辑空转


def test_single_update_entry_point_for_ocr_blocks():
    """UPDATE ocr_blocks 只允许 update_block_layout(+批量版 R14)，且不碰 original_text。"""
    tree = ast.parse(_STORAGE_SRC)
    users = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            for sub in ast.walk(node):
                if (isinstance(sub, ast.Constant) and isinstance(sub.value, str)
                        and re.search(r"UPDATE\s+ocr_blocks", sub.value, re.I)):
                    users.append(node.name)
    assert sorted(set(users)) == ["update_block_layout", "update_block_layout_bulk"], \
        f"UPDATE ocr_blocks 泄漏到其它函数: {users}"
    allowed = {"order_index", "block_kind", "confidence", "lang_hint"}
    for fname in ("update_block_layout", "update_block_layout_bulk"):
        consts = _function_constants(_STORAGE_SRC, fname)
        assert not any("original_text" in s for s in consts), fname
        # 函数内出现的孤立 SET 片段列只能是四列排版元数据
        for s in consts:
            m = re.fullmatch(r"(\w+)\s*=\s*\?", s.strip())
            if m:
                assert m.group(1) in allowed, (fname, s)
            # 批量版用 COALESCE(?, col) 表达「None = 不动这一列」，同样只许那四列
            for col in re.findall(r"COALESCE\(\s*\?\s*,\s*(\w+)\s*\)", s):
                assert col in allowed, (fname, col)
    # 公开签名不得提供更多可写列
    import inspect
    params = set(inspect.signature(storage.update_block_layout).parameters)
    assert params == {"conn", "document_id", "page_number", "block_id"} | allowed
    assert set(inspect.signature(storage.update_block_layout_bulk).parameters) == {
        "conn", "document_id", "page_number", "rows"}


def test_f0_modules_are_pure_stdlib():
    """红线：models/config/storage 不得 import 重依赖，且无绝对路径默认值。"""
    forbidden = re.compile(r"^\s*(?:import|from)\s+(fitz|pymupdf|ebooklib|rapidocr"
                           r"|rapidocr_onnxruntime|onnxruntime|openai|PIL|requests|httpx)\b",
                           re.M)
    for mod in (models, dp_config, storage):
        src = Path(mod.__file__).read_text(encoding="utf-8")
        m = forbidden.search(src)
        assert not m, f"{mod.__name__} 导入了重依赖: {m.group(0) if m else ''}"
        assert "/home/lain" not in src and "/usr/bin" not in src and "C:\\" not in src


# ---------------------------------------------------------------------------
# 4. v_effective_blocks 语义
# ---------------------------------------------------------------------------


def test_effective_blocks_view_semantics(db):
    mkdoc(db)
    storage.insert_blocks(db, [blk(0, 0, "原文内容")], DOC)

    eb = storage.effective_blocks(db, DOC, 0)[0]
    assert eb["effective_text"] == "原文内容"
    assert eb["text_origin"] == "original"
    assert eb["corrected_text"] is None

    storage.upsert_correction(db, document_id=DOC, page_number=0, block_id="p0000b000",
                              corrected_text="人工校正后", corrected_by="human",
                              provenance={"note": "测试"})
    eb = storage.effective_blocks(db, DOC, 0)[0]
    assert eb["effective_text"] == "人工校正后"
    assert eb["text_origin"] == "human"
    assert json.loads(eb["provenance"])["note"] == "测试"
    # 原文列仍是原值（要求 #6）
    raw = storage.page_blocks(db, DOC, 0)[0]
    assert raw["original_text"] == "原文内容"

    # 更新校正（upsert）
    storage.upsert_correction(db, document_id=DOC, page_number=0, block_id="p0000b000",
                              corrected_text="改了两遍", corrected_by="llm",
                              provenance={"model": "qwen3-4b"})
    eb = storage.effective_blocks(db, DOC, 0)[0]
    assert eb["effective_text"] == "改了两遍" and eb["text_origin"] == "llm"

    # 删除校正 → 视图自动回退原文
    assert storage.delete_correction(db, DOC, 0, "p0000b000") is True
    eb = storage.effective_blocks(db, DOC, 0)[0]
    assert eb["effective_text"] == "原文内容" and eb["text_origin"] == "original"
    assert storage.delete_correction(db, DOC, 0, "p0000b000") is False  # 已不存在
    assert storage.page_blocks(db, DOC, 0)[0]["original_text"] == "原文内容"


def test_iter_effective_book_order_and_body_only(db):
    mkdoc(db)
    storage.insert_blocks(db, [
        blk(0, 1, "p0b1", order_index=1),
        blk(0, 0, "p0b0", order_index=0, block_kind="header"),
        blk(1, 0, "p1b0", order_index=0),
    ], DOC)
    all_blocks = list(storage.iter_effective_book(db, DOC, body_only=False))
    assert [b["effective_text"] for b in all_blocks] == ["p0b0", "p0b1", "p1b0"]
    body = list(storage.iter_effective_book(db, DOC))
    assert [b["effective_text"] for b in body] == ["p0b1", "p1b0"]
    for b in body:
        assert b["block_kind"] == "body"
        assert b["text_origin"] == "original"


# ---------------------------------------------------------------------------
# 5. update_block_layout
# ---------------------------------------------------------------------------


def test_update_block_layout_changes_layout_not_text(db):
    mkdoc(db)
    storage.insert_blocks(db, [blk(0, 0, "不许变的原文", block_kind="unknown")], DOC)
    ok = storage.update_block_layout(db, DOC, 0, "p0000b000",
                                     order_index=5, block_kind="page_number",
                                     confidence=0.7, lang_hint="zh")
    assert ok is True
    row = storage.page_blocks(db, DOC, 0)[0]
    assert row["order_index"] == 5
    assert row["block_kind"] == "page_number"
    assert row["confidence"] == pytest.approx(0.7)
    assert row["lang_hint"] == "zh"
    assert row["original_text"] == "不许变的原文"          # 布局更新 ≠ 文本更新
    # 不存在的块 → False；非法 kind → ValueError；全 None → no-op False
    assert storage.update_block_layout(db, DOC, 9, "ghost", order_index=1) is False
    with pytest.raises(ValueError):
        storage.update_block_layout(db, DOC, 0, "p0000b000", block_kind="nonsense")
    assert storage.update_block_layout(db, DOC, 0, "p0000b000") is False


# ---------------------------------------------------------------------------
# 6. delete_document_blocks 需 confirm
# ---------------------------------------------------------------------------


def test_delete_document_blocks_requires_confirm(db):
    mkdoc(db)
    storage.insert_blocks(db, [blk(0, 0, "块1"), blk(1, 0, "块2")], DOC)
    storage.upsert_correction(db, document_id=DOC, page_number=0, block_id="p0000b000",
                              corrected_text="校正")
    with pytest.raises(RuntimeError):
        storage.delete_document_blocks(db, DOC)
    with pytest.raises(RuntimeError):
        storage.delete_document_blocks(db, DOC, confirm=False)
    assert storage.block_count(db, DOC) == 2  # 抛错不得产生半删状态
    n = storage.delete_document_blocks(db, DOC, confirm=True)
    assert n == 2
    assert storage.block_count(db, DOC) == 0
    assert storage.correction_stats(db, DOC) == {"human": 0, "llm": 0, "pages_touched": 0}


# ---------------------------------------------------------------------------
# 7. 双连接并发写（子进程 + server 两个 writer）
# ---------------------------------------------------------------------------


def test_two_writers_do_not_deadlock(tmp_path):
    dbp = tmp_path / "documents.db"
    w1 = storage.open_db(dbp)   # 模拟 make_ebook 子进程
    w2 = storage.open_db(dbp)   # 模拟 FastAPI server
    try:
        mkdoc(w1)
        errors: list[Exception] = []
        for page in range(20):                      # 200 个块
            try:
                storage.insert_blocks(w1, [blk(page, i, f"页{page}块{i}") for i in range(10)], DOC)
            except sqlite3.OperationalError as e:
                errors.append(e)
            if page < 5:                            # 50 条校正（前 5 页各 10）
                try:
                    for i in range(10):
                        storage.upsert_correction(
                            w2, document_id=DOC, page_number=page,
                            block_id=models.TextBlock.make_block_id(page, i),
                            corrected_text=f"校正{page}-{i}")
                except sqlite3.OperationalError as e:
                    errors.append(e)
        assert not errors, f"并发写失败: {errors}"
        assert storage.block_count(w2, DOC) == 200
        stats = storage.correction_stats(w2, DOC)
        assert stats["human"] == 50 and stats["pages_touched"] == 5
        # 跨连接可见（WAL 读己之读的写侧）
        eb = storage.effective_blocks(w2, DOC, 3)
        assert eb[0]["text_origin"] == "human"
    finally:
        w1.close()
        w2.close()


# ---------------------------------------------------------------------------
# 8. page_states 过滤 / 计数
# ---------------------------------------------------------------------------


def test_page_state_upsert_and_bulk(db):
    mkdoc(db)
    storage.upsert_page_state(db, DOC, 0, page_kind="text", char_count=120)
    storage.upsert_page_state(db, DOC, 0, review_status="approved")  # 部分更新
    row = storage.get_page_state(db, DOC, 0)
    assert row["page_kind"] == "text" and row["char_count"] == 120
    assert row["review_status"] == "approved"
    assert row["extract_state"] == "pending"  # schema 默认值
    storage.set_page_states_bulk(db, DOC, [
        models.PageInfo(1, "scanned", char_count=0),
        models.PageInfo(2, "mixed", char_count=15, needs_review=True, order_confidence=0.5),
    ])
    r2 = storage.get_page_state(db, DOC, 2)
    assert r2["needs_review"] == 1 and abs(r2["order_confidence"] - 0.5) < 1e-9
    with pytest.raises(ValueError):
        storage.upsert_page_state(db, DOC, 0, bogus_field=1)


def test_list_page_states_filters(db):
    mkdoc(db)
    storage.set_page_states_bulk(db, DOC, [
        models.PageInfo(0, "text"),
        models.PageInfo(1, "scanned", needs_review=True),
        models.PageInfo(2, "text"),
    ])
    storage.upsert_page_state(db, DOC, 1, review_status="flagged")
    storage.upsert_page_state(db, DOC, 2, review_status="approved")
    assert [p["page_number"] for p in storage.list_page_states(db, DOC)] == [0, 1, 2]
    assert [p["page_number"] for p in storage.list_page_states(db, DOC, filter="needs_review")] == [1]
    assert [p["page_number"] for p in storage.list_page_states(db, DOC, filter="unreviewed")] == [0]
    assert [p["page_number"] for p in storage.list_page_states(db, DOC, filter="approved")] == [2]
    assert [p["page_number"] for p in storage.list_page_states(db, DOC, filter="flagged")] == [1]
    assert [p["page_number"] for p in storage.list_page_states(db, DOC, filter="scanned")] == [1]
    assert [p["page_number"] for p in storage.list_page_states(db, DOC, filter="text")] == [0, 2]
    assert storage.list_page_states(db, DOC, limit=1) == \
        [storage.get_page_state(db, DOC, 0)]
    assert [p["page_number"] for p in storage.list_page_states(db, DOC, offset=1)] == [1, 2]
    assert len(storage.list_page_states(db, DOC, limit=None)) == 3
    with pytest.raises(ValueError):
        storage.list_page_states(db, DOC, filter="weird")


def test_count_pages_by_review(db):
    mkdoc(db)
    storage.set_page_states_bulk(db, DOC, [models.PageInfo(i, "text") for i in range(6)])
    storage.upsert_page_state(db, DOC, 1, review_status="approved")
    storage.upsert_page_state(db, DOC, 2, review_status="approved")
    storage.upsert_page_state(db, DOC, 3, review_status="in_progress")
    storage.upsert_page_state(db, DOC, 4, review_status="flagged")
    counts = storage.count_pages_by_review(db, DOC)
    assert counts == {"unreviewed": 2, "in_progress": 1, "approved": 2, "flagged": 1}
    assert sum(counts.values()) == 6


# ---------------------------------------------------------------------------
# 9. checkpoints（文件）
# ---------------------------------------------------------------------------


def _ckpt_cfg(tmp_path) -> dp_config.DocConfig:
    return dp_config.DocConfig(pdf="", doc_root=str(tmp_path / "doclib"), doc_id="ck")


def test_checkpoint_lifecycle(tmp_path):
    cfg = _ckpt_cfg(tmp_path)
    cfg.ensure_dirs()
    assert storage.stage_done(cfg, "analyze") is False
    for s in models.STAGES:
        storage.mark_stage_done(cfg, s)
    assert all(storage.stage_done(cfg, s) for s in models.STAGES)
    # 从 ocr 起重跑：ocr 及之后清掉，之前的保留
    storage.clear_checkpoints(cfg, from_stage="ocr")
    kept = ("analyze", "extract", "layout")
    cleared = ("ocr", "order", "chapters", "proofread", "epub", "convert", "qc")
    assert all(storage.stage_done(cfg, s) for s in kept)
    assert not any(storage.stage_done(cfg, s) for s in cleared)
    # 非法阶段名
    with pytest.raises(ValueError):
        storage.clear_checkpoints(cfg, from_stage="nope")
    # 全清 + 目录不存在时不炸
    storage.clear_checkpoints(cfg)
    assert not any(storage.stage_done(cfg, s) for s in models.STAGES)
    ghost = _ckpt_cfg(tmp_path / "second")  # 未 ensure_dirs
    storage.clear_checkpoints(ghost)
    assert storage.stage_done(ghost, "analyze") is False


# ---------------------------------------------------------------------------
# 其余 DAO（documents/jobs/chapters/outputs/qc/corrections bulk）
# ---------------------------------------------------------------------------


def test_documents_crud(db):
    doc = mkdoc(db)
    assert doc == DOC
    got = storage.get_document(db, DOC)
    assert got["state"] == "pending" and got["mode"] == "auto"
    storage.update_document(db, DOC, page_count=12, doc_kind="mixed", title=None)
    assert storage.get_document(db, DOC)["page_count"] == 12
    with pytest.raises(ValueError):
        storage.update_document(db, DOC, evil_column=1)
    storage.set_document_state(db, DOC, "running", stage="ocr")
    r = storage.get_document(db, DOC)
    assert r["state"] == "running" and r["stage"] == "ocr" and r["error"] is None
    with pytest.raises(ValueError):
        storage.set_document_state(db, DOC, "teleporting")
    storage.update_document(db, "other-id")  # 不存在的行：静默 no-op
    storage.create_document(db, doc_id="doc-b", source_pdf="b.pdf", workdir="w", output_dir="o")
    assert [d["id"] for d in storage.list_documents(db)] == ["doc-b", DOC]  # updated_at desc
    assert storage.list_documents(db, limit=1)[0]["id"] == "doc-b"
    assert storage.get_document(db, "ghost") is None


def test_jobs_lifecycle(db):
    mkdoc(db)
    job_id = storage.create_job(db, document_id=DOC, kind="process",
                                config_json="{}", pid=4321)
    assert job_id > 0
    jobs = storage.list_jobs(db, DOC)
    assert jobs[0]["state"] == "running" and jobs[0]["pid"] == 4321
    storage.finish_job(db, job_id, state="completed", exit_code=0)
    jobs = storage.list_jobs(db, DOC)
    assert jobs[0]["state"] == "completed" and jobs[0]["exit_code"] == 0
    assert jobs[0]["finished_at"] is not None


def test_chapters_outputs_qc(db):
    mkdoc(db)
    chs = [models.Chapter("前言", 1, ["引"], 0, "0:p0000b000", "heuristic"),
           models.Chapter("第一章", 1, ["正"], 3, "3:p0003b000", "bookmark")]
    assert storage.replace_chapters(db, DOC, chs) == 2
    assert storage.replace_chapters(db, DOC, chs[:1]) == 1  # 整体替换，无残留
    listed = storage.list_chapters(db, DOC)
    assert len(listed) == 1 and listed[0]["idx"] == 0 and listed[0]["title"] == "前言"
    with pytest.raises(ValueError):
        storage.replace_chapters(db, DOC, [models.Chapter("x", source="aliens")])

    oid = storage.record_output(db, document_id=DOC, fmt="epub", path="/o/x.epub",
                                size_bytes=111, sha256="ab")
    assert oid > 0
    same = storage.record_output(db, document_id=DOC, fmt="epub", path="/o/x.epub", size_bytes=222)
    outs = storage.list_outputs(db, DOC)
    assert len(outs) == 1 and outs[0]["id"] == same and outs[0]["size_bytes"] == 222

    assert storage.get_qc(db, DOC) is None
    rep = models.QcReport(score=87, verdict="warn",
                          checks={"empty_page_ratio": 0.3},
                          warnings=["空页偏多"], errors=[])
    storage.save_qc(db, DOC, rep)
    storage.save_qc(db, DOC, rep)  # INSERT OR REPLACE 不炸
    back = storage.get_qc(db, DOC)
    assert back.to_json() == rep.to_json()
    assert back.checks["empty_page_ratio"] == 0.3


def test_corrections_bulk_and_stats(db):
    mkdoc(db)
    storage.insert_blocks(db, [blk(0, i, f"文本{i}") for i in range(3)], DOC)
    rows = [
        {"document_id": DOC, "page_number": 0, "block_id": "p0000b000", "corrected_text": "甲"},
        {"document_id": DOC, "page_number": 0, "block_id": "p0000b001", "corrected_text": "乙",
         "corrected_by": "llm", "provenance": {"model": "m1"}},
    ]
    assert storage.upsert_corrections_bulk(db, rows) == 2
    with pytest.raises(ValueError):
        storage.upsert_corrections_bulk(db, [{"document_id": DOC}])
    stats = storage.correction_stats(db, DOC)
    assert stats == {"human": 1, "llm": 1, "pages_touched": 1}
    assert storage.delete_corrections_by(db, DOC, 0, "llm") == 1
    assert storage.correction_stats(db, DOC)["llm"] == 0
    with pytest.raises(ValueError):
        storage.upsert_correction(db, document_id=DOC, page_number=0,
                                  block_id="p0000b002", corrected_text="x",
                                  corrected_by="ghostwriter")


def test_fk_cascade_and_unknown_document(db):
    mkdoc(db)
    storage.insert_blocks(db, [blk(0, 0, "级联块")], DOC)
    with pytest.raises(sqlite3.IntegrityError):
        storage.insert_blocks(db, [blk(0, 0, "孤儿")], "no-such-doc")
    db.execute("DELETE FROM documents WHERE id = ?", (DOC,))
    assert storage.block_count(db, DOC) == 0  # ON DELETE CASCADE 生效


# ---------------------------------------------------------------------------
# 事件协议（models.py，与 storage 同属 F0，放这里一起守）
# ---------------------------------------------------------------------------


def test_emit_protocol_json_lines(capsys):
    models.emit_log("处理开始", level="info")
    models.emit_page(7, "ocr_done", blocks=13, confidence=0.91, needs_review=True, chars=1830)
    models.emit_stage("ocr", "done", total=42)
    models.emit_progress("ocr", 7, 42, rate=1.3, msg="第 8 页")
    models.emit_await_review("等待人工校正", pages_flagged=12)
    models.emit_result([{"format": "epub", "path": "/abs/x.epub", "size": 1}])
    models.emit_qc(models.QcReport(score=90, verdict="pass"))
    models.emit_fatal("炸了", stage="ocr")
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 8
    parsed = [json.loads(ln) for ln in lines]
    assert parsed[0] == {"event": "log", "level": "info", "msg": "处理开始"}
    assert parsed[1]["event"] == "page" and parsed[1]["page_number"] == 7
    assert parsed[1]["needs_review"] is True
    assert parsed[7]["event"] == "fatal" and parsed[7]["stage"] == "ocr"
    # ensure_ascii=False：中文原样出现在协议行里
    assert "处理开始" in lines[0]


# ---------------------------------------------------------------------------
# 文本工具（models.py）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("line", ["12", "- 12 -", "— 12 —", "第12页", "第 12 页",
                                  "Page 12", "P.12", "-12-", "12 / 340", "12页"])
def test_is_page_number_line_positive(line):
    assert models.is_page_number_line(line) is True


@pytest.mark.parametrize("line", ["", "   ", "第三章 山洪", "Page 12 of the story",
                                  "12号楼业主", None])
def test_is_page_number_line_negative(line):
    assert models.is_page_number_line(line) is False


def test_normalize_for_match():
    # 数字「串」→ 单个 '#'、去所有空白、转小写
    assert models.normalize_for_match("Page 12 of 340") == "page#of#"
    assert models.normalize_for_match("  第 3 页 ") == "第#页"
    assert models.normalize_for_match("MOLLIBRARY — 2026") == "mollibrary—#"
    assert models.normalize_for_match("") == ""
    # 页眉跨页比对：仅数字不同 → 规范化后相同
    assert models.normalize_for_match("第 12 章 启程") == models.normalize_for_match("第 13 章 启程")
    # ★ 位数不同也必须相同，否则几百页的书会把同一页脚拆成多组、永远达不到
    #   min_ratio（见 header_footer.detect_header_footer）
    assert models.normalize_for_match("- 7 -") == models.normalize_for_match("- 105 -")


def test_cjk_ratio_and_guess_lang():
    assert models.cjk_ratio("纯中文文本") == pytest.approx(1.0)
    assert models.cjk_ratio("pure english") == pytest.approx(0.0)
    assert models.cjk_ratio("") == 0.0
    assert models.guess_lang("") is None and models.guess_lang("  \n ") is None
    assert models.guess_lang("这是一段中文句子") == "zh"
    assert models.guess_lang("This is an English sentence.") == "en"
    assert models.guess_lang("ok 好") == "zh"  # 1/3 > 0.2 → zh（阈值语义）
    assert models.guess_lang("a really long english line 好") == "en"


# ---------------------------------------------------------------------------
# conftest 夹具冒烟（供后续阶段复用，这里先验证可用）
# ---------------------------------------------------------------------------


def test_conftest_fixtures_work(db, doc_cfg, doc_root):
    storage.create_document(
        db, doc_id=doc_cfg.doc_id, source_pdf=doc_cfg.pdf,
        workdir=str(doc_cfg.resolved_workdir()),
        output_dir=str(doc_cfg.resolved_output_dir()))
    assert doc_cfg.validate() == []
    assert doc_cfg.formats == ["epub"] and doc_cfg.ocr == "off"
    assert storage.get_document(db, doc_cfg.doc_id)["mode"] == "auto"
    assert doc_root.is_dir()


# ---------------------------------------------------------------------------
# 12. 书签快照（documents.bookmarks）—— 让 --stage epub 续跑不必重开 PDF
# ---------------------------------------------------------------------------


def test_bookmarks_roundtrip(db):
    mkdoc(db)
    assert storage.get_bookmarks(db, DOC) == []          # 未写 => 空列表，不是 None
    bm = [(1, "第一章 清晨的雾", 0), (1, "第二章 旧信", 1), (2, "2.1 小节", 2)]
    storage.set_bookmarks(db, DOC, bm)
    assert storage.get_bookmarks(db, DOC) == bm
    # 存的是 JSON，不是 pickle/repr —— 校正 UI 与 CLI 都要能直接读
    raw = storage.get_document(db, DOC)["bookmarks"]
    assert json.loads(raw) == [[1, "第一章 清晨的雾", 0],
                               [1, "第二章 旧信", 1], [2, "2.1 小节", 2]]


def test_bookmarks_empty_and_none_both_mean_no_bookmarks(db):
    mkdoc(db)
    storage.set_bookmarks(db, DOC, [(1, "第一章", 0)])
    storage.set_bookmarks(db, DOC, [])
    assert storage.get_bookmarks(db, DOC) == []
    assert storage.get_document(db, DOC)["bookmarks"] is None
    storage.set_bookmarks(db, DOC, [(1, "第一章", 0)])
    storage.set_bookmarks(db, DOC, None)
    assert storage.get_bookmarks(db, DOC) == []


def test_bookmarks_tolerates_corrupt_json(db):
    """坏数据只能回落成「没有书签」（走启发式分章），不许抛异常炸掉成书。"""
    mkdoc(db)
    storage.update_document(db, DOC, bookmarks="{not json")
    assert storage.get_bookmarks(db, DOC) == []
    storage.update_document(db, DOC, bookmarks='[[1, "章"], "junk", [0, 0, 0]]')
    assert storage.get_bookmarks(db, DOC) == [(0, "0", 0)]   # 标题被强制成 str


def test_set_bookmarks_does_not_touch_original_text(db):
    """书签落库属于 documents 表；ocr_blocks.original_text 依旧不可变（#5/#6）。"""
    mkdoc(db)
    storage.insert_blocks(db, [blk(0, 0, "原文第一段。", bbox=(0.0, 0.0, 1.0, 1.0))], DOC)
    storage.set_bookmarks(db, DOC, [(1, "第一章", 0)])
    rows = storage.effective_blocks(db, DOC, 0)
    assert rows[0]["original_text"] == "原文第一段。"


# ---------------------------------------------------------------------------
# 13. 页面几何（page_states.width/height/has_images）
# ---------------------------------------------------------------------------


def test_page_state_persists_geometry(db):
    """order 阶段续跑与校正 UI 画框都靠它，不能每次重开 PDF 跑 classify_pages。"""
    mkdoc(db)
    pages = [
        models.PageInfo(page_number=0, page_kind="text", char_count=120,
                        has_images=False, width=595.0, height=842.0),
        models.PageInfo(page_number=1, page_kind="scanned", char_count=0,
                        has_images=True, width=612.0, height=792.0),
    ]
    storage.set_page_states_bulk(db, DOC, pages)
    p0 = storage.get_page_state(db, DOC, 0)
    p1 = storage.get_page_state(db, DOC, 1)
    assert (p0["width"], p0["height"], p0["has_images"]) == (595.0, 842.0, 0)
    assert (p1["width"], p1["height"], p1["has_images"]) == (612.0, 792.0, 1)
    assert p0["page_kind"] == "text" and p1["page_kind"] == "scanned"


def test_page_state_geometry_optional_and_updatable(db):
    """宽高未知（0）时不写列，保持 NULL；后续阶段补写也能落进去。"""
    mkdoc(db)
    storage.set_page_states_bulk(
        db, DOC, [models.PageInfo(page_number=0, page_kind="text")])
    row = storage.get_page_state(db, DOC, 0)
    assert row["width"] is None and row["height"] is None
    assert row["has_images"] == 0
    storage.upsert_page_state(db, DOC, 0, width=595.0, height=842.0, has_images=True)
    row = storage.get_page_state(db, DOC, 0)
    assert (row["width"], row["height"], row["has_images"]) == (595.0, 842.0, 1)
    assert row["page_kind"] == "text"      # 部分字段 upsert 不许把已有值冲掉


def test_upsert_page_state_rejects_unknown_field(db):
    mkdoc(db)
    with pytest.raises(ValueError):
        storage.upsert_page_state(db, DOC, 0, page_kind="text", page_widht=1.0)


# ---------------------------------------------------------------------------
# 14. schema 迁移（SCHEMA_VERSION 1 -> 2）
# ---------------------------------------------------------------------------

_V1_DOCUMENTS = """
CREATE TABLE documents (
  id TEXT PRIMARY KEY, created_at REAL NOT NULL, updated_at REAL NOT NULL,
  source_pdf TEXT NOT NULL, source_sha256 TEXT, title TEXT, author TEXT,
  language TEXT, page_count INTEGER, is_encrypted INTEGER NOT NULL DEFAULT 0,
  doc_kind TEXT, mode TEXT NOT NULL DEFAULT 'auto',
  state TEXT NOT NULL DEFAULT 'pending', stage TEXT, error TEXT,
  workdir TEXT NOT NULL, output_dir TEXT NOT NULL
);
"""

_V1_PAGE_STATES = """
CREATE TABLE page_states (
  document_id TEXT NOT NULL, page_number INTEGER NOT NULL,
  page_kind TEXT NOT NULL,
  extract_state TEXT NOT NULL DEFAULT 'pending',
  ocr_state TEXT NOT NULL DEFAULT 'pending',
  ocr_engine TEXT, ocr_dpi INTEGER, ocr_lang TEXT,
  ocr_attempts INTEGER NOT NULL DEFAULT 0,
  order_confidence REAL, needs_review INTEGER NOT NULL DEFAULT 0,
  review_status TEXT NOT NULL DEFAULT 'unreviewed',
  char_count INTEGER NOT NULL DEFAULT 0, block_count INTEGER NOT NULL DEFAULT 0,
  updated_at REAL NOT NULL, PRIMARY KEY (document_id, page_number)
);
"""


def _columns(conn, table: str) -> list[str]:
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]


def test_migrate_adds_missing_columns_to_a_v1_database(tmp_path):
    """老库（v1，没有 bookmarks / width / height / has_images）必须原地升级，
    而且**已有数据不能丢**——用户已经跑完的 OCR 结果不能因为升 schema 消失。"""
    path = tmp_path / "old.db"
    conn = storage.connect(path)
    conn.executescript(_V1_DOCUMENTS + _V1_PAGE_STATES)
    conn.execute("PRAGMA user_version = 1")
    conn.execute(
        "INSERT INTO documents (id, created_at, updated_at, source_pdf, workdir, "
        "output_dir) VALUES ('old', 1, 1, '/x.pdf', '/w', '/o')")
    conn.execute(
        "INSERT INTO page_states (document_id, page_number, page_kind, updated_at) "
        "VALUES ('old', 0, 'scanned', 1)")
    conn.close()

    conn = storage.open_db(path)                      # ← 升级发生在这里
    assert "bookmarks" in _columns(conn, "documents")
    for col in ("width", "height", "has_images"):
        assert col in _columns(conn, "page_states"), col
    assert conn.execute("PRAGMA user_version").fetchone()[0] == storage.SCHEMA_VERSION
    # 老数据完好，新列取默认值
    doc = storage.get_document(conn, "old")
    assert doc["source_pdf"] == "/x.pdf" and doc["bookmarks"] is None
    st = storage.get_page_state(conn, "old", 0)
    assert st["page_kind"] == "scanned"
    assert st["width"] is None and st["has_images"] == 0
    # 升级后可正常读写
    storage.set_bookmarks(conn, "old", [(1, "第一章", 0)])
    assert storage.get_bookmarks(conn, "old") == [(1, "第一章", 0)]
    conn.close()


def test_migrate_is_idempotent(db):
    """新库跑 _migrate 不该重复加列（SQLite 会报 duplicate column）。"""
    before = _columns(db, "page_states")
    assert storage._migrate(db) == []          # 已经是最新，无需改动
    storage.init_db(db)
    storage.init_db(db)
    assert _columns(db, "page_states") == before


def test_schema_version_is_at_least_two(db):
    """v2 起 documents.bookmarks + page_states 几何列是契约的一部分。"""
    assert storage.SCHEMA_VERSION >= 2
    assert "bookmarks" in storage._DOCUMENT_FIELDS
    for col in ("width", "height", "has_images"):
        assert col in storage._PAGE_STATE_FIELDS, col


def test_schema_v3_review_note_in_whitelist(db):
    """CCR-D1：review_note 进了白名单，upsert_page_state 才肯写它。"""
    assert storage.SCHEMA_VERSION >= 3
    assert "review_note" in storage._PAGE_STATE_FIELDS
    assert "review_note" in _columns(db, "page_states")


def test_migrate_v2_to_v3_adds_review_note(tmp_path):
    """CCR-D1：v2 库（有几何列、无 review_note）升到 v3 必须补上 review_note，
    且已有页状态数据不丢。review_note 与机器 needs_review、人工 review_status 三者独立。"""
    v2_page_states = """
    CREATE TABLE page_states (
      document_id TEXT NOT NULL, page_number INTEGER NOT NULL,
      page_kind TEXT NOT NULL,
      extract_state TEXT NOT NULL DEFAULT 'pending',
      ocr_state TEXT NOT NULL DEFAULT 'pending',
      ocr_engine TEXT, ocr_dpi INTEGER, ocr_lang TEXT,
      ocr_attempts INTEGER NOT NULL DEFAULT 0,
      order_confidence REAL, needs_review INTEGER NOT NULL DEFAULT 0,
      review_status TEXT NOT NULL DEFAULT 'unreviewed',
      char_count INTEGER NOT NULL DEFAULT 0, block_count INTEGER NOT NULL DEFAULT 0,
      width REAL, height REAL, has_images INTEGER NOT NULL DEFAULT 0,
      updated_at REAL NOT NULL, PRIMARY KEY (document_id, page_number)
    );
    """
    path = tmp_path / "v2.db"
    conn = storage.connect(path)
    conn.executescript(_V1_DOCUMENTS + v2_page_states)
    conn.execute("PRAGMA user_version = 2")
    conn.execute(
        "INSERT INTO documents (id, created_at, updated_at, source_pdf, workdir, "
        "output_dir) VALUES ('old', 1, 1, '/x.pdf', '/w', '/o')")
    conn.execute(
        "INSERT INTO page_states (document_id, page_number, page_kind, "
        "needs_review, review_status, updated_at) "
        "VALUES ('old', 0, 'scanned', 1, 'flagged', 1)")
    assert "review_note" not in _columns(conn, "page_states")
    conn.close()

    conn = storage.open_db(path)                      # ← v2 → v3 升级发生在这里
    assert "review_note" in _columns(conn, "page_states")
    assert conn.execute("PRAGMA user_version").fetchone()[0] == storage.SCHEMA_VERSION == 4
    assert "edited_md" in _columns(conn, "vlm_pages")
    st = storage.get_page_state(conn, "old", 0)
    assert st["page_kind"] == "scanned" and st["needs_review"] == 1
    assert st["review_status"] == "flagged" and st["review_note"] is None
    # 升级后可写 review_note，且部分字段 UPDATE 不动 needs_review / review_status
    storage.upsert_page_state(conn, "old", 0, review_note="分栏错乱")
    st = storage.get_page_state(conn, "old", 0)
    assert st["review_note"] == "分栏错乱"
    assert st["needs_review"] == 1 and st["review_status"] == "flagged"
    conn.close()


# ---------------------------------------------------------------------------
# 15. TextBlock.parse_bbox（to_row 的逆运算）
# ---------------------------------------------------------------------------


def test_parse_bbox_roundtrip():
    b = blk(3, 7, "文本", bbox=(10.5, 20.0, 300.25, 40.0))
    row = b.to_row(DOC)
    assert models.TextBlock.parse_bbox(row[4]) == (10.5, 20.0, 300.25, 40.0)


def test_parse_bbox_none_and_empty():
    assert models.TextBlock.parse_bbox(None) is None
    assert models.TextBlock.parse_bbox("") is None
    assert models.TextBlock.parse_bbox("   ") is None
    assert models.TextBlock.parse_bbox(blk(0, 0, "无框").to_row(DOC)[4]) is None


def test_parse_bbox_accepts_sequences():
    assert models.TextBlock.parse_bbox([1, 2, 3, 4]) == (1.0, 2.0, 3.0, 4.0)
    assert models.TextBlock.parse_bbox((1.5, 2, 3, 4)) == (1.5, 2.0, 3.0, 4.0)


@pytest.mark.parametrize("bad", [
    "not json", "[1,2,3]", "[1,2,3,4,5]", '{"x":1}', "[1,2,3,'a']", "[]", 42,
])
def test_parse_bbox_malformed_returns_none(bad):
    """坏 bbox 一律 None —— 调用方必须当「几何未知」，绝不能当成 0。"""
    assert models.TextBlock.parse_bbox(bad) is None


# ---------------------------------------------------------------------------
# 6. R14 · update_block_layout_bulk（一页一个事务的批量排版更新）
# ---------------------------------------------------------------------------


def test_bulk_layout_update_matches_single_block_semantics(db):
    """批量版与逐块版结果一致：写 order_index/block_kind，其余列不动。"""
    mkdoc(db)
    blocks = [blk(0, i, f"第{i}段正文", confidence=0.9, lang_hint="zh") for i in range(4)]
    storage.insert_blocks(db, blocks, DOC)

    rows = [(b.block_id, 100 + i, "body" if i < 3 else "page_number")
            for i, b in enumerate(blocks)]
    changed = storage.update_block_layout_bulk(db, DOC, 0, rows)
    assert changed == 4

    got = {r["block_id"]: r for r in storage.page_blocks(db, DOC, 0)}
    for i, b in enumerate(blocks):
        r = got[b.block_id]
        assert r["order_index"] == 100 + i
        assert r["block_kind"] == ("body" if i < 3 else "page_number")
        # 没给的列保持原值
        assert r["original_text"] == f"第{i}段正文"
        assert abs(r["confidence"] - 0.9) < 1e-9
        assert r["lang_hint"] == "zh"


def test_bulk_layout_update_none_leaves_column_untouched(db):
    """None = 「这一列不动」，与单块版语义相同（COALESCE）。"""
    mkdoc(db)
    storage.insert_blocks(db, [blk(0, 0, "原文", confidence=0.42, lang_hint="en")], DOC)
    storage.update_block_layout_bulk(db, DOC, 0, [("p0000b000", 7, None, None, None)])
    r = storage.page_blocks(db, DOC, 0)[0]
    assert r["order_index"] == 7
    assert r["block_kind"] == "body", "block_kind=None 不该把它清空"
    assert abs(r["confidence"] - 0.42) < 1e-9
    assert r["lang_hint"] == "en"


def test_bulk_layout_update_accepts_textblocks_and_mappings(db):
    """TextBlock / dict / 三元组三种输入都吃（编排层怎么方便怎么传）。"""
    mkdoc(db)
    b = blk(2, 0, "块本身", order_index=5)
    b.block_kind = "footer"
    storage.insert_blocks(db, [b, blk(2, 1, "字典", order_index=0),
                               blk(2, 2, "元组", order_index=0)], DOC)
    n = storage.update_block_layout_bulk(db, DOC, 2, [
        b,                                                     # TextBlock
        {"block_id": "p0002b001", "order_index": 6, "block_kind": "caption"},
        ("p0002b002", 7, "header"),
    ])
    assert n == 3
    got = {r["block_id"]: r for r in storage.page_blocks(db, DOC, 2)}
    assert got["p0002b000"]["block_kind"] == "footer" and got["p0002b000"]["order_index"] == 5
    assert got["p0002b001"]["block_kind"] == "caption" and got["p0002b001"]["order_index"] == 6
    assert got["p0002b002"]["block_kind"] == "header" and got["p0002b002"]["order_index"] == 7


def test_bulk_layout_update_validates_kind_before_writing_anything(db):
    """非法 block_kind → ValueError，且**不留半改状态**（先校验后动手）。"""
    mkdoc(db)
    storage.insert_blocks(db, [blk(0, 0, "甲"), blk(0, 1, "乙")], DOC)
    with pytest.raises(ValueError, match="未知 block_kind"):
        storage.update_block_layout_bulk(db, DOC, 0, [
            ("p0000b000", 1, "body"),
            ("p0000b001", 2, "正文"),      # ← 非法
        ])
    got = {r["block_id"]: r for r in storage.page_blocks(db, DOC, 0)}
    assert got["p0000b000"]["order_index"] != 1, "第一条不该被写进去"
    assert got["p0000b000"]["block_kind"] == "body"


def test_bulk_layout_update_empty_rows_is_a_noop(db):
    mkdoc(db)
    storage.insert_blocks(db, [blk(0, 0, "甲")], DOC)
    assert storage.update_block_layout_bulk(db, DOC, 0, []) == 0


def test_bulk_layout_update_ignores_other_pages_and_documents(db):
    """WHERE 带 document_id + page_number，不会误伤别页/别文档的同名 block_id。"""
    mkdoc(db)
    mkdoc(db, doc_id="doc-b")
    storage.insert_blocks(db, [blk(0, 0, "A页0"), blk(1, 0, "A页1")], DOC)
    storage.insert_blocks(db, [blk(0, 0, "B页0")], "doc-b")
    n = storage.update_block_layout_bulk(db, DOC, 0, [("p0000b000", 9, "header")])
    assert n == 1
    assert storage.page_blocks(db, DOC, 1)[0]["block_kind"] == "body"
    assert storage.page_blocks(db, "doc-b", 0)[0]["block_kind"] == "body"
    assert storage.page_blocks(db, "doc-b", 0)[0]["original_text"] == "B页0"


def test_bulk_layout_sql_never_mentions_original_text():
    """★ 红线（要求 #5/#7）：批量 UPDATE 的 SQL 里不得出现 original_text。

    用 AST 取函数内的字符串常量（相邻字面量会被 parser 合并成一条），
    只检查 SQL，不受 docstring 里提到这个词的影响。
    """
    import inspect

    tree = ast.parse(inspect.getsource(storage.update_block_layout_bulk))
    sqls = [n.value for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str)
            and "UPDATE ocr_blocks" in n.value]
    assert sqls, "没找到批量 UPDATE 语句（函数被重写了？请同步本测试）"
    for sql in sqls:
        assert "original_text" not in sql, sql
        for col in ("order_index", "block_kind", "confidence", "lang_hint"):
            assert col in sql, (col, sql)


def test_superseded_is_a_valid_block_kind(db):
    """R17：force OCR 页面上被取代的文字层块标成 superseded（数据保留，不进正文）。"""
    assert "superseded" in models.BLOCK_KINDS
    mkdoc(db)
    storage.insert_blocks(db, [
        blk(0, 0, "文字层正文", source_type="textlayer"),
        blk(0, 1, "OCR 正文", source_type="ocr"),
    ], DOC)
    assert storage.update_block_layout(db, DOC, 0, "p0000b000", block_kind="superseded")
    n = storage.update_block_layout_bulk(db, DOC, 0, [("p0000b001", 1, "superseded")])
    assert n == 1
    kinds = {r["block_id"]: r["block_kind"] for r in storage.page_blocks(db, DOC, 0)}
    assert kinds == {"p0000b000": "superseded", "p0000b001": "superseded"}
    # body_only 读取路径把它们全部排除，但 original_text 一行不少
    assert list(storage.iter_effective_book(db, DOC, body_only=True)) == []
    every = list(storage.iter_effective_book(db, DOC, body_only=False))
    assert {r["original_text"] for r in every} == {"文字层正文", "OCR 正文"}
    # 改回 body 即完全回退（无需重跑 OCR）
    storage.update_block_layout_bulk(db, DOC, 0, [("p0000b000", 0, "body")])
    body = list(storage.iter_effective_book(db, DOC, body_only=True))
    assert [r["original_text"] for r in body] == ["文字层正文"]
