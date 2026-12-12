"""Markdown and plain text: the same block model as DOCX, so they chunk like DOCX."""

from pathlib import Path

import docx
import pytest
from uzru_parser import BlockType, Chunker, DocumentError, Parser, parse

LABELS = "T/r | Qoidabuzarlik turi | Jarima miqdori"
FINES = "\n".join(
    f"| {i} | Hisobot oʻz vaqtida taqdim etilmagan holat raqami {i} | BHMning {i} baravari |"
    for i in range(1, 41)
)
MARKDOWN = f"""---
title: "Valyuta nizomi"
author: Markaziy bank
---

# Valyuta operatsiyalari toʻgʻrisida nizom

Ushbu nizom **banklar** tomonidan valyuta operatsiyalarini
amalga oshirish tartibini _belgilaydi_: [qaror](https://lex.uz/1), `kod`, ![sxema](a.png).

## 1-bob. Umumiy qoidalar

1. Birinchi band
   - ichki band
   - yana bir ichki band
2. Ikkinchi band

> Iqtibos
> davomi

### 1-modda. Jarimalar

| T/r | Qoidabuzarlik turi | Jarima miqdori |
|-----|--------------------|----------------|
{FINES}

```python
def jarima(summa):
    return summa * 0.1
```

***

Oxirgi <b>paragraf</b>.
"""


def write(path: Path, text: str, encoding: str = "utf-8") -> Path:
    path.write_bytes(text.encode(encoding))
    return path


def test_markdown_gives_headings_lists_tables_and_code(tmp_path: Path) -> None:
    result = parse(write(tmp_path / "nizom.md", MARKDOWN))
    assert result.metadata.title == "Valyuta nizomi"  # the front matter's title
    assert result.metadata.format == "md"
    assert {b.page for b in result.blocks} == {1}
    assert (result.language.language, result.language.script) == ("uz", "latin")
    headings = [(b.text, b.level) for b in result.blocks if b.type is BlockType.HEADING]
    assert headings == [
        ("Valyuta operatsiyalari toʻgʻrisida nizom", 1),
        ("1-bob. Umumiy qoidalar", 2),
        ("1-modda. Jarimalar", 3),
    ]
    texts = [b.text for b in result.blocks]
    assert (
        "Ushbu nizom banklar tomonidan valyuta operatsiyalarini amalga oshirish tartibini "
        "belgilaydi: qaror (https://lex.uz/1), kod, sxema." in texts
    )
    assert "Iqtibos davomi" in texts
    assert "Oxirgi paragraf." in texts
    assert not any("author" in text or "---" in text for text in texts)
    listed = next(b for b in result.blocks if b.type is BlockType.LIST)
    assert listed.extra["items"] == [
        "1. Birinchi band",
        "  • ichki band",
        "  • yana bir ichki band",
        "2. Ikkinchi band",
    ]
    code = next(b for b in result.blocks if b.type is BlockType.CODE)
    assert code.text == "def jarima(summa):\n    return summa * 0.1"


def test_a_markdown_table_splits_between_rows_under_its_headings(tmp_path: Path) -> None:
    chunks = Chunker(max_tokens=400).chunk(parse(write(tmp_path / "nizom.md", MARKDOWN)))
    path = ["Valyuta operatsiyalari toʻgʻrisida nizom", "1-bob. Umumiy qoidalar"]
    assert chunks[0].heading_path == path
    tables = [c for c in chunks if "| Jarima miqdori" in c.text]
    assert len(tables) >= 2
    assert all(c.heading_path == [*path, "1-modda. Jarimalar"] for c in tables)
    assert all(c.metadata["tables"][0]["header"] == [LABELS.split(" | ")] for c in tables)
    for c in tables[1:]:  # a continued table opens with its column labels, nothing else
        assert c.text.split("\n")[0] == LABELS
    rows = [line for c in tables for line in c.text.split("\n") if " | Hisobot" in line]
    assert rows == [
        f"{i} | Hisobot oʻz vaqtida taqdim etilmagan holat raqami {i} | BHMning {i} baravari"
        for i in range(1, 41)
    ]  # every row whole, once
    assert "def jarima(summa):\n    return summa * 0.1" in chunks[-1].text
    assert all(c.token_count <= 400 for c in chunks)


