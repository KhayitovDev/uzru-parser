"""A table row as text keeps every cell in its column: an empty cell is written "—", so a
value never moves into the column before it. Merged cells are written once (across) or
repeated (down), two-level headers become one line of full labels, and block text and chunk
text read the same."""

from io import BytesIO
from pathlib import Path

import docx
from test_tables import new_page
from test_xlsx import cell, row, workbook
from uzru_parser import BlockType, Chunk, Chunker, Document, Parser

LABELS = ["Kod", "Q1 reja", "Q1 fakt", "Q2 reja", "Q2 fakt"]
#: Rows with empty cells: in the middle, two in a row, in the first column, at the end; a
#: real "0" and "-" stay as they are.
DATA = [
    ["A-1", "10", "20", "30", "40"],
    ["A-2", "11", "", "31", "41"],
    ["A-3", "12", "", "", "42"],
    ["", "13", "23", "33", "43"],
    ["A-5", "14", "24", "", ""],
    ["A-6", "0", "-", "34", "44"],
]
EXPECTED = [
    "Kod | Q1 reja | Q1 fakt | Q2 reja | Q2 fakt",
    "A-1 | 10 | 20 | 30 | 40",
    "A-2 | 11 | — | 31 | 41",
    "A-3 | 12 | — | — | 42",
    "— | 13 | 23 | 33 | 43",
    "A-5 | 14 | 24",
    "A-6 | 0 | - | 34 | 44",
]
TWO_LEVEL = "Kod | 1-chorak Reja | 1-chorak Fakt | 2-chorak Reja | 2-chorak Fakt"


def read(data: bytes, kind: str) -> tuple[Document, list[Chunk]]:
    document = Parser(layout_model=False).parse_bytes(data, kind, f"document.{kind}")
    return document, Chunker(max_tokens=400, overlap=50).chunk(document)


def table_of(document: Document) -> str:
    return next(b.text for b in document.blocks if b.type is BlockType.TABLE)


def letters(n: int) -> str:
    return "ABCDEFGHIJ"[n]


def sheet(rows: list[list[str]]) -> str:
    return "".join(
        row(r, *(cell(f"{letters(c)}{r}", value) for c, value in enumerate(values) if value))
        for r, values in enumerate(rows, start=1)
    )


def xlsx(tmp_path: Path, rows: str, merged: list[str] | None = None) -> bytes:
    return workbook(tmp_path / "t.xlsx", [("Reja", rows, merged or [], False)]).read_bytes()


def docx_table(rows: list[list[str]]) -> tuple[docx.document.Document, docx.table.Table]:
    document = docx.Document()
    document.add_paragraph("Reja va fakt koʻrsatkichlari jadvalda keltirilgan.")
    table = document.add_table(rows=len(rows), cols=len(rows[0]))
    for cells, values in zip(table.rows, rows, strict=True):
        for target, value in zip(cells.cells, values, strict=True):
            target.text = value
    return document, table


def docx_bytes(document: docx.document.Document) -> bytes:
    stream = BytesIO()
    document.save(stream)
    return stream.getvalue()


# --- Empty cells keep their place ---------------------------------------------------------


def test_xlsx_empty_cells_keep_their_column(tmp_path: Path) -> None:
    document, chunks = read(xlsx(tmp_path, sheet([LABELS, *DATA])), "xlsx")
    assert table_of(document).split("\n") == EXPECTED
    assert "A-2 | 11 | — | 31 | 41" in document.text
    assert chunks[0].text.split("\n")[2:] == EXPECTED  # the chunk reads like the block


def test_markdown_empty_cells_keep_their_column() -> None:
    lines = ["| " + " | ".join(LABELS) + " |", "|" + "---|" * 5]
    lines += ["| " + " | ".join(values) + " |" for values in DATA]
    document, chunks = read("\n".join(lines).encode(), "md")
    assert table_of(document).split("\n") == EXPECTED
    assert chunks[0].text.split("\n") == EXPECTED


def test_docx_empty_cells_keep_their_column() -> None:
    document, _ = docx_table([LABELS, *DATA])
    result, chunks = read(docx_bytes(document), "docx")
    assert table_of(result).split("\n") == EXPECTED
    assert "\n".join(EXPECTED) in chunks[0].text


def pdf_grid(path: Path, cells: list[list[str]]) -> Path:
    pdf, page = new_page()
    x = [72 + 90 * i for i in range(len(cells[0]) + 1)]
    y = [100 + 25 * i for i in range(len(cells) + 1)]
    for top in y:
        page.draw_line((x[0], top), (x[-1], top), color=(0, 0, 0), width=0.8)
    for left in x:
        page.draw_line((left, y[0]), (left, y[-1]), color=(0, 0, 0), width=0.8)
    for r, values in enumerate(cells):
        for c, value in enumerate(values):
            if value:
                page.insert_text((x[c] + 4, y[r] + 17), value, fontname="R", fontsize=10)
    pdf.save(path)
    return path


