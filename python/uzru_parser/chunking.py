"""Structural chunker: sections first, then blocks, then sentences, lines and words."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from .cells import (
    Cover,
    coverage,
    header_lines,
    header_parts,
    join_cells,
    row_line,
    table_lines,
)
from .config import LEAD_IN_TOKENS, MIN_CHUNK_TOKENS, TABLE_CAPTION_WORDS
from .models import Block, BlockType, Document, LanguageInfo
from .text import (
    detect_language,
    estimate_tokens,
    names_appendix,
    numbered_title,
    split_sentences,
)

PARAGRAPH_JOINER = "\n\n"
DEFAULT_SKIP_ROLES = ("toc", "back_matter", "title_page")
LINE_TYPES = (BlockType.LIST, BlockType.TABLE, BlockType.CODE)


@dataclass
class Chunk:
    chunk_id: str
    document_id: str
    text: str
    language: str
    script: str
    page_start: int
    page_end: int
    heading_path: list[str]
    chunk_index: int
    token_count: int
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class _Unit:
    text: str
    tokens: int
    page: int
    kind: BlockType
    joiner: str = PARAGRAPH_JOINER
    page_end: int = 0
    path: tuple[str, ...] = ()
    figure: bool = False  # figure label or formula text: never a chunk of its own
    table: int | None = None  # index of the table block the unit comes from
    rows: list[list[str]] = field(default_factory=list)  # the table rows the unit holds
    header: list[list[str]] = field(default_factory=list)  # its table's header rows
    is_header: bool = False  # the unit holds the table's header rows
    #: The numbered section rows of its table above the unit ("9-boʻlim ...", "9.3 ..."),
    #: outermost first: repeated with the header when the table goes on in a new chunk.
    context: list[list[str]] = field(default_factory=list)
    role: str | None = None  # the block's role ("formula", "image", ...)
    #: The header line repeated when the table goes on in a new chunk, when it is not the
    #: header rows themselves: the short labels of a long header, "" for none.
    header_text: str | None = None
    context_lines: list[str] = field(default_factory=list)  # ``context`` as written
    #: A row too long for one chunk is cut between cells: each part carries the row's key
    #: cells ("T/r: 2 | Loyiha ID: UIB-002"), repeated in a chunk the row goes on in.
    row_key: str | None = None
    row_start: bool = False  # the first part of such a row
    alone: bool = False  # a long header, indexed as a chunk of its own


class Chunker:
    """Split a :class:`Document` into chunks of at most ``max_tokens`` tokens.

    Level-1 and level-2 headings always start a new chunk; deeper headings do once the
    current chunk has some substance. A heading is never left alone, and a tiny chunk is
    merged into the previous one under the same heading. Inside a section whole blocks are
    packed together; a block that is too large is split by sentences (lines for lists and
    tables, words as a last resort). ``overlap`` tokens from the end of the previous chunk
    are repeated at the start of the next one within the same section.

    ``token_counter`` replaces the built-in estimate, e.g. with a real tokenizer.
    """

    def __init__(
        self,
        max_tokens: int = 600,
        overlap: int = 80,
        token_counter: Callable[[str], int] | None = None,
        skip_roles: tuple[str, ...] = DEFAULT_SKIP_ROLES,
    ) -> None:
        if max_tokens < 1:
            raise ValueError("max_tokens must be at least 1")
        if not 0 <= overlap < max_tokens:
            raise ValueError("overlap must be between 0 and max_tokens - 1")
        self.max_tokens = max_tokens
        self.overlap = overlap
        self._count = token_counter or estimate_tokens
        self.skip_roles = skip_roles

    def chunk(self, document: Document) -> list[Chunk]:
        run = _Run(self, document)
        for index, block in enumerate(document.blocks):
            if not block.text.strip() or block.extra.get("role") in self.skip_roles:
                continue
            if block.type is BlockType.FOOTNOTE:
                run.footnotes.append(block.text)
            elif block.type is BlockType.HEADING:
                run.add_heading(block, self._count(block.text))
            else:
                for unit in self._units(block, index):
                    run.add_body(unit)
        run.finish()
        return run.chunks

    def _units(self, block: Block, index: int = -1) -> list[_Unit]:
        if block.type is BlockType.TABLE and block.extra.get("rows"):
            return self._table_units(block, index)
        tokens = self._count(block.text)
        page_end = block.extra.get("page_end", block.page)
        figure = block.extra.get("role") in FIGURE_ROLES
        unit = _Unit(block.text, tokens, block.page, block.type, page_end=page_end, figure=figure)
        unit.role = block.extra.get("role")
        return [unit] if tokens <= self.max_tokens else self.split_unit(unit)

    def _table_units(self, block: Block, index: int) -> list[_Unit]:
        """A table that fits is one unit. A larger one is cut between rows only: its header
        rows form the first unit and every row its own (an item row together with the rows
        that go on with it), so no chunk ends inside a row, and a chunk that goes on with the
        table can repeat the header and the section rows above its first row."""
        spans = block.extra.get("spans", [])
        kept = [
            (row, cover)
            for row, cover in zip(
                block.extra["rows"], coverage(block.extra["rows"], spans), strict=True
            )
            if any(cell.strip() for cell in row)
        ]
        rows = [row for row, _ in kept]
        covers = [cover for _, cover in kept]
        given = block.extra.get("header_rows")  # stated by the format (a Markdown table)
        count = given if given is not None else header_row_count(rows, spans)
        header = rows[:count]
        page_end = block.extra.get("page_end", block.page)
        # The same text as the block's (every cell in its column, one header line).
        text = "\n".join(table_lines(block.extra["rows"], spans, count))
        line_of = {id(row): row_line(row, cover) for row, cover in kept}
        tokens = self._count(text)
        if tokens <= self.max_tokens:
            return [
                _Unit(
                    text,
                    tokens,
                    block.page,
                    BlockType.TABLE,
                    page_end=page_end,
                    table=index,
                    rows=rows,
                    header=header,
                )
            ]
        units: list[_Unit] = []
        labels = _column_labels(header, covers[:count])
        head = "\n".join(header_lines(header, covers[:count]))
        budget = max(self.max_tokens * HEADER_SHARE, LONG_HEADER_TOKENS)
        header_text = head
        inline = False  # cells written "Label: value", no header line repeated
        if header and self._count(head) > budget:
            # A long header (labels explained in brackets) is indexed once, as a chunk of its
            # own; the rows repeat its short labels, or name them in each cell.
            short = join_cells(list(labels))
            inline = self._count(short) > budget
            header_text = "" if inline else short
            # Pieces leave room for the headings that open their chunk.
            for part in self._fit_to(head, self.max_tokens * 3 // 4):
                units.append(
                    _Unit(
                        part,
                        self._count(part),
                        block.page,
                        BlockType.TABLE,
                        "\n",
                        page_end,
                        table=index,
                        rows=header,
                        header=header,
                        is_header=True,
                        alone=True,
                    )
                )
        elif header:
            units.append(
                _Unit(
                    head,
                    self._count(head),
                    block.page,
                    BlockType.TABLE,
                    "\n",
                    page_end,
                    table=index,
                    rows=header,
                    header=header,
                    is_header=True,
                )
            )
        room = self.max_tokens - (self._count(header_text) if header_text else 0)
        sections: list[tuple[int, list[str]]] = []  # section rows above, outermost first
        for group in _row_groups(rows[len(header) :]):
            level = _section_level(group[0]) if len(group) == 1 else None
            while level is not None and sections and sections[-1][0] >= level:
                sections.pop()
            context = [row for _, row in sections]
            context_lines = [line_of[id(row)] for row in context]
            if level is not None:
                sections.append((level, group[0]))
            if inline:
                lines = [_labelled(row, labels, " | ") for row in group]
            else:
                lines = [line_of[id(row)] for row in group]
            whole = "\n".join(lines)
            room_here = room - sum(self._count(line) for line in context_lines)
            parts: list[tuple[str, list[list[str]], str | None, bool, str]] = []
            if self._count(whole) <= room_here or level is not None:
                parts.append((whole, group, None, False, "\n"))
            else:  # too large to keep together: row by row, a long row cell by cell
                for row, line in zip(group, lines, strict=True):
                    if self._count(line) <= room_here:
                        parts.append((line, [row], None, False, "\n"))
                    else:
                        parts.extend(self._row_parts(row, labels, room_here))
            for part, part_rows, key, first, joiner in parts:
                units.append(
                    _Unit(
                        part,
                        self._count(part),
                        block.page,
                        BlockType.TABLE,
                        joiner,
                        page_end,
                        table=index,
                        rows=part_rows,
                        header=header,
                        context=context,
                        context_lines=context_lines,
                        header_text=header_text,
                        row_key=key,
                        row_start=first,
                    )
                )
        units[0].joiner = PARAGRAPH_JOINER
        return units

    def _row_parts(
        self, row: list[str], labels: list[str], room: int
    ) -> list[tuple[str, list[list[str]], str | None, bool, str]]:
        """A row too long for one chunk, cut between cells, each cell named by its column
        ("Maqsad: ..."); a cell too long by itself is cut between sentences, its later parts
        marked "(continued) Maqsad: ...". Cells are packed into parts of at most ``room``
        tokens, and every part carries the row's key cells."""
        key = _row_key(row, labels)
        room = max(room - self._count(key) - CONTINUATION_TOKENS, MIN_CELL_ROOM)
        pieces: list[str] = []  # whole cells, or the parts of a long cell
        for column, cell in enumerate(row):
            text = " ".join(cell.split())
            if not text:
                continue
            label = labels[column] if column < len(labels) else ""
            name = f"{label}: " if label else ""
            if self._count(name + text) <= room:
                pieces.append(name + text)
                continue
            for number, part in enumerate(
                self._pack(split_sentences(text) or [text], room - self._count(name) - 3)
            ):
                pieces.append(f"{name if number == 0 else f'(continued) {name}'}{part}")
        parts: list[str] = []
        for piece in pieces:
            if parts and self._count(f"{parts[-1]} | {piece}") <= room:
                parts[-1] = f"{parts[-1]} | {piece}"
            else:
                parts.append(piece)
        return [
            (part, [row] if number == 0 else [], key, number == 0, "\n")
            for number, part in enumerate(parts)
        ]

    def _pack(self, sentences: list[str], room: int) -> list[str]:
        """Sentences joined into pieces of at most ``room`` tokens (a longer sentence is cut
        between words)."""
        pieces: list[str] = []
        current: list[str] = []
        for sentence in sentences:
            for part in self._fit_to(sentence, room):
                if current and self._count(" ".join([*current, part])) > room:
                    pieces.append(" ".join(current))
                    current = []
                current.append(part)
        if current:
            pieces.append(" ".join(current))
        return pieces

    def _fit_to(self, text: str, room: int) -> list[str]:
        if self._count(text) <= room:
            return [text]
        groups: list[list[str]] = [[]]
        used = 0
        for word in text.split():
            tokens = self._count(word)
            if groups[-1] and used + tokens > room:
                groups.append([])
                used = 0
            groups[-1].append(word)
            used += tokens
        return [" ".join(group) for group in groups]

    def split_unit(self, unit: _Unit) -> list[_Unit]:
        """Break a unit into sentences (or lines), and oversized pieces into word groups."""
        if unit.kind in LINE_TYPES:
            pieces, joiner = [line for line in unit.text.split("\n") if line.strip()], "\n"
        else:
            pieces, joiner = split_sentences(unit.text), " "

        units: list[_Unit] = []
        for piece in pieces:
            for part in self._fit(piece, joiner):
                tokens = self._count(part)
                units.append(
                    _Unit(
                        part,
                        tokens,
                        unit.page,
                        unit.kind,
                        joiner,
                        unit.page_end,
                        figure=unit.figure,
                    )
                )
        units[0].joiner = unit.joiner
        return units

    def _fit(self, text: str, joiner: str) -> list[str]:
        if self._count(text) <= self.max_tokens:
            return [text]
        groups: list[list[str]] = [[]]
        used = 0
        for word in text.split():
            tokens = self._count(word)
            if groups[-1] and used + tokens > self.max_tokens:
                groups.append([])
                used = 0
            groups[-1].append(word)
            used += tokens
        return [" ".join(group) for group in groups]


