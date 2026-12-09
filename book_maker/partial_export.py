"""局部章节试译 EPUB 的包级标记与 Kindle 导出专用输入。

问题：``--only_filelist`` 双语 EPUB 为满足 EPUBCheck（EPUB 3 要求超链接
目标内容文档必须是 spine 成员），把内部链接闭包里的未选文档（脚注页、
相邻章节、书内目录页……）以 ``linear="no"`` 挂进 spine。Calibre 转
AZW3/MOBI 时会把这些 ``linear="no"`` 文档拍平进线性阅读流，未选章节
的原文正文便出现在 Kindle 成品里。

方案分两层：

* 写侧（epub_loader）：局部试译产物在 manifest 里登记一个 JSON 资源项，
  记录用户点选的章节文件名。不能用 legacy ``<meta name=...>``——
  ebooklib 的 reader 会把带前缀的 name 解析错形，layout_export 重读重写
  时会破坏 OPF；generic manifest item 则被 ebooklib 原样保留。
* 读侧（webui/server 的 azw3/mobi 导出）：读到标记后，构建一份仅含
  选中章节（+ nav/封面）的 Calibre 专用临时 EPUB 供转换；被移除文档的
  入链去掉 href 但保留锚文本，资源（图片/CSS/字体）与 NCX 原样保留。
  例外：选中章节直接引用、且目标元素带明确脚注/尾注语义（EPUB 3
  ``epub:type=footnote/endnote``、ARIA ``role=doc-footnote/doc-endnote``）
  的文档要连同正文与回链一起保留，否则脚注正文会在 Kindle 成品里消失；
  只认直接引用、不做传递闭包，普通跨章/目录链接仍按去 href 处理。
  转换结果按既有目标语义发布，输入正本与源 EPUB 字节永不改动。

不联网、不重新翻译、不依赖 Calibre 本身——本模块只做 ZIP/XHTML/OPF 变换。
"""

from __future__ import annotations

import json
import posixpath
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Iterable
from urllib.parse import unquote, urldefrag, urlsplit

try:  # lxml 是项目既有依赖（layout_export / epubcheck 同用）
    from lxml import etree as _lxml
except Exception:  # pragma: no cover - 环境缺失时导入本模块不应崩溃
    _lxml = None

# manifest 里登记标记的 item id；读取端按 id 定位、按内容 schema 校验
PARTIAL_MARKER_ITEM_ID = "mollibrary-partial-translation"
PARTIAL_MARKER_SCHEMA = "mollibrary-partial-translation/1"
PARTIAL_MARKER_FILE_NAME = "mollibrary-partial-translation.json"
PARTIAL_MARKER_MEDIA_TYPE = "application/json"

CONTAINER_PATH = "META-INF/container.xml"
MIMETYPE_PATH = "mimetype"

_DOC_MEDIA_TYPES = ("application/xhtml+xml", "text/html")
_DOC_EXTS = (".xhtml", ".html", ".htm")


def marker_payload(selected: Iterable[str]) -> bytes:
    """局部试译标记的内容：用户点选章节的 manifest 相对文件名列表。"""
    payload = {
        "schema": PARTIAL_MARKER_SCHEMA,
        "selected": sorted(set(selected)),
    }
    return json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")


def _local_name(tag) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def _resolve_member(base_dir: str, href: str) -> str:
    """把 manifest href / XHTML 相对 href 解析成 ZIP 成员名（去百分号编码）。"""
    path_part = urldefrag(href or "")[0]
    if not path_part.strip() or urlsplit(path_part).scheme:
        return ""
    return posixpath.normpath(posixpath.join(base_dir, unquote(path_part)))


def _rootfile_path(zf: zipfile.ZipFile) -> str:
    root = ET.parse(zf.open(CONTAINER_PATH)).getroot()
    for el in root.iter():
        if _local_name(el.tag) == "rootfile" and el.get("full-path"):
            return el.get("full-path")
    raise ValueError(f"{CONTAINER_PATH} 未声明 rootfile（不像合法 EPUB）")


def _parse_opf(zf: zipfile.ZipFile):
    """返回 (opf_path, ElementTree root)；OPF 缺失/损坏时抛 ValueError。"""
    if _lxml is None:  # pragma: no cover
        raise ValueError("lxml 不可用，无法解析 OPF")
    opf_path = _rootfile_path(zf)
    root = _lxml.fromstring(
        zf.read(opf_path),
        parser=_lxml.XMLParser(resolve_entities=False, no_network=True),
    )
    return opf_path, root


