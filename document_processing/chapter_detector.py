"""Chapter detection: PDF bookmarks → heuristics → optional LLM → single-chapter fallback.

Pure stdlib.  The LLM path never imports ``openai`` (or any network stack): it
receives an injected ``complete_fn(messages) -> str`` and returns ``None`` on
any failure so the caller can fall back.

Core invariant (tested hard in tests/test_doc_chapters.py): every input
paragraph lands in exactly one chapter — no loss, no duplication.

Anchor convention: paragraph anchors are ``f"{page}:{block_id}"`` strings as
produced by ``reading_order.paragraphs_with_anchors``; ``Chapter.page_start``
is parsed back from them (defensively: unparsable → 0).
"""

from __future__ import annotations

import re
from typing import Callable, Optional

try:
    from . import models
except ImportError:  # 直接以脚本方式运行（python document_processing/chapter_detector.py）
    import models  # type: ignore[no-redef]

Chapter = models.Chapter

# ---------------------------------------------------------------------------
# Title patterns (DESIGN §7.5)
# ---------------------------------------------------------------------------

_CN_NUM = "一二三四五六七八九十百千零〇0-9"

# (pattern, level).  Level 1 = chapter/part-like, level 2 = section-like.
_TITLE_PATTERNS: list[tuple[re.Pattern[str], int]] = [
    (re.compile(rf"^第\s*[{_CN_NUM}]+\s*[章卷回部篇編编]"), 1),
    (re.compile(rf"^第\s*[{_CN_NUM}]+\s*[节節]"), 2),
    (re.compile(r"^chapter\s+\d+", re.IGNORECASE), 1),
    # DESIGN 写的是 ^PART\s+\d+；实测夹具/测试含罗马数字（"PART IV"），一并接受。
    (re.compile(r"^part\s+([ivxlcdm]+|\d+)\b", re.IGNORECASE), 1),
    # 1.1 小节 / 2.3.1 title（带点号 → 小节，level 2）
    (re.compile(r"^\d+(?:\.\d+)+\s+\S"), 2),
    # "3 结论" —— 纯数字编号 + 空格 + 词（要求词里含字母/汉字，避免 "12 34" 误判）
    (re.compile(r"^\d+\s+(?=\S*[A-Za-z一-鿿])\S"), 1),
]

# 句末/终止标点：标题不应以其结尾
_SENTENCE_END = set("。．.！!？?；;…‥、，,：")

_MAX_TITLE_LEN = 30  # 标题候选必须 < 30 字符（DESIGN §7.5「短行」约束）


def _oneline(text: str) -> str:
    """把候选标题压成单行（去首尾空白、内部连续空白→单空格）。"""
    return " ".join((text or "").split())


def classify_title(text: str) -> Optional[int]:
    """Return chapter level (1/2) when *text* is a title candidate, else None.

    Guards per DESIGN §7.5 + task spec: short line (<30 chars), no sentence-
    ending punctuation at the end.  The "must be followed by ≥1 paragraph"
    guard is positional and applied by the callers (they know the sequence).
    """
    t = _oneline(text)
    if not t or len(t) >= _MAX_TITLE_LEN:
        return None
    if t[-1] in _SENTENCE_END:
        return None
    for pattern, level in _TITLE_PATTERNS:
        if pattern.match(t):
            return level
    return None


def _anchor_page(anchor: Optional[str]) -> int:
    """'{page}:{block_id}' → page int (defensive)."""
    if not anchor:
        return 0
    head = str(anchor).split(":", 1)[0].strip()
    try:
        return max(0, int(head))
    except ValueError:
        return 0


def _paragraph_texts(para_anchors: list[tuple[str, str]]) -> list[str]:
    return [p[0] for p in para_anchors]


def _match_norm(text: str) -> str:
    """标题匹配用的归一化：去所有非字母数字字符（含空白与标点）。

    书签常带编号标点（「1: History of …」），正文行是「1 History of … (DID) 1」
    （制表符→空格、行尾还挂着页码）；只去空格的前缀匹配会被冒号卡死，
    同页的一整组书签就会全部塌成空章。"""
    return re.sub(r"[\W_]+", "", _oneline(text), flags=re.UNICODE)


# ---------------------------------------------------------------------------
# 1. Bookmarks
# ---------------------------------------------------------------------------


