"""Quality control for the document pipeline (DESIGN.md section 7.10).

:func:`check_document` reads **only the database** (page_states / ocr_blocks via
the effective view / corrections / chapters / outputs) and turns the DESIGN
threshold table into a :class:`models.QcReport`.  It never opens the PDF and
never imports a network library, so the pipeline can call it after every run.

Two things it exists to catch, and one thing it must never do:

* catch ``char_per_page_anomaly`` — a scanned book whose OCR silently failed
  looks exactly like a short story collection unless someone counts characters;
* catch ``mojibake`` / ``duplicate_lines`` — the classic double-OCR and
  wrong-encoding artefacts;
* **never** change the exit code.  ``pipeline._st_qc`` only turns a non-pass
  verdict into a ``_warn``, which downgrades ``completed`` to
  ``completed_with_warnings``; the run's success is still decided by
  "did we produce the formats the user asked for".

Stdout discipline: this module writes **no** ``print`` at all — the pipeline's
stdout is the JSON event protocol (DESIGN section 5.3) and one stray line is a
protocol regression.  Human-readable diagnostics go to stderr.
"""

from __future__ import annotations

import html
import logging
import re
import statistics
import sys
from pathlib import Path
from typing import Any, Optional

try:
    from . import models, storage
except ImportError:  # 直接以脚本方式运行（python document_processing/quality_checker.py）
    import models  # type: ignore[no-redef]
    import storage  # type: ignore[no-redef]

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Thresholds (DESIGN 7.10) — single place, so the report can quote them
# ---------------------------------------------------------------------------

EMPTY_PAGE_RATIO_WARN = 0.20        # 空页占比 > 20% → warn
BLOCK_CONFIDENCE_MIN = 0.60         # 低于此值算「低置信度块」
LOW_CONFIDENCE_RATIO_WARN = 0.15    # 低置信度块占比 > 15% → warn
MEDIAN_CHARS_PER_PAGE_ERROR = 50    # 每页字符中位数 < 50 → error（疑似 OCR 失败）
SINGLE_CHAPTER_SHARE_WARN = 0.90    # 单章字数 > 全书 90% → warn
DUPLICATE_LINE_MIN_CHARS = 4        # 短于此行长的重复不报（「。」之类）
OUTPUT_MIN_BYTES = 1024             # 产物小于此值算「异常偏小」（转换不完整的典型信号）
WARN_PENALTY = 5
ERROR_PENALTY = 15

#: U+FFFD 之外还认得的「明显坏字符」：占位方框、画线字符、私用区。
#: ⚠ 判据必须是**具体坏字符**。用「非 ASCII」这类宽判据会让每一本中文书都
#: 报乱码——中文正文整段都是非 ASCII（实测踩过这个坑）。
_MOJIBAKE_CHARS = "■□●○─│░▒▓"
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_PRIVATE_USE_RE = re.compile(r"[\ue000-\uf8ff]{3,}")
#: 同一个标点后连排 7 次以上（``。。。。。。。`` / ``★★★★★★★``）才算可疑；
#: 正常的中文破折号「——」、省略号「……」都只有两个。
_SYMBOL_RUN_RE = re.compile(r"([^\w\s])\1{6,}")


def _clip(text: str, limit: int = 48) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[:limit] + "…"


# ---------------------------------------------------------------------------
# Document-level QC
# ---------------------------------------------------------------------------


def check_document(conn, cfg, document_id: str) -> models.QcReport:
    """Run every DESIGN 7.10 check and return a :class:`models.QcReport`.

    The pipeline calls this as ``check_document(conn, cfg, doc_id)`` and then
    ``storage.save_qc`` + ``models.emit_qc``, so the return type is fixed:
    ``emit_qc`` reads ``score``/``verdict``/``checks``/``warnings``/``errors``
    off the dataclass.  Unexpected failures are converted into an ``error``
    entry rather than propagating — a broken report must never be the reason a
    finished book is reported as a crashed run.
    """
    try:
        return _check_document(conn, cfg, document_id)
    except Exception as exc:  # noqa: BLE001 - QC 失败只降级，不炸掉整轮运行
        logger.exception("check_document 异常")
        return models.QcReport(score=0, verdict="fail",
                               checks={"checker_error": str(exc)},
                               warnings=[], errors=[f"质量检查自身出错：{exc}"])


