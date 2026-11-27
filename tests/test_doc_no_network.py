"""Static guard for hard requirements #15 (local-only OCR) and #12 (no
hardcoded absolute paths).

Scans with :mod:`ast` + :mod:`tokenize` — never imports the scanned modules.

★ 豁免口径（改口径必须同步改这段注释）：

* **网络库导入 / URL 字面量**：只扫 OCR 与提取路径的五个文件
  （ocr_engine / ocr_pymupdf / ocr_cache / extractor / analyzer）。
  注释与 docstring 先剥掉（安装指引文案不是网络请求）；
  字符串里出现的 ``http(s)://`` 一律失败，**唯一例外是本地回环地址**
  （127.0.0.1 / localhost / [::1] / 0.0.0.0——Ollama 这类本地服务允许出现）。
* **绝对路径字面量**（``/usr/ /opt/ /home/ /tmp/`` 与 ``X:\\`` 盘符路径）：
  扫 ``document_processing/`` 全部 .py。豁免：``__main__.py``（脚本胶水）、
  ``DESIGN.md``/``CONTRACT.md``/``prompts/``（文档，非 .py 天然不在扫描集）。
  注释与 docstring 同样先剥掉。
* **入口文件**（pipeline.py / cli.py / job_manager.py / api.py / make_ebook.py）
  只断言「函数默认值与模块级常量」里没有绝对路径——它们的 ``--help`` 文案
  允许出现示例路径，真正的红线是**默认值**。
* 若在**本代理无权修改**的已交付文件里扫出违规：不改文件、不扩豁免名单，
  把文件名登记进 ``KNOWN_UNFIXABLE_VIOLATIONS``（该参数自动变成
  ``xfail(strict=True)``），并写进 CONTRACT_CHANGE_REQUEST 交主会话裁定。
  当前登记：**空**（阶段 2 交付时全部干净）。
"""

from __future__ import annotations

import ast
import io
import re
import tokenize
from pathlib import Path
from typing import Iterator

import pytest

ROOT = Path(__file__).resolve().parent.parent
DP = ROOT / "document_processing"

# ---------------------------------------------------------------------------
# 扫描集与规则表
# ---------------------------------------------------------------------------

NETWORK_SCANNED = ("ocr_engine.py", "ocr_pymupdf.py", "ocr_cache.py",
                   "extractor.py", "analyzer.py")

NETWORK_FORBIDDEN_ROOTS = {
    "requests", "httpx", "aiohttp", "urllib3", "socket", "ftplib", "smtplib",
}
NETWORK_FORBIDDEN_DOTTED = {"urllib.request", "http.client"}
#: `from urllib import request` / `from http import client` 这类拆开写的形态
NETWORK_FORBIDDEN_PAIRS = {("urllib", "request"), ("urllib", "urlopen"),
                           ("http", "client")}

ABSOLUTE_PATH_MARKERS = ("/usr/", "/opt/", "/home/", "/tmp/")
WIN_PATH_RE = re.compile(r"[A-Za-z]:\\")
URL_RE = re.compile(r"https?://", re.IGNORECASE)
#: 回环豁免：URL scheme 之后允许的主机
LOOPBACK_RE = re.compile(
    r"^(?:127\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}|localhost|\[::1\]|0\.0\.0\.0)"
    r"(?::\d+)?(?:/|$)")

ENTRY_FILES = {"pipeline.py", "cli.py", "job_manager.py", "api.py", "make_ebook.py"}
#: 无权修改文件中的既有违规（文件 → 原因）。当前为空 = 全部干净。
KNOWN_UNFIXABLE_VIOLATIONS: dict[str, str] = {}


def _read(name: str) -> str:
    path = DP / name
    assert path.is_file(), f"缺少被扫描文件 {path}"
    return path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 剥注释 + 剥 docstring（都按 utf-8 字节列区间抹成空格，行号保持不变）
# ---------------------------------------------------------------------------

def _blank_range(lines: list[str], srow: int, scol: int, erow: int, ecol: int) -> None:
    """把 (srow,scol)-(erow,ecol)（1-based 行，utf-8 字节列）抹成空格。"""
    seg = [bytearray(lines[r].encode("utf-8")) for r in range(srow - 1, erow)]
    if not seg:
        return
    if srow == erow:
        seg[0][scol:ecol] = b" " * max(0, ecol - scol)
    else:
        seg[0][scol:] = b" " * max(0, len(seg[0]) - scol)
        for b in seg[1:-1]:
            b[:] = b" " * len(b)
        seg[-1][:ecol] = b" " * max(0, ecol)
    for i, b in enumerate(seg):
        lines[srow - 1 + i] = b.decode("utf-8", errors="replace")


