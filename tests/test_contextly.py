"""How Contextly uses the parser: ``parse_bytes`` and ``Chunker(max_tokens=400, overlap=50)``.

Every chunk must say on its own where it belongs (article, section, table row), because the
agent answering from it never sees the chunks next to it. The fixtures are built here; they
imitate the documents Contextly found the defects in (lex.uz laws, Central Bank registers in
Excel, technical notes in Markdown).
"""

import re
from io import BytesIO
from pathlib import Path

import docx
import pytest
from docx.document import Document as DocxDocument
from docx.oxml import parse_xml
from docx.text.paragraph import Paragraph
from test_xlsx import cell, row, workbook
from uzru_parser import BlockType, Chunk, Chunker, Document, DocumentError, Parser

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def read(data: bytes, kind: str) -> tuple[Document, list[Chunk]]:
    document = Parser(layout_model=False).parse_bytes(data, kind, f"document.{kind}")
    return document, Chunker(max_tokens=400, overlap=50).chunk(document)


def docx_bytes(document: DocxDocument) -> bytes:
    stream = BytesIO()
    document.save(stream)
    return stream.getvalue()


def nothing_lost(document: Document, chunks: list[Chunk]) -> list[str]:
    """Words (3+ letters) of the document that no chunk holds."""
    words = set(re.findall(r"\w{3,}", document.text.lower()))
    held = set(re.findall(r"\w{3,}", "\n".join(c.text for c in chunks).lower()))
    return sorted(words - held)


SENTENCE = "Valyuta operatsiyalari qonunchilikka muvofiq amalga oshiriladi va nazorat qilinadi. "


# --- Defect 1: a digit raised with w:position ------------------------------------------------


def raised_run(paragraph: Paragraph, text: str, position: int, size: int = 16) -> None:
    run = paragraph.add_run(text)
    run._r.get_or_add_rPr().append(parse_xml(f'<w:position {W} w:val="{position}"/>'))
    run._r.get_or_add_rPr().append(parse_xml(f'<w:sz {W} w:val="{size}"/>'))


def test_a_digit_raised_with_position_is_a_superscript_and_the_article_a_heading() -> None:
    document = docx.Document()
    document.add_paragraph("2-bob. Valyutani tartibga solish")
    article = document.add_paragraph()
    article.add_run("11")
    raised_run(article, "1", 8)  # how lex.uz and LibreOffice write "11¹"
    article.add_run("-modda. Javobgarlik")
    document.add_paragraph(SENTENCE * 3)
    result, chunks = read(docx_bytes(document), "docx")
    headings = [b.text for b in result.blocks if b.type is BlockType.HEADING]
    assert "11¹-modda. Javobgarlik" in headings
    assert "111-modda" not in result.text
    assert chunks[-1].heading_path[-1] == "11¹-modda. Javobgarlik"


def test_a_lowered_digit_is_a_subscript_and_raised_words_are_kept() -> None:
    document = docx.Document()
    paragraph = document.add_paragraph("Suv H")
    raised_run(paragraph, "2", -6)
    paragraph.add_run("O; izoh")
    raised_run(paragraph, "bis", 8)  # not a number: kept as it is
    paragraph.add_run(" va moddalar 1")
    raised_run(paragraph, "2,3", 8)  # digits with a comma
    result, _ = read(docx_bytes(document), "docx")
    assert "Suv H₂O; izohbis va moddalar 1²,³" in result.text


def test_a_digit_raised_by_its_character_style_is_a_superscript() -> None:
    document = docx.Document()
    style = document.styles.add_style("Yuqori", 2)  # a character style
    style.element.get_or_add_rPr().append(parse_xml(f'<w:position {W} w:val="7"/>'))
    paragraph = document.add_paragraph("22")
    paragraph.add_run("3", style="Yuqori")
    paragraph.add_run("-modda. Kuchga kirishi")
    document.add_paragraph(SENTENCE)
    result, _ = read(docx_bytes(document), "docx")
    assert "22³-modda. Kuchga kirishi" in [b.text for b in result.blocks]


# --- Defect 2: Markdown headings are headings ------------------------------------------------

