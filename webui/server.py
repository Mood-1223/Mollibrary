#!/usr/bin/env python3
"""
bilingual_book_maker — WebUI 后端
==================================
FastAPI 服务，为 Vue 前端提供：
  * 书库管理（列表 / 上传 / 删除 / epub 目录解析）
  * 翻译任务（启动 / 停止 / SSE 实时日志 / 进度计算 / 断点续译）
  * 定时计划（每日时间窗口内自动运行，窗口外自动暂停，跨天支持）
  * 模型配置（供应商 / 模型名 / API Key / api_base，持久化到 config.json）

运行:  python webui/server.py   （默认 http://127.0.0.1:8723）
"""

from __future__ import annotations

import asyncio
import json
import os
import pickle
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Optional

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

# ---------------------------------------------------------------------------
# 路径与常量
# ---------------------------------------------------------------------------

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent
sys.path.insert(0, str(PROJECT_ROOT))

BOOKS_DIR = Path(os.environ.get("BBM_WEBUI_BOOKS_DIR", PROJECT_ROOT / "test_books"))
RUNS_DIR = HERE / "runs"
RUNS_DIR.mkdir(exist_ok=True)
BOOKS_DIR.mkdir(exist_ok=True)

CONFIG_PATH = PROJECT_ROOT / "config.json"
SCHEDULE_PATH = HERE / "schedule.json"
LAST_TASK_PATH = HERE / "last_task.json"
DIST_DIR = HERE / "frontend" / "dist"

HOST = os.environ.get("BBM_WEBUI_HOST", "127.0.0.1")
PORT = int(os.environ.get("BBM_WEBUI_PORT", "8723"))

SUPPORTED_EXT = {"epub", "txt", "srt"}
IS_WINDOWS = sys.platform.startswith("win")

from book_maker.utils import LANGUAGES  # noqa: E402

# 术语库（schema/读写逻辑在 book_maker.glossary，此处直接复用，不重复实现）
from book_maker.glossary import load_terms, save_terms, terms_path_for  # noqa: E402

# 文档处理子系统（PDF → OCR → 人工校正 → EPUB/AZW3）：与上面的翻译侧完全独立。
# 包 try/except 是为了「文档子系统依赖没装时，翻译侧照常起」；但异常必须打印出来，
# 绝不能静默吞掉导致 /api/doc/* 无声失联（届时前端只会看到一串 404）。
try:
    from document_processing.api import router as doc_router  # noqa: E402
    from document_processing.job_manager import DOCTASK  # noqa: E402
except Exception as _doc_exc:  # noqa: BLE001 - 降级启动，翻译功能不受影响
    doc_router = None  # type: ignore[assignment]
    DOCTASK = None  # type: ignore[assignment]
    print(f"[webui] 文档处理子系统未挂载（翻译功能不受影响）：{_doc_exc}")

# 供应商定义：与 book_maker.cli 的 _CONFIG_KEY_MAP / MODEL_DICT 对齐
PROVIDERS = [
    {
        "id": "chatgptapi", "name": "OpenAI 兼容 / ChatGPT",
        "key_arg": "openai_key", "suggests": ["gpt-4o-mini", "gpt-4o", "gpt-3.5-turbo", "deepseek-chat", "qwen-plus"],
        "note": "任何 OpenAI 兼容接口（OpenAI / DeepSeek / 阿里百炼 / Ollama / one-api …），在 API Base 填写对应地址",
    },
    {"id": "claude", "name": "Anthropic Claude", "key_arg": "claude_key",
     "suggests": ["claude-3-5-sonnet-latest", "claude-3-haiku-20240307"], "note": ""},
    {"id": "gemini", "name": "Google Gemini (Flash)", "key_arg": "gemini_key",
     "suggests": ["gemini-1.5-flash", "gemini-2.0-flash"], "note": "模型名将作为 model_list 传入"},
    {"id": "geminipro", "name": "Google Gemini (Pro)", "key_arg": "gemini_key",
     "suggests": ["gemini-1.5-pro"], "note": "使用内置 Pro 模型列表"},
    {"id": "groq", "name": "Groq", "key_arg": "groq_key",
     "suggests": ["llama-3.3-70b-versatile", "mixtral-8x7b-32768"], "note": "模型名将作为 model_list 传入"},
    {"id": "xai", "name": "xAI Grok", "key_arg": "xai_key", "suggests": ["grok-2-latest"], "note": ""},
    {"id": "deepl", "name": "DeepL", "key_arg": "deepl_key", "suggests": [], "note": "无需模型名"},
    {"id": "deeplfree", "name": "DeepL Free", "key_arg": "deepl_key", "suggests": [], "note": "无需模型名与 Key"},
    {"id": "caiyun", "name": "彩云小译", "key_arg": "caiyun_key", "suggests": [], "note": ""},
    {"id": "google", "name": "Google Translate (免费)", "key_arg": "", "suggests": [], "note": "无需 Key，稳定性一般"},
    {"id": "tencentransmart", "name": "腾讯交互翻译", "key_arg": "", "suggests": [], "note": "无需 Key"},
    {"id": "customapi", "name": "自定义 API", "key_arg": "custom_api", "suggests": [],
     "note": "需自行实现翻译接口，Key 处填接口地址/凭证"},
]
PROVIDER_IDS = [p["id"] for p in PROVIDERS]


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------

def safe_book_path(name: str) -> Path:
    """把用户给的文件名限制在书库目录内，防止路径穿越。"""
    p = (BOOKS_DIR / Path(name).name).resolve()
    if not p.is_relative_to(BOOKS_DIR.resolve()):
        raise HTTPException(400, "非法路径")
    return p


RICH_TAG = re.compile(r"\[/?[a-zA-Z0-9_ #:;.,()\-]*\]")
TQDM_RE = re.compile(
    r"(\d+)%\|[^|]*\|\s*(\d+)/(\d+)\s*\[(?P<elapsed>[^\],]*)(?:,\s*(?P<rate>[^\]]*))?\]"
)


def strip_markup(s: str) -> str:
    return RICH_TAG.sub("", s)


def bin_path_for(book: Path) -> Path:
    return book.parent / f".{book.stem}.temp.bin"


