"""Cover extraction for the PDF→EPUB pipeline.

Strategy (DESIGN §7.8 / task spec):
  1. biggest embedded image on page 0 — unless page 0 is text-heavy (>200
     chars ⇒ it is body text, not a cover page), then try page 1 first;
  2. no embedded image anywhere → render page 0 at ``fallback_dpi`` to PNG.

Output: ``<workdir>/cover.jpg`` or ``<workdir>/cover.png`` (extension follows
the source image; the rendered fallback is always PNG).  Any image larger than
3000px on one side is shrunk (Kindle does not need more, and it saves space).

**This module never raises**: every failure path logs a warn event and
returns ``None`` — a missing cover must not fail the whole book build.
``PIL`` is imported lazily and only for the downscale; without it the
original bytes are saved as-is.
"""

from __future__ import annotations

import io
import sys
from pathlib import Path
from typing import Optional

try:
    from . import models
except ImportError:  # 直接以脚本方式运行（python document_processing/cover.py）
    import models  # type: ignore[no-redef]

_MAX_EDGE = 3000        # 任一边超过则等比缩小（Kindle 足够）
_TEXT_HEAVY_CHARS = 200  # 第 0 页文字超过这个数 → 视为正文页，试第 1 页

# pymupdf 保存图像的 ext → 落盘扩展名（其余 ext 走 Pixmap 转 PNG）
_EXT_MAP = {"jpeg": "jpg", "jpg": "jpg", "png": "png"}
_PIL_FORMAT = {"jpg": "JPEG", "png": "PNG"}


def _fitz():
    """Import pymupdf 2.x (or legacy fitz) lazily; None when unavailable."""
    try:
        import pymupdf as fitz  # type: ignore
    except ImportError:
        try:
            import fitz  # type: ignore
        except ImportError:
            return None
    return fitz


def _nonws_chars(text: str) -> int:
    return sum(1 for c in text if not c.isspace())


def _largest_image(fitz, doc, page) -> Optional[dict]:
    """Return extract_image() info of the pixel-area-largest embedded image."""
    best = None
    best_area = 0
    for img in page.get_images(full=True):
        xref, smask = img[0], img[1]
        width, height = img[2], img[3]
        if width <= 0 or height <= 0:
            continue
        area = width * height
        if area <= best_area:
            continue
        try:
            info = doc.extract_image(xref)
        except Exception:
            continue
        info = dict(info)
        info["smask"] = smask
        if smask:  # 带透明通道 → 走 Pixmap 合成，raw bytes 不含 alpha
            try:
                pix = fitz.Pixmap(doc, xref)
                if pix.n - pix.alpha > 3:
                    pix = fitz.Pixmap(fitz.csRGB, pix)
                mask = fitz.Pixmap(doc, smask)
                pix = fitz.Pixmap(pix, mask)
                info["image"] = pix.tobytes("png")
                info["ext"] = "png"
                info["smask"] = 0
                pix = None
            except Exception:
                pass
        if info["ext"] not in _EXT_MAP:
            # jpx/tiff/bmp 等：用 Pixmap 统一转 PNG（PIL/阅读器兼容性最好）
            try:
                pix = fitz.Pixmap(doc, xref)
                if pix.n - pix.alpha > 3:
                    pix = fitz.Pixmap(fitz.csRGB, pix)
                info["image"] = pix.tobytes("png")
                info["ext"] = "png"
            except Exception:
                continue
        best, best_area = info, area
    return best


