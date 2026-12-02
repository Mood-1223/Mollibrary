# -*- coding: utf-8 -*-
"""翻译管线错误分类。

阶段4要求明确区分「服务错误」与「翻译错误」：
* 服务错误（本地 llama-server 崩溃/被停、网络不通、认证失败、配额受限等）：
  译文内容与原文无关，**绝不把空串或占位文本写进检查点**；loader 捕获后
  先保存检查点再向上传播，WebUI 依据标记文案归因为服务侧问题。
* 翻译错误（段落本身导致的问题，如原文为空、质量校验硬失败）：同样抛出，
  但不携带服务不可用标记。

日志标记（供 webui/server.py classify_failure 归因）：
  ``SERVICE_UNAVAILABLE::`` —— 服务器侧故障（可保存检查点、可稍后恢复续译）。
"""

from __future__ import annotations


SERVICE_UNAVAILABLE_MARK = "SERVICE_UNAVAILABLE::"


class TranslationError(Exception):
    """翻译管线错误基类。"""


class ServiceUnavailableError(TranslationError):
    """推理服务不可用（本地服务崩溃/被停、连接被拒、HTTP 5xx 等）。

    携带 ``SERVICE_UNAVAILABLE::`` 标记，loader/WebUI 可据此区分服务错误，
    提示用户「保存进度后可等服务恢复再续译」。
    """

    def __init__(self, message: str, cause: Exception | None = None) -> None:
        self.cause = cause
        super().__init__(f"{SERVICE_UNAVAILABLE_MARK}{message}")


class EmptyTranslationError(ServiceUnavailableError):
    """重试耗尽仍未得到任何非空译文（含服务返回空内容）。"""
