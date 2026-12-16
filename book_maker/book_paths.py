"""Shared lookup for the CLI, loaders and WebUI's per-book files."""

import os
import tempfile
from pathlib import Path

SOURCE_EXTENSIONS = frozenset({"epub", "txt", "srt"})


def same_stem_sources(book: Path) -> list[Path]:
    return [p for p in book.parent.iterdir()
            if p.stem == book.stem and p.suffix.lower()[1:] in SOURCE_EXTENSIONS
            and p.is_file()]


def _sidecar(book: Path, suffix: str, legacy_suffix: str) -> Path:
    # Use a distinct suffix as well as the full name. Otherwise a legacy file
    # for e.g. A.epub.txt could collide with the new sidecar for A.epub.
    path = book.with_name(f".{book.name}.{suffix}")
    legacy = book.with_name(f".{book.stem}.{legacy_suffix}")
    if not path.exists() and legacy.is_file() and same_stem_sources(book) == [book]:
        return legacy
    return path


def bin_path_for(book: str | Path) -> Path:
    return _sidecar(Path(book), "progress.bin", "temp.bin")


def glossary_path_for(book: str | Path) -> Path:
    return _sidecar(Path(book), "glossary.json", "terms.json")


def separate_legacy_files(book: Path, *, owner: Path | None) -> None:
    """Before a second import or a deletion, prevent old files changing owners.

    Only move a uniquely owned legacy file to a free destination. Leave
    ambiguous data in a separate recovery directory, never overwrite it.
    """
    recovery = None
    for old, new in (("temp.bin", "progress.bin"), ("temp.bin.bak", "progress.bin.bak"),
                     ("terms.json", "glossary.json")):
        legacy = book.with_name(f".{book.stem}.{old}")
        if not legacy.is_file():
            continue
        dest = owner.with_name(f".{owner.name}.{new}") if owner else None
        if dest is None or dest.exists():
            if recovery is None:
                recovery = Path(tempfile.mkdtemp(dir=book.parent, prefix=".legacy-recovery-"))
            dest = recovery / legacy.name
        # This can race an independent CLI writer. Do not replace its file.
        os.link(legacy, dest)
        legacy.unlink()
