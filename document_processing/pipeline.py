"""Orchestration layer: analyze → extract → layout → ocr → order → chapters → build.

This is the only module that knows the **order** of the stages, owns the SQLite
connection for a run, and decides what counts as a warning.  It never touches
``ocr_blocks.original_text`` (hard requirement #5): the sole write path into
that table is ``storage.insert_blocks`` (INSERT OR IGNORE) plus
``storage.update_block_layout`` (layout metadata only).

Two hard contracts shape everything below:

* **stdout is a protocol, not a log.**  Every line must be one JSON event
  (DESIGN §5.3) because ``webui``'s ``DocumentJobManager`` parses them line by
  line.  So: no bare ``print``, diagnostics go to ``logging`` → stderr, and the
  whole run is mirrored into ``jobs/<doc_id>/run.jsonl`` by :class:`_TeeStdout`.
* **each stage persists what the next one needs.**  Bookmarks (R7) and page
  geometry (R8) are written by ``analyze`` so ``chapters``/``epub`` never have
  to reopen the PDF — that is what makes ``--resume`` / ``--stage epub`` /
  ``--from-review`` correct.

Exit codes: ``0`` success · ``2`` produced but incomplete (a requested format
is missing, or nothing was produced) · ``1`` fatal error · ``130`` interrupted.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib
import json
import logging
import os
import re
import signal
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Iterator, Optional

try:
    from . import (analyzer, cover, ebook_builder, extractor, header_footer,
                   layout_analyzer, models, page_parsers, parser_router,
                   reading_order, storage)
    from .config import DocConfig
except ImportError:  # 直接以脚本方式运行（python document_processing/pipeline.py）
    import analyzer  # type: ignore[no-redef]
    import cover  # type: ignore[no-redef]
    import ebook_builder  # type: ignore[no-redef]
    import extractor  # type: ignore[no-redef]
    import header_footer  # type: ignore[no-redef]
    import layout_analyzer  # type: ignore[no-redef]
    import models  # type: ignore[no-redef]
    import page_parsers  # type: ignore[no-redef]
    import parser_router  # type: ignore[no-redef]
    import reading_order  # type: ignore[no-redef]
    import storage  # type: ignore[no-redef]
    from config import DocConfig  # type: ignore[no-redef]

logger = logging.getLogger("document_processing.pipeline")

#: 阶段名 → 是否需要「本次运行范围内」判定用到 formats
_CONVERSION_FORMATS = ("azw3", "mobi")
_BUILD_FORMATS = ("epub", "txt") + _CONVERSION_FORMATS

#: cover.py 的落盘名 = ebook_builder 的探测名（缺陷 2：两处必须一致）
_COVER_NAMES = ("cover.jpg", "cover.png")

_SAFE_NAME_RE = re.compile(r"[^\w.\- ]+", flags=re.UNICODE)


def _safe_name(raw: str) -> str:
    """Filesystem-safe output basename (no absolute path, no separators)."""
    name = _SAFE_NAME_RE.sub("_", str(raw or "")).strip(" ._")
    return name or "book"


def _sha256_file(path: Path) -> Optional[str]:
    """Hex digest of a produced file; None when it cannot be read."""
    try:
        h = hashlib.sha256()
        with path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError as exc:  # pragma: no cover - 仅在文件系统异常时
        logger.warning("无法计算 %s 的 sha256：%s", path, exc)
        return None


def redacted_config_dict(cfg: DocConfig) -> dict:
    """Config snapshot for ``jobs``/``job.json`` — secrets never hit the DB."""
    d = json.loads(json.dumps(cfg.to_dict(), ensure_ascii=False))
    proofread = d.get("proofread")
    if isinstance(proofread, dict) and proofread.get("api_key"):
        proofread["api_key"] = "***"
    return d


def fill_env_defaults(cfg: DocConfig) -> DocConfig:
    """用环境变量补齐**调用方没有赋值**的字段。

    ``DocConfig.apply_env()`` 是无条件覆盖，而 ``run()`` 拿到的 cfg 往往已经过
    cli 的「命令行 > JSON > env」合并 —— 再 apply_env 一次会让 ``MOL_DOC_DIR``
    **反过来压过** ``--doc-root``（优先级倒置，实测踩过）。这里只填空位。
    """
    defaults = DocConfig()
    from_env = DocConfig().apply_env()
    for name in ("doc_root", "tesseract_cmd", "ebook_convert_cmd", "ocr_lang", "ocr_dpi"):
        if getattr(cfg, name) == getattr(defaults, name):
            setattr(cfg, name, getattr(from_env, name))
    return cfg


def lazy_layer(name: str) -> Optional[Any]:
    """Import a later-phase module, or ``None`` when it has not shipped yet.

    先按包路径导入（正常调用），再退回裸模块名（``python document_processing/
    pipeline.py`` 自测入口没有包上下文）。写成函数级而不是 ``from . import x``
    是为了让**阶段 2/3/4 交付后自测入口也能发现它们** —— 相对导入在脚本模式下
    永远 ImportError，配上 checkpoint 就会「明明实现了却被永久跳过」。
    """
    if __package__:
        try:
            return importlib.import_module(f"{__package__}.{name}")
        except ImportError:
            pass
    try:
        return importlib.import_module(name)
    except ImportError:
        return None


#: 每个阶段真正吃到的配置子集。写进 ``checkpoints/<stage>.scope``，resume 时
#: 比对：范围变了（``--ocr off``→``auto``、``--formats epub``→``txt``）就必须重跑，
#: 否则那一轮「不用做/做不了」的 skip 会永久毒化后续运行。
_SCOPE_KEYS: dict[str, tuple[str, ...]] = {
    "analyze": ("sample_chars",),
    # ★ 解析器路由改变了 extract/ocr 的产物与目标集合：profile/backend/visual 变了
    #   必须重跑对应阶段，否则旧路由的「跳过」会永久毒化后续运行。
    "extract": ("sample_chars", "processing_profile", "parser_backend", "visual_mode"),
    "layout": (),
    "ocr": ("ocr", "ocr_dpi", "ocr_lang", "tesseract_lang", "tesseract_cmd",
            "processing_profile"),
    # ★ R17 让 order 阶段的产物也依赖 cfg.ocr：force 时要把文字层块标成 superseded。
    #   不把 "ocr" 纳进指纹，`--ocr off` 首轮落的 order.done 会让之后 `--ocr force`
    #   永久跳过打标 → 文字层与 OCR 两套正文同时进 EPUB（成对重复）。
    "order": ("min_header_footer_ratio", "remove_headers", "ocr"),
    "chapters": ("chapters", "join_lines", "stitch_paragraphs"),
    "proofread": ("_proofread_signature",),
    "epub": ("formats", "title", "author", "language", "chapters", "join_lines",
             "stitch_paragraphs", "chapter_split_chars"),
    "convert": ("formats", "ebook_convert_cmd"),
    "qc": (),
}

#: 阶段 handler 用它表示「本轮做不了/不用做」——外层**不要**写 checkpoint。
DEFERRED = "deferred"


def _scope_value(cfg: DocConfig, key: str) -> Any:
    if key == "_proofread_signature":
        p = cfg.proofread
        return [p.enabled, p.backend, p.model_name, p.api_base,
                p.batch_paragraphs, p.batch_chars, p.temperature, p.prompt_ver]
    return getattr(cfg, key)


def scope_fingerprint(cfg: DocConfig, stage: str) -> dict:
    return {k: _scope_value(cfg, k) for k in _SCOPE_KEYS.get(stage, ())}


# ---------------------------------------------------------------------------
# stdout tee (run.jsonl) — DESIGN §3.2 「本次运行全部事件」
# ---------------------------------------------------------------------------


class _TeeStdout:
    """Minimal text stream: every write goes to the real stdout *and* run.jsonl.

    ``models.emit_event`` uses the builtin ``print``, which resolves
    ``sys.stdout`` at call time — so swapping in this object captures the whole
    event stream without touching models.py (which must stay import-cheap).
    """

    def __init__(self, original: Any, sink: Optional[Any]) -> None:
        self._original = original
        self._sink = sink

    def write(self, text: str) -> int:
        try:
            self._original.write(text)
        except Exception as exc:  # pragma: no cover - 原 stdout 坏了也不能阻断流水线
            logger.warning("stdout 写入失败：%s", exc)
        if self._sink is not None:
            try:
                self._sink.write(text)
                self._sink.flush()
            except Exception as exc:
                logger.warning("run.jsonl 写入失败：%s", exc)
        return len(text)

    def flush(self) -> None:
        for stream in (self._original, self._sink):
            if stream is None:
                continue
            try:
                stream.flush()
            except Exception:
                pass

    def isatty(self) -> bool:
        try:
            return bool(self._original.isatty())
        except Exception:
            return False

    def writable(self) -> bool:
        return True

    def __getattr__(self, name: str) -> Any:  # fileno/encoding/errors 等透传
        return getattr(self._original, name)


@contextlib.contextmanager
def _event_tee(cfg: DocConfig) -> Iterator[None]:
    """Mirror stdout into ``cfg.run_log_path()`` (append; one run can resume)."""
    path = cfg.run_log_path()
    original = sys.stdout
    sink: Optional[Any] = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        sink = open(path, "a", encoding="utf-8", errors="replace")
    except OSError as exc:
        sink = None
        logger.warning("run.jsonl 打不开（%s），事件仍写 stdout", exc)
    sys.stdout = original if sink is None else _TeeStdout(original, sink)
    try:
        yield
    finally:
        sys.stdout = original
        if sink is not None:
            try:
                sink.close()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


class _Runner:
    """One pipeline run: owns the connection, the in-memory caches, the stage loop."""

    def __init__(self, cfg: DocConfig) -> None:
        self.cfg = cfg
        self.doc_id = cfg.doc_id
        self.conn = storage.open_db(cfg.db_path())
        self.current_stage: Optional[str] = None
        self.interrupted = False
        self.interrupted_stage: Optional[str] = None
        self.warnings: list[str] = []
        self.chapters: Optional[list[models.Chapter]] = None
        self.job_id: Optional[int] = None
        #: formats actually written by **this** run. 只用于 convert 阶段判断
        #: 「azw3/mobi 到底有没有拿到」；退出码的 missing 判定看全库 outputs
        #: （resume 跳过建书时旧产物仍算交付，不该报部分失败）。
        self.produced: set[str] = set()
        # 内存缓存：analyze 的 PageInfo、layout 的 LayoutInfo（都不落库，很便宜）
        self.page_infos: dict[int, models.PageInfo] = {}
        self.layouts: dict[int, Any] = {}
        #: extract 阶段的解析器路由报告（parse 事件；run.jsonl / parse_info API 消费）
        self.parse_report: Optional[dict] = None

    # -- lifecycle ----------------------------------------------------------

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:  # pragma: no cover
            pass

    def run(self) -> int:
        if self.cfg.vlm_enabled:
            from . import vlm_pipeline
            return vlm_pipeline.run(self)
        self._open_job()
        storage.set_document_state(
            self.conn, self.doc_id,
            "building" if self.cfg.from_review else "running",
            stage=self.cfg.stage)
        # ★ R19 级联失效：只要某个阶段**本轮真的跑了**，它下游所有阶段的旧 checkpoint
        #   一律作废。范围指纹只能覆盖「配置变了」，覆盖不了「配置没变但库里的数据变了」
        #   —— 典型场景：`--ocr off` 跑完出书，再 `--ocr auto` 续跑，ocr/order 重跑并
        #   往库里插了新块，而 chapters/epub 的指纹一字未变 → 若不级联，产出的书里
        #   永远没有 OCR 文本（实测踩过）。DEFERRED 不算「跑了」：什么都没写。
        dirty = False
        for stage in models.STAGES:
            # DESIGN §7.7 / 要求 #7 + CONTRACT 伪代码：review 的停闸点在
            # **proofread 之后、epub 之前**（放在 chapters 后面会让 review 工作流
            # 里的 LLM 校对一次都跑不到）。``--stage`` 前缀跳过不触发停闸：
            # 用户显式说「从 epub 起跑」就是要建书。
            if dirty and self.cfg.resume and storage.stage_done(self.cfg, stage):
                models.emit_log(f"上游阶段本轮已重跑，阶段 {stage} 的旧 checkpoint 作废", "info")
                self._drop_checkpoint(stage)
            skip = self._skip_reason(stage)
            review_gate = (stage == "proofread" and self.cfg.mode == "review"
                           and not self.cfg.from_review and skip != "stage")
            if skip:
                if review_gate:
                    return self._halt_for_review()
                continue
            handler = getattr(self, f"_st_{stage}", None)
            if handler is None:  # pragma: no cover - STAGES 与实现必须一一对应
                models.emit_stage(stage, "skip")
                models.emit_log(f"阶段 {stage} 没有实现，已跳过", "warn")
                continue
            self.current_stage = stage
            models.emit_stage(stage, "start", total=self._planned_total(stage))
            outcome = handler()
            if outcome is DEFERRED:
                # 「本轮做不了」（层未实现 / 引擎不可用）≠「做完了」：
                # 不写 checkpoint，阶段 2 交付后无需 --no-resume 就能接上。
                models.emit_stage(stage, "skip")
            else:
                models.emit_stage(stage, "done")
                self._mark_done(stage)
                dirty = True
            # 停闸对 DEFERRED 也成立：review 模式绝不因为「校对跑不了」就顺手建书。
            if review_gate:
                return self._halt_for_review()
        return self._finish()

    # -- checkpoints（storage 的 <stage>.done + 本层的 <stage>.scope 指纹）------

    def _scope_path(self, stage: str) -> Path:
        return self.cfg.checkpoint_dir() / f"{stage}.scope"

    def _mark_done(self, stage: str) -> None:
        """记 done，同时记下**这一步吃到的是什么范围**（供 resume 比对）。"""
        storage.mark_stage_done(self.cfg, stage)
        try:
            self._scope_path(stage).write_text(
                json.dumps(scope_fingerprint(self.cfg, stage), ensure_ascii=False,
                           sort_keys=True), encoding="utf-8")
        except OSError as exc:
            logger.warning("阶段范围指纹写入失败（%s），resume 将保守重跑：%s", exc, stage)

    def _checkpoint_done(self, stage: str) -> bool:
        """done 标记存在**且**范围指纹与本次一致，才算「这步已经做完了」。"""
        if not storage.stage_done(self.cfg, stage):
            return False
        path = self._scope_path(stage)
        if not path.is_file():
            # 老 checkpoint（本次改造之前写的）没有指纹：保守地认为仍然有效，
            # 不做「升级即全部重跑」这种让人意外的事情。
            return True
        try:
            recorded = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return True
        if recorded == scope_fingerprint(self.cfg, stage):
            return True
        models.emit_log(f"阶段 {stage} 的运行范围已变化（如 ocr/formats/proofread），"
                        f"旧 checkpoint 作废，本次重跑", "info")
        self._drop_checkpoint(stage)
        return False

    def _drop_checkpoint(self, stage: str) -> None:
        for path in (self.cfg.checkpoint_dir() / f"{stage}.done", self._scope_path(stage),
                     self.cfg.checkpoint_dir() / f"{stage}.interrupted"):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass

    # -- helpers ------------------------------------------------------------

    def _warn(self, msg: str) -> None:
        """A warning is both a protocol log event and a state downgrade."""
        if msg not in self.warnings:
            self.warnings.append(msg)
        models.emit_log(msg, "warn")

    def _open_job(self) -> None:
        try:
            self.job_id = storage.create_job(
                self.conn, document_id=self.doc_id,
                kind="build" if self.cfg.from_review else "process",
                config_json=json.dumps(redacted_config_dict(self.cfg), ensure_ascii=False),
                pid=os.getpid())
        except Exception as exc:  # job 记账失败不该毁掉一次转换
            logger.warning("jobs 登记失败：%s", exc)

    def _close_job(self, exit_code: int, state: str) -> None:
        if self.job_id is None:
            return
        try:
            storage.finish_job(self.conn, self.job_id, state=state, exit_code=exit_code)
        except Exception as exc:
            logger.warning("jobs 收尾失败：%s", exc)

    def _source_pdf(self) -> Path:
        """cfg.pdf > documents.source_pdf（from_review 不必重开 PDF）."""
        if self.cfg.pdf:
            return self.cfg.source_pdf_path()
        row = storage.get_document(self.conn, self.doc_id) or {}
        src = str(row.get("source_pdf") or "")
        if src and Path(src).is_file():
            return Path(src)
        raise RuntimeError(
            "未找到源 PDF：请用 --pdf 指定，或用 --doc-id 指向一个已分析过的文档"
            "（DB 中该文档的 source_pdf 已不可读）")

    def _pages(self) -> list[models.PageInfo]:
        """PageInfo list rebuilt from ``page_states`` (R8 made this possible).

        Never assumes the PDF: ``width``/``height``/``has_images`` are persisted
        by analyze, so order/epub/chapters can resume with no PDF at all.
        """
        rows = storage.list_page_states(self.conn, self.doc_id, limit=None)
        out: list[models.PageInfo] = []
        for r in rows:
            pn = int(r["page_number"])
            cached = self.page_infos.get(pn)
            width = float(r.get("width") or (cached.width if cached else 0.0) or 0.0)
            height = float(r.get("height") or (cached.height if cached else 0.0) or 0.0)
            out.append(models.PageInfo(
                page_number=pn,
                page_kind=str(r.get("page_kind") or "text"),
                char_count=int(r.get("char_count") or 0),
                has_images=bool(r.get("has_images") or 0),
                width=width,
                height=height,
                order_confidence=r.get("order_confidence"),
                needs_review=bool(r.get("needs_review") or 0),
            ))
        return out

    @staticmethod
    def _rows_to_blocks(rows: list[dict]) -> list[models.TextBlock]:
        blocks: list[models.TextBlock] = []
        for r in rows:
            blocks.append(models.TextBlock(
                page_number=int(r["page_number"]),
                block_id=str(r["block_id"]),
                original_text=str(r["original_text"]),
                bbox=models.TextBlock.parse_bbox(r.get("bbox")),  # None = 几何未知
                confidence=r.get("confidence"),
                source_type=str(r.get("source_type") or "textlayer"),
                ocr_engine=r.get("ocr_engine"),
                block_kind=str(r.get("block_kind") or "body"),
                order_index=int(r.get("order_index") or 0),
                lang_hint=r.get("lang_hint"),
            ))
        return blocks

    def _page_blocks(self, page_number: int) -> list[models.TextBlock]:
        return self._rows_to_blocks(storage.page_blocks(self.conn, self.doc_id, page_number))

    def _layout_for(self, page: models.PageInfo,
                    blocks: list[models.TextBlock]) -> Any:
        """LayoutInfo, computed on demand and cached (it is cheap and not stored)."""
        layout = self.layouts.get(page.page_number)
        if layout is None:
            layout = layout_analyzer.analyze_layout(blocks, page)
            self.layouts[page.page_number] = layout
        return layout

    def _page_image_rects(self, pages: list[models.PageInfo]) -> dict[int, list[tuple]]:
        """``{page_no: [图像外接矩形]}`` —— caption 启发式的输入（R16）。

        ``page_states.has_images``（R8）已经告诉我们哪些页有图，所以只为这些页
        开一次 PDF 取矩形（而不是逐页 open）。PDF 不可读时（``--from-review``
        续跑、源文件被移走）返回空 dict：caption 判据自动退化，**不影响** order
        阶段其余工作 —— 这是 CCR-5 的裁定：不加 schema 列，改成按需重开源 PDF
        （要求 #4 保证源文件一直在，重开不违反要求 #9）。
        """
        wanted = [p.page_number for p in pages if getattr(p, "has_images", False)]
        if not wanted:
            return {}
        try:
            pdf = self._source_pdf()
        except Exception as exc:
            models.emit_log(f"无法定位源 PDF，跳过图注（caption）识别：{exc}", "warn")
            return {}
        out: dict[int, list[tuple]] = {}
        try:
            with analyzer.document(pdf) as doc:
                total = int(doc.page_count)
                for pn in wanted:
                    if not 0 <= pn < total:
                        continue
                    rects = [tuple(float(v) for v in r)
                             for r in extractor.page_image_rects(doc[pn]) if r is not None]
                    if rects:
                        out[pn] = rects
        except Exception as exc:
            models.emit_log(f"读取页面图像矩形失败，跳过图注识别：{exc}", "warn")
            return {}
        return out

    def _supersede_textlayer(self, blocks: list[models.TextBlock]) -> int:
        """``--ocr force`` 页面上把被 OCR 取代的文字层块标成 ``superseded``（R17）。

        两套文本都留在 body 里，正文就会成对重复；删除或改写文字层块又违反
        硬性要求 #5/#7。改**标注**是唯一同时满足两者的做法：``body_only`` 的读取
        路径（``iter_effective_book`` / ``paragraphs_from_db``）按
        ``block_kind = 'body'`` 过滤，会自动跳过它，而 ``original_text`` 与整行
        记录都原样留在库里，把 ``block_kind`` 改回 ``'body'`` 即可完全回退。

        只覆盖已被判为 ``body`` 的块 —— 页眉/页脚/页码的判定更有信息量，保留。
        """
        if self.cfg.ocr != "force":
            return 0
        if not any(b.source_type == "ocr" for b in blocks):
            return 0          # 这一页没被 OCR（例如 force 但引擎失败）→ 文字层仍是唯一正文
        n = 0
        for b in blocks:
            if b.source_type == "textlayer" and b.block_kind == "body":
                b.block_kind = "superseded"
                n += 1
        return n

    def _outputs_payload(self) -> list[dict]:
        """storage rows → DESIGN §5.3 ``result.outputs`` shape.

        只报**文件还在**的产物：登记过但已被清掉的条目会让 UI 给出 404 下载链接。
        """
        out: list[dict] = []
        for row in storage.list_outputs(self.conn, self.doc_id):
            path = str(row["path"])
            if not Path(path).is_file():
                logger.info("产物已不存在，未列入结果：%s", path)
                continue
            out.append({"format": row["fmt"], "path": path,
                        "size": row.get("size_bytes")})
        return out

    def _record_output(self, fmt: str, path: Path) -> None:
        size = None
        sha = None
        try:
            size = int(path.stat().st_size)
            sha = _sha256_file(path)
        except OSError as exc:
            logger.warning("产物stat失败 %s：%s", path, exc)
        storage.record_output(self.conn, document_id=self.doc_id, fmt=fmt,
                              path=path, size_bytes=size, sha256=sha)
        self.produced.add(fmt)

    # -- stage scheduling ---------------------------------------------------

    def _skip_reason(self, stage: str) -> Optional[str]:
        """Emit the ``skip`` event when needed and tell the loop to move on.

        返回值同时是**跳过类别**：``"checkpoint"`` / ``"stage"`` / 范围原因文本，
        供调用处区分（review 停闸不能被 ``--stage`` 跳过误触发）。
        """
        cfg = self.cfg
        index = models.STAGES.index(stage)
        # 1) 断点续跑：from_review 必须重新建书（校正后要看到新文本），故不看 checkpoint
        if cfg.resume and not cfg.from_review and self._checkpoint_done(stage):
            models.emit_stage(stage, "skip")
            models.emit_log(f"阶段 {stage} 已完成（checkpoint），跳过", "info")
            return "checkpoint"
        # 2) --stage 指定起跑点
        if cfg.stage and index < models.STAGES.index(cfg.stage):
            models.emit_stage(stage, "skip")
            models.emit_log(f"阶段 {stage} 在 --stage {cfg.stage} 之前，跳过", "info")
            return "stage"
        # 3) 本次运行范围之外 → 跳过并记 done（它不是「没做完」，是「不用做」）。
        #    指纹一起写：范围一变（--ocr off→auto、formats epub→txt）就自动作废重跑，
        #    否则这一轮的「不用做」会永久毒化后面的运行。
        reason = self._out_of_scope(stage)
        if reason:
            models.emit_stage(stage, "skip")
            models.emit_log(f"阶段 {stage} 不适用：{reason}", "info")
            self._mark_done(stage)
            return reason
        return None

    def _out_of_scope(self, stage: str) -> Optional[str]:
        cfg = self.cfg
        if cfg.from_review and stage not in ("epub", "convert", "qc"):
            return "--from-review 只用库中已分析/已校正的数据建书"
        if stage == "ocr":
            if cfg.processing_profile == "text":
                return "processing_profile=text（只取文字层，OCR 阶段不适用）"
            if cfg.ocr == "off" and cfg.processing_profile != "scan":
                return "--ocr off"
            return None
        if stage == "proofread" and not cfg.proofread.enabled:
            return "未开启 LLM 校对（默认关闭，硬性要求 #7）"
        if stage == "convert" and not set(cfg.formats) & set(_CONVERSION_FORMATS):
            return "formats 未要求 azw3/mobi"
        if stage == "epub" and not set(cfg.formats) & set(_BUILD_FORMATS):
            return "formats 未要求任何产出"
        return None

    def _planned_total(self, stage: str) -> Optional[int]:
        """Page-level stages report their page count in the ``start`` event."""
        if stage not in ("analyze", "extract", "layout", "ocr", "order"):
            return None
        try:
            pages = self._pages()
        except Exception as exc:
            logger.warning("_planned_total 读页状态失败：%s", exc)
            return None
        if not pages:
            return None
        if stage == "analyze":
            return len(pages)
        if stage == "extract":
            return sum(1 for p in pages if p.page_kind in ("text", "mixed"))
        if stage == "ocr":
            if self.cfg.ocr == "force":
                return len(pages)
            targets, _ = parser_router.ParserRouter(self.cfg).route_ocr_targets(
                pages, self.cfg.ocr)
            return len(targets)
        if stage in ("layout", "order"):
            return len(pages)
        return None

    # -- stage: analyze -----------------------------------------------------

    def _st_analyze(self) -> None:
        cfg = self.cfg
        pdf = self._source_pdf()          # 加密 → EncryptedPdfError → fatal
        meta = analyzer.get_metadata(pdf)
        pages = analyzer.classify_pages(pdf, cfg.sample_chars)
        self.page_infos = {p.page_number: p for p in pages}

        # ★ R8：页面几何只能靠 set_page_states_bulk 落库（自己拼 upsert 会漏列）
        storage.set_page_states_bulk(self.conn, self.doc_id, pages)
        # ★ R7：书签快照。漏了这一步，后面所有阶段都只能启发式分章
        storage.set_bookmarks(self.conn, self.doc_id, meta.bookmarks)

        doc_kind = analyzer.classify_document(pages)
        row = storage.get_document(self.conn, self.doc_id) or {}
        fields: dict[str, Any] = {
            "page_count": int(meta.page_count),
            "doc_kind": doc_kind,
            "is_encrypted": bool(meta.is_encrypted),
            "source_sha256": analyzer.pdf_sha256(pdf),
        }
        # cfg > 已有 DB 值 > PDF 元数据（build_epub 按同一优先级取标题）
        if not row.get("title"):
            fields["title"] = cfg.title or meta.title or pdf.stem
        if not row.get("author"):
            fields["author"] = cfg.author or meta.author
        if not row.get("language"):
            fields["language"] = cfg.language or meta.language
        storage.update_document(self.conn, self.doc_id, **fields)

        total = len(pages)
        if total:
            for done in range(min(20, total), total, 20):
                models.emit_progress("analyze", done, total, msg=f"已分析 {done}/{total} 页")
            models.emit_progress("analyze", total, total, msg=f"已分析 {total}/{total} 页")

        by_kind: dict[str, int] = {}
        for p in pages:
            by_kind[p.page_kind] = by_kind.get(p.page_kind, 0) + 1
        models.emit_log(
            f"分析完成：{total} 页（{doc_kind}），页面类型 "
            f"{json.dumps(by_kind, ensure_ascii=False, sort_keys=True)}，"
            f"书签 {len(meta.bookmarks)} 条，语言 {meta.language or '未知'}", "info")
        if meta.is_encrypted:  # 防御：理论上 open_pdf 早就拦下了
            raise RuntimeError("PDF 已加密，本工具不解密（DESIGN §7.1）")

    # -- stage: extract -----------------------------------------------------

    def _st_extract(self) -> None:
        """文字层提取 —— 现在带**页级解析器路由**（parser_router）。

        * 路由只吃 analyzer 信号（page_kind/has_images/历史 order_confidence）。
        * pymupdf4llm 是可靠文字层页的**选中后端**：与原生文字层做双向覆盖率
          校验，clean ⇒ 给规范化原生块打溯源/置信度标注（逐字符 = 文件文字层，
          几何/阅读顺序不变 —— 既有契约测试钉死了这个等价性）；不干净 ⇒ 原生块
          不打标 + anomaly。显式 parser_backend=pymupdf4llm/docling 才整体采用
          解析器块（同样要先过覆盖率校验）。
        * docling 缺席 → 降级 + anomaly，绝不因此失败（任务口径）。
        * 降级只产生警告，**永不**置 awaiting_review / 暂停（auto 档口径）。
        """
        pdf = self._source_pdf()
        pages = self._pages()
        cfg = self.cfg
        targets = [p for p in pages if p.page_kind in ("text", "mixed")]
        skipped = 0
        resumed = 0
        ocr_routed = 0
        profile_anomalies: list[dict] = []
        for p in pages:
            if p.page_kind in ("text", "mixed"):
                continue
            # 无文字层（scanned/empty）：本阶段无事可做，明确记一笔
            storage.upsert_page_state(self.conn, self.doc_id, p.page_number,
                                      extract_state="skipped")
            skipped += 1
            if p.page_kind == "scanned":
                if cfg.processing_profile == "text":
                    profile_anomalies.append(page_parsers.make_anomaly(
                        p.page_number, "profile_text_omits_scanned_page",
                        severity="warning", chosen_backend="none",
                        suggested_action="该页是扫描页，processing_profile=text 不做 OCR；"
                                         "如需识别请改用 auto/scan 档"))
                else:
                    ocr_routed += 1    # scanned 页交给现有 OCR 阶段
            elif (p.page_kind == "empty" and p.has_images
                  and cfg.processing_profile == "scan"):
                ocr_routed += 1        # scan 档：带图空页也纳入 OCR 目标

        # ★ 页级断点：extract_state=done 的页**不重复提取**。文字层块按
        #   INSERT OR IGNORE 落库、块 id 与解析器产物一一对应 —— 换解析器重跑
        #   时强行重插会得到「两套块并存」（新 id 不冲突、旧 id 不重算 → 正文翻倍）。
        #   已提取过的页视作完成，与 OCR 阶段的页级断点同一口径。
        pending: list[models.PageInfo] = []
        for p in targets:
            state = storage.get_page_state(self.conn, self.doc_id, p.page_number) or {}
            if state.get("extract_state") == "done":
                resumed += 1
                models.emit_page(p.page_number, "extract_skipped",
                                 blocks=int(state.get("block_count") or 0),
                                 chars=int(state.get("char_count") or 0))
                continue
            pending.append(p)

        router = parser_router.ParserRouter(cfg, page_parsers.availability(cfg))
        decisions = {p.page_number: router.route_extract_page(p) for p in pending}
        primary = [p.page_number for p in pending
                   if decisions[p.page_number].backend == "pymupdf4llm"]
        docling_pages = [p for p in pending
                         if decisions[p.page_number].backend == "docling"]
        if docling_pages:
            models.emit_log(
                f"{len(docling_pages)} 页路由到 docling（本地结构化解析，逐页执行）", "info")

        native_cache: dict[int, list] = {}

        def _native_blocks(pn: int) -> list:
            got = native_cache.get(pn)
            if got is None:
                got = extractor.extract_page_blocks(pdf, pn)
                native_cache[pn] = got
            return got

        parser_pages: dict[int, Any] = {}
        if primary:
            with analyzer.document(pdf) as doc:
                native_texts = {}
                for pn in primary:
                    try:
                        native_texts[pn] = doc[pn].get_text("text") or ""
                    except Exception as exc:  # noqa: BLE001 - 坏页基准为空 → 必然回退
                        models.emit_log(f"第 {pn + 1} 页原生文字层读取失败：{exc}", "warn")
                        native_texts[pn] = ""
            parser_pages = page_parsers.parse_pages_with_pymupdf4llm(pdf, primary, native_texts)

        counts: dict[str, int] = {}
        fallbacks: list[dict] = []
        anomalies: list[dict] = list(profile_anomalies)
        report_warnings: list[str] = []
        visual_pages: dict[int, int] = {}
        coverage_samples: list[float] = []   # 每页文字覆盖（原生路径 = 1.0，精确）
        record_visual = cfg.visual_mode in ("images", "structured")

        total = len(targets)
        pending_set = {p.page_number for p in pending}
        added = 0
        for i, p in enumerate(targets, start=1):
            if p.page_number not in pending_set:
                models.emit_progress("extract", i, total, msg=f"第 {p.page_number + 1} 页（已完成）")
                continue
            decision = decisions[p.page_number]
            used = decision.backend
            confidence = 1.0
            blocks: list = []
            try:
                if decision.backend == "pymupdf4llm":
                    native = _native_blocks(p.page_number)
                    pp = parser_pages.get(p.page_number)
                    if pp is not None and pp.clean:
                        # ★ auto 档：规范化产物仍是**原生文字层块**（逐字符 = 文件里的
                        #   文字层，几何/阅读顺序不变），pymupdf4llm 以「选中后端」身份
                        #   提供路由判定 + 校验 + 溯源/置信度标注。只有**显式**
                        #   parser_backend=pymupdf4llm 才整体采用解析器块。
                        if cfg.parser_backend == "pymupdf4llm":
                            blocks = pp.blocks
                        else:
                            blocks = native
                            for b in blocks:
                                b.parser = "pymupdf4llm"
                                b.parser_confidence = pp.confidence
                        used = "pymupdf4llm"
                        confidence = float(pp.confidence or 1.0)
                        if pp.coverage is not None:
                            coverage_samples.append(float(pp.coverage))
                    else:  # 映射不干净/解析失败 → 整页保留原生块（不打溯源标）
                        blocks = native
                        used = "legacy"
                        reason = (pp.warnings[0] if pp and pp.warnings
                                  else "pymupdf4llm 不可用")
                        fallbacks.append({"page": p.page_number, "from": "pymupdf4llm",
                                          "to": "legacy", "reason": reason})
                        anomalies.append(page_parsers.make_anomaly(
                            p.page_number,
                            "pymupdf4llm_mapping_unclean"
                            if pp is not None and pp.coverage is not None and pp.blocks
                            else "pymupdf4llm_failed",
                            chosen_backend="legacy",
                            confidence=(pp.coverage if pp is not None else None),
                            suggested_action="已整页回退原生文字层块（几何/阅读顺序保留）；"
                                             "原文与阅读顺序不受影响"))
                elif decision.backend == "docling":
                    native = _native_blocks(p.page_number)
                    pp = page_parsers.parse_page_with_docling(
                        pdf, p.page_number, page_height_hint=float(p.height or 0.0))
                    if pp.clean:
                        if cfg.parser_backend == "docling":
                            blocks = pp.blocks        # 显式点名：整体采用结构化块
                        else:                          # auto/layout/structured：标注原生块
                            blocks = native
                            for b in blocks:
                                b.parser = "docling"
                                b.parser_confidence = pp.confidence
                        used = "docling"
                        confidence = float(pp.confidence or 1.0)
                        if pp.coverage is not None:
                            coverage_samples.append(float(pp.coverage))
                    else:
                        blocks = native
                        used = "legacy"
                        fallbacks.append({"page": p.page_number, "from": "docling",
                                          "to": "legacy",
                                          "reason": pp.warnings[0] if pp.warnings else "docling 解析不干净"})
                        anomalies.append(page_parsers.make_anomaly(
                            p.page_number, "docling_parse_degraded",
                            chosen_backend="legacy",
                            confidence=(pp.coverage if pp is not None else None),
                            suggested_action="docling 结果未通过文字保真校验，已回退原生块"))
                else:
                    blocks = _native_blocks(p.page_number)
                if used == "legacy":
                    coverage_samples.append(1.0)   # 原生文字层是精确基准
                if decision.degraded:
                    if decision.wanted_backend == "docling":
                        anomalies.append(page_parsers.make_anomaly(
                            p.page_number, "docling_unavailable_degrade",
                            chosen_backend=used,
                            suggested_action=router.docling_unavailable_reason()))
                    else:  # auto 档 pymupdf4llm 缺席 → 原生路径是正常基线，info 即可
                        anomalies.append(page_parsers.make_anomaly(
                            p.page_number, "pymupdf4llm_unavailable_native_used",
                            severity="info", chosen_backend="legacy",
                            suggested_action="安装 pymupdf4llm（pip install -r requirements-pdf.txt）"
                                             "后 auto 档将优先使用它解析可靠文字层页"))
            except Exception as exc:  # noqa: BLE001 - 单页失败不拖垮整本书
                blocks = []
                used = "legacy"
                anomalies.append(page_parsers.make_anomaly(
                    p.page_number, "extract_failed", severity="error",
                    chosen_backend="none",
                    suggested_action=f"该页提取异常已跳过：{exc}；可用校正/重跑补齐"))
                models.emit_log(f"第 {p.page_number + 1} 页提取失败（保留其余页面）：{exc}", "warn")
            counts[used] = counts.get(used, 0) + 1
            added += storage.insert_blocks(self.conn, blocks, self.doc_id)
            # char_count 的定义全书统一为「库里这一页块文本长度之和」——OCR 页只有
            # 这个口径，混用两种口径会让 QC 的每页字符数统计失真（见交付说明 CCR）
            chars = sum(len(b.original_text) for b in blocks)
            storage.upsert_page_state(
                self.conn, self.doc_id, p.page_number,
                extract_state="done",
                char_count=chars,
                block_count=len(blocks))
            models.emit_progress("extract", i, total, msg=f"第 {p.page_number + 1} 页")
            models.emit_page(p.page_number, "extracted", blocks=len(blocks),
                             confidence=round(float(confidence), 4), chars=chars)
            native_cache.pop(p.page_number, None)  # 已落库，释放内存

        # ★ 解析报告：一次运行一个 parse 事件（run.jsonl + /api/doc/parse_info）
        if record_visual:
            # visual_mode=images/structured：只**如实登记**图像区域数量
            # （pipeline 支持的披露面）；不造任何视觉文本块（truthful 口径）
            try:
                with analyzer.document(pdf) as doc:
                    for p in targets:
                        try:
                            rects = extractor.page_image_rects(doc[p.page_number])
                        except Exception:  # noqa: BLE001 - 披露是尽力而为
                            continue
                        if rects:
                            visual_pages[p.page_number] = len(rects)
            except Exception as exc:  # noqa: BLE001
                models.emit_log(f"visual_mode 图像登记失败（不影响正文）：{exc}", "warn")
        counts["ocr_routed"] = ocr_routed
        counts["skipped_no_text"] = skipped
        counts["resumed"] = resumed
        coverage_avg = (round(sum(coverage_samples) / len(coverage_samples), 4)
                        if coverage_samples else None)
        report: dict[str, Any] = {
            "processing_profile": cfg.processing_profile,
            "parser_backend": cfg.parser_backend,
            "visual_mode": cfg.visual_mode,
            "coverage": coverage_avg,
            "counts": counts,
            "fallbacks": fallbacks[:100],
            "warnings": report_warnings[:100],
            "anomalies": anomalies[:500],
        }
        if record_visual:
            report["visual"] = {
                "mode": cfg.visual_mode,
                "pages_with_images": len(visual_pages),
                "image_regions": int(sum(visual_pages.values())),
            }
        self.parse_report = report
        # ★ 协议纪律：事件名集合是冻结契约（现有测试/消费者按白名单解析），
        #   解析报告以**附加键**挂到 result 事件上（job_manager 只读 outputs，不冲突）。
        routed_summary = {k: v for k, v in sorted(counts.items()) if v}
        models.emit_log(f"文字层提取完成：{total} 页（新增 {added} 块，断点续用 {resumed} 页，"
                        f"跳过 {skipped} 页，OCR 路由 {ocr_routed} 页）"
                        f"——解析器用量 {json.dumps(routed_summary, ensure_ascii=False)}",
                        "info")
        if fallbacks:
            self._warn(f"{len(fallbacks)} 页解析降级回退原生文字层块"
                       f"（映射不干净或解析器不可用；原文完整保留）")

    # -- stage: layout ------------------------------------------------------

    def _st_layout(self) -> None:
        pages = self._pages()
        done = 0
        two_col = 0
        for i, p in enumerate(pages, start=1):
            blocks = self._page_blocks(p.page_number)
            if blocks:
                layout = self._layout_for(p, blocks)
                if layout.columns > 1:
                    two_col += 1
            done += 1
            models.emit_progress("layout", i, len(pages), msg=f"第 {p.page_number + 1} 页")
        models.emit_log(f"版面分析完成：{done} 页，其中 {two_col} 页判为多栏", "info")

    # -- stage: ocr ---------------------------------------------------------

    def _st_ocr(self) -> Optional[str]:
        cfg = self.cfg
        ocr_engine = lazy_layer("ocr_engine")  # 阶段 2 交付
        if ocr_engine is None:
            models.emit_log("OCR 层尚未实现（阶段 2），已跳过 OCR 阶段；"
                            "有文字层的页面不受影响", "warn")
            return DEFERRED
        pdf = self._source_pdf()
        engine_cfg = cfg
        if cfg.processing_profile == "scan" and cfg.ocr == "off":
            # scan 档口径：「这是扫描件，要走现有 OCR」——显式覆盖 --ocr off
            # （只改引擎选择，不改任何缓存/断点键；用户可见的警告必须给出）
            models.emit_log("processing_profile=scan：忽略 --ocr off，"
                            "按 auto 引擎识别无文字层页面", "warn")
            engine_cfg = type("_EngineCfgShim", (), {
                "ocr": "auto", "tesseract_cmd": cfg.tesseract_cmd})()
        try:
            engine = ocr_engine.get_engine(engine_cfg)
        except (ImportError, RuntimeError, AttributeError) as exc:
            models.emit_log(f"OCR 引擎不可用，已跳过 OCR 阶段：{exc}", "warn")
            return DEFERRED
        if engine is None:
            models.emit_log("未找到可用 OCR 引擎，已跳过 OCR 阶段（文字层页面仍可出书）", "warn")
            return DEFERRED

        cache = None
        ocr_cache = lazy_layer("ocr_cache")    # 缓存是可选增强：缺模块就用直接识别
        if ocr_cache is not None:
            try:
                cache = ocr_cache.OcrCache(cfg.ocr_cache_dir(),
                                           pdf_sha256_prefix=analyzer.pdf_sha256(pdf)[:16])
            except Exception as exc:
                logger.warning("OCR 缓存不可用：%s", exc)
                cache = None

        pages = self._pages()
        if cfg.ocr == "force":
            targets = pages
        else:
            # 页级路由（parser_router）：auto 档 OCR 只用于 scanned/no-text 页；
            # scan 档把带图空页也纳入目标。
            targets, _target_reason = parser_router.ParserRouter(cfg).route_ocr_targets(
                pages, cfg.ocr)
        total = len(targets)
        name = str(getattr(engine, "name", "") or "")
        # rapidocr 用「chinese+english」这类语言名；tesseract 与 fitz 的
        # get_textpage_ocr 都要「chi_sim+eng」形式（CONTRACT C 段），传错会整页失败。
        lang = (cfg.tesseract_lang if name in ("tesseract", "pymupdf") else cfg.ocr_lang)
        ok = 0
        cached = 0
        resumed = 0
        for i, p in enumerate(targets, start=1):
            try:
                state = storage.get_page_state(self.conn, self.doc_id, p.page_number) or {}
                # 页级断点：同引擎+同 dpi+同语言已经识别过的页直接跳过。
                # （重跑整阶段时若不然，OCR 块会按新 id 再插一遍 → 正文整段翻倍）
                if (state.get("ocr_state") == "done"
                        and state.get("ocr_engine") == name
                        and int(state.get("ocr_dpi") or 0) == int(cfg.ocr_dpi)
                        and str(state.get("ocr_lang") or "") == lang):
                    resumed += 1
                    models.emit_page(p.page_number, "ocr_skipped",
                                     blocks=int(state.get("block_count") or 0),
                                     chars=int(state.get("char_count") or 0))
                    models.emit_progress("ocr", i, total, msg=f"第 {p.page_number + 1} 页（已完成）")
                    continue
                storage.upsert_page_state(self.conn, self.doc_id, p.page_number,
                                          ocr_state="running")
                # mixed 页只 OCR「图像未被文字覆盖」的区域（DESIGN §7.2）
                clips: list[Optional[tuple[float, float, float, float]]] = [None]
                if p.page_kind == "mixed" and cfg.ocr != "force":
                    regions = [tuple(float(x) for x in r)
                               for r in extractor.textless_regions(pdf, p.page_number)]
                    clips = regions or []
                # 页面级缓存（要求 #10）：命中就不识别；一次命中=整页，避免多区域
                # 复用同一个 key 把同一段文字读好几遍
                hit = cache.get(p.page_number, name, cfg.ocr_dpi, lang) if cache else None
                if hit is not None:
                    blocks = list(hit)
                    cached += 1
                else:
                    blocks = []
                    for clip in clips:
                        blocks.extend(engine.ocr_page(pdf, p.page_number, dpi=cfg.ocr_dpi,
                                                      lang=lang, clip=clip))
                    # ★ R20（CCR-C3 裁定）：**空结果也要缓存**。空白页/纯图页识别出 0 块
                    #   是「已经识别过了」，不是「没做」；不缓存的话每轮续跑都要为这些页
                    #   白付一次 OCR（150dpi 下约 2s/页，一本插图多的书能白烧好几分钟）。
                    #   OcrCache.get 命中零块返回 []（不是 None），语义已经对齐。
                    if cache is not None:
                        cache.put(p.page_number, name, cfg.ocr_dpi, lang, blocks)
                blocks = self._renumber_blocks(p.page_number, blocks)
                storage.insert_blocks(self.conn, blocks, self.doc_id)
                confs = [b.confidence for b in blocks if b.confidence is not None]
                avg = round(sum(confs) / len(confs), 4) if confs else None
                chars = sum(len(b.original_text) for b in blocks)
                # 页统计一律按「库里这一页现在有什么」重算，重跑不会翻倍
                on_page = self._page_blocks(p.page_number)
                state = storage.get_page_state(self.conn, self.doc_id, p.page_number) or {}
                storage.upsert_page_state(
                    self.conn, self.doc_id, p.page_number,
                    ocr_state="done", ocr_engine=name, ocr_dpi=cfg.ocr_dpi,
                    ocr_lang=lang, ocr_attempts=int(state.get("ocr_attempts") or 0) + 1,
                    block_count=len(on_page),
                    char_count=sum(len(b.original_text) for b in on_page))
                ok += 1
                models.emit_page(p.page_number, "ocr_done", blocks=len(blocks),
                                 confidence=avg, needs_review=bool(avg is not None and avg < 0.6),
                                 chars=chars)
            except Exception as exc:
                # 单页失败不拖垮整本书：原文不可变，缺的页在 QC/校正环节暴露
                storage.upsert_page_state(self.conn, self.doc_id, p.page_number,
                                          ocr_state="failed")
                models.emit_log(f"第 {p.page_number + 1} 页 OCR 失败（保留其余页面）：{exc}", "warn")
            models.emit_progress("ocr", i, total, msg=f"第 {p.page_number + 1} 页")
        models.emit_log(
            f"OCR 完成：新识别 {ok} 页 / 目标 {total} 页（引擎 {name or '?'}，"
            f"缓存命中 {cached} 页，断点跳过 {resumed} 页）", "info")
        if ok + resumed == 0 and total:
            self._warn(f"{total} 页需要 OCR，但一页都没成功识别，正文可能缺页")
        return None

    def _renumber_blocks(self, page_number: int,
                         blocks: list[models.TextBlock]) -> list[models.TextBlock]:
        """Give OCR blocks ids that neither collide with, nor duplicate, existing ones.

        基数取「这一页**文字层**块的个数」而不是「已有最大序号 + 1」：
        文字层块永不变（要求 #5），所以同一页重跑 OCR 会得到**完全相同**的 id，
        ``INSERT OR IGNORE`` 才能真正把重复挡在门外。若按最大序号续编，重跑一次
        就多出一批 ``b011/b012…``，主键不冲突 → 同一段文字在库里出现两遍、
        成书正文整段翻倍（评审实测复现）。
        """
        existing = self._page_blocks(page_number)
        used = sum(1 for b in existing if b.source_type == "textlayer")
        ordered = sorted(blocks, key=lambda b: (
            (b.bbox[1] if b.bbox else 0.0), (b.bbox[0] if b.bbox else 0.0)))
        for b in ordered:
            b.page_number = int(page_number)
            b.block_id = models.TextBlock.make_block_id(page_number, used)
            used += 1
        return ordered

    # -- stage: order -------------------------------------------------------

    def _st_order(self) -> None:
        cfg = self.cfg
        pages = self._pages()
        # header/footer 判定要看**全书**的块（跨页重复率），所以先一次性读进内存
        blocks_by_page = {p.page_number: self._page_blocks(p.page_number) for p in pages}
        per_page = [blocks_by_page[p.page_number] for p in pages]
        heights = [float(p.height or 0.0) for p in pages]

        kwargs: dict[str, Any] = {}
        if any(h > 0 for h in heights):
            kwargs["page_heights"] = heights      # ★ R3：不传会把正文误判成页脚
        else:
            models.emit_log("页高未知（DB 无几何且未重开 PDF），页眉页脚改用块底估算", "warn")
        headers, footers = header_footer.detect_header_footer(
            per_page, min_ratio=cfg.min_header_footer_ratio, **kwargs)

        total = len(pages)
        flagged = 0
        tagged: dict[str, int] = {}
        # caption 判据需要图像矩形（R16）；只在有图的页上开一次 PDF
        image_rects = self._page_image_rects(pages)
        superseded = 0
        for i, p in enumerate(pages, start=1):
            blocks = blocks_by_page[p.page_number]
            if not blocks:
                continue
            layout = self._layout_for(p, blocks)
            reading_order.assign_order(blocks, layout)
            header_footer.classify_block_kinds(
                blocks, p, headers, footers,
                image_rects=image_rects.get(p.page_number))
            confidence = reading_order.order_confidence(blocks, layout)
            needs = bool(reading_order.needs_review(confidence))
            superseded += self._supersede_textlayer(blocks)
            for b in blocks:
                tagged[b.block_kind] = tagged.get(b.block_kind, 0) + 1
            # ★ R14：一页一个事务（逐块调用在长文档上是 N 次 BEGIN/COMMIT）。
            #   这是唯一的 ocr_blocks UPDATE 入口，original_text 不在可写列里（要求 #5）
            storage.update_block_layout_bulk(
                self.conn, self.doc_id, p.page_number,
                [(b.block_id, b.order_index, b.block_kind) for b in blocks])
            storage.upsert_page_state(self.conn, self.doc_id, p.page_number,
                                      order_confidence=float(confidence),
                                      needs_review=needs)
            flagged += 1 if needs else 0
            models.emit_page(p.page_number, "ordered", blocks=len(blocks),
                             confidence=float(confidence), needs_review=needs,
                             chars=sum(len(b.original_text) for b in blocks))
            models.emit_progress("order", i, total, msg=f"第 {p.page_number + 1} 页")
        if superseded:
            models.emit_log(
                f"--ocr force：{superseded} 个文字层块已标注为 superseded（被 OCR 取代，"
                "原文仍完整保留在库中，不进正文）", "info")
        models.emit_log(
            f"阅读顺序与页眉页脚完成：页眉模式 {len(headers)} 个、页脚模式 {len(footers)} 个，"
            f"块分类 {json.dumps(tagged, ensure_ascii=False, sort_keys=True)}，"
            f"待人工检查 {flagged} 页", "info")

    # -- stage: chapters ----------------------------------------------------

    def _st_chapters(self) -> None:
        cfg = self.cfg
        # ★ R10：只走 ebook_builder 的两个入口 —— 自己调 chapter_detector.build_chapters
        #   会漏掉 DB 书签快照与同一份段落反推的页→段落映射（R6/R7）。
        para_anchors = ebook_builder.paragraphs_from_db(
            self.conn, self.doc_id, join=cfg.join_lines, stitch=cfg.stitch_paragraphs)
        chapters = ebook_builder.chapters_from_db(
            self.conn, self.doc_id, para_anchors, mode=cfg.chapters)
        storage.replace_chapters(self.conn, self.doc_id, chapters)
        self.chapters = chapters
        sources = sorted({c.source for c in chapters}) or ["none"]
        label = sources[0] if len(sources) == 1 else "/".join(sources)
        models.emit_log(f"章节来源：{label}，共 {len(chapters)} 章 / {len(para_anchors)} 段", "info")

    # -- stage: proofread ---------------------------------------------------

    def _st_proofread(self) -> Optional[str]:
        proofread_llm = lazy_layer("proofread_llm")   # 阶段 3 交付
        if proofread_llm is None:
            models.emit_log("LLM 校对层尚未实现（阶段 3），已跳过校对阶段", "warn")
            return DEFERRED
        try:
            stats = proofread_llm.proofread_blocks(self.conn, self.cfg, self.doc_id)
        except (ImportError, RuntimeError, AttributeError) as exc:
            # 不写 checkpoint：配了校对却跑不通，下次 resume 应当重试
            self._warn(f"LLM 校对不可用，已跳过：{exc}")
            return DEFERRED
        models.emit_log(
            f"LLM 校对完成：{stats.get('batches', 0)} 批，"
            f"改动 {stats.get('changed', 0)} 段，失败 {stats.get('failed_batches', 0)} 批", "info")
        if stats.get("failed_batches"):
            self._warn(f"LLM 校对有 {stats.get('failed_batches')} 批解析失败，已保留原文")

    # -- stage: epub --------------------------------------------------------

    def _ensure_cover(self) -> None:
        """cover.py writes ``<workdir>/cover.jpg|png`` — exactly what build_epub
        probes (缺陷 2), so the only thing to get right is the workdir argument."""
        workdir = self.cfg.resolved_workdir()
        if any((workdir / name).is_file() for name in _COVER_NAMES):
            return  # 已有封面（from_review/续跑不必重开 PDF）
        if not set(self.cfg.formats) & set(_BUILD_FORMATS):
            return
        try:
            pdf = self._source_pdf()
        except Exception as exc:
            models.emit_log(f"封面：定位源 PDF 失败，跳过（{exc}）", "warn")
            return
        try:
            got = cover.extract_cover(pdf, workdir)
        except Exception as exc:
            models.emit_log(f"封面提取失败（跳过，不影响成书）：{exc}", "warn")
            return
        if got is None:
            models.emit_log("未提取到封面，EPUB 将不含封面页", "warn")
        else:
            models.emit_log(f"封面已就绪：{got}", "info")

    def _output_basename(self) -> str:
        row = storage.get_document(self.conn, self.doc_id) or {}
        raw = (self.cfg.title or row.get("title")
               or (Path(str(self.cfg.pdf)).stem if self.cfg.pdf else "")
               or self.doc_id)
        return _safe_name(str(raw))

    def _st_epub(self) -> None:
        cfg = self.cfg
        fmts = set(cfg.formats)
        out_dir = cfg.resolved_output_dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        base = self._output_basename()

        if fmts & {"epub", *_CONVERSION_FORMATS}:
            self._ensure_cover()
            # self.chapters 为 None（--stage epub / --from-review 只跑建书）→
            # build_epub 走 _chapters_preferring_rows：有 source='manual' 就沿用人工章节，
            # 否则尊重本次的 cfg.chapters 显式模式重算（R15）。
            path = ebook_builder.build_epub(
                self.conn, cfg, self.doc_id, out_dir / f"{base}.epub",
                chapters=self.chapters)
            self._record_output("epub", path)
        if "txt" in fmts:
            # ★ R5/R15：TXT 必须与 EPUB 用同一套 join/stitch/chapters，否则同一本书
            #   的两个产物分段不一致（--chapters none 之类还会分出不同的章）。
            path = ebook_builder.build_txt(
                self.conn, self.doc_id, out_dir / f"{base}.txt",
                join=cfg.join_lines, stitch=cfg.stitch_paragraphs,
                mode=cfg.chapters, chapters=self.chapters)
            self._record_output("txt", path)

    # -- stage: convert -----------------------------------------------------

    def _st_convert(self) -> Optional[str]:
        cfg = self.cfg
        targets = [f for f in cfg.formats if f in _CONVERSION_FORMATS]
        calibre_adapter = lazy_layer("calibre_adapter")   # 阶段 4 交付
        if calibre_adapter is None:
            self._warn("Calibre 适配层尚未实现（阶段 4），未输出 "
                       + "/".join(targets) + "；已输出 EPUB")
            return DEFERRED
        epubs = [r for r in storage.list_outputs(self.conn, self.doc_id)
                 if r["fmt"] == "epub" and Path(str(r["path"])).is_file()]
        if not epubs:
            self._warn("没有可转换的 EPUB，跳过 azw3/mobi 转换")
            return DEFERRED
        try:
            outputs, warnings = calibre_adapter.convert_document(
                self.conn, cfg, self.doc_id, targets)
        except Exception as exc:  # 转换失败不影响已产出的 EPUB（要求 #11）
            self._warn(f"Calibre 转换失败（EPUB 仍可用）：{exc}")
            return DEFERRED
        for w in warnings or []:
            self._warn(str(w))
        for row in outputs or []:
            fmt = str(row.get("format") or row.get("fmt") or "")
            path = str(row.get("path") or "")
            if not fmt or not path:
                continue
            storage.record_output(self.conn, document_id=self.doc_id, fmt=fmt, path=path,
                                  size_bytes=row.get("size") or row.get("size_bytes"),
                                  sha256=row.get("sha256"))
            self.produced.add(fmt)
            models.emit_log(f"已输出 {fmt}：{path}", "info")
        missing = set(targets) - set(self.produced)
        if missing:
            self._warn(f"未产出 {sorted(missing)}（多半是没找到 Calibre ebook-convert）；"
                      "EPUB 已保留，安装 Calibre 或设置 MOL_EBOOK_CONVERT 后可再导")
        # ★ CCR-F2：一个目标格式都没产出（典型：Calibre 缺失）⇒ 本阶段「没做成」，
        #   返回 DEFERRED 不落 convert.done。否则装好 Calibre 后 --resume 会因 checkpoint
        #   命中而永久跳过 convert，azw3 再也补不出来（实测必须 --no-resume 才行）。
        #   只在「零产出」时 defer：部分成功（mobi 成了、azw3 挂了）仍落 checkpoint，
        #   避免 resume 重复转换已成功的格式。退出码仍由 _finish 按 missing 判 2。
        if targets and not (set(targets) & self.produced):
            return DEFERRED

    # -- stage: qc ----------------------------------------------------------

    def _st_qc(self) -> Optional[str]:
        quality_checker = lazy_layer("quality_checker")   # 阶段 2/5 交付
        if quality_checker is None:
            models.emit_log("质量检查层尚未实现（阶段 2 起接入），跳过 qc 阶段", "info")
            return DEFERRED
        try:
            report = quality_checker.check_document(self.conn, self.cfg, self.doc_id)
        except Exception as exc:
            self._warn(f"质量检查失败（不影响产物）：{exc}")
            return DEFERRED
        storage.save_qc(self.conn, self.doc_id, report)
        models.emit_qc(report)
        if report.verdict == "fail":
            self._warn(f"质量检查判定 fail：{'；'.join(report.errors[:3])}")
        elif report.verdict != "pass":
            self._warn(f"质量检查判定 warn：{'；'.join(report.warnings[:3])}")

    # -- halting / finishing ------------------------------------------------

    def _emit_result_event(self) -> None:
        """result 事件（解析报告存在时作为附加键 ``parse`` 挂载）。"""
        if self.parse_report is not None:
            models.emit_result(self._outputs_payload(), parse=self.parse_report)
        else:
            models.emit_result(self._outputs_payload())

    def _halt_for_review(self) -> int:
        flagged = storage.list_page_states(self.conn, self.doc_id,
                                           filter="needs_review", limit=None)
        models.emit_await_review(
            "分析与章节已就绪，等待人工校正；校正后用 --from-review 建书"
            "（或 WebUI 的「导出」按钮）", pages_flagged=len(flagged))
        storage.set_document_state(self.conn, self.doc_id, "awaiting_review",
                                   stage="chapters")
        self._emit_result_event()
        self._close_job(0, "awaiting_review")
        return 0

    def _finish(self) -> int:
        cfg = self.cfg
        review_needed = storage.list_page_states(self.conn, self.doc_id,
                                                 filter="needs_review", limit=None)
        if review_needed:
            self._warn(f"存在 {len(review_needed)} 页阅读顺序置信度偏低，已标记待人工检查")
        outputs = self._outputs_payload()
        if storage.block_count(self.conn, self.doc_id) == 0:
            # 纯扫描件 + --ocr off、或跳过了分析类阶段：书是空的，但必须照常产出并说清原因
            self._warn("库中没有任何识别文本，产物只含占位章节"
                       "（纯扫描件请去掉 --ocr off；续跑请确认 --doc-id 指向已分析过的文档）")
        # 「要了却没拿到」才是部分失败（退出码 2）；needs_review 只是警告，不降级退出码
        missing = sorted(set(cfg.formats) - {o["format"] for o in outputs})
        if missing:
            self._warn(f"要求的格式未产出：{missing}")
        state = "completed_with_warnings" if self.warnings else "completed"
        storage.set_document_state(self.conn, self.doc_id, state,
                                   stage=cfg.stage if cfg.stage else "qc")
        self._emit_result_event()
        if not outputs:
            models.emit_log("本次运行没有产出任何文件", "error")
            self._close_job(2, state)
            return 2
        exit_code = 2 if missing else 0
        self._close_job(exit_code, state)
        return exit_code

    # -- interruption -------------------------------------------------------

    def on_sigint(self, signum: int, frame: Any) -> None:  # noqa: ARG002
        """SIGINT: flag the interruption and unwind; **never mark the stage done**.

        Only ``<stage>.interrupted`` is written (by :meth:`finish_interrupt`) —
        the cut-short stage re-runs on ``--resume``, which is safe because
        per-page state lives in ``page_states`` and blocks are INSERT OR IGNORE
        (OCR 阶段另有页级 ocr_state 断点，见 :meth:`_st_ocr`)。
        """
        stage = self.current_stage or ""
        if self.interrupted:  # 第二次 Ctrl-C：不再收尾，立刻走
            raise SystemExit(130)
        self.interrupted = True
        self.interrupted_stage = stage
        # ★ 处理函数里**不碰 DB、不 emit**：信号是在字节码间隙执行的，此刻很可能
        # 正停在某个 _transaction 体内（set_page_states_bulk 把整本书包在一个事务里）。
        # 在这里写「stopped」会因为 conn.in_transaction 而**加入那个被打断的事务**，
        # 随后 SystemExit 穿过 with → ROLLBACK，终态与 finish_job 一起被回滚，
        # documents.state 永远停在 running（实测复现过）。收尾挪到 finish_interrupt()，
        # 由 run() 在事务展开完毕之后调用。emit 同理：print 是两次 write（正文/换行），
        # handler 里插一笔会写出「半行 JSON + 新事件」破坏协议。
        raise SystemExit(130)

    def finish_interrupt(self) -> int:
        """被打断后的收尾（此时事务已全部回滚，写库是独立提交的）。"""
        stage = self.interrupted_stage or self.current_stage or ""
        try:
            if stage:
                marker = self.cfg.checkpoint_dir() / f"{stage}.interrupted"
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_text(json.dumps({
                    "stage": stage, "interrupted_at": time.time(),
                    "pid": os.getpid()}, ensure_ascii=False), encoding="utf-8")
                # 被打断的阶段没做完：清掉它的 done/指纹，resume 会重跑这一步
                self._drop_checkpoint(stage)
            models.emit_log("收到中断信号，已保存进度，可用 --resume 继续", "warn")
            storage.set_document_state(self.conn, self.doc_id, "stopped",
                                       stage=stage or None)
        except Exception as exc:  # pragma: no cover - 收尾失败也要退出
            logger.warning("中断收尾失败：%s", exc)
        self._close_job(130, "stopped")
        return 130

    def finish_failure(self, exc: BaseException) -> int:
        """阶段抛异常：发 fatal 事件 + 落 failed 终态（都在 tee 内，进 run.jsonl）。"""
        stage = self.current_stage
        msg = str(exc).strip() or type(exc).__name__
        logger.exception("流水线在阶段 %s 失败", stage)
        models.emit_fatal(msg, stage=stage)
        with contextlib.suppress(Exception):
            storage.set_document_state(self.conn, self.doc_id, "failed",
                                       stage=stage, error=msg)
        self._close_job(1, "failed")
        return 1


def _pdf_errors(cfg: DocConfig) -> list[str]:
    """The PDF-related subset of ``DocConfig.validate()`` messages.

    镜像 config.py 里的三条判定（不改那个模块）。编排层要单独认出它们，
    因为 ``--stage epub`` / ``--doc-id`` 续跑时根本不需要重开 PDF：书签、页面
    几何、块文本都已经在库里（R7/R8 落的就是为这个）。
    """
    if cfg.from_review:
        return []
    if not cfg.pdf:
        return ["未指定输入 PDF 文件（pdf）"]
    p = Path(str(cfg.pdf))
    out: list[str] = []
    if p.suffix.lower() != ".pdf":
        out.append(f"输入文件必须是 .pdf：{cfg.pdf}")
    if not p.is_file():
        out.append(f"PDF 文件不存在：{cfg.pdf}")
    return out


def _pdf_needed(cfg: DocConfig) -> bool:
    """True when this run includes a stage that must open the PDF."""
    if cfg.from_review:
        return False
    start = models.STAGES.index(cfg.stage) if cfg.stage in models.STAGES else 0
    return bool({"analyze", "extract", "ocr"} & set(models.STAGES[start:]))


# ---------------------------------------------------------------------------
# Public entry
# ---------------------------------------------------------------------------


def run(cfg: DocConfig) -> int:
    """Execute the pipeline for *cfg*; return a process exit code.

    ``0`` ok · ``2`` partial (missing format / nothing produced) ·
    ``1`` fatal · ``130`` interrupted.
    """
    # 注意：**不能**在这里再 cfg.apply_env() 一次 —— 调用方（cli）已经按
    # 「命令行 > JSON > env」合并过，env 再无条件覆盖会让 MOL_DOC_DIR 压过 --doc-root。
    fill_env_defaults(cfg)
    errors = cfg.validate()
    if errors and not _pdf_needed(cfg):
        # 续跑/仅建书：库里数据够用，PDF 缺失只是不能重新分析，不是致命错误
        pdf_soft = set(_pdf_errors(cfg))
        hard = [e for e in errors if e not in pdf_soft]
        if not hard:
            models.emit_log(
                "本次运行不需要源 PDF（数据已在库中），未提供 PDF 不视为错误", "warn")
            errors = hard
    if errors:
        for err in errors:
            models.emit_fatal(err)
        return 1
    if not cfg.doc_id:
        cfg.doc_id = uuid.uuid4().hex
    cfg.ensure_dirs()

    try:  # DESIGN §3.2：workdir/job.json 本次运行配置快照（密钥已脱敏）
        DocConfig.from_dict(redacted_config_dict(cfg)).save(cfg.resolved_workdir() / "job.json")
    except OSError as exc:  # 快照只是排障用，写不进去不影响转换
        logger.warning("job.json 快照失败：%s", exc)

    runner: Optional[_Runner] = None
    previous_handler: Any = None
    installed = False
    exit_code = 1
    try:
        with _event_tee(cfg):
            runner = _Runner(cfg)
            try:
                existing = storage.get_document(runner.conn, cfg.doc_id)
                if existing is None:
                    if cfg.from_review:
                        models.emit_fatal(f"文档不存在，无法仅建书：doc_id={cfg.doc_id}")
                        return 1
                    storage.create_document(
                        runner.conn, doc_id=cfg.doc_id,
                        source_pdf=str(cfg.source_pdf_path()) if cfg.pdf else "",
                        workdir=str(cfg.resolved_workdir()),
                        output_dir=str(cfg.resolved_output_dir()),
                        mode=cfg.mode, title=cfg.title, author=cfg.author,
                        language=cfg.language)
                else:
                    refresh: dict[str, Any] = {"mode": cfg.mode}
                    if cfg.title:
                        refresh["title"] = cfg.title
                    if cfg.author:
                        refresh["author"] = cfg.author
                    if cfg.language:
                        refresh["language"] = cfg.language
                    storage.update_document(runner.conn, cfg.doc_id, **refresh)

                models.emit_log(
                    f"开始处理：{cfg.pdf or '(from_review)'} → doc_id={cfg.doc_id}"
                    f"（formats={cfg.formats}, ocr={cfg.ocr}, chapters={cfg.chapters}, "
                    f"mode={cfg.mode}, resume={cfg.resume}）", "info")

                try:
                    previous_handler = signal.getsignal(signal.SIGINT)
                    signal.signal(signal.SIGINT, runner.on_sigint)
                    installed = True
                except (ValueError, OSError, AttributeError) as exc:
                    logger.warning("无法注册 SIGINT 处理函数（%s），中断将直接终止进程", exc)

                # 收尾都放在 tee **之内**：fatal / 中断提示也必须进 run.jsonl（DESIGN §3.2
                # 「本次运行全部事件」），而且此时被打断的事务已经回滚完毕。
                try:
                    exit_code = runner.run()
                except SystemExit as exc:  # SIGINT handler 的 sys.exit(130)
                    exit_code = (runner.finish_interrupt() if runner.interrupted
                                 else (exc.code if isinstance(exc.code, int) else 1))
                except KeyboardInterrupt:  # pragma: no cover - handler 没装上时
                    runner.interrupted = True
                    runner.interrupted_stage = runner.current_stage
                    exit_code = runner.finish_interrupt()
                except Exception as exc:
                    exit_code = runner.finish_failure(exc)
            except Exception as exc:
                # 建文档/初始化这一段的异常也要落终态，不能静默留 pending
                exit_code = runner.finish_failure(exc)
    finally:
        if installed:
            with contextlib.suppress(Exception):
                signal.signal(signal.SIGINT, previous_handler)
        if runner is not None:
            runner.close()

    return exit_code


# ---------------------------------------------------------------------------
# Self-test entry (run: python document_processing/pipeline.py)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import argparse
    import warnings

    warnings.simplefilter("ignore")
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="# %(levelname)s %(message)s")
    root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description="document_processing 流水线自测")
    parser.add_argument("--pdf", default=str(root / "tests" / "fixtures" / "sample_text.pdf"))
    parser.add_argument("--doc-root", default="")
    parser.add_argument("--formats", default="epub")
    args = parser.parse_args()

    doc_root = args.doc_root or str(Path(tempfile.gettempdir()) / "mol-pipeline-selftest")
    demo = DocConfig(pdf=args.pdf, doc_root=doc_root,
                     formats=[f.strip() for f in args.formats.split(",") if f.strip()],
                     ocr="off")
    print(f"# pipeline.py self-test — doc_root={doc_root}", file=sys.stderr)
    sys.exit(run(demo))
