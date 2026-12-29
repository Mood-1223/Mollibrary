"""Per-edition settings and recoverable progress snapshots for the WebUI."""
from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import zipfile
from pathlib import Path

from fastapi import HTTPException

from book_maker.book_paths import bin_path_for
from book_maker.checkpoint import atomic_write_text
from book_maker.utils import LANGUAGES

# Never persist connection settings or a command to replay. The normal model
# resolver still controls the destination of a resumed translation.
FIELDS = (
    "model_source", "model_name", "local_model_key", "language", "source_language", "translation_profile",
    "max_segment_chars", "single_sentence", "single_translate", "translation_first",
    "glossary", "use_context", "temperature", "prompt", "translate_tags",
    "translation_style", "only_filelist", "exclude_filelist", "context_paragraph_limit",
    "accumulated_num", "ja_ruby", "ja_kana", "ja_loans", "ja_short_pairs", "auto_export_azw3",
)
LOCKED = (
    "language", "source_language", "translation_profile", "max_segment_chars",
    "single_sentence", "single_translate", "translate_tags", "only_filelist",
    "exclude_filelist", "accumulated_num", "model_name", "model_source", "local_model_key",
)


def settings_path(book: Path) -> Path:
    return book.with_name(f".{book.name}.resume.json")


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def stamp(path: Path):
    if path.is_symlink():
        raise HTTPException(409, "无法使用符号链接续译 / Invalid progress file")
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    return st.st_size, st.st_mtime_ns, st.st_ctime_ns


def revision(book: Path, output: Path, temp: Path) -> str:
    files = (book, bin_path_for(book), settings_path(book), output, temp)
    return hashlib.sha256(repr([stamp(p) for p in files]).encode()).hexdigest()


def _settings(payload):
    return {k: payload[k] for k in FIELDS if payload.get(k) is not None}


def remember(book: Path, payload: dict, active: bool, source_hash: str):
    cp = bin_path_for(book)
    record = {"source": source_hash, "checkpoint": digest(cp), "active": active,
              "settings": _settings(payload)}
    atomic_write_text(settings_path(book), json.dumps(record, ensure_ascii=False))


def _language(value):
    return next((code for code, name in LANGUAGES.items() if name == value), value)


def from_fingerprint(fp: dict) -> dict:
    if not fp:
        return {}
    result = _settings(fp)
    result["language"] = _language(fp.get("language"))
    result["source_language"] = _language(fp.get("source_language") or "auto")
    result["single_sentence"] = bool(fp.get("single_sentence"))
    provider, _, model = str(fp.get("model") or "").partition(":")
    if provider in ("chatgptapi", "claude") and model:
        result["model_name"] = model
    return result


def describe(book: Path, output: Path, temp: Path, info: dict, runs) -> dict:
    token = revision(book, output, temp)
    count = info.get("count") or 0
    active = bool(count and not output.is_file())
    settings = {}
    changed = False
    completed = False
    if count:
        cp = bin_path_for(book)
        path = settings_path(book)
        fp = from_fingerprint(info.get("config_fingerprint") or {})
        if path.is_file():
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except (ValueError, OSError) as exc:
                raise HTTPException(409, "无法读取续译设置 / Cannot read saved settings") from exc
            if not isinstance(record, dict) or not isinstance(record.get("settings"), dict):
                raise HTTPException(409, "续译设置损坏 / Invalid saved settings")
            if record.get("checkpoint") == digest(cp):
                changed = record.get("source") != digest(book)
                active = active or bool(record.get("active"))
                completed = not active and not changed
                settings = _settings(record["settings"])
        if not settings and fp:
            # Old EPUBs have no sidecar. Supplement their fingerprint only
            # from a compatible, non-preview run of this exact source.
            for row in runs():
                payload = row.get("start_payload") or {}
                if row.get("book_name") != book.name or payload.get("test"):
                    continue
                if all(payload.get(k, v) == v for k, v in fp.items()):
                    settings = _settings(payload)
                    active = active or row.get("status") in ("stopped", "running")
                break
        settings.update(fp)
    return {"revision": token, "active": active, "completed": completed, "count": count, "settings": settings,
            "changed": changed, "corrupted": info.get("status") == "corrupted",
            "has_output": output.is_file(), "has_temp": temp.is_file()}


def validate(state, payload):
    saved = state["settings"]
    different = [k for k in LOCKED if k in saved and saved[k] != payload.get(k, saved[k])]
    if different:
        raise HTTPException(409, "续译设置不一致，请恢复上次设置或选择从头重译。已保留进度 / "
                            "Resume settings differ: " + ", ".join(different))


def archive(dest, book, temp, state):
    if state["changed"]:
        raise HTTPException(409, "原书已变化，不能将旧进度归入新书 / Source changed")
    cp = bin_path_for(book)
    with zipfile.ZipFile(dest, "w") as z:
        if cp.is_file():
            z.write(cp, "progress.bin")
        if temp.is_file():
            z.write(temp, "partial" + book.suffix.lower())
        z.writestr("progress.json", json.dumps({
            "book": book.name, "source": digest(book), "settings": _settings(state["settings"]),
        }, ensure_ascii=False))
    with zipfile.ZipFile(dest) as z:
        if z.testzip() is not None:
            raise OSError("progress archive failed verification")


def replace_files(replacements: dict, work: Path):
    """Swap the checkpoint, settings and optional temp together, rolling back on failure."""
    previous = {}
    try:
        for target, incoming in replacements.items():
            if target.is_symlink():
                raise HTTPException(409, "进度文件异常 / Invalid progress file")
            backup = work / (target.name + ".old")
            if target.exists():
                target.replace(backup)
                previous[target] = backup
            else:
                previous[target] = None
            if incoming is not None:
                incoming.replace(target)
    except BaseException:
        for target, old in reversed(previous.items()):
            if old is not None:
                old.replace(target)
            else:
                target.unlink(missing_ok=True)
        raise


def clear(book, temp):
    with tempfile.TemporaryDirectory(dir=book.parent, prefix=".restart-") as work:
        replace_files({bin_path_for(book): None, settings_path(book): None, temp: None}, Path(work))


def restore(src, entry, book, temp, backup):
    # Stage before taking the rollback snapshot, which can expire the oldest version.
    if not entry.get("count") or digest(src) != entry.get("sha256"):
        raise HTTPException(409, "无有效断点或备份已损坏 / Invalid progress archive")
    with tempfile.TemporaryDirectory(dir=book.parent, prefix=".resume-") as folder:
        work = Path(folder)
        stage = work / book.name
        cp = bin_path_for(stage)
        partial = work / "partial"
        with zipfile.ZipFile(src) as z:
            meta = json.loads(z.read("progress.json"))
            if meta["book"] != book.name or meta["source"] != digest(book):
                raise HTTPException(409, "原书内容与保存时不同 / Source has changed")
            with z.open("progress.bin") as data, cp.open("wb") as f:
                shutil.copyfileobj(data, f)
            name = "partial" + book.suffix.lower()
            if name in z.namelist():
                with z.open(name) as data, partial.open("wb") as f:
                    shutil.copyfileobj(data, f)
        remember(stage, meta["settings"], True, meta["source"])
        saved = backup()
        replace_files({bin_path_for(book): cp, settings_path(book): settings_path(stage),
                       temp: partial if partial.exists() else None}, work)
        return saved