def test_markdown_setext_headings_and_indented_code(tmp_path: Path) -> None:
    text = "Nizom\n=====\n\nBirinchi qism\n-------------\n\nMatn.\n\n    x = 1\n    y = 2\n"
    result = parse(write(tmp_path / "setext.markdown", text))
    assert [(b.type, b.text) for b in result.blocks] == [
        (BlockType.HEADING, "Nizom"),
        (BlockType.HEADING, "Birinchi qism"),
        (BlockType.PARAGRAPH, "Matn."),
        (BlockType.CODE, "x = 1\ny = 2"),
    ]
    assert result.metadata.title == "Nizom"


LEGAL_TEXT = """1-bob. Umumiy qoidalar

Ushbu nizom qisqa qatorlardan
iborat matnni bitta xatboshiga
birlashtiradi.

11{sup}-modda. Javobgarlik
Qoidani buzgan shaxs javobgar bo'ladi.
9.3.1. Chet el investitsiyasini ro'yxatdan o'tkazmaslik
9.3.2. Xorijiy kreditni hisobga qo'ymaslik;
davom etuvchi qator.
9.3.3. Kapital harakati bilan bog'liq operatsiyalar

Статья 5. Ответственность
Нарушение влечёт штраф, а ўзбекча сўз хам бор.
"""


def test_cp1251_text_is_decoded_and_structured(tmp_path: Path) -> None:
    # cp1251 has no "¹" (and no Uzbek "ғ қ ҳ"): such a file says "11-modda".
    text = LEGAL_TEXT.format(sup="")
    result = parse(write(tmp_path / "nizom.txt", text, "cp1251"))
    assert result.metadata.extra["encoding"] == "cp1251"
    assert "Нарушение влечёт штраф, а ўзбекча сўз хам бор." in [b.text for b in result.blocks]
    assert "Ushbu nizom qisqa qatorlardan iborat matnni bitta xatboshiga birlashtiradi." in [
        b.text for b in result.blocks
    ]
    headings = [b.text for b in result.blocks if b.type is BlockType.HEADING]
    assert headings == [
        "1-bob. Umumiy qoidalar",
        "11-modda. Javobgarlik",
        "Статья 5. Ответственность",
    ]
    chunks = Chunker(max_tokens=400).chunk(result)
    item = next(c for c in chunks if "9.3.3." in c.text)
    assert item.heading_path == ["1-bob. Umumiy qoidalar", "11-modda. Javobgarlik"]


def test_text_keeps_superscripts_and_apostrophes_as_written(tmp_path: Path) -> None:
    text = LEGAL_TEXT.format(sup="¹").replace("bo'ladi", "boʻladi").replace("ro'y", "ro‘y")
    result = parse(write(tmp_path / "nizom.txt", text))
    assert result.metadata.extra["encoding"] == "utf-8"
    article = next(b for b in result.blocks if b.text.startswith("11"))
    assert (article.type, article.text) == (BlockType.HEADING, "11¹-modda. Javobgarlik")
    items = next(b for b in result.blocks if b.type is BlockType.LIST).extra["items"]
    assert items == [
        "9.3.1. Chet el investitsiyasini ro‘yxatdan o'tkazmaslik",
        "9.3.2. Xorijiy kreditni hisobga qo'ymaslik; davom etuvchi qator.",
        "9.3.3. Kapital harakati bilan bog'liq operatsiyalar",
    ]
    assert "Qoidani buzgan shaxs javobgar boʻladi." in [b.text for b in result.blocks]
    chunks = Chunker(max_tokens=400).chunk(result)
    item = next(c for c in chunks if "9.3.3." in c.text)
    assert item.heading_path == ["1-bob. Umumiy qoidalar", "11¹-modda. Javobgarlik"]