MARKDOWN_CASES = [
    ("# Doc\n\nIntro.", [("HEADING", 1, "Doc"), ("PARAGRAPH", None, "Intro.")]),
    ("## 3. A\n\ntext", [("HEADING", 2, "3. A"), ("PARAGRAPH", None, "text")]),
    (
        "## 5. Data\n\n### 5.1 a\n\ntext\n\n### 5.2 b\n\ntext",
        [
            ("HEADING", 2, "5. Data"),
            ("HEADING", 3, "5.1 a"),
            ("PARAGRAPH", None, "text"),
            ("HEADING", 3, "5.2 b"),
            ("PARAGRAPH", None, "text"),
        ],
    ),
    ("### 5.1 services\n\nText.", [("HEADING", 3, "5.1 services"), ("PARAGRAPH", None, "Text.")]),
    (
        "## 7. How\n\ntext\n\n### Step one the tick\n\nz",
        [
            ("HEADING", 2, "7. How"),
            ("PARAGRAPH", None, "text"),
            ("HEADING", 3, "Step one the tick"),
            ("PARAGRAPH", None, "z"),
        ],
    ),
    (
        "An intro paragraph.\n\n## 5. Data\n\n### 5.1 services\n\nText.",
        [
            ("PARAGRAPH", None, "An intro paragraph."),
            ("HEADING", 2, "5. Data"),
            ("HEADING", 3, "5.1 services"),
            ("PARAGRAPH", None, "Text."),
        ],
    ),
    (
        "**Bold.** Rest.\n\n---\n\n## 4. The moving parts\n\ntext",
        [
            ("PARAGRAPH", None, "Bold. Rest."),
            ("HEADING", 2, "4. The moving parts"),
            ("PARAGRAPH", None, "text"),
        ],
    ),
    (
        "### 5.2 `synced_pages` — what's fetched",
        [("HEADING", 3, "5.2 synced_pages — what's fetched")],
    ),
    (
        "1. first\n2. second\n\n```mermaid\n# not a heading\n```\n\nTitle\n=====\n\nSub\n---\n\nx",
        [
            ("LIST", None, "1. first\n2. second"),
            ("CODE", None, "# not a heading"),
            ("HEADING", 1, "Title"),
            ("HEADING", 2, "Sub"),
            ("PARAGRAPH", None, "x"),
        ],
    ),
]


@pytest.mark.parametrize(("markdown", "expected"), MARKDOWN_CASES)
def test_markdown_headings_are_never_read_again(
    markdown: str, expected: list[tuple[str, int | None, str]]
) -> None:
    result, _ = read(markdown.encode(), "md")
    assert [(b.type.name, b.level, b.text) for b in result.blocks] == expected


def test_markdown_heading_paths_follow_the_levels() -> None:
    text = (
        "# Connector Service\n\n*The courier.*\n\n## 3. What it's built from\n\n"
        + "| Layer | Choice |\n|---|---|\n| Queue | Redis |\n\n"
        + "## 4. The moving parts\n\n```mermaid\ngraph TB\n    BEAT --> REDIS\n```\n\n"
        + "## 5. Data it stores\n\n### 5.1 `services` — who is registered (PostgreSQL)\n\n"
        + SENTENCE * 40
        + "\n\n### 5.2 `synced_pages` — what's already been fetched (SQLite)\n\n"
        + "A local file that answers one question.\n\n## 7. How a sync actually happens\n\n"
        + "### Step one: the 60-second tick\n\nTicks. "
        + SENTENCE * 6
        + "\n\n### Step two: the actual sync\n\nSyncs. "
        + SENTENCE * 6
    )
    result, chunks = read(text.encode(), "md")
    assert len([b for b in result.blocks if b.type is BlockType.HEADING]) == 9
    local = next(c for c in chunks if "A local file that answers one question" in c.text)
    assert local.heading_path == [
        "Connector Service",
        "5. Data it stores",
        "5.2 synced_pages — what's already been fetched (SQLite)",
    ]
    assert not any("BEAT" in c.text and c.heading_path[-1].startswith("3.") for c in chunks)
    steps = [c.heading_path for c in chunks if "Ticks." in c.text or "Syncs." in c.text]
    assert {path[-1] for path in steps} == {
        "Step one: the 60-second tick",
        "Step two: the actual sync",
    }
    assert all(
        path[:2] == ["Connector Service", "7. How a sync actually happens"] for path in steps
    )
    assert not nothing_lost(result, chunks)


