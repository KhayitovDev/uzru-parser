"""Markdown (.md, .markdown) into raw blocks, the same block model as DOCX.

Headings (ATX "#" and setext "===" / "---"), paragraphs (hard-wrapped lines joined), lists
(nesting and labels kept), GFM pipe tables (the first row is the header), fenced and
indented code (kept verbatim), block quotes (without "> "), YAML front matter (its title is
the document's title; not body text) and horizontal rules (a boundary, no text). Inline
markup is removed and its words kept: **bold**, _italic_, `code`, [text](url) -> "text (url)",
![alt](src) -> "alt", raw HTML tags.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field

from .models import Document
from .plaintext import DELIMITER_ROW, decode_text, text_document
from .structure import MARKUP, RawBlock

ATX = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
SETEXT = re.compile(r"^ {0,3}(=+|-+)[ \t]*$")
RULE = re.compile(r"^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$")
FENCE = re.compile(r"^( {0,3})(`{3,}|~{3,})(.*)$")
QUOTE = re.compile(r"^ {0,3}> ?")
ITEM = re.compile(r"^([ \t]*)([-*+]|\d{1,9}[.)]|[a-z][)])[ \t]+(.*)$")
HTML_BLOCK = re.compile(r"^ {0,3}</?[A-Za-z!][^>]*>")
FRONT_MATTER_TITLE = re.compile(r"""^title[ \t]*:[ \t]*(['"]?)(.*?)\1[ \t]*$""", re.IGNORECASE)
TAB = "    "
#: A list item's nesting level is counted in steps of this many columns of indentation.
INDENT_STEP = 2

# Inline markup, removed in this order (code spans first: their content is not markup).
CODE_SPAN = re.compile(r"(`+)(.+?)\1", re.DOTALL)
IMAGE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
#: [text](address "title"): the text and the address are kept, the title is not.
LINK = re.compile(r"""\[([^\]]*)\]\(\s*<?([^)\s>]*)>?(?:\s+["'(][^)]*)?\s*\)""")
REFERENCE_LINK = re.compile(r"\[([^\]]+)\]\[[^\]]*\]")
AUTOLINK = re.compile(r"<((?:https?|ftp|mailto):[^>\s]+)>")
HTML_TAG = re.compile(r"</?[A-Za-z][A-Za-z0-9-]*(?:\s[^<>]*)?/?>|<!--.*?-->", re.DOTALL)
#: Tags that break a line or a block: a space in the text; other tags (b, i, span) vanish.
HTML_BREAK = re.compile(
    r"</?(?:br|p|div|li|tr|td|th|h[1-6]|table|ul|ol|blockquote)\b[^<>]*/?>", re.IGNORECASE
)
STRONG = re.compile(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1")
STAR_EMPHASIS = re.compile(r"(?<![*\w])\*(?=\S)(.+?)(?<=\S)\*(?![*\w])")
UNDERSCORE_EMPHASIS = re.compile(r"(?<![_\w])_(?=\S)(.+?)(?<=\S)_(?![_\w])")
STRIKE = re.compile(r"~~(?=\S)(.+?)(?<=\S)~~")
ESCAPE = re.compile(r"\\([!-/:-@\[-`{-~])")
PLACEHOLDER = "\x00{}\x00"
PLACEHOLDER_BACK = re.compile(r"\x00(\d+)\x00")


def parse_markdown(data: bytes, name: str, kind: str = "md") -> Document:
    text, encoding = decode_text(data, name)
    lines = text.split("\n")
    title, start = _front_matter(lines)
    reader = _Reader()
    reader.read(lines[start:])
    if title is None:
        title = next((b.text for b in reader.blocks if b.heading_level == 1), None)
    return text_document(name, kind, reader.blocks, title, encoding)


def inline_text(text: str) -> str:
    """Text without its inline markup, its words kept."""
    spans: list[str] = []

    def keep(match: re.Match[str]) -> str:
        spans.append(match.group(2).strip())
        return PLACEHOLDER.format(len(spans) - 1)

    text = CODE_SPAN.sub(keep, text)
    text = IMAGE.sub(r"\1", text)
    text = LINK.sub(_link, text)
    text = REFERENCE_LINK.sub(r"\1", text)
    text = AUTOLINK.sub(r"\1", text)
    text = HTML_BREAK.sub(" ", text)
    text = HTML_TAG.sub("", text)
    for pattern in (STRONG, STRIKE):
        text = pattern.sub(lambda m: m.group(m.lastindex or 1), text)
    text = STAR_EMPHASIS.sub(r"\1", text)
    text = UNDERSCORE_EMPHASIS.sub(r"\1", text)
    text = ESCAPE.sub(r"\1", text)
    text = html.unescape(text)
    text = PLACEHOLDER_BACK.sub(lambda m: spans[int(m.group(1))], text)
    return " ".join(text.split())


def _link(match: re.Match[str]) -> str:
    """A link's text with its address: "guide (https://x.uz)", the address once when the text
    is the address itself."""
    text, address = match.group(1).strip(), match.group(2).strip()
    if not address or text == address:
        return text or address
    return f"{text} ({address})" if text else address


def _front_matter(lines: list[str]) -> tuple[str | None, int]:
    """The front matter's title and the first line after it."""
    if not lines or lines[0].strip() != "---":
        return None, 0
    for end in range(1, len(lines)):
        if lines[end].strip() in ("---", "..."):
            title = None
            for line in lines[1:end]:
                match = FRONT_MATTER_TITLE.match(line.strip())
                if match and match.group(2).strip():
                    title = match.group(2).strip()
                    break
            return title, end + 1
    return None, 0  # no closing line: not front matter


def ocr_blocks(text: str, page: int) -> list[RawBlock]:
    """An OCR model's answer (Markdown) as raw blocks of ``page``. A "#" line is only a
    heading candidate: whether it is a heading, and at what level, is decided over the whole
    document, as for its other lines."""
    reader = _Reader(ocr=True)
    reader.read(text.split("\n"))
    for raw in reader.blocks:
        raw.page = page
        raw.source = "ocr"
    return reader.blocks


@dataclass
class _Reader:
    ocr: bool = False  # an OCR model's answer: its "#" lines are candidates, not headings
    blocks: list[RawBlock] = field(default_factory=list)
    paragraph: list[str] = field(default_factory=list)
    list_indents: list[int] = field(default_factory=list)  # open lists' indentation
    after_blank: bool = False  # the line before was blank

    def read(self, lines: list[str]) -> None:
        index = 0
        while index < len(lines):
            following = self._line(lines, index)
            self.after_blank = not lines[following - 1].strip()
            index = following
        self._flush()

    def _line(self, lines: list[str], index: int) -> int:
        line = lines[index].replace("\t", TAB)
        if not line.strip():
            self._flush()
            return index + 1
        if fence := FENCE.match(line):
            return self._fenced(lines, index, fence)
        if self.paragraph and SETEXT.match(line):
            level = 1 if line.strip().startswith("=") else 2
            text = inline_text(" ".join(self.paragraph))
            self.paragraph = []
            self._heading(text, level)
            return index + 1
        if RULE.match(line):
            self._flush()
            self.list_indents = []
            return index + 1
        if heading := ATX.match(line):
            self._flush()
            self.list_indents = []
            self._heading(inline_text(heading.group(2) or ""), len(heading.group(1)))
            return index + 1
        following = lines[index + 1] if index + 1 < len(lines) else ""
        if "|" in line and "|" in following and DELIMITER_ROW.match(following):
            return self._table(lines, index)
        if QUOTE.match(line):
            return self._quote(lines, index)
        if item := ITEM.match(line):
            return self._item(item, index)
        if line.startswith(TAB) and not self.paragraph and not self.list_indents:
            return self._indented_code(lines, index)
        if HTML_BLOCK.match(line) and not self.paragraph:
            self._flush()
        indent = len(line) - len(line.lstrip())
        if self.list_indents and self.after_blank and indent <= self.list_indents[0]:
            self.list_indents = []  # a paragraph after the list, not inside its last item
        self.paragraph.append(line.strip())  # a hard-wrapped line goes on with its paragraph
        return index + 1

    def _flush(self) -> None:
        if not self.paragraph:
            return
        text = inline_text(" ".join(self.paragraph))
        self.paragraph = []
        if not text:
            return
        if self.list_indents and self.blocks and self.blocks[-1].list_item:
            last = self.blocks[-1]  # a lazy or indented line of the item above
            last.text = f"{last.text} {text}"
            return
        self.list_indents = []
        self.blocks.append(RawBlock(text=text, page=1))

    def _heading(self, text: str, level: int) -> None:
        if text and self.ocr:
            self.blocks.append(RawBlock(text=text, page=1, layout_title=True))
        elif text:
            self.blocks.append(
                RawBlock(text=text, page=1, heading_level=level, heading_source=MARKUP)
            )

    def _fenced(self, lines: list[str], index: int, fence: re.Match[str]) -> int:
        self._flush()
        self.list_indents = []
        marker = fence.group(2)
        indent = len(fence.group(1))
        body: list[str] = []
        end = index + 1
        while end < len(lines):
            stripped = lines[end].strip()
            if stripped.startswith(marker[0] * len(marker)) and not stripped.strip(marker[0]):
                break
            body.append(_dedent(lines[end], indent))
            end += 1
        self._code(body)
        return end + 1

    def _indented_code(self, lines: list[str], index: int) -> int:
        body: list[str] = []
        end = index
        while end < len(lines):
            line = lines[end].replace("\t", TAB)
            if line.strip() and not line.startswith(TAB):
                break
            body.append(line[len(TAB) :])
            end += 1
        while body and not body[-1].strip():
            body.pop()
        self._code(body)
        return end

    def _code(self, body: list[str]) -> None:
        text = "\n".join(body).strip("\n")
        if text.strip():
            self.blocks.append(RawBlock(text=text, page=1, role="code"))

    def _quote(self, lines: list[str], index: int) -> int:
        self._flush()
        self.list_indents = []
        inner: list[str] = []
        end = index
        while end < len(lines) and lines[end].strip():
            line = lines[end]
            inner.append(QUOTE.sub("", line, count=1) if QUOTE.match(line) else line)
            end += 1
        quoted = _Reader(ocr=self.ocr)
        quoted.read(inner)
        self.blocks.extend(quoted.blocks)
        return end

    def _item(self, item: re.Match[str], index: int) -> int:
        self._flush()
        indent = len(item.group(1))
        while self.list_indents and indent < self.list_indents[-1]:
            self.list_indents.pop()
        if not self.list_indents or indent > self.list_indents[-1]:
            self.list_indents.append(indent)
        label = item.group(2)
        label = "•" if label in "-*+" else label
        text = inline_text(item.group(3))
        level = len(self.list_indents) - 1
        self.blocks.append(
            RawBlock(text=f"{label} {text}", page=1, list_item=True, list_level=level)
        )
        return index + 1

    def _table(self, lines: list[str], index: int) -> int:
        self._flush()
        self.list_indents = []
        rows = [_row(lines[index])]
        end = index + 2
        while end < len(lines) and lines[end].strip() and "|" in lines[end]:
            rows.append(_row(lines[end]))
            end += 1
        width = len(rows[0])
        rows = [(row + [""] * width)[:width] for row in rows]
        self.blocks.append(RawBlock(text="", page=1, rows=rows, header_rows=1, cells_exact=True))
        return end


def _row(line: str) -> list[str]:
    body = line.strip()
    body = body[1:] if body.startswith("|") else body
    body = body[:-1] if body.endswith("|") and not body.endswith("\\|") else body
    return [inline_text(cell) for cell in re.split(r"(?<!\\)\|", body)]


def _dedent(line: str, indent: int) -> str:
    """A fence's line without the fence's own indentation."""
    spaces = len(line) - len(line.lstrip(" "))
    return line[min(spaces, indent) :]
