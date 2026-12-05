"""EPUB 封面提取（纯函数，import-safe）。

独立于 webui/server.py：零第三方依赖、零模块级副作用（不读配置、不建目录、
不写日志），可在测试收集期安全导入。server.py 的 /api/books/cover 路由与
磁盘缓存（依赖 version_key_for / RUNS_DIR）留在 server.py，本模块只负责
「从 EPUB 字节流中定位并读出封面」这一纯步骤。
"""

from __future__ import annotations

import posixpath
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Optional

# 只服务这些栅格格式；SVG 有脚本面、其余类型不用于封面，一律回落默认封面
COVER_MEDIA_ALLOWED = {"image/jpeg", "image/png", "image/gif", "image/webp"}
COVER_MAX_BYTES = 8 * 1024 * 1024

CONTAINER_NS = "{urn:oasis:names:tc:opendocument:xmlns:container}"
OPF_NS = "{http://www.idpf.org/2007/opf}"


def safe_zip_member_name(name: str) -> Optional[str]:
    """EPUB 内部成员名规范化；含 .. 或绝对路径的成员名直接拒绝（纵深防御）。"""
    if not name:
        return None
    normalized = posixpath.normpath(name.lstrip("/"))
    if normalized.startswith("..") or "/../" in f"/{normalized}" or normalized in ("", "."):
        return None
    return normalized


def epub_cover_bytes(p: Path) -> Optional[tuple[bytes, str]]:
    """从 EPUB 内提取封面 (bytes, media_type)：EPUB3 manifest properties=
    "cover-image" → EPUB2 <meta name="cover"> 指向的 manifest id →
    href 含 "cover" 的第一张图片。全部在内存中完成，ZIP 成员名经规范化校验。"""
    try:
        with zipfile.ZipFile(p) as zf:
            infos = {i.filename: i for i in zf.infolist()}
            container = zf.read("META-INF/container.xml")
            root = ET.fromstring(container)
            rootfile = root.find(f"{CONTAINER_NS}rootfiles/{CONTAINER_NS}rootfile")
            opf_name = rootfile.get("full-path") if rootfile is not None else None
            if not opf_name or opf_name not in infos:
                return None
            opf = ET.fromstring(zf.read(opf_name))
            opf_dir = posixpath.dirname(opf_name)

            items: dict[str, dict[str, str]] = {}
            for el in opf.iter():
                if el.tag == f"{OPF_NS}item":
                    attrs = dict(el.attrib)
                    if attrs.get("id"):
                        items[attrs["id"]] = attrs

            def resolve(item_attrs: dict[str, str]) -> Optional[tuple[bytes, str]]:
                href, media = item_attrs.get("href"), (item_attrs.get("media-type") or "")
                if not href or media not in COVER_MEDIA_ALLOWED:
                    return None
                member = safe_zip_member_name(posixpath.normpath(
                    posixpath.join(opf_dir, href) if opf_dir else href))
                info = infos.get(member) if member else None
                if info is None or info.file_size > COVER_MAX_BYTES:
                    return None
                data = zf.read(member)
                if len(data) != info.file_size:
                    return None
                return data, media

            # 1) EPUB3: properties 含 cover-image
            for attrs in items.values():
                if "cover-image" in (attrs.get("properties") or "").split():
                    got = resolve(attrs)
                    if got:
                        return got
            # 2) EPUB2: guide/meta name=cover → id
            for el in opf.iter():
                if el.tag == f"{OPF_NS}meta" and el.get("name") == "cover":
                    attrs = items.get(el.get("content") or "")
                    if attrs:
                        got = resolve(attrs)
                        if got:
                            return got
            # 3) 约定俗成：href 含 cover 的第一张图
            for attrs in items.values():
                if attrs.get("media-type") in COVER_MEDIA_ALLOWED \
                        and "cover" in (attrs.get("href") or "").lower():
                    got = resolve(attrs)
                    if got:
                        return got
    except Exception:
        return None
    return None