def _check_document(conn, cfg, document_id: str) -> models.QcReport:
    doc = storage.get_document(conn, document_id)
    if doc is None:
        return models.QcReport(
            score=0, verdict="fail", checks={"document": None},
            warnings=[], errors=[f"文档不存在：{document_id}"])

    pages = storage.list_page_states(conn, document_id, limit=None)
    # 一次查询拿到全部块（含页眉页脚），正文/非正文在内存里分——避免扫两遍视图
    all_blocks = list(storage.iter_effective_book(conn, document_id, body_only=False))
    body = [b for b in all_blocks if str(b.get("block_kind") or "body") == "body"]
    chapters = storage.list_chapters(conn, document_id)

    # 页面全集 = 分析过的页 ∪ 有块的页（续跑/只建书时两者可能不一致）
    page_chars: dict[int, int] = {}
    for row in pages:
        page_chars.setdefault(int(row["page_number"]), 0)
    for b in body:
        page_chars[int(b["page_number"])] = (
            page_chars.get(int(b["page_number"]), 0) + len(str(b.get("effective_text") or "")))
    page_nums = sorted(page_chars)
    total_pages = len(page_nums)
    counts = [page_chars[p] for p in page_nums]

    warnings: list[str] = []
    errors: list[str] = []
    checks: dict[str, Any] = {}

    # -- 1. empty_page_ratio ------------------------------------------------
    empty_pages = [p for p in page_nums if page_chars[p] == 0]
    empty_ratio = (len(empty_pages) / total_pages) if total_pages else 0.0
    checks["empty_page_ratio"] = {
        "empty_pages": len(empty_pages), "total_pages": total_pages,
        "ratio": round(empty_ratio, 4), "threshold": EMPTY_PAGE_RATIO_WARN,
        "pages": empty_pages[:50],
    }
    if total_pages and empty_ratio > EMPTY_PAGE_RATIO_WARN:
        warnings.append(
            f"空页占比 {empty_ratio:.0%}（{len(empty_pages)}/{total_pages} 页无正文），"
            f"超过阈值 {EMPTY_PAGE_RATIO_WARN:.0%}；页码（从 1 起）："
            f"{', '.join(str(p + 1) for p in empty_pages[:10])}")

    # -- 2. low_confidence_blocks -----------------------------------------
    scored = [float(b["confidence"]) for b in all_blocks
              if b.get("confidence") is not None]
    low = [c for c in scored if c < BLOCK_CONFIDENCE_MIN]
    low_ratio = (len(low) / len(scored)) if scored else 0.0
    checks["low_confidence_blocks"] = {
        "low": len(low), "scored_blocks": len(scored), "blocks": len(all_blocks),
        "ratio": round(low_ratio, 4), "min_confidence": BLOCK_CONFIDENCE_MIN,
        "threshold": LOW_CONFIDENCE_RATIO_WARN,
        "mean_confidence": round(sum(scored) / len(scored), 4) if scored else None,
    }
    if scored and low_ratio > LOW_CONFIDENCE_RATIO_WARN:
        warnings.append(
            f"低置信度块（confidence < {BLOCK_CONFIDENCE_MIN}）占比 {low_ratio:.0%}"
            f"（{len(low)}/{len(scored)}），建议开启 OCR 复核或人工检查这些页")

    # -- 3. needs_review_pages（机器判定的可疑页，不扣分） ------------------
    needs_pages = [int(r["page_number"]) for r in pages
                   if int(r.get("needs_review") or 0) == 1]
    checks["needs_review_pages"] = {"count": len(needs_pages), "pages": needs_pages[:200]}
    if needs_pages:
        # 编排层已经为 needs_review 警告过一次，这里只留痕不重复扣分
        checks["needs_review_pages"]["note"] = "阅读顺序置信度偏低，建议人工检查"

    # -- 4. mojibake --------------------------------------------------------
    #    判据只认「具体坏字符」：U+FFFD / 占位方框 / 控制字符 / 私用区 / 同一标点
    #    连排 7 次以上。中文正文整段都是非 ASCII，任何「非 ASCII 即乱码」的写法都会
    #    让每一本中文书误报（实测踩过）。
    bad_pages: set[int] = set()
    fffd = 0
    box_chars = 0
    ctrl_chars = 0
    symbol_runs = 0
    for b in body:
        text = str(b.get("effective_text") or "")
        if not text:
            continue
        n = text.count("\ufffd")
        box = sum(text.count(ch) for ch in _MOJIBAKE_CHARS)
        ctrl = len(_CTRL_RE.findall(text)) + len(_PRIVATE_USE_RE.findall(text))
        runs = len(_SYMBOL_RUN_RE.findall(text))
        fffd += n
        box_chars += box
        ctrl_chars += ctrl
        symbol_runs += runs
        # bad_pages 只收「确实有坏字符」的页；symbol_runs 单独留痕（目录点线
        # ``……``/``••••`` 这类合法排版会命中它，不能算可疑页）
        if n or box or ctrl:
            bad_pages.add(int(b["page_number"]))
    checks["mojibake"] = {
        "replacement_chars": fffd, "box_symbol_chars": box_chars,
        "control_chars": ctrl_chars, "symbol_runs": symbol_runs,
        "suspicious_pages": sorted(bad_pages)[:50],
        "suspicious_page_count": len(bad_pages),
        # 源文本诊断口径：ocr_blocks 的有效视图（原始块不可修改）。派生成书
        # 输出（EPUB/TXT）已在 reflow_output.sanitize_derived_text 清洗，
        # 这里的计数**不代表最终产物**；成书层异常由下方 ``epub`` 检查负责。
        "scope": "source_text",
        "note": "源文本异常统计（原始块不可修改）；派生成书已清洗，"
                "成书异常见 epub 检查的 replacement_chars/control_chars",
    }
    if fffd:
        warnings.append(
            f"源文本含 {fffd} 个 U+FFFD 替换符（scope=source_text，原始块不可修改，"
            f"派生成书已自动清洗；页码从 1 起："
            f"{', '.join(str(p + 1) for p in sorted(bad_pages)[:10])}）")
    elif box_chars or ctrl_chars:
        warnings.append(
            f"源文本：{len(bad_pages)} 页含占位方框/控制字符（scope=source_text，"
            f"共 {box_chars + ctrl_chars} 处，派生成书已自动清洗；页码从 1 起："
            f"{', '.join(str(p + 1) for p in sorted(bad_pages)[:10])}）")

    # -- 5. duplicate_lines -------------------------------------------------
    dup_samples: list[str] = []
    dup_pages: set[int] = set()
    prev_norm: Optional[str] = None
    for b in body:
        for line in str(b.get("effective_text") or "").splitlines():
            norm = " ".join(line.split())
            if not norm:
                continue
            if len(norm) >= DUPLICATE_LINE_MIN_CHARS and norm == prev_norm:
                dup_pages.add(int(b["page_number"]))
                if len(dup_samples) < 5:
                    dup_samples.append(_clip(norm))
            prev_norm = norm
    dup_count = len(dup_pages)
    checks["duplicate_lines"] = {"pages": sorted(dup_pages)[:50], "page_count": dup_count,
                                 "samples": dup_samples}
    if dup_count:
        warnings.append(
            f"{dup_count} 页出现连续重复行（样例：{'；'.join(dup_samples)}），"
            f"通常是 OCR 重复识别或分栏串行")

    # -- 6. chapter_sanity --------------------------------------------------
    share, largest = _largest_chapter_share(chapters, page_chars)
    checks["chapter_sanity"] = {
        "chapter_count": len(chapters), "sources": sorted(
            {str(c.get("source") or "") for c in chapters}),
        "largest_chapter": _clip(largest, 24) if largest else None,
        "largest_share": round(share, 4) if share is not None else None,
        "threshold": SINGLE_CHAPTER_SHARE_WARN,
    }
    if not chapters:
        warnings.append("未识别到任何章节（chapters 表为空），成书只会有一个兜底章节")
    elif share is not None and share > SINGLE_CHAPTER_SHARE_WARN and len(chapters) <= 1:
        warnings.append(
            f"全书只有 1 章「{_clip(largest, 24)}」且占正文 {share:.0%}，"
            f"章节识别可能失效（试试 --chapters heuristics 或检查书签）")
    elif share is not None and share > SINGLE_CHAPTER_SHARE_WARN:
        warnings.append(
            f"章节「{_clip(largest, 24)}」占正文 {share:.0%}（阈值 "
            f"{SINGLE_CHAPTER_SHARE_WARN:.0%}），其余章节可能没被切出来")

    # -- 6b. chapter_paragraphs（章节段落 / 空章） ---------------------------
    #    复用建书时的锚点复原（ebook_builder._chapters_from_rows），
    #    于是每章的段落数与 EPUB 渲染层看到的一致（同一套钳制规则）。
    chapter_paras = check_chapter_paragraphs(conn, cfg, document_id,
                                             page_chars=page_chars)
    checks["chapter_paragraphs"] = chapter_paras
    suspicious_empty = chapter_paras.get("suspicious_empty") or []
    if suspicious_empty:
        warnings.append(
            f"存在 {len(suspicious_empty)} 个空章（页内有正文却未覆盖任何段落）："
            + "、".join(_clip(t, 20) for t in suspicious_empty[:5])
            + ("…" if len(suspicious_empty) > 5 else "")
            + "；多半是锚点失效或章节切分出错，建议检查 chapters 表")

    # -- 7. char_per_page_anomaly（error 级） --------------------------------
    median_chars = statistics.median(counts) if counts else 0
    checks["char_per_page_anomaly"] = {
        "median_chars_per_page": median_chars, "threshold": MEDIAN_CHARS_PER_PAGE_ERROR,
        "total_blocks": len(all_blocks), "body_blocks": len(body),
    }
    if not all_blocks:
        errors.append("文档没有任何识别文本（ocr_blocks 为空），产物只含占位章节")
    elif median_chars < MEDIAN_CHARS_PER_PAGE_ERROR:
        errors.append(
            f"每页字符数中位数仅 {median_chars:g}（阈值 {MEDIAN_CHARS_PER_PAGE_ERROR}），"
            f"疑似 OCR 失败或提取为空")

    # -- 8. unreviewed_ratio（mode=review 时 info，不扣分） -------------------
    review_counts = storage.count_pages_by_review(conn, document_id)
    unreviewed = int(review_counts.get("unreviewed") or 0)
    in_progress = int(review_counts.get("in_progress") or 0)
    mode = str(doc.get("mode") or getattr(cfg, "mode", "auto") or "auto")
    checks["unreviewed_ratio"] = {
        "mode": mode, "unreviewed": unreviewed, "in_progress": in_progress,
        "total_pages": total_pages,
        "ratio": round((unreviewed + in_progress) / total_pages, 4) if total_pages else 0.0,
        "level": "info",
    }

    # -- 9. corrections / outputs / EPUB 可读性 ------------------------------
    stats = storage.correction_stats(conn, document_id)
    checks["corrections"] = {
        "total": int(stats.get("human") or 0) + int(stats.get("llm") or 0),
        "by_human": int(stats.get("human") or 0), "by_llm": int(stats.get("llm") or 0),
        "pages_touched": int(stats.get("pages_touched") or 0),
    }

    outputs = storage.list_outputs(conn, document_id)
    missing_files: list[str] = []
    sizes: dict[str, int] = {}
    for row in outputs:
        fmt = str(row.get("fmt") or row.get("format") or "")
        path = Path(str(row.get("path") or ""))
        if not path.is_file():
            missing_files.append(f"{fmt or '?'}:{path.name}")
            continue
        size = path.stat().st_size
        sizes[fmt] = size
        if size == 0:
            missing_files.append(f"{fmt or '?'}:{path.name}（空文件）")
    checks["outputs"] = {"count": len(outputs), "formats": sorted(sizes),
                         "sizes": sizes, "missing": missing_files}
    if missing_files:
        errors.append("库中登记的产物文件缺失或为空：" + ", ".join(missing_files))
    # 产物异常：非空但小得可疑（< 1KB，Calibre 半途而废/文本量核对失败时常见）
    tiny = [f"{fmt}（{sizes[fmt]} 字节）" for fmt, size in sizes.items()
            if 0 < size < OUTPUT_MIN_BYTES]
    checks["outputs"]["suspicious_small"] = tiny
    if tiny:
        warnings.append("产物异常偏小（<" + str(OUTPUT_MIN_BYTES) + " 字节，"
                        "疑似转换不完整）：" + ", ".join(tiny))

    epub_book = None
    if "epub" in sizes:
        epub_path = next((str(Path(r["path"])) for r in outputs
                         if str(r.get("fmt") or "") == "epub"), "")
        p_path = Path(epub_path)
        size = p_path.stat().st_size if p_path.is_file() else 0
        book, texts, err = _read_epub(p_path)
        epub_book = book
        e = _epub_summary(p_path, book, texts, size,
                          [] if book is not None else [str(err)])
        checks["epub"] = e
        if not e.get("exists"):
            # 库里登记过却读不出来 = 产物真的坏了，这是 error 级
            errors.append("EPUB 读不出来：" + str(e.get("errors") or e.get("path")))
        elif e.get("replacement_chars") or e.get("control_chars"):
            # 成书层异常（scope=final_output）：源文本坏字符本应由派生清洗拦下，
            # 这里还出现说明清洗没生效或打包环节引入了新问题。
            warnings.append(
                "成书 EPUB 含异常字符（scope=final_output）："
                f"U+FFFD×{e.get('replacement_chars', 0)} / "
                f"非法控制字符×{e.get('control_chars', 0)}")
        elif e.get("empty_chapter_files"):
            warnings.append(
                f"EPUB 有 {e['empty_chapter_files']} 个零段落空章文件"
                "（spine 里不该出现；建议检查 chapters 表或重建）")
        elif not e.get("chapter_count"):
            warnings.append("EPUB 里没有任何章节文档（打包失败或正文为空）")
        elif not e.get("has_toc"):
            warnings.append("EPUB 目录（toc）为空，阅读器里会只剩一本书")
        else:
            # 标题段落以 <h*> 出现、正文以 <p> 出现（成书层的段落守恒约定），
            # 所以条数与 DB 块数天然不等 —— 这里只比「字符序列是否完整」。
            if body:
                cov = _text_coverage(conn, document_id, cfg, epub_path, texts)
                checks["text_coverage"] = cov
                if cov.get("missing_chars"):
                    warnings.append(
                        f"EPUB 正文与库中有效文本不一致：缺 {cov['missing_chars']} 字"
                        f"（样例：{_clip(cov.get('first_missing_sample'), 40)}）")

            # -- 段落 ID 缺失 / 重复（双语对齐与续译依赖这批稳定 ID） ----------
            pid = collect_paragraph_ids(book)
            checks["paragraph_ids"] = pid
            if pid["duplicate_count"]:
                warnings.append(
                    f"EPUB 内有 {pid['duplicate_count']} 个重复段落 ID"
                    f"（样例：{'、'.join(pid['duplicate_ids'][:5])}），"
                    "双语对齐/续译会撞车，建议重建 EPUB")
            if pid["missing_paragraph_ids"]:
                warnings.append(
                    f"EPUB 有 {pid['missing_paragraph_ids']} 个 <p> 段落缺少稳定 ID"
                    "（旧版构建产物？建议重建以获得段落锚点）")

    # -- 视觉内容（visual_mode 与页面/EPUB 实况对账；无 EPUB 也照常报告） ----
    visual = check_visual_content(conn, cfg, document_id, book=epub_book,
                                  pages=pages)
    checks["visual_content"] = visual
    for anomaly in visual.get("anomalies") or []:
        warnings.append(anomaly)

    azw3 = next((r for r in outputs if str(r.get("fmt") or "") == "azw3"), None)
    if azw3:
        checks["output_pair"] = check_output_pair(
            str(next((Path(r["path"]) for r in outputs
                      if str(r.get("fmt") or "") == "epub"), "")), str(azw3["path"]))

    # -- score / verdict ----------------------------------------------------
    score = 100 - WARN_PENALTY * len(warnings) - ERROR_PENALTY * len(errors)
    score = max(0, min(100, score))
    verdict = "fail" if errors else ("warn" if warnings else "pass")
    checks["score_rule"] = {"warn_penalty": WARN_PENALTY, "error_penalty": ERROR_PENALTY,
                            "warnings": len(warnings), "errors": len(errors)}

    return models.QcReport(score=score, verdict=verdict, checks=checks,
                           warnings=warnings, errors=errors)


