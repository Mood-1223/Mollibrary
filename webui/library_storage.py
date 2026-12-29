"""Small, rebuildable library catalogue and reversible file moves."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4
from lxml import etree
from zipfile import BadZipFile, ZipFile

from fastapi import HTTPException

from book_maker.checkpoint import atomic_write_text
from book_maker.epub_merge import _package, _spine
from webui import book_workspace

LOG = logging.getLogger(__name__)
_JA_LANG_RE = re.compile(r"^(?:ja|jpn)(?:[-_]|$)", re.IGNORECASE)
_KANA_RE = re.compile(r"[\u3040-\u309f\u30a0-\u30ff]")
_HEAD_OR_STYLE_RE = re.compile(r"<(?:head|style|script)\b[^>]*>.*?</(?:head|style|script)>", re.IGNORECASE | re.DOTALL)
_TAG_RE = re.compile(r"<[^>]+>")


def _has_enough_kana(text: str, threshold: int = 8) -> bool:
    count = 0
    for _ in _KANA_RE.finditer(text):
        count += 1
        if count >= threshold:
            return True
    return False


def _sample_epub_has_japanese(z: ZipFile) -> bool:
    try:
        names = _spine(z)
    except Exception:
        return False
    found = 0
    for name in names[:6]:
        try:
            raw = z.read(name)[:32768]
        except Exception:
            continue
        text = raw.decode("utf-8", errors="ignore")
        text = _TAG_RE.sub("", _HEAD_OR_STYLE_RE.sub("", text))
        for _ in _KANA_RE.finditer(text):
            found += 1
            if found >= 8:
                return True
    return False


def _sample_txt_has_japanese(path: Path) -> bool:
    try:
        with path.open("rb") as f:
            raw = f.read(16384)
    except OSError:
        return False
    for enc in ("utf-8-sig", "cp932"):
        try:
            if _has_enough_kana(raw.decode(enc)):
                return True
            return False
        except UnicodeDecodeError:
            continue
    return _has_enough_kana(raw.decode("utf-8", errors="ignore"))


def metadata(path: Path) -> dict:
    """Read only the EPUB package (plus a small kana probe when needed)."""
    info: dict[str, object] = {"title": path.stem, "author": "", "language": "", "is_japanese": False}
    suffix = path.suffix.lower()
    if suffix == ".epub":
        try:
            with ZipFile(path) as z:
                _, package = _package(z)
                for key, field in (("title", "title"), ("author", "creator"), ("language", "language")):
                    value = package.findtext(f".//{{*}}metadata/{{*}}{field}")
                    if value and value.strip():
                        info[key] = value.strip()
                if (_JA_LANG_RE.match(str(info["language"]))
                        or _KANA_RE.search(str(info["title"]))
                        or _KANA_RE.search(path.stem)):
                    info["is_japanese"] = True
                else:
                    info["is_japanese"] = _sample_epub_has_japanese(z)
        except (OSError, BadZipFile, KeyError, ValueError, RuntimeError, etree.XMLSyntaxError):
            pass  # Keep a broken book visible so it can still be removed.
    elif suffix == ".txt":
        info["is_japanese"] = bool(_KANA_RE.search(path.stem)) or _sample_txt_has_japanese(path)
    return info


def catalogue(root: Path, sources: list[Path], cover, rebuild=False) -> dict:
    """Cache package metadata and cover availability, never live task state."""
    result = {}
    try:
        directory = root / ".mollibrary"
        if directory.is_symlink() or (directory / "library.sqlite3").is_symlink():
            raise OSError("Index directory or database is a symlink")
        directory.mkdir(exist_ok=True)
        with closing(sqlite3.connect(directory / "library.sqlite3")) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS books (name TEXT PRIMARY KEY, fingerprint TEXT, data TEXT)")
            cached = {name: (sig, data) for name, sig, data in db.execute("SELECT * FROM books")}
            changes = []
            for path in sources:
                try:
                    stat = path.stat()
                except FileNotFoundError:
                    continue
                sig = f"{stat.st_size}:{stat.st_mtime_ns}:{stat.st_ctime_ns}"
                old = cached.pop(path.name, None)
                old_data = json.loads(old[1]) if (old and not rebuild and old[0] == sig) else None
                if old_data is not None and "is_japanese" in old_data:
                    result[path.name] = old_data
                else:
                    data = {**metadata(path), "has_cover": cover(path), "revision": sig}
                    result[path.name] = data
                    changes.append((path.name, sig, json.dumps(data, ensure_ascii=False)))
            db.executemany("INSERT OR REPLACE INTO books VALUES(?,?,?)", changes)
            db.executemany("DELETE FROM books WHERE name=?", [(name,) for name in cached])
    except (sqlite3.Error, OSError, ValueError):
        LOG.warning("Library index unavailable, falling back to package metadata", exc_info=True)
    return result


def _folder(root: Path, key: str) -> Path:
    if not re.fullmatch("[0-9a-f]{32}", key):
        raise HTTPException(404, "找不到回收站记录")
    folder = root / ".mollibrary" / "trash" / key
    if folder.resolve() != root.resolve() / ".mollibrary" / "trash" / key:
        raise HTTPException(400, "无效的回收站目录")
    return folder


def record(root: Path, key: str) -> dict:
    folder = _folder(root, key)
    try:
        data = json.loads((folder / "record.json").read_text(encoding="utf-8"))
        rel_folder = data.get("folder", "")
        if (data["id"] != key or not isinstance(data["files"], list)
                or not isinstance(data["deleted_at"], (int, float)) or not isinstance(data["size"], int)
                or data["name"] not in data["files"] or (folder / "files").is_symlink()
                or not isinstance(rel_folder, str)
                or (rel_folder and (not book_workspace.is_safe_basename(rel_folder) or rel_folder.startswith(".")))
                or any(not name or name in {".", ".."} or Path(name).name != name
                       for name in data["files"])):
            raise ValueError()
        return data
    except (KeyError, OSError, TypeError, ValueError):
        raise HTTPException(404, "回收站记录不存在或已损坏") from None


def trash_list(root: Path) -> list[dict]:
    rows = []
    for path in (root / ".mollibrary" / "trash").glob("*/record.json"):
        try:
            rows.append(record(root, path.parent.name))
        except HTTPException:
            LOG.warning("Unreadable trash record %s", path.parent.name)
    return sorted(rows, key=lambda r: r["deleted_at"], reverse=True)


@contextmanager
def _move_batch(pairs):
    # Preflight the entire batch. Exclusive links also protect against a
    # destination appearing between the conflict check and publication.
    for src, dest in pairs:
        if src.is_symlink() or not src.is_file():
            raise HTTPException(409, f"文件不可用：{src.name}")
        if os.path.lexists(dest):
            raise HTTPException(409, f"已有同名文件，未覆盖：{dest.name}")
    moved = []
    try:
        for src, dest in pairs:
            os.link(src, dest)
            moved.append((src, dest))
            src.unlink()
        yield
    except Exception:
        for src, dest in reversed(moved):
            if not os.path.lexists(src):
                os.link(dest, src)
            if src.samefile(dest):
                dest.unlink()
        raise


def recycle(book: Path, paths: list[Path], update_versions, *, root: Path | None = None) -> dict:
    books_root = (root or book.parent).resolve()
    rel_folder = book_workspace.relative_folder(books_root, book)
    key = uuid4().hex
    folder = _folder(books_root, key)
    files = folder / "files"
    paths = list(dict.fromkeys([book, *paths]))
    data: dict[str, object] = {
        "id": key, "name": book.name, "deleted_at": time.time(),
        "size": sum(p.stat().st_size for p in paths), "files": [p.name for p in paths],
    }
    if rel_folder:
        data["folder"] = rel_folder
    files.mkdir(parents=True)
    try:
        atomic_write_text(folder / "record.json", json.dumps(data, ensure_ascii=False))
        with _move_batch([(p, files / p.name) for p in paths]):
            update_versions(key)
    except Exception:
        if not any(files.iterdir()):
            shutil.rmtree(folder)
        raise
    if rel_folder and book.parent.is_dir():
        try:
            if not any(book.parent.iterdir()):
                book.parent.rmdir()
        except OSError:
            pass
    return data


def restore(root: Path, key: str, update_versions) -> dict:
    item = record(root, key)
    folder = _folder(root, key)
    rel_folder = str(item.get("folder") or "")
    dest_dir = (root / rel_folder) if rel_folder else root
    created = bool(rel_folder) and not dest_dir.exists()
    if rel_folder:
        dest_dir.mkdir(exist_ok=True)
    try:
        with _move_batch([(folder / "files" / name, dest_dir / name) for name in item["files"]]):
            update_versions(key)
    except Exception:
        if created and dest_dir.is_dir():
            try:
                if not any(dest_dir.iterdir()):
                    dest_dir.rmdir()
            except OSError:
                pass
        raise
    for name in item["files"]:
        book_workspace.hide_on_windows(dest_dir / name)
    shutil.rmtree(folder)
    return item


def purge(root: Path, key: str) -> None:
    record(root, key)
    shutil.rmtree(_folder(root, key))
