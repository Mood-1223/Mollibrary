"""``/api/doc/*`` —— 文档处理子系统的 REST 路由（DESIGN.md §6）。

设计纪律
--------
* **路由全路径写死** ``/api/doc/...``，不依赖 ``include_router(prefix=...)``，
  于是 ``webui/server.py`` 的集成点只需要一行 ``app.include_router(doc_router)``。
* **不碰翻译侧**：不 import ``webui/server.py``、不共用 ``TASK`` / ``BOOKS_DIR`` /
  ``safe_book_path``；上传产物**永不**落 ``BOOKS_DIR``（独立 ``doc_library/sources/``）。
* **DB 连接**：每个请求 ``storage.open_db`` 新开、用完 ``contextlib.closing`` 关闭；
  SQLite 连接绝不跨事件循环共享。稍重的查询走 ``run_in_executor``。
* **/start /resume /build 只负责「写临时 config + 起子进程」**（CCR-F1）：
  路由层绝不调用 ``calibre_adapter.convert_document``，也绝不 ``storage.record_output``
  —— 入库是 ``pipeline._st_convert`` 的职责。
* 所有错误都是 ``HTTPException`` + **中文** detail（前端的 ``req()`` 直接显示 detail）。
* 产物对前端统一暴露 ``{format, path, size}``（CCR-D4，由 ``job_manager.normalize_outputs`` 归一）。
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import os
import re
import shutil
import socket
import sys
import uuid
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

try:
    from . import analyzer, correction, models, page_parsers, review_store, storage
    from .config import DocConfig, ProofreadConfig
    from .job_manager import DOCTASK, normalize_outputs
except ImportError:  # 直接以脚本方式运行（python document_processing/api.py）
    import analyzer  # type: ignore[no-redef]
    import config as dp_config  # type: ignore[no-redef]
    import correction  # type: ignore[no-redef]
    import models  # type: ignore[no-redef]
    import page_parsers  # type: ignore[no-redef]
    import review_store  # type: ignore[no-redef]
    import storage  # type: ignore[no-redef]
    from config import DocConfig, ProofreadConfig  # type: ignore[no-redef]
    from job_manager import DOCTASK, normalize_outputs  # type: ignore[no-redef]
else:
    from . import config as dp_config

PROJECT_ROOT = Path(__file__).resolve().parent.parent

router = APIRouter(tags=["document_processing"])

#: 常用候选（rapidocr 用引擎自己的语言名，tesseract 用 -l 的语言包名）
RAPIDOCR_LANGS = ["chinese+english", "chinese", "english", "japan", "korean"]
TESSERACT_LANGS = ["chi_sim+eng", "chi_sim", "chi_tra", "eng", "jpn", "kor"]
OLLAMA_API_BASE = "http://127.0.0.1:11434/v1"
OLLAMA_PROBE_HOST, OLLAMA_PROBE_PORT, OLLAMA_PROBE_TIMEOUT = "127.0.0.1", 11434, 1.0

_DOC_UUID_RE = re.compile(r"^[0-9a-fA-F]{32}$")
_DOC_SAFE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_FILENAME_SAFE_RE = re.compile(r"[^\w一-鿿.\- ]+", re.UNICODE)
_CHUNK = 1024 * 1024

#: DocStartPayload → DocConfig 的字段清单（其余键忽略，与 DocConfig.from_dict 同律）
_VLM_OPTIONS = ("vlm_enabled", "vlm_target", "vlm_output", "vlm_pages",
                "vlm_split", "vlm_mixed", "vlm_style", "vlm_glossary", "vlm_embed_figures")
_START_FIELDS = (*_VLM_OPTIONS,
    "formats", "title", "author", "language", "ocr", "ocr_lang", "tesseract_lang",
    "ocr_dpi", "chapters", "chapter_split_chars", "mode", "resume", "stage",
    "stitch_paragraphs", "remove_headers", "join_lines", "sample_chars",
    "min_header_footer_ratio", "proxy", "ebook_convert_cmd", "doc_root",
    # ★ 解析器路由（additive；缺省即 DocConfig 默认值，旧客户端不传完全兼容）
    "processing_profile", "parser_backend", "visual_mode",
)


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def _loop() -> asyncio.AbstractEventLoop:
    return asyncio.get_running_loop()


def _base_cfg() -> DocConfig:
    """每请求新建：``doc_root`` 留空 → ``resolved_doc_root()`` 尊重 ``MOL_DOC_DIR``。"""
    return DocConfig()


def _doc_root() -> Path:
    return _base_cfg().resolved_doc_root().expanduser().resolve()


def _db_path() -> Path:
    return _base_cfg().db_path()


def _safe_doc_id(doc_id: Any) -> str:
    """文档身份：uuid4 hex（首选）或安全字符集（CLI 手工指定的 --doc-id）。"""
    s = str(doc_id or "").strip()
    if not s:
        raise HTTPException(400, "缺少 doc_id 参数")
    if _DOC_UUID_RE.match(s) or (_DOC_SAFE_RE.match(s) and ".." not in s):
        return s
    raise HTTPException(400, f"非法的 doc_id：{doc_id!r}（需为 32 位十六进制或安全文件名字符）")


def _resolve_id(doc_id: Optional[str]) -> str:
    """``?id=`` / ``?doc_id=`` 缺省时回落到当前活动任务（都没有就 400）。"""
    return _safe_doc_id(doc_id or DOCTASK.doc_id or "")


def _within(path: Path, root: Path) -> bool:
    """``path`` 是否落在 ``root`` 内（``is_relative_to``，py3.8 之前退回字符串前缀）。"""
    try:
        if hasattr(path, "is_relative_to"):
            return bool(path.is_relative_to(root))
    except TypeError:  # pragma: no cover - 版本差异
        pass
    ps, rs = str(path), str(root)
    return ps == rs or ps.startswith(rs.rstrip("/\\") + os.sep)


def _safe_doc_path(doc_id: str, raw: Any) -> Path:
    """比照 ``safe_book_path`` 的强度，但**只服务于文档库**（不复用、不改那个函数）。

    规则：``doc_id`` 必须是安全身份串；路径 ``resolve()`` 后必须落在 ``doc_root`` 前缀内，
    越权 → ``HTTPException(400)``。
    """
    _safe_doc_id(doc_id)
    s = str(raw or "").strip()
    if not s:
        raise HTTPException(400, "非法路径：空路径")
    p = Path(s).expanduser()
    if not p.is_absolute():
        p = _doc_root() / p
    try:
        resolved = p.resolve()
    except OSError as exc:  # pragma: no cover - 符号环等
        raise HTTPException(400, f"非法路径：{exc}")
    if not _within(resolved, _doc_root()):
        raise HTTPException(400, "非法路径：只允许访问文档库目录内的文件")
    return resolved


def _safe_filename(name: Any, doc_id: str) -> str:
    stem = Path(str(name or "")).name
    stem = _FILENAME_SAFE_RE.sub("_", stem).strip(" ._") or "source"
    if stem.lower().endswith(".pdf"):
        stem = stem[:-4]
    return f"{stem[:80] or doc_id[:8]}.pdf"


async def _db_call(fn, *args, **kwargs):
    """在线程池里「开连接 → 调 DAO → 关连接」（SQLite 连接不跨事件循环共享）。"""
    path = _db_path()

    def _run():
        with contextlib.closing(storage.open_db(path)) as conn:
            return fn(conn, *args, **kwargs)

    return await _loop().run_in_executor(None, _run)


def _cfg_from_row(row: dict) -> DocConfig:
    """从 ``documents`` 行还原路径（workdir/output_dir 是上传时定下的绝对路径）。"""
    cfg = DocConfig()
    cfg.doc_id = str(row.get("id") or "")
    cfg.pdf = str(row.get("source_pdf") or "")
    cfg.workdir = str(row.get("workdir") or "")
    cfg.output_dir = str(row.get("output_dir") or "")
    cfg.mode = str(row.get("mode") or "auto")
    return cfg


def _outputs_of(conn, doc_id: str) -> list[dict]:
    try:
        return normalize_outputs(storage.list_outputs(conn, doc_id))
    except Exception:  # noqa: BLE001 - 产物登记读不到就当作没有
        return []


def _document_payload(row: dict, outputs: Optional[list[dict]] = None) -> dict:
    """``documents`` 行 → 前端契约的文档对象（★ 没有 ``uploaded`` 态，新行是 ``pending``）。"""
    return {
        "doc_id": row.get("id"),
        "title": row.get("title"),
        "author": row.get("author"),
        "language": row.get("language"),
        "page_count": row.get("page_count"),
        "doc_kind": row.get("doc_kind"),
        "mode": row.get("mode"),
        "state": row.get("state"),
        "stage": row.get("stage"),
        "error": row.get("error"),
        "source_pdf": row.get("source_pdf"),
        "outputs": list(outputs if outputs is not None else []),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
    }


def _get_row(conn, doc_id: str) -> dict:
    row = storage.get_document(conn, doc_id)
    if row is None:
        raise HTTPException(404, f"文档不存在：{doc_id}（请先上传 PDF）")
    return row


def _report_dict(report: Any) -> Optional[dict]:
    if report is None:
        return None
    if dataclasses.is_dataclass(report):
        return dataclasses.asdict(report)  # {score, verdict, checks, warnings, errors}
    return dict(report or {})


# ---------------------------------------------------------------------------
# pydantic 载荷
# ---------------------------------------------------------------------------

class ProofreadPayload(BaseModel):
    model_config = {"protected_namespaces": ()}

    enabled: Optional[bool] = None
    backend: Optional[str] = None
    model_name: Optional[str] = None
    api_base: Optional[str] = None
    api_key: Optional[str] = None


class DocStartPayload(BaseModel):
    """``POST /api/doc/start``。**除 doc_id 外全部可选**，缺省即 ``DocConfig`` 的默认值。

    字段名与 ``DocConfig`` 逐一对齐（``DocConfig.from_dict`` 容忍未知键、忽略缺失键）。
    """

    model_config = {"protected_namespaces": ()}

    doc_id: str
    formats: Optional[list[str]] = None
    title: Optional[str] = None
    author: Optional[str] = None
    language: Optional[str] = None
    ocr: Optional[str] = None
    ocr_lang: Optional[str] = None
    tesseract_lang: Optional[str] = None
    ocr_dpi: Optional[int] = None
    chapters: Optional[str] = None
    chapter_split_chars: Optional[int] = None
    mode: Optional[str] = None
    resume: Optional[bool] = None
    stage: Optional[str] = None
    stitch_paragraphs: Optional[bool] = None
    remove_headers: Optional[bool] = None
    join_lines: Optional[bool] = None
    sample_chars: Optional[int] = None
    min_header_footer_ratio: Optional[float] = None
    # ★ 解析器路由（可选；auto/auto/ignore = 缺省，与旧行为兼容）
    processing_profile: Optional[str] = None   # auto | text | layout | scan
    parser_backend: Optional[str] = None       # auto | pymupdf4llm | docling | legacy
    visual_mode: Optional[str] = None          # ignore | images | structured
    vlm_enabled: Optional[bool] = None
    vlm_target: Optional[str] = None
    vlm_output: Optional[str] = None
    vlm_pages: Optional[str] = None
    vlm_split: Optional[bool] = None
    vlm_mixed: Optional[bool] = None
    vlm_style: Optional[str] = None
    vlm_glossary: Optional[str] = None
    vlm_embed_figures: Optional[bool] = None
    proofread: Optional[ProofreadPayload] = None
    proxy: Optional[str] = None
    ebook_convert_cmd: Optional[str] = None
    doc_root: Optional[str] = None


class AnalyzePayload(BaseModel):
    doc_id: str


class BuildPayload(BaseModel):
    doc_id: str
    formats: Optional[list[str]] = None


class CorrectionPayload(BaseModel):
    doc_id: str
    page_number: int
    block_id: str
    text: str
    note: Optional[str] = None


class CorrectionsPayload(BaseModel):
    doc_id: str
    rows: list[dict] = Field(default_factory=list)


class ProofreadRunPayload(BaseModel):
    model_config = {"protected_namespaces": ()}

    doc_id: str
    pages: Optional[list[int]] = None
    proofread: Optional[ProofreadPayload] = None


class RevertLlmPayload(BaseModel):
    doc_id: str
    page: Optional[int] = None


class PageStatusPayload(BaseModel):
    doc_id: str
    page_number: int
    status: str
    reason: Optional[str] = None


# ---------------------------------------------------------------------------
# GET /api/doc/info —— 只探测、不加载模型（整体 < 1s）
# ---------------------------------------------------------------------------

def _ollama_reachable() -> bool:
    """1s 超时的 **回环 TCP** 探测；探不通/异常都返回 False，绝不长时间阻塞。"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(OLLAMA_PROBE_TIMEOUT)
            sock.connect((OLLAMA_PROBE_HOST, OLLAMA_PROBE_PORT))
        return True
    except Exception:  # noqa: BLE001 - ConnectionRefused / timeout / 无 IPv4 都算不可达
        return False