def _largest_chapter_share(chapters: list[dict],
                           page_chars: dict[int, int]) -> tuple[Optional[float], Optional[str]]:
    """Largest chapter's share of the body text, using ``page_start`` boundaries.

    按页归章而不是按块归章：``chapters`` 表只存 ``page_start``/``first_block``
    锚点，重算段落需要重新跑 reading_order（且 stitch 设置必须与建书一致，R5）。
    章节是否「吃掉整本书」这个判断对页级精度完全够用。
    """
    if not chapters or not page_chars:
        return None, None
    total = sum(page_chars.values())
    if total <= 0:
        return None, None
    starts = sorted(int(c.get("page_start") or 0) for c in chapters)
    by_start: dict[int, str] = {}
    for c in chapters:
        by_start.setdefault(int(c.get("page_start") or 0), str(c.get("title") or ""))
    best, best_title = 0, None
    for i, start in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else max(page_chars) + 1
        size = sum(v for p, v in page_chars.items() if start <= p < end)
        if size > best:
            best, best_title = size, by_start.get(start, "")
    return best / total, best_title


# ---------------------------------------------------------------------------
# 章节 / 段落 ID / 视觉内容检查
# ---------------------------------------------------------------------------


def check_chapter_paragraphs(conn, cfg, document_id,
                             page_chars: Optional[dict] = None) -> dict:
    """Per-chapter paragraph counts + empty-chapter detection.

    复用建书层的 :func:`ebook_builder._chapters_from_rows`——锚点钳制规则
    与 EPUB 渲染层**完全一致**，这里的段落数就是成书后每章的真实段数，
    不会出现「QC 说 12 段、书里 11 段」的对账裂痕。

    空章分两档：``empty_chapters`` 留痕全部 0 段章；``suspicious_empty`` 只收
    「章自己 page_start 页上明明有正文、它却没抓到任何段落」的真异常——
    空**页**造成的空章与 ``empty_page_ratio`` 是同一根因，在这里重复扣分会把
    一次缺陷算成两次（告警只看 suspicious_empty）。任何统计失败都只降级为
    ``{"error": ...}``，绝不拖累整份报告。
    """
    rows = storage.list_chapters(conn, document_id)
    if not rows:
        return {"chapter_count": 0, "total_paragraphs": 0,
                "empty_chapters": [], "suspicious_empty": [], "chapters": []}
    try:
        try:
            from . import ebook_builder
        except ImportError:  # 脚本模式
            import ebook_builder  # type: ignore[no-redef]
        para_anchors = ebook_builder.paragraphs_from_db(
            conn, document_id,
            join=bool(getattr(cfg, "join_lines", True)),
            stitch=bool(getattr(cfg, "stitch_paragraphs", True)))
        chapters = ebook_builder._chapters_from_rows(rows, para_anchors,
                                                     prune=False)
    except Exception as exc:  # noqa: BLE001 - 统计失败不应炸掉 qc 阶段
        logger.warning("章节段落统计失败：%s", exc)
        return {"chapter_count": len(rows), "total_paragraphs": None,
                "empty_chapters": [], "suspicious_empty": [], "chapters": [],
                "error": str(exc)}

    # 空章是否「真异常」：章自己声明的 page_start 页上明明有正文，它却 0 段
    # ——典型根因是锚点失效/两章同锚（相邻章吃掉了它该有的段落）。
    # 空页造成的空章（page_start 页无正文）与 empty_page_ratio 同根因，不重复扣分。
    page_chars = page_chars or {}
    empty_titles: list[str] = []
    suspicious: list[str] = []
    for ch in chapters:
        if ch.paragraphs:
            continue
        empty_titles.append(ch.title)
        if int(page_chars.get(int(ch.page_start or 0), 0)) > 0:
            suspicious.append(ch.title)
    return {
        "chapter_count": len(chapters),
        "total_paragraphs": sum(len(c.paragraphs) for c in chapters),
        "empty_chapters": empty_titles,
        "suspicious_empty": suspicious,
        "chapters": [{"title": _clip(c.title, 24), "level": int(c.level or 1),
                      "paragraphs": len(c.paragraphs),
                      "source": str(c.source or "")} for c in chapters[:60]],
    }


