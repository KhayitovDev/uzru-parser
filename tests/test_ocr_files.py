"""OCR of pictures in DOCX and XLSX files, and of image files."""

from __future__ import annotations

import importlib
import io
import sys
import zipfile
from pathlib import Path

import docx
import pymupdf
import pytest
from docx.shared import Inches
from test_ocr import FakeOcr
from test_xlsx import RELS, workbook
from uzru_parser import BlockType, DocumentError, OcrImage, Parser

PAGE_TEXT = "Kredit shartnomasi bank va mijoz oʻrtasida tuziladi."


def picture(width: int = 800, height: int = 1100, kind: str = "png") -> bytes:
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, width, height), False)
    pixmap.clear_with(220)
    return pixmap.tobytes(kind)


def docx_file(path: Path, pictures: list[tuple[bytes, float]], floating: bool = False) -> Path:
    """A DOCX with a paragraph before and after each picture (width in inches)."""
    document = docx.Document()
    for number, (data, width) in enumerate(pictures, start=1):
        document.add_paragraph(f"Matn {number} rasmdan oldin.")
        document.add_picture(io.BytesIO(data), width=Inches(width))
        document.add_paragraph(f"Matn {number} rasmdan keyin.")
    if floating:  # the reader looks only at the size and the image: an anchor is enough
        for inline in document.element.body.iter(
            "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}inline"
        ):
            inline.tag = inline.tag.replace("inline", "anchor")
    document.save(str(path))
    return path


def test_a_page_sized_picture_in_a_docx_is_read_where_it_stands(tmp_path: Path) -> None:
    path = docx_file(tmp_path / "scan.docx", [(picture(), 6.0)])
    fake = FakeOcr({1: "# 1-BOB. UMUMIY QOIDALAR\n\n" + PAGE_TEXT})
    document = Parser(ocr=fake).parse(path)
    assert len(fake.calls) == 1
    texts = [b.text for b in document.blocks]
    assert texts == [
        "Matn 1 rasmdan oldin.",
        "1-BOB. UMUMIY QOIDALAR",
        PAGE_TEXT,
        "Matn 1 rasmdan keyin.",
    ]
    assert document.blocks[1].type is BlockType.HEADING
    assert document.blocks[1].extra["source"] == "ocr"
    assert document.pages[0].extra["ocr"]["status"] == "read"


def test_a_floating_picture_is_read_too(tmp_path: Path) -> None:
    path = docx_file(tmp_path / "float.docx", [(picture(), 6.0)], floating=True)
    fake = FakeOcr({1: PAGE_TEXT})
    assert PAGE_TEXT in Parser(ocr=fake).parse(path).text


def test_a_logo_is_not_read(tmp_path: Path) -> None:
    path = docx_file(tmp_path / "logo.docx", [(picture(200, 200), 0.8)])
    fake = FakeOcr({1: PAGE_TEXT})
    document = Parser(ocr=fake).parse(path)
    assert not fake.calls
    assert "ocr" not in document.pages[0].extra


def test_without_ocr_a_docx_is_unchanged(tmp_path: Path) -> None:
    path = docx_file(tmp_path / "scan.docx", [(picture(), 6.0)])
    plain = Parser().parse(path)
    assert [b.text for b in plain.blocks] == ["Matn 1 rasmdan oldin.", "Matn 1 rasmdan keyin."]


def test_an_emf_picture_is_skipped_with_a_warning(tmp_path: Path) -> None:
    path = docx_file(tmp_path / "emf.docx", [(picture(), 6.0)])
    emf = b"\x01\x00\x00\x00" + b"\x00" * 36 + b" EMF" + b"\x00" * 64
    with zipfile.ZipFile(path) as source:
        members = {name: source.read(name) for name in source.namelist()}
    media = next(name for name in members if name.startswith("word/media/"))
    members[media] = emf
    with zipfile.ZipFile(path, "w") as target:
        for name, data in members.items():
            target.writestr(name, data)
    fake = FakeOcr({1: PAGE_TEXT})
    document = Parser(ocr=fake).parse(path)
    assert not fake.calls
    warnings = document.metadata.extra["quality"]["warnings"]
    assert {"code": "ocr_pictures_skipped", "count": 1, "pages": [1]} in warnings