FIGURE_ROLES = ("figure", "formula", "image")
#: A chunk with no language of its own inherits one of these from its document.
INHERITABLE_LANGUAGES = ("uz", "ru")


CONTENT_TYPES = {
    BlockType.PARAGRAPH: "prose",
    BlockType.QUOTE: "prose",
    BlockType.LIST: "list",
    BlockType.TABLE: "table",
    BlockType.CODE: "code",
}
#: A chunk's content type is the one holding at least this share of its tokens, else "mixed".
MAIN_CONTENT_SHARE = 0.7
#: A header cell has at most this many words; a longer cell is data.
HEADER_CELL_WORDS = 12
#: A table's header is repeated in a chunk the table goes on in only while it takes at most
#: this share of ``max_tokens``; a longer one is indexed once and its short labels repeated.
HEADER_SHARE = 0.25
#: ... and a header of up to this many tokens is short whatever ``max_tokens`` is.
LONG_HEADER_TOKENS = 40
#: A short column label is cut to about this many characters.
SHORT_LABEL_CHARS = 40
#: Room kept for "(continued)" and a row's key line when a long row is cut.
CONTINUATION_TOKENS = 8
#: A long row's cells are cut into pieces of at least this many tokens.
MIN_CELL_ROOM = 40
#: An explanation in brackets closing a column label: "Masʼul tarkibiy tuzilma (loyihani ...)".
LABEL_EXPLANATION = re.compile(r"\s*\([^()]*\)\s*$")
#: A column label naming the row's key: "ID", "Loyiha ID", "№", "T/r", "No".
KEY_LABEL = re.compile(r"(?:^|[\s/])(?:id|№|t/r|no|n)\.?$", re.IGNORECASE)
#: The number opening an item row ("9.3.3", "12", "1.", "1)", "a)").
ITEM_NUMBER = re.compile(r"^(?:\d+(?:\.\d+)*\.?|\d+\)|[^\W\d_]\))$")
#: The number opening a section title ("9" in "9-boʻlim ...", "9.3" in "9.3 Kapital ...").
LEADING_NUMBER = re.compile(r"\s*(\d+(?:\.\d+)*)")


