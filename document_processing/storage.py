"""SQLite schema + DAO for document_processing — the ONLY door to the DB.

**Pure stdlib.**  DDL is copied verbatim from DESIGN.md section 4.

Invariants enforced here (hard requirements #5/#6):

* ``ocr_blocks.original_text`` is append-only.  The single write path is
  ``insert_blocks`` (``INSERT OR IGNORE``); a repeated block_id keeps the
  first byte-identical text forever.  No function in this file assigns to
  ``original_text``; ``tests/test_doc_storage.py`` AST/regex-scans the source.
* The one and only ``UPDATE ocr_blocks`` entry point is ``update_block_layout``
  (plus its bulk sibling ``update_block_layout_bulk``), whose SQL may only touch
  order_index / block_kind / confidence / lang_hint.
* Text reading goes through the ``v_effective_blocks`` view
  (``COALESCE(corrections.corrected_text, ocr_blocks.original_text)``) so a
  human/LLM correction can never overwrite the original — structurally.

Transaction note: ``connect()`` uses ``isolation_level=None`` (autocommit) as
mandated; under autocommit a bare ``with conn:`` does NOT open a transaction,
so all writes go through ``_transaction()``, which is the faithful equivalent
of the DESIGN's 「with conn: 事务」(explicit BEGIN IMMEDIATE … COMMIT/ROLLBACK,
BEGIN IMMEDIATE makes the two-writer WAL setup serialize cleanly via
busy_timeout instead of dying with "database is locked").
"""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional

try:
    from . import models
except ImportError:  # 直接以脚本方式运行（python document_processing/storage.py）
    import models  # type: ignore[no-redef]

SCHEMA_VERSION = 4

# v1 -> v2：page_states 补页面几何，documents 补书签快照。
# v2 -> v3：page_states 补 review_note（人工标记原因，CCR-D1）——needs_review 是机器判定，
#           review_status 是人工进度，review_note 是人工「为什么标记」的自由文本，三者语义独立。
# v3 -> v4：新增独立 vlm_pages 表，由 _DDL 创建。
# CREATE TABLE IF NOT EXISTS 对已存在的表不会补列，所以老库加列要靠 ALTER TABLE。
# SQLite 不支持 ADD COLUMN IF NOT EXISTS，只能先读 table_info 再决定。
_MIGRATIONS: tuple[tuple[str, str, str], ...] = (
    # (table, column, column-ddl)
    ("documents", "bookmarks", "TEXT"),
    ("page_states", "width", "REAL"),
    ("page_states", "height", "REAL"),
    ("page_states", "has_images", "INTEGER NOT NULL DEFAULT 0"),
    ("page_states", "review_note", "TEXT"),
)

# ---------------------------------------------------------------------------
# DDL — 与 DESIGN.md §4 保持同步（改任一处必须改另一处，并升 SCHEMA_VERSION +
#       往 _MIGRATIONS 加一条 ALTER，否则老库升不上来）
# ---------------------------------------------------------------------------