@pytest.mark.parametrize("error", [TimeoutError("slow"), KeyError("choices")])
def test_an_ocr_error_in_a_docx_comes_out_unchanged(tmp_path: Path, error: Exception) -> None:
    path = docx_file(tmp_path / "scan.docx", [(picture(), 6.0)])

    def failing(image: OcrImage) -> str:
        raise error

    with pytest.raises(type(error)) as caught:
        Parser(ocr=failing).parse(path)
    assert caught.value is error and not isinstance(caught.value, DocumentError)


def xlsx_with_picture(path: Path, data: bytes, cx: int, cy: int) -> Path:
    workbook(path, [("Hisobot", '<row r="1"><c r="A1" t="s"><v>0</v></c></row>', [], False)])
    drawing = (
        '<xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"'
        ' xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
        f' xmlns:r="{RELS}"><xdr:oneCellAnchor><xdr:from><xdr:col>0</xdr:col><xdr:row>2</xdr:row>'
        f'</xdr:from><xdr:ext cx="{cx}" cy="{cy}"/><xdr:pic><xdr:blipFill>'
        '<a:blip r:embed="p1"><a:extLst><a:ext uri="{28A0092B-C50C-407E-A947-70E740481C1C}"/>'
        "</a:extLst></a:blip></xdr:blipFill><xdr:spPr><a:xfrm><a:off x='0' y='0'/>"
        f'<a:ext cx="{cx}" cy="{cy}"/></a:xfrm></xdr:spPr></xdr:pic></xdr:oneCellAnchor>'
        "</xdr:wsDr>"
    )
    rels = '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    with zipfile.ZipFile(path, "a") as archive:
        archive.writestr(
            "xl/worksheets/_rels/sheet1.xml.rels",
            f'{rels}<Relationship Id="d1" Type="{RELS}/drawing" '
            'Target="../drawings/drawing1.xml"/></Relationships>',
        )
        archive.writestr("xl/drawings/drawing1.xml", drawing)
        archive.writestr(
            "xl/drawings/_rels/drawing1.xml.rels",
            f'{rels}<Relationship Id="p1" Type="{RELS}/image" '
            'Target="../media/image1.png"/></Relationships>',
        )
        archive.writestr("xl/media/image1.png", data)
    return path


def test_a_picture_on_a_sheet_is_read_under_its_heading(tmp_path: Path) -> None:
    path = xlsx_with_picture(tmp_path / "sheet.xlsx", picture(), 6 * 914400, 8 * 914400)
    fake = FakeOcr({1: PAGE_TEXT})
    document = Parser(ocr=fake).parse(path)
    assert len(fake.calls) == 1
    assert document.blocks[0].text == "Hisobot"
    assert document.blocks[1].text == PAGE_TEXT
    assert Parser().parse(path).to_dict()["blocks"][1:] == document.to_dict()["blocks"][2:]


def test_a_small_picture_on_a_sheet_is_not_read(tmp_path: Path) -> None:
    path = xlsx_with_picture(tmp_path / "logo.xlsx", picture(100, 60), 914400 // 2, 914400 // 3)
    fake = FakeOcr({1: PAGE_TEXT})
    Parser(ocr=fake).parse(path)
    assert not fake.calls


def test_an_image_file_without_ocr_is_an_empty_page_needing_it() -> None:
    document = Parser().parse_bytes(picture(), "png", "scan.png")
    assert not document.blocks
    assert document.pages[0].needs_ocr
    assert document.metadata.format == "png"


@pytest.mark.parametrize("kind", ["png", "jpg", "jpeg"])
def test_an_image_file_is_read(kind: str) -> None:
    data = picture(1000, 1400, "jpeg" if kind != "png" else "png")
    fake = FakeOcr({1: "# I. UMUMIY QOIDALAR\n\n" + PAGE_TEXT})
    document = Parser(ocr=fake).parse_bytes(data, kind, f"scan.{kind}")
    assert [b.text for b in document.blocks] == ["I. UMUMIY QOIDALAR", PAGE_TEXT]
    assert not document.pages[0].needs_ocr
    image = fake.calls[0]
    assert image.png.startswith(b"\x89PNG") and max(image.width, image.height) == 1600


def test_a_multi_page_tiff_is_read_page_by_page(tmp_path: Path) -> None:
    pages = [pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 900, 1200), False) for _ in "ab"]
    for page in pages:
        page.clear_with(230)
    tiff = _tiff(pages)
    fake = FakeOcr({1: "Birinchi sahifa matni toʻliq.", 2: "Ikkinchi sahifa matni toʻliq."})
    document = Parser(ocr=fake).parse_bytes(tiff, "tiff", "scan.tiff")
    assert [b.page for b in document.blocks] == [1, 2]
    assert [p.extra["ocr"]["status"] for p in document.pages] == ["read", "read"]