def row_text(row: list[str]) -> str:
    """A table row as one line, each cell in its column: an empty one is written "—", empty
    ones at the end are left out (see :mod:`.cells`)."""
    return row_line(row)


def header_row_count(rows: list[list[str]], spans: list[dict[str, int]]) -> int:
    """How many top rows head the table. A header row holds short labels, not sentences or
    a numbered item; a single caption cell above it ("(mlrd soʻm)") belongs to it, and so does
    a second row under cells merged across columns (a two-level header: a recorded span, a
    label repeated across, or a label merged down into the next row)."""
    start = 0
    width = max((len(row) for row in rows), default=0)
    first = _filled(rows[0]) if rows else []
    if len(first) == 1 and width >= 3:
        if not any(char.isalpha() for char in first[0]):
            return 0  # a stray mark, such as the quote opening an amended text
        if numbered_title(first[0]):
            return 0  # the table opens with a section row ("1-boʻlim. ..."): no header
        if len(rows) > 1 and first[0] in (cell.strip() for cell in rows[1]):
            return 0  # a label merged down the first column: the rows are data
        start = 1
    if start + 1 >= len(rows) or not _header_like(_filled(rows[start])):
        return 0
    top, below = rows[start], rows[start + 1]
    spanned = any(span["row"] == start and span["cols"] > 1 for span in spans)
    repeated_across = any(a.strip() and a == b for a, b in zip(top, top[1:], strict=False))
    merged_down = any(a.strip() and a == b for a, b in zip(top, below, strict=False))
    two_level = (spanned or repeated_across) and merged_down or spanned
    if (
        two_level
        and start + 2 < len(rows)
        and _header_like(_filled(below))
        and _sub_labels(_filled(below))
    ):
        return start + 2
    return start + 1