@router.get("/api/doc/info")
async def doc_info() -> dict:
    from . import cli as dp_cli  # 惰性：capabilities 会拉起 pipeline 等重依赖

    cfg = _base_cfg()
    caps, reachable = await asyncio.gather(
        _loop().run_in_executor(None, dp_cli.capabilities, cfg),
        _loop().run_in_executor(None, _ollama_reachable),
    )
    pcfg = ProofreadConfig()
    default_model = pcfg.model_name or os.environ.get("MOL_PROOFREAD_MODEL")
    try:
        from . import proofread_llm as dp_proofread
        api_base = dp_proofread.OLLAMA_DEFAULT_API_BASE
    except Exception:  # noqa: BLE001 - 层没交付也不能挡住 /info
        api_base = OLLAMA_API_BASE
    # ★ 解析器路由能力（additive；find_spec 级探测，不 import 重包，/info 仍 <1s）
    parsers = await _loop().run_in_executor(None, page_parsers.availability, cfg)
    primary = (
        "pymupdf4llm"
        if parsers["pymupdf4llm"]["available"] and cfg.parser_backend in ("auto", "pymupdf4llm")
        else "legacy"
    )
    return {
        "ok": True,
        "version": caps.get("version"),
        "python": caps.get("python"),
        "platform": caps.get("platform"),
        "doc_root": str(cfg.resolved_doc_root()),
        "db_exists": bool(caps.get("db_exists")),
        "schema_version": caps.get("schema_version"),
        "pymupdf": bool(caps.get("pymupdf")),
        "pymupdf_version": caps.get("pymupdf_version"),
        "rapidocr": bool(caps.get("rapidocr")),
        "onnxruntime": bool(caps.get("onnxruntime")),
        "tesseract": bool(caps.get("tesseract")),
        "tesseract_discovered": caps.get("tesseract_discovered"),
        "calibre": bool(caps.get("calibre")),
        "calibre_version": caps.get("calibre_version"),
        "ebooklib": bool(caps.get("ebooklib")),
        "pillow": bool(caps.get("pillow")),
        "openai_sdk": bool(caps.get("openai_sdk")),
        "ollama_reachable": reachable,
        "stages": list(models.STAGES),
        "ocr_engines": list(models.OCR_ENGINES),
        "chapter_modes": list(models.CHAPTER_MODES),
        "formats": list(models.OUTPUT_FORMATS),
        "ocr_langs": list(RAPIDOCR_LANGS),
        "tesseract_langs": list(TESSERACT_LANGS),
        "max_upload_mb": int(cfg.max_upload_mb),
        # -- 解析器路由（新增，additive；上面既有键一律不动） -------------------
        # 前端契约（DocumentProcessing.vue metaItems）：profiles/visual_modes 是
        # 字符串数组即可；parsers 必须是**对象数组**（value/available/reason）。
        "profiles": list(models.PROCESSING_PROFILES),
        "processing_profiles": list(models.PROCESSING_PROFILES),
        "parser_backends": list(models.PARSER_BACKENDS),
        "visual_modes": list(models.VISUAL_MODES),
        "parser_defaults": {
            "processing_profile": DocConfig().processing_profile,
            "parser_backend": DocConfig().parser_backend,
            "visual_mode": DocConfig().visual_mode,
        },
        # ★ ocr 是 OCR 阶段的引擎能力，不是 parser_backend 选项 —— 绝不进
        #   parsers 列表（可选值只认 models.PARSER_BACKENDS，前端下拉同口径）。
        "parsers": [
            {"value": name, **info}
            for name, info in parsers.items()
            if name in models.PARSER_BACKENDS
        ],
        "effective_routing": {
            "processing_profile": cfg.processing_profile,
            "parser_backend": cfg.parser_backend,
            "visual_mode": cfg.visual_mode,
            "primary_text_parser": primary,
            "docling_fallback": bool(
                parsers["docling"]["available"]
                and (cfg.parser_backend == "docling"
                     or (cfg.parser_backend == "auto"
                         and (cfg.processing_profile in ("auto", "layout")
                              or cfg.visual_mode == "structured")))),
            "ocr_scope": ("all_no_text_pages" if cfg.processing_profile == "scan"
                          else "text_layer_only" if cfg.processing_profile == "text"
                          else "scanned_and_mixed"),
        },
        "proofread": {
            "backends": list(getattr(dp_config, "_PROOFREAD_BACKENDS", ("ollama", "api"))),
            "default_backend": pcfg.backend,
            "api_base": pcfg.api_base or api_base,
            "default_model": default_model,
        },
    }


