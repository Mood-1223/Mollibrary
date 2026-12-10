"""Ordered cross-language EPUB alignment. The encoder never generates text."""
from __future__ import annotations

from functools import lru_cache
from math import log
from pathlib import Path
import re
from threading import Lock
from time import perf_counter
from zipfile import ZipFile

from book_maker import epub_merge as merge

_ENCODER_GUARD = Lock()
MAX_CHAPTER_BLOCKS = 600
SHAPES = ((1, 1), (1, 2), (1, 3), (1, 4), (2, 1), (3, 1))


@lru_cache(maxsize=1)
def _encoder(model_dir: Path, model_name: str = "e5"):
    try:
        import onnxruntime as ort
        from tokenizers import Tokenizer
    except ImportError as exc:
        raise merge.MergeError("请安装引用译本对齐依赖 requirements-alignment.txt。") from exc
    model, tokens = model_dir / "model_quantized.onnx", model_dir / "tokenizer.json"
    if not model.is_file() or not tokens.is_file():
        raise merge.MergeError("本地对齐模型尚未准备好，请按 README 下载对齐组件，或使用手动配对。")
    tokenizer = Tokenizer.from_file(str(tokens))
    projection = None
    if model_name == "labse":
        from safetensors.numpy import load_file
        projection = load_file(str(model_dir / "model.safetensors"))
    tokenizer.enable_truncation(max_length=256 if projection is not None else 384)
    pad = "[PAD]" if projection is not None else "<pad>"
    tokenizer.enable_padding(pad_id=tokenizer.token_to_id(pad), pad_token=pad)
    options = ort.SessionOptions()
    options.intra_op_num_threads = 3
    options.inter_op_num_threads = 1
    session = ort.InferenceSession(str(model), sess_options=options, providers=["CPUExecutionProvider"])
    return tokenizer, session, projection


def vectors(model_dir: Path, texts: list[str], *, model_name: str = "e5"):
    if not texts:
        return []
    with _ENCODER_GUARD:
        tokenizer, session, projection = _encoder(model_dir, model_name)
        import numpy as np
        chunks = []
        for start in range(0, len(texts), 12):
            batch = texts[start:start + 12]
            tokens = tokenizer.encode_batch(batch if projection is not None else ["query: " + text for text in batch])
            ids = np.asarray([row.ids for row in tokens], dtype=np.int64)
            mask = np.asarray([row.attention_mask for row in tokens], dtype=np.int64)
            feed = {"input_ids": ids, "attention_mask": mask}
            if any(entry.name == "token_type_ids" for entry in session.get_inputs()):
                feed["token_type_ids"] = np.zeros_like(ids)
            hidden = session.run(None, feed)[0]
            if projection is None:
                pooled = (hidden * mask[:, :, None]).sum(axis=1) / mask.sum(axis=1, keepdims=True)
            else:
                pooled = np.tanh(hidden[:, 0] @ projection["linear.weight"].T + projection["linear.bias"])
            chunks.append(pooled / np.maximum(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-9))
    return np.concatenate(chunks, axis=0)


_CHAPTER_PREFIX = re.compile(r"^(?:chapter\s+[IVXLCDM\d]+\b|第[一二三四五六七八九十百零〇\d\s]+[章节回])\s*[:.：、-]*\s*", re.I)


def chapter_matches(model_dir: Path, source: list[dict], target: list[dict]) -> list[dict]:
    def titles(rows):
        return [_CHAPTER_PREFIX.sub("", row["title"]).strip() for row in rows]

    # EPUBs with no chapter labels may repeat a book title in every file.
    left = titles(source)
    right = titles(target)
    if not left or not right:
        return []
    n, m = len(left), len(right)
    if n > 400 or m > 400:
        raise merge.MergeError("章节数量过多，请手动选择需要对齐的章节。")
    vec = vectors(model_dir, left + right)
    scores = vec[:n] @ vec[n:].T
    paths = _optimal(n, m, lambda i, j: (
        (1, 1, 1 if left[i].casefold() == right[j].casefold() else float(scores[i, j]) - .76)
        for _ in (None,) if left[i] and right[j]
    ))
    return [{"source_chapter": source[i]["id"], "translation_chapter": target[j]["id"],
             "score": round(float(scores[i, j]), 3)} for i, j, _, _ in paths]