_DDL = """
CREATE TABLE IF NOT EXISTS documents (
  id             TEXT PRIMARY KEY,             -- uuid4().hex
  created_at     REAL NOT NULL,
  updated_at     REAL NOT NULL,
  source_pdf     TEXT NOT NULL,                -- 绝对路径，永不删除
  source_sha256  TEXT,
  title          TEXT,
  author         TEXT,
  language       TEXT,                         -- 'zh' | 'en' | 'zh-tw' ...
  page_count     INTEGER,
  is_encrypted   INTEGER NOT NULL DEFAULT 0,
  doc_kind       TEXT,                         -- text | scanned | mixed | empty
  mode           TEXT NOT NULL DEFAULT 'auto', -- auto | review
  state          TEXT NOT NULL DEFAULT 'pending',
  --   pending | running | awaiting_review | building
  --   | completed | completed_with_warnings | failed | stopped
  stage          TEXT,                         -- 当前/最后阶段名
  error          TEXT,
  workdir        TEXT NOT NULL,
  output_dir     TEXT NOT NULL,
  -- PDF 书签（目录）的 JSON 快照：[[level, title, page_0based], ...]。
  -- analyze 阶段落一次，之后 chapters/epub 阶段直接读它 —— 这样 --stage epub
  -- 断点续跑（要求 #9）不必重新打开 PDF，build_epub 也不必长出书签参数。
  bookmarks      TEXT
);

CREATE TABLE IF NOT EXISTS jobs (              -- 每次子进程运行一条（含 resume / build-from-review）
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  document_id  TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  kind         TEXT NOT NULL,                  -- process | build
  state        TEXT NOT NULL,
  pid          INTEGER,
  started_at   REAL NOT NULL,
  finished_at  REAL,
  exit_code    INTEGER,
  config_json  TEXT NOT NULL
);

-- v4: separate page results for the local vision workflow; OCR tables stay untouched.
CREATE TABLE IF NOT EXISTS vlm_pages (
  document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  scope TEXT NOT NULL,
  page_number INTEGER NOT NULL,
  split_part INTEGER NOT NULL,
  image_sha256 TEXT NOT NULL,
  model_key TEXT NOT NULL,
  output_mode TEXT NOT NULL,
  target_lang TEXT NOT NULL,
  raw_markdown TEXT NOT NULL DEFAULT '',
  edited_md TEXT,
  status TEXT NOT NULL,
  finish_reason TEXT NOT NULL DEFAULT '',
  tokens_in INTEGER NOT NULL DEFAULT 0,
  tokens_out INTEGER NOT NULL DEFAULT 0,
  duration_ms INTEGER NOT NULL DEFAULT 0,
  error_msg TEXT NOT NULL DEFAULT '',
  updated_at REAL NOT NULL,
  PRIMARY KEY (document_id, scope, page_number, split_part)
);

CREATE TABLE IF NOT EXISTS page_states (
  document_id      TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  page_number      INTEGER NOT NULL,           -- 0-based
  page_kind        TEXT NOT NULL,              -- text | scanned | mixed | empty
  extract_state    TEXT NOT NULL DEFAULT 'pending',  -- pending|running|done|failed|skipped
  ocr_state        TEXT NOT NULL DEFAULT 'pending',
  ocr_engine       TEXT,
  ocr_dpi          INTEGER,
  ocr_lang         TEXT,
  ocr_attempts     INTEGER NOT NULL DEFAULT 0,
  order_confidence REAL,
  needs_review     INTEGER NOT NULL DEFAULT 0,
  review_status    TEXT NOT NULL DEFAULT 'unreviewed', -- unreviewed|in_progress|approved|flagged
  review_note      TEXT,                        -- 人工标记原因（CCR-D1，v3）；与机器 needs_review 独立
  char_count       INTEGER NOT NULL DEFAULT 0,
  block_count      INTEGER NOT NULL DEFAULT 0,
  -- 页面几何：analyze 阶段落库，供 order 阶段断点续跑与校正 UI 画框用。
  -- 不落库的话，--stage order / 校正页每次都得重新打开 PDF 跑 classify_pages。
  width            REAL,
  height           REAL,
  has_images       INTEGER NOT NULL DEFAULT 0,
  updated_at       REAL NOT NULL,
  PRIMARY KEY (document_id, page_number)
);

-- 原始识别结果：只增不改（要求 #5）
CREATE TABLE IF NOT EXISTS ocr_blocks (
  document_id   TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  page_number   INTEGER NOT NULL,
  block_id      TEXT NOT NULL,                 -- 'p{page:04d}b{idx:03d}'
  original_text TEXT NOT NULL,                 -- ★ IMMUTABLE ★
  bbox          TEXT,                          -- json [x0,y0,x1,y1]
  confidence    REAL,
  source_type   TEXT NOT NULL,                 -- textlayer | ocr | empty
  ocr_engine    TEXT,
  block_kind    TEXT NOT NULL DEFAULT 'body',  -- body|header|footer|page_number|caption|unknown
  order_index   INTEGER NOT NULL DEFAULT 0,
  lang_hint     TEXT,
  created_at    REAL NOT NULL,
  PRIMARY KEY (document_id, page_number, block_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS idx_blocks_doc_page ON ocr_blocks(document_id, page_number, order_index);

-- 校正：独立表，永不覆盖 original_text（要求 #6 #7）
CREATE TABLE IF NOT EXISTS corrections (
  document_id    TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  page_number    INTEGER NOT NULL,
  block_id       TEXT NOT NULL,
  corrected_text TEXT NOT NULL,
  corrected_by   TEXT NOT NULL,                -- human | llm
  provenance     TEXT,                         -- json {backend,model,prompt_ver,ts,note}
  created_at     REAL NOT NULL,
  updated_at     REAL NOT NULL,
  PRIMARY KEY (document_id, page_number, block_id)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS chapters (
  document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  idx         INTEGER NOT NULL,
  title       TEXT NOT NULL,
  level       INTEGER NOT NULL DEFAULT 1,
  page_start  INTEGER NOT NULL DEFAULT 0,
  first_block TEXT,                            -- '{page}:{block_id}' 锚点
  source      TEXT NOT NULL,                   -- bookmark|heuristic|llm|manual|single
  PRIMARY KEY (document_id, idx)
);

CREATE TABLE IF NOT EXISTS outputs (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  fmt         TEXT NOT NULL,                   -- epub|azw3|mobi|txt
  path        TEXT NOT NULL,
  size_bytes  INTEGER,
  sha256      TEXT,
  created_at  REAL NOT NULL,
  UNIQUE(document_id, fmt, path)
);

CREATE TABLE IF NOT EXISTS qc_reports (
  document_id TEXT PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
  report_json TEXT NOT NULL,
  created_at  REAL NOT NULL
);

-- 唯一的取文本入口（要求 #6 的结构性保证）
CREATE VIEW IF NOT EXISTS v_effective_blocks AS
SELECT b.document_id, b.page_number, b.block_id, b.order_index,
       b.original_text, c.corrected_text, c.corrected_by, c.provenance,
       COALESCE(c.corrected_text, b.original_text) AS effective_text,
       CASE WHEN c.block_id IS NULL THEN 'original' ELSE c.corrected_by END AS text_origin,
       b.bbox, b.confidence, b.source_type, b.block_kind, b.lang_hint
FROM ocr_blocks b
LEFT JOIN corrections c
  ON  c.document_id = b.document_id
  AND c.page_number = b.page_number
  AND c.block_id    = b.block_id;
"""

