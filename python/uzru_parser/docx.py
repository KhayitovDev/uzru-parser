"""DOCX extraction with python-docx."""

from __future__ import annotations

import re
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any

from docx import Document as load_docx
from docx.oxml.ns import qn
from docx.styles.style import BaseStyle
from docx.table import Table, _Cell
from docx.text.paragraph import Paragraph

from . import config
from .assemble import assemble_document
from .models import Document, Page
from .ocr import OcrSettings
from .pictures import Picture, emu_size, read_pictures
from .structure import RawBlock, build_blocks, document_title, is_signature
from .text import CleanStats, compound_pairs, numbering_info

INVISIBLE = str.maketrans("", "", "\ufeff\u200b\u200c\u200d\u2060")
#: Characters a raised or lowered run may hold to be written as Unicode super- or subscripts.
SCRIPT_CHARACTERS = "0123456789+-()="
SUPERSCRIPTS = str.maketrans(SCRIPT_CHARACTERS, "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁽⁾⁼")
SUBSCRIPTS = str.maketrans(SCRIPT_CHARACTERS, "₀₁₂₃₄₅₆₇₈₉₊₋₍₎₌")
#: A run raised or lowered with ``w:position`` is read as a super- or subscript number only
#: when it holds digits, with "-" or "," between them ("11" + raised "1" is "11¹").
RAISED_NUMBER = re.compile(r"\d+(?:[-,]\d+)*")
SIGNED_NUMBER = re.compile(r"[-+]?\d+(?:\.\d+)?")
BULLET = "• "
HEADING_STYLE_ID = re.compile(r"Heading(\d)")
HEADING_STYLE_NAME = re.compile(r"(?:heading|заголовок|sarlavha|сарлавҳа)\s*(\d)", re.IGNORECASE)
MC_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"
RENDERED_BREAK = "w:lastRenderedPageBreak"
EXPLICIT_BREAK = 'w:br[@w:type="page"]'
VML = "urn:schemas-microsoft-com:vml"
VML_SIZE = re.compile(r"(width|height)\s*:\s*([\d.]+)\s*(pt|in|cm|mm|px)?", re.IGNORECASE)
VML_UNITS = {"pt": 1.0, "in": 72.0, "cm": 72 / 2.54, "mm": 72 / 25.4, "px": 0.75, "": 0.75}


def parse_docx(
    path: str | Path, data: bytes | None = None, ocr: OcrSettings | None = None
) -> Document:
    """Parse a DOCX file; with ``data`` it is read from those bytes and ``path`` only names it.
    With ``ocr`` the large pictures (inline or floating) are read, their text placed where
    the picture stands."""
    path = Path(path)
    docx = load_docx(BytesIO(data) if data is not None else str(path))
    break_xpath = (
        RENDERED_BREAK if docx.element.body.xpath(f".//{RENDERED_BREAK}") else EXPLICIT_BREAK
    )

    raw_blocks: list[RawBlock] = []
    extras: dict[int, _Extra] = {}
    styles = _StyleCache()
    numbering = _Numbering(docx)
    pictures: list[Picture] = []
    page = 1
    for child in docx.element.body.iterchildren():
        if child.tag == qn("w:p"):
            paragraph = Paragraph(child, docx)
            # The paragraph, then the text boxes anchored in it (shapes with text).
            for part in [paragraph, *_text_box_paragraphs(child, docx)]:
                raw, extra = _paragraph_block(part, page, styles, numbering)
                raw_blocks.append(raw)
                extras[id(raw)] = extra
            if ocr is not None:
                pictures += _pictures(child, docx, page, len(raw_blocks))
            page += len(paragraph._p.xpath(f".//{break_xpath}"))
        elif child.tag == qn("w:tbl"):
            raw_blocks.append(_table_block(Table(child, docx), page))
            if ocr is not None:
                pictures += _pictures(child, docx, page, len(raw_blocks))
    _mark_spacing(raw_blocks, extras)
    _mark_bold_subheadings(raw_blocks, extras)
    # The title the document shows comes first: Word's property is often a leftover
    # ("Untitled", an older file's name).
    title = _leading_title(raw_blocks, extras) or _property_title(docx.core_properties.title)

    last_page = max(page, 1)
    pages = [Page(number=number) for number in range(1, last_page + 1)]
    ocr_extra: dict[str, object] = {}
    if ocr is not None and pictures:
        texts = read_pictures(pictures, ocr, _page_area(docx))
        raw_blocks = texts.place(raw_blocks)
        for number, report in texts.reports.items():
            pages[number - 1].extra["ocr"] = report
        ocr_extra = texts.skipped_extra()
    properties = docx.core_properties
    stats = CleanStats()
    compounds = compound_pairs(raw.text for raw in raw_blocks)
    blocks = build_blocks(raw_blocks, compounds=compounds, stats=stats, page_layout=False)
    return assemble_document(
        path,
        "docx",
        pages,
        blocks,
        title=title or document_title(blocks),
        author=properties.author,
        extra={"pages_approximate": True, **stats.as_dict(), **ocr_extra},
    )


