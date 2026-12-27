from __future__ import annotations

import importlib.util
import os
import shutil
import struct
import sys
import tempfile
import zlib
from contextlib import asynccontextmanager
from pathlib import Path

from ebooklib import epub
from fastapi import FastAPI
import pymupdf


ROOT = Path(os.environ["MOLLIBRARY_E2E_ROOT"]).resolve()
if ROOT.parent != Path(tempfile.gettempdir()).resolve() or not ROOT.name.startswith(
    "mollibrary-ui2-e2e-"
):
    raise RuntimeError("Playwright data root must be an isolated Mollibrary temp directory")

BOOKS = ROOT / "books"
RUNS = ROOT / "runs"
LOGS = ROOT / "logs"
DOCS = ROOT / "documents"
for directory in (BOOKS, RUNS, LOGS, DOCS):
    directory.mkdir(parents=True, exist_ok=True)

os.environ["BBM_WEBUI_BOOKS_DIR"] = str(BOOKS)
os.environ["BBM_WEBUI_RUNS_DIR"] = str(RUNS)
os.environ["BBM_WEBUI_CONFIG_PATH"] = str(ROOT / "config.json")
os.environ["BBM_WEBUI_LOG_DIR"] = str(LOGS)
os.environ["BBM_WEBUI_SCHEDULE_PATH"] = str(ROOT / "schedule.json")
os.environ["MOL_DOC_DIR"] = str(DOCS)
os.environ["BBM_LLM_CACHE"] = str(ROOT / "llm-cache")


def make_epub(path: Path, *, bilingual: bool, title: str = "Browser Upload Sample", japanese: bool = False) -> None:
    book = epub.EpubBook()
    book.set_identifier(f"mollibrary-playwright-{path.stem}")
    book.set_title(title)
    book.set_language("ja" if japanese else "en")
    book.add_author("E2E Fixture Author")

    chapter = epub.EpubHtml(title="Chapter One", file_name="chapter.xhtml", lang="en")
    if japanese:
        source = "小さな駅で電車を降りて、海の見える道を歩いた。" * 8
        translation = "我在小站下车，沿着能看到海的道路走去。" * 8
        chapter.content = (
            f'<html><body><div class="bilingual-source"><p>{source}</p></div>'
            f'<div class="bilingual-translation"><p>{translation}</p></div></body></html>'
        )
    elif bilingual:
        chapter.content = (
            '<html xmlns="http://www.w3.org/1999/xhtml" '
            'xmlns:epub="http://www.idpf.org/2007/ops"><head><title>Chapter One</title>'
            '<link rel="stylesheet" type="text/css" href="style/bilingual.css" />'
            '</head><body><h1>Chapter One</h1>'
            '<div class="bilingual-source"><p id="source-one">A quiet room.</p></div>'
            '<div class="bilingual-translation"><p>安静的房间。</p></div>'
            '<div class="bilingual-source"><p>Rain tapped at the window.</p></div>'
            '<div class="bilingual-translation"><p>雨点敲打着窗户。</p></div>'
            '<p id="footnote-one" epub:type="footnote">A fixture footnote.</p>'
            '</body></html>'
        )
        book.add_item(epub.EpubItem(
            uid="bilingual-css",
            file_name="style/bilingual.css",
            media_type="text/css",
            content=b"body { color: #222; }\n",
        ))
    else:
        chapter.content = (
            '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Chapter One</title>'
            '</head><body><h1>Chapter One</h1><p>Upload fixture text.</p></body></html>'
        )

    book.add_item(chapter)
    chapters = [chapter]
    if bilingual:
        chapter_two = epub.EpubHtml(
            title="Chapter Two", file_name="chapter-two.xhtml", lang="en",
        )
        chapter_two.content = (
            '<html xmlns="http://www.w3.org/1999/xhtml" '
            'xmlns:epub="http://www.idpf.org/2007/ops"><head><title>Chapter Two</title>'
            '</head><body><h1>Chapter Two</h1>'
            '<div class="bilingual-source"><p>The map led to the old station.</p></div>'
            '<div class="bilingual-translation"><p>地图指向旧车站。</p></div>'
            '<figure><img src="images/synthetic.png" alt="Synthetic illustration" /></figure>'
            '<table><thead><tr><th>Platform</th><th>Time</th></tr></thead>'
            '<tbody><tr><td>North</td><td>8:10</td></tr></tbody></table>'
            '<p epub:type="footnote">A second chapter note.</p>'
            '</body></html>'
        )
        book.add_item(chapter_two)
        chapters.append(chapter_two)

        def png_chunk(kind: bytes, data: bytes) -> bytes:
            payload = kind + data
            return (struct.pack(">I", len(data)) + payload
                    + struct.pack(">I", zlib.crc32(payload) & 0xFFFFFFFF))

        png = (b"\x89PNG\r\n\x1a\n"
               + png_chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0))
               + png_chunk(b"IDAT", zlib.compress(b"\x00\x33\x66\x99\xff"))
               + png_chunk(b"IEND", b""))
        book.add_item(epub.EpubItem(
            uid="synthetic-illustration", file_name="images/synthetic.png",
            media_type="image/png", content=png,
        ))
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.toc = chapters
    book.spine = ["nav", *chapters]
    epub.write_epub(str(path), book, {})


