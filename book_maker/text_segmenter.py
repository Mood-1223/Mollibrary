"""语义边界 + 目标长度的自适应均衡分段（bilingual ebook 用）。

旧版问题（贪心装填）：按「不超过 max_chars」从左到右装句子，导致
* 分段长度差异大（多数远短于档位目标）；
* 最后一个片段经常过短（[158, 160, 22] 一类）；
* 超长句 _hard_split 会把句内短语从任意空格处剁开。

新版流程（同一份原文 + 同一档位 → 稳定可重复，不依赖任何翻译模型）：
1. 档位解析：配置里的 max_segment_chars 解读为「目标长度」，按预设表给出
   理想范围与常规上限（160/320/640 对应紧凑/标准/宽松，自定义值按比例推导）。
2. 句界识别：缩写（Mr. / e.g. / U.S. / 单首字母等）、网址、邮箱内的小数点
   不视为句界；数字后的句点（编号/小数/版本号）不切；省略号后接小写或
   CJK 字符不切；英文句界要求空白 + 新句起始特征，CJK 句界允许零间隔。
3. 超长句拆分：单句超过常规上限时，依次在分号/冒号、逗号、破折号、
   英文词间空格、CJK 字符边界寻找切点（低优先级仅在高层级无解时叠加），
   绝不把英文单词从中间截断；实在无边界则允许有限超长并记录原因。
4. 均衡装填：动态规划把句子/从句单元装成分段，代价函数同时惩罚
   「偏离理想区间」与「超过常规上限」，并给每个额外分段固定代价——
   自动完成短句合并、短尾回溯与均衡，同一段落内合并（绝不跨段落）。
5. 对话引语、列表编号等独立语义单元强制作为分段开头（不与前文合并）。

切分只在原有字符位置上进行（span 切片），join_segments 拼回后与原文
逐字一致（接缝按原文空白归一化为一个空格 / 无空格）。
"""

from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, field