def _page_area(docx: Any) -> float | None:
    """The first section's page area in points (pictures are measured against it)."""
    section = docx.sections[0] if len(docx.sections) else None
    if section is None or not section.page_width or not section.page_height:
        return None
    return float(section.page_width.pt * section.page_height.pt)


def _pictures(element: Any, docx: Any, page: int, position: int) -> list[Picture]:
    """The pictures inside ``element``: drawings (inline or floating) and older VML images,
    with their shown size. A picture stored twice (a drawing and its VML fallback) counts
    once."""
    found: list[Picture] = []
    related = docx.part.related_parts
    for drawing in element.iter(qn("w:drawing")):
        if any(ancestor.tag == MC_FALLBACK for ancestor in drawing.iterancestors()):
            continue
        extent = next(drawing.iter(qn("wp:extent")), None)
        size = emu_size(extent.get("cx"), extent.get("cy")) if extent is not None else None
        for blip in drawing.iter(qn("a:blip")):
            part = related.get(blip.get(qn("r:embed")) or blip.get(qn("r:link")) or "")
            if part is not None:
                found.append(Picture(part.blob, page, size, position))
    for image in element.iter(f"{{{VML}}}imagedata"):
        if any(ancestor.tag == MC_FALLBACK for ancestor in image.iterancestors()):
            continue
        part = related.get(image.get(qn("r:id")) or "")
        if part is None:
            continue
        shape = image.getparent()
        found.append(Picture(part.blob, page, _vml_size(shape.get("style", "")), position))
    return found


def _vml_size(style: str) -> tuple[float, float] | None:
    sizes = {
        name.lower(): float(value) * VML_UNITS[(unit or "").lower()]
        for name, value, unit in VML_SIZE.findall(style)
    }
    if "width" in sizes and "height" in sizes:
        return sizes["width"], sizes["height"]
    return None


@dataclass(frozen=True)
class _StyleInfo:
    heading_level: int | None
    list_style: bool
    size: float | None
    bold: bool
    numbering: tuple[str, int] | None = None  # (numId, ilvl) set by the style
    keep_next: bool = False
    centred: bool = False


class _StyleCache:
    """Resolves each paragraph style once; documents reuse a handful of styles."""

    def __init__(self) -> None:
        self._cache: dict[str | None, _StyleInfo] = {}

    def info(self, paragraph: Paragraph) -> _StyleInfo:
        properties = paragraph._p.pPr
        style_id = properties.style if properties is not None else None
        if style_id not in self._cache:
            self._cache[style_id] = _resolve_style(paragraph)
        return self._cache[style_id]


def _style_chain(paragraph: Paragraph) -> list[BaseStyle]:
    chain: list[BaseStyle] = []
    style = paragraph.style
    while style is not None:
        chain.append(style)
        style = style.base_style
    return chain


