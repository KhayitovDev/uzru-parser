"""Pictures to read with OCR outside PDF: images inside DOCX and XLSX files, and image files.

A PNG is given to the OCR model as it is when PyMuPDF is not installed; any other kind
(JPEG, TIFF, BMP, WebP, GIF) is opened with PyMuPDF, which also resizes and turns pictures.
EMF and WMF (vector pictures of Office) cannot be rendered and are skipped with a warning.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import ocr as ocr_reading
from .assemble import assemble_document
from .markdown import ocr_blocks
from .models import Document, Page
from .structure import RawBlock, build_blocks, document_title
from .text import CleanStats

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
#: Office vector pictures: no renderer for them without LibreOffice.
VECTOR_KINDS = ("emf", "wmf")
EMU_PER_POINT = 12700


def picture_kind(data: bytes) -> str:
    """The picture's format from its first bytes ("png", "jpeg", ..., or "unknown")."""
    if data.startswith(PNG_SIGNATURE):
        return "png"
    if data.startswith(b"\xff\xd8"):
        return "jpeg"
    if data[:4] in (b"II*\x00", b"MM\x00*"):
        return "tiff"
    if data.startswith(b"BM"):
        return "bmp"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data[:4] == b"\x01\x00\x00\x00" and data[40:44] == b" EMF":
        return "emf"
    if data[:4] in (b"\xd7\xcd\xc6\x9a", b"\x01\x00\x09\x00", b"\x02\x00\x09\x00"):
        return "wmf"
    return "unknown"


def png_size(data: bytes) -> tuple[int, int] | None:
    """A PNG's width and height from its header."""
    if not data.startswith(PNG_SIGNATURE) or len(data) < 24:
        return None
    width, height = struct.unpack(">II", data[16:24])
    return width, height


@dataclass
class Picture:
    """A picture found in a file: its bytes, the page it is on, its shown size in points
    (when the file gives it), and where its text goes (an index among the raw blocks)."""

    data: bytes
    page: int
    size: tuple[float, float] | None
    position: int


@dataclass
class PictureTexts:
    """What OCR read from a file's pictures."""

    blocks: dict[int, list[RawBlock]]  # position -> the text's raw blocks
    reports: dict[int, dict[str, object]]  # page -> Page.extra["ocr"]
    skipped: list[int]  # pages of pictures that could not be read (EMF, WMF, unknown)

    def place(self, raws: list[RawBlock]) -> list[RawBlock]:
        """``raws`` with each picture's text at its position."""
        placed: list[RawBlock] = []
        for index in range(len(raws) + 1):
            placed.extend(self.blocks.get(index, []))
            if index < len(raws):
                placed.append(raws[index])
        return ocr_reading.join_tables(placed)

    def skipped_extra(self) -> dict[str, object]:
        if not self.skipped:
            return {}
        pages = sorted(set(self.skipped))
        return {"ocr_pictures_skipped": {"count": len(self.skipped), "pages": pages}}


def read_pictures(
    pictures: list[Picture],
    settings: ocr_reading.OcrSettings,
    page_area: float | None,
) -> PictureTexts:
    """Read the pictures large enough to hold text: ``settings.min_picture`` of the page's
    area (``page_area`` in points, when the file has pages) and MIN_PICTURE_PIXELS on the
    short side. Smaller ones (logos, stamps, icons) are left alone."""
    wanted: dict[int, Picture] = {}
    skipped: list[int] = []
    for key, picture in enumerate(pictures):
        if not _large_enough(picture, settings.min_picture, page_area):
            continue
        if picture_kind(picture.data) in (*VECTOR_KINDS, "unknown"):
            skipped.append(picture.page)
            continue
        wanted[key] = picture
    texts = PictureTexts({}, {}, skipped)
    if not wanted:
        return texts
    results = ocr_reading.read_all(
        sorted(wanted),
        lambda key, long_side, rotation: render(wanted[key].data, long_side, rotation),
        settings,
        page_of=lambda key: wanted[key].page,
        turn_of=lambda key: turn(wanted[key].data),
    )
    by_page: dict[int, list[ocr_reading.PageText]] = {}
    for key in sorted(results):
        picture, result = wanted[key], results[key]
        by_page.setdefault(picture.page, []).append(result)
        if result.text.strip():
            texts.blocks.setdefault(picture.position, []).extend(
                ocr_blocks(result.text, picture.page)
            )
    for page, page_texts in by_page.items():
        texts.reports[page] = ocr_reading.ocr_report(page_texts, whole_page=False)
    return texts


def _large_enough(picture: Picture, share: float, page_area: float | None) -> bool:
    if picture.size is not None and page_area:
        width, height = picture.size
        return ocr_reading.large_picture((0.0, 0.0, width, height), page_area, share)
    pixels = png_size(picture.data)
    if pixels is None and picture.size is not None:  # shown size, at the rendering dpi
        scale = ocr_reading.RENDER_DPI / 72
        pixels = (round(picture.size[0] * scale), round(picture.size[1] * scale))
    if pixels is None:
        pixels = image_pixels(picture.data)
    return pixels is not None and min(pixels) >= ocr_reading.MIN_PICTURE_PIXELS


def image_pixels(data: bytes) -> tuple[int, int] | None:
    """A picture's size in pixels (PNG from its header, others with PyMuPDF if installed)."""
    size = png_size(data)
    if size is not None:
        return size
    pymupdf = _pymupdf(required=False)
    if pymupdf is None:
        return None
    from .pdf import _PYMUPDF_LOCK

    with _PYMUPDF_LOCK:
        try:
            pixmap = pymupdf.Pixmap(data)
        except (RuntimeError, ValueError):
            return None
        return pixmap.width, pixmap.height