# 列序契约 —— 必须与 models.TextBlock.to_row() 返回元组**逐位一致**（两处同步改）：
# (document_id, page_number, block_id, original_text, bbox, confidence,
#  source_type, ocr_engine, block_kind, order_index, lang_hint, created_at)
_SQL_INSERT_BLOCK = (
    "INSERT OR IGNORE INTO ocr_blocks "
    "(document_id, page_number, block_id, original_text, bbox, confidence, "
    "source_type, ocr_engine, block_kind, order_index, lang_hint, created_at) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)

_DOCUMENT_FIELDS = (
    "source_pdf", "source_sha256", "title", "author", "language", "page_count",
    "is_encrypted", "doc_kind", "mode", "state", "stage", "error",
    "workdir", "output_dir", "bookmarks",
)
_PAGE_STATE_FIELDS = (
    "page_kind", "extract_state", "ocr_state", "ocr_engine", "ocr_dpi",
    "ocr_lang", "ocr_attempts", "order_confidence", "needs_review",
    "review_status", "review_note", "char_count", "block_count",
    "width", "height", "has_images",
)
_CORRECTED_BY = ("human", "llm")
_CHAPTER_SOURCES = ("bookmark", "heuristic", "llm", "manual", "single")
_BLOCK_PAGE_FILTERS = ("text", "scanned", "mixed", "empty")


# ---------------------------------------------------------------------------
# Connection helpers
# ---------------------------------------------------------------------------


def connect(db_path: "str | Path") -> sqlite3.Connection:
    """Open (creating parents if needed) and enforce the DESIGN §4 PRAGMAs."""
    path = Path(str(db_path)).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=10000;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def _transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """「with conn: 事务」在 isolation_level=None 下的等价实现（见模块 docstring）。

    嵌套安全：若已在事务中（外层 _transaction），直接加入外层，不重复 BEGIN。"""
    if conn.in_transaction:
        yield conn
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _migrate(conn: sqlite3.Connection) -> list[str]:
    """Add any column a pre-``SCHEMA_VERSION`` database is missing.

    Returns the ``"table.column"`` list actually added (empty on a fresh or
    already-current DB).  Idempotent, and safe to call on every ``init_db``.
    """
    added: list[str] = []
    for table, column, ddl in _MIGRATIONS:
        info = conn.execute(f"PRAGMA table_info({table})").fetchall()
        if not info:                       # 表还不存在 => _DDL 会带着新列建它
            continue
        if any(str(r[1]) == column for r in info):
            continue
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
        added.append(f"{table}.{column}")
    return added


def init_db(conn: sqlite3.Connection) -> None:
    """Create all tables/indexes/view (idempotent) + upgrade older schemas."""
    conn.executescript(_DDL)
    _migrate(conn)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


def open_db(db_path: "str | Path") -> sqlite3.Connection:
    """connect() + init_db() — the usual entry point."""
    conn = connect(db_path)
    init_db(conn)
    return conn


def _rows(cur) -> list[dict]:
    return [dict(r) for r in cur.fetchall()]


def _as_int(v: Any) -> Any:
    """bool → 0/1：SQLite 里布尔列就是 INTEGER，显式化避免驱动版本差异。"""
    if isinstance(v, bool):
        return int(v)
    return v


# ---------------------------------------------------------------------------
# documents
# ---------------------------------------------------------------------------


def create_document(
    conn: sqlite3.Connection, *, doc_id: str, source_pdf: "str | Path",
    workdir: "str | Path", output_dir: "str | Path", mode: str = "auto",
    title: Optional[str] = None, author: Optional[str] = None,
    language: Optional[str] = None,
) -> dict:
    now = time.time()
    with _transaction(conn):
        conn.execute(
            "INSERT INTO documents (id, created_at, updated_at, source_pdf, workdir, "
            "output_dir, mode, title, author, language) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (doc_id, now, now, str(source_pdf), str(workdir), str(output_dir),
             mode, title, author, language),
        )
    doc = get_document(conn, doc_id)
    assert doc is not None
    return doc


def update_document(conn: sqlite3.Connection, doc_id: str, **fields: Any) -> None:
    """Whitelisted field update; always refreshes updated_at."""
    unknown = set(fields) - set(_DOCUMENT_FIELDS)
    if unknown:
        raise ValueError(f"update_document 不允许修改字段：{sorted(unknown)}")
    sets = [f"{k} = ?" for k in fields]
    vals = [_as_int(fields[k]) for k in fields]
    if sets:
        sets.append("updated_at = ?")
        vals.append(time.time())
    else:
        sets = ["updated_at = ?"]
        vals = [time.time()]
    vals.append(doc_id)
    with _transaction(conn):
        conn.execute(f"UPDATE documents SET {', '.join(sets)} WHERE id = ?", vals)


def get_document(conn: sqlite3.Connection, doc_id: str) -> Optional[dict]:
    cur = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,))
    row = cur.fetchone()
    return dict(row) if row else None


