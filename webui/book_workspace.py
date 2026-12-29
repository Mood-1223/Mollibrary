"""Object-oriented per-book workspace storage inside BOOKS_DIR.

Each book owns a clean, short subdirectory under ``BOOKS_DIR`` (e.g.
``BOOKS_DIR/ノルウェイの森 (村上 春樹)/``) holding its source file, bilingual
editions, Japanese ruby editions, layout snapshots, Kindle exports and hidden
sidecar caches.

Backward compatibility:
* Legacy flat files directly under ``BOOKS_DIR`` remain fully discoverable and
  usable without mandatory migration.
* External APIs continue to identify files by basename ``name``; this module
  resolves each basename strictly within ``BOOKS_DIR`` (root or 1-level book
  folders), blocking path traversal and symlinks.
"""

from __future__ import annotations

import ctypes
import hashlib
import os
import re
import sys
from pathlib import Path
from typing import Callable, Iterable

from book_maker.bilingual_outputs import classify_bilingual_output
from book_maker.book_paths import SOURCE_EXTENSIONS

_IS_WINDOWS = sys.platform.startswith("win")
_WIN_HIDDEN_ATTR = 0x02

_NOISE_PARENS_RE = re.compile(
    r"\s*\((?:[^()]*?(?:z-library|z-lib|1lib|libgen|anna'?s\s+archive)[^()]*)\)",
    re.IGNORECASE,
)
_INVALID_DIR_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_WS_RE = re.compile(r"\s+")
_WIN_RESERVED = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})
_MAX_FOLDER_LEN = 40

# Dot-prefixed sidecar patterns belonging to a source book.
_SIDECAR_SUFFIXES = (
    ".progress.bin",
    ".progress.bin.bak",
    ".resume.json",
    ".glossary.json",
    ".temp.bin",
    ".temp.bin.bak",
    ".terms.json",
)


def is_safe_basename(name: str) -> bool:
    if not name or name in {".", ".."}:
        return False
    if "/" in name or "\\" in name:
        return False
    return Path(name).name == name


def is_workspace_dir(root: Path, candidate: Path) -> bool:
    """Return True if ``candidate`` is a direct, non-hidden book folder in ``root``."""
    try:
        root_res = root.resolve()
        cand_res = candidate.resolve()
    except OSError:
        return False
    if candidate.is_symlink() or not candidate.is_dir():
        return False
    if candidate.name.startswith("."):
        return False
    return cand_res.parent == root_res


def is_library_path(root: Path, path: Path) -> bool:
    """Return True if ``path`` lies at ``root`` or 1 level deep in a workspace dir."""
    try:
        root_res = root.resolve()
        parent_res = path.parent.resolve()
    except OSError:
        return False
    if parent_res == root_res:
        return True
    return parent_res.parent == root_res and not parent_res.name.startswith(".") and not path.parent.is_symlink()


def relative_folder(root: Path, path: Path) -> str:
    """Return the workspace folder name for ``path``, or '' if directly in ``root``."""
    try:
        root_res = root.resolve()
        parent_res = path.parent.resolve()
    except OSError:
        return ""
    if parent_res == root_res:
        return ""
    if parent_res.parent == root_res:
        return parent_res.name
    return ""


def hide_on_windows(path: Path) -> None:
    """Mark dot-prefixed cache files hidden in Windows File Explorer."""
    if not _IS_WINDOWS or not path.name.startswith(".") or not path.exists():
        return
    try:
        attrs = ctypes.windll.kernel32.GetFileAttributesW(str(path))
        if attrs != -1 and not (attrs & _WIN_HIDDEN_ATTR):
            ctypes.windll.kernel32.SetFileAttributesW(str(path), attrs | _WIN_HIDDEN_ATTR)
    except Exception:
        pass


def clean_folder_name(stem: str) -> str:
    """Build a short, readable, Windows-safe directory name from a book stem."""
    cleaned = _NOISE_PARENS_RE.sub("", stem or "")
    cleaned = _INVALID_DIR_CHARS_RE.sub(" ", cleaned)
    cleaned = _WS_RE.sub(" ", cleaned).strip(" .")
    if len(cleaned) > _MAX_FOLDER_LEN:
        cut = cleaned[:_MAX_FOLDER_LEN]
        # Prefer trimming at a word/parenthesis boundary when available.
        if " " in cut and cut.rfind(" ") >= _MAX_FOLDER_LEN // 2:
            cut = cut[:cut.rfind(" ")]
        cleaned = cut.strip(" .(-_[")
        # Close unbalanced opening parenthesis left by truncation.
        if cleaned.count("(") > cleaned.count(")"):
            cleaned = cleaned.rsplit("(", 1)[0].strip(" .")
    if not cleaned or cleaned.startswith(".") or cleaned.upper() in _WIN_RESERVED:
        digest = hashlib.sha1((stem or "book").encode("utf-8", errors="ignore")).hexdigest()[:8]
        cleaned = f"book-{digest}"
    return cleaned