def _marker_selection(zf: zipfile.ZipFile, opf_root, opf_dir: str):
    """返回标记里的章节名列表；无标记/外来 schema 返回 None。

    「有标记但没有可用章节」（selected 缺失、非列表、空集合）是结构错误：
    必须抛 ValueError，绝不能返回空列表让调用方 fail-open 回退整本书。
    """
    for el in opf_root.iter():
        if _local_name(el.tag) != "item" or el.get("id") != PARTIAL_MARKER_ITEM_ID:
            continue
        member = _resolve_member(opf_dir, el.get("href") or "")
        if not member or member not in zf.namelist():
            return None
        try:
            payload = json.loads(zf.read(member).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"局部试译标记内容损坏：{exc}") from exc
        if not isinstance(payload, dict):
            raise ValueError("局部试译标记内容不是 JSON 对象")
        if payload.get("schema") != PARTIAL_MARKER_SCHEMA:
            return None
        selected = payload.get("selected")
        if not isinstance(selected, list):
            raise ValueError("局部试译标记的 selected 不是章节名列表")
        names = [str(n) for n in selected if str(n)]
        if not names:
            raise ValueError("局部试译标记为空（selected 没有任何章节名）")
        return names
    return None


def _manifest_items(opf_root, opf_dir: str) -> dict:
    """manifest item 索引：id -> {href, member, media_type, properties}。"""
    manifest = {}
    for el in opf_root.iter():
        if _local_name(el.tag) != "item":
            continue
        item_id = el.get("id")
        href = el.get("href") or ""
        if not item_id or not href:
            continue
        manifest[item_id] = {
            "id": item_id,
            "href": href,
            "member": _resolve_member(opf_dir, href),
            "media_type": (el.get("media-type") or "").lower(),
            "properties": set((el.get("properties") or "").split()),
        }
    return manifest


def _resolve_selection_to_members(manifest: dict, opf_root,
                                  selected: Iterable[str]) -> set[str]:
    """把标记章节名映射到真实 XHTML manifest item 且在 spine 中的成员。

    无法映射（manifest 没有对应 XHTML 文档、或该文档不在 spine）的标记
    是结构错误：抛 ValueError 列出全部 offender，绝不静默丢弃个别章节——
    否则导出的「局部」成品会悄悄缺章。
    """
    spine_idrefs = {
        el.get("idref") for el in opf_root.iter()
        if _local_name(el.tag) == "itemref" and el.get("idref")
    }
    doc_items_by_href = {}
    for item in manifest.values():
        if item["media_type"] in _DOC_MEDIA_TYPES:
            doc_items_by_href.setdefault(unquote(item["href"]), item)
    resolved: set[str] = set()
    missing: list[str] = []
    for name in selected:
        item = doc_items_by_href.get(name)
        if item is None or item["id"] not in spine_idrefs:
            missing.append(name)
            continue
        resolved.add(item["member"])
    if missing:
        raise ValueError(
            "局部试译标记引用了包里不存在的章节："
            + "、".join(sorted(missing))
        )
    return resolved


def read_partial_selection(epub_path: str | Path) -> list[str] | None:
    """EPUB 带局部试译标记时返回选中章节文件名；无标记返回 None。

    标记损坏（ZIP/OPF/JSON 打不开）、有标记但 selected 为空、或章节名
    映射不到真实 XHTML manifest/spine 成员时抛 ValueError——调用方必须
    结构化失败，禁止回退成整本书转换。
    """
    with zipfile.ZipFile(str(epub_path)) as zf:
        _, opf_root, opf_dir = _parse_opf_parts(zf)
        selected = _marker_selection(zf, opf_root, opf_dir)
        if selected is None:
            return None
        _resolve_selection_to_members(
            _manifest_items(opf_root, opf_dir), opf_root, selected)
        return selected


def _parse_opf_parts(zf: zipfile.ZipFile):
    opf_path, opf_root = _parse_opf(zf)
    return opf_path, opf_root, posixpath.dirname(opf_path)


