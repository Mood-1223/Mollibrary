"""Tests for ``document_processing/calibre_adapter.py``（阶段 4）。

**离线口径**：除标了 ``@pytest.mark.calibre`` 的两条真机用例外，本文件绝不依赖
Calibre —— 一律 ``monkeypatch`` 伪造 ``shutil.which`` / ``subprocess.run``，
所以**没装 Calibre 的机器同样全绿**，装了 Calibre 的机器也不会因为真去转换而变慢。

守的东西：

* 硬性要求 #12：发现顺序 env → config(override) → ``which("ebook-convert")`` →
  ``which("ebook-convert.exe")`` → ``None``，且**源码里没有绝对路径字面量**
  （本文件自己也不写，扫描标记用拼接生成）；
* 硬性要求 #11：找不到 Calibre 时 ``convert_document`` 不抛异常，只回一条
  「已保留 EPUB」的 warning，EPUB 产物与记录分毫不动；
* ``convert_document`` **不写 outputs 表**（记录是 pipeline 的职责），返回行必须
  带 ``format/path/size/sha256`` 四键 —— 缺 sha256 会被 pipeline 的
  ``INSERT OR REPLACE`` 覆盖成 NULL；
* 单个格式失败不拖垮其它格式；``txt`` 不走 subprocess。
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest

from document_processing import calibre_adapter as ca
from document_processing import ebook_builder, models, pipeline, storage
from document_processing.config import DocConfig

pytestmark = [
    pytest.mark.filterwarnings("ignore::UserWarning"),
    pytest.mark.filterwarnings("ignore::FutureWarning"),
]

DOC = "calibre-doc"
#: 假可执行文件用**裸命令名**：本文件同样不得出现绝对路径字面量（要求 #12）
FAKE_EXE = "fake-ebook-convert-not-installed"
TAIL_MARK = "TAIL-Of-Calibre-Error"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def forbidden_literals() -> list[str]:
    """绝对路径字面量清单（拼接生成，免得测试文件自己就被扫描器抓住）。"""
    unix = [f"/{name}/" for name in ("usr", "opt", "bin", "home")]
    win = ["C:" + chr(92), "Pro" + "gram Files"]
    return unix + win


def events_of(buf: io.StringIO) -> list[dict]:
    """解析被收走的 stdout —— 每行必须是一个 JSON 事件（DESIGN §5.3）。"""
    out: list[dict] = []
    for line in buf.getvalue().splitlines():
        if not line.strip():
            continue
        assert line.lstrip().startswith("{"), f"stdout 混入非协议行：{line!r}"
        out.append(json.loads(line))
    return out


@contextlib.contextmanager
def _quiet():
    """吞掉 emit_* 写到 stdout 的事件行，返回缓冲区供断言。"""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        yield buf


def make_cfg(root: Path, doc_id: str = DOC, **kw) -> DocConfig:
    defaults = dict(doc_root=str(root / "library"), doc_id=doc_id,
                    title="雾中来信", author="测试作者", language="zh",
                    formats=["epub"], ocr="off")
    defaults.update(kw)
    cfg = DocConfig(**defaults)
    cfg.ensure_dirs()
    return cfg


def seed_epub_record(conn, cfg: DocConfig, *, body: bytes = b"FAKE-EPUB-BYTES") -> Path:
    """建文档 + 登记一条真实存在的 EPUB（= pipeline 在 convert 之前做的事）。"""
    storage.create_document(conn, doc_id=cfg.doc_id, source_pdf="fixture.pdf",
                            workdir=str(cfg.resolved_workdir()),
                            output_dir=str(cfg.resolved_output_dir()))
    epub = cfg.resolved_output_dir() / "雾中来信.epub"
    epub.write_bytes(body)
    storage.record_output(conn, document_id=cfg.doc_id, fmt="epub", path=epub,
                          size_bytes=len(body), sha256="0" * 64)
    return epub


def use_calibre(monkeypatch, exe: str = FAKE_EXE) -> None:
    """让发现链命中假 exe（真机与 PATH 都不参与）。"""
    monkeypatch.delenv(ca.ENV_EXE, raising=False)
    monkeypatch.setattr(ca, "find_ebook_convert", lambda override=None: exe)


def patch_run(monkeypatch, *, returncode: int = 0, stderr: str = "",
              stdout: str = "", side_effect=None) -> list:
    """伪造 ``subprocess.run``：记录 (cmd, kwargs)，默认「成功」时真写出产物文件。"""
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


def never_run(monkeypatch):
    """断言「这条路根本不该碰 subprocess」。"""
    def boom(*args, **kwargs):
        raise AssertionError("不该调用 subprocess.run")

    monkeypatch.setattr(subprocess, "run", boom)


def run_capture(cfg: DocConfig) -> tuple[int, list[dict]]:
    """``pipeline.run`` + 事件流捕获（与 test_doc_pipeline 的同名助手一致）。"""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = pipeline.run(cfg)
    return code, events_of(buf)


# ---------------------------------------------------------------------------
# 1. find_ebook_convert 四级优先级
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _no_ambient_calibre_env(monkeypatch):
    """开发机若设了 ``MOL_EBOOK_CONVERT``，会让「发现不到 Calibre」类用例失真。

    每条用例自己决定发现结果（env / override / which 各自 monkeypatch），autouse
    只保证起点干净 —— 本文件的结论因此与本机装了什么无关。
    """
    monkeypatch.delenv(ca.ENV_EXE, raising=False)


def test_env_var_wins_over_override_and_path(tmp_path, monkeypatch):
    """env ``MOL_EBOOK_CONVERT`` 最优先，即使 which 也能命中别的。"""
    monkeypatch.setenv(ca.ENV_EXE, "env-calibre")
    monkeypatch.setattr(ca.shutil, "which", lambda _name: str(tmp_path / "path-calibre"))
    assert ca.find_ebook_convert("cfg-calibre") == "env-calibre"


def test_override_used_when_env_absent(monkeypatch):
    """无 env、有 override（``cfg.ebook_convert_cmd``）→ 用 override。"""
    monkeypatch.delenv(ca.ENV_EXE, raising=False)
    monkeypatch.setattr(ca.shutil, "which", lambda _name: "path-calibre")
    assert ca.find_ebook_convert("cfg-calibre") == "cfg-calibre"


def test_blank_values_fall_through_to_which(monkeypatch):
    """空白 env / 空白 override 等于没设，不能把 " " 当成可执行文件名。"""
    monkeypatch.setenv(ca.ENV_EXE, "   ")
    monkeypatch.setattr(ca.shutil, "which", lambda _name: "path-calibre")
    assert ca.find_ebook_convert("") == "path-calibre"


def test_which_used_when_no_env_and_no_override(monkeypatch):
    monkeypatch.delenv(ca.ENV_EXE, raising=False)
    monkeypatch.setattr(ca.shutil, "which",
                        lambda name: "posix-calibre" if name == "ebook-convert" else None)
    assert ca.find_ebook_convert() == "posix-calibre"


def test_returns_none_when_nothing_found(monkeypatch):
    """四级全空 → ``None``（由调用方降级为警告，而不是抛异常）。"""
    monkeypatch.delenv(ca.ENV_EXE, raising=False)
    monkeypatch.setattr(ca.shutil, "which", lambda _name: None)
    assert ca.find_ebook_convert() is None
    assert ca.find_ebook_convert(None) is None


def test_windows_suffix_branch(monkeypatch):
    """Windows 分支：``ebook-convert`` 未命中时退到 ``ebook-convert.exe``。"""
    monkeypatch.delenv(ca.ENV_EXE, raising=False)
    monkeypatch.setattr(sys, "platform", "win32", raising=False)
    monkeypatch.setattr(ca.shutil, "which",
                        lambda name: "win-calibre.exe" if name.endswith(".exe") else None)
    assert ca.find_ebook_convert() == "win-calibre.exe"


def test_discovery_order_and_names(monkeypatch):
    """顺序硬口径：只查那两个名字，且 env 先于 override 先于 PATH。"""
    seen: list[str] = []
    monkeypatch.delenv(ca.ENV_EXE, raising=False)
    monkeypatch.setattr(ca.shutil, "which", lambda name: seen.append(name) or None)
    assert ca.find_ebook_convert() is None
    assert seen == list(ca.EXE_NAMES), seen
    assert ca.EXE_NAMES == ("ebook-convert", "ebook-convert.exe")


# ---------------------------------------------------------------------------
# 2. 源码里不得出现绝对路径字面量（要求 #12 的机器可检形式）
# ---------------------------------------------------------------------------


def test_source_has_no_hardcoded_absolute_path():
    src = Path(ca.__file__).read_text(encoding="utf-8")
    for literal in forbidden_literals():
        assert literal not in src, f"calibre_adapter.py 含硬编码路径字面量：{literal!r}"
    assert ca.ENV_EXE in src, "发现链必须认得 MOL_EBOOK_CONVERT"
    assert "ebook-convert" in src


def test_this_test_file_is_path_free_too():
    """这条测试文件自己也遵守同一口径（同一个坑不踩两次）。"""
    src = Path(__file__).resolve().read_text(encoding="utf-8")
    for literal in forbidden_literals():
        assert literal not in src, f"测试文件含绝对路径字面量：{literal!r}"


# ---------------------------------------------------------------------------
# 3. CalibreNotFound 的中文可操作建议
# ---------------------------------------------------------------------------


def test_calibre_not_found_hint_is_actionable():
    err = ca.CalibreNotFound()
    assert isinstance(err, RuntimeError)
    assert ca.ENV_EXE in err.hint, err.hint
    assert any("一" <= ch <= "鿿" for ch in err.hint), f"hint 应是中文建议：{err.hint}"
    assert "EPUB" in err.hint, err.hint


def test_convert_from_epub_without_exe_raises_calibre_not_found(tmp_path):
    """standalone 调用（没有 Calibre）用异常表达；pipeline 走 convert_document 不收这个。"""
    epub = tmp_path / "in.epub"
    epub.write_bytes(b"EPUB-ish")
    with pytest.raises(ca.CalibreNotFound) as info:
        ca.convert_from_epub(epub, "azw3", tmp_path / "out.azw3", "")
    assert ca.ENV_EXE in info.value.hint


# ---------------------------------------------------------------------------
# 4./5. convert_document 的两条降级路径（要求 #11）
# ---------------------------------------------------------------------------


def test_convert_document_without_calibre_only_warns(db, tmp_path, monkeypatch):
    """找不到 Calibre：不抛异常、不产出，warning 说清「已保留 EPUB」+ 下一步怎么办。"""
    monkeypatch.delenv(ca.ENV_EXE, raising=False)
    monkeypatch.setattr(ca.shutil, "which", lambda _name: None)
    cfg = make_cfg(tmp_path)
    epub = seed_epub_record(db, cfg)

    with _quiet() as buf:
        outputs, warnings = ca.convert_document(db, cfg, cfg.doc_id, ["azw3", "mobi"])

    assert outputs == []
    assert warnings, "缺 Calibre 必须给出 warning（要求 #11）"
    assert any("已保留 EPUB" in w for w in warnings), warnings
    assert ca.ENV_EXE in " ".join(warnings), warnings
    # ★ CCR-F3：层只返回 warning、不自己 emit（否则经 pipeline 时会重复发一次）；
    #   单点发事件是 pipeline._st_convert 的职责。这里断言层**没有**发 warn 事件。
    logs = [e for e in events_of(buf) if e["event"] == "log"]
    assert not any(e.get("level") == "warn" for e in logs), logs
    # EPUB 完全不受影响：文件还在，outputs 表没被动过
    assert epub.is_file()
    assert [r["fmt"] for r in storage.list_outputs(db, cfg.doc_id)] == ["epub"]


def test_convert_document_without_epub_record_warns(db, tmp_path, monkeypatch):
    """没有 EPUB 记录（epub 阶段没跑）→ warning，且绝不抛异常。"""
    use_calibre(monkeypatch)
    cfg = make_cfg(tmp_path)
    storage.create_document(db, doc_id=cfg.doc_id, source_pdf="fixture.pdf",
                            workdir=str(cfg.resolved_workdir()),
                            output_dir=str(cfg.resolved_output_dir()))

    with _quiet() as buf:
        outputs, warnings = ca.convert_document(db, cfg, cfg.doc_id, ["azw3"])

    assert outputs == []
    assert any("没有可转换的 EPUB" in w for w in warnings), warnings
    # ★ CCR-F3：warning 只进返回值，层不 emit warn 事件（pipeline 单点发）。
    #   此路径用了假 exe，层会发一条 info「Calibre ebook-convert：…」，但绝不发 warn。
    assert not any(e["event"] == "log" and e.get("level") == "warn"
                   for e in events_of(buf))


def test_convert_document_survives_epub_record_pointing_at_deleted_file(
        db, tmp_path, monkeypatch):
    """登记过但文件已被清理 → 同样按「没有可转换的 EPUB」降级，不抛 FileNotFoundError。"""
    use_calibre(monkeypatch)
    cfg = make_cfg(tmp_path)
    seed_epub_record(db, cfg).unlink()
    with _quiet():
        outputs, warnings = ca.convert_document(db, cfg, cfg.doc_id, ["azw3"])
    assert outputs == []
    assert any("没有可转换的 EPUB" in w for w in warnings), warnings


def test_convert_document_epub_only_requests_never_look_for_calibre(db, tmp_path, monkeypatch):
    """只要 epub（或列表为空）：不去发现 Calibre、不产文件、不产生 warning。"""
    def boom(_override=None):
        raise AssertionError("只要求 epub 时不该去找 Calibre")

    monkeypatch.setattr(ca, "find_ebook_convert", boom)
    cfg = make_cfg(tmp_path)
    seed_epub_record(db, cfg)
    for formats in (["epub"], [], None):
        with _quiet():
            assert ca.convert_document(db, cfg, cfg.doc_id, formats) == ([], [])


def test_convert_document_passes_config_override(db, tmp_path, monkeypatch):
    """``cfg.ebook_convert_cmd`` 必须作为 override 交给发现链（env 的优先级在链内裁决）。"""
    seen: list = []

    def fake_find(override=None):
        seen.append(override)
        return None

    monkeypatch.delenv(ca.ENV_EXE, raising=False)
    monkeypatch.setattr(ca, "find_ebook_convert", fake_find)
    cfg = make_cfg(tmp_path, ebook_convert_cmd="custom-ebook-convert")
    seed_epub_record(db, cfg)
    with _quiet():
        outputs, warnings = ca.convert_document(db, cfg, cfg.doc_id, ["azw3"])
    assert seen == ["custom-ebook-convert"], seen
    assert outputs == [] and warnings, (outputs, warnings)


def test_convert_document_rejects_unknown_format(db, tmp_path, monkeypatch):
    """未知格式只进 warnings，不会变成「要转换的目标」。"""
    use_calibre(monkeypatch)
    cfg = make_cfg(tmp_path)
    seed_epub_record(db, cfg)
    with _quiet():
        outputs, warnings = ca.convert_document(db, cfg, cfg.doc_id, ["exe", "epub"])
    assert outputs == []
    assert any("未知输出格式" in w for w in warnings), warnings


# ---------------------------------------------------------------------------
# 6. convert_from_epub 失败路径
# ---------------------------------------------------------------------------


def test_command_shape_matches_contract(tmp_path, monkeypatch):
    """命令必须是 [exe, epub, out] 列表 + capture_output/text/timeout（路径含空格天然安全）。"""
    epub = tmp_path / "我的 书.epub"
    epub.write_bytes(b"EPUB-ish")
    out = tmp_path / "out dir" / "我的 书.azw3"
    calls = patch_run(monkeypatch, stdout="100%")

    with _quiet():
        got = ca.convert_from_epub(epub, "azw3", out, FAKE_EXE, timeout=77)

    cmd, kwargs = calls[0]
    assert cmd == [FAKE_EXE, str(epub), str(out)], cmd
    assert kwargs.get("capture_output") is True and kwargs.get("text") is True
    assert kwargs.get("timeout") == 77, kwargs
    assert got == out and out.parent.is_dir(), "输出目录要先建出来"


def test_convert_failure_carries_stderr_tail_and_advice(tmp_path, monkeypatch):
    """失败消息：fmt + exe + 退出码 + stderr 末尾（截断到 2000）+ 可操作建议。"""
    epub = tmp_path / "b.epub"
    epub.write_bytes(b"EPUB-ish")
    long_stderr = ("head noise " * 900) + "x" * 2500 + TAIL_MARK
    calls = patch_run(monkeypatch, returncode=1, stderr=long_stderr)

    with pytest.raises(RuntimeError) as info:
        ca.convert_from_epub(epub, "azw3", tmp_path / "b.azw3", FAKE_EXE, timeout=77)

    msg = str(info.value)
    assert calls[0][0] == [FAKE_EXE, str(epub), str(tmp_path / "b.azw3")]
    assert "AZW3" in msg, msg
    assert FAKE_EXE in msg, msg
    assert f"退出码 1" in msg, msg
    assert TAIL_MARK in msg, "失败消息必须带 stderr 末尾"
    assert "x" * (ca.STDERR_TAIL + 1) not in msg, "stderr 要截断，别把整本日志灌进事件流"
    assert "x" * (ca.STDERR_TAIL - 30) in msg, "截断应保留末尾 ca.STDERR_TAIL 字符"
    assert "建议" in msg and ca.ENV_EXE in msg, "缺可操作建议"


def test_convert_timeout_becomes_runtime_error(tmp_path, monkeypatch):
    epub = tmp_path / "b.epub"
    epub.write_bytes(b"EPUB-ish")

    def raise_timeout(cmd, kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout") or 0)

    patch_run(monkeypatch, side_effect=raise_timeout)
    with pytest.raises(RuntimeError) as info:
        ca.convert_from_epub(epub, "azw3", tmp_path / "b.azw3", FAKE_EXE, timeout=1234)
    assert "超时" in str(info.value) and "1234" in str(info.value), info.value


def test_convert_zero_exit_with_missing_or_empty_output_is_failure(tmp_path, monkeypatch):
    """Calibre 退 0 但产物不存在 / 是空文件 → 仍算失败（否则会登记 0 字节产物）。"""
    epub = tmp_path / "b.epub"
    epub.write_bytes(b"EPUB-ish")

    def write_then_delete(cmd, kwargs):
        Path(cmd[-1]).write_bytes(b"junk")
        Path(cmd[-1]).unlink()
        return subprocess.CompletedProcess(list(cmd), 0, stdout="", stderr="")

    patch_run(monkeypatch, side_effect=write_then_delete)
    with pytest.raises(RuntimeError) as info:
        ca.convert_from_epub(epub, "azw3", tmp_path / "b.azw3", FAKE_EXE)
    assert "AZW3" in str(info.value), info.value

    def write_empty(cmd, kwargs):
        Path(cmd[-1]).write_bytes(b"")
        return subprocess.CompletedProcess(list(cmd), 0, stdout="", stderr="")

    patch_run(monkeypatch, side_effect=write_empty)
    with pytest.raises(RuntimeError) as info2:
        ca.convert_from_epub(epub, "mobi", tmp_path / "b.mobi", FAKE_EXE)
    assert "MOBI" in str(info2.value), info2.value


def test_convert_rejects_bad_format_and_missing_input(tmp_path):
    with pytest.raises(ValueError):
        ca.convert_from_epub(tmp_path / "ghost.epub", "epub", tmp_path / "o.epub", FAKE_EXE)
    with pytest.raises(ValueError):
        ca.convert_from_epub(tmp_path / "ghost.epub", "pdf", tmp_path / "o.pdf", FAKE_EXE)
    with pytest.raises(FileNotFoundError):
        ca.convert_from_epub(tmp_path / "ghost.epub", "azw3", tmp_path / "o.azw3", FAKE_EXE)


# ---------------------------------------------------------------------------
# 7. convert_from_epub 成功路径（假 subprocess，真写文件）
# ---------------------------------------------------------------------------


def test_convert_success_writes_file_and_emits_log(tmp_path, monkeypatch):
    payload = b"KF8 fake azw3 payload" * 11

    def write_real(cmd, kwargs):
        Path(cmd[-1]).write_bytes(payload)
        return subprocess.CompletedProcess(list(cmd), 0, stdout="100%", stderr="")

    epub = tmp_path / "雾中来信.epub"
    epub.write_bytes(b"EPUB-ish")
    out = tmp_path / "nested" / "雾中来信.azw3"
    calls = patch_run(monkeypatch, side_effect=write_real)

    with _quiet() as buf:
        got = ca.convert_from_epub(epub, "azw3", out, FAKE_EXE)

    assert got == out
    assert out.is_file() and out.stat().st_size == len(payload), "产物必须真的落盘"
    assert len(calls) == 1
    logs = [e["msg"] for e in events_of(buf) if e["event"] == "log"]
    assert any("AZW3" in m and "雾中来信.azw3" in m for m in logs), logs


def test_convert_uses_no_window_flag_only_on_windows(tmp_path, monkeypatch):
    """Windows 才加 CREATE_NO_WINDOW；Linux/macOS 不得传 creationflags。"""
    epub = tmp_path / "b.epub"
    epub.write_bytes(b"EPUB-ish")
    calls = patch_run(monkeypatch)
    with _quiet():
        ca.convert_from_epub(epub, "azw3", tmp_path / "b.azw3", FAKE_EXE)
    assert "creationflags" not in calls[0][1], calls[0][1]

    monkeypatch.setattr(sys, "platform", "win32", raising=False)
    calls2 = patch_run(monkeypatch)
    with _quiet():
        ca.convert_from_epub(epub, "azw3", tmp_path / "b2.azw3", FAKE_EXE)
    flag = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if flag:
        assert calls2[0][1].get("creationflags") == flag, calls2[0][1]


# ---------------------------------------------------------------------------
# 8. txt 不走 Calibre
# ---------------------------------------------------------------------------


def test_txt_does_not_shell_out(tmp_path, monkeypatch):
    """``fmt="txt"`` 必须纯 stdlib 写出，exe 为空也不报错（pipeline 的 txt 另有其人）。"""
    never_run(monkeypatch)
    epub = ca._selftest_epub(tmp_path / "s.epub")
    with _quiet() as buf:
        out = ca.convert_from_epub(epub, "txt", tmp_path / "s.txt", "")

    text = out.read_text(encoding="utf-8")
    assert "风从河面刮过来" in text, text
    assert "第一章 起风" in text, "章节标题也在"
    assert "<p" not in text and "SHOULD_NOT_APPEAR" not in text, "标签/script 未剥离"
    assert any(e["event"] == "log" for e in events_of(buf))


def test_txt_from_unreadable_epub_is_a_runtime_error(tmp_path, monkeypatch):
    never_run(monkeypatch)
    bad = tmp_path / "not-a-zip.epub"
    bad.write_bytes(b"definitely not a zip")
    with pytest.raises(RuntimeError):
        ca.convert_from_epub(bad, "txt", tmp_path / "out.txt", "")


# ---------------------------------------------------------------------------
# 11. convert_document：只产文件 + 返回行，记录交给 pipeline
# ---------------------------------------------------------------------------


def test_convert_document_returns_rows_without_recording(db, tmp_path, monkeypatch):
    """★ 核心口径：返回四键齐全的行（sha256 必填），且**不写 outputs 表**。"""
    payload = b"FAKE-KF8-" + b"azw3 bytes" * 100

    def fake_convert(epub_path, fmt, out_path, exe, *, timeout=ca.DEFAULT_TIMEOUT):
        assert fmt == "azw3"
        assert str(epub_path).endswith(".epub"), epub_path
        assert exe == FAKE_EXE, exe
        out = Path(str(out_path))
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(payload)
        return out

    use_calibre(monkeypatch)
    monkeypatch.setattr(ca, "convert_from_epub", fake_convert)
    cfg = make_cfg(tmp_path)
    seed_epub_record(db, cfg)

    with _quiet() as buf:
        outputs, warnings = ca.convert_document(db, cfg, cfg.doc_id, ["azw3"])

    assert warnings == [], warnings
    assert len(outputs) == 1, outputs
    row = outputs[0]
    assert set(row) == {"format", "path", "size", "sha256"}, row
    assert row["format"] == "azw3"
    assert Path(row["path"]).is_file()
    assert row["size"] == len(payload)
    assert row["sha256"] == hashlib.sha256(payload).hexdigest(), "sha256 必须是真值且非空"
    # ★ 记录是 pipeline 的职责：调用后 outputs 表仍只有那条 epub
    assert [r["fmt"] for r in storage.list_outputs(db, cfg.doc_id)] == ["epub"]
    progresses = [e for e in events_of(buf) if e["event"] == "progress"]
    assert progresses and all(p["stage"] == "convert" for p in progresses), progresses


def test_convert_document_writes_next_to_the_epub(db, tmp_path, monkeypatch):
    """产物落在 EPUB 同目录同主干名 → ``jobs/<id>/out/书.epub`` 旁就是 ``书.azw3``。"""
    def fake_convert(epub_path, fmt, out_path, exe, *, timeout=ca.DEFAULT_TIMEOUT):
        out = Path(str(out_path))
        out.write_bytes(b"x")
        assert out.parent == Path(str(epub_path)).parent
        assert out.name == "雾中来信." + fmt
        return out

    use_calibre(monkeypatch)
    monkeypatch.setattr(ca, "convert_from_epub", fake_convert)
    cfg = make_cfg(tmp_path)
    seed_epub_record(db, cfg)
    with _quiet():
        outputs, warnings = ca.convert_document(db, cfg, cfg.doc_id, ["azw3", "mobi"])
    assert warnings == [] and len(outputs) == 2, outputs
    assert {r["format"] for r in outputs} == {"azw3", "mobi"}


def test_convert_document_one_format_failing_does_not_sink_others(db, tmp_path, monkeypatch):
    """azw3 成功、mobi 失败 → 一行产物 + 一条 warning，且不抛异常（要求 #11 同源）。"""
    def flaky(epub_path, fmt, out_path, exe, *, timeout=ca.DEFAULT_TIMEOUT):
        if fmt == "mobi":
            raise RuntimeError("Calibre 转换失败（MOBI）：退出码 1")
        out = Path(str(out_path))
        out.write_bytes(b"azw3 bytes")
        return out

    use_calibre(monkeypatch)
    monkeypatch.setattr(ca, "convert_from_epub", flaky)
    cfg = make_cfg(tmp_path)
    seed_epub_record(db, cfg)

    with _quiet():
        outputs, warnings = ca.convert_document(db, cfg, cfg.doc_id, ["azw3", "mobi"])

    assert [r["format"] for r in outputs] == ["azw3"], outputs
    assert all({"format", "path", "size", "sha256"} <= set(r) for r in outputs)
    assert any("MOBI" in w for w in warnings), warnings
    assert [r["fmt"] for r in storage.list_outputs(db, cfg.doc_id)] == ["epub"]


