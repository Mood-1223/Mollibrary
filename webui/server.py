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
import contextlib
import hashlib
import inspect
import ipaddress
import json
import logging
import os
import pickle
import posixpath
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections import Counter, deque
from datetime import datetime, timedelta
from functools import lru_cache
from logging.handlers import RotatingFileHandler
from threading import Lock
from urllib.parse import parse_qsl, unquote, urlsplit, urlunsplit
from pathlib import Path
from typing import Any, Callable, Literal, Optional

from fastapi import BackgroundTasks, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# 路径与常量
# ---------------------------------------------------------------------------

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent
sys.path.insert(0, str(PROJECT_ROOT))

BOOKS_DIR = Path(os.environ.get("BBM_WEBUI_BOOKS_DIR", PROJECT_ROOT / "test_books"))
RUNS_DIR = Path(os.environ.get("BBM_WEBUI_RUNS_DIR", HERE / "runs"))
RUNS_DIR.mkdir(exist_ok=True)
BOOKS_DIR.mkdir(exist_ok=True)

CONFIG_PATH = Path(os.environ.get("BBM_WEBUI_CONFIG_PATH", PROJECT_ROOT / "config.json"))
LOCAL_MODEL_PATH = HERE / "local_model.json"
_LOCAL_MODEL_SETUP_LOCK = Lock()
_LOCAL_MODEL_SETUP_STATE = {
    "state": "idle", "mode": "", "model_key": "", "error": "",
    "started_at": None, "finished_at": None, "progress": None,
}
SCHEDULE_PATH = Path(os.environ.get("BBM_WEBUI_SCHEDULE_PATH", HERE / "schedule.json"))
LAST_TASK_PATH = HERE / "last_task.json"
DIST_DIR = HERE / "frontend" / "dist"
NEXT_DIST_DIR = HERE / "frontend-next" / "dist"

HOST = os.environ.get("BBM_WEBUI_HOST", "127.0.0.1")
PORT = int(os.environ.get("BBM_WEBUI_PORT", "8723"))
TAILSCALE_SETTING = HERE / "tailscale-enabled"
TAILSCALE_RANGE = ipaddress.IPv4Network("100.64.0.0/10")
tailscale_listener_ip: str | None = None

from book_maker.book_paths import (  # noqa: E402
    SOURCE_EXTENSIONS as SUPPORTED_EXT,
    bin_path_for,
    same_stem_sources,
    separate_legacy_files,
)
CONVERTIBLE_IMPORT_EXT = {"mobi", "azw3"}
# /api/outputs/export 支持的转换目标格式（ebook-convert 旁支导出，同名.<fmt>）。
# 定义在模块头：TRANSLATION_OUTPUT_EXT 要在模块初始化时由它派生。
EXPORT_FORMATS = ("pdf", "mobi", "azw3", "epub", "txt")
# Kindle 系格式：局部试译 EPUB 需要专用临时输入（partial_export）。
KINDLE_EXPORT_FORMATS = ("azw3", "mobi")
# 可定位双语成品扩展名：SUPPORTED_EXT（源输入口径）之外，加上 EXPORT_FORMATS
# 全部导出格式（含 pdf）。只用于成品定位守卫（/api/outputs/location、
# /api/outputs/reveal）；上传 / task/start / 调度队列等源书籍校验仍必须用
# SUPPORTED_EXT——导出成品绝不能当源书再进翻译管线。
TRANSLATION_OUTPUT_EXT = SUPPORTED_EXT | set(EXPORT_FORMATS)
IS_WINDOWS = sys.platform.startswith("win")

from book_maker.checkpoint import (  # noqa: E402
    create_timestamped_backup,
    inspect_checkpoint,
)
from book_maker.network_policy import (  # noqa: E402
    build_subprocess_env,
    describe_bind_security,
    validate_network_config,
)
from book_maker.utils import (  # noqa: E402
    LANGUAGES,
    is_loopback_api_base,
    safe_httpx_kwargs,
    safe_proxy_desc,
)
from book_maker.bilingual_outputs import (  # noqa: E402
    DEFAULT_NAMING_STYLE,
    NAMING_STYLES,
    build_output_filename,
    classify_bilingual_output,
    find_canonical_output,
    find_edition_outputs,
    find_preview_output,
    normalize_lang_code,
    normalize_naming_style,
    parse_bilingual_output,
)
from book_maker.layout_export import LayoutExportError, export_layout_epub  # noqa: E402
from book_maker import epub_merge, japanese, reference_align, reference_merge  # noqa: E402
from book_maker.epubcheck import probe as _epubcheck_probe_impl  # noqa: E402
from book_maker.partial_export import (  # noqa: E402
    build_partial_kindle_input,
    read_partial_selection,
)
from webui import book_workspace, library_storage, local_glossary, resume_state  # noqa: E402
from webui.routers.japanese import study_router  # noqa: E402
from webui.routers.epub_cover import epub_cover_bytes  # noqa: E402
from webui.routers.frontend_legacy import register_default_entry, register_frontend_legacy  # noqa: E402
from webui.routers.frontend_next import register_frontend_next  # noqa: E402
from webui.routers.system_monitor import router as system_monitor_router  # noqa: E402

# ---------------------------------------------------------------------------
# 持久化日志：webui/logs/server.log（轮转），运行时排错用，绝不写 dist/缓存目录
# ---------------------------------------------------------------------------

LOG_DIR = Path(os.environ.get("BBM_WEBUI_LOG_DIR", HERE / "logs"))
LOG_FILE = LOG_DIR / "server.log"
SERVER_LOG_TAIL_MAX_BYTES = 256 * 1024  # /api/server/logs 只读末尾有界字节，禁止整文件 read_text()
LOG = logging.getLogger("webui")


def setup_logging(log_dir: Optional[Path] = None) -> logging.Logger:
    """挂轮转文件 handler（重复调用幂等）；控制台仅 WARNING 以上，避免与 print 重复。"""
    target_dir = Path(log_dir) if log_dir is not None else LOG_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    if any(isinstance(h, RotatingFileHandler) for h in LOG.handlers):
        return LOG
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s %(message)s", "%Y-%m-%d %H:%M:%S")
    file_handler = RotatingFileHandler(
        target_dir / "server.log", maxBytes=1_000_000, backupCount=5, encoding="utf-8")
    file_handler.setFormatter(formatter)
    LOG.addHandler(file_handler)
    console = logging.StreamHandler()
    console.setLevel(logging.WARNING)
    console.setFormatter(formatter)
    LOG.addHandler(console)
    LOG.setLevel(logging.INFO)
    return LOG


setup_logging()


def mask_secrets(text: str, *secrets: str) -> str:
    """把文本里出现过的密钥替换为 ****（len>=6 才替换，避免误伤普通词）。"""
    for secret in secrets:
        if secret and len(secret) >= 6:
            text = text.replace(secret, "****")
    return text


# 术语库（schema/读写逻辑在 book_maker.glossary，此处直接复用，不重复实现）
from book_maker.glossary import TERMS_VERSION, load_terms, normalize_reading, save_terms, terms_from_data, terms_path_for  # noqa: E402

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
    LOG.error("文档处理子系统未挂载（翻译功能不受影响）：%s", _doc_exc)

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


def server_timezone() -> dict:
    """服务器时区（前端据此说明调度/时间展示口径是“服务器时间”）。"""
    tz = datetime.now().astimezone()
    offset = tz.utcoffset() or timedelta()
    total = int(offset.total_seconds())
    sign = "+" if total >= 0 else "-"
    hh, mm = divmod(abs(total) // 60, 60)
    name = tz.tzname() or "UTC"
    return {
        "name": name,
        "offset": f"{sign}{hh:02d}:{mm:02d}",
        "label": f"{name} (UTC{sign}{hh:02d}:{mm:02d})",
    }


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------

def safe_book_path(name: str) -> Path:
    """把用户给的文件名限制在书库目录（含每本书子目录）内，防止路径穿越。"""
    base = Path(name).name
    if not base or base in {".", ".."}:
        raise HTTPException(400, "非法路径")
    direct = BOOKS_DIR / base
    if direct.is_symlink():
        resolved = direct.resolve()
        if not resolved.is_relative_to(BOOKS_DIR.resolve()):
            raise HTTPException(400, "非法路径")
    try:
        p = book_workspace.resolve_library_path(BOOKS_DIR, base)
    except ValueError as exc:
        raise HTTPException(400, "非法路径") from exc
    if not p.is_relative_to(BOOKS_DIR.resolve()):
        raise HTTPException(400, "非法路径")
    return p


RICH_TAG = re.compile(r"\[/?[a-zA-Z0-9_ #:;.,()\-]*\]")
_KEEP_PREFIX_TAG = re.compile(
    r"^\[(?:test|ruby|ruby-s|bi|layout-[0-9a-f]{4,12}|[a-z]{2,3}-[a-z]{2,3})\]$",
    re.IGNORECASE,
)
TQDM_RE = re.compile(
    r"(\d+)%\|[^|]*\|\s*(\d+)/(\d+)\s*\[(?P<elapsed>[^\],]*)(?:,\s*(?P<rate>[^\]]*))?\]"
)


def strip_markup(s: str) -> str:
    return RICH_TAG.sub(lambda m: m.group(0) if _KEEP_PREFIX_TAG.match(m.group(0)) else "", s)


def _temp_output(book: Path) -> Path:
    return book.with_name(f"{book.stem}_bilingual_temp{book.suffix.lower()}")


def _current_naming_style() -> str:
    cfg = load_json(CONFIG_PATH, {})
    return normalize_naming_style(cfg.get("output_naming_style") if isinstance(cfg, dict) else None)


def _default_target_lang() -> str:
    cfg = load_json(CONFIG_PATH, {})
    raw = str(cfg.get("language") or "").strip() if isinstance(cfg, dict) else ""
    return raw or "zh-hans"


def _infer_book_src_lang(book: Path, explicit: Optional[str] = None, *, ja_hint: bool = False) -> Optional[str]:
    code = normalize_lang_code(explicit)
    if code is not None:
        return code
    if ja_hint:
        return "ja"
    if book.is_file() and book.suffix.lower() in {".epub", ".txt"}:
        try:
            meta = library_storage.metadata(book)
            if meta.get("is_japanese"):
                return "ja"
            return normalize_lang_code(str(meta.get("language") or ""))
        except Exception:
            return None
    return None


def _canonical_output_path(
    book: Path,
    *,
    src_lang: Optional[str] = None,
    tgt_lang: Optional[str] = None,
    style: Optional[str] = None,
    ja_hint: bool = False,
) -> Path:
    resolved_src = _infer_book_src_lang(book, src_lang, ja_hint=ja_hint)
    resolved_tgt = tgt_lang or _default_target_lang()
    name = build_output_filename(
        book.stem,
        book.suffix.lower(),
        style=style or _current_naming_style(),
        edition="canonical",
        src_lang=resolved_src,
        tgt_lang=resolved_tgt,
    )
    return book.with_name(name)


def _preview_output_path(
    book: Path,
    *,
    src_lang: Optional[str] = None,
    tgt_lang: Optional[str] = None,
    style: Optional[str] = None,
    ja_hint: bool = False,
) -> Path:
    resolved_src = _infer_book_src_lang(book, src_lang, ja_hint=ja_hint)
    resolved_tgt = tgt_lang or _default_target_lang()
    name = build_output_filename(
        book.stem,
        book.suffix.lower(),
        style=style or _current_naming_style(),
        edition="preview",
        src_lang=resolved_src,
        tgt_lang=resolved_tgt,
    )
    return book.with_name(name)


def inspect_bin(book: Path) -> dict[str, Any]:
    """区分无检查点 / 有效检查点（兼容 V2 容器与旧版裸 list）/ 损坏检查点。"""
    bp = bin_path_for(book)
    if not bp.exists():
        return {"status": "missing", "count": None, "format": None, "error": None}
    suffix = book.suffix.lower()
    if suffix in (".txt", ".srt"):
        try:
            text = bp.read_text(encoding="utf-8")
            count = len(text.splitlines() if suffix == ".txt" else text.split("===")) if text else 0
            return {"status": "ok", "count": count, "format": "text", "error": None}
        except Exception as exc:
            return {"status": "corrupted", "count": None, "format": "text", "error": f"{type(exc).__name__}: {exc}"}
    return inspect_checkpoint(bp)


def read_bin_count(book: Path) -> Optional[int]:
    info = inspect_bin(book)
    return info["count"] if info["status"] == "ok" else None


def _terms_summary(book: Path) -> dict:
    path = terms_path_for(book)
    if not path.is_file() or path.is_symlink():
        return {"terms_count": None, "terms_language": ""}
    data = load_json(path, {})
    if not isinstance(data, dict) or data.get("version") != TERMS_VERSION:
        return {"terms_count": 0, "terms_language": ""}
    return {"terms_count": len(terms_from_data(data, path)), "terms_language": data.get("language") or ""}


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


def _toc_chapter_titles(toc_entries, file_names: set[str]) -> dict[str, str]:
    """EPUB 目录条目 → 章节文档（manifest file_name）的真实标题映射。

    nav 来源的 href 已被 ebooklib 按 nav 所在目录归一化，NCX 的 src 是
    原样保留、相对 NCX 所在目录；两者与 file_name（OPF 相对路径、已解码）
    坐标系可能不同。统一处理：切 #fragment、百分号解码、normpath 后做
    精确 / 前后缀 / 唯一 basename 匹配。同一文档被多个条目指向时取 TOC
    顺序首个（通常是章级标题而非文内小节锚点）。
    """
    def entries(seq):
        for e in seq:
            if isinstance(e, tuple):  # (Section, children)
                sec, children = e
                yield getattr(sec, "href", None), getattr(sec, "title", None)
                yield from entries(children)
            else:
                yield getattr(e, "href", None), getattr(e, "title", None)

    basename_map: dict[str, set[str]] = {}
    for fn in file_names:
        basename_map.setdefault(posixpath.basename(fn), set()).add(fn)

    def target_of(href) -> Optional[str]:
        if not href:
            return None
        path = unquote(href.split("#", 1)[0]).strip()
        if not path:
            return None
        path = posixpath.normpath(path)
        if path in (".", "/", ""):
            return None
        exact = [fn for fn in file_names if fn == path]
        if len(exact) == 1:
            return exact[0]
        enclosing = [fn for fn in file_names if path.endswith("/" + fn)]
        if len(enclosing) == 1:
            return enclosing[0]
        inside = [fn for fn in file_names if fn.endswith("/" + path)]
        if len(inside) == 1:
            return inside[0]
        cands = basename_map.get(posixpath.basename(path), ())
        return next(iter(cands)) if len(cands) == 1 else None

    mapping: dict[str, str] = {}
    for href, title in entries(toc_entries):
        title = (title or "").strip()
        if not title:
            continue
        fn = target_of(href)
        if fn and fn not in mapping:
            mapping[fn] = title
    return mapping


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

    docs = list(b.get_items_of_type(ITEM_DOCUMENT))
    toc_titles = _toc_chapter_titles(b.toc, {i.file_name for i in docs})
    book_title = (meta("title") or book.stem).strip()

    chapters = []
    for i in docs:
        soup = bs(i.content, "html.parser")
        title_tag = soup.find("title")
        h_tag = soup.find(re.compile(r"^h[1-3]$"))
        heading = h_tag.get_text(strip=True) if h_tag else ""
        doc_title = title_tag.get_text(strip=True) if title_tag else ""
        toc_title = toc_titles.get(i.file_name, "")
        if toc_title:
            # 目录条目是最可信的章节名（本书各文档 <title> 均为整书标题）
            title = toc_title
        elif heading:
            title = heading
        elif doc_title and doc_title.casefold() != book_title.casefold():
            title = doc_title
        else:
            # 无目录匹配且 <title> 重复整书标题时回退章节文件名，
            # 不把整书标题冒充章节名
            title = posixpath.splitext(i.file_name)[0].rsplit("/", 1)[-1] or i.file_name
        chapters.append({
            "file_name": i.file_name,
            "title": title,
            "paragraphs": len(soup.findAll("p")),
        })

    return {
        "title": meta("title") or book.stem,
        "author": meta("creator"),
        "language": meta("language"),
        "toc": walk(b.toc),
        "chapters": chapters,
        "reading_chapters": sum(1 for item_id, linear in b.spine
                                if linear != "no" and isinstance(b.get_item_with_id(item_id), epub.EpubHtml)
                                and not isinstance(b.get_item_with_id(item_id), epub.EpubNav)),
        "paragraphs": sum(c["paragraphs"] for c in chapters),
    }


# ---------------- EPUB 封面提取（/api/books/cover） ----------------

# 只服务这些栅格格式；SVG 有脚本面、其余类型不用于封面，一律回落默认封面
_MEDIA_TO_EXT = {"image/jpeg": "jpg", "image/png": "png", "image/gif": "gif", "image/webp": "webp"}
_CACHE_EXT_TO_MEDIA = {v: k for k, v in _MEDIA_TO_EXT.items()}
_COVER_CACHE_DIR = RUNS_DIR / "covers"

def _cover_cache_path(p: Path) -> Optional[Path]:
    """已存在的封面缓存路径；缓存名含源文件 mtime+size，源文件一变即自然失效。"""
    try:
        st = p.stat()
    except OSError:
        return None
    prefix = f"{version_key_for(p.stem)}-{st.st_mtime_ns}-{st.st_size}."
    try:
        for f in _COVER_CACHE_DIR.glob(prefix + "*"):
            if f.is_file():
                return f
    except OSError:
        return None
    return None


def _store_cover_cache(p: Path, data: bytes, media: str) -> None:
    """写穿缓存并顺带清理同书旧缓存文件；失败不影响响应。"""
    ext = _MEDIA_TO_EXT.get(media)
    if ext is None:
        return
    try:
        st = p.stat()
        key = version_key_for(p.stem)
        _COVER_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        target = _COVER_CACHE_DIR / f"{key}-{st.st_mtime_ns}-{st.st_size}.{ext}"
        target.write_bytes(data)
        prefix = f"{key}-"
        for f in _COVER_CACHE_DIR.iterdir():
            if f.name.startswith(prefix) and f != target and f.is_file():
                f.unlink(missing_ok=True)
    except OSError:
        pass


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
# api_style：OpenAI 兼容 / Anthropic 兼容端点
# 存储口径：config.json 平铺键 api_style（显式覆盖）；未存储时按 api_base 推导。
# ---------------------------------------------------------------------------

_API_STYLES = ("openai", "anthropic")


def _clean_api_style(value: Any) -> str:
    return str(value or "").strip().lower()


def derive_api_style(api_base: str = "", explicit: Any = None, stored: Any = None) -> str:
    """生效 api_style：显式传参 > 已存储覆盖 > 按 api_base 推导（含 /anthropic → anthropic）。"""
    for candidate in (_clean_api_style(explicit), _clean_api_style(stored)):
        if candidate in _API_STYLES:
            return candidate
    return "anthropic" if "/anthropic" in (api_base or "") else "openai"


def validate_api_style_override(value: Any) -> Optional[str]:
    """/api/config 的 api_style 覆盖值：返回要存储的值；None 表示删除存储（回到自动推导）；非法值 400。"""
    v = _clean_api_style(value)
    if v in _API_STYLES:
        return v
    if v in ("", "auto"):
        return None
    raise HTTPException(400, "api_style 只支持 openai / anthropic（留空或 auto 回到自动推导）")


# ---------------------------------------------------------------------------
# 名称清洗 / run_id / 失败归因
# ---------------------------------------------------------------------------

def sanitize_name(name: str, limit: int = 60) -> str:
    """书 stem → 目录/ID 安全片段（保留 Unicode 词字符，中文书名不塌缩）。"""
    s = re.sub(r"[^\w.-]+", "-", str(name), flags=re.UNICODE).strip("-.")
    return s[:limit] or "book"


def version_key_for(book_stem: str) -> str:
    """版本目录键：清洗后的 stem + 原始 stem 的稳定短哈希，
    保证清洗后同名的不同书（如纯中文书名）绝不共享版本池。"""
    base = sanitize_name(book_stem)
    digest = hashlib.sha1(str(book_stem).encode("utf-8")).hexdigest()[:8]
    return f"{base}-{digest}"


def _new_run_id(book_stem: str) -> str:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    base = f"r{stamp}-{sanitize_name(book_stem, 40)}"
    run_id, n = base, 1
    while (RUNS_DIR / run_id).exists():
        n += 1
        run_id = f"{base}-{n}"
    return run_id


def _run_log_path(run_id: str) -> Path:
    """run 日志的可信路径：run_id 只能是安全片段，拼出的路径必须仍在 RUNS_DIR 内。"""
    if not re.fullmatch(r"[\w.-]{1,120}", run_id or "") or ".." in run_id:
        raise HTTPException(400, "非法的 run_id")
    p = (RUNS_DIR / run_id).resolve()
    if not p.is_relative_to(RUNS_DIR.resolve()):
        raise HTTPException(400, "非法的 run_id")
    return p / "task.log"


# 失败归因规则（按优先级）：401/403 → auth；429/配额 → quota；
# calibre 缺失 → calibre_missing；缺模块 → dependency；连接/代理 → network；其余 → crash。
_CODE_401_403 = re.compile(r"(?<![0-9a-zA-Z])40[13](?![0-9a-zA-Z])")
_CODE_429 = re.compile(r"(?<![0-9a-zA-Z])429(?![0-9a-zA-Z])")
_ERROR_LINE = re.compile(r"(?i)(error|exception|traceback)")
# 阶段4：翻译子进程抛出的服务错误标记（本地 llama-server 崩溃/被停、服务不可达等）
_SERVICE_UNAVAILABLE_MARK = "SERVICE_UNAVAILABLE::"


def classify_failure(lines: list[str], exit_code: Optional[int] = None) -> tuple[str, str]:
    """扫描日志尾部做失败归因，返回 (cause, 单行中文 error_summary)。"""
    tail = [str(line).strip() for line in (lines or [])[-120:] if str(line).strip()]
    low = "\n".join(tail).lower()

    def has(*words: str) -> bool:
        return any(w in low for w in words)

    if "续译设置或原文已变化" in low:
        return "checkpoint", "原文或设置与断点不符，已保留进度。请恢复原书或上次设置后再续译。"
    if _SERVICE_UNAVAILABLE_MARK.lower() in low or has(
            "翻译服务不可用", "translation service returned no usable text"):
        return "service", (
            "服务错误：本地翻译服务不可用或无响应（llama-server 可能已崩溃或被停止）。"
            "进度已保存，重启本地模型后可继续续译")
    if _CODE_401_403.search(low) or has("unauthorized", "invalid api key", "invalid_api_key",
                                       "invalid x-api-key", "authentication", "permission denied",
                                       "invalid key", "authentication_error"):
        return "auth", "认证失败：API Key 无效或无权限（收到 401/403），请检查模型设置里的密钥"
    if _CODE_429.search(low) or has("quota", "insufficient", "余额", "billing", "rate limit",
                                    "exceeded your current quota"):
        return "quota", "配额受限：余额不足或请求过于频繁（429），请稍后重试或检查账户余额"
    if has("ebook-convert", "calibre"):
        return "calibre_missing", "缺少 Calibre：未找到 ebook-convert，无法生成该格式，请安装 Calibre"
    if has("modulenotfounderror", "no module named", "importerror"):
        return "dependency", "依赖缺失：翻译进程缺少 Python 模块，请重装运行环境"
    if has("invalidurl", "invalid port", "unknown scheme for proxy", "invalidproxyurl"):
        return "bad_proxy", (
            "代理地址无效：系统代理环境变量（http_proxy/https_proxy/all_proxy/no_proxy）"
            "或模型设置里的代理不是合法 URL，请修正或清空后重试"
            "（合法形如 http://127.0.0.1:7890 或 socks5://…）")
    if has("timeout", "timed out", "connection", "connect", "proxy", "ssl", "network",
           "getaddrinfo", "name resolution", "reset by peer", "unreachable"):
        return "network", "网络错误：连接超时或代理不可用，请检查网络与代理设置"
    last_error = next((line for line in reversed(tail) if _ERROR_LINE.search(line)), "")
    summary = re.sub(r"\s+", " ", (last_error or (tail[-1] if tail else "")))[:200]
    return "crash", summary or f"任务异常退出 (code={exit_code})"


# ---------------------------------------------------------------------------
# Calibre 可用性探测（/api/info 与导出共用；进程内缓存）
# ---------------------------------------------------------------------------

@lru_cache(maxsize=1)
def _calibre_probe() -> dict:
    exe = shutil.which("ebook-convert")
    if not exe:
        return {"available": False, "version": None}
    version = None
    try:
        proc = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=10)
        blob = f"{proc.stdout}\n{proc.stderr}".strip()
        m = re.search(r"(\d+(?:\.\d+)+)", blob)
        version = m.group(1) if m else (blob.splitlines() or [""])[0][:80] or None
    except (OSError, subprocess.SubprocessError):
        pass
    return {"available": True, "version": version}


@lru_cache(maxsize=1)
def _epubcheck_probe() -> dict:
    """EPUBCheck 可用性探测（设置页诊断与排版导出共用；进程内缓存）。
    实现在 book_maker.epubcheck.probe：必须同时找到 Java 运行时和 EPUBCheck
    本体（PATH 上的可执行，或 BBM_EPUBCHECK_JAR 指向的 epubcheck.jar）才算
    可用——只有 Java 不误报为可用。不联网下载；缺失时 reason 给出可读状态键
    （java_missing / epubcheck_missing / epubcheck_broken），由前端翻译展示。"""
    return _epubcheck_probe_impl()


def _settings_locations() -> dict:
    """设置页数据目录：路径全部实时取自当前配置来源（env / 代码常量 /
    local_model.json 契约），不硬编码用户路径。翻译成品（*_bilingual* 与
    排版版本）与源书同在书库目录，这里如实反映，不虚构独立输出目录。
    未配置或不存在时 path 为空串 / exists=False，前端据此可读标注。"""
    def _entry(p: Path) -> dict:
        try:
            resolved = p.expanduser().resolve()
        except OSError:
            resolved = p.expanduser()
        return {"path": str(resolved), "exists": resolved.exists()}

    locations: dict[str, dict] = {
        "books": _entry(BOOKS_DIR),
        "runs": _entry(RUNS_DIR),
    }
    try:
        from document_processing.config import DocConfig
        locations["documents"] = _entry(DocConfig().resolved_doc_root())
    except Exception:  # noqa: BLE001 - 文档子系统未挂载时不得阻塞 /api/info
        locations["documents"] = {"path": "", "exists": False}
    try:
        from webui.local_llm import store as llm_store
        locations["llm_cache"] = _entry(llm_store.cache_dir(PROJECT_ROOT))
    except Exception:  # noqa: BLE001
        locations["llm_cache"] = {"path": "", "exists": False}
    locations["llm_config"] = _entry(LOCAL_MODEL_PATH)
    contract = load_json(LOCAL_MODEL_PATH, {})
    if not isinstance(contract, dict):
        contract = {}
    runtime = contract.get("runtime")
    if not isinstance(runtime, dict):
        runtime = {}
    model_path = str(runtime.get("model_path") or "").strip()
    server_path = str(runtime.get("server_path") or "").strip()
    locations["llm_model_file"] = (_entry(Path(model_path)) if model_path
                                   else {"path": "", "exists": False})
    locations["llm_server_bin"] = (_entry(Path(server_path)) if server_path
                                   else {"path": "", "exists": False})
    return locations


# ---------------------------------------------------------------------------
# 任务运行持久化（runs.json 索引 + 每次运行一个 task.log）
# 纪律：start_payload 快照剔除 api_key，api_base 过 safe_api_base，绝不落明文密钥。
# ---------------------------------------------------------------------------

RUNS_INDEX_LIMIT = 200


def _runs_index_path() -> Path:
    return RUNS_DIR / "runs.json"


def load_runs_index() -> list[dict]:
    rows = load_json(_runs_index_path(), [])
    if not isinstance(rows, list):
        return []
    return [r for r in rows if isinstance(r, dict) and r.get("run_id")]