def _column_labels(header: list[list[str]], covers: list[Cover] | None = None) -> list[str]:
    """Each column's label, short: the header texts above it joined (a label merged over
    several columns heads each of them), without a closing explanation in brackets, cut to
    about SHORT_LABEL_CHARS characters."""
    labels: list[str] = []
    for label in header_parts(header, covers)[1]:
        while LABEL_EXPLANATION.search(label) and LABEL_EXPLANATION.sub("", label):
            label = LABEL_EXPLANATION.sub("", label)
        if len(label) > SHORT_LABEL_CHARS:
            cut = label[:SHORT_LABEL_CHARS].rsplit(" ", 1)[0] or label[:SHORT_LABEL_CHARS]
            label = f"{cut.rstrip(',;:')}…"
        labels.append(label)
    return labels


def _labelled(row: list[str], labels: list[str], joiner: str) -> str:
    """A row with each cell named by its column: "T/r: 1 | Loyiha ID: UIB-001"."""
    cells: list[str] = []
    for column, cell in enumerate(row):
        text = " ".join(cell.split())
        if text:
            label = labels[column] if column < len(labels) else ""
            cells.append(f"{label}: {text}" if label else text)
    return joiner.join(cells)


def _row_key(row: list[str], labels: list[str]) -> str:
    """The cells that name a row: its key columns ("Loyiha ID", "№", "T/r") with the first
    filled cell, else its first two filled cells."""
    filled = [column for column, cell in enumerate(row) if cell.strip()]
    keyed = [c for c in filled if c < len(labels) and KEY_LABEL.search(labels[c])]
    columns = sorted({*filled[:1], *keyed})[:2] if keyed else filled[:2]
    return _labelled([row[c] if c in columns else "" for c in range(len(row))], labels, " | ")


