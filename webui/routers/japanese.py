"""Japanese study preview and download. No remote calls or writes to books."""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal
from zipfile import BadZipFile

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from lxml import etree
from starlette.background import BackgroundTask

from book_maker import japanese


def study_router(source_book) -> APIRouter:
    router = APIRouter()

    @router.get("/api/books/japanese")
    def study(name: str, edition: Literal["source", "bilingual", "translation"] = "source",
              chapter: int = Query(-1, ge=-1), kana: bool = True, loans: bool = True,
              download: bool = False):
        book = source_book(name)
        if book.suffix.lower() not in {".epub", ".txt"}:
            raise HTTPException(400, "请选择 EPUB 或 TXT / Select an EPUB or TXT")
        if edition != "source":
            book = book.with_name(f"{book.stem}_bilingual.epub")
            if not book.is_file() or book.is_symlink() or not name.lower().endswith(".epub"):
                raise HTTPException(404, "找不到双语正本 / Bilingual edition unavailable")
        if not kana and not loans:
            raise HTTPException(400, "请至少选择一种标注 / Select an annotation")
        side = "translation" if edition == "translation" else "source"
        work = TemporaryDirectory(prefix="mollibrary-ja-")
        pending_download = False
        try:
            src = book
            if book.suffix.lower() == ".txt":
                src = Path(work.name) / "text.epub"
                japanese.text_epub(book, src)
            if not download:
                return japanese.preview(src, chapter, side)
            target = Path(work.name) / "reading.epub"
            japanese.export(src, target, kana, loans, side)
            response = FileResponse(target, media_type="application/epub+zip",
                                    filename=f"{book.stem}_ja-reading.epub",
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