def test_convert_document_dedupes_and_keeps_order(db, tmp_path, monkeypatch):
    """格式去重、保持请求顺序（pipeline 传的子集顺序即 cfg.formats 顺序）。"""
    order: list[str] = []

    def fake_convert(epub_path, fmt, out_path, exe, *, timeout=ca.DEFAULT_TIMEOUT):
        order.append(fmt)
        out = Path(str(out_path))
        out.write_bytes(fmt.encode("utf-8"))
        return out

    use_calibre(monkeypatch)
    monkeypatch.setattr(ca, "convert_from_epub", fake_convert)
    cfg = make_cfg(tmp_path)
    seed_epub_record(db, cfg)
    with _quiet():
        outputs, _ = ca.convert_document(db, cfg, cfg.doc_id, ["mobi", "azw3", "mobi", "epub"])
    assert order == ["mobi", "azw3"], order
    assert [r["format"] for r in outputs] == ["mobi", "azw3"]


def test_convert_document_uses_latest_recorded_epub(db, tmp_path, monkeypatch):
    """多条 epub 记录（重跑过 epub 阶段）时用最新那条，不用已失效的旧路径。"""
    seen: list[str] = []

    def fake_convert(epub_path, fmt, out_path, exe, *, timeout=ca.DEFAULT_TIMEOUT):
        seen.append(str(epub_path))
        out = Path(str(out_path))
        out.write_bytes(b"y")
        return out

    use_calibre(monkeypatch)
    monkeypatch.setattr(ca, "convert_from_epub", fake_convert)
    cfg = make_cfg(tmp_path)
    old = seed_epub_record(db, cfg)
    newer = cfg.resolved_output_dir() / "雾中来信-v2.epub"
    newer.write_bytes(b"NEWER EPUB BYTES")
    storage.record_output(db, document_id=cfg.doc_id, fmt="epub", path=newer,
                          size_bytes=newer.stat().st_size, sha256="1" * 64)
    with _quiet():
        outputs, warnings = ca.convert_document(db, cfg, cfg.doc_id, ["azw3"])
    assert warnings == [] and len(outputs) == 1, outputs
    assert seen == [str(newer)], f"应取最新登记的那条 EPUB，不是 {old}"
    assert [r["fmt"] for r in storage.list_outputs(db, cfg.doc_id)].count("epub") == 2