def _strip_links_to_removed(raw: bytes, doc_member: str,
                            removed_members: set[str]) -> bytes:
    """去掉指向被移除文档的 <a>/<area> href，保留锚文本与其余内容。"""
    from book_maker.loader.epub_loader import _parse_xhtml

    soup = _parse_xhtml(raw)
    doc_dir = posixpath.dirname(doc_member)
    changed = False
    for tag in soup.find_all(["a", "area"]):
        href = tag.get("href") or ""
        path_part = urldefrag(href)[0]
        if not path_part.strip() or urlsplit(path_part).scheme:
            continue
        target = posixpath.normpath(posixpath.join(doc_dir, unquote(path_part)))
        if target in removed_members:
            del tag["href"]
            changed = True
    if not changed:
        return raw
    return soup.encode()


# 脚注/尾注语义标记：目标元素（被 #fragment 指到的元素）必须明确声明，
# 普通跨章链接、目录链接、无语义的 id 锚点一律不算。
# 属性名同时覆盖 html.parser 的字面前缀形式与 lxml-xml 的展开 URI 形式。
_EPUB_TYPE_ATTRS = ("epub:type", "{http://www.idpf.org/2007/ops}type")
_NOTE_EPUB_TYPES = frozenset({"footnote", "endnote"})
_NOTE_ROLES = frozenset({"doc-footnote", "doc-endnote"})


def _attr_tokens(tag, attr_names) -> set[str]:
    tokens = set()
    for attr in attr_names:
        value = tag.get(attr)
        if isinstance(value, list):  # BeautifulSoup class 属性是列表
            tokens.update(str(v).strip().lower() for v in value if str(v).strip())
        elif value:
            tokens.update(str(value).strip().lower().split())
    return tokens


def _has_note_semantics(tag) -> bool:
    """目标元素是否带明确的脚注/尾注语义（EPUB 3 或 ARIA 词汇）。"""
    if _attr_tokens(tag, _EPUB_TYPE_ATTRS) & _NOTE_EPUB_TYPES:
        return True
    return bool(_attr_tokens(tag, ("role",)) & _NOTE_ROLES)


def _collect_note_document_members(zf: zipfile.ZipFile, manifest: dict,
                                   selected_members: set[str],
                                   candidate_members: set[str]) -> set[str]:
    """选中章节直接引用的脚注/尾注目标文档集合（不做传递闭包）。

    规则：只看选中章节里带 #fragment 的 <a href>，且目标元素必须带明确
    脚注/尾注语义（``epub:type=footnote/endnote``、ARIA
    ``role=doc-footnote/doc-endnote``，引用侧 noteref/doc-noteref 与之配对
    即为常见组合）。普通跨章链接、目录链接即使指向存在元素也不保留。
    这样脚注正文能进 Kindle 成品，而 note 文档自己的外链（如指向未选
    章节）仍会被去 href，不会把无关章节再次带入。
    """
    from book_maker.loader.epub_loader import _parse_xhtml

    note_members: set[str] = set()
    target_cache: dict[str, object] = {}
    for member in sorted(selected_members):
        if member not in zf.namelist():
            continue
        try:
            soup = _parse_xhtml(zf.read(member))
        except Exception:
            continue
        doc_dir = posixpath.dirname(member)
        for anchor in soup.find_all("a"):
            href = anchor.get("href") or ""
            path_part, fragment = urldefrag(href)
            if not path_part.strip() or urlsplit(path_part).scheme:
                continue
            if not fragment:
                continue
            target = posixpath.normpath(
                posixpath.join(doc_dir, unquote(path_part)))
            if target not in candidate_members:
                continue
            cached = target_cache.get(target)
            if cached is None:
                try:
                    cached = _parse_xhtml(zf.read(target))
                except Exception:
                    cached = False
                target_cache[target] = cached
            if cached is False:
                continue
            el = cached.find(id=fragment)
            if el is None or not _has_note_semantics(el):
                continue
            note_members.add(target)
    return note_members


