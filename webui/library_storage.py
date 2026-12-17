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
from book_maker.epub_merge import _package

LOG = logging.getLogger(__name__)


def metadata(path: Path) -> dict:
    """Read only the EPUB package. Chapter text is loaded on demand."""
    info = {"title": path.stem, "author": "", "language": ""}
    if path.suffix.lower() == ".epub":
        try:
            with ZipFile(path) as z:
                _, package = _package(z)
                for key, field in (("title", "title"), ("author", "creator"), ("language", "language")):
                    value = package.findtext(f".//{{*}}metadata/{{*}}{field}")
                    if value and value.strip():
                        info[key] = value.strip()
        except (OSError, BadZipFile, KeyError, ValueError, RuntimeError, etree.XMLSyntaxError):
            pass  # Keep a broken book visible so it can still be removed.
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
                if old and not rebuild and old[0] == sig:
                    result[path.name] = json.loads(old[1])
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
        if (data["id"] != key or not isinstance(data["files"], list)
                or not isinstance(data["deleted_at"], (int, float)) or not isinstance(data["size"], int)
                or data["name"] not in data["files"] or (folder / "files").is_symlink()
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


def recycle(book: Path, paths: list[Path], update_versions) -> dict:
    key = uuid4().hex
    folder = _folder(book.parent, key)
    files = folder / "files"
    paths = list(dict.fromkeys([book, *paths]))
    data = {"id": key, "name": book.name, "deleted_at": time.time(),
            "size": sum(p.stat().st_size for p in paths), "files": [p.name for p in paths]}
    files.mkdir(parents=True)
    try:
        atomic_write_text(folder / "record.json", json.dumps(data, ensure_ascii=False))
        with _move_batch([(p, files / p.name) for p in paths]):
            update_versions(key)
    except Exception:
        if not any(files.iterdir()):
            shutil.rmtree(folder)
        raise
    return data


def restore(root: Path, key: str, update_versions) -> dict:
    item = record(root, key)
    folder = _folder(root, key)
    with _move_batch([(folder / "files" / name, root / name) for name in item["files"]]):
        update_versions(key)
    shutil.rmtree(folder)
    return item


def purge(root: Path, key: str) -> None:
    record(root, key)
    shutil.rmtree(_folder(root, key))