UPLOAD_FIXTURE = ROOT / "upload-sample.epub"
PDF_FIXTURE = ROOT / "review-sample.pdf"
make_epub(UPLOAD_FIXTURE, bilingual=False)
make_epub(ROOT / "short-reading.epub", bilingual=True, japanese=True, title="Short reading")
make_epub(BOOKS / "browser-flow_bilingual.epub", bilingual=True)
make_epub(BOOKS / "Book One.epub", bilingual=False, title="Schedule Fixture One")
make_epub(BOOKS / "Book Two.epub", bilingual=False, title="Schedule Fixture Two")
pdf = pymupdf.open()
pdf_page = pdf.new_page()
pdf_page.insert_text((72, 72), "Synthetic PDF source text for browser review.")
pdf.save(str(PDF_FIXTURE))
pdf.close()

REPO_ROOT = Path(__file__).resolve().parents[3]
shutil.copyfile(REPO_ROOT / "tests" / "fixtures" / "sample_scanned.pdf", ROOT / "scan-sample.pdf")
rapidocr_spec = importlib.util.find_spec("rapidocr")
rapidocr_models = (
    Path(rapidocr_spec.origin).parent / "models"
    if rapidocr_spec and rapidocr_spec.origin else None
)
rapidocr_weights = (
    "PP-OCRv6_det_small.onnx",
    "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
    "PP-OCRv6_rec_small.onnx",
)
(ROOT / "rapidocr-ready.txt").write_text(
    "1" if rapidocr_models and all(
        (rapidocr_models / name).is_file() for name in rapidocr_weights
    ) else "0",
    encoding="utf-8",
)
sys.path.insert(0, str(REPO_ROOT))
from webui import server  # noqa: E402
from webui.routers.frontend_next import register_frontend_next  # noqa: E402
from webui.routers.system_monitor import router as system_monitor_router  # noqa: E402

if (server.RUNS_DIR.resolve() != RUNS.resolve()
        or server.CONFIG_PATH.resolve() != (ROOT / "config.json").resolve()
        or server.SCHEDULE_PATH.resolve() != (ROOT / "schedule.json").resolve()):
    raise RuntimeError("Playwright backend paths are not isolated")
server.LOCAL_MODEL_PATH = ROOT / "local_model.json"
server.SCHEDULE_PATH = ROOT / "schedule.json"
server.LAST_TASK_PATH = ROOT / "last_task.json"
# BBM_WEBUI_SCHEDULE_PATH 已在导入前指向临时根，SCHEDULER 因此只见过临时根状态；
# 此处重建仅作防御（与 /api/schedule/reload 同义），仓库计划状态绝不留在内存里。
server.SCHEDULER = server.ScheduleManager()
server.LOG_DIR = LOGS
server.LOG_FILE = LOGS / "server.log"
server._COVER_CACHE_DIR = RUNS / "covers"
server.CONFIG_PATH.write_text("{}", encoding="utf-8")
if server.doc_router is None or server.DOCTASK is None:
    raise RuntimeError("Playwright host requires the document-processing API")
server.DOCTASK.config_dir = RUNS

async def stop_temporary_document_worker() -> None:
    manager = server.DOCTASK
    if manager is None:
        return
    if manager.is_active():
        await manager.stop()
    reader = getattr(manager, "_reader_task", None)
    if reader is not None and not reader.done():
        await reader