def _vision_readiness() -> dict:
    if not analyzer.pymupdf_available():
        return {"ready": False, "reason": "pdf_missing"}
    from . import vlm_translator
    try:
        _, model_key = vlm_translator.connection()
    except RuntimeError:
        return {"ready": False, "reason": "model_unavailable"}
    return {"ready": True, "model_key": model_key}


@router.get("/api/doc/vision/readiness")
async def vision_readiness() -> dict:
    return await _loop().run_in_executor(None, _vision_readiness)


@router.get("/api/doc/page_count")
async def pdf_page_count(id: str) -> dict:
    doc_id = _safe_doc_id(id)
    row = await _db_call(_get_row, doc_id)

    def read_count() -> dict:
        if not analyzer.pymupdf_available():
            raise HTTPException(409, "请先安装 PyMuPDF。")
        import pymupdf
        source = _safe_doc_path(doc_id, str(row.get("source_pdf") or ""))
        try:
            with pymupdf.open(source) as pdf:
                if pdf.needs_pass:
                    raise ValueError("请先解锁 PDF。")
                return {"page_count": len(pdf)}
        except (ValueError, RuntimeError, OSError) as exc:
            raise HTTPException(400, f"无法读取 PDF 页数：{exc}") from exc

    return await _loop().run_in_executor(None, read_count)


# ---------------------------------------------------------------------------
# GET /api/doc/parse_info —— extract 阶段解析器路由报告（additive）
# ---------------------------------------------------------------------------

def _parse_info_sync(doc_id: str) -> dict:
    """从 ``run.jsonl`` 里找**最近一次**解析器路由报告（extract 阶段产出，
    以附加键 ``parse`` 挂在 result 事件上）。没有历史时 ``report=None``（200）。"""
    cfg = DocConfig()
    cfg.doc_id = doc_id
    path = cfg.run_log_path()
    if not path.is_file():
        return {"doc_id": doc_id, "report": None,
                "message": "该文档尚无解析记录（未运行过 extract 阶段）"}
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            raw = fh.read().splitlines()
    except OSError as exc:
        raise HTTPException(500, f"解析记录读取失败：{exc}")
    for line in reversed(raw):
        line = line.strip()
        if not line:
            continue
        try:
            d = json.loads(line)
        except (ValueError, TypeError):
            continue
        if not isinstance(d, dict):
            continue
        if isinstance(d.get("parse"), dict):      # result 事件的附加键
            return {"doc_id": doc_id, "report": d["parse"]}
        if d.get("event") == "parse":             # 预留：未来独立事件名
            return {"doc_id": doc_id, "report": d}
    return {"doc_id": doc_id, "report": None,
            "message": "运行记录中没有解析报告（旧版本运行或未到 extract 阶段）"}


@router.get("/api/doc/parse_info")
async def doc_parse_info(id: Optional[str] = None) -> dict:  # noqa: A002 - 契约用 id
    doc_id = _resolve_id(id)
    return await _loop().run_in_executor(None, _parse_info_sync, doc_id)


# ---------------------------------------------------------------------------
# POST /api/doc/upload —— R21 反查 sha 归并，绝不落 BOOKS_DIR
# ---------------------------------------------------------------------------

def _stream_to_disk(src: Any, dest: Path, limit_bytes: int) -> int:
    """阻塞写盘（在线程池里跑）；超限 / 空文件自己清理并抛 HTTPException。"""
    total = 0
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(dest, "wb") as out:
            while True:
                chunk = src.read(_CHUNK)
                if not chunk:
                    break
                total += len(chunk)
                if total > limit_bytes:
                    break
                out.write(chunk)
    except OSError as exc:
        with contextlib.suppress(OSError):
            dest.unlink()
        raise HTTPException(500, f"写入失败：{exc}")
    if total > limit_bytes:
        with contextlib.suppress(OSError):
            dest.unlink()
        raise HTTPException(413, f"文件过大：上限 {limit_bytes // (1024 * 1024)} MB")
    if total == 0:
        with contextlib.suppress(OSError):
            dest.unlink()
        raise HTTPException(400, "上传的文件是空文件")
    return total


def _register_upload(doc_id: str, dest: Path, sha: str, filename: str, mode: str) -> tuple[bool, dict]:
    """查重 → 命中则丢弃刚落盘的副本并返回已有行；未命中才建 ``documents`` 行。"""
    job_cfg = DocConfig()
    job_cfg.doc_id = doc_id           # ★ 必须带上 doc_id，否则 job_dir() 退化成 jobs/unassigned
    with contextlib.closing(storage.open_db(_db_path())) as conn:
        for row in storage.list_documents(conn, limit=1000):
            existing_sha = row.get("source_sha256")
            if not existing_sha:  # NULL 的老行不参与匹配
                continue
            if str(existing_sha) != sha or str(row.get("id")) == doc_id:
                continue
            # 同一 doc_root 内已有同一份 PDF：不新建，删掉刚落盘的副本（R21）
            with contextlib.suppress(OSError):
                shutil.rmtree(dest.parent, ignore_errors=True)
            return True, _document_payload(row, _outputs_of(conn, str(row["id"])))
        created = storage.create_document(
            conn, doc_id=doc_id, source_pdf=str(dest),
            workdir=str(job_cfg.job_dir() / "work"),
            output_dir=str(job_cfg.job_dir() / "out"),
            mode=mode, title=Path(filename).stem or None)
        storage.update_document(conn, doc_id, source_sha256=sha)
        job_cfg.ensure_dirs()          # DESIGN §3.2 的运行时目录（幂等）
        return False, _document_payload(created, [])


