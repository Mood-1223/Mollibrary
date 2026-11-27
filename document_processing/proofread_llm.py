"""【可选】LLM proofreading of OCR text — **disabled by default** (requirement #7).

Nothing in here runs unless ``config.proofread.enabled`` is true.  Even then it
only ever writes ``corrections(corrected_by='llm')`` rows with ``provenance``,
so ``revert_llm_page`` / ``revert_all_llm`` (``correction.py``) can undo the
whole pass in one click and ``ocr_blocks.original_text`` stays byte-identical
throughout (requirements #5/#6/#7).

Three rules make the pass safe to run over a whole book:

1. **Human edits win.**  Blocks whose ``text_origin`` is ``human`` are never
   sent to the model — an LLM rewriting what a person just typed is the one
   outcome this subsystem may never produce.  ``original`` and ``llm`` blocks
   are eligible (re-running refines a previous machine pass).
2. **Line-count protocol.**  Input is numbered ``1. … N.`` and the reply must
   reproduce exactly those N numbers.  Anything else — a short reply, a
   renumbered reply, prose ("好的，以下是修改后的内容："), a stray unparsable
   line — means the **entire batch keeps its original text** (``failed_batches``
   counts it).  Dropping a paragraph is always worse than keeping a typo.
3. **Only real diffs are written.**  Unchanged lines produce no ``corrections``
   row, so the diff view shows exactly what the model touched.

Network: ``openai`` is imported *inside* :func:`make_complete_fn` (CONTRACT
rule #2), the default backend is local Ollama on the loopback interface, and
every test injects a fake ``complete_fn`` — nothing here reaches the network in
a test run.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable, Optional

try:
    from . import models, storage
except ImportError:  # 直接以脚本方式运行（python document_processing/proofread_llm.py）
    import models  # type: ignore[no-redef]
    import storage  # type: ignore[no-redef]

logger = logging.getLogger(__name__)

#: 改一次 system 提示就 +1，写进 provenance，便于回滚/比较某次校对到底用了什么规则
SYSTEM_PROMPT_VER = "v1"

#: Ollama 的 OpenAI 兼容端点（只允许回环，硬性要求 #8/#15：不上传云端）
OLLAMA_DEFAULT_API_BASE = "http://127.0.0.1:11434/v1"
OLLAMA_SENTINEL_KEY = "ollama"

#: 首次之外的重试次数与退避秒数（2/4/8）
MAX_RETRIES = 3
RETRY_BACKOFF = (2.0, 4.0, 8.0)

# 契约给的是 ``[.、)]``；中文小模型很爱输出全角 ``）``，一并接受（更宽容，
# 只会少判 None，不会把没有编号的散文误判成编号行）。
NUMBER_PREFIX_RE = re.compile(r"^\s*(\d+)[.、)）]\s*")
_FENCE_RE = re.compile(r"^\s*```.*$")

CompleteFn = Callable[..., str]


# ---------------------------------------------------------------------------
# Backend
# ---------------------------------------------------------------------------


def make_complete_fn(cfg, proxy: Optional[str] = None) -> CompleteFn:
    """Build ``complete_fn(messages, temperature=None) -> str`` for ``cfg``.

    ``cfg`` is a :class:`~document_processing.config.ProofreadConfig`
    (duck-typed: backend / api_base / api_key / model_name / temperature).

    * ``backend == "ollama"`` — loopback defaults, key is the ``"ollama"``
      sentinel (Ollama ignores it, the SDK requires something non-empty).
    * ``backend == "api"`` — ``api_base`` + ``api_key`` + ``model_name`` are
      all mandatory; a missing one raises ``RuntimeError`` with the exact knob
      to set, because silently falling back to a cloud endpoint would send the
      user's book somewhere they never pointed it.

    ``proxy`` **only** changes the httpx client handed to the SDK; it never
    becomes a default and never touches paths/config discovery.
    """
    backend = str(getattr(cfg, "backend", "ollama") or "ollama").strip().lower()
    api_base = getattr(cfg, "api_base", None)
    api_key = getattr(cfg, "api_key", None)
    model = getattr(cfg, "model_name", None) or os.environ.get("MOL_PROOFREAD_MODEL")
    temperature = getattr(cfg, "temperature", 0.1)

    if backend == "ollama":
        api_base = api_base or OLLAMA_DEFAULT_API_BASE
        api_key = api_key or OLLAMA_SENTINEL_KEY
    elif backend == "api":
        missing = [n for n, v in (("--proofread-api-base/api_base", api_base),
                                  ("--proofread-api-key/api_key", api_key),
                                  ("--proofread-model/model_name", model)) if not v]
        if missing:
            raise RuntimeError(
                "LLM 校对后端为 api，但缺少：" + "、".join(missing) +
                "。请在命令行显式指定，或写入 --config JSON 的 "
                '{"proofread": {"backend": "api", "api_base": …, "api_key": …, '
                '"model_name": …}}（api_key 建议放 JSON，别出现在进程参数里）。')
    else:
        raise RuntimeError(f"未知的 proofread.backend：{backend!r}（可选：ollama | api）")
    if not model:
        raise RuntimeError(
            "未指定 LLM 校对模型。请用 --proofread-model 指定一个模型名"
            "（本机 Ollama 可用 `ollama list` 查看，例如 qwen3:4b）。")

    try:
        from openai import OpenAI  # 惰性 import（CONTRACT 规则 #2）
    except ImportError as exc:  # pragma: no cover - 取决于环境
        raise RuntimeError("缺少 openai，请执行: pip install openai") from exc

    client_kwargs: dict[str, Any] = {"api_key": api_key, "base_url": api_base}
    if proxy:
        try:
            import httpx
        except ImportError as exc:  # pragma: no cover - openai 的既有依赖
            raise RuntimeError("缺少 httpx（代理支持需要它），请执行: pip install httpx") from exc
        client_kwargs["http_client"] = httpx.Client(proxy=str(proxy), timeout=120.0)
    client = OpenAI(**client_kwargs)
    default_temperature = float(temperature or 0.1)

    def complete_fn(messages: list[dict], temperature: Optional[float] = None) -> str:
        """Chat completion with 3 retries and 2/4/8 s backoff."""
        temp = float(temperature) if temperature is not None else default_temperature
        last: Optional[BaseException] = None
        for attempt in range(MAX_RETRIES + 1):
            try:
                resp = client.chat.completions.create(
                    model=str(model), messages=messages, temperature=temp)
                text = ""
                choice = (getattr(resp, "choices", None) or [None])[0]
                if choice is not None:
                    msg = getattr(choice, "message", None)
                    text = str(getattr(msg, "content", "") or "")
                if not text.strip():
                    raise ValueError("模型返回空内容")
                return text
            except Exception as exc:  # noqa: BLE001 - 网络/SDK 异常形态太多，统一重试
                last = exc
                if attempt < MAX_RETRIES:
                    delay = RETRY_BACKOFF[min(attempt, len(RETRY_BACKOFF) - 1)]
                    logger.warning("LLM 校对第 %s 次调用失败（%s），%ss 后重试",
                                   attempt + 1, exc, delay)
                    time.sleep(delay)
        raise RuntimeError(f"LLM 校对调用失败（已重试 {MAX_RETRIES} 次）：{last}")

    return complete_fn


# ---------------------------------------------------------------------------
# Prompt / parsing (pure — no DB, no network)
# ---------------------------------------------------------------------------

# ★ 两段提示词都用三引号真实换行，而不是 ``"…:\n"``：
#   ``tests/test_doc_no_network.py`` 用 ``[A-Za-z]:\\`` 扫 Windows 绝对路径，
#   ``"OCR:\n"`` 里的 ``R:\`` 会被它当成路径误报。文本内容一模一样。
_SYSTEM_ZH = """你是一个** OCR 校对工具**，不是改写工具。请只修正 OCR 造成的明显错误：
1. 错字、漏字、多字（识别错的字形，如「己/已」、「曰/日」）；
2. 串行、错位造成的文字粘连；
3. 多余的空格、异常的标点宽度。

