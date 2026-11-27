"""Page-level OCR cache (DESIGN.md section 2 requirement #10 / section 3.2).

One JSON file per page under ``<workdir>/ocr_cache/page_{n:04d}.json``.  A
cache entry records *which* engine/dpi/lang/pdf produced the blocks, so a
parameter change (or a different file renamed to the same path) silently
invalidates without any explicit purge — that is requirement #10's "参数变了
自动失效".

Read/write rules (CONTRACT C · ocr_cache):

* ``get`` validates four things — engine, dpi, lang and ``pdf_sha256_prefix``.
  Any mismatch is a **miss but keeps the file** (the next ``put`` overwrites
  it); a *corrupt* file (bad JSON / missing fields) is a miss **and deleted**.
* A hit with **zero blocks** returns ``[]``, never ``None`` — the pipeline
  tests ``is not None`` for a hit, so ``None`` would re-recognize that page
  forever.
* Writes are atomic: ``*.tmp`` + ``os.replace`` (a crash mid-write cannot
  leave a half-written page that the next run would try to parse).

``TextBlock.bbox`` goes out as a JSON list and must come back as a tuple —
deserialization funnels it through ``models.TextBlock.parse_bbox`` (★ R2)
because cache files may be written by older/other code paths and can carry
lists, strings or garbage.  This module never touches the database (★ R14)
and never imports any network library (★ requirement #15).
"""

from __future__ import annotations

import json
import os
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional, Union

try:
    from . import models
except ImportError:  # 直接以脚本方式运行（python document_processing/ocr_cache.py）
    import models  # type: ignore[no-redef]

PathLike = Union[str, "os.PathLike[str]"]

#: 当前缓存文件格式版本（只用于人读诊断；加载端按字段宽容处理）
CACHE_FORMAT_VERSION = 1
_BLOCK_FIELDS = frozenset(models.TextBlock.__dataclass_fields__)


@dataclass
class CacheEntry:
    """One page's worth of raw OCR blocks plus the parameters that made them."""

    page_number: int
    engine: str
    dpi: int
    lang: str
    pdf_sha256_prefix: str          # 前 16 位，防止换了同名 PDF 复用脏缓存
    blocks: list[dict] = field(default_factory=list)
    created_at: float = 0.0

    def to_dict(self) -> dict:
        return {
            "cache_format": CACHE_FORMAT_VERSION,
            "page_number": int(self.page_number),
            "engine": str(self.engine),
            "dpi": int(self.dpi),
            "lang": str(self.lang),
            "pdf_sha256_prefix": str(self.pdf_sha256_prefix or ""),
            "created_at": float(self.created_at or time.time()),
            "blocks": list(self.blocks),
        }


def blocks_to_rows(blocks: "list[models.TextBlock]") -> list[dict]:
    """Serialize TextBlocks for the cache (``bbox`` tuple → JSON list)."""
    return [asdict(b) for b in blocks]


def row_to_block(row: dict) -> models.TextBlock:
    """Rebuild one TextBlock; raises ``KeyError``/``TypeError`` when the row
    is too damaged to trust (the caller treats that as a corrupt entry)."""
    known = {k: v for k, v in row.items() if k in _BLOCK_FIELDS}
    # 必备字段缺失 = 旧引擎/坏文件，宁可当损坏重识别，不要静默造半块
    for req in ("page_number", "block_id", "original_text"):
        if req not in known:
            raise KeyError(f"缓存块缺少字段 {req}")
    bbox = models.TextBlock.parse_bbox(known.get("bbox"))   # ★ R2：list/str/坏值全兜住
    conf = known.get("confidence")
    if conf is not None:
        try:
            conf = float(conf)
        except (TypeError, ValueError):
            conf = None
    page = int(known["page_number"])
    return models.TextBlock(
        page_number=page,
        block_id=str(known["block_id"]),
        original_text=str(known["original_text"]),
        bbox=bbox,
        confidence=conf,
        source_type=str(known.get("source_type") or "ocr"),
        ocr_engine=known.get("ocr_engine"),
        block_kind=str(known.get("block_kind") or "body"),
        order_index=int(known.get("order_index") or 0),
        lang_hint=known.get("lang_hint"),
    )