def chapters_from_bookmarks(
    para_anchors: list[tuple[str, str]],
    bookmarks: list[tuple[int, str, int]],
    page_para_index: list[int],
) -> list[Chapter]:
    """Split paragraphs by PDF outline entries (``(level, title, page0)``).

    ``page_para_index[i]`` = index of the first paragraph on page *i*.
    Multiple bookmarks landing on the same page are split *in document
    order*: for each extra bookmark we try to match its title against the
    page's paragraphs, so "第X章"-style title paragraphs split the page
    precisely.  Out-of-range pages are clamped with a warn event.
    """
    if not para_anchors or not bookmarks or not page_para_index:
        return []

    n_paras = len(para_anchors)
    last_page = len(page_para_index) - 1

    def page_to_para(page0: int) -> int:
        page0 = int(page0)
        if page0 < 0:
            models.emit_log(f"书签指向负页 {page0}，已钳制到第 0 页", "warn")
            page0 = 0
        if page0 > last_page:
            models.emit_log(
                f"书签指向第 {page0 + 1} 页，超出文档页数（{len(page_para_index)} 页），"
                f"已钳制到最后一页", "warn")
            page0 = last_page
        return int(page_para_index[page0])

    # 归一化文本，用于「同页多书签」的标题匹配
    norm_paras = [_match_norm(t) for t, _ in para_anchors]

    starts: list[int] = []
    levels: list[int] = []
    titles: list[str] = []
    pages: list[int] = []
    prev = 0
    for level, title, page0 in bookmarks:
        page_of_this = max(0, min(int(page0), last_page))
        start = page_to_para(page0)
        if starts and start <= prev:
            # 同一页多个书签（或乱序书签）：按出现顺序，在该页剩余段落里
            # 找与书签标题文本吻合的段落作为切点；找不到则退化为空章，
            # 内容归入后一个书签的章（保证单调 → 无重复无遗漏）。
            # 空章最终由 prune_empty_chapters 折叠，不会生成空 XHTML。
            page_end = (page_para_index[page_of_this + 1]
                        if page_of_this + 1 <= last_page else n_paras)
            want = _match_norm(str(title))
            match = next(
                (j for j in range(prev, page_end) if want and norm_paras[j].startswith(want)),
                None,
            )
            start = match if match is not None else prev
        starts.append(min(start, n_paras))
        prev = starts[-1]
        levels.append(max(1, int(level)))
        titles.append(_oneline(str(title)) or "未命名章节")
        pages.append(page_of_this)

    chapters: list[Chapter] = []
    if starts[0] > 0:  # 第一个书签之前的内容 → 前言（保证段落守恒）
        lead = para_anchors[:starts[0]]
        chapters.append(Chapter(
            title="前言", level=1, paragraphs=_paragraph_texts(lead),
            page_start=_anchor_page(lead[0][1]), first_block=lead[0][1],
            source="bookmark",
        ))
    for k, start in enumerate(starts):
        end = starts[k + 1] if k + 1 < len(starts) else n_paras
        paras = para_anchors[start:end]
        chapters.append(Chapter(
            title=_clean_title(titles[k]), level=levels[k],
            paragraphs=_paragraph_texts(paras),
            page_start=pages[k],
            first_block=paras[0][1] if paras else None,
            source="bookmark",
        ))
    # 零段落空章折叠：父书签与首个子书签同起点（PDF 大纲的常态）时，
    # 父书签必然 0 段——保留只会生成空 XHTML。导航折叠到首个有效后代，
    # 段落守恒不受影响（空章本来就不占段落）。
    return prune_empty_chapters(chapters)


def prune_empty_chapters(chapters: list["Chapter"]) -> list["Chapter"]:
    """Drop zero-paragraph chapters (fold onto first non-empty descendant).

    段落守恒天然成立：被折叠的章不占任何段落。只有书签路径调用——启发式
    路径「候选标题」后必须跟 ≥1 段，本就不会产生空章。
    """
    kept = [ch for ch in chapters if ch.paragraphs]
    dropped = len(chapters) - len(kept)
    if dropped and kept:
        models.emit_log(
            f"折叠 {dropped} 个零段落空章（父书签无正文，导航归首个有效后代，"
            "不生成空 XHTML）", "info")
    return kept


def _clean_title(title: str) -> str:
    """书签/章节表里的标题也要过派生层清洗（EPUB nav/NCX 直接用它）。"""
    try:
        from .reflow_output import sanitize_derived_text
    except ImportError:  # 直接以脚本方式运行
        from reflow_output import sanitize_derived_text  # type: ignore[no-redef]
    return sanitize_derived_text(title)


