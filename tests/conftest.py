"""Shared pytest fixtures for the document_processing test suite.

Scope discipline: **fixtures only** — no ``pytest_collection_modifyitems``,
no ``collect_ignore``, no autouse fixtures — so the pre-existing translation
tests keep discovering/behaving exactly as before.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from document_processing import config as dp_config  # noqa: E402
from document_processing import storage as dp_storage  # noqa: E402


@pytest.fixture
def doc_root(tmp_path):
    """A throwaway doc_library/ root inside tmp_path."""
    d = tmp_path / "doc_library"
    d.mkdir(parents=True, exist_ok=True)
    return d


@pytest.fixture
def sample_text_pdf():
    """Absolute path to the text-layer PDF (with bookmarks/header/footer)."""
    p = ROOT / "tests" / "fixtures" / "sample_text.pdf"
    if not p.is_file():
        pytest.skip(f"测试夹具缺失: {p}")
    return str(p)


@pytest.fixture
def sample_scanned_pdf():
    """Absolute path to the image-only (scanned) PDF."""
    p = ROOT / "tests" / "fixtures" / "sample_scanned.pdf"
    if not p.is_file():
        pytest.skip(f"测试夹具缺失: {p}")
    return str(p)


@pytest.fixture
def db(tmp_path):
    """An initialized sqlite connection (WAL, full schema); closed after test."""
    conn = dp_storage.connect(tmp_path / "documents.db")
    dp_storage.init_db(conn)
    yield conn
    conn.close()


@pytest.fixture
def doc_cfg(tmp_path, sample_text_pdf):
    """A ready-to-use DocConfig pointing at tmp_path; no dirs created here
    (tests decide when to call ensure_dirs)."""
    return dp_config.DocConfig(
        pdf=sample_text_pdf,
        doc_root=str(tmp_path / "doc_library"),
        doc_id="fixture-doc",
        formats=["epub"],
        ocr="off",
    )
