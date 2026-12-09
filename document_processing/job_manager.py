"""DocumentJobManager — 文档处理（PDF → OCR → 校正 → EPUB/AZW3）的子进程监管器。

DESIGN.md §5 的进程模型落地，与 ``webui/server.py`` 里的 ``TaskManager``（翻译侧）
**并列但完全独立**：

* 独立单例 ``DOCTASK``；与 ``TASK`` **没有任何互斥** —— 翻译和文档转换可以同时进行，
  各自同一时刻只跑一个任务。
* 独立的事件解析器 :meth:`DocumentJobManager._ingest_line`：先 ``json.loads``，
  成功则按 ``event`` 分派协议事件；**失败则整行原样进日志**。
  ★ 本文件**绝不** import / 调用 ``TQDM_RE`` / ``strip_markup`` / ``TaskManager._ingest``
  —— tqdm 进度条样式的一切文本行都只可能是日志，永远不参与进度计算（DESIGN §5.3
  「绝对不允许把文档任务的行喂给 TaskManager 的 TQDM_RE」）。
* 独立 SSE 订阅者集合（``/api/doc/stream``），与 ``/api/task/stream`` 互不打扰。
* 事件三路输出：① 广播给 SSE 订阅者；② ``jobs/<doc_id>/run.jsonl`` —— 协议事件由
  子进程 ``_TeeStdout`` 原样记录（pipeline.py），父进程只追加自己生成的行
  （``[doc]`` 启动/停止、``finished``）；两侧各记一份会让每个事件落两遍；
  ③ 关键状态落 SQLite（``storage.set_document_state``，用完即关）。

密钥只进临时 config 文件（``webui/runs/doc_job_config.json``，POSIX 下 chmod 0600），
**不出现在 argv**（DESIGN §5.2，与既有 ``task_config.json`` 同套路）。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import signal
import subprocess
import sys
import time
from collections import deque
from datetime import timedelta
from pathlib import Path
from typing import Any, Optional

from fastapi import HTTPException

try:
    from . import models, storage
    from .config import DocConfig
except ImportError:  # 直接以脚本方式运行（python document_processing/job_manager.py）
    import models  # type: ignore[no-redef]
    import storage  # type: ignore[no-redef]
    from config import DocConfig  # type: ignore[no-redef]

# 仓库根目录由本文件位置推导（禁止硬编码绝对路径）
PROJECT_ROOT = Path(__file__).resolve().parent.parent
RUNS_DIR = PROJECT_ROOT / "webui" / "runs"
CONFIG_FILENAME = "doc_job_config.json"

IS_WINDOWS = sys.platform.startswith("win")

#: ``status()["state"]`` 的取值 = DB 的 ``models.DOC_STATES``（去掉尚未启动的
#: ``pending``）＋纯进程态 ``idle`` / ``stopping``。★ 没有 ``uploaded`` 态：
#: 上传后建行即 ``pending``。
JOB_STATES = (
    "idle", "running", "stopping", "awaiting_review", "building",
    "completed", "completed_with_warnings", "failed", "stopped",
)
#: 占用「同一时刻只允许一个文档任务」的状态
LOCKED_STATES = ("running", "building", "stopping")
#: 前端判定「运行中」的状态（DESIGN §5.4 / 共享契约）
BUSY_STATES = ("running", "stopping")
#: 本监管器会写进 ``documents.state`` 的那些（全部属于 ``models.DOC_STATES``）
DOC_STATES_USED = ("running", "building", "awaiting_review", "completed",
                   "completed_with_warnings", "failed", "stopped")

#: DESIGN §5.3 的 8 个运行时事件；其余事件名（capabilities/stages/version）只进日志
RUNTIME_EVENTS = ("stage", "progress", "log", "page", "qc", "await_review", "result", "fatal")

#: 非 JSON 行的级别猜测（大小写不敏感）
_ERROR_HINT_RE = re.compile(r"error|traceback|exception", re.I)
_WARN_HINT_RE = re.compile(r"warn", re.I)

_MAX_WARNINGS = 50


def _fmt_eta(seconds: Optional[float]) -> Optional[str]:
    if seconds is None or seconds < 0 or seconds != seconds:  # None / 负 / NaN
        return None
    return str(timedelta(seconds=int(seconds))).rjust(8, "0")


def save_json_atomic(path: Path, data: Any) -> None:
    """``webui/server.py`` 的 ``save_json`` 同款：``.tmp`` + ``Path.replace`` 原子落盘。

    POSIX 下收紧到 0600 —— 这份 config 可能带 LLM 校对密钥（DESIGN §5.2）。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    tmp.replace(path)
    if not IS_WINDOWS:
        try:
            os.chmod(path, 0o600)
        except OSError:  # 非常规文件系统不支持 chmod 时不影响启动
            pass