# ---------------------------------------------------------------------------
# 2. Heuristics
# ---------------------------------------------------------------------------


def _heuristic_candidates(
    para_anchors: list[tuple[str, str]],
) -> list[tuple[int, int]]:
    """[(para_index, level)] for paragraphs that pass every title guard."""
    n = len(para_anchors)
    hits: list[tuple[int, int]] = []
    for i, (text, _anchor) in enumerate(para_anchors):
        level = classify_title(text)
        if level is None:
            continue
        if i >= n - 1:  # 后面必须至少还有 1 个段落（正文/后续标题均可，见下方注释）
            continue
        hits.append((i, level))
    # 首个标题之前的内容必须构成「前言」才有意义；若整本书只有一个候选且它就是第 0 段，
    # 它仍切得出 [标题章]，段落守恒成立，故不做额外排除。
    # level 嵌套修正：level-2 出现在任何 level-1 之前 → 提升为 level-1
    seen_top = False
    fixed: list[tuple[int, int]] = []
    for i, level in hits:
        if level == 1:
            seen_top = True
        elif not seen_top:
            level = 1
        fixed.append((i, level))
    return fixed


def _chapters_from_indices(
    para_anchors: list[tuple[str, str]],
    hits: list[tuple[int, int]],
    titles: list[str],
    source: str,
) -> list[Chapter]:
    """Shared splitter: cut at *hits* (sorted para indices), conserve all."""
    if not hits:
        return []
    chapters: list[Chapter] = []
    first = hits[0][0]
    if first > 0:
        lead = para_anchors[:first]
        chapters.append(Chapter(
            title="前言", level=1, paragraphs=_paragraph_texts(lead),
            page_start=_anchor_page(lead[0][1]), first_block=lead[0][1],
            source=source,
        ))
    for k, (start, level) in enumerate(hits):
        end = hits[k + 1][0] if k + 1 < len(hits) else len(para_anchors)
        paras = para_anchors[start:end]
        chapters.append(Chapter(
            title=titles[k], level=level,
            paragraphs=_paragraph_texts(paras),
            page_start=_anchor_page(paras[0][1]) if paras else _anchor_page(para_anchors[start][1]),
            first_block=paras[0][1] if paras else None,
            source=source,
        ))
    return chapters


def chapters_from_heuristics(para_anchors: list[tuple[str, str]]) -> list[Chapter]:
    """Regex-based detection (DESIGN §7.5).

    Guards for a title candidate: pattern anchored at paragraph start,
    length < 30, no sentence-ending punctuation, and ≥1 following
    paragraph.  Consecutive candidates (「第一章」 immediately followed by
    「1.1 小节」) nest as level 1 / level 2.  Content before the first hit
    becomes ``Chapter("前言", source="heuristic")`` — only when non-empty.
    """
    if not para_anchors:
        return []
    hits = _heuristic_candidates(para_anchors)
    titles = [_oneline(para_anchors[i][0]) for i, _ in hits]
    return _chapters_from_indices(para_anchors, hits, titles, "heuristic")


# ---------------------------------------------------------------------------
# 3. LLM-assisted (injected complete_fn; module never imports openai/network)
# ---------------------------------------------------------------------------


def _llm_prompt(cands: list[tuple[int, int, str]]) -> str:
    lines = [f"#{i} {text}" for i, _lvl, text in cands]
    return (
        "你在帮一本从 PDF 重建的书识别章节标题。下面是若干候选段落，每行以"
        "「#段落编号 文本」开头。请判断哪些段落是真正的章节/小节标题（目录、"
        "页眉、正文里引用的章节名都不算）。只输出被判定为标题的段落编号，"
        "用逗号分隔，不要输出其它文字。\n\n" + "\n".join(lines)
    )


_NUM_RE = re.compile(r"#?(\d+)")


def _parse_llm_indices(raw: str, valid: set[int]) -> list[int]:
    """Extract chosen paragraph numbers from LLM output; [] when nothing valid."""
    if not raw:
        return []
    text = re.sub(r"```[a-zA-Z]*", " ", raw)  # 剥 markdown 围栏
    picked = {int(m) for m in _NUM_RE.findall(text)}
    return sorted(picked & valid)