def _strip_comments(source: str) -> str:
    lines = source.splitlines(keepends=True)
    try:
        # generate_tokens 的列是 **字符列**，而 _blank_range 按 **utf-8 字节列**
        # 抹平（ast 的 col_offset 也是字节列）—— 这里先做字符→字节换算，否则
        # 含 CJK 的注释只会抹掉前半段，尾部残留可能伪装成路径/URL 字面量。
        toks = list(tokenize.generate_tokens(io.StringIO(source).readline))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return "".join(lines)  # 词法都过不了的文件交给后面的 ast.parse 报错
    for tok in toks:
        if tok.type == tokenize.COMMENT:
            (srow, scol), (erow, ecol) = tok.start, tok.end
            scol_b = len(lines[srow - 1][:scol].encode("utf-8"))
            ecol_b = len(lines[erow - 1][:ecol].encode("utf-8"))
            _blank_range(lines, srow, scol_b, erow, ecol_b)
    return "".join(lines)


def _strip_docstrings(source: str) -> str:
    """抹掉 module/class/function 的 docstring（普通字符串常量保留——安装指引
    只会写在注释/docstring 里；代码字符串里的 URL/路径才是红线）。"""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return source
    lines = source.splitlines(keepends=True)
    holders = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    for node in ast.walk(tree):
        if not isinstance(node, holders):
            continue
        body = getattr(node, "body", None)
        if not body:
            continue
        first = body[0]
        if (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)):
            c = first.value
            _blank_range(lines, c.lineno, c.col_offset, c.end_lineno, c.end_col_offset)
    return "".join(lines)


def code_only(source: str) -> str:
    return _strip_docstrings(_strip_comments(source))


# ---------------------------------------------------------------------------
# 检查器
# ---------------------------------------------------------------------------

