"""EPUB checkpoint schema, integrity verification, backup, and atomic persistence.

Provides:
- Enhanced V2 container schema with segmenter version, task config fingerprint,
  EPUB document fingerprint, per-entry source hashes / segment spans, and SHA-256
  payload checksum;
- Full backward compatibility for reading legacy bare-list checkpoints
  (``list[str | v1/v2 dict]``);
- Strict corruption detection (truncated/bad pickle, empty file, invalid root or
  entry schema, checksum mismatch) without silent zeroing or data loss;
- Timestamped ``.bak`` backups, single-generation rolling ``.progress.bin.bak``
  backups, ``flush()`` + ``os.fsync()``, and Windows ``os.replace`` retry;
- Safe migration commit protocol: backup -> write tmp -> verify -> commit ->
  rollback on failure.
"""

from __future__ import annotations

import hashlib
import json
import os
import pickle
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

CHECKPOINT_MAGIC = "mollibrary.epub.checkpoint"
CHECKPOINT_SCHEMA_VERSION = 2
SEGMENTER_VERSION = "v2.balanced-dp"


class CheckpointError(Exception):
    """Base error for checkpoint loading, validation, and persistence."""


class CheckpointNotFoundError(CheckpointError, FileNotFoundError):
    """Raised when ``--resume`` is requested but no checkpoint file exists."""


class CheckpointCorruptedError(CheckpointError):
    """Raised when a checkpoint file exists but is truncated, unreadable, or invalid."""

    def __init__(
        self,
        bin_path: str | Path,
        reason: str,
        backup_path: Optional[Path] = None,
    ) -> None:
        self.bin_path = Path(bin_path)
        self.reason = str(reason)
        self.backup_path = Path(backup_path) if backup_path is not None else None
        msg = f"Corrupted checkpoint '{self.bin_path}': {self.reason}"
        if self.backup_path is not None:
            msg += f" (original preserved; backup saved to '{self.backup_path}')"
        super().__init__(msg)


class CheckpointIncompatibleError(CheckpointError):
    """Raised/recorded when a valid checkpoint does not match the current task."""

    def __init__(
        self,
        bin_path: str | Path,
        reasons: list[str],
        backup_path: Optional[Path] = None,
    ) -> None:
        self.bin_path = Path(bin_path)
        self.reasons = list(reasons)
        self.backup_path = Path(backup_path) if backup_path is not None else None
        msg = f"Incompatible checkpoint '{self.bin_path}': {'; '.join(self.reasons)}"
        if self.backup_path is not None:
            msg += f" (backed up to '{self.backup_path}')"
        super().__init__(msg)


@dataclass
class LoadedCheckpoint:
    """Result of loading and structurally validating a checkpoint file."""

    format: str  # "v2_container" | "legacy_list"
    entries: list[Any]
    header: Optional[dict[str, Any]]
    schema_version: int


def compute_source_hash(text: str) -> str:
    """Stable SHA-256 hex digest of normalized paragraph source text."""
    normalized = (text or "").strip()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def compute_segment_spans(
    source_text: str, segments: list[str]
) -> Optional[list[tuple[int, int]]]:
    """Locate each segment's exact ``(start, end)`` span in ``source_text``.

    Returns ``None`` if segments do not cleanly partition all non-whitespace
    characters of ``source_text`` in order.
    """
    raw = source_text or ""
    if not segments:
        return None
    spans: list[tuple[int, int]] = []
    pos = 0
    raw_len = len(raw)
    for seg in segments:
        if not isinstance(seg, str):
            return None
        target = seg.strip()
        if not target:
            return None
        while pos < raw_len and raw[pos].isspace():
            pos += 1
        if not raw.startswith(target, pos):
            return None
        spans.append((pos, pos + len(target)))
        pos += len(target)
    if raw[pos:].strip():
        return None
    return spans


def _norm_csv(value: Any) -> str:
    if not value:
        return ""
    parts = [part.strip() for part in str(value).split(",") if part.strip()]
    return ",".join(parts)