@router.post("/api/doc/upload")
async def upload_document(file: UploadFile = File(...),
                          mode: Optional[str] = None) -> dict:
    name = Path(file.filename or "").name
    if Path(name).suffix.lower() != ".pdf":
        raise HTTPException(400, "只接受 .pdf 文件（EPUB/TXT/SRT 请走翻译侧的书库上传）")
    if mode not in (None, "auto", "review"):
        raise HTTPException(400, f"未知 mode：{mode}（可选：auto / review）")

    cfg = _base_cfg()
    limit_bytes = int(cfg.max_upload_mb) * 1024 * 1024
    doc_id = uuid.uuid4().hex
    dest = _doc_root() / "sources" / doc_id / _safe_filename(name, doc_id)

    size = await _loop().run_in_executor(None, _stream_to_disk, file.file, dest, limit_bytes)
    try:
        sha = await _loop().run_in_executor(None, analyzer.pdf_sha256, dest)
        duplicate, document = await _loop().run_in_executor(
            None, _register_upload, doc_id, dest, sha, name, mode or "auto")
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        with contextlib.suppress(OSError):
            shutil.rmtree(dest.parent, ignore_errors=True)
        raise HTTPException(500, f"登记文档失败：{exc}")
    return {
        "duplicate": bool(duplicate),
        "doc_id": document["doc_id"],
        "filename": name,
        "size": size,
        "sha256": sha,
        "document": document,
    }


# ---------------------------------------------------------------------------
# GET /api/doc/documents
# ---------------------------------------------------------------------------

def _documents_sync(limit: int) -> list[dict]:
    with contextlib.closing(storage.open_db(_db_path())) as conn:
        out = []
        for row in storage.list_documents(conn, limit=int(limit)):
            doc_id = str(row.get("id"))
            payload = _document_payload(row, _outputs_of(conn, doc_id))
            try:
                payload["job_count"] = len(storage.list_jobs(conn, doc_id))
            except Exception:  # noqa: BLE001
                payload["job_count"] = 0
            out.append(payload)
        return out


@router.get("/api/doc/documents")
async def list_documents(limit: int = 200) -> dict:
    rows = await _loop().run_in_executor(None, _documents_sync, max(1, int(limit)))
    return {"documents": rows}


# ---------------------------------------------------------------------------
# DELETE /api/doc/document
# ---------------------------------------------------------------------------

def _delete_document_sync(doc_id: str, purge: bool) -> dict:
    removed = 0
    job_cfg = DocConfig()
    job_cfg.doc_id = doc_id
    with contextlib.closing(storage.open_db(_db_path())) as conn:
        _get_row(conn, doc_id)
        for out in storage.list_outputs(conn, doc_id):
            path = _safe_doc_path(doc_id, out.get("path"))
            try:
                if path.is_file():
                    path.unlink()
                    removed += 1
            except OSError:
                pass
        # jobs/<doc_id> 整棵工作目录（OCR 缓存 / 渲染图 / checkpoint / run.jsonl）
        job_dir = _safe_doc_path(doc_id, str(job_cfg.job_dir()))
        sources_dir = _safe_doc_path(doc_id, str(job_cfg.source_dir()))
        # 外键 ON DELETE CASCADE（connect() 里 PRAGMA foreign_keys=ON）会带走
        # page_states / ocr_blocks / corrections / chapters / outputs / qc_reports / jobs。
        # storage 层没有 delete_document（见交付说明的 CONTRACT_CHANGE_REQUEST），
        # 所以这里只删这一条主键记录，不碰任何其它表。
        conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
    for directory, keep in ((job_dir, False), (sources_dir, not purge)):
        if keep:
            continue
        try:
            if directory.is_dir():
                shutil.rmtree(directory)
        except OSError:
            pass
    return {"ok": True, "doc_id": doc_id, "purged": bool(purge), "deleted_outputs": removed}


@router.delete("/api/doc/document")
async def delete_document(id: str, purge: int = 0) -> dict:  # noqa: A002 - 契约用 id
    doc_id = _safe_doc_id(id)
    if DOCTASK.is_active(doc_id):
        raise HTTPException(409, "该文档正在处理中，请先停止任务再删除")
    out = await _loop().run_in_executor(None, _delete_document_sync, doc_id, bool(purge))
    DOCTASK.snapshots.pop(doc_id, None)
    return out


# ---------------------------------------------------------------------------
# POST /api/doc/analyze
# ---------------------------------------------------------------------------

def _analyze_sync(doc_id: str, sample_chars: int) -> dict:
    with contextlib.closing(storage.open_db(_db_path())) as conn:
        row = _get_row(conn, doc_id)
        pdf = str(row.get("source_pdf") or "")
        if not pdf or not Path(pdf).is_file():
            raise HTTPException(404, f"源 PDF 不存在：{pdf or '(未登记)'}")
        try:
            meta = analyzer.get_metadata(pdf)
        except analyzer.EncryptedPdfError as exc:
            raise HTTPException(400, f"PDF 已加密，本工具不做解密：{exc}")
        pages = analyzer.classify_pages(pdf, sample_chars)
        # ★ 与 pipeline._st_analyze 同一套落库动作；但**不写 checkpoint、不标 stage done**
        storage.set_page_states_bulk(conn, doc_id, pages)
        storage.set_bookmarks(conn, doc_id, meta.bookmarks)
        doc_kind = analyzer.classify_document(pages)
        fields: dict[str, Any] = {
            "page_count": int(meta.page_count),
            "doc_kind": doc_kind,
            "is_encrypted": bool(meta.is_encrypted),
            "source_sha256": analyzer.pdf_sha256(pdf),
        }
        if not row.get("title"):
            fields["title"] = meta.title or Path(pdf).stem
        if not row.get("author"):
            fields["author"] = meta.author
        if not row.get("language"):
            fields["language"] = meta.language
        storage.update_document(conn, doc_id, **fields)
        if meta.is_encrypted:
            raise HTTPException(400, "PDF 已加密，本工具不做解密（DESIGN §7.1）")

        by_kind: dict[str, int] = {}
        for p in pages:
            by_kind[p.page_kind] = by_kind.get(p.page_kind, 0) + 1
        updated = storage.get_document(conn, doc_id) or {}
        return {
            "doc_id": doc_id,
            "page_count": int(meta.page_count),
            "doc_kind": doc_kind,
            "is_encrypted": bool(meta.is_encrypted),
            "by_kind": by_kind,
            "bookmarks": len(meta.bookmarks or []),
            "language": updated.get("language") or meta.language,
            "title": updated.get("title") or meta.title,
            "document": _document_payload(updated, _outputs_of(conn, doc_id)),
            "pages": [dataclasses.asdict(p) for p in pages[:50]],
        }


@router.post("/api/doc/analyze")
async def analyze_document(p: AnalyzePayload) -> dict:
    doc_id = _safe_doc_id(p.doc_id)
    return await _loop().run_in_executor(None, _analyze_sync, doc_id,
                                         int(_base_cfg().sample_chars))