def read_bin_count(book: Path) -> Optional[int]:
    bp = bin_path_for(book)
    if not bp.exists():
        return None
    try:
        suffix = book.suffix.lower()
        if suffix in (".txt", ".srt"):
            text = bp.read_text(encoding="utf-8")
            return len(text.splitlines() if suffix == ".txt" else text.split("===")) if text else 0
        with open(bp, "rb") as f:
            return len(pickle.load(f))
    except Exception:
        return None


def read_terms_count(book: Path) -> Optional[int]:
    """该书术语条数；无术语文件时 None（损坏文件由 load_terms 容错为 0 条）。"""
    tp = terms_path_for(book)
    if not tp.exists():
        return None
    return len(load_terms(tp))


def count_epub_paragraphs(book: Path, tags: str = "p") -> int:
    """与 EPUBBookLoader 相同的统计口径：各 ITEM_DOCUMENT 中 findAll(tags) 的数量和。"""
    from bs4 import BeautifulSoup as bs
    from ebooklib import ITEM_DOCUMENT, epub

    try:
        b = epub.read_epub(str(book), options={"ignore_ncx": True})
    except Exception:
        b = epub.read_epub(str(book))
    tag_list = tags.split(",")
    return sum(
        len(bs(i.content, "html.parser").findAll(tag_list))
        for i in b.get_items_of_type(ITEM_DOCUMENT)
    )


def parse_epub(book: Path) -> dict:
    """解析 epub：元数据 + 目录树 + 章节（供章节选择/排除）。"""
    from bs4 import BeautifulSoup as bs
    from ebooklib import ITEM_DOCUMENT, epub

    try:
        b = epub.read_epub(str(book), options={"ignore_ncx": True})
    except Exception:
        b = epub.read_epub(str(book))

    def meta(name: str) -> str:
        v = b.get_metadata("DC", name)
        return v[0][0] if v else ""

    def walk(entries: list) -> list:
        out = []
        for e in entries:
            if isinstance(e, tuple):  # (Section, children)
                sec, children = e
                out.append({"title": sec.title, "href": sec.href, "children": walk(children)})
            else:
                out.append({"title": e.title, "href": e.href, "children": []})
        return out

    chapters = []
    for i in b.get_items_of_type(ITEM_DOCUMENT):
        soup = bs(i.content, "html.parser")
        title_tag = soup.find("title")
        h_tag = soup.find(re.compile(r"^h[1-3]$"))
        chapters.append({
            "file_name": i.file_name,
            "title": (h_tag.get_text(strip=True) if h_tag else "")
                     or (title_tag.get_text(strip=True) if title_tag else "")
                     or i.file_name,
            "paragraphs": len(soup.findAll("p")),
        })

    return {
        "title": meta("title") or book.stem,
        "author": meta("creator"),
        "language": meta("language"),
        "toc": walk(b.toc),
        "chapters": chapters,
        "paragraphs": sum(c["paragraphs"] for c in chapters),
    }


def mask_key(key: str) -> str:
    if not key:
        return ""
    return "****" + key[-4:] if len(key) > 4 else "****"


def load_json(path: Path, default: Any) -> Any:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path: Path, data: Any) -> None:
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    tmp.replace(path)


# ---------------------------------------------------------------------------
# 任务管理器：子进程 + 日志广播 + 进度
# ---------------------------------------------------------------------------

class TaskEvent:
    def __init__(self, type_: str, **data: Any):
        self.payload = {"type": type_, "ts": time.time(), **data}


