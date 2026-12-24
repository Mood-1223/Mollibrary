"""Reviewable, single-request glossary drafts for the managed local model."""
from __future__ import annotations

from pathlib import Path
from threading import Lock
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, Field

from book_maker.glossary import local_extraction_messages, sample_passages, verified_terms
from book_maker.network_policy import is_loopback_api_base

_BUSY = Lock()


class DraftRequest(BaseModel):
    name: str
    language: str
    only_filelist: str = ""
    translate_tags: str = Field(default="p", max_length=512)


def passages(book: Path, request: DraftRequest):
    if book.suffix.lower() == ".epub":
        from book_maker.loader.epub_loader import _read_epub_safe, iter_glossary_texts
        yield from iter_glossary_texts(_read_epub_safe(str(book)), request.translate_tags.strip() or "p",
                                       request.only_filelist)
    elif book.suffix.lower() == ".srt":
        from book_maker.loader.srt_loader import SRTBookLoader
        for block in SRTBookLoader._parse_srt(book.read_text(encoding="utf-8-sig")):
            yield block["text"]
    else:
        with book.open(encoding="utf-8-sig") as stream:
            yield from stream


def _complete(base: str, model: str, messages: list[dict]) -> str:
    # Do not forward credentials, use system proxies or follow redirects.
    with httpx.Client(trust_env=False, follow_redirects=False, timeout=httpx.Timeout(120, connect=4)) as client:
        response = client.post(base.rstrip("/") + "/chat/completions", json={
            "model": model, "messages": messages, "temperature": 0, "max_tokens": 512,
        })
        response.raise_for_status()
        return response.json()["choices"][0]["message"]["content"]


def suggest(book: Path, request: DraftRequest, language: str, local: dict) -> dict:
    base = local["api_base"]
    url = urlsplit(base)
    if (url.scheme not in ("http", "https") or not is_loopback_api_base(base)
            or url.username or url.password or url.query or url.fragment):
        raise HTTPException(400, "术语草稿只支持本机回环地址 / Local loopback model required")
    if not _BUSY.acquire(blocking=False):
        raise HTTPException(409, "本地模型正在提取术语 / Glossary generation in progress")
    try:
        try:
            sample = sample_passages(passages(book, request))
        except Exception as exc:
            raise HTTPException(422, "无法读取原文，请检查书籍格式和编码 / Cannot read source book") from exc
        if not sample:
            raise HTTPException(422, "选定范围内没有正文，请检查章节和标签 / No matching source paragraphs")
        try:
            raw = _complete(base, local["model_name"], local_extraction_messages(sample, language))
            rows = verified_terms(raw, sample, language)
        except httpx.HTTPError as exc:
            raise HTTPException(503, "本地模型请求失败，请检查服务状态 / Local model request failed") from exc
        except (IndexError, KeyError, TypeError, ValueError, RuntimeError) as exc:
            raise HTTPException(422, "本地模型未返回有效术语，请重试或手动填写 / Invalid glossary response") from exc
        try:
            from book_maker.japanese import suggest_readings
            suggest_readings(rows, sample)
        except (ImportError, RuntimeError, ValueError, OSError):
            # Japanese dictionary support is optional for glossary extraction.
            pass
        return {"terms": rows, "sample_chars": len(sample)}
    finally:
        _BUSY.release()
