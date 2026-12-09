"""Vision page checkpoints and EPUB rebuilds without a GPU or network."""

import json
from pathlib import Path
from zipfile import ZipFile

import httpx
import pymupdf
import pytest

from book_maker.epub_validator import validate_epub
from book_maker.layout_export import export_layout_epub
from document_processing import pipeline, storage, vlm_pipeline, vlm_renderer, vlm_translator
from document_processing.config import DocConfig
from webui.local_llm import _ngl_for, devices, manifest, runtime


def _scanned_pdf(path):
    with pymupdf.open() as document:
        page = document.new_page(width=300, height=440)
        for y in range(30, 350, 22):
            page.insert_text((35, y), "Original scanned text", fontsize=15)
        image = page.get_pixmap().tobytes("png")
    with pymupdf.open() as document:
        page = document.new_page(width=300, height=440)
        page.insert_image(page.rect, stream=image)
        document.new_page(width=300, height=440)
        document.save(path)


@pytest.mark.parametrize("output", ["translated", "bilingual"])
def test_scan_resume_and_edit_rebuild(tmp_path, monkeypatch, output):
    source = tmp_path / "scan.pdf"
    _scanned_pdf(source)
    calls = []

    def response(request):
        data = json.loads(request.content)
        assert request.url.host == "127.0.0.1"
        assert data["messages"][0]["content"][1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
        calls.append(data)
        text = "[SRC] Some text.\n[TR] 原始译文。" if output == "bilingual" else "# 第一章\n\n原始译文。"
        return httpx.Response(200, json={"choices": [{"message": {"content": text}, "finish_reason": "stop"}]})

    monkeypatch.setattr(vlm_translator, "connection", lambda: ("http://127.0.0.1:8724/v1", "index-translate-9b"))
    monkeypatch.setattr(vlm_translator, "http_client", lambda: httpx.Client(transport=httpx.MockTransport(response)))
    monkeypatch.setattr(vlm_pipeline.KeepAwake, "start", lambda self: None)
    cfg = DocConfig(doc_root=str(tmp_path / "library"), doc_id="scan", pdf=str(source),
                    vlm_enabled=True, vlm_output=output)
    assert pipeline.run(cfg) == 0
    assert len(calls) == 1
    with storage.open_db(cfg.db_path()) as conn:
        rows = vlm_pipeline.pages(conn, cfg)
        assert [row["status"] for row in rows] == ["done", "skipped_blank"]
        original = rows[0]["raw_markdown"]
        edited = "[SRC] Some text.\n[TR] 人工修订。" if output == "bilingual" else "人工修订。"
        assert vlm_pipeline.edit(conn, cfg, 1, 0, edited)
    assert pipeline.run(cfg) == 0
    assert len(calls) == 1
    cfg.from_review = True
    assert pipeline.run(cfg) == 0
    assert len(calls) == 1
    with storage.open_db(cfg.db_path()) as conn:
        assert vlm_pipeline.pages(conn, cfg, 1)[0]["raw_markdown"] == original
        artifact = Path(storage.list_outputs(conn, cfg.doc_id)[0]["path"])
    assert validate_epub(artifact).ok
    with ZipFile(artifact) as epub:
        chapter = epub.read("EPUB/ch001.xhtml").decode()
        assert "人工修订" in chapter
        if output == "bilingual":
            assert 'class="bilingual-source"' in chapter and 'class="bilingual-translation"' in chapter
    if output == "bilingual":
        style = {"fontFamily": "serif", "fontSize": 18, "fontWeight": "normal",
                 "inkGray": 30, "lineHeight": 1.7, "paragraphGap": 8,
                 "alignment": "left", "indent": False}
        layout = export_layout_epub(artifact, artifact.parent, {
            "source": style, "translation": style, "pageMargin": 40,
            "readingOrder": "translation-first",
        })
        assert layout["bilingual_pairs"] == 1
        assert layout["validation"]["ok"]


def test_runtime_and_page_selection():
    args = runtime.build_args("llama-server", "model", "127.0.0.1", 8724, 8192, 1,
                              2, "cpu", 0, mmproj_path="vision.gguf")
    assert args[args.index("--mmproj") + 1] == "vision.gguf"
    assert vlm_renderer.page_numbers("5,1-3,2", 5) == [0, 1, 2, 4]
    with pytest.raises(ValueError):
        vlm_renderer.page_numbers("1-999", 5)

def test_vision_offload_uses_reported_free_vulkan_memory(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.delenv("BBM_LLM_NGL", raising=False)
    monkeypatch.setattr(manifest, "MODEL_KEY", "index-translate-9b")
    monkeypatch.setattr(manifest, "MODEL_NGL", 28)
    monkeypatch.setattr(devices.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(
        returncode=0,
        stdout="  Vulkan2: AMD Radeon RX 580 2048SP (RADV POLARIS10) (16384 MiB, 15630 MiB free)"))
    gpu, = devices.enumerate_runtime_gpus(Path("/test/llama-server"))
    assert gpu["index"] == 2 and gpu["vram_mib"] == 16384
    assert _ngl_for({}, vision=True, gpu=gpu) == 99
    assert _ngl_for({}, vision=True, gpu={**gpu, "free_vram_mib": 7000}) == 28
    assert _ngl_for({}, kind="cpu", vision=True, gpu=gpu) == 0
    monkeypatch.setenv("BBM_LLM_NGL", "12")
    assert _ngl_for({}, vision=True, gpu=gpu) == 12


def test_cleanup_keeps_similar_but_distinct_passages():
    prompt = "把图像中可见的书页完整翻译为 简体中文。"
    text = f"共有十五人。\n\n共有十五人。\n\n共有十六人。\n\n{prompt[1:]}"
    cleaned = vlm_translator.clean_completion(text, prompt, bilingual=False)
    assert cleaned == "共有十五人。\n\n共有十六人。"
    assert vlm_translator.join_overlapping("# 第一章\n\n甲。", "甲。\n\n乙。", False) == "# 第一章\n\n甲。\n\n乙。"


def test_truncated_region_retries_halves_with_overlap(tmp_path, monkeypatch):
    source = tmp_path / "scan.pdf"
    _scanned_pdf(source)
    cfg = DocConfig(vlm_enabled=True)
    replies = iter([
        vlm_translator.Completion("partial", "length", 30, 100),
        vlm_translator.Completion("第一段。\n\n接续段。", "stop", 20, 10),
        vlm_translator.Completion("接续段。\n\n末段。", "stop", 20, 10),
    ])
    monkeypatch.setattr(vlm_translator, "translate", lambda *_: next(replies))
    with pymupdf.open(source) as pdf:
        page = pdf[0]
        result = vlm_pipeline._translate_region(None, "", cfg, page, page.rect, b"jpeg", "")
    assert result.reason == "split"
    assert result.text == "第一段。\n\n接续段。\n\n末段。"
    assert result.tokens_in == 70 and result.tokens_out == 120


@pytest.mark.parametrize("drawing", [
    r"\begin{tikzpicture}\draw (0,0) -- (1,1);\end{tikzpicture}",
    '<svg viewBox="0 0 1 1"><path d="M0 0"/><circle r="1"/></svg>',
])
def test_drawing_code_is_flagged_but_surrounding_translation_is_exported(tmp_path, monkeypatch, drawing):
    source = tmp_path / "scan.pdf"
    _scanned_pdf(source)
    text = r"向量 $v_1$ 在 $\mathbb{R}^3$ 中。" + f"\n\n{drawing}\n\n末段。"

    def reply(*args):
        assert "TikZ、SVG" in args[2]
        return vlm_translator.Completion(text, "stop")

    monkeypatch.setattr(vlm_translator, "_request", reply)
    monkeypatch.setattr(vlm_translator, "connection", lambda: ("http://127.0.0.1:8724/v1", "index-translate-9b"))
    monkeypatch.setattr(vlm_pipeline.KeepAwake, "start", lambda self: None)
    cfg = DocConfig(doc_root=str(tmp_path / "library"), doc_id="scan", pdf=str(source),
                    vlm_enabled=True, mode="auto")
    assert pipeline.run(cfg) == 2
    with storage.open_db(cfg.db_path()) as conn:
        row = vlm_pipeline.pages(conn, cfg, 1)[0]
        assert row["status"] == "needs_review" and row["finish_reason"] == "drawing_code"
        assert drawing in row["raw_markdown"]
        artifact = Path(storage.list_outputs(conn, cfg.doc_id)[0]["path"])
    with ZipFile(artifact) as epub:
        chapter = epub.read("EPUB/ch001.xhtml").decode()
        assert "v₁" in chapter and "ℝ³" in chapter and "末段。" in chapter
        assert "Figure needs review" in chapter
        assert "tikzpicture" not in chapter and "viewBox" not in chapter and "&lt;circle" not in chapter


def test_vision_readiness_distinguishes_missing_pdf_from_missing_model(monkeypatch):
    from document_processing import api

    monkeypatch.setattr(api.analyzer, "pymupdf_available", lambda: False)
    assert api._vision_readiness() == {"ready": False, "reason": "pdf_missing"}

    def unavailable():
        raise RuntimeError("model service stopped")

    monkeypatch.setattr(api.analyzer, "pymupdf_available", lambda: True)
    monkeypatch.setattr(vlm_translator, "connection", unavailable)
    assert api._vision_readiness() == {"ready": False, "reason": "model_unavailable"}
    monkeypatch.setattr(vlm_translator, "connection", lambda: ("http://127.0.0.1:8724/v1", "index-translate-9b"))
    assert api._vision_readiness() == {"ready": True, "model_key": "index-translate-9b"}


def test_plain_caption_can_embed_source_page_without_changing_prose():
    from lxml import etree
    from document_processing import vlm_rebuilder

    parent = etree.Element("div")
    vlm_rebuilder.markdown(parent, "参见图 1。\n\n图 1.5：两个向量。", image="page.jpg")
    assert parent.findtext("p") == "参见图 1。"
    assert parent.findtext("figure/figcaption") == "图 1.5：两个向量。"
    assert parent.find("figure/img").get("src") == "page.jpg"