def test_pdf_empty_cells_keep_their_column(tmp_path: Path) -> None:
    path = pdf_grid(tmp_path / "jadval.pdf", [LABELS, *DATA])
    document, chunks = read(path.read_bytes(), "pdf")
    assert table_of(document).split("\n") == EXPECTED
    assert "\n".join(EXPECTED) in chunks[0].text


def test_full_rows_read_as_before(tmp_path: Path) -> None:
    rows = [LABELS, DATA[0], ["B-1", "1", "2", "3", "4"]]
    document, _ = read(xlsx(tmp_path, sheet(rows)), "xlsx")
    assert table_of(document) == "\n".join(" | ".join(values) for values in rows)


# --- Merged cells ---------------------------------------------------------------------------

TWO_LEVEL_ROWS = row(1, cell("A1", "Kod"), cell("B1", "1-chorak"), cell("D1", "2-chorak")) + row(
    2, cell("B2", "Reja"), cell("C2", "Fakt"), cell("D2", "Reja"), cell("E2", "Fakt")
)
TWO_LEVEL_MERGES = ["A1:A2", "B1:C1", "D1:E1"]


def test_a_two_level_header_is_one_line_of_full_labels(tmp_path: Path) -> None:
    rows = TWO_LEVEL_ROWS + sheet([[], [], *DATA])
    document, chunks = read(xlsx(tmp_path, rows, TWO_LEVEL_MERGES), "xlsx")
    expected = [TWO_LEVEL, *EXPECTED[1:]]
    assert table_of(document).split("\n") == expected
    assert chunks[0].text.split("\n")[2:] == expected


def test_a_split_table_repeats_its_two_level_header_in_every_chunk(tmp_path: Path) -> None:
    many = [[f"K-{n}", str(n), "", str(n + 1), str(n + 2)] for n in range(120)]
    rows = TWO_LEVEL_ROWS + sheet([[], [], *many])
    _, chunks = read(xlsx(tmp_path, rows, TWO_LEVEL_MERGES), "xlsx")
    assert len(chunks) > 2
    for chunk in chunks:
        lines = chunk.text.split("\n")
        assert TWO_LEVEL in lines[:3]
        assert all(" | — | " in line for line in lines if line.startswith("K-"))


def test_cells_of_a_long_row_carry_their_full_labels(tmp_path: Path) -> None:
    long = "Reja bajarilishi boʻyicha batafsil izoh va tahlil natijalari. " * 40
    rows = TWO_LEVEL_ROWS + sheet([[], [], ["A-1", long, long, "7", "8"]])
    _, chunks = read(xlsx(tmp_path, rows, TWO_LEVEL_MERGES), "xlsx")
    text = "\n".join(c.text for c in chunks)
    assert "1-chorak Reja: Reja bajarilishi" in text
    assert "2-chorak Fakt: 8" in text


def test_a_vertically_merged_label_is_repeated_not_empty(tmp_path: Path) -> None:
    rows = sheet(
        [
            ["Hudud", "Koʻrsatkich", "Qiymat"],
            ["Toshkent", "Gʻalla", "120"],
            ["", "Paxta", "80"],
            ["", "Jami", "200"],
        ]
    )
    document, _ = read(xlsx(tmp_path, rows, ["A2:A4"]), "xlsx")
    assert table_of(document).split("\n") == [
        "Hudud | Koʻrsatkich | Qiymat",
        "Toshkent | Gʻalla | 120",
        "Toshkent | Paxta | 80",
        "Toshkent | Jami | 200",
    ]
    table = next(b for b in document.blocks if b.type is BlockType.TABLE)
    assert table.extra["rows"][2][0] == ""  # the rows themselves are unchanged


def test_merged_across_cells_are_written_once(tmp_path: Path) -> None:
    rows = sheet(
        [
            LABELS,
            ["1-boʻlim. Rejalashtirilgan koʻrsatkichlar"],
            DATA[0],
            ["Jami", "", "", "100", "200"],
        ]
    )
    document, _ = read(xlsx(tmp_path, rows, ["A2:E2", "A4:C4"]), "xlsx")
    assert table_of(document).split("\n") == [
        EXPECTED[0],
        "1-boʻlim. Rejalashtirilgan koʻrsatkichlar",
        EXPECTED[1],
        "Jami | 100 | 200",
    ]