def build_partial_kindle_input(src: str | Path, dest: str | Path) -> list[str]:
    """构建仅含选中章节（+ nav/封面/脚注目标/资源）的 Calibre 专用临时 EPUB。

    返回被移除文档的 manifest 相对文件名（供日志/测试核对）。源文件只读；
    ``dest`` 由调用方提供唯一临时路径并在失败/成功后清理。
    """
    with zipfile.ZipFile(str(src)) as zf:
        members = {info.filename for info in zf.infolist()}
        opf_path, opf_root, opf_dir = _parse_opf_parts(zf)
        selected = _marker_selection(zf, opf_root, opf_dir)
        if selected is None:
            raise ValueError("源 EPUB 没有有效的局部试译标记")
        manifest = _manifest_items(opf_root, opf_dir)
        # 结构校验：章节名必须一一映射到真实 XHTML manifest item + spine
        # 成员，否则抛 ValueError（与 read_partial_selection 同一契约）
        selected_members = _resolve_selection_to_members(
            manifest, opf_root, selected)
        doc_ids = {
            i for i, m in manifest.items()
            if m["media_type"] in _DOC_MEDIA_TYPES
        }
        # nav（EPUB 3 目录页，产物中已按裁剪后 TOC 重新生成，只含选中章节）
        # 与封面文档（legacy cover meta 指向的 XHTML）保持可用
        nav_members = {
            m["member"] for m in manifest.values()
            if "nav" in m["properties"]
        }
        cover_members = set()
        for el in opf_root.iter():
            if _local_name(el.tag) == "meta" and el.get("name") == "cover":
                item = manifest.get(el.get("content") or "")
                if item and item["media_type"] in _DOC_MEDIA_TYPES:
                    cover_members.add(item["member"])
        kept_members = selected_members | nav_members | cover_members
        removed_members = {
            manifest[i]["member"]
            for i in doc_ids
            if manifest[i]["member"] not in kept_members
        }
        # 选中章节直接引用的脚注/尾注目标文档（目标元素带明确语义）随
        # 正文一起保留，否则 Calibre 往返后 Kindle 成品缺脚注正文；只在
        # 未选文档里找，普通跨章/目录链接不受影响
        note_members = _collect_note_document_members(
            zf, manifest, selected_members, removed_members)
        kept_members |= note_members
        removed_members -= note_members
        # 包里未登记的文档类成员（stray）同样不能流入 Kindle 成品：
        # 读者不解析 manifest 之外的正文，但转换回转结果里会露出来
        stray_members = {
            name for name in members
            if name.lower().endswith(_DOC_EXTS)
            and name not in kept_members
            and name != opf_path
        }
        removed_members |= stray_members
        removed_ids = {
            i for i in doc_ids if manifest[i]["member"] in removed_members
        }

        # 保留文档内指向被移除文档的链接去掉 href、保留锚文本
        rewritten = {}
        for member in kept_members:
            if member not in members or not removed_members:
                continue
            if not member.lower().endswith(_DOC_EXTS):
                continue
            raw = zf.read(member)
            stripped = _strip_links_to_removed(raw, member, removed_members)
            if stripped != raw:
                rewritten[member] = stripped

        # OPF：删被移除文档的 manifest item / spine itemref / guide reference
        _prune_opf_document(opf_root, opf_dir, removed_ids, removed_members)
        new_opf = _lxml.tostring(
            opf_root.getroottree(), xml_declaration=True, encoding="UTF-8"
        )

        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as out:
            if MIMETYPE_PATH in members:
                out.writestr(
                    zipfile.ZipInfo(MIMETYPE_PATH),
                    zf.read(MIMETYPE_PATH),
                    compress_type=zipfile.ZIP_STORED,
                )
            for info in zf.infolist():
                name = info.filename
                if name == MIMETYPE_PATH or name == opf_path:
                    continue
                if name in removed_members:
                    continue
                content = rewritten.get(name)
                out.writestr(info, content if content is not None
                             else zf.read(name))
            out.writestr(opf_path, new_opf)

    return sorted(
        unquote(m["href"]) for m in manifest.values()
        if m["member"] in removed_members
    )


def _prune_opf_document(opf_root, opf_dir: str, removed_ids: set[str],
                        removed_members: set[str]) -> None:
    for el in list(opf_root.iter()):
        local = _local_name(el.tag)
        if local == "item" and el.get("id") in removed_ids:
            el.getparent().remove(el)
        elif local == "itemref" and el.get("idref") in removed_ids:
            el.getparent().remove(el)
        elif local == "reference":
            if _resolve_member(opf_dir, el.get("href") or "") in removed_members:
                el.getparent().remove(el)
    # 防御：裁剪后 spine 不能为空（标记保证至少有选中章节，正常不会触发）
    spine = None
    for el in opf_root.iter():
        if _local_name(el.tag) == "spine":
            spine = el
            break
    if spine is not None and len(spine) == 0:
        raise ValueError("裁剪后 spine 为空，无法作为 Calibre 输入")