def save_runs_index(rows: list[dict]) -> None:
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    save_json(_runs_index_path(), rows[:RUNS_INDEX_LIMIT])


def upsert_run_entry(entry: dict) -> None:
    """按 run_id 替换（或头插）一条运行记录；新→旧排序，超限裁剪，原子替换落盘。"""
    rows = [r for r in load_runs_index() if r.get("run_id") != entry.get("run_id")]
    rows.insert(0, entry)
    save_runs_index(rows)


def find_run_entry(run_id: str) -> Optional[dict]:
    for row in load_runs_index():
        if row.get("run_id") == run_id:
            return row
    return None


def _read_log_tail(run_id: str, limit: int = 100) -> list[str]:
    try:
        path = _run_log_path(run_id)
    except HTTPException:
        raise
    if not path.is_file():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return lines[-max(1, int(limit)):]


# ---------------------------------------------------------------------------
# 版本快照（每次成功运行把正本输出复制一份；每书最多 20 份，绝不动 BOOKS_DIR 正本）
# ---------------------------------------------------------------------------

VERSIONS_PER_BOOK = 20


def _versions_root() -> Path:
    return RUNS_DIR / "versions"


def _versions_index_path() -> Path:
    return _versions_root() / "index.json"


def load_versions_index() -> list[dict]:
    rows = load_json(_versions_index_path(), [])
    if not isinstance(rows, list):
        return []
    return [r for r in rows if isinstance(r, dict) and r.get("version_id")]


def save_versions_index(rows: list[dict]) -> None:
    _versions_root().mkdir(parents=True, exist_ok=True)
    save_json(_versions_index_path(), rows)


def snapshot_version(book: Path, run_id: Optional[str], status: str = "completed", label: str = "") -> Optional[dict]:
    """把该书现存正本输出复制进版本目录并登记索引；没有正本时返回 None。
    run_id=None 表示手动快照（如从头重译前），前缀 manual-<时间戳>。"""
    out = find_canonical_output(book)
    if out is None or not out.is_file() or out.is_symlink():
        return None
    key = version_key_for(book.stem)
    vdir = _versions_root() / key
    vdir.mkdir(parents=True, exist_ok=True)
    if vdir.is_symlink():
        raise OSError("Invalid version directory")
    prefix = run_id or f"manual-{time.strftime('%Y%m%d-%H%M%S')}"
    dest_name, n = f"{prefix}__{out.name}", 1
    dest = vdir / dest_name
    while dest.exists() or dest.is_symlink():
        n += 1
        dest_name = f"{prefix}-{n}__{out.name}"
        dest = vdir / dest_name
    try:
        shutil.copyfile(out, dest)
    except OSError:
        dest.unlink(missing_ok=True)
        raise
    entry = {
        "version_id": dest_name, "book": book.name, "book_key": key,
        "file_name": dest_name, "format": out.suffix.lower().lstrip("."),
        "size": dest.stat().st_size, "created_at": now_str(),
        "run_id": run_id, "status": status, "label": label.strip(),
    }
    try:
        return _register_version(entry, dest)
    except OSError:
        dest.unlink(missing_ok=True)
        raise


def _register_version(entry: dict, dest: Path) -> dict:
    vdir, dest_name = dest.parent, dest.name
    # A broken index must never turn a backup into a replacement of the whole history.
    if _versions_index_path().exists():
        existing = load_json(_versions_index_path(), None)
        if not isinstance(existing, list) or not all(isinstance(r, dict) and r.get("version_id") for r in existing):
            raise OSError("Invalid history index")
    else:
        existing = []
    rows = [r for r in existing if r.get("version_id") != dest_name]
    rows.insert(0, entry)
    per_book = [r for r in rows if r.get("book_key") == entry["book_key"]
                and r.get("book") == entry["book"]
                and (r.get("status") == "progress") == (entry["status"] == "progress") and not r.get("trash_id")]
    expired = per_book[VERSIONS_PER_BOOK:]
    save_versions_index([r for r in rows if r not in expired])
    for old in expired:
        if Path(old["file_name"]).name == old["file_name"]:
            with contextlib.suppress(OSError):
                (vdir / old["file_name"]).unlink()
    return entry


def _progress(book: Path, info=None):
    out = find_canonical_output(book) or book.with_name(f"{book.stem}_bilingual{book.suffix.lower()}")
    return resume_state.describe(book, out, _temp_output(book), info or inspect_bin(book), load_runs_index)


def snapshot_progress(book: Path, state: dict, label: str = "") -> dict:
    if not state["count"] and not state["has_temp"] and not state["corrupted"]:
        raise HTTPException(409, "尚无进度 / No progress to save")
    key = version_key_for(book.stem)
    folder = _versions_root() / key
    folder.mkdir(parents=True, exist_ok=True)
    if folder.is_symlink():
        raise HTTPException(409, "版本目录异常 / Invalid version directory")
    with tempfile.NamedTemporaryFile(dir=folder, prefix="progress-", suffix=".zip", delete=False) as f:
        dest = Path(f.name)
    try:
        resume_state.archive(dest, book, _temp_output(book), state)
        return _register_version({
            "version_id": dest.name, "book": book.name, "book_key": key,
            "file_name": dest.name, "format": book.suffix.lower()[1:],
            "size": dest.stat().st_size, "created_at": now_str(), "sha256": resume_state.digest(dest),
            "run_id": None, "status": "progress", "label": label.strip(), "count": state["count"],
            "max_segment_chars": state["settings"].get("max_segment_chars"),
            "single_sentence": bool(state["settings"].get("single_sentence")),
        }, dest)
    except BaseException:
        dest.unlink(missing_ok=True)
        raise


def _protect_before_restart(book, state):
    try:
        if state["has_output"]:
            if not snapshot_version(book, None, status="manual"):
                raise OSError("missing output")
        if state["count"] or state["corrupted"] or state["has_temp"]:
            if not state["completed"]:
                snapshot_progress(book, state)
            resume_state.clear(book, _temp_output(book))
    except OSError as exc:
        raise HTTPException(409, "未能安全备份，已取消重译 / Backup failed. Restart cancelled.") from exc


# ---------------------------------------------------------------------------
# 推理来源（cloud / local）：云端 profile 存 config.json 平铺字段，
# 本地 profile 实时读 BBM_ACTIVE_LOCAL_MODEL / local_model.json，绝不快照端口
# ---------------------------------------------------------------------------

def local_model_state(probe: bool = False, probe_timeout: float = 1.0) -> dict:
    """本地模型实时状态：活动地址优先取 BBM_ACTIVE_LOCAL_MODEL（启动器拉起服务时注入），
    回落 local_model.json 的 api_base；两者都没有时 available=False。

    probe=True 时额外对本地端点做短超时真实 HTTP /health 探测（经统一网络策略
    直连、绝不走代理），healthy 字段真实反映服务器存活（None 表示未探测），
    llama-server 崩溃或被 --stop-local 停止后 WebUI 不再误报可用。"""
    contract = load_json(LOCAL_MODEL_PATH, {})
    if not isinstance(contract, dict):
        contract = {}
    env_base = os.environ.get("BBM_ACTIVE_LOCAL_MODEL", "").strip()
    if not re.fullmatch(r"https?://\S+", env_base):
        env_base = ""
    file_base = str(contract.get("api_base") or "").strip()
    if not re.fullmatch(r"https?://\S+", file_base):
        file_base = ""
    base = env_base or file_base
    healthy = None
    probe_detail = ""
    if probe and base:
        try:
            from webui.local_llm import runtime as _local_rt
        except Exception:
            _local_rt = None
        if _local_rt is not None:
            try:
                res = _local_rt.probe_health(base, timeout=max(0.2, float(probe_timeout)))
                healthy = bool(res.get("ok"))
                probe_detail = str(res.get("status") or "")
            except Exception as exc:
                healthy = False
                probe_detail = str(exc)[:120]
    model_key = str(contract.get("model_key") or ("hymt2-1.8b" if base else ""))
    model_label = ""
    if model_key:
        try:
            from webui.local_llm import manifest as _local_manifest
            entry = _local_manifest.MODEL_CATALOG.get(model_key)
            model_label = entry["label"] if entry else model_key
        except Exception:
            model_label = model_key
    return {
        "available": bool(base),
        "active": bool(env_base),
        "api_base": base,
        "model_name": str(contract.get("model") or "hymt2-local"),
        "model_key": model_key,
        "model_label": model_label,
        "device_label": str(contract.get("device_label") or ""),
        "verified_at": str((contract.get("verified") or {}).get("at") or ""),
        "healthy": healthy,
        "probe": probe_detail,
    }


LOCAL_HEALTH_MAX_ATTEMPTS = 5
LOCAL_HEALTH_TOTAL_TIMEOUT_S = 25.0


def probe_local_service(api_base: str, model_name: str = "",
                        *, max_attempts: int = LOCAL_HEALTH_MAX_ATTEMPTS,
                        total_timeout: float = LOCAL_HEALTH_TOTAL_TIMEOUT_S) -> dict:
    """本地推理健康门禁（同步阻塞版，请在 executor 中调用）：
    真实 HTTP /health 直连探测 + /v1/models 模型可用性校验，
    有限次数（默认 5 次）指数退避 + 总时长上限；失败抛 ValueError。"""
    from webui.local_llm import runtime as _local_rt

    res = _local_rt.verify_server_ready(
        api_base,
        expected_model=model_name or None,
        max_attempts=max_attempts,
        base_delay=0.5,
        max_delay=4.0,
        total_timeout=total_timeout,
        probe_timeout=2.0,
    )
    return res


async def ensure_local_service_ready(api_base: str, model_name: str = "") -> dict:
    """异步包装的健康门禁：不通过时抛 503（绝不开始翻译）。
    重试次数/总时长读取模块常量（测试可安全收紧）。"""
    loop = asyncio.get_running_loop()
    try:
        return await asyncio.wait_for(
            loop.run_in_executor(
                None, lambda: probe_local_service(
                    api_base, model_name,
                    max_attempts=LOCAL_HEALTH_MAX_ATTEMPTS,
                    total_timeout=LOCAL_HEALTH_TOTAL_TIMEOUT_S)),
            timeout=LOCAL_HEALTH_TOTAL_TIMEOUT_S + 5.0)
    except asyncio.TimeoutError:
        raise HTTPException(
            503, "本地模型健康检查超时：llama-server 未就绪，翻译未开始；"
                 "请在终端用启动器（--local auto|cpu）重新拉起本地模型后重试")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(
            503,
            f"本地模型服务健康检查失败：{str(exc)[:300]}。翻译未开始，进度不受影响；"
            "请重启本地模型（终端运行启动器，或 bootstrap.py --local auto）后重试，"
            "或改用云端推理。")


def resolve_model_profile(model_source: str) -> dict:
    """按推理来源解析 api_base / model_name / api_key。
    cloud → config.json 云端字段；local → 实时本地模型状态（密钥固定为占位 "local"）。
    定时计划到点时也走这里，因此计划里只存 model_source、不存任何密钥。"""
    source = (model_source or "cloud").strip().lower()
    if source == "local":
        local = local_model_state()
        if not local["available"]:
            raise HTTPException(
                400, "本地模型不可用：请先在「模型设置」用启动器 --setup-local 安装并启动本地模型，或改用云端推理")
        return {"api_base": local["api_base"], "model_name": local["model_name"],
                "api_key": "local", "model_source": "local"}
    if source != "cloud":
        raise HTTPException(400, "推理来源只支持 cloud / local")
    cfg = load_json(CONFIG_PATH, {})
    return {"api_base": str(cfg.get("api_base") or "").strip(),
            "model_name": str(cfg.get("model_name") or ""),
            "api_key": str(cfg.get("api_key") or ""),
            "model_source": "cloud"}


def normalize_source_language(value: Any) -> str:
    """源语言口径：空 / auto → "auto"（模型自动判断，绝不当作目标语言）；其余必须是语言代码。"""
    code = str(value or "auto").strip().lower() or "auto"
    if code != "auto" and code not in LANGUAGES:
        raise HTTPException(400, f"未知的源语言：{code}")
    return code


def derive_model_source(cfg: dict) -> str:
    """兼容迁移：显式 model_source 优先；否则按平铺字段是否为本地模型签名推断
    （旧版「填入本机模型」会把本地端点写进云端字段——只推断，不改写文件）。"""
    saved = str(cfg.get("model_source") or "").strip().lower()
    if saved in ("cloud", "local"):
        return saved
    if (str(cfg.get("model_name") or "").strip() == "hymt2-local"
            and api_base_is_loopback(str(cfg.get("api_base") or ""))):
        return "local"
    return "cloud"


# ---------------------------------------------------------------------------
# 成品定位与本机打开（复制目录 / 打开所在文件夹）
# ---------------------------------------------------------------------------

LOCAL_OPEN_ENV = "BBM_WEBUI_LOCAL_OPEN"
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

# 本机 api_base 判定（实现随代理安全 helper 移入 book_maker.utils，两侧共用）
api_base_is_loopback = is_loopback_api_base


def _in_container() -> bool:
    if Path("/.dockerenv").exists():
        return True
    return bool(os.environ.get("container"))  # docker / podman 注入的 container=<runtime>


def _folder_opener() -> Optional[str]:
    if IS_WINDOWS:
        return shutil.which("explorer.exe") or "explorer.exe"
    if sys.platform == "darwin":
        return shutil.which("open")
    # Linux 只搜系统默认路径（os.defpath = /bin:/usr/bin），不跟随完整 PATH：
    # 用户 PATH 首项可能命中同名包装脚本（本机 ~/.npm-global/bin/xdg-open 是
    # URL 捕获脚本，不是文件夹打开器），绝不能当系统 opener 启动。
    return shutil.which("xdg-open", path=os.defpath)


def _has_desktop_session() -> bool:
    if IS_WINDOWS or sys.platform == "darwin":
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def local_open_state() -> dict:
    """「本机打开所在文件夹」的启用策略：
    显式 BBM_WEBUI_LOCAL_OPEN=1/0 优先，否则自动判定——
    仅当服务监听回环地址、不在容器里、且本机有桌面会话与打开器时才允许。
    远程/容器部署一律禁用，只保留“复制目录”。"""
    raw = os.environ.get(LOCAL_OPEN_ENV, "").strip().lower()
    if raw in ("0", "false", "no", "off"):
        return {"enabled": False, "reason": f"已通过 {LOCAL_OPEN_ENV}=0 显式关闭"}
    if HOST.strip().lower() not in LOOPBACK_HOSTS:
        return {"enabled": False, "reason": "服务监听在非回环地址（远程部署），无法打开服务器本机文件夹"}
    if _in_container():
        return {"enabled": False, "reason": "容器内运行，没有可打开的本机桌面"}
    if not _has_desktop_session():
        return {"enabled": False, "reason": "未检测到图形桌面会话（DISPLAY / WAYLAND_DISPLAY）"}
    if _folder_opener() is None:
        return {"enabled": False, "reason": "系统里没有可用的文件夹打开器（xdg-open）"}
    return {"enabled": True, "reason": ""}


def is_local_request(request: Request) -> bool:
    return bool(
        request.client and request.client.host in LOOPBACK_HOSTS
        and request.url.hostname in LOOPBACK_HOSTS
        and request.headers.get("origin") in (None, str(request.base_url).rstrip("/"))
    )


def local_open_for_request(request: Request | None) -> dict:
    if request is not None and not is_local_request(request):
        return {"enabled": False, "reason": "只能从本机 WebUI 打开服务器文件。远程访问时请下载成品。"}
    return local_open_state()


