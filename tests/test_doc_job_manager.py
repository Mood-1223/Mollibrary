"""``document_processing/job_manager.py`` 的回归测试。

★ 纪律：**不跑真 OCR、不跑真 PDF 转换、不起真 ``make_ebook.py``**。
每个用例都让 ``DocumentJobManager`` 去跑一个假的子进程脚本
（``tmp_path/fake_worker.py``，按 DESIGN §5.3 的协议吐 JSON 行），
通过实例级的测试注入口 ``worker_script`` / ``config_dir`` 完成，
默认生产语义不受影响（两者默认都是 ``None`` → ``make_ebook.py`` + ``webui/runs``）。

没有装 ``pytest-asyncio``，所以全部用 ``asyncio.run()`` 包同步测试函数。
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import inspect
import io
import json
import os
import time
import tokenize
from pathlib import Path

import pytest

from document_processing import models, storage
from document_processing.config import DocConfig
from document_processing.job_manager import (
    BUSY_STATES,
    DOC_STATES_USED,
    DocumentJobManager,
    normalize_outputs,
    pid_alive,
)

ROOT = Path(__file__).resolve().parent.parent

#: 协议事件样例（DESIGN §5.3）
STAGE_ANALYZE_START = {"event": "stage", "stage": "analyze", "state": "start", "total": 1}
STAGE_ANALYZE_DONE = {"event": "stage", "stage": "analyze", "state": "done", "total": 1}
STAGE_OCR_START = {"event": "stage", "stage": "ocr", "state": "start", "total": 42}
PROGRESS_7 = {"event": "progress", "stage": "ocr", "done": 7, "total": 42,
              "rate": 1.3, "msg": "第 8 页"}
PROGRESS_21 = {"event": "progress", "stage": "ocr", "done": 21, "total": 42,
               "rate": 1.3, "msg": "第 22 页"}
STAGE_OCR_DONE = {"event": "stage", "stage": "ocr", "state": "done", "total": 42}
RESULT_EPUB = {"event": "result",
               "outputs": [{"format": "epub", "path": "/abs/x.epub", "size": 1048576}]}
TQDM_NOISE = "45%|████▌     | 18/40 [00:03<00:04,  5.17it/s]"

#: 共享契约第一节的 status() 键集（★ 逐字核对，多一个少一个都算偏差）
CONTRACT_STATUS_KEYS = {
    "state", "doc_id", "title", "pid", "stage", "stage_index", "stage_total",
    "done", "total", "pct", "rate", "eta", "msg", "started_at", "finished_at",
    "exit_code", "stop_requested", "resume_used", "outputs", "pages_flagged",
    "warnings", "speed",
}

FAKE_WORKER = '''
"""假子进程：按 DESIGN §5.3 吐事件行，然后按计划退出。"""
import json, os, signal, sys, time

def _on_sigint(signum, frame):
    print(json.dumps({"event": "log", "level": "warn",
                      "msg": "收到中断信号，已保存进度，可用 --resume 继续"},
                     ensure_ascii=False), flush=True)
    sys.exit(130)

signal.signal(signal.SIGINT, _on_sigint)
plan = json.loads(os.environ.get("FAKE_PLAN", "[]"))
for item in plan:
    if isinstance(item, dict) and item.get("sleep"):
        time.sleep(float(item["sleep"]))
        continue
    line = item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)
    print(line, flush=True)
    time.sleep(0.01)
if os.environ.get("FAKE_HOLD") == "1":
    while True:                      # 挂着等 SIGINT
        time.sleep(0.2)
sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
'''


# ---------------------------------------------------------------------------
# 夹具 / 辅助
# ---------------------------------------------------------------------------


@pytest.fixture
def fake_worker(tmp_path):
    path = tmp_path / "fake_worker.py"
    path.write_text(FAKE_WORKER, encoding="utf-8")
    return path


@pytest.fixture
def mgr(tmp_path, monkeypatch, fake_worker):
    """一个隔离的 DocumentJobManager：doc_root/临时 config 目录都在 tmp_path 里。"""
    monkeypatch.setenv("MOL_DOC_DIR", str(tmp_path / "doc_library"))
    m = DocumentJobManager(worker_script=fake_worker, config_dir=tmp_path / "runs")
    yield m
    if m.proc is not None and m.proc.poll() is None:
        m.proc.kill()


@pytest.fixture
def sample_pdf():
    p = ROOT / "tests" / "fixtures" / "sample_text.pdf"
    if not p.is_file():
        pytest.skip(f"测试夹具缺失: {p}")
    return str(p)


def ensure_doc_row(tmp_path, doc_id: str) -> None:
    """假子进程不会写库，所以「状态是否落进 documents 表」的断言要先有一行。"""
    with contextlib.closing(storage.open_db(tmp_path / "doc_library" / "documents.db")) as conn:
        if storage.get_document(conn, doc_id) is None:
            storage.create_document(conn, doc_id=doc_id, source_pdf="/nonexistent/x.pdf",
                                    workdir=str(tmp_path / "work"),
                                    output_dir=str(tmp_path / "out"))


def make_cfg(tmp_path, doc_id: str = "jobtest", sample_pdf: str = "") -> DocConfig:
    cfg = DocConfig()
    cfg.doc_id = doc_id
    cfg.doc_root = str(tmp_path / "doc_library")
    cfg.pdf = sample_pdf or str(ROOT / "tests" / "fixtures" / "sample_text.pdf")
    cfg.formats = ["epub"]
    cfg.ocr = "off"
    ensure_doc_row(tmp_path, doc_id)
    return cfg


def plan_env(monkeypatch, plan, *, exit_code: int = 0, hold: bool = False) -> None:
    """把「剧本」交给假子进程（它继承本进程 env，故 monkeypatch.setenv 直达）。"""
    monkeypatch.setenv("FAKE_PLAN", json.dumps(plan, ensure_ascii=False))
    monkeypatch.setenv("FAKE_EXIT", str(int(exit_code)))
    monkeypatch.setenv("FAKE_HOLD", "1" if hold else "0")


async def _drain(q, sink: list, seconds: float = 0.05) -> None:
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            sink.append(q.get_nowait())
        except asyncio.QueueEmpty:
            await asyncio.sleep(0.005)


async def _finish(mgr, sink: list, timeout: float = 30.0) -> None:
    """等读管道任务跑完（= 子进程退出并完成终态判定），顺带把 SSE 事件收干净。"""
    assert mgr._reader_task is not None
    done, _pending = await asyncio.wait({mgr._reader_task}, timeout=timeout)
    assert done, "子进程读取任务超时未结束"
    await _drain_pending(mgr, sink)


async def _drain_pending(mgr, sink: list) -> None:
    for q in list(mgr.subscribers):
        while True:
            try:
                sink.append(q.get_nowait())
            except asyncio.QueueEmpty:
                break


def run_task(mgr, sink: list):
    q = mgr.subscribe()
    return q


async def _collect(mgr, sink: list, seconds: float = 0.2) -> None:
    """跑一小段「收集 SSE」的循环（keepalive 之外的真实事件都进 sink）。"""
    deadline = time.time() + seconds
    while time.time() < deadline:
        await _drain_pending(mgr, sink)
        await asyncio.sleep(0.01)


def db_doc_state(tmp_path, doc_id: str) -> str:

    db = tmp_path / "doc_library" / "documents.db"
    if not db.is_file():
        raise AssertionError(f"数据库未生成：{db}")
    with contextlib.closing(storage.open_db(db)) as conn:
        row = storage.get_document(conn, doc_id)
    assert row is not None, "documents 行不存在"
    return str(row.get("state"))


def db_doc_error(tmp_path, doc_id: str):

    with contextlib.closing(storage.open_db(tmp_path / "doc_library" / "documents.db")) as conn:
        row = storage.get_document(conn, doc_id)
    return row.get("error")


# ---------------------------------------------------------------------------
# 1. start → 状态流转、pct 单调不减、SSE 收到事件
# ---------------------------------------------------------------------------


def test_start_state_flow_pct_monotonic_and_sse_events(mgr, tmp_path, monkeypatch, sample_pdf):
    plan_env(monkeypatch, [
        STAGE_ANALYZE_START, STAGE_ANALYZE_DONE,
        STAGE_OCR_START, PROGRESS_7, TQDM_NOISE, PROGRESS_21, STAGE_OCR_DONE,
        {"event": "log", "level": "info", "msg": "识别完成"},
        RESULT_EPUB,
    ])
    sink: list = []

    async def main():
        cfg = make_cfg(tmp_path, sample_pdf=sample_pdf)
        q = mgr.subscribe()
        sink_ref = q
        snap = await mgr.start(cfg, resume=False, title="测试书")
        assert snap["state"] in ("running",)
        await _finish(mgr, sink)
        return sink_ref

    q = asyncio.run(main())
    _drain_pending_sync(q, sink)

    st = mgr.status()
    assert st["state"] == "completed"
    assert st["doc_id"] == "jobtest" and st["title"] == "测试书"
    assert st["pid"] is None and st["exit_code"] == 0
    assert st["stage_total"] == len(models.STAGES)
    assert st["outputs"] == [{"format": "epub", "path": "/abs/x.epub", "size": 1048576}]
    assert st["stage"] == "ocr" and st["stage_index"] == models.STAGES.index("ocr") + 1
    assert st["done"] == 42 and st["total"] == 42
    assert st["finished_at"] and st["started_at"]

    # pct 单调不减（含最终 100）
    pcts = [e["pct"] for e in sink if e["type"] == "progress"]
    assert pcts and all(b >= a for a, b in zip(pcts, pcts[1:])), f"pct 非单调: {pcts}"
    assert pcts[-1] >= 40.0
    assert st["pct"] == 100.0

    # SSE 事件类型齐全（log/progress/result/status），且 log 的键名是 text
    types = {e["type"] for e in sink}
    assert {"log", "progress", "result", "status"} <= types
    logs = [e for e in sink if e["type"] == "log"]
    assert all("text" in e and "line" not in e for e in logs)
    assert all(e["type"] == e.get("type") and "ts" in e for e in sink)
    prog = [e for e in sink if e["type"] == "progress"][-1]
    assert {"stage", "done", "total", "pct", "rate", "eta", "msg"} <= set(prog)
    assert mgr.is_active() is False


def _drain_pending_sync(q, sink: list) -> None:
    while True:
        try:
            sink.append(q.get_nowait())
        except asyncio.QueueEmpty:
            break


# ---------------------------------------------------------------------------
# 2. 非 JSON 行（tqdm 样式）只进日志，绝不产生进度
# ---------------------------------------------------------------------------


def test_tqdm_like_line_never_becomes_progress(mgr, tmp_path, monkeypatch, sample_pdf):
    plan_env(monkeypatch, [
        STAGE_OCR_START,
        {"event": "progress", "stage": "ocr", "done": 5, "total": 40, "msg": "5"},
        TQDM_NOISE,
        "Traceback (most recent call last): fake noise 33%|▏| 7/9 [00:00<00:00, 9.9it/s]",
        {"event": "progress", "stage": "ocr", "done": 6, "total": 40, "msg": "6"},
        {"event": "stage", "stage": "ocr", "state": "done", "total": 40},
    ])
    sink: list = []

    async def main():
        mgr.subscribe()
        await mgr.start(make_cfg(tmp_path, sample_pdf=sample_pdf))
        await _finish(mgr, sink)

    asyncio.run(main())

    assert (mgr.done, mgr.total) == (40, 40)
    # 18/40 与 7/9 都来自 tqdm 噪声：progress 事件里的 done 只能是 5 → 6 →（stage done 的 40）
    dones = [e["done"] for e in sink if e["type"] == "progress"]
    assert 18 not in dones and 7 not in dones, f"tqdm 噪声被当成进度: {dones}"
    # stage start 会先发一条 done=0 的 progress（把新 stage/total 立刻推给前端，
    # pct 由 _pct_max 保证单调不减，DESIGN §5.3/5.4）——它不是页级进度，过滤后断言。
    page_dones = [d for d in dones if d != 0]
    assert page_dones[:2] == [5, 6], f"真实页级进度应为 5 → 6: {page_dones}"
    assert page_dones[-1] == 40, f"stage done 应把进度推到 total: {page_dones}"
    # 噪声行原样进日志
    noise_lines = [ln for ln in mgr.logs if "it/s" in ln]
    assert len(noise_lines) == 2, mgr.logs
    assert any("Traceback" in ln for ln in mgr.logs)
    # 级别猜测：含 error/traceback → error；含 warn → warn；否则 info
    err_logs = [e for e in sink if e["type"] == "log" and "Traceback" in e["text"]]
    assert err_logs and err_logs[0]["level"] == "error"
    warn_logs = [e for e in sink if e["type"] == "log" and e["level"] == "warn"]
    assert all("warn" in e["text"].lower() for e in warn_logs)


def _code_only_source(path: Path) -> str:
    """剥掉**注释与 docstring**，只留代码（含字符串字面量），供裸子串扫描。

    设计意图允许写在注释/docstring 里（例如「本文件绝不调用 TaskManager._ingest」），
    所以裸子串扫描必须只看代码——否则解释性注释会误伤保护本身。
    """
    src = path.read_text(encoding="utf-8")
    lines = src.splitlines()
    # 1) tokenize 去注释：COMMENT token 的起点不会落在字符串字面量内部，行号不变。
    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        if tok.type == tokenize.COMMENT:
            row, col = tok.start
            lines[row - 1] = lines[row - 1][:col]
    # 2) ast 去 docstring：Module/Class/Function 首条 `Expr(Constant(str))` 语句整行丢弃。
    drop: set[int] = set()
    for node in ast.walk(ast.parse("\n".join(lines))):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) \
                and node.body:
            first = node.body[0]
            if (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
                    and isinstance(first.value.value, str)):
                drop.update(range(first.lineno, (first.end_lineno or first.lineno) + 1))
    return "\n".join(ln for i, ln in enumerate(lines, start=1) if i not in drop)


def test_job_manager_does_not_reuse_translation_parser():
    """★ 独立解析器证明：job_manager 的**代码**（不含注释/docstring，见 _code_only_source）
    不许出现 TQDM_RE / strip_markup / TaskManager / `_ingest(` / RICH_TAG——即绝不复用
    翻译侧解析器；核心保证不变：job_manager 用的是独立解析器。"""
    src = _code_only_source(Path(inspect.getfile(DocumentJobManager)))
    for forbidden in ("TQDM_RE", "strip_markup", "TaskManager", "_ingest("):
        assert forbidden not in src, f"job_manager 不得复用翻译侧解析器：{forbidden}"
    assert "RICH_TAG" not in src
    # 反向保底：独立解析器的真实入口必须存在（防止有人把 _ingest_line 整个删掉来「过」本测试）
    assert "_ingest_line" in src and "_ingest_event" in src


# ---------------------------------------------------------------------------
# 3. stop → stopping → stopped，子进程真的退出
# ---------------------------------------------------------------------------


def test_stop_goes_through_stopping_to_stopped(mgr, tmp_path, monkeypatch, sample_pdf):
    plan_env(monkeypatch, [STAGE_OCR_START, PROGRESS_7], hold=True)

    async def main():
        await mgr.start(make_cfg(tmp_path, sample_pdf=sample_pdf))
        observed = []
        q = mgr.subscribe()
        original_proc = mgr.proc
        assert original_proc is not None and original_proc.poll() is None
        # ★ 等子进程吐出第一条协议行（假 worker 先装 SIGINT handler、后才打印
        #   STAGE_OCR_START；mgr.stage=='ocr' 即证明 handler 已就位）。
        #   否则 SIGINT 可能打在解释器启动期 → Python 默认处理 → 退 1 而不是 130
        #   （实测竞态：start() 后立刻 stop() 必现 rc=1）。
        deadline = time.time() + 10
        while mgr.stage != "ocr" and time.time() < deadline:
            await asyncio.sleep(0.02)
        assert mgr.stage == "ocr", "假 worker 未进入协议阶段（SIGINT handler 尚未装上）"
        snap = await mgr.stop()
        observed.append(snap["state"])
        while mgr._reader_task and not mgr._reader_task.done():
            await asyncio.sleep(0.02)
        await _drain_pending(mgr, observed_events)
        return original_proc, observed

    observed_events: list = []
    original_proc, observed = asyncio.run(main())

    assert original_proc.poll() is not None, "子进程没有真的退出"
    assert mgr.state == "stopped"
    assert mgr.stop_requested is True
    assert mgr.pid is None
    assert mgr.exit_code == 130            # SIGINT → sys.exit(130)
    assert any("中断" in (e.get("text") or "") or e["type"] == "log"
               for e in observed_events)
    assert db_doc_state(tmp_path, "jobtest") == "stopped"
    assert "恢复" in (db_doc_error(tmp_path, "jobtest") or "")
    assert mgr.status()["state"] == "stopped"


# ---------------------------------------------------------------------------
# 4. 非 0 退出 → failed 且 error 有内容
# ---------------------------------------------------------------------------


def test_nonzero_exit_is_failed_with_error(mgr, tmp_path, monkeypatch, sample_pdf):
    plan_env(monkeypatch, [STAGE_OCR_START,
                           {"event": "log", "level": "error", "msg": "ERROR: rapidocr 崩溃"}],
             exit_code=1)

    async def main():
        await mgr.start(make_cfg(tmp_path, sample_pdf=sample_pdf))
        await _finish(mgr, [])

    asyncio.run(main())
    assert mgr.state == "failed"
    assert mgr.exit_code == 1
    assert mgr.error and "rapidocr" in mgr.error
    assert db_doc_state(tmp_path, "jobtest") == "failed"
    assert (db_doc_error(tmp_path, "jobtest") or "").strip()


def test_exit_2_is_completed_with_warnings(mgr, tmp_path, monkeypatch, sample_pdf):
    """★ CCR-F2：exit 2 = 合法的部分成功（缺 Calibre 只出了 EPUB）。"""
    plan_env(monkeypatch, [STAGE_OCR_START, STAGE_OCR_DONE, RESULT_EPUB,
                           {"event": "log", "level": "warn",
                            "msg": "未检测到 Calibre，azw3 未产出"}],
             exit_code=2)

    async def main():
        await mgr.start(make_cfg(tmp_path, sample_pdf=sample_pdf))
        await _finish(mgr, [])

    asyncio.run(main())
    assert mgr.state == "completed_with_warnings"
    assert mgr.exit_code == 2
    assert mgr.warnings and "Calibre" in mgr.warnings[0]
    assert "completed_with_warnings" in DOC_STATES_USED
    assert db_doc_state(tmp_path, "jobtest") == "completed_with_warnings"
    assert mgr.status()["pct"] < 100.0      # 部分成功不冒充 100%


# ---------------------------------------------------------------------------
# 5. fatal / await_review 事件
# ---------------------------------------------------------------------------


def test_fatal_event_marks_failed_even_with_zero_exit(mgr, tmp_path, monkeypatch, sample_pdf):
    plan_env(monkeypatch, [STAGE_OCR_START,
                           {"event": "fatal", "msg": "PDF 已加密，本工具不解密", "stage": "analyze"}])

    async def main():
        await mgr.start(make_cfg(tmp_path, sample_pdf=sample_pdf))
        await _finish(mgr, [])

    asyncio.run(main())
    assert mgr.state == "failed"
    assert "加密" in mgr.error
    assert db_doc_state(tmp_path, "jobtest") == "failed"


def test_await_review_event_pauses_at_review_gate(mgr, tmp_path, monkeypatch, sample_pdf):
    plan_env(monkeypatch, [STAGE_OCR_START, STAGE_OCR_DONE,
                           {"event": "await_review", "msg": "OCR 完成，等待人工校正",
                            "pages_flagged": 12},
                           RESULT_EPUB])

    sink: list = []

    async def main():
        mgr.subscribe()
        snap = await mgr.start(make_cfg(tmp_path, sample_pdf=sample_pdf))
        await asyncio.sleep(0.1)
        mid_state = mgr.state
        await _finish(mgr, sink)
        return snap, mid_state

    _snap, mid_state = asyncio.run(main())
    assert mid_state == "awaiting_review"
    assert mgr.state == "awaiting_review", "exit 0 不得把 review 停闸冒充成 completed"
    assert mgr.pages_flagged == 12
    assert db_doc_state(tmp_path, "jobtest") == "awaiting_review"


# ---------------------------------------------------------------------------
# 6. recover() 清扫孤儿任务（不 reattach）
# ---------------------------------------------------------------------------


def test_recover_marks_dead_pid_docs_stopped(mgr, tmp_path):

    db = tmp_path / "doc_library" / "documents.db"
    with contextlib.closing(storage.open_db(db)) as conn:
        storage.create_document(conn, doc_id="a" * 32, source_pdf="/nonexistent/x.pdf",
                               workdir=str(tmp_path / "w1"), output_dir=str(tmp_path / "o1"))
        storage.set_document_state(conn, "a" * 32, "running")
        storage.create_job(conn, document_id="a" * 32, kind="process",
                           config_json="{}", pid=999999)      # 不存在的 pid
        storage.create_document(conn, doc_id="b" * 32, source_pdf="/nonexistent/y.pdf",
                               workdir=str(tmp_path / "w2"), output_dir=str(tmp_path / "o2"))
        storage.set_document_state(conn, "b" * 32, "building")   # 连 job 行都没有
        storage.create_document(conn, doc_id="c" * 32, source_pdf="/nonexistent/z.pdf",
                               workdir=str(tmp_path / "w3"), output_dir=str(tmp_path / "o3"))
        storage.set_document_state(conn, "c" * 32, "completed")

    info = mgr.recover()

    assert info["scanned"] == 2
    with contextlib.closing(storage.open_db(db)) as conn:
        a = storage.get_document(conn, "a" * 32)
        b = storage.get_document(conn, "b" * 32)
        c = storage.get_document(conn, "c" * 32)
    assert a["state"] == "stopped" and "恢复" in (a["error"] or "")
    assert b["state"] == "stopped" and "服务重启" in (b["error"] or "")
    assert c["state"] == "completed"          # ★ 只碰 running/building
    assert info["stopped"] == 2 and info["failed"] == 0


def test_recover_without_db_is_noop(tmp_path, fake_worker, monkeypatch):
    monkeypatch.setenv("MOL_DOC_DIR", str(tmp_path / "nothing-here"))
    mgr2 = DocumentJobManager(worker_script=fake_worker, config_dir=tmp_path / "runs")
    assert mgr2.recover()["scanned"] == 0


def test_pid_alive_semantics():
    assert pid_alive(None) is False
    assert pid_alive(0) is False
    assert pid_alive(os.getpid()) is True
    assert pid_alive(2 ** 30) is False


# ---------------------------------------------------------------------------
# 7. 并发 start → 第二个 409
# ---------------------------------------------------------------------------


def test_second_start_conflicts_with_409(mgr, tmp_path, monkeypatch, sample_pdf):
    from fastapi import HTTPException

    plan_env(monkeypatch, [STAGE_OCR_START], hold=True)

    async def main():
        await mgr.start(make_cfg(tmp_path, sample_pdf=sample_pdf))
        with pytest.raises(HTTPException) as exc:
            await mgr.start(make_cfg(tmp_path, doc_id="jobtest2", sample_pdf=sample_pdf))
        assert exc.value.status_code == 409
        assert "已有文档任务在运行" in exc.value.detail
        # 停止也算冲突（stopping 期间仍占着同一时刻的唯一名额）
        task = asyncio.ensure_future(mgr.stop())
        with pytest.raises(HTTPException) as exc2:
            await mgr.start(make_cfg(tmp_path, doc_id="jobtest3", sample_pdf=sample_pdf))
        assert exc2.value.status_code == 409
        await task

    asyncio.run(main())
    assert mgr.state in ("stopped", "stopping")


def test_start_rejects_bad_config_with_400(mgr, tmp_path, monkeypatch):
    from fastapi import HTTPException

    plan_env(monkeypatch, [])
    cfg = make_cfg(tmp_path)
    cfg.pdf = "/nonexistent/nope.pdf"
    with pytest.raises(HTTPException) as exc:
        asyncio.run(mgr.start(cfg))
    assert exc.value.status_code == 400


# ---------------------------------------------------------------------------
# 8. run.jsonl：每行都是合法 JSON
# ---------------------------------------------------------------------------


def test_run_jsonl_is_written_and_every_line_is_json(mgr, tmp_path, monkeypatch, sample_pdf):
    plan_env(monkeypatch, [STAGE_OCR_START, PROGRESS_7, TQDM_NOISE, STAGE_OCR_DONE,
                           RESULT_EPUB])

    async def main():
        await mgr.start(make_cfg(tmp_path, sample_pdf=sample_pdf))
        await _finish(mgr, [])

    asyncio.run(main())
    path = make_cfg(tmp_path, sample_pdf=sample_pdf).run_log_path()
    assert path == tmp_path / "doc_library" / "jobs" / "jobtest" / "run.jsonl"
    assert path.is_file(), "run.jsonl 没被写出"
    lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert lines, "run.jsonl 是空的"
    events = []
    for ln in lines:
        parsed = json.loads(ln)                 # ★ 每行必须合法 JSON
        assert isinstance(parsed, dict) and "ts" in parsed
        events.append(parsed.get("event"))
    assert "log" in events                       # server 侧写的日志
    assert mgr.state == "completed"


def test_run_jsonl_written_even_when_worker_is_silent(mgr, tmp_path, monkeypatch, sample_pdf):
    """子进程一行协议都不吐（崩了/被 SIGKILL），server 侧仍要有记录。"""
    plan_env(monkeypatch, [], exit_code=3)

    async def main():
        await mgr.start(make_cfg(tmp_path, sample_pdf=sample_pdf))
        await _finish(mgr, [])

    asyncio.run(main())
    path = make_cfg(tmp_path, sample_pdf=sample_pdf).run_log_path()
    lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert lines and all(json.loads(ln) for ln in lines)
    assert mgr.state == "failed"
    assert mgr.error


# ---------------------------------------------------------------------------
# 其它：形状 / 归一 / 快照
# ---------------------------------------------------------------------------


def test_status_shape_matches_shared_contract(mgr, tmp_path, sample_pdf):
    st = mgr.status()
    assert st["state"] == "idle"
    assert CONTRACT_STATUS_KEYS <= set(st), sorted(CONTRACT_STATUS_KEYS - set(st))
    assert set(st) - CONTRACT_STATUS_KEYS == {"error"}, \
        f"额外键需在前端契约里声明：{sorted(set(st) - CONTRACT_STATUS_KEYS)}"
    assert st["doc_id"] is None and st["pid"] is None
    assert st["stage_total"] == len(models.STAGES) == 10
    assert st["outputs"] == [] and st["warnings"] == [] and st["pages_flagged"] == 0
    assert st["pct"] == 0.0 and st["stop_requested"] is False


def test_normalize_outputs_covers_both_key_styles():
    assert normalize_outputs([{"fmt": "azw3", "path": "/x.azw3", "size_bytes": 5}]) == \
        [{"format": "azw3", "path": "/x.azw3", "size": 5}]
    assert normalize_outputs([{"format": "epub", "path": "/x.epub", "size": 7}]) == \
        [{"format": "epub", "path": "/x.epub", "size": 7}]
    assert normalize_outputs([{"path": "/orphan.pdf"}, None, "junk"]) == []


def test_status_for_unknown_doc_synthetises_from_db_row(mgr, tmp_path, monkeypatch):
    """``GET /status?id=`` 的底层：没有该 doc 的内存历史时用 DB 行合成（pid=null）。"""
    from fastapi import HTTPException


    monkeypatch.setattr(mgr, "cfg", None)
    db = tmp_path / "doc_library" / "documents.db"
    with contextlib.closing(storage.open_db(db)) as conn:
        storage.create_document(conn, doc_id="d" * 32, source_pdf="/x.pdf",
                               workdir=str(tmp_path / "w"), output_dir=str(tmp_path / "o"),
                               title="旧文档")
        storage.update_document(conn, "d" * 32, page_count=77, doc_kind="scanned",
                                state="failed", stage="ocr", error="崩了")
        storage.record_output(conn, document_id="d" * 32, fmt="epub",
                              path=str(tmp_path / "x.epub"), size_bytes=999)

    st = mgr.status_for("d" * 32)
    assert st["state"] == "failed" and st["pid"] is None
    assert st["title"] == "旧文档" and st["stage"] == "ocr"
    assert st["total"] == 77 and st["pages_flagged"] == 0
    assert st["outputs"] == [{"format": "epub", "path": str(tmp_path / "x.epub"), "size": 999}]
    assert st["stage_index"] == models.STAGES.index("ocr") + 1
    with pytest.raises(HTTPException):
        mgr.status_for("f" * 32)


def test_status_for_doc_id_falls_back_to_current_task(mgr, tmp_path, monkeypatch, sample_pdf):
    plan_env(monkeypatch, [STAGE_OCR_START, PROGRESS_7])

    async def main():
        await mgr.start(make_cfg(tmp_path, sample_pdf=sample_pdf))
        assert mgr.status_for("jobtest")["doc_id"] == "jobtest"
        assert mgr.status_for(None)["state"] == mgr.state
        original = mgr.proc
        await mgr.stop()
        while mgr._reader_task and not mgr._reader_task.done():
            await asyncio.sleep(0.02)
        if original and original.poll() is None:
            original.kill()

    asyncio.run(main())
    assert mgr.state == "stopped"


def test_busy_states_and_job_states_are_declared():
    assert BUSY_STATES == ("running", "stopping")
    assert set(DOC_STATES_USED) <= set(models.DOC_STATES)
    # ★ 不存在 uploaded 态
    assert "uploaded" not in models.DOC_STATES
