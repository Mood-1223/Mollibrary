"""document_processing — PDF → OCR → 人工校正 → EPUB/AZW3 子系统。

与翻译系统（book_maker）完全隔离：本包独立数据目录（doc_library/）、独立
SQLite、独立 CLI（make_ebook.py）、独立 REST 前缀（/api/doc/*）。

包本身只定义版本号并提供**惰性 re-export**（PEP 562 ``__getattr__``）：
``import document_processing`` 不会拉起任何子模块，更不可能触碰
pymupdf / rapidocr / openai 等重依赖 —— 那些只存在于后续阶段的模块里，
且必须函数内惰性 import（见 CONTRACT.md 通用规则 #2）。
"""

from __future__ import annotations

import importlib
from typing import Any

__version__ = "0.1.0"

# name -> 承载它的子模块（全部纯 stdlib，可安全惰性加载）
_LAZY_EXPORTS: dict[str, str] = {
    # models.py
    "BLOCK_KINDS": "models",
    "PAGE_KINDS": "models",
    "SOURCE_TYPES": "models",
    "DOC_KINDS": "models",
    "REVIEW_STATES": "models",
    "DOC_STATES": "models",
    "OUTPUT_FORMATS": "models",
    "OCR_ENGINES": "models",
    "CHAPTER_MODES": "models",
    "STAGES": "models",
    "TextBlock": "models",
    "PageInfo": "models",
    "Chapter": "models",
    "DocumentMeta": "models",
    "QcReport": "models",
    "cjk_ratio": "models",
    "guess_lang": "models",
    "normalize_for_match": "models",
    "is_page_number_line": "models",
    # config.py
    "ProofreadConfig": "config",
    "DocConfig": "config",
    # storage.py
    "SCHEMA_VERSION": "storage",
    "connect": "storage",
    "open_db": "storage",
    "init_db": "storage",
}


def __getattr__(name: str) -> Any:
    module_name = _LAZY_EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(f".{module_name}", __package__ or "document_processing"), name)
    globals()[name] = value  # 缓存，后续访问零开销
    return value


def __dir__() -> list[str]:
    return sorted(list(globals()) + list(_LAZY_EXPORTS))
