"""XLSX: every visible sheet a heading and a table, read straight from the workbook's XML."""

import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

import pytest
from uzru_parser import BlockType, Chunker, DocumentError, Parser, parse

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
RELS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
STYLES = (
    f'<styleSheet xmlns="{MAIN}"><numFmts count="1">'
    '<numFmt numFmtId="164" formatCode="#,##0.00&quot; soʻm&quot;"/></numFmts>'
    '<cellXfs count="4"><xf numFmtId="0"/><xf numFmtId="14"/><xf numFmtId="10"/>'
    '<xf numFmtId="164"/></cellXfs></styleSheet>'
)
DATE, PERCENT, MONEY = 1, 2, 3  # cell styles above


def cell(ref: str, value: object, style: int = 0, formula: str | None = None) -> str:
    """A cell as Excel stores it: a formula with its last value, text written inline."""
    f = f"<f>{escape(formula)}</f>" if formula else ""
    if value is None:
        return f'<c r="{ref}">{f}</c>'
    if isinstance(value, str) and formula:
        return f'<c r="{ref}" t="str" s="{style}">{f}<v>{escape(value)}</v></c>'
    if isinstance(value, str):
        return f'<c r="{ref}" t="inlineStr"><is><t>{escape(value)}</t></is></c>'
    return f'<c r="{ref}" s="{style}">{f}<v>{value}</v></c>'


def workbook(path: Path, sheets: list[tuple[str, str, list[str], bool]]) -> Path:
    """sheets: (name, cells XML by row, merged ranges, hidden). Text cells use shared
    strings: a value "s:N" is item N of STRINGS."""
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(
            "[Content_Types].xml",
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>',
        )
        z.writestr(
            "_rels/.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="r" Type="{RELS}/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>",
        )
        listed, relations = [], []
        for number, (name, rows, merged, hidden) in enumerate(sheets, 1):
            state = ' state="hidden"' if hidden else ""
            listed.append(f'<sheet name="{name}" sheetId="{number}"{state} r:id="s{number}"/>')
            relations.append(
                f'<Relationship Id="s{number}" Type="{RELS}/worksheet" '
                f'Target="worksheets/sheet{number}.xml"/>'
            )
            merges = "".join(f'<mergeCell ref="{m}"/>' for m in merged)
            merges = f"<mergeCells>{merges}</mergeCells>" if merges else ""
            z.writestr(
                f"xl/worksheets/sheet{number}.xml",
                f'<worksheet xmlns="{MAIN}"><sheetData>{rows}</sheetData>{merges}</worksheet>',
            )
        relations.append(f'<Relationship Id="t" Type="{RELS}/styles" Target="styles.xml"/>')
        relations.append(
            f'<Relationship Id="u" Type="{RELS}/sharedStrings" Target="sharedStrings.xml"/>'
        )
        z.writestr(
            "xl/workbook.xml",
            f'<workbook xmlns="{MAIN}" xmlns:r="{RELS}"><sheets>{"".join(listed)}</sheets>'
            "</workbook>",
        )
        z.writestr(
            "xl/_rels/workbook.xml.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f"{''.join(relations)}</Relationships>",
        )
        z.writestr("xl/styles.xml", STYLES)
        items = "".join(f"<si><t xml:space='preserve'>{escape(s)}</t></si>" for s in STRINGS)
        rich = "<si><r><t>Kapital </t></r><r><rPr><b/></rPr><t>harakati</t></r></si>"
        z.writestr("xl/sharedStrings.xml", f'<sst xmlns="{MAIN}">{items}{rich}</sst>')
    return path


STRINGS = [
    "Markaziy bank jarimalari",  # 0
    "T/r",  # 1
    "Qoidabuzarlik turi",  # 2
    "Summa",  # 3
    "Sana",  # 4
    "Ulush",  # 5
    "1-boʻlim. Banklar tomonidan normativlar buzilishi",  # 6
    "Hisobot oʻz vaqtida taqdim etilmagan",  # 7
    "Ҳудуд",  # 8
    "Кўрсаткич",  # 9
    "Тошкент шаҳри",  # 10
    "Ғалла ҳосили",  # 11
    "Пахта ҳосили",  # 12
    "Объём кредитов_x000D_",  # 13: "_x000D_" is a carriage return written as text
    "Ёмкость рынка",  # 14
    "maxfiy",  # 15
    "faol",  # 16
]
RICH = len(STRINGS)  # the rich-text item after them


def s(ref: str, item: int, style: int = 0) -> str:
    return f'<c r="{ref}" t="s" s="{style}"><v>{item}</v></c>'


def row(number: int, *cells: str) -> str:
    return f'<row r="{number}">{"".join(cells)}</row>'


FINES = "".join(
    [
        row(1, s("A1", 0)),
        row(3, s("A3", 1), s("B3", 2), s("C3", 3), s("D3", 4), s("F3", 5)),
        row(4, s("A4", 6)),
        row(
            5,
            cell("A5", "1.1"),
            s("B5", 7),
            cell("C5", 1250.5, MONEY),
            cell("D5", 45306, DATE),
            cell("F5", 0.10351, PERCENT, formula="C5/C7"),
        ),
        row(
            6,
            cell("A6", "1.2"),
            f'<c r="B6" t="s"><v>{RICH}</v></c>',
            cell("C6", 10830, MONEY),
            cell("D6", 45337, DATE),
            cell("F6", 0.89649, PERCENT, formula="C6/C7"),
        ),
        row(7, s("B7", 3), cell("C7", 12080.5, MONEY, formula="SUM(C5:C6)")),
    ]
)
REPORT = "".join(
    [
        row(1, s("A1", 8), s("B1", 9), cell("C1", "Қиймат")),
        row(2, s("A2", 10), s("B2", 11), cell("C2", 120)),
        row(3, s("B3", 12), cell("C3", 80)),
        row(4, cell("B4", "Жами"), cell("C4", 200, formula="C2+C3")),
    ]
)
RUSSIAN = "".join(
    [
        row(1, cell("A1", "Показатель"), cell("B1", "2023"), cell("C1", "2024")),
        row(2, s("A2", 13), cell("B2", 100), cell("C2", 100)),  # equal neighbours: both kept
        row(3, s("A3", 14), cell("B3", 50), cell("C3", None, formula="B3*2")),
    ]
)