def render(
    data: bytes, long_side: int | None, rotation: int, frame: int = 0
) -> tuple[bytes, int, int]:
    """The picture (``frame`` of a multi-page TIFF) as a PNG sized for reading. Without
    PyMuPDF a PNG goes as it is; any other kind needs it."""
    kind = picture_kind(data)
    pymupdf = _pymupdf(required=kind != "png")
    if pymupdf is None:
        size = png_size(data)
        assert size is not None
        return data, size[0], size[1]
    from .pdf import _PYMUPDF_LOCK

    with _PYMUPDF_LOCK:
        document = pymupdf.open(stream=data, filetype=_FILETYPES.get(kind, kind))
        try:
            page = document.load_page(frame)
            # The page's points are the image's pixels at the image's own resolution.
            info = page.get_image_info()
            width = info[0]["width"] if info else page.rect.width
            height = info[0]["height"] if info else page.rect.height
            per_point = width / max(page.rect.width, 1.0)
            scale = ocr_reading.render_scale(width, height, long_side, None) * per_point
            matrix = pymupdf.Matrix(scale, scale).prerotate(rotation)
            pixmap = page.get_pixmap(matrix=matrix, alpha=False)
            return pixmap.tobytes("png"), pixmap.width, pixmap.height
        finally:
            document.close()


def turn(data: bytes, frame: int = 0) -> int | None:
    """How far the picture must be turned to read it (see :func:`.ocr.turn_needed`); 0
    without PyMuPDF (the picture is then given as it is)."""
    pymupdf = _pymupdf(required=False)
    if pymupdf is None:
        return 0
    from .pdf import _PYMUPDF_LOCK

    kind = picture_kind(data)
    with _PYMUPDF_LOCK:
        document = pymupdf.open(stream=data, filetype=_FILETYPES.get(kind, kind))
        try:
            page = document.load_page(frame)
            scale = ocr_reading.CHECK_LONG_SIDE / max(page.rect.width, page.rect.height, 1.0)
            pixmap = page.get_pixmap(
                matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csGRAY, alpha=False
            )
            grey, width, height = bytes(pixmap.samples), pixmap.width, pixmap.height
        finally:
            document.close()
    return ocr_reading.turn_needed(grey, width, height)


def frame_count(data: bytes) -> int:
    """How many pages an image file holds (a multi-page TIFF); 1 without PyMuPDF."""
    if picture_kind(data) == "png":
        return 1
    pymupdf = _pymupdf(required=False)
    if pymupdf is None:
        return 1
    from .pdf import _PYMUPDF_LOCK

    kind = picture_kind(data)
    with _PYMUPDF_LOCK:
        try:
            document = pymupdf.open(stream=data, filetype=_FILETYPES.get(kind, kind))
        except (RuntimeError, ValueError):
            return 1
        try:
            return max(int(document.page_count), 1)
        finally:
            document.close()


_FILETYPES = {"jpeg": "jpg", "tiff": "tiff", "unknown": "png"}


def _pymupdf(required: bool) -> Any:
    try:
        import pymupdf
    except ImportError as error:
        if required:
            from .parser import PDF_EXTRA_MESSAGE

            raise ImportError(PDF_EXTRA_MESSAGE) from error
        return None
    return pymupdf


def emu_size(cx: str | None, cy: str | None) -> tuple[float, float] | None:
    """A shown size in EMU (Office's unit) as points."""
    try:
        return int(cx or "") / EMU_PER_POINT, int(cy or "") / EMU_PER_POINT
    except ValueError:
        return None


#: Image files read as documents, by suffix, and their format's name.
IMAGE_SUFFIXES = {
    ".png": "png",
    ".jpg": "jpeg",
    ".jpeg": "jpeg",
    ".tif": "tiff",
    ".tiff": "tiff",
    ".bmp": "bmp",
    ".webp": "webp",
}


def parse_image(
    path: str | Path, data: bytes, ocr: ocr_reading.OcrSettings | None = None
) -> Document:
    """An image file as a document: each page (a TIFF may hold several) read with ``ocr``.
    Without ``ocr`` the pages are there, empty and marked ``needs_ocr``."""
    path = Path(path)
    kind = IMAGE_SUFFIXES.get(path.suffix.lower(), picture_kind(data))
    count = frame_count(data)
    pages = [Page(number=number, needs_ocr=True) for number in range(1, count + 1)]
    raw_blocks: list[RawBlock] = []
    if ocr is not None:
        results = ocr_reading.read_all(
            list(range(1, count + 1)),
            lambda key, long_side, rotation: render(data, long_side, rotation, key - 1),
            ocr,
            turn_of=lambda key: turn(data, key - 1),
        )
        for number in sorted(results):
            result = results[number]
            if result.text.strip():
                raw_blocks.extend(ocr_blocks(result.text, number))
            pages[number - 1].needs_ocr = False
            pages[number - 1].extra["ocr"] = ocr_reading.ocr_report([result], whole_page=True)
    stats = CleanStats()
    blocks = build_blocks(
        ocr_reading.join_tables(raw_blocks), stats=stats, text_is_clean=True, page_layout=False
    )
    return assemble_document(
        path, kind, pages, blocks, title=document_title(blocks), extra=stats.as_dict()
    )