_P_TAG_RE = re.compile(r"<(p|h[1-6])\b([^>]*)>", re.IGNORECASE)
# (?<![\w-]) 是关键：裸 \bid 会匹配 data-id / aria-id 里的 id（实测踩过）
_ID_ATTR_RE = re.compile(r'(?<![\w-])id\s*=\s*"([^"]+)"', re.IGNORECASE)


def collect_paragraph_ids(book) -> dict:
    """EPUB 段落稳定 ID 的体检：缺了多少 ``<p>`` 没带 id、哪些 id 重复。

    ``<p>`` 与 ``<h*>`` 的 id 都收（标题 id 指向它的源标题段落，双语对齐
    同样要用）；重复按出现次数判（第二次及以后算重复）。书是别人产出的
    （老版本构建器/外部工具），缺 ID 只警告、不定死退出码。
    """
    counts: dict[str, int] = {}
    paragraph_count = 0
    missing = 0
    for item in _chapter_items(book):
        content = _item_text(item)
        for match in _P_TAG_RE.finditer(content):
            tag = str(match.group(1)).lower()
            found = _ID_ATTR_RE.search(str(match.group(2) or ""))
            if found:
                counts[found.group(1)] = counts.get(found.group(1), 0) + 1
            elif tag == "p":
                missing += 1
            if tag == "p":
                paragraph_count += 1
    duplicates = sorted(k for k, v in counts.items() if v > 1)
    return {"paragraph_count": paragraph_count, "unique_ids": len(counts),
            "missing_paragraph_ids": missing,
            "duplicate_count": len(duplicates),
            "duplicate_ids": duplicates[:10]}