def set_bookmarks(
    conn: sqlite3.Connection, doc_id: str,
    bookmarks: "Optional[list[tuple[int, str, int]]]",
) -> None:
    """Persist the PDF outline snapshot (``[(level, title, page0), ...]``).

    analyze 阶段写一次。之后 chapters / epub 阶段直接读它，于是
    ``--stage epub`` 断点续跑（要求 #9）不必重新打开 PDF，``build_epub`` 也
    不必长出一个书签参数。``None``/``[]`` 都存成 ``NULL``（表示「没有书签」，
    与「还没分析过」在读取端同样回落到启发式分章）。"""
    payload = None
    if bookmarks:
        payload = json.dumps(
            [[int(lv), str(title), int(pg)] for lv, title, pg in bookmarks],
            ensure_ascii=False)
    update_document(conn, doc_id, bookmarks=payload)


def get_bookmarks(
    conn: sqlite3.Connection, doc_id: str,
) -> list[tuple[int, str, int]]:
    """Inverse of :func:`set_bookmarks`; ``[]`` when absent or unparseable."""
    row = get_document(conn, doc_id) or {}
    raw = row.get("bookmarks")
    if not raw:
        return []
    try:
        items = json.loads(raw)
    except (ValueError, TypeError):
        return []
    out: list[tuple[int, str, int]] = []
    for it in items if isinstance(items, list) else []:
        try:
            out.append((int(it[0]), str(it[1]), int(it[2])))
        except (TypeError, ValueError, IndexError):
            continue
    return out


def list_documents(conn: sqlite3.Connection, limit: int = 200) -> list[dict]:
    cur = conn.execute(
        "SELECT * FROM documents ORDER BY updated_at DESC LIMIT ?", (int(limit),))
    return _rows(cur)


def set_document_state(
    conn: sqlite3.Connection, doc_id: str, state: str, *,
    stage: Optional[str] = None, error: Optional[str] = None,
) -> None:
    """stage/error=None 表示「不改动该列」；要清空 error 请传空字符串。"""
    if state not in models.DOC_STATES:
        raise ValueError(f"未知文档状态：{state}（可选：{list(models.DOC_STATES)}）")
    fields: dict[str, Any] = {"state": state}
    if stage is not None:
        fields["stage"] = stage
    if error is not None:
        fields["error"] = error
    update_document(conn, doc_id, **fields)


# ---------------------------------------------------------------------------
# jobs
# ---------------------------------------------------------------------------


def create_job(
    conn: sqlite3.Connection, *, document_id: str, kind: str,
    config_json: str, pid: Optional[int] = None,
) -> int:
    with _transaction(conn):
        cur = conn.execute(
            "INSERT INTO jobs (document_id, kind, state, pid, started_at, config_json) "
            "VALUES (?, ?, 'running', ?, ?, ?)",
            (document_id, kind, pid, time.time(), config_json),
        )
    return int(cur.lastrowid or 0)


def finish_job(
    conn: sqlite3.Connection, job_id: int, *, state: str,
    exit_code: Optional[int] = None,
) -> None:
    with _transaction(conn):
        conn.execute(
            "UPDATE jobs SET state = ?, finished_at = ?, exit_code = ? WHERE id = ?",
            (state, time.time(), exit_code, int(job_id)),
        )


def list_jobs(conn: sqlite3.Connection, document_id: str) -> list[dict]:
    cur = conn.execute(
        "SELECT * FROM jobs WHERE document_id = ? ORDER BY started_at ASC, id ASC",
        (document_id,))
    return _rows(cur)


# ---------------------------------------------------------------------------
# page_states
# ---------------------------------------------------------------------------


def upsert_page_state(
    conn: sqlite3.Connection, document_id: str, page_number: int, **fields: Any,
) -> None:
    """部分字段 upsert。首次写入必须包含 page_kind（NOT NULL）。

    不用 ``INSERT ... ON CONFLICT DO UPDATE``：SQLite 会在冲突处理**之前**对
    候选行做 NOT NULL 检查，未提供的 NOT NULL 列（如 page_kind）会直接报错，
    哪怕本来要走 UPDATE 分支。改用 UPDATE→（无行）→INSERT；BEGIN IMMEDIATE
    事务保证两步之间没有第二个写者插队。"""
    unknown = set(fields) - set(_PAGE_STATE_FIELDS)
    if unknown:
        raise ValueError(f"upsert_page_state 不允许写入字段：{sorted(unknown)}")
    now = time.time()
    vals: list[Any] = [_as_int(v) for v in fields.values()]
    with _transaction(conn):
        if fields:
            sets = ", ".join(f"{k} = ?" for k in fields)
            cur = conn.execute(
                f"UPDATE page_states SET {sets}, updated_at = ? "
                f"WHERE document_id = ? AND page_number = ?",
                vals + [now, document_id, int(page_number)],
            )
        else:
            cur = conn.execute(
                "UPDATE page_states SET updated_at = ? "
                "WHERE document_id = ? AND page_number = ?",
                [now, document_id, int(page_number)],
            )
        if cur.rowcount == 0:
            cols = ["document_id", "page_number", *fields.keys(), "updated_at"]
            conn.execute(
                f"INSERT INTO page_states ({', '.join(cols)}) "
                f"VALUES ({', '.join('?' for _ in cols)})",
                [document_id, int(page_number), *vals, now],
            )


