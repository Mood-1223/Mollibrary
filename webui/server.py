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
import time
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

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
    if not str(p).startswith(str(BOOKS_DIR.resolve())):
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
        with open(bp, "rb") as f:
            return len(pickle.load(f))
    except Exception:
        return None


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

        cfg: dict[str, Any] = {"model": "chatgptapi"}
        if payload.get("api_key"):
            cfg["api_key"] = payload["api_key"]
        if payload.get("api_base"):
            cfg["api_base"] = payload["api_base"].strip()
        if model_name:
            cfg["model_name"] = model_name
        if payload.get("language"):
            cfg["language"] = payload["language"]
        if payload.get("temperature") is not None:
            cfg["temperature"] = float(payload["temperature"])
        if payload.get("single_translate"):
            cfg["single_translate"] = True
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
               "--book_name", payload["book"]]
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
                    by_scheduler: bool = False) -> dict:
        if self.state == "running":
            raise HTTPException(409, "已有任务在运行")
        book = Path(payload["book"]).resolve()
        if not book.exists():
            raise HTTPException(404, f"书籍不存在: {payload['book']}")

        if resume is None:
            resume = bin_path_for(book).exists() and read_bin_count(book)
        # 已生成成品时不再续译
        out = book.parent / f"{book.stem}_bilingual{book.suffix}"
        if resume and out.exists():
            resume = False

        cmd, _ = self.build_command(payload, resume)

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
        self.done = read_bin_count(book) if resume else 0
        self.rate = None
        self.eta = None
        self.exit_code = None
        self.started_at = time.time()
        self.finished_at = None
        self.history.clear()
        self.logs.clear()
        self._pbar_seen.clear()
        self.started_by_scheduler = by_scheduler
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
        self.proc = subprocess.Popen(cmd, **kwargs)
        self.pid = self.proc.pid
        save_json(LAST_TASK_PATH, payload)
        self.emit("status", **self.status())
        self._reader_task = asyncio.get_running_loop().create_task(self._reader())
        return self.status()

    async def _reader(self) -> None:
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
            self.exit_code = code
            self.finished_at = time.time()
            done = read_bin_count(Path(self.book)) if self.book else None
            if done is not None:
                self.done = done
            if self.stop_requested:
                # 用户/调度器主动停止：无论退出码如何都视为正常停止
                self.state = "idle"
                self.push_log(f"[webui] ■ 已停止，断点保存在 {bin_path_for(Path(self.book)).name}（已完成 {self.done} 段）")
            elif code == 0:
                self.state = "completed"
                self.push_log("[webui] ✓ 任务完成")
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
        if self.state not in ("running", "stopping") or not self.proc:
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
        if self.book and self.state in ("running", "stopping"):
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
        self.events: deque[str] = deque(maxlen=200)
        self._loop: Optional[asyncio.Task] = None

    # ---- 持久化 ----
    def save(self) -> None:
        save_json(SCHEDULE_PATH, {
            "enabled": self.enabled, "start": self.start_hm, "end": self.end_hm,
            "auto_resume": self.auto_resume, "task": self.task,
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

    def next_edge(self) -> tuple[str, datetime]:
        """返回 (动作, 发生时刻)：窗口内 → ('stop', 结束时刻)；窗口外 → ('start', 开始时刻)。"""
        now = datetime.now()
        s, e = self._to_min(self.start_hm), self._to_min(self.end_hm)
        today = now.replace(hour=0, minute=0, second=0, microsecond=0)

        def at(day_offset: int, minutes: int) -> datetime:
            return today + timedelta(days=day_offset, minutes=minutes)

        if self.in_window(now):
            return ("stop", at(1 if s >= e else 0, e))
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
        in_win = self.in_window()
        if not self.enabled:
            return
        if in_win and TASK.state not in ("running", "stopping"):
            if not self.task.get("book"):
                return
            if TASK.state == "completed":
                return  # 本轮已完成
            self.log(f"进入运行窗口 {self.start_hm}-{self.end_hm}，自动启动任务")
            try:
                resume = self.auto_resume and read_bin_count(Path(self.task["book"]))
                await TASK.start(self.task, resume=bool(resume), by_scheduler=True)
            except Exception as exc:
                self.log(f"自动启动失败: {exc}")
        elif not in_win and TASK.state == "running" and TASK.started_by_scheduler:
            self.log(f"到达窗口结束时间 {self.end_hm}，自动暂停任务（进度已保存，明天续译）")
            await TASK.stop()
            TASK.started_by_scheduler = False

    def status(self) -> dict:
        action, when = self.next_edge()
        countdown = max(0, int((when - datetime.now()).total_seconds()))
        return {
            "enabled": self.enabled, "start": self.start_hm, "end": self.end_hm,
            "auto_resume": self.auto_resume, "has_task": bool(self.task.get("book")),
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
    out = p.parent / f"{p.stem}_bilingual{p.suffix}"
    tmp = p.parent / f"{p.stem}_bilingual_temp{p.suffix}"
    bin_done = read_bin_count(p)
    return {
        "name": p.name, "type": p.suffix.lstrip("."),
        "size": p.stat().st_size, "mtime": p.stat().st_mtime,
        "has_bilingual": out.exists(), "has_temp": tmp.exists(),
        "bin_done": bin_done,
    }


@app.get("/api/books")
async def list_books() -> list[dict]:
    rows = [book_row(p) for p in BOOKS_DIR.iterdir()
            if p.is_file() and p.suffix.lower().lstrip(".") in SUPPORTED_EXT
            and not p.stem.endswith("_bilingual") and not p.stem.endswith("_bilingual_temp")]
    rows.sort(key=lambda r: -r["mtime"])
    return rows


@app.post("/api/books/upload")
async def upload_book(file: UploadFile = File(...)) -> dict:
    ext = Path(file.filename or "").suffix.lower().lstrip(".")
    if ext not in SUPPORTED_EXT:
        raise HTTPException(400, f"仅支持 {', '.join(sorted(SUPPORTED_EXT))}")
    dest = safe_book_path(file.filename)
    with open(dest, "wb") as f:
        shutil.copyfileobj(file.file, f)
    return book_row(dest)


@app.delete("/api/books")
async def delete_book(name: str) -> dict:
    p = safe_book_path(name)
    if not p.exists():
        raise HTTPException(404, "文件不存在")
    p.unlink()
    for side in (bin_path_for(p),
                 p.parent / f"{p.stem}_bilingual{p.suffix}",
                 p.parent / f"{p.stem}_bilingual_temp{p.suffix}"):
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
    single_translate: bool = False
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
    payload = p.model_dump()
    payload["provider"] = "chatgptapi"  # 忽略入参 provider，固定 OpenAI 兼容路线
    # api_key 传掩码时回落到 config.json
    if payload["api_key"].startswith("****"):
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
    if p.enabled is not None:
        SCHEDULER.enabled = bool(p.enabled)
    for attr, field in (("start_hm", "start"), ("end_hm", "end")):
        v = getattr(p, field)
        if v:
            if not re.match(r"^([01]\d|2[0-3]):[0-5]\d$", v):
                raise HTTPException(400, "时间格式应为 HH:MM")
            setattr(SCHEDULER, attr, v)
    if p.auto_resume is not None:
        SCHEDULER.auto_resume = bool(p.auto_resume)
    if p.task is not None:
        SCHEDULER.task = p.task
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
    provider: Optional[str] = None  # 已弃用，仅兼容旧数据


@app.post("/api/test_connection")
async def test_connection(p: TestConnPayload) -> dict:
    """走 OpenAI 兼容路线（ChatGPTAPI 翻译器）试译一句话。"""
    if p.api_key.startswith("****"):
        p.api_key = load_json(CONFIG_PATH, {}).get("api_key", "")
    lang = LANGUAGES.get(p.language, p.language)

    def run() -> str:
        from book_maker.translator import ChatGPTAPI
        t = ChatGPTAPI(p.api_key or "test", lang, api_base=p.api_base or None)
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
        if p.is_file() and (p.stem.endswith("_bilingual") or p.stem.endswith("_bilingual_temp")):
            rows.append({"name": p.name, "size": p.stat().st_size,
                         "mtime": p.stat().st_mtime,
                         "temp": p.stem.endswith("_bilingual_temp")})
    rows.sort(key=lambda r: -r["mtime"])
    return rows


@app.get("/api/download")
async def download(name: str) -> FileResponse:
    p = safe_book_path(name)
    if not p.exists():
        raise HTTPException(404, "文件不存在")
    return FileResponse(p, filename=p.name)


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