严格禁止：
· 禁止改写句式、调整语序、润色、替换同义词；
· 禁止增删任何语义内容（不许加词、删词、补全句子、补标点）；
· 禁止翻译（中文保持中文，英文保持英文）；
· 禁止合并或拆分段落；
· 拿不准的地方**原样保留**，宁可不改也不要改错。

输出格式要求（必须完全满足，否则本次结果会被整体丢弃）：
· 输出的**行数必须与输入完全一致**，一一对应；
· 每行以 `N. ` 开头，N 为**输入行的行号**，不要重新编号、不要跳号；
· 每行只输出该行修正后的文本，不要任何解释、前言或总结；
· 不要使用 Markdown 代码围栏。"""

_SYSTEM_EN = """You are an **OCR correction tool**, not a rewriting tool.
Fix only damage caused by OCR:
1. obviously misrecognised / missing / duplicated characters;
2. text glued together by column bleed or line-merge artefacts;
3. stray spaces and abnormal punctuation width.

Strictly forbidden:
- rephrasing, reordering, polishing or swapping synonyms;
- adding or removing meaning (no new words, no deletions, no completing sentences,
  no added punctuation);
- translating (keep the language of each line as-is);
- merging or splitting paragraphs;
- when in doubt, keep the line **verbatim**: a typo beats a wrong edit.