# ---------------------------------------------------------------------------
# calibre_version
# ---------------------------------------------------------------------------


def test_calibre_version_parses_first_line_and_never_raises(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(
        list(cmd), 0, stdout="ebook-convert (calibre 7.6.0)\nCreated by: Kovid Goyal\n",
        stderr=""))
    assert ca.calibre_version(FAKE_EXE) == "7.6.0"

    monkeypatch.setattr(subprocess, "run",
                        lambda cmd, **kw: subprocess.CompletedProcess(list(cmd), 1, "", "nope"))
    assert ca.calibre_version(FAKE_EXE) is None, "非 0 退出码 → None（不抛）"

    def explode(cmd, **kw):
        raise OSError("executable missing")

    monkeypatch.setattr(subprocess, "run", explode)
    assert ca.calibre_version(FAKE_EXE) is None, "可执行文件不存在 → None（不抛）"

    def timeout(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 1)

    monkeypatch.setattr(subprocess, "run", timeout)
    assert ca.calibre_version(FAKE_EXE) is None
    assert ca.calibre_version("") is None


# ---------------------------------------------------------------------------
# 9./10. 真机实测（需要 Calibre；没装自动 skip）
# ---------------------------------------------------------------------------


@pytest.fixture
def calibre_exe():
    exe = shutil.which("ebook-convert") or shutil.which("ebook-convert.exe")
    if not exe:
        pytest.skip("本机没有 Calibre ebook-convert，跳过真机实测")
    return exe