def iter_workspace_dirs(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    dirs = []
    for entry in root.iterdir():
        if is_workspace_dir(root, entry):
            dirs.append(entry)
    dirs.sort(key=lambda p: p.name.casefold())
    return dirs


def iter_library_files(root: Path) -> list[Path]:
    """Return all regular, non-symlink files at ``root`` and in 1-level book folders."""
    if not root.is_dir():
        return []
    files: list[Path] = []
    for entry in root.iterdir():
        if entry.is_symlink():
            continue
        if entry.is_file():
            files.append(entry)
        elif is_workspace_dir(root, entry):
            for child in entry.iterdir():
                if not child.is_symlink() and child.is_file():
                    files.append(child)
    return files


def iter_source_books(root: Path, supported_ext: Iterable[str] = SOURCE_EXTENSIONS) -> list[Path]:
    exts = {e.lower().lstrip(".") for e in supported_ext}
    return [
        p for p in iter_library_files(root)
        if not p.name.startswith(".")
        and p.suffix.lower().lstrip(".") in exts
        and classify_bilingual_output(p.name) is None
    ]


def find_file(root: Path, name: str) -> Path | None:
    """Locate an existing non-symlink file named ``name`` in a workspace dir or ``root``."""
    if not is_safe_basename(name) or not root.is_dir():
        return None
    for folder in iter_workspace_dirs(root):
        cand = folder / name
        if not cand.is_symlink() and cand.is_file():
            return cand.resolve()
    direct = root / name
    if not direct.is_symlink() and direct.is_file():
        return direct.resolve()
    return None


def _stem_owner_dir(root: Path, src_stem: str) -> Path | None:
    """Find the directory that already holds a book or output for ``src_stem``."""
    for src in iter_source_books(root):
        if src.stem == src_stem:
            return src.parent.resolve()
    for folder in iter_workspace_dirs(root):
        for child in folder.iterdir():
            if child.is_symlink() or not child.is_file():
                continue
            classified = classify_bilingual_output(child.name)
            if classified is not None and classified["src_stem"] == src_stem:
                return folder.resolve()
    return None


def resolve_library_path(root: Path, name: str) -> Path:
    """Resolve ``name`` strictly inside ``root`` (or its book workspace folder).

    1. Existing file in any book folder or root -> its resolved path.
    2. Non-existent bilingual output -> alongside its owning source book if found.
    3. Otherwise -> ``(root / name).resolve()``.
    """
    if not is_safe_basename(name):
        raise ValueError("Invalid book filename")
    existing = find_file(root, name)
    if existing is not None:
        return existing
    classified = classify_bilingual_output(name)
    if classified is not None:
        owner_dir = _stem_owner_dir(root, str(classified["src_stem"]))
        if owner_dir is not None:
            return (owner_dir / name).resolve()
    root_res = root.resolve()
    target = (root_res / name).resolve()
    if not target.is_relative_to(root_res):
        raise ValueError("Path escapes library root")
    return target


def _folder_belongs_to_stem(folder: Path, stem: str) -> bool:
    """Return True if ``folder`` is empty or only holds files for ``stem``."""
    entries = [p for p in folder.iterdir() if not p.is_symlink() and p.is_file()]
    if not entries:
        return True
    for p in entries:
        if p.name.startswith("."):
            continue
        classified = classify_bilingual_output(p.name)
        owner_stem = str(classified["src_stem"]) if classified is not None else p.stem
        if owner_stem != stem:
            return False
    return True


def allocate_folder(root: Path, stem: str) -> Path:
    """Pick (without overwriting another book) a workspace folder for ``stem``."""
    existing = _stem_owner_dir(root, stem)
    if existing is not None and existing != root.resolve():
        return existing
    base = clean_folder_name(stem)
    candidate = root / base
    if not candidate.exists():
        return candidate
    if is_workspace_dir(root, candidate) and _folder_belongs_to_stem(candidate, stem):
        return candidate
    digest = hashlib.sha1(stem.encode("utf-8", errors="ignore")).hexdigest()[:6]
    candidate = root / f"{base[:max(1, _MAX_FOLDER_LEN - 7)].rstrip(' .')}-{digest}"
    index = 1
    while candidate.exists() and not (
        is_workspace_dir(root, candidate) and _folder_belongs_to_stem(candidate, stem)
    ):
        index += 1
        candidate = root / f"{base[:max(1, _MAX_FOLDER_LEN - 10)].rstrip(' .')}-{digest}-{index}"
    return candidate


def allocate_upload_path(root: Path, name: str) -> tuple[Path, bool]:
    """Choose the target path for a newly uploaded book or bilingual EPUB.

    Returns ``(dest_path, created_folder)``. If a same-stem sibling already
    exists (even in legacy flat root), place the upload alongside that sibling;
    otherwise allocate a dedicated per-book workspace folder.
    """
    if not is_safe_basename(name):
        raise ValueError("Invalid upload filename")
    classified = classify_bilingual_output(name)
    stem = str(classified["src_stem"]) if classified is not None else Path(name).stem
    existing_dir = _stem_owner_dir(root, stem)
    if existing_dir is not None:
        return existing_dir / name, False
    folder = allocate_folder(root, stem)
    created = not folder.exists()
    folder.mkdir(exist_ok=True)
    return folder / name, created


def _sidecar_stem_match(dot_name: str, stems: set[str], full_names: set[str]) -> str | None:
    """Match a dot-prefixed sidecar file to its owning source stem."""
    if not dot_name.startswith("."):
        return None
    body = dot_name[1:]
    for suffix in _SIDECAR_SUFFIXES:
        if not body.endswith(suffix):
            continue
        prefix = body[:-len(suffix)]
        if prefix in full_names:
            return Path(prefix).stem
        if prefix in stems:
            return prefix
    return None


def _move_file_safe(src: Path, dest: Path) -> None:
    if src.resolve() == dest.resolve():
        return
    if os.path.lexists(dest):
        raise FileExistsError(f"Destination already exists: {dest.name}")
    os.link(src, dest)
    src.unlink()
    hide_on_windows(dest)


def organize_library(
    root: Path,
    *,
    is_busy: Callable[[Path], bool] | None = None,
    supported_ext: Iterable[str] = SOURCE_EXTENSIONS,
) -> dict[str, object]:
    """Move legacy flat files at ``root`` into per-book workspace folders.

    Groups every loose source book with all its bilingual outputs, exports, and
    sidecars (checkpoints, glossaries, resume state). Orphan outputs without a
    source book are also grouped cleanly by ``src_stem``. Busy books are skipped
    without error.
    """
    exts = {e.lower().lstrip(".") for e in supported_ext}
    root_files = [p for p in root.iterdir() if not p.is_symlink() and p.is_file()]
    if not root_files:
        return {"ok": True, "moved_books": 0, "moved_files": 0, "skipped": [], "folders": []}

    groups: dict[str, list[Path]] = {}
    source_full_names: set[str] = set()
    source_stems: set[str] = set()

    # Pass 1: loose source books
    for p in root_files:
        if p.name.startswith("."):
            continue
        if p.suffix.lower().lstrip(".") in exts and classify_bilingual_output(p.name) is None:
            groups.setdefault(p.stem, []).append(p)
            source_full_names.add(p.name)
            source_stems.add(p.stem)

    # Pass 2: loose bilingual/study/layout/converted outputs (including orphans and interrupted .tmp)
    for p in root_files:
        if p.name.startswith("."):
            continue
        candidate_name = p.name[:-4] if p.name.lower().endswith(".tmp") else p.name
        classified = classify_bilingual_output(candidate_name)
        if classified is not None:
            groups.setdefault(str(classified["src_stem"]), []).append(p)

    # Pass 3: loose dot-prefixed sidecars (.progress.bin, .temp.bin, .bak, .glossary.json, .resume.json)
    all_stems = set(groups.keys()) | source_stems
    for p in root_files:
        owner = _sidecar_stem_match(p.name, all_stems, source_full_names)
        if owner is not None:
            groups.setdefault(owner, []).append(p)

    moved_books = 0
    moved_files = 0
    skipped: list[str] = []
    folders: list[str] = []

    for stem, files in sorted(groups.items(), key=lambda kv: kv[0].casefold()):
        if is_busy is not None and any(is_busy(p) for p in files):
            skipped.append(stem)
            continue
        folder = allocate_folder(root, stem)
        folder.mkdir(exist_ok=True)
        # Preflight collisions for the whole group before moving any file.
        if any(os.path.lexists(folder / p.name) for p in files):
            skipped.append(stem)
            continue
        moved_here: list[tuple[Path, Path]] = []
        try:
            for src in files:
                dest = folder / src.name
                _move_file_safe(src, dest)
                moved_here.append((src, dest))
        except OSError:
            for src, dest in reversed(moved_here):
                if dest.exists() and not os.path.lexists(src):
                    try:
                        os.link(dest, src)
                        dest.unlink()
                    except OSError:
                        pass
            skipped.append(stem)
            continue
        moved_books += 1
        moved_files += len(moved_here)
        folders.append(folder.name)

    return {
        "ok": True,
        "moved_books": moved_books,
        "moved_files": moved_files,
        "skipped": skipped,
        "folders": folders,
    }


def count_loose_files(root: Path, supported_ext: Iterable[str] = SOURCE_EXTENSIONS) -> int:
    """Count legacy flat book/output files still sitting directly in ``root``."""
    if not root.is_dir():
        return 0
    exts = {e.lower().lstrip(".") for e in supported_ext}
    count = 0
    for p in root.iterdir():
        if p.is_symlink() or not p.is_file() or p.name.startswith("."):
            continue
        if classify_bilingual_output(p.name) is not None or p.suffix.lower().lstrip(".") in exts:
            count += 1
    return count