@pytest.fixture
def book(tmp_path: Path) -> Path:
    return workbook(
        tmp_path / "jarimalar.xlsx",
        [
            ("Jarimalar", FINES, ["A1:F1", "A4:F4"], False),
            ("Ҳисобот", REPORT, ["A2:A3"], False),
            ("Отчёт", RUSSIAN, [], False),
            ("Yashirin", row(1, s("A1", 15), s("B1", 16)), [], True),
        ],
    )


def test_sheets_become_headings_and_tables(book: Path) -> None:
    result = parse(book)
    extra = result.metadata.extra
    assert result.metadata.format == "xlsx"
    assert extra["sheets"] == ["Jarimalar", "Ҳисобот", "Отчёт"]
    assert extra["hidden_sheets"] == ["Yashirin"]
    assert not any("maxfiy" in b.text for b in result.blocks)
    assert [p.number for p in result.pages] == [1, 2, 3]  # a page per sheet
    headings = [(b.text, b.page) for b in result.blocks if b.type is BlockType.HEADING]
    assert headings == [("Jarimalar", 1), ("Ҳисобот", 2), ("Отчёт", 3)]
    assert result.blocks[1].text == "Markaziy bank jarimalari"  # the title line above


def test_cells_show_the_values_the_user_sees(book: Path) -> None:
    tables = [b for b in parse(book).blocks if b.type is BlockType.TABLE]
    assert tables[0].extra["rows"] == [  # empty row 2 and empty column E are dropped
        ["T/r", "Qoidabuzarlik turi", "Summa", "Sana", "Ulush"],
        ["1-boʻlim. Banklar tomonidan normativlar buzilishi", "", "", "", ""],
        ["1.1", "Hisobot oʻz vaqtida taqdim etilmagan", "1250.50", "15.01.2024", "10.35%"],
        ["1.2", "Kapital harakati", "10830.00", "15.02.2024", "89.65%"],
        ["", "Summa", "12080.50", "", ""],  # a formula gives its value, never "SUM(...)"
    ]
    assert tables[0].extra["spans"] == [{"row": 1, "col": 0, "rows": 1, "cols": 5}]
    assert tables[1].extra["rows"] == [
        ["Ҳудуд", "Кўрсаткич", "Қиймат"],
        ["Тошкент шаҳри", "Ғалла ҳосили", "120"],
        ["", "Пахта ҳосили", "80"],  # merged down: read once
        ["", "Жами", "200"],
    ]
    assert tables[1].extra["spans"] == [{"row": 1, "col": 0, "rows": 2, "cols": 1}]
    assert tables[2].extra["rows"] == [
        ["Показатель", "2023", "2024"],
        ["Объём кредитов", "100", "100"],
        ["Ёмкость рынка", "50", ""],  # a formula Excel never calculated: no value
    ]


def test_formulas_without_a_stored_value_are_counted(book: Path) -> None:
    assert parse(book).metadata.extra["formulas_without_value"] == 1


CITY = "Буxоро"  # "Бухоро" typed with a Latin "x"


def test_a_long_sheet_chunks_like_a_docx_table(tmp_path: Path) -> None:
    rows = [row(1, cell("A1", "ID"), cell("B1", "Mijoz"), cell("C1", "Shahar"))]
    rows += [
        row(n, cell(f"A{n}", n - 1), cell(f"B{n}", f"Mijoz {n - 1} oʻgʻli"), cell(f"C{n}", CITY))
        for n in range(2, 2002)
    ]
    path = workbook(tmp_path / "mijozlar.xlsx", [("Mijozlar", "".join(rows), [], False)])
    chunks = Chunker(max_tokens=400).chunk(parse(path))
    assert len(chunks) > 20
    assert all(c.token_count <= 400 for c in chunks)
    assert all(c.heading_path == ["Mijozlar"] for c in chunks)
    assert all("ID | Mijoz | Shahar" in c.text.split("\n")[:3] for c in chunks)
    lines = [line for c in chunks for line in c.text.split("\n") if "oʻgʻli" in line]
    assert len(lines) == 2000  # every row whole, once
    assert lines[0] == "1 | Mijoz 1 oʻgʻli | Бухоро"  # the mixed-alphabet word is fixed


def test_parse_bytes_equals_parse_of_the_file(book: Path) -> None:
    from_bytes = Parser().parse_bytes(book.read_bytes(), "xlsx", name=str(book))
    assert from_bytes.to_dict() == parse(book).to_dict()


def test_a_damaged_workbook_is_an_error(tmp_path: Path) -> None:
    damaged = tmp_path / "damaged.xlsx"
    damaged.write_bytes(b"PK\x03\x04 not a workbook")
    with pytest.raises(DocumentError, match="not a valid XLSX"):
        parse(damaged)