class TaskManager:
    def __init__(self) -> None:
        self.state = "idle"  # idle | running | stopping | completed | failed
        self.proc: Optional[subprocess.Popen] = None
        self.pid: Optional[int] = None
        self.book: Optional[str] = None
        self.book_name: Optional[str] = None
        self.resume_used = False
        self.is_preview = False
        self.started_at: Optional[float] = None
        self.finished_at: Optional[float] = None
        self.total: Optional[int] = None
        self.done = 0
        self.rate: Optional[float] = None          # it/s，来自 tqdm
        self.eta: Optional[str] = None
        self.logs: deque[str] = deque(maxlen=3000)
        self.subscribers: set[asyncio.Queue] = set()
        self.history: deque[dict] = deque(maxlen=240)  # 进度采样，前端画 sparkline
        self.started_by_scheduler = False
        self.stop_requested = False
        self._reader_task: Optional[asyncio.Task] = None
        self.exit_code: Optional[int] = None
        self._pbar_seen: set[str] = set()

    # ---- 广播 ----
    def emit(self, type_: str, **data: Any) -> None:
        ev = TaskEvent(type_, **data)
        for q in list(self.subscribers):
            try:
                q.put_nowait(ev.payload)
            except asyncio.QueueFull:
                pass

    def push_log(self, line: str) -> None:
        line = strip_markup(line).rstrip()
        if not line:
            return
        self.logs.append(line)
        self.emit("log", line=line)

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=5000)
        self.subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self.subscribers.discard(q)

    # ---- 命令构建 ----
    @staticmethod
    def build_command(payload: dict, resume: bool) -> tuple[list[str], Path]:
        """生成 (命令行, 临时config路径)。密钥走临时 config，避免出现在进程参数里。"""
        # UI 已简化为 OpenAI 兼容路线：provider 固定为 chatgptapi，
        # 模型身份由 api_base + model_name 决定（payload 中的 provider 字段被忽略）。
        model_name = (payload.get("model_name") or "").strip()

        api_base = (payload.get("api_base") or "").strip()
        cfg: dict[str, Any] = {
            "model": "chatgptapi",
            "api_base": api_base or "https://api.openai.com/v1",
        }
        if payload.get("api_key") or api_base:
            cfg["api_key"] = payload.get("api_key") or "local"
        if model_name:
            cfg["model_name"] = model_name
        if payload.get("language"):
            cfg["language"] = payload["language"]
        if payload.get("temperature") is not None:
            cfg["temperature"] = float(payload["temperature"])
        cfg["translation_profile"] = payload.get("translation_profile") or "standard"
        cfg["max_segment_chars"] = max(0, int(payload.get("max_segment_chars") or 0))
        if payload.get("single_translate"):
            cfg["single_translate"] = True
        if payload.get("glossary"):
            cfg["glossary"] = True
        if payload.get("glossary_refresh"):
            cfg["glossary_refresh"] = True
        if payload.get("translation_first"):
            cfg["translation_first"] = True
        if payload.get("use_context"):
            cfg["use_context"] = True
        if payload.get("prompt"):
            cfg["prompt"] = payload["prompt"]
        if payload.get("test"):
            cfg["test"] = True
            cfg["test_num"] = int(payload.get("test_num") or 10)
        if payload.get("proxy"):
            cfg["proxy"] = payload["proxy"]
        if payload.get("accumulated_num"):
            cfg["accumulated_num"] = int(payload["accumulated_num"])

        cfg_path = RUNS_DIR / "task_config.json"
        save_json(cfg_path, cfg)
        if not IS_WINDOWS:  # 临时配置含 API Key，POSIX 下收紧权限
            os.chmod(cfg_path, 0o600)

        cmd = [sys.executable, "-u", str(PROJECT_ROOT / "make_book.py"),
               "--config", str(cfg_path),
               "--book_name", payload["book"],
               "--api_base", cfg["api_base"]]
        if resume:
            cmd.append("--resume")
        if payload.get("translate_tags"):
            cmd += ["--translate-tags", payload["translate_tags"]]
        if payload.get("translation_style"):
            cmd += ["--translation_style", payload["translation_style"]]
        if payload.get("context_paragraph_limit"):
            cmd += ["--context_paragraph_limit", str(payload["context_paragraph_limit"])]
        if payload.get("only_filelist"):
            cmd += ["--only_filelist", payload["only_filelist"]]
        if payload.get("exclude_filelist"):
            cmd += ["--exclude_filelist", payload["exclude_filelist"]]
        return cmd, cfg_path

    # ---- 启动 / 停止 ----
    async def start(self, payload: dict, resume: Optional[bool] = None,
                    on_complete: Optional[Callable[[], None]] = None) -> dict:
        if self.state in ("running", "stopping"):
            raise HTTPException(409, "已有任务在运行")
        book = safe_book_path(payload["book"])
        if not book.is_file() or book.suffix.lower().lstrip(".") not in SUPPORTED_EXT:
            raise HTTPException(404, f"书籍不存在: {payload['book']}")

        if resume is None:
            resume = bin_path_for(book).exists() and read_bin_count(book)
        # 已生成成品时不再续译
        out = book.parent / f"{book.stem}_bilingual{book.suffix.lower()}"
        if resume and out.exists() and on_complete is None:
            resume = False

        preview_dir = None
        input_book = book
        if payload.get("test"):
            preview_dir = tempfile.TemporaryDirectory(prefix=".preview-", dir=BOOKS_DIR)
            input_book = Path(preview_dir.name).resolve() / book.name
            shutil.copyfile(book, input_book)
            resume = False

        cmd, _ = self.build_command({**payload, "book": str(input_book)}, resume)

        # 预估段落总数（epub 精确统计；txt/srt 依赖 tqdm 回填 total）
        self.total = None
        if book.suffix.lower() == ".epub":
            try:
                self.total = count_epub_paragraphs(book, payload.get("translate_tags") or "p")
            except Exception:
                self.total = None

        self.book = str(book)
        self.book_name = book.name
        self.resume_used = bool(resume)
        self.is_preview = preview_dir is not None
        self.done = read_bin_count(book) if resume else 0
        self.rate = None
        self.eta = None
        self.exit_code = None
        self.started_at = time.time()
        self.finished_at = None
        self.history.clear()
        self.logs.clear()
        self._pbar_seen.clear()
        self.started_by_scheduler = on_complete is not None
        self.stop_requested = False
        self.state = "running"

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

        self.push_log(f"[webui] 启动任务: {'续译' if resume else '新翻译'} {book.name}")
        self.push_log("[webui] " + " ".join(
            "<KEY>" if a == payload.get("api_key") else a for a in cmd))
        try:
            self.proc = subprocess.Popen(cmd, **kwargs)
        except OSError:
            self.state = "failed"
            self.finished_at = time.time()
            raise
        self.pid = self.proc.pid
        self._reader_task = asyncio.get_running_loop().create_task(self._reader(on_complete, input_book, book, preview_dir))
        save_json(LAST_TASK_PATH, {k: v for k, v in payload.items() if k != "api_key"})
        self.emit("status", **self.status())
        return self.status()

    async def _reader(
        self, on_complete: Optional[Callable[[], None]], input_book: Path,
        book: Path, preview_dir: Optional[tempfile.TemporaryDirectory],
    ) -> None:
        assert self.proc and self.proc.stdout
        loop = asyncio.get_running_loop()
        try:
            while True:
                line = await loop.run_in_executor(None, self.proc.stdout.readline)
                if line == "":
                    break
                self._ingest(line)
        finally:
            code = await loop.run_in_executor(None, self.proc.wait)
            if preview_dir is not None:
                try:
                    if code == 0 and not self.stop_requested:
                        result = input_book.with_name(f"{input_book.stem}_bilingual{input_book.suffix.lower()}")
                        result.replace(book.with_name(f"{book.stem}_bilingual_preview{book.suffix.lower()}"))
                except OSError as exc:
                    self.push_log(f"[webui] 试译导出失败：{exc}")
                    code = 1
                finally:
                    preview_dir.cleanup()
            self.exit_code = code
            self.finished_at = time.time()
            done = read_bin_count(book) if preview_dir is None else None
            if done is not None:
                self.done = done if self.stop_requested or code != 0 else max(self.done, done)
            if self.stop_requested:
                # 用户/调度器主动停止：无论退出码如何都视为正常停止
                self.state = "idle"
                self.push_log("[webui] ■ 试译已停止" if preview_dir is not None
                              else f"[webui] ■ 已停止，已保存 {done or 0} 段进度")
            elif code == 0:
                self.state = "completed"
                self.push_log("[webui] ✓ 任务完成")
                if on_complete is not None:
                    on_complete()
            else:
                self.state = "failed"
                self.push_log(f"[webui] ✗ 任务异常退出 (code={code})")
            self._sample()
            self.emit("status", **self.status())

    def _ingest(self, line: str) -> None:
        m = TQDM_RE.search(line)
        if m:
            pct, cur, total = int(m.group(1)), int(m.group(2)), int(m.group(3))
            self.total = total or self.total
            self.done = max(self.done, cur)
            rate_raw = (m.group("rate") or "").strip()
            rm = re.match(r"([\d.]+)(it/s|s/it)", rate_raw)
            if rm:
                v = float(rm.group(1))
                self.rate = v if rm.group(2) == "it/s" else (1 / v if v else None)
            # tqdm 行太吵，只保留里程碑进度
            if pct % 10 == 0 and f"webui:pbar:{pct}" not in self._pbar_seen:
                self._pbar_seen.add(f"webui:pbar:{pct}")
                self.push_log(f"[进度] {pct}%  ({cur}/{total})")
        else:
            self.push_log(line)
        self._sample()

    def _sample(self) -> None:
        if self.total:
            pct = round(self.done / self.total * 100, 1)
            self.history.append({"t": time.time(), "done": self.done, "pct": pct})
            if self.rate and self.rate > 0 and self.done < self.total:
                secs = (self.total - self.done) / self.rate
                self.eta = str(timedelta(seconds=int(secs))).rjust(8, "0")
            self.emit("progress", done=self.done, total=self.total, pct=pct,
                      rate=self.rate, eta=self.eta,
                      speed=self._speed())

    def _speed(self) -> Optional[float]:
        """近 60 秒实测速度（段/分钟），比 tqdm 瞬时值更稳。"""
        now = time.time()
        pts = [p for p in self.history if now - p["t"] <= 60]
        if len(pts) >= 2:
            dt = pts[-1]["t"] - pts[0]["t"]
            if dt > 5:
                return round((pts[-1]["done"] - pts[0]["done"]) / dt * 60, 1)
        return None

    async def stop(self) -> dict:
        if self.state != "running" or not self.proc:
            return self.status()
        self.state = "stopping"
        self.stop_requested = True
        self.emit("status", **self.status())
        self.push_log("[webui] 正在停止：发送中断信号，进度将自动保存 (.bin)…")
        loop = asyncio.get_running_loop()
        try:
            if IS_WINDOWS:
                self.proc.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                self.proc.send_signal(signal.SIGINT)
        except Exception:
            self.proc.terminate()

        async def _wait() -> None:
            await loop.run_in_executor(None, self.proc.wait)

        try:
            await asyncio.wait_for(_wait(), timeout=12)
        except asyncio.TimeoutError:
            self.push_log("[webui] 优雅停止超时，强制结束进程（最多丢失最近 20 段进度）")
            self.proc.terminate()
            try:
                await asyncio.wait_for(_wait(), timeout=5)
            except asyncio.TimeoutError:
                self.proc.kill()
        return self.status()

    def status(self) -> dict:
        done = self.done
        if self.book and self.state in ("running", "stopping") and not self.is_preview:
            b = read_bin_count(Path(self.book))
            if b is not None:
                self.done = done = max(done, b)
        pct = round(done / self.total * 100, 1) if self.total else None
        return {
            "state": self.state, "pid": self.pid, "book": self.book_name,
            "resume_used": self.resume_used,
            "started_at": self.started_at, "finished_at": self.finished_at,
            "done": done, "total": self.total, "pct": pct,
            "rate": self.rate, "speed": self._speed(), "eta": self.eta,
            "exit_code": self.exit_code,
            "started_by_scheduler": self.started_by_scheduler,
        }