def set_page_states_bulk(
    conn: sqlite3.Connection, document_id: str, pages: "list[models.PageInfo]",
) -> None:
    """analyze 阶段的落库口：分类结果 + 页面几何一起写。

    几何（width/height/has_images）必须在这里落库 —— 否则 order 阶段断点续跑、
    以及校正 UI 画块框时都得重新打开 PDF 跑一遍 classify_pages。"""
    with _transaction(conn):
        for pi in pages:
            extra: dict[str, Any] = {}
            if getattr(pi, "order_confidence", None) is not None:
                extra["order_confidence"] = pi.order_confidence
            width = float(getattr(pi, "width", 0.0) or 0.0)
            height = float(getattr(pi, "height", 0.0) or 0.0)
            if width > 0:
                extra["width"] = width
            if height > 0:
                extra["height"] = height
            extra["has_images"] = bool(getattr(pi, "has_images", False))
            upsert_page_state(
                conn, document_id, pi.page_number,
                page_kind=pi.page_kind,
                char_count=int(pi.char_count),
                needs_review=bool(pi.needs_review),
                **extra,
            )


def get_page_state(conn: sqlite3.Connection, document_id: str, page_number: int) -> Optional[dict]:
    cur = conn.execute(
        "SELECT * FROM page_states WHERE document_id = ? AND page_number = ?",
        (document_id, int(page_number)))
    row = cur.fetchone()
    return dict(row) if row else None


def list_page_states(
    conn: sqlite3.Connection, document_id: str, *,
    filter: Optional[str] = None, offset: int = 0, limit: Optional[int] = 100,
) -> list[dict]:
    """filter：None | needs_review | unreviewed | in_progress | approved | flagged
    | text | scanned | mixed | empty（后四个按 page_kind）。"""
    where = ["document_id = ?"]
    vals: list[Any] = [document_id]
    if filter is not None:
        if filter == "needs_review":
            where.append("needs_review = 1")
        elif filter in models.REVIEW_STATES:
            where.append("review_status = ?")
            vals.append(filter)
        elif filter in _BLOCK_PAGE_FILTERS:
            where.append("page_kind = ?")
            vals.append(filter)
        else:
            raise ValueError(f"未知页过滤条件 filter：{filter!r}")
    lim = -1 if limit is None else int(limit)
    cur = conn.execute(
        f"SELECT * FROM page_states WHERE {' AND '.join(where)} "
        f"ORDER BY page_number ASC LIMIT ? OFFSET ?",
        vals + [lim, int(offset)],
    )
    return _rows(cur)


def count_pages_by_review(conn: sqlite3.Connection, document_id: str) -> dict:
    """{unreviewed, in_progress, approved, flagged} → 每类页数（缺失补 0）。"""
    counts = {s: 0 for s in models.REVIEW_STATES}
    cur = conn.execute(
        "SELECT review_status, COUNT(*) AS n FROM page_states "
        "WHERE document_id = ? GROUP BY review_status", (document_id,))
    for row in cur:
        counts[row["review_status"]] = int(row["n"])
    return counts


# ---------------------------------------------------------------------------
# ocr_blocks —— 只增不改（DESIGN §4 API 纪律）
# ---------------------------------------------------------------------------


def insert_blocks(conn: sqlite3.Connection, blocks: "list[models.TextBlock]", document_id: str) -> int:
    """Persist blocks with INSERT OR IGNORE — 返回**实际新增**行数。

    同一 block_id 的再次写入会被 SQLite 忽略：original_text 逐字节保持首次
    写入值（硬性要求 #5）。事务粒度 = 一页一个事务（DESIGN §4「长循环按页
    提交，不跨页持有写锁」）。to_row() 的列序契约见 _SQL_INSERT_BLOCK 注释。"""
    by_page: dict[int, list[models.TextBlock]] = {}
    for b in blocks or []:
        by_page.setdefault(int(b.page_number), []).append(b)
    added = 0
    for _page_no, items in by_page.items():
        with _transaction(conn):
            cur = conn.executemany(_SQL_INSERT_BLOCK, (b.to_row(document_id) for b in items))
            if cur.rowcount and cur.rowcount > 0:
                added += cur.rowcount
    return added


def page_blocks(conn: sqlite3.Connection, document_id: str, page_number: int) -> list[dict]:
    cur = conn.execute(
        "SELECT * FROM ocr_blocks WHERE document_id = ? AND page_number = ? "
        "ORDER BY order_index ASC, block_id ASC", (document_id, int(page_number)))
    return _rows(cur)


def effective_blocks(conn: sqlite3.Connection, document_id: str, page_number: int) -> list[dict]:
    """一页的「原文 + 校正」合并视图 —— 只查 v_effective_blocks，不自行 JOIN。"""
    cur = conn.execute(
        "SELECT * FROM v_effective_blocks WHERE document_id = ? AND page_number = ? "
        "ORDER BY order_index ASC, block_id ASC", (document_id, int(page_number)))
    return _rows(cur)


