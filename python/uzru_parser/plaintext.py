"""Plain text (.txt): decoding shared with Markdown, and text lines into raw blocks.

A text file has no styles, so its structure is read from its lines: blank lines part
paragraphs, a short line numbered like a chapter or an article ("1-bob", "11¹-modda.",
"Статья 5.") or written in capitals is a heading candidate, a numbered or bulleted line
("1.", "1)", "a)", "9.3.3", "-") starts a list item, and two or more lines of "|"- or
tab-separated cells are a table. The text is kept as written (apostrophes, superscripts).
"""

from __future__ import annotations

import codecs
import re
import unicodedata
from pathlib import Path

from .assemble import assemble_document
from .models import BlockType, Document, Page
from .structure import RawBlock, build_blocks
from .text import numbering_info

#: Encodings tried in turn when a file has no byte-order mark; latin-1 reads any bytes.
FALLBACK_ENCODINGS = ("utf-8", "cp1251", "latin-1")
#: A heading stands on a line of its own and is no longer than this.
MAX_HEADING_CHARS = 150
#: Characters that start a list item in plain text.
ITEM_KINDS = ("decimal", "ordered", "bullet")
#: A delimiter row of a pipe table ("---|:---:|").
DELIMITER_ROW = re.compile(r"^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$")
UNESCAPED_PIPE = re.compile(r"(?<!\\)\|")
#: A line that is only a row number ("9.3.3"): a table copied out of Word into text puts
#: each cell on a line of its own, so the lines up to the next such number are one row.
ROW_NUMBER = re.compile(r"\d+(?:\.\d+)+\.?")


def decode_text(data: bytes, name: str) -> tuple[str, str]:
    """The file's text and the encoding it was read with: UTF-8 (with or without a byte-order
    mark), UTF-16 (only with its mark), else cp1251, else latin-1. Line endings become
    "\\n" and the text is NFC-normalized; nothing else changes."""
    from .parser import DocumentError

    if data.startswith(codecs.BOM_UTF8):
        candidates: tuple[str, ...] = ("utf-8-sig", *FALLBACK_ENCODINGS[1:])
    elif data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        candidates = ("utf-16",)
    else:
        candidates = FALLBACK_ENCODINGS
    for encoding in candidates:
        try:
            text = data.decode(encoding)
        except UnicodeDecodeError:
            continue
        if "\x00" in text:
            raise DocumentError(f"{name} is not a text file (it holds binary data)")
        text = text.replace("\r\n", "\n").replace("\r", "\n").lstrip("﻿")
        text = unicodedata.normalize("NFC", text)
        if not text.strip():
            raise DocumentError(f"{name} has no text")
        return text, encoding
    raise DocumentError(f"{name} cannot be decoded as text ({', '.join(candidates)} failed)")


def text_document(
    name: str, kind: str, raw_blocks: list[RawBlock], title: str | None, encoding: str
) -> Document:
    """The document of a Markdown or text file: one page, the text kept as written, the same
    block model as DOCX."""
    from .parser import DocumentError

    blocks = build_blocks(raw_blocks, page_layout=False, keep_text=True)
    if not blocks:
        raise DocumentError(f"{name} has no text")
    if title is None:
        title = next((b.text for b in blocks if b.type is BlockType.HEADING), None)
    return assemble_document(
        Path(name), kind, [Page(number=1)], blocks, title=title, extra={"encoding": encoding}
    )


def parse_text(data: bytes, name: str) -> Document:
    text, encoding = decode_text(data, name)
    return text_document(name, "txt", text_blocks(text), None, encoding)


def text_blocks(text: str) -> list[RawBlock]:
    blocks: list[RawBlock] = []
    for paragraph in re.split(r"\n\s*\n", text):
        lines = [line.rstrip() for line in paragraph.split("\n") if line.strip()]
        start = 0
        while start < len(lines):
            end = _table_end(lines, start)
            if end > start:
                blocks.append(_table(lines[start:end]))
                start = end
                continue
            end = start + 1
            while end < len(lines) and _table_end(lines, end) == end:
                end += 1
            blocks.extend(_line_blocks(lines[start:end]))
            start = end
    return blocks


def _line_blocks(lines: list[str]) -> list[RawBlock]:
    """Lines of one paragraph: a heading line or a list item starts a block of its own, any
    other line goes on with the block before (a hard-wrapped line)."""
    blocks: list[RawBlock] = []
    for line in lines:
        text = line.strip()
        if _heading_line(text):
            # A title in capitals has no number to rank it: it is a top-level heading.
            level = 1 if _capitals(text) else None
            blocks.append(RawBlock(text=text, page=1, heading_level=level))
            blocks.append(RawBlock(text="", page=1))  # nothing joins a heading
        elif _item_line(text):
            blocks.append(RawBlock(text=text, page=1, list_item=True))
        elif blocks and blocks[-1].text:
            blocks[-1].text = f"{blocks[-1].text} {text}"
        else:
            if blocks and not blocks[-1].text:
                blocks.pop()
            blocks.append(RawBlock(text=text, page=1))
    return [block for block in blocks if block.text]


def _heading_line(text: str) -> bool:
    if len(text) > MAX_HEADING_CHARS:
        return False
    numbering = numbering_info(text)
    if numbering is not None and numbering[0] == "keyword":
        return True
    return _capitals(text)


def _capitals(text: str) -> bool:
    """A title written in capitals ("I. UMUMIY QOIDALAR", "ЖАРИМАЛАР ТЎҒРИСИДА НИЗОМ")."""
    if len(text) > MAX_HEADING_CHARS:
        return False
    letters = [c for c in text if c.isalpha()]
    return len(letters) >= 3 and all(c.isupper() for c in letters)


def _item_line(text: str) -> bool:
    if ROW_NUMBER.fullmatch(text):
        return True  # a table row's number on a line of its own: its cells follow
    numbering = numbering_info(text)
    return numbering is not None and numbering[0] in ITEM_KINDS


def _cells(line: str) -> list[str] | None:
    """A line's cells when it is a table row: "|" between cells, or tabs."""
    if "|" in line:
        body = line.strip()
        body = body[1:] if body.startswith("|") else body
        body = body[:-1] if body.endswith("|") and not body.endswith("\\|") else body
        cells = [cell.strip().replace("\\|", "|") for cell in UNESCAPED_PIPE.split(body)]
    elif "\t" in line:
        cells = [cell.strip() for cell in line.strip("\n").split("\t")]
    else:
        return None
    return cells if len(cells) >= 2 else None


def _table_end(lines: list[str], start: int) -> int:
    """The end of the table that starts at ``lines[start]`` (two or more rows with the same
    separator), or ``start`` when there is none."""
    first = _cells(lines[start])
    if first is None:
        return start
    pipe = "|" in lines[start]
    end = start + 1
    while end < len(lines) and _cells(lines[end]) is not None and ("|" in lines[end]) == pipe:
        end += 1
    return end if end - start >= 2 else start


def _table(lines: list[str]) -> RawBlock:
    rows = [_cells(line) or [] for line in lines if not DELIMITER_ROW.match(line)]
    width = max(len(row) for row in rows)
    rows = [row + [""] * (width - len(row)) for row in rows]
    return RawBlock(text="", page=1, rows=rows, cells_exact=True)