TASK = TaskManager()


# ---------------------------------------------------------------------------
# 定时计划：每日时间窗口（支持跨天），窗口内自动运行/续译，窗口外自动暂停
# ---------------------------------------------------------------------------

class ScheduleManager:
    def __init__(self) -> None:
        data = load_json(SCHEDULE_PATH, {})
        self.enabled: bool = bool(data.get("enabled"))
        self.start_hm: str = data.get("start", "23:00")
        self.end_hm: str = data.get("end", "07:00")
        self.auto_resume: bool = data.get("auto_resume", True)
        self.task: dict = data.get("task", {})
        self.completed: bool = bool(data.get("completed"))
        self.attempted_window: Optional[str] = None
        self.revision = 0
        self.events: deque[str] = deque(maxlen=200)
        self._loop: Optional[asyncio.Task] = None

    # ---- 持久化 ----
    def save(self) -> None:
        save_json(SCHEDULE_PATH, {
            "enabled": self.enabled, "start": self.start_hm, "end": self.end_hm,
            "auto_resume": self.auto_resume, "task": self.task,
            "completed": self.completed,
        })

    def log(self, msg: str) -> None:
        line = f"{now_str()}  {msg}"
        self.events.append(line)

    # ---- 时间窗口 ----
    @staticmethod
    def _to_min(hm: str) -> int:
        h, m = hm.split(":")
        return int(h) * 60 + int(m)

    def in_window(self, dt: Optional[datetime] = None) -> bool:
        dt = dt or datetime.now()
        cur = dt.hour * 60 + dt.minute
        s, e = self._to_min(self.start_hm), self._to_min(self.end_hm)
        if s == e:
            return False
        if s < e:
            return s <= cur < e
        return cur >= s or cur < e  # 跨天

    def next_edge(self, now: Optional[datetime] = None) -> tuple[str, datetime]:
        """返回 (动作, 发生时刻)：窗口内 → ('stop', 结束时刻)；窗口外 → ('start', 开始时刻)。"""
        now = now or datetime.now()
        s, e = self._to_min(self.start_hm), self._to_min(self.end_hm)
        today = now.replace(hour=0, minute=0, second=0, microsecond=0)

        def at(day_offset: int, minutes: int) -> datetime:
            return today + timedelta(days=day_offset, minutes=minutes)

        if self.in_window(now):
            return ("stop", at(1 if s > e and now.hour * 60 + now.minute >= s else 0, e))
        candidates = [at(0, s), at(1, s)]
        start_at = next(c for c in candidates if c > now)
        return ("start", start_at)

    # ---- 主循环 ----
    async def run(self) -> None:
        self.log("调度器已启动")
        while True:
            await asyncio.sleep(15)
            try:
                await self.tick()
            except Exception as exc:  # 调度器自身错误不应致命
                self.log(f"调度器错误: {exc}")

    async def tick(self) -> None:
        now = datetime.now()
        in_win = self.enabled and self.in_window(now)
        if TASK.state == "running" and TASK.started_by_scheduler and not in_win:
            self.log("已离开运行窗口或停用计划，正在暂停任务")
            await TASK.stop()
            return
        if not in_win or not self.task.get("book") or self.completed:
            return
        if TASK.state in ("running", "stopping"):
            return

        start = self._to_min(self.start_hm)
        window_day = now.date()
        if now.hour * 60 + now.minute < start:
            window_day -= timedelta(days=1)
        window = window_day.isoformat()
        if self.attempted_window == window:
            return

        self.attempted_window = window
        revision = self.revision

        def complete() -> None:
            if self.revision == revision:
                self.completed = True
                self.save()
                self.log("计划任务已完成")

        self.log(f"进入运行窗口 {self.start_hm}-{self.end_hm}，自动启动任务")
        try:
            book = safe_book_path(self.task["book"])
            config = load_json(CONFIG_PATH, {})
            base = self.task.get("api_base", config.get("api_base", ""))
            same_base = (base or "").rstrip("/") == (config.get("api_base") or "").rstrip("/")
            payload = {
                "model_name": config.get("model_name"),
                **self.task, "api_base": base,
                "api_key": config.get("api_key", "") if same_base else "",
            }
            resume = self.auto_resume and read_bin_count(book)
            await TASK.start(payload, resume=bool(resume), on_complete=complete)
        except Exception as exc:
            self.log(f"自动启动失败，下个运行窗口重试：{exc}")

    def status(self) -> dict:
        action, when = self.next_edge()
        countdown = max(0, int((when - datetime.now()).total_seconds()))
        return {
            "enabled": self.enabled, "start": self.start_hm, "end": self.end_hm,
            "auto_resume": self.auto_resume, "has_task": bool(self.task.get("book")),
            "completed": self.completed,
            "task_book": Path(self.task["book"]).name if self.task.get("book") else None,
            "in_window": self.in_window(),
            "next_action": action, "next_at": when.isoformat(timespec="seconds"),
            "countdown": countdown,
            "events": list(self.events)[-50:],
        }