def chapters_from_llm(
    para_anchors: list[tuple[str, str]],
    complete_fn: Callable[[list[dict]], str],
    max_candidates: int = 200,
) -> Optional[list[Chapter]]:
    """Ask an LLM (via *injected* ``complete_fn(messages)->str``) which
    heuristic candidates are real titles.

    Returns ``None`` — never raises — on missing/failed/unparsable output, so
    the caller can fall back to heuristics.  This module does not import
    openai/requests; all network behaviour lives in the caller's complete_fn.
    """
    if not para_anchors or complete_fn is None:
        return None
    try:
        hits = _heuristic_candidates(para_anchors)[:max(0, int(max_candidates))]
        if not hits:
            models.emit_log("LLM 章节识别：没有候选标题段落，跳过", "warn")
            return None
        cands = [(i, lvl, _oneline(para_anchors[i][0])) for i, lvl in hits]
        messages = [{"role": "user", "content": _llm_prompt(cands)}]
        raw = complete_fn(messages)
        if not isinstance(raw, str):
            models.emit_log("LLM 章节识别：返回类型不是字符串，放弃", "warn")
            return None
        chosen = _parse_llm_indices(raw, {i for i, _l, _t in cands})
        if not chosen:
            models.emit_log("LLM 章节识别：输出无法解析出有效段落编号，回退启发式", "warn")
            return None
        by_idx = {i: (i, lvl) for i, lvl, _t in cands}
        sel = [by_idx[i] for i in chosen]
        titles = [_oneline(para_anchors[i][0]) for i, _l in sel]
        return _chapters_from_indices(para_anchors, sel, titles, "llm")
    except Exception as exc:  # 任何异常 → None（调用方回退）
        models.emit_log(f"LLM 章节识别失败，回退其它方式：{exc}", "warn")
        return None


# ---------------------------------------------------------------------------
# 4. Orchestration
# ---------------------------------------------------------------------------


def build_chapters(
    para_anchors: list[tuple[str, str]],
    mode: str = "auto",
    *,
    bookmarks: Optional[list[tuple[int, str, int]]] = None,
    page_para_index: Optional[list[int]] = None,
    complete_fn: Optional[Callable[[list[dict]], str]] = None,
) -> list[Chapter]:
    """Produce chapters for *para_anchors* (list of (text, anchor)).

    Guarantees (hard-tested):
    * mode="none" → single ``Chapter("全文", source="single")``;
    * otherwise every paragraph is assigned to exactly one chapter and the
      concatenation of all ``chapter.paragraphs`` equals the input texts;
    * mode="auto": bookmarks with ≥3 entries win, else heuristics; each
      specialist path falls back down the chain bookmarks→heuristics→single.
    """
    paras = list(para_anchors or [])
    if not paras:
        return []

    def single_chapter(source: str = "single") -> list[Chapter]:
        return [Chapter(
            title="全文", level=1, paragraphs=[t for t, _ in paras],
            page_start=_anchor_page(paras[0][1]), first_block=paras[0][1],
            source=source,
        )]

    if mode == "none":
        return single_chapter()

    if mode not in ("auto", "bookmarks", "heuristics", "llm"):
        models.emit_log(f"未知章节模式 {mode!r}，按 auto 处理", "warn")
        mode = "auto"

    chapters: list[Chapter] = []
    if mode in ("auto", "bookmarks") and bookmarks and page_para_index is not None:
        if mode == "bookmarks" or len(bookmarks) >= 3:
            chapters = chapters_from_bookmarks(paras, bookmarks, page_para_index)
    if not chapters and mode == "llm":
        chapters = chapters_from_llm(paras, complete_fn) or []
    if not chapters:  # heuristics 兜底（只切出 1 章也保留该章，绝不坍缩成全文）
        chapters = chapters_from_heuristics(paras)
    if not chapters:
        chapters = single_chapter()
    return chapters


# ---------------------------------------------------------------------------
# 5. Long-chapter splitting
# ---------------------------------------------------------------------------


def split_long_chapter(ch: Chapter, max_chars: int) -> list[Chapter]:
    """Split an over-long chapter at *paragraph boundaries* (never mid-paragraph).

    ``max_chars <= 0`` → unchanged.  Result titles are ``"原名（i/n）"``.
    """
    if max_chars is None or max_chars <= 0:
        return [ch]
    if ch.word_count() <= max_chars or len(ch.paragraphs) <= 1:
        return [ch]
    chunks: list[list[str]] = []
    cur: list[str] = []
    cur_len = 0
    for p in ch.paragraphs:
        # 单段本身可能超长：绝不可截断段落，所以 cur 非空时才另起一块
        if cur and cur_len + len(p) > max_chars:
            chunks.append(cur)
            cur, cur_len = [], 0
        cur.append(p)
        cur_len += len(p)
    if cur:
        chunks.append(cur)
    n = len(chunks)
    if n <= 1:
        return [ch]
    out: list[Chapter] = []
    for i, chunk in enumerate(chunks):
        out.append(Chapter(
            title=f"{ch.title}（{i + 1}/{n}）",
            level=ch.level,
            paragraphs=chunk,
            page_start=ch.page_start,
            first_block=ch.first_block if i == 0 else None,
            source=ch.source,
        ))
    return out