# --- Defects 3, 4, 5: Excel registers -------------------------------------------------------


def long_text(words: int, seed: str) -> str:
    """Sentences of about ``words`` words, a different text for every ``seed``."""
    vocabulary = f"loyiha {seed} ipoteka bozori hamkorlik natija taʼsir maqsad strategiya".split()
    sentences = [
        " ".join(vocabulary[(i + j) % len(vocabulary)] for j in range(12)).capitalize() + "."
        for i in range(words // 12)
    ]
    return " ".join(sentences)


def test_a_row_longer_than_a_chunk_names_its_key_in_every_chunk(tmp_path: Path) -> None:
    labels = ["T/r", "Loyiha ID", "Maqsad", "Natija", "Taʼsir", "Holati", "Izoh"]
    header = row(1, *(cell(f"{chr(65 + i)}1", label) for i, label in enumerate(labels)))
    short_rows = [
        row(n, cell(f"A{n}", n - 1), cell(f"B{n}", f"UIB-00{n - 1}"), cell(f"C{n}", "Qisqa maqsad"))
        for n in (2, 3, 4)
    ]
    long_cells = [cell(f"{chr(67 + i)}5", long_text(220, f"q{i}")) for i in range(5)]
    long_row = row(5, cell("A5", 4), cell("B5", "UIB-004"), *long_cells)
    path = workbook(
        tmp_path / "loyihalar.xlsx",
        [("Loyihalar va hamkorliklar", header + "".join(short_rows) + long_row, [], False)],
    )
    result, chunks = read(path.read_bytes(), "xlsx")
    parts = [c for c in chunks if any(f"q{i}" in c.text for i in range(5))]
    assert len(parts) >= 4
    for chunk in parts:
        assert "UIB-004" in chunk.text  # the row's key in every chunk of the row
        for line in chunk.text.split("\n"):
            for fragment in line.split(" | "):
                if any(f"q{i}" in fragment for i in range(5)):  # a piece of a long cell
                    assert re.match(
                        r"(\(continued\) )?(Maqsad|Natija|Taʼsir|Holati|Izoh): ", fragment
                    )
    continued = [c for c in parts if not c.metadata["tables"][0]["rows"]]
    assert all(
        c.text.startswith("Loyihalar va hamkorliklar\nT/r: 4 | Loyiha ID: UIB-004")
        for c in continued
    )
    assert all(c.token_count <= 400 for c in chunks)
    assert not nothing_lost(result, chunks)


def test_a_long_header_is_indexed_once_and_its_short_labels_repeated(tmp_path: Path) -> None:
    names = ["Loyiha ID", "Masʼul tarkibiy tuzilma", "Holati", "Natija", "Byudjet"]
    labels = [
        f"{name} (loyihani amalga oshirgan departament yoki boshqarma, uning vazifalari va "
        "masʼul xodimlari haqida batafsil izoh)"
        for name in names
    ]
    assert all(len(label) >= 110 for label in labels)  # about 120 characters each
    header = row(1, *(cell(f"{chr(65 + i)}1", label) for i, label in enumerate(labels)))
    rows = [
        row(
            n,
            *(
                cell(f"{chr(65 + i)}{n}", f"UIB-{n:03d}" if i == 0 else f"{SENTENCE[:60]}{n}")
                for i in range(5)
            ),
        )
        for n in range(2, 40)
    ]
    path = workbook(tmp_path / "reyestr.xlsx", [("Loyihalar", header + "".join(rows), [], False)])
    result, chunks = read(path.read_bytes(), "xlsx")
    short = " | ".join(names)
    with_rows = [c for c in chunks if "UIB-" in c.text]
    assert len(with_rows) >= 2
    assert all(short in c.text.split("\n")[:3] for c in with_rows)
    full = [c for c in chunks if "batafsil izoh" in c.text]
    assert len(full) == 1 and "UIB-" not in full[0].text  # the full header, once, on its own
    assert not nothing_lost(result, chunks)


def test_template_rows_holding_only_a_running_number_are_skipped(tmp_path: Path) -> None:
    labels = ["T/r", "Hujjat raqami", "Sana", "Holat"]
    header = row(1, *(cell(f"{chr(65 + i)}1", label) for i, label in enumerate(labels)))
    filled = [
        row(
            n,
            cell(f"A{n}", n - 1),
            cell(f"B{n}", f"QR-{n}"),
            cell(f"C{n}", "12.01.2024"),
            cell(f"D{n}", "bajarildi"),
        )
        for n in (2, 3, 4)
    ]
    template = [
        row(n, cell(f"A{n}", n - 1), cell(f"D{n}", None, formula=f'IF(B{n}="","",1)'))
        for n in range(5, 202)
    ]
    path = workbook(
        tmp_path / "shablon.xlsx",
        [("Hujjatlar reyestri", header + "".join(filled + template), [], False)],
    )
    result, chunks = read(path.read_bytes(), "xlsx")
    assert result.metadata.extra["empty_rows_skipped"] == 197
    assert len(chunks) == 1
    assert chunks[0].text.split("\n")[2:] == [
        "T/r | Hujjat raqami | Sana | Holat",
        "1 | QR-2 | 12.01.2024 | bajarildi",
        "2 | QR-3 | 12.01.2024 | bajarildi",
        "3 | QR-4 | 12.01.2024 | bajarildi",
    ]


def test_only_rows_left_empty_but_for_their_number_are_skipped(tmp_path: Path) -> None:
    rows = row(1, cell("A1", "T/r"), cell("B1", "Nomi")) + "".join(
        row(n, cell(f"A{n}", n - 1), cell(f"B{n}", "Olma" if n != 4 else None)) for n in range(2, 7)
    )
    path = workbook(tmp_path / "aralash.xlsx", [("Ro'yxat", rows, [], False)])
    result, _ = read(path.read_bytes(), "xlsx")
    table = next(b for b in result.blocks if b.type is BlockType.TABLE)
    # Row 3 holds only its running number: a row kept for later. Every other row has a value.
    assert [r[0] for r in table.extra["rows"]] == ["T/r", "1", "2", "4", "5"]
    assert result.metadata.extra["empty_rows_skipped"] == 1


def test_numbers_in_a_one_column_sheet_are_data(tmp_path: Path) -> None:
    rows = row(1, cell("A1", "Raqam")) + "".join(row(n, cell(f"A{n}", n - 1)) for n in range(2, 6))
    path = workbook(tmp_path / "raqamlar.xlsx", [("Raqamlar", rows, [], False)])
    result, _ = read(path.read_bytes(), "xlsx")
    assert result.metadata.extra["empty_rows_skipped"] == 0
    assert "4" in result.text.split()


# --- Defect 6: a table flattened into text ---------------------------------------------------


def test_a_row_number_on_its_own_line_keeps_its_cells_together() -> None:
    rows = []
    for item in range(1, 13):
        rows += [
            f"9.3.{item}",
            f"Kapital harakati bilan bogʻliq {item}-holat boʻyicha talablar buzilganda {SENTENCE}",
            f"har bir holat uchun bank jami kapitalining 0,{item} foizi, biroq 10 mlrd. "
            "soʻmdan koʻp boʻlmagan miqdorda jarima",
        ]
    text = "9-boʻlim. Valyuta qonunchiligini buzish\n\n" + "\n".join(rows) + "\n"
    result, chunks = read(text.encode(), "txt")
    assert len(chunks) > 1
    for item in range(1, 13):
        holding = [c for c in chunks if f"9.3.{item} Kapital" in c.text]
        assert len(holding) == 1 and f"0,{item} foizi, biroq 10 mlrd" in holding[0].text
    assert all(c.heading_path == ["9-boʻlim. Valyuta qonunchiligini buzish"] for c in chunks)


# --- Keep working --------------------------------------------------------------------------


def test_a_text_law_is_chunked_by_article() -> None:
    articles = []
    for number in ("10", "11", "11¹", "12"):
        articles.append(f"{number}-modda. Moddaning nomi {number}\n\n" + SENTENCE * 18)
    text = "2-bob. Valyutani tartibga solish\n\n" + "\n\n".join(articles)
    for kind, data in (
        ("txt", text),
        ("md", text.replace("2-bob", "## 2-bob").replace("\n\n1", "\n\n### 1")),
    ):
        result, chunks = read(data.encode(), kind)
        assert "11¹-modda. Moddaning nomi 11¹" in [b.text for b in result.blocks]
        for chunk in chunks:
            named = re.findall(r"^\d+¹?-modda\.", chunk.text, re.MULTILINE)
            assert len(named) <= 1  # no chunk mixes two articles
            assert chunk.heading_path[-1].startswith(named[0][:-1] if named else "")
        assert not nothing_lost(result, chunks)


def test_a_simple_sheet_is_one_chunk_under_its_title(tmp_path: Path) -> None:
    rows = row(1, cell("A1", "ID"), cell("B1", "Name"), cell("C1", "City")) + "".join(
        row(n, cell(f"A{n}", n - 1), cell(f"B{n}", f"Customer {n}"), cell(f"C{n}", "Tashkent"))
        for n in range(2, 8)
    )
    path = workbook(tmp_path / "sample_text.xlsx", [("Customers", rows, [], False)])
    result, chunks = read(path.read_bytes(), "xlsx")
    assert len(chunks) == 1 and chunks[0].heading_path == ["Customers"]
    assert chunks[0].text.startswith("Customers\n\nID | Name | City\n1 | Customer 2 | Tashkent")
    assert "6 | Customer 7 | Tashkent" in chunks[0].text


def test_a_wide_sheet_repeats_its_thirteen_labels(tmp_path: Path) -> None:
    labels = [
        "T/r",
        "Raqam",
        "Sana",
        "Nomi",
        "Turi",
        "Muallif",
        "Masʼul",
        "Holat",
        "Muddat",
        "Ijrochi",
        "Izoh",
        "Havola",
        "Belgi",
    ]
    header = row(1, *(cell(f"{chr(65 + i)}1", label) for i, label in enumerate(labels)))
    rows = [
        row(
            n,
            *(cell(f"{chr(65 + i)}{n}", f"{label} {n} qiymati") for i, label in enumerate(labels)),
        )
        for n in range(2, 40)
    ]
    path = workbook(
        tmp_path / "reyestr.xlsx", [("Hujjatlar reyestri", header + "".join(rows), [], False)]
    )
    result, chunks = read(path.read_bytes(), "xlsx")
    assert len(chunks) > 2
    line = " | ".join(labels)
    assert all(line in c.text.split("\n")[:3] for c in chunks)
    assert not nothing_lost(result, chunks)


def test_a_report_with_numbered_heading_styles_has_one_chunk_per_section() -> None:
    document = docx.Document()
    document.add_heading("Отчёт AI-Sandbox", level=0)
    document.add_paragraph("Отчёт о работе песочницы с 11 по 25 сентября.")
    document.add_heading("Выполнено", level=1)
    titles = [f"{n}. Раздел номер {n}" for n in range(1, 7)] + [
        "7. Проверка каждого обращения к ИИ"
    ]
    for title in titles:
        document.add_heading(title, level=2)
        document.add_paragraph(
            "Проверка выполнена, замечаний нет, результаты записаны в журнал. " * 8
        )
    result, chunks = read(docx_bytes(document), "docx")
    paths = [" > ".join(c.heading_path) for c in chunks]
    assert "Выполнено > 7. Проверка каждого обращения к ИИ" in paths
    assert paths[1:] == [f"Выполнено > {title}" for title in titles]  # one chunk per section
    assert not nothing_lost(result, chunks)


def test_contextly_errors_are_short_and_readable() -> None:
    parser = Parser(layout_model=False)
    with pytest.raises(DocumentError, match=r"^document\.txt is empty$"):
        parser.parse_bytes(b"", "txt", "document.txt")
    with pytest.raises(DocumentError, match=r"^document\.xlsx is not a valid XLSX file$"):
        parser.parse_bytes(b"PK\x03\x04 broken", "xlsx", "document.xlsx")