SCHEDULER = ScheduleManager()


# ---------------------------------------------------------------------------
# FastAPI 应用
# ---------------------------------------------------------------------------

app = FastAPI(title="Bilingual Book Maker WebUI", version="1.0.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


@app.on_event("startup")
async def _startup() -> None:
    SCHEDULER._loop = asyncio.get_running_loop().create_task(SCHEDULER.run())


# ---------------- 基础信息 ----------------

@app.on_event("shutdown")
async def _shutdown() -> None:
    if SCHEDULER._loop is not None:
        SCHEDULER._loop.cancel()
    await TASK.stop()
    if TASK._reader_task is not None:
        await TASK._reader_task


@app.get("/api/info")
async def info() -> dict:
    return {
        "version": "1.0.0", "books_dir": str(BOOKS_DIR),
        "providers": PROVIDERS,
        "python": sys.version.split()[0],
        "time": now_str(),
    }


@app.get("/api/languages")
async def languages() -> list[dict]:
    # 常用语言置顶
    pinned = ["zh-hans", "zh-hant", "en", "ja", "ko", "de", "fr", "es", "ru"]
    rows = [{"code": c, "name": n} for c, n in LANGUAGES.items()]
    rows.sort(key=lambda r: (r["code"] not in pinned,
                             pinned.index(r["code"]) if r["code"] in pinned else 99,
                             r["code"]))
    return rows


# ---------------- 书库 ----------------

def book_row(p: Path) -> dict:
    out = p.parent / f"{p.stem}_bilingual{p.suffix.lower()}"
    tmp = p.parent / f"{p.stem}_bilingual_temp{p.suffix.lower()}"
    bin_done = read_bin_count(p)
    return {
        "name": p.name, "type": p.suffix.lower().lstrip("."),
        "size": p.stat().st_size, "mtime": p.stat().st_mtime,
        "has_bilingual": out.exists(), "has_temp": tmp.exists(),
        "has_preview": p.with_name(f"{p.stem}_bilingual_preview{p.suffix.lower()}").is_file(),
        "bin_done": bin_done,
        "terms_count": read_terms_count(p),
    }


@app.get("/api/books")
async def list_books() -> list[dict]:
    rows = [book_row(p) for p in BOOKS_DIR.iterdir()
            if p.is_file() and p.suffix.lower().lstrip(".") in SUPPORTED_EXT
            and not p.stem.endswith(("_bilingual", "_bilingual_temp", "_bilingual_preview"))]
    rows.sort(key=lambda r: -r["mtime"])
    return rows


@app.post("/api/books/upload")
async def upload_book(file: UploadFile = File(...)) -> dict:
    ext = Path(file.filename or "").suffix.lower().lstrip(".")
    if ext not in SUPPORTED_EXT:
        raise HTTPException(400, f"仅支持 {', '.join(sorted(SUPPORTED_EXT))}")
    dest = safe_book_path(file.filename)
    if _task_targets(dest):
        raise HTTPException(409, "该书正在翻译中")
    with open(dest, "wb") as f:
        shutil.copyfileobj(file.file, f)
    return book_row(dest)


@app.delete("/api/books")
async def delete_book(name: str) -> dict:
    p = safe_book_path(name)
    if not p.exists():
        raise HTTPException(404, "文件不存在")
    if _task_targets(p):
        raise HTTPException(409, "该书正在翻译中")
    p.unlink()
    for side in (bin_path_for(p),
                 terms_path_for(p),
                 p.parent / f"{p.stem}_bilingual{p.suffix.lower()}",
                 p.parent / f"{p.stem}_bilingual_temp{p.suffix.lower()}",
                 p.parent / f"{p.stem}_bilingual_preview{p.suffix.lower()}"):
        if side.exists():
            side.unlink()
    return {"ok": True}


@app.get("/api/books/toc")
async def book_toc(name: str) -> dict:
    p = safe_book_path(name)
    if not p.exists():
        raise HTTPException(404, "文件不存在")
    if p.suffix.lower() != ".epub":
        return {"title": p.stem, "toc": [], "chapters": [], "paragraphs": None,
                "note": "txt/srt 无目录结构"}
    try:
        return parse_epub(p)
    except Exception as exc:
        raise HTTPException(500, f"解析 epub 失败: {exc}")


@app.get("/api/books/read")
def read_translation(name: str, preview: bool = False, chapter: Optional[str] = None) -> dict:
    from bs4 import BeautifulSoup
    from ebooklib import epub

    source = safe_book_path(name)
    if source.suffix.lower() != ".epub":
        raise HTTPException(400, "网页阅读支持 EPUB")
    edition = "_bilingual_preview" if preview else "_bilingual"
    output = safe_book_path(f"{source.stem}{edition}.epub")
    if not output.is_file():
        raise HTTPException(404, "没有可阅读的译本")
    try:
        book = epub.read_epub(output, options={"ignore_ncx": True})
    except Exception as exc:
        raise HTTPException(422, "无法读取此 EPUB") from exc

    items = {}
    for item_id, _ in book.spine:
        item = book.get_item_with_id(item_id)
        if isinstance(item, epub.EpubHtml) and not isinstance(item, epub.EpubNav):
            items[item.file_name] = item
    if not items:
        raise HTTPException(422, "译本没有可阅读的章节")
    chapter = chapter or next(iter(items))
    if chapter not in items:
        raise HTTPException(404, "章节不存在")

    soup = BeautifulSoup(items[chapter].content, "html.parser")
    blocks = [
        {"heading": tag.name.startswith("h"), "text": tag.get_text().strip()}
        for tag in soup.select("h1, h2, h3, h4, h5, h6, p")
        if tag.get_text().strip()
    ]
    return {
        "chapter": chapter,
        "chapters": [{"value": name, "title": item.title or name} for name, item in items.items()],
        "blocks": blocks,
    }


# ---------------- 术语库 ----------------

@app.get("/api/books/terms")
async def get_book_terms(name: str) -> dict:
    """读取该书术语库；无术语文件时 exists=false、count=0、terms=[]。"""
    p = safe_book_path(name)
    if not p.exists():
        raise HTTPException(404, "文件不存在")
    tp = terms_path_for(p)
    if not tp.exists():
        return {"exists": False, "count": 0, "updated_at": None, "terms": []}
    raw = load_json(tp, {})
    rows = []
    for t in load_terms(tp):
        row = {"src": t.get("src", ""), "dst": t.get("dst", "")}
        if t.get("note"):
            row["note"] = t["note"]
        rows.append(row)
    return {
        "exists": True,
        "count": len(rows),
        "updated_at": raw.get("updated_at") if isinstance(raw, dict) else None,
        "terms": rows,
    }


@app.put("/api/books/terms")
async def put_book_terms(body: dict) -> dict:
    """整体替换该书术语库（校验：src/dst 非空且 ≤200 字符，总数 ≤2000）。"""
    name = str(body.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "缺少书籍名 name")
    p = safe_book_path(name)
    if not p.exists():
        raise HTTPException(404, "文件不存在")
    terms = body.get("terms")
    if not isinstance(terms, list):
        raise HTTPException(400, "terms 必须是数组")
    if len(terms) > 2000:
        raise HTTPException(400, "术语条数不能超过 2000")
    cleaned = []
    for i, t in enumerate(terms):
        if not isinstance(t, dict):
            raise HTTPException(400, f"第 {i + 1} 条术语格式无效（应为含 src/dst 的对象）")
        src = str(t.get("src") or "").strip()
        dst = str(t.get("dst") or "").strip()
        if not src or not dst:
            raise HTTPException(400, f"第 {i + 1} 条术语的原文或译文为空")
        if len(src) > 200 or len(dst) > 200:
            raise HTTPException(400, f"第 {i + 1} 条术语的原文或译文超过 200 字符")
        row = {"src": src, "dst": dst}
        note = str(t.get("note") or "").strip()
        if note:
            row["note"] = note
        cleaned.append(row)
    tp = terms_path_for(p)
    source = "prescan+manual" if tp.exists() else "manual"
    # 目标语言沿用 config.json 里的设置（存的是语言代码，映射为可读语言名）
    lang_code = str(load_json(CONFIG_PATH, {}).get("language") or "zh-hans")
    save_terms(tp, p.name, LANGUAGES.get(lang_code, lang_code), cleaned, source)
    return {"ok": True, "count": len(cleaned)}


@app.delete("/api/books/terms")
async def delete_book_terms(name: str) -> dict:
    """删除该书术语库（不存在也算成功）。"""
    p = safe_book_path(name)
    tp = terms_path_for(p)
    if tp.exists():
        tp.unlink()
    return {"ok": True}


# ---------------- 配置 ----------------

@app.get("/api/config")
async def get_config() -> dict:
    cfg = load_json(CONFIG_PATH, {})
    out = dict(cfg)
    out["api_key"] = mask_key(cfg.get("api_key", ""))
    out["api_key_set"] = bool(cfg.get("api_key"))
    return out


@app.put("/api/config")
async def put_config(cfg: dict) -> dict:
    cur = load_json(CONFIG_PATH, {})
    key = cfg.get("api_key", "")
    if key and not key.startswith("****"):
        cur["api_key"] = key
    elif key == "":
        cur.pop("api_key", None)
    # **** 开头的掩码值 → 保持原密钥不变
    for k, v in cfg.items():
        if k == "api_key":
            continue
        if v is None or v == "":
            cur.pop(k, None)
        else:
            cur[k] = v
    save_json(CONFIG_PATH, cur)
    return {"ok": True, **await get_config()}


# ---------------- 任务 ----------------

class StartPayload(BaseModel):
    model_config = {"protected_namespaces": ()}  # 允许 model_name 字段

    book: str
    provider: Optional[str] = "chatgptapi"  # 已弃用：UI 固定 OpenAI 兼容路线，仅兼容旧数据
    model_name: Optional[str] = ""
    api_key: Optional[str] = ""
    api_base: Optional[str] = ""
    language: str = "zh-hans"
    temperature: Optional[float] = 1.0
    translation_profile: str = "standard"
    max_segment_chars: int = 320
    single_translate: bool = False
    glossary: bool = False
    glossary_refresh: bool = False
    translation_first: bool = False
    use_context: bool = False
    context_paragraph_limit: Optional[int] = 0
    prompt: Optional[str] = ""
    translate_tags: Optional[str] = "p"
    translation_style: Optional[str] = ""
    test: bool = False
    test_num: Optional[int] = 10
    proxy: Optional[str] = ""
    accumulated_num: Optional[int] = 1
    only_filelist: Optional[str] = ""
    exclude_filelist: Optional[str] = ""
    resume: Optional[bool] = None


@app.post("/api/task/start")
async def task_start(p: StartPayload) -> dict:
    if p.translation_profile not in {"standard", "hymt_fast", "hymt_literary"}:
        raise HTTPException(400, "未知的翻译档位")
    if not 0 <= p.max_segment_chars <= 5000:
        raise HTTPException(400, "智能分段长度应在 0 到 5000 之间")
    payload = p.model_dump()
    payload["provider"] = "chatgptapi"  # 忽略入参 provider，固定 OpenAI 兼容路线
    # api_key 传掩码时回落到 config.json
    if (payload["api_key"] or "").startswith("****"):
        payload["api_key"] = load_json(CONFIG_PATH, {}).get("api_key", "")
    return await TASK.start(payload, resume=p.resume)


@app.post("/api/task/stop")
async def task_stop() -> dict:
    return await TASK.stop()


@app.get("/api/task/status")
async def task_status() -> dict:
    return TASK.status()


@app.get("/api/task/logs")
async def task_logs(limit: int = 300) -> dict:
    return {"lines": list(TASK.logs)[-limit:]}


@app.get("/api/task/history")
async def task_history() -> dict:
    return {"points": list(TASK.history)}


@app.get("/api/task/stream")
async def task_stream() -> Any:
    """SSE：实时日志 + 进度 + 状态。"""
    from fastapi.responses import StreamingResponse

    q = TASK.subscribe()

    async def gen():
        try:
            yield f"event: hello\ndata: {json.dumps(TASK.status())}\n\n"
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=15)
                    yield f"event: {ev['type']}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            TASK.unsubscribe(q)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---------------- 定时计划 ----------------

