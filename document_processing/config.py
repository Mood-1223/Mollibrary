"""Configuration for the document_processing pipeline (DocConfig/ProofreadConfig).

**Pure stdlib.**  No absolute path is ever hardcoded — the default doc root is
derived from this file's own location (``<repo_root>/doc_library``), see hard
requirement #12.

★ 优先级（R18，全局唯一口径）：**命令行 > ``--config`` JSON > 环境变量 > 默认值**。

实现上分两个方法，别用错：

* :meth:`DocConfig.apply_env` —— **无条件**用环境变量覆盖当前值（env 赢）。
  只适合「配置全部来自默认值/代码」的场景。
* :func:`document_processing.pipeline.fill_env_defaults` —— 只补**仍等于 dataclass
  默认值**的字段（调用方显式给过的不动）。CLI 走这条，于是上面那个四级优先级成立。

若在 cli 已经合并完命令行/JSON 之后再调 ``apply_env()``，``MOL_DOC_DIR`` 会反过来
压过 ``--doc-root``（优先级倒置，实测踩过），所以 ``pipeline.run()`` 只调
``fill_env_defaults``。

Layout of the runtime data dir follows DESIGN.md section 3.2:

    <doc_root>/documents.db
    <doc_root>/sources/<doc_id>/<original>.pdf
    <doc_root>/jobs/<doc_id>/work/{ocr_cache,render,checkpoints}/
    <doc_root>/jobs/<doc_id>/out/
    <doc_root>/jobs/<doc_id>/run.jsonl
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

try:
    from . import models
except ImportError:  # 直接以脚本方式运行（python document_processing/config.py）
    import models  # type: ignore[no-redef]

# 仓库根目录由本文件位置推导，禁止写死绝对路径
REPO_ROOT = Path(__file__).resolve().parent.parent

_MODES = ("auto", "review")
_PROOFREAD_BACKENDS = ("ollama", "api")
_OCR_DPI_MIN, _OCR_DPI_MAX = 72, 600


def _docling_installed() -> bool:
    """docling 是否已安装 —— 只用 ``find_spec``（不 import，stdlib 且零开销）。"""
    try:
        import importlib.util
        return importlib.util.find_spec("docling") is not None
    except (ImportError, ValueError):  # pragma: no cover - 极端的 sys.meta_path 环境
        return False


@dataclass
class ProofreadConfig:
    """Optional LLM proofreading of OCR output.  **Disabled by default** —
    hard requirement #7: nothing may rewrite the recognized text unless the
    user explicitly turns it on."""

    enabled: bool = False
    backend: str = "ollama"             # ollama | api
    api_base: Optional[str] = None      # ollama 默认 http://127.0.0.1:11434/v1（由使用方解析）
    api_key: Optional[str] = None       # ollama 允许 "ollama" 哨兵
    model_name: Optional[str] = None
    batch_paragraphs: int = 15
    batch_chars: int = 4000
    temperature: float = 0.1
    prompt_ver: str = "v1"

    @classmethod
    def from_dict(cls, d: Optional[dict]) -> "ProofreadConfig":
        d = dict(d or {})
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in d.items() if k in known})  # 未知键忽略、缺失键取默认


def _sanitize_job_id(name: str) -> str:
    """Make a filesystem-friendly identifier out of an arbitrary pdf stem."""
    name = re.sub(r"[^\w一-鿿.\-]+", "_", name, flags=re.UNICODE).strip("._")
    return name or "untitled"


@dataclass
class DocConfig:
    """Everything make_ebook.py / the pipeline needs, JSON-serializable."""

    pdf: str = ""                              # 输入 PDF（from_review 模式可为空）
    doc_id: str = ""                           # 空则由调用方生成后回填
    doc_root: str = ""                         # env MOL_DOC_DIR > 默认 <repo>/doc_library
    workdir: str = ""                          # 空 => <doc_root>/jobs/<doc_id>/work
    output_dir: str = ""                       # 空 => <doc_root>/jobs/<doc_id>/out
    formats: list[str] = field(default_factory=lambda: ["epub"])
    title: Optional[str] = None
    author: Optional[str] = None
    language: Optional[str] = None
    ocr: str = "auto"                          # models.OCR_ENGINES
    ocr_lang: str = "chinese+english"          # rapidocr 语言名
    tesseract_lang: str = "chi_sim+eng"        # tesseract -l 参数
    ocr_dpi: int = 200
    tesseract_cmd: Optional[str] = None        # env MOL_TESSERACT_CMD 优先
    sample_chars: int = 60                     # 文字页判定阈值
    min_header_footer_ratio: float = 0.6
    remove_headers: bool = True                # 实为「打标并从正文排除」，不删数据（要求 #7）
    join_lines: bool = True
    stitch_paragraphs: bool = True            # 跨块缝合被排版折断的段落（见 reading_order）
    chapters: str = "auto"                     # models.CHAPTER_MODES
    chapter_split_chars: int = 0               # 0 = 不切分
    # ★ 解析器路由（缺省 = 旧版行为：auto 档在 pymupdf4llm 已安装时把它作为可靠
    #   文字页的首选解析器，映射不干净/依赖缺失一律退回原生文字层块）：
    processing_profile: str = "auto"           # models.PROCESSING_PROFILES
    parser_backend: str = "auto"               # models.PARSER_BACKENDS
    visual_mode: str = "ignore"                # models.VISUAL_MODES
    proofread: ProofreadConfig = field(default_factory=ProofreadConfig)
    mode: str = "auto"                         # auto | review
    resume: bool = True
    from_review: bool = False                  # 只跑 epub/convert，从 DB 读有效文本
    stage: Optional[str] = None                # 从指定阶段起跑（STAGES 之一）
    proxy: Optional[str] = None
    ebook_convert_cmd: Optional[str] = None    # env MOL_EBOOK_CONVERT 优先
    max_upload_mb: int = 500

    vlm_enabled: bool = False
    vlm_target: str = "zh-hans"
    vlm_output: str = "translated"
    vlm_pages: str = ""
    vlm_split: bool = True
    vlm_mixed: bool = True
    vlm_style: str = ""
    vlm_glossary: str = ""
    vlm_embed_figures: bool = False
    vlm_model_key: str = ""  # resolved by the worker and persisted with the job
    vlm_scope: str = ""      # resolved from PDF content and the translation settings
    vlm_retry_page: Optional[int] = None

    # -- construction -------------------------------------------------------

    @classmethod
    def from_dict(cls, d: dict) -> "DocConfig":
        """Tolerates unknown keys (ignored) and missing keys (defaults)."""
        d = dict(d or {})
        proofread = ProofreadConfig.from_dict(d.pop("proofread", None))
        known = set(cls.__dataclass_fields__)
        cfg = cls(**{k: v for k, v in d.items() if k in known})
        cfg.proofread = proofread
        return cfg

    @classmethod
    def load(cls, path: "str | os.PathLike") -> "DocConfig":
        raw = Path(path).read_text(encoding="utf-8")
        return cls.from_dict(json.loads(raw))

    def apply_env(self) -> "DocConfig":
        """用环境变量**无条件覆盖**当前值（env 赢）。见模块 docstring 的 R18 口径。

        读取：MOL_DOC_DIR / MOL_TESSERACT_CMD / MOL_EBOOK_CONVERT /
        MOL_OCR_LANG / MOL_OCR_DPI。未设置的变量保持原值。

        ⚠ 已经合并过命令行/JSON 的配置**不要**再调它（会把 ``--doc-root`` 之类
        的显式值顶掉）；那种场景用 ``pipeline.fill_env_defaults(cfg)``。
        """
        v = os.environ.get("MOL_DOC_DIR")
        if v:
            self.doc_root = v
        v = os.environ.get("MOL_TESSERACT_CMD")
        if v:
            self.tesseract_cmd = v
        v = os.environ.get("MOL_EBOOK_CONVERT")
        if v:
            self.ebook_convert_cmd = v
        v = os.environ.get("MOL_OCR_LANG")
        if v:
            self.ocr_lang = v
        v = os.environ.get("MOL_OCR_DPI")
        if v:
            try:
                self.ocr_dpi = int(v)
            except ValueError:
                pass  # 非法值忽略，交给 validate() 报错（不在配置层崩溃）
        return self

    # -- validation ---------------------------------------------------------

    def validate(self) -> list[str]:
        """Return Chinese error messages; empty list == valid config."""
        errors: list[str] = []
        if self.from_review:
            if not self.doc_id:
                errors.append("from_review 模式必须提供非空 doc_id（产物直接从数据库重建）")
        else:
            if not self.pdf:
                errors.append("未指定输入 PDF 文件（pdf）")
            else:
                p = Path(self.pdf)
                if p.suffix.lower() != ".pdf":
                    errors.append(f"输入文件必须是 .pdf：{self.pdf}")
                if not p.is_file():
                    errors.append(f"PDF 文件不存在：{self.pdf}")
        if self.vlm_enabled:
            if str(self.vlm_output) not in ("translated", "bilingual"):
                errors.append("视觉直译输出须为 translated 或 bilingual")
            if not re.fullmatch(r"[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8}){0,4}", str(self.vlm_target)):
                errors.append("视觉直译目标语言应为语言标签，例如 zh-hans")
            if any(len(value) > 4000 for value in (self.vlm_style, self.vlm_glossary, self.vlm_pages)):
                errors.append("视觉直译的文风、术语或页码设置过长")
            if set(self.formats) - {"epub", "azw3", "mobi"}:
                errors.append("视觉直译支持 EPUB、AZW3 和 MOBI")
            if self.stage:
                errors.append("视觉直译不接受传统流水线的 --stage")
        if not self.formats:
            errors.append("formats 不能为空（至少 epub 或 azw3 之一）")
        bad = [f for f in self.formats if f not in models.OUTPUT_FORMATS]
        if bad:
            errors.append(f"未知输出格式：{bad}（可选：{list(models.OUTPUT_FORMATS)}）")
        if self.ocr not in models.OCR_ENGINES:
            errors.append(f"未知 ocr 引擎：{self.ocr}（可选：{list(models.OCR_ENGINES)}）")
        if self.chapters not in models.CHAPTER_MODES:
            errors.append(f"未知 chapters 模式：{self.chapters}（可选：{list(models.CHAPTER_MODES)}）")
        if self.processing_profile not in models.PROCESSING_PROFILES:
            errors.append(f"未知 processing_profile：{self.processing_profile}"
                          f"（可选：{list(models.PROCESSING_PROFILES)}）")
        if self.parser_backend not in models.PARSER_BACKENDS:
            errors.append(f"未知 parser_backend：{self.parser_backend}"
                          f"（可选：{list(models.PARSER_BACKENDS)}）")
        if self.visual_mode not in models.VISUAL_MODES:
            errors.append(f"未知 visual_mode：{self.visual_mode}"
                          f"（可选：{list(models.VISUAL_MODES)}）")
        # 显式点名 docling 但包不在：现在就给出可操作的失败（而不是跑到一半降级）
        if self.parser_backend == "docling" and not _docling_installed():
            errors.append(
                "parser_backend=docling 需要 docling（本地复杂版面解析的可选回退），"
                "当前未安装。请先安装：pip install docling；或改用 parser_backend=auto/legacy"
                "（auto/layout 档在 docling 缺席时会自动降级并给出警告，不会失败）")
        if self.mode not in _MODES:
            errors.append(f"未知 mode：{self.mode}（可选：{list(_MODES)}）")
        if not (_OCR_DPI_MIN <= int(self.ocr_dpi) <= _OCR_DPI_MAX):
            errors.append(f"ocr_dpi 需在 {_OCR_DPI_MIN}..{_OCR_DPI_MAX} 之间，当前 {self.ocr_dpi}")
        if self.stage is not None and self.stage not in models.STAGES:
            errors.append(f"未知起始阶段 stage：{self.stage}（可选：{list(models.STAGES)}）")
        if self.proofread.enabled and self.proofread.backend not in _PROOFREAD_BACKENDS:
            errors.append(f"未知 proofread.backend：{self.proofread.backend}（可选：{list(_PROOFREAD_BACKENDS)}）")
        if self.sample_chars < 0:
            errors.append(f"sample_chars 不能为负，当前 {self.sample_chars}")
        if not (0.0 <= float(self.min_header_footer_ratio) <= 1.0):
            errors.append(f"min_header_footer_ratio 需在 0..1 之间，当前 {self.min_header_footer_ratio}")
        return errors

    # -- path resolution（DESIGN §3.2 布局） ----------------------------------

    def resolved_doc_root(self) -> Path:
        """优先级：self.doc_root > env MOL_DOC_DIR > <repo_root>/doc_library。"""
        if self.doc_root:
            return Path(str(self.doc_root)).expanduser()
        env = os.environ.get("MOL_DOC_DIR")
        if env:
            return Path(env).expanduser()
        return REPO_ROOT / "doc_library"

    def _job_ident(self) -> str:
        """目录名：doc_id 优先；未分配时退化为 pdf 文件名（安全化后）。"""
        if self.doc_id:
            return self.doc_id
        if self.pdf:
            return _sanitize_job_id(Path(self.pdf).stem)
        return "unassigned"

    def job_dir(self) -> Path:
        return self.resolved_doc_root() / "jobs" / self._job_ident()

    def source_dir(self) -> Path:
        """sources/<doc_id>/ —— 原始 PDF 永久保留目录（要求 #4）。"""
        return self.resolved_doc_root() / "sources" / self._job_ident()

    def db_path(self) -> Path:
        return self.resolved_doc_root() / "documents.db"

    def resolved_workdir(self) -> Path:
        return Path(str(self.workdir)).expanduser() if self.workdir else self.job_dir() / "work"

    def resolved_output_dir(self) -> Path:
        return Path(str(self.output_dir)).expanduser() if self.output_dir else self.job_dir() / "out"

    def source_pdf_path(self) -> Path:
        p = Path(str(self.pdf)).expanduser()
        return p if p.is_absolute() else Path.cwd() / p

    def ocr_cache_dir(self) -> Path:
        return self.resolved_workdir() / "ocr_cache"

    def checkpoint_dir(self) -> Path:
        return self.resolved_workdir() / "checkpoints"

    def render_dir(self) -> Path:
        return self.resolved_workdir() / "render"

    def run_log_path(self) -> Path:
        return self.job_dir() / "run.jsonl"

    def ensure_dirs(self) -> None:
        """Create every runtime directory (idempotent)."""
        for d in (
            self.resolved_doc_root(),
            self.job_dir(),
            self.resolved_workdir(),
            self.resolved_output_dir(),
            self.ocr_cache_dir(),
            self.checkpoint_dir(),
            self.render_dir(),
        ):
            d.mkdir(parents=True, exist_ok=True)

    # -- serialization -------------------------------------------------------

    def to_dict(self) -> dict:
        return asdict(self)

    def save(self, path: "str | os.PathLike") -> None:
        """Atomic JSON write; chmod 0600（临时配置文件可能含密钥，DESIGN §5.2）。"""
        p = Path(path).expanduser()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + f".tmp{os.getpid()}")
        tmp.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:  # Windows/非常规文件系统可能不支持 chmod
            pass
        os.replace(tmp, p)


