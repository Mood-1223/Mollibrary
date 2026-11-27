"""Calibre ``ebook-convert`` adapter: EPUB → AZW3/MOBI (DESIGN §7.9, 阶段 4).

Three rules shape this module:

* **hard requirement #12 — no absolute paths.**  The executable is discovered
  strictly as ``env MOL_EBOOK_CONVERT`` → ``cfg.ebook_convert_cmd`` →
  ``shutil.which("ebook-convert")`` → ``shutil.which("ebook-convert.exe")`` →
  ``None``.  A literal path anywhere would pin the tool to one machine, so two
  scanners guard this file: ``tests/test_doc_no_network.py`` (AST scan of code,
  comments/docstrings stripped) and ``tests/test_doc_calibre.py`` (raw source
  scan — stricter, it also fails on paths written *in the prose*).  Keep this
  file free of them everywhere.
* **hard requirement #11 — a missing Calibre must never cost the user the
  EPUB.**  :func:`convert_document` therefore *returns* a warning instead of
  raising; ``pipeline._st_convert`` turns it into
  ``state=completed_with_warnings`` (exit code 2 = partial success).
  :class:`CalibreNotFound` exists for direct/standalone callers.
* **the pipeline records outputs, this module does not.**  ``convert_document``
  only produces files and hands back rows
  ``{"format", "path", "size", "sha256"}``; ``pipeline`` calls
  ``storage.record_output`` with them (INSERT OR REPLACE, so a ``None`` sha
  would wipe the column — hence ``sha256`` is always filled here).

``txt`` is deliberately *not* delegated to Calibre: the pipeline writes TXT
itself via ``ebook_builder.build_txt`` (same segmentation as the EPUB), and a
Calibre-produced TXT would disagree with it.  ``convert_from_epub(..., "txt")``
is kept as a stdlib-only fallback for standalone callers (DB-free EPUB → text).

Windows/Linux: the executable always comes from ``which``/env, and arguments go
through as a *list*, so paths with spaces need no quoting; on win32 we add
``CREATE_NO_WINDOW`` so no console window flashes.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from typing import Any, Optional

try:
    from . import models, storage
except ImportError:  # 直接以脚本方式运行（python document_processing/calibre_adapter.py）
    import models  # type: ignore[no-redef]
    import storage  # type: ignore[no-redef]

#: 环境变量名（只有名字，不是路径）——硬性要求 #12 的第一优先级
ENV_EXE = "MOL_EBOOK_CONVERT"
#: 发现顺序里的两个 PATH 候选名（Linux/macOS 与 Windows）
EXE_NAMES = ("ebook-convert", "ebook-convert.exe")

DEFAULT_TIMEOUT = 1800          # 一本全书 AZW3 转换的宽松上限（秒）
VERSION_TIMEOUT = 30            # ``--version`` 只是探测，不必等半分钟
STDERR_TAIL = 2000              # 失败消息保留 stderr 的末尾字符数

#: 找不到 Calibre 时的可操作建议（要求 #11：说清「EPUB 还在，怎么才拿到 AZW3」）
NO_CALIBRE_HINT = (
    f"未检测到 Calibre ebook-convert。安装 Calibre 后重试，或设置环境变量 "
    f"{ENV_EXE} / 配置项 ebook_convert_cmd 指向 ebook-convert 可执行文件；"
    f"EPUB 已保留，可直接用 Calibre 手动转换。")

#: 找不到 Calibre 时 convert_document 返回的 warning（要求 #11 的固定文案）
NO_CALIBRE_WARNING = (
    f"未检测到 Calibre ebook-convert，已保留 EPUB；安装 Calibre 或设置环境变量 "
    f"{ENV_EXE} 后可导出 AZW3")

#: 没有 EPUB 可转换（epub 阶段没跑或产物已被清理）
NO_EPUB_WARNING = "没有可转换的 EPUB，请先执行 epub 阶段"


# ---------------------------------------------------------------------------
# 异常
# ---------------------------------------------------------------------------


class CalibreNotFound(RuntimeError):
    """No usable ``ebook-convert`` was found.

    Carries a Chinese actionable ``hint`` (``MOL_EBOOK_CONVERT`` / installing
    Calibre) so a direct caller can print something useful.  The pipeline never
    sees this raised from :func:`convert_document` — that path degrades to a
    warning on purpose (要求 #11).
    """

    def __init__(self, message: Optional[str] = None, hint: Optional[str] = None) -> None:
        super().__init__(message or NO_CALIBRE_HINT)
        self.hint = hint or NO_CALIBRE_HINT


# ---------------------------------------------------------------------------
# 发现
# ---------------------------------------------------------------------------


def _clean(value: Any) -> str:
    """Normalize a candidate to a plain string (``None``/空白 → ``""``)."""
    return str(value).strip() if value is not None else ""


def find_ebook_convert(override: Optional[str] = None) -> Optional[str]:
    """Locate ``ebook-convert`` — env → override(config) → PATH → PATH(win) → None.

    返回的是**发现到的那一项本身**，不做「是否存在」校验：显式配置的覆盖项
    就该被原样使用（哪怕是相对命令名，``subprocess`` 会按 PATH 解析），否则
    测试与调用方无法预测返回值。校验发生在真正执行的时候。
    """
    env = _clean(os.environ.get(ENV_EXE))
    if env:
        return env
    cfg_value = _clean(override)
    if cfg_value:
        return cfg_value
    for name in EXE_NAMES:
        found = _clean(shutil.which(name))
        if found:
            return found
    return None


def _win_flags() -> dict:
    """``CREATE_NO_WINDOW`` on Windows only, tolerated when absent."""
    if sys.platform == "win32":
        flag = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        return {"creationflags": flag} if flag else {}
    return {}


def calibre_version(exe: str) -> Optional[str]:
    """``ebook-convert --version`` → 版本号字符串；任何失败都返回 ``None``（不抛）。"""
    exe = _clean(exe)
    if not exe:
        return None
    try:
        proc = subprocess.run([exe, "--version"], capture_output=True, text=True,
                              timeout=VERSION_TIMEOUT, **_win_flags())
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if getattr(proc, "returncode", 1) != 0:
        return None
    first = next((ln.strip() for ln in str(proc.stdout or "").splitlines() if ln.strip()), "")
    if not first:
        return None
    match = re.search(r"\d+(?:\.\d+)+|\d+", first)
    return match.group(0) if match else first


# ---------------------------------------------------------------------------
# EPUB → 文本（txt 不走 Calibre）
# ---------------------------------------------------------------------------


class _EpubTextParser(HTMLParser):
    """把 XHTML 抽成正文文本：块级标签处断行，script/style 内容丢弃。"""

    _SKIP_TAGS = frozenset({"script", "style", "head"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._chunks: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: Any) -> None:  # noqa: ARG002
        if tag in self._SKIP_TAGS:
            self._skip += 1
        elif tag in _BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
        elif tag in _BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self._chunks.append(data)

    def text(self) -> str:
        return "".join(self._chunks)


#: 断行用的块级标签（Kindle/EPUB 正文常见者，够用即可，不追求排版还原）
_BLOCK_TAGS = frozenset({
    "p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "ol", "ul", "br",
    "tr", "table", "blockquote", "section", "article", "header", "footer",
    "body", "dt", "dd", "pre", "figure", "figcaption",
})


def _local(tag: str) -> str:
    """XML 标签去掉命名空间前缀（EPUB 的 OPF/容器都带命名空间）。"""
    return str(tag).rsplit("}", 1)[-1]


def _epub_spine_entries(zf: zipfile.ZipFile) -> list[str]:
    """按 spine 顺序返回章节在 zip 内的条目名（解析失败 → ``[]``）。"""
    try:
        container = zf.read("META-INF/container.xml").decode("utf-8", "replace")
    except (KeyError, OSError, zipfile.BadZipFile):
        return []
    opf = ""
    try:
        for node in ET.fromstring(container).iter():
            if _local(node.tag) == "rootfile" and node.get("full-path"):
                opf = str(node.get("full-path"))
                break
    except ET.ParseError:
        return []
    if not opf or opf not in zf.namelist():
        return []
    try:
        root = ET.fromstring(zf.read(opf).decode("utf-8", "replace"))
    except ET.ParseError:
        return []

    names = set(zf.namelist())
    directory = PurePosixPath(opf).parent

    def resolve(href: str) -> Optional[str]:
        """href → zip 条目名：拼上 OPF 所在目录，拒绝目录穿越。

        不解码 URL 转义（stdlib 的 ``urllib.parse`` 属于网络栈入口，硬性要求 #15
        的扫描口径里不想沾），改由下面的 basename 兜底匹配，足够覆盖 EPUB 实战写法。
        """
        href = str(href).split("#", 1)[0]
        if not href or ".." in href.split("/"):
            return None
        candidate = (directory / href).as_posix() if str(directory) not in ("", ".") else href
        if candidate in names:
            return candidate
        # 容错：href 可能被 URL 编码，或大小写/路径写法不同 → 按 basename 兜底
        want = PurePosixPath(candidate).name.lower()
        for name in names:
            if PurePosixPath(name).name.lower() == want:
                return name
        return None

    manifest: dict[str, str] = {}
    for node in root.iter():
        if _local(node.tag) != "item":
            continue
        media = str(node.get("media-type") or "").lower()
        href = str(node.get("href") or "")
        if href and ("html" in media or href.lower().endswith((".xhtml", ".html", ".htm"))):
            item_id = str(node.get("id") or "")
            if item_id:
                manifest[item_id] = href
    entries: list[str] = []
    for node in root.iter():
        if _local(node.tag) != "itemref":
            continue
        href = manifest.get(str(node.get("idref") or ""))
        if not href:
            continue
        entry = resolve(href)
        if entry and entry not in entries:
            entries.append(entry)
    return entries


def _normalize_lines(raw: str) -> str:
    """块级断行 = 段落边界：每段压成一行，段间留一个空行。"""
    paras = [" ".join(chunk.split()) for chunk in
             str(raw).replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    return "\n\n".join(p for p in paras if p)


def _epub_to_text(epub_path: Path) -> str:
    """EPUB → 纯文本（stdlib only，不调用 Calibre）。"""
    parts: list[str] = []
    try:
        with zipfile.ZipFile(str(epub_path)) as zf:
            entries = _epub_spine_entries(zf)
            if not entries:  # 容器解析不出来：退化成「按名字排序读所有 xhtml」
                entries = [n for n in sorted(zf.namelist())
                           if n.lower().endswith((".xhtml", ".html", ".htm"))]
            for name in entries:
                parser = _EpubTextParser()
                try:
                    parser.feed(zf.read(name).decode("utf-8", "replace"))
                except Exception:  # noqa: BLE001 - 单章解析失败不能毁掉整本书
                    continue
                body = _normalize_lines(parser.text())
                if body:
                    parts.append(body)
    except (zipfile.BadZipFile, OSError) as exc:
        raise RuntimeError(
            f"读取 EPUB 失败（{epub_path}）：{exc}；请确认 epub 阶段产出的文件完整可读") from exc
    return ("\n\n".join(parts) + "\n") if parts else ""


# ---------------------------------------------------------------------------
# 转换
# ---------------------------------------------------------------------------


def _as_path(value: Any) -> Path:
    return Path(str(value))


def _fail_detail(fmt: str, exe: str, returncode: Any, stderr: str, stdout: str = "") -> str:
    """统一的失败文案：格式 / 可执行文件 / 退出码 / stderr 末尾 / 可操作建议。"""
    tail = str(stderr or stdout or "")
    tail = tail[-STDERR_TAIL:] if tail else "（Calibre 未输出任何信息）"
    return (
        f"Calibre 转换失败（{fmt.upper()}）：可执行文件 {exe or '未知'}"
        f" 退出码 {returncode}。\n--- Calibre stderr 末尾 ---\n{tail}\n"
        f"--- 建议 ---\n先手动运行同一条命令复现（可加 --debug 看 Calibre 报错），"
        f"常见原因是 EPUB 本身损坏、磁盘不足，或 Calibre 版本与容器不兼容；"
        f"若是找不到可执行文件，请安装 Calibre 或把 {ENV_EXE} 指向 ebook-convert。")


def convert_from_epub(epub_path: Any, fmt: str, out_path: Any, exe: str,
                      *, timeout: int = DEFAULT_TIMEOUT) -> Path:
    """Convert an EPUB to *fmt* at *out_path*; return the output ``Path``.

    ``fmt`` must be one of :data:`models.OUTPUT_FORMATS` other than ``epub``
    (epub is Calibre's *input*).  ``txt`` never shells out — see the module
    docstring.  Failures raise :class:`RuntimeError` (with the last
    ``STDERR_TAIL`` characters of Calibre's stderr) or
    :class:`CalibreNotFound` when ``exe`` is empty.
    """
    fmt = _clean(fmt).lower().lstrip(".")
    if fmt not in models.OUTPUT_FORMATS:
        raise ValueError(f"未知输出格式：{fmt!r}（可选：{list(models.OUTPUT_FORMATS)}，"
                         f"epub 是 Calibre 的输入格式）")
    if fmt == "epub":
        raise ValueError("epub 是 Calibre 的输入格式，不能作为转换目标")

    src = _as_path(epub_path)
    if not src.is_file():
        raise FileNotFoundError(f"待转换的 EPUB 不存在：{src}")
    out = _as_path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    if fmt == "txt":
        text = _epub_to_text(src)
        try:
            out.write_text(text, encoding="utf-8")
        except OSError as exc:
            raise RuntimeError(f"写出 TXT 失败（{out}）：{exc}") from exc
        models.emit_log(f"已生成 TXT：{out.name}", "info")
        return out

    if not _clean(exe):
        raise CalibreNotFound()

    cmd = [str(exe), str(src), str(out)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=timeout, **_win_flags())
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"Calibre 转换超时（{timeout}s）：{fmt.upper()} 未完成；"
            f"大部头可把 timeout 调大后重试，EPUB 已保留不受影响") from exc
    except OSError as exc:  # 可执行文件不存在/不可执行/权限问题
        raise RuntimeError(
            f"无法执行 Calibre ebook-convert（{exe}）：{exc}。"
            f"建议确认已安装 Calibre，或把环境变量 {ENV_EXE} 指向正确的 ebook-convert") from exc

    returncode = getattr(proc, "returncode", 1)
    stderr = str(getattr(proc, "stderr", "") or "")
    stdout = str(getattr(proc, "stdout", "") or "")
    if returncode != 0:
        raise RuntimeError(_fail_detail(fmt, str(exe), returncode, stderr, stdout))
    if not out.is_file() or out.stat().st_size == 0:
        # Calibre 偶尔「返回 0 但没写文件」（例如输入被判成别的格式），必须算失败
        raise RuntimeError(_fail_detail(
            fmt, str(exe), returncode,
            stderr + f"\n命令退出码为 0，但产物不存在或为空：{out}", stdout))

    models.emit_log(f"已生成 {fmt.upper()}：{out.name}", "info")
    return out


def _sha256(path: Path) -> str:
    """分块 SHA-256（与 ``analyzer.pdf_sha256`` 同一思路，不改那个函数）。"""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _normalize_targets(formats: Optional[list[str]]) -> tuple[list[str], list[str]]:
    """清洗调用方给的格式列表：去 epub / 去重 / 拒绝未知，返回 (targets, warnings)。"""
    targets: list[str] = []
    warnings: list[str] = []
    for raw in formats or []:
        fmt = _clean(raw).lower().lstrip(".")
        if not fmt or fmt == "epub":
            continue
        if fmt not in models.OUTPUT_FORMATS:
            warnings.append(f"未知输出格式 {raw!r}，已跳过（可选：{list(models.OUTPUT_FORMATS)}）")
            continue
        if fmt not in targets:
            targets.append(fmt)
    return targets, warnings


def _recorded_epub(conn: Any, document_id: str) -> Optional[Path]:
    """库里登记的、且仍然存在的 EPUB（list_outputs 按 created_at 倒序 → 取最新）。"""
    for row in storage.list_outputs(conn, document_id):
        if str(row.get("fmt") or "") != "epub":
            continue
        path = _as_path(row.get("path") or "")
        if path.is_file():
            return path
    return None


def convert_document(conn: Any, cfg: Any, document_id: str,
                     formats: list[str]) -> tuple[list[dict], list[str]]:
    """Convert the document's EPUB to every requested *formats* entry.

    Returns ``(outputs, warnings)`` where each output row is
    ``{"format", "path", "size", "sha256"}`` — the exact shape
    ``pipeline._st_convert`` records with ``storage.record_output``.
    **This function never writes the outputs table** and never raises because
    of a missing Calibre: it warns and returns (要求 #11).  A failure on one
    format does not abort the others.
    """
    outputs: list[dict] = []
    warnings: list[str] = []

    def warn(message: str) -> None:
        """一条 warning 只进返回值，由调用方单点发事件。

        ★ CCR-F3：层**不再**自己 ``emit_log(message, "warn")``——否则经 pipeline 调用时
        同一条警告会出现两次（层发一次 + ``_st_convert`` 对每条返回的 warning 再
        ``self._warn`` 一次）。发事件是编排层的职责；standalone 调用方从返回的
        ``warnings`` 列表自行呈现（本模块自测走 stderr）。info/progress 事件不在此列：
        那些 pipeline 不会重发，仍由层直接发。
        """
        warnings.append(message)

    targets, unknown = _normalize_targets(formats)
    for message in unknown:
        warn(message)
    if not targets:
        return [], warnings

    exe = find_ebook_convert(getattr(cfg, "ebook_convert_cmd", None))
    if not exe:
        warn(NO_CALIBRE_WARNING)          # 要求 #11：不抛异常，EPUB 照常交付
        return [], warnings

    epub = _recorded_epub(conn, document_id)
    if epub is None:
        warn(NO_EPUB_WARNING)
        return [], warnings

    models.emit_log(f"Calibre ebook-convert：{exe}", "info")
    total = max(len(targets) - 1, 1)
    for index, fmt in enumerate(targets):
        models.emit_progress("convert", index, total, msg=f"转换 {fmt}")
        out = epub.parent / f"{epub.stem or 'book'}.{fmt}"
        try:
            produced = convert_from_epub(epub, fmt, out, exe)
            row = {"format": fmt, "path": str(produced),
                   "size": int(produced.stat().st_size), "sha256": _sha256(produced)}
        except Exception as exc:  # 单个格式失败不影响其它格式，也不影响已产出的 EPUB
            warn(f"{fmt.upper()} 转换失败：{exc}")
            continue
        outputs.append(row)
    return outputs, warnings


# ---------------------------------------------------------------------------
# Self-test entry (run: python document_processing/calibre_adapter.py)
# ---------------------------------------------------------------------------


def _selftest_epub(path: Path) -> Path:
    """A minimal-but-valid EPUB 3 written with ``zipfile``（不碰 DB、不依赖 ebooklib）。

    自测专用：真正的成书走 ``ebook_builder.build_epub``。里面的 XML 命名空间 URI
    是标识符，解析器不会联网取用（硬性要求 #15 的 URL 扫描集也不含本文件）。
    """
    ns_opf = "http://www.idpf.org/2007/opf"
    ns_dc = "http://purl.org/dc/elements/1.1/"
    ns_xhtml = "http://www.w3.org/1999/xhtml"
    ns_epub = "http://www.idpf.org/2007/ops"
    opf = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<package xmlns="{ns_opf}" xmlns:dc="{ns_dc}" unique-identifier="bookid" version="2.0">'
        '<metadata>'
        '<dc:identifier id="bookid">urn:uuid:calibre-selftest</dc:identifier>'
        '<dc:title>Calibre 适配层自测</dc:title>'
        '<dc:language>zh-CN</dc:language>'
        '</metadata>'
        '<manifest>'
        '<item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/>'
        '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" '
        'properties="nav"/>'
        '<item id="css" href="style.css" media-type="text/css"/>'
        '</manifest>'
        '<spine><itemref idref="nav" linear="no"/><itemref idref="c1"/></spine>'
        '</package>')
    chapter = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<html xmlns="{ns_xhtml}">'
        '<head><title>第一章 起风</title>'
        '<link rel="stylesheet" type="text/css" href="style.css"/></head>'
        '<body><h1>第一章 起风</h1><p>风从河面刮过来，带着湿气。</p>'
        '<p>旧信躺在桌上，边角已经磨圆了。</p>'
        '<script>SHOULD_NOT_APPEAR()</script></body></html>')
    nav = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<html xmlns="{ns_xhtml}" xmlns:epub="{ns_epub}">'
        '<head><title>目录</title></head><body>'
        '<nav epub:type="toc"><ol><li><a href="c1.xhtml">第一章 起风</a></li></ol></nav>'
        '</body></html>')
    container = (
        '<?xml version="1.0"?>'
        '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        '<rootfiles><rootfile full-path="content.opf" '
        'media-type="application/oebps-package+xml"/></rootfiles></container>')
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(str(path), "w") as zf:
        # mimetype 必须是第一个条目且**不压缩**（EPUB 规范）
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", container)
        zf.writestr("content.opf", opf)
        zf.writestr("nav.xhtml", nav)
        zf.writestr("c1.xhtml", chapter)
        zf.writestr("style.css", "body { font-size: 1em; line-height: 1.6; }\n")
    return path


class _NoCalibreCfg:
    """自测替身：只给一个空 ebook_convert_cmd（不 import config，保持模块轻）。"""

    ebook_convert_cmd: Optional[str] = None


if __name__ == "__main__":
    import tempfile
    import time

    print("# calibre_adapter.py self-test", file=sys.stderr)
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        epub = _selftest_epub(root / "self.epub")
        print(f"#   自测 EPUB：{epub.name}（{epub.stat().st_size} 字节）", file=sys.stderr)

        # txt 不依赖 Calibre，永远要能跑（exe 为空也不报错）
        txt = convert_from_epub(epub, "txt", root / "self.txt", "")
        body = txt.read_text(encoding="utf-8")
        print(f"#   TXT -> {txt.name}（{txt.stat().st_size} 字节）", file=sys.stderr)
        assert "风从河面刮过来" in body, "TXT 丢正文"
        assert "第一章 起风" in body, "TXT 丢章节标题"
        assert "SHOULD_NOT_APPEAR" not in body, "TXT 混进了 script 内容"
        assert "<p>" not in body, "TXT 没剥标签"

        found = find_ebook_convert()
        print(f"#   find_ebook_convert() -> {found}", file=sys.stderr)
        if found is None:
            print("#   跳过真机转换：PATH/env 里没有 ebook-convert（要求 #12 的正常结果）",
                  file=sys.stderr)
            rows, warns = convert_document(        # type: ignore[arg-type]
                None, _NoCalibreCfg(), "unused", ["azw3"])
            assert rows == [] and warns and "已保留 EPUB" in warns[0], warns
            print(f"#   缺 Calibre 时 convert_document 只告警不抛异常：{warns[0]}", file=sys.stderr)
        else:
            print(f"#   calibre_version() -> {calibre_version(found)}", file=sys.stderr)
            started = time.time()
            azw3 = convert_from_epub(epub, "azw3", root / "self.azw3", found, timeout=600)
            ratio = azw3.stat().st_size / max(epub.stat().st_size, 1)
            print(f"#   AZW3 -> {azw3.name}（{azw3.stat().st_size} 字节，EPUB 的 {ratio:.2f} 倍，"
                  f"{time.time() - started:.1f}s，is_zipfile={zipfile.is_zipfile(str(azw3))}）",
                  file=sys.stderr)
            assert azw3.is_file() and azw3.stat().st_size > 0
    print("# OK", file=sys.stderr)
