"""Kindle 导出链 focused tests：capability 检查、结构化转换报告、EPUB 保留、旧接口兼容。

**离线口径**：不联网、默认不依赖真机 Calibre（``subprocess.run`` / 发现链全部
monkeypatch）；唯一一条真机用例标了 ``@pytest.mark.calibre``，没装自动 skip。

守的东西：

* 调用前 ``check_capability``：找不到 ebook-convert 时 detailed 路径一个
  subprocess 都不碰，warning 说清「已保留 EPUB」+ 下一步；
* ``convert_from_epub_detailed`` / ``convert_document_detailed``：产物/大小/
  耗时/退出码/stderr 摘要/失败原因/建议，全部 JSON 可序列化；
* EPUB→AZW3 之后 EPUB **必须仍在**（``epub_preserved``）；
* 旧接口 ``convert_from_epub`` / ``convert_document`` 行为逐字不变
  （异常类型、消息文案、四键返回行、不写 outputs 表）。
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import subprocess
import zipfile
from pathlib import Path

import pytest

from document_processing import calibre_adapter as ca
from document_processing import ebook_builder, models, storage
from document_processing.config import DocConfig

pytestmark = [
    pytest.mark.filterwarnings("ignore::UserWarning"),
    pytest.mark.filterwarnings("ignore::FutureWarning"),
]

DOC = "kindlex-doc"
FAKE_EXE = "kindlex-fake-ebook-convert"
TAIL_MARK = "TAIL-Of-Kindlex-Error"


# ---------------------------------------------------------------------------
# fixtures / helpers
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _no_ambient_calibre_env(monkeypatch):
    """起点干净：本机若设了 MOL_EBOOK_CONVERT 会让「找不到 Calibre」类用例失真。"""
    monkeypatch.delenv(ca.ENV_EXE, raising=False)


@contextlib.contextmanager
def _quiet():
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        yield buf


def make_cfg(tmp_path, doc_id=DOC, **kw) -> DocConfig:
    defaults = dict(doc_root=str(tmp_path / "lib"), doc_id=doc_id,
                    title="雾中来信", author="测试作者", language="zh",
                    formats=["epub"], ocr="off")
    defaults.update(kw)
    cfg = DocConfig(**defaults)
    cfg.ensure_dirs()
    return cfg


def seed_epub_record(conn, cfg: DocConfig, *, body: bytes = b"KINDLEX-EPUB-BYTES") -> Path:
    """建文档 + 登记一条真实存在的 EPUB（= pipeline 在 convert 之前做的事）。"""
    storage.create_document(conn, doc_id=cfg.doc_id, source_pdf="fixture.pdf",
                            workdir=str(cfg.resolved_workdir()),
                            output_dir=str(cfg.resolved_output_dir()))
    epub = cfg.resolved_output_dir() / "雾中来信.epub"
    epub.write_bytes(body)
    storage.record_output(conn, document_id=cfg.doc_id, fmt="epub", path=epub,
                          size_bytes=len(body), sha256="0" * 64)
    return epub


def patch_run(monkeypatch, *, returncode: int = 0, stderr: str = "",
              stdout: str = "", side_effect=None) -> list:
    calls: list[tuple[list[str], dict]] = []

    def fake_run(cmd, **kwargs):
        calls.append(([str(c) for c in cmd], kwargs))
        if side_effect is not None:
            return side_effect(cmd, kwargs)
        if returncode == 0:
            Path(cmd[-1]).write_bytes(b"AZW3-ish bytes")
        return subprocess.CompletedProcess(list(cmd), returncode, stdout=stdout, stderr=stderr)

    monkeypatch.setattr(subprocess, "run", fake_run)
    return calls


def use_fake_calibre(monkeypatch, exe: str = FAKE_EXE) -> None:
    monkeypatch.setattr(ca, "find_ebook_convert", lambda override=None: exe)


# ---------------------------------------------------------------------------
# 1. capability 检查（调用前）
# ---------------------------------------------------------------------------


def test_check_capability_reports_missing_calibre(monkeypatch):
    monkeypatch.setattr(ca.shutil, "which", lambda _name: None)
    cap = ca.check_capability()
    assert cap["available"] is False
    assert cap["exe"] is None and cap["version"] is None
    assert cap["reason"] == "calibre_not_found"
    assert ca.ENV_EXE in cap["suggestion"]
    json.dumps(cap)  # 机器可读：直接可序列化


def test_check_capability_reports_exe_and_version(monkeypatch):
    monkeypatch.setattr(ca, "find_ebook_convert", lambda override=None: FAKE_EXE)
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(
        list(cmd), 0, stdout="ebook-convert (calibre 7.6.0)\n", stderr=""))
    cap = ca.check_capability()
    assert cap == {"available": True, "exe": FAKE_EXE, "version": "7.6.0",
                   "reason": None, "suggestion": None}
    assert ca.check_capability(probe_version=False)["version"] is None
    json.dumps(cap)


def test_detailed_conversion_without_calibre_never_spawns(monkeypatch, db, tmp_path):
    """capability 短路：找不到 Calibre → 零 subprocess、只一条「已保留 EPUB」。"""
    def boom(*args, **kwargs):
        raise AssertionError("缺 Calibre 时不应有任何 subprocess")

    monkeypatch.setattr(ca.shutil, "which", lambda _name: None)
    monkeypatch.setattr(subprocess, "run", boom)
    cfg = make_cfg(tmp_path)
    epub = seed_epub_record(db, cfg)
    with _quiet():
        detail = ca.convert_document_detailed(db, cfg, cfg.doc_id, ["azw3"])
    assert detail["ok"] is False and detail["artifacts"] == []
    assert detail["capability"]["available"] is False
    assert any("已保留 EPUB" in w for w in detail["warnings"])
    assert detail["epub"] is None and detail["epub_preserved"] is True
    json.dumps(detail)
    assert epub.is_file()  # EPUB 分毫不动
    assert [r["fmt"] for r in storage.list_outputs(db, cfg.doc_id)] == ["epub"]


# ---------------------------------------------------------------------------
# 2. convert_from_epub_detailed：结构化单格式结果
# ---------------------------------------------------------------------------


def test_detailed_success_row_shape(tmp_path, monkeypatch):
    payload = b"KF8 fake payload" * 20

    def write_real(cmd, kwargs):
        Path(cmd[-1]).write_bytes(payload)
        return subprocess.CompletedProcess(list(cmd), 0, stdout="100%", stderr="note")

    epub = tmp_path / "书.epub"
    epub.write_bytes(b"EPUB-ish")
    patch_run(monkeypatch, side_effect=write_real)
    with _quiet():
        row = ca.convert_from_epub_detailed(epub, "azw3", tmp_path / "书.azw3", FAKE_EXE)
    assert row["ok"] is True
    assert row["format"] == "azw3" and Path(row["path"]) == tmp_path / "书.azw3"
    assert row["size"] == len(payload)
    assert row["sha256"] == hashlib.sha256(payload).hexdigest()
    assert row["returncode"] == 0
    assert row["failure_reason"] is None and row["suggestion"] is None
    assert 0.0 <= row["duration_seconds"] < 60
    json.dumps(row)


def test_detailed_failure_rows_are_actionable(tmp_path, monkeypatch):
    epub = tmp_path / "b.epub"
    epub.write_bytes(b"EPUB-ish")

    def write_then_delete(cmd, kwargs):
        path = Path(cmd[-1])
        path.write_bytes(b"junk")
        path.unlink()
        return subprocess.CompletedProcess(list(cmd), 0, stdout="", stderr="")

    cases = [
        # (kwargs/构造, 期望 failure_reason, 消息必含词)
        (dict(returncode=1, stderr="boom " * 400 + TAIL_MARK), "nonzero_exit", "退出码 1"),
        (dict(returncode=0, side_effect=write_then_delete),
         "missing_or_empty_output", "产物不存在或为空"),
    ]
    for run_kwargs, reason, needle in cases:
        patch_run(monkeypatch, **run_kwargs)
        with _quiet():
            row = ca.convert_from_epub_detailed(epub, "azw3", tmp_path / "x.azw3",
                                                FAKE_EXE)
        assert row["ok"] is False and row["failure_reason"] == reason, row
        assert needle in row["message"], row
        assert row["suggestion"], "失败必须带建议"
        if reason == "nonzero_exit":
            assert TAIL_MARK in (row["stderr_tail"] or row["message"]), row
        json.dumps(row)

    def raise_timeout(cmd, kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout") or 0,
                                        stderr="late stderr noise")

    patch_run(monkeypatch, side_effect=raise_timeout)
    with _quiet():
        row = ca.convert_from_epub_detailed(epub, "azw3", tmp_path / "x.azw3",
                                            FAKE_EXE, timeout=5)
    assert row["failure_reason"] == "timeout" and "超时" in row["message"]
    assert "EPUB 已保留" in row["suggestion"]
    json.dumps(row)


def test_detailed_input_and_format_guards(tmp_path):
    epub = tmp_path / "b.epub"
    epub.write_bytes(b"EPUB-ish")
    row = ca.convert_from_epub_detailed(tmp_path / "ghost.epub", "azw3",
                                        tmp_path / "x.azw3", FAKE_EXE)
    assert row["failure_reason"] == "input_missing"
    row = ca.convert_from_epub_detailed(epub, "pdf", tmp_path / "x.pdf", FAKE_EXE)
    assert row["failure_reason"] == "bad_format"
    row = ca.convert_from_epub_detailed(epub, "epub", tmp_path / "x.epub", FAKE_EXE)
    assert row["failure_reason"] == "bad_format"
    row = ca.convert_from_epub_detailed(epub, "azw3", tmp_path / "x.azw3", "")
    assert row["failure_reason"] == "calibre_not_found"
    assert ca.ENV_EXE in row["suggestion"]
    for row_and_json in ():
        json.dumps(row_and_json)


def test_detailed_txt_needs_no_subprocess(tmp_path, monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("txt 不该碰 subprocess")

    monkeypatch.setattr(subprocess, "run", boom)
    epub = ca._selftest_epub(tmp_path / "s.epub")
    with _quiet():
        row = ca.convert_from_epub_detailed(epub, "txt", tmp_path / "s.txt", "")
    assert row["ok"] is True and row["returncode"] == 0
    assert row["size"] > 0 and row["sha256"]
    json.dumps(row)


# ---------------------------------------------------------------------------
# 3. 旧接口 convert_from_epub 行为逐字不变
# ---------------------------------------------------------------------------


def test_legacy_convert_from_epub_raise_types(tmp_path):
    epub = tmp_path / "b.epub"
    epub.write_bytes(b"EPUB-ish")
    with pytest.raises(ca.CalibreNotFound) as info:
        ca.convert_from_epub(epub, "azw3", tmp_path / "x.azw3", "")
    assert ca.ENV_EXE in info.value.hint
    with pytest.raises(FileNotFoundError):
        ca.convert_from_epub(tmp_path / "ghost.epub", "azw3", tmp_path / "x.azw3", FAKE_EXE)
    with pytest.raises(ValueError):
        ca.convert_from_epub(epub, "epub", tmp_path / "x.epub", FAKE_EXE)
    with pytest.raises(ValueError):
        ca.convert_from_epub(epub, "exe", tmp_path / "x.exe", FAKE_EXE)


def test_legacy_convert_from_epub_failure_message_unchanged(tmp_path, monkeypatch):
    epub = tmp_path / "b.epub"
    epub.write_bytes(b"EPUB-ish")
    long_stderr = ("noise " * 500) + "x" * 2500 + TAIL_MARK
    patch_run(monkeypatch, returncode=1, stderr=long_stderr)
    with pytest.raises(RuntimeError) as info:
        ca.convert_from_epub(epub, "azw3", tmp_path / "b.azw3", FAKE_EXE, timeout=77)
    msg = str(info.value)
    assert isinstance(info.value, RuntimeError)  # ConvertError 是 RuntimeError 子类
    assert "AZW3" in msg and FAKE_EXE in msg and "退出码 1" in msg
    assert TAIL_MARK in msg, "失败消息必须带 stderr 末尾"
    assert "x" * (ca.STDERR_TAIL + 1) not in msg, "stderr 必须截断"
    assert "建议" in msg and ca.ENV_EXE in msg
    # 结构化字段就在异常对象上（detailed 层用它们组装产物行）
    assert getattr(info.value, "failure_reason", None) == "nonzero_exit"
    assert TAIL_MARK in getattr(info.value, "stderr_tail", "")
    assert getattr(info.value, "returncode", None) == 1
    assert getattr(info.value, "suggestion", None)


def test_legacy_convert_from_epub_success_returns_path(tmp_path, monkeypatch):
    epub = tmp_path / "书.epub"
    epub.write_bytes(b"EPUB-ish")
    calls = patch_run(monkeypatch, stdout="100%")
    with _quiet():
        got = ca.convert_from_epub(epub, "azw3", tmp_path / "out dir" / "书.azw3",
                                   FAKE_EXE, timeout=77)
    assert got == tmp_path / "out dir" / "书.azw3" and got.is_file()
    cmd, kwargs = calls[0]
    assert cmd == [FAKE_EXE, str(epub), str(got)]
    assert kwargs.get("capture_output") is True and kwargs.get("text") is True
    assert kwargs.get("timeout") == 77


# ---------------------------------------------------------------------------
# 4. convert_document_detailed：产物/大小/时间/退出码/EPUB 保留
# ---------------------------------------------------------------------------


def test_convert_document_detailed_reports_artifacts(db, tmp_path, monkeypatch):
    payload = b"KINDLEX-AZW3-" + b"bytes" * 200

    def fake_convert(epub_path, fmt, out_path, exe, *, timeout=ca.DEFAULT_TIMEOUT):
        out = Path(str(out_path))
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(payload)
        return out

    use_fake_calibre(monkeypatch)
    monkeypatch.setattr(ca, "convert_from_epub", fake_convert)
    cfg = make_cfg(tmp_path)
    epub = seed_epub_record(db, cfg)

    with _quiet():
        detail = ca.convert_document_detailed(db, cfg, cfg.doc_id, ["azw3", "mobi", "bogus"])

    assert detail["ok"] is True   # 合法目标（azw3/mobi）全部成功
    assert detail["targets"] == ["azw3", "mobi"]   # bogus 在清洗时被剔除
    assert detail["capability"]["available"] is True
    assert detail["epub"] == str(epub)
    assert detail["epub_preserved"] is True, "EPUB 转 AZW3 后必须保留"
    assert [a["format"] for a in detail["artifacts"]] == ["azw3", "mobi"]
    for row in detail["artifacts"]:
        assert row["ok"] is True
        assert row["size"] == len(payload)
        assert row["sha256"] == hashlib.sha256(payload).hexdigest()
        assert row["returncode"] == 0 and row["duration_seconds"] >= 0
    assert {o["format"]: o for o in detail["outputs"]}["azw3"]["size"] == len(payload)
    assert any("未知输出格式" in w for w in detail["warnings"])
    assert Path(detail["epub"]).read_bytes() == b"KINDLEX-EPUB-BYTES", "EPUB 内容分毫不动"
    json.dumps(detail)  # 整份报告机器可读


def test_convert_document_detailed_one_failure_keeps_other_and_epub(db, tmp_path, monkeypatch):
    def flaky(epub_path, fmt, out_path, exe, *, timeout=ca.DEFAULT_TIMEOUT):
        if fmt == "mobi":
            err = RuntimeError("Calibre 转换失败（MOBI）：退出码 1")
            err.failure_reason = "nonzero_exit"
            err.suggestion = "先手动复现"
            err.returncode = 1
            err.stderr_tail = "tail"
            raise err
        out = Path(str(out_path))
        out.write_bytes(b"azw3 bytes")
        return out

    use_fake_calibre(monkeypatch)
    monkeypatch.setattr(ca, "convert_from_epub", flaky)
    cfg = make_cfg(tmp_path)
    seed_epub_record(db, cfg)
    with _quiet():
        detail = ca.convert_document_detailed(db, cfg, cfg.doc_id, ["azw3", "mobi"])
    assert detail["ok"] is False
    assert [a["ok"] for a in detail["artifacts"]] == [True, False]
    bad = detail["artifacts"][1]
    assert bad["failure_reason"] == "nonzero_exit"
    assert bad["suggestion"] == "先手动复现"
    assert bad["returncode"] == 1 and bad["stderr_tail"] == "tail"
    assert any("MOBI 转换失败" in w for w in detail["warnings"])
    assert detail["epub_preserved"] is True
    json.dumps(detail)


def test_plain_runtime_error_still_gets_structured_row(db, tmp_path, monkeypatch):
    """第三方（旧式）monkeypatch 只抛普通 RuntimeError → 也要落进结构化失败行。"""
    def old_style(epub_path, fmt, out_path, exe, *, timeout=ca.DEFAULT_TIMEOUT):
        raise RuntimeError("Calibre 转换超时（9s）：AZW3 未完成")

    use_fake_calibre(monkeypatch)
    monkeypatch.setattr(ca, "convert_from_epub", old_style)
    cfg = make_cfg(tmp_path)
    seed_epub_record(db, cfg)
    with _quiet():
        detail = ca.convert_document_detailed(db, cfg, cfg.doc_id, ["azw3"])
    row = detail["artifacts"][0]
    assert row["ok"] is False
    assert row["failure_reason"] == "timeout", row   # 从消息推断
    assert row["duration_seconds"] >= 0
    json.dumps(detail)


# ---------------------------------------------------------------------------
# 5. 旧接口 convert_document 兼容（与 test_doc_calibre 同口径的轻量回归）
# ---------------------------------------------------------------------------


def test_legacy_convert_document_shape_unchanged(db, tmp_path, monkeypatch):
    payload = b"legacy-row-bytes"

    def fake_convert(epub_path, fmt, out_path, exe, *, timeout=ca.DEFAULT_TIMEOUT):
        out = Path(str(out_path))
        out.write_bytes(payload)
        return out

    use_fake_calibre(monkeypatch)
    monkeypatch.setattr(ca, "convert_from_epub", fake_convert)
    cfg = make_cfg(tmp_path)
    seed_epub_record(db, cfg)
    with _quiet():
        outputs, warnings = ca.convert_document(db, cfg, cfg.doc_id, ["azw3"])
    assert warnings == []
    assert len(outputs) == 1
    assert set(outputs[0]) == {"format", "path", "size", "sha256"}, "四键形状是契约"
    assert outputs[0]["sha256"] == hashlib.sha256(payload).hexdigest()
    assert [r["fmt"] for r in storage.list_outputs(db, cfg.doc_id)] == ["epub"], \
        "旧口径：层不写 outputs 表"


def test_legacy_convert_document_degrades_without_calibre(db, tmp_path, monkeypatch):
    monkeypatch.setattr(ca.shutil, "which", lambda _name: None)
    cfg = make_cfg(tmp_path)
    seed_epub_record(db, cfg)
    with _quiet():
        outputs, warnings = ca.convert_document(db, cfg, cfg.doc_id, ["azw3"])
    assert outputs == []
    assert any("已保留 EPUB" in w and ca.ENV_EXE in w for w in warnings)


def test_legacy_convert_document_epub_only_never_looks_for_calibre(db, tmp_path, monkeypatch):
    def boom(_override=None):
        raise AssertionError("只要求 epub 时不该去找 Calibre")

    monkeypatch.setattr(ca, "find_ebook_convert", boom)
    cfg = make_cfg(tmp_path)
    seed_epub_record(db, cfg)
    for formats in (["epub"], [], None):
        with _quiet():
            assert ca.convert_document(db, cfg, cfg.doc_id, formats) == ([], [])


# ---------------------------------------------------------------------------
# 6. 真机（需要 Calibre；没装自动 skip）——EPUB 保留 + 大小合理
# ---------------------------------------------------------------------------


@pytest.fixture
def calibre_exe():
    import shutil
    exe = shutil.which("ebook-convert") or shutil.which("ebook-convert.exe")
    if not exe:
        pytest.skip("本机没有 Calibre ebook-convert，跳过真机实测")
    return exe


def _seed_chinese_book(tmp_path: Path):
    cfg = make_cfg(tmp_path, doc_id="kindlex-real", formats=["epub", "azw3"])
    conn = storage.connect(cfg.db_path())
    storage.init_db(conn)
    storage.create_document(conn, doc_id=cfg.doc_id, source_pdf="fixture.pdf",
                            workdir=str(cfg.resolved_workdir()),
                            output_dir=str(cfg.resolved_output_dir()),
                            title="雾中来信", author="测试作者", language="zh")
    seq = ["第一章 起风", "风从河面刮过来，带着湿气。",
           "第二章 落雨", "雨点敲在窗上，像有人在试探。"]
    blocks = [models.TextBlock(page_number=0, block_id=models.TextBlock.make_block_id(0, i),
                               original_text=t, confidence=1.0, block_kind="body",
                               order_index=i)
              for i, t in enumerate(seq)]
    storage.insert_blocks(conn, blocks, cfg.doc_id)
    storage.upsert_page_state(conn, cfg.doc_id, 0, page_kind="text")
    return conn, cfg


@pytest.mark.calibre
def test_real_epub_to_azw3_preserves_epub(tmp_path, calibre_exe):
    """真机：EPUB→AZW3 一次转换，EPUB 原文件仍在、内容不变、AZW3 非空。"""
    conn, cfg = _seed_chinese_book(tmp_path)
    try:
        epub = ebook_builder.build_epub(conn, cfg, cfg.doc_id,
                                        cfg.resolved_output_dir() / "雾中来信.epub")
        before = epub.read_bytes()
        with _quiet():
            row = ca.convert_from_epub_detailed(
                epub, "azw3", epub.parent / "雾中来信.azw3", calibre_exe, timeout=600)
        assert row["ok"] is True and row["size"] > 0, row
        assert (epub.stat().st_size * 0.3) < row["size"]
        assert epub.read_bytes() == before, "EPUB 不得被转换改动"
        assert zipfile.is_zipfile(str(epub))
        assert zipfile.is_zipfile(str(row["path"])) is False  # KF8/PalmDB 容器
        json.dumps(row)
    finally:
        conn.close()