# ---------------------------------------------------------------------------
# Self-test entry (run: python document_processing/chapter_detector.py)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import sys

    print("# chapter_detector.py self-test", file=sys.stderr)

    demo = [
        ("这是一本书的前言部分，介绍背景。", "0:p0000b000"),
        ("第一章 起源", "0:p0000b001"),
        ("很久很久以前，故事开始了。", "0:p0000b002"),
        ("1.1 早期记录", "1:p0001b000"),
        ("残卷里只有几句话能被辨认。", "1:p0001b001"),
        ("第二章 发展", "2:p0002b000"),
        ("后来事情发生了变化。", "2:p0002b001"),
        ("Chapter 3", "3:p0003b000"),
        ("Things moved on.", "3:p0003b001"),
        ("PART IV", "4:p0004b000"),
        ("尾声在这里。", "4:p0004b001"),
    ]
    hs = chapters_from_heuristics(demo)
    for c in hs:
        print(f"#   heuristic  L{c.level} [{c.source}] {c.title!r} "
              f"paras={len(c.paragraphs)}", file=sys.stderr)
    total = sum(len(c.paragraphs) for c in hs)
    assert total == len(demo), "段落守恒失败"

    bms = [(1, "第一章 起源", 0), (1, "第二章 发展", 2), (1, "PART IV", 4)]
    bpi = [0, 3, 5, 7, 9]  # 每页首个段落
    bks = chapters_from_bookmarks(demo, bms, bpi)
    for c in bks:
        print(f"#   bookmark   L{c.level} [{c.source}] {c.title!r} "
              f"paras={len(c.paragraphs)}", file=sys.stderr)
    assert sum(len(c.paragraphs) for c in bks) == len(demo)

    # 空章折叠：两个书签落同一段落起点，先到者 0 段 → 被折叠，导航归后者
    same = [("chapter one body", "0:p0000b000"), ("Part Two", "0:p0000b001"),
            ("part two body", "0:p0000b002")]
    dup = chapters_from_bookmarks(
        same, [(1, "Part One", 0), (2, "Part Two", 0)], [0])
    assert all(c.paragraphs for c in dup), dup
    assert [c.title for c in dup] == ["Part Two"], dup
    assert sum(len(c.paragraphs) for c in dup) == len(same)
    # 同页书签带标点编号（「1: …」）、正文行带行尾页码 → 归一化后仍能精确切分
    norm = [("lead", "0:p0000b000"),
            ("1 History of Nothing (DID) 1", "0:p0000b001"),
            ("body text here", "0:p0000b002")]
    nrm = chapters_from_bookmarks(
        norm, [(1, "Front Matter", 0), (1, "1: History of Nothing (DID)", 0)], [0])
    assert len(nrm) == 2, nrm
    assert nrm[1].paragraphs == norm[1:], nrm
    assert sum(len(c.paragraphs) for c in nrm) == len(norm)

    def fake_llm(messages):  # 选 #1 #5 #9（第一章/第二章/PART IV）
        return "#1, #5, #9 是标题"
    llm = chapters_from_llm(demo, fake_llm)
    assert llm is not None and sum(len(c.paragraphs) for c in llm) == len(demo)
    print(f"#   llm ok: {[c.title for c in llm]}", file=sys.stderr)

    def boom(messages):
        raise RuntimeError("模拟 LLM 网络失败")
    assert chapters_from_llm(demo, boom) is None, "LLM 异常必须返回 None 而非抛出"
    assert chapters_from_llm(demo, lambda m: "抱歉，我无法完成") is None, "垃圾输出必须回退"

    one = Chapter("超长章", paragraphs=["甲" * 80, "乙" * 80], source="heuristic")
    parts = split_long_chapter(one, 100)
    print(f"#   split_long_chapter → {[(p.title, len(p.paragraphs)) for p in parts]}",
          file=sys.stderr)
    assert all(len(p.paragraphs[0]) == 80 for p in parts), "段落被截断！"

    models.emit_log("chapter_detector 自测通过", "info")
    print("# OK", file=sys.stderr)
