"""Tests for document_processing.config — DocConfig / ProofreadConfig.

Covers: JSON round-trip, env override priority, tolerance of unknown/missing
keys, validate() rejecting every documented invalid input, and the
doc_library/ path layout (DESIGN.md §3.2) derived purely from tmp_path.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from document_processing import config as dp_config
from document_processing import models
from document_processing.config import DocConfig, ProofreadConfig

_ENV_KEYS = ("MOL_DOC_DIR", "MOL_TESSERACT_CMD", "MOL_EBOOK_CONVERT",
             "MOL_OCR_LANG", "MOL_OCR_DPI")


@pytest.fixture(autouse=True, scope="function")
def _clean_env(monkeypatch):
    """本文件内部隔离：任何 MOL_* 残留在断言前清掉（autouse 仅作用于本模块，
    不影响其它测试文件的收集与行为）。"""
    for k in _ENV_KEYS:
        monkeypatch.delenv(k, raising=False)


def _touch_pdf(tmp_path: Path, name: str = "book.pdf") -> str:
    p = tmp_path / name
    p.write_bytes(b"%PDF-1.4\n%\xE2\xE3\xCF\xD3\n%%EOF\n")
    return str(p)


# ---------------------------------------------------------------------------
# defaults
# ---------------------------------------------------------------------------


def test_proofread_disabled_by_default():
    # 硬性要求 #7：默认不得自动改写 OCR 原文
    assert ProofreadConfig().enabled is False


def test_docconfig_defaults():
    cfg = DocConfig()
    assert cfg.formats == ["epub"]
    assert cfg.ocr == "auto"
    assert cfg.mode == "auto"
    assert cfg.chapters == "auto"
    assert cfg.ocr_dpi == 200
    assert cfg.resume is True
    assert cfg.from_review is False
    assert isinstance(cfg.proofread, ProofreadConfig)
    assert cfg.proofread.enabled is False


# ---------------------------------------------------------------------------
# from_dict / JSON round-trip
# ---------------------------------------------------------------------------


def test_from_dict_missing_keys_use_defaults():
    cfg = DocConfig.from_dict({"pdf": "x.pdf"})
    assert cfg.pdf == "x.pdf"
    assert cfg.formats == ["epub"]
    assert cfg.proofread.backend == "ollama"


def test_from_dict_ignores_unknown_keys():
    cfg = DocConfig.from_dict({"pdf": "x.pdf", "totally_unknown": 42,
                               "legacy_clean": {"remove_headers": True}})
    assert cfg.pdf == "x.pdf"
    assert not hasattr(cfg, "totally_unknown")


def test_from_dict_nested_proofread():
    cfg = DocConfig.from_dict({"proofread": {"enabled": True, "model_name": "qwen3-4b",
                                             "oops": 1}})
    assert cfg.proofread.enabled is True
    assert cfg.proofread.model_name == "qwen3-4b"


def test_json_roundtrip(tmp_path):
    src = DocConfig(
        pdf="a.pdf", doc_id="d1", doc_root=str(tmp_path / "root"),
        formats=["epub", "azw3"], ocr="rapidocr", ocr_dpi=300, mode="review",
        title="标题", author="作者", language="zh",
        proofread=ProofreadConfig(enabled=True, backend="api", model_name="m"),
    )
    p = tmp_path / "cfg.json"
    src.save(p)
    loaded = DocConfig.load(p)
    assert loaded.to_dict() == src.to_dict()
    # 落盘的是合法 JSON 且中文未转义
    raw = json.loads(p.read_text(encoding="utf-8"))
    assert raw["title"] == "标题"


def test_save_is_atomic_and_creates_parents(tmp_path):
    cfg = DocConfig(pdf="a.pdf")
    p = tmp_path / "deep" / "nested" / "cfg.json"
    cfg.save(p)
    cfg.save(p)  # 覆盖写
    assert p.is_file()
    assert not list(p.parent.glob("*.tmp*"))  # 不留临时文件


# ---------------------------------------------------------------------------
# env overrides（优先级高于 JSON 配置文件）
# ---------------------------------------------------------------------------


def test_apply_env_overrides_everything(tmp_path, monkeypatch):
    monkeypatch.setenv("MOL_DOC_DIR", str(tmp_path / "envroot"))
    monkeypatch.setenv("MOL_TESSERACT_CMD", "tesseract-custom")
    monkeypatch.setenv("MOL_EBOOK_CONVERT", "ebook-convert-custom")
    monkeypatch.setenv("MOL_OCR_LANG", "chinese")
    monkeypatch.setenv("MOL_OCR_DPI", "300")
    cfg = DocConfig(doc_root=str(tmp_path / "jsonroot"), ocr_lang="chinese+english",
                    ocr_dpi=200).apply_env()
    assert cfg.doc_root == str(tmp_path / "envroot")
    assert cfg.tesseract_cmd == "tesseract-custom"
    assert cfg.ebook_convert_cmd == "ebook-convert-custom"
    assert cfg.ocr_lang == "chinese"
    assert cfg.ocr_dpi == 300
    assert cfg.resolved_doc_root() == tmp_path / "envroot"


def test_apply_env_ignores_invalid_dpi_and_missing_vars(monkeypatch):
    monkeypatch.setenv("MOL_OCR_DPI", "not-a-number")
    cfg = DocConfig(ocr_dpi=150).apply_env()
    assert cfg.ocr_dpi == 150  # 非法值被忽略，交给 validate()
    cfg2 = DocConfig(ocr_dpi=150)  # 无 env（autouse fixture 已清空）
    cfg2.apply_env()
    assert cfg2.ocr_dpi == 150 and cfg2.doc_root == ""


def test_resolved_doc_root_priority(tmp_path, monkeypatch):
    # 1) 显式 doc_root 字段最高
    monkeypatch.setenv("MOL_DOC_DIR", str(tmp_path / "env"))
    cfg = DocConfig(doc_root=str(tmp_path / "field"))
    assert cfg.resolved_doc_root() == tmp_path / "field"
    # 2) 其次 env
    cfg2 = DocConfig()
    assert cfg2.resolved_doc_root() == tmp_path / "env"
    # 3) 最后 <repo_root>/doc_library（由文件位置推导，不依赖调用方 cwd）
    monkeypatch.delenv("MOL_DOC_DIR")
    cfg3 = DocConfig()
    expected = Path(dp_config.__file__).resolve().parent.parent / "doc_library"
    assert cfg3.resolved_doc_root() == expected
    assert cfg3.resolved_doc_root().name == "doc_library"


# ---------------------------------------------------------------------------
# validate()
# ---------------------------------------------------------------------------


def test_validate_ok(tmp_path):
    cfg = DocConfig(pdf=_touch_pdf(tmp_path), doc_root=str(tmp_path / "root"),
                    formats=["epub", "azw3"])
    assert cfg.validate() == []


def test_validate_missing_pdf():
    assert any("pdf" in e.lower() for e in DocConfig().validate())


def test_validate_pdf_not_exist(tmp_path):
    cfg = DocConfig(pdf=str(tmp_path / "ghost.pdf"))
    assert any("不存在" in e for e in cfg.validate())


def test_validate_wrong_extension(tmp_path):
    p = tmp_path / "book.txt"
    p.write_text("x", encoding="utf-8")
    cfg = DocConfig(pdf=str(p))
    assert any("必须是 .pdf" in e for e in cfg.validate())


def test_validate_empty_formats():
    cfg = DocConfig(pdf="", formats=[])
    errs = cfg.validate()
    assert any("formats" in e for e in errs)


def test_validate_bad_format(tmp_path):
    cfg = DocConfig(pdf=_touch_pdf(tmp_path), formats=["epub", "pdf", "exe"])
    errs = cfg.validate()
    assert any("未知输出格式" in e for e in errs)
    assert len(errs) == 1  # 除格式外其余均合法


@pytest.mark.parametrize("bad", ["megatron", "", "auto-ocr"])
def test_validate_bad_ocr_engine(bad):
    cfg = DocConfig(pdf="", ocr=bad)
    assert any("ocr" in e for e in cfg.validate())


def test_validate_bad_chapters():
    cfg = DocConfig(pdf="", chapters="magic")
    assert any("chapters" in e for e in cfg.validate())


def test_validate_bad_mode():
    cfg = DocConfig(pdf="", mode="semi-auto")
    assert any("mode" in e for e in cfg.validate())


@pytest.mark.parametrize("dpi", [71, 601, 0, -5])
def test_validate_dpi_out_of_range(dpi):
    cfg = DocConfig(pdf="", ocr_dpi=dpi)
    assert any("ocr_dpi" in e for e in cfg.validate())


def test_validate_stage_unknown():
    cfg = DocConfig(pdf="", stage="nope")
    assert any("stage" in e for e in cfg.validate())


def test_validate_proofread_backend_only_when_enabled():
    cfg = DocConfig(pdf="", proofread=ProofreadConfig(enabled=True, backend="magic"))
    assert any("proofread.backend" in e for e in cfg.validate())
    cfg2 = DocConfig(pdf="", proofread=ProofreadConfig(enabled=False, backend="magic"))
    assert not any("proofread" in e for e in cfg2.validate())


def test_validate_from_review_requires_doc_id():
    cfg = DocConfig(from_review=True, doc_id="")
    errs = cfg.validate()
    assert any("doc_id" in e for e in errs)
    # from_review=True 且有 doc_id：不要求 pdf 存在（只从 DB 建书）
    cfg2 = DocConfig(from_review=True, doc_id="abc123")
    assert cfg2.validate() == []


def test_validate_all_values_from_constants(tmp_path):
    """枚举合法性以 models 常量为唯一口径 —— 每个合法值都过。"""
    for fmt in models.OUTPUT_FORMATS:
        assert DocConfig(pdf=_touch_pdf(tmp_path), formats=[fmt]).validate() == []
    for eng in models.OCR_ENGINES:
        assert not any("ocr" in e for e in DocConfig(pdf="", ocr=eng).validate())
    for mode in models.CHAPTER_MODES:
        assert not any("chapters" in e for e in DocConfig(pdf="", chapters=mode).validate())


# ---------------------------------------------------------------------------
# path layout（DESIGN §3.2；全部基于 tmp_path，不依赖真实 repo 布局）
# ---------------------------------------------------------------------------


def test_path_layout(tmp_path):
    root = tmp_path / "doc_library"
    cfg = DocConfig(pdf=_touch_pdf(tmp_path), doc_root=str(root), doc_id="doc42")
    assert cfg.db_path() == root / "documents.db"
    assert cfg.job_dir() == root / "jobs" / "doc42"
    assert cfg.resolved_workdir() == root / "jobs" / "doc42" / "work"
    assert cfg.resolved_output_dir() == root / "jobs" / "doc42" / "out"
    assert cfg.ocr_cache_dir() == root / "jobs" / "doc42" / "work" / "ocr_cache"
    assert cfg.checkpoint_dir() == root / "jobs" / "doc42" / "work" / "checkpoints"
    assert cfg.render_dir() == root / "jobs" / "doc42" / "work" / "render"
    assert cfg.run_log_path() == root / "jobs" / "doc42" / "run.jsonl"
    assert cfg.source_dir() == root / "sources" / "doc42"
    assert cfg.source_pdf_path() == Path(_touch_pdf(tmp_path))  # 已存在 → 绝对路径原样


def test_path_layout_job_id_falls_back_to_pdf_stem(tmp_path):
    pdf = _touch_pdf(tmp_path, name="my book 第三卷.pdf")
    cfg = DocConfig(pdf=pdf, doc_root=str(tmp_path / "r"))
    job = cfg.job_dir()
    assert job.parent == tmp_path / "r" / "jobs"
    assert "my" in job.name and "第三卷" in job.name and "/" not in job.name.replace(str(tmp_path), "")


def test_custom_workdir_and_output_override(tmp_path):
    cfg = DocConfig(doc_root=str(tmp_path / "r"), doc_id="d",
                    workdir=str(tmp_path / "w"), output_dir=str(tmp_path / "o"))
    assert cfg.resolved_workdir() == tmp_path / "w"
    assert cfg.resolved_output_dir() == tmp_path / "o"
    assert cfg.ocr_cache_dir() == tmp_path / "w" / "ocr_cache"


def test_ensure_dirs_idempotent(tmp_path):
    cfg = DocConfig(pdf=_touch_pdf(tmp_path), doc_root=str(tmp_path / "r"), doc_id="d7")
    cfg.ensure_dirs()
    cfg.ensure_dirs()
    for d in (cfg.resolved_doc_root(), cfg.job_dir(), cfg.resolved_workdir(),
              cfg.resolved_output_dir(), cfg.ocr_cache_dir(), cfg.checkpoint_dir(),
              cfg.render_dir()):
        assert d.is_dir(), d


def test_no_hardcoded_absolute_paths_in_source():
    """红线：三个 F0 模块不得出现写死的绝对路径默认值。"""
    for mod in (dp_config, models):
        src = Path(mod.__file__).read_text(encoding="utf-8")
        assert "/home/lain" not in src
        assert "/usr/bin" not in src
        assert "C:\\" not in src