# ---------------------------------------------------------------------------
# Self-test entry (run: python document_processing/config.py)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    print("# config.py self-test", file=sys.stderr)
    with tempfile.TemporaryDirectory() as td:
        cfg = DocConfig(pdf="does-not-exist.pdf", doc_root=td, doc_id="demo", formats=["epub", "azw3"])
        cfg.ensure_dirs()
        cfg.ensure_dirs()  # 幂等
        print(f"# doc_root          = {cfg.resolved_doc_root()}", file=sys.stderr)
        print(f"# db_path           = {cfg.db_path()}", file=sys.stderr)
        print(f"# workdir           = {cfg.resolved_workdir()}", file=sys.stderr)
        print(f"# output_dir        = {cfg.resolved_output_dir()}", file=sys.stderr)
        print(f"# ocr_cache_dir     = {cfg.ocr_cache_dir()}", file=sys.stderr)
        print(f"# checkpoint_dir    = {cfg.checkpoint_dir()}", file=sys.stderr)
        print(f"# render_dir        = {cfg.render_dir()}", file=sys.stderr)
        print(f"# run_log_path      = {cfg.run_log_path()}", file=sys.stderr)
        print(f"# validate()        = {cfg.validate()}", file=sys.stderr)
        snap = Path(td) / "cfg.snapshot.json"
        cfg.save(snap)
        loaded = DocConfig.load(snap)
        assert loaded.to_dict() == cfg.to_dict(), "JSON 往返不一致"
        print("# JSON 往返一致 ✓", file=sys.stderr)
