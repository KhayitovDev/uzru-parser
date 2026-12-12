"""Cleaning an OCR model's answer and telling when it got stuck."""

from __future__ import annotations

from uzru_parser.ocr import OcrResult, judge
from uzru_parser.ocr_text import clean_answer, cut_repetition, find_repetition


def test_an_empty_think_and_a_markdown_fence_are_removed() -> None:
    answer = "<think></think>\n```markdown\n# Kirish\n\nMatn.\n```"
    assert clean_answer(answer).text == "# Kirish\n\nMatn."


def test_stress_marks_are_removed() -> None:
    assert clean_answer("Ста́тья и до́говор").text == "Статья и договор"


def test_apostrophes_are_one_letter() -> None:
    assert clean_answer("o‘zbek tilida qo'llaniladi").text == "oʻzbek tilida qoʻllaniladi"


def test_staya_is_statya_in_every_case_form_and_only_as_a_whole_word() -> None:
    text = clean_answer("Стаъя 5. Стаъи 6, стаъей, в стаъе 7, СТАЪЯ 9; надстаъя").text
    assert text == "Статья 5. Статьи 6, статьей, в статье 7, СТАТЬЯ 9; надстаъя"


def test_latin_lookalikes_in_a_cyrillic_word_become_cyrillic() -> None:
    text = clean_answer("еtkазадиган банкка UIB-002 oʻzbek Bank").text
    assert text == "етказадиган банкка UIB-002 oʻzbek Bank"


def test_a_word_with_a_latin_letter_without_a_cyrillic_twin_is_kept() -> None:
    assert clean_answer("бaнкq").text == "бaнкq"


def test_empty_rows_closing_a_table_are_cut() -> None:
    table = "| Kod | Nomi |\n|---|---|\n| 1 | Kredit |\n" + "| | |\n" * 800
    cleaned = clean_answer(table)
    assert cleaned.empty_rows_cut == 800
    assert cleaned.text == "| Kod | Nomi |\n|---|---|\n| 1 | Kredit |"


def test_an_empty_header_above_its_delimiter_stays() -> None:
    table = "| | |\n|---|---|\n| 3 | Depozit |"
    assert clean_answer(table).text == table


def test_an_empty_row_inside_a_table_stays() -> None:
    table = "| Kod | Nomi |\n|---|---|\n| | |\n| 1 | Kredit |"
    assert clean_answer(table).text == table


STUCK = "Bank mijozga kredit beradi va hisobvaraqni yuritadi hamda nazorat qiladi "


def test_eight_words_repeated_four_times_is_stuck_and_cut_to_one_copy() -> None:
    text = "Kirish qismi. " + STUCK * 6 + "Bank mijozga"
    repetition = find_repetition(text)
    assert repetition is not None
    assert cut_repetition(text, repetition) == "Kirish qismi. " + STUCK.strip()


def test_a_short_phrase_repeated_over_as_many_words_is_stuck() -> None:
    assert find_repetition("Matn. " + "va " * 40) is not None
    assert find_repetition("Matn. " + "va " * 10) is None


def test_thirty_similar_table_rows_are_not_stuck() -> None:
    rows = "".join(f"| {n} | Xizmat koʻrsatish haqi | {n * 1000} soʻm |\n" for n in range(1, 31))
    table = "| № | Nomi | Summa |\n|---|---|---|\n" + rows
    assert find_repetition(table) is None
    assert not judge(table).stuck


def test_a_truncated_answer_is_stuck_unless_only_empty_rows_ran_on() -> None:
    assert judge(OcrResult("Bank mijozga kredit", truncated=True)).stuck
    rows = "| Kod | Nomi |\n|---|---|\n| 1 | Kredit |\n" + "| | |\n" * 300
    assert not judge(OcrResult(rows, truncated=True)).stuck