def test_text_capitals_title_and_cell_lines(tmp_path: Path) -> None:
    text = (
        "ЖАРИМАЛАР ТЎҒРИСИДА НИЗОМ\n\n1-bob. Umumiy qoidalar\n\n"
        "T/r | Turi | Miqdori\n1 | Ogohlantirish | 1 BHM\n2 | Jarima | 5 BHM\n\n"
        "Nomi\tSoni\nOlma\t3\nNok\t4\n"
    )
    result = parse(write(tmp_path / "jadval.txt", text, "utf-16"))
    assert result.metadata.extra["encoding"] == "utf-16"
    assert result.metadata.title == "ЖАРИМАЛАР ТЎҒРИСИДА НИЗОМ"
    tables = [b.extra["rows"] for b in result.blocks if b.type is BlockType.TABLE]
    assert tables == [
        [["T/r", "Turi", "Miqdori"], ["1", "Ogohlantirish", "1 BHM"], ["2", "Jarima", "5 BHM"]],
        [["Nomi", "Soni"], ["Olma", "3"], ["Nok", "4"]],
    ]


@pytest.mark.parametrize("name", ["blank.txt", "blank.md", "blank.markdown"])
def test_a_file_with_only_blank_lines_is_an_error(tmp_path: Path, name: str) -> None:
    with pytest.raises(DocumentError, match="no text"):
        parse(write(tmp_path / name, "\n  \n\t\n\n"))
    with pytest.raises(DocumentError, match="empty"):
        parse(write(tmp_path / name, ""))


def test_binary_data_and_unknown_types_are_errors(tmp_path: Path) -> None:
    with pytest.raises(DocumentError, match="not a text file"):
        parse(write(tmp_path / "image.txt", "PNG\x00\x01").with_suffix(".txt"))
    with pytest.raises(DocumentError, match=r"\.pdf, \.docx, \.xlsx, \.md, \.markdown, \.txt"):
        parse(tmp_path / "notes.rtf")
    with pytest.raises(DocumentError, match="Unsupported"):
        Parser().parse_bytes(b"text", "odt")


def test_suffixes_are_matched_in_any_case(tmp_path: Path) -> None:
    result = parse(write(tmp_path / "NIZOM.MD", "# Sarlavha\n\nMatn bu yerda.\n"))
    assert result.blocks[0].type is BlockType.HEADING


def docx_file(path: Path) -> Path:
    document = docx.Document()
    document.add_heading("1-bob. Umumiy qoidalar", level=1)
    document.add_paragraph("Ushbu nizom valyuta operatsiyalarini tartibga soladi.")
    document.save(str(path))
    return path


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("nizom.md", MARKDOWN.encode()),
        ("nizom.markdown", MARKDOWN.encode()),
        ("nizom.txt", LEGAL_TEXT.format(sup="").encode("cp1251")),
        ("nizom.docx", None),
    ],
)
def test_parse_bytes_equals_parse_of_the_file(
    tmp_path: Path, name: str, content: bytes | None
) -> None:
    path = tmp_path / name
    if content is None:
        docx_file(path)
    else:
        path.write_bytes(content)
    kind = path.suffix  # with the dot; "md", "TXT" work as well
    from_file = Parser().parse(path)
    from_bytes = Parser().parse_bytes(path.read_bytes(), kind, name=str(path))
    assert from_bytes.to_dict() == from_file.to_dict()
    unnamed = Parser().parse_bytes(path.read_bytes(), kind.lstrip(".").upper())
    assert [b.text for b in unnamed.blocks] == [b.text for b in from_file.blocks]


def test_parse_bytes_reads_pdf(tmp_path: Path) -> None:
    pymupdf = pytest.importorskip("pymupdf")
    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_text((72, 72), "1-bob. Umumiy qoidalar", fontsize=14)
    page.insert_text((72, 100), "Ushbu nizom valyuta operatsiyalarini tartibga soladi.")
    path = tmp_path / "nizom.pdf"
    pdf.save(str(path))
    from_file = Parser().parse(path)
    from_bytes = Parser().parse_bytes(path.read_bytes(), "pdf", name=str(path))
    assert from_bytes.to_dict() == from_file.to_dict()
    with pytest.raises(DocumentError, match="empty"):
        Parser().parse_bytes(b"", "pdf")