def check_visual_content(conn, cfg, document_id, *, book=None,
                         pages: Optional[list[dict]] = None) -> dict:
    """``visual_mode`` 配置 vs 页面/EPUB 实况的对账（images/structured 都查）。

    * ``ignore``（默认，旧配置）：EPUB 正文里不该出现 ``<img>``（封面除外，
      它不算章节文档）——泄漏说明上游没有按模式执行；
    * ``images`` / ``structured``：数「应该嵌图的页」与「渲染图实际缺失的页」，
      缺失只记 anomaly（渲染图是按需生成的，缺失不是成书失败）。
    """
    anomalies: list[str] = []
    try:
        try:
            from . import reflow_output
        except ImportError:  # 脚本模式
            import reflow_output  # type: ignore[no-redef]
        mode = reflow_output.resolve_visual_mode(cfg)
        workdir = None
        try:
            workdir = cfg.resolved_workdir()
        except Exception:
            workdir = None
        entries: list[dict] = []
        if mode != reflow_output.DEFAULT_VISUAL_MODE and workdir is not None:
            entries = reflow_output.collect_page_images(conn, document_id,
                                                        workdir, mode)
    except Exception as exc:  # noqa: BLE001 - 视觉对账失败不影响其余结论
        logger.warning("视觉内容检查失败：%s", exc)
        return {"mode": None, "error": str(exc), "anomalies": []}

    if pages is None:
        try:
            pages = storage.list_page_states(conn, document_id, limit=None)
        except Exception:  # noqa: BLE001
            pages = []
    pages_with_images = sum(1 for row in pages or []
                            if int(row.get("has_images") or 0) == 1)
    refs = 0
    if book is not None:
        try:
            for item in _chapter_items(book):
                refs += _item_text(item).count("<img")
        except Exception:  # noqa: BLE001
            refs = 0
    missing = [e for e in entries if not e["exists"]]
    if mode == "ignore" and refs:
        anomalies.append(
            f"visual_mode=ignore 但 EPUB 正文含 {refs} 个 <img>（视觉内容泄漏，"
            "建议用当前配置重建 EPUB）")
    if mode in ("images", "structured") and entries and missing:
        anomalies.append(
            f"视觉模式 {mode}：{len(missing)}/{len(entries)} 页的渲染图缺失未入书"
            "（workdir/render 按需生成后可重建）")
    return {"mode": mode, "pages_with_images": pages_with_images,
            "expected_embed_pages": len(entries),
            "missing_render_files": len(missing),
            "embedded_image_refs": refs, "anomalies": anomalies}