def normalize_outputs(rows: Optional[list[dict]]) -> list[dict]:
    """★ CCR-D4：DB 行是 ``fmt``/``size_bytes``，对前端统一暴露 ``format``/``path``/``size``。

    同时能吃协议里的 ``{format,path,size}``（两种键都缺时才丢），所以
    ``result`` 事件、``storage.list_outputs``、合成态三处都走这一个函数。
    """
    out: list[dict] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        fmt = row.get("format") or row.get("fmt")
        path = row.get("path")
        if not fmt or not path:
            continue
        size = row.get("size")
        if size is None:
            size = row.get("size_bytes")
        try:
            size_i = None if size is None else int(size)
        except (TypeError, ValueError):
            size_i = None
        out.append({"format": str(fmt), "path": str(path), "size": size_i})
    return out


def pid_alive(pid: Optional[int]) -> bool:
    """零新依赖的进程存活判定（POSIX ``os.kill(pid, 0)`` / Windows ``tasklist``）。

    ``None`` 与 ``<=0`` 都算「不存在」。判定不了时保守返回 ``False``：
    把中断的任务标成「可恢复」比标成「失败」对用户更有利。
    """
    if pid is None:
        return False
    try:
        pid_int = int(pid)
    except (TypeError, ValueError):
        return False
    if pid_int <= 0 or pid_int == os.getpid():
        return pid_int == os.getpid()
    if IS_WINDOWS:
        try:  # tasklist 是 Windows 自带命令，不引入 psutil
            proc = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid_int}", "/NH"],
                capture_output=True, text=True, timeout=5)
            return str(pid_int) in (proc.stdout or "")
        except Exception:  # noqa: BLE001 - 探测失败按「不存在」处理
            return False
    try:
        os.kill(pid_int, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # 别人 owns 的进程：存在，只是没权限
        return True
    except OSError:
        return False
    return True


class DocumentJobManager:
    """一个文档转换任务的子进程生命周期 + 事件分发（同一时刻只允许一个）。"""

    def __init__(self, worker_script: Optional["str | Path"] = None,
                 config_dir: Optional["str | Path"] = None) -> None:
        # ---- 测试注入口（默认行为与生产语义一致，均为 None）----
        #: 覆盖子进程脚本路径（默认 ``<repo>/make_ebook.py``）；仅测试用
        self.worker_script = Path(worker_script) if worker_script else None
        #: 覆盖临时 config 目录（默认 ``<repo>/webui/runs``）；仅测试用
        self.config_dir = Path(config_dir) if config_dir else RUNS_DIR

        # ---- 任务态 ----
        self.state: str = "idle"
        self.doc_id: Optional[str] = None
        self.title: Optional[str] = None
        self.proc: Optional[subprocess.Popen] = None
        self.pid: Optional[int] = None
        self.started_at: Optional[float] = None
        self.finished_at: Optional[float] = None
        self.exit_code: Optional[int] = None
        self.stop_requested: bool = False
        self.resume_used: bool = False
        self.error: Optional[str] = None
        self.cfg: Optional[DocConfig] = None
        self.from_review: bool = False
        #: 本次任务是否见过 ``fatal`` 事件（见过就不算成功）
        self._fatal_seen: bool = False

        # ---- 进度 ----
        self.stage: Optional[str] = None
        self.stage_index: int = 0
        self.done: int = 0
        self.total: Optional[int] = None
        self.pct: float = 0.0
        self.rate: Optional[float] = None
        self.eta: Optional[str] = None
        self.msg: Optional[str] = None
        self.outputs: list[dict] = []
        self.pages_flagged: int = 0
        self.warnings: list[str] = []
        self._completed_stages: int = 0
        self._pct_max: float = 0.0
        self.history: deque = deque(maxlen=240)

        # ---- 日志 / 广播 ----
        self.logs: deque = deque(maxlen=3000)
        self.subscribers: set = set()
        self._reader_task: Optional[asyncio.Task] = None
        #: doc_id → 最后一次 status() 快照（``GET /api/doc/status?id=`` 的记忆）
        self.snapshots: dict = {}

    # ------------------------------------------------------------------
    # 广播（SSE）
    # ------------------------------------------------------------------

    def emit(self, type_: str, **data: Any) -> None:
        payload = {"type": type_, "ts": time.time(), **data}
        for q in list(self.subscribers):
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:  # 慢客户端：静默丢弃，绝不阻塞流水线
                pass

    def subscribe(self):
        return self.add_subscriber(asyncio.Queue(maxsize=5000))

    def add_subscriber(self, q) -> Any:
        self.subscribers.add(q)
        return q

    def unsubscribe(self, q) -> None:
        self.subscribers.discard(q)

    # ------------------------------------------------------------------
    # 日志：内存 deque + SSE ``log`` 事件 + run.jsonl
    # ------------------------------------------------------------------

    def push_log(self, level: str, text: str, *, to_run_log: bool = True) -> None:
        line = (text or "").rstrip()
        if not line:
            return
        level = level if level in ("info", "warn", "error") else "info"
        self.logs.append(line)
        if level == "warn":
            self.add_warning(line)
        self.emit("log", level=level, text=line)  # ★ 键名是 text（共享契约）
        if to_run_log:
            self._append_run_log({"event": "log", "level": level, "msg": line})

    def add_warning(self, text: str) -> None:
        if text in self.warnings:
            return
        self.warnings.append(text)
        if len(self.warnings) > _MAX_WARNINGS:
            del self.warnings[:-_MAX_WARNINGS]

    # ------------------------------------------------------------------
    # run.jsonl（DESIGN §3.2「本次运行全部事件」—— 协议事件由子进程 tee 记录，
    # 这里只写父进程自身的行：push_log(to_run_log=True) 与 finished）
    # ------------------------------------------------------------------

    def _run_log_path(self) -> Optional[Path]:
        cfg = self.cfg
        if cfg is None:
            return None
        try:
            return cfg.run_log_path()
        except Exception:  # noqa: BLE001 - 路径推导失败不能拖垮任务
            return None

    def _append_run_log(self, payload: dict) -> None:
        path = self._run_log_path()
        if path is None:
            return
        record = {"ts": time.time(), **payload}
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8", errors="replace") as fh:
                fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
                fh.flush()
        except OSError:
            pass  # 日志只是可回放记录，写不进去不影响转换

    # ------------------------------------------------------------------
    # SQLite（每笔独立开连接、用完即关；连接绝不跨事件循环共享）
    # ------------------------------------------------------------------

    def _db_path(self) -> Path:
        cfg = self.cfg or DocConfig()
        return cfg.db_path()

    def _persist_state(self, state: str, *, stage: Optional[str] = None,
                      error: Optional[str] = None) -> None:
        """把关键状态落 ``documents.state``（失败只记日志，绝不影响任务本身）。"""
        if not self.doc_id or state not in models.DOC_STATES:
            return
        conn = None
        try:
            conn = storage.open_db(self._db_path())
            storage.set_document_state(conn, self.doc_id, state, stage=stage, error=error)
        except Exception as exc:  # noqa: BLE001
            self.push_log("warn", f"[doc] 状态落库失败（{state}）：{exc}", to_run_log=False)
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass

    # ------------------------------------------------------------------
    # 命令构造
    # ------------------------------------------------------------------

    def worker_path(self) -> Path:
        """子进程脚本：默认仓库根的 ``make_ebook.py``，``worker_script`` 仅供测试覆盖。"""
        if self.worker_script is not None:
            return self.worker_script
        return PROJECT_ROOT / "make_ebook.py"

    def config_path(self) -> Path:
        return self.config_dir / CONFIG_FILENAME

    def build_command(self, cfg: DocConfig, *, resume: bool = False,
                      from_review: bool = False) -> tuple[list[str], Path]:
        """``(命令行, 临时 config 路径)``；密钥只在文件里，不进 argv（DESIGN §5.2）。"""
        cfg_path = self.config_path()
        save_json_atomic(cfg_path, cfg.to_dict())
        cmd = [sys.executable, "-u", str(self.worker_path()), "--config", str(cfg_path)]
        if resume:
            cmd.append("--resume")
        if from_review:
            cmd.append("--from-review")
        return cmd, cfg_path

    # ------------------------------------------------------------------
    # 启动 / 读取 / 收尾
    # ------------------------------------------------------------------

    async def start(self, cfg: DocConfig, *, resume: Optional[bool] = None,
                    from_review: bool = False, title: Optional[str] = None) -> dict:
        """起子进程跑流水线；返回 ``status()``。冲突 → ``HTTPException(409)``。"""
        if self.state in LOCKED_STATES:
            raise HTTPException(409, "已有文档任务在运行")
        if resume is None:
            resume = bool(cfg.resume)
        from_review = bool(from_review or cfg.from_review)

        errors = cfg.validate()
        if errors:
            raise HTTPException(400, "；".join(errors))

        cmd, cfg_path = self.build_command(cfg, resume=bool(resume),
                                          from_review=from_review)

        # ---- 复位本次任务的全部状态 ----
        self.cfg = cfg
        self.doc_id = cfg.doc_id or None
        self.title = title if title is not None else cfg.title
        self.from_review = from_review
        self.state = "building" if from_review else "running"
        self.started_at = time.time()
        self.finished_at = None
        self.exit_code = None
        self.stop_requested = False
        self.resume_used = bool(resume)
        self.error = None
        self._fatal_seen = False
        self.stage = cfg.stage
        self.stage_index = self._stage_index(cfg.stage)
        self.done = 0
        self.total = None
        self.pct = 0.0
        self._pct_max = 0.0
        self._completed_stages = 0
        self.rate = None
        self.eta = None
        self.msg = None
        self.outputs = []
        self.pages_flagged = 0
        self.warnings = []
        self.history.clear()
        self.logs.clear()

        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"

        kwargs: dict[str, Any] = dict(
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, cwd=str(PROJECT_ROOT),
            env=env, text=True, encoding="utf-8", errors="replace",
        )
        if IS_WINDOWS:
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP

        self.push_log("info", f"[doc] 启动文档任务：doc_id={cfg.doc_id} "
                              f"{'仅建书' if from_review else ('续跑' if resume else '全新处理')}"
                              f"（formats={','.join(cfg.formats)}, ocr={cfg.ocr}, mode={cfg.mode}）")
        self.push_log("info", "[doc] " + " ".join(cmd))
        try:
            self.proc = subprocess.Popen(cmd, **kwargs)
        except OSError as exc:
            self.state = "failed"
            self.error = f"无法启动文档处理子进程：{exc}"
            self.push_log("error", f"[doc] {self.error}")
            self._persist_state("failed", error=self.error)
            raise HTTPException(500, self.error)
        self.pid = self.proc.pid

        self._persist_state("building" if from_review else "running", stage=cfg.stage)
        self.emit("status", **self.status())
        self._reader_task = asyncio.get_running_loop().create_task(self._reader())
        return self.status()

    async def _reader(self) -> None:
        proc = self.proc
        if proc is None or proc.stdout is None:
            return
        loop = asyncio.get_running_loop()
        try:
            while True:
                line = await loop.run_in_executor(None, proc.stdout.readline)
                if line == "":
                    break
                self._ingest_line(line)
        except Exception as exc:  # noqa: BLE001 - 读管道炸了也要收尾
            self.push_log("error", f"[doc] 读取子进程输出失败：{exc}")
        finally:
            code: Optional[int] = None
            try:
                code = await loop.run_in_executor(None, proc.wait)
            except Exception:  # noqa: BLE001
                code = None
            self._finish(code)

    # ------------------------------------------------------------------
    # ★ 独立解析器（绝不复用 TaskManager 的 TQDM_RE / strip_markup / _ingest）
    # ------------------------------------------------------------------

    def _ingest_line(self, line: str) -> None:
        raw = (line or "").rstrip("\r\n")
        if not raw.strip():
            return
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            parsed = None
        if isinstance(parsed, dict) and parsed.get("event"):
            self._ingest_event(parsed, raw)
            return
        # 非 JSON（tqdm 进度条、第三方库噪声、崩溃栈……）：**只进日志**，
        # 绝不参与 done/total/pct 计算 —— 这是本文件与 TaskManager._ingest 的关键区别。
        self.push_log(self._guess_level(raw), raw)

    @staticmethod
    def _guess_level(text: str) -> str:
        if _ERROR_HINT_RE.search(text or ""):
            return "error"
        if _WARN_HINT_RE.search(text or ""):
            return "warn"
        return "info"

    def _ingest_event(self, ev: dict, raw: str) -> None:
        name = str(ev.get("event") or "")
        # 子进程 _TeeStdout 已把协议事件原样写入 run.jsonl（DESIGN §3.2）；
        # 这里若再记一份，每个事件会落两遍（一遍无 ts、一遍有 ts）。
        # 本方法只负责分派与广播；父进程自身的行（[doc] 启动/finished）走 push_log。
        if name not in RUNTIME_EVENTS:
            # 非运行时事件（--info/--list-stages/--version 之类）：原样进日志即可
            self.push_log("info", raw, to_run_log=False)
            return

        if name == "stage":
            self._on_stage(ev)
        elif name == "progress":
            self._on_progress(ev)
        elif name == "log":
            level = str(ev.get("level") or "info")
            self.push_log(level if level in ("info", "warn", "error") else "info",
                          str(ev.get("msg") or ""), to_run_log=False)
        elif name == "page":
            self.emit("page",
                      page_number=ev.get("page_number"),
                      state=ev.get("state"),
                      blocks=ev.get("blocks"),
                      confidence=ev.get("confidence"),
                      needs_review=ev.get("needs_review"),
                      chars=ev.get("chars"))
        elif name == "qc":
            self.emit("qc", report=ev.get("report") or {})
        elif name == "await_review":
            self.state = "awaiting_review"
            try:
                self.pages_flagged = int(ev.get("pages_flagged") or 0)
            except (TypeError, ValueError):
                self.pages_flagged = 0
            self.msg = str(ev.get("msg") or "")
            self.push_log("info", f"[doc] 等待人工校正：{self.msg}"
                                  f"（标记 {self.pages_flagged} 页）", to_run_log=False)
            self._persist_state("awaiting_review", stage=self.stage)
            self.emit("status", **self.status())
        elif name == "result":
            self.outputs = normalize_outputs(ev.get("outputs"))
            self.emit("result", outputs=list(self.outputs))
        elif name == "fatal":
            self.error = str(ev.get("msg") or "子进程报告致命错误")
            self._fatal_seen = True          # ★ 见过 fatal 就不可能被 exit 0 翻案
            stage = ev.get("stage")
            self.push_log("error", f"[doc] 致命错误（阶段 {stage or self.stage or '-'}）：{self.error}",
                          to_run_log=False)
            self._persist_state("failed", stage=self.stage, error=self.error)

    def _on_stage(self, ev: dict) -> None:
        stage = str(ev.get("stage") or "")
        state = str(ev.get("state") or "")
        idx = self._stage_index(stage)
        if stage:
            self.stage = stage
            self.stage_index = idx
        try:
            total = ev.get("total")
        except Exception:  # noqa: BLE001
            total = None
        if state == "start":
            self.msg = f"阶段 {stage} 开始"
            self.done = 0
            try:
                self.total = int(total) if total else None
            except (TypeError, ValueError):
                self.total = None
            self.push_log("info", f"[stage] {stage} start"
                                  f"{f' total={total}' if total else ''}", to_run_log=False)
        elif state in ("done", "skip"):
            if idx:
                self._completed_stages = max(self._completed_stages, idx)
            if self.total:
                self.done = max(self.done, int(self.total))
            self.msg = f"阶段 {stage} {'完成' if state == 'done' else '跳过'}"
            self.push_log("info", f"[stage] {stage} {state}"
                                  f"{f' total={total}' if total else ''}", to_run_log=False)
        self._update_pct()
        self._emit_progress()

    def _on_progress(self, ev: dict) -> None:
        try:
            done = int(ev.get("done") or 0)
        except (TypeError, ValueError):
            done = self.done
        try:
            total = ev.get("total")
            total = None if total is None else int(total)
        except (TypeError, ValueError):
            total = self.total
        self.done = max(self.done, done)
        if total:
            self.total = total
        stage = ev.get("stage")
        if stage:
            self.stage = str(stage)
            self.stage_index = self._stage_index(self.stage)
        rate = ev.get("rate")
        if isinstance(rate, (int, float)):
            self.rate = float(rate)
        if ev.get("msg") is not None:
            self.msg = str(ev.get("msg"))
        self._update_pct()
        self.history.append({"t": time.time(), "done": self.done})
        self._emit_progress()

    def _emit_progress(self) -> None:
        self.emit("progress", stage=self.stage, done=self.done, total=self.total,
                  pct=self.pct, rate=self.rate, eta=self.eta, msg=self.msg)

    def _update_pct(self) -> None:
        """``(已完成阶段数 + 阶段内 done/total) / len(STAGES)``，对外单调不减。"""
        intra = 0.0
        # 只给「当前仍在跑的阶段」计内部进度；done==total 表示这一格已经吃满，
        # 整段由 _completed_stages 负责，否则会把同一阶段算两遍。
        if self.total and self.done < self.total:
            intra = max(0.0, min(1.0, self.done / float(self.total)))
        if self.cfg and self.cfg.vlm_enabled:
            pct = round(90 * self.done / self.total, 1) if self.stage == "vlm" and self.total else 95
        else:
            pct = round((self._completed_stages + intra) / len(models.STAGES) * 100, 1)
        self._pct_max = max(self._pct_max, pct)
        self.pct = self._pct_max
        if self.rate and self.rate > 0 and self.total and self.done < self.total:
            self.eta = _fmt_eta((self.total - self.done) / self.rate)
        elif self.done and self.total and self.done >= self.total:
            self.eta = "00:00:00"

    def _speed(self) -> Optional[float]:
        """近 60 秒实测速度（单位/分钟），比子进程瞬时 rate 更稳（与 TaskManager 同口径）。"""
        now = time.time()
        pts = [p for p in self.history if now - p["t"] <= 60]
        if len(pts) >= 2:
            dt = pts[-1]["t"] - pts[0]["t"]
            if dt > 5:
                return round((pts[-1]["done"] - pts[0]["done"]) / dt * 60, 1)
        return None

    @staticmethod
    def _stage_index(stage: Optional[str]) -> int:
        """1-based 阶段序号（未知/未开始 → 0）。"""
        if not stage:
            return 0
        try:
            return models.STAGES.index(str(stage)) + 1
        except ValueError:
            return 0

    # ------------------------------------------------------------------
    # 收尾判定（CCR-F2：exit 2 是合法的部分成功）
    # ------------------------------------------------------------------

    def _finish(self, code: Optional[int]) -> None:
        self.exit_code = code
        self.finished_at = time.time()
        self._refresh_outputs()

        if self.stop_requested:
            state = "stopped"
        elif self._fatal_seen:
            # 见过 fatal 事件就不可能被「退出码 0」翻案（流水线用 fatal 表达「我不再往下跑了」）
            state = "failed"
        elif self.state == "awaiting_review":
            # review 模式：流水线停在人工闸门（exit 0 + await_review），
            # 不能因为「退出码 0」就冒充 completed —— 校正后还要 /api/doc/build。
            state = "awaiting_review"
        elif code == 0:
            state = "completed"
        elif code == 2:
            # ★ CCR-F2：exit 2 是**合法的部分成功**（典型：没装 Calibre，只出了 EPUB）
            state = "completed_with_warnings"
        else:
            state = "failed"
        if state == "stopped":
            self.error = self.error or "任务已停止，进度保存在 checkpoint，可点击「恢复」继续"
        elif state == "failed" and not self.error:
            self.error = self._last_errors() or f"文档处理子进程异常退出（exit={code}）"
        if state in ("completed", "completed_with_warnings"):
            self.error = None
            if code == 0 or (self.cfg and self.cfg.vlm_enabled):
                # 全部阶段都过了：把进度锁到 100%（review 停闸走上面那条分支）
                self._completed_stages = len(models.STAGES)
                self.done = self.total or self.done
                self.pct = max(self.pct, 100.0)
                self._pct_max = self.pct
        self.state = state

        tail = {"completed": "✓ 文档处理完成",
                "completed_with_warnings": "⚠ 文档处理完成（有警告：部分格式未产出）",
                "awaiting_review": "⏸ 已停在人工校正闸门",
                "stopped": "■ 已停止，checkpoint 已保存，可恢复",
                "failed": f"✗ 文档处理失败（exit={code}）"}[state]
        self.push_log("error" if state == "failed" else
                      ("warn" if state in ("completed_with_warnings", "stopped") else "info"),
                      f"[doc] {tail}" + (f"：{self.error}" if self.error else ""),
                      to_run_log=False)
        self._append_run_log({"event": "finished", "state": state, "exit_code": code,
                              "doc_id": self.doc_id, "error": self.error})
        self._persist_state(state if state in models.DOC_STATES else "failed",
                            stage=self.stage, error=self.error or "")
        self.snapshots[self.doc_id] = self.status() if self.doc_id else None
        self.pid = None  # 进程已回收：status() 的 pid 归 null（DESIGN §5.4）
        self.proc = None
        self.emit("status", **self.status())

    def _last_errors(self) -> str:
        errs = [ln for ln in self.logs if "error" in ln.lower()
                or "traceback" in ln.lower() or "exception" in ln.lower()]
        return " / ".join(errs[-3:]) if errs else ""

    def _refresh_outputs(self) -> None:
        """子进程没吐 ``result`` 事件时，退而读 ``outputs`` 表（同样归一成 format/path/size）。"""
        if self.outputs or not self.doc_id:
            return
        conn = None
        try:
            conn = storage.open_db(self._db_path())
            self.outputs = normalize_outputs(storage.list_outputs(conn, self.doc_id))
        except Exception:  # noqa: BLE001 - 补登记只是锦上添花
            pass
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass

    # ------------------------------------------------------------------
    # 停止 / 恢复
    # ------------------------------------------------------------------

    async def stop(self) -> dict:
        """SIGINT（Windows 用 CTRL_BREAK）→ 等 12s → terminate → 等 5s → kill。"""
        if self.state not in LOCKED_STATES or not self.proc:
            return self.status()
        self.state = "stopping"
        self.stop_requested = True
        self.emit("status", **self.status())
        self.push_log("info", "[doc] 正在停止：发送中断信号，checkpoint 将自动保存…")
        loop = asyncio.get_running_loop()
        proc = self.proc
        try:
            if IS_WINDOWS:
                proc.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                proc.send_signal(signal.SIGINT)
        except Exception:  # noqa: BLE001
            proc.terminate()

        async def _wait() -> None:
            await loop.run_in_executor(None, proc.wait)

        try:
            await asyncio.wait_for(_wait(), timeout=12)
        except asyncio.TimeoutError:
            self.push_log("warn", "[doc] 优雅停止超时，强制结束进程（已完成的阶段仍有 checkpoint）")
            proc.terminate()
            try:
                await asyncio.wait_for(_wait(), timeout=5)
            except asyncio.TimeoutError:
                proc.kill()
        return self.status()

    def recover(self) -> dict:
        """startup 时清扫孤儿任务（DESIGN §5.4「修掉现有孤儿进程缺陷」）。

        ★ 不 reattach：本进程没有活着的子进程，pid 已存在也只能放弃，
        把状态改成「可恢复的 stopped」或「failed」，绝不让它永远卡在 running。
        """
        summary = {"doc_root": str(DocConfig().resolved_doc_root()), "scanned": 0,
                   "stopped": 0, "failed": 0, "skipped": 0}
        cfg = DocConfig()
        if not cfg.db_path().is_file():
            return summary
        conn = None
        try:
            conn = storage.open_db(cfg.db_path())
            for row in storage.list_documents(conn, limit=1000):
                if str(row.get("state") or "") not in ("running", "building"):
                    continue
                summary["scanned"] += 1
                doc_id = str(row.get("id") or "")
                pid = self._last_job_pid(conn, doc_id)
                ours = (self.proc is not None and self.proc.poll() is None
                        and self.pid is not None and int(self.pid) == int(pid or -1))
                alive = ours or pid_alive(pid)
                if alive:
                    state, err = "failed", (f"服务重启，原进程（pid={pid}）仍在运行，"
                                            f"但无法重新附着到它的输出管道，请重新运行")
                    summary["failed"] += 1
                else:
                    state, err = "stopped", "服务重启导致任务中断，可点击「恢复」继续"
                    summary["stopped"] += 1
                try:
                    storage.set_document_state(conn, doc_id, state, error=err)
                    job_id, job_state = self._unfinished_job(conn, doc_id)
                    if job_id is not None:
                        storage.finish_job(conn, job_id, state=job_state, exit_code=None)
                except Exception as exc:  # noqa: BLE001
                    summary["skipped"] += 1
                    print(f"[doc] 孤儿任务清扫失败 doc_id={doc_id}：{exc}", file=sys.stderr)
        except Exception as exc:  # noqa: BLE001 - 清扫失败绝不能挡住服务启动
            print(f"[doc] recover() 失败：{exc}", file=sys.stderr)
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass
        return summary

    @staticmethod
    def _last_job_pid(conn, doc_id: str) -> Optional[int]:
        try:
            jobs = storage.list_jobs(conn, doc_id)
        except Exception:  # noqa: BLE001
            return None
        for job in reversed(jobs or []):
            if job.get("pid"):
                return int(job["pid"])
        return None

    @staticmethod
    def _unfinished_job(conn, doc_id: str) -> tuple[Optional[int], str]:
        try:
            jobs = storage.list_jobs(conn, doc_id)
        except Exception:  # noqa: BLE001
            return None, "stopped"
        for job in reversed(jobs or []):
            if job.get("finished_at") is None:
                return int(job["id"]), (str(job.get("state")) or "stopped")
        return None, "stopped"

    # ------------------------------------------------------------------
    # 快照
    # ------------------------------------------------------------------

    def is_active(self, doc_id: Optional[str] = None) -> bool:
        """本任务是否正在（或刚刚）处理 *doc_id*。``None`` = 有任何任务在跑。"""
        if self.state not in LOCKED_STATES:
            return False
        return True if doc_id is None else (self.doc_id == str(doc_id))

    def status(self) -> dict:
        """★ 固定形状（见交付说明第一节契约）：所有键恒定存在，值可以为 null。"""
        return {
            "state": self.state,
            "doc_id": self.doc_id,
            "title": self.title,
            "pid": self.pid if (self.proc is not None and self.proc.poll() is None) else None,
            "stage": self.stage,
            "stage_index": self.stage_index,
            "stage_total": len(models.STAGES),
            "done": self.done,
            "total": self.total,
            "pct": self.pct,
            "rate": self.rate,
            "eta": self.eta,
            "msg": self.msg,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "exit_code": self.exit_code,
            "stop_requested": bool(self.stop_requested),
            "resume_used": bool(self.resume_used),
            "outputs": list(self.outputs),
            "pages_flagged": self.pages_flagged,
            "warnings": list(self.warnings),
            "speed": self._speed(),
            # ↑ 契约列出的键到此为止；下面这一笔是**有意的额外键**（见交付说明偏差清单）
            "error": self.error,
        }

    def snapshot_for(self, doc_id: Optional[str]) -> Optional[dict]:
        """内存里有该 doc 的历史吗（当前任务或本次进程内跑完的任务）。"""
        if doc_id is None:
            return self.status()
        doc_id = str(doc_id)
        if self.doc_id == doc_id and (self.state != "idle" or self.started_at):
            return self.status()
        snap = self.snapshots.get(doc_id)
        return dict(snap) if snap else None

    def status_for(self, doc_id: Optional[str] = None) -> dict:
        """``GET /api/doc/status?id=`` 的入口：内存优先，历史任务用 DB 行合成。

        合成规则（契约）：``state``←``documents.state``，``stage``/``pages_flagged``
        从 DB，``pid=null``，``outputs`` 归一；``started_at``/``finished_at``/``exit_code``
        取该 doc 最后一条 ``jobs`` 行（有就填，没有就 null）。
        """
        snap = self.snapshot_for(doc_id)
        if snap is not None:
            return snap
        if doc_id is None:
            return self.status()
        return self._status_from_db(str(doc_id))

    def _status_from_db(self, doc_id: str) -> dict:
        conn = None
        try:
            conn = storage.open_db(DocConfig().db_path())
            row = storage.get_document(conn, doc_id)
            if row is None:
                raise HTTPException(404, f"文档不存在：{doc_id}")
            outputs = normalize_outputs(storage.list_outputs(conn, doc_id))
            try:
                flagged = len(storage.list_page_states(conn, doc_id, filter="needs_review",
                                                       limit=None))
            except Exception:  # noqa: BLE001
                flagged = 0
            jobs = []
            try:
                jobs = storage.list_jobs(conn, doc_id) or []
            except Exception:  # noqa: BLE001
                jobs = []
            last = jobs[-1] if jobs else {}
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass
        state = str(row.get("state") or "pending")
        stage = row.get("stage")
        page_count = row.get("page_count")
        idx = self._stage_index(stage)
        # 合成态没有实时进度：按「已完成阶段数 / len(STAGES)」给一个保守值
        pct = round(idx / len(models.STAGES) * 100, 1) if idx else 0.0
        if state in ("completed",):
            pct = 100.0
        return {
            "state": state if state in JOB_STATES else "idle",
            "doc_id": doc_id,
            "title": row.get("title"),
            "pid": None,
            "stage": stage,
            "stage_index": idx,
            "stage_total": len(models.STAGES),
            "done": 0,
            "total": None if page_count is None else int(page_count),
            "pct": pct,
            "rate": None,
            "eta": None,
            "msg": row.get("error") or None,
            "started_at": last.get("started_at"),
            "finished_at": last.get("finished_at"),
            "exit_code": last.get("exit_code"),
            "stop_requested": False,
            "resume_used": bool(last.get("id")),
            "outputs": outputs,
            "pages_flagged": int(flagged),
            "warnings": [],
            "speed": None,
            "error": row.get("error"),
        }


#: 模块级单例（与翻译侧的 ``TASK`` 并列，互不干涉）
DOCTASK = DocumentJobManager()


# ---------------------------------------------------------------------------
# Self-test entry (run: python document_processing/job_manager.py)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    say = lambda s: print(s, file=sys.stderr)  # noqa: E731

    say("# job_manager.py self-test（不起真子进程）")
    mgr = DocumentJobManager()
    say(f"# worker default = {mgr.worker_path().name} | config = {mgr.config_path()}")
    say(f"# state default  = {mgr.status()['state']} | stage_total = {mgr.status()['stage_total']}")
    mgr._ingest_line('{"event":"stage","stage":"ocr","state":"start","total":42}')
    mgr._ingest_line('{"event":"progress","stage":"ocr","done":7,"total":42,"rate":1.3,"msg":"第 8 页"}')
    before = (mgr.done, mgr.total, mgr.pct)
    mgr._ingest_line("45%|████▌     | 18/40 [00:03<00:04,  5.17it/s]")
    after_noise = (mgr.done, mgr.total, mgr.pct)
    say(f"# tqdm 行前后 done/total/pct = {before} → {after_noise}（必须完全相同）")
    mgr._ingest_line('{"event":"stage","stage":"ocr","state":"done","total":42}')
    say(f"# ocr done 后 = stage={mgr.stage} idx={mgr.stage_index} pct={mgr.pct}% eta={mgr.eta}")
    mgr._ingest_line('{"event":"result","outputs":[{"fmt":"epub","path":"/x.epub","size_bytes":7}]}')
    say(f"# result 归一 = {mgr.outputs}（fmt/size_bytes → format/size）")
    say(f"# warnings = {mgr.warnings}")
    say(f"# status keys = {sorted(mgr.status())}")
    assert before == after_noise, "tqdm 样式行绝不能改动 done/total/pct"