# ---------------------------------------------------------------------------
# /start /resume /build —— 只写临时 config + 起子进程（CCR-F1）
# ---------------------------------------------------------------------------

def _cfg_from_start_payload(p: DocStartPayload, row: dict) -> DocConfig:
    data = DocConfig().to_dict()
    incoming = p.model_dump(exclude_none=True)
    incoming.pop("doc_id", None)
    proofread_raw = incoming.pop("proofread", None)
    for key in _START_FIELDS:
        if key in incoming:
            data[key] = incoming[key]
    cfg = DocConfig.from_dict(data)
    cfg.proofread = ProofreadConfig.from_dict(
        {**dataclasses.asdict(ProofreadConfig()), **(proofread_raw or {})})
    cfg.doc_id = _safe_doc_id(p.doc_id)
    if p.doc_root:
        cfg.doc_root = str(p.doc_root)
        cfg.workdir = ""
        cfg.output_dir = ""
    else:
        cfg.doc_root = ""          # 交回 env MOL_DOC_DIR / 默认仓库 doc_library
        cfg.workdir = str(row.get("workdir") or "")
        cfg.output_dir = str(row.get("output_dir") or "")
    cfg.pdf = str(row.get("source_pdf") or "")
    cfg.from_review = False
    if not cfg.title:
        cfg.title = row.get("title")
    return cfg


@router.post("/api/doc/start")
async def start_document(p: DocStartPayload) -> dict:
    doc_id = _safe_doc_id(p.doc_id)
    row = await _db_call(_get_row, doc_id)
    cfg = _cfg_from_start_payload(p, row)
    if cfg.vlm_enabled:
        readiness = await vision_readiness()
        if not readiness["ready"]:
            detail = ("请先安装 PyMuPDF，再启动视觉直译。" if readiness["reason"] == "pdf_missing"
                      else "请先在模型中心启用 Index-Translate 视觉翻译，并等待测试图通过。")
            raise HTTPException(409, detail)
        from . import vlm_renderer
        import pymupdf
        cfg.pdf = str(_safe_doc_path(doc_id, cfg.pdf))
        try:
            with pymupdf.open(cfg.pdf) as pdf:
                vlm_renderer.page_numbers(cfg.vlm_pages, len(pdf))
        except (ValueError, RuntimeError, OSError) as exc:
            raise HTTPException(400, str(exc)) from exc
    return await DOCTASK.start(cfg, resume=bool(cfg.resume), from_review=False,
                               title=row.get("title") or cfg.title)


def _cfg_for_resume(conn, doc_id: str) -> tuple[DocConfig, Optional[str]]:
    """优先复用该文档最后一次任务的配置快照（``jobs.config_json``，密钥已被脱敏）。"""
    row = _get_row(conn, doc_id)
    cfg = _cfg_from_row(row)
    base = DocConfig()
    try:
        jobs = storage.list_jobs(conn, doc_id) or []
    except Exception:  # noqa: BLE001
        jobs = []
    last = None
    for job in reversed(jobs):
        if str(job.get("kind") or "") == "process":
            last = job
            break
    if last is None and jobs:
        last = jobs[-1]
    if last is not None:
        try:
            base = DocConfig.from_dict(json.loads(str(last.get("config_json") or "{}")))
        except (ValueError, TypeError):
            base = DocConfig()
    merged = base.to_dict()
    for key in (*_VLM_OPTIONS, "vlm_model_key", "vlm_scope", "formats", "ocr", "ocr_lang", "tesseract_lang", "ocr_dpi", "chapters",
                "chapter_split_chars", "mode", "sample_chars", "min_header_footer_ratio",
                "stitch_paragraphs", "remove_headers", "join_lines", "proxy",
                "ebook_convert_cmd", "title", "author", "language",
                "processing_profile", "parser_backend", "visual_mode"):
        if merged.get(key) is not None:
            setattr(cfg, key, merged[key])
    pr = dict(dataclasses.asdict(ProofreadConfig()))
    raw_pr = merged.get("proofread")
    if isinstance(raw_pr, dict):
        pr.update({k: v for k, v in raw_pr.items() if v is not None})
    if str(pr.get("api_key") or "") == "***":
        pr["api_key"] = None      # 脱敏值绝不能回传给子进程
    cfg.proofread = ProofreadConfig.from_dict(pr)
    cfg.resume = True
    cfg.from_review = False
    cfg.stage = None
    return cfg, row.get("title")


@router.post("/api/doc/resume")
async def resume_document(id: Optional[str] = None) -> dict:  # noqa: A002 - 契约用 id
    doc_id = _resolve_id(id)
    cfg, title = await _db_call(_cfg_for_resume, doc_id)
    if DOCTASK.is_active() and DOCTASK.doc_id != doc_id:
        raise HTTPException(409, "已有文档任务在运行")
    return await DOCTASK.start(cfg, resume=True, from_review=False, title=title)


class VisionEditPayload(BaseModel):
    page: int = Field(ge=1)
    part: int = Field(ge=0, le=2)
    markdown: Optional[str] = Field(max_length=30000)


def _vision_cfg(conn, doc_id: str) -> Optional[DocConfig]:
    cfg, _ = _cfg_for_resume(conn, doc_id)
    return cfg if cfg.vlm_enabled and cfg.vlm_scope else None


@router.get("/api/doc/vision/pages")
async def vision_pages(id: str, page: Optional[int] = None) -> dict:
    from . import vlm_pipeline, vlm_renderer
    doc_id = _safe_doc_id(id)

    def read(conn):
        cfg = _vision_cfg(conn, doc_id)
        if not cfg:
            return {"enabled": False, "rows": []}
        count = int(_get_row(conn, doc_id).get("page_count") or 0)
        selected = {n + 1 for n in vlm_renderer.page_numbers(cfg.vlm_pages, count)} if count else set()
        rows = [row for row in vlm_pipeline.pages(conn, cfg, page, include_text=page is not None)
                if row["page_number"] in selected]
        return {"enabled": True, "rows": rows, "selected": sorted(selected),
                "busy": DOCTASK.is_active(doc_id), "mode": cfg.vlm_output}

    return await _db_call(read)


@router.put("/api/doc/vision/page")
async def edit_vision_page(id: str, p: VisionEditPayload) -> dict:
    from . import vlm_pipeline, vlm_translator
    doc_id = _safe_doc_id(id)

    def edit(conn):
        cfg = _vision_cfg(conn, doc_id)
        if not cfg:
            raise HTTPException(404, "未找到视觉直译任务")
        count = int(_get_row(conn, doc_id).get("page_count") or 0)
        if p.page - 1 not in vlm_pipeline.vlm_renderer.page_numbers(cfg.vlm_pages, count):
            raise HTTPException(404, "该页不在直译范围内")
        if DOCTASK.is_active(doc_id):
            raise HTTPException(409, "请等待任务结束")
        try:
            if not vlm_pipeline.edit(conn, cfg, p.page, p.part, p.markdown):
                raise HTTPException(404, "未找到该页的直译结果")
        except (ValueError, vlm_translator.PageError) as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"ok": True}

    return await _db_call(edit)


@router.post("/api/doc/vision/retry")
async def retry_vision_page(id: str, page: int = Query(ge=1)) -> dict:
    doc_id = _safe_doc_id(id)
    cfg = await _db_call(_vision_cfg, doc_id)
    if not cfg:
        raise HTTPException(404, "未找到视觉直译任务")
    cfg.vlm_retry_page = page
    return await DOCTASK.start(cfg, resume=True, title=cfg.title)


