"""双语成品文件名分类与命名生成的单一来源。

webui 的 /api/outputs、书库源清单（/api/books、缓存清单）、翻译成品定位/导出/
排版入口，以及 book_maker.layout_export 的来源校验，全部经由本模块分类，
避免各端点各自维护后缀或前缀列表。

同时兼容两代命名：
1) 新一代前缀命名（三种可切换方案，默认方案 B = "en"）：
   - 方案 B（"en"，默认）：
     [ja-zh] <src>.epub                  正本
     [ja-zh][ruby] <src>.epub            日语注音
     [ja-zh][ruby-s] <src>.epub/.azw3    日语短段对照注音
     [ja-zh][layout-5325a7] <src>.epub   排版快照
     [test][ja-zh] <src>.epub            试译预览
   - 方案 A（"mixed"，中英混排）：
     [ja-zh] <src>.epub / [ja-zh][注音] <src>.epub / [ja-zh][短段注音] <src>.epub
     [ja-zh][排版-5325a7] <src>.epub / [test][ja-zh] <src>.epub
   - 方案 C（"zh"，中文标签）：
     [日中][双语] <src>.epub / [日中][注音] <src>.epub / [日中][短段注音] <src>.epub
     [日中][排版-5325a7] <src>.epub / [test][日中][双语] <src>.epub
   注：续译中间文件统一保留 <src>_bilingual_temp.<ext> 以与 CLI 引擎保持一致。

2) 历史后缀命名（100% 向后兼容）：
   <src>_bilingual                        正本
   <src>_bilingual_temp                   续译中间文件
   <src>_bilingual_preview                试译预览
   <src>_bilingual_<locale>               语言变体（BCP47 风格，如 zh-hans / en_US）
   上述任意一种 + _ja-reading / _ja-short 日语助读派生
   上述任意一种 + _layout_<12hex>         排版版本
其余命名一律不算双语成品（返回 None，视为普通源书候选）。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional, Union

from book_maker.utils import LANGUAGES

NAMING_STYLES = ("en", "mixed", "zh")
DEFAULT_NAMING_STYLE = "en"

# 排版版本尾缀：任何成品都可以带一个不可变排版快照尾缀
LAYOUT_TAIL = re.compile(r"_layout_([0-9a-f]{12})$")
# 日语助读派生尾缀（离线注音 / 短段对照注音），位于 _bilingual[_preview|_locale] 之后、_layout 之前
STUDY_TAIL = re.compile(r"_(ja-reading|ja-short)$")
# 语言变体尾缀：_bilingual 之后的语言标签（语言子标签与任意数量的后续子标签，
# 子标签间允许 - 或 _，与文件名习惯一致）。temp/preview 优先精确匹配，
# 不会落到此分支。
LOCALE_TAIL = re.compile(
    r"_bilingual[_-]([A-Za-z]{2,8}(?:[-_][A-Za-z0-9]{1,8})*)$")

_EDITION_TAILS = (
    ("temp", "_bilingual_temp"),
    ("preview", "_bilingual_preview"),
    ("canonical", "_bilingual"),
)

# 前缀块：连续无空格的 [tag1][tag2]... + 至少一个空格 + 非空源书 stem
_PREFIX_BLOCK_RE = re.compile(r"^((?:\[[^\[\]\s]+\])+)\s+(.+)$")
_PREFIX_TOKEN_RE = re.compile(r"\[([^\[\]\s]+)\]")
_ASCII_PAIR_RE = re.compile(r"^([a-z]{2,3})-([a-z]{2,3})$")
_LAYOUT_TOKEN_RE = re.compile(r"^(?:layout|排版)-([0-9a-f]{4,12})$", re.IGNORECASE)
_LOCALE_TOKEN_RE = re.compile(r"^[a-z]{2,3}(?:[-_][a-z0-9]{2,8})+$", re.IGNORECASE)

_KNOWN_LANG_CODES = frozenset(k.split("-", 1)[0].lower() for k in LANGUAGES)

_ZH_LANG_CHAR: dict[str, str] = {
    "zh": "中",
    "ja": "日",
    "en": "英",
    "fr": "法",
    "de": "德",
    "es": "西",
    "ko": "韩",
    "ru": "俄",
    "it": "意",
    "pt": "葡",
    "ar": "阿",
}
_CHAR_TO_LANG: dict[str, str] = {v: k for k, v in _ZH_LANG_CHAR.items()}

_LANG_ALIASES: dict[str, str] = {
    "jp": "ja",
    "jpn": "ja",
    "japanese": "ja",
    "eng": "en",
    "english": "en",
    "zho": "zh",
    "chi": "zh",
    "chinese": "zh",
    "simplified chinese": "zh",
    "traditional chinese": "zh",
    "fra": "fr",
    "fre": "fr",
    "french": "fr",
    "deu": "de",
    "ger": "de",
    "german": "de",
    "spa": "es",
    "spanish": "es",
    "kor": "ko",
    "korean": "ko",
    "rus": "ru",
    "russian": "ru",
    "ita": "it",
    "italian": "it",
    "por": "pt",
    "portuguese": "pt",
    "ara": "ar",
    "arabic": "ar",
}


def normalize_naming_style(style: Optional[str]) -> str:
    raw = str(style or "").strip().lower()
    return raw if raw in NAMING_STYLES else DEFAULT_NAMING_STYLE


def normalize_lang_code(lang: Optional[str]) -> Optional[str]:
    """把语言代码或名称归一为简洁的 2-3 位 ISO 主码（如 zh-hans → zh, jpn → ja）。"""
    if not lang:
        return None
    raw = str(lang).strip().lower()
    if not raw or raw in {"auto", "und", "unknown", "bi"}:
        return None
    if raw in _LANG_ALIASES:
        return _LANG_ALIASES[raw]
    primary = re.split(r"[-_\s]+", raw, maxsplit=1)[0]
    if primary in _LANG_ALIASES:
        return _LANG_ALIASES[primary]
    if primary in _KNOWN_LANG_CODES:
        return primary
    return None


def _parse_prefixed_stem(stem: str) -> Optional[dict[str, object]]:
    match = _PREFIX_BLOCK_RE.match(stem)
    if match is None:
        return None
    prefix_block, rest = match.group(1), match.group(2)
    tokens = _PREFIX_TOKEN_RE.findall(prefix_block)
    if not tokens:
        return None

    edition = "canonical"
    src_lang: Optional[str] = None
    tgt_lang: Optional[str] = None
    has_lang_pair = False
    has_bilingual_marker = False
    study: Optional[str] = None
    locale: Optional[str] = None
    layout = False
    layout_id: Optional[str] = None

    for raw_token in tokens:
        token = raw_token.strip()
        low = token.lower()

        if low in {"test", "试译"}:
            edition = "preview"
            continue

        if low in {"双语", "bilingual"}:
            has_bilingual_marker = True
            continue

        if low in {"ruby", "注音", "ja-reading"}:
            study = "ja-reading"
            continue

        if low in {"ruby-s", "短段注音", "ja-short"}:
            study = "ja-short"
            continue

        layout_match = _LAYOUT_TOKEN_RE.match(token)
        if layout_match is not None:
            layout = True
            layout_id = layout_match.group(1).lower()
            continue

        if low == "bi" and not has_lang_pair:
            has_lang_pair = True
            continue

        pair_match = _ASCII_PAIR_RE.match(low)
        if pair_match is not None and not has_lang_pair:
            left, right = pair_match.group(1), pair_match.group(2)
            if (left == "bi" or left in _KNOWN_LANG_CODES) and right in _KNOWN_LANG_CODES:
                has_lang_pair = True
                src_lang = None if left == "bi" else left
                tgt_lang = right
                continue

        if len(token) == 2 and token[0] in _CHAR_TO_LANG and token[1] in _CHAR_TO_LANG and not has_lang_pair:
            has_lang_pair = True
            src_lang = _CHAR_TO_LANG[token[0]]
            tgt_lang = _CHAR_TO_LANG[token[1]]
            continue

        if (has_lang_pair or has_bilingual_marker) and locale is None and _LOCALE_TOKEN_RE.match(low):
            locale = low
            continue

        # 遇到任何无法识别的标签即视为普通书名（例如 [2024] History.epub）
        return None

    # 必须至少带有一个语言对或双语标识（单独的 [test] 或 [ruby] 不算双语成品）
    if not (has_lang_pair or has_bilingual_marker):
        return None

    # 也兼容在前缀成品上追加了旧版 _layout_<12hex> 尾缀的情况
    src_stem = rest
    while True:
        tail_match = LAYOUT_TAIL.search(src_stem)
        if tail_match is None:
            break
        layout = True
        layout_id = layout_id or tail_match.group(1).lower()
        src_stem = src_stem[:tail_match.start()]

    if not src_stem:
        return None

    return {
        "edition": edition,
        "locale": locale,
        "layout": layout,
        "layout_id": layout_id,
        "study": study,
        "src_lang": src_lang,
        "tgt_lang": tgt_lang,
        "src_stem": src_stem,
        "is_prefixed": True,
    }


def _parse_legacy_stem(stem: str) -> Optional[dict[str, object]]:
    layout = False
    layout_id: Optional[str] = None
    edition_stem = stem
    while True:
        tail_match = LAYOUT_TAIL.search(edition_stem)
        if tail_match is None:
            break
        layout = True
        layout_id = layout_id or tail_match.group(1).lower()
        edition_stem = edition_stem[:tail_match.start()]

    study_match = STUDY_TAIL.search(edition_stem)
    study = study_match.group(1) if study_match else None
    if study_match is not None:
        edition_stem = edition_stem[:study_match.start()]

    for edition, tail in _EDITION_TAILS:
        if edition_stem.endswith(tail):
            return {
                "edition": edition,
                "locale": None,
                "layout": layout,
                "layout_id": layout_id,
                "study": study,
                "src_lang": "ja" if study else None,
                "tgt_lang": None,
                "src_stem": edition_stem[:-len(tail)],
                "is_prefixed": False,
            }

    match = LOCALE_TAIL.search(edition_stem)
    if match is None:
        return None
    locale_val = match.group(1).lower()
    return {
        "edition": "canonical",
        "locale": locale_val,
        "layout": layout,
        "layout_id": layout_id,
        "study": study,
        "src_lang": "ja" if study else None,
        "tgt_lang": normalize_lang_code(locale_val),
        "src_stem": edition_stem[:match.start()],
        "is_prefixed": False,
    }


def strip_layout_tails(stem: str) -> str:
    """移除文件名中的排版快照标识（同时支持旧尾缀 _layout_<12hex> 与新前缀 [layout-*]/[排版-*]）。"""
    out = stem
    while LAYOUT_TAIL.search(out):
        out = LAYOUT_TAIL.sub("", out)
    prefixed = _parse_prefixed_stem(out)
    if prefixed is not None and prefixed["layout"]:
        match = _PREFIX_BLOCK_RE.match(out)
        if match is not None:
            tokens = [t for t in _PREFIX_TOKEN_RE.findall(match.group(1))
                      if not _LAYOUT_TOKEN_RE.match(t.strip())]
            if tokens:
                return "".join(f"[{t}]" for t in tokens) + f" {match.group(2)}"
    return out


def parse_bilingual_stem(stem: str) -> Optional[dict[str, object]]:
    """完整解析双语成品 stem（包含语言对、排版 ID、是否前缀格式等元信息）。"""
    parsed = _parse_prefixed_stem(stem)
    if parsed is not None:
        return parsed
    return _parse_legacy_stem(stem)


def parse_bilingual_output(name: Union[str, Path]) -> Optional[dict[str, object]]:
    """完整解析双语成品文件名（含扩展名）。"""
    return parse_bilingual_stem(Path(name).stem)


def classify_bilingual_stem(stem: str) -> Optional[dict[str, object]]:
    """按 stem 分类双语成品。非双语成品返回 None；否则返回：
    edition: 'canonical' | 'temp' | 'preview'
    locale:  小写语言标签（如 'zh-hans'）或 None
    layout:  是否带排版快照标识
    study:   可选，日语助读派生类型（'ja-reading' | 'ja-short'），无此标识时省略
    src_stem: 归属源书的 stem（去完成品标识）"""
    parsed = parse_bilingual_stem(stem)
    if parsed is None:
        return None
    result: dict[str, object] = {
        "edition": parsed["edition"],
        "locale": parsed["locale"],
        "layout": bool(parsed["layout"]),
        "src_stem": parsed["src_stem"],
    }
    if parsed["study"] is not None:
        result["study"] = parsed["study"]
    return result


def classify_bilingual_output(name: Union[str, Path]) -> Optional[dict[str, object]]:
    """按文件名（含扩展名）分类双语成品；分类只看 stem，扩展名不限。"""
    return classify_bilingual_stem(Path(name).stem)


def build_output_filename(
    src_stem: str,
    ext: str,
    *,
    style: str = DEFAULT_NAMING_STYLE,
    edition: str = "canonical",
    src_lang: Optional[str] = None,
    tgt_lang: Optional[str] = "zh",
    study: Optional[str] = None,
    locale: Optional[str] = None,
    layout_id: Optional[str] = None,
) -> str:
    """按指定命名方案生成清晰的前缀成品文件名。

    方案 B ("en", 默认):  [ja-zh] 书名.epub / [ja-zh][ruby-s] 书名.epub / [test][ja-zh] 书名.epub
    方案 A ("mixed"):    [ja-zh] 书名.epub / [ja-zh][短段注音] 书名.epub / [test][ja-zh] 书名.epub
    方案 C ("zh"):       [日中][双语] 书名.epub / [日中][短段注音] 书名.epub / [test][日中][双语] 书名.epub
    """
    norm_ext = ext if ext.startswith(".") else f".{ext}"
    if edition == "temp":
        return f"{src_stem}_bilingual_temp{norm_ext}"

    resolved_style = normalize_naming_style(style)
    s_code = normalize_lang_code(src_lang)
    t_code = normalize_lang_code(tgt_lang)
    if study in {"ja-reading", "ja-short"} and s_code is None:
        s_code = "ja"

    tags: list[str] = []
    if edition == "preview":
        tags.append("test")

    if resolved_style == "zh":
        cs = _ZH_LANG_CHAR.get(s_code) if s_code else None
        ct = _ZH_LANG_CHAR.get(t_code) if t_code else None
        if cs and ct and cs != ct:
            tags.append(f"{cs}{ct}")
            if not study and not layout_id and not locale:
                tags.append("双语")
        elif s_code and t_code:
            tags.append(f"{s_code}-{t_code}")
            if not study and not layout_id and not locale:
                tags.append("双语")
        else:
            tags.append("双语")
    else:
        if s_code and t_code:
            tags.append(f"{s_code}-{t_code}")
        elif t_code:
            tags.append(f"bi-{t_code}")
        else:
            tags.append("bi")

    if locale:
        tags.append(str(locale).strip().lower())

    if study == "ja-reading":
        tags.append("ruby" if resolved_style == "en" else "注音")
    elif study == "ja-short":
        tags.append("ruby-s" if resolved_style == "en" else "短段注音")

    if layout_id:
        clean_id = re.sub(r"[^0-9a-f]", "", str(layout_id).lower())[:12]
        if clean_id:
            tags.append(f"{'layout' if resolved_style == 'en' else '排版'}-{clean_id}")

    prefix = "".join(f"[{tag}]" for tag in tags)
    return f"{prefix} {src_stem}{norm_ext}"


def build_source_study_filename(
    src_stem: str,
    ext: str,
    *,
    style: str = DEFAULT_NAMING_STYLE,
) -> str:
    """源书单独注音下载时的文件名（不含双语标识，不视为双语成品）。"""
    norm_ext = ext if ext.startswith(".") else f".{ext}"
    tag = "ruby" if normalize_naming_style(style) == "en" else "注音"
    return f"[{tag}] {src_stem}{norm_ext}"


def find_edition_outputs(book: Path, edition: str = "canonical") -> list[Path]:
    """在源书所在目录中查找匹配的所有纯正本或纯试译版（同时兼容新前缀和旧 _bilingual 后缀）。"""
    parent = book.parent
    if not parent.is_dir():
        return []
    target_ext = book.suffix.lower()
    matches: list[tuple[float, int, Path]] = []
    for entry in parent.iterdir():
        if entry.is_symlink() or not entry.is_file() or entry.name.startswith("."):
            continue
        if entry.suffix.lower() != target_ext:
            continue
        parsed = parse_bilingual_output(entry.name)
        if parsed is None:
            continue
        if (parsed["src_stem"] == book.stem
                and parsed["edition"] == edition
                and parsed["locale"] is None
                and not parsed["layout"]
                and parsed["study"] is None):
            try:
                mtime = entry.stat().st_mtime
            except OSError:
                mtime = 0.0
            matches.append((mtime, 1 if parsed["is_prefixed"] else 0, entry))
    matches.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [item[2] for item in matches]


def find_canonical_output(book: Path) -> Optional[Path]:
    """定位某本源书当前的双语正本（新前缀或旧 _bilingual 后缀）。"""
    found = find_edition_outputs(book, "canonical")
    return found[0] if found else None


def find_preview_output(book: Path) -> Optional[Path]:
    """定位某本源书当前的双语试译版（新前缀或旧 _bilingual_preview 后缀）。"""
    found = find_edition_outputs(book, "preview")
    return found[0] if found else None