def tailscale_ipv4() -> str | None:
    exe = shutil.which("tailscale")
    if not exe:
        return None
    try:
        result = subprocess.run([exe, "ip", "-4"], capture_output=True, text=True,
                                timeout=3, check=True)
        address = ipaddress.IPv4Address(result.stdout.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return str(address) if address in TAILSCALE_RANGE else None


def tailscale_access(request: Request) -> dict:
    address = tailscale_ipv4()
    return {
        "enabled": TAILSCALE_SETTING.is_file(),
        "active": tailscale_listener_ip is not None,
        "supported": HOST == "127.0.0.1",
        "editable": HOST == "127.0.0.1" and is_local_request(request),
        "url": f"http://{address}:{PORT}/" if address else None,
    }


def listener_sockets() -> list[socket.socket] | None:
    global tailscale_listener_ip
    if HOST != "127.0.0.1" or not TAILSCALE_SETTING.is_file():
        return None
    address = tailscale_ipv4()
    if not address:
        LOG.warning("Tailscale access enabled, but no local Tailscale IPv4 address was found")
        return None
    with contextlib.ExitStack() as cleanup:
        sockets = []
        for host in (HOST, address):
            sock = cleanup.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
            if os.name != "nt":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((host, PORT))
            except OSError:
                if host == HOST:
                    raise
                LOG.warning("Could not bind Tailscale address %s:%s", address, PORT)
                return None
            sockets.append(sock)
        cleanup.pop_all()
    tailscale_listener_ip = address
    print(f"[network] Tailscale http://{address}:{PORT}/", flush=True)
    return sockets


def _translation_output_path(name: str) -> Path:
    """翻译成品定位：只认书库内双语成品命名模式（正本/中间/试译/语言变体及其
    排版版本）的真实文件，不接受任意路径。"""
    p = safe_book_path(name)
    if (classify_bilingual_output(p.name) is None
            or p.suffix.lower().lstrip(".") not in TRANSLATION_OUTPUT_EXT):
        raise HTTPException(400, "只支持定位双语成品及其排版版本")
    if not p.is_file():
        raise HTTPException(404, "成品文件不存在")
    return p.resolve()


def _doc_output_path(doc_id: str, fmt: str) -> Path:
    """文档转换成品定位：doc_id + format 只从文档库登记表（DB）查回可信路径，
    客户端永远不直接给路径；越出文档库根目录的登记路径一律拒绝。"""
    if doc_router is None or DOCTASK is None:
        raise HTTPException(503, "文档处理子系统未挂载")
    from document_processing import config as dp_config, storage as dp_storage

    doc_id = str(doc_id or "").strip()
    if not doc_id or "/" in doc_id or "\\" in doc_id or ".." in doc_id:
        raise HTTPException(400, "非法的 doc_id")
    fmt = str(fmt or "").strip().lower()
    if not fmt:
        raise HTTPException(400, "缺少 format")

    base = dp_config.DocConfig()
    root = base.resolved_doc_root().expanduser().resolve()
    db_file = base.db_path()
    if not db_file.is_file():
        raise HTTPException(404, "文档库为空（还没有转换过文档）")
    found: Optional[str] = None
    with contextlib.closing(dp_storage.open_db(db_file)) as conn:
        for row in dp_storage.list_outputs(conn, doc_id):
            if str(row.get("fmt") or "").lower() == fmt:
                found = str(row.get("path") or "")
                break
    if not found:
        raise HTTPException(404, f"该文档没有登记过 {fmt} 格式的成品")
    p = Path(found).expanduser()
    if not p.is_absolute():
        p = root / p
    p = p.resolve()
    if not p.is_relative_to(root):
        raise HTTPException(400, "成品路径越出文档库目录，拒绝定位")
    if not p.is_file():
        raise HTTPException(404, "成品文件已不存在")
    return p


def _resolve_output(kind: str, name: Optional[str],
                    doc_id: Optional[str], fmt: Optional[str]) -> tuple[str, Path]:
    if kind == "translation":
        if not name:
            raise HTTPException(400, "缺少成品文件名 name")
        return "translation", _translation_output_path(name)
    if kind == "doc":
        return "doc", _doc_output_path(doc_id or "", fmt or "")
    raise HTTPException(400, "未知的成品类型 kind（translation / doc）")


def _open_file(path: Path) -> None:
    """用系统默认阅读器/关联程序打开本地受信任的输出文件（仅限白名单电子书/文档扩展名）。"""
    path = path.resolve()
    ext = path.suffix.lower().lstrip(".")
    if ext not in TRANSLATION_OUTPUT_EXT or not path.is_file():
        raise HTTPException(400, "不支持直接打开此文件类型")
    try:
        if IS_WINDOWS and hasattr(os, "startfile"):
            os.startfile(str(path))  # noqa: S606 - path resolved from allowlisted output store
            return
        opener = shutil.which("open") if sys.platform == "darwin" else shutil.which("xdg-open", path=os.defpath)
        if opener is None:
            raise HTTPException(500, "系统里没有可用的文件打开器")
        subprocess.Popen([opener, str(path)], cwd=str(PROJECT_ROOT),
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except HTTPException:
        raise
    except OSError as exc:
        raise HTTPException(500, f"打开文件失败：{exc}")


def _open_folder(path: Path) -> None:
    """在本机打开文件所在文件夹，或直接打开固定目录。
    固定 argv、不经过 shell，只使用解析后的可信路径。"""
    opener = _folder_opener()
    if opener is None:
        raise HTTPException(500, "系统里没有可用的文件夹打开器")
    path = path.resolve()
    try:
        if path.is_dir():
            args = [opener, str(path)]
        elif IS_WINDOWS:
            args = [opener, "/select,", str(path)]
        elif sys.platform == "darwin":
            args = [opener, "-R", str(path)]
        else:
            args = [opener, str(path.parent)]
        subprocess.Popen(args, cwd=str(PROJECT_ROOT),
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        raise HTTPException(500, f"启动文件管理器失败：{exc}")


# ---------------------------------------------------------------------------
# 任务管理器：子进程 + 日志广播 + 进度
# ---------------------------------------------------------------------------

class TaskEvent:
    def __init__(self, type_: str, **data: Any):
        self.payload = {"type": type_, "ts": time.time(), **data}


def _scrub_payload_urls(payload: dict) -> dict:
    """payload 里 URL 类字段（api_base / proxy）去掉 userinfo 凭据后的副本；
    任何持久化落盘（runs.json / last_task.json / schedule.json）前都必须过这里。"""
    out = dict(payload)
    for k in ("api_base", "proxy"):
        if isinstance(out.get(k), str):
            out[k] = scrub_url_credentials(out[k])
    return out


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
        self.streams_closing = False
        self.history: deque[dict] = deque(maxlen=240)  # 进度采样，前端画 sparkline
        self.started_by_scheduler = False
        self.active_model_source = "cloud"
        self.stop_requested = False
        self._reader_task: Optional[asyncio.Task] = None
        self.exit_code: Optional[int] = None
        self._pbar_seen: set[str] = set()
        self._secrets: list[str] = []  # 仅内存，用于日志掩码，绝不进 status/序列化
        # 运行持久化（runs.json / <run_id>/task.log）
        self.run_id: Optional[str] = None
        self.error_summary: Optional[str] = None
        self.cause: Optional[str] = None
        self._run_log_fh = None
        self._run_entry_base: dict = {}
        self._extra_outputs: list[Path] = []
        self._produced_output: Optional[Path] = None
        self._raw_pre_stat: Optional[tuple[int, int]] = None
        self.stage = "idle"  # idle | preparing | translating | ruby | azw3 | stopping | completed | failed
        self.stage_detail = ""
        self.plan: dict[str, bool] = {"trial": False, "ja_ruby": False, "auto_export_azw3": False}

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
        # 子进程异常行可能内嵌 socks5://user:pass@host 等代理凭据；logs 队列、
        # SSE 广播、持久 server.log、运行 task.log 四个出口共用同一行文本，统一脱敏。
        line = scrub_url_credentials(mask_secrets(line, *self._secrets))
        self.logs.append(line)
        if self._run_log_fh is not None:
            try:
                self._run_log_fh.write(line + "\n")
                self._run_log_fh.flush()
            except OSError:
                pass
        self.emit("log", line=line)
        LOG.info("task %s", line)

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=5000)
        self.subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self.subscribers.discard(q)

    def close_streams(self) -> None:
        self.streams_closing = True
        self.emit("shutdown")  # 唤醒阻塞在 q.get() 的连接，满队列会在下一轮自行退出

    # ---- 命令构建 ----
    @staticmethod
    def build_command(payload: dict, resume: bool) -> tuple[list[str], Path]:
        """生成 (命令行, 临时config路径)。密钥走临时 config，避免出现在进程参数里。
        api_style 决定翻译管线：anthropic → model:"claude"（book_maker/cli.py 会把通用
        api_key 映射为 claude_key，claude_translator 用 Anthropic(base_url) 请求）；
        openai → model:"chatgptapi"。model_name 原样传入。"""
        model_name = (payload.get("model_name") or "").strip()
        anthropic = (payload.get("api_style") or "").strip().lower() == "anthropic"

        api_base = (payload.get("api_base") or "").strip()
        cfg: dict[str, Any] = {
            "model": "claude" if anthropic else "chatgptapi",
            "api_base": api_base or ("https://api.anthropic.com" if anthropic
                                     else "https://api.openai.com/v1"),
        }
        if payload.get("api_key") or api_base:
            cfg["api_key"] = payload.get("api_key") or "local"
        if model_name:
            cfg["model_name"] = model_name
        if payload.get("language"):
            cfg["language"] = payload["language"]
        if payload.get("source_language"):
            cfg["source_language"] = payload["source_language"]  # 代码原样入库，cli 侧映射为可读名
        if payload.get("temperature") is not None:
            cfg["temperature"] = float(payload["temperature"])
        cfg["translation_profile"] = payload.get("translation_profile") or "standard"
        cfg["max_segment_chars"] = max(0, int(payload.get("max_segment_chars") or 0))
        if payload.get("single_sentence") and Path(payload.get("book", "")).suffix.lower() == ".epub":
            cfg["single_sentence"] = True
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
        model_source = str(payload.get("model_source") or "cloud").strip().lower()
        if model_source == "local":
            with _LOCAL_MODEL_SETUP_LOCK:
                if _LOCAL_MODEL_SETUP_STATE["state"] in ("running", "stopping"):
                    raise HTTPException(409, "本地模型正在配置或停止，暂不能启动翻译")
        book = safe_book_path(payload["book"])
        if not book.is_file() or book.suffix.lower().lstrip(".") not in SUPPORTED_EXT:
            raise HTTPException(404, f"书籍不存在: {payload['book']}")
        # 双语成品绝不能作为翻译源（调度器直连路径的兜底；/api/task/start 已提前拒绝）
        if classify_bilingual_output(book.name) is not None:
            raise HTTPException(400, f"双语成品不能作为翻译源，请选择原始书籍（成品文件：{book.name}）")

        # Trial runs always use a disposable copy, even if the request also
        # carries a stale restart option.
        restart = bool(payload.get("restart")) and not payload.get("test")
        revision = payload.pop("progress_revision", None)
        bin_info = inspect_bin(book) if not payload.get("test") else {}
        if not restart and not payload.get("test"):
            if bin_info["status"] == "corrupted":
                bp = bin_path_for(book)
                bak_note = ""
                try:
                    bak = create_timestamped_backup(bp, tag="corrupt")
                    bak_note = f"，并已备份至 {bak.name}"
                except Exception:
                    pass
                raise HTTPException(
                    409,
                    f"续译检查点 {bp.name} 已损坏（{bin_info['error']}），已原样保留原文件{bak_note}并阻止静默覆写。"
                    "请检查是否有可用的 .bak 备份，或在确认后清理缓存 / 勾选「从头重译」再开始。",
                )
        if model_source == "local":
            payload["local_model_key"] = local_model_state()["model_key"]
        self._source_hash = ""
        self._initial_progress = None
        if not payload.get("test"):
            state = _progress(book, bin_info)
            if revision is not None and revision != state["revision"]:
                raise HTTPException(409, "进度已变化，请刷新工作台 / Progress changed. Reload before starting.")
            if resume is None:
                resume = state["active"]
            if restart:
                resume = False
            if state["changed"]:
                raise HTTPException(409, "原书已变化，已保留断点 / Source changed. Progress kept.")
            if resume:
                if not state["count"]:
                    raise HTTPException(409, "没有可用断点 / No checkpoint to resume")
                if on_complete is not None:
                    # A scheduled continuation keeps its original segmentation.
                    for key, value in state["settings"].items():
                        if key not in ("model_source", "model_name", "local_model_key", "language", "source_language"):
                            payload[key] = value
                resume_state.validate(state, payload)
            self._source_hash = resume_state.digest(book)
            if not resume and (state["has_output"] or state["has_temp"] or bin_info["status"] != "missing"):
                _protect_before_restart(book, state)
                restart = True
            elif resume and state["has_output"]:
                # A restored checkpoint may coexist with an older finished translation.
                try:
                    if not snapshot_version(book, None, status="manual"):
                        raise OSError("missing output")
                except OSError as exc:
                    raise HTTPException(409, "无法备份正式译本，已取消续译 / Output backup failed") from exc
            self._initial_progress = resume_state.stamp(bin_path_for(book))

        preview_dir = None
        input_book = book
        if payload.get("test"):
            preview_dir = tempfile.TemporaryDirectory(prefix=".preview-", dir=book.parent)
            input_book = Path(preview_dir.name).resolve() / book.name
            shutil.copyfile(book, input_book)
            resume = False

        # api_style 单一解析点（手动 / 调度器共用）：显式传参 > config.json 存储覆盖
        # （云端）> 按 api_base 推导；本地模型恒 openai。解析结果同时驱动
        # build_command 的 provider 路由与 runs 记录，两者永不脱节。
        if (payload.get("model_source") or "cloud").strip().lower() == "local":
            payload["api_style"] = "openai"
        else:
            payload["api_style"] = derive_api_style(
                str(payload.get("api_base") or ""),
                explicit=payload.get("api_style"),
                stored=str(load_json(CONFIG_PATH, {}).get("api_style") or ""))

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
        self._extra_outputs = []
        self._produced_output = None
        raw_out = book.with_name(f"{book.stem}_bilingual{book.suffix.lower()}")
        if preview_dir is None and raw_out.is_file():
            st = raw_out.stat()
            self._raw_pre_stat = (st.st_mtime_ns, st.st_size)
        else:
            self._raw_pre_stat = None
        self.stage = "preparing"
        self.stage_detail = ""
        self.plan = {
            "trial": preview_dir is not None,
            "ja_ruby": bool(payload.get("ja_ruby")),
            "auto_export_azw3": bool(payload.get("auto_export_azw3")),
        }
        self.started_by_scheduler = on_complete is not None
        self.stop_requested = False
        with _LOCAL_MODEL_SETUP_LOCK:
            self.active_model_source = model_source
            self.state = "running"
        self._secrets = [s for s in (payload.get("api_key") or "",) if s]

        # 运行持久化：run_id + 本次运行的 task.log + runs.json 索引
        self.error_summary = None
        self.cause = None
        self._close_run_log()
        self.run_id = _new_run_id(book.stem)
        run_dir = RUNS_DIR / self.run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        self._run_log_fh = open(run_dir / "task.log", "a", encoding="utf-8")
        style = str(payload.get("api_style") or "").strip().lower()
        self._run_entry_base = {
            "run_id": self.run_id,
            "book": str(book),
            "book_name": book.name,
            "start_payload": self._sanitize_start_payload(payload),
            "model_source": str(payload.get("model_source") or "cloud"),
            "model_name": str(payload.get("model_name") or ""),
            # 上面的解析点已保证 openai/anthropic；此处仅兜底，记录实际使用的 style
            "api_style": style if style in _API_STYLES else "openai",
            "started_by_scheduler": self.started_by_scheduler,
            "status": "running",
            "started_at": now_str(),
            "finished_at": None,
            "exit_code": None,
            "error_summary": None,
            "cause": None,
            "log_path": str(run_dir / "task.log"),
            "outputs": [],
        }
        try:
            upsert_run_entry(dict(self._run_entry_base))
        except OSError as exc:
            LOG.warning("run index write failed run_id=%s error=%s", self.run_id, exc)

        LOG.info("task start book=%s resume=%s preview=%s scheduler=%s run_id=%s",
                 book.name, bool(resume), preview_dir is not None,
                 self.started_by_scheduler, self.run_id)
        if restart:
            self.push_log("[webui] 从头重译，已有译本和进度可在历史版本中查看")

        env = build_subprocess_env(
            os.environ,
            api_base=(payload.get("api_base") or "").strip(),
        )
        env["BBM_STRICT_RESUME"] = "1"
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
        except OSError as exc:
            self.state = "failed"
            self.finished_at = time.time()
            self.error_summary = f"启动翻译进程失败：{exc}"
            self.cause = "crash"
            self._finish_run_record("failed", None)
            raise
        self.pid = self.proc.pid
        LOG.info("task process started pid=%s book=%s", self.proc.pid, book.name)
        self._reader_task = asyncio.get_running_loop().create_task(self._reader(on_complete, input_book, book, preview_dir))
        save_json(LAST_TASK_PATH, _scrub_payload_urls(
            {k: v for k, v in payload.items() if k != "api_key"}))
        self.emit("status", **self.status())
        return self.status()

    # ---- 运行持久化 ----
    @staticmethod
    def _sanitize_start_payload(payload: dict) -> dict:
        """runs.json 的参数快照：剔除 api_key；api_base 过 safe_api_base（去凭据/敏感
        query/fragment）；proxy 等其余 URL 字段过 scrub_url_credentials（去 userinfo）。"""
        clean = {k: v for k, v in payload.items() if k != "api_key"}
        if "api_base" in clean:
            clean["api_base"] = safe_api_base(str(clean.get("api_base") or ""))
        return _scrub_payload_urls(clean)

    def _close_run_log(self) -> None:
        if self._run_log_fh is not None:
            with contextlib.suppress(OSError):
                self._run_log_fh.close()
            self._run_log_fh = None

    def _collect_run_outputs(self) -> list[dict]:
        """本次运行这本书在书库里的成品清单（正本/试译/注音/AZW3；不含 _bilingual_temp）。"""
        if not self.book:
            return []
        book = Path(self.book)
        candidates: list[Path] = []
        if self._produced_output is not None:
            candidates.append(self._produced_output)
        candidates.extend(find_edition_outputs(book, "canonical"))
        candidates.extend(find_edition_outputs(book, "preview"))
        candidates.extend(self._extra_outputs)
        seen: set[str] = set()
        rows = []
        for p in candidates:
            if p.name in seen or not p.is_file():
                continue
            seen.add(p.name)
            rows.append({"file": p.name, "format": p.suffix.lower().lstrip("."),
                         "size": p.stat().st_size})
        return rows

    async def _run_post_process(
        self, book: Path, preview: bool, payload: dict, produced: Optional[Path] = None,
    ) -> None:
        """翻译成功后可选执行：离线日语注音 + Calibre AZW3 导出（失败不影响已完成的译本）。"""
        if book.suffix.lower() != ".epub":
            return
        if produced is None:
            produced = find_preview_output(book) if preview else find_canonical_output(book)
        if produced is None or not produced.is_file():
            return
        export_source = produced
        naming_style = _current_naming_style()
        tgt_lang = str(payload.get("language") or _default_target_lang())
        if payload.get("ja_ruby"):
            kana = bool(payload.get("ja_kana", True))
            loans = bool(payload.get("ja_loans", True))
            short_pairs = bool(payload.get("ja_short_pairs", False))
            single = bool(payload.get("single_translate"))
            target_lang = tgt_lang.lower()
            if not kana and not loans:
                self.push_log("[webui] 日语注音已启用但未勾选假名或外来词，已跳过注音")
            elif single and not re.match(r"^(?:ja|jpn)(?:[-_]|$)", target_lang):
                self.push_log("[webui] 仅译文模式下不含日文原文，已跳过日语注音")
            else:
                side = "translation" if single else "source"
                use_short = short_pairs and not single
                suffix = japanese.study_suffix(use_short)
                src_lang = _infer_book_src_lang(
                    book, str(payload.get("source_language") or ""), ja_hint=(side == "source")
                )
                study_name = build_output_filename(
                    book.stem,
                    ".epub",
                    style=naming_style,
                    edition="preview" if preview else "canonical",
                    src_lang=src_lang,
                    tgt_lang=tgt_lang,
                    study=suffix,
                )
                study_target = book.with_name(study_name)
                mode_label = "短段对照" if use_short else "原段落"
                self.stage = "ruby"
                self.stage_detail = study_target.name
                self.emit("status", **self.status())
                self.push_log(f"[webui] 正在添加日语注音（{mode_label}）：{study_target.name} …")
                try:
                    def _build_study() -> None:
                        terms_path = terms_path_for(book)
                        terms = (load_terms(terms_path)
                                 if terms_path.is_file() and not terms_path.is_symlink() and side != "translation"
                                 else [])
                        guide = japanese.ReadingGuide(terms)
                        with tempfile.TemporaryDirectory(dir=book.parent, prefix=".ja-study-") as work:
                            staged = Path(work) / study_target.name
                            japanese.export(
                                produced, staged, kana, loans, side,
                                guide=guide, short_pairs=use_short,
                            )
                            staged.replace(study_target)

                    with _publishing(study_target.name):
                        await asyncio.to_thread(_build_study)
                    self._extra_outputs.append(study_target)
                    export_source = study_target
                    self.push_log(f"[webui] ✓ 已生成日语注音版：{study_target.name}")
                except ImportError:
                    self.push_log("[webui] ⚠ 日语词典尚未安装，无法自动添加注音（双语 EPUB 已保留）")
                except Exception as exc:  # noqa: BLE001
                    LOG.exception("post-translation japanese ruby failed book=%s", book.name)
                    self.push_log(f"[webui] ⚠ 日语注音生成失败（双语 EPUB 已保留）：{exc}")

        if payload.get("auto_export_azw3"):
            if preview and export_source == produced:
                self.push_log("[webui] 试译模式未启用日语注音，已跳过自动 AZW3 导出")
            else:
                self.stage = "azw3"
                self.stage_detail = export_source.name
                self.emit("status", **self.status())
                self.push_log(f"[webui] 正在导出 Kindle AZW3：{export_source.name} …")
                try:
                    with _publishing(export_source.name):
                        resp = await _convert_output(ExportPayload(name=export_source.name, format="azw3"))
                    data = json.loads(resp.body)
                    if data.get("ok") and data.get("name"):
                        azw3_path = safe_book_path(str(data["name"]))
                        self._extra_outputs.append(azw3_path)
                        self.push_log(f"[webui] ✓ 已导出 Kindle AZW3：{data['name']}")
                    else:
                        self.push_log(
                            f"[webui] ⚠ AZW3 导出失败（EPUB 成品已保留）：{data.get('error') or '未知错误'}"
                        )
                except Exception as exc:  # noqa: BLE001
                    LOG.exception("post-translation azw3 export failed book=%s", book.name)
                    self.push_log(f"[webui] ⚠ AZW3 导出失败（EPUB 成品已保留）：{exc}")

    def _finish_run_record(self, status: str, exit_code: Optional[int],
                           lines: Optional[list[str]] = None) -> None:
        """终态落盘：失败时归因；状态变化即重写该条。
        同时清理含明文 api_key 的临时 task_config.json（子进程已结束，不再需要）。"""
        self._close_run_log()
        with contextlib.suppress(OSError):
            (RUNS_DIR / "task_config.json").unlink(missing_ok=True)
        if not self._run_entry_base:
            return
        if status == "failed" and self.error_summary is None:
            self.cause, self.error_summary = classify_failure(list(lines or []), exit_code)
        started_at = self.started_at or self.finished_at or time.time()
        duration_ms = int(max(0, (self.finished_at or time.time()) - started_at) * 1000)
        entry = dict(self._run_entry_base)
        entry.update({
            "status": status,
            "finished_at": now_str(),
            "exit_code": exit_code,
            "error_summary": self.error_summary,
            "cause": self.cause,
            "outputs": self._collect_run_outputs(),
            "duration_ms": duration_ms,
        })
        try:
            upsert_run_entry(entry)
        except OSError as exc:
            LOG.warning("run index write failed run_id=%s error=%s", self.run_id, exc)

    async def _reader(
        self, on_complete: Optional[Callable[[], None]], input_book: Path,
        book: Path, preview_dir: Optional[tempfile.TemporaryDirectory],
    ) -> None:
        proc = self.proc
        assert proc and proc.stdout
        loop = asyncio.get_running_loop()
        read_aborted = False
        try:
            while True:
                line = await loop.run_in_executor(None, proc.stdout.readline)
                if line == "":
                    break
                self._ingest(line)
        except BaseException:
            read_aborted = True
            raise
        finally:
            if read_aborted:
                with contextlib.suppress(Exception):
                    if proc.poll() is None:
                        proc.terminate()
                with contextlib.suppress(Exception):
                    proc.stdout.close()
            code = await loop.run_in_executor(None, proc.wait)
            with contextlib.suppress(Exception):
                proc.stdout.close()
            start_payload = dict(self._run_entry_base.get("start_payload") or {})
            if preview_dir is not None:
                try:
                    if code == 0 and not self.stop_requested:
                        result = input_book.with_name(f"{input_book.stem}_bilingual{input_book.suffix.lower()}")
                        target_preview = _preview_output_path(
                            book,
                            src_lang=str(start_payload.get("source_language") or ""),
                            tgt_lang=str(start_payload.get("language") or _default_target_lang()),
                            ja_hint=bool(start_payload.get("ja_ruby")),
                        )
                        result.replace(target_preview)
                        for stale in find_edition_outputs(book, "preview"):
                            if stale != target_preview:
                                with contextlib.suppress(OSError):
                                    stale.unlink(missing_ok=True)
                        self._produced_output = target_preview
                except OSError as exc:
                    self.push_log(f"[webui] 试译导出失败：{exc}")
                    code = 1
                finally:
                    preview_dir.cleanup()
            self.exit_code = code
            self.finished_at = time.time()
            duration = int((self.finished_at - (self.started_at or self.finished_at)))
            LOG.info("task finish book=%s state=%s exit_code=%s duration_s=%s done=%s",
                     book.name, self.state if not self.stop_requested else "idle",
                     code, duration, self.done)
            done = read_bin_count(book) if preview_dir is None else None
            if done is not None:
                self.done = done if self.stop_requested or code != 0 else max(self.done, done)
            if done and preview_dir is None:
                try:
                    if resume_state.stamp(bin_path_for(book)) != self._initial_progress:
                        resume_state.remember(book, self._run_entry_base["start_payload"],
                                              self.stop_requested or code != 0, self._source_hash)
                except (OSError, HTTPException) as exc:
                    self.push_log(f"[webui] 未能保存续译设置：{exc}")
            if self.stop_requested:
                # 用户/调度器主动停止：无论退出码如何都视为正常停止
                self.state = "idle"
                self.stage = "idle"
                self.stage_detail = ""
                self.push_log("[webui] ■ 试译已停止" if preview_dir is not None
                              else f"[webui] ■ 已停止，已保存 {done or 0} 段进度")
                self._finish_run_record("stopped", code)
            elif code == 0:
                if preview_dir is None:
                    raw_out = book.with_name(f"{book.stem}_bilingual{book.suffix.lower()}")
                    raw_fresh = False
                    if raw_out.is_file():
                        st = raw_out.stat()
                        raw_fresh = self._raw_pre_stat is None or (st.st_mtime_ns, st.st_size) != self._raw_pre_stat
                    if raw_fresh:
                        target_out = _canonical_output_path(
                            book,
                            src_lang=str(start_payload.get("source_language") or ""),
                            tgt_lang=str(start_payload.get("language") or _default_target_lang()),
                            ja_hint=bool(start_payload.get("ja_ruby")),
                        )
                        try:
                            if target_out != raw_out:
                                raw_out.replace(target_out)
                            for stale in find_edition_outputs(book, "canonical"):
                                if stale != target_out:
                                    with contextlib.suppress(OSError):
                                        stale.unlink(missing_ok=True)
                            self._produced_output = target_out
                        except OSError as exc:
                            self.push_log(f"[webui] ⚠ 输出重命名失败，保留原文件名：{exc}")
                            self._produced_output = raw_out
                    else:
                        self._produced_output = find_canonical_output(book)
                    if self._produced_output is not None and self._produced_output.is_file():
                        with contextlib.suppress(OSError):
                            _temp_output(book).unlink(missing_ok=True)
                if start_payload.get("ja_ruby") or start_payload.get("auto_export_azw3"):
                    await self._run_post_process(
                        book, preview_dir is not None, start_payload, produced=self._produced_output
                    )
                self.state = "completed"
                self.stage = "completed"
                self.stage_detail = ""
                self.push_log("[webui] ✓ 任务完成")
                self._finish_run_record("completed", code)
                if preview_dir is None:
                    try:
                        snapshot_version(book, self.run_id, status="completed")
                    except (OSError, RuntimeError) as exc:
                        self.push_log(f"[webui] 版本快照失败：{exc}")
                if on_complete is not None:
                    on_complete()
            else:
                self.state = "failed"
                self.stage = "failed"
                self.stage_detail = ""
                # 失败文案给出人可读的下一步 + 日志路径（先归因再推送，
                # _finish_run_record 里已有 error_summary 时不会重复归因）
                if self.error_summary is None:
                    self.cause, self.error_summary = classify_failure(list(self.logs), code)
                summary = self.error_summary or f"任务异常退出 (code={code})"
                log_hint = f"（日志：{RUNS_DIR / self.run_id / 'task.log'}）" if self.run_id else ""
                self.push_log(f"[webui] ✗ 任务失败：{summary}{log_hint}")
                self._finish_run_record("failed", code, list(self.logs))
            # 进程已回收：先归零 pid/proc 再发出终态事件，避免 /api/task/status 持续暴露已退出 PID
            self.pid = None
            self.proc = None
            self._sample(force=True)
            self.emit("status", **self.status())

    def _ingest(self, line: str) -> None:
        m = TQDM_RE.search(line)
        if m:
            if self.stage == "preparing":
                self.stage = "translating"
                self.emit("status", **self.status())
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
        self._sample(force=bool(m))

    def _sample(self, force: bool = False) -> None:
        if self.total:
            now = time.time()
            pct = round(self.done / self.total * 100, 1)
            if not force and self.history:
                last = self.history[-1]
                if last["done"] == self.done and (now - last["t"]) < 2.0:
                    return
            if self.rate and self.rate > 0 and self.done < self.total:
                secs = (self.total - self.done) / self.rate
                self.eta = str(timedelta(seconds=int(secs))).rjust(8, "0")
            speed = self._speed()
            self.history.append({"t": now, "done": self.done, "pct": pct, "speed": speed})
            self.emit("progress", done=self.done, total=self.total, pct=pct,
                      rate=self.rate, eta=self.eta, speed=speed)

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
        proc = self.proc
        if self.state != "running" or not proc:
            return self.status()
        self.state = "stopping"
        self.stage = "stopping"
        self.stage_detail = ""
        self.stop_requested = True
        LOG.info("task stop requested book=%s pid=%s", self.book_name, self.pid)
        self.emit("status", **self.status())
        self.push_log("[webui] 正在停止：发送中断信号，进度将自动保存 (.bin)…")
        loop = asyncio.get_running_loop()
        try:
            if IS_WINDOWS:
                proc.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                proc.send_signal(signal.SIGINT)
        except Exception:
            with contextlib.suppress(Exception):
                proc.terminate()

        async def _wait() -> None:
            await loop.run_in_executor(None, proc.wait)

        try:
            await asyncio.wait_for(_wait(), timeout=12)
        except asyncio.TimeoutError:
            self.push_log("[webui] 优雅停止超时，强制结束进程（已完成段落进度已即时落盘）")
            with contextlib.suppress(Exception):
                proc.terminate()
            try:
                await asyncio.wait_for(_wait(), timeout=5)
            except asyncio.TimeoutError:
                with contextlib.suppress(Exception):
                    proc.kill()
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
            "run_id": self.run_id,
            "error_summary": self.error_summary,
            "cause": self.cause,
            "log_path": str(RUNS_DIR / self.run_id / "task.log") if self.run_id else None,
            "stage": self.stage,
            "stage_detail": self.stage_detail,
            "plan": dict(self.plan),
        }


TASK = TaskManager()


# ---------------------------------------------------------------------------
# 定时计划：按星期、多每日时间窗口（支持跨天）自动运行/续译，窗口外自动暂停
# ---------------------------------------------------------------------------

WEEKDAYS_ALL = (1, 2, 3, 4, 5, 6, 7)  # ISO：1=周一 … 7=周日
TIME_PATTERN = r"([01]\d|2[0-3]):[0-5]\d"
WEEK_MINUTES = 7 * 1440


def parse_hm(value: str) -> int:
    """校验 HH:MM 并换算为当日分钟数；不合法时抛 ValueError。"""
    if not isinstance(value, str) or not re.fullmatch(TIME_PATTERN, value):
        raise ValueError(f"时间格式应为 HH:MM：{value!r}")
    h, m = value.split(":")
    return int(h) * 60 + int(m)


def windows_overlap(windows: list[tuple[str, str]], weekdays: set[int]) -> bool:
    """判断 (星期, 窗口) 组合在一周循环里是否有交集。

    每个窗口展开为所属星期的半开区间 [开始, 结束)，跨天窗口长度取模回绕；
    周日窗口溢出到周一的部分经 ±一周平移比较。相邻（结束=开始）不算重叠。
    """
    spans: list[tuple[int, int]] = []
    for start_hm, end_hm in windows:
        s, e = parse_hm(start_hm), parse_hm(end_hm)
        length = (e - s) % 1440  # start != end 保证非零
        for wd in weekdays:
            spans.append(((wd - 1) * 1440 + s, length))
    for i, (a_start, a_len) in enumerate(spans):
        for b_start, b_len in spans[i + 1:]:
            for shift in (-WEEK_MINUTES, 0, WEEK_MINUTES):
                b_shift = b_start + shift
                if a_start < b_shift + b_len and b_shift < a_start + a_len:
                    return True
    return False


class ScheduleManager:
    def __init__(self) -> None:
        data = load_json(SCHEDULE_PATH, {})
        self.enabled: bool = bool(data.get("enabled"))
        self.weekdays: set[int] = self._load_weekdays(data)
        self.windows: list[tuple[str, str]] = self._load_windows(data)
        self.auto_resume: bool = data.get("auto_resume", True)
        legacy_task = data.get("task", {})
        saved_queue = data.get("queue")
        def clean_saved_task(item: dict) -> dict:
            clean = dict(item)
            clean.pop("api_key", None)
            clean.pop("resume", None)
            clean.pop("restart", None)
            return _scrub_payload_urls(clean)

        if isinstance(saved_queue, list):
            self.queue: list[dict] = [clean_saved_task(item) for item in saved_queue if isinstance(item, dict)]
        else:
            self.queue = [clean_saved_task(legacy_task)] if isinstance(legacy_task, dict) and legacy_task.get("book") else []
        try:
            stored_index = int(data.get("queue_index", 0))
        except (TypeError, ValueError):
            stored_index = 0
        saved_completed = data.get("completed_books")
        if isinstance(saved_completed, list):
            self.completed_books: set[str] = {str(name).casefold() for name in saved_completed if name}
        else:
            legacy_end = len(self.queue) if data.get("completed") else max(0, stored_index)
            self.completed_books = {
                Path(item.get("book", "")).name.casefold()
                for item in self.queue[:legacy_end] if item.get("book")
            }
        if self.queue:
            self.queue_index = next(
                (i for i, item in enumerate(self.queue)
                 if Path(item.get("book", "")).name.casefold() not in self.completed_books),
                len(self.queue) - 1,
            )
            self.completed = all(
                Path(item.get("book", "")).name.casefold() in self.completed_books
                for item in self.queue
            )
            self.task: dict = self.queue[self.queue_index]
        else:
            self.queue_index = 0
            self.task = clean_saved_task(legacy_task) if isinstance(legacy_task, dict) else {}
            self.completed = bool(data.get("completed"))
        self.attempted_window: Optional[str] = None
        self.revision = 0
        # 用户手动停止调度任务后挂起自动调度；旧 JSON 无此键 → False（默认可自动运行）
        self.manual_stop: bool = bool(data.get("manual_stop"))
        self.events: deque[str] = deque(maxlen=200)
        self._loop: Optional[asyncio.Task] = None

    # ---- 持久化 ----
    def save(self) -> None:
        save_json(SCHEDULE_PATH, {
            "enabled": self.enabled,
            # start/end 是第一窗口的兼容镜像，旧客户端与旧 JSON 继续可用
            "start": self.start_hm, "end": self.end_hm,
            "weekdays": sorted(self.weekdays),
            "windows": [{"start": s, "end": e} for s, e in self.windows],
            "auto_resume": self.auto_resume, "task": self.task,
            "queue": self.queue, "queue_index": self.queue_index,
            "completed_books": sorted(self.completed_books),
            "completed": self.completed,
            "manual_stop": self.manual_stop,
        })

    def request_manual_stop(self) -> None:
        """用户经 /api/task/stop 手动停止调度器启动的任务：挂起自动调度并立即落盘
        （save_json 为 tmp+replace 原子写，服务重启后依然生效）。
        与 tick 的窗口结束自动暂停区分：后者绝不设本标记，下个窗口照常续译。
        只有明确的用户操作（保存 enabled=true 的计划 / 替换队列）才会清除。"""
        self.manual_stop = True
        self.save()
        self.log("任务被手动停止：后续窗口不再自动启动或续译；"
                 "重新保存启用的计划或替换队列可恢复自动调度")

    def log(self, msg: str) -> None:
        line = f"{now_str()}  {msg}"
        self.events.append(line)
        LOG.info("schedule %s", msg)

    # ---- 加载与兼容镜像 ----
    @staticmethod
    def _load_weekdays(data: dict) -> set[int]:
        raw = data.get("weekdays")
        if isinstance(raw, list):
            values = {int(item) for item in raw
                      if isinstance(item, (int, str)) and str(item).isdigit()
                      and int(item) in WEEKDAYS_ALL}
            if values:
                return values
        return set(WEEKDAYS_ALL)

    @staticmethod
    def _load_windows(data: dict) -> list[tuple[str, str]]:
        raw = data.get("windows")
        windows: list[tuple[str, str]] = []
        if isinstance(raw, list):
            for item in raw:
                if not isinstance(item, dict):
                    continue
                start, end = str(item.get("start", "")), str(item.get("end", ""))
                try:
                    parse_hm(start), parse_hm(end)
                except ValueError:
                    continue
                if start != end:
                    windows.append((start, end))
        if windows:
            return windows
        # 旧 JSON：单一 start/end 窗口迁移
        start, end = str(data.get("start", "23:00")), str(data.get("end", "07:00"))
        try:
            parse_hm(start), parse_hm(end)
        except ValueError:
            start, end = "23:00", "07:00"
        return [(start, end)] if start != end else [("23:00", "07:00")]

    @property
    def start_hm(self) -> str:
        return self.windows[0][0]

    @start_hm.setter
    def start_hm(self, value: str) -> None:
        self.windows = [(value, self.windows[0][1]), *self.windows[1:]]

    @property
    def end_hm(self) -> str:
        return self.windows[0][1]

    @end_hm.setter
    def end_hm(self, value: str) -> None:
        self.windows = [(self.windows[0][0], value), *self.windows[1:]]

    # ---- 时间窗口 ----
    @staticmethod
    def _to_min(hm: str) -> int:
        h, m = hm.split(":")
        return int(h) * 60 + int(m)

    def _active_window(self, dt: datetime) -> Optional[tuple[datetime, datetime]]:
        """当前时刻命中的 (窗口开始时刻, 窗口结束时刻)；跨天窗口归属开始日。"""
        day0 = dt.replace(hour=0, minute=0, second=0, microsecond=0)
        cur = dt.hour * 60 + dt.minute
        for start_hm, end_hm in self.windows:
            s, e = self._to_min(start_hm), self._to_min(end_hm)
            if s < e:
                if s <= cur < e and dt.isoweekday() in self.weekdays:
                    return (day0 + timedelta(minutes=s), day0 + timedelta(minutes=e))
            elif s > e:  # 跨天：凌晨尾段归属昨天的开始日
                if cur >= s:
                    if dt.isoweekday() in self.weekdays:
                        return (day0 + timedelta(minutes=s), day0 + timedelta(minutes=e + 1440))
                elif cur < e:
                    if (dt - timedelta(days=1)).isoweekday() in self.weekdays:
                        return (day0 - timedelta(minutes=1440 - s), day0 + timedelta(minutes=e))
        return None

    def in_window(self, dt: Optional[datetime] = None) -> bool:
        return self._active_window(dt or datetime.now()) is not None

    def next_edge(self, now: Optional[datetime] = None) -> tuple[str, datetime]:
        """返回 (动作, 发生时刻)：窗口内 → ('stop', 当前窗口结束)；窗口外 → ('start', 下次开工)。"""
        now = now or datetime.now()
        active = self._active_window(now)
        if active:
            return ("stop", active[1])
        today = now.replace(hour=0, minute=0, second=0, microsecond=0)
        for day_offset in range(8):
            day0 = today + timedelta(days=day_offset)
            if day0.isoweekday() not in self.weekdays:
                continue
            candidates = [day0 + timedelta(minutes=self._to_min(start_hm))
                          for start_hm, _ in self.windows]
            upcoming = [c for c in candidates if c > now]
            if upcoming:
                return ("start", min(upcoming))
        raise AssertionError("一星期内必有窗口起点，不应到达此处")

    # ---- 主循环 ----
    async def run(self) -> None:
        self.log("调度器已启动")
        while True:
            await asyncio.sleep(15)
            try:
                await self.tick()
            except Exception as exc:  # 调度器自身错误不应致命
                self.log(f"调度器错误: {exc}")

    def _mark_queue_item_complete(self, book_name: str) -> None:
        if self.queue:
            self.completed_books.add(Path(book_name).name.casefold())
            self.queue_index = next(
                (i for i, item in enumerate(self.queue)
                 if Path(item.get("book", "")).name.casefold() not in self.completed_books),
                len(self.queue) - 1,
            )
            self.task = self.queue[self.queue_index]
            self.completed = all(
                Path(item.get("book", "")).name.casefold() in self.completed_books
                for item in self.queue
            )
            if self.completed:
                self.save()
                self.log("计划队列已完成")
                return
            self.attempted_window = None
            self.save()
            self.log(f"队列已完成一本，准备启动第 {self.queue_index + 1} 项")
            return
        self.completed = True
        self.save()
        self.log("计划队列已完成")

    async def tick(self) -> None:
        now = datetime.now()
        in_win = self.enabled and self.in_window(now)
        if TASK.state == "running" and TASK.started_by_scheduler and not in_win:
            self.log("已离开运行窗口或停用计划，正在暂停任务")
            await TASK.stop()
            return
        current_task = self.queue[self.queue_index] if self.queue else self.task
        if not in_win or not current_task.get("book") or self.completed or self.manual_stop:
            return
        if TASK.state in ("running", "stopping"):
            return

        active = self._active_window(now)
        if active is None:  # 不可达：in_win 已确认在窗内
            return
        # 窗口实例以“所属星期的开始时刻”唯一标识：每个所选窗口最多启动一次，
        # 跨天凌晨尾段与同一窗口的开始日共用同一标识，周日→周一回绕自然区分。
        window = active[0].isoformat(timespec="minutes")
        if self.attempted_window == window:
            return

        self.attempted_window = window
        revision = self.revision

        def complete() -> None:
            if self.revision == revision:
                self._mark_queue_item_complete(task["book"])

        window_desc = "、".join(f"{s}-{e}" for s, e in self.windows)
        self.log(f"进入运行窗口 {window_desc}，自动启动任务")
        try:
            task = self.queue[self.queue_index] if self.queue else self.task
            book = safe_book_path(task["book"])
            existing_output = find_canonical_output(book)
            if existing_output is not None and existing_output.is_file() and not (self.auto_resume and _progress(book)["active"]):
                self.log(f"跳过已有双语成品的书籍：{book.name}")
                self._mark_queue_item_complete(book.name)
                return
            source = (task.get("model_source") or "").strip().lower()
            if source in ("cloud", "local"):
                # 新档案：到点才按 model_source 解析接口与密钥——本地端口 / 云端 Key
                # 始终用最新 profile，计划档案里永远没有 api_key。
                # resolved 里的空值（如云端暂未配置）不覆盖任务存档值
                resolved = resolve_model_profile(source)
                payload = {**task,
                           **{k: v for k, v in resolved.items() if v not in ("", None)}}
                if source == "local":
                    # 定时任务同样过本地健康门禁：服务未就绪就推迟到下个窗口，
                    # 绝不启动注定失败的翻译（不写空检查点、不产生失败重试循环）
                    await ensure_local_service_ready(
                        resolved["api_base"], resolved["model_name"])
            else:
                # 旧档案（无 model_source）：沿用旧语义——存档 api_base 优先，
                # Key 仅当与云端配置同源时携带
                config = load_json(CONFIG_PATH, {})
                base = task.get("api_base", config.get("api_base", ""))
                same_base = (base or "").rstrip("/") == (config.get("api_base") or "").rstrip("/")
                payload = {**task, "api_base": base,
                           "model_name": task.get("model_name") or config.get("model_name"),
                           "api_key": config.get("api_key", "") if same_base else "",
                           "model_source": "cloud"}
            resume = self.auto_resume and read_bin_count(book)
            await TASK.start(payload, resume=bool(resume), on_complete=complete)
        except Exception as exc:
            self.log(f"自动启动失败，下个运行窗口重试：{exc}")

    def status(self) -> dict:
        action, when = self.next_edge()
        countdown = max(0, int((when - datetime.now()).total_seconds()))
        return {
            "enabled": self.enabled, "start": self.start_hm, "end": self.end_hm,
            "weekdays": sorted(self.weekdays),
            "windows": [{"start": s, "end": e} for s, e in self.windows],
            "auto_resume": self.auto_resume, "has_task": bool(self.task.get("book")),
            "completed": self.completed,
            "task_book": Path(self.task["book"]).name if self.task.get("book") else None,
            "task_model_source": self.task.get("model_source") or "cloud",
            "task_source_language": self.task.get("source_language") or "auto",
            "task_language": self.task.get("language") or None,
            "queue_index": self.queue_index,
            "queue_length": len(self.queue),
            "queue": [
                {
                    **{key: value for key, value in item.items()
                       if key not in {"api_key", "resume", "restart"}},
                    "book": Path(item.get("book", "")).name,
                        "state": ("completed" if Path(item.get("book", "")).name.casefold() in self.completed_books
                                  else "current" if i == self.queue_index else "pending"),
                }
                for i, item in enumerate(self.queue)
            ],
            "in_window": bool(self.enabled and self.in_window()),
            "manual_stop": self.manual_stop,
            "next_action": action, "next_at": when.isoformat(timespec="seconds"),
            "countdown": countdown,
            "timezone": server_timezone(),
            "events": list(self.events)[-50:],
        }


SCHEDULER = ScheduleManager()


# ---------------------------------------------------------------------------
# FastAPI 应用
# ---------------------------------------------------------------------------

app = FastAPI(title="Bilingual Book Maker WebUI", version="1.0.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


@app.middleware("http")
async def check_tailscale_origin(request: Request, call_next):
    origin = request.headers.get("origin")
    local_address = (request.scope.get("server") or (None,))[0]
    if tailscale_listener_ip and local_address == tailscale_listener_ip:
        # A page served by another site must not use this private listener's APIs.
        if (request.url.hostname != tailscale_listener_ip
                or origin not in (None, str(request.base_url).rstrip("/"))):
            return JSONResponse(status_code=403, content={"detail": "请直接访问 Mollibrary 的 WebUI"})
    return await call_next(request)


def recover_stale_runs() -> dict:
    """启动清扫：server.py 崩溃/强杀后 runs.json 里残留的 running 记录改为 failed，
    并删除遗留的含明文密钥的临时 task_config.json（绝不触碰检查点/正本）。"""
    changed = 0
    rows = []
    for row in load_runs_index():
        if row.get("status") == "running":
            row = dict(row)
            row.update({
                "status": "failed",
                "finished_at": now_str(),
                "error_summary": "服务重启前任务被中断（进程已随服务器退出）；可从检查点续译",
                "cause": "crash",
            })
            changed += 1
        rows.append(row)
    if changed:
        with contextlib.suppress(OSError):
            save_runs_index(rows)
    cfg_removed = False
    cfg_file = RUNS_DIR / "task_config.json"
    if cfg_file.is_file():
        with contextlib.suppress(OSError):
            cfg_file.unlink()
            cfg_removed = True
    return {"reconciled": changed, "config_removed": cfg_removed}


@app.on_event("startup")
async def _startup() -> None:
    LOG.info("server start host=%s port=%s books_dir=%s python=%s",
             HOST, PORT, BOOKS_DIR, sys.version.split()[0])
    info = await asyncio.get_running_loop().run_in_executor(None, recover_stale_runs)
    if info["reconciled"] or info["config_removed"]:
        LOG.info("startup stale-run recovery: %s", info)
    SCHEDULER._loop = asyncio.get_running_loop().create_task(SCHEDULER.run())


# ---------------- 基础信息 ----------------

@app.on_event("shutdown")
async def _shutdown() -> None:
    LOG.info("server shutdown")
    if SCHEDULER._loop is not None:
        SCHEDULER._loop.cancel()
    await TASK.stop()
    if TASK._reader_task is not None:
        await TASK._reader_task
    # 阶段4：优雅关闭时同步停止文档处理任务，避免 make_ebook.py 子进程沦为孤儿
    # （只调用其公开 stop()，不修改 document_processing/ 子系统内部实现）
    if DOCTASK is not None:
        try:
            await DOCTASK.stop()
            if getattr(DOCTASK, "_reader_task", None) is not None:
                await DOCTASK._reader_task
        except Exception as exc:  # noqa: BLE001 - 关闭清扫失败不能阻断退出
            LOG.warning("doc task shutdown failed: %s", exc)


@app.exception_handler(Exception)
async def _unhandled_exception(request: Request, exc: Exception) -> JSONResponse:
    """兜底记录未处理异常：只记路径与脱敏后的异常摘要（SDK/代理报错偶尔回显
    api_key 或代理 userinfo），绝不透传原始 exc_info/ body / query。"""
    text = mask_secrets(scrub_url_credentials(f"{type(exc).__name__}: {exc}"), *TASK._secrets)
    LOG.error("unhandled exception on %s %s: %s",
              request.method, request.url.path, text[:400])
    return JSONResponse(status_code=500, content={"detail": "服务器内部错误，详情见 WebUI 日志"})


@app.get("/api/info")
async def info(request: Request = None) -> dict:
    open_state = local_open_for_request(request)
    return {
        "version": "1.0.0", "books_dir": str(BOOKS_DIR),
        "loose_books": book_workspace.count_loose_files(BOOKS_DIR, SUPPORTED_EXT),
        "runs_dir": str(RUNS_DIR),
        "providers": PROVIDERS,
        "python": sys.version.split()[0],
        "time": now_str(),
        "timezone": server_timezone(),
        "library_tools": True, "progress_versions": True,
        "local_open": open_state["enabled"],
        "local_open_reason": open_state["reason"],
        "calibre": dict(_calibre_probe()),
        "epubcheck": dict(_epubcheck_probe()),
        "locations": _settings_locations(),
    }


class TailscaleAccessPayload(BaseModel):
    enabled: bool


@app.get("/api/network/tailscale")
def get_tailscale_access(request: Request) -> dict:
    return tailscale_access(request)


@app.put("/api/network/tailscale")
def set_tailscale_access(payload: TailscaleAccessPayload, request: Request) -> dict:
    if not is_local_request(request):
        raise HTTPException(403, "请在服务器本机打开 WebUI 后修改 Tailscale 设置")
    if HOST != "127.0.0.1":
        raise HTTPException(409, "此设置需要 WebUI 首先监听 127.0.0.1")
    state = tailscale_access(request)
    if payload.enabled:
        if not state["url"]:
            raise HTTPException(409, "未检测到 Tailscale IPv4，请先登录并连接 Tailscale")
        TAILSCALE_SETTING.touch()
    else:
        TAILSCALE_SETTING.unlink(missing_ok=True)
    return {**state, "enabled": payload.enabled}


@app.get("/api/languages")
async def languages() -> list[dict]:
    # 常用语言置顶
    pinned = ["zh-hans", "zh-hant", "en", "ja", "ko", "de", "fr", "es", "ru"]
    rows = [{"code": c, "name": n} for c, n in LANGUAGES.items()]
    rows.sort(key=lambda r: (r["code"] not in pinned,
                             pinned.index(r["code"]) if r["code"] in pinned else 99,
                             r["code"]))
    return rows


@app.get("/api/server/logs")
async def server_logs(limit: int = 200) -> dict:
    """返回持久化服务日志（webui/logs/server.log）的尾部，供运行时排错。
    只 seek 读取末尾 SERVER_LOG_TAIL_MAX_BYTES 字节（O(1) 内存，与 local_llm
    的 log_tail 同一纪律）；日志由服务端统一脱敏（密钥/代理凭据），此处不透传
    任何请求参数。"""
    limit = max(1, min(int(limit), 1000))
    try:
        with LOG_FILE.open("rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            start_pos = max(0, size - SERVER_LOG_TAIL_MAX_BYTES)
            f.seek(start_pos)
            text = f.read().decode("utf-8", errors="replace")
    except OSError:
        return {"file": str(LOG_FILE), "exists": False, "lines": []}
    lines = text.splitlines()
    if start_pos > 0 and lines:
        # 末尾窗口边界切在行中间时，丢弃可能被截断的第一行半截内容
        lines = lines[1:]
    return {"file": str(LOG_FILE), "exists": True, "lines": lines[-limit:]}


# ---------------- 书库 ----------------

def _book_has_cover(p: Path) -> bool:
    if p.suffix.lower() != ".epub":
        return False
    try:
        cached = _cover_cache_path(p)
        if cached is not None and cached.is_file():
            return True
        got = epub_cover_bytes(p)
        if got is not None:
            _store_cover_cache(p, got[0], got[1])
            return True
    except Exception:  # noqa: BLE001
        return False
    return False


def book_row(p: Path, indexed: dict | None = None) -> dict:
    out = find_canonical_output(p)
    prev = find_preview_output(p)
    tmp = _temp_output(p)
    bin_info = inspect_bin(p)
    bin_done = bin_info["count"] if bin_info["status"] == "ok" else None
    return {
        "name": p.name, "type": p.suffix.lower().lstrip("."),
        "folder": book_workspace.relative_folder(BOOKS_DIR, p),
        "size": p.stat().st_size, "mtime": p.stat().st_mtime,
        "has_bilingual": out is not None and out.exists(), "has_temp": tmp.exists(),
        "has_preview": prev is not None and prev.is_file(),
        **(indexed or {**library_storage.metadata(p), "has_cover": _book_has_cover(p)}),
        "bin_done": bin_done,
        "bin_corrupted": bin_info["status"] == "corrupted",
        "bin_error": bin_info["error"],
        **_terms_summary(p),
    }


def _library_rows(reindex: bool) -> list[dict]:
    paths = book_workspace.iter_source_books(BOOKS_DIR, SUPPORTED_EXT)
    catalogue = library_storage.catalogue(BOOKS_DIR, paths, _book_has_cover, reindex)
    rows = []
    for p in paths:
        with contextlib.suppress(FileNotFoundError):
            rows.append(book_row(p, catalogue.get(p.name)))
    return sorted(rows, key=lambda r: -r["mtime"])


def _is_path_busy(path: Path) -> bool:
    try:
        _require_idle(path)
        return False
    except HTTPException:
        return True


@app.post("/api/books/organize")
async def organize_books() -> dict:
    """把散落在书库根目录的旧文件按书整理进各自的独立文件夹。"""
    result = await asyncio.to_thread(
        book_workspace.organize_library,
        BOOKS_DIR,
        is_busy=_is_path_busy,
        supported_ext=SUPPORTED_EXT,
    )
    await asyncio.to_thread(_library_rows, True)
    result["loose_remaining"] = book_workspace.count_loose_files(BOOKS_DIR, SUPPORTED_EXT)
    return result


class RenameOutputsPayload(BaseModel):
    style: Optional[str] = None


def _rename_library_outputs(style: str) -> dict[str, Any]:
    """按指定命名方案（en / mixed / zh）批量重命名书库内现有非 temp 成品文件。"""
    resolved_style = normalize_naming_style(style)
    files = book_workspace.iter_library_files(BOOKS_DIR)
    sources_by_stem: dict[tuple[Path, str], list[Path]] = {}
    outputs_by_group: dict[tuple[Path, str], list[tuple[Path, dict[str, object]]]] = {}

    for p in files:
        if p.name.startswith("."):
            continue
        parsed = parse_bilingual_output(p.name)
        if parsed is None:
            if p.suffix.lower().lstrip(".") in SUPPORTED_EXT:
                sources_by_stem.setdefault((p.parent.resolve(), p.stem), []).append(p)
            continue
        if parsed["edition"] == "temp":
            continue
        key = (p.parent.resolve(), str(parsed["src_stem"]))
        outputs_by_group.setdefault(key, []).append((p, parsed))

    default_tgt = _default_target_lang()
    changes: list[dict[str, str]] = []
    skipped: list[str] = []
    rename_map: dict[str, str] = {}

    for (folder, src_stem), items in sorted(outputs_by_group.items(), key=lambda kv: (str(kv[0][0]), kv[0][1].casefold())):
        sources = sources_by_stem.get((folder, src_stem), [])
        if any(_is_path_busy(src) for src in sources) or any(_is_path_busy(p) for p, _ in items):
            skipped.append(src_stem)
            continue

        inferred_src: Optional[str] = None
        if sources:
            inferred_src = _infer_book_src_lang(sources[0])
        if inferred_src is None:
            epub_sample = next((p for p, _ in items if p.suffix.lower() == ".epub"), None)
            if epub_sample is not None:
                inferred_src = _infer_book_src_lang(epub_sample)
        if inferred_src is None and any(parsed.get("study") for _, parsed in items):
            inferred_src = "ja"

        # 检查同组内是否存在 6 位 layout_id 碰撞，若碰撞保留完整 layout_id
        layout_ids = [str(parsed["layout_id"]) for _, parsed in items if parsed.get("layout_id")]
        short_counts = Counter(lid[:6] for lid in layout_ids)

        for src_path, parsed in items:
            raw_lid = str(parsed["layout_id"]) if parsed.get("layout_id") else None
            use_lid = None
            if raw_lid:
                use_lid = raw_lid if short_counts[raw_lid[:6]] > 1 else raw_lid[:6]
            src_lang = str(parsed["src_lang"]) if parsed.get("src_lang") else inferred_src
            tgt_lang = str(parsed["tgt_lang"]) if parsed.get("tgt_lang") else default_tgt
            target_name = build_output_filename(
                src_stem,
                src_path.suffix.lower(),
                style=resolved_style,
                edition=str(parsed["edition"]),
                src_lang=src_lang,
                tgt_lang=tgt_lang,
                study=str(parsed["study"]) if parsed.get("study") else None,
                locale=str(parsed["locale"]) if parsed.get("locale") else None,
                layout_id=use_lid,
            )
            dest_path = src_path.with_name(target_name)
            if dest_path == src_path:
                continue
            if dest_path.exists() or dest_path.is_symlink():
                skipped.append(src_path.name)
                continue
            try:
                src_path.rename(dest_path)
            except OSError:
                skipped.append(src_path.name)
                continue
            old_origin = _export_origin_path(src_path)
            if old_origin.is_file():
                with contextlib.suppress(OSError):
                    old_origin.replace(_export_origin_path(dest_path))
            rename_map[src_path.name] = dest_path.name
            changes.append({"from": src_path.name, "to": dest_path.name})

    if rename_map:
        runs = load_runs_index()
        changed_runs = False
        for row in runs:
            for out in row.get("outputs") or []:
                old_name = str(out.get("file") or "")
                if old_name in rename_map:
                    out["file"] = rename_map[old_name]
                    changed_runs = True
        if changed_runs:
            with contextlib.suppress(OSError):
                save_runs_index(runs)

    return {
        "ok": True,
        "style": resolved_style,
        "renamed": len(changes),
        "skipped": skipped,
        "changes": changes,
    }


@app.post("/api/books/rename-outputs")
async def rename_book_outputs(p: Optional[RenameOutputsPayload] = None) -> dict:
    """将书库现有翻译成品重命名为当前（或指定）前缀命名方案。"""
    requested = p.style if p is not None else None
    if requested is not None:
        raw = str(requested).strip().lower()
        if raw not in NAMING_STYLES:
            raise HTTPException(400, f"输出命名方案仅支持 {' / '.join(NAMING_STYLES)}")
        style = raw
    else:
        style = _current_naming_style()
    result = await asyncio.to_thread(_rename_library_outputs, style)
    await asyncio.to_thread(_library_rows, True)
    return result


@app.get("/api/books")
async def list_books(reindex: bool = False) -> list[dict]:
    return await asyncio.to_thread(_library_rows, reindex)


def _publish_book(tmp: Path, dest: Path) -> dict:
    """Publish on the event loop, after any slow conversion has completed."""
    if dest.exists():
        raise HTTPException(409, "同名书籍已存在")
    siblings = same_stem_sources(dest)
    if siblings:
        if any(p.suffix.lower() == dest.suffix.lower() for p in siblings):
            raise HTTPException(409, "同名书籍已存在")
        if any(_task_targets(p) for p in siblings):
            raise HTTPException(409, "同名书籍正在翻译中，请在任务结束后导入")
        if find_canonical_output(dest) is not None:
            raise HTTPException(409, "该书名已有关联的导出文件，请改名后导入")
        separate_legacy_files(dest, owner=siblings[0] if len(siblings) == 1 else None)
    try:
        os.link(tmp, dest)
    except FileExistsError:
        raise HTTPException(409, "同名书籍已存在") from None
    return book_row(dest)


@app.post("/api/books/upload")
async def upload_book(file: UploadFile = File(...), source_only: bool = False) -> dict:
    ext = Path(file.filename or "").suffix.lower().lstrip(".")
    if ext not in SUPPORTED_EXT | CONVERTIBLE_IMPORT_EXT:
        raise HTTPException(400, f"仅支持 {', '.join(sorted(SUPPORTED_EXT | CONVERTIBLE_IMPORT_EXT))}")
    name = Path(file.filename or "").name
    if ext in CONVERTIBLE_IMPORT_EXT:
        name = Path(name).with_suffix(".epub").name
    if not book_workspace.is_safe_basename(name):
        raise HTTPException(400, "非法路径")
    edition = classify_bilingual_output(name)
    if edition and (source_only or Path(name).suffix.lower() != ".epub" or edition["edition"] == "temp"):
        raise HTTPException(400, "文件名使用了双语成品后缀，请改名后作为源书上传。"
                            " / Rename this file to remove the bilingual output suffix before uploading it as a source.")
    existing = book_workspace.find_file(BOOKS_DIR, name)
    if existing is not None:
        if _task_targets(existing):
            raise HTTPException(409, "该书正在翻译中")
        raise HTTPException(409, "同名书籍已存在")
    dest, created_folder = book_workspace.allocate_upload_path(BOOKS_DIR, name)
    if _task_targets(dest):
        if created_folder and dest.parent.is_dir() and not any(dest.parent.iterdir()):
            with contextlib.suppress(OSError):
                dest.parent.rmdir()
        raise HTTPException(409, "该书正在翻译中")
    published = False
    try:
        with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".import-") as work:
            tmp = Path(work) / f"source.{ext}"
            with tmp.open("wb") as target:
                await asyncio.to_thread(shutil.copyfileobj, file.file, target)
            if ext in CONVERTIBLE_IMPORT_EXT:
                exe = shutil.which("ebook-convert")
                if not exe:
                    raise HTTPException(503, "导入 MOBI 或 AZW3 需要 Calibre。请在 WebUI 服务器安装 ebook-convert。")
                converted = Path(work) / "converted.epub"
                try:
                    result = await asyncio.to_thread(subprocess.run, [exe, str(tmp), str(converted)],
                                                     capture_output=True, timeout=180)
                except subprocess.TimeoutExpired:
                    raise HTTPException(504, "电子书转换超时，请检查原文件后重试。") from None
                except OSError:
                    raise HTTPException(503, "无法启动 Calibre ebook-convert，请检查服务器安装。") from None
                if result.returncode or not converted.is_file() or not converted.stat().st_size:
                    raise HTTPException(422, "无法转换为 EPUB。请确认文件完整、格式正确且无 DRM。")
                tmp = converted
            row = _publish_book(tmp, dest)
            published = True
            if edition:
                row["layout_output"] = True
            return row
    finally:
        if not published and created_folder and dest.parent.is_dir():
            with contextlib.suppress(OSError):
                if not any(dest.parent.iterdir()):
                    dest.parent.rmdir()


def _source_book(name: str) -> Path:
    p = safe_book_path(name)
    if (not book_workspace.is_library_path(BOOKS_DIR, p) or name != p.name or p.is_symlink()
            or not p.is_file() or p.suffix.lower()[1:] not in SUPPORTED_EXT
            or classify_bilingual_output(name) is not None):
        raise HTTPException(404, "源书不存在 / Source not found")
    return p


# Calibre, layout and manual merge workers can still be publishing a file
# while another HTTP request tries to move its source or restore a snapshot.
_EXPORTS_LOCK = Lock()
_ACTIVE_EXPORTS: Counter[str] = Counter()


@contextlib.contextmanager
def _publishing(*names: str):
    stems = set()
    for name in names:
        output = classify_bilingual_output(Path(name).name)
        stems.add(str(output["src_stem"]) if output else Path(name).stem)
    with _EXPORTS_LOCK:
        _ACTIVE_EXPORTS.update(stems)
    try:
        yield
    finally:
        with _EXPORTS_LOCK:
            for stem in stems:
                _ACTIVE_EXPORTS[stem] -= 1
                if not _ACTIVE_EXPORTS[stem]:
                    del _ACTIVE_EXPORTS[stem]


def _require_idle(book: Path) -> None:
    with _EXPORTS_LOCK:
        if _ACTIVE_EXPORTS[book.stem]:
            raise HTTPException(409, "正在导出，请稍后重试 / Export in progress")
    if _task_targets(book):
        raise HTTPException(409, "该书正在翻译中 / Translation in progress")
    with _AUTO_MERGE_LOCK:
        for key in _AUTO_MERGE_RUNNING:
            job = _auto_merge_state(_auto_merge_file(key))["request"]
            if book.name in (job["source"], job["translation"]):
                raise HTTPException(409, "该书正在合并 / Merge in progress")
    with _REFERENCE_JOB_LOCK:
        if any(j["stage"] not in ("completed", "failed") and book.name in j.get("inputs", [])
               for j in _REFERENCE_JOBS.values()):
            raise HTTPException(409, "该书正在合并 / Merge in progress")


def _mark_versions(name: str, key: str, restoring=False):
    rows = load_versions_index()
    changed = False
    for row in rows:
        if restoring and row.get("trash_id") == key:
            row.pop("trash_id")
            changed = True
        elif not restoring and row.get("book") == name and not row.get("trash_id"):
            row["trash_id"] = key
            changed = True
    if changed:
        save_versions_index(rows)


# The new UI calls only this POST endpoint. Older servers implemented DELETE
# as permanent removal, so a new bundle must never fall back to that method.
@app.post("/api/books/trash")
@app.delete("/api/books")
async def delete_book(name: str) -> dict:
    book = _source_book(name)
    _require_idle(book)
    if len(same_stem_sources(book)) > 1:
        separate_legacy_files(book, owner=None)
    else:
        separate_legacy_files(book, owner=book)
    checkpoint = bin_path_for(book)
    sides = [checkpoint, resume_state.settings_path(book), terms_path_for(book), checkpoint.with_name(checkpoint.name + ".bak")]
    files = [p for p in sides if p.is_file()]
    for row in await outputs():
        if row["book"] == name and row["format"] in TRANSLATION_OUTPUT_EXT:
            files.append(safe_book_path(row["name"]))
    item = library_storage.recycle(book, files, lambda key: _mark_versions(name, key), root=BOOKS_DIR)
    return {"ok": True, "trash_id": item["id"]}


@app.get("/api/books/trash")
async def list_trash() -> list[dict]:
    return library_storage.trash_list(BOOKS_DIR)


@app.post("/api/books/trash/{key}/restore")
async def restore_book(key: str) -> dict:
    item = library_storage.record(BOOKS_DIR, key)
    rel_folder = str(item.get("folder") or "")
    dest_dir = (BOOKS_DIR / rel_folder) if rel_folder else BOOKS_DIR
    book = dest_dir / item["name"]
    _require_idle(book)
    if book_workspace.find_file(BOOKS_DIR, item["name"]) is not None:
        raise HTTPException(409, "已有同名书籍，未覆盖 / Book already exists")
    siblings = same_stem_sources(book) if dest_dir.is_dir() else []
    if any(p.suffix.lower() == book.suffix.lower() for p in siblings):
        raise HTTPException(409, "已有同名书籍，未覆盖 / Book already exists")

    def restored(k: str) -> None:
        if siblings:
            separate_legacy_files(book, owner=siblings[0] if len(siblings) == 1 else None)
        _mark_versions(book.name, k, True)

    library_storage.restore(BOOKS_DIR, key, restored)
    return {"ok": True, "name": book.name}


@app.delete("/api/books/trash/{key}")
async def purge_book(key: str) -> dict:
    library_storage.purge(BOOKS_DIR, key)
    rows = load_versions_index()
    removed = [r for r in rows if r.get("trash_id") == key]
    if removed:
        save_versions_index([r for r in rows if r not in removed])
        for row in removed:
            with contextlib.suppress(OSError, HTTPException):
                _version_path(row).unlink()
    return {"ok": True}


def _reading_profile():
    if TASK.state in ("running", "stopping") and TASK.active_model_source == "local":
        raise HTTPException(409, "本地翻译进行中 / Local translation in progress")
    return resolve_model_profile("local")


async def _save_japanese_study(
    source_book: Path, produced_epub: Path, target_name: str, export_format: str,
) -> dict:
    if not book_workspace.is_safe_basename(target_name):
        raise HTTPException(400, "无效的助读文件名 / Invalid study output name")
    dest = (source_book.parent / target_name).resolve()
    if (not dest.is_relative_to(BOOKS_DIR.resolve())
            or classify_bilingual_output(dest.name) is None
            or dest.suffix.lower() != ".epub"):
        raise HTTPException(400, "无效的助读文件名 / Invalid study output name")
    with _publishing(dest.name):
        with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".ja-save-") as work:
            staged = Path(work) / dest.name
            await asyncio.to_thread(shutil.copyfile, produced_epub, staged)
            staged.replace(dest)
        size = dest.stat().st_size
        if export_format == "azw3":
            resp = await _convert_output(ExportPayload(name=dest.name, format="azw3"))
            data = json.loads(resp.body)
            if data.get("ok"):
                return {
                    "ok": True,
                    "name": data["name"],
                    "epub_name": dest.name,
                    "format": "azw3",
                    "size": data["size"],
                    "duration_ms": data.get("duration_ms"),
                }
            return {
                "ok": False,
                "epub_name": dest.name,
                "format": "azw3",
                "error": data.get("error") or "AZW3 导出失败",
                "cause": data.get("cause") or "conversion_failed",
                "log_hint": data.get("log_hint") or "",
            }
    return {"ok": True, "name": dest.name, "epub_name": dest.name, "format": "epub", "size": size}


app.include_router(study_router(
    _source_book,
    _reading_profile,
    _save_japanese_study,
    naming_style=_current_naming_style,
    default_target_lang=_default_target_lang,
))


@app.get("/api/books/toc")
async def book_toc(name: str) -> dict:
    p = safe_book_path(name)
    if not p.exists():
        raise HTTPException(404, "文件不存在")
    if p.suffix.lower() != ".epub":
        return {"title": p.stem, "toc": [], "chapters": [], "paragraphs": None,
                "note": "txt/srt 无目录结构"}
    try:
        return await asyncio.to_thread(parse_epub, p)
    except Exception as exc:
        raise HTTPException(500, f"解析 epub 失败: {exc}")


@app.get("/api/books/read")
def read_translation(name: str, preview: bool = False, chapter: Optional[str] = None) -> dict:
    from bs4 import BeautifulSoup
    from ebooklib import epub

    source = safe_book_path(name)
    if source.suffix.lower() != ".epub":
        raise HTTPException(400, "网页阅读支持 EPUB")
    output = find_preview_output(source) if preview else find_canonical_output(source)
    if output is None or not output.is_file():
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


@app.get("/api/books/cover")
def book_cover(name: str) -> Response:
    """EPUB 封面图：只接受书库目录内的 .epub（safe_book_path），在内存中解析
    OPF/封面引用后读取 ZIP 成员字节，绝不按成员名落盘（无 ZIP 路径穿越面）。
    封面字节缓存到 webui/runs/covers/<key>-<mtime>-<size>.<ext>，源文件变化自动失效。"""
    p = safe_book_path(name)
    if not p.exists():
        raise HTTPException(404, "文件不存在")
    if p.suffix.lower() != ".epub":
        raise HTTPException(404, "该格式没有封面")
    cached = _cover_cache_path(p)
    if cached is not None and cached.is_file():
        media = _CACHE_EXT_TO_MEDIA.get(cached.suffix.lstrip("."))
        if media is not None:
            return Response(content=cached.read_bytes(), media_type=media,
                            headers={"Cache-Control": "private, max-age=3600"})
    got = epub_cover_bytes(p)
    if got is None:
        raise HTTPException(404, "未找到封面")
    data, media = got
    _store_cover_cache(p, data, media)
    return Response(content=data, media_type=media,
                    headers={"Cache-Control": "private, max-age=3600"})


# ---------------- 术语库 ----------------

def _terms_revision(book: Path, path: Path) -> str:
    """A draft must still refer to the same source and the same saved terms."""
    stat = book.stat()
    digest = hashlib.sha256(f"{stat.st_size}:{stat.st_mtime_ns}:{stat.st_ctime_ns}".encode())
    if path.is_file():
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _book_terms_path(book: Path) -> Path:
    path = terms_path_for(book)
    if path.is_symlink():
        raise HTTPException(400, "术语文件不能是符号链接 / Invalid glossary path")
    return path


@app.get("/api/books/terms")
async def get_book_terms(name: str) -> dict:
    book = _source_book(name)
    path = _book_terms_path(book)
    revision = _terms_revision(book, path)
    if not path.exists():
        return {"exists": False, "count": 0, "updated_at": None, "terms": [],
                "language": "", "revision": revision}
    raw = load_json(path, {})
    if (not isinstance(raw, dict) or raw.get("version") != TERMS_VERSION
            or not isinstance(raw.get("terms"), list)):
        raise HTTPException(409, "术语库格式异常，未修改原文件 / Invalid glossary file")
    rows = terms_from_data(raw, path)
    return {
        "exists": True, "count": len(rows), "updated_at": raw.get("updated_at"),
        "terms": rows, "language": raw.get("language") or "", "revision": revision,
    }


@app.post("/api/books/terms/suggest")
def suggest_book_terms(payload: local_glossary.DraftRequest) -> dict:
    book = _source_book(payload.name)
    _require_idle(book)
    if payload.language not in LANGUAGES:
        raise HTTPException(400, "未知的目标语言 / Unknown target language")
    if TASK.state in ("running", "stopping") and TASK.active_model_source == "local":
        raise HTTPException(409, "本地翻译进行中 / Local translation in progress")
    local = resolve_model_profile("local")
    return local_glossary.suggest(book, payload, LANGUAGES[payload.language], local)


@app.put("/api/books/terms")
async def put_book_terms(body: dict) -> dict:
    """整体替换该书术语库。旧客户端未传语言或修订号时仍可编辑。"""
    name = str(body.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "缺少书籍名 name")
    p = _source_book(name)
    _require_idle(p)
    tp = _book_terms_path(p)
    if "revision" in body and body["revision"] != _terms_revision(p, tp):
        raise HTTPException(409, "书籍或术语已更新，请重新打开校对 / Book or glossary changed. Reopen to review.")
    terms = body.get("terms")
    if not isinstance(terms, list):
        raise HTTPException(400, "terms 必须是数组")
    if len(terms) > 2000:
        raise HTTPException(400, "术语条数不能超过 2000")
    cleaned = []
    seen = set()
    for i, t in enumerate(terms):
        if not isinstance(t, dict):
            raise HTTPException(400, f"第 {i + 1} 条术语格式无效（应为含 src/dst 的对象）")
        src = str(t.get("src") or "").strip()
        dst = str(t.get("dst") or "").strip()
        if not src or not dst:
            raise HTTPException(400, f"第 {i + 1} 条术语的原文或译文为空")
        if len(src) > 200 or len(dst) > 200:
            raise HTTPException(400, f"第 {i + 1} 条术语的原文或译文超过 200 字符")
        if src.lower() in seen:
            raise HTTPException(400, f"第 {i + 1} 条原词重复 / Duplicate source term")
        seen.add(src.lower())
        row = {"src": src, "dst": dst}
        if t.get("reading"):
            reading = normalize_reading(t["reading"])
            if not reading:
                raise HTTPException(400, f"第 {i + 1} 条请填写假名或外文原词 / Invalid reading")
            row["reading"] = reading
        note = str(t.get("note") or "").strip()
        if note:
            row["note"] = note
        if isinstance(t.get("count"), int) and t["count"] > 0:
            row["count"] = t["count"]
        cleaned.append(row)
    old = load_json(tp, {}) if tp.exists() else {}
    stored = old.get("language") if isinstance(old, dict) else None
    if "language" in body:
        code = str(body["language"])
        if code not in LANGUAGES:
            raise HTTPException(400, "未知的目标语言 / Unknown target language")
        language = LANGUAGES[code]
        if stored and stored != language and old.get("terms"):
            raise HTTPException(409, "已有其他目标语言的术语库，未覆盖 / Glossary target language differs")
    else:
        code = str(load_json(CONFIG_PATH, {}).get("language") or "zh-hans")
        language = stored or LANGUAGES.get(code, code)
    save_terms(tp, p.name, language, cleaned, "prescan+manual" if tp.exists() else "manual")
    return {"ok": True, "count": len(cleaned), "revision": _terms_revision(p, tp)}


@app.delete("/api/books/terms")
async def delete_book_terms(name: str) -> dict:
    book = _source_book(name)
    _require_idle(book)
    tp = _book_terms_path(book)
    if tp.exists():
        tp.unlink()
    return {"ok": True}


# ---------------- 配置 ----------------
# 云端 profile（api_base/model_name/api_key）= config.json 平铺字段；
# 本地 profile 只存在于 webui/local_model.json + BBM_ACTIVE_LOCAL_MODEL，
# 「选择本地推理」仅保存 model_source，绝不动云端字段（根治旧版覆盖/清 Key 问题）。

_CONFIG_STRUCTURED_KEYS = {"api_key", "api_key_set", "local", "cloud", "model_source", "local_model",
                           "source_language", "api_style", "output_naming_style",
                           "cloud_peak_avoidance", "cloud_peak_start", "cloud_peak_end"}


@app.get("/api/config")
async def get_config() -> dict:
    cfg = load_json(CONFIG_PATH, {})
    _load_cloud_profiles()  # 首次访问迁移：平铺云端字段 → Default 命名 profile（见云profiles节）
    out = dict(cfg)
    out["api_key"] = mask_key(cfg.get("api_key", ""))
    out["api_key_set"] = bool(cfg.get("api_key"))
    stored_style = _clean_api_style(cfg.get("api_style"))
    out["api_style"] = derive_api_style(str(cfg.get("api_base") or ""), stored=stored_style)
    out["cloud"] = {
        "api_base": cfg.get("api_base", ""),
        "model_name": cfg.get("model_name", ""),
        "api_key": out["api_key"],
        "api_key_set": out["api_key_set"],
        "api_style": stored_style,  # "" = 未显式覆盖（按 api_base 自动推导）
    }
    out["local"] = local_model_state()
    out["model_source"] = derive_model_source(cfg)
    out["output_naming_style"] = normalize_naming_style(cfg.get("output_naming_style"))
    out["cloud_peak_avoidance"] = bool(cfg.get("cloud_peak_avoidance", False))
    out["cloud_peak_start"] = str(cfg.get("cloud_peak_start") or "09:00")
    out["cloud_peak_end"] = str(cfg.get("cloud_peak_end") or "23:00")
    out.pop("local_model", None)  # 旧版字段不再返回（本地状态在 out["local"]，实时读取）
    return out


@app.put("/api/config")
async def put_config(cfg: dict) -> dict:
    cur = load_json(CONFIG_PATH, {})
    cloud = cfg.get("cloud") if isinstance(cfg.get("cloud"), dict) else None

    # 云端 API Key：仅当请求显式携带时处理——新值保存；"" 删除；**** 掩码保持不变。
    # 请求未提及密钥时绝不动已有密钥（部分更新不得误删）。
    if cloud is not None and "api_key" in cloud:
        key = cloud.get("api_key") or ""
    elif cloud is None and "api_key" in cfg:
        key = cfg.get("api_key") or ""
    else:
        key = None
    if key is not None:
        if key and not key.startswith("****"):
            cur["api_key"] = key
        elif key == "":
            cur.pop("api_key", None)

    # 云端接口字段：同上，只处理显式携带的字段
    for k in ("api_base", "model_name"):
        if cloud is not None and k in cloud:
            v = cloud.get(k)
        elif cloud is None and k in cfg:
            v = cfg.get(k)
        else:
            continue
        if v is None or str(v).strip() == "":
            cur.pop(k, None)
        else:
            cur[k] = str(v).strip()

    # 推理来源：只保存选择本身，不携带任何接口/密钥数据
    ms = str(cfg.get("model_source") or "").strip().lower()
    if ms in ("cloud", "local"):
        cur["model_source"] = ms
    elif ms == "":
        cur.pop("model_source", None)
    else:
        raise HTTPException(400, "推理来源只支持 cloud / local")

    # api_style（端点协议）：""/"auto" 删除存储键回到自动推导；openai/anthropic 显式存储；非法值 400
    style_raw = None
    if cloud is not None and "api_style" in cloud:
        style_raw = cloud.get("api_style")
    elif cloud is None and "api_style" in cfg:
        style_raw = cfg.get("api_style")
    if style_raw is not None:
        style = validate_api_style_override(style_raw)
        if style is None:
            cur.pop("api_style", None)
        else:
            cur["api_style"] = style

    # 源语言：空/None 归一为 auto；只接受 auto 或 LANGUAGES 代码，非法值 400 不落盘
    if "source_language" in cfg:
        cur["source_language"] = normalize_source_language(cfg["source_language"])

    # 输出文件命名方案：en（方案 B，默认）/ mixed（方案 A）/ zh（方案 C）；非法值 400
    if "output_naming_style" in cfg:
        raw_naming = cfg["output_naming_style"]
        if raw_naming is None or str(raw_naming).strip() == "":
            cur["output_naming_style"] = DEFAULT_NAMING_STYLE
        else:
            naming = str(raw_naming).strip().lower()
            if naming not in NAMING_STYLES:
                raise HTTPException(400, f"输出命名方案只支持 {' / '.join(NAMING_STYLES)}")
            cur["output_naming_style"] = naming

    # 云端高峰期错峰运行默认设置
    if "cloud_peak_avoidance" in cfg:
        cur["cloud_peak_avoidance"] = bool(cfg["cloud_peak_avoidance"])
    peak_start_in = cfg.get("cloud_peak_start") if "cloud_peak_start" in cfg else None
    peak_end_in = cfg.get("cloud_peak_end") if "cloud_peak_end" in cfg else None
    if peak_start_in is not None or peak_end_in is not None:
        ps = str(peak_start_in if peak_start_in is not None else cur.get("cloud_peak_start") or "09:00").strip()
        pe = str(peak_end_in if peak_end_in is not None else cur.get("cloud_peak_end") or "23:00").strip()
        try:
            parse_hm(ps)
            parse_hm(pe)
        except ValueError as exc:
            raise HTTPException(400, f"高峰期时间格式应为 HH:MM：{exc}") from exc
        if ps == pe:
            raise HTTPException(400, "高峰期开始与结束时间不能相同")
        cur["cloud_peak_start"] = ps
        cur["cloud_peak_end"] = pe

    # 其余平铺设置沿用旧语义（None/"" 删除，其余写入）
    for k, v in cfg.items():
        if k in _CONFIG_STRUCTURED_KEYS:
            continue
        if v is None or v == "":
            cur.pop(k, None)
        else:
            cur[k] = v
    save_json(CONFIG_PATH, cur)
    _sync_active_profile_from_flat(cur)
    return {"ok": True, **await get_config()}


# ---------------- 云端命名 profiles ----------------
# 命名云端 profiles 持久化在 config.json 同目录的 cloud_profiles.json
# （api_key 磁盘明文、仅后端使用；任何响应只给 mask_key 掩码 + api_key_set）。
# 双向同步：激活/删除活动项 → 平铺键 api_base/model_name/api_key/api_style；
# /api/config 平铺保存 → 回写活动 profile。resolve_model_profile("cloud")
# 仍只读平铺值，任务与调度链路零改动。
# 密钥保存口径：请求未携带 / None / "****" 掩码 → 保留该 profile 原密钥；
# 显式 api_key="" → 仅清除该 profile 密钥；其余值 → 保存为新密钥。

CLOUD_PROFILES_SCHEMA = "mollibrary-cloud-profiles-v1"
DEFAULT_CLOUD_PROFILE_ID = "default"
_PROFILE_ID_RE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}")
_PROFILE_NAME_MAX = 80


