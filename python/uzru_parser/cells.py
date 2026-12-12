"""Table rows as text: the one writing that block text and chunk text share.

Every cell keeps its column. An empty cell in a data row is written "—", so the values after
it do not move into its column ("A-2 | 11 | — | 31 | 41"); empty cells closing a row are left
out, since nothing moves there. A merged cell is written once across the columns it covers
and repeated in the rows it covers down, so each row reads on its own (a long text merged
down is written "〃"). Header rows are one line with a full label per column ("1-chorak
Reja"); a header row holding a single text (a caption, a unit) is a line of its own.

The rows themselves are never changed: header detection and row grouping read the cells as
they are, never this text.
"""

from __future__ import annotations

from typing import Any

SEPARATOR = " | "
EMPTY_CELL = "—"
#: A cell merged down is repeated in the rows it covers when it is at most this long;
#: a longer text is written as a ditto mark there.
REPEAT_CHARS = 80
DITTO = "〃"
ACROSS, DOWN = "across", "down"

#: The columns of one row a merged cell covers: column -> (ACROSS or DOWN, its text).
Cover = dict[int, tuple[str, str]]


def flat(text: str) -> str:
    return " ".join(text.split())


def coverage(rows: list[list[str]], spans: list[dict[str, Any]] | None) -> list[Cover]:
    """For each row, the cells a merged cell covers besides its own (from ``spans``, as
    ``{"row", "col", "rows", "cols"}``): DOWN in its first column below it, ACROSS in the
    columns to its right."""
    covers: list[Cover] = [{} for _ in rows]
    for span in spans or []:
        top, left = span["row"], span["col"]
        if top >= len(rows) or left >= len(rows[top]):
            continue
        text = flat(rows[top][left])
        for r in range(top, min(top + span["rows"], len(rows))):
            for c in range(left, left + span["cols"]):
                if (r, c) != (top, left):
                    covers[r][c] = (DOWN if c == left else ACROSS, text)
    return covers


def row_line(row: list[str], cover: Cover | None = None) -> str:
    """A data row as one line, each cell in its column."""
    parts: list[str | None] = []  # None: an empty cell
    for column, value in enumerate(row):
        kind, merged = (cover or {}).get(column, ("", ""))
        if kind == ACROSS:
            continue  # written once, in the merged cell's own column
        own = flat(value)
        if own:
            parts.append(own)
        elif kind == DOWN and merged:
            parts.append(merged if len(merged) <= REPEAT_CHARS else DITTO)
        else:
            parts.append(None)
    filled = [part for part in parts if part]
    if len(filled) == 1 and any(char.isalpha() for char in filled[0]):
        return filled[0]  # a note or title on a row of its own, not a value in a column
    return join_cells(parts)


def join_cells(parts: list[str | None]) -> str:
    """Cells joined by " | ", an empty one written "—", empty ones at the end left out."""
    while parts and not parts[-1]:
        parts.pop()
    return SEPARATOR.join(part or EMPTY_CELL for part in parts)


def header_parts(
    header: list[list[str]], covers: list[Cover] | None
) -> tuple[list[str], list[str]]:
    """(caption lines, a full label per column) of a table's header rows. A row holding one
    text (a caption across the table, a unit such as "(mlrd soʻm)") is a caption; the other
    rows give each column its label, the texts above it joined top-down ("1-chorak" merged
    over two columns, "Reja" under it: "1-chorak Reja")."""
    covers = covers or [{} for _ in header]
    captions: list[str] = []
    label_rows: list[tuple[list[str], Cover]] = []
    for row, cover in zip(header, covers, strict=False):
        filled = [flat(value) for value in row if flat(value)]
        if len(filled) == 1 and len(header) > 1:
            captions.append(filled[0])
        else:
            label_rows.append((row, cover))
    width = max((len(row) for row, _ in label_rows), default=0)
    labels: list[str] = []
    for column in range(width):
        parts: list[str] = []
        for row, cover in label_rows:
            own = flat(row[column]) if column < len(row) else ""
            value = own or cover.get(column, ("", ""))[1]
            if value and value not in parts:
                parts.append(value)
        labels.append(" ".join(parts))
    return captions, labels


def header_lines(header: list[list[str]], covers: list[Cover] | None) -> list[str]:
    """The header as lines: its captions, then one line of full labels when an upper label
    is merged over several columns (a two-level header), else each header row as it is."""
    covers = covers or [{} for _ in header]
    captions, labels = header_parts(header, covers)
    rows = [
        (row, cover)
        for row, cover in zip(header, covers, strict=False)
        if not (len([v for v in row if flat(v)]) == 1 and len(header) > 1)
    ]
    two_level = len(rows) > 1 and any(
        kind == ACROSS for _, cover in rows[:-1] for kind, _ in cover.values()
    )
    if two_level:
        lines = [join_cells(list(labels))]
    else:
        lines = [row_line(row, cover) for row, cover in rows]
    return [*captions, *(line for line in lines if line)]


def table_lines(
    rows: list[list[str]], spans: list[dict[str, Any]] | None, header_count: int
) -> list[str]:
    """The table as lines: its header line(s), then a line per row."""
    covers = coverage(rows, spans)
    lines = header_lines(rows[:header_count], covers[:header_count]) if header_count else []
    lines += [row_line(row, cover) for row, cover in zip(rows, covers, strict=True)][header_count:]
    return [line for line in lines if line]