def iter_effective_book(
    conn: sqlite3.Connection, document_id: str, *, body_only: bool = True,
) -> Iterator[dict]:
    """按 (page_number, order_index) 顺序流式产出全书有效块（读视图）。"""
    sql = "SELECT * FROM v_effective_blocks WHERE document_id = ?"
    vals: list[Any] = [document_id]
    if body_only:
        sql += " AND block_kind = 'body'"
    sql += " ORDER BY page_number ASC, order_index ASC, block_id ASC"
    cur = conn.execute(sql, vals)
    for row in cur:
        yield dict(row)


def block_count(conn: sqlite3.Connection, document_id: str) -> int:
    cur = conn.execute("SELECT COUNT(*) AS n FROM ocr_blocks WHERE document_id = ?",
                       (document_id,))
    return int(cur.fetchone()["n"])


def update_block_layout(
    conn: sqlite3.Connection, document_id: str, page_number: int, block_id: str, *,
    order_index: Optional[int] = None, block_kind: Optional[str] = None,
    confidence: Optional[float] = None, lang_hint: Optional[str] = None,
) -> bool:
    """★ 唯一的 ocr_blocks UPDATE 入口（order 阶段用）★

    只允许改排版元数据：order_index / block_kind / confidence / lang_hint。
    SQL 中绝不出现 original_text ——「校正/整理不覆盖原文」的结构性保证，
    tests/test_doc_storage.py 有源码级扫描守着。"""
    parts: list[str] = []
    vals: list[Any] = []
    if order_index is not None:
        parts.append("order_index = ?")
        vals.append(int(order_index))
    if block_kind is not None:
        if block_kind not in models.BLOCK_KINDS:
            raise ValueError(f"未知 block_kind：{block_kind}（可选：{list(models.BLOCK_KINDS)}）")
        parts.append("block_kind = ?")
        vals.append(block_kind)
    if confidence is not None:
        parts.append("confidence = ?")
        vals.append(float(confidence))
    if lang_hint is not None:
        parts.append("lang_hint = ?")
        vals.append(lang_hint)
    if not parts:
        return False
    vals += [document_id, int(page_number), block_id]
    sql = ("UPDATE ocr_blocks SET " + ", ".join(parts)
           + " WHERE document_id = ? AND page_number = ? AND block_id = ?")
    with _transaction(conn):
        cur = conn.execute(sql, vals)
    return cur.rowcount > 0


def update_block_layout_bulk(
    conn: sqlite3.Connection, document_id: str, page_number: int,
    rows: "Iterable[Any]",
) -> int:
    """:func:`update_block_layout` 的批量版：**一页一个事务**（R14）。

    ``rows`` 的每项可以是 ``(block_id, order_index, block_kind)`` 三元组，
    也可以是带 ``block_id`` 键、外加 ``order_index`` / ``block_kind`` /
    ``confidence`` / ``lang_hint`` 任意子集的映射（``TextBlock`` 本身即可，
    它有这些属性）。``None`` 表示「这一列不动」，与单块版语义一致。

    逐块调用在长文档上是 N 次 BEGIN/COMMIT（500 页 × 15 块 ≈ 7500 次事务），
    order 阶段应当用本函数。返回值是实际被更新的行数。

    ★ 与单块版同一条红线：SQL 里**只有排版元数据列**，绝不出现 ``original_text``。
    ``block_kind`` 先整体校验再动手，非法值不会留下改了一半的状态。
    """
    norm: list[tuple[str, Optional[int], Optional[str], Optional[float], Optional[str]]] = []
    for row in rows:
        if isinstance(row, dict):
            block_id = row["block_id"]
            order_index = row.get("order_index")
            block_kind = row.get("block_kind")
            confidence = row.get("confidence")
            lang_hint = row.get("lang_hint")
        elif isinstance(row, models.TextBlock):
            block_id, order_index = row.block_id, row.order_index
            block_kind, confidence, lang_hint = row.block_kind, row.confidence, row.lang_hint
        else:
            seq = tuple(row)
            block_id = seq[0]
            order_index = seq[1] if len(seq) > 1 else None
            block_kind = seq[2] if len(seq) > 2 else None
            confidence = seq[3] if len(seq) > 3 else None
            lang_hint = seq[4] if len(seq) > 4 else None
        if block_kind is not None and block_kind not in models.BLOCK_KINDS:
            raise ValueError(f"未知 block_kind：{block_kind}（可选：{list(models.BLOCK_KINDS)}）")
        norm.append((
            str(block_id),
            None if order_index is None else int(order_index),
            None if block_kind is None else str(block_kind),
            None if confidence is None else float(confidence),
            None if lang_hint is None else str(lang_hint),
        ))
    if not norm:
        return 0
    # COALESCE(?, col)：参数为 NULL 时保持原值 —— 等价于单块版「不传就不改」。
    # 可写列与单块版完全同一套（order_index/block_kind/confidence/lang_hint）
    sql = (
        "UPDATE ocr_blocks SET "
        "order_index = COALESCE(?, order_index), "
        "block_kind  = COALESCE(?, block_kind), "
        "confidence  = COALESCE(?, confidence), "
        "lang_hint   = COALESCE(?, lang_hint) "
        "WHERE document_id = ? AND page_number = ? AND block_id = ?")
    params = [(oi, bk, cf, lh, document_id, int(page_number), bid)
              for bid, oi, bk, cf, lh in norm]
    with _transaction(conn):
        cur = conn.executemany(sql, params)
    return int(cur.rowcount or 0)