@router.post("/api/doc/build")
async def build_document(p: BuildPayload) -> dict:
    doc_id = _safe_doc_id(p.doc_id)
    vision = await _db_call(_vision_cfg, doc_id)
    if vision:
        vision.from_review = True
        if p.formats:
            vision.formats = p.formats
        return await DOCTASK.start(vision, from_review=True, title=vision.title)

    def _gate(conn) -> tuple[bool, list[str]]:
        _get_row(conn, doc_id)
        return review_store.can_build(conn, doc_id)

    ok, reasons = await _db_call(_gate)
    if not ok:
        raise HTTPException(409, "；".join(reasons) or "当前不满足建书条件")

    def _prepare(conn) -> tuple[DocConfig, Optional[str]]:
        row = _get_row(conn, doc_id)
        cfg = _cfg_from_row(row)
        try:
            jobs = storage.list_jobs(conn, doc_id) or []
        except Exception:  # noqa: BLE001
            jobs = []
        for job in reversed(jobs):
            try:
                snap = json.loads(str(job.get("config_json") or "{}"))
            except (ValueError, TypeError):
                continue
            if isinstance(snap, dict):
                formats = snap.get("formats")
                if isinstance(formats, list) and formats:
                    cfg.formats = [str(f).lower() for f in formats]
                for key in ("ocr", "chapters", "sample_chars", "min_header_footer_ratio",
                            "stitch_paragraphs", "remove_headers", "join_lines",
                            "ebook_convert_cmd", "title", "author", "language"):
                    if snap.get(key) is not None:
                        setattr(cfg, key, snap[key])
                break
        if p.formats:
            cfg.formats = [str(f).lower() for f in p.formats]
        cfg.from_review = True        # ★ 只跑 epub/convert/qc，读库中已校正的有效文本
        cfg.doc_id = doc_id
        return cfg, row.get("title")

    cfg, title = await _db_call(_prepare)
    return await DOCTASK.start(cfg, resume=bool(cfg.resume), from_review=True, title=title)


# ---------------------------------------------------------------------------
# 状态 / 停止 / 日志 / SSE
# ---------------------------------------------------------------------------

def _parser_status_fields(doc_id: str) -> dict:
    """状态路由的**附加键**（前端 DocumentProcessing.vue 的解析条消费）：
    ``processing_profile`` / ``parser_route`` / ``text_coverage`` / ``exceptions``。
    数据源 = 该文档最近一次 parse 解析报告（run.jsonl）；没有历史就不加键 ——
    前端对缺键整段隐藏（「旧后端不返回时整段隐藏」的双向兼容）。
    注意：这是**路由层**合并，``job_manager.status()`` 的固定形状不动。"""
    try:
        info = _parse_info_sync(doc_id)
    except HTTPException:
        return {}
    report = info.get("report")
    if not isinstance(report, dict):
        return {}
    counts = report.get("counts") or {}
    text_backends = [b for b in ("pymupdf4llm", "docling", "legacy") if counts.get(b)]
    out: dict[str, Any] = {}
    if report.get("processing_profile"):
        out["processing_profile"] = report["processing_profile"]
    if text_backends:
        out["parser_route"] = max(text_backends, key=lambda b: counts[b])
    cov = report.get("coverage")
    if isinstance(cov, (int, float)) and 0.0 <= float(cov) <= 1.0:
        out["text_coverage"] = cov
    anomalies = report.get("anomalies") or []
    if anomalies:
        out["exceptions"] = anomalies
    return out


@router.get("/api/doc/status")
async def doc_status(id: Optional[str] = None) -> dict:  # noqa: A002 - 契约用 id
    """当前活动任务；带 ``id`` 时内存优先、无历史则用 DB 行合成。

    ★ additive：响应在固定形状之上**追加**解析路由字段（见
    :func:`_parser_status_fields`）——``job_manager.status()`` 本身不变。
    """
    if not id:
        payload = DOCTASK.status()
        doc_id = DOCTASK.doc_id
    else:
        doc_id = _safe_doc_id(id)
        snap = DOCTASK.snapshot_for(doc_id)
        if snap is not None:
            payload = snap
        else:
            payload = await _loop().run_in_executor(None, DOCTASK.status_for, doc_id)
    if doc_id and isinstance(payload, dict):
        extra = await _loop().run_in_executor(None, _parser_status_fields, str(doc_id))
        if extra:
            payload = {**payload, **extra}
    return payload


@router.post("/api/doc/stop")
async def doc_stop(id: Optional[str] = None) -> dict:  # noqa: A002 - 契约用 id
    if id:
        doc_id = _safe_doc_id(id)
        if DOCTASK.doc_id != doc_id:
            # 不是当前活动任务：200 + 该文档快照（不报错，前端可以随便点）
            snap = DOCTASK.snapshot_for(doc_id)
            return snap or await _loop().run_in_executor(None, DOCTASK.status_for, doc_id)
    return await DOCTASK.stop()


def _render_event_line(raw: str) -> str:
    """``run.jsonl`` 一行 → 可读文本（``[stage] ocr done total=42`` / ``[log] warn …``）。"""
    line = (raw or "").rstrip("\r\n")
    if not line.strip():
        return ""
    try:
        d = json.loads(line)
    except (ValueError, TypeError):
        return line
    if not isinstance(d, dict):
        return line
    ev = str(d.get("event") or "log")
    if ev == "stage":
        parts = [f"[stage] {d.get('stage') or '-'} {d.get('state') or '-'}"]
        if d.get("total"):
            parts.append(f"total={d['total']}")
        return " ".join(parts)
    if ev == "progress":
        return (f"[progress] {d.get('stage') or '-'} {d.get('done') or 0}/"
                f"{d.get('total') or '?'}" + (f" {d['msg']}" if d.get("msg") else ""))
    if ev in ("log", "raw"):
        return f"[log] {d.get('level') or 'info'} {d.get('msg') or d.get('text') or ''}".rstrip()
    if ev == "page":
        return (f"[page] #{d.get('page_number')} {d.get('state') or '-'} "
                f"blocks={d.get('blocks') or 0} chars={d.get('chars') or 0} "
                f"conf={d.get('confidence')}")
    if ev == "qc":
        rep = d.get("report") or {}
        return f"[qc] score={rep.get('score')} verdict={rep.get('verdict')}"
    if ev == "await_review":
        return f"[review] {d.get('msg') or '等待人工校正'}（标记 {d.get('pages_flagged') or 0} 页）"
    if ev == "result":
        outs = normalize_outputs(d.get("outputs"))
        return "[result] " + (", ".join(f"{o['format']}←{o['path']}" for o in outs) or "无产物")
    if ev == "fatal":
        return f"[fatal] {d.get('stage') or '-'} {d.get('msg') or ''}"
    if ev == "finished":
        return f"[exit] state={d.get('state')} exit={d.get('exit_code')}"
    return line


def _read_run_log(doc_id: str, limit: int) -> dict:
    cfg = DocConfig()
    cfg.doc_id = doc_id
    path = cfg.run_log_path()
    if not path.is_file():
        return {"lines": [], "total": 0, "truncated": False}
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            raw = [ln for ln in fh.read().splitlines() if ln.strip()]
    except OSError as exc:
        raise HTTPException(500, f"日志读取失败：{exc}")
    keep = raw[-max(1, int(limit)):] if limit else raw
    return {"lines": [_render_event_line(ln) for ln in keep],
            "total": len(raw), "truncated": len(raw) > len(keep)}


