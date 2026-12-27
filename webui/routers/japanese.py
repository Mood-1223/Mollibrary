"""Japanese study preview and download. No remote calls or writes to books."""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal
from zipfile import BadZipFile

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from lxml import etree
from pydantic import BaseModel, Field, StrictInt
from starlette.background import BackgroundTask

from book_maker import japanese
from book_maker.glossary import load_terms, terms_path_for
from webui import local_readings


class StudyRequest(BaseModel):
    name: str
    edition: Literal["source", "bilingual", "translation"] = "source"
    chapter: int = Field(default=-1, ge=-1)
    kana: bool = True
    loans: bool = True
    download: bool = False
    review: bool = False
    short_pairs: bool = False
    decisions: dict[str, StrictInt] = Field(default_factory=dict, max_length=10000)


def study_router(source_book, local_profile=None) -> APIRouter:
    router = APIRouter()

    @router.get("/api/books/japanese")
    def study(name: str, edition: Literal["source", "bilingual", "translation"] = "source",
              chapter: int = Query(-1, ge=-1), kana: bool = True, loans: bool = True,
              download: bool = False):
        return process(StudyRequest(name=name, edition=edition, chapter=chapter, kana=kana,
                                    loans=loans, download=download))

    @router.post("/api/books/japanese")
    def process(request: StudyRequest):
        name, edition, chapter = request.name, request.edition, request.chapter
        kana, loans = request.kana, request.loans
        book = source_book(name)
        terms_path = terms_path_for(book)
        if terms_path.is_symlink():
            raise HTTPException(400, "术语文件不能是符号链接 / Invalid glossary path")
        terms = load_terms(terms_path) if terms_path.is_file() and edition != "translation" else []
        guide = japanese.ReadingGuide(terms, decisions=request.decisions, collect=request.review)
        if book.suffix.lower() not in {".epub", ".txt"}:
            raise HTTPException(400, "请选择 EPUB 或 TXT / Select an EPUB or TXT")
        if edition != "source":
            book = book.with_name(f"{book.stem}_bilingual.epub")
            if not book.is_file() or book.is_symlink() or not name.lower().endswith(".epub"):
                raise HTTPException(404, "找不到双语正本 / Bilingual edition unavailable")
        if not kana and not loans:
            raise HTTPException(400, "请至少选择一种标注 / Select an annotation")
        side = "translation" if edition == "translation" else "source"
        short_pairs = request.short_pairs and edition == "bilingual"
        work = TemporaryDirectory(prefix="mollibrary-ja-")
        pending_download = False
        try:
            src = book
            if book.suffix.lower() == ".txt":
                src = Path(work.name) / "text.epub"
                japanese.text_epub(book, src)
            if not request.download:
                page = japanese.preview(src, chapter, side, guide=guide, short_pairs=short_pairs)
                if request.review:
                    decisions = {}
                    if guide.questions:
                        if local_profile is None:
                            raise HTTPException(503, "请先启动本地模型 / Local model required")
                        decisions = local_readings.review(guide.questions, local_profile())
                        guide.decisions.update(decisions)
                        guide.collect = False
                        page = japanese.preview(src, page["chapter"], side, guide=guide, short_pairs=short_pairs)
                    page.update(decisions=decisions, remaining=len(guide.questions) - len(decisions))
                return page
            target = Path(work.name) / "reading.epub"
            japanese.export(src, target, kana, loans, side, guide=guide, short_pairs=short_pairs)
            suffix = "ja-short" if short_pairs else "ja-reading"
            response = FileResponse(target, media_type="application/epub+zip",
                                    filename=f"{book.stem}_{suffix}.epub",
                                    background=BackgroundTask(work.cleanup))
            pending_download = True
            return response
        except ImportError as exc:
            raise HTTPException(503, "日语词典尚未安装，请重新运行 WebUI 启动脚本 / Restart via the WebUI launcher to install the dictionary.") from exc
        except (BadZipFile, etree.XMLSyntaxError, KeyError, ValueError, RuntimeError, OSError) as exc:
            raise HTTPException(422, "无法处理该章节，请检查书籍格式 / Could not process this book") from exc
        finally:
            if not pending_download:
                work.cleanup()

    return router
