"""Reflowable EPUB output helpers: stable paragraph IDs, capped TOC,
visual modes and the machine-readable translation bridge (DESIGN §7.8 延伸).

本模块只做「派生排版层」的事，DB 与章节守恒规则仍在 ``ebook_builder``：

* **稳定段落 ID**：``assign_paragraph_ids`` 在段落列表与
  ``[(text, "{page}:{block_id}")]`` 锚点能对上时，用锚点生成
  ``pa-{page}-{block_id}``；对不上时退化为 ``px-{sha1(text)[:10]}``。
  两种 ID 都只依赖内容与源块，重建必得同一 ID（book_maker 双语对齐/QC 依赖它）。
* **目录硬上限**：``build_toc`` 把导航树钉在两层（一级章 + 挂在最近一级章下的
  子条目）；更深层级的标题仍以 ``<h3>`` 留在正文里，只是不再下钻导航。
* **视觉模式**（``visual_mode``）：``ignore``（默认，纯文字，旧行为）/
  ``images``（页内插图的页嵌进版面）/ ``structured``（再补上整页扫描页）。
  旧配置没有这个属性 → 一律 ``ignore``，行为与历史版本完全一致。
* **翻译桥接**：机器可读 manifest + 流程守卫 —— 翻译只认 EPUB，
  强制 PDF→EPUB→翻译 EPUB→AZW3，拒绝直接翻译 AZW3/MOBI。

纯 stdlib；EPUB zip 的读取复用 ``calibre_adapter`` 的 spine 解析（同一套
拒绝目录穿越的口径）。
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import time
from pathlib import Path
from typing import Any, Optional

try:
    from . import models, storage
except ImportError:  # 直接以脚本方式运行（python document_processing/reflow_output.py）
    import models  # type: ignore[no-redef]
    import storage  # type: ignore[no-redef]

# ---------------------------------------------------------------------------
# 派生输出文本清洗（原始 TextBlock 不可改，成书层负责把不可渲染字符清干净）
# ---------------------------------------------------------------------------

#: U+FFFD 是提取层「字形无法映射到 Unicode」的替换符（典型：目录点引导线）；
#: C0 控制字符（除 \t \n \r）与 DEL 在 XML 1.0 文本里不合法，混进 EPUB 会让
#: 严格的阅读器拒开。两组都按「连排折叠成一个空格」处理——空格分隔避免
#: 前后单词粘连；文本两端多余空白随后去掉。
_BAD_CHARS_RE = re.compile("�+|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]+")
_ODD_WHITESPACE_RE = re.compile(r"[\t\v\f\r]+")

#: PDF 断词占位：U+FFFD 连排恰好夹在两个拉丁字母之间时（``pro�posing``），
#: 实际是提取层丢掉的软连字符/断词点，直接删除恢复整词。两侧只要不是拉丁
#: 字母（中文/数字/标点/空白/串边界），它仍是「内容无从证明」的替换符，
#: 退回折叠成空格的口径，绝不把本来分开的词粘连起来。
_LATIN_LETTER = "A-Za-zÀ-ÖØ-öø-ɏḀ-ỿ"
_PDF_WORD_BREAK_RE = re.compile(
    f"(?<=[{_LATIN_LETTER}])�+(?=[{_LATIN_LETTER}])")

#: 软连字符（U+00AD）断词点：夹在两个拉丁字母之间（允许隔着换行/空白）时，
#: 与上面的 FFFD 断词同口径，直接删除恢复整词；普通连字符「-」不受影响，
#: 其余位置残留的 U+00AD 在 sanitize_derived_text 里统一清除。
_SOFT_HYPHEN_WORD_BREAK_RE = re.compile(
    f"(?<=[{_LATIN_LETTER}])[ \t\r\n]*\u00ad[ \t\r\n]*(?=[{_LATIN_LETTER}])")


def sanitize_derived_text(text: str) -> str:
    """Clean one derived-output text (paragraph/title); the DB source stays untouched.

    * 夹在两个拉丁字母之间的 U+FFFD 连排是 PDF 断词占位，直接删除恢复整词
      （``pro�posing`` → ``proposing``）；
    * 其余 U+FFFD / 非法控制字符的连排 → 单个空格（可证明字符无从恢复，空格是
      唯一不会捏造内容的替换；「领�下一行」→「领 下一行」而不是「领下一行」）；
    * ``\\t`` ``\\v`` ``\\f`` ``\\r`` → 空格（EPUB 段落里它们没有排版意义）；
    * 其余字符逐字保留 —— 不做大小写/全半角等额外归一化，清洗必须可逆可审计
      （DRY 原则的另一面：派生层绝不悄悄改写内容）。
    """
    cleaned = str(text or "")
    cleaned = _SOFT_HYPHEN_WORD_BREAK_RE.sub("", cleaned)
    cleaned = cleaned.replace("\u00ad", "")
    cleaned = _PDF_WORD_BREAK_RE.sub("", cleaned)
    cleaned = _BAD_CHARS_RE.sub(" ", cleaned)
    cleaned = _ODD_WHITESPACE_RE.sub(" ", cleaned)
    return cleaned.strip()


# ---------------------------------------------------------------------------
# 视觉模式
# ---------------------------------------------------------------------------

#: 与 models.VISUAL_MODES / DocConfig.visual_mode 同一单点事实（config 层已收编此字段）
VISUAL_MODES = models.VISUAL_MODES
DEFAULT_VISUAL_MODE = "ignore"

#: 渲染图候选名（api._page_image_sync 的 0 基名 + 1 基习惯名），按序探测
_RENDER_SUFFIXES = (".png", ".jpg", ".jpeg")


def resolve_visual_mode(cfg: Any) -> str:
    """``cfg.visual_mode`` → 合法模式名；缺属性/空值 → ``ignore``（旧配置兼容）。

    ★ 未知值不抛异常（配置层校验不归本模块），降级为 ``ignore`` 并发一条 warn
      日志，让「我配了 visual_mode 却没生效」在日志里可见。
    """
    raw = getattr(cfg, "visual_mode", None)
    mode = str(raw or "").strip().lower()
    if not mode:
        return DEFAULT_VISUAL_MODE
    if mode in VISUAL_MODES:
        return mode
    models.emit_log(
        f"未知 visual_mode {raw!r}（可选：{list(VISUAL_MODES)}），按 "
        f"{DEFAULT_VISUAL_MODE} 处理", "warn")
    return DEFAULT_VISUAL_MODE


# ---------------------------------------------------------------------------
# 稳定段落 ID / 锚点
# ---------------------------------------------------------------------------

#: XML/NCName 安全的 ID 字符白名单之外一律压成下划线
_XML_ID_BAD = re.compile(r"[^A-Za-z0-9_-]+")


def sanitize_xml_id(raw: str) -> str:
    """Arbitrary text → XML-safe ID fragment（不以数字开头由前缀保证）。"""
    return _XML_ID_BAD.sub("_", str(raw or "")).strip("_") or "x"


def _anchor_parts(anchor: Optional[str]) -> Optional[tuple[int, str]]:
    """``"{page}:{block_id}"`` → ``(page, block_id)``；解析不了 → ``None``。"""
    head, _, block = str(anchor or "").partition(":")
    try:
        page = int(head.strip())
    except ValueError:
        return None
    block = block.strip()
    if not block:
        return None
    return page, block


def make_paragraph_id(anchor: Optional[str], text: str,
                      seen: dict[str, int]) -> str:
    """One stable ID for one paragraph（跨重建可重复）。

    锚点可用 → ``pa-{page:04d}-{block_id}``（指向源块，review/双语对齐都能回溯）；
    否则 → ``px-{sha1(text)[:10]}``（纯内容派生）。同 ID 再次出现（理论上锚点
    不重复，内容派生会）按出现顺序追加 ``-2``/``-3``，保证全书唯一且顺序确定。
    """
    parts = _anchor_parts(anchor)
    if parts is not None:
        base = f"pa-{parts[0]:04d}-{sanitize_xml_id(parts[1])}"
    else:
        digest = hashlib.sha1(str(text or "").encode("utf-8")).hexdigest()[:10]
        base = f"px-{digest}"
    n = seen.get(base, 0) + 1
    seen[base] = n
    return base if n == 1 else f"{base}-{n}"


def anchor_page(anchor: Optional[str]) -> Optional[int]:
    """锚点里的 0 基页号；解析不了 → ``None``。"""
    parts = _anchor_parts(anchor)
    return parts[0] if parts is not None else None


def map_paragraph_anchors(chapters: list,
                          para_anchors: Optional[list[tuple[str, str]]] = None,
                          ) -> list[list[Optional[str]]]:
    """把一份锚点列表按章节**锁步**分摊回去；对不上就整体弃用（返回全 None）。

    锁步成立的前提有三，缺一则锚点与段落可能错位——错位的锚点比没有更糟
    （ID 会指向别的段落），所以任何一条不满足都退化为内容派生 ID：

    * 有锚点列表；
    * ``sum(len(ch.paragraphs)) == len(para_anchors)``（段落守恒）；
    * 逐段文本完全一致（join/stitch 设置不同会导致条数巧合相等但内容错位）。
    """
    flat = list(para_anchors or [])
    if not flat:
        return [[None] * len(ch.paragraphs) for ch in chapters]
    if sum(len(ch.paragraphs) for ch in chapters) != len(flat):
        return [[None] * len(ch.paragraphs) for ch in chapters]
    out: list[list[Optional[str]]] = []
    idx = 0
    for ch in chapters:
        group: list[Optional[str]] = []
        for text in ch.paragraphs:
            pair = flat[idx]
            if str(pair[0]) != str(text):  # 文本对不上 = 锚点错位 → 整体弃用
                return [[None] * len(c.paragraphs) for c in chapters]
            group.append(str(pair[1]))
            idx += 1
        out.append(group)
    return out


def assign_paragraph_ids(chapters: list,
                         para_anchors: Optional[list[tuple[str, str]]] = None,
                         ) -> tuple[list[list[str]], list[list[Optional[int]]]]:
    """``(ids, pages)``：与每个 ``ch.paragraphs`` 平行的段落 ID 与 0 基页号。

    全书共用一个 ``seen`` → 同锚点/同文本的重复段落也能拿到确定且唯一的 ID。
    """
    anchors = map_paragraph_anchors(chapters, para_anchors)
    seen: dict[str, int] = {}
    ids: list[list[str]] = []
    pages: list[list[Optional[int]]] = []
    for ch, ch_anchors in zip(chapters, anchors):
        ids.append([make_paragraph_id(a, t, seen)
                    for t, a in zip(ch.paragraphs, ch_anchors)])
        pages.append([anchor_page(a) for a in ch_anchors])
    return ids, pages


# ---------------------------------------------------------------------------
# Kindle / 水墨屏友好 CSS（只用相对单位；无固定宽度、无绝对定位）
# ---------------------------------------------------------------------------

KINDLE_CSS = """body { margin: 0; padding: 0; }
p { line-height: 1.6; margin: 0.8em 0; text-indent: 2em; }
h1, h2, h3 { line-height: 1.2; margin: 1.2em 0 0.6em; page-break-before: always; page-break-after: avoid; }
h1.chapter-first-heading, h2.chapter-first-heading, h3.chapter-first-heading { page-break-before: avoid; }
img { max-width: 100%; max-height: 100%; }
.page-image { text-align: center; margin: 1em 0; page-break-inside: avoid; }
.visual-page { text-align: center; margin: 0; page-break-before: always; }
.visual-page-first { page-break-before: avoid; }
blockquote { margin: 0.8em 1.5em; }
hr { border: none; border-top: 0.06em solid #666; margin: 1em 0; }
"""


def _oneline(text: str) -> str:
    return " ".join((text or "").split())


def _heading_tag(level: int) -> str:
    return f"h{min(3, max(1, int(level or 1)))}"


def _image_div(page: int, href: str, cls: str = "page-image") -> str:
    alt = html.escape(f"第 {page + 1} 页图像", quote=False)
    return (f'<div class="{cls}" id="img-{page:04d}">'
            f'<img src="{html.escape(href, quote=True)}" alt="{alt}"/></div>')


def render_chapter_xhtml(ch, first: bool, base_title: Optional[str] = None, *,
                         ids: Optional[list[str]] = None,
                         pages: Optional[list[Optional[int]]] = None,
                         page_images: Optional[dict[int, str]] = None) -> str:
    """One chapter's body HTML — 每个文本节点过 ``html.escape``。

    与 ``ebook_builder`` 历史行为的唯一差异：给了 ``ids`` 时 ``<h*>``/``<p>``
    多一个稳定 ``id`` 属性；给了 ``page_images``（页 → 相对 href）时，在
    「该页最后一个段落」之后插入 ``<div class="page-image">``（页界插图，
    正文流不被打断）。``ids``/``pages`` 与 ``ch.paragraphs`` 平行（含被标题
    去重跳过的首段）。
    """
    tag = _heading_tag(getattr(ch, "level", 1))
    cls = f' class="{tag} chapter-first-heading"' if first else ""
    paras = list(ch.paragraphs)
    title_forms = {_oneline(ch.title)}
    if base_title:
        title_forms.add(_oneline(base_title))
    head_id = ""
    if paras and _oneline(paras[0]) in title_forms:
        if ids:
            head_id = f' id="{html.escape(ids[0], quote=True)}"'
        paras = paras[1:]
        if ids:
            ids = ids[1:]
        if pages:
            pages = pages[1:]
    parts = [f"<{tag}{cls}{head_id}>{html.escape(ch.title, quote=False)}</{tag}>"]
    for i, text in enumerate(paras):
        id_attr = ""
        if ids and i < len(ids):
            id_attr = f' id="{html.escape(ids[i], quote=True)}"'
        parts.append(f"<p{id_attr}>{html.escape(text, quote=False)}</p>")
        if page_images and pages and i < len(pages):
            page = pages[i]
            if page is not None and page in page_images:
                nxt = pages[i + 1] if i + 1 < len(pages) else None
                if nxt != page:  # 该页段落到此为止 → 插页内插图
                    parts.append(_image_div(page, page_images[page]))
    return "<html><body>" + "".join(parts) + "</body></html>"


def render_visual_pages_xhtml(title: str, entries: list[dict], *, first: bool = True) -> str:
    """整页图像 appendix（structured 模式下无正文的扫描/空页）。"""
    tag = _heading_tag(1)
    cls = f' class="{tag} chapter-first-heading"' if first else ""
    parts = [f"<{tag}{cls}>{html.escape(title, quote=False)}</{tag}>"]
    for k, entry in enumerate(entries):
        href = str(entry.get("href") or "")
        page = int(entry.get("page") or 0)
        vcls = "visual-page" + (" visual-page-first" if k == 0 else "")
        parts.append(_image_div(page, href, cls=vcls))
    return "<html><body>" + "".join(parts) + "</body></html>"


# ---------------------------------------------------------------------------
# 目录：最多两层（更深的标题保留在正文，不进导航树）
# ---------------------------------------------------------------------------

TOC_MAX_LEVELS = 2


def build_toc(entries: list[tuple[object, Any]],
              max_levels: int = TOC_MAX_LEVELS) -> tuple:
    """(EpubHtml, Chapter) 对 → ebooklib 嵌套 toc，深度硬上限 ``max_levels``。

    一级条目置顶；level ≥ 2 的条目全部挂到**最近一个**一级条目的子层
    （ebooklib 0.18 的 ``(parent, [children...])`` 约定）。level 3+ 也只算
    子层成员——导航树最多两层，而正文里 ``<h3>`` 标题照常渲染（层级信息
    不丢，只是导航不再下钻）。
    """
    max_levels = max(1, int(max_levels))
    nodes: list[list] = []  # [item, children|None]
    for item, ch in entries:
        level = int(getattr(ch, "level", 1) or 1)
        if level <= 1 or len(nodes) < 1 or max_levels <= 1:
            nodes.append([item, None])
        else:
            if nodes[-1][1] is None:
                nodes[-1][1] = []
            nodes[-1][1].append(item)
    return tuple(n[1] and (n[0], n[1]) or n[0] for n in nodes)


# ---------------------------------------------------------------------------
# 视觉内容收集（页 → 渲染图）
# ---------------------------------------------------------------------------


def media_type_for(path: Any) -> Optional[str]:
    """按扩展名给出 EPUB media-type；认不得 → ``None``。"""
    suffix = Path(str(path or "")).suffix.lower()
    return {".png": "image/png", ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg", ".gif": "image/gif"}.get(suffix)


def find_render_file(workdir: Any, page: int) -> Optional[Path]:
    """``<workdir>/render/page_XXXX.png``（api 的 0 基名优先，兼容 1 基习惯名）。"""
    base = Path(str(workdir or "")) / "render"
    stems = [f"page_{int(page):04d}", f"page_{int(page) + 1:04d}"]
    for stem in stems:
        for suffix in _RENDER_SUFFIXES:
            candidate = base / f"{stem}{suffix}"
            if candidate.is_file():
                return candidate
    return None


def collect_page_images(conn: Any, document_id: str, workdir: Any,
                        mode: str) -> list[dict]:
    """视觉模式下应该进 EPUB 的页清单（页级粒度，块级插图不在 DB 模型里）。

    * ``images``：``page_states.has_images = 1`` 的页（文内插图所在页）；
    * ``structured``：再补 ``page_kind='scanned'`` 的整页扫描页（版面即图像，
      丢文字会丢内容，所以整页嵌图）；
    * 渲染图文件缺失的页照样列出（``exists=False``），由调用方决定跳过并留痕。
    """
    if mode not in ("images", "structured"):
        return []
    rows = storage.list_page_states(conn, document_id, limit=None)
    wanted: dict[int, str] = {}
    for row in rows:
        page = int(row["page_number"])
        if bool(row.get("has_images")):
            wanted[page] = "figure"
        elif mode == "structured" and str(row.get("page_kind") or "") == "scanned":
            wanted.setdefault(page, "scanned")
    entries: list[dict] = []
    for page in sorted(wanted):
        found = find_render_file(workdir, page)
        entries.append({
            "page": page,
            "reason": wanted[page],
            "path": str(found) if found else None,
            "href": f"render/{found.name}" if found else None,
            "exists": bool(found),
        })
    return entries


# ---------------------------------------------------------------------------
# 翻译桥接：强制 PDF → EPUB → 翻译 EPUB → AZW3
# ---------------------------------------------------------------------------

BRIDGE_SCHEMA = "mollibrary-translation-bridge/1"
#: 桥接强制管线的固定顺序（manifest.flow，机器可读）
TRANSLATION_FLOW = ("pdf", "epub", "translate", "azw3")
#: 允许直接交给翻译系统的唯一中间格式
TRANSLATE_INPUT_FORMAT = "epub"
#: 翻译完成后要回填的目标格式（再走 Calibre）
TRANSLATE_TARGET_FORMATS = ("azw3",)
#: 绝不接受直接翻译的「成品」格式
NON_TRANSLATABLE_FORMATS = ("azw3", "mobi", "azw", "prc", "kfx")


class TranslationBridgeError(RuntimeError):
    """翻译桥接的流程违例（拒绝直接翻译 AZW3 / 没有 EPUB 等）。

    ``reason`` 是机器可读的失败类别，``suggestion`` 是中文可操作建议——
    两个属性都进 manifest/日志，调用方按 ``reason`` 分支处理。
    """

    def __init__(self, message: str, *, reason: str = "bridge_violation",
                 suggestion: Optional[str] = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.suggestion = suggestion or ""


def reject_non_epub_input(target: Any) -> None:
    """翻译输入守卫：只认 EPUB；AZW3/MOBI/PDF 直接拒绝（任务红线）。

    ``target`` 可以是格式名（``"azw3"``）或文件名/路径（``"书.azw3"``）。
    """
    raw = str(target or "").strip()
    fmt = raw.lower().rsplit(".", 1)[-1] if "." in raw else raw.lower()
    if fmt in NON_TRANSLATABLE_FORMATS:
        raise TranslationBridgeError(
            f"拒绝直接翻译 {fmt.upper()}：翻译流程强制 "
            f"{' → '.join(TRANSLATION_FLOW)}（AZW3 只能由翻译后的 EPUB 再转换）",
            reason="non_epub_input",
            suggestion="把 epub 阶段产出的 EPUB 送到翻译书库；翻译完成后用 "
                       "Calibre 把翻译版 EPUB 转回 AZW3")
    if fmt == "pdf":
        raise TranslationBridgeError(
            "翻译输入必须是 EPUB（先经 document_processing 的 epub 阶段），"
            "不是 PDF", reason="non_epub_input",
            suggestion="先运行 make_ebook.py 产出 EPUB，再从 EPUB 进入翻译")
    if fmt and fmt != TRANSLATE_INPUT_FORMAT:
        raise TranslationBridgeError(
            f"翻译只接受 {TRANSLATE_INPUT_FORMAT.upper()} 输入，收到 {fmt.upper()}",
            reason="non_epub_input",
            suggestion=f"把 {TRANSLATE_INPUT_FORMAT.upper()} 作为唯一翻译输入")


def find_recorded_epub(conn: Any, document_id: str) -> Optional[Path]:
    """库里登记的、且仍然存在的最新 EPUB（与 Calibre 适配层同一取法）。"""
    for row in storage.list_outputs(conn, document_id):
        if str(row.get("fmt") or row.get("format") or "") != TRANSLATE_INPUT_FORMAT:
            continue
        path = Path(str(row.get("path") or ""))
        if path.is_file():
            return path
    return None


def _import_calibre_adapter():
    """包内 → ``document_processing.calibre_adapter``；脚本直跑 → 顶层名。"""
    try:
        from . import calibre_adapter
    except ImportError:
        import calibre_adapter  # type: ignore[no-redef]
    return calibre_adapter


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _epub_structure(epub_path: Path) -> dict:
    """从 EPUB zip 里数出章节/段落/ID（只信产物，不重算 DB）。"""
    import zipfile

    calibre_adapter = _import_calibre_adapter()  # 复用 spine 解析（拒绝目录穿越的同一套实现）

    chapter_re = re.compile(r"<(p)(\b[^>]*)>", re.IGNORECASE)
    heading_re = re.compile(r"<(h[1-6])(\b[^>]*)>", re.IGNORECASE)
    # (?<![\w-])：裸 \bid 会误配 data-id / aria-id（quality_checker 同坑同修）
    id_re = re.compile(r'(?<![\w-])id\s*=\s*"([^"]+)', re.IGNORECASE)

    def ids_of(attrs: str) -> Optional[str]:
        found = id_re.search(attrs or "")
        return found.group(1) if found else None

    chapters: list[dict] = []
    paragraph_ids: list[str] = []
    missing_ids = 0
    duplicate_ids: list[str] = []
    seen: set[str] = set()
    with zipfile.ZipFile(str(epub_path)) as zf:
        for name in calibre_adapter._epub_spine_entries(zf):
            base = name.rsplit("/", 1)[-1]
            if not base.startswith("chap_"):
                continue
            try:
                content = zf.read(name).decode("utf-8", "replace")
            except Exception:  # noqa: BLE001 - 单章坏了不毁 manifest
                continue
            title = ""
            para_ids: list[str] = []
            heading_ids: list[str] = []
            p_missing = 0
            for match in heading_re.finditer(content):
                if not title:
                    title = _strip_tags(content, match.end())
            for match in chapter_re.finditer(content):
                pid = ids_of(match.group(2))
                if pid is None:
                    p_missing += 1
                    continue
                para_ids.append(pid)
            paragraph_ids.extend(para_ids)
            heading_ids.extend(
                pid for pid in (ids_of(m.group(2)) for m in heading_re.finditer(content))
                if pid)
            missing_ids += p_missing
            for pid in para_ids + heading_ids:
                if pid in seen and pid not in duplicate_ids:
                    duplicate_ids.append(pid)
                seen.add(pid)
            chapters.append({"file_name": base, "title": title,
                             "paragraphs": len(para_ids),
                             "heading_id": heading_ids[0] if heading_ids else None})
    return {"chapters": chapters, "paragraph_ids": paragraph_ids,
            "missing_ids": missing_ids, "duplicate_ids": duplicate_ids}


def _strip_tags(content: str, start: int, limit: int = 400) -> str:
    """标题文本：`</hN>` 之前的去标签文本（找不到闭合标签就放弃）。"""
    seg = content[start:start + limit]
    close = re.search(r"</h[1-6]", seg, re.IGNORECASE)
    if not close:
        return ""
    return " ".join(re.sub(r"<[^>]+>", "", seg[:close.start()]).split())


def build_translation_manifest(conn: Any, cfg: Any, document_id: str, *,
                               epub_path: Any = None) -> dict:
    """机器可读的翻译交接清单（JSON 可序列化，全部是标量/列表/字典）。

    只描述**已存在的产物**：EPUB 的路径、大小、sha256、章节/段落/稳定 ID
    全部从 EPUB 本身数出来（DB 只补元数据），所以拿它对接翻译系统时，
    消费方不需要理解 document_processing 的内部模型。
    """
    calibre_adapter = _import_calibre_adapter()  # 复用 sha256（与产物登记同一口径）

    epub = Path(str(epub_path)) if epub_path else find_recorded_epub(conn, document_id)
    if epub is None:
        raise TranslationBridgeError(
            "没有已登记且存在的 EPUB，翻译桥接无法生成；翻译输入必须是 "
            "epub 阶段的产物", reason="epub_missing",
            suggestion="先运行 epub 阶段产出 EPUB（make_ebook.py 或 WebUI 文档处理），"
                       "再把 EPUB 送到翻译书库")

    reject_non_epub_input(epub.suffix)
    doc_row = storage.get_document(conn, document_id) if conn is not None else {}
    structure = _epub_structure(epub)
    title = getattr(cfg, "title", None) or doc_row.get("title") or epub.stem
    manifest: dict[str, Any] = {
        "schema": BRIDGE_SCHEMA,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime()),
        "flow": list(TRANSLATION_FLOW),
        "document_id": document_id,
        "source_format": "pdf",
        "title": str(title),
        "author": getattr(cfg, "author", None) or doc_row.get("author"),
        "language": getattr(cfg, "language", None) or doc_row.get("language"),
        "visual_mode": resolve_visual_mode(cfg),
        "translate_input": {
            "format": TRANSLATE_INPUT_FORMAT,
            "path": str(epub),
            "size": int(epub.stat().st_size),
            "sha256": calibre_adapter._sha256(epub),
        },
        "target_formats": list(TRANSLATE_TARGET_FORMATS),
        "chapter_count": len(structure["chapters"]),
        "paragraph_count": len(structure["paragraph_ids"]),
        "chapters": structure["chapters"],
        "paragraph_ids": structure["paragraph_ids"],
        "paragraph_id_issues": {
            "missing_ids": structure["missing_ids"],
            "duplicate_ids": structure["duplicate_ids"],
        },
        "notes": "翻译只处理本清单 paragraph_ids 对应的 <p> 段落；"
                 "完成后按 flow 的最后一步把翻译版 EPUB 转成 AZW3。",
    }
    return manifest


def write_translation_bridge(conn: Any, cfg: Any, document_id: str, *,
                             out_path: Any = None) -> dict:
    """生成并落盘翻译桥接 manifest，返回 manifest（含 ``bridge_path``）。"""
    manifest = build_translation_manifest(conn, cfg, document_id)
    epub = Path(str(manifest["translate_input"]["path"]))
    path = Path(str(out_path)) if out_path else epub.with_name(
        f"{epub.stem}.translate.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    manifest["bridge_path"] = str(path)
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    models.emit_log(f"翻译桥接清单已生成：{path.name}"
                    f"（{manifest['paragraph_count']} 段 / "
                    f"{manifest['chapter_count']} 章）", "info")
    return manifest


# ---------------------------------------------------------------------------
# Self-test entry (run: python document_processing/reflow_output.py)
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import sys
    import tempfile

    print("# reflow_output.py self-test", file=sys.stderr)
    seen: dict[str, int] = {}
    assert make_paragraph_id("3:p0003b002", "x", seen) == "pa-0003-p0003b002"
    assert make_paragraph_id(None, "同文重复", seen).startswith("px-")
    again = make_paragraph_id(None, "同文重复", seen)
    assert again.endswith("-2"), again
    assert sanitize_xml_id("a b/c.d") == "a_b_c_d"
    assert sanitize_derived_text("pro�posing") == "proposing"  # 字母间 FFFD = PDF 断词占位
    assert sanitize_derived_text("A��B") == "AB"  # 连排在字母间同样删除
    assert sanitize_derived_text("领� line\x07\x08下一行\ttab") == "领  line 下一行 tab"
    assert sanitize_derived_text("clean text\nline2") == "clean text\nline2"
    assert sanitize_derived_text("") == ""
    assert resolve_visual_mode(object()) == "ignore"
    assert resolve_visual_mode(type("C", (), {"visual_mode": "structured"})()) == "structured"

    from models import Chapter  # 脚本模式；包模式为 .models

    chs = [Chapter(title="一", paragraphs=["一", "甲"], first_block="0:p0000b000"),
           Chapter(title="乙", level=2, paragraphs=["乙", "乙2"], first_block="1:p0001b000")]
    anchors = [("一", "0:p0000b000"), ("甲", "0:p0000b001"),
               ("乙", "1:p0001b000"), ("乙2", "1:p0001b001")]
    ids, pages = assign_paragraph_ids(chs, anchors)
    assert ids[0] == ["pa-0000-p0000b000", "pa-0000-p0000b001"], ids
    assert pages[1][0] == 1
    ids2, _ = assign_paragraph_ids(chs, None)
    assert all(i.startswith("px-") for row in ids2 for i in row)
    toc = build_toc([("a", chs[0]), ("b", chs[1]),
                     ("c", Chapter(title="深", level=3))])
    assert len(toc) == 1 and isinstance(toc[0], tuple), toc  # 深层级折进子层
    with tempfile.TemporaryDirectory() as td:
        from calibre_adapter import _selftest_epub
        man = build_translation_manifest(
            None, type("C", (), {"title": "t", "author": None, "language": "zh"})(),
            "unused", epub_path=_selftest_epub(Path(td) / "s.epub"))
        assert man["flow"] == ["pdf", "epub", "translate", "azw3"], man
        json.dumps(man, ensure_ascii=False)
    for bad in ("book.azw3", "mobi", "x.pdf"):
        try:
            reject_non_epub_input(bad)
        except TranslationBridgeError as exc:
            assert exc.reason == "non_epub_input"
        else:  # pragma: no cover
            raise AssertionError(f"{bad} 应被拒绝")
    print("# OK", file=sys.stderr)