def delete_document_blocks(conn: sqlite3.Connection, document_id: str, *, confirm: bool = False) -> int:
    """危险：清空原始识别结果。仅供「重新分析」显式调用，必须 confirm=True。

    返回删除的 ocr_blocks 行数。同时删除该文档的 corrections —— 否则同名的
    block_id 在重新分析后会被旧校正“借尸还魂”，违背“重新来过”的语义。"""
    if not confirm:
        raise RuntimeError(
            "delete_document_blocks 会删除原始识别结果，必须显式传 confirm=True "
            "（原始 OCR 文本按硬性要求 #5 默认不可删除）")
    with _transaction(conn):
        conn.execute("DELETE FROM corrections WHERE document_id = ?", (document_id,))
        cur = conn.execute("DELETE FROM ocr_blocks WHERE document_id = ?", (document_id,))
        n = cur.rowcount
    return int(n)


# ---------------------------------------------------------------------------
# corrections
# ---------------------------------------------------------------------------


def upsert_correction(
    conn: sqlite3.Connection, *, document_id: str, page_number: int, block_id: str,
    corrected_text: str, corrected_by: str = "human",
    provenance: Optional[Any] = None,
) -> None:
    """写校正 —— 永远不动 ocr_blocks；视图 COALESCE 决定取谁。"""
    if corrected_by not in _CORRECTED_BY:
        raise ValueError(f"corrected_by 必须是 {_CORRECTED_BY} 之一，收到 {corrected_by!r}")
    if isinstance(provenance, (dict, list)):
        provenance = json.dumps(provenance, ensure_ascii=False)
    now = time.time()
    with _transaction(conn):
        conn.execute(
            "INSERT INTO corrections (document_id, page_number, block_id, corrected_text, "
            "corrected_by, provenance, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(document_id, page_number, block_id) DO UPDATE SET "
            "corrected_text = excluded.corrected_text, "
            "corrected_by = excluded.corrected_by, "
            "provenance = excluded.provenance, "
            "updated_at = excluded.updated_at",
            (document_id, int(page_number), block_id, corrected_text,
             corrected_by, provenance, now, now),
        )


def upsert_corrections_bulk(conn: sqlite3.Connection, rows: "list[dict]") -> int:
    """rows: [{document_id, page_number, block_id, corrected_text,
    corrected_by?, provenance?}]，单事务，返回写入条数。"""
    n = 0
    with _transaction(conn):
        for r in rows or []:
            missing = {"document_id", "page_number", "block_id", "corrected_text"} - set(r)
            if missing:
                raise ValueError(f"upsert_corrections_bulk 行缺少键：{sorted(missing)}")
            upsert_correction(
                conn,
                document_id=r["document_id"],
                page_number=int(r["page_number"]),
                block_id=r["block_id"],
                corrected_text=r["corrected_text"],
                corrected_by=r.get("corrected_by", "human"),
                provenance=r.get("provenance"),
            )
            n += 1
    return n


def delete_correction(conn: sqlite3.Connection, document_id: str, page_number: int, block_id: str) -> bool:
    """撤销一条校正 → 该块经视图自动回退到 original_text。返回是否确有删除。"""
    with _transaction(conn):
        cur = conn.execute(
            "DELETE FROM corrections WHERE document_id = ? AND page_number = ? AND block_id = ?",
            (document_id, int(page_number), block_id))
    return cur.rowcount > 0


def delete_corrections_by(
    conn: sqlite3.Connection, document_id: str, page_number: Optional[int], corrected_by: str,
) -> int:
    """按来源批量撤销（revert_llm 用）。page_number=None → 全书该来源。"""
    if corrected_by not in _CORRECTED_BY:
        raise ValueError(f"corrected_by 必须是 {_CORRECTED_BY} 之一，收到 {corrected_by!r}")
    sql = "DELETE FROM corrections WHERE document_id = ? AND corrected_by = ?"
    vals: list[Any] = [document_id, corrected_by]
    if page_number is not None:
        sql += " AND page_number = ?"
        vals.append(int(page_number))
    with _transaction(conn):
        cur = conn.execute(sql, vals)
    return int(cur.rowcount)


def correction_stats(conn: sqlite3.Connection, document_id: str) -> dict:
    stats = {"human": 0, "llm": 0, "pages_touched": 0}
    cur = conn.execute(
        "SELECT corrected_by, COUNT(*) AS n FROM corrections "
        "WHERE document_id = ? GROUP BY corrected_by", (document_id,))
    for row in cur:
        stats[row["corrected_by"]] = int(row["n"])
    cur = conn.execute(
        "SELECT COUNT(DISTINCT page_number) AS n FROM corrections WHERE document_id = ?",
        (document_id,))
    stats["pages_touched"] = int(cur.fetchone()["n"])
    return stats


# ---------------------------------------------------------------------------
# chapters / outputs / qc
# ---------------------------------------------------------------------------