def _seed_chinese_book(tmp_path: Path, doc_id: str = "calibre-real"):
    """真的往库里写两页中文正文，交给 ``ebook_builder.build_epub`` 成书。"""
    cfg = make_cfg(tmp_path, doc_id=doc_id)
    conn = storage.connect(cfg.db_path())
    storage.init_db(conn)
    storage.create_document(conn, doc_id=cfg.doc_id, source_pdf="fixture.pdf",
                            workdir=str(cfg.resolved_workdir()),
                            output_dir=str(cfg.resolved_output_dir()),
                            title="雾中来信", author="测试作者", language="zh")
    seq = ["第一章 起风",
           "风从河面刮过来，带着湿气，把码头上的缆绳都浸软了。",
           "旧信躺在桌上，边角已经磨圆了，谁也没有再拆开的意思。",
           "第二章 落雨",
           "雨点敲在窗上，像有人在试探，又不敢真的推门进来。",
           "远处的灯塔把水面切成两半，一半亮，一半更暗。"]
    blocks = []
    for index, text in enumerate(seq):
        page = 1 if index >= 3 else 0
        idx = index - 3 if index >= 3 else index
        blocks.append(models.TextBlock(
            page_number=page,
            block_id=models.TextBlock.make_block_id(page, idx),
            original_text=text,
            confidence=1.0,
            block_kind="body",
            order_index=idx))
    storage.insert_blocks(conn, blocks, cfg.doc_id)
    for page in (0, 1):
        storage.upsert_page_state(conn, cfg.doc_id, page, page_kind="text")
    return conn, cfg