class SchedulePayload(BaseModel):
    enabled: Optional[bool] = None
    start: Optional[str] = None
    end: Optional[str] = None
    auto_resume: Optional[bool] = None
    task: Optional[dict] = None


@app.get("/api/schedule")
async def get_schedule() -> dict:
    return SCHEDULER.status()


@app.put("/api/schedule")
async def put_schedule(p: SchedulePayload) -> dict:
    start = SCHEDULER.start_hm if p.start is None else p.start
    end = SCHEDULER.end_hm if p.end is None else p.end
    if any(not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value) for value in (start, end)):
        raise HTTPException(400, "时间格式应为 HH:MM")
    if start == end:
        raise HTTPException(400, "开始和结束时间必须不同")

    task = None
    if p.task is not None:
        try:
            task = StartPayload(**p.task).model_dump()
        except ValueError as exc:
            raise HTTPException(400, "任务参数无效") from exc
        book = safe_book_path(task["book"])
        if not book.is_file() or book.suffix.lower().lstrip(".") not in SUPPORTED_EXT:
            raise HTTPException(404, "书库中找不到此书")
        if task["test"]:
            raise HTTPException(400, "请选择正式翻译任务加入定时计划")
        task["book"] = book.name
        task.pop("api_key")
        task.pop("resume")

    SCHEDULER.start_hm = start
    SCHEDULER.end_hm = end
    if p.enabled is not None:
        if p.enabled and not SCHEDULER.enabled:
            SCHEDULER.attempted_window = None
        SCHEDULER.enabled = p.enabled
    if p.auto_resume is not None:
        SCHEDULER.auto_resume = p.auto_resume
    if task is not None:
        SCHEDULER.task = task
        SCHEDULER.completed = False
        SCHEDULER.attempted_window = None
        SCHEDULER.revision += 1
    SCHEDULER.save()
    SCHEDULER.log("计划已更新: "
                  f"{'启用' if SCHEDULER.enabled else '停用'} "
                  f"{SCHEDULER.start_hm} → {SCHEDULER.end_hm}")
    return SCHEDULER.status()


