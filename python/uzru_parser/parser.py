"""Public parsing entry points."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from docx.opc.exceptions import PackageNotFoundError

from .docx import parse_docx
from .markdown import parse_markdown
from .models import Document
from .ocr import MIN_PICTURE_SHARE, OcrFailure, OcrFunction, OcrSettings
from .pictures import IMAGE_SUFFIXES, parse_image
from .plaintext import parse_text
from .xlsx import parse_xlsx


class DocumentError(ValueError):
    """The file cannot be read as a document: empty, damaged, password-protected or of an
    unsupported type."""


PDF_EXTRA_MESSAGE = (
    "PDF support needs the optional PyMuPDF dependency: "
    'pip install "uzru-parser[pdf]". Note that PyMuPDF is licensed under AGPL-3.0 '
    "(or a commercial licence from Artifex)."
)


#: The file types :class:`Parser` reads, by suffix (letter case does not matter).
SUPPORTED_TYPES = (".pdf", ".docx", ".xlsx", ".md", ".markdown", ".txt", *IMAGE_SUFFIXES)


class Parser:
    """Parse a file into a normalized :class:`Document`.

    Supports DOCX, XLSX (each visible sheet a heading and a table), Markdown and plain text
    (the same block model, so they chunk like DOCX), PDF with the optional ``pdf`` extra
    (PyMuPDF), and image files (read with ``ocr``; PNG works without PyMuPDF, the other
    image types need the ``pdf`` extra). ``detect_tables`` toggles PDF table detection.
    ``layout_model`` (off by default; needs the ``layout`` extra) lets a small layout model
    correct the PDF pages the rules are unsure about: ``True`` uses the file named by
    ``UZRU_LAYOUT_MODEL`` (or one shipped with the package), a path names the ONNX file.

    ``ocr`` (off by default) is a function that reads one image with the caller's OCR model:
    it takes an :class:`~uzru_parser.OcrImage` and returns the text (Markdown or plain), or
    an :class:`~uzru_parser.OcrResult`; :func:`~uzru_parser.openai_ocr` makes one for any
    OpenAI-compatible server. Scanned pages and large pictures are then read with it.
    ``ocr_workers`` calls it from that many threads at once; ``on_ocr_progress(done, total)``
    is called on the calling thread, first with ``(0, total)``; a picture is read when it
    covers ``ocr_min_picture`` of its page or more. An exception raised by ``ocr`` leaves
    :meth:`parse` as it is, unchanged.
    """

    def __init__(
        self,
        detect_tables: bool = True,
        layout_model: bool | str | Path = False,
        ocr: OcrFunction | None = None,
        ocr_workers: int = 1,
        on_ocr_progress: Callable[[int, int], None] | None = None,
        ocr_min_picture: float = MIN_PICTURE_SHARE,
    ) -> None:
        if ocr_workers < 1:
            raise ValueError("ocr_workers must be at least 1")
        self.detect_tables = detect_tables
        self.layout_model = layout_model
        self.ocr = ocr
        self.ocr_workers = ocr_workers
        self.on_ocr_progress = on_ocr_progress
        self.ocr_min_picture = ocr_min_picture

    def parse(self, path: str | Path) -> Document:
        path = Path(path)
        suffix = _supported(path.suffix)
        if not path.is_file():
            raise FileNotFoundError(f"No such file: {str(path)!r}")
        if path.stat().st_size == 0:
            raise DocumentError(f"{path.name} is empty")
        if suffix in (".pdf", ".docx"):
            return self._read(suffix, path, None)
        return self._read(suffix, path, path.read_bytes())

    def parse_bytes(self, data: bytes, kind: str, name: str | None = None) -> Document:
        """Parse a file's content: ``kind`` is its type ("pdf", "docx", "xlsx", "md",
        "markdown", "txt", or an image: "png", "jpg", "jpeg", "tif", "tiff", "bmp", "webp";
        with or without the dot). ``name`` (optional) names the file for
        the document's source and id; with the file's path the result equals
        :meth:`parse` of that path."""
        suffix = _supported(kind if kind.startswith(".") else f".{kind}")
        path = Path(name) if name else Path(f"document{suffix}")
        if not data:
            raise DocumentError(f"{path.name} is empty")
        return self._read(suffix, path, data)

    def _read(self, suffix: str, path: Path, data: bytes | None) -> Document:
        try:
            return self._read_file(suffix, path, data)
        except OcrFailure as failure:
            error = failure.error
        # Raised outside the handler, the caller's exception keeps its own cause and context.
        raise error

    def _ocr_settings(self) -> OcrSettings | None:
        if self.ocr is None:
            return None
        return OcrSettings(self.ocr, self.ocr_workers, self.on_ocr_progress, self.ocr_min_picture)

    def _read_file(self, suffix: str, path: Path, data: bytes | None) -> Document:
        if suffix == ".pdf":
            return _pdf_reader()(
                path,
                detect_tables=self.detect_tables,
                layout_model=self.layout_model,
                data=data,
                ocr=self._ocr_settings(),
            )
        if suffix in IMAGE_SUFFIXES:
            assert data is not None
            return parse_image(path, data, self._ocr_settings())
        if suffix in (".md", ".markdown", ".txt"):
            assert data is not None
            if suffix == ".txt":
                return parse_text(data, str(path))
            return parse_markdown(data, str(path), suffix[1:])
        if suffix == ".xlsx":
            try:
                return parse_xlsx(path, data, self._ocr_settings())
            except (BadZipFile, KeyError, ParseError, ValueError) as error:
                if isinstance(error, DocumentError):
                    raise
                raise DocumentError(f"{path.name} is not a valid XLSX file") from error
        try:
            return parse_docx(path, data, self._ocr_settings())
        except (PackageNotFoundError, BadZipFile, KeyError) as error:
            raise DocumentError(f"{path.name} is not a valid DOCX file") from error


def _supported(suffix: str) -> str:
    suffix = suffix.lower()
    if suffix not in SUPPORTED_TYPES:
        raise DocumentError(
            f"Unsupported file type: {suffix!r} (supported: {', '.join(SUPPORTED_TYPES)})"
        )
    return suffix


def _pdf_reader() -> Callable[..., Document]:
    """The PDF reader, imported on first use so the package works without PyMuPDF."""
    try:
        from .pdf import parse_pdf
    except ImportError as error:  # PyMuPDF missing or unusable
        raise ImportError(PDF_EXTRA_MESSAGE) from error
    return parse_pdf


def parse(path: str | Path) -> Document:
    """Shortcut for ``Parser().parse(path)``."""
    return Parser().parse(path)