@router.get("/api/doc/logs")
async def doc_logs(id: Optional[str] = None, limit: int = 500) -> dict:  # noqa: A002
    doc_id = _resolve_id(id)
    return await _loop().run_in_executor(None, _read_run_log, doc_id, int(limit))


@router.get("/api/doc/stream")
async def doc_stream() -> Any:
    """SSE：与 ``/api/task/stream`` **完全独立**的事件流（独立订阅者集合）。"""
    q = DOCTASK.subscribe()

    async def gen():
        try:
            yield f"event: hello\ndata: {json.dumps(DOCTASK.status(), ensure_ascii=False)}\n\n"
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=15)
                    yield (f"event: {ev['type']}\n"
                           f"data: {json.dumps(ev, ensure_ascii=False, default=str)}\n\n")
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            DOCTASK.unsubscribe(q)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---------------------------------------------------------------------------
# 校正 / 审核
# ---------------------------------------------------------------------------

def _pages_sync(doc_id: str, filter_name: Optional[str], offset: int,
                limit: int, page_from: Optional[int]) -> dict:
    with contextlib.closing(storage.open_db(_db_path())) as conn:
        row = _get_row(conn, doc_id)
        try:
            rows = review_store.list_pages_for_review(
                conn, doc_id, filter=filter_name, offset=int(offset), limit=int(limit))
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        if page_from is not None:
            rows = [r for r in rows if int(r.get("page_number") or 0) >= int(page_from)]
        try:
            all_pages = len(storage.list_page_states(conn, doc_id, limit=None))
        except Exception:  # noqa: BLE001
            all_pages = 0
        return {
            "doc_id": doc_id,
            "pages": rows,
            "page_count": int(row.get("page_count") or 0) or all_pages,
            "progress": review_store.review_progress(conn, doc_id),
        }


@router.get("/api/doc/pages")
async def doc_pages(id: Optional[str] = None,          # noqa: A002 - 契约用 id
                    filter: Optional[str] = None,      # noqa: A002
                    offset: int = 0, limit: int = 100,
                    page_from: Optional[int] = Query(None, alias="from")) -> dict:
    """``?id=&from=&limit=&filter=&offset=``。

    ``from`` = 起始**页号**（0-based，含）。页号自 0 起连续，所以 ``from`` 也当行偏移用；
    ``offset`` = 行偏移（前端分页游标）。两者都给时取 ``offset``，再按 ``from`` 过滤页号。
    """
    doc_id = _resolve_id(id)
    # ★ _pages_sync 自己开/关连接（签名不带 conn），不能用 _db_call（它会注入 conn）
    return await _loop().run_in_executor(None, _pages_sync, doc_id, filter,
                                         max(0, int(offset)), max(1, int(limit)),
                                         page_from)


def _blocks_sync(doc_id: str, page: int) -> dict:
    with contextlib.closing(storage.open_db(_db_path())) as conn:
        _get_row(conn, doc_id)
        try:
            bundle = review_store.page_review_bundle(conn, doc_id, int(page))
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(400, f"读取该页失败：{exc}")
        return {
            "doc_id": doc_id,
            "page_number": int(page),
            "page_state": bundle.get("page_state"),
            # ★ blocks 行原样：bbox / provenance 是 JSON 字符串，text_origin ∈ original|human|llm
            "blocks": bundle.get("blocks") or [],
            "diff": correction.page_diff(conn, doc_id, int(page)),
            "prev_page": bundle.get("prev_page"),
            "next_page": bundle.get("next_page"),
            "stats": bundle.get("stats"),
        }


@router.get("/api/doc/blocks")
async def doc_blocks(id: Optional[str] = None, page: int = 0) -> dict:  # noqa: A002
    doc_id = _resolve_id(id)
    # ★ 同 _pages_sync：自管连接，走 run_in_executor 而非 _db_call
    return await _loop().run_in_executor(None, _blocks_sync, doc_id, int(page))


def _page_image_sync(doc_id: str, page: int, dpi: int) -> Path:
    with contextlib.closing(storage.open_db(_db_path())) as conn:
        row = _get_row(conn, doc_id)
        pdf = str(row.get("source_pdf") or "")
        if not pdf or not Path(pdf).is_file():
            raise HTTPException(404, f"源 PDF 不存在：{pdf or '(未登记)'}")
        count = row.get("page_count")
        if int(page) < 0 or (count and int(page) >= int(count)):
            raise HTTPException(404, f"页码越界：{page}（文档共 {count} 页）")
        cfg = _cfg_from_row(row)
        cfg.doc_id = doc_id
        out = _safe_doc_path(doc_id, str(cfg.render_dir() / f"page_{int(page):04d}.png"))
    if out.is_file():
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        analyzer.render_page_png(pdf, int(page), int(dpi), out)
    except analyzer.EncryptedPdfError as exc:
        raise HTTPException(400, f"PDF 已加密，无法渲染：{exc}")
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(500, f"页面渲染失败：{exc}")
    return out


@router.get("/api/doc/page_image")
async def doc_page_image(id: Optional[str] = None,     # noqa: A002 - 契约用 id
                         page: int = 0, dpi: int = 120) -> FileResponse:
    doc_id = _resolve_id(id)
    clamped = max(50, min(300, int(dpi)))
    path = await _loop().run_in_executor(None, _page_image_sync, doc_id, int(page), clamped)
    return FileResponse(path, media_type="image/png", filename=path.name)


def _save_correction_sync(p: CorrectionPayload) -> dict:
    doc_id = _safe_doc_id(p.doc_id)
    with contextlib.closing(storage.open_db(_db_path())) as conn:
        _get_row(conn, doc_id)
        try:
            result = correction.save_correction(
                conn, document_id=doc_id, page_number=int(p.page_number),
                block_id=str(p.block_id), text=p.text, note=p.note)
        except KeyError as exc:
            raise HTTPException(400, f"块不存在：{exc}")
        except TypeError as exc:
            raise HTTPException(400, str(exc))
        original: Optional[str] = None
        effective: Optional[str] = None
        for row in storage.effective_blocks(conn, doc_id, int(p.page_number)):
            if str(row.get("block_id")) == str(p.block_id):
                original, effective = row.get("original_text"), row.get("effective_text")
                break
        # ★ original_text 与 effective_text 必须同时在场：前端立即显示左右对比
        return {"ok": True, "doc_id": doc_id, "page_number": int(p.page_number),
                "block_id": str(p.block_id),
                "original_text": original, "effective_text": effective,
                "result": result}


@router.put("/api/doc/correction")
async def put_correction(p: CorrectionPayload) -> dict:
    return await _loop().run_in_executor(None, _save_correction_sync, p)


def _save_bulk_sync(doc_id: str, rows: list[dict]) -> dict:
    with contextlib.closing(storage.open_db(_db_path())) as conn:
        _get_row(conn, doc_id)
        stats = correction.save_corrections_bulk(conn, doc_id, rows or [])
    return {"ok": True, "saved": stats.get("saved", 0),
            "reverted": stats.get("reverted", 0), "skipped": stats.get("skipped", []),
            "requested": stats.get("requested", len(rows or []))}


@router.post("/api/doc/corrections")
async def put_corrections(p: CorrectionsPayload) -> dict:
    doc_id = _safe_doc_id(p.doc_id)
    return await _loop().run_in_executor(None, _save_bulk_sync, doc_id, p.rows)