# ---------------- 连接测试 ----------------

class TestConnPayload(BaseModel):
    model_config = {"protected_namespaces": ()}

    api_key: str = ""
    api_base: Optional[str] = ""
    model_name: Optional[str] = ""
    language: str = "zh-hans"
    translation_profile: str = "standard"
    provider: Optional[str] = None  # 已弃用，仅兼容旧数据


@app.post("/api/test_connection")
async def test_connection(p: TestConnPayload) -> dict:
    """走 OpenAI 兼容路线（ChatGPTAPI 翻译器）试译一句话。"""
    if p.api_key.startswith("****"):
        p.api_key = load_json(CONFIG_PATH, {}).get("api_key", "")
    lang = LANGUAGES.get(p.language, p.language)

    def run() -> str:
        from book_maker.translator import ChatGPTAPI
        t = ChatGPTAPI(
            p.api_key or "test",
            lang,
            api_base=p.api_base or None,
            translation_profile=p.translation_profile,
        )
        if p.model_name:
            t.set_gpt35_models(ollama_model=p.model_name)
        return t.translate("Hello, this is a connection test. Reply briefly.")

    t0 = time.time()
    try:
        text = await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(None, run), 45)
        return {"ok": True, "text": (text or "")[:200], "ms": int((time.time() - t0) * 1000)}
    except asyncio.TimeoutError:
        return {"ok": False, "error": "请求超时 (45s)，请检查网络 / 代理 / API Base"}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:300]}"}


class FetchModelsPayload(BaseModel):
    model_config = {"protected_namespaces": ()}

    api_base: str = ""
    api_key: str = ""


