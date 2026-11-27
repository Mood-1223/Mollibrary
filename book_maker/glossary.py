"""Per-book terminology database (glossary) support.

This module is intentionally dependency-free: it must NOT import anything
from ``book_maker.translator`` (or the loaders) so that both the translators
and the WebUI server can import it without creating circular imports.

Responsibilities:

* locate / read / write the per-book terms file
  (``{book_dir}/.{book_stem}.terms.json``, same directory rule as the
  resume ``.bin`` files);
* robustly parse the JSON array a model returns during the prescan
  (fence stripping, bracket slicing, per-entry validation);
* merge / select / format terms for injection into translation prompts;
* drive the prescan itself (:func:`ensure_glossary`), batching paragraphs
  and saving after every batch so an interrupted prescan keeps its work.

All prescan progress is printed with a ``[术语]`` prefix so the WebUI log
stream (subprocess stdout -> SSE) can surface it to the frontend.
"""

import json
import os
import re
from datetime import datetime
from pathlib import Path

TERMS_VERSION = 1
MAX_TERMS = 300  # total cap per book
MAX_TERMS_PER_REQUEST = 12  # injection cap per translation request
GLOSSARY_BLOCK_MAX_CHARS = 1000
BATCH_PARAGRAPHS = 60  # paragraphs per extraction call
BATCH_CHARS = 8000  # char cap per batch (split early when exceeded)
MAX_SCAN_PARAGRAPHS = 1500  # prescan cost cap (~25 API calls worst case)
MAX_TERMS_PER_BATCH = 25  # ask the model for at most this many per batch

EXTRACT_SYSTEM_MSG = (
    "You are a terminology extractor for literary translation. "
    "Output ONLY a JSON array."
)

EXTRACT_USER_PROMPT = """Extract proper nouns from the text below to build a glossary for a literary translation into {language}.

Rules:
1. Include proper nouns and special terms: characters, places, organizations, works, and recurring invented/special terms specific to this work.
2. "src" must be written EXACTLY as the term appears in the text (same spelling and capitalization).
3. "dst" must be the translation of the term into {language}.
4. Optional "note" may classify the term (人物/地名/组织/作品/术语).
5. Exclude ordinary common dictionary words that do not need a fixed translation.
6. Return at most {max_items} entries, the most important/recurring ones first.
7. Output ONLY a JSON array, no markdown fences and no other text, in this exact shape:
[{{"src": "...", "dst": "...", "note": "..."}}, ...]

Text:
{text}"""

STRICT_RETRY_MSG = "Return ONLY the JSON array, no other text."


# ---------------------------------------------------------------------------
# File IO
# ---------------------------------------------------------------------------


def terms_path_for(book_path):
    """Return the per-book terms file path: ``{dir}/.{stem}.terms.json``.

    Same directory rule as the resume ``.bin`` sidecar files.
    """
    book_path = Path(book_path)
    return book_path.parent / f".{book_path.stem}.terms.json"


def _normalize_term(item):
    """Validate one raw term dict; return a normalized dict or None."""
    if not isinstance(item, dict):
        return None
    src = str(item.get("src") or "").strip()
    dst = str(item.get("dst") or "").strip()
    if not src or not dst:
        return None
    term = {"src": src, "dst": dst}
    note = item.get("note")
    if note:
        note = str(note).strip()
        if note:
            term["note"] = note
    count = item.get("count")
    if isinstance(count, int) and count > 0:
        term["count"] = count
    return term


def load_terms(path):
    """Load terms from ``path``.

    Never raises: a missing or corrupt file prints a ``[术语]`` warning and
    yields ``[]``. Unknown schema versions are treated as empty.
    """
    path = Path(path)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        print(f"[术语] 警告：术语文件不存在：{path}")
        return []
    except Exception as e:
        print(f"[术语] 警告：术语文件无法解析，已忽略：{path}（{e}）")
        return []

    if not isinstance(data, dict):
        print(f"[术语] 警告：术语文件格式错误，已忽略：{path}")
        return []
    if data.get("version") != TERMS_VERSION:
        print(
            f"[术语] 警告：术语文件版本未知（version={data.get('version')!r}），"
            f"已忽略：{path}"
        )
        return []

    raw_terms = data.get("terms")
    if not isinstance(raw_terms, list):
        print(f"[术语] 警告：术语文件缺少 terms 列表，已忽略：{path}")
        return []

    terms = []
    seen = set()
    for item in raw_terms:
        term = _normalize_term(item)
        if term is None:
            continue
        key = term["src"].lower()
        if key in seen:
            continue
        seen.add(key)
        terms.append(term)
    return terms