def _filled(row: list[str]) -> list[str]:
    return [cell.strip() for cell in row if cell.strip()]


def _sub_labels(cells: list[str]) -> bool:
    """A second header row labels the columns under the first: several labels, or one short
    unit written across ("(mlrd soʻm)"). One longer text across the table is a section title
    ("1-boʻlim. Banklar tomonidan prudensial normativlar buzilishi"), the first data row."""
    labels = set(cells)
    if len(labels) > 1:
        return True
    return bool(labels) and len(cells[0].split()) <= TABLE_CAPTION_WORDS


def _section_level(row: list[str]) -> int | None:
    """The depth of a numbered section title written across the table, from its number
    ("1-boʻlim. Banklar ..." 1, "9.3 Kapital ..." 2); ``None`` for any other row."""
    texts = {" ".join(cell.split()) for cell in row if cell.strip()}
    if len(row) < 2 or len(texts) != 1:
        return None
    text = texts.pop()
    if not numbered_title(text):
        return None
    number = LEADING_NUMBER.match(text)
    return len(number.group(1).split(".")) if number else 1


def _row_groups(rows: list[list[str]]) -> list[list[list[str]]]:
    """Rows that read together: an item row (its first cell a number such as "9.3.3") and the
    rows below it that go on with it, whose first cell is empty or repeats that number (a
    number cell merged down over them)."""
    groups: list[list[list[str]]] = []
    for row in rows:
        item = groups[-1][0] if groups else None
        if item is not None and _item_row(item) and _goes_on(row, item):
            groups[-1].append(row)
        else:
            groups.append([row])
    return groups


def _item_row(row: list[str]) -> bool:
    return bool(row) and bool(ITEM_NUMBER.match(row[0].strip())) and len(_filled(row)) > 1


def _goes_on(row: list[str], item: list[str]) -> bool:
    first = row[0].strip() if row else ""
    if first and first != item[0].strip():
        return False
    return any(cell.strip() for cell in row[1:]) and _section_level(row) is None


def _header_like(cells: list[str]) -> bool:
    """Column labels: not all numbers, not a numbered item, no cell a long sentence."""
    if not cells or all(_is_number(cell) for cell in cells):
        return False
    if _is_number(cells[0].rstrip(".)")) or not any(char.isalpha() for c in cells for char in c):
        return False
    if numbered_title(cells[0]):
        return False  # a numbered section or item row ("1-boʻlim. ...", "9.3 Kapital ...")
    # A label may explain itself in brackets: "Masʼul tuzilma (loyihani amalga oshirgan ...)".
    cores = [LABEL_EXPLANATION.sub("", cell) or cell for cell in cells]
    return all(len(core.split()) <= HEADER_CELL_WORDS and core[-1] not in ".;" for core in cores)


def _is_number(text: str) -> bool:
    return text.replace(",", "").replace(".", "").replace(" ", "").isdigit()


