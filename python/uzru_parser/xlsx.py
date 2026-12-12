"""XLSX extraction: every visible sheet as a heading and a table, read from the file's XML.

The cells go into the same raw blocks as a DOCX table, so headers, merged cells, empty rows
and columns, and chunking are handled by the shared pipeline. A formula cell gives the value
Excel stored for it (what the user sees), never the formula. Sheets are streamed, so a large
workbook is read row by row.
"""

from __future__ import annotations

import datetime as dt
import posixpath
import re
from io import BytesIO
from pathlib import Path
from typing import IO
from xml.etree.ElementTree import Element, fromstring, iterparse
from zipfile import ZipFile

from .assemble import assemble_document
from .models import Document, Page
from .ocr import OcrSettings
from .pictures import Picture, emu_size, read_pictures
from .structure import RawBlock, build_blocks, document_title
from .text import CleanStats, compound_pairs

#: Excel writes characters XML cannot hold as "_x000D_" (carriage return) and the like.
ESCAPED_CHARACTER = re.compile(r"_x([0-9A-Fa-f]{4})_")
CELL_REFERENCE = re.compile(r"([A-Z]+)(\d+)")
#: Built-in number formats (ECMA-376, 18.8.30) that change how a number reads.
BUILTIN_FORMATS = {
    1: "0",
    2: "0.00",
    3: "#,##0",
    4: "#,##0.00",
    9: "0%",
    10: "0.00%",
    11: "0.00E+00",
    **dict.fromkeys((14, 15, 16, 17), "dd.mm.yyyy"),
    18: "h:mm",
    19: "h:mm:ss",
    20: "h:mm",
    21: "h:mm:ss",
    22: "dd.mm.yyyy h:mm",
    45: "mm:ss",
    46: "[h]:mm:ss",
    47: "mm:ss",
}
#: Quoted text, escaped characters and [colour]/[$-419] tags in a format code: no format
#: tokens.
FORMAT_LITERALS = re.compile(r'"[^"]*"|\\.|\[[^\]]*\]')
#: Day 0 of Excel's date serials; the 1900 system counts a 29 February 1900 that never was,
#: which this base absorbs for every date after February 1900.
EPOCH_1900 = dt.datetime(1899, 12, 30)
EPOCH_1904 = dt.datetime(1904, 1, 1)


def parse_xlsx(
    path: str | Path, data: bytes | None = None, ocr: OcrSettings | None = None
) -> Document:
    """Parse an XLSX workbook; with ``data`` it is read from those bytes and ``path`` only
    names it. With ``ocr`` the large pictures on a sheet are read, their text under the
    sheet's heading."""
    path = Path(path)
    pictures: list[Picture] = []
    with ZipFile(BytesIO(data) if data is not None else path) as archive:
        workbook = _Workbook(archive)
        raw_blocks: list[RawBlock] = []
        names: list[str] = []
        for name, member in workbook.sheets:
            page = len(names) + 1
            names.append(name)
            raw_blocks.append(RawBlock(text=name, page=page, heading_level=1))
            if ocr is not None:
                pictures += _sheet_pictures(archive, member, page, len(raw_blocks))
            with archive.open(member) as sheet:
                raw_blocks.extend(_sheet_blocks(_read_sheet(sheet, workbook), page, workbook))
        title = _core_title(archive)
    pages = [Page(number=number) for number in range(1, max(len(names), 1) + 1)]
    ocr_extra: dict[str, object] = {}
    if ocr is not None and pictures:
        texts = read_pictures(pictures, ocr, None)
        raw_blocks = texts.place(raw_blocks)
        for number, report in texts.reports.items():
            pages[number - 1].extra["ocr"] = report
        ocr_extra = texts.skipped_extra()
    stats = CleanStats()
    compounds = compound_pairs(raw.text for raw in raw_blocks)
    blocks = build_blocks(raw_blocks, compounds=compounds, stats=stats, page_layout=False)
    return assemble_document(
        path,
        "xlsx",
        pages,
        blocks,
        title=title or document_title(blocks),
        author=None,
        extra={
            "pages_are_sheets": True,
            "sheets": names,
            "hidden_sheets": workbook.hidden,
            "formulas_without_value": workbook.formulas_without_value,
            "empty_rows_skipped": workbook.empty_rows_skipped,
            **stats.as_dict(),
            **ocr_extra,
        },
    )