def entry_to_blocks(entry: CacheEntry) -> list[models.TextBlock]:
    return [row_to_block(r) for r in entry.blocks]


class OcrCache:
    """Filesystem-backed page cache.  Instance-level ``hits``/``misses``
    counters feed ``stats()``; nothing here is shared across instances."""

    def __init__(self, cache_dir: PathLike, *, pdf_sha256_prefix: str = "") -> None:
        self.cache_dir = Path(str(cache_dir)).expanduser()
        self.pdf_sha256_prefix = str(pdf_sha256_prefix or "")
        self._hits = 0
        self._misses = 0

    # -- naming -------------------------------------------------------------

    def path_for(self, page_number: int) -> Path:
        """``<cache_dir>/page_{n:04d}.json`` (contract format)."""
        return self.cache_dir / f"page_{int(page_number):04d}.json"

    # -- key ----------------------------------------------------------------

    def key_matches(self, entry: CacheEntry, engine: str, dpi: int, lang: str) -> bool:
        """True when *entry* was produced with exactly these parameters.

        The pdf fingerprint is part of the match too: ``OcrCache`` is built
        per document, so ``self.pdf_sha256_prefix`` is the fourth key element
        (requirement #10).  Numeric-ish drift in old files is tolerated for
        ``dpi`` only; anything unparsable counts as a mismatch, not corruption.
        """
        if str(entry.engine) != str(engine):
            return False
        try:
            if int(entry.dpi) != int(dpi):
                return False
        except (TypeError, ValueError):
            return False
        if str(entry.lang) != str(lang):
            return False
        if str(entry.pdf_sha256_prefix or "") != self.pdf_sha256_prefix:
            return False
        return True

    # -- read / write --------------------------------------------------------

    def get(self, page_number: int, engine: str, dpi: int,
            lang: str) -> Optional[list[models.TextBlock]]:
        """Blocks on a matching hit (possibly ``[]``), ``None`` on miss.

        Never raises: unreadable/corrupt files are deleted and reported as a
        miss so the caller just re-recognizes the page.
        """
        path = self.path_for(page_number)
        if not path.is_file():
            self._misses += 1
            return None
        entry = self._load(path)
        if entry is None:                      # 损坏：_load 已删除该文件
            self._misses += 1
            return None
        if not self.key_matches(entry, engine, dpi, lang):
            self._misses += 1                 # 参数不符：保留文件，让 put 覆盖
            return None
        try:
            blocks = entry_to_blocks(entry)
        except Exception:
            self._delete_quietly(path)
            self._misses += 1
            return None
        self._hits += 1
        return blocks

    def put(self, page_number: int, engine: str, dpi: int, lang: str,
            blocks: "list[models.TextBlock]") -> Path:
        """Atomic write: tmp → ``os.replace``.  Returns the final path.

        Empty ``blocks`` is allowed (a legitimately blank page is worth
        caching so it is not re-recognized every run).
        """
        path = self.path_for(page_number)
        path.parent.mkdir(parents=True, exist_ok=True)
        entry = CacheEntry(
            page_number=int(page_number),
            engine=str(engine),
            dpi=int(dpi),
            lang=str(lang),
            pdf_sha256_prefix=self.pdf_sha256_prefix,
            blocks=blocks_to_rows(list(blocks)),
            created_at=time.time(),
        )
        payload = json.dumps(entry.to_dict(), ensure_ascii=False, separators=(",", ":"))
        tmp = path.with_name(path.name + f".tmp{os.getpid()}")
        try:
            tmp.write_text(payload, encoding="utf-8")
            os.replace(tmp, path)             # 同目录 rename，原子
        except BaseException:
            _unlink_quietly(tmp)              # 失败不留半个 tmp 文件
            raise
        return path

    # -- housekeeping ---------------------------------------------------------

    def stats(self) -> dict:
        """``{entries, hits, misses, bytes}`` — counters are per-instance,
        ``entries``/``bytes`` are read from the directory."""
        entries = 0
        total_bytes = 0
        try:
            for p in self.cache_dir.glob("page_*.json"):
                entries += 1
                try:
                    total_bytes += p.stat().st_size
                except OSError:
                    pass
        except OSError:
            pass
        return {"entries": entries, "hits": self._hits,
                "misses": self._misses, "bytes": total_bytes}

    def clear(self) -> int:
        """Delete every cached page; returns how many files were removed."""
        removed = 0
        try:
            targets = list(self.cache_dir.glob("page_*.json"))
        except OSError:
            return 0
        for p in targets:
            if _unlink_quietly(p):
                removed += 1
        return removed

    # -- internals -------------------------------------------------------------

    def _load(self, path: Path) -> Optional[CacheEntry]:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("顶层不是对象")
            for req in ("page_number", "engine", "dpi", "lang", "blocks"):
                if req not in raw:
                    raise ValueError(f"缺少字段 {req}")
            if not isinstance(raw["blocks"], list):
                raise ValueError("blocks 不是列表")
            return CacheEntry(
                page_number=int(raw["page_number"]),
                engine=str(raw["engine"]),
                dpi=int(raw["dpi"]),
                lang=str(raw["lang"]),
                pdf_sha256_prefix=str(raw.get("pdf_sha256_prefix") or ""),
                blocks=[r for r in raw["blocks"] if isinstance(r, dict)],
                created_at=float(raw.get("created_at") or 0.0),
            )
        except Exception:
            # 损坏的缓存视为 miss 并删除（契约：不抛异常）
            self._delete_quietly(path)
            return None

    def _delete_quietly(self, path: Path) -> None:
        _unlink_quietly(path)