def _common_prefix(paths: list[tuple[str, ...]]) -> tuple[str, ...]:
    prefix = paths[0]
    for path in paths[1:]:
        length = 0
        while length < min(len(prefix), len(path)) and prefix[length] == path[length]:
            length += 1
        prefix = prefix[:length]
    return prefix


class _Run:
    """Mutable state of a single :meth:`Chunker.chunk` call."""

    def __init__(self, chunker: Chunker, document: Document) -> None:
        self.chunker = chunker
        self.document = document
        self.chunks: list[Chunk] = []
        self.table_ids: list[set[int]] = []
        self.headings: list[tuple[int, str]] = []
        self.units: list[_Unit] = []
        self.carry: list[_Unit] = []
        self.footnotes: list[str] = []

    def add_heading(self, block: Block, tokens: int) -> None:
        level = block.level or 1
        body = self._body_tokens()
        # A short text under a heading ("1-ILOVA" / "... Farmoniga") introduces its first
        # subsection: it stays with it, under the subsection's path, instead of making a
        # chunk of its own.
        intro = bool(self.headings) and level > self.headings[-1][0] and body < MIN_CHUNK_TOKENS
        # The rest of a section cut over chunks (no heading of its own here) never joins the
        # next section at its level or above, whose path would hide where the rest belongs.
        rest = (
            bool(body)
            and bool(self.headings)
            and level <= self.headings[-1][0]
            and not any(u.kind is BlockType.HEADING for u in self.units)
        )
        if body and (rest or ((level <= 2 or body >= MIN_CHUNK_TOKENS) and not intro)):
            self.flush()
        while self.headings and self.headings[-1][0] >= level:
            self.headings.pop()
        self.headings.append((level, block.text))
        self.carry = []
        unit = _Unit(block.text, tokens, block.page, BlockType.HEADING, page_end=block.page)
        unit.path = self._path()
        if intro:
            for pending in self.units:
                pending.path = unit.path
        self.units.append(unit)

    def add_body(self, unit: _Unit) -> None:
        max_tokens = self.chunker.max_tokens
        last = self.units[-1] if self.units else None
        # A long header is a chunk of its own: nothing before it, no rows after it.
        apart = unit.alone or (last is not None and last.alone and not unit.alone)
        if self._body_tokens() and (self._tokens() + unit.tokens > max_tokens or apart):
            lead = self._lead_in()
            self.units = self.units[: len(self.units) - len(lead)]
            self.flush(carry_overlap=not apart)
            self.units = lead
            if unit.table is not None and unit.row_key and not unit.row_start:
                # A long row goes on: the table's title, its sections and the row's key.
                self.carry = []
                self.units.append(self._row_context(unit))
            elif unit.table is not None and (unit.header or unit.context) and not unit.is_header:
                # The table goes on in this chunk: its column labels and the section rows
                # above this row come first, no old rows.
                self.carry = []
                repeated = self._repeated_header(unit)
                if repeated.text:
                    self.units.append(repeated)
        if self.carry and self._tokens() + unit.tokens > max_tokens:
            self.carry = []
        unit.path = self._path()
        self.units.append(unit)

    def _row_context(self, unit: _Unit) -> _Unit:
        path = self._path()
        lines = [path[-1]] if path else []
        lines += unit.context_lines
        lines.append(unit.row_key or "")
        context = self._repeated_header(unit)
        context.text = "\n".join(line for line in lines if line)
        context.tokens = self.chunker._count(context.text)
        return context

    def _repeated_header(self, unit: _Unit) -> _Unit:
        if unit.header_text is not None:
            lines = [unit.header_text] if unit.header_text else []
        else:
            lines = [row_text(row) for row in unit.header]
        text = "\n".join([*lines, *unit.context_lines])
        unit.joiner = "\n"
        return _Unit(
            text,
            self.chunker._count(text),
            unit.page,
            BlockType.TABLE,
            PARAGRAPH_JOINER,
            unit.page,
            self._path(),
            table=unit.table,
            rows=unit.header,
            header=unit.header,
            is_header=True,
            context=unit.context,
            context_lines=unit.context_lines,
        )

    def _lead_in(self) -> list[_Unit]:
        """Trailing units that introduce what comes next (a short title line, "... the
        following:", or both), when the rest of the chunk still has body text."""
        units = self.units

        def short(unit: _Unit) -> bool:
            plain = unit.kind is BlockType.PARAGRAPH and not unit.figure
            return plain and unit.joiner == PARAGRAPH_JOINER and unit.tokens <= LEAD_IN_TOKENS

        def title(unit: _Unit) -> bool:
            return short(unit) and unit.text.rstrip()[-1:] not in ".!?:;…"

        start = len(units)
        if start and short(units[-1]) and units[-1].text.rstrip().endswith(":"):
            start -= 1
        if start and title(units[start - 1]):
            start -= 1
        rest = units[:start]
        if not any(u.kind is not BlockType.HEADING and not u.figure for u in rest):
            return []
        return units[start:]

    def flush(self, carry_overlap: bool = False) -> None:
        if not self.units:
            return
        own_tokens = sum(u.tokens for u in self.units)
        body = [u for u in self.units if u.kind is not BlockType.HEADING and not u.figure]
        path = _common_prefix([u.path for u in body]) if body else self._path()
        tiny = not carry_overlap and (not body or own_tokens < MIN_CHUNK_TOKENS)
        if tiny and self._merge_into_previous(path, own_tokens, headings_only=not body):
            self.units, self.carry = [], []
            return
        parts = [*self.carry, *self.units]
        text = parts[0].text + "".join(p.joiner + p.text for p in parts[1:])
        language, inherited = self._language(text)
        index = len(self.chunks)
        self.chunks.append(
            Chunk(
                chunk_id=f"{self.document.document_id}-{index:04d}",
                document_id=self.document.document_id,
                text=text,
                language=language.language,
                script=language.script,
                page_start=min(u.page for u in self.units),
                page_end=max(u.page_end or u.page for u in self.units),
                heading_path=list(path),
                chunk_index=index,
                token_count=sum(u.tokens for u in parts),
                metadata=self._metadata(parts, path, inherited),
            )
        )
        self.table_ids.append({u.table for u in parts if u.table is not None})
        self.footnotes = []
        self.carry = self._tail() if carry_overlap else []
        self.units = []

    def _language(self, text: str) -> tuple[LanguageInfo, bool]:
        """The chunk's own language; when its text alone tells none (a table of chemical
        names, numbers) but is written in the document's script, the document's language."""
        language = detect_language(text)
        document = self.document.language
        if (
            language.language == "unknown"
            and document.language in INHERITABLE_LANGUAGES
            and language.script in (document.script, "none")
        ):
            return LanguageInfo(document.language, document.script, document.confidence), True
        return language, False

    def _metadata(
        self, parts: list[_Unit], path: tuple[str, ...] = (), inherited: bool = False
    ) -> dict[str, Any]:
        """What the chunk holds, for filtering and citations: its content types, the table
        rows it carries (structured, with their header), whether it lies in an appendix, the
        document's title, where its language came from, its footnotes."""
        metadata: dict[str, Any] = {}
        body = [u for u in parts if u.kind is not BlockType.HEADING]
        tokens: dict[str, int] = {}
        for unit in body:
            if unit.role in FIGURE_ROLES:
                kind = str(unit.role)
            else:
                kind = CONTENT_TYPES.get(unit.kind, "prose")
            tokens[kind] = tokens.get(kind, 0) + unit.tokens
        if tokens:
            main = max(tokens, key=lambda kind: tokens[kind])
            share = tokens[main] / sum(tokens.values())
            metadata["content_type"] = main if share >= MAIN_CONTENT_SHARE else "mixed"
            metadata["content_types"] = sorted(tokens)
        tables: dict[int, dict[str, Any]] = {}
        for unit in body:
            if unit.table is None:
                continue
            entry = tables.setdefault(
                unit.table,
                {"header": unit.header, "rows": [], "page": unit.page, "continued": False},
            )
            if unit.is_header:
                # A header that is not the table's own first unit was repeated: the table
                # began in an earlier chunk.
                entry["continued"] = entry["continued"] or self._table_seen(unit.table)
                if unit.context:
                    entry["context"] = unit.context
            else:
                entry["rows"].extend(unit.rows)
        if tables:
            metadata["tables"] = list(tables.values())
        if any(names_appendix(title) for title in path):
            metadata["is_appendix"] = True
        if self.document.metadata.title:
            metadata["source_title"] = self.document.metadata.title
        metadata["language_source"] = "document" if inherited else "chunk"
        if self.footnotes:
            metadata["footnotes"] = self.footnotes
        return metadata

    def _table_seen(self, table: int | None) -> bool:
        return any(table in chunk_tables for chunk_tables in self.table_ids)

    def finish(self) -> None:
        """Flush what is left; a trailing heading without text joins the previous chunk."""
        if self.units and not self._body_tokens() and self.chunks:
            self._merge_into_previous(tuple(self.chunks[-1].heading_path), 0, headings_only=True)
            self.units = []
        self.flush()

    def _merge_into_previous(self, path: tuple[str, ...], tokens: int, headings_only: bool) -> bool:
        """Append the pending units to the previous chunk when it has the same heading (any
        heading for heading-only text) and the result still fits."""
        if not self.chunks:
            return False
        previous = self.chunks[-1]
        same_heading = headings_only or tuple(previous.heading_path) == path
        if not same_heading or previous.token_count + tokens > self.chunker.max_tokens:
            return False
        units = self.units
        previous.text += (
            units[0].joiner + units[0].text + "".join(u.joiner + u.text for u in units[1:])
        )
        previous.token_count += tokens
        previous.page_end = max(previous.page_end, *(u.page_end or u.page for u in units))
        if self.footnotes:
            previous.metadata.setdefault("footnotes", []).extend(self.footnotes)
            self.footnotes = []
        return True

    def _path(self) -> tuple[str, ...]:
        return tuple(title for _, title in self.headings)

    def _body_tokens(self) -> int:
        return sum(u.tokens for u in self.units if u.kind is not BlockType.HEADING and not u.figure)

    def _tokens(self) -> int:
        return sum(u.tokens for u in self.carry) + sum(u.tokens for u in self.units)

    def _tail(self) -> list[_Unit]:
        """Trailing units of the current chunk that fit in the overlap budget."""
        budget = self.chunker.overlap
        tail: list[_Unit] = []
        body = [u for u in self.units if u.kind is not BlockType.HEADING and not u.figure]
        if body and body[-1].table is not None:
            return []  # table rows are never repeated; a continued table repeats its header
        start = len(body)
        for unit in reversed(body):
            if unit.tokens <= budget:
                tail.insert(0, unit)
                budget -= unit.tokens
                start -= 1
                continue
            if not tail:
                tail = self._fitting_tail(unit, budget)
            break
        while tail and tail[0].table is not None:
            tail.pop(0)
        return self._complete_list_start(tail, body, start, budget)

    @staticmethod
    def _complete_list_start(
        tail: list[_Unit], body: list[_Unit], start: int, budget: int
    ) -> list[_Unit]:
        """An overlap never opens with list items cut off from their lead-in ("... the
        following:"): it reaches back to the lead-in when that fits, else starts after the
        list."""
        if not tail or tail[0].kind is not BlockType.LIST:
            return tail
        whole_list = start > 0 and body[start - 1].kind is not BlockType.LIST and start < len(body)
        lead = body[start - 1] if start > 0 else None
        is_lead = (
            lead is not None
            and lead.kind is BlockType.PARAGRAPH
            and lead.text.rstrip().endswith(":")
        )
        if whole_list and is_lead and lead is not None and lead.tokens <= budget:
            return [lead, *tail]
        while tail and tail[0].kind is BlockType.LIST:
            tail.pop(0)
        return tail

    def _fitting_tail(self, unit: _Unit, budget: int) -> list[_Unit]:
        tail: list[_Unit] = []
        for piece in reversed(self.chunker.split_unit(unit)):
            if piece.tokens > budget:
                break
            tail.insert(0, piece)
            budget -= piece.tokens
        return tail


def chunk(
    document: Document,
    max_tokens: int = 600,
    overlap: int = 80,
    token_counter: Callable[[str], int] | None = None,
) -> list[Chunk]:
    """Shortcut for ``Chunker(max_tokens, overlap).chunk(document)``."""
    return Chunker(max_tokens, overlap, token_counter).chunk(document)