Output format (must be satisfied exactly, or the whole batch is discarded):
- output **exactly the same number of lines** as the input, one-to-one;
- each line starts with `N. ` where N is the **input line number** — do not renumber
  and do not skip numbers;
- each line contains only the corrected text of that line, no preamble, explanation
  or summary;
- no Markdown code fences."""


def build_prompt(paragraphs: list[str], lang: Optional[str] = None) -> list[dict]:
    """System + user messages for one batch (language picked by ``cjk_ratio``).

    ``lang`` is only a tiebreaker for an empty/ambiguous batch; the body's own
    CJK share decides, so a Chinese book with a few English chapters still gets
    the Chinese instructions (and — critically — is told **not** to translate).
    """
    joined = "\n".join(str(p) for p in paragraphs)
    ratio = models.cjk_ratio(joined)
    if ratio == 0.0:
        use_zh = str(lang or "").lower().startswith("zh")
    else:
        use_zh = ratio >= 0.2
    system = _SYSTEM_ZH if use_zh else _SYSTEM_EN
    numbered = "\n".join(f"{i}. {p}" for i, p in enumerate(paragraphs, start=1))
    user = (f"以下是按阅读顺序编号的 {len(paragraphs)} 段文本。"
            f"请逐行修正 OCR 错误，输出必须正好 {len(paragraphs)} 行，"
            f"行号与输入一致。\n\n{numbered}") if use_zh else (
        f"Below are {len(paragraphs)} numbered paragraphs in reading order. "
        f"Correct OCR damage line by line; output exactly {len(paragraphs)} "
        f"lines with the same numbering.\n\n{numbered}")
    return [{"role": "system", "content": system},
            {"role": "user", "content": user}]


def parse_numbered_output(raw: str, expected: int) -> Optional[list[str]]:
    """Parse ``1. … N.`` output; return ``None`` unless it is exactly trustworthy.

    Rejected (→ caller keeps the original text): a missing line, an extra
    line, a duplicate number, a number outside ``1..expected``, an empty
    reply, or any unprefixed prose line.  ``None`` is the safe answer — the
    cost of a discarded batch is one more typo, the cost of a wrong parse is a
    silently mangled paragraph in a published book.
    """
    if expected <= 0:
        return []
    if raw is None or not str(raw).strip():
        return None
    lines: list[str] = []
    for line in str(raw).splitlines():
        if _FENCE_RE.match(line):          # 剥 ``` / ```text 围栏行
            continue
        if not line.strip():
            continue
        lines.append(line)
    out: dict[int, str] = {}
    for line in lines:
        m = NUMBER_PREFIX_RE.match(line)
        if not m:
            return None                    # 混入无编号的散文 → 整批作废
        num = int(m.group(1))
        if num < 1 or num > expected or num in out:
            return None                    # 越界或重复行号 → 整批作废
        out[num] = line[m.end():].rstrip()
    if len(out) != expected:
        return None                        # 行数不符（缺行）→ 整批作废
    return [out[i] for i in range(1, expected + 1)]


# ---------------------------------------------------------------------------
# The pass
# ---------------------------------------------------------------------------


def _checkpoint_path(cfg, batch_no: int) -> Path:
    return Path(cfg.checkpoint_dir()) / f"proofread_batch_{batch_no:04d}.json"


def _batch_signature(pcfg) -> dict:
    """什么配置下跑成的这一批 —— 换了模型/提示词/批大小，旧断点就不算数。

    pipeline 的 ``proofread.scope`` 指纹只在**整阶段**级别比对，而且阶段一旦
    ``done`` 就不再进来；批级断点若不看配置，换了模型 resume 会把新模型彻底
    跳过（写了 checkpoint 却从没真的用新配置跑过）。
    """
    return {
        "backend": str(getattr(pcfg, "backend", "ollama")),
        "model": str(getattr(pcfg, "model_name", "") or ""),
        "prompt_ver": str(getattr(pcfg, "prompt_ver", SYSTEM_PROMPT_VER)),
        "batch_paragraphs": int(getattr(pcfg, "batch_paragraphs", 15) or 15),
        "batch_chars": int(getattr(pcfg, "batch_chars", 4000) or 4000),
        "temperature": float(getattr(pcfg, "temperature", 0.1) or 0.1),
    }


def _anchors(batch: list[dict]) -> tuple[Optional[str], Optional[str]]:
    """批次首尾块的 ``"{page}:{block_id}"`` —— 断点属于哪些块的凭据。"""
    if not batch:
        return None, None
    first = f"{batch[0]['page_number']}:{batch[0]['block_id']}"
    last = f"{batch[-1]['page_number']}:{batch[-1]['block_id']}"
    return first, last


def _batch_already_done(cfg, pcfg, index: int, batch: list[dict]) -> bool:
    """Is this batch's checkpoint still valid for today's config and blocks?"""
    path = _checkpoint_path(cfg, index)
    if not path.is_file():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False                      # 半截/损坏的断点：重跑，别信它
    if str(data.get("status")) != "done":
        return False                      # 上次没成功（失败/无法解析）→ 重试
    sig = _batch_signature(pcfg)
    if data.get("signature") != sig:
        return False
    first, last = _anchors(batch)
    return data.get("first_block") == first and data.get("last_block") == last


def _atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _candidates(conn, document_id: str,
                page_numbers: Optional[list[int]]) -> tuple[list[dict], int]:
    """``(body blocks eligible for machine proofreading, 被保护的人工校正块数)``.

    ★ ``text_origin == 'human'`` is filtered out here — this is the whole
    guarantee that an LLM pass can never overwrite a human correction.
    """
    wanted = None if page_numbers is None else {int(p) for p in page_numbers}
    out: list[dict] = []
    protected = 0
    for row in storage.iter_effective_book(conn, document_id, body_only=True):
        if wanted is not None and int(row["page_number"]) not in wanted:
            continue
        if str(row.get("text_origin") or "original") not in ("original", "llm"):
            protected += 1               # 人工已校正：LLM 永不得覆盖（要求 #7）
            continue
        text = str(row.get("effective_text") or "")
        if not text.strip():
            continue  # 空块没什么可校对，写回也是噪音
        out.append(row)
    return out, protected


def _make_batches(rows: list[dict], max_items: int, max_chars: int) -> list[list[dict]]:
    """Group by count **and** chars (either limit flushes the batch).

    A single block longer than ``max_chars`` still becomes its own batch:
    dropping it would silently leave that paragraph unproofread, and sending it
    alone is just a slow request.
    """
    limit_items = max(1, int(max_items))
    limit_chars = max(1, int(max_chars))
    batches: list[list[dict]] = []
    current: list[dict] = []
    chars = 0
    for row in rows:
        size = len(str(row.get("effective_text") or ""))
        if current and (len(current) >= limit_items or chars + size > limit_chars):
            batches.append(current)
            current, chars = [], 0
        current.append(row)
        chars += size
    if current:
        batches.append(current)
    return batches


def proofread_blocks(conn, cfg, document_id: str,
                     page_numbers: Optional[list[int]] = None, *,
                     complete_fn: Optional[CompleteFn] = None,
                     on_progress: Optional[Callable[[int, int], None]] = None) -> dict:
    """Run the optional LLM pass; returns ``{batches, changed, unchanged, failed_batches, pages}``.

    ``cfg`` is the pipeline's :class:`DocConfig` (``cfg.proofread`` holds the
    backend settings, ``cfg.checkpoint_dir()`` the resume markers).  Called by
    ``pipeline._st_proofread`` with three positional arguments.
    """
    pcfg = cfg.proofread
    if complete_fn is None:
        complete_fn = make_complete_fn(pcfg, proxy=getattr(cfg, "proxy", None))

    doc = storage.get_document(conn, document_id) or {}
    lang = doc.get("language") or getattr(cfg, "language", None)
    rows, protected = _candidates(conn, document_id, page_numbers)
    batches = _make_batches(rows, int(getattr(pcfg, "batch_paragraphs", 15) or 15),
                            int(getattr(pcfg, "batch_chars", 4000) or 4000))
    total = len(batches)
    resume = bool(getattr(cfg, "resume", True))

    stats = {"batches": 0, "changed": 0, "unchanged": 0, "failed_batches": 0,
             "pages": [], "skipped": protected, "resumed": 0, "total_batches": total}
    touched: set[int] = set()

    for index, batch in enumerate(batches):
        if resume and _batch_already_done(cfg, pcfg, index, batch):
            # 上一轮用**同样的配置、同样的块**已经跑完这一批：不重跑、也不再花钱
            stats["resumed"] += 1
            if on_progress:
                on_progress(index + 1, total)
            models.emit_progress("proofread", index + 1, total, msg="已完成批次（跳过）")
            continue
        texts = [str(r.get("effective_text") or "") for r in batch]
        try:
            raw = complete_fn(build_prompt(texts, lang),
                              temperature=getattr(pcfg, "temperature", 0.1))
        except Exception as exc:  # noqa: BLE001 - 单批失败不拖垮整本书
            stats["failed_batches"] += 1
            models.emit_log(f"第 {index + 1} 批校对调用失败，已保留原文：{exc}", "warn")
            _write_batch_checkpoint(cfg, pcfg, index, batch, status="failed", error=str(exc))
            if on_progress:
                on_progress(index + 1, total)
            continue

        parsed = parse_numbered_output(raw, len(texts))
        if parsed is None:
            stats["failed_batches"] += 1
            models.emit_log(f"第 {index + 1} 批校对结果无法解析，已保留原文", "warn")
            _write_batch_checkpoint(cfg, pcfg, index, batch, status="unparsable")
            if on_progress:
                on_progress(index + 1, total)
            continue

        changed_here = 0
        provenance = {"backend": getattr(pcfg, "backend", "ollama"),
                      "model": getattr(pcfg, "model_name", None),
                      "prompt_ver": getattr(pcfg, "prompt_ver", SYSTEM_PROMPT_VER),
                      "ts": time.time(), "batch": index}
        for row, before, after in zip(batch, texts, parsed):
            if after == before:
                stats["unchanged"] += 1
                continue
            if not after.strip() and before.strip():
                # ★ 绝不丢字：模型把整段判成空白 → 保留原文（计入未改动）
                stats["unchanged"] += 1
                models.emit_log(
                    f"第 {int(row['page_number']) + 1} 页块 {row['block_id']} 的校对结果为空，"
                    f"已保留原文", "warn")
                continue
            storage.upsert_correction(
                conn, document_id=document_id, page_number=int(row["page_number"]),
                block_id=str(row["block_id"]), corrected_text=after,
                corrected_by="llm", provenance=provenance)
            stats["changed"] += 1
            changed_here += 1
            touched.add(int(row["page_number"]))
        stats["batches"] += 1
        _write_batch_checkpoint(cfg, pcfg, index, batch, status="done",
                                changed=changed_here, size=len(batch))
        if on_progress:
            on_progress(index + 1, total)
        models.emit_progress("proofread", index + 1, total,
                             msg=f"第 {index + 1}/{total} 批：改动 {changed_here} 段")

    stats["pages"] = sorted(touched)
    return stats


def _write_batch_checkpoint(cfg, pcfg, index: int, batch: list[dict], *,
                            status: str, changed: int = 0, size: int = 0,
                            error: Optional[str] = None) -> None:
    """Per-batch marker so ``--resume`` never re-pays for a finished batch.

    Only ``status == "done"`` markers are honoured on resume (see
    :func:`_batch_already_done`); a failed batch overwrites the old marker so
    the next run retries it.
    """
    path = _checkpoint_path(cfg, index)
    first, last = _anchors(batch)
    try:
        _atomic_write_json(path, {
            "batch": index,
            "status": status,
            "changed": changed,
            "blocks": size or len(batch),
            "first_block": first,
            "last_block": last,
            "signature": _batch_signature(pcfg),
            "ts": time.time(),
            "error": error,
        })
    except OSError as exc:  # 断点写不下去不该中断校对
        logger.warning("校对断点写入失败（%s）：%s", path, exc)


# ---------------------------------------------------------------------------
# Self-test entry (run: python document_processing/proofread_llm.py)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import tempfile

    say = lambda s: print(s, file=sys.stderr)  # noqa: E731

    try:
        from .config import DocConfig, ProofreadConfig  # noqa: E402
    except ImportError:  # 脚本模式下没有包上下文
        from config import DocConfig, ProofreadConfig  # type: ignore[no-redef]  # noqa: E402

    say("# proofread_llm.py self-test（假 complete_fn，绝不联网）")
    say(f"# 默认开关 = {ProofreadConfig().enabled}（硬性要求 #7：默认必须为 False）")

    # --- 纯函数部分 ---
    p = build_prompt(["这是一段中文 OCR 文本。", "它有两行。"], "zh")
    say(f"# build_prompt(zh) → {len(p)} 条消息，system 前 24 字：{p[0]['content'][:24]!r}")
    p_en = build_prompt(["This is an OCR sentence.", "It has two lines."], None)
    say(f"# build_prompt(en) → system 前 24 字：{p_en[0]['content'][:24]!r}")
    # 样例先算再打印：f-string 表达式里的反斜杠是 3.12+ 语法，CONTRACT 只要求 3.10
    samples = {
        "正常": "1. 甲\n2. 乙",
        "带围栏": "```text\n1. 甲\n2. 乙\n```",
        "行数不足": "1. 甲",
        "行号重复": "1. 甲\n1. 乙",
        "完全垃圾": "抱歉，我不会做这件事。",
    }
    for label, raw in samples.items():
        say(f"# parse {label} → {parse_numbered_output(raw, 2)}")

    def fake(messages, temperature=None):  # 每行加一个「修」字
        body = messages[-1]["content"].split("\n\n", 1)[1]
        out = []
        for line in body.splitlines():
            m = NUMBER_PREFIX_RE.match(line)
            out.append(f"{m.group(1)}. {line[m.end():]}修" if m else line)
        return "\n".join(out)

    with tempfile.TemporaryDirectory() as td:
        cfg = DocConfig(pdf="", doc_root=td, doc_id="selftest", ocr="off")
        cfg.ensure_dirs()
        conn = storage.open_db(cfg.db_path())
        storage.create_document(conn, doc_id="selftest", source_pdf=Path(td) / "s.pdf",
                                workdir=td, output_dir=td)
        blocks = [models.TextBlock(page_number=0, block_id=f"p0000b{i:03d}",
                                   original_text=f"第{i}段原文，有个错自。", confidence=0.8,
                                   source_type="ocr") for i in range(3)]
        storage.insert_blocks(conn, blocks, "selftest")
        # 人工校正过的块必须被跳过
        storage.upsert_correction(conn, document_id="selftest", page_number=0,
                                  block_id="p0000b000", corrected_text="人工校过的句子。",
                                  corrected_by="human")

        st = proofread_blocks(conn, cfg, "selftest", complete_fn=fake)
        say(f"# stats = {json.dumps(st, ensure_ascii=False)}")
        origins = {r["block_id"]: r["text_origin"]
                   for r in storage.iter_effective_book(conn, "selftest", body_only=False)}
        say(f"# 各块 text_origin = {origins}")
        say(f"# 断点文件 = {sorted(x.name for x in cfg.checkpoint_dir().iterdir())}")

        calls: list[int] = []

        def counting(messages, temperature=None):
            calls.append(1)
            return fake(messages, temperature)

        st2 = proofread_blocks(conn, cfg, "selftest", complete_fn=counting)
        say(f"# resume 再跑一次 → complete_fn 调用 {len(calls)} 次，stats={json.dumps(st2, ensure_ascii=False)}")
        conn.close()

    models.emit_log("proofread_llm.py 自测完成", level="info")