def _resolve_style(paragraph: Paragraph) -> _StyleInfo:
    chain = _style_chain(paragraph)
    heading_level = None
    for style in chain:
        match = HEADING_STYLE_ID.fullmatch(style.style_id or "") or HEADING_STYLE_NAME.match(
            style.name or ""
        )
        outline = _outline_level(style.element.pPr)
        if style.style_id == "Title":
            heading_level = 1
        elif match:
            heading_level = int(match.group(1))
        elif outline is not None:
            heading_level = outline
        if heading_level is not None:
            break
    size = next((s.font.size.pt for s in chain if s.font.size is not None), None)  # type: ignore[attr-defined]
    bold = next((s.font.bold for s in chain if s.font.bold is not None), None)  # type: ignore[attr-defined]
    properties = [s.element.pPr for s in chain if s.element.pPr is not None]
    numbering = next((n for p in properties if (n := _num_pr(p)) is not None), None)
    keep_next = any(p.find(qn("w:keepNext")) is not None for p in properties)
    alignment = next((a for s in chain if (a := _alignment(s.element.pPr)) is not None), None)
    return _StyleInfo(
        heading_level=heading_level,
        list_style=any((s.style_id or "").startswith("List") for s in chain),
        size=size,
        bold=bool(bold),
        numbering=numbering,
        keep_next=keep_next,
        centred=alignment == "center",
    )


def _outline_level(properties: object) -> int | None:
    """Word's own outline level (``w:outlineLvl``, 0-based; 9 means body text)."""
    if properties is None:
        return None
    element = properties.find(qn("w:outlineLvl"))  # type: ignore[attr-defined]
    if element is None:
        return None
    value = int(element.get(qn("w:val"), "9"))
    return value + 1 if value < 9 else None


def _num_pr(properties: object) -> tuple[str, int] | None:
    """(numId, ilvl) of a ``w:numPr`` in paragraph properties; numId 0 switches numbering off."""
    if properties is None:
        return None
    num_pr = properties.find(qn("w:numPr"))  # type: ignore[attr-defined]
    if num_pr is None:
        return None
    num_id = num_pr.find(qn("w:numId"))
    level = num_pr.find(qn("w:ilvl"))
    if num_id is None:
        return None
    return num_id.get(qn("w:val"), "0"), int(
        level.get(qn("w:val"), "0")
    ) if level is not None else 0


ROMAN_VALUES = (
    (1000, "m"),
    (900, "cm"),
    (500, "d"),
    (400, "cd"),
    (100, "c"),
    (90, "xc"),
    (50, "l"),
    (40, "xl"),
    (10, "x"),
    (9, "ix"),
    (5, "v"),
    (4, "iv"),
    (1, "i"),
)


def _roman(number: int) -> str:
    out = ""
    for value, letters in ROMAN_VALUES:
        while number >= value:
            out += letters
            number -= value
    return out


