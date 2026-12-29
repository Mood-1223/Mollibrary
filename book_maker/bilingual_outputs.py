"""双语成品文件名分类的单一来源。

webui 的 /api/outputs、书库源清单（/api/books、缓存清单）、翻译成品定位/导出/
排版入口，以及 book_maker.layout_export 的来源校验，全部经由本模块分类，
避免各端点各自维护后缀列表而漏掉语言变体（如 *_bilingual_zh-hans.epub）。

识别的命名模式（<src> 为源书 stem）：
  <src>_bilingual                        正本
  <src>_bilingual_temp                   续译中间文件
  <src>_bilingual_preview                试译预览
  <src>_bilingual_<locale>               语言变体（BCP47 风格，如 zh-hans / en_US）
  上述任意一种 + _layout_<12hex>         排版版本
其余命名一律不算双语成品（返回 None，视为普通源书候选）。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional, Union

# 排版版本尾缀：任何成品都可以带一个不可变排版快照尾缀
LAYOUT_TAIL = re.compile(r"_layout_[0-9a-f]{12}$")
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


def strip_layout_tails(stem: str) -> str:
    while LAYOUT_TAIL.search(stem):
        stem = LAYOUT_TAIL.sub("", stem)
    return stem


def classify_bilingual_stem(stem: str) -> Optional[dict[str, object]]:
    """按 stem 分类双语成品。非双语成品返回 None；否则返回：
    edition: 'canonical' | 'temp' | 'preview'
    locale:  小写语言标签（如 'zh-hans'）或 None
    layout:  是否带 _layout_<12hex> 尾缀
    study:   可选，日语助读派生类型（'ja-reading' | 'ja-short'），无此尾缀时省略
    src_stem: 归属源书的 stem（去完成品尾缀）"""
    layout = bool(LAYOUT_TAIL.search(stem))
    edition_stem = strip_layout_tails(stem) if layout else stem
    study_match = STUDY_TAIL.search(edition_stem)
    study = study_match.group(1) if study_match else None
    if study_match is not None:
        edition_stem = edition_stem[:study_match.start()]
    for edition, tail in _EDITION_TAILS:
        if edition_stem.endswith(tail):
            result: dict[str, object] = {
                "edition": edition, "locale": None, "layout": layout,
                "src_stem": edition_stem[:-len(tail)],
            }
            if study is not None:
                result["study"] = study
            return result
    match = LOCALE_TAIL.search(edition_stem)
    if match is None:
        return None
    result = {
        "edition": "canonical", "locale": match.group(1).lower(),
        "layout": layout, "src_stem": edition_stem[:match.start()],
    }
    if study is not None:
        result["study"] = study
    return result


def classify_bilingual_output(name: Union[str, Path]) -> Optional[dict[str, object]]:
    """按文件名（含扩展名）分类双语成品；分类只看 stem，扩展名不限。"""
    return classify_bilingual_stem(Path(name).stem)