def _text_coverage(conn, document_id: str, cfg, epub_path,
                   texts: Optional[dict] = None) -> dict:
    """DB effective text ⊆ EPUB text, compared as whitespace-free char sequences.

    ★ 不能比段落条数：``stitch``（R5）会把被排版折断的段落缝合，章标题又按
    ``<h*>`` 而不是 ``<p>`` 渲染，两边条数天然不等。比「去掉所有空白后的字符序列
    是否逐段出现」才是稳的，且 heading 与 p 都算命中（标题段落留在
    ``Chapter.paragraphs[0]`` 里以满足段落守恒）。
    """
    join = bool(getattr(cfg, "join_lines", True))
    stitch = bool(getattr(cfg, "stitch_paragraphs", True))
    try:
        try:
            from . import ebook_builder
        except ImportError:  # 脚本模式
            import ebook_builder  # type: ignore[no-redef]
        pairs = ebook_builder.paragraphs_from_db(conn, document_id,
                                                 join=join, stitch=stitch)
    except Exception as exc:  # noqa: BLE001 - 覆盖率检查失败不应拖累整份报告
        logger.warning("段落覆盖率检查失败：%s", exc)
        return {"error": str(exc), "missing_chars": 0, "paragraphs": 0}

    if texts is None:                      # 独立调用时自己读一次盘
        texts = extract_epub_texts(epub_path)
    if texts.get("error"):
        return {"error": texts["error"], "missing_chars": 0, "paragraphs": len(pairs)}
    compact = re.sub(r"\s+", "", "".join(texts["headings"]) + "".join(texts["paragraphs"]))

    missing = 0
    missing_paragraphs = 0
    first_sample = ""
    for para in (t for t, _anchor in pairs):
        needle = re.sub(r"\s+", "", str(para))
        if not needle:
            continue
        if needle not in compact:
            missing += len(needle)
            missing_paragraphs += 1
            if not first_sample:
                first_sample = needle
    return {"paragraphs": len(pairs), "missing_paragraphs": missing_paragraphs,
            "missing_chars": missing, "first_missing_sample": _clip(first_sample),
            "epub_paragraphs": len(texts["paragraphs"]),
            "epub_headings": len(texts["headings"]), "stitch": stitch, "join": join}


# ---------------------------------------------------------------------------
# EPUB / output pair
# ---------------------------------------------------------------------------


def _read_epub_book(epub_path):
    """``(book, None)`` on success, ``((None, error_message))``-style on failure.

    ``options={"ignore_ncx": True}`` is deliberate: ebooklib 0.18 warns that the
    NCX-first default is going away, and our own EPUBs always carry a ``nav``
    item, so trusting NCX only buys a warning plus a possible ``EpubException``
    on books written by other tools.
    """
    try:
        from ebooklib import epub          # 核心依赖，但保持模块导入轻量
    except ImportError as exc:  # pragma: no cover - 取决于环境
        return None, ("缺少 ebooklib，请执行: pip install ebooklib"
                      f"（或 pip install -r requirements-pdf.txt）：{exc}")
    try:
        return epub.read_epub(str(epub_path), options={"ignore_ncx": True}), None
    except Exception as exc:  # noqa: BLE001 - 损坏的 EPUB 也只是一个检查项
        return None, f"EPUB 无法解析：{exc}"


#: 不是章节的文档项：导航页、封面页、视觉 appendix（structured 模式的整页图像）
_NON_CHAPTER_IDS = {"nav", "cover"}
_NON_CHAPTER_NAMES = ("nav.xhtml", "cover.xhtml", "visual.xhtml")


def _chapter_items(book) -> list:
    """Chapter documents only — ``nav``/``cover`` pages are **not** chapters.

    Counting every ``ITEM_DOCUMENT`` inflates the number by one per book
    (``nav.xhtml``) plus one more whenever a cover was embedded
    (``cover.xhtml``), so ``chapter_count`` would never match the DB's
    ``chapters`` table and every "章节数 == 0" style assertion would be wrong.
    """
    import ebooklib
    out = []
    for item in book.get_items_of_type(ebooklib.ITEM_DOCUMENT):
        if str(item.get_id() or "").lower() in _NON_CHAPTER_IDS:
            continue
        if str(item.get_name() or "").rsplit("/", 1)[-1].lower() in _NON_CHAPTER_NAMES:
            continue
        out.append(item)
    return out


def _image_items(book) -> list:
    """Every embedded bitmap/vector, whichever item type it was registered as.

    ``set_cover`` files land on ``ITEM_COVER`` (10), not ``ITEM_IMAGE`` (1), so
    asking only for ``ITEM_IMAGE`` reports "no cover" on every book that does
    have one (verified against ebooklib 0.18).
    """
    out = []
    for item in book.get_items():
        media = str(getattr(item, "media_type", "") or "")
        if media.startswith("image/"):
            out.append(item)
    return out


def _item_text(item) -> str:
    """Decoded body of one document item (never raises: bad bytes → U+FFFD)."""
    raw = item.get_content()
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace")
    return str(raw or "")


def collect_epub_texts(book) -> dict:
    """Separated ``<p>`` / ``<h*>`` text of an **already parsed** book.

    Split by tag on purpose: the builder keeps the title paragraph inside
    ``Chapter.paragraphs`` for paragraph conservation but renders it as
    ``<h1>``, never as ``<p>`` (成书层约定).  Anything that compares DB paragraphs
    against the EPUB must therefore look at **both** sides, or it will report a
    phantom missing paragraph for every chapter.
    """
    items = list(_chapter_items(book))
    paragraphs: list[str] = []
    headings: list[str] = []
    raw = ""
    replacement = 0
    has_img = False
    for item in items:
        content = _item_text(item)
        raw += content
        replacement += content.count("\ufffd")
        if "<img" in content:
            has_img = True
        paragraphs.extend(_tag_texts(content, ("p",)))
        headings.extend(_tag_texts(content, ("h1", "h2", "h3", "h4", "h5", "h6")))
    try:
        image_count = len(_image_items(book))
    except Exception:  # noqa: BLE001 - 图片统计失败不影响其余结论
        image_count = 0
    return {"paragraphs": paragraphs, "headings": headings, "raw": raw,
            "replacement_chars": replacement, "has_img_tag": has_img,
            "items": items, "image_count": image_count, "error": None}


def _read_epub(epub_path) -> tuple:
    """``(book, texts, error)`` —— 读盘 + 解析 + 文本切片，**一次**做完。

    ``check_epub`` 与 ``check_document`` 都要用它；早前各读各的，qc 阶段会把整本
    EPUB 解析两遍（大书上是肉眼可见的卡顿）。``extract_epub_texts`` 保留为公开
    的单用途入口（测试与路由会直接用）。
    """
    book, err = _read_epub_book(epub_path)
    if book is None:
        return None, _empty_texts(err), err
    return book, collect_epub_texts(book), None