def save_terms(path, book_name, language, terms, source="prescan"):
    """Atomically write the terms file (temp file + ``os.replace``)."""
    path = Path(path)
    clean_terms = []
    seen = set()
    for item in terms or []:
        term = _normalize_term(item)
        if term is None:
            continue
        key = term["src"].lower()
        if key in seen:
            continue
        seen.add(key)
        clean_terms.append(term)

    data = {
        "version": TERMS_VERSION,
        "book": str(book_name),
        "language": str(language or ""),
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source": source,
        "terms": clean_terms,
    }
    tmp = path.parent / f"{path.name}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


# ---------------------------------------------------------------------------
# Parsing / merging / matching
# ---------------------------------------------------------------------------


def parse_terms_json(raw):
    """Best-effort extraction of a terms array from a model response.

    Strips ```json code fences, slices from the first ``[`` to the last
    ``]`` and ``json.loads`` the result. Invalid entries are dropped.
    Returns ``[]`` on any failure.
    """
    if not raw or not isinstance(raw, str):
        return []

    text = raw.strip()
    if "```" in text:
        parts = text.split("```")
        if len(parts) >= 3:
            # keep the (first) fenced block, drop a leading language tag
            text = re.sub(r"^[a-zA-Z]*[ \t]*\r?\n?", "", parts[1])
        else:
            text = text.replace("```", "")

    start = text.find("[")
    end = text.rfind("]")
    if start == -1 or end == -1 or end <= start:
        return []

    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []

    terms = []
    seen = set()
    for item in data:
        term = _normalize_term(item)
        if term is None:
            continue
        key = term["src"].lower()
        if key in seen:
            continue
        seen.add(key)
        terms.append(term)
    return terms


def merge_terms(existing, new, cap=MAX_TERMS):
    """Merge ``new`` terms into ``existing``.

    Dedupes by ``src.strip().lower()``; an already-present entry keeps its
    ``dst`` (existing translation wins) and accumulates ``count``. The
    result is truncated to ``cap`` entries.
    """
    merged = []
    index = {}

    for item in existing or []:
        term = _normalize_term(item)
        if term is None:
            continue
        key = term["src"].lower()
        if key in index:
            continue
        index[key] = len(merged)
        merged.append(term)

    for item in new or []:
        term = _normalize_term(item)
        if term is None:
            continue
        key = term["src"].lower()
        if key in index:
            old = merged[index[key]]
            old["count"] = (old.get("count") or 0) + (term.get("count") or 1)
            continue
        if "count" not in term:
            term["count"] = 1
        index[key] = len(merged)
        merged.append(term)

    return merged[:cap]


def term_appears(src, text):
    """Case-insensitive match of term ``src`` inside ``text``.

    Pure-ASCII terms use word-boundary anchors (re.escape + lookarounds)
    so that e.g. ``in`` does not match inside ``interesting`` — this
    covers short terms too, since those are exactly the worst false-hit
    offenders. Non-ASCII (CJK etc.) terms fall back to plain substring
    matching, which is what zh/ja sources need.
    """
    src = (src or "").strip()
    if not src or not text:
        return False
    if src.isascii():
        pattern = r"(?<!\w)" + re.escape(src) + r"(?!\w)"
        return re.search(pattern, text, re.IGNORECASE) is not None
    return src.lower() in text.lower()


def select_terms(terms, text, max_terms=MAX_TERMS_PER_REQUEST):
    """Pick the terms that appear in ``text``.

    Sorted by ``count`` descending (entries without a count keep their
    file order among themselves, thanks to the stable sort), capped at
    ``max_terms``.
    """
    if not terms or not text:
        return []
    matched = [t for t in terms if term_appears(t.get("src", ""), text)]
    matched.sort(key=lambda t: -(t.get("count") or 0))
    return matched[:max_terms]


def format_glossary_block(terms):
    """Render matched terms as a prompt block, truncated to <= 1000 chars.

    Returns ``""`` for an empty selection.
    """
    parts = [
        f"{t['src']}→{t['dst']}"
        for t in terms or []
        if t.get("src") and t.get("dst")
    ]
    if not parts:
        return ""
    block = (
        "Terminology — use these EXACT translations for these terms: "
        + "; ".join(parts)
    )
    if len(block) > GLOSSARY_BLOCK_MAX_CHARS:
        block = block[:GLOSSARY_BLOCK_MAX_CHARS]
    return block


# ---------------------------------------------------------------------------
# Prescan
# ---------------------------------------------------------------------------