def _cloud_profiles_path() -> Path:
    # 与 config.json 同目录（WebUI 用户配置位置）；测试把 CONFIG_PATH 指向 tmp_path
    # 后 registry 自动随迁，既有测试零改动即隔离，绝不触碰真实用户数据。
    return CONFIG_PATH.parent / "cloud_profiles.json"


def _normalize_profile_entry(raw: dict) -> dict:
    style = _clean_api_style(raw.get("api_style"))
    return {
        "id": str(raw.get("id") or "").strip(),
        "name": str(raw.get("name") or "").strip()[:_PROFILE_NAME_MAX] or "Unnamed",
        "api_base": str(raw.get("api_base") or "").strip(),
        "model_name": str(raw.get("model_name") or "").strip(),
        "api_key": str(raw.get("api_key") or ""),
        "api_style": style if style in _API_STYLES else "",
    }


def _load_cloud_profiles() -> dict:
    """读 registry；文件缺失（首次访问）时把 config.json 平铺云端字段迁移为
    Default profile 并落盘。文件已存在时原样读取，绝不覆盖既有 profile。"""
    path = _cloud_profiles_path()
    data = load_json(path, None)
    if isinstance(data, dict) and isinstance(data.get("profiles"), list):
        profiles, seen = [], set()
        for raw in data["profiles"]:
            if not isinstance(raw, dict):
                continue
            p = _normalize_profile_entry(raw)
            if not p["id"] or p["id"] in seen or not _PROFILE_ID_RE.fullmatch(p["id"]):
                continue
            seen.add(p["id"])
            profiles.append(p)
        active = str(data.get("active_id") or "").strip()
        if active not in seen:
            active = profiles[0]["id"] if profiles else ""
        return {"schema": CLOUD_PROFILES_SCHEMA, "active_id": active, "profiles": profiles}
    cfg = load_json(CONFIG_PATH, {})
    default = _normalize_profile_entry({
        "id": DEFAULT_CLOUD_PROFILE_ID, "name": "Default",
        "api_base": cfg.get("api_base"), "model_name": cfg.get("model_name"),
        "api_key": cfg.get("api_key"), "api_style": cfg.get("api_style"),
    })
    data = {"schema": CLOUD_PROFILES_SCHEMA, "active_id": DEFAULT_CLOUD_PROFILE_ID,
            "profiles": [default]}
    save_json(path, data)
    return data