def _empty_texts(error: Optional[str] = None) -> dict:
    return {"paragraphs": [], "headings": [], "raw": "", "replacement_chars": 0,
            "has_img_tag": False, "items": [], "image_count": 0, "error": error}


def extract_epub_texts(epub_path) -> dict:
    """``collect_epub_texts`` for a path on disk (parses the EPUB once)."""
    _book, texts, _err = _read_epub(epub_path)
    return texts


def check_epub(epub_path) -> dict:
    """Read an EPUB back with ebooklib; report structure, TOC and mojibake counts.

    Returns ``{path, exists, chapter_count, toc_entries, has_toc, title,
    language, replacement_chars, has_image, image_count, paragraph_count,
    heading_count, file_size, errors, warnings}`` — ``exists=False`` instead of
    raising, because QC inspects files somebody else produced (Calibre can
    absolutely leave a zero-byte AZW3 behind).  No full text is included: the
    report is JSON-persisted in ``qc_reports`` and shipped to the browser.
    """
    path = Path(str(epub_path or ""))
    if not epub_path or not path.is_file():
        return _epub_summary(path, None, None, 0,
                             [f"EPUB 文件不存在：{path or '(空路径)'}"])
    size = path.stat().st_size
    if size == 0:
        return _epub_summary(path, None, None, 0, ["EPUB 是空文件"])
    book, texts, err = _read_epub(path)
    if book is None:
        return _epub_summary(path, None, None, size, [str(err)])
    return _epub_summary(path, book, texts, size, [])


def _epub_summary(path, book, texts: Optional[dict], size: int,
                  errors: list[str]) -> dict:
    """Assemble the ``check_epub`` payload out of whatever we managed to read."""
    out: dict[str, Any] = {
        "path": str(path), "exists": book is not None and texts is not None,
        "chapter_count": 0, "toc_entries": 0, "has_toc": False, "title": None,
        "language": None, "replacement_chars": 0, "has_image": False,
        "image_count": 0, "paragraph_count": 0, "heading_count": 0,
        "file_size": int(size), "errors": list(errors), "warnings": [],
    }
    if not out["exists"]:
        return out
    assert book is not None and texts is not None      # for the type checker
    out["chapter_count"] = len(texts["items"])
    out["paragraph_count"] = len(texts["paragraphs"])
    out["heading_count"] = len(texts["headings"])
    out["replacement_chars"] = texts["replacement_chars"]
    out["image_count"] = texts["image_count"]
    out["has_image"] = bool(texts["image_count"]) or bool(texts["has_img_tag"])
    out["toc_entries"] = _count_toc(getattr(book, "toc", None))
    out["has_toc"] = out["toc_entries"] > 0
    try:
        meta = book.get_metadata("DC", "title")
        out["title"] = str(meta[0][0]) if meta else None
        lang = book.get_metadata("DC", "language")
        out["language"] = str(lang[0][0]) if lang else None
    except Exception as exc:  # noqa: BLE001 - metadata 缺失不算结构问题
        logger.debug("EPUB metadata 读取失败：%s", exc)
    if not out["chapter_count"]:
        out["warnings"].append("EPUB 内没有章节文档")
    if not out["has_toc"]:
        out["warnings"].append("EPUB 目录为空")
    if out["replacement_chars"]:
        out["warnings"].append(f"EPUB 内有 {out['replacement_chars']} 个 U+FFFD")
    return out


def _count_toc(toc) -> int:
    """Flatten ebooklib's nested toc tuples into an entry count."""
    n = 0
    for entry in toc or []:
        if isinstance(entry, tuple):
            n += 1 + _count_toc(entry[1])
        else:
            n += 1
    return n


_TAG_CACHE: dict[str, re.Pattern] = {}


def _tag_texts(content: str, tags: tuple[str, ...]) -> list[str]:
    """Text inside ``<p>``/``<hN>`` elements (regex, stdlib-only, tolerant).

    Our own chapters are a flat ``<h1>`` + ``<p>*`` body (see
    ``ebook_builder._chapter_xhtml``), so a non-nesting regex is enough and
    keeps ``quality_checker`` free of a bs4 dependency.
    """
    key = ",".join(tags)
    pat = _TAG_CACHE.get(key)
    if pat is None:
        pat = re.compile(
            r"<(?P<tag>" + "|".join(tags) + r")\b[^>]*>(?P<body>.*?)</(?P=tag)>",
            re.IGNORECASE | re.DOTALL)
        _TAG_CACHE[key] = pat
    out: list[str] = []
    for m in pat.finditer(content):
        text = html.unescape(re.sub(r"<[^>]+>", "", m.group("body")))
        if text.strip():
            out.append(text)
    return out


def check_output_pair(epub_path, azw3_path) -> dict:
    """AZW3 must exist, be non-empty, and be plausibly sized next to the EPUB."""
    ep, az = Path(str(epub_path or "")), Path(str(azw3_path or ""))
    res: dict[str, Any] = {
        "epub": str(ep), "azw3": str(az), "exists": False,
        "epub_size": ep.stat().st_size if ep.is_file() else 0,
        "azw3_size": az.stat().st_size if az.is_file() else 0,
        "ratio": None, "min_ratio": 0.3, "errors": [],
    }
    if not ep.is_file():
        res["errors"].append(f"EPUB 不存在：{ep}")
    if not az.is_file():
        res["errors"].append(f"AZW3 不存在：{az}")
        return res
    if res["azw3_size"] == 0:
        res["errors"].append("AZW3 是空文件（Calibre 转换失败？）")
        return res
    if res["epub_size"] <= 0:
        res["errors"].append("EPUB 是空文件，无法比较大小")
        return res
    ratio = res["azw3_size"] / res["epub_size"]
    res["ratio"] = round(ratio, 4)
    res["exists"] = True
    if ratio <= 0.3:
        res["errors"].append(
            f"AZW3 只有 EPUB 的 {ratio:.0%}（阈值 30%），转换结果很可能不完整")
        res["exists"] = False
    return res


