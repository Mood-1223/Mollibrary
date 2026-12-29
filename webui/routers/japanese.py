"""Japanese study preview, library save, and EPUB/AZW3 download."""
from __future__ import annotations

import asyncio
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Awaitable, Callable, Literal, Optional
from zipfile import BadZipFile

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from lxml import etree
from pydantic import BaseModel, Field, StrictInt
from starlette.background import BackgroundTask

from book_maker import japanese
from book_maker.bilingual_outputs import (
    DEFAULT_NAMING_STYLE,
    build_output_filename,
    build_source_study_filename,
    find_canonical_output,
    find_preview_output,
    parse_bilingual_output,
)
from book_maker.glossary import load_terms, terms_path_for
from book_maker.partial_export import build_partial_kindle_input, read_partial_selection
from webui import local_readings


class StudyRequest(BaseModel):
    name: str
    edition: Literal["source", "bilingual", "preview", "translation"] = "source"
    chapter: int = Field(default=-1, ge=-1)
    kana: bool = True
    loans: bool = True
    download: bool = False
    save: bool = False
    format: Literal["epub", "azw3"] = "epub"
    review: bool = False
    short_pairs: bool = False
    decisions: dict[str, StrictInt] = Field(default_factory=dict, max_length=10000)


def _convert_temp_epub_to_azw3(input_epub: Path, output_azw3: Path, work_dir: Path) -> None:
    exe = shutil.which("ebook-convert")
    if exe is None:
        raise HTTPException(
            503,
            "未检测到 Calibre（ebook-convert）：请安装 Calibre 后再导出 AZW3 / Calibre ebook-convert is required",
        )
    convert_input = input_epub
    selection = read_partial_selection(input_epub)
    if selection is not None:
        convert_input = work_dir / "kindle-input.epub"
        build_partial_kindle_input(input_epub, convert_input)
    css_path = work_dir / "mollibrary-ruby.css"
    css_path.write_text(japanese.RUBY_EXPORT_CSS, encoding="utf-8")
    try:
        proc = subprocess.run(
            [exe, str(convert_input), str(output_azw3), "--extra-css", str(css_path)],
            capture_output=True, text=True, errors="replace", timeout=120, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(504, "AZW3 转换超时（120s），请重试 / AZW3 conversion timed out") from exc
    except OSError as exc:
        raise HTTPException(503, f"无法启动 Calibre ebook-convert：{exc}") from exc
    if proc.returncode != 0 or not output_azw3.is_file() or not output_azw3.stat().st_size:
        output = f"{proc.stdout or ''}\n{proc.stderr or ''}".strip().splitlines()
        reason = (output[-1] if output else "").strip()[:200] or f"exit={proc.returncode}"
        raise HTTPException(422, f"AZW3 转换失败：{reason}")


def study_router(
    source_book,
    local_profile=None,
    save_study: Optional[Callable[[Path, Path, str, str], Awaitable[dict]]] = None,
    naming_style: Optional[Callable[[], str]] = None,
    default_target_lang: Optional[Callable[[], str]] = None,
) -> APIRouter:
    router = APIRouter()

    @router.get("/api/books/japanese")
    async def study(
        name: str,
        edition: Literal["source", "bilingual", "preview", "translation"] = "source",
        chapter: int = Query(-1, ge=-1),
        kana: bool = True,
        loans: bool = True,
        download: bool = False,
        format: Literal["epub", "azw3"] = "epub",
    ):
        return await process(StudyRequest(
            name=name, edition=edition, chapter=chapter, kana=kana,
            loans=loans, download=download, format=format,
        ))

    @router.post("/api/books/japanese")
    async def process(request: StudyRequest):
        name, edition, chapter = request.name, request.edition, request.chapter
        kana, loans = request.kana, request.loans
        source = source_book(name)
        terms_path = terms_path_for(source)
        if terms_path.is_symlink():
            raise HTTPException(400, "术语文件不能是符号链接 / Invalid glossary path")
        terms = load_terms(terms_path) if terms_path.is_file() and edition != "translation" else []
        guide = japanese.ReadingGuide(terms, decisions=request.decisions, collect=request.review)
        if source.suffix.lower() not in {".epub", ".txt"}:
            raise HTTPException(400, "请选择 EPUB 或 TXT / Select an EPUB or TXT")
        book = source
        if edition == "preview":
            found = find_preview_output(source) if name.lower().endswith(".epub") else None
            if found is None or not found.is_file() or found.is_symlink():
                raise HTTPException(404, "找不到双语试译版 / Trial preview unavailable")
            book = found
        elif edition != "source":
            found = find_canonical_output(source) if name.lower().endswith(".epub") else None
            if found is None or not found.is_file() or found.is_symlink():
                raise HTTPException(404, "找不到双语正本 / Bilingual edition unavailable")
            book = found
        if not kana and not loans:
            raise HTTPException(400, "请至少选择一种标注 / Select an annotation")
        side = "translation" if edition == "translation" else "source"
        short_pairs = request.short_pairs and edition in {"bilingual", "preview"}
        suffix = japanese.study_suffix(short_pairs)
        style = naming_style() if naming_style is not None else DEFAULT_NAMING_STYLE
        parsed_book = parse_bilingual_output(book.name) if edition != "source" else None
        tgt_lang = (
            (str(parsed_book["tgt_lang"]) if parsed_book and parsed_book.get("tgt_lang") else None)
            or (default_target_lang() if default_target_lang is not None else None)
            or "zh"
        )
        src_lang = (
            (str(parsed_book["src_lang"]) if parsed_book and parsed_book.get("src_lang") else None)
            or ("ja" if side == "source" else None)
        )
        out_edition = "preview" if edition == "preview" else "canonical"
        work = TemporaryDirectory(prefix="mollibrary-ja-")
        pending_download = False
        try:
            src = book
            if book.suffix.lower() == ".txt":
                src = Path(work.name) / "text.epub"
                await asyncio.to_thread(japanese.text_epub, book, src)
            if not request.download and not request.save:
                page = await asyncio.to_thread(
                    japanese.preview, src, chapter, side, guide=guide, short_pairs=short_pairs)
                if request.review:
                    decisions = {}
                    if guide.questions:
                        if local_profile is None:
                            raise HTTPException(503, "请先启动本地模型 / Local model required")
                        decisions = await asyncio.to_thread(
                            local_readings.review, guide.questions, local_profile())
                        guide.decisions.update(decisions)
                        guide.collect = False
                        page = await asyncio.to_thread(
                            japanese.preview, src, page["chapter"], side, guide=guide, short_pairs=short_pairs)
                    page.update(decisions=decisions, remaining=len(guide.questions) - len(decisions))
                return page

            target = Path(work.name) / "reading.epub"
            await asyncio.to_thread(
                japanese.export, src, target, kana, loans, side, guide=guide, short_pairs=short_pairs)

            if request.save:
                if edition == "source":
                    raise HTTPException(
                        400,
                        "源书注音版请直接下载；双语正本或试译版可保存到书库 / Save to library is for bilingual editions",
                    )
                if save_study is None:
                    raise HTTPException(503, "当前服务不支持保存到书库 / Save to library unavailable")
                target_name = build_output_filename(
                    source.stem,
                    ".epub",
                    style=style,
                    edition=out_edition,
                    src_lang=src_lang,
                    tgt_lang=tgt_lang,
                    study=suffix,
                )
                return await save_study(source, target, target_name, request.format)

            download_name = (
                build_source_study_filename(source.stem, f".{request.format}", style=style)
                if edition == "source"
                else build_output_filename(
                    source.stem,
                    f".{request.format}",
                    style=style,
                    edition=out_edition,
                    src_lang=src_lang,
                    tgt_lang=tgt_lang,
                    study=suffix,
                )
            )

            if request.format == "azw3":
                azw3_target = Path(work.name) / "reading.azw3"
                await asyncio.to_thread(_convert_temp_epub_to_azw3, target, azw3_target, Path(work.name))
                response = FileResponse(
                    azw3_target,
                    media_type="application/vnd.amazon.ebook",
                    filename=download_name,
                    background=BackgroundTask(work.cleanup),
                )
                pending_download = True
                return response

            response = FileResponse(
                target,
                media_type="application/epub+zip",
                filename=download_name,
                background=BackgroundTask(work.cleanup),
            )
            pending_download = True
            return response
        except ImportError as exc:
            raise HTTPException(503, "日语词典尚未安装，请重新运行 WebUI 启动脚本 / Restart via the WebUI launcher to install the dictionary.") from exc
        except HTTPException:
            raise
        except (BadZipFile, etree.XMLSyntaxError, KeyError, ValueError, RuntimeError, OSError) as exc:
            raise HTTPException(422, "无法处理该章节，请检查书籍格式 / Could not process this book") from exc
        finally:
            if not pending_download:
                work.cleanup()

    return router
