"""Optional native EPUBCheck integration.

Discovers a locally installed EPUBCheck (PATH executable, or
``BBM_EPUBCHECK_JAR`` + ``java``) and runs it against a finished EPUB file.
Never downloads or installs anything; when the tool is missing, callers fall
back to the built-in structural validator. Default severity gate per the
official CLI: exit 0 when there are no errors -- warnings do not fail.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

# Full-file EPUBCheck runs can take minutes on large books; the version probe
# stays short because it runs synchronously inside /api/info.
EPUBCHECK_TIMEOUT_SECONDS = 300
PROBE_TIMEOUT_SECONDS = 5
_MAX_MESSAGES = 20
_MESSAGE_CAP = 300

_VERSION_RE = re.compile(r"(\d+(?:\.\d+)+)")
_MESSAGE_RE = re.compile(r"^(FATAL|ERROR|WARNING|INFO|USAGE)\(([A-Z0-9]+-[0-9]+)\):\s*(.*)$")
_POSITION_RE = re.compile(r"\((-1|-1,-1|\d+(?:,\d+)?)\)\s*$")


class EpubcheckFailure(Exception):
    """EPUBCheck ran and rejected the file, or could not complete.

    ``reason`` is ``epubcheck_failed`` (the tool judged the file invalid) or
    ``epubcheck_error`` (tool crash / timeout / unreadable report).
    """

    def __init__(self, message: str, *, reason: str,
                 issues: list[dict[str, str]] | None = None):
        super().__init__(message)
        self.reason = reason
        self.issues = issues or []


def skip_result(reason: str) -> dict:
    return {"available": False, "checked": False, "ok": None,
            "version": None, "source": None, "reason": reason}


def _unavailable(java: bool, found: bool, reason: str) -> dict:
    return {"available": False, "java": java, "found": found,
            "version": None, "reason": reason, "source": None}


def _working_candidate() -> tuple[dict, list[str] | None]:
    """Locate a runnable EPUBCheck. Returns (probe info, base argv).

    ``base argv`` is None when the tool is unavailable; the version probe
    appends ``--version`` and a file check appends the EPUB path.
    """
    java = shutil.which("java")
    if not java:
        return _unavailable(java=False, found=False, reason="java_missing"), None
    bases: list[tuple[str, list[str]]] = []
    exe = shutil.which("epubcheck")
    if exe:
        bases.append(("exe", [exe]))
    jar_env = os.environ.get("BBM_EPUBCHECK_JAR", "").strip()
    if jar_env:
        jar_path = Path(jar_env).expanduser()
        if jar_path.is_file():
            bases.append(("jar", [java, "-jar", str(jar_path)]))
    for source, base in bases:
        try:
            proc = subprocess.run(base + ["--version"], capture_output=True,
                                  text=True, timeout=PROBE_TIMEOUT_SECONDS)
        except (OSError, subprocess.SubprocessError):
            continue
        if proc.returncode != 0:
            continue
        blob = f"{proc.stdout}\n{proc.stderr}".strip()
        m = _VERSION_RE.search(blob)
        return ({"available": True, "java": True, "found": True,
                 "version": m.group(1) if m else None, "reason": "",
                 "source": source}, base)
    broken = bool(bases)
    return (_unavailable(java=True, found=broken,
                         reason="epubcheck_broken" if broken else "epubcheck_missing"),
            None)


def probe() -> dict:
    """Availability probe shared by /api/info and the layout export flow."""
    return _working_candidate()[0]


def _parse_messages(output: str, checked_path: Path) -> tuple[list[dict[str, str]], int]:
    """Extract structured messages; the absolute temp path never leaves the server."""
    prefix = str(checked_path)
    issues: list[dict[str, str]] = []
    total = 0
    for raw_line in output.splitlines():
        line = raw_line.strip()
        m = _MESSAGE_RE.match(line)
        if not m:
            continue
        total += 1
        if len(issues) >= _MAX_MESSAGES:
            continue
        severity, code, rest = m.groups()
        rest = rest.replace(prefix, "")
        location, sep, text = rest.partition(": ")
        if sep:
            file_name = _POSITION_RE.sub("", location).strip().lstrip("/") or "(package)"
        else:
            file_name, text = "(package)", rest
        issues.append({
            "severity": severity,
            "code": code,
            "file_name": file_name,
            "message": text.strip()[:_MESSAGE_CAP],
        })
    return issues, total


def check_file(path: str | Path, *, timeout: int = EPUBCHECK_TIMEOUT_SECONDS) -> dict:
    """Run EPUBCheck against a finished EPUB file.

    Returns a report dict; raises :class:`EpubcheckFailure` when the tool
    rejects the file or cannot complete (crash / timeout). When the tool is
    missing, returns a skip report so callers can continue with the built-in
    validator only.
    """
    probe_result, base_argv = _working_candidate()
    if base_argv is None:
        return skip_result(probe_result["reason"])
    argv = base_argv + [str(path)]
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise EpubcheckFailure(
            f"EPUBCheck did not finish within {timeout} seconds",
            reason="epubcheck_error") from None
    except OSError:
        raise EpubcheckFailure(
            "EPUBCheck could not be started", reason="epubcheck_error") from None
    if proc.returncode == 0:
        return {"available": True, "checked": True, "ok": True,
                "version": probe_result["version"],
                "source": probe_result["source"], "reason": ""}
    output = f"{proc.stderr or ''}\n{proc.stdout or ''}"
    issues, total = _parse_messages(output, path)
    if issues or total:
        if len(issues) < total:
            issues.append({"severity": "INFO", "code": "TRUNCATED",
                           "file_name": "(package)",
                           "message": f"{total - len(issues)} more message(s) omitted"})
        raise EpubcheckFailure(
            f"EPUBCheck reported {total} problem message(s) in the generated EPUB",
            reason="epubcheck_failed", issues=issues)
    raise EpubcheckFailure(
        f"EPUBCheck exited with code {proc.returncode} without a readable report",
        reason="epubcheck_error")