@app.post("/api/models/fetch")
async def fetch_models(p: FetchModelsPayload) -> dict:
    """拉取 OpenAI 兼容接口的模型列表（GET {api_base}/models），供前端下拉选择。"""
    key = p.api_key
    if key.startswith("****"):
        key = load_json(CONFIG_PATH, {}).get("api_key", "")

    def run() -> list[str]:
        from openai import OpenAI
        client = OpenAI(api_key=key or "empty", base_url=p.api_base.strip() or None,
                        timeout=15, max_retries=0)
        resp = client.models.list()
        return sorted(m.id for m in resp.data)

    try:
        models = await asyncio.wait_for(
            asyncio.get_running_loop().run_in_executor(None, run), 20)
        return {"ok": True, "models": models}
    except asyncio.TimeoutError:
        return {"ok": False, "error": "请求超时 (20s)，请检查 API Base 与网络/代理"}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}


# ---------------- 成品下载 ----------------

@app.get("/api/outputs")
async def outputs() -> list[dict]:
    rows = []
    for p in BOOKS_DIR.iterdir():
        if p.is_file() and p.stem.endswith(("_bilingual", "_bilingual_temp", "_bilingual_preview")):
            rows.append({"name": p.name, "size": p.stat().st_size,
                         "mtime": p.stat().st_mtime,
                         "temp": p.stem.endswith("_bilingual_temp"),
                         "preview": p.stem.endswith("_bilingual_preview")})
    rows.sort(key=lambda r: -r["mtime"])
    return rows


# ---------------- 缓存清理 ----------------

def _cache_file_entry(f: Path) -> Optional[dict]:
    try:
        return {"name": f.name, "size": f.stat().st_size}
    except OSError:
        return None


def _cache_inventory() -> dict:
    """遍历书库，按书聚合缓存（续译 .bin / 术语 / _bilingual_temp 中间文件）。
    不含任何缓存文件的书不出现在清单里；books 按 total 降序。"""
    rows = []
    grand = 0
    for p in BOOKS_DIR.iterdir():
        if not (p.is_file() and p.suffix.lower().lstrip(".") in SUPPORTED_EXT
                and not p.stem.endswith("_bilingual")
                and not p.stem.endswith("_bilingual_temp")):
            continue  # 与 list_books 相同的扩展名过滤
        bin_e = _cache_file_entry(bin_path_for(p))
        terms_e = _cache_file_entry(terms_path_for(p))
        temp = [e for e in (_cache_file_entry(f) for f in
                            p.parent.glob(p.stem + "_bilingual_temp.*") if f.is_file())
                if e]
        total = ((bin_e["size"] if bin_e else 0)
                 + (terms_e["size"] if terms_e else 0)
                 + sum(t["size"] for t in temp))
        if total <= 0:
            continue
        grand += total
        rows.append({"name": p.name, "bin": bin_e, "terms": terms_e,
                     "temp": temp, "total": total})
    rows.sort(key=lambda r: -r["total"])
    return {"books": rows, "grand_total": grand}


def _task_targets(book: Path) -> bool:
    """运行中（或停止中）的任务是否正是这本书——此时不允许清它的缓存。"""
    if TASK.state not in ("running", "stopping"):
        return False
    return TASK.book == str(book.resolve()) or TASK.book_name == book.name


@app.get("/api/cache")
async def cache_inventory() -> dict:
    return _cache_inventory()


@app.delete("/api/cache")
async def clear_cache(name: Optional[str] = None, all: Optional[int] = None) -> dict:
    """清除缓存（bin/terms/temp；最终成品 _bilingual.* 永不删），返回最新同构清单。"""
    if all:
        targets = [BOOKS_DIR / row["name"] for row in _cache_inventory()["books"]]
    elif name:
        targets = [safe_book_path(name)]
    else:
        raise HTTPException(400, "请指定书名 name 或全部清除 all=1")
    if any(_task_targets(p) for p in targets):
        raise HTTPException(409, "该书正在翻译中，请先停止任务再清理缓存")
    for p in targets:
        for f in (bin_path_for(p), terms_path_for(p),
                  *p.parent.glob(p.stem + "_bilingual_temp.*")):
            if f.is_file():
                try:
                    f.unlink()
                except OSError:
                    pass
    return _cache_inventory()


@app.get("/api/download")
async def download(name: str) -> FileResponse:
    p = safe_book_path(name)
    if not p.exists():
        raise HTTPException(404, "文件不存在")
    return FileResponse(p, filename=p.name)


# ---------------- 文档处理子系统（/api/doc/*，纯追加集成）----------------

if doc_router is not None:
    # ★ 注册位置至关重要：必须在下面 DIST_DIR 块里的 /assets mount 与 SPA catch-all
    #   （``@app.get("/{full_path:path}``)）之前，否则 /api/doc/* 会被 catch-all 吞掉、
    #   返回 index.html 而不是 JSON。
    app.include_router(doc_router)


@app.on_event("startup")
async def _doc_startup() -> None:
    """清扫上次服务重启留下的孤儿文档任务（只改状态，绝不 reattach 原进程）。"""
    if DOCTASK is None:
        return
    try:
        info = await asyncio.get_running_loop().run_in_executor(None, DOCTASK.recover)
        if info.get("scanned"):
            print(f"[webui] 文档任务启动清扫：{info}")
    except Exception as exc:  # noqa: BLE001 - 清扫失败不能挡住服务启动
        print(f"[webui] 文档任务启动清扫失败：{exc}")


# ---------------- 前端静态托管 ----------------

if DIST_DIR.exists():
    app.mount("/assets", StaticFiles(directory=DIST_DIR / "assets", check_dir=False), name="assets")

    @app.get("/{full_path:path}")
    async def spa(full_path: str) -> Any:
        target = (DIST_DIR / full_path).resolve()
        if full_path and str(target).startswith(str(DIST_DIR)) and target.is_file():
            return FileResponse(target)
        return FileResponse(DIST_DIR / "index.html")
else:
    @app.get("/")
    async def root() -> JSONResponse:
        return JSONResponse({"hint": "前端尚未构建：cd webui/frontend && npm install && npm run build"})


if __name__ == "__main__":
    import uvicorn

    print(f"""
╔══════════════════════════════════════════════════════╗
║   译书坊 · Bilingual Book Maker WebUI                ║
║   http://{HOST}:{PORT}                              ║
║   书库目录: {str(BOOKS_DIR)[:40]:<40} ║
╚══════════════════════════════════════════════════════╝""")
    uvicorn.run(app, host=HOST, port=PORT, log_level="warning")