def test_docx_merged_cells_are_read_in_their_columns() -> None:
    values = [
        ["Kod", "1-chorak", "", "2-chorak", ""],
        ["", "Reja", "Fakt", "Reja", "Fakt"],
        ["Toshkent", "10", "", "30", "40"],
        ["", "11", "21", "31", "41"],
        ["Jami", "", "", "61", "81"],
    ]
    document, table = docx_table(values)
    table.cell(0, 0).merge(table.cell(1, 0)).text = "Kod"
    table.cell(0, 1).merge(table.cell(0, 2)).text = "1-chorak"
    table.cell(0, 3).merge(table.cell(0, 4)).text = "2-chorak"
    table.cell(2, 0).merge(table.cell(3, 0)).text = "Toshkent"
    table.cell(4, 0).merge(table.cell(4, 2)).text = "Jami"
    result, chunks = read(docx_bytes(document), "docx")
    block = next(b for b in result.blocks if b.type is BlockType.TABLE)
    assert block.text.split("\n") == [
        TWO_LEVEL,
        "Toshkent | 10 | — | 30 | 40",
        "Toshkent | 11 | 21 | 31 | 41",
        "Jami | 61 | 81",
    ]
    assert block.text in chunks[0].text


def test_pdf_merged_cells_are_written_once_across_and_repeated_down(tmp_path: Path) -> None:
    from test_tables import ruled_table

    pdf, page = new_page()
    ruled_table(page)
    path = tmp_path / "merged.pdf"
    pdf.save(path)
    document, _ = read(path.read_bytes(), "pdf")
    assert table_of(document).split("\n") == [
        "Boʻlim | 2023 | 2024",
        "Daromad | 5 | 6",
        "Kredit portfeli | 10 | 20",
        "Kredit portfeli | 30 | 40",
        "Jami | 76",
    ]


def test_block_text_and_chunk_text_show_the_same_rows(tmp_path: Path) -> None:
    rows = [LABELS] + [[f"R-{n}", str(n), "", "", str(n)] for n in range(200)]
    document, chunks = read(xlsx(tmp_path, sheet(rows)), "xlsx")
    block_lines = set(table_of(document).split("\n"))
    chunk_lines = {line for c in chunks for line in c.text.split("\n") if line.startswith("R-")}
    assert chunk_lines and chunk_lines <= block_lines
    assert all(c.token_count <= 400 for c in chunks)


# --- Plain text: tables aligned with spaces or tabs -----------------------------------------


def text_blocks(text: str) -> list[tuple[str, str]]:
    document, _ = read(text.encode(), "txt")
    return [(b.type.name, b.text) for b in document.blocks]


def test_a_text_table_aligned_with_spaces_is_a_table() -> None:
    text = (
        "Choraklik koʻrsatkichlar\n\n"
        "Kod     Reja    Fakt\n"
        "A-1     10      20\n"
        "A-2     11      21\n"
        "A-3     1250    1300\n"
    )
    assert text_blocks(text) == [
        ("PARAGRAPH", "Choraklik koʻrsatkichlar"),
        ("TABLE", "Kod | Reja | Fakt\nA-1 | 10 | 20\nA-2 | 11 | 21\nA-3 | 1250 | 1300"),
    ]


def test_an_empty_cell_of_an_aligned_text_table_keeps_its_column() -> None:
    text = (
        "Kod     Q1 reja   Q1 fakt   Q2 reja\n"
        "A-1     10        20        30\n"
        "A-2     11                  31\n"
        "        12        22        32\n"
    )
    assert text_blocks(text) == [
        (
            "TABLE",
            "Kod | Q1 reja | Q1 fakt | Q2 reja\nA-1 | 10 | 20 | 30\nA-2 | 11 | — | 31\n"
            "— | 12 | 22 | 32",
        )
    ]


def test_a_tab_separated_text_table_keeps_empty_cells() -> None:
    text = "Kod\tReja\tFakt\tIzoh\nA-1\t10\t20\tbajarildi\nA-2\t11\t\tkutilmoqda\n"
    assert text_blocks(text) == [
        ("TABLE", "Kod | Reja | Fakt | Izoh\nA-1 | 10 | 20 | bajarildi\nA-2 | 11 | — | kutilmoqda")
    ]


def test_a_wrapped_paragraph_is_not_a_table() -> None:
    text = (
        "Ushbu nizom banklar tomonidan valyuta operatsiyalarini  amalga\n"
        "oshirish tartibini belgilaydi.  Nizom talablari barcha banklar\n"
        "uchun majburiy hisoblanadi va  ular rasmiy eʼlon qilingan\n"
        "kundan boshlab kuchga kiradi.\n"
    )
    assert text_blocks(text) == [
        (
            "PARAGRAPH",
            "Ushbu nizom banklar tomonidan valyuta operatsiyalarini amalga oshirish tartibini "
            "belgilaydi. Nizom talablari barcha banklar uchun majburiy hisoblanadi va ular "
            "rasmiy eʼlon qilingan kundan boshlab kuchga kiradi.",
        )
    ]