# --------------------------------------------------------------------------
# 档位
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class SegmentTier:
    """一个分段档位的长度参数（均为原文字符数，含空格与标点）。"""

    target: int      # 目标字符数
    ideal_min: int   # 理想范围下限
    ideal_max: int   # 理想范围上限
    hard_max: int    # 常规最大字符数

    @property
    def segment_penalty(self) -> int:
        """每多一个分段付出的固定代价，与「偏离理想区间的平方代价」权衡。

        取 (target / 8)²：理想区间内的段落保持整段；明显超过理想上限的
        段落拆分到目标附近变得划算——过长的双语分段（原文+译文占屏）
        比多一两个分段更伤阅读体验；低于理想下限的合并仍被强抑制。
        """
        return (self.target // 8) ** 2


# 预设档位（紧凑 / 标准 / 宽松）：与 WebUI 的 SEG_PRESETS = [160, 320, 640]
# 及历史配置值一一对应，旧配置无需迁移。
PRESET_TIERS: dict[int, tuple[int, int, int]] = {
    160: (100, 200, 240),
    320: (220, 400, 480),
    640: (440, 800, 960),
}


def resolve_tier(max_chars: int | None) -> SegmentTier | None:
    """把配置的单个 ``max_segment_chars`` 解读为档位。

    三档预设使用规范表里的精确参数；自定义值按同比例推导
    （理想下限 0.6875x、理想上限 1.25x、常规上限 1.5x）。
    ``max_chars <= 0`` 表示不分段，返回 None。
    """
    n = int(max_chars or 0)
    if n <= 0:
        return None
    preset = PRESET_TIERS.get(n)
    if preset:
        return SegmentTier(n, *preset)
    return SegmentTier(
        target=n,
        ideal_min=max(1, round(n * 0.6875)),
        ideal_max=round(n * 1.25),
        hard_max=round(n * 1.5),
    )


# --------------------------------------------------------------------------
# 接缝拼接
# --------------------------------------------------------------------------

_DASHES = set("—–")
# 英文语境下需要空格的全角引号/破折号（中文语境两侧都不是 ASCII，不会命中）
_NON_ASCII_SPACED = _DASHES | set("“”‘’")


def _needs_space(left: str, right: str) -> bool:
    """接缝是否补空格。

    * 两侧都是 ASCII → 补（英文句子间原本的空白归一化为一个空格）；
    * 恰好一侧是 ASCII、另一侧是英文弯引号/破折号 → 补（这些符号在英文里
      与相邻单词之间原本就有空格）；
    * 其余（CJK-CJK、CJK-英文 等）→ 直接拼接，不向原书注入多余空格。
    """
    if not left or not right:
        return False
    if ord(left) < 128 and ord(right) < 128:
        return True
    # 英文对话的引语接引语（“……” “……”）：闭合引号与下一句开头引号之间原本有空格
    if left in _CLOSERS and right in _OPENERS:
        return True
    if (ord(left) < 128) != (ord(right) < 128):
        if left in _NON_ASCII_SPACED or right in _NON_ASCII_SPACED:
            return True
    return False


def join_segments(segments) -> str:
    """把切分的片段拼回一段文本，接缝空格与原文保持一致。"""
    out = ""
    for seg in segments:
        seg = (seg or "").strip()
        if not seg:
            continue
        if out and _needs_space(out[-1], seg[0]):
            out += " "
        out += seg
    return out


# --------------------------------------------------------------------------
# 句界识别（在原文位置上扫描，不改写文本 → 原文逐字保留）
# --------------------------------------------------------------------------

_STRONG_TERMINALS = set("。．！？!?")
_ALL_TERMINALS = _STRONG_TERMINALS | {"…", "."}
_CLOSERS = set("”’」』》）〉】]\"'")
_OPENERS = set("“‘「『（《〈\"'([{")
_ELLIPSIS = "…"


def _is_cjk(ch: str) -> bool:
    return (
        "\u3400" <= ch <= "\u9fff"      # 汉字
        or "\u3040" <= ch <= "\u30ff"   # 平假名/片假名
        or "\xac00" <= ch <= "\xd7af"   # 谚文
        or "\uff00" <= ch <= "\uffef"   # 全角形式
    )


def _looks_like_sentence_start(ch: str) -> bool:
    if _is_cjk(ch):
        return True
    if ch.isdigit():
        return True
    if ch in _OPENERS:
        return True
    if ch.isalpha():
        return ord(ch) > 127 or ch.isupper()
    return False


# 句点缩写：后跟空格也不算句界。只保护「后面常接大写/数字/括号」的缩写——
# 后面接小写的缩写（etc. are / vs. the）靠下面的新句起始特征规则已经不会切。
_ABBR_DOT_PATTERNS = tuple(
    re.compile(p)
    for p in (
        # 多点缩写（先匹配，避免只保护一半）
        r"\b(?:e\.g|i\.e|a\.m|p\.m|U\.S|U\.K|U\.N|E\.U|Ph\.D|B\.C|A\.D|M\.D|D\.C)\.",
        r"\b(?:et al|cf)\.",
        # 人名/头衔/文献缩写（后接大写名字或编号）
        r"\b(?:Mr|Mrs|Ms|Mx|Dr|Prof|Sr|Jr|St|Mt|Rev|Hon|Capt|Sgt|Cpl|Lt|Col|Gen"
        r"|Sen|Rep|Gov|Pres|Messrs|Mme|Mmes|Fig|fig|No|Nos|Vol|Ch|Pt|pp|p"
        r"|Dept|Univ)\.",
        # 英文单首字母缩写（J. R. R. Tolkien）；排除易误伤的 I. / A.
        r"\b(?!I\.|A\.)[A-Z]\.",
    )
)

_URL_EMAIL_PATTERN = re.compile(
    r"(?:https?://|www\.)\S+"                      # 网址
    r"|[\w.+-]+@[\w-]+\.[\w.-]+"                   # 邮箱
)

# 列表编号/项目符号开头的句子：独立语义单元，不与前文合并。
_LIST_ITEM_PATTERN = re.compile(r"^(?:\d{1,3}[.、)．]\s|\(\d{1,3}\)\s|[•·▪◦]\s*|[-–*]\s)")

# 独立对话/引语开头（弯引号、直引号、对话破折号）。注意不含圆括号/方括号——
# 以括号开头的句子多为引注或补充说明，可以与上下文合并。
_QUOTE_STARTERS = set("“‘「『\"'—–")


def _blocked_positions(text: str) -> set[int]:
    """返回不能当作句界的终端符位置（缩写点、网址与邮箱内部的点）。"""
    blocked: set[int] = set()
    for pattern in _ABBR_DOT_PATTERNS:
        for m in pattern.finditer(text):
            for i, ch in enumerate(m.group()):
                if ch in _ALL_TERMINALS:
                    blocked.add(m.start() + i)
    for m in _URL_EMAIL_PATTERN.finditer(text):
        for i in range(m.start(), m.end()):
            if text[i] in _ALL_TERMINALS:
                blocked.add(i)
    return blocked


def _is_sentence_boundary(
    text: str, run_start: int, run_end: int, closer_end: int, blocked: set[int]
) -> bool:
    """判断 text[run_start:closer_end]（终端符 + 闭合引号/括号）之后是否句界。"""
    token = text[run_start:run_end]
    # 数字后的单个句点：编号（1. ）、小数、版本号（v1.2）——一律不切。
    if token == "." and run_start > 0 and text[run_start - 1].isdigit():
        return False
    if any(pos in blocked for pos in range(run_start, run_end)):
        return False
    if closer_end >= len(text):
        return True
    nxt = text[closer_end]
    strong = any(ch in _STRONG_TERMINALS for ch in token)
    if _is_cjk(nxt):
        # CJK 亮终端（。！？）后零间隔即可切；… 后零间隔接 CJK 字符是
        # 中间省略（……然后），不切。
        return strong
    if not nxt.isspace() and nxt not in _OPENERS:
        # 英文终端后必须有空格（或左括号）才可能是句界
        return False
    look = closer_end
    while look < len(text) and text[look].isspace():
        look += 1
    if look >= len(text):
        return True
    look_ch = text[look]
    if not _looks_like_sentence_start(look_ch):
        return False
    if not strong and _is_cjk(look_ch):
        return False  # ……后接 CJK 内容：中间省略，不切
    return True


def _sentence_spans(text: str) -> list[tuple[int, int]]:
    """按句界把原文切成 (start, end) span，覆盖全部内容、顺序不变。"""
    blocked = _blocked_positions(text)
    n = len(text)
    spans: list[tuple[int, int]] = []
    start = 0
    i = 0
    while i < n:
        ch = text[i]
        if ch not in _ALL_TERMINALS:
            i += 1
            continue
        run_end = i + 1
        while run_end < n and text[run_end] in _ALL_TERMINALS:
            run_end += 1
        closer_end = run_end
        while closer_end < n and text[closer_end] in _CLOSERS:
            closer_end += 1
        if _is_sentence_boundary(text, i, run_end, closer_end, blocked):
            spans.append((start, closer_end))
            while closer_end < n and text[closer_end].isspace():
                closer_end += 1
            start = closer_end
            i = closer_end
        else:
            i = run_end
    if start < n:
        spans.append((start, n))
    return spans


# --------------------------------------------------------------------------
# 超长句拆分（从句层级，仅在单句超过常规上限时使用）
# --------------------------------------------------------------------------

# 优先级从高到低；高层级切点不够时叠加低层级。
_CLAUSE_SEMICOLON = re.compile(r"[;；:]")
_CLAUSE_COMMA = re.compile(r"[，,、]")
_CLAUSE_DASH = re.compile(r"[—–]")
_CLAUSE_SPACE = re.compile(r"(?<=[^\s])[ \t]+(?=[^\s])")
_CLAUSE_CJK_CHAR = re.compile(r"(?<=[\u3400-\u9fff])(?=[\u3400-\u9fff])")


def _dash_cut_ok(text: str, pos: int) -> bool:
    """破折号切点：英文空格式（word — word）或 CJK 零间隔均可；
    英文紧贴式（word—word）切开会向原文注入空格，禁止。"""
    nxt = text[pos : pos + 1]
    return bool(nxt) and (nxt.isspace() or _is_cjk(nxt))


def _find_clause_units(
    text: str, span: tuple[int, int], hard_max: int
) -> tuple[list[tuple[int, int]], list[int]]:
    """把超长句 span 拆成从句单元；返回 (单元 span 列表, 仍超限单元的下标)。

    切点按分号/冒号 → 逗号 → 破折号 → 英文词间空格 → CJK 字符边界依次叠加，
    直到每个单元都 ≤ hard_max；全部用尽仍有超限单元则原样保留（有限超长）。
    """
    lo, hi = span
    url_spans = [(m.start(), m.end()) for m in _URL_EMAIL_PATTERN.finditer(text)]

    def in_url(pos: int) -> bool:
        return any(s <= pos < e for s, e in url_spans)

    def pieces(cuts: list[int]) -> list[tuple[int, int]]:
        bounds = [lo] + sorted(set(cuts)) + [hi]
        return [(bounds[k], bounds[k + 1]) for k in range(len(bounds) - 1)]

    def all_small(cuts: list[int]) -> bool:
        return all(b - a <= hard_max for a, b in pieces(cuts))

    cuts: list[int] = []
    levels = (_CLAUSE_SEMICOLON, _CLAUSE_COMMA, _CLAUSE_DASH, _CLAUSE_SPACE, _CLAUSE_CJK_CHAR)
    for level, pattern in enumerate(levels):
        if all_small(cuts):
            break
        for m in pattern.finditer(text, lo, hi):
            pos = m.end()
            if pos <= lo or pos >= hi or pos in cuts:
                continue
            if level <= 2:
                # 标点后紧跟的闭合引号/括号随左侧一起走，避免把 `;”` 拆成
                # 「;」+「”」两半
                while pos < hi and text[pos] in _CLOSERS:
                    pos += 1
                if pos >= hi or pos in cuts:
                    continue
            if level == 2 and not _dash_cut_ok(text, pos):
                continue
            if level == 3:
                # 英文词间空格切点：两侧必须都是 ASCII，避免在 CJK/全角接缝
                # 处切开后拼接注入空格
                prev_ch = text[m.start() - 1] if m.start() > 0 else ""
                next_ch = text[m.end()] if m.end() < len(text) else ""
                if not (prev_ch and next_ch and prev_ch.isascii() and next_ch.isascii()):
                    continue
            if in_url(pos - 1) or in_url(pos):
                continue  # 不在网址/邮箱内部下刀
            cuts.append(pos)
    result = pieces(cuts)
    unbreakable = [k for k, (a, b) in enumerate(result) if b - a > hard_max]
    return result, unbreakable


# --------------------------------------------------------------------------
# 均衡装填（动态规划）
# --------------------------------------------------------------------------

@dataclass
class _Unit:
    start: int
    end: int
    barrier_before: bool = False   # 必须作为新分段开头（对话/列表/隔离单元）
    isolated: bool = False         # 无法自然切分的单元：前后都强制断开


def _segment_cost(length: int, tier: SegmentTier) -> int:
    """分段长度代价：偏离理想区间的平方 + 超常规上限的重罚 + 每段固定代价。"""
    if length < tier.ideal_min:
        dev = tier.ideal_min - length
    elif length > tier.ideal_max:
        dev = length - tier.ideal_max
    else:
        dev = 0
    cost = dev * dev
    excess = length - tier.hard_max
    if excess > 0:
        cost += 100 * excess * excess
    return cost + tier.segment_penalty


def _pack_units(units: list[_Unit], text: str, tier: SegmentTier) -> list[list[int]]:
    """DP 均衡装填：把单元序列分成若干连续组，总代价最小。

    约束：barrier_before 的单元必须开启新组；isolated 单元前后都断开。
    平局取「先遇到者」（窗口从大到小扫描 → 倾向更少分段），结果确定。
    """
    n = len(units)
    if n == 0:
        return []

    lengths = [u.end - u.start for u in units]
    # 接缝空格：拼接时两侧字符会决定是否补一个空格
    seams = [0] * n
    for k in range(1, n):
        left = text[units[k - 1].end - 1 : units[k - 1].end]
        right = text[units[k].start : units[k].start + 1]
        seams[k] = 1 if _needs_space(left, right) else 0

    pref_len = [0] * (n + 1)
    pref_seam = [0] * (n + 1)
    for k in range(n):
        pref_len[k + 1] = pref_len[k] + lengths[k]
        pref_seam[k + 1] = pref_seam[k] + seams[k]

    def joined_len(i: int, j: int) -> int:
        # units[i..j-1] 拼接后的长度（含组内接缝空格）
        return (pref_len[j] - pref_len[i]) + (pref_seam[j] - pref_seam[i + 1] if j > i else 0)

    INF = float("inf")
    dp = [INF] * (n + 1)
    parent = [-1] * (n + 1)
    dp[0] = 0

    window_len = tier.hard_max * 8
    max_steps = 512
    for j in range(1, n + 1):
        # barrier 约束：组内不允许跨过任何 barrier_before 边界
        lower = 0
        for k in range(j - 1, 0, -1):
            if units[k].barrier_before:
                lower = k
                break
        best = INF
        arg = -1
        steps = 0
        for i in range(j - 1, lower - 1, -1):
            if units[i].isolated and i != j - 1:
                break  # isolated 单元后面必须断开，不能拖尾
            if units[j - 1].isolated and i < j - 1:
                break  # isolated 单元前面也必须断开
            length = joined_len(i, j)
            if i < j - 1 and length > window_len:
                break  # 超大窗口不可能优于已考虑的更小窗口
            steps += 1
            if steps > max_steps:
                break
            c = dp[i]
            if c == INF:
                continue
            c += _segment_cost(length, tier)
            if c < best:
                best = c
                arg = i
        if best == INF:  # 理论不可达（单单元方案永远可用），保底防退化
            best = _segment_cost(joined_len(j - 1, j), tier)
            arg = j - 1
        dp[j] = best
        parent[j] = arg

    groups: list[list[int]] = []
    j = n
    while j > 0:
        i = parent[j]
        groups.append(list(range(i, j)))
        j = i
    groups.reverse()
    return groups


# --------------------------------------------------------------------------
# 主入口
# --------------------------------------------------------------------------

@dataclass
class SplitResult:
    segments: list[str]
    notes: list[str] = field(default_factory=list)  # 无法自然切分等特殊说明


def _split_with_tier(text: str, tier: SegmentTier) -> SplitResult:
    notes: list[str] = []
    if len(text) <= tier.ideal_max:
        # 整段已在理想区间内，DP 也必然选择整段，直接快速返回
        return SplitResult([text])

    # 1) 句界切分；超长句再拆成从句单元
    units: list[_Unit] = []
    for lo, hi in _sentence_spans(text):
        sentence = text[lo:hi]
        barrier = bool(
            _LIST_ITEM_PATTERN.match(sentence)
            or (sentence[:1] and sentence[0] in _QUOTE_STARTERS)
        )
        if hi - lo <= tier.hard_max:
            units.append(_Unit(lo, hi, barrier_before=barrier))
            continue
        pieces, unbreakable_idx = _find_clause_units(text, (lo, hi), tier.hard_max)
        for idx, (a, b) in enumerate(pieces):
            units.append(
                _Unit(
                    a,
                    b,
                    barrier_before=barrier and idx == 0,
                    isolated=idx in unbreakable_idx,
                )
            )
        for idx in unbreakable_idx:
            a, b = pieces[idx]
            notes.append(
                f"无法自然切分的超长单元（{b - a} 字符，无可用语义边界）：{text[a:b][:60]}"
            )

    # isolated 单元前后强制断开
    for k in range(1, len(units)):
        if units[k].isolated:
            units[k].barrier_before = True
    for k in range(len(units) - 1):
        if units[k].isolated:
            units[k + 1].barrier_before = True

    # 2) DP 均衡装填
    groups = _pack_units(units, text, tier)
    segments = [text[units[g[0]].start : units[g[-1]].end].strip() for g in groups]
    return SplitResult([seg for seg in segments if seg], notes)


def split_long_text_verbose(
    text: str, max_chars: int = 320, *, single_sentence: bool = False
) -> SplitResult:
    """带诊断说明的分段（开发者工具用）。"""
    text = (text or "").strip()
    if not text:
        return SplitResult([])
    if single_sentence:
        return SplitResult(split_sentences(text))
    tier = resolve_tier(max_chars)
    if tier is None:
        return SplitResult([text])
    return _split_with_tier(text, tier)


def split_sentences(text: str) -> list[str]:
    """按已有句界识别器拆分，每个返回片段恰好对应一个句子 span。

    不合并相邻短句，也不按长度切开单句；此模式优先保持句子边界，
    很长的单句仍会作为一个片段交给翻译模型。
    """
    text = (text or "").strip()
    if not text:
        return []
    return [text[lo:hi].strip() for lo, hi in _sentence_spans(text)
            if text[lo:hi].strip()]


def split_long_text(
    text: str, max_chars: int = 320, *, single_sentence: bool = False
) -> list[str]:
    """把长段落按语义边界切成长度贴近档位目标的分段。

    ``max_chars`` 是档位目标长度（160/320/640 对应紧凑/标准/宽松预设），
    0 表示不分段。``single_sentence`` 为真时每句独立成段，不合并短句。
    结果用 join_segments 拼回后与原文一致（接缝空白归一化）。
    """
    return split_long_text_verbose(
        text, max_chars, single_sentence=single_sentence
    ).segments


# --------------------------------------------------------------------------
# 分段诊断统计
# --------------------------------------------------------------------------

@dataclass
class SegmentStats:
    """分段长度诊断统计（长度按原文字符数含空格标点计）。"""

    tier: SegmentTier | None
    count: int
    min_length: int
    max_length: int
    mean: float
    median: float
    p90: int
    p95: int
    short_count: int           # 低于理想下限的分段数
    long_count: int            # 超过常规上限的分段数
    unbreakable_count: int = 0  # 无法自然切分的特殊分段数
    lengths: list[int] = field(default_factory=list, repr=False)

    @property
    def short_ratio(self) -> float:
        return self.short_count / self.count if self.count else 0.0

    @property
    def long_ratio(self) -> float:
        return self.long_count / self.count if self.count else 0.0


def _percentile(sorted_lengths: list[int], q: float) -> int:
    if not sorted_lengths:
        return 0
    return sorted_lengths[round((len(sorted_lengths) - 1) * q)]


def segment_stats(
    lengths_or_segments, max_chars: int = 320, unbreakable_count: int = 0
) -> SegmentStats:
    """统计分段长度分布。``lengths_or_segments`` 是长度列表或分段文本列表。"""
    lengths = sorted(
        len(item) if isinstance(item, str) else int(item) for item in lengths_or_segments
    )
    tier = resolve_tier(max_chars)
    ideal_min = tier.ideal_min if tier else 0
    hard_max = tier.hard_max if tier else 0
    return SegmentStats(
        tier=tier,
        count=len(lengths),
        min_length=lengths[0] if lengths else 0,
        max_length=lengths[-1] if lengths else 0,
        mean=round(statistics.fmean(lengths), 1) if lengths else 0.0,
        median=statistics.median(lengths) if lengths else 0,
        p90=_percentile(lengths, 0.90),
        p95=_percentile(lengths, 0.95),
        short_count=sum(1 for x in lengths if x < ideal_min) if tier else 0,
        long_count=sum(1 for x in lengths if x > hard_max) if tier else 0,
        unbreakable_count=unbreakable_count,
        lengths=lengths,
    )


def format_segment_stats(stats: SegmentStats) -> str:
    """把统计渲染成可打印的诊断表。"""
    if stats.tier:
        tier_line = (
            f"档位目标 {stats.tier.target} / 理想 {stats.tier.ideal_min}–{stats.tier.ideal_max}"
            f" / 常规上限 {stats.tier.hard_max}"
        )
    else:
        tier_line = "未分段（max_segment_chars <= 0）"
    lines = [
        "────────── 分段诊断统计 ──────────",
        f"  {tier_line}",
        f"  分段总数: {stats.count}",
        f"  最短/最长/平均/中位数: {stats.min_length}/{stats.max_length}/{stats.mean}/{stats.median}",
        f"  P90/P95: {stats.p90}/{stats.p95}",
    ]
    if stats.tier:
        lines.append(
            f"  过短(<{stats.tier.ideal_min}): {stats.short_count} ({stats.short_ratio:.1%})   "
            f"超长(>{stats.tier.hard_max}): {stats.long_count} ({stats.long_ratio:.1%})"
        )
    if stats.unbreakable_count:
        lines.append(f"  无法自然切分的特殊分段: {stats.unbreakable_count}")
    lines.append("──────────────────────────────────")
    return "\n".join(lines)