def _profile_public(p: dict) -> dict:
    """对外视图：明文 api_key 绝不进任何响应。"""
    return {"id": p["id"], "name": p["name"],
            "api_base": p["api_base"], "model_name": p["model_name"],
            "api_key": mask_key(p["api_key"]), "api_key_set": bool(p["api_key"]),
            "api_style": p["api_style"]}


def _profiles_response(data: dict) -> dict:
    return {"schema": data["schema"], "active_id": data["active_id"],
            "profiles": [_profile_public(p) for p in data["profiles"]]}


def _validated_profile_id(profile_id: str) -> str:
    pid = str(profile_id or "").strip()
    if ".." in pid or not _PROFILE_ID_RE.fullmatch(pid):
        raise HTTPException(404, f"未知的云端 profile：{profile_id}")
    return pid


def _validated_profile_name(value: Any, current: str = "") -> str:
    s = str(value if value is not None else current).strip()
    if not s:
        raise HTTPException(400, "profile 名称不能为空")
    return s[:_PROFILE_NAME_MAX]


def _validated_profile_api_base(value: Any, current: str = "") -> str:
    s = str(value if value is not None else current).strip()
    if s and not re.fullmatch(r"https?://\S+", s):
        raise HTTPException(400, "api_base 必须是 http(s):// 开头的完整端点")
    return s


def _validated_profile_style(value: Any, current: str = "") -> str:
    if value is None:
        return current
    style = validate_api_style_override(value)  # ""/"auto" → None（自动推导）；非法值 400
    return style or ""


def _resolve_profile_key(current: str, incoming: Any) -> str:
    """密钥口径：None / "****" 掩码 → 保留原密钥；显式 "" → 清除；其余 → 新密钥。"""
    if incoming is None:
        return current
    s = str(incoming)
    return current if s.startswith("****") else s


def _find_profile(data: dict, profile_id: str) -> dict:
    for p in data["profiles"]:
        if p["id"] == profile_id:
            return p
    raise HTTPException(404, f"未知的云端 profile：{profile_id}")


def _new_profile_id(name: str, data: dict) -> str:
    base = re.sub(r"[^a-z0-9.-]+", "-", name.lower()).strip("-.")[:32] or "profile"
    existing = {p["id"] for p in data["profiles"]}
    pid = f"{base}-{hashlib.sha1(os.urandom(16)).hexdigest()[:6]}"
    while pid in existing:
        pid = f"{base}-{hashlib.sha1(os.urandom(16)).hexdigest()[:6]}"
    return pid


def _sync_flat_from_profile(profile: dict) -> None:
    """激活同步：profile 云端四字段写入 config.json 平铺键（空值删键，与 /api/config 口径一致）。"""
    cur = load_json(CONFIG_PATH, {})
    for k in ("api_base", "model_name"):
        v = str(profile.get(k) or "").strip()
        if v:
            cur[k] = v
        else:
            cur.pop(k, None)
    if profile.get("api_key"):
        cur["api_key"] = profile["api_key"]
    else:
        cur.pop("api_key", None)
    if profile["api_style"]:
        cur["api_style"] = profile["api_style"]
    else:
        cur.pop("api_style", None)
    save_json(CONFIG_PATH, cur)


def _clear_flat_cloud_fields() -> None:
    cur = load_json(CONFIG_PATH, {})
    for k in ("api_base", "model_name", "api_key", "api_style"):
        cur.pop(k, None)
    save_json(CONFIG_PATH, cur)


def _sync_active_profile_from_flat(cur: dict) -> None:
    """/api/config 平铺保存 → 回写活动 profile。registry 空且本次保存带云端内容时，
    按平铺值重建 Default（删光 profile 后旧单配置流继续闭环）。"""
    data = _load_cloud_profiles()
    active = next((p for p in data["profiles"] if p["id"] == data["active_id"]), None)
    if active is None:
        if not any([str(cur.get("api_base") or "").strip(),
                    str(cur.get("model_name") or "").strip(),
                    str(cur.get("api_key") or "")]):
            return
        active = _normalize_profile_entry({
            "id": DEFAULT_CLOUD_PROFILE_ID, "name": "Default",
            "api_base": cur.get("api_base"), "model_name": cur.get("model_name"),
            "api_key": cur.get("api_key"), "api_style": cur.get("api_style"),
        })
        data["profiles"].append(active)
        data["active_id"] = active["id"]
    active["api_base"] = str(cur.get("api_base") or "").strip()
    active["model_name"] = str(cur.get("model_name") or "").strip()
    active["api_key"] = str(cur.get("api_key") or "")
    style = _clean_api_style(cur.get("api_style"))
    active["api_style"] = style if style in _API_STYLES else ""
    save_json(_cloud_profiles_path(), data)


class CloudProfilePayload(BaseModel):
    """None = 未携带（保留现值）；api_key 特例见 _resolve_profile_key。"""
    model_config = {"protected_namespaces": ()}

    name: Optional[str] = None
    api_base: Optional[str] = None
    model_name: Optional[str] = None
    api_key: Optional[str] = None
    api_style: Optional[str] = None


@app.get("/api/cloud-profiles")
async def get_cloud_profiles() -> dict:
    return _profiles_response(_load_cloud_profiles())


@app.post("/api/cloud-profiles")
async def create_cloud_profile(payload: CloudProfilePayload) -> dict:
    data = _load_cloud_profiles()
    name = _validated_profile_name(payload.name)  # 创建时必填
    profile = _normalize_profile_entry({
        "id": _new_profile_id(name, data), "name": name,
        "api_base": _validated_profile_api_base(payload.api_base),
        "model_name": str(payload.model_name or "").strip(),
        "api_key": _resolve_profile_key("", payload.api_key),
        "api_style": _validated_profile_style(payload.api_style),
    })
    data["profiles"].append(profile)
    save_json(_cloud_profiles_path(), data)
    return _profiles_response(data)


@app.put("/api/cloud-profiles/{profile_id}")
async def update_cloud_profile(profile_id: str, payload: CloudProfilePayload) -> dict:
    data = _load_cloud_profiles()
    p = _find_profile(data, _validated_profile_id(profile_id))
    p["name"] = _validated_profile_name(payload.name, p["name"])
    p["api_base"] = _validated_profile_api_base(payload.api_base, p["api_base"])
    p["model_name"] = str(payload.model_name if payload.model_name is not None
                          else p["model_name"]).strip()
    p["api_key"] = _resolve_profile_key(p["api_key"], payload.api_key)
    p["api_style"] = _validated_profile_style(payload.api_style, p["api_style"])
    save_json(_cloud_profiles_path(), data)
    if data["active_id"] == p["id"]:
        _sync_flat_from_profile(p)
    return _profiles_response(data)


@app.post("/api/cloud-profiles/{profile_id}/activate")
async def activate_cloud_profile(profile_id: str) -> dict:
    data = _load_cloud_profiles()
    p = _find_profile(data, _validated_profile_id(profile_id))
    data["active_id"] = p["id"]
    save_json(_cloud_profiles_path(), data)
    _sync_flat_from_profile(p)
    return _profiles_response(data)


@app.delete("/api/cloud-profiles/{profile_id}")
async def delete_cloud_profile(profile_id: str) -> dict:
    data = _load_cloud_profiles()
    p = _find_profile(data, _validated_profile_id(profile_id))
    data["profiles"] = [q for q in data["profiles"] if q["id"] != p["id"]]
    if data["active_id"] == p["id"]:
        if data["profiles"]:
            data["active_id"] = data["profiles"][0]["id"]
            save_json(_cloud_profiles_path(), data)
            _sync_flat_from_profile(data["profiles"][0])  # 换活动项，平铺跟随
        else:
            data["active_id"] = ""
            save_json(_cloud_profiles_path(), data)
            _clear_flat_cloud_fields()  # 删光：清空当前云端值，旧单配置流可随时重建
    else:
        save_json(_cloud_profiles_path(), data)
    return _profiles_response(data)


# ---------------- 本地模型健康探测 ----------------

