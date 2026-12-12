"""OCR with a fake model: what is read, where its text goes, errors, threads, joins."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pymupdf
import pytest
from helpers import cyrillic_font
from tagged_pdf import Tag, Text, write_tagged_pdf
from uzru_parser import BlockType, Chunker, DocumentError, OcrImage, OcrResult, Parser
from uzru_parser.tagged import STRUCTURE_FLAG

needs_structure = pytest.mark.skipif(not STRUCTURE_FLAG, reason="PyMuPDF too old for tags")

TEXT_PAGE = (
    "Ushbu qonunning maqsadi fuqarolarning huquqlarini himoya qilishdan iborat bo‘lib, u davlat "
    "organlari faoliyatini tartibga soladi va jamiyat manfaatlarini ta’minlaydi hamda boshqa "
    "vazifalarni ham belgilaydi. Qonun hujjatlari barcha uchun majburiydir."
)


def _scan_image() -> bytes:
    """A grey picture standing for a scanned page (the fake model does not look at it)."""
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 400, 560), False)
    pixmap.clear_with(200)
    return pixmap.tobytes("png")


def write_pdf(path: Path, pages: list[str | None], stamp: str | None = None) -> Path:
    """A PDF whose ``None`` pages are scans (a full-page picture, no text) and the others text.
    ``stamp`` is drawn as a text layer on each scanned page (a stamp's number, say)."""
    pdf = pymupdf.open()
    picture = _scan_image()
    for text in pages:
        page = pdf.new_page()
        page.insert_font(fontname="F0", fontfile=cyrillic_font())
        if text is None:
            page.insert_image(page.rect, stream=picture)
            if stamp:
                page.insert_text((400, 800), stamp, fontname="F0", fontsize=8)
        else:
            page.insert_textbox(pymupdf.Rect(72, 72, 523, 770), text, fontname="F0", fontsize=11)
    pdf.save(path)
    pdf.close()
    return path


class FakeOcr:
    """Answers by page; records each call (and its thread)."""

    def __init__(self, answers: dict[int, str | OcrResult | list[str | OcrResult]]) -> None:
        self.answers = answers
        self.calls: list[OcrImage] = []
        self.threads: set[str] = set()
        self.lock = threading.Lock()

    def __call__(self, image: OcrImage) -> str | OcrResult:
        with self.lock:
            self.calls.append(image)
            self.threads.add(threading.current_thread().name)
        answer = self.answers.get(image.page, "")
        if isinstance(answer, list):
            return answer[image.attempt - 1]
        return answer


SCAN_1 = (
    "# ГЛАВА 1. ОБЩИЕ ПОЛОЖЕНИЯ\n\n"
    "Настоящий закон регулирует отношения в сфере банковской деятельности."
)
TITLE = "# ЗАКОН РЕСПУБЛИКИ УЗБЕКИСТАН\n\n# О БАНКАХ И БАНКОВСКОЙ ДЕЯТЕЛЬНОСТИ\n\n"
SCAN_2 = (
    "## Статья 2. Основные понятия\n\nВ настоящем законе применяются следующие основные понятия."
)


def test_without_ocr_a_scan_is_marked_and_nothing_fails(tmp_path: Path) -> None:
    path = write_pdf(tmp_path / "scan.pdf", [None])
    document = Parser().parse(path)
    assert document.pages[0].needs_ocr
    warnings = document.metadata.extra["quality"]["warnings"]
    assert {"code": "no_text_layer", "pages": [1]} in warnings


def test_ocr_is_not_called_on_a_text_pdf_and_changes_nothing(tmp_path: Path) -> None:
    path = write_pdf(tmp_path / "text.pdf", [TEXT_PAGE, TEXT_PAGE])
    fake = FakeOcr({})
    with_ocr = Parser(ocr=fake).parse(path)
    without = Parser().parse(path)
    assert not fake.calls
    assert with_ocr.to_dict() == without.to_dict()


def test_a_full_scan_gets_headings_title_and_language(tmp_path: Path) -> None:
    path = write_pdf(tmp_path / "scan.pdf", [None, None])
    fake = FakeOcr({1: TITLE + SCAN_1, 2: SCAN_2})
    document = Parser(ocr=fake).parse(path)
    assert [image.page for image in fake.calls] == [1, 2]
    headings = [(b.text, b.page) for b in document.blocks if b.type is BlockType.HEADING]
    assert headings == [("ГЛАВА 1. ОБЩИЕ ПОЛОЖЕНИЯ", 1), ("Статья 2. Основные понятия", 2)]
    assert all(b.extra.get("source") == "ocr" and b.bbox is None for b in document.blocks)
    assert (
        document.metadata.title == "ЗАКОН РЕСПУБЛИКИ УЗБЕКИСТАН О БАНКАХ И БАНКОВСКОЙ ДЕЯТЕЛЬНОСТИ"
    )
    assert document.language.language == "ru"
    assert document.document_id != Parser().parse(path).document_id
    for page in document.pages:
        assert not page.needs_ocr
        assert page.extra["ocr"] == {"status": "read", "attempts": 1, "rotated": 0}
    warnings = document.metadata.extra.get("quality", {}).get("warnings", [])
    assert not any(w["code"] == "no_text_layer" for w in warnings)


def test_the_image_is_a_png_of_a_page_rendered_large_enough(tmp_path: Path) -> None:
    path = write_pdf(tmp_path / "scan.pdf", [None])
    fake = FakeOcr({1: SCAN_1})
    Parser(ocr=fake).parse(path)
    image = fake.calls[0]
    assert image.png.startswith(b"\x89PNG")
    assert image.attempt == 1
    assert 1600 <= max(image.width, image.height) <= 2600
    assert image.height > image.width  # an A4 page standing


def test_a_mixed_pdf_reads_only_its_scanned_pages_in_page_order(tmp_path: Path) -> None:
    path = write_pdf(tmp_path / "mixed.pdf", [TEXT_PAGE, None, TEXT_PAGE, None, TEXT_PAGE])
    fake = FakeOcr({2: SCAN_1, 4: SCAN_2})
    document = Parser(ocr=fake).parse(path)
    assert sorted(image.page for image in fake.calls) == [2, 4]
    pages = [b.page for b in document.blocks]
    assert pages == sorted(pages)
    assert {b.page for b in document.blocks if b.extra.get("source") == "ocr"} == {2, 4}
    assert [p.number for p in document.pages if "ocr" in p.extra] == [2, 4]
    assert "confidence" in document.pages[0].extra


def test_an_empty_answer_is_fine_and_reported(tmp_path: Path) -> None:
    path = write_pdf(tmp_path / "blank.pdf", [TEXT_PAGE, None])
    document = Parser(ocr=FakeOcr({2: "   "})).parse(path)
    assert document.pages[1].extra["ocr"]["status"] == "empty"
    assert not document.pages[1].needs_ocr
    warnings = document.metadata.extra["quality"]["warnings"]
    assert {"code": "ocr_empty_pages", "pages": [2]} in warnings
    assert not any(w["code"] == "no_text_layer" for w in warnings)


def test_a_stamp_on_a_scan_appears_once(tmp_path: Path) -> None:
    path = write_pdf(tmp_path / "stamped.pdf", [None], stamp="№ 0471-2024")
    answer = SCAN_1 + "\n\n№ 0471-2024"
    document = Parser(ocr=FakeOcr({1: answer})).parse(path)
    assert document.text.count("0471-2024") == 1


@needs_structure
def test_a_scanned_page_of_a_tagged_pdf_is_read(tmp_path: Path) -> None:
    body = "Ushbu qonunning maqsadi fuqarolarning huquqlarini himoya qilishdan iborat."
    root = [
        Tag("H1", [Text("1-BOB. Umumiy qoidalar", y=80, size=16)]),
        *[Tag("P", [Text(body, y=120 + 20 * i)]) for i in range(8)],
    ]
    path = write_tagged_pdf(tmp_path / "tagged.pdf", root, pages=2)
    pdf = pymupdf.open(path)
    pdf[1].insert_image(pdf[1].rect, stream=_scan_image())
    pdf.saveIncr()
    pdf.close()
    assert Parser().parse(path).metadata.extra["pdf_route"] == "tagged"
    document = Parser(ocr=FakeOcr({2: SCAN_2})).parse(path)
    assert document.metadata.extra["pdf_route"] == "tagged"
    ocr_blocks = [b for b in document.blocks if b.extra.get("source") == "ocr"]
    assert ocr_blocks and all(b.page == 2 for b in ocr_blocks)
    assert ocr_blocks[0].type is BlockType.HEADING
    assert document.pages[1].extra["ocr"]["status"] == "read"


def test_four_workers_give_the_same_document_as_one(tmp_path: Path) -> None:
    path = write_pdf(tmp_path / "scan.pdf", [None] * 6)
    answers = {
        n: f"Abzac {n}. Bu sahifa {n}-sahifa matni, u to‘liq gapdan iborat." for n in range(1, 7)
    }

    class Slow(FakeOcr):
        def __call__(self, image: OcrImage) -> str | OcrResult:
            time.sleep(0.02 * (7 - image.page))  # the first pages finish last
            return super().__call__(image)

    progress: list[tuple[int, int, str]] = []
    fake = Slow(answers)
    document = Parser(
        ocr=fake,
        ocr_workers=4,
        on_ocr_progress=lambda done, total: progress.append(
            (done, total, threading.current_thread().name)
        ),
    ).parse(path)
    single = Parser(ocr=FakeOcr(answers)).parse(path)
    assert document.to_dict() == single.to_dict()
    assert len(fake.threads) > 1
    assert [p[:2] for p in progress] == [(n, 6) for n in range(7)]
    assert {p[2] for p in progress} == {threading.current_thread().name}


class ModelDown(Exception):
    pass


@pytest.mark.parametrize("error", [TimeoutError("slow"), KeyError("choices"), ModelDown("503")])
def test_an_error_of_the_ocr_function_comes_out_unchanged(tmp_path: Path, error: Exception) -> None:
    path = write_pdf(tmp_path / "scan.pdf", [None, None, None])
    calls: list[int] = []

    def failing(image: OcrImage) -> str:
        calls.append(image.page)
        raise error

    with pytest.raises(type(error)) as caught:
        Parser(ocr=failing).parse(path)
    assert caught.value is error
    assert not isinstance(caught.value, DocumentError)
    assert calls == [1]  # no further page is started


def test_an_error_with_several_workers_stops_new_pages(tmp_path: Path) -> None:
    path = write_pdf(tmp_path / "scan.pdf", [None] * 8)
    calls: list[int] = []

    def failing(image: OcrImage) -> str:
        calls.append(image.page)
        if image.page == 1:
            raise ModelDown("down")
        time.sleep(0.05)
        return "Matn."

    with pytest.raises(ModelDown):
        Parser(ocr=failing, ocr_workers=2).parse(path)
    time.sleep(0.2)
    assert len(calls) <= 3


def test_other_documents_are_parsed_while_ocr_runs(tmp_path: Path) -> None:
    """The PyMuPDF lock is not held while the OCR function runs: a second thread parses a
    PDF while the first waits inside it."""
    scan = write_pdf(tmp_path / "scan.pdf", [None])
    text = write_pdf(tmp_path / "text.pdf", [TEXT_PAGE])
    other_done = threading.Event()

    def waiting(image: OcrImage) -> str:
        worker = threading.Thread(target=lambda: (Parser().parse(text), other_done.set()))
        worker.start()
        worker.join(timeout=20)
        return SCAN_1

    results: list[object] = []
    threads = [
        threading.Thread(target=lambda: results.append(Parser(ocr=waiting).parse(scan)))
        for _ in range(2)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert other_done.is_set()
    assert len(results) == 2


def test_a_table_going_on_over_the_next_page_is_one_table(tmp_path: Path) -> None:
    path = write_pdf(tmp_path / "table.pdf", [None, None])
    first = "| Kod | Nomi | Summa |\n|---|---|---|\n" + "".join(
        f"| {n} | Xizmat turi {n} | {n * 100} |\n" for n in range(1, 31)
    )
    second = "| | | |\n|---|---|---|\n" + "".join(
        f"| {n} | Xizmat turi {n} | {n * 100} |\n" for n in range(31, 61)
    )
    document = Parser(ocr=FakeOcr({1: first, 2: second})).parse(path)
    tables = [b for b in document.blocks if b.type is BlockType.TABLE]
    assert len(tables) == 1
    rows = tables[0].extra["rows"]
    assert rows[0] == ["Kod", "Nomi", "Summa"] and len(rows) == 61
    assert tables[0].page == 1 and tables[0].extra["page_end"] == 2
    chunks = Chunker(max_tokens=200, overlap=0).chunk(document)
    assert len(chunks) > 2
    assert all("Kod" in c.text and "Summa" in c.text for c in chunks)


def test_a_table_with_another_header_is_not_joined(tmp_path: Path) -> None:
    path = write_pdf(tmp_path / "tables.pdf", [None, None])
    first = "| Kod | Nomi |\n|---|---|\n| 1 | Kredit |\n"
    second = "| Sana | Summa |\n|---|---|\n| 2024 | 100 |\n"
    document = Parser(ocr=FakeOcr({1: first, 2: second})).parse(path)
    assert len([b for b in document.blocks if b.type is BlockType.TABLE]) == 2


def test_a_sentence_broken_by_a_page_break_is_one_paragraph(tmp_path: Path) -> None:
    path = write_pdf(tmp_path / "sentence.pdf", [None, None])
    first = "Настоящий договор заключается между банком и клиентом и определяет"
    second = "порядок открытия и ведения банковского счёта клиента."
    document = Parser(ocr=FakeOcr({1: first, 2: second})).parse(path)
    paragraphs = [b for b in document.blocks if b.type is BlockType.PARAGRAPH]
    assert len(paragraphs) == 1
    assert paragraphs[0].page == 1
    assert paragraphs[0].text.endswith("банковского счёта клиента.")


def test_a_page_break_never_joins_into_a_heading_or_a_list(tmp_path: Path) -> None:
    path = write_pdf(tmp_path / "list.pdf", [None, None, None])
    first = "# ГЛАВА 1. ОБЩИЕ ПОЛОЖЕНИЯ"
    second = "- открытие счёта;\n- ведение счёта"
    third = "порядок закрытия счёта определяется банком."
    document = Parser(ocr=FakeOcr({1: first, 2: second, 3: third})).parse(path)
    kinds = [(b.type, b.page) for b in document.blocks]
    assert kinds == [(BlockType.HEADING, 1), (BlockType.LIST, 2), (BlockType.PARAGRAPH, 3)]


def test_a_large_picture_on_a_text_page_is_read_in_its_place(tmp_path: Path) -> None:
    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_font(fontname="F0", fontfile=cyrillic_font())
    page.insert_textbox(pymupdf.Rect(72, 60, 523, 140), TEXT_PAGE, fontname="F0", fontsize=11)
    page.insert_image(pymupdf.Rect(40, 150, 555, 700), stream=_scan_image())
    page.insert_textbox(
        pymupdf.Rect(72, 720, 523, 800),
        "Yakuniy qoidalar matni shu yerda davom etadi.",
        fontname="F0",
        fontsize=11,
    )
    small = pdf.new_page()
    small.insert_font(fontname="F0", fontfile=cyrillic_font())
    small.insert_textbox(pymupdf.Rect(72, 60, 523, 400), TEXT_PAGE, fontname="F0", fontsize=11)
    small.insert_image(pymupdf.Rect(460, 700, 520, 760), stream=_scan_image())  # a logo
    path = tmp_path / "picture.pdf"
    pdf.save(path)
    pdf.close()
    fake = FakeOcr({1: "Rasm ichidagi jadval izohi: kredit foizlari."})
    document = Parser(ocr=fake).parse(path)
    assert [image.page for image in fake.calls] == [1]
    assert fake.calls[0].width < fake.calls[0].height * 2
    texts = [b.text for b in document.blocks if b.page == 1]
    index = next(i for i, t in enumerate(texts) if "Rasm ichidagi" in t)
    assert 0 < index < len(texts) - 1
    assert document.pages[0].extra["ocr"]["pictures"] == 1
    assert "confidence" in document.pages[0].extra


STUCK = "Bank mijozga kredit beradi va hisobvaraqni yuritadi hamda nazorat qiladi "
GOOD = "Bank mijozga kredit beradi va hisobvaraqni yuritadi. Shartnoma imzolanadi."


def test_a_stuck_answer_is_asked_again_smaller(tmp_path: Path) -> None:
    path = write_pdf(tmp_path / "scan.pdf", [None])
    fake = FakeOcr({1: ["Kirish. " + STUCK * 8, GOOD]})
    document = Parser(ocr=fake).parse(path)
    assert [image.attempt for image in fake.calls] == [1, 2]
    assert max(fake.calls[1].width, fake.calls[1].height) == 1600
    assert document.text == GOOD
    assert document.pages[0].extra["ocr"] == {"status": "read", "attempts": 2, "rotated": 0}


def test_stuck_twice_keeps_the_better_answer_up_to_the_repetition(tmp_path: Path) -> None:
    path = write_pdf(tmp_path / "scan.pdf", [None])
    first = "Kirish. " + STUCK * 8
    second = "Kirish qismi. Bank shartnomasi tuziladi. " + STUCK * 8
    document = Parser(ocr=FakeOcr({1: [first, second]})).parse(path)
    assert document.text.count("nazorat qiladi") == 1
    assert "Bank shartnomasi tuziladi" in document.text
    assert document.pages[0].extra["ocr"]["status"] == "partial"
    warnings = document.metadata.extra["quality"]["warnings"]
    assert {"code": "ocr_partial_pages", "pages": [1]} in warnings


def test_a_table_running_on_with_empty_rows_is_cut_without_asking_again(tmp_path: Path) -> None:
    path = write_pdf(tmp_path / "scan.pdf", [None])
    rows = "| Kod | Nomi |\n|---|---|\n| 1 | Kredit |\n| 2 | Depozit |\n" + "| | |\n" * 800
    fake = FakeOcr({1: OcrResult(rows, truncated=True)})
    document = Parser(ocr=fake).parse(path)
    assert len(fake.calls) == 1
    tables = [b for b in document.blocks if b.type is BlockType.TABLE]
    assert tables[0].extra["rows"] == [["Kod", "Nomi"], ["1", "Kredit"], ["2", "Depozit"]]
    assert document.pages[0].extra["ocr"]["status"] == "read"


def test_thirty_similar_rows_are_read_once(tmp_path: Path) -> None:
    path = write_pdf(tmp_path / "scan.pdf", [None])
    rows = "".join(f"| {n} | Xizmat koʻrsatish haqi | {n * 1000} |\n" for n in range(1, 31))
    fake = FakeOcr({1: "| № | Nomi | Summa |\n|---|---|---|\n" + rows})
    document = Parser(ocr=fake).parse(path)
    assert len(fake.calls) == 1
    assert len(document.blocks[0].extra["rows"]) == 31


def test_the_answer_is_cleaned(tmp_path: Path) -> None:
    path = write_pdf(tmp_path / "scan.pdf", [None])
    answer = "<think></think>```markdown\nСтаъя 5. Ста́тья еtkазадиган kodi UIB-002.\n```"
    document = Parser(ocr=FakeOcr({1: answer})).parse(path)
    assert document.text == "Статья 5. Статья етказадиган kodi UIB-002."


UPRIGHT = "Bank mijozga kredit beradi va hisobvaraqni yuritadi. Shartnoma imzolanadi."


def _upright_page(justified: bool) -> bytes:
    """A page of text lines as a picture, with a black mark in its top-left corner. Lines
    are left-aligned with ragged ends, or (``justified``) all of one length."""
    pdf = pymupdf.open()
    page = pdf.new_page()
    page.draw_rect(pymupdf.Rect(40, 40, 80, 80), color=(0, 0, 0), fill=(0, 0, 0))
    for number in range(30):
        top = 110 + number * 22
        width = 450 if justified else 200 + (number * 97) % 250
        page.draw_rect(pymupdf.Rect(72, top, 72 + width, top + 9), color=(0, 0, 0), fill=(0, 0, 0))
    png = page.get_pixmap(matrix=pymupdf.Matrix(2, 2)).tobytes("png")
    pdf.close()
    return png


def _sideways_pdf(path: Path, rotate: int, justified: bool = False) -> Path:
    """The page picture placed turned ``rotate`` degrees counter-clockwise (PyMuPDF's
    insert_image), on a page of the turned shape."""
    pdf = pymupdf.open()
    page = pdf.new_page(width=842, height=595) if rotate in (90, 270) else pdf.new_page()
    page.insert_image(page.rect, stream=_upright_page(justified), rotate=rotate)
    pdf.save(path)
    pdf.close()
    return path


class Upright(FakeOcr):
    """Reads well only an image standing upright: its mark in the top-left corner."""

    def __call__(self, image: OcrImage) -> str | OcrResult:
        super().__call__(image)
        pixmap = pymupdf.Pixmap(image.png)
        w, h, n, samples = pixmap.width, pixmap.height, pixmap.n, pixmap.samples

        def dark(x0: float, y0: float) -> float:
            xs = range(int(x0 * w), int((x0 + 0.1) * w), 3)
            ys = range(int(y0 * h), int((y0 + 0.1) * h), 3)
            return sum(255 - samples[(y * w + x) * n] for y in ys for x in xs)

        corners = [dark(0.05, 0.03), dark(0.85, 0.03), dark(0.05, 0.87), dark(0.85, 0.87)]
        return UPRIGHT if corners[0] == max(corners) else "xqzv bnmq wrtz"


def test_an_upright_scan_is_read_as_it_is(tmp_path: Path) -> None:
    fake = Upright({})
    document = Parser(ocr=fake).parse(_sideways_pdf(tmp_path / "up.pdf", 0))
    assert len(fake.calls) == 1
    assert document.text == UPRIGHT
    assert document.pages[0].extra["ocr"]["rotated"] == 0


@pytest.mark.parametrize("rotate", [90, 270])
def test_a_sideways_scan_is_turned_upright(tmp_path: Path, rotate: int) -> None:
    fake = Upright({})
    document = Parser(ocr=fake).parse(_sideways_pdf(tmp_path / "side.pdf", rotate))
    assert len(fake.calls) == 1
    assert document.text == UPRIGHT
    assert document.pages[0].extra["ocr"]["rotated"] == rotate
    assert fake.calls[0].height > fake.calls[0].width


@pytest.mark.parametrize("rotate", [90, 270])
def test_a_sideways_scan_of_unknown_direction_is_read_both_ways(
    tmp_path: Path, rotate: int
) -> None:
    fake = Upright({})
    path = _sideways_pdf(tmp_path / "side.pdf", rotate, justified=True)
    document = Parser(ocr=fake).parse(path)
    assert len(fake.calls) == 2
    assert document.text == UPRIGHT
    assert document.pages[0].extra["ocr"]["rotated"] == rotate


def test_the_page_rotation_flag_is_respected(tmp_path: Path) -> None:
    """A scan stored sideways that the PDF turns upright for display is read as shown."""
    pdf = pymupdf.open()
    page = pdf.new_page(width=842, height=595)
    page.insert_image(page.rect, stream=_upright_page(False), rotate=90)
    page.set_rotation(90)
    path = tmp_path / "flag.pdf"
    pdf.save(path)
    pdf.close()
    fake = Upright({})
    document = Parser(ocr=fake).parse(path)
    assert len(fake.calls) == 1
    assert document.text == UPRIGHT
    assert document.pages[0].extra["ocr"]["rotated"] == 0