def _letters(number: int) -> str:
    """1 -> a, 26 -> z, 27 -> aa (Word repeats the letter)."""
    return chr(ord("a") + (number - 1) % 26) * ((number - 1) // 26 + 1)


def _format_number(number: int, kind: str) -> str:
    formats = {
        "decimal": str(number),
        "decimalZero": f"{number:02d}",
        "lowerLetter": _letters(number),
        "upperLetter": _letters(number).upper(),
        "lowerRoman": _roman(number),
        "upperRoman": _roman(number).upper(),
        "none": "",
    }
    return formats.get(kind, str(number))


class _Numbering:
    """Word list numbering: each (numId, level) has a format and a label template such as
    "%1." or "%1.%2)"; counters run per list and restart deeper levels, as Word does."""

    def __init__(self, docx: object) -> None:
        self.levels: dict[str, dict[int, tuple[str, str, int]]] = {}
        self.counters: dict[str, dict[int, int]] = {}
        try:
            root = docx.part.numbering_part.element  # type: ignore[attr-defined]
        except (KeyError, NotImplementedError, AttributeError):
            return
        abstract: dict[str, dict[int, tuple[str, str, int]]] = {}
        for node in root.findall(qn("w:abstractNum")):
            levels: dict[int, tuple[str, str, int]] = {}
            for lvl in node.findall(qn("w:lvl")):
                fmt = lvl.find(qn("w:numFmt"))
                text = lvl.find(qn("w:lvlText"))
                start = lvl.find(qn("w:start"))
                levels[int(lvl.get(qn("w:ilvl"), "0"))] = (
                    fmt.get(qn("w:val"), "decimal") if fmt is not None else "decimal",
                    text.get(qn("w:val"), "") if text is not None else "",
                    int(start.get(qn("w:val"), "1")) if start is not None else 1,
                )
            abstract[node.get(qn("w:abstractNumId"), "")] = levels
        for node in root.findall(qn("w:num")):
            reference = node.find(qn("w:abstractNumId"))
            if reference is not None:
                levels = abstract.get(reference.get(qn("w:val"), ""), {})
                self.levels[node.get(qn("w:numId"), "")] = levels

    def label(self, num_id: str, level: int) -> str | None:
        """The marker Word shows for the next item of list ``num_id`` at ``level``."""
        levels = self.levels.get(num_id)
        if not levels or level not in levels:
            return None
        kind, template, start = levels[level]
        counters = self.counters.setdefault(num_id, {})
        counters[level] = counters.get(level, start - 1) + 1
        for deeper in [k for k in counters if k > level]:
            del counters[deeper]
        if kind == "bullet":
            return "•"

        def value(match: re.Match[str]) -> str:
            at = int(match.group(1)) - 1
            fmt, _, first = levels.get(at, ("decimal", "", 1))
            return _format_number(counters.get(at, first), fmt)

        return re.sub(r"%(\d)", value, template).strip() or None


def _font_stats(paragraph: Paragraph, style: _StyleInfo) -> tuple[float | None, float]:
    sizes: list[float] = []
    chars = bold_chars = 0
    for run in paragraph.runs:
        length = len(run.text.strip())
        if not length:
            continue
        chars += length
        size = run.font.size.pt if run.font.size is not None else style.size
        if size is not None:
            sizes.append(float(size))
        if run.bold if run.bold is not None else style.bold:
            bold_chars += length
    return (max(sizes) if sizes else None), (bold_chars / chars if chars else 0.0)


def _alignment(properties: Any) -> str | None:
    """The paragraph alignment (``w:jc``) as written: "center", "both", "start", ... Read as
    text, because python-docx raises on values it has no name for, such as the "start" and
    "end" that LibreOffice writes."""
    if properties is None:
        return None
    jc = properties.find(qn("w:jc"))
    return None if jc is None else jc.get(qn("w:val"))


def paragraph_text(paragraph: Paragraph) -> str:
    """The paragraph's text as python-docx reads it (its runs and hyperlinks), with raised
    and lowered digits written as Unicode superscripts and subscripts: an inserted article
    "11" + superscript "1" is "11¹-modda", not "111-modda", and H + subscript "2" + O is
    "H₂O". A raised run holding other text (a word, a footnote mark "*") is kept as it is."""
    parts: list[str] = []
    for child in paragraph._p.xpath("w:r | w:hyperlink"):
        runs = child.xpath("w:r") if child.tag == qn("w:hyperlink") else [child]
        parts.extend(_run_text(run, paragraph) for run in runs)
    return "".join(parts)


def _run_text(run: Any, paragraph: Paragraph) -> str:
    text: str = run.text
    core = text.strip()
    if not core:
        return text
    kind, raised = _vertical_position(run, paragraph)
    if kind == "vertAlign" and all(char in SCRIPT_CHARACTERS for char in core):
        if raised > 0:
            return text.translate(SUPERSCRIPTS)
        if raised < 0:
            return text.translate(SUBSCRIPTS)
    if kind == "position" and raised and RAISED_NUMBER.fullmatch(core):
        return text.translate(SUPERSCRIPTS if raised > 0 else SUBSCRIPTS)
    return text


def _vertical_position(run: Any, paragraph: Paragraph) -> tuple[str | None, int]:
    """How the run is raised (+1) or lowered (-1), from its own formatting, else from its
    character style and the styles that one is based on: ("vertAlign", ...) for a run set as
    superscript or subscript, ("position", ...) for one moved up or down by ``w:position``
    (how lex.uz and LibreOffice write "11¹"), ``(None, 0)`` for a run on the baseline."""
    properties = run.rPr
    if properties is None:
        return None, 0
    found = _raised(properties)
    if found[0] is not None or properties.rStyle is None:
        return found
    part: Any = paragraph.part  # the document part, which holds the style sheet
    styles = part.styles.element
    style = styles.get_by_id(properties.rStyle.val)
    while style is not None:
        if style.rPr is not None and (found := _raised(style.rPr))[0] is not None:
            return found
        based_on = style.basedOn.val if style.basedOn is not None else None
        style = styles.get_by_id(based_on) if based_on else None
    return None, 0


def _raised(properties: Any) -> tuple[str | None, int]:
    align = properties.find(qn("w:vertAlign"))
    if align is not None:
        value = align.get(qn("w:val"))
        return "vertAlign", {"superscript": 1, "subscript": -1}.get(value or "", 0)
    position = properties.find(qn("w:position"))
    if position is not None:
        number = SIGNED_NUMBER.match(position.get(qn("w:val")) or "")
        if number:
            amount = float(number.group(0))
            return "position", (amount > 0) - (amount < 0)
    return None, 0


def _paragraph_block(
    paragraph: Paragraph, page: int, styles: _StyleCache, numbering: _Numbering
) -> tuple[RawBlock, _Extra]:
    style = styles.info(paragraph)
    properties = paragraph._p.pPr
    level = _outline_level(properties) or style.heading_level
    own = _num_pr(properties)
    num = own if own is not None else style.numbering
    numbered = num is not None and num[0] != "0"
    list_item = level is None and (numbered or style.list_style)
    size, bold = _font_stats(paragraph, style)
    text = paragraph_text(paragraph).translate(INVISIBLE)  # a byte-order mark is no text
    marker = numbering.label(*num) if numbered and num is not None and text.strip() else None
    if list_item and text.strip():
        text = f"{marker} {text}" if marker else f"{BULLET}{text}"
    keep_next = style.keep_next or (
        properties is not None and properties.find(qn("w:keepNext")) is not None
    )
    alignment = _alignment(paragraph._p.pPr)
    centred = alignment == "center" if alignment is not None else style.centred
    raw = RawBlock(
        text=text,
        page=page,
        font_size=size,
        bold=bold,
        heading_level=level,
        list_item=list_item,
    )
    return raw, _Extra(keep_next, centred, _space_before(paragraph))


@dataclass(frozen=True)
class _Extra:
    """Word-only facts about a paragraph, used while the reader decides headings."""

    keep_next: bool = False
    centred: bool = False
    space_before: float = 0.0


NO_EXTRA = _Extra()


def _space_before(paragraph: Paragraph) -> float:
    space = paragraph.paragraph_format.space_before
    if space is None:
        style = paragraph.style
        while style is not None and space is None:
            space = style.paragraph_format.space_before
            style = style.base_style
    return float(space.pt) if space is not None else 0.0


def _mark_spacing(blocks: list[RawBlock], extras: dict[int, _Extra]) -> None:
    """Paragraphs with clearly more space above them than body paragraphs are ``spaced``,
    the same signal PDF layout gives."""
    spaces = sorted(
        extras.get(id(raw), NO_EXTRA).space_before for raw in blocks if raw.text.strip()
    )
    if not spaces:
        return
    body = spaces[len(spaces) // 2]
    for raw in blocks:
        space = extras.get(id(raw), NO_EXTRA).space_before
        if space > max(body * config.DOCX_SPACED_RATIO, body + 1.0):
            raw.spaced = True


def _mark_bold_subheadings(blocks: list[RawBlock], extras: dict[int, _Extra]) -> None:
    """A short paragraph set entirely in bold (or kept with the next one by Word), without a
    final full stop and followed by plain text, is a subheading: one level below the
    numbered heading it follows. A bold term opening a plain paragraph is not one."""
    for index, raw in enumerate(blocks):
        text = raw.text.strip()
        if not text or raw.heading_level is not None or raw.list_item or raw.rows is not None:
            continue
        if numbering_info(text):  # numbered titles carry their own signal
            continue
        keep_next = extras.get(id(raw), NO_EXTRA).keep_next
        bold = raw.bold >= config.DOCX_BOLD_HEADING_SHARE
        short = len(text.split()) <= config.DOCX_SUBHEADING_WORDS
        following = next((b for b in blocks[index + 1 :] if b.text.strip() or b.rows), None)
        plain_after = following is not None and (
            following.rows is not None or following.list_item or following.bold < config.BOLD_SHARE
        )
        styled = bold or (keep_next and raw.bold >= config.BOLD_SHARE)
        # A bold line ending with ":" introduces what follows; a signature closes the act.
        lead_in = text[-1] == ":"
        if styled and short and text[-1] != "." and not lead_in and not is_signature(text):
            if plain_after:
                raw.heading_source = "subheading"


def _leading_title(blocks: list[RawBlock], extras: dict[int, _Extra]) -> str:
    """The centred bold (or larger) lines opening the document before its first heading: the
    document's title when Word's title property is empty. Short centred lines in plain type
    may come first (the issuer and the kind of act: "OʻZBEKISTON RESPUBLIKASI PREZIDENTINING"
    / "FARMONI"). All of them become ``title_page``; the title is the prominent lines."""
    sizes = sorted(raw.font_size for raw in blocks if raw.font_size and raw.text.strip())
    body = sizes[len(sizes) // 2] if sizes else 0.0
    header: list[RawBlock] = []
    title: list[RawBlock] = []
    for raw in blocks:
        if not raw.text.strip():
            continue
        text = " ".join(raw.text.split())
        centred = extras.get(id(raw), NO_EXTRA).centred
        larger = body and raw.font_size and raw.font_size > body
        styled_heading = raw.heading_level is not None and raw.heading_source != "subheading"
        if styled_heading or numbering_info(text) or raw.list_item or not centred:
            break
        if not (raw.bold >= config.BOLD_SHARE or larger):
            if title or len(text.split()) > config.DOCX_ISSUER_LINE_WORDS:
                break
            header.append(raw)
            continue
        # "UMUMIY QISM" in capitals after a title in small letters is a heading of its own.
        if title and _capitals(text) != _capitals(title[0].text):
            break
        title.append(raw)
    if not title:
        return ""
    for raw in header + title:
        raw.role = "title_page"
        raw.heading_source = None
    return " ".join(" ".join(raw.text.split()) for raw in title)


def _property_title(title: str | None) -> str:
    """Word's title property, unless it is a placeholder ("Untitled", "Microsoft Word - ...")."""
    title = " ".join((title or "").split())
    folded = title.casefold()
    if folded in config.PLACEHOLDER_TITLES or folded.startswith("microsoft word - "):
        return ""
    return title


def _capitals(text: str) -> bool:
    letters = [c for c in text if c.isalpha()]
    return bool(letters) and sum(c.isupper() for c in letters) >= 0.8 * len(letters)


def _text_box_paragraphs(element: Any, docx: Any) -> list[Paragraph]:
    """Paragraphs written in text boxes (shapes) inside ``element``; python-docx reads only a
    paragraph's own runs. A box is stored twice (a drawing and an older VML fallback): only
    the drawing is read."""
    paragraphs: list[Paragraph] = []
    for box in element.iter(qn("w:txbxContent")):
        if any(ancestor.tag == MC_FALLBACK for ancestor in box.iterancestors()):
            continue
        paragraphs.extend(Paragraph(p, docx) for p in box.iterchildren(qn("w:p")))
    return paragraphs


def _table_block(table: Table, page: int) -> RawBlock:
    """The table's rows, a cell in each grid column. A cell merged across columns holds its
    text in its first column; a cell merged down keeps its text in its first row (python-docx
    repeats it in every row it covers), so a merged header or label does not repeat as rows
    of its own. Both are recorded as spans, so the text can write them once or repeat them."""
    rows: list[list[str]] = []
    spans: list[tuple[int, int, int, int]] = []
    down: dict[int, tuple[int, int, int, int]] = {}  # column -> its open merge down
    for number, tr in enumerate(table._tbl.tr_lst):
        before = tr.xpath("./w:trPr/w:gridBefore/@w:val")
        column = int(before[0]) if before else 0
        cells = [""] * column
        for tc in tr.tc_lst:
            width = max(tc.grid_span, 1)
            merge = tc.vMerge
            if merge == "continue" and column in down:
                top, left, height, span_width = down[column]
                down[column] = (top, left, height + 1, span_width)
                cells += [""] * width
            else:
                for start in [c for c in down if column <= c < column + width]:
                    spans.append(down.pop(start))
                text = "\n".join(paragraph_text(p) for p in _Cell(tc, table).paragraphs)
                cells += [text] + [""] * (width - 1)
                if merge == "restart":
                    down[column] = (number, column, 1, width)
                elif width > 1:
                    spans.append((number, column, 1, width))
            column += width
        rows.append(cells)
    spans += down.values()
    kept = sorted(span for span in spans if span[2] > 1 or span[3] > 1)
    return RawBlock(text="", page=page, rows=rows, spans=kept or None)
