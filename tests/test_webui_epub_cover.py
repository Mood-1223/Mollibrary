from __future__ import annotations

from zipfile import ZIP_STORED, ZipFile

from webui.routers.epub_cover import epub_cover_bytes, safe_zip_member_name


CONTAINER = b'''<?xml version="1.0" encoding="UTF-8"?>
<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">
  <rootfiles><rootfile full-path="OPS/package.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>'''


def make_epub(path, *, href: str = "images/cover.png", payload: bytes = b"synthetic-cover") -> None:
    opf = f'''<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>Fixture</dc:title></metadata>
  <manifest><item id="cover" href="{href}" media-type="image/png" properties="cover-image"/></manifest>
  <spine/>
</package>'''.encode()
    with ZipFile(path, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip", compress_type=ZIP_STORED)
        archive.writestr("META-INF/container.xml", CONTAINER)
        archive.writestr("OPS/package.opf", opf)
        if not href.startswith(".."):
            archive.writestr(f"OPS/{href}", payload)


def test_extracts_epub3_cover_image_from_synthetic_book(tmp_path):
    source = tmp_path / "fixture.epub"
    make_epub(source)

    assert epub_cover_bytes(source) == (b"synthetic-cover", "image/png")


def test_rejects_cover_href_that_escapes_epub_root(tmp_path):
    source = tmp_path / "unsafe.epub"
    make_epub(source, href="../../outside.png")

    assert epub_cover_bytes(source) is None


def test_normalizes_member_names_without_allowing_parent_traversal():
    assert safe_zip_member_name("OPS/images/cover.png") == "OPS/images/cover.png"
    assert safe_zip_member_name("../../outside.png") is None
