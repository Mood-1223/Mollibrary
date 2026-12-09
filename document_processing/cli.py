"""``make_ebook.py`` / ``python -m document_processing`` argument handling.

Everything this program writes to **stdout is one JSON event per line**
(DESIGN §5.3) — including ``--info`` and ``--list-stages`` — because the
``webui`` subprocess reader parses those lines.  Human diagnostics go to
stderr via ``logging``.

Priority: command line > ``--config`` JSON > environment > defaults, which is
the same order ``config.DocConfig`` documents (and the inverse of what
``make_book.py`` does for its own config file — here the JSON file never
overrides an explicit flag).
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import logging
import os
import platform
import shutil
import sys
from pathlib import Path
from typing import Any, Optional

try:
    from . import analyzer, models, pipeline, storage
    from .config import DocConfig
except ImportError:  # 直接以脚本方式运行（python document_processing/cli.py）
    import analyzer  # type: ignore[no-redef]
    import models  # type: ignore[no-redef]
    import pipeline  # type: ignore[no-redef]
    import storage  # type: ignore[no-redef]
    from config import DocConfig  # type: ignore[no-redef]

logger = logging.getLogger("document_processing.cli")

#: JSON 配置里的别名 → DocConfig 字段名（DocConfig.from_dict 会忽略未知键）
_CONFIG_ALIASES = {
    "stitch": "stitch_paragraphs",
    "no_stitch": "stitch_paragraphs",
    "split_chars": "chapter_split_chars",
    "hf_min_ratio": "min_header_footer_ratio",
    "proofread": "proofread",
}


def _package_version() -> str:
    try:
        from . import __version__ as version
        return str(version)
    except Exception:  # pragma: no cover - 脚本直跑时没有包上下文
        return "0+unknown"


def build_parser() -> argparse.ArgumentParser:
    """Chinese help text; unknown/invalid values are reported as fatal events."""
    parser = argparse.ArgumentParser(
        prog="make_ebook.py",
        add_help=False,  # --help 自己处理：帮助文本走 **stderr**，stdout 只留协议 JSON
        description="PDF → 文字层/OCR → 人工校正 → EPUB/AZW3/TXT 转换（与翻译系统完全独立）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  python make_ebook.py --pdf book.pdf --formats epub --ocr off\n"
            "  python make_ebook.py --pdf book.pdf --ocr auto --mode review\n"
            "  python make_ebook.py --doc-id <ID> --from-review --formats epub,azw3\n"
        ),
    )
    parser.add_argument("--vlm", action="store_true", default=None, help="本地视觉 PDF 直译")
    parser.add_argument("--vlm-pages", default=None, help="一基页码范围，如 1-5")
    parser.add_argument("--vlm-target", default=None, help="目标语言，如 zh-hans")
    parser.add_argument("--vlm-output", choices=("translated", "bilingual"), default=None)
    parser.add_argument("--pdf", dest="pdf", default=None,
                        help="输入 PDF 路径（--from-review 时可省略，用 --doc-id 定位）")
    parser.add_argument("--doc-id", dest="doc_id", default=None,
                        help="文档 ID（同一 PDF 续跑/校正后重建时必填，默认自动生成）")
    parser.add_argument("--config", dest="config", default=None,
                        help="JSON 配置文件，读成 DocConfig（优先级低于命令行、高于环境变量）")
    parser.add_argument("--output-dir", dest="output_dir", default=None,
                        help="产物目录，默认 <doc-root>/jobs/<doc-id>/out")
    parser.add_argument("--workdir", dest="workdir", default=None,
                        help="工作目录（OCR 缓存/渲染图/checkpoint/封面），默认 <doc-root>/jobs/<doc-id>/work")
    parser.add_argument("--doc-root", dest="doc_root", default=None,
                        help="数据根目录（SQLite/源 PDF/任务目录），默认仓库内 doc_library/，可用 MOL_DOC_DIR 覆盖")
    parser.add_argument("--formats", dest="formats", default=None,
                        help="输出格式，逗号分隔：epub,azw3,mobi,txt（默认 epub）")
    parser.add_argument("--title", dest="title", default=None, help="书名（默认取 PDF 元数据）")
    parser.add_argument("--author", dest="author", default=None, help="作者（默认取 PDF 元数据）")
    parser.add_argument("--language", dest="language", default=None,
                        help="语言标记，如 zh / zh-tw / en（影响 EPUB dc:language）")
    parser.add_argument("--ocr", dest="ocr", default=None, metavar="MODE",
                        help="OCR 策略，可选 " + "/".join(models.OCR_ENGINES) +
                             "（默认 auto；off 完全关闭；force 全页强制）")
    parser.add_argument("--ocr-lang", dest="ocr_lang", default=None,
                        help="RapidOCR 语言名，如 chinese+english（可用 MOL_OCR_LANG）")
    parser.add_argument("--tesseract-lang", dest="tesseract_lang", default=None,
                        help="tesseract -l 参数，如 chi_sim+eng")
    parser.add_argument("--ocr-dpi", dest="ocr_dpi", default=None,
                        help="OCR 渲染分辨率（72-600，默认 200）")
    parser.add_argument("--tesseract-cmd", dest="tesseract_cmd", default=None,
                        help="tesseract 可执行文件（默认按 PATH 查找，可用 MOL_TESSERACT_CMD）")
    parser.add_argument("--chapters", dest="chapters", default=None, metavar="MODE",
                        help="分章方式，可选 " + "/".join(models.CHAPTER_MODES) +
                             "（默认 auto：书签够用就用书签，否则正则）")
    parser.add_argument("--chapter-split-chars", dest="chapter_split_chars", default=None,
                        help="单章超过 N 字时在段落边界拆分（0=不拆，默认 0）")
    parser.add_argument("--stitch", dest="stitch", action="store_true", default=None,
                        help="开启跨块段落缝合（默认开启）")
    parser.add_argument("--no-stitch", dest="stitch", action="store_false",
                        help="关闭跨块段落缝合：每块一段，用于对照排查碎段/误缝（R5）")
    parser.add_argument("--mode", dest="mode", default=None, metavar="MODE",
                        help="运行模式：auto 一路建书 / review 章节就绪后停下等人工校正（默认 auto）")
    parser.add_argument("--proofread", dest="proofread", action="store_true", default=None,
                        help="开启 LLM 校对（默认关闭，硬性要求 #7）")
    parser.add_argument("--no-proofread", dest="proofread", action="store_false",
                        help="关闭 LLM 校对（默认）")
    parser.add_argument("--proofread-backend", dest="proofread_backend", default=None,
                        metavar="BACKEND", help="LLM 校对后端：ollama / api（默认 ollama）")
    parser.add_argument("--proofread-model", dest="proofread_model", default=None,
                        help="LLM 校对模型名，如 qwen3:4b")
    parser.add_argument("--proofread-api-base", dest="proofread_api_base", default=None,
                        help="OpenAI 兼容接口地址（ollama 默认 http://127.0.0.1:11434/v1）")
    parser.add_argument("--proofread-api-key", dest="proofread_api_key", default=None,
                        help="LLM 校对 API Key（建议放 --config JSON，避免出现在进程参数里）")
    parser.add_argument("--resume", dest="resume", action="store_true", default=None,
                        help="从 checkpoint 续跑（默认开启）")
    parser.add_argument("--no-resume", dest="resume", action="store_false",
                        help="忽略 checkpoint，全部重跑")
    parser.add_argument("--from-review", dest="from_review", action="store_true",
                        default=False, help="校正完成后只跑建书阶段（epub/convert/qc），读库中有效文本")
    parser.add_argument("--stage", dest="stage", default=None, metavar="NAME",
                        help="从指定阶段起跑，可选 " + "/".join(models.STAGES) +
                             "（之前的阶段跳过，需库中已有对应数据）")
    parser.add_argument("--ebook-convert-cmd", dest="ebook_convert_cmd", default=None,
                        help="ebook-convert 可执行文件（默认按 PATH 查找，可用 MOL_EBOOK_CONVERT）")
    parser.add_argument("--proxy", dest="proxy", default=None, help="代理地址（仅 LLM 校对用）")
    parser.add_argument("--list-stages", dest="list_stages", action="store_true",
                        help="打印流水线阶段名后退出")
    parser.add_argument("--info", dest="info", action="store_true",
                        help="打印能力探测（依赖/引擎/Calibre 是否可用）后退出")
    parser.add_argument("--version", dest="version", action="store_true",
                        help="打印版本信息后退出")
    parser.add_argument("-v", "--verbose", dest="verbose", action="store_true",
                        help="把诊断日志打到 stderr（默认只 warning）")
    parser.add_argument("-h", "--help", dest="help", action="store_true",
                        help="显示本帮助（输出到 stderr，不污染事件流）后退出")
    return parser


# ---------------------------------------------------------------------------
# config assembly
# ---------------------------------------------------------------------------


def _load_json_config(cfg: DocConfig, path: str) -> DocConfig:
    """Merge a JSON file into *cfg* (file > defaults; flags still win later)."""
    try:
        data = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"配置文件无法读取：{path}（{exc}）") from exc
    if not isinstance(data, dict):
        raise RuntimeError(f"配置文件必须是一个 JSON 对象：{path}")
    mapped: dict[str, Any] = {}
    known = set(DocConfig.__dataclass_fields__)
    ignored: list[str] = []
    for key, value in data.items():
        target = _CONFIG_ALIASES.get(key, key)
        if target in known:
            if key == "no_stitch":
                value = not bool(value)
            mapped[target] = value
        else:
            ignored.append(str(key))
    merged = DocConfig.from_dict({**cfg.to_dict(), **mapped})
    if ignored:
        models.emit_log(f"配置文件中的未知键已忽略：{ignored}", "warn")
    return merged


def _positive_int(value: str, name: str) -> int:
    try:
        number = int(str(value).strip())
    except ValueError as exc:
        raise RuntimeError(f"{name} 需要是整数，收到 {value!r}") from exc
    return number


def config_from_args(args: argparse.Namespace) -> DocConfig:
    """命令行 > JSON > 环境变量 > 默认值（DESIGN §5.2 的传参约定）.

    顺序即优先级：先 env 打底（``MOL_DOC_DIR`` 等），再用 JSON 覆盖，最后用
    命令行覆盖 JSON。``DocConfig`` 两处 docstring 对「env vs JSON」的写法互相
    矛盾，这里以本阶段的权威指令（JSON > env）为准，见交付说明。
    """
    cfg = DocConfig().apply_env()
    if args.config:
        cfg = _load_json_config(cfg, args.config)

    simple = ("pdf", "doc_id", "output_dir", "workdir", "doc_root", "title",
              "author", "language", "ocr", "ocr_lang", "tesseract_lang",
              "tesseract_cmd", "chapters", "mode", "stage", "ebook_convert_cmd", "proxy",
              "vlm_pages", "vlm_target", "vlm_output")
    for name in simple:
        value = getattr(args, name, None)
        if value is not None and value != "":
            setattr(cfg, name, str(value))
    if getattr(args, "vlm", None):
        cfg.vlm_enabled = True
    if args.formats:
        cfg.formats = [f.strip().lower() for f in str(args.formats).split(",") if f.strip()]
    if args.ocr_dpi is not None:
        cfg.ocr_dpi = _positive_int(args.ocr_dpi, "--ocr-dpi")
    if args.chapter_split_chars is not None:
        cfg.chapter_split_chars = _positive_int(args.chapter_split_chars, "--chapter-split-chars")
    if args.stitch is not None:
        cfg.stitch_paragraphs = bool(args.stitch)
    if args.resume is not None:
        cfg.resume = bool(args.resume)
    if args.from_review:
        cfg.from_review = True
    if args.proofread is not None:
        cfg.proofread.enabled = bool(args.proofread)
    if args.proofread_backend:
        cfg.proofread.backend = str(args.proofread_backend)
    if args.proofread_model:
        cfg.proofread.model_name = str(args.proofread_model)
    if args.proofread_api_base:
        cfg.proofread.api_base = str(args.proofread_api_base)
    if args.proofread_api_key:
        cfg.proofread.api_key = str(args.proofread_api_key)
    return cfg


# ---------------------------------------------------------------------------
# capability probe（--info；只探测本地依赖，绝不联网）
# ---------------------------------------------------------------------------


def _module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):  # pragma: no cover - 包结构异常
        return False


def _layer_available(name: str) -> bool:
    """True when a phase-2+ module has shipped (pipeline degrades gracefully either way)."""
    prefix = (__package__ or "document_processing") + "."
    try:
        importlib.import_module(prefix + name)
    except ImportError:
        return False
    except Exception:  # pragma: no cover - 模块能导入但初始化炸了
        return True
    return True


def capabilities(cfg: Optional[DocConfig] = None) -> dict:
    """Local-only capability snapshot for ``--info`` / ``GET /api/doc/info``."""
    cfg = cfg or DocConfig()
    caps: dict[str, Any] = {
        "version": _package_version(),
        "python": platform.python_version(),
        "platform": platform.system().lower(),
        "schema_version": storage.SCHEMA_VERSION,
        "stages": list(models.STAGES),
        "doc_root": str(cfg.resolved_doc_root()),
        "db_path": str(cfg.db_path()),
        "db_exists": cfg.db_path().is_file(),
        "pymupdf": analyzer.pymupdf_available(),
        "pymupdf_version": analyzer.pymupdf_version(),
        "ebooklib": _module_available("ebooklib"),
        "pillow": _module_available("PIL"),
        "rapidocr": _module_available("rapidocr") or _module_available("rapidocr_onnxruntime"),
        "onnxruntime": _module_available("onnxruntime"),
        "ocr_layer": _layer_available("ocr_engine"),
        "quality_layer": _layer_available("quality_checker"),
        "calibre_layer": _layer_available("calibre_adapter"),
        "proofread_layer": _layer_available("proofread_llm"),
        "correction_layer": _layer_available("correction"),
        "openai_sdk": _module_available("openai"),
    }
    # tesseract / calibre：只按 env → config → PATH 三级发现，不写死任何绝对路径
    tesseract = cfg.tesseract_cmd or os.environ.get("MOL_TESSERACT_CMD") or shutil.which("tesseract")
    caps["tesseract"] = bool(tesseract)
    caps["tesseract_discovered"] = tesseract
    calibre_override = cfg.ebook_convert_cmd or os.environ.get("MOL_EBOOK_CONVERT")
    exe = calibre_override or shutil.which("ebook-convert") or shutil.which("ebook-convert.exe")
    caps["calibre"] = bool(exe)
    caps["calibre_discovered"] = exe
    if exe:
        # ★ 复用 calibre_adapter.calibre_version 的解析（首行 + 正则抽版本号 → "7.6.0"）。
        #   直接塞 proc.stdout 会把整段 banner（含 "Created by: Kovid Goyal…"）带进
        #   --info / GET /api/doc/info 的版本显示，污染前端。该函数永不抛、失败返回 None。
        ca = pipeline.lazy_layer("calibre_adapter")
        if ca is not None and hasattr(ca, "calibre_version"):
            caps["calibre_version"] = ca.calibre_version(exe)
        else:
            # 层未交付（阶段 4 之前）时的降级：只取 stdout 首行，绝不整段塞进 UI。
            try:
                import subprocess

                proc = subprocess.run([exe, "--version"], capture_output=True,
                                      text=True, timeout=20)
                first = next((ln.strip() for ln in (proc.stdout or "").splitlines()
                              if ln.strip()), "")
                caps["calibre_version"] = first or None
            except Exception as exc:  # noqa: BLE001 - 探测失败不影响退出码
                logger.debug("calibre 版本探测失败：%s", exc)
    # Ollama 一类的本地服务只报告配置，不做端口探活（联网检查不属于本阶段）
    caps["proofread_backend"] = cfg.proofread.backend
    caps["proofread_api_base"] = cfg.proofread.api_base or (
        "ollama 默认端点（未探测）" if cfg.proofread.backend == "ollama" else None)
    caps["ollama_reachable"] = None  # 明确「未探测」：禁止在网络受限时假报健康
    return caps


def _print_stages() -> None:
    models.emit_event("stages", stages=list(models.STAGES), count=len(models.STAGES))


# ---------------------------------------------------------------------------
# entry
# ---------------------------------------------------------------------------


def _dispatch(argv: Optional[list[str]]) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if getattr(args, "verbose", False) else logging.WARNING,
        stream=sys.stderr, format="# [pipeline] %(levelname)s %(message)s")

    if args.help:
        # 帮助文本给人看 → stderr；stdout 必须只留协议行（DESIGN §5.3）
        print(parser.format_help(), file=sys.stderr)
        return 0
    if args.list_stages:
        _print_stages()
        return 0
    if args.version:
        models.emit_event("version", version=_package_version(),
                          python=platform.python_version(), stages=list(models.STAGES))
        return 0
    if args.info:
        cfg = config_from_args(args)
        models.emit_event("capabilities", **capabilities(cfg))
        return 0

    cfg = config_from_args(args)
    if cfg.stage and not cfg.doc_id:
        models.emit_log(
            f"--stage {cfg.stage} 未搭配 --doc-id，将新建一个空文档并从该阶段起跑"
            "（库里没有数据时产物会是空的；续跑请带 --doc-id）", "warn")
    return pipeline.run(cfg)


def main(argv: Optional[list[str]] = None) -> int:
    """CLI entry.  Returns the exit code when *argv* is given (tests), and
    ``sys.exit``s only when it is the real process entry point."""
    code = 1
    try:
        code = _dispatch(argv)
    except SystemExit as exc:  # argparse 的用法错误（未知选项、缺值…）
        # argparse 习惯用 2，但 2 在本子系统里表示「部分成功」，会让 job_manager
        # 把「参数写错」当成「书出来了一半」。用法错误一律按致命（1）报，
        # 并把原因转成 fatal 事件，保持 stdout 协议一致。
        if exc.code in (None, 0, ""):
            code = 0
        else:
            if isinstance(exc.code, int):  # argparse 已把原因打到 stderr
                models.emit_fatal("命令行参数无法解析，请检查选项（详见 stderr 的 usage）")
            code = 1
    except KeyboardInterrupt:  # pragma: no cover - 未装 handler 时的兜底
        models.emit_log("收到中断信号，可用 --resume 继续", "warn")
        code = 130
    except Exception as exc:  # 绝不把 traceback 漏到 stdout
        logger.exception("CLI 未预期异常")
        models.emit_fatal(str(exc).strip() or type(exc).__name__)
        code = 1
    if argv is None:
        sys.exit(code)
    return code


if __name__ == "__main__":
    import warnings

    warnings.simplefilter("ignore")
    print("# cli.py self-test（stdout 只应是协议 JSON 行）", file=sys.stderr)
    main(["--list-stages"])
    main(["--info"])
    print("# OK", file=sys.stderr)