def test_lines_spaced_out_but_not_in_columns_keep_their_line_breaks() -> None:
    text = "Hisobot    tayyorlandi\nIjrochi:  A. Karimov      tel. 123\nSana  2024-yil 15-yanvar\n"
    blocks = text_blocks(text)
    assert [kind for kind, _ in blocks] == ["PARAGRAPH"] * 3
    assert [line for _, line in blocks] == [
        "Hisobot tayyorlandi",
        "Ijrochi: A. Karimov tel. 123",
        "Sana 2024-yil 15-yanvar",
    ]


# --- Markdown: link addresses are kept ---------------------------------------------------------


def test_markdown_links_keep_their_address() -> None:
    text = (
        "Batafsil: [qoʻllanma](https://x.uz/guide) va [https://lex.uz](https://lex.uz), "
        "rasm ![sxema](a.png).\n"
    )
    document, _ = read(text.encode(), "md")
    assert document.blocks[0].text == (
        "Batafsil: qoʻllanma (https://x.uz/guide) va https://lex.uz, rasm sxema."
    )


def test_a_lone_note_is_written_alone_and_a_lone_number_keeps_its_column(tmp_path: Path) -> None:
    rows = sheet([LABELS, DATA[0], ["", "", "Izoh: maʼlumotlar dastlabki"], ["", "", "", "35"]])
    document, _ = read(xlsx(tmp_path, rows), "xlsx")
    assert table_of(document).split("\n")[2:] == ["Izoh: maʼlumotlar dastlabki", "— | — | — | 35"]


def test_two_equal_rows_are_not_joined_into_one_header(tmp_path: Path) -> None:
    rows = sheet([["Nomi", "Nomi"], ["Nomi", "Nomi"], ["Olma", "Nok"], ["Uzum", "Anor"]])
    document, _ = read(xlsx(tmp_path, rows), "xlsx")
    assert table_of(document).split("\n") == [
        "Nomi | Nomi",
        "Nomi | Nomi",
        "Olma | Nok",
        "Uzum | Anor",
    ]


# --- Plain text: a cell one space before the next column -----------------------------------

STAJ = [
    "Стаж            Устама      Қайта кўриш",
    "7-15 йил        18%         икки йилда",
    "15 йилдан ортиқ 27%         икки йилда",
]


def test_a_cell_one_space_before_the_next_column_is_its_own_cell() -> None:
    assert text_blocks("\n".join(STAJ) + "\n") == [
        (
            "TABLE",
            "Стаж | Устама | Қайта кўриш\n7-15 йил | 18% | икки йилда\n"
            "15 йилдан ортиқ | 27% | икки йилда",
        )
    ]


def test_such_a_row_in_the_middle_does_not_end_the_table() -> None:
    lines = [STAJ[0], STAJ[2], STAJ[1], "30 йилдан ортиқ 35%         ҳар йили"]
    assert text_blocks("\n".join(lines) + "\n") == [
        (
            "TABLE",
            "Стаж | Устама | Қайта кўриш\n15 йилдан ортиқ | 27% | икки йилда\n"
            "7-15 йил | 18% | икки йилда\n30 йилдан ортиқ | 35% | ҳар йили",
        )
    ]


def test_a_blank_column_range_is_still_an_empty_cell() -> None:
    lines = [*STAJ, "1-7 йил                     ҳар йили"]
    blocks = text_blocks("\n".join(lines) + "\n")
    assert blocks[0][1].split("\n")[-1] == "1-7 йил | — | ҳар йили"


def test_a_word_across_a_column_position_is_not_split() -> None:
    lines = [*STAJ, "15-йилдан-ортиқроқ 30%       ҳар йили"]
    blocks = text_blocks("\n".join(lines) + "\n")
    assert blocks[0][1].split("\n")[-1] == "15-йилдан-ортиқроқ | 30% | ҳар йили"


def test_a_cyrillic_paragraph_is_not_a_table() -> None:
    text = (
        "Ушбу низом банклар томонидан валюта операцияларини амалга ошириш\n"
        "тартибини белгилайди ва барча банклар учун мажбурий ҳисобланади.\n"
        "Низом расмий эълон қилинган кундан бошлаб кучга киради.\n"
    )
    assert [kind for kind, _ in text_blocks(text)] == ["PARAGRAPH"]