def _tiff(pixmaps: list[pymupdf.Pixmap]) -> bytes:
    """A multi-page TIFF without Pillow: uncompressed RGB strips, one IFD per page."""
    import struct

    out = bytearray(b"II*\x00\x00\x00\x00\x00")
    previous_link = 4
    for pixmap in pixmaps:
        samples = bytes(pixmap.samples)
        data_offset = len(out)
        out += samples
        if len(out) % 2:
            out += b"\x00"
        bits_offset = len(out)
        out += struct.pack("<HHH", 8, 8, 8)
        ifd_offset = len(out)
        struct.pack_into("<I", out, previous_link, ifd_offset)
        entries = [
            (256, 4, 1, pixmap.width),
            (257, 4, 1, pixmap.height),
            (258, 3, 3, bits_offset),
            (259, 3, 1, 1),
            (262, 3, 1, 2),
            (273, 4, 1, data_offset),
            (277, 3, 1, 3),
            (278, 4, 1, pixmap.height),
            (279, 4, 1, len(samples)),
        ]
        out += struct.pack("<H", len(entries))
        for tag, kind, count, value in entries:
            out += struct.pack("<HHII", tag, kind, count, value)
        previous_link = len(out)
        out += b"\x00\x00\x00\x00"
    return bytes(out)


@pytest.fixture
def without_pymupdf(monkeypatch: pytest.MonkeyPatch) -> object:
    monkeypatch.setitem(sys.modules, "pymupdf", None)
    for name in [m for m in sys.modules if m == "uzru_parser" or m.startswith("uzru_parser.")]:
        if name != "uzru_parser._core":
            monkeypatch.delitem(sys.modules, name)
    return importlib.import_module("uzru_parser")


def test_a_png_is_read_without_pymupdf(without_pymupdf: object) -> None:
    fake = FakeOcr({1: PAGE_TEXT})
    parser = without_pymupdf.Parser(ocr=fake)  # type: ignore[attr-defined]
    document = parser.parse_bytes(picture(), "png", "scan.png")
    assert document.text == PAGE_TEXT
    assert (fake.calls[0].width, fake.calls[0].height) == (800, 1100)


def test_a_jpeg_without_pymupdf_explains_the_extra(without_pymupdf: object) -> None:
    parser = without_pymupdf.Parser(ocr=FakeOcr({}))  # type: ignore[attr-defined]
    with pytest.raises(ImportError, match=r"uzru-parser\[pdf\]"):
        parser.parse_bytes(picture(kind="jpeg"), "jpg", "scan.jpg")


def test_a_docx_with_a_jpeg_without_pymupdf_explains_the_extra(
    without_pymupdf: object, tmp_path: Path
) -> None:
    path = docx_file(tmp_path / "scan.docx", [(picture(kind="jpeg"), 6.0)])
    plain = without_pymupdf.Parser()  # type: ignore[attr-defined]
    assert plain.parse(path).blocks  # without OCR nothing needs PyMuPDF
    parser = without_pymupdf.Parser(ocr=FakeOcr({}))  # type: ignore[attr-defined]
    with pytest.raises(ImportError, match=r"uzru-parser\[pdf\]"):
        parser.parse(path)