def build_config_fingerprint(
    *,
    model: str,
    language: str,
    source_language: Optional[str],
    max_segment_chars: int,
    segmenter_version: str = SEGMENTER_VERSION,
    translation_profile: str = "standard",
    translate_tags: str = "p",
    exclude_translate_tags: str = "sup",
    only_filelist: str = "",
    exclude_filelist: str = "",
    allow_navigable_strings: bool = False,
    single_translate: bool = False,
    single_sentence: bool = False,
) -> dict[str, Any]:
    """Build a canonical task configuration fingerprint for resume validation."""
    src_lang = (source_language or "").strip() or None
    if src_lang and src_lang.lower() == "auto":
        src_lang = None
    fingerprint = {
        "model": str(model or ""),
        "language": str(language or ""),
        "source_language": src_lang,
        "max_segment_chars": max(0, int(max_segment_chars or 0)),
        "segmenter_version": str(segmenter_version or SEGMENTER_VERSION),
        "translation_profile": str(translation_profile or "standard"),
        "translate_tags": _norm_csv(translate_tags) or "p",
        "exclude_translate_tags": _norm_csv(exclude_translate_tags),
        "only_filelist": _norm_csv(only_filelist),
        "exclude_filelist": _norm_csv(exclude_filelist),
        "allow_navigable_strings": bool(allow_navigable_strings),
        "single_translate": bool(single_translate),
    }
    # Omit the default False value so existing checkpoints keep their exact
    # fingerprint; True is explicit and cannot resume under a different splitter.
    if single_sentence:
        fingerprint["single_sentence"] = True
    return fingerprint


def diff_config_fingerprints(
    saved: dict[str, Any], current: dict[str, Any]
) -> list[str]:
    """Return human-readable differences between two config fingerprints."""
    diffs: list[str] = []
    keys = sorted(set(saved.keys()) | set(current.keys()))
    for key in keys:
        old_val = saved.get(key)
        new_val = current.get(key)
        if old_val != new_val:
            diffs.append(f"{key}: {old_val!r} -> {new_val!r}")
    return diffs


def compute_epub_document_fingerprint(
    epub_path: str | Path, origin_book: Any = None
) -> dict[str, Any]:
    """Compute a deterministic EPUB content fingerprint independent of ZIP timestamps."""
    path = Path(epub_path)
    doc_hasher = hashlib.sha256()
    doc_count = 0
    if origin_book is not None:
        try:
            from ebooklib import ITEM_DOCUMENT

            for item in origin_book.get_items_of_type(ITEM_DOCUMENT):
                name_bytes = str(getattr(item, "file_name", "") or "").encode("utf-8")
                content = getattr(item, "content", b"") or b""
                if isinstance(content, str):
                    content = content.encode("utf-8")
                doc_hasher.update(name_bytes)
                doc_hasher.update(b"\x00")
                doc_hasher.update(hashlib.sha256(content).digest())
                doc_count += 1
        except Exception:
            doc_count = 0
    return {
        "file_name": path.name,
        "document_count": doc_count,
        "documents_sha256": doc_hasher.hexdigest() if doc_count > 0 else "",
    }


