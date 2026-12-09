"""Vision task executed inside the existing document worker."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import time
from contextlib import redirect_stdout
from pathlib import Path

import httpx
import pymupdf as fitz

from book_maker import epubcheck
from book_maker.epub_validator import validate_epub
from book_maker.keep_awake import KeepAwake

from . import calibre_adapter, cover, models, storage, vlm_rebuilder, vlm_renderer, vlm_translator


def _file_hash(path: Path) -> str:
    with path.open("rb") as handle:
        digest = hashlib.sha256()
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
        return digest.hexdigest()


def _scope(cfg, source: Path) -> str:
    values = ["vision-v1", _file_hash(source), cfg.vlm_model_key, cfg.vlm_target,
              cfg.vlm_output, cfg.vlm_split, cfg.vlm_mixed, cfg.vlm_style,
              cfg.vlm_glossary]
    return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()


def pages(conn, cfg, number: int | None = None, *, include_text: bool = True) -> list[dict]:
    fields = ("*" if include_text else
              "page_number, split_part, status, model_key, duration_ms, edited_md IS NOT NULL AS edited")
    sql = f"SELECT {fields} FROM vlm_pages WHERE document_id = ? AND scope = ?"
    params = [cfg.doc_id, cfg.vlm_scope]
    if number is not None:
        sql += " AND page_number = ?"
        params.append(number)
    return [dict(row) for row in conn.execute(sql + " ORDER BY page_number, split_part", params)]


def edit(conn, cfg, number: int, part: int, text: str | None) -> bool:
    if text is not None:
        if not text.strip():
            raise ValueError("修改后的译文不能为空")
        if cfg.vlm_output == "bilingual":
            vlm_translator.bilingual_pairs(text)
    result = conn.execute(
        "UPDATE vlm_pages SET edited_md=?, updated_at=? WHERE document_id=? AND scope=?"
        " AND page_number=? AND split_part=?",
        (text, time.time(), cfg.doc_id, cfg.vlm_scope, number, part))
    return result.rowcount == 1


def _save(conn, cfg, number, part, image_hash, result, status, error, started):
    conn.execute("""
        INSERT INTO vlm_pages
            (document_id, scope, page_number, split_part, image_sha256,
             model_key, output_mode, target_lang, raw_markdown, status,
             finish_reason, tokens_in, tokens_out, duration_ms, error_msg, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(document_id, scope, page_number, split_part) DO UPDATE SET
            image_sha256=excluded.image_sha256, raw_markdown=excluded.raw_markdown,
            status=excluded.status, finish_reason=excluded.finish_reason,
            tokens_in=excluded.tokens_in, tokens_out=excluded.tokens_out,
            duration_ms=excluded.duration_ms, error_msg=excluded.error_msg,
            updated_at=excluded.updated_at
        """, (cfg.doc_id, cfg.vlm_scope, number, part, image_hash,
              cfg.vlm_model_key, cfg.vlm_output, cfg.vlm_target, result.text, status,
              result.reason, result.tokens_in, result.tokens_out,
              int((time.monotonic() - started) * 1000), error, time.time()))


def _translate_region(client, url, cfg, page, clip, image, text):
    result = vlm_translator.translate(client, url, cfg, image, text)
    if result.reason != "length":
        return result
    # Prefer images for both halves even if the original attempt used native text.
    left, right = (vlm_translator.translate(client, url, cfg, vlm_renderer.render(page, half))
                   for half in vlm_renderer.halves(clip))
    total_in = result.tokens_in + left.tokens_in + right.tokens_in
    total_out = result.tokens_out + left.tokens_out + right.tokens_out
    if any(part.reason in vlm_translator.REVIEW_REASONS and part.reason != "drawing_code"
           for part in (left, right)):
        return vlm_translator.Completion(result.text, "length", total_in, total_out)
    joined = vlm_translator.join_overlapping(left.text, right.text, cfg.vlm_output == "bilingual")
    reason = "drawing_code" if "drawing_code" in (left.reason, right.reason) else "split"
    return vlm_translator.Completion(joined, reason, total_in, total_out)


def _process_page(conn, client, url, cfg, page, *, reuse):
    number = page.number + 1
    cached = {row["split_part"]: row for row in pages(conn, cfg, number)}
    for part, clip in vlm_renderer.regions(page, cfg.vlm_split):
        old = cached.get(part) or {}
        if (reuse and (old.get("status") in ("done", "skipped_blank")
                                     or old.get("edited_md") is not None)):
            continue
        started = time.monotonic()
        result = vlm_translator.Completion("", "")
        image_hash = ""
        error = ""
        status = "needs_review"
        try:
            text = vlm_renderer.readable_text(page, clip) if cfg.vlm_mixed else ""
            if not text and vlm_renderer.blank(page, clip):
                status = "skipped_blank"
            else:
                image = b"" if text else vlm_renderer.render(page, clip)
                image_hash = hashlib.sha256(image or text.encode()).hexdigest()
                result = _translate_region(client, url, cfg, page, clip, image, text)
                error = vlm_translator.REVIEW_REASONS.get(result.reason, "")
                if not error:
                    status = "done"
        except httpx.HTTPStatusError as exc:
            error = f"本地模型返回 HTTP {exc.response.status_code}"
        except (httpx.HTTPError, vlm_translator.PageError, ValueError, RuntimeError) as exc:
            error = str(exc)[:240]
        _save(conn, cfg, number, part, image_hash, result, status, error, started)
        if error:
            models.emit_log(f"第 {number} 页（分片 {part}）待校对：{error}", "warn")


def _build_outputs(conn, cfg, pdf, rows, indices, source):
    scope = cfg.vlm_scope[:12]
    selection = hashlib.sha256(cfg.vlm_pages.strip().encode()).hexdigest()[:8] if cfg.vlm_pages.strip() else "full"
    suffix = "_bilingual" if cfg.vlm_output == "bilingual" else "_translated"
    stem = f"{source.stem}_vlm_{cfg.vlm_target}_{selection}_{scope}{suffix}"
    out = cfg.resolved_output_dir() / f"{stem}.epub"
    cover_path = cover.extract_cover(source, cfg.resolved_workdir()) if 0 in indices else None
    handle, temporary = tempfile.mkstemp(suffix=".epub", dir=out.parent)
    os.close(handle)
    temp_path = Path(temporary)
    try:
        vlm_rebuilder.build(cfg, pdf, rows, temp_path, cover_path)
        report = validate_epub(temp_path)
        if not report.ok:
            raise RuntimeError(report.summary() + ": " + "; ".join(i.message for i in report.errors[:3]))
        external = epubcheck.check_file(temp_path, timeout=epubcheck.EPUBCHECK_TIMEOUT_SECONDS)
        models.emit_log("EPUB 结构校验通过" + ("，EPUBCheck 通过" if external["checked"] else
                                             f"；EPUBCheck 未运行（{external['reason']}）"))
        temp_path.replace(out)
    finally:
        temp_path.unlink(missing_ok=True)
    outputs = [{"format": "epub", "path": str(out), "size": out.stat().st_size, "sha256": _file_hash(out)}]
    missing = False
    for fmt in dict.fromkeys(cfg.formats):
        if fmt == "epub":
            continue
        exe = calibre_adapter.find_ebook_convert(cfg.ebook_convert_cmd)
        result = calibre_adapter.convert_from_epub_detailed(out, fmt, out.with_suffix("." + fmt), exe)
        if result["ok"]:
            outputs.append({key: result[key] for key in ("format", "path", "size", "sha256")})
        else:
            missing = True
            models.emit_log(result["message"] or f"{fmt} 转换失败", "warn")
    for output in outputs:
        storage.record_output(conn, document_id=cfg.doc_id, fmt=output["format"],
                              path=output["path"], size_bytes=output["size"], sha256=output["sha256"])
    return outputs, missing


def run(runner) -> int:
    cfg, conn = runner.cfg, runner.conn
    source = runner._source_pdf()
    url = ""
    if not cfg.from_review:
        url, current_key = vlm_translator.connection()
        if cfg.vlm_retry_page is not None and cfg.vlm_model_key != current_key:
            raise ValueError("单页重新直译须使用原任务所选模型")
        cfg.vlm_model_key = current_key
        cfg.vlm_scope = _scope(cfg, source)
    elif cfg.vlm_scope != _scope(cfg, source):
        raise ValueError("源 PDF 或直译设置已变化，请重新直译")
    runner._open_job()
    with fitz.open(source) as pdf:
        if pdf.needs_pass:
            raise ValueError("请先解锁 PDF，再开始视觉直译")
        indices = vlm_renderer.page_numbers(cfg.vlm_pages, len(pdf))
        if not indices:
            raise ValueError("PDF 没有页面")
        storage.update_document(conn, cfg.doc_id, page_count=len(pdf))
        run_indices = indices
        if cfg.vlm_retry_page is not None:
            run_indices = [cfg.vlm_retry_page - 1]
            if run_indices[0] not in indices:
                raise ValueError("该页不在原任务范围内")
        if not cfg.from_review:
            runner.current_stage = "vlm"
            models.emit_stage("vlm", "start", len(run_indices))
            started = time.monotonic()
            tokens = 0
            with redirect_stdout(sys.stderr):
                awake = KeepAwake()
                awake.start()
            try:
                with vlm_translator.http_client() as client:
                    for done, index in enumerate(run_indices, 1):
                        _process_page(conn, client, url, cfg, pdf[index],
                                      reuse=cfg.resume and cfg.vlm_retry_page is None)
                        page_rows = pages(conn, cfg, index + 1)
                        tokens += sum(r["tokens_in"] + r["tokens_out"] for r in page_rows)
                        models.emit_progress("vlm", done, len(run_indices),
                                             rate=done / max(.01, time.monotonic() - started),
                                             msg=f"{done}/{len(run_indices)} · PDF {index + 1} · {tokens} tokens")
            finally:
                with redirect_stdout(sys.stderr):
                    awake.stop()
            models.emit_stage("vlm", "done")
        selected = {index + 1 for index in indices}
        rows = [row for row in pages(conn, cfg) if row["page_number"] in selected]
        expected = {(index + 1, part) for index in indices
                    for part, _ in vlm_renderer.regions(pdf[index], cfg.vlm_split)}
        recorded = {(row["page_number"], row["split_part"]) for row in rows}
        rows.extend({"page_number": number, "split_part": part, "status": "needs_review",
                     "edited_md": None, "raw_markdown": ""}
                    for number, part in expected - recorded)
        rows.sort(key=lambda row: (row["page_number"], row["split_part"]))
        needs_review = {r["page_number"] for r in rows
                        if r["status"] == "needs_review" and r["edited_md"] is None}
        has_text = any(
            (row["edited_md"] or row["raw_markdown"]).strip()
            for row in rows
            if row["edited_md"] is not None or row["status"] == "done" or row.get("finish_reason") == "drawing_code"
        )
        if not has_text or (cfg.mode == "review" and not cfg.from_review):
            storage.set_document_state(conn, cfg.doc_id, "awaiting_review", stage="vlm")
            models.emit_await_review("请检查视觉直译页后重新打包 EPUB", len(needs_review))
            runner._close_job(0, "awaiting_review")
            return 0
        if needs_review:
            models.emit_log(f"{len(needs_review)} 页仍待校对，请检查 EPUB 中的待校对标记", "warn")
        runner.current_stage = "epub"
        models.emit_stage("epub", "start")
        outputs, missing = _build_outputs(conn, cfg, pdf, rows, indices, source)
        models.emit_stage("epub", "done")
        models.emit_result(outputs, vlm={"needs_review": len(needs_review)})
        code = 2 if missing or needs_review else 0
        state = "completed_with_warnings" if code else "completed"
        storage.set_document_state(conn, cfg.doc_id, state, stage="epub")
        runner._close_job(code, state)
        return code