def _sheet_pictures(archive: ZipFile, member: str, page: int, position: int) -> list[Picture]:
    """The pictures drawn on a sheet, with their shown size, in the drawing's order."""
    found: list[Picture] = []
    for kind, drawing in _relationships(
        archive, _rels_path(member), posixpath.dirname(member)
    ).values():
        if kind != "drawing" or drawing not in archive.namelist():
            continue
        media = _relationships(archive, _rels_path(drawing), posixpath.dirname(drawing))
        for anchor in fromstring(archive.read(drawing)):
            for element in anchor.iter():
                if _local(element.tag) != "pic":
                    continue
                blip = next((e for e in element.iter() if _local(e.tag) == "blip"), None)
                # The shown size (a:xfrm/a:ext), not an extension list's a:ext.
                ext = next(
                    (e for e in element.iter() if _local(e.tag) == "ext" and e.get("cx")), None
                )
                if ext is None:
                    ext = next((e for e in anchor if _local(e.tag) == "ext" and e.get("cx")), None)
                embed = next(
                    (
                        v
                        for k, v in (blip.attrib if blip is not None else {}).items()
                        if _local(k) == "embed"
                    ),
                    "",
                )
                kind_and_target = media.get(embed)
                if kind_and_target is None or kind_and_target[1] not in archive.namelist():
                    continue
                size = emu_size(ext.get("cx"), ext.get("cy")) if ext is not None else None
                found.append(Picture(archive.read(kind_and_target[1]), page, size, position))
    return found


class _Workbook:
    """The workbook's sheets (in tab order), shared strings and cell number formats."""

    def __init__(self, archive: ZipFile) -> None:
        main = _target(archive, "_rels/.rels", "", "officeDocument") or "xl/workbook.xml"
        root = fromstring(archive.read(main))
        folder = posixpath.dirname(main)
        targets = _relationships(archive, _rels_path(main), folder)
        properties = _child(root, "workbookPr")
        date1904 = properties is not None and properties.get("date1904") in ("1", "true")
        self.epoch = EPOCH_1904 if date1904 else EPOCH_1900
        self.sheets: list[tuple[str, str]] = []
        self.hidden: list[str] = []
        sheets = _child(root, "sheets")
        for sheet in sheets if sheets is not None else []:
            name = sheet.get("name", "")
            target = next((v for k, v in sheet.attrib.items() if _local(k) == "id"), "")
            kind, member = targets.get(target, ("", ""))
            if kind != "worksheet" or member not in archive.namelist():
                continue  # a chart sheet or a dialog: no cells
            if sheet.get("state", "visible") != "visible":
                self.hidden.append(name)
                continue
            self.sheets.append((name, member))
        names = {kind: member for kind, member in targets.values()}
        self.strings = _shared_strings(archive, names.get("sharedStrings"))
        self.formats = _cell_formats(archive, names.get("styles"))
        self.formulas_without_value = 0
        self.empty_rows_skipped = 0


def _sheet_blocks(cells: _Cells, page: int, workbook: _Workbook) -> list[RawBlock]:
    """The sheet's title lines (rows above the table with a single filled cell) as
    paragraphs, and its cells as one table; empty rows and columns are left out, and so are
    template rows (see :func:`_template_rows`)."""
    template = _template_rows(cells)
    workbook.empty_rows_skipped += len(template)
    rows = sorted(row for row in cells.values if row not in template)
    lines = next((n for n, row in enumerate(rows) if len(cells.values[row]) > 1), len(rows))
    blocks = [
        RawBlock(text=next(iter(cells.values[row].values())), page=page) for row in rows[:lines]
    ]
    rows = rows[lines:]
    if not rows:
        return blocks
    columns = sorted({column for row in rows for column in cells.values[row]})
    index = {column: number for number, column in enumerate(columns)}
    row_index = {row: number for number, row in enumerate(rows)}
    table = [[""] * len(columns) for _ in rows]
    for number, row in enumerate(rows):
        for column, text in cells.values[row].items():
            table[number][index[column]] = text
    spans: list[tuple[int, int, int, int]] = []
    for top, left, bottom, right in cells.merged:
        if top not in row_index or left not in cells.values[top]:
            continue  # an empty merged cell, or one among the title lines
        height = sum(1 for row in rows[row_index[top] :] if row <= bottom)
        width = sum(1 for column in columns if left <= column <= right)
        if height > 1 or width > 1:
            spans.append((row_index[top], index[left], height, width))
    blocks.append(RawBlock(text="", page=page, rows=table, spans=spans or None, cells_exact=True))
    return blocks