def _revert_sync(doc_id: str, page: int, block_id: Optional[str]) -> int:
    with contextlib.closing(storage.open_db(_db_path())) as conn:
        _get_row(conn, doc_id)
        if block_id:
            return 1 if correction.revert_correction(conn, doc_id, int(page), str(block_id)) else 0
        # 撤销整页：human + llm 都清（original_text 从未被改动，删行即完全回退）
        return (int(storage.delete_corrections_by(conn, doc_id, int(page), "human") or 0)
                + int(storage.delete_corrections_by(conn, doc_id, int(page), "llm") or 0))


@router.delete("/api/doc/correction")
async def delete_correction(id: Optional[str] = None,   # noqa: A002 - 契约用 doc_id
                            doc_id: Optional[str] = None,
                            page: int = 0, block_id: Optional[str] = None) -> dict:
    ident = _safe_doc_id(doc_id or id or DOCTASK.doc_id or "")
    reverted = await _loop().run_in_executor(None, _revert_sync, ident, int(page), block_id)
    return {"ok": True, "reverted": int(reverted)}


def _revert_llm_sync(doc_id: str, page: Optional[int]) -> int:
    with contextlib.closing(storage.open_db(_db_path())) as conn:
        _get_row(conn, doc_id)
        if page is None:
            return int(correction.revert_all_llm(conn, doc_id) or 0)
        return int(correction.revert_llm_page(conn, doc_id, int(page)) or 0)


@router.post("/api/doc/revert_llm")
async def revert_llm(p: RevertLlmPayload) -> dict:
    doc_id = _safe_doc_id(p.doc_id)
    n = await _loop().run_in_executor(None, _revert_llm_sync, doc_id, p.page)
    return {"ok": True, "reverted": int(n)}


def _page_status_sync(doc_id: str, page: int, status: str,
                      reason: Optional[str]) -> dict:
    with contextlib.closing(storage.open_db(_db_path())) as conn:
        _get_row(conn, doc_id)
        try:
            if status == "flagged":
                review_store.flag_page(conn, doc_id, int(page), reason=reason)
            else:
                review_store.set_page_review_status(conn, doc_id, int(page), status)
                if reason:
                    storage.upsert_page_state(conn, doc_id, int(page), review_note=reason)
        except (ValueError, KeyError) as exc:
            raise HTTPException(400, str(exc))
        return {"ok": True, "page_number": int(page), "status": status,
                "progress": review_store.review_progress(conn, doc_id)}


@router.put("/api/doc/page_status")
async def put_page_status(p: PageStatusPayload) -> dict:
    doc_id = _safe_doc_id(p.doc_id)
    if p.status not in models.REVIEW_STATES:
        raise HTTPException(400, f"未知审核状态：{p.status}"
                                f"（可选：{list(models.REVIEW_STATES)}）")
    return await _loop().run_in_executor(None, _page_status_sync, doc_id,
                                         int(p.page_number), p.status, p.reason)


# ---------------------------------------------------------------------------
# LLM 校对 / QC / 下载
# ---------------------------------------------------------------------------

def _proofread_sync(doc_id: str, pages: Optional[list[int]], cfg: DocConfig) -> dict:
    from . import proofread_llm as dp_proofread  # 惰性（可选功能，默认关闭）

    cfg.ensure_dirs()
    try:
        complete = dp_proofread.make_complete_fn(cfg.proofread, proxy=cfg.proxy)
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))
    with contextlib.closing(storage.open_db(_db_path())) as conn:
        _get_row(conn, doc_id)
        try:
            return dp_proofread.proofread_blocks(conn, cfg, doc_id, pages,
                                                 complete_fn=complete)
        except RuntimeError as exc:
            raise HTTPException(400, str(exc))


@router.post("/api/doc/proofread")
async def proofread_document(p: ProofreadRunPayload) -> dict:
    doc_id = _safe_doc_id(p.doc_id)
    row = await _db_call(_get_row, doc_id)
    cfg = _cfg_from_row(row)
    merged = {**dataclasses.asdict(ProofreadConfig()),
              **(p.model_dump(exclude_none=True).get("proofread") or {})}
    cfg.proofread = ProofreadConfig.from_dict(merged)
    cfg.proofread.enabled = True          # 显式调用本端点就是「用户打开了它」
    cfg.doc_id = doc_id
    return await _loop().run_in_executor(None, _proofread_sync, doc_id, p.pages, cfg)


def _qc_sync(doc_id: str) -> dict:
    with contextlib.closing(storage.open_db(_db_path())) as conn:
        _get_row(conn, doc_id)
        report = storage.get_qc(conn, doc_id)   # ★ 只读，绝不重算
    return {"doc_id": doc_id, "report": _report_dict(report)}


@router.get("/api/doc/qc")
async def doc_qc(id: Optional[str] = None) -> dict:  # noqa: A002 - 契约用 id
    doc_id = _resolve_id(id)
    # ★ 同 _pages_sync：自管连接，走 run_in_executor 而非 _db_call
    return await _loop().run_in_executor(None, _qc_sync, doc_id)


def _download_sync(doc_id: str, fmt: str) -> Path:
    with contextlib.closing(storage.open_db(_db_path())) as conn:
        _get_row(conn, doc_id)
        wanted = str(fmt or "").strip().lower()
        path: Optional[str] = None
        for row in storage.list_outputs(conn, doc_id):
            if str(row.get("fmt") or "").lower() == wanted:
                path = str(row.get("path") or "")
                break
    if path is None:
        raise HTTPException(404, f"该文档没有登记过 {wanted or '(空)'} 格式的产物")
    resolved = _safe_doc_path(doc_id, path)
    if not resolved.is_file():
        raise HTTPException(404, f"产物文件已不存在：{resolved.name}")
    return resolved


@router.get("/api/doc/download")
async def doc_download(id: Optional[str] = None, fmt: Optional[str] = None) -> FileResponse:  # noqa: A002
    doc_id = _resolve_id(id)
    # ★ 同 _pages_sync：自管连接，走 run_in_executor 而非 _db_call
    path = await _loop().run_in_executor(None, _download_sync, doc_id, fmt or "")
    return FileResponse(path, filename=path.name)


# ---------------------------------------------------------------------------
# Self-test entry（只做纯函数级自检，不碰网络与 DB）
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    say = lambda s: print(s, file=sys.stderr)  # noqa: E731

    say("# api.py self-test")
    say(f"# PROJECT_ROOT = {PROJECT_ROOT}")
    say(f"# routes = {len(router.routes)}")
    for route in router.routes:
        say(f"#   {','.join(sorted(getattr(route, 'methods', []) or [])):6} {route.path}")
    ok_id = _safe_doc_id("0" * 32)
    say(f"# _safe_doc_id(uuid) = {ok_id == '0' * 32}")
    for bad in ("../../etc/passwd", "a" * 80, "", "..", "bad/id", ".hidden"):
        try:
            _safe_doc_id(bad)
            say(f"# ★ 竟然放过了 {bad!r}")
        except HTTPException as exc:
            say(f"# 拒绝 {bad!r} → {exc.status_code}")
    try:
        _safe_doc_path("0" * 32, "../../etc/passwd")
        say("# ★ 越权路径未被拦截")
    except HTTPException as exc:
        say(f"# 越权路径 → {exc.status_code} {exc.detail}")
    say(f"# 合法路径 → {_safe_doc_path('0' * 32, 'sources/x/a.pdf')}")
    say("# 事件渲染：")
    for sample in ('{"event":"stage","stage":"ocr","state":"done","total":42}',
                   '{"event":"log","level":"warn","msg":"未检测到 Calibre"}',
                   "45%|████ | 18/40 [00:03<00:04, 5.1it/s]"):
        say(f"#   {sample[:40]!r} → {_render_event_line(sample)!r}")