def network_imports(source: str) -> list[str]:
    """违禁网络库导入清单（含函数内惰性 import——ast.walk 覆盖全部嵌套节点）。"""
    bad: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root in NETWORK_FORBIDDEN_ROOTS or alias.name in NETWORK_FORBIDDEN_DOTTED:
                    bad.append(f"line {node.lineno}: import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            if node.level:                      # 相对导入（from . import x）不可能是网络库
                continue
            mod = node.module or ""
            root = mod.split(".")[0]
            if root in NETWORK_FORBIDDEN_ROOTS or mod in NETWORK_FORBIDDEN_DOTTED:
                bad.append(f"line {node.lineno}: from {mod} import ...")
                continue
            for alias in node.names:
                if (mod, alias.name) in NETWORK_FORBIDDEN_PAIRS:
                    bad.append(f"line {node.lineno}: from {mod} import {alias.name}")
    return bad


def non_loopback_urls(text: str) -> list[str]:
    out: list[str] = []
    for m in URL_RE.finditer(text):
        rest = text[m.end():m.end() + 64]
        host_m = re.match(r"[^\"'\\\s<>)}\]]+", rest)
        host = host_m.group(0) if host_m else ""
        if not LOOPBACK_RE.match(host + "/" if host else ""):
            out.append(f"http(s)://{host[:40]}")
    return out


def abs_path_hits(text: str) -> list[str]:
    hits: list[str] = []
    for marker in ABSOLUTE_PATH_MARKERS:
        idx = text.find(marker)
        while idx != -1:
            hits.append(f"line {text.count(chr(10), 0, idx) + 1}: {marker}")
            idx = text.find(marker, idx + 1)
    for m in WIN_PATH_RE.finditer(text):
        hits.append(f"line {text.count(chr(10), 0, m.start()) + 1}: {m.group(0)!r}")
    return hits


def _string_leaves(node: ast.AST) -> list[str]:
    out: list[str] = []

    def walk(n: ast.AST) -> None:
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            out.append(n.value)
        elif isinstance(n, (ast.List, ast.Tuple, ast.Set)):
            for e in n.elts:
                walk(e)
        elif isinstance(n, ast.Dict):
            for e in list(n.keys or []) + list(n.values or []):
                if e is not None:
                    walk(e)

    walk(node)
    return out


def abs_path_entry_file_offenses(source: str) -> list[str]:
    """入口文件只查「函数默认值 + 模块级常量」——真正的红线是默认值。"""
    tree = ast.parse(source)
    bad: list[str] = []

    def check(node: ast.AST, where: str) -> None:
        for s in _string_leaves(node):
            hits = abs_path_hits(s)
            if hits:
                bad.append(f"{where}: {hits}")

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = node.args
            for d in list(args.defaults) + [k for k in args.kw_defaults if k is not None]:
                check(d, f"line {node.lineno} def {node.name}() default")
    for node in tree.body:  # 模块级常量（含带注解的赋值）
        if isinstance(node, ast.Assign):
            targets = ", ".join(getattr(t, "id", "?") for t in node.targets)
            check(node.value, f"line {node.lineno} module const {targets}")
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            check(node.value, f"line {node.lineno} module const")
    return bad


# ---------------------------------------------------------------------------
# 参数表（无权修改的既有违规 → strict xfail，见文件头口径）
# ---------------------------------------------------------------------------

def _param(name: str):
    if name in KNOWN_UNFIXABLE_VIOLATIONS:
        return pytest.param(name, marks=pytest.mark.xfail(
            strict=True, reason=KNOWN_UNFIXABLE_VIOLATIONS[name]))
    return name


NETWORK_PARAMS = [_param(n) for n in NETWORK_SCANNED]


def _library_files() -> list:
    out = []
    for path in sorted(DP.glob("*.py")):
        if path.name == "__main__.py" or path.name in ENTRY_FILES:
            continue
        out.append(_param(path.name))
    return out


LIBRARY_PARAMS = _library_files()


# ---------------------------------------------------------------------------
# 测试：硬性要求 #15（不得联网/上传）
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name", NETWORK_PARAMS)
def test_no_forbidden_network_imports(name: str) -> None:
    offenses = network_imports(_read(name))
    assert offenses == [], f"{name} 导入了网络库：{offenses}"


@pytest.mark.parametrize("name", NETWORK_PARAMS)
def test_no_external_urls(name: str) -> None:
    urls = non_loopback_urls(code_only(_read(name)))
    assert urls == [], f"{name} 含外部 URL 字面量：{urls}"


def test_loopback_exception_is_precise() -> None:
    """豁免规则自身的守卫：回环放过、外网必须抓到，防止例外被写宽。"""
    assert non_loopback_urls('x = "http://127.0.0.1:11434/v1"') == []
    assert non_loopback_urls('x = "http://localhost:11434"') == []
    assert non_loopback_urls('x = "https://api.ocr.example.com/upload"') != []
    assert non_loopback_urls('x = "http://evil.127.0.0.1.example.com/"') != []


def test_ocr_layer_modules_exist() -> None:
    for name in ("ocr_engine.py", "ocr_pymupdf.py", "ocr_cache.py"):
        assert (DP / name).is_file(), name


def test_ocr_layer_no_remote_schemes() -> None:
    """URL 检查之外的第二道锁：ftp/ws 之类 scheme 也不许出现在 OCR 路径。"""
    scheme_re = re.compile(r"\b(?:ftp|ftps|ws|wss|sftp|smtp)://", re.IGNORECASE)
    for name in NETWORK_SCANNED:
        text = code_only(_read(name))
        assert not scheme_re.search(text), f"{name} 出现可疑远端 scheme"


# ---------------------------------------------------------------------------
# 测试：硬性要求 #12（绝对路径）
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name", LIBRARY_PARAMS)
def test_no_absolute_path_literals_in_library_files(name: str) -> None:
    text = code_only(_read(name))
    assert abs_path_hits(text) == []


def test_entry_files_no_absolute_path_defaults() -> None:
    offenders: dict[str, list[str]] = {}
    candidates: Iterator[Path] = (DP / n for n in sorted(ENTRY_FILES))
    for path in candidates:
        target = path if path.is_file() else ROOT / path.name
        if not target.is_file():
            continue  # 尚未交付（job_manager.py / api.py 属阶段 5）
        hits = abs_path_entry_file_offenses(target.read_text(encoding="utf-8"))
        if hits and path.name not in KNOWN_UNFIXABLE_VIOLATIONS:
            offenders[path.name] = hits
    assert offenders == {}, f"入口文件默认值/模块常量含绝对路径：{offenders}"


def test_checker_self_sanity() -> None:
    """扫描器自身的最小验证：规则命中、注释/docstring 确实被剥掉。"""
    src = '"""doc https://evil.com /opt/tool"""\n# 装 /home/lain/x 里的 requests\nimport requests\n'
    code = code_only(src)
    assert network_imports(src) == ["line 3: import requests"]
    assert "requests" in code  # 代码本体保留
    assert abs_path_hits(code) == []       # 注释里的路径不算
    assert non_loopback_urls(code) == []   # docstring 里的 URL 不算
    assert abs_path_hits('p = "/usr/bin/tesseract"') != []
    assert non_loopback_urls('u = "https://ocr.example.com"') != []
    # 相对导入永不算违禁（from . import analyzer / from ..config import X）
    assert network_imports("from . import requests_shim\nfrom .. import models\n") == []