@app.get("/api/local-model/health")
async def local_model_health(model_source: str = "local") -> dict:
    """本地模型真实健康探测：短超时直连 HTTP /health + /v1/models（有界重试+退避），
    绝不走路由代理；返回结构与 local_model_state 一致并附 healthy/probe/models。
    服务未配置时 available=False；崩溃/被停时 healthy=False 并给出重启提示。"""
    st = local_model_state(probe=False)
    if not st["available"]:
        return {**st, "healthy": False, "probe": "not_configured",
                "models": [], "hint": "尚未配置本地模型（启动器 --local auto|cpu 安装并启动）"}
    try:
        res = await ensure_local_service_ready(st["api_base"], st["model_name"])
        return {**st, "healthy": True, "probe": "ok",
                "models": res.get("models") or [],
                "hint": ""}
    except HTTPException as exc:
        return {**st, "healthy": False, "probe": str(exc.detail)[:200],
                "models": [], "hint": "本地模型服务未就绪，请重启：终端运行启动器或 bootstrap.py --local auto"}


class LocalModelSetupPayload(BaseModel):
    model_config = {"extra": "forbid", "protected_namespaces": ()}
    mode: str = "auto"
    model_key: Optional[str] = None
    enable_vision: Optional[bool] = None


def _local_model_setup_snapshot() -> dict:
    with _LOCAL_MODEL_SETUP_LOCK:
        return dict(_LOCAL_MODEL_SETUP_STATE)


def _run_local_model_setup(mode: str, model_key: Optional[str] = None,
                           enable_vision: Optional[bool] = None) -> None:
    """后台复用既有 local_llm stage；该函数只由用户触发的 API 作业调用。"""
    with _LOCAL_MODEL_SETUP_LOCK:
        _LOCAL_MODEL_SETUP_STATE.update(
            state="running", mode=mode, model_key=model_key or "", error="",
            started_at=_LOCAL_MODEL_SETUP_STATE["started_at"] or time.time(),
            finished_at=None, progress=None)

    def _on_progress(event: dict) -> None:
        with _LOCAL_MODEL_SETUP_LOCK:
            if _LOCAL_MODEL_SETUP_STATE["state"] == "running":
                _LOCAL_MODEL_SETUP_STATE["progress"] = dict(event)

    try:
        from webui.local_llm import progress_listener
        from webui.local_llm import runtime as local_runtime
        from webui.local_llm import stage as stage_local_model
        kwargs: dict[str, Any] = {"configure": True, "local_mode": mode, "interactive": False}
        if model_key:
            kwargs["model_key"] = model_key
        if enable_vision is not None:
            kwargs["enable_vision"] = enable_vision
        with progress_listener(_on_progress):
            ready = stage_local_model(PROJECT_ROOT, **kwargs)
        active_base = local_runtime.running_healthy(PROJECT_ROOT) if ready else None
        if not active_base:
            # Do not let the WebUI keep routing to the pre-reconfiguration port.
            os.environ.pop("BBM_ACTIVE_LOCAL_MODEL", None)
            raise RuntimeError("本地模型配置后没有检测到健康的托管服务")
        # bootstrap.py performs the same handoff before starting the WebUI. Keep
        # this process environment in sync when setup is initiated from Model Hub.
        os.environ["BBM_ACTIVE_LOCAL_MODEL"] = active_base
    except Exception as exc:  # noqa: BLE001 - 记录为 UI 可读的失败状态
        os.environ.pop("BBM_ACTIVE_LOCAL_MODEL", None)
        with _LOCAL_MODEL_SETUP_LOCK:
            _LOCAL_MODEL_SETUP_STATE.update(
                state="failed", error=f"{type(exc).__name__}: {exc}"[:400],
                finished_at=time.time(), progress=None)
        return
    with _LOCAL_MODEL_SETUP_LOCK:
        _LOCAL_MODEL_SETUP_STATE.update(
            state="succeeded", error="", finished_at=time.time(), progress=None)


@app.get("/api/local-model/catalog")
def local_model_catalog() -> dict:
    """返回可选本地模型目录与缓存状态，供模型中心选择切换。"""
    from webui.local_llm import manifest, store
    contract = load_json(LOCAL_MODEL_PATH, {})
    if not isinstance(contract, dict):
        contract = {}
    current = str(contract.get("model_key") or manifest.DEFAULT_MODEL_KEY)
    if current not in manifest.MODEL_CATALOG:
        current = manifest.DEFAULT_MODEL_KEY
    models_dir = store.cache_dir(PROJECT_ROOT) / "models"
    items = []
    for key, entry in manifest.MODEL_CATALOG.items():
        path = models_dir / entry["file"]
        try:
            cached = path.is_file() and path.stat().st_size == entry["bytes"]
        except OSError:
            cached = False
        projector = entry.get("mmproj")
        projector_cached = False
        if projector:
            try:
                projector_cached = (models_dir / projector["file"]).stat().st_size == projector["bytes"]
            except OSError:
                pass
        items.append({
            "supports_vision": bool(projector),
            "mmproj_cached": projector_cached,
            "mmproj_bytes": projector["bytes"] if projector else 0,
            "vision_enabled": key == current and bool(contract.get("vision_enabled")),
            "vision_full_gpu_mib": entry.get("vision_full_gpu_mib"),
            "key": key,
            "label": entry["label"],
            "file": entry["file"],
            "bytes": entry["bytes"],
            "cached": cached,
        })
    return {
        "default": manifest.DEFAULT_MODEL_KEY,
        "current": current,
        "current_mode": str(contract.get("mode") or "auto"),
        "models": items,
    }


@app.get("/api/local-model/devices")
def local_model_devices() -> dict:
    """用户打开本地模型设置时按需枚举设备；健康轮询不重复扫描硬件。
    已缓存 llama-server 时优先直接用其 --list-devices，确保与真实 Vulkan 序号完全一致。"""
    from webui.local_llm import devices, fetch
    os_name = devices.detect_os()
    kind = devices.build_kind_for("auto", os_name)
    rows = None
    if kind == "vulkan":
        cached_server = fetch.find_cached_server(PROJECT_ROOT, os_name=os_name, kind=kind)
        if cached_server is not None:
            try:
                rows = devices.enumerate_runtime_gpus(cached_server)
            except Exception:
                rows = None
    if not rows:
        rows = devices.enumerate_gpus(os_name=os_name)
    return {"os": os_name, "gpu_supported": kind != "cpu", "devices": rows}


@app.get("/api/local-model/setup/status")
def local_model_setup_status() -> dict:
    return _local_model_setup_snapshot()


@app.post("/api/local-model/setup")
async def setup_local_model(payload: LocalModelSetupPayload,
                            background_tasks: BackgroundTasks) -> dict:
    from webui.local_llm import devices, manifest
    try:
        mode = devices.normalize_mode(payload.mode)
    except ValueError as exc:
        raise HTTPException(400, "本地模型模式只支持 auto、cpu 或 gpu:<序号>") from exc
    if mode == "skip":
        raise HTTPException(400, "请选择 auto、cpu 或 gpu:<序号> 模式")
    model_key = (payload.model_key or "").strip().lower() or None
    if model_key is not None and model_key not in manifest.MODEL_CATALOG:
        raise HTTPException(400, f"未知本地模型：{model_key}")
    if payload.enable_vision:
        selected = model_key or local_model_catalog()["current"]
        if not manifest.MODEL_CATALOG[selected].get("mmproj"):
            raise HTTPException(400, "所选模型没有视觉投影器")
    with _LOCAL_MODEL_SETUP_LOCK:
        if DOCTASK and DOCTASK.is_active() and getattr(DOCTASK.cfg, "vlm_enabled", False):
            raise HTTPException(409, "文档正在使用本地视觉模型")
        if TASK.state in ("running", "stopping") and TASK.active_model_source == "local":
            raise HTTPException(409, "本地模型正在用于翻译任务，暂不能重新配置")
        if _LOCAL_MODEL_SETUP_STATE["state"] in ("running", "stopping"):
            raise HTTPException(409, "本地模型配置或停止操作正在运行")
        _LOCAL_MODEL_SETUP_STATE.update(
            state="running", mode=mode, model_key=model_key or "", error="",
            started_at=time.time(), finished_at=None, progress=None)
    if payload.enable_vision is not None:
        background_tasks.add_task(_run_local_model_setup, mode, model_key, payload.enable_vision)
    elif model_key:
        background_tasks.add_task(_run_local_model_setup, mode, model_key)
    else:
        background_tasks.add_task(_run_local_model_setup, mode)
    return _local_model_setup_snapshot()


@app.post("/api/local-model/stop")
def stop_local_model() -> dict:
    """停止由 Mollibrary 登记且身份核验通过的本地服务；外部服务不受影响。"""
    with _LOCAL_MODEL_SETUP_LOCK:
        if DOCTASK and DOCTASK.is_active() and getattr(DOCTASK.cfg, "vlm_enabled", False):
            raise HTTPException(409, "文档正在使用本地视觉模型")
        if TASK.state in ("running", "stopping") and TASK.active_model_source == "local":
            raise HTTPException(409, "本地模型正在用于翻译任务，暂不能停止")
        if _LOCAL_MODEL_SETUP_STATE["state"] in ("running", "stopping"):
            raise HTTPException(409, "本地模型配置正在运行，暂不能停止")
        previous_state = _LOCAL_MODEL_SETUP_STATE["state"]
        _LOCAL_MODEL_SETUP_STATE["state"] = "stopping"
    try:
        from webui.local_llm import runtime
        result = runtime.stop_managed(PROJECT_ROOT)
    finally:
        with _LOCAL_MODEL_SETUP_LOCK:
            if _LOCAL_MODEL_SETUP_STATE["state"] == "stopping":
                _LOCAL_MODEL_SETUP_STATE["state"] = previous_state
    if result in ("stopped", "stale"):
        # 只有托管服务确已停止（或登记早已失效）时活动地址才确定无效；
        # external/foreign/unverified/none 下外部或未核验端点仍可能存活，变量保留。
        os.environ.pop("BBM_ACTIVE_LOCAL_MODEL", None)
    return {"status": result, "local": local_model_state(probe=False)}


# ---------------- 任务 ----------------

class StartPayload(BaseModel):
    model_config = {"protected_namespaces": ()}  # 允许 model_name 字段

    book: str
    provider: Optional[str] = "chatgptapi"  # 已弃用：UI 固定 OpenAI 兼容路线，仅兼容旧数据
    model_name: Optional[str] = ""
    api_key: Optional[str] = ""
    api_base: Optional[str] = ""
    model_source: str = "cloud"          # cloud / local：任务按来源解析接口与密钥
    api_style: Optional[str] = ""        # openai / anthropic；""=自动推导（api_base 含 /anthropic）
    restart: bool = False                # 显式从头重译：先快照正本为版本、清 .bin/temp、不带 --resume
    language: str = "zh-hans"
    source_language: str = "auto"        # auto = 模型自动判断，绝不当作目标语言
    temperature: Optional[float] = 1.0
    translation_profile: str = "standard"
    max_segment_chars: int = 320
    single_sentence: bool = False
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
    progress_revision: Optional[str] = None
    ja_ruby: bool = False
    ja_kana: bool = True
    ja_loans: bool = True
    ja_short_pairs: bool = False
    auto_export_azw3: bool = False


@app.post("/api/task/start")
async def task_start(p: StartPayload) -> dict:
    if p.translation_profile not in {"standard", "inst_trans", "hymt_fast", "hymt_literary"}:
        raise HTTPException(400, "未知的翻译策略")
    if not 0 <= p.max_segment_chars <= 5000:
        raise HTTPException(400, "智能分段长度应在 0 到 5000 之间")
    # 双语成品（正本/语言变体/排版版本/中间文件）绝不能作为翻译源：
    # 在模型解析与本地健康检查之前就拒绝，绝不浪费一次健康门禁重试循环
    if classify_bilingual_output(p.book) is not None:
        raise HTTPException(
            400, "双语成品不能作为翻译源，请选择原始书籍"
                 f"（成品文件：{p.book}）")
    payload = p.model_dump()
    payload["provider"] = "chatgptapi"  # 忽略入参 provider，固定 OpenAI 兼容路线
    payload["source_language"] = normalize_source_language(p.source_language)
    resolved = resolve_model_profile(p.model_source)
    if resolved["model_source"] == "local":
        # 本地推理：接口 / 模型 / 密钥全部来自实时本地状态，不透传云端字段
        payload.update(resolved)
        # 健康门禁：真实 HTTP 直连探测 /health + /v1/models（有界重试+退避），
        # 服务未就绪绝不开始翻译（绝不静默落入失败重试循环、绝不写空检查点）
        await ensure_local_service_ready(resolved["api_base"], resolved["model_name"])
    else:
        key = payload.get("api_key") or ""
        if key.startswith("****") or not key:
            # 掩码或空 Key → 回落云端 profile 存量 Key（旧 runs 重放的健壮性）；
            # 两边都没有时才报错，别等上游 401
            key = load_json(CONFIG_PATH, {}).get("api_key", "")
        payload["api_base"] = payload["api_base"] or resolved["api_base"]
        payload["model_name"] = payload["model_name"] or resolved["model_name"]
        # 回环接口（Ollama / LM Studio 等）无需密钥
        if not key and not api_base_is_loopback(payload["api_base"]):
            raise HTTPException(400, "云端推理缺少 API Key，请先在「模型设置」保存云端接口配置")
        payload["api_key"] = key
    # api_style 在 TASK.start 的单一解析点落地（手动 / 调度器共用同一优先级）
    return await TASK.start(payload, resume=p.resume)


@app.post("/api/task/stop")
async def task_stop() -> dict:
    # 与 ScheduleManager.tick 的窗口结束自动停止区分开：只有用户经此端点停止
    # 调度器启动的任务才挂起自动调度（manual_stop 持久化，重启后仍生效）。
    # 必须在 await TASK.stop() 之前落盘：stop 最多等待子进程退出十几秒，
    # 期间任何时刻的 tick 或崩溃重启都必须已看见挂起标记，否则调度器可能在
    # 停止尚未完成时照常自动启动或续译。tick 的窗口结束自动暂停不走此端点，
    # 手动任务（started_by_scheduler=False）也不会设置。
    scheduler_started = TASK.state in ("running", "stopping") and TASK.started_by_scheduler
    if scheduler_started:
        SCHEDULER.request_manual_stop()
    return await TASK.stop()


@app.get("/api/task/status")
async def task_status() -> dict:
    return TASK.status()


@app.get("/api/task/logs")
async def task_logs(limit: int = 300) -> dict:
    # deque 本身有界（maxlen），这里只需把 limit 夹到正数区间，防负数切片
    # 从队列头部误取内容；行文本已在 push_log 处统一脱敏。
    limit = max(1, min(int(limit), 1000))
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
            while not TASK.streams_closing:
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=15)
                    if TASK.streams_closing:
                        break
                    yield f"event: {ev['type']}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            TASK.unsubscribe(q)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---------------- 任务运行历史（runs.json 持久化） ----------------

@app.get("/api/task/runs")
async def task_runs(limit: int = 50) -> dict:
    """持久运行记录（新→旧）；前端重试时重放其中的 start_payload。"""
    limit = max(1, min(int(limit), RUNS_INDEX_LIMIT))
    return {"runs": load_runs_index()[:limit]}


@app.get("/api/task/runs/{run_id}")
async def task_run_detail(run_id: str) -> dict:
    entry = find_run_entry(run_id)
    if entry is None:
        raise HTTPException(404, "运行记录不存在")
    out = dict(entry)
    out["log_tail"] = _read_log_tail(run_id, 100)
    return out


@app.get("/api/task/runs/{run_id}/log")
async def task_run_log(run_id: str, download: int = 0):
    """本次运行的完整日志（纯文本）；download=1 时带 Content-Disposition。"""
    path = _run_log_path(run_id)
    if not path.is_file():
        raise HTTPException(404, "运行日志不存在")
    if download:
        return FileResponse(path, filename=f"{run_id}-task.log",
                            media_type="text/plain; charset=utf-8")
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        raise HTTPException(404, "运行日志不存在")
    return PlainTextResponse(text, media_type="text/plain; charset=utf-8")


# ---------------- 定时计划 ----------------

class SchedulePayload(BaseModel):
    enabled: Optional[bool] = None
    start: Optional[str] = None
    end: Optional[str] = None
    weekdays: Optional[list[int]] = None
    windows: Optional[list[dict]] = None
    auto_resume: Optional[bool] = None
    task: Optional[dict] = None
    queue: Optional[list[dict]] = None