@pytest.mark.calibre
def test_real_calibre_azw3_roundtrip(tmp_path, calibre_exe):
    """真机：中文 EPUB（ebook_builder 现造）→ AZW3；非空、大小合理、可被反读。"""
    conn, cfg = _seed_chinese_book(tmp_path)
    try:
        epub = ebook_builder.build_epub(conn, cfg, cfg.doc_id,
                                        cfg.resolved_output_dir() / "雾中来信.epub")
        assert epub.is_file() and zipfile.is_zipfile(str(epub))

        started = time.time()
        with _quiet():
            azw3 = ca.convert_from_epub(epub, "azw3", epub.parent / "雾中来信.azw3",
                                        calibre_exe, timeout=600)
        elapsed = time.time() - started

        assert azw3.is_file(), azw3
        size = azw3.stat().st_size
        assert size > 0, "AZW3 不能是空文件"
        assert size > epub.stat().st_size * 0.3, (size, epub.stat().st_size)
        # 实测形态：AZW3 是 KF8/PalmDB（MOBI）容器，**不是 zip**；
        # 头 32 字节是记录名（Calibre 会把中文标题转写），紧接着的 8 字节是类型标识。
        head = azw3.read_bytes()[:128]
        assert not zipfile.is_zipfile(str(azw3)), "azw3 竟然成了 zip，容器假设需修正"
        assert b"MOBI" in head, head

        # DESIGN §8.2 阶段 4 验收门：同版本 Calibre 能把产物反读回去
        back = azw3.parent / "again.epub"
        proc = subprocess.run([calibre_exe, str(azw3), str(back)],
                              capture_output=True, text=True, timeout=600)
        assert proc.returncode == 0, proc.stderr[-1500:]
        assert back.is_file() and zipfile.is_zipfile(str(back))
        print(f"\n[calibre 实测] epub={epub.stat().st_size}B azw3={size}B "
              f"耗时={elapsed:.1f}s is_zipfile=False", file=sys.stderr)
    finally:
        conn.close()