async def reload_schedule_manager() -> dict:
    """仅 E2E：丢弃内存计划状态，从临时根 SCHEDULE_PATH 重建调度器。"""
    server.SCHEDULER = server.ScheduleManager()
    return server.SCHEDULER.status()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    yield
    await stop_temporary_document_worker()


app = FastAPI(lifespan=lifespan)
app.include_router(server.doc_router)
# 只读主机指标与本地模型日志尾读，供监控页真实采样（与主服务同一实现）。
app.include_router(system_monitor_router)
app.add_api_route("/api/info", server.info, methods=["GET"])
app.add_api_route("/api/languages", server.languages, methods=["GET"])
app.add_api_route("/api/server/logs", server.server_logs, methods=["GET"])
app.add_api_route("/api/task/status", server.task_status, methods=["GET"])
app.add_api_route("/api/task/logs", server.task_logs, methods=["GET"])
app.add_api_route("/api/task/stream", server.task_stream, methods=["GET"])
app.add_api_route("/api/config", server.get_config, methods=["GET"])
app.add_api_route("/api/config", server.put_config, methods=["PUT"])
app.add_api_route("/api/local-model/health", server.local_model_health, methods=["GET"])
app.add_api_route("/api/local-model/setup/status", server.local_model_setup_status, methods=["GET"])
app.add_api_route("/api/cloud-profiles", server.get_cloud_profiles, methods=["GET"])
app.add_api_route("/api/cloud-profiles", server.create_cloud_profile, methods=["POST"])
app.add_api_route("/api/cloud-profiles/{profile_id}", server.update_cloud_profile, methods=["PUT"])
app.add_api_route("/api/cloud-profiles/{profile_id}/activate", server.activate_cloud_profile, methods=["POST"])
app.add_api_route("/api/cloud-profiles/{profile_id}", server.delete_cloud_profile, methods=["DELETE"])
app.add_api_route("/api/cache", server.cache_inventory, methods=["GET"])
app.add_api_route("/api/cache", server.clear_cache, methods=["DELETE"])
app.add_api_route("/api/books", server.list_books, methods=["GET"])
app.add_api_route("/api/books/trash", server.delete_book, methods=["POST"])
app.add_api_route("/api/books/trash", server.list_trash, methods=["GET"])
app.add_api_route("/api/books/trash/{key}/restore", server.restore_book, methods=["POST"])
app.add_api_route("/api/books/trash/{key}", server.purge_book, methods=["DELETE"])
app.include_router(server.study_router(server._source_book))
app.add_api_route("/api/versions", server.create_version, methods=["POST"])
app.add_api_route("/api/versions/{version_id}/restore", server.restore_version, methods=["POST"])
app.add_api_route("/api/versions/{version_id}/download", server.version_download, methods=["GET"])
app.add_api_route("/api/books/upload", server.upload_book, methods=["POST"])
app.add_api_route("/api/books/progress", server.book_progress, methods=["GET"])
app.add_api_route("/api/books/terms", server.get_book_terms, methods=["GET"])
app.add_api_route("/api/books/terms", server.put_book_terms, methods=["PUT"])
app.add_api_route("/api/books/terms", server.delete_book_terms, methods=["DELETE"])
app.add_api_route("/api/books/terms/suggest", server.suggest_book_terms, methods=["POST"])
app.add_api_route("/api/books/toc", server.book_toc, methods=["GET"])
app.add_api_route("/api/books/cover", server.book_cover, methods=["GET"])
app.add_api_route("/api/schedule", server.get_schedule, methods=["GET"])
app.add_api_route("/api/schedule", server.put_schedule, methods=["PUT"])
app.add_api_route("/api/schedule/reload", reload_schedule_manager, methods=["POST"])
app.add_api_route("/api/outputs", server.outputs, methods=["GET"])
app.add_api_route("/api/outputs/layout", server.outputs_layout, methods=["POST"])
app.add_api_route("/api/download", server.download, methods=["GET"])
app.add_api_route("/api/versions", server.versions, methods=["GET"])
register_frontend_next(app, server.NEXT_DIST_DIR)


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ["MOLLIBRARY_E2E_PORT"])
    if port == 8723:
        raise RuntimeError("Playwright server must not use the user's WebUI port")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