def _template_rows(cells: _Cells) -> set[int]:
    """Rows a form keeps for later: their only value is a running number (the number in the
    row above plus one), the other cells empty or formulas without a value. In a table of
    one column there is nothing to tell them from data, so none are dropped."""
    if len({column for row in cells.values.values() for column in row}) < 2:
        return set()
    template: set[int] = set()
    previous: dict[int, int] = {}  # column -> the running number in the row above
    for row in sorted(cells.values):
        values = cells.values[row]
        numbers = {c: int(t) for c, t in values.items() if t.strip().isdigit()}
        if len(values) == 1 and numbers:
            column, number = next(iter(numbers.items()))
            if previous.get(column) == number - 1:
                template.add(row)
        previous = numbers
    return template


class _Cells:
    """A sheet's filled cells, ``values[row][column]``, and its merged ranges
    (top, left, bottom, right), 1-based."""

    def __init__(self) -> None:
        self.values: dict[int, dict[int, str]] = {}
        self.merged: list[tuple[int, int, int, int]] = []


def _read_sheet(sheet: IO[bytes], workbook: _Workbook) -> _Cells:
    cells = _Cells()
    row_number = 0
    column_number = 0
    sheet_data: Element | None = None
    for event, element in iterparse(sheet, events=("start", "end")):
        tag = _local(element.tag)
        if event == "start":
            if tag == "row":
                row_number = int(element.get("r") or row_number + 1)
                column_number = 0
            elif tag == "sheetData":
                sheet_data = element
            continue
        if tag == "c":
            reference = CELL_REFERENCE.match(element.get("r", ""))
            if reference:
                column_number = _column_number(reference.group(1))
                row_number = int(reference.group(2))
            else:  # the reference may be left out: the cell after the previous one
                column_number += 1
            text = _cell_text(element, workbook)
            if text.strip():
                cells.values.setdefault(row_number, {})[column_number] = text
            element.clear()
        elif tag == "row" and sheet_data is not None:
            sheet_data.clear()  # the rows read so far: keeps memory flat on large sheets
        elif tag == "mergeCell":
            corners = re.fullmatch(r"([A-Z]+)(\d+):([A-Z]+)(\d+)", element.get("ref", ""))
            if corners:
                left, top, right, bottom = corners.groups()
                cells.merged.append(
                    (int(top), _column_number(left), int(bottom), _column_number(right))
                )
    return cells


def _cell_text(cell: Element, workbook: _Workbook) -> str:
    kind = cell.get("t", "n")
    value = _child(cell, "v")
    raw = value.text if value is not None and value.text is not None else None
    if kind == "inlineStr":
        inline = _child(cell, "is")
        return _rich_text(inline) if inline is not None else ""
    if raw is None:
        if _child(cell, "f") is not None:
            workbook.formulas_without_value += 1
        return ""
    if kind == "s":
        if not raw.strip().isdigit():
            return _unescape(raw)  # a writer that put the text itself here
        item = int(raw)
        return workbook.strings[item] if item < len(workbook.strings) else ""
    if kind in ("str", "e"):
        return _unescape(raw)  # a formula's text result, or an error such as "#DIV/0!"
    if kind == "b":
        return "TRUE" if raw.strip() in ("1", "true") else "FALSE"
    if kind == "d":
        try:
            moment = dt.datetime.fromisoformat(raw.strip())
        except ValueError:
            return raw
        return _date_text(moment, "dd.mm.yyyy hh:mm" if moment.time() != dt.time() else "dmy")
    try:
        number = float(raw)
    except ValueError:
        return _unescape(raw)
    style = int(cell.get("s", "0")) if cell.get("s", "0").isdigit() else 0
    code = workbook.formats[style] if style < len(workbook.formats) else ""
    return _number_text(number, code, workbook.epoch)


def _number_text(number: float, code: str, epoch: dt.datetime) -> str:
    """A number as Excel shows it under its format: dates and times as dd.mm.yyyy and hh:mm
    (as Uzbek and Russian Excel shows them), percentages, a fixed number of decimals;
    otherwise the number without float noise ("0.1+0.2" is 0.3). Thousands separators and
    currency text are left out."""
    tokens = FORMAT_LITERALS.sub("", code.split(";")[0]).lower()
    digits = "0" in tokens or "#" in tokens
    if not digits and any(token in tokens for token in "dyhs"):
        try:
            moment = epoch + dt.timedelta(days=number)
        except OverflowError:
            return _general(number)
        return _date_text(moment, tokens)
    if "%" in tokens:
        return f"{number * 100:.{_decimals(tokens)}f}%"
    if "e+" in tokens:
        return f"{number:.{_decimals(tokens)}E}"
    if "0" in tokens:
        return f"{number:.{_decimals(tokens)}f}"
    return _general(number)


