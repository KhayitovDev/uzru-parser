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
SUPPORTED_TYPES = (".pdf", ".docx", ".xlsx", ".md", ".markdown", ".txt")


class Parser:
    """Parse a file into a normalized :class:`Document`.

    Supports DOCX, XLSX (each visible sheet a heading and a table), Markdown and plain text
    (the same block model, so they chunk like DOCX), and PDF with the optional ``pdf`` extra
    (PyMuPDF). ``detect_tables`` toggles PDF table detection. ``layout_model`` (off by
    default; needs the ``layout`` extra) lets a small layout model correct the PDF pages the
    rules are unsure about: ``True`` uses the file named by ``UZRU_LAYOUT_MODEL`` (or one
    shipped with the package), a path names the ONNX file.
    """

    def __init__(self, detect_tables: bool = True, layout_model: bool | str | Path = False) -> None:
        self.detect_tables = detect_tables
        self.layout_model = layout_model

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
        "markdown", "txt", with or without the dot). ``name`` (optional) names the file for
        the document's source and id; with the file's path the result equals
        :meth:`parse` of that path."""
        suffix = _supported(kind if kind.startswith(".") else f".{kind}")
        path = Path(name) if name else Path(f"document{suffix}")
        if not data:
            raise DocumentError(f"{path.name} is empty")
        return self._read(suffix, path, data)

    def _read(self, suffix: str, path: Path, data: bytes | None) -> Document:
        if suffix == ".pdf":
            return _pdf_reader()(
                path, detect_tables=self.detect_tables, layout_model=self.layout_model, data=data
            )
        if suffix in (".md", ".markdown", ".txt"):
            assert data is not None
            if suffix == ".txt":
                return parse_text(data, str(path))
            return parse_markdown(data, str(path), suffix[1:])
        if suffix == ".xlsx":
            try:
                return parse_xlsx(path, data)
            except (BadZipFile, KeyError, ParseError, ValueError) as error:
                if isinstance(error, DocumentError):
                    raise
                raise DocumentError(f"{path.name} is not a valid XLSX file") from error
        try:
            return parse_docx(path, data)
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