def _parse_schedule_windows(raw_windows: Optional[list[dict]],
                            legacy_start: Optional[str],
                            legacy_end: Optional[str],
                            current: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """解析请求窗口；未提供 windows 时旧 start/end 迁移为单一每日窗口。"""
    if raw_windows is None:
        if legacy_start is None and legacy_end is None:
            return current
        start = current[0][0] if legacy_start is None else legacy_start
        end = current[0][1] if legacy_end is None else legacy_end
        try:
            parse_hm(start)
            parse_hm(end)
        except ValueError as exc:
            raise HTTPException(400, f"时间格式应为 HH:MM：{exc}") from exc
        if start == end:
            raise HTTPException(400, "开始和结束时间必须不同")
        return [(start, end)]

    if not isinstance(raw_windows, list) or not raw_windows:
        raise HTTPException(400, "至少需要一个运行窗口")
    windows: list[tuple[str, str]] = []
    for raw in raw_windows:
        if not isinstance(raw, dict):
            raise HTTPException(400, "窗口格式应为 {start, end}")
        start, end = str(raw.get("start", "")), str(raw.get("end", ""))
        try:
            parse_hm(start)
            parse_hm(end)
        except ValueError as exc:
            raise HTTPException(400, f"时间格式应为 HH:MM：{exc}") from exc
        if start == end:
            raise HTTPException(400, f"窗口 {start} 的开始和结束时间必须不同")
        windows.append((start, end))
    return windows


def _parse_schedule_weekdays(raw_weekdays: Optional[list[int]],
                             current: set[int]) -> set[int]:
    if raw_weekdays is None:
        return current
    weekdays: set[int] = set()
    for item in raw_weekdays:
        if item not in WEEKDAYS_ALL:
            raise HTTPException(400, "星期取值应为 1（周一）到 7（周日）")
        weekdays.add(item)
    if not weekdays:
        raise HTTPException(400, "至少选择一个运行日")
    return weekdays


def _describe_schedule(windows: list[tuple[str, str]], weekdays: set[int]) -> str:
    day_names = {1: "一", 2: "二", 3: "三", 4: "四", 5: "五", 6: "六", 7: "日"}
    days = ("每天" if set(weekdays) == set(WEEKDAYS_ALL)
            else "每周" + "、".join(day_names[wd] for wd in sorted(weekdays)))
    spans = " + ".join(f"{s} → {e}" for s, e in windows)
    return f"{days} {spans}"


@app.get("/api/schedule")
async def get_schedule() -> dict:
    return SCHEDULER.status()


@app.put("/api/schedule")
async def put_schedule(p: SchedulePayload) -> dict:
    windows = _parse_schedule_windows(p.windows, p.start, p.end, SCHEDULER.windows)
    weekdays = _parse_schedule_weekdays(p.weekdays, SCHEDULER.weekdays)
    if (p.windows is not None or p.start is not None or p.end is not None
            or p.weekdays is not None) and windows_overlap(windows, weekdays):
        raise HTTPException(400, "运行窗口相互重叠（已考虑跨天溢出与周日→周一回绕）")

    queue = None
    if p.queue is not None or p.task is not None:
        if TASK.state in ("running", "stopping") and TASK.started_by_scheduler:
            raise HTTPException(409, "定时队列正在运行，暂不能替换队列")
        raw_tasks = p.queue if p.queue is not None else [p.task]
        if len(raw_tasks) > 50:
            raise HTTPException(400, "定时队列最多包含 50 本书")
        queue = []
        seen_books: set[str] = set()
        for raw_task in raw_tasks:
            try:
                task = StartPayload(**raw_task).model_dump()
            except ValueError as exc:
                raise HTTPException(400, "任务参数无效") from exc
            book = safe_book_path(task["book"])
            if not book.is_file() or book.suffix.lower().lstrip(".") not in SUPPORTED_EXT:
                raise HTTPException(404, "书库中找不到此书")
            if classify_bilingual_output(book.name) is not None:
                raise HTTPException(400, "双语成品不能加入定时队列，请选择原始书籍")
            if task["test"]:
                raise HTTPException(400, "请选择正式翻译任务加入定时计划")
            if book.name.casefold() in seen_books:
                raise HTTPException(400, "定时队列中不能重复添加同一本书")
            has_saved_completion = (
                book.name.casefold() in SCHEDULER.completed_books
                and any(Path(item.get("book", "")).name.casefold() == book.name.casefold()
                        for item in SCHEDULER.queue)
            )
            existing_output = find_canonical_output(book)
            if existing_output is not None and existing_output.is_file() and not has_saved_completion:
                raise HTTPException(409, "这本书已有双语成品，不能加入定时队列")
            seen_books.add(book.name.casefold())
            task["book"] = book.name
            task.pop("api_key")
            task.pop("resume")
            task.pop("restart")  # 定时计划只续译，绝不从头重译
            queue.append(_scrub_payload_urls(task))  # 计划档不落任何 URL 凭据

    SCHEDULER.windows = windows  # start_hm/end_hm 第一窗口镜像经 property 同步
    SCHEDULER.weekdays = weekdays
    manual_stop_cleared = False
    if p.enabled is not None:
        if p.enabled and not SCHEDULER.enabled:
            SCHEDULER.attempted_window = None
        if p.enabled and SCHEDULER.manual_stop:
            # 重新启用计划是明确的用户操作：清除手动停止挂起；
            # 同时重置窗口标记，让当前窗口内的这次保存立即恢复自动启动
            SCHEDULER.manual_stop = False
            SCHEDULER.attempted_window = None
            manual_stop_cleared = True
        SCHEDULER.enabled = p.enabled
    if p.auto_resume is not None:
        SCHEDULER.auto_resume = p.auto_resume
    if queue is not None:
        SCHEDULER.queue = queue
        if p.queue is None:
            # Legacy single-task binding intentionally starts that task as a fresh schedule item.
            SCHEDULER.completed_books = set()
        else:
            queue_books = {Path(item.get("book", "")).name.casefold() for item in queue}
            SCHEDULER.completed_books.intersection_update(queue_books)
        if queue:
            SCHEDULER.queue_index = next(
                (i for i, item in enumerate(queue)
                 if Path(item.get("book", "")).name.casefold() not in SCHEDULER.completed_books),
                len(queue) - 1,
            )
            SCHEDULER.task = queue[SCHEDULER.queue_index]
            SCHEDULER.completed = all(
                Path(item.get("book", "")).name.casefold() in SCHEDULER.completed_books
                for item in queue
            )
        else:
            SCHEDULER.queue_index = 0
            SCHEDULER.task = {}
            SCHEDULER.completed_books.clear()
            SCHEDULER.completed = False
        if SCHEDULER.manual_stop:  # 替换队列同样是明确的用户操作
            SCHEDULER.manual_stop = False
            manual_stop_cleared = True
        SCHEDULER.attempted_window = None
        SCHEDULER.revision += 1
    SCHEDULER.save()
    if manual_stop_cleared:
        SCHEDULER.log("手动停止已清除：调度器恢复自动启动与续译")
    SCHEDULER.log("计划已更新: "
                  f"{'启用' if SCHEDULER.enabled else '停用'} "
                  + _describe_schedule(SCHEDULER.windows, SCHEDULER.weekdays))
    return SCHEDULER.status()


# ---------------- 模型验证（两阶段） ----------------

VERIFY_SAMPLE_TEXT = "The weather is nice today."

# URL userinfo（scheme://user:pass@）：host 前、不含 /?#空白的 user[:pass] 段。
# 排除 ?/# 保证 query/fragment 里的 a@b 不会被误当成凭据；无 scheme:// 前缀的普通
# 文字（如邮箱 a@b.com）永不命中。
_CRED_IN_URL = re.compile(r"(?i)([a-z][a-z0-9+.-]*://)[^\s/@?#]+(?::[^\s/@?#]+)?@")


def scrub_url_credentials(text: str) -> str:
    """任意文本里的 URL userinfo 统一脱敏，保留 scheme/host/port（含 path/query）：
    socks5://user:pass@host:1080 → socks5://***@host:1080。"""
    return _CRED_IN_URL.sub(lambda m: f"{m.group(1)}***@", text)


def _scrub_error(exc: Exception, *secrets: str) -> str:
    """错误信息不回显 API Key，也不回显代理 URL 里的用户名/密码
    （OpenAI SDK / httpx 的报错偶尔会带配置回显）。"""
    text = f"{type(exc).__name__}: {exc}"
    text = scrub_url_credentials(text)
    for s in secrets:
        if s and len(s) >= 6 and s in text:
            text = text.replace(s, "****")
    return text[:400]


_SENSITIVE_QUERY_KEY = re.compile(
    r"key|token|secret|passw|credential|auth|signature", re.I)


def safe_api_base(api_base: str) -> str:
    """api_base 的只读展示版（/api/model/verify 回给 UI 用）：
    清 userinfo、敏感 query 参数（key/token/…）和 fragment，保留 scheme/host/port、
    path 与普通 query；真实请求永远使用原始 api_base。无法解析时整体打码，不回显。"""
    raw = (api_base or "").strip()
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
        host = parts.hostname or ""
        if parts.port:
            host = f"{host}:{parts.port}"
        kept = "&".join(
            f"{k}={v}" for k, v in parse_qsl(parts.query, keep_blank_values=True)
            if not _SENSITIVE_QUERY_KEY.search(k))
        return urlunsplit((parts.scheme, host, parts.path, kept, ""))
    except ValueError:
        return "(地址格式无效，已隐藏)"


def create_model_client(api_key: str, api_base: str):
    """构建模型验证用 OpenAI 客户端，返回 (client, 代理降级告警)。
    模块级 helper：openai/httpx 均延迟导入保持原状；测试整体替换本函数注入替身。"""
    import httpx
    from openai import OpenAI

    kwargs, warnings = safe_httpx_kwargs(timeout=15, api_base=api_base)
    transport = httpx.Client(**kwargs)
    client = OpenAI(api_key=api_key or "local", base_url=api_base or None,
                    timeout=15, max_retries=0, http_client=transport)
    return client, warnings


def create_anthropic_client(api_key: str, api_base: str):
    """构建 Anthropic 兼容验证客户端（messages.create 用），返回 (client, 代理降级告警)。
    与 create_model_client 同级的模块注入边界：测试整体替换本函数注入替身。
    anthropic SDK 用 base_url + /v1/messages 路径，api_base 不应带 /v1 后缀。"""
    import httpx
    from anthropic import Anthropic

    kwargs, warnings = safe_httpx_kwargs(timeout=15, api_base=api_base)
    transport = httpx.Client(**kwargs)
    client = Anthropic(api_key=api_key or "local", base_url=api_base or None,
                       timeout=15, max_retries=0, http_client=transport)
    return client, warnings


ANTHROPIC_VERSION_HEADER = "2023-06-01"


def _anthropic_models_url(api_base: str) -> str:
    base = (api_base or "").strip().rstrip("/")
    if base.endswith("/v1"):
        return base + "/models"
    return base + "/v1/models"


def fetch_anthropic_model_ids(api_key: str, api_base: str) -> tuple[list[str], list[str]]:
    """Anthropic 兼容端点的模型列表：GET {base}/v1/models，x-api-key + anthropic-version 头。
    纯列表类 GET（配额纪律：不发 completion）。模块级 helper：测试可整体替换。"""
    import httpx
    kwargs, warnings = safe_httpx_kwargs(timeout=15, api_base=api_base)
    headers = {"x-api-key": api_key or "", "anthropic-version": ANTHROPIC_VERSION_HEADER}
    with httpx.Client(**kwargs) as client:
        resp = client.get(_anthropic_models_url(api_base), headers=headers, timeout=15)
        resp.raise_for_status()
        payload = resp.json()
    rows = None
    if isinstance(payload, dict):
        rows = payload.get("data") if isinstance(payload.get("data"), list) else payload.get("models")
    ids = []
    if isinstance(rows, list):
        ids = sorted({str(r.get("id")) for r in rows
                      if isinstance(r, dict) and r.get("id")})
    return ids, warnings


def create_verify_translator(api_key: str, lang_name: str, api_base: Optional[str],
                             translation_profile: str, source_language: Optional[str]):
    """试译阶段翻译器工厂：与 create_model_client 同级的模块注入边界。
    book_maker 延迟导入保持原状；测试整体替换本函数后，executor 线程内
    不再触发 book_maker/litellm 真实导入链——试译全程纯 Python 替身，
    worker 线程不可能被重导入/网络拖过 wait_for 超时（超时会令
    asyncio.run 的 shutdown_default_executor 永久 join 线程，挂死测试）。"""
    from book_maker.translator import ChatGPTAPI
    return ChatGPTAPI(api_key, lang_name, api_base=api_base or None,
                      translation_profile=translation_profile,
                      source_language=source_language)


class VerifyModelPayload(BaseModel):
    model_config = {"protected_namespaces": ()}

    api_key: str = ""
    api_base: Optional[str] = ""
    model_name: Optional[str] = ""
    model_source: str = "cloud"        # cloud / local：本地验证实时解析端口与模型名
    api_style: Optional[str] = ""      # openai / anthropic；""=自动推导
    language: str = "zh-hans"
    source_language: str = "auto"
    translation_profile: str = "standard"
    sample_text: Optional[str] = ""
    provider: Optional[str] = None  # 已弃用，仅兼容旧数据


@app.post("/api/model/verify")
async def verify_model(p: VerifyModelPayload) -> dict:
    """两阶段验证模型：① 探测 {api_base}/models 列表；② 用当前模型短试译。
    列表失败不阻断试译（手填模型也应能验证）。Key 只在服务端使用，
    不出现在任何返回值里；旧接口 /api/test_connection 保持不变。
    掩码 Key 只按云端 profile 回落；本地来源实时解析端口/模型名。
    代理不兼容时降级直连并给出可读告警（warnings），全过程结构化落盘日志。"""
    api_key = p.api_key
    if (p.model_source or "cloud").strip().lower() == "local":
        local = local_model_state()
        if not local["available"]:
            raise HTTPException(400, "本地模型不可用：请先用启动器 --setup-local 安装并启动本地模型")
        api_base, model_name, api_key = local["api_base"], local["model_name"], "local"
        api_style = "openai"
    else:
        if api_key.startswith("****"):
            api_key = load_json(CONFIG_PATH, {}).get("api_key", "")
        api_base = (p.api_base or "").strip()
        model_name = (p.model_name or "").strip()
        # 端点协议：显式传参 > config.json 存储的覆盖 > 按 api_base 自动推导
        api_style = derive_api_style(
            api_base, explicit=p.api_style,
            stored=str(load_json(CONFIG_PATH, {}).get("api_style") or ""))
    source_text = (p.sample_text or "").strip() or VERIFY_SAMPLE_TEXT
    lang_name = LANGUAGES.get(p.language, p.language)
    src_code = normalize_source_language(p.source_language)
    src_name = None if src_code == "auto" else LANGUAGES.get(src_code, src_code)
    loop = asyncio.get_running_loop()
    is_loopback = api_base_is_loopback(api_base)
    try:
        host = urlsplit(api_base).hostname if api_base else None
    except ValueError:
        host = None
    proxy_warnings: list[str] = []
    started = time.time()

    LOG.info("model.verify start api_base=%s model=%s lang=%s loopback=%s style=%s",
             safe_proxy_desc(api_base) or "(官方默认)", model_name or "-",
             p.language, is_loopback, api_style)

    def note_warnings(stage: str, warnings: list[str]) -> None:
        for w in warnings:
            if w not in proxy_warnings:
                proxy_warnings.append(w)
            LOG.warning("model.verify.%s proxy_fallback %s", stage, w)

    def make_client():
        client, warnings = create_model_client(api_key, api_base)
        note_warnings("client", warnings)
        return client

    def make_anthropic_client():
        client, warnings = create_anthropic_client(api_key, api_base)
        note_warnings("client", warnings)
        return client

    async def stage_models() -> dict:
        t0 = time.time()

        def run() -> list[str]:
            if api_style == "anthropic":
                # Anthropic 兼容：列表类 GET {base}/v1/models（x-api-key + anthropic-version）
                ids, warnings = fetch_anthropic_model_ids(api_key, api_base)
                note_warnings("client", warnings)
                return ids
            with make_client() as client:
                return sorted(m.id for m in client.models.list())

        try:
            models = await asyncio.wait_for(loop.run_in_executor(None, run), 20)
        except Exception as exc:  # noqa: BLE001 - 阶段失败原样带出，不阻断下一阶段
            error = _scrub_error(exc, api_key)
            LOG.warning("model.verify.stage stage=models ok=False ms=%d error=%s",
                        int((time.time() - t0) * 1000), error)
            return {"ok": False, "ms": int((time.time() - t0) * 1000), "count": None,
                    "models": [], "error": error}
        ms = int((time.time() - t0) * 1000)
        LOG.info("model.verify.stage stage=models ok=True ms=%d count=%d", ms, len(models))
        return {"ok": True, "ms": ms,
                "count": len(models), "models": models, "error": None}

    async def stage_translate() -> dict:
        t0 = time.time()

        def run() -> str:
            if api_style == "anthropic":
                # Anthropic 兼容：messages.create 短试译（唯一允许的 completion，样本极小）
                prompt = (f"Help me translate the text within triple backticks into {lang_name} "
                          f"and provide only the translated result.\n```\n{source_text}\n```")
                with make_anthropic_client() as client:
                    result = client.messages.create(
                        model=model_name,
                        max_tokens=128,
                        messages=[{"role": "user", "content": prompt}],
                    )
                blocks = getattr(result, "content", None) or []
                # 某些兼容端点会返回 text=None 的内容块（getattr 的默认值对
                # 显式 None 不生效），直接 join 会抛 TypeError——只取 str 文本
                text = "".join(b.text for b in blocks
                               if isinstance(getattr(b, "text", None), str)).strip()
            else:
                t = create_verify_translator(api_key or "test", lang_name, api_base,
                                             p.translation_profile, src_name)
                with t.openai_client:
                    messages = t.create_messages(source_text)
                options = {}
                if host == "api.deepseek.com":
                    options["extra_body"] = {"thinking": {"type": "disabled"}}
                with make_client() as client:
                    result = client.chat.completions.create(
                        model=model_name,
                        messages=messages,
                        max_tokens=128,
                        **options,
                    )
                choices = result.choices
                text = (choices[0].message.content or "").strip() if choices else ""
            if not text:
                raise RuntimeError("模型没有返回可用译文")
            return text

        try:
            text = await asyncio.wait_for(loop.run_in_executor(None, run), 20)
        except Exception as exc:  # noqa: BLE001
            error = _scrub_error(exc, api_key)
            LOG.warning("model.verify.stage stage=translate ok=False ms=%d error=%s",
                        int((time.time() - t0) * 1000), error)
            return {"ok": False, "ms": int((time.time() - t0) * 1000),
                    "text": None, "error": error}
        ms = int((time.time() - t0) * 1000)
        LOG.info("model.verify.stage stage=translate ok=True ms=%d model=%s",
                 ms, model_name)
        return {"ok": True, "ms": ms,
                "text": (text or "")[:400], "error": None}

    models_stage = await stage_models()
    if not model_name and models_stage["count"] == 1:
        model_name = models_stage["models"][0]
    translate_stage = await stage_translate() if model_name else {
        "ok": False, "ms": 0, "text": None, "error": "请选择或填写模型名称",
    }
    if proxy_warnings:
        # 代理降级告警并入 stage 错误文案：前端现有 v-alert 直接可见
        hint = "提示：代理已降级直连（" + "；".join(proxy_warnings) + "）"
        if not models_stage["ok"]:
            models_stage["error"] = f"{models_stage['error'] or ''}（{hint}）".strip()
        if not translate_stage["ok"]:
            translate_stage["error"] = f"{translate_stage['error'] or ''}（{hint}）".strip()

    ok = bool(translate_stage["ok"])
    LOG.info("model.verify done ok=%s total_ms=%d",
             ok, int((time.time() - started) * 1000))
    return {
        "ok": ok,
        "model_list_ok": bool(models_stage["ok"]),
        "translate_ok": bool(translate_stage["ok"]),
        "model_source": "local" if (p.model_source or "cloud").strip().lower() == "local" else "cloud",
        "api_style": api_style,
        "model_name": model_name or "(默认)",
        "api_base": safe_api_base(api_base) or "(官方默认)",
        "language": lang_name,
        "language_code": p.language,
        "source_language": src_name or "自动识别",
        "source_language_code": src_code,
        "source_text": source_text,
        "result_text": translate_stage.get("text"),
        "ms": models_stage["ms"] + translate_stage["ms"],
        "warnings": list(proxy_warnings),
        "stages": {"models": models_stage, "translate": translate_stage},
    }


# ---------------- 连接测试 ----------------

class TestConnPayload(BaseModel):
    model_config = {"protected_namespaces": ()}

    api_key: str = ""
    api_base: Optional[str] = ""
    model_name: Optional[str] = ""
    model_source: str = "cloud"
    api_style: Optional[str] = ""      # openai / anthropic；""=自动推导
    language: str = "zh-hans"
    source_language: str = "auto"
    translation_profile: str = "standard"
    provider: Optional[str] = None  # 已弃用，仅兼容旧数据


@app.post("/api/test_connection")
async def test_connection(p: TestConnPayload) -> dict:
    """两种风格都只发列表类 GET（契约 §1.4，绝不发 completion）：
    openai 风格 GET {api_base}/models（OpenAI 客户端）；anthropic 风格
    GET {base}/v1/models（x-api-key + anthropic-version 头）。
    真正的试译验证交给 /api/model/verify。掩码 Key 只按云端 profile 回落；
    本地来源实时解析端口/模型名。"""
    api_key, api_base, model_name = p.api_key, (p.api_base or "").strip(), (p.model_name or "").strip()
    if (p.model_source or "cloud").strip().lower() == "local":
        local = local_model_state()
        if not local["available"]:
            raise HTTPException(400, "本地模型不可用：请先用启动器 --setup-local 安装并启动本地模型")
        api_base, model_name, api_key = local["api_base"], local["model_name"], "local"
        api_style = "openai"
    else:
        if api_key.startswith("****"):
            api_key = load_json(CONFIG_PATH, {}).get("api_key", "")
        api_style = derive_api_style(
            api_base, explicit=p.api_style,
            stored=str(load_json(CONFIG_PATH, {}).get("api_style") or ""))
    lang = LANGUAGES.get(p.language, p.language)
    src_code = normalize_source_language(p.source_language)
    LOG.info("test_connection start api_base=%s model=%s lang=%s source=%s src_lang=%s style=%s",
             safe_proxy_desc(api_base) or "(官方默认)",
             model_name or "-", p.language, p.model_source, src_code, api_style)

    if api_style == "anthropic":
        def run() -> str:
            ids, _ = fetch_anthropic_model_ids(api_key, api_base)
            return f"Anthropic 兼容接口连接成功，发现 {len(ids)} 个模型"
    else:
        def run() -> str:
            client, _ = create_model_client(api_key or "test", api_base)
            with client:
                ids = [m.id for m in client.models.list()]
            return f"OpenAI 兼容接口连接成功，发现 {len(ids)} 个模型"

    t0 = time.time()
    try:
        text = await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(None, run), 45)
        LOG.info("test_connection ok ms=%d", int((time.time() - t0) * 1000))
        return {"ok": True, "text": (text or "")[:200], "ms": int((time.time() - t0) * 1000)}
    except asyncio.TimeoutError:
        LOG.warning("test_connection timeout ms=%d", int((time.time() - t0) * 1000))
        return {"ok": False, "error": "请求超时 (45s)，请检查网络 / 代理 / API Base"}
    except Exception as exc:
        error = _scrub_error(exc, api_key)
        LOG.warning("test_connection fail ms=%d error=%s",
                    int((time.time() - t0) * 1000), error)
        return {"ok": False, "error": error}


class FetchModelsPayload(BaseModel):
    model_config = {"protected_namespaces": ()}

    api_base: str = ""
    api_key: str = ""
    api_style: Optional[str] = ""      # openai / anthropic；""=自动推导


@app.post("/api/models/fetch")
async def fetch_models(p: FetchModelsPayload) -> dict:
    """拉取模型列表供前端下拉选择：openai 风格 GET {api_base}/models（OpenAI 客户端）；
    anthropic 风格 GET {api_base}/v1/models（x-api-key + anthropic-version 头）。
    全部是列表类 GET，绝不发 completion。"""
    key = p.api_key
    if key.startswith("****"):
        key = load_json(CONFIG_PATH, {}).get("api_key", "")
    api_base = p.api_base.strip()
    api_style = derive_api_style(api_base, explicit=p.api_style,
                                 stored=str(load_json(CONFIG_PATH, {}).get("api_style") or ""))
    LOG.info("models.fetch start api_base=%s style=%s",
             safe_proxy_desc(api_base) or "(官方默认)", api_style)

    def run() -> tuple[list[str], list[str]]:
        if api_style == "anthropic":
            return fetch_anthropic_model_ids(key, api_base)
        import httpx
        from openai import OpenAI
        kwargs, warnings = safe_httpx_kwargs(timeout=15, api_base=api_base)
        for w in warnings:
            LOG.warning("models.fetch proxy_fallback %s", w)
        transport = httpx.Client(**kwargs)
        with OpenAI(api_key=key or "empty", base_url=api_base or None,
                    timeout=15, max_retries=0, http_client=transport) as client:
            resp = client.models.list()
            return sorted(m.id for m in resp.data), warnings

    t0 = time.time()
    try:
        models, warnings = await asyncio.wait_for(
            asyncio.get_running_loop().run_in_executor(None, run), 20)
        LOG.info("models.fetch ok ms=%d count=%d",
                 int((time.time() - t0) * 1000), len(models))
        return {"ok": True, "models": models, **({"warnings": warnings} if warnings else {})}
    except asyncio.TimeoutError:
        LOG.warning("models.fetch timeout ms=%d", int((time.time() - t0) * 1000))
        return {"ok": False, "error": "请求超时 (20s)，请检查 API Base 与网络/代理"}
    except Exception as exc:
        error = _scrub_error(exc, key)
        if any(w in error.lower() for w in ("proxy", "invalidurl", "invalid port")):
            error += ("（代理地址无效或不可用：请检查系统代理环境变量 "
                      "http_proxy/https_proxy/all_proxy/no_proxy 是否为合法 URL）")
        LOG.warning("models.fetch fail ms=%d error=%s",
                    int((time.time() - t0) * 1000), error)
        return {"ok": False, "error": error}


# ---------------- 成品 / 导出 / 版本 ----------------

def _runs_output_map() -> dict[str, str]:
    """文件名 → 最近一次产出它的 run_id（runs.json 新→旧，先到先得）。"""
    mapping: dict[str, str] = {}
    for row in load_runs_index():
        for out in row.get("outputs") or []:
            name = str(out.get("file") or "")
            if name and name not in mapping:
                mapping[name] = row.get("run_id")
    return mapping


def _export_origin_path(target: Path) -> Path:
    return RUNS_DIR / "exports" / f"{target.name}.origin.json"


def _output_owner(path: Path, candidates: list[Path]) -> Path | None:
    """Prefer a matching source format, then the recorded conversion source."""
    for book in candidates:
        if book.suffix.lower() == path.suffix.lower():
            return book
    origin = load_json(_export_origin_path(path), {})
    if isinstance(origin, dict) and origin.get("book"):
        return next((book for book in candidates if book.name == origin["book"]), None)
    # No reliable way to assign an old conversion to one of several books.
    return candidates[0] if len(candidates) == 1 else None


@app.get("/api/outputs")
async def outputs() -> list[dict]:
    run_map = _runs_output_map()
    rows = []
    sources: dict[str, list[Path]] = {}
    files = book_workspace.iter_library_files(BOOKS_DIR)
    for p in files:
        if not p.name.startswith(".") and p.suffix.lower()[1:] in SUPPORTED_EXT and classify_bilingual_output(p.name) is None:
            sources.setdefault(p.stem, []).append(p)
    for p in files:
        if p.name.startswith("."):
            continue
        classified = classify_bilingual_output(p.name)
        if classified is None:
            continue
        edition = str(classified["edition"])
        locale = classified["locale"]
        layout = bool(classified["layout"])
        study = classified.get("study")
        temp = edition == "temp"
        preview = edition == "preview"
        src_stem = str(classified["src_stem"])
        owner = _output_owner(p, sources.get(src_stem, []))
        src_name = owner.name if owner else f"{src_stem}{p.suffix.lower()}"
        canonical = (not layout and not study and not temp and not preview and locale is None
                     and (owner is None or p.suffix.lower() == owner.suffix.lower())
                     and p.suffix.lower()[1:] in SUPPORTED_EXT)
        rows.append({"name": p.name, "size": p.stat().st_size,
                     "mtime": p.stat().st_mtime,
                     "folder": book_workspace.relative_folder(BOOKS_DIR, p),
                     "temp": temp,
                     "preview": preview,
                     "layout": layout,
                     "study": study,
                     "locale": locale,
                     "book": src_name,
                     "format": p.suffix.lower().lstrip("."),
                     "canonical": canonical,
                     "run_id": run_map.get(p.name)})
    rows.sort(key=lambda r: -r["mtime"])
    return rows


# ---------------- 导出（ebook-convert 转换，绝不改正本） ----------------
# EXPORT_FORMATS / KINDLE_EXPORT_FORMATS 定义在模块头（TRANSLATION_OUTPUT_EXT 由其派生）。


class ExportPayload(BaseModel):
    name: str
    format: str


class LayoutExportPayload(BaseModel):
    name: str
    settings: dict[str, Any]


def _export_fail(error: str, cause: str, status: int = 200,
                 log_hint: str = "") -> JSONResponse:
    """契约形状：{ok:false, error, cause, log_hint}；客户端错误 400/404，
    环境与转换结果 200（前端统一按 cause 渲染徽标）。"""
    return JSONResponse(status_code=status, content={
        "ok": False, "error": error, "cause": cause, "log_hint": log_hint})


@app.post("/api/outputs/export")
async def outputs_export(p: ExportPayload) -> JSONResponse:
    """把双语成品用 ebook-convert 转出旁支文件（同名.<fmt>，放书库目录）。
    绝不修改/删除/覆盖正本；temp 与未排版的 preview 拒绝转换（400）；
    正本、语言变体及一切排版版本可转换；全程结构化错误。"""
    with _publishing(p.name):
        return await _convert_output(p)


async def _convert_output(p: ExportPayload) -> JSONResponse:
    fmt = (p.format or "").strip().lower().lstrip(".")
    if fmt not in EXPORT_FORMATS:
        return _export_fail(f"导出格式仅支持 {'/'.join(EXPORT_FORMATS)}",
                            "unsupported_conversion", 400)
    src = safe_book_path(p.name)
    if not src.is_file():
        return _export_fail("成品文件不存在", "unsupported_conversion", 404)
    classified = classify_bilingual_output(src.name)
    study = classified.get("study") if classified is not None else None
    if (classified is None or classified["edition"] == "temp"
            or (classified["edition"] == "preview" and not classified["layout"] and not study)):
        return _export_fail("只支持导出双语正本、助读版或排版版本；temp/普通 preview 文件不可转换",
                            "unsupported_conversion", 400)
    src_fmt = src.suffix.lower().lstrip(".")
    if fmt == src_fmt:
        return _export_fail(f"正本本身就是 {fmt} 格式，无需导出",
                            "unsupported_conversion", 400)
    exe = shutil.which("ebook-convert")
    if exe is None:
        return _export_fail("未检测到 Calibre（ebook-convert）：请安装 Calibre 后重试",
                            "calibre_missing")
    target = src.with_suffix("." + fmt)
    # 不能把另一本同名书的正本当做旁支导出。例如 A.epub → TXT 时，
    # A_bilingual.txt 可能已经是 A.txt 的翻译，或将被调度器识别为已完成。
    source = src.with_name(f"{classified['src_stem']}.{src_fmt}")
    owner = _output_owner(src, same_stem_sources(source))

    def reserved_target() -> bool:
        books = same_stem_sources(source)
        if not classified["layout"] and not classified["locale"] and not study and any(
                book.suffix.lower() == "." + fmt for book in books):
            return True
        if target.exists() and books:
            return owner is None or _output_owner(target, books) != owner
        return False

    conflict = "目标与同名书籍或已有导出冲突，请改名或从独立排版版本导出"
    if reserved_target():
        return _export_fail(conflict, "unsupported_conversion", 409)
    log_path = RUNS_DIR / "exports" / f"{src.stem}.{fmt}.log"
    started = time.monotonic()

    def failed(message: str) -> JSONResponse:
        if target.is_file():
            message += "（已保留上次导出的文件）"
        return _export_fail(message, "conversion_failed", log_hint=str(log_path))

    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        # 临时目录与目标同卷。转换器只能写入本次工作区，成功前不动旧文件。
        with tempfile.TemporaryDirectory(dir=src.parent, prefix=".export-") as work:
            staged = Path(work) / target.name
            input_path = src
            if src_fmt == "epub" and fmt in KINDLE_EXPORT_FORMATS:
                # 局部试译必须先移除未选章节，坏标记不得回退成整本转换。
                try:
                    selection = await asyncio.to_thread(read_partial_selection, src)
                except Exception as exc:
                    LOG.exception("partial marker unreadable name=%s", src.name)
                    return failed(f"局部试译标记读取失败：{exc}")
                if selection is not None:
                    input_path = Path(work) / "kindle-input.epub"
                    try:
                        removed = await asyncio.to_thread(build_partial_kindle_input, src, input_path)
                        LOG.info("partial kindle input name=%s removed_docs=%d", src.name, len(removed))
                    except Exception as exc:
                        LOG.exception("partial kindle input failed name=%s", src.name)
                        return failed(f"Kindle 转换输入准备失败：{exc}")

            cmd = [exe, str(input_path), str(staged)]
            if src_fmt == "epub" and (fmt in KINDLE_EXPORT_FORMATS or fmt == "pdf"):
                needs_ruby_css = bool(study) or await asyncio.to_thread(japanese.has_mollibrary_ruby, src)
                if needs_ruby_css:
                    ruby_css = Path(work) / "mollibrary-ruby.css"
                    ruby_css.write_text(japanese.RUBY_EXPORT_CSS, encoding="utf-8")
                    cmd += ["--extra-css", str(ruby_css)]
            try:
                proc = await asyncio.to_thread(
                    subprocess.run, cmd,
                    capture_output=True, text=True, errors="replace", timeout=120, check=False)
            except subprocess.TimeoutExpired:
                return failed("转换超时（120s）：请重试或换一个格式")
            except OSError as exc:
                return failed(f"启动 ebook-convert 失败：{exc}")
            output = f"{proc.stdout or ''}\n{proc.stderr or ''}"
            with contextlib.suppress(OSError):
                log_path.write_text(scrub_url_credentials(output)[-20000:], encoding="utf-8")
            if proc.returncode != 0:
                tail = scrub_url_credentials(output).strip().splitlines()
                reason = (tail[-1] if tail else "").strip()[:200] or f"exit={proc.returncode}"
                return failed(f"转换失败：{reason}")
            if not staged.is_file() or not staged.stat().st_size:
                return failed("转换失败：没有生成有效的输出文件")
            # 等待 Calibre 期间可能上传了同名书。
            if reserved_target():
                return _export_fail(conflict, "unsupported_conversion", 409)
            size = staged.stat().st_size
            staged.replace(target)
            if owner:
                try:
                    save_json(_export_origin_path(target), {"book": owner.name})
                except OSError:
                    LOG.warning("Cannot record export owner for %s", target.name, exc_info=True)
    except OSError as exc:
        return failed(f"保存导出文件失败：{exc}")
    return JSONResponse(status_code=200, content={
        "ok": True, "name": target.name, "format": fmt, "size": size,
        "duration_ms": int((time.monotonic() - started) * 1000)})


@app.post("/api/outputs/layout")
async def outputs_layout(p: LayoutExportPayload) -> JSONResponse:
    """Create a validated immutable layout sibling from a bilingual EPUB."""
    src = safe_book_path(p.name)
    if not src.is_file():
        return _export_fail("成品文件不存在", "source_unavailable", 404)
    classified = classify_bilingual_output(src.name)
    if (src.suffix.lower() != ".epub" or classified is None
            or classified["edition"] == "temp"):
        return _export_fail("排版来源必须是书库内双语 EPUB 成品", "source_unavailable", 400)

    loop = asyncio.get_running_loop()
    try:
        def _run_layout():
            params = inspect.signature(export_layout_epub).parameters
            if "naming_style" in params:
                src_book = src.with_name(f"{classified['src_stem']}.epub")
                inferred_src = _infer_book_src_lang(src_book if src_book.is_file() else src)
                return export_layout_epub(
                    src,
                    src.parent,
                    p.settings,
                    naming_style=_current_naming_style(),
                    src_lang=inferred_src,
                    tgt_lang=_default_target_lang(),
                )
            return export_layout_epub(src, src.parent, p.settings)

        with _publishing(p.name):
            result = await loop.run_in_executor(None, _run_layout)
    except LayoutExportError as exc:
        status = {
            "source_unavailable": 404,
            "source_changed": 409,
            "invalid_layout": 400,
            "unknown_layout": 422,
            "input_validation_failed": 422,
            "validation_failed": 422,
            "epubcheck_failed": 422,
            "epubcheck_error": 500,
            "font_asset_missing": 500,
        }.get(exc.cause, 400)
        return JSONResponse(status_code=status, content={
            "ok": False, "error": str(exc), "cause": exc.cause,
            "issues": exc.issues,
        })
    except Exception as exc:  # noqa: BLE001 - keep the API response structured
        LOG.exception("layout export failed name=%s", src.name)
        return _export_fail(f"排版导出失败：{exc}", "layout_failed", 500)
    return JSONResponse(content={"ok": True, **result})


# ---------------- EPUB 双语合并 ----------------

class MergeBooksPayload(BaseModel):
    source: str
    translation: str
    source_revision: str
    translation_revision: str


class MergePreviewPayload(MergeBooksPayload):
    source_chapter: str
    translation_chapter: str
    source_offset: int = Field(default=0, ge=0)
    translation_offset: int = Field(default=0, ge=0)
    use_local_model: bool = False


class MergePairPayload(BaseModel):
    source_from: int = Field(ge=1)
    source_to: int = Field(ge=1)
    translation_from: int = Field(ge=1)
    translation_to: int = Field(ge=1)


class MergeChapterPayload(BaseModel):
    source_chapter: str
    translation_chapter: str
    pairs: list[MergePairPayload] = Field(min_length=1, max_length=2000)


class MergeExportPayload(MergeBooksPayload):
    chapters: list[MergeChapterPayload] = Field(min_length=1, max_length=500)


def _merge_epub(name: str) -> Path:
    path = safe_book_path(name)
    if path.suffix.lower() != ".epub" or not path.is_file():
        raise HTTPException(404, "请选择书库中存在的 EPUB 文件 / Select an existing EPUB.")
    return path


def _merge_inputs(p: MergeBooksPayload) -> tuple[Path, Path]:
    original, translation = _merge_epub(p.source), _merge_epub(p.translation)
    if original == translation:
        raise HTTPException(400, "原书和译本必须是不同的文件 / Choose two different files.")
    if (epub_merge.revision(original) != p.source_revision
            or epub_merge.revision(translation) != p.translation_revision):
        raise HTTPException(409, "书籍已变化，请重新载入 / Reload these books before continuing.")
    return original, translation


@contextlib.contextmanager
def _merge_errors():
    from zipfile import BadZipFile
    from lxml.etree import XMLSyntaxError

    try:
        yield
    except epub_merge.MergeError as exc:
        raise HTTPException(422, str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, "书籍已不存在 / A selected book is missing.") from exc
    except (BadZipFile, XMLSyntaxError, KeyError) as exc:
        raise HTTPException(422, "无法读取这份 EPUB 的结构 / Could not read the EPUB structure.") from exc