def _date_text(moment: dt.datetime, tokens: str) -> str:
    has_date = any(t in tokens for t in "dy")
    has_time = "h" in tokens or "s" in tokens
    date = moment.strftime("%d.%m.%Y")
    time = moment.strftime("%H:%M:%S" if "s" in tokens else "%H:%M")
    if has_date and has_time:
        return f"{date} {time}"
    return time if has_time else date


def _decimals(tokens: str) -> int:
    match = re.search(r"\.([0#?]+)", tokens)
    return len(match.group(1)) if match else 0


def _general(number: float) -> str:
    if number.is_integer() and abs(number) < 1e15:
        return str(int(number))
    return format(number, ".15g")


def _shared_strings(archive: ZipFile, member: str | None) -> list[str]:
    strings: list[str] = []
    if not member or member not in archive.namelist():
        return strings
    with archive.open(member) as stream:
        for _, element in iterparse(stream, events=("end",)):
            if _local(element.tag) == "si":
                strings.append(_rich_text(element))
                element.clear()
    return strings


def _rich_text(element: Element) -> str:
    """A string item's text: its own text or its runs' (phonetic guides left out)."""
    parts: list[str] = []
    for child in element:
        tag = _local(child.tag)
        if tag == "t":
            parts.append(child.text or "")
        elif tag == "r":
            parts.extend(t.text or "" for t in child if _local(t.tag) == "t")
    return _unescape("".join(parts))


def _cell_formats(archive: ZipFile, member: str | None) -> list[str]:
    """The number format code of each cell style (a cell's ``s`` attribute)."""
    if not member or member not in archive.namelist():
        return []
    root = fromstring(archive.read(member))
    custom: dict[int, str] = {}
    number_formats = _child(root, "numFmts")
    for number_format in number_formats if number_formats is not None else []:
        custom[int(number_format.get("numFmtId", "0"))] = number_format.get("formatCode", "")
    codes: list[str] = []
    cell_formats = _child(root, "cellXfs")
    for cell_format in cell_formats if cell_formats is not None else []:
        number = int(cell_format.get("numFmtId", "0"))
        codes.append(custom.get(number, BUILTIN_FORMATS.get(number, "")))
    return codes


def _relationships(archive: ZipFile, member: str, folder: str) -> dict[str, tuple[str, str]]:
    """Relationship id -> (kind, archive member), such as ("worksheet", "xl/worksheets/...")."""
    if member not in archive.namelist():
        return {}
    found: dict[str, tuple[str, str]] = {}
    for relation in fromstring(archive.read(member)):
        target = relation.get("Target", "")
        if relation.get("TargetMode") == "External":
            continue
        path = target.lstrip("/") if target.startswith("/") else posixpath.join(folder, target)
        kind = relation.get("Type", "").rsplit("/", 1)[-1]
        found[relation.get("Id", "")] = (kind, posixpath.normpath(path))
    return found


def _target(archive: ZipFile, member: str, folder: str, kind: str) -> str | None:
    return next((m for k, m in _relationships(archive, member, folder).values() if k == kind), None)


def _rels_path(member: str) -> str:
    folder, name = posixpath.split(member)
    return posixpath.join(folder, "_rels", f"{name}.rels")


def _core_title(archive: ZipFile) -> str | None:
    if "docProps/core.xml" not in archive.namelist():
        return None
    for element in fromstring(archive.read("docProps/core.xml")).iter():
        if _local(element.tag) == "title" and element.text and element.text.strip():
            return element.text.strip()
    return None


def _child(element: Element, name: str) -> Element | None:
    return next((child for child in element if _local(child.tag) == name), None)


def _local(tag: str) -> str:
    """A tag or attribute name without its namespace (transitional and strict files differ)."""
    return tag.rsplit("}", 1)[-1]


def _column_number(letters: str) -> int:
    number = 0
    for letter in letters:
        number = number * 26 + ord(letter) - ord("A") + 1
    return number


def _unescape(text: str) -> str:
    return ESCAPED_CHARACTER.sub(lambda m: chr(int(m.group(1), 16)), text)