def replace_chapters(conn: sqlite3.Connection, document_id: str, chapters: "list[models.Chapter]") -> int:
    """整体替换（chapters 阶段每次重跑都是全量重算）。"""
    now_items: list[tuple] = []
    for idx, ch in enumerate(chapters or []):
        if ch.source not in _CHAPTER_SOURCES:
            raise ValueError(f"未知章节来源 source：{ch.source}（可选：{_CHAPTER_SOURCES}）")
        now_items.append((document_id, idx, ch.title, int(ch.level),
                          int(ch.page_start), ch.first_block, ch.source))
    with _transaction(conn):
        conn.execute("DELETE FROM chapters WHERE document_id = ?", (document_id,))
        if now_items:
            conn.executemany(
                "INSERT INTO chapters (document_id, idx, title, level, page_start, "
                "first_block, source) VALUES (?, ?, ?, ?, ?, ?, ?)", now_items)
    return len(now_items)


def list_chapters(conn: sqlite3.Connection, document_id: str) -> list[dict]:
    cur = conn.execute(
        "SELECT * FROM chapters WHERE document_id = ? ORDER BY idx ASC", (document_id,))
    return _rows(cur)


def record_output(
    conn: sqlite3.Connection, *, document_id: str, fmt: str, path: "str | Path",
    size_bytes: Optional[int] = None, sha256: Optional[str] = None,
) -> int:
    """登记产物。UNIQUE(document_id, fmt, path)：同一路径重录视为覆盖。"""
    with _transaction(conn):
        cur = conn.execute(
            "INSERT OR REPLACE INTO outputs (document_id, fmt, path, size_bytes, sha256, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (document_id, fmt, str(path),
             None if size_bytes is None else int(size_bytes), sha256, time.time()))
    return int(cur.lastrowid or 0)


def list_outputs(conn: sqlite3.Connection, document_id: str) -> list[dict]:
    cur = conn.execute(
        "SELECT * FROM outputs WHERE document_id = ? ORDER BY created_at DESC, id DESC",
        (document_id,))
    return _rows(cur)


def save_qc(conn: sqlite3.Connection, document_id: str, report: "models.QcReport") -> None:
    with _transaction(conn):
        conn.execute(
            "INSERT OR REPLACE INTO qc_reports (document_id, report_json, created_at) "
            "VALUES (?, ?, ?)", (document_id, report.to_json(), time.time()))


def get_qc(conn: sqlite3.Connection, document_id: str) -> "Optional[models.QcReport]":
    cur = conn.execute("SELECT report_json FROM qc_reports WHERE document_id = ?",
                       (document_id,))
    row = cur.fetchone()
    return models.QcReport.from_json(row["report_json"]) if row else None


# ---------------------------------------------------------------------------
# checkpoints（文件系统，不在 DB；DESIGN §3.2 workdir/checkpoints/<stage>.done）
# ---------------------------------------------------------------------------


def stage_done(cfg, stage: str) -> bool:
    """cfg 需具备 checkpoint_dir()（DocConfig 即可）。"""
    return (cfg.checkpoint_dir() / f"{stage}.done").is_file()


def mark_stage_done(cfg, stage: str) -> None:
    d = cfg.checkpoint_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{stage}.done").write_text(f"{time.time():.6f}\n", encoding="utf-8")


def clear_checkpoints(cfg, from_stage: Optional[str] = None) -> None:
    """from_stage=None → 清掉全部 *.done；否则按 models.STAGES 顺序清除
    该阶段**及其之后**的所有 checkpoint（之前的保留，支持增量重跑）。"""
    d = cfg.checkpoint_dir()
    if not d.is_dir():
        return
    if from_stage is None:
        for p in d.glob("*.done"):
            p.unlink(missing_ok=True)
        return
    if from_stage not in models.STAGES:
        raise ValueError(f"未知阶段：{from_stage}（可选：{list(models.STAGES)}）")
    for s in models.STAGES[models.STAGES.index(from_stage):]:
        (d / f"{s}.done").unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Self-test entry (run: python document_processing/storage.py)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    td = tempfile.mkdtemp(prefix="dp-selftest-")
    dbp = Path(td) / "documents.db"
    conn = open_db(dbp)
    init_db(conn)  # 第二次也必须无报错（幂等）
    tables = [r["name"] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type IN ('table','view') "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    print(f"# storage.py self-test — db: {dbp}")
    print(f"# journal_mode = {conn.execute('PRAGMA journal_mode').fetchone()[0]}, "
          f"user_version = {conn.execute('PRAGMA user_version').fetchone()[0]}")
    print("# tables/views:")
    for t in tables:
        print(f"#   {t}")
    demo = models.TextBlock(0, models.TextBlock.make_block_id(0, 0), "自测文本",
                            confidence=1.0)
    doc = create_document(conn, doc_id="selftest", source_pdf=Path(td) / "selftest.pdf",
                          workdir=td, output_dir=td)
    print(f"# documents row: state={doc['state']} mode={doc['mode']}")
    print(f"# insert_blocks added = {insert_blocks(conn, [demo, demo], 'selftest')} (第二次同 id 应为 0)")
    eb = effective_blocks(conn, "selftest", 0)
    print(f"# effective_blocks[0].effective_text = {eb[0]['effective_text']!r}, "
          f"text_origin = {eb[0]['text_origin']!r}")
    conn.close()
    print("# OK")