def _complete(translate_model, messages):
    """Single-shot completion; degrades to translate() for exotic backends."""
    if hasattr(translate_model, "complete_messages"):
        return translate_model.complete_messages(messages)
    user_prompt = "\n\n".join(
        m["content"] for m in messages if m.get("role") == "user"
    )
    try:
        return translate_model.translate(user_prompt, False)
    except TypeError:
        # translators whose translate() only accepts the text argument
        return translate_model.translate(user_prompt)


def _is_explicit_empty_array(raw):
    """True when the model answered a literal ``[]`` (valid: no terms)."""
    if not raw:
        return False
    compact = re.sub(r"```(?:json)?|```", "", raw, flags=re.IGNORECASE)
    return compact.strip().replace(" ", "").replace("\n", "").replace("\r", "") == "[]"


def extract_terms_from_batch(translate_model, batch_text, language, existing_srcs=None):
    """Ask the model for the proper nouns in one batch of paragraphs.

    On an unparseable answer one strict re-ask is made; a second failure
    yields ``[]`` (the caller then skips the batch). API errors propagate
    to the caller, which catches them per batch.
    """
    user_prompt = EXTRACT_USER_PROMPT.format(
        language=language or "the target language",
        max_items=MAX_TERMS_PER_BATCH,
        text=batch_text,
    )
    messages = [
        {"role": "system", "content": EXTRACT_SYSTEM_MSG},
        {"role": "user", "content": user_prompt},
    ]

    raw = _complete(translate_model, messages)
    terms = parse_terms_json(raw)
    if not terms and not _is_explicit_empty_array(raw):
        # one strict retry
        raw = _complete(
            translate_model,
            messages + [{"role": "user", "content": STRICT_RETRY_MSG}],
        )
        terms = parse_terms_json(raw)

    if not terms:
        return []
    if existing_srcs:
        terms = [
            t for t in terms if t["src"].strip().lower() not in existing_srcs
        ]
    return terms[:MAX_TERMS_PER_BATCH]


def _chunk_paragraphs(paragraphs):
    """Split paragraphs into batches of <= BATCH_PARAGRAPHS / BATCH_CHARS."""
    batches = []
    current = []
    current_chars = 0
    for raw in paragraphs:
        text = str(raw).strip()
        if not text or text.isdigit():
            continue
        if current and (
            len(current) >= BATCH_PARAGRAPHS
            or current_chars + len(text) > BATCH_CHARS
        ):
            batches.append(current)
            current = []
            current_chars = 0
        current.append(text)
        current_chars += len(text)
    if current:
        batches.append(current)
    return batches


def ensure_glossary(book_path, translate_model, paragraphs, *, refresh=False):
    """Return the book's terms, prescanning to build them when needed.

    * Terms file exists and ``refresh`` is False -> reuse (resume path).
    * Otherwise prescan ``paragraphs`` (list or generator) and save after
      every batch so an interrupted run keeps its progress.
    * Any per-batch API error is caught and skipped; zero terms degrades
      to unglossed translation (returns ``[]``).
    """
    path = terms_path_for(book_path)
    if path.exists() and not refresh:
        terms = load_terms(path)
        print(f"[术语] 复用已有术语库：{len(terms)} 条（{path.name}）")
        return terms

    book_path = Path(book_path)
    language = getattr(translate_model, "language", "") or ""
    print("[术语] 开始预扫描，提取专有名词术语…")

    def _limited():
        count = 0
        for p in paragraphs:
            if count >= MAX_SCAN_PARAGRAPHS:
                break
            yield p
            count += 1

    batches = _chunk_paragraphs(_limited())
    total = len(batches)
    if total == 0:
        print("[术语] 没有可扫描的段落，跳过术语库生成")
        return []

    terms = []
    existing_srcs = set()
    for i, batch in enumerate(batches, start=1):
        try:
            new = extract_terms_from_batch(
                translate_model, "\n".join(batch), language, existing_srcs
            )
        except Exception as e:
            print(f"[术语] 批次 {i}/{total} 提取失败，跳过：{e}")
            continue
        terms = merge_terms(terms, new, MAX_TERMS)
        existing_srcs = {t["src"].strip().lower() for t in terms}
        # save after EVERY batch: crash-safe, atomic
        try:
            save_terms(path, book_path.name, language, terms, source="prescan")
        except Exception as e:
            print(f"[术语] 批次 {i}/{total} 保存失败：{e}")
        print(f"[术语] 批次 {i}/{total}：+{len(new)} 条（累计 {len(terms)}）")

    if not terms:
        print("[术语] 未提取到任何术语，将以无术语库方式继续翻译")
        return []

    print(f"[术语] 术语库就绪：{len(terms)} 条 → {path}")
    return terms