@app.get("/api/books/merge/chapters")
def merge_book_chapters(name: str, translated: bool = False) -> dict:
    with _merge_errors():
        path = _merge_epub(name)
        version = epub_merge.revision(path)
        chapters = epub_merge.describe(path, translated)
        if epub_merge.revision(path) != version:
            raise HTTPException(409, "书籍已变化，请重新载入 / Reload this book.")
        return {"revision": version, "chapters": chapters}


def _ask_local_alignment(prompt: str) -> str:
    import httpx

    model = local_model_state()
    base = model["api_base"]
    if not base or not re.fullmatch(r"http://127\.0\.0\.1:[0-9]+/v1/?", base):
        raise HTTPException(503, "请先在模型中心启动本地模型 / Start a local model in Model Center.")
    try:
        with httpx.Client(trust_env=False, follow_redirects=False, timeout=httpx.Timeout(90, connect=3)) as client:
            result = client.post(base.rstrip("/") + "/chat/completions", json={
                "model": model["model_name"],
                "messages": [{"role": "user", "content": prompt}],
                "max_tokens": 450,
                "temperature": 0,
                "chat_template_kwargs": {"enable_thinking": False},
            })
            result.raise_for_status()
            return str(result.json()["choices"][0]["message"]["content"] or "")
    except (httpx.HTTPError, KeyError, TypeError, IndexError, ValueError) as exc:
        raise HTTPException(503, "本地模型未返回可用配对，请重试或手动配对 / Try again or align manually.") from exc


@app.post("/api/books/merge/preview")
def preview_book_merge(p: MergePreviewPayload) -> dict:
    with _merge_errors():
        original, translation = _merge_inputs(p)
        sc, tc, data = epub_merge.preview(original, translation, p.source_chapter, p.translation_chapter,
                                          p.source_offset, p.translation_offset)
        data["method"] = "anchors"
        if p.use_local_model and data["source"] and data["translation"]:
            raw = _ask_local_alignment(epub_merge.model_prompt(data["source"], data["translation"]))
            data["pairs"], data["rejected"] = epub_merge.model_pairs(raw, sc, tc, data["source"], data["translation"])
            data["method"] = "local_model"
        for row in data["source"] + data["translation"]:
            row.pop("anchor", None)
            if len(row["text"]) > 2400:
                row["text"] = row["text"][:2400] + "…"
        _merge_inputs(p)
        return data


@app.post("/api/books/merge/export")
def export_book_merge(p: MergeExportPayload) -> dict:
    with _publishing(p.source, p.translation), _merge_errors():
        original, translation = _merge_inputs(p)
        chapters = [(c.source_chapter, c.translation_chapter,
                     [epub_merge.Pair(**pair.model_dump()) for pair in c.pairs]) for c in p.chapters]
        return epub_merge.export_merged(original, translation, p.source_revision, p.translation_revision, chapters)


class ReferencePlanPayload(MergeBooksPayload):
    source_chapter: str
    translation_chapter: str


class ReferenceDecisionPayload(BaseModel):
    source_from: int = Field(ge=1)
    source_to: int = Field(ge=1)
    translation_from: int | None = Field(default=None, ge=1)
    translation_to: int | None = Field(default=None, ge=1)
    action: Literal["reuse", "reference", "translate"]


class ReferenceChapterPayload(BaseModel):
    source_chapter: str
    translation_chapter: str
    rows: list[ReferenceDecisionPayload] = Field(min_length=1, max_length=600)


class ReferenceJobPayload(MergeBooksPayload):
    target_language: str
    chapters: list[ReferenceChapterPayload] = Field(min_length=1, max_length=50)


_REFERENCE_JOBS: dict[str, dict] = {}
_REFERENCE_JOB_LOCK = Lock()


def _reference_model_dir() -> Path:
    from webui.local_llm.store import cache_dir
    return cache_dir(PROJECT_ROOT) / "merge-alignment"


@app.post("/api/books/merge/reference/chapters")
def reference_chapters(p: MergeBooksPayload) -> dict:
    with _merge_errors():
        original, translation = _merge_inputs(p)
        started = time.perf_counter()
        matches = reference_align.chapter_matches(_reference_model_dir(),
                                                   epub_merge.describe(original, False),
                                                   epub_merge.describe(translation, True))
        _merge_inputs(p)
        return {"matches": matches, "seconds": round(time.perf_counter() - started, 3)}


@app.post("/api/books/merge/reference/plan")
def reference_plan(p: ReferencePlanPayload) -> dict:
    with _merge_errors():
        original, translation = _merge_inputs(p)
        plan = reference_align.analyze(_reference_model_dir(), original, translation,
                                       p.source_chapter, p.translation_chapter)
        _merge_inputs(p)
        return plan


def _run_reference_job(job_id: str, original: Path, translation: Path, payload: ReferenceJobPayload) -> None:
    def update(stage: str, done: int, total: int) -> None:
        with _REFERENCE_JOB_LOCK:
            _REFERENCE_JOBS[job_id].update(stage=stage, done=done, total=total)

    try:
        raw_label = LANGUAGES[payload.target_language]
        label = "简体中文" if payload.target_language == "zh-hans" else str(raw_label)
        plans = [reference_merge.ChapterDecisions(c.source_chapter, c.translation_chapter,
                 [reference_merge.Decision(**row.model_dump()) for row in c.rows]) for c in payload.chapters]
        result = reference_merge.assisted_export(original, translation, payload.source_revision,
                    payload.translation_revision, plans, payload.target_language, label, local_model_state(), update)
        with _REFERENCE_JOB_LOCK:
            _REFERENCE_JOBS[job_id].update(stage="completed", output=result)
    except (epub_merge.MergeError, FileNotFoundError) as exc:
        with _REFERENCE_JOB_LOCK:
            _REFERENCE_JOBS[job_id].update(stage="failed", error=str(exc))
    except Exception:
        LOG.exception("Reference EPUB export failed")
        with _REFERENCE_JOB_LOCK:
            _REFERENCE_JOBS[job_id].update(stage="failed", error="译本辅助导出失败，请查看服务器日志。")


@app.post("/api/books/merge/reference/jobs", status_code=202)
def start_reference_job(payload: ReferenceJobPayload, background: BackgroundTasks) -> dict:
    from uuid import uuid4

    if payload.target_language not in LANGUAGES:
        raise HTTPException(422, "请选择目标语言。")
    with _merge_errors():
        original, translation = _merge_inputs(payload)
    with _REFERENCE_JOB_LOCK:
        if any(job["stage"] not in {"completed", "failed"} for job in _REFERENCE_JOBS.values()):
            raise HTTPException(409, "已有译本辅助任务在运行，请等它完成。")
        if len(_REFERENCE_JOBS) >= 10:
            del _REFERENCE_JOBS[next(iter(_REFERENCE_JOBS))]
        job = {"id": uuid4().hex, "stage": "queued", "done": 0, "total": 0,
               "inputs": [original.name, translation.name]}
        _REFERENCE_JOBS[job["id"]] = job
    background.add_task(_run_reference_job, job["id"], original, translation, payload)
    return dict(job)


@app.get("/api/books/merge/reference/jobs/{job_id}")
def reference_job_status(job_id: str) -> dict:
    with _REFERENCE_JOB_LOCK:
        job = _REFERENCE_JOBS.get(job_id)
        if not job:
            raise HTTPException(404, "该任务已不存在，请重新开始。")
        return dict(job)


class AutoMergePayload(MergeBooksPayload):
    embedding: Literal["e5", "labse"] = "e5"
    mode: Literal["fast", "quality"] = "quality"
    granularity: Literal["paragraph", "block"] = "paragraph"
    chapter_limit: int = Field(default=0, ge=0, le=20)
    cloud_profile: Optional[str] = None


class AutoMergeStartPayload(AutoMergePayload):
    job_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")


class AutoMergeResumePayload(BaseModel):
    job_id: str


_AUTO_MERGE_LOCK = Lock()
_AUTO_MERGE_RUNNING: set[str] = set()


def _auto_merge_file(job_id: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{32}", job_id):
        raise HTTPException(404, "合并任务不存在 / Merge task not found.")
    return BOOKS_DIR / ".mollibrary-auto-merge" / f"{job_id}.json"


def _auto_merge_state(file: Path) -> dict:
    if not file.is_file():
        raise HTTPException(404, "合并任务不存在 / Merge task not found.")
    with file.open(encoding="utf-8") as handle:
        return json.load(handle)


def _save_auto_merge(file: Path, state: dict) -> None:
    from book_maker.checkpoint import atomic_write_text
    file.parent.mkdir(exist_ok=True)
    atomic_write_text(file, json.dumps(state, ensure_ascii=False))


def _auto_merge_public(state: dict) -> dict:
    keys = ("job_id", "status", "stage", "done", "total", "error", "result")
    status = {key: state[key] for key in keys if key in state}
    if status["status"] == "running" and status["job_id"] not in _AUTO_MERGE_RUNNING:
        status.update(status="paused")
    return status


def _auto_embedding_dir(model: str) -> Path:
    root = _reference_model_dir()
    return root / "labse" if model == "labse" else root


def _auto_embedding_available(model: str) -> bool:
    from importlib.util import find_spec
    modules = ["numpy", "onnxruntime", "tokenizers"]
    files = ["model_quantized.onnx", "tokenizer.json"]
    if model == "labse":
        files.append("model.safetensors")
        modules.append("safetensors")
    return all(find_spec(name) for name in modules) and all(
        (_auto_embedding_dir(model) / name).is_file() for name in files)


def _auto_merge_ollama() -> dict | None:
    name = os.environ.get("BBM_MERGE_REVIEW_MODEL", "").strip()
    if name:
        return {"api_style": "ollama", "api_base": "http://127.0.0.1:11434", "model_name": name}
    return None


def _auto_merge_model(payload: AutoMergePayload):
    if payload.cloud_profile:
        profile = _find_profile(_load_cloud_profiles(), _validated_profile_id(payload.cloud_profile))
        base = profile["api_base"]
        if not base or not profile["api_key"] or not profile["model_name"]:
            raise HTTPException(422, "此云端配置缺少地址、密钥或模型 / Cloud profile is incomplete.")
        return {**profile, "api_style": derive_api_style(base, profile["api_style"]), "cloud": True}
    model = local_model_state(probe=True)
    if model["healthy"] and re.fullmatch(r"http://127\.0\.0\.1:[0-9]+/v1/?", model["api_base"]):
        return {**model, "api_style": "openai"}
    return _auto_merge_ollama()


@app.get("/api/book-merge/auto/capabilities")
def auto_merge_capabilities() -> dict:
    model = local_model_state(probe=True)
    ollama = _auto_merge_ollama()
    return {"embeddings": {key: _auto_embedding_available(key) for key in ("e5", "labse")},
            "local_model": model["model_name"] if model["healthy"] else ollama["model_name"] if ollama else None}


def _run_auto_merge(file: Path, state: dict, original: Path, translation: Path, model: dict | None) -> None:
    from functools import partial
    from book_maker import auto_merge
    from book_maker.auto_merge_models import MergeModel

    def update(stage: str, done: int, total: int) -> None:
        state.update(stage=stage, done=done, total=total)
        _save_auto_merge(file, state)

    try:
        request = state["request"]
        embedding = request["embedding"]
        verifier = model
        if not request.get("cloud_profile"):
            verifier = _auto_merge_ollama() or model
        engine = MergeModel(model) if model else None
        review = MergeModel(verifier) if verifier and request["mode"] == "quality" else None
        encode = partial(reference_align.vectors, _auto_embedding_dir(embedding), model_name=embedding)
        result = auto_merge.merge_books(original, translation, request, encode, state["checkpoint"], update,
                                        reviewer=review, translator=engine.translate if engine else None,
                                        run_id=state["job_id"])
        result["report"]["review_requests"] = review.calls if review else 0
        result["report"]["translation_requests"] = engine.calls if engine else 0
        result["report"]["model_source"] = "cloud" if request.get("cloud_profile") else "local"
        result["report"]["review_model"] = verifier["model_name"] if review else None
        result["report"]["translation_model"] = model["model_name"] if engine else None
        state.update(status="completed", stage="completed", result=result)
    except (epub_merge.MergeError, FileNotFoundError) as exc:
        state.update(status="failed", stage="failed", error=str(exc))
    except Exception:
        LOG.exception("Automatic bilingual EPUB export failed")
        state.update(status="failed", stage="failed", error="自动合并失败，请查看服务器日志 / See server log.")
    finally:
        with _AUTO_MERGE_LOCK:
            try:
                _save_auto_merge(file, state)
            finally:
                _AUTO_MERGE_RUNNING.discard(state["job_id"])


def _queue_auto_merge(file, state, payload, background, *, resume=False):
    with _AUTO_MERGE_LOCK:
        if file.is_file():
            existing = _auto_merge_state(file)
            if not resume:
                if existing["request"] != state["request"]:
                    raise HTTPException(409, "任务编号已用于其他合并设置 / This job ID is already in use.")
                return _auto_merge_public(existing)
            state = existing
            if state["status"] == "completed":
                return _auto_merge_public(state)
        if _AUTO_MERGE_RUNNING:
            raise HTTPException(409, "已有自动合并任务在运行 / An automatic merge is running.")
        with _merge_errors():
            original, translation = _merge_inputs(payload)
        if not _auto_embedding_available(payload.embedding):
            raise HTTPException(422, "请先安装所选向量模型 / Install the selected embedding model first.")
        model = _auto_merge_model(payload)
        state.update(status="running", stage="queued")
        state.pop("error", None)
        _AUTO_MERGE_RUNNING.add(state["job_id"])
        try:
            _save_auto_merge(file, state)
        except Exception:
            _AUTO_MERGE_RUNNING.discard(state["job_id"])
            raise
        public = _auto_merge_public(state)
    background.add_task(_run_auto_merge, file, state, original, translation, model)
    return public


@app.post("/api/book-merge/auto/start", status_code=202)
def start_auto_merge(payload: AutoMergeStartPayload, background: BackgroundTasks) -> dict:
    from uuid import uuid4
    job_id = payload.job_id or uuid4().hex
    return _queue_auto_merge(_auto_merge_file(job_id), {
        "job_id": job_id, "done": 0, "total": 0,
        "request": payload.model_dump(exclude={"job_id"}), "checkpoint": {},
    }, payload, background)


@app.get("/api/book-merge/auto/status")
def auto_merge_status(job_id: str) -> dict:
    return _auto_merge_public(_auto_merge_state(_auto_merge_file(job_id)))


@app.get("/api/book-merge/auto/report")
def auto_merge_report(job_id: str) -> JSONResponse:
    state = _auto_merge_state(_auto_merge_file(job_id))
    if state["status"] != "completed":
        raise HTTPException(409, "质量报告尚未生成 / Quality report is still pending.")
    return JSONResponse({
        "report": state["result"]["report"],
        "ranges": [block for chapter in state["checkpoint"]["completed"] for block in chapter["audit"]],
    }, headers={"Content-Disposition": f'attachment; filename="merge-report-{job_id}.json"'})


@app.post("/api/book-merge/auto/resume", status_code=202)
def resume_auto_merge(payload: AutoMergeResumePayload, background: BackgroundTasks) -> dict:
    file = _auto_merge_file(payload.job_id)
    state = _auto_merge_state(file)
    if state["status"] == "completed":
        return _auto_merge_public(state)
    return _queue_auto_merge(file, state, AutoMergePayload(**state["request"]), background, resume=True)


# ---------------- 版本快照 ----------------

@app.get("/api/books/progress")
def book_progress(name: str) -> dict:
    return _progress(_source_book(name))


@app.get("/api/versions")
async def versions(book: str = "") -> dict:
    rows = [r for r in load_versions_index() if not r.get("trash_id")]
    if book:
        rows = [r for r in rows if r.get("book") == book]
    return {"versions": rows}


def _version_path(entry: dict) -> Path:
    root = _versions_root().resolve()
    name = str(entry.get("file_name") or "")
    key = str(entry.get("book_key") or "")
    path = root / key / name
    if (not key or Path(name).name != name or Path(key).name != key
            or not path.resolve().is_relative_to(root) or path.is_symlink() or not path.is_file()):
        raise HTTPException(404, "版本文件已不存在")
    return path


def _version_entry(version_id: str) -> dict:
    if not version_id or Path(version_id).name != version_id or "\\" in version_id:
        raise HTTPException(400, "非法的 version_id")
    entry = next((r for r in load_versions_index()
                  if r.get("version_id") == version_id and not r.get("trash_id")), None)
    if entry is None:
        raise HTTPException(404, "版本不存在")
    return entry


@app.get("/api/versions/{version_id}/download")
async def version_download(version_id: str) -> FileResponse:
    path = _version_path(_version_entry(version_id))
    return FileResponse(path, filename=path.name)


class SnapshotRequest(BaseModel):
    book: str
    progress: bool = False
    label: str = Field(default="", max_length=80)


@app.post("/api/versions")
async def create_version(payload: SnapshotRequest) -> dict:
    book = _source_book(payload.book)
    _require_idle(book)
    if payload.progress:
        return snapshot_progress(book, _progress(book), payload.label)
    entry = snapshot_version(book, None, "manual", payload.label)
    if not entry:
        raise HTTPException(404, "还没有正式译本 / No full translation")
    return entry


@app.post("/api/versions/{version_id}/restore")
async def restore_version(version_id: str, payload: SnapshotRequest) -> dict:
    book = _source_book(payload.book)
    _require_idle(book)
    entry = _version_entry(version_id)
    if entry.get("book") != book.name or entry.get("format") != book.suffix.lower()[1:]:
        raise HTTPException(409, "不能跨书恢复版本 / Version belongs to another book")
    src = _version_path(entry)
    out = find_canonical_output(book)
    if out is None:
        raw_entry_name = str(entry.get("file_name") or "")
        saved_name = raw_entry_name.split("__", 1)[1] if "__" in raw_entry_name else ""
        saved_cls = classify_bilingual_output(saved_name) if saved_name else None
        if (saved_cls is not None
                and saved_cls["src_stem"] == book.stem
                and saved_cls["edition"] == "canonical"
                and not saved_cls["layout"]
                and not saved_cls.get("study")):
            out = book.with_name(saved_name)
        else:
            out = _canonical_output_path(book)
    if out.is_symlink() or src.stat().st_size != entry.get("size") or not src.stat().st_size:
        raise HTTPException(409, "版本文件异常 / Invalid snapshot")
    if entry.get("status") == "progress":
        state = _progress(book)

        def save_current():
            if not state["completed"] and (state["count"] or state["corrupted"] or state["has_temp"]):
                return snapshot_progress(book, state)
            return None

        try:
            backup = resume_state.restore(src, entry, book, _temp_output(book), save_current)
        except OSError as exc:
            raise HTTPException(409, "无法恢复进度，请检查磁盘空间 / Cannot restore progress") from exc
        return {"ok": True, "backup": backup}
    # Stage first: saving the rollback copy may retire the oldest snapshot.
    with tempfile.TemporaryDirectory(dir=out.parent, prefix=".restore-") as work:
        staged = Path(work) / out.name
        shutil.copyfile(src, staged)
        backup = snapshot_version(book, None, "before_restore")
        staged.replace(out)
    return {"ok": True, "backup": backup}


# ---------------- 成品位置（复制目录 / 本机打开） ----------------

class DirectoryRevealPayload(BaseModel):
    directory: str  # books | runs | documents


def _known_directory_paths() -> dict[str, Path]:
    """Only expose fixed server-managed directories; never accept a client path."""
    paths = {"books": BOOKS_DIR, "runs": RUNS_DIR}
    if doc_router is not None:
        try:
            from document_processing.config import DocConfig
            paths["documents"] = Path(DocConfig().resolved_doc_root())
        except Exception:  # noqa: BLE001 - optional subsystem may not initialize
            pass
    return {key: path.expanduser().resolve() for key, path in paths.items()}


@app.post("/api/directories/reveal")
async def reveal_directory(p: DirectoryRevealPayload, request: Request) -> dict:
    """Open one allowlisted local folder. Remote clients and arbitrary paths are refused."""
    path = _known_directory_paths().get(str(p.directory or ""))
    if path is None:
        raise HTTPException(400, "未知目录；只支持书库、运行数据和文档库")
    if not path.is_dir():
        raise HTTPException(404, "目录尚不存在")
    state = local_open_for_request(request)
    if not state["enabled"]:
        raise HTTPException(403, state["reason"] or "本机打开已禁用")
    _open_folder(path)
    return {"ok": True, "directory": p.directory, "path": str(path)}

class RevealPayload(BaseModel):
    kind: str = "translation"  # translation | doc
    name: Optional[str] = None       # kind=translation：成品文件名
    doc_id: Optional[str] = None     # kind=doc
    fmt: Optional[str] = None        # kind=doc：epub / azw3 / mobi / txt


@app.get("/api/outputs/location")
async def outputs_location(kind: str = "translation", name: Optional[str] = None,
                           doc_id: Optional[str] = None, fmt: Optional[str] = None,
                           request: Request = None) -> dict:
    """按已知成品 ID（翻译：成品文件名；文档：doc_id + format）解析可信输出路径。
    只返回目录供前端复制；是否允许“本机打开”由 local_open 策略给出。"""
    resolved_kind, path = _resolve_output(kind, name, doc_id, fmt)
    state = local_open_for_request(request)
    return {
        "ok": True, "kind": resolved_kind,
        "name": path.name, "path": str(path), "dir": str(path.parent),
        "local_open": state["enabled"], "local_open_reason": state["reason"],
    }


@app.post("/api/outputs/reveal")
async def outputs_reveal(p: RevealPayload, request: Request) -> dict:
    """在服务器本机打开成品所在文件夹（远程 / 容器部署禁用）。"""
    _, path = _resolve_output(p.kind, p.name, p.doc_id, p.fmt)
    state = local_open_for_request(request)
    if not state["enabled"]:
        raise HTTPException(403, state["reason"] or "本机打开已禁用")
    _open_folder(path)
    return {"ok": True, "dir": str(path.parent), "path": str(path)}


@app.post("/api/outputs/open")
async def outputs_open(p: RevealPayload, request: Request) -> dict:
    """在服务器本机用默认应用打开成品文件（远程 / 容器部署禁用）。"""
    _, path = _resolve_output(p.kind, p.name, p.doc_id, p.fmt)
    state = local_open_for_request(request)
    if not state["enabled"]:
        raise HTTPException(403, state["reason"] or "本机打开已禁用")
    _open_file(path)
    return {"ok": True, "dir": str(path.parent), "path": str(path)}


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
    for p in book_workspace.iter_source_books(BOOKS_DIR, SUPPORTED_EXT):
        bin_e = _cache_file_entry(bin_path_for(p))
        terms_e = _cache_file_entry(terms_path_for(p))
        temp_entry = _cache_file_entry(_temp_output(p))
        temp = [temp_entry] if temp_entry else []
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
        targets = [safe_book_path(row["name"]) for row in _cache_inventory()["books"]]
    elif name:
        targets = [safe_book_path(name)]
    else:
        raise HTTPException(400, "请指定书名 name 或全部清除 all=1")
    if any(_task_targets(p) for p in targets):
        raise HTTPException(409, "该书正在翻译中，请先停止任务再清理缓存")
    for p in targets:
        for f in (bin_path_for(p), resume_state.settings_path(p), terms_path_for(p), _temp_output(p)):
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
    # ★ 注册位置至关重要：必须在下面全部前端静态路由（新前端 / 根入口 / 旧前端
    #   register_frontend_legacy——/assets 与 /legacy/assets mount 在其内部——以及
    #   SPA catch-all ``@app.get("/{full_path:path}``)）之前，否则 /api/doc/* 会被
    #   catch-all 吞掉、返回 index.html 而不是 JSON。
    app.include_router(doc_router)

# Read-only host metrics and bounded local-model log tail for the system console.
app.include_router(system_monitor_router)


@app.on_event("startup")
async def _doc_startup() -> None:
    """清扫上次服务重启留下的孤儿文档任务（只改状态，绝不 reattach 原进程）。"""
    if DOCTASK is None:
        return
    try:
        info = await asyncio.get_running_loop().run_in_executor(None, DOCTASK.recover)
        if info.get("scanned"):
            print(f"[webui] 文档任务启动清扫：{info}")
            LOG.info("doc startup recover %s", info)
    except Exception as exc:  # noqa: BLE001 - 清扫失败不能挡住服务启动
        print(f"[webui] 文档任务启动清扫失败：{exc}")
        LOG.error("doc startup recover failed: %s", exc)


# ---------------- 前端静态托管 ----------------

# 新前端入口必须在旧 SPA catch-all 之前注册；其 /assets 与文档路由保持独立。
register_frontend_next(app, NEXT_DIST_DIR)

# 根入口默认进入新前端；旧界面固定在 /legacy/（其资源挂在 /assets 与 /legacy/assets）。
register_default_entry(app, NEXT_DIST_DIR, DIST_DIR)

if DIST_DIR.exists():
    # 旧前端页面/资源路由同样必须先于旧 SPA catch-all 注册。
    register_frontend_legacy(app, DIST_DIR)

    @app.get("/{full_path:path}")
    async def spa(full_path: str) -> Any:
        target = (DIST_DIR / full_path).resolve()
        if full_path and str(target).startswith(str(DIST_DIR)) and target.is_file():
            return FileResponse(target)
        return FileResponse(DIST_DIR / "index.html")


if __name__ == "__main__":
    import uvicorn

    print(f"""
╔══════════════════════════════════════════════════════╗
║   译书坊 · Bilingual Book Maker WebUI                ║
║   http://{HOST}:{PORT}                              ║
║   书库目录: {str(BOOKS_DIR)[:40]:<40} ║
║   服务日志: {str(LOG_FILE)[:40]:<40} ║
╚══════════════════════════════════════════════════════╝""")
    _bind_level, _bind_msg = describe_bind_security(HOST, PORT)
    if _bind_level == "warning" and _bind_msg:
        print(f"[SECURITY WARNING] {_bind_msg}")
        LOG.warning("webui bind_security %s", _bind_msg)
    elif _bind_level == "info" and _bind_msg:
        print(f"[network] {_bind_msg}")
        LOG.info("webui bind_security %s", _bind_msg)
    for _net_warn in validate_network_config():
        print(f"[network] {_net_warn}")
        LOG.warning("webui network_config %s", _net_warn)
    LOG.info("webui launching http://%s:%s log=%s", HOST, PORT, LOG_FILE)
    class WebUIServer(uvicorn.Server):
        shutdown_complete = False

        async def shutdown(self, sockets=None):
            # lifespan 关停回调晚于 HTTP 请求排空，必须先唤醒长驻 SSE。
            TASK.close_streams()
            await super().shutdown(sockets=sockets)
            self.shutdown_complete = not self.force_exit

    config = uvicorn.Config(app, host=HOST, port=PORT, log_level="warning",
                timeout_graceful_shutdown=5, log_config={
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {
            "default": {"()": "uvicorn.logging.DefaultFormatter",
                        "fmt": "%(asctime)s %(levelprefix)s %(message)s",
                        "datefmt": "%Y-%m-%d %H:%M:%S"},
        },
        "handlers": {
            "console": {"class": "logging.StreamHandler",
                        "formatter": "default", "level": "WARNING"},
            "file": {"class": "logging.handlers.RotatingFileHandler",
                     "formatter": "default", "level": "INFO",
                     "filename": str(LOG_FILE), "maxBytes": 1_000_000,
                     "backupCount": 5, "encoding": "utf-8"},
        },
        "loggers": {
            "uvicorn": {"handlers": ["console", "file"], "level": "WARNING",
                        "propagate": False},
            "uvicorn.error": {"level": "INFO"},
        },
    })
    server = WebUIServer(config)
    try:
        server.run(sockets=listener_sockets())
    except KeyboardInterrupt:
        # Uvicorn 可能在清理完毕后重新发出 SIGINT。仍须报告未完成的中断。
        if not server.shutdown_complete:
            raise