def _optimal(n, m, candidates):
    """Find an ordered path; both editions may have independently skipped blocks."""
    import numpy as np

    values = np.zeros((n + 1, m + 1), dtype=float)
    choices = {}
    for i in range(n - 1, -1, -1):
        for j in range(m - 1, -1, -1):
            best, step = values[i + 1, j], (1, 0)
            if values[i, j + 1] > best:
                best, step = values[i, j + 1], (0, 1)
            for a, b, reward in candidates(i, j):
                if reward <= 0:
                    continue
                scored = values[i + a, j + b] + reward
                if scored > best + 1e-9:
                    best, step = scored, (a, b)
            values[i, j], choices[i, j] = best, step
    rows = []
    i = j = 0
    while i < n and j < m:
        a, b = choices[i, j]
        if a and b:
            rows.append((i, j, a, b))
        i, j = i + a, j + b
    return rows


def _ranges(chapter: merge.Chapter, widths: set[int], source: bool):
    text = []
    ids = {}
    for i, block in enumerate(chapter.paragraphs):
        for width in sorted(widths):
            grouped = chapter.paragraphs[i:i + width]
            if len(grouped) != width:
                continue
            if width > 1 and (source and grouped[0].kind == "quoted"
                              or any(row.kind != grouped[0].kind for row in grouped)):
                continue
            if source:
                try:
                    merge._source_group(chapter, i + 1, i + width)
                except merge.MergeError:
                    if width == 1:
                        raise
                    continue
            ids[i, width] = len(text)
            text.append("\n".join(row.words for row in grouped))
    return text, ids


def align_chapter(model_dir: Path, source: merge.Chapter, target: merge.Chapter, *,
                  encode=None, floor: float = .77, reuse: float = .87) -> dict:
    start = perf_counter()
    n, m = len(source.paragraphs), len(target.paragraphs)
    if not n or max(n, m) > MAX_CHAPTER_BLOCKS:
        raise merge.MergeError("请选择有正文的章节（单章最多 600 个文本块）。")
    if not m:
        return {
            "rows": [_row(source, i, 1) for i in range(n)],
            "target": [],
            "source": [{"index": i, "text": p.words, "kind": p.kind} for i, p in enumerate(source.paragraphs, 1)],
            "seconds": round(perf_counter() - start, 3),
        }
    st, si = _ranges(source, {shape[0] for shape in SHAPES}, True)
    tt, ti = _ranges(target, {shape[1] for shape in SHAPES}, False)
    v = encode(st + tt) if encode is not None else vectors(model_dir, st + tt)
    scores = v[:len(st)] @ v[len(st):].T
    src_len = [len(text.strip()) for text in st]
    tar_len = [len(text.strip()) for text in tt]
    ratio = sum(len(p.words) for p in target.paragraphs) / max(1, sum(len(p.words) for p in source.paragraphs))

    def score(i, j, a, b):
        return float(scores[si[i, a], ti[j, b]])

    def candidates(i, j):
        for a, b in SHAPES:
            if (i, a) not in si or (j, b) not in ti:
                continue
            if (source.paragraphs[i].kind == "quoted") != (target.paragraphs[j].kind == "quoted"):
                continue
            dist = abs(log(max(.02, tar_len[ti[j, b]] / max(1, src_len[si[i, a]] * ratio))))
            sim = score(i, j, a, b)
            yield a, b, (sim - floor) * (1 + .44 * (a - 1)) - .008 * (a + b - 2) - .048 * dist

    rows = []
    i = 0
    for start_i, j, a, b in _optimal(n, m, candidates):
        for k in range(i, start_i):
            rows.append(_row(source, k, 1))
        rows.append(_row(source, start_i, a, j, b, score(start_i, j, a, b), reuse=reuse))
        i = start_i + a
    for k in range(i, n):
        rows.append(_row(source, k, 1))
    return {
        "rows": rows,
        "target": [{"index": i, "text": p.words, "kind": p.kind} for i, p in enumerate(target.paragraphs, 1)],
        "source": [{"index": i, "text": p.words, "kind": p.kind} for i, p in enumerate(source.paragraphs, 1)],
        "seconds": round(perf_counter() - start, 3),
    }


def _row(source, i, a, j=None, b=0, similarity=None, *, reuse=.87):
    blocks = source.paragraphs[i:i + a]
    return {
        "source_from": i + 1, "source_to": i + a,
        "translation_from": j + 1 if j is not None else None,
        "translation_to": j + b if j is not None else None,
        "kind": blocks[0].kind,
        "score": round(similarity, 3) if similarity is not None else None,
        "action": ("translate" if j is None else "reuse" if similarity >= reuse else "reference"),
    }


def analyze(model_dir: Path, original: Path, translation: Path, source_chapter: str, translation_chapter: str) -> dict:
    with ZipFile(original) as a, ZipFile(translation) as b:
        left = merge.get_chapter(a, source_chapter, False)
        right = (merge.get_chapter(b, translation_chapter, True) if translation_chapter
                 else merge.Chapter("", "", [], left.tree, False))
        return align_chapter(model_dir, left, right)
