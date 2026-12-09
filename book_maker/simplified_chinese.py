"""zh-hans 目标译文的简体字形规范化（提示层之外的第二道防线）。

实测本地模型即便收到提示层约束（base_translator 的
SIMPLIFIED_CHINESE_DIRECTIVE）仍可能在译文中夹带繁体字形，因此
在 EPUB 译文的统一插入点（helper.insert_trans / insert_segment_pairs
及合并段落路径）对译文文本做标准 OpenCC t2s 转换（含词组表）。

硬边界：
* 只作用于译文文本；源文节点、脚注原文、原书其余内容不经过此处；
* 繁体（zh-hant）与其他目标语言不启用规范化，输出逐字不变；
* OpenCC 初始化/转换失败必须中止当前 EPUB 翻译并给出清楚错误，
  绝不静默退回繁简混杂字形（检查点按段落落盘，可修复后续译）。
"""

import threading

# 简体中文目标语言的判别集合：实际值可能来自 LANGUAGES 的名称（"simplified
# chinese"）、语言代码（zh-hans / zh-cn）或用户手输的别名，大小写不敏感。
# 此处是唯一真源；base_translator 从这里 re-export。
_SIMPLIFIED_CHINESE_VARIANTS = frozenset(
    {
        "simplified chinese",
        "chinese simplified",
        "chinese (simplified)",
        "chinese, simplified",
        "simplified",
        "简体中文",
        "简体",
        "zh-hans",
        "zh hans",
        "zh-hans-cn",
        "zh",
        "zh-cn",
        "zh cn",
        "zh_hans",
        "zh_cn",
    }
)

# 标准 OpenCC t2s：繁→简单字 + 词组表（TSPhrases）。刻意不用 tw2s/hk2s
# 等地区变体配置，避免引入地区词改写（如 軟體→軟件 之外的词汇替换）。
OPENCC_CONFIG = "t2s"

_converter = None
_converter_lock = threading.Lock()


class SimplifiedConversionError(RuntimeError):
    """OpenCC 初始化或转换失败。

    规范化是 zh-hans 目标的硬性要求：失败必须中止当前 EPUB 翻译，
    绝不静默输出繁简混杂字形。
    """


def is_simplified_chinese_target(language) -> bool:
    normalized = " ".join(str(language or "").strip().lower().split())
    return normalized in _SIMPLIFIED_CHINESE_VARIANTS


def get_t2s_converter():
    """惰性初始化并复用同一个 OpenCC 转换器（词典加载昂贵，禁止按段重载）。"""
    global _converter
    if _converter is None:
        with _converter_lock:
            if _converter is None:
                try:
                    import opencc
                except ImportError as exc:
                    raise SimplifiedConversionError(
                        "简体字形规范化依赖 opencc 未安装（pip install opencc），"
                        "已中止当前 EPUB 翻译，不静默输出繁简混杂字形"
                    ) from exc
                try:
                    _converter = opencc.OpenCC(OPENCC_CONFIG)
                except Exception as exc:
                    raise SimplifiedConversionError(
                        f"OpenCC 配置 {OPENCC_CONFIG!r} 初始化失败，"
                        f"已中止当前 EPUB 翻译: {exc}"
                    ) from exc
    return _converter


def to_simplified(text):
    """t2s 转换（单字 + 词组）；失败抛 SimplifiedConversionError，不静默。"""
    if not isinstance(text, str):
        raise SimplifiedConversionError(
            f"译文规范化收到非字符串输入（{type(text).__name__}），"
            "已中止当前 EPUB 翻译"
        )
    try:
        return get_t2s_converter().convert(text)
    except SimplifiedConversionError:
        raise
    except Exception as exc:
        raise SimplifiedConversionError(
            f"OpenCC t2s 转换失败，已中止当前 EPUB 翻译: {exc}"
        ) from exc