@pytest.mark.calibre
def test_pipeline_end_to_end_delivers_epub_and_azw3(tmp_path, sample_text_pdf, calibre_exe):
    """端到端（阶段 4 验收门）：``pipeline.run`` 一次出 EPUB + AZW3，EPUB 仍在。

    ★ 只有这一条才真正验证「记录由 pipeline 完成」：``convert_document`` 不写
    outputs 表，是 ``_st_convert`` 拿我们的 row 调 ``storage.record_output``。
    """
    cfg = DocConfig(pdf=str(sample_text_pdf), doc_root=str(tmp_path / "library"),
                    doc_id="calibre-e2e", formats=["epub", "azw3"], ocr="off")
    started = time.time()
    code, events = run_capture(cfg)
    assert code == 0, [e for e in events if e["event"] == "log"][-8:]

    stages = {e["stage"]: e["state"] for e in events if e["event"] == "stage"}
    assert stages.get("convert") == "done", stages

    conn = storage.open_db(cfg.db_path())
    try:
        rows = storage.list_outputs(conn, cfg.doc_id)
        fmts = {r["fmt"] for r in rows}
        assert "epub" in fmts and "azw3" in fmts, fmts
        azw3_rows = [r for r in rows if r["fmt"] == "azw3"]
        for row in azw3_rows:
            path = Path(str(row["path"]))
            assert path.is_file() and path.stat().st_size > 0, row
            # pipeline 用 INSERT OR REPLACE 记录：我们没给 sha256 就会被写成 NULL
            assert row["sha256"] and len(str(row["sha256"])) == 64, row
            assert row["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest(), row
            assert row["size_bytes"] == path.stat().st_size, row
            assert not zipfile.is_zipfile(str(path)), row
        for row in rows:
            if row["fmt"] == "epub":
                assert Path(str(row["path"])).is_file(), "要求：转换后 EPUB 必须仍在"
    finally:
        conn.close()

    result = [e for e in events if e["event"] == "result"]
    assert result, events
    assert {o["format"] for o in result[-1]["outputs"]} == {"epub", "azw3"}, result[-1]
    assert not [e for e in events if e["event"] == "fatal"], events
    warns = [e["msg"] for e in events if e["event"] == "log" and e.get("level") == "warn"]
    assert not any("未检测到 Calibre" in w for w in warns), warns
    azw3_out = [o for o in result[-1]["outputs"] if o["format"] == "azw3"][0]
    print(f"\n[calibre 端到端] code={code} azw3={azw3_out['path']} "
          f"size={azw3_out['size']}B 总耗时={time.time() - started:.1f}s", file=sys.stderr)