def _unlink_quietly(path: Path) -> bool:
    try:
        path.unlink()
        return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# Self-test entry (run: python document_processing/ocr_cache.py)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import tempfile

    say = lambda s: print(s, file=sys.stderr)  # noqa: E731 - 自测输出走 stderr
    say("# ocr_cache.py self-test")
    blocks = [
        models.TextBlock(page_number=7,
                         block_id=models.TextBlock.make_block_id(7, 0),
                         original_text="雾中来信",
                         bbox=(363.4, 339.5, 566.9, 413.1),
                         confidence=0.9961, source_type="ocr", ocr_engine="rapidocr",
                         lang_hint="zh"),
        models.TextBlock(page_number=7,
                         block_id=models.TextBlock.make_block_id(7, 1),
                         original_text="测试作者著", bbox=None,
                         confidence=None, source_type="ocr", ocr_engine="rapidocr"),
    ]
    with tempfile.TemporaryDirectory() as td:
        cache = OcrCache(Path(td) / "ocr_cache", pdf_sha256_prefix="abcd0123456789ef")
        p = cache.put(7, "rapidocr", 150, "chinese+english", blocks)
        say(f"# put -> {p.name} ({p.stat().st_size} bytes)")
        back = cache.get(7, "rapidocr", 150, "chinese+english")
        assert back is not None and len(back) == 2
        assert back[0].bbox == (363.4, 339.5, 566.9, 413.1), back[0].bbox
        assert isinstance(back[0].bbox, tuple)
        say(f"# roundtrip ok: {back[0].block_id} {back[0].original_text!r} bbox={back[0].bbox}")
        say(f"# miss dpi:  {cache.get(7, 'rapidocr', 200, 'chinese+english')!r}")
        say(f"# miss lang: {cache.get(7, 'rapidocr', 150, 'chi_sim+eng')!r}")
        say(f"# miss eng:  {cache.get(7, 'tesseract', 150, 'chinese+english')!r}")
        other = OcrCache(Path(td) / "ocr_cache", pdf_sha256_prefix="0000000000000000")
        say(f"# miss sha:  {other.get(7, 'rapidocr', 150, 'chinese+english')!r}")
        cache.put(8, "rapidocr", 150, "chinese+english", [])
        say(f"# empty hit: {cache.get(8, 'rapidocr', 150, 'chinese+english')!r}")
        p7 = cache.path_for(7)
        p7.write_text("{损坏", encoding="utf-8")
        say(f"# corrupt:   {cache.get(7, 'rapidocr', 150, 'chinese+english')!r} "
            f"文件已删={not p7.exists()}")
        say(f"# stats:     {cache.stats()}")
        say(f"# clear():   {cache.clear()} 个文件")
    models.emit_log("ocr_cache.py 自测完成", level="info")