def compute_container_checksum(container: dict[str, Any]) -> str:
    """Compute a deterministic SHA-256 checksum over the canonical V2 container payload.

    Uses canonical sorted JSON rather than ``pickle.dumps`` so object identity /
    pickle memoization differences across save/load round-trips never alter the
    digest.
    """
    replayed = container.get("replayed_source_hashes")
    if replayed is None:
        replayed = {}
    elif not isinstance(replayed, dict):
        raise TypeError(
            f"replayed_source_hashes must be a dict, got {type(replayed).__name__}"
        )
    canonical = {
        "schema_version": container.get("schema_version"),
        "segmenter_version": container.get("segmenter_version"),
        "config_fingerprint": container.get("config_fingerprint"),
        "epub_fingerprint": container.get("epub_fingerprint"),
        "entries": container.get("entries"),
        "replayed_source_hashes": {str(k): v for k, v in replayed.items()},
    }
    encoded = json.dumps(
        canonical,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_v2_container(
    entries: list[Any],
    *,
    config_fingerprint: dict[str, Any],
    epub_fingerprint: Optional[dict[str, Any]] = None,
    replayed_source_hashes: Optional[dict[int, str]] = None,
) -> dict[str, Any]:
    """Construct a checksummed V2 checkpoint container."""
    container: dict[str, Any] = {
        "magic": CHECKPOINT_MAGIC,
        "schema_version": CHECKPOINT_SCHEMA_VERSION,
        "segmenter_version": config_fingerprint.get("segmenter_version", SEGMENTER_VERSION),
        "saved_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "config_fingerprint": dict(config_fingerprint),
        "epub_fingerprint": dict(epub_fingerprint or {}),
        "entries": entries,
        "entry_count": len(entries),
        "replayed_source_hashes": dict(replayed_source_hashes or {}),
    }
    container["checksum"] = compute_container_checksum(container)
    return container


def validate_entry(entry: Any, idx: int, bin_path: Path) -> None:
    """Validate structural integrity of a single checkpoint entry."""
    if isinstance(entry, str):
        return
    if not isinstance(entry, dict):
        raise CheckpointCorruptedError(
            bin_path,
            f"entry[{idx}] has invalid type {type(entry).__name__} (expected dict or str)",
        )
    version = entry.get("version")
    if version not in (1, 2):
        raise CheckpointCorruptedError(
            bin_path, f"entry[{idx}] has unsupported version {version!r}"
        )
    source_segments = entry.get("source_segments")
    translations = entry.get("translations")
    if (
        not isinstance(source_segments, list)
        or not source_segments
        or not all(isinstance(s, str) for s in source_segments)
    ):
        raise CheckpointCorruptedError(
            bin_path, f"entry[{idx}] has invalid or empty source_segments"
        )
    if (
        not isinstance(translations, list)
        or len(translations) != len(source_segments)
        or not all(isinstance(t, str) for t in translations)
    ):
        raise CheckpointCorruptedError(
            bin_path, f"entry[{idx}] translations count/type does not match source_segments"
        )
    source_hash = entry.get("source_hash")
    if source_hash is not None and (not isinstance(source_hash, str) or not source_hash.strip()):
        raise CheckpointCorruptedError(
            bin_path, f"entry[{idx}] has invalid source_hash"
        )
    segment_spans = entry.get("segment_spans")
    if segment_spans is not None:
        if not isinstance(segment_spans, list) or len(segment_spans) != len(source_segments):
            raise CheckpointCorruptedError(
                bin_path, f"entry[{idx}] has invalid segment_spans length/type"
            )
        for span in segment_spans:
            if (
                not isinstance(span, (tuple, list))
                or len(span) != 2
                or not isinstance(span[0], int)
                or not isinstance(span[1], int)
                or span[0] < 0
                or span[1] < span[0]
            ):
                raise CheckpointCorruptedError(
                    bin_path, f"entry[{idx}] contains malformed span {span!r}"
                )
    paragraph_index = entry.get("paragraph_index")
    if paragraph_index is not None and (
        not isinstance(paragraph_index, int) or isinstance(paragraph_index, bool) or paragraph_index < 0
    ):
        raise CheckpointCorruptedError(
            bin_path, f"entry[{idx}] has invalid paragraph_index {paragraph_index!r}"
        )
    item_file = entry.get("item_file")
    if item_file is not None and not isinstance(item_file, str):
        raise CheckpointCorruptedError(
            bin_path, f"entry[{idx}] has invalid item_file {item_file!r}"
        )


def validate_raw_checkpoint(raw: Any, bin_path: Path) -> LoadedCheckpoint:
    """Validate deserialized pickle payload and normalize to ``LoadedCheckpoint``."""
    if isinstance(raw, list):
        for idx, entry in enumerate(raw):
            validate_entry(entry, idx, bin_path)
        return LoadedCheckpoint(
            format="legacy_list",
            entries=raw,
            header=None,
            schema_version=1,
        )

    if isinstance(raw, dict) and raw.get("magic") == CHECKPOINT_MAGIC:
        schema_version = raw.get("schema_version")
        if schema_version != CHECKPOINT_SCHEMA_VERSION:
            raise CheckpointCorruptedError(
                bin_path,
                f"unsupported checkpoint schema_version {schema_version!r}",
            )
        entries = raw.get("entries")
        if not isinstance(entries, list):
            raise CheckpointCorruptedError(
                bin_path, "checkpoint container 'entries' is not a list"
            )
        if raw.get("entry_count") != len(entries):
            raise CheckpointCorruptedError(
                bin_path,
                f"entry_count mismatch ({raw.get('entry_count')!r} != {len(entries)})",
            )
        cfg = raw.get("config_fingerprint")
        if not isinstance(cfg, dict):
            raise CheckpointCorruptedError(
                bin_path, "checkpoint container missing valid config_fingerprint"
            )
        replayed = raw.get("replayed_source_hashes")
        if replayed is not None and not isinstance(replayed, dict):
            raise CheckpointCorruptedError(
                bin_path,
                f"checkpoint container 'replayed_source_hashes' must be a dict, got {type(replayed).__name__}",
            )
        epub_fp = raw.get("epub_fingerprint")
        if epub_fp is not None and not isinstance(epub_fp, dict):
            raise CheckpointCorruptedError(
                bin_path,
                f"checkpoint container 'epub_fingerprint' must be a dict, got {type(epub_fp).__name__}",
            )
        try:
            expected_checksum = compute_container_checksum(raw)
        except (TypeError, AttributeError, ValueError, OverflowError, RecursionError) as exc:
            raise CheckpointCorruptedError(
                bin_path,
                f"unserializable checkpoint payload ({type(exc).__name__}: {exc})",
            ) from exc
        if raw.get("checksum") != expected_checksum:
            raise CheckpointCorruptedError(
                bin_path, "checkpoint payload checksum mismatch"
            )
        for idx, entry in enumerate(entries):
            validate_entry(entry, idx, bin_path)
        header = {k: v for k, v in raw.items() if k != "entries"}
        return LoadedCheckpoint(
            format="v2_container",
            entries=entries,
            header=header,
            schema_version=CHECKPOINT_SCHEMA_VERSION,
        )

    raise CheckpointCorruptedError(
        bin_path,
        f"unexpected checkpoint root format: {type(raw).__name__}",
    )


def load_checkpoint(bin_path: str | Path) -> LoadedCheckpoint:
    """Load and validate an EPUB checkpoint file without modifying it."""
    path = Path(bin_path)
    if not path.exists():
        raise CheckpointNotFoundError(f"Resume checkpoint not found: {path}")
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise CheckpointCorruptedError(path, f"read error: {exc}") from exc
    if not data:
        raise CheckpointCorruptedError(path, "checkpoint file is empty (0 bytes)")
    try:
        raw = pickle.loads(data)
    except Exception as exc:
        raise CheckpointCorruptedError(
            path, f"invalid pickle ({type(exc).__name__}: {exc})"
        ) from exc
    return validate_raw_checkpoint(raw, path)


def inspect_checkpoint(bin_path: str | Path) -> dict[str, Any]:
    """Non-raising checkpoint probe for WebUI status checks and pre-commit verification."""
    path = Path(bin_path)
    if not path.exists():
        return {
            "status": "missing",
            "count": None,
            "format": None,
            "schema_version": None,
            "segmenter_version": None,
            "config_fingerprint": None,
            "error": None,
        }
    try:
        loaded = load_checkpoint(path)
    except CheckpointCorruptedError as exc:
        return {
            "status": "corrupted",
            "count": None,
            "format": None,
            "schema_version": None,
            "segmenter_version": None,
            "config_fingerprint": None,
            "error": exc.reason,
        }
    header = loaded.header or {}
    return {
        "status": "ok",
        "count": len(loaded.entries),
        "format": loaded.format,
        "schema_version": loaded.schema_version,
        "segmenter_version": header.get("segmenter_version"),
        "config_fingerprint": header.get("config_fingerprint"),
        "error": None,
    }


def atomic_replace_with_retry(
    src: Path,
    dst: Path,
    *,
    max_attempts: int = 8,
    base_delay: float = 0.05,
) -> None:
    """Atomically replace ``dst`` with ``src``, retrying transient Windows sharing errors."""
    last_exc: Optional[OSError] = None
    for attempt in range(max_attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError as exc:
            last_exc = exc
        except OSError as exc:
            # Windows sharing/lock violation (ERROR_ACCESS_DENIED=5, ERROR_SHARING_VIOLATION=32)
            if getattr(exc, "winerror", None) in (5, 32):
                last_exc = exc
            else:
                raise
        if attempt < max_attempts - 1:
            time.sleep(min(base_delay * (2**attempt), 0.5))
    assert last_exc is not None
    raise last_exc


def atomic_write_bytes(
    target: Path, data: bytes, *, tmp_suffix: str = ".tmp"
) -> None:
    """Write ``data`` to a sibling temp file with ``flush`` + ``fsync`` then replace."""
    target = Path(target)
    temporary = target.with_name(target.name + tmp_suffix)
    try:
        with temporary.open("wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        atomic_replace_with_retry(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def atomic_write_text(
    target: Path, text: str, *, encoding: str = "utf-8"
) -> None:
    """Atomically write UTF-8 text with ``fsync`` and Windows replace retry."""
    atomic_write_bytes(target, text.encode(encoding))


def rolling_backup_path(checkpoint: str | Path) -> Path:
    """Single-generation rolling backup sibling path (``.<name>.progress.bin.bak``)."""
    cp = Path(checkpoint)
    return cp.with_name(cp.name + ".bak")


def create_timestamped_backup(
    src: str | Path,
    *,
    tag: str = "",
    now: Optional[datetime] = None,
) -> Path:
    """Copy ``src`` verbatim to a unique timestamped ``.bak`` file without modifying ``src``.

    Naming:
    - ``<src.name>.<YYYYMMDD-HHMMSS>.bak`` (when ``tag`` is empty)
    - ``<src.name>.<tag>.<YYYYMMDD-HHMMSS>.bak`` (when ``tag`` is set)
    If that path already exists, appends ``.1``, ``.2``, ... before ``.bak``.
    """
    source = Path(src)
    data = source.read_bytes()
    ts = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    prefix = f"{source.name}.{tag}.{ts}" if tag else f"{source.name}.{ts}"
    candidate = source.with_name(f"{prefix}.bak")
    seq = 1
    while candidate.exists():
        candidate = source.with_name(f"{prefix}.{seq}.bak")
        seq += 1
    atomic_write_bytes(candidate, data, tmp_suffix=".bak.tmp")
    if candidate.stat().st_size != len(data):
        raise CheckpointError(
            f"Backup size verification failed for '{candidate}'"
        )
    return candidate


def save_checkpoint_safely(
    checkpoint: str | Path,
    entries: list[Any],
    *,
    config_fingerprint: dict[str, Any],
    epub_fingerprint: Optional[dict[str, Any]] = None,
    replayed_source_hashes: Optional[dict[int, str]] = None,
) -> Optional[Path]:
    """Persist a V2 checkpoint following: backup -> write tmp -> verify -> commit -> rollback.

    Backup policy (automatic, stateless):
    - existing healthy V2 container  -> single-generation rolling ``.bak``;
    - existing legacy bare-list file -> timestamped ``pre-v2`` backup (migration);
    - existing corrupted file        -> timestamped ``corrupted`` backup, so the
      unreadable bytes are never silently destroyed by the new save.

    Returns the timestamped backup path when a legacy/corrupted checkpoint was
    migrated on this save, otherwise ``None``.
    """
    cp = Path(checkpoint)
    container = build_v2_container(
        entries,
        config_fingerprint=config_fingerprint,
        epub_fingerprint=epub_fingerprint,
        replayed_source_hashes=replayed_source_hashes,
    )
    payload = pickle.dumps(container, protocol=4)

    migration_bak: Optional[Path] = None
    restore_source: Optional[Path] = None

    # Step 1: Backup existing checkpoint before touching anything.
    if cp.is_file():
        try:
            existing_info = inspect_checkpoint(cp)
        except OSError as exc:
            raise CheckpointError(f"cannot read existing checkpoint: {exc}") from exc
        if existing_info["status"] == "ok":
            if existing_info["format"] == "v2_container":
                rbak = rolling_backup_path(cp)
                atomic_write_bytes(rbak, cp.read_bytes(), tmp_suffix=".bak.tmp")
                if restore_source is None:
                    restore_source = rbak
            else:
                migration_bak = create_timestamped_backup(cp, tag="pre-v2")
                restore_source = migration_bak
        else:
            migration_bak = create_timestamped_backup(cp, tag="corrupted")
            restore_source = migration_bak

    # Step 2: Write new payload to sibling .tmp with flush + fsync.
    temporary = cp.with_name(cp.name + ".tmp")
    try:
        with temporary.open("wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())

        # Step 3: Verify temporary file BEFORE committing.
        verified = inspect_checkpoint(temporary)
        if (
            verified["status"] != "ok"
            or verified["format"] != "v2_container"
            or verified["count"] != len(entries)
        ):
            raise CheckpointError(
                f"Pre-commit checkpoint verification failed: {verified.get('error') or verified}"
            )

        # Step 4: Commit via atomic replace with retry.
        try:
            atomic_replace_with_retry(temporary, cp)
        except Exception:
            # Step 5: Rollback if target was left missing or corrupted.
            if restore_source is not None and restore_source.is_file():
                current_state = inspect_checkpoint(cp)
                if current_state["status"] != "ok":
                    try:
                        atomic_write_bytes(cp, restore_source.read_bytes())
                    except Exception:
                        pass
            raise
    finally:
        temporary.unlink(missing_ok=True)

    return migration_bak