def _shrink_if_needed(data: bytes, ext: str) -> bytes:
    """等比缩到任一边 <= _MAX_EDGE。PIL 缺失/失败 → 原样返回。"""
    try:
        from PIL import Image
    except ImportError:
        models.emit_log("缺少 Pillow，跳过封面尺寸保护，按原始大小保存 "
                        "（pip install pillow）", "warn")
        return data
    try:
        img = Image.open(io.BytesIO(data))
        w, h = img.size
        if max(w, h) <= _MAX_EDGE:
            return data
        ratio = _MAX_EDGE / max(w, h)
        new_size = (max(1, round(w * ratio)), max(1, round(h * ratio)))
        img = img.convert("RGB") if ext == "jpg" and img.mode not in ("RGB", "L") else img
        img = img.resize(new_size, Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, _PIL_FORMAT.get(ext, "PNG"), quality=90)
        models.emit_log(f"封面过大（{w}x{h}），已等比缩至 {new_size[0]}x{new_size[1]}", "info")
        return buf.getvalue()
    except Exception as exc:
        models.emit_log(f"封面缩放失败，按原样保存：{exc}", "warn")
        return data


def extract_cover(pdf_path, workdir, *, fallback_dpi: int = 150) -> Optional[Path]:
    """Extract/generate ``<workdir>/cover.(jpg|png)``; None on any failure."""
    src = Path(str(pdf_path)).expanduser()
    out_dir = Path(str(workdir)).expanduser()
    if not src.is_file():
        models.emit_log(f"封面提取：PDF 不存在 {src}", "warn")
        return None
    fitz = _fitz()
    if fitz is None:
        models.emit_log("封面提取：缺少 pymupdf（pip install pymupdf）", "warn")
        return None
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        dpi = max(36, int(fallback_dpi))
        doc = fitz.open(str(src))
        try:
            if doc.needs_pass:
                models.emit_log("封面提取：PDF 已加密，跳过封面", "warn")
                return None
            if doc.page_count == 0:
                models.emit_log("封面提取：PDF 没有页面", "warn")
                return None
            # 候选页：第 0 页文字很少 → [0]；文字很多（是正文不是封面）→ [1, 0]
            page0_chars = _nonws_chars(doc[0].get_text())
            if page0_chars > _TEXT_HEAVY_CHARS and doc.page_count > 1:
                candidate_pages = [1, 0]
            else:
                candidate_pages = [0]
            for pno in candidate_pages:
                info = _largest_image(fitz, doc, doc[pno])
                if not info or not info.get("image"):
                    continue
                ext = _EXT_MAP.get(str(info.get("ext", "")).lower(), "png")
                data = _shrink_if_needed(bytes(info["image"]), ext)
                out = out_dir / f"cover.{ext}"
                out.write_bytes(data)
                models.emit_log(f"封面：取自第 {pno + 1} 页内嵌图（{out.name}）", "info")
                return out
            # 无内嵌图 → 渲染第 0 页兜底
            pix = doc[0].get_pixmap(matrix=fitz.Matrix(dpi / 72.0, dpi / 72.0))
            out = out_dir / "cover.png"
            out.write_bytes(pix.tobytes("png"))
            models.emit_log(f"封面：无内嵌图，已按 {dpi}dpi 渲染第 1 页", "info")
            return out
        finally:
            doc.close()
    except Exception as exc:
        models.emit_log(f"封面提取失败（忽略，不影响成书）：{exc}", "warn")
        return None


# ---------------------------------------------------------------------------
# Self-test entry (run: python document_processing/cover.py)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import tempfile
    from pathlib import Path as _P

    ROOT = _P(__file__).resolve().parent.parent
    pdf = ROOT / "tests" / "fixtures" / "sample_text.pdf"
    print("# cover.py self-test", file=sys.stderr)
    with tempfile.TemporaryDirectory() as td:
        if pdf.is_file():
            got = extract_cover(pdf, td, fallback_dpi=100)
            print(f"#   extract_cover({pdf.name}) -> {got}", file=sys.stderr)
            assert got is not None and got.is_file() and got.stat().st_size > 0
        else:
            print(f"#   跳过：夹具不存在 {pdf}", file=sys.stderr)
        missing = extract_cover(_P(td) / "no-such.pdf", td)
        print(f"#   extract_cover(missing) -> {missing}", file=sys.stderr)
        assert missing is None, "路径不存在必须返回 None 而不是抛异常"
    print("# OK", file=sys.stderr)