# ---------------------------------------------------------------------------
# Markdown report
# ---------------------------------------------------------------------------

_LABELS = {
    "empty_page_ratio": "空页占比",
    "low_confidence_blocks": "低置信度块",
    "needs_review_pages": "待人工检查页",
    "mojibake": "乱码/异常符号",
    "duplicate_lines": "连续重复行",
    "chapter_sanity": "章节合理性",
    "chapter_paragraphs": "章节段落",
    "paragraph_ids": "段落 ID",
    "visual_content": "视觉内容",
    "char_per_page_anomaly": "每页字符数",
    "unreviewed_ratio": "人工审核进度",
    "corrections": "校正情况",
    "outputs": "产物文件",
    "epub": "EPUB 结构",
    "text_coverage": "正文完整性",
    "output_pair": "EPUB/AZW3 配对",
    "document": "文档",
    "score_rule": "计分规则",
    "checker_error": "检查器异常",
}


def report_to_markdown(report: models.QcReport) -> str:
    """Chinese markdown for ``GET /api/doc/qc`` and the CLI's ``--report``."""
    verdict_zh = {"pass": "通过", "warn": "有警告", "fail": "不合格"}.get(
        str(report.verdict), str(report.verdict))
    lines = [
        "# 质量检查报告",
        "",
        f"- **判定**：{verdict_zh}（`{report.verdict}`）",
        f"- **得分**：{report.score}/100",
        f"- **警告**：{len(report.warnings)} 项 · **错误**：{len(report.errors)} 项",
        "",
    ]
    if report.errors:
        lines += ["## 错误（必须处理）", ""]
        lines += [f"- {msg}" for msg in report.errors]
        lines.append("")
    if report.warnings:
        lines += ["## 警告", ""]
        lines += [f"- {msg}" for msg in report.warnings]
        lines.append("")
    if not report.errors and not report.warnings:
        lines += ["## 结论", "", "全部检查项通过，未发现质量问题。", ""]

    lines += ["## 逐项检查", "", "| 检查项 | 结果 |", "| --- | --- |"]
    for key, value in (report.checks or {}).items():
        label = _LABELS.get(str(key), str(key))
        lines.append(f"| {label} | {_fmt_cell(value)} |")
    lines.append("")
    return "\n".join(lines)


def _fmt_cell(value: Any) -> str:
    """One-line, pipe-safe rendering of a check's payload."""
    if isinstance(value, dict):
        parts: list[str] = []
        for k, v in value.items():
            if isinstance(v, (list, tuple)):
                v = f"[{', '.join(str(x) for x in v[:5])}{' …' if len(v) > 5 else ''}]"
            elif isinstance(v, str) and len(v) > 60:
                v = _clip(v)
            parts.append(f"{k}={v}")
        text = "; ".join(parts) or "-"
    else:
        text = str(value)
    return text.replace("|", "\\|").replace("\n", " ") or "-"


# ---------------------------------------------------------------------------
# Self-test entry (run: python document_processing/quality_checker.py)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import tempfile

    say = lambda s: print(s, file=sys.stderr)  # noqa: E731 — 人读输出走 stderr，stdout 只留协议

    try:                                   # noqa: E402 — 仅自测需要（真造一个 EPUB）
        from . import ebook_builder
    except ImportError:                    # 脚本模式下没有包上下文
        import ebook_builder  # type: ignore[no-redef]

    say("# quality_checker.py self-test（离线，不联网）")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        conn = storage.open_db(root / "documents.db")
        storage.create_document(conn, doc_id="selftest", source_pdf=root / "s.pdf",
                                workdir=str(root), output_dir=str(root))
        para = ("雾从河面上升起来，像一匹缓慢展开的灰布，把对岸的灯火一层层裹进去。"
                "林秋站在桥栏边，数着远处驳船上的灯。")
        blocks = []
        for page in range(3):
            blocks.append(models.TextBlock(
                page_number=page, block_id=models.TextBlock.make_block_id(page, 0),
                original_text=f"第 {page + 1} 章 标题", confidence=1.0))
            blocks.append(models.TextBlock(
                page_number=page, block_id=models.TextBlock.make_block_id(page, 1),
                original_text=para, confidence=0.9))
        storage.insert_blocks(conn, blocks, "selftest")
        storage.replace_chapters(conn, "selftest", [
            models.Chapter(title=f"第 {i + 1} 章 标题", paragraphs=[
                f"第 {i + 1} 章 标题", para], page_start=i, source="heuristic")
            for i in range(3)])

        try:
            from .config import DocConfig
        except ImportError:
            from config import DocConfig  # type: ignore[no-redef]
        cfg = DocConfig(pdf="", doc_root=str(root), doc_id="selftest")
        out = ebook_builder.build_epub(conn, cfg, "selftest", root / "selftest.epub")
        storage.record_output(conn, document_id="selftest", fmt="epub", path=out,
                              size_bytes=out.stat().st_size)

        report = check_document(conn, cfg, "selftest")
        say(f"# check_epub = {check_epub(out)}")
        say(f"# check_document → verdict={report.verdict} score={report.score} "
            f"warnings={len(report.warnings)} errors={len(report.errors)}")
        say("")
        say(report_to_markdown(report))

        broken = check_epub(root / "不存在.epub")
        say(f"# 缺失文件 → {broken['errors']}")
        pair = check_output_pair(out, root / "selftest.azw3")
        say(f"# 缺 azw3 → {pair['errors']}")
        (root / "selftest.azw3").write_bytes(b"x" * (out.stat().st_size))
        pair2 = check_output_pair(out, root / "selftest.azw3")
        say(f"# 造一个同尺寸假 azw3 → exists={pair2['exists']} ratio={pair2['ratio']}")
        conn.close()

    models.emit_log("quality_checker.py 自测完成", level="info")
