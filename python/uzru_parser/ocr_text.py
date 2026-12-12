"""Cleaning an OCR model's answer, and telling when the model got stuck repeating itself.

Applied to OCR text only, before it is read as Markdown. A vision model's answer may come
wrapped (an empty ``<think></think>``, a ```markdown fence), with stress marks, mixed
apostrophes, Latin letters inside Cyrillic words, "Стаъя" for "Статья", and, when the model
runs on to its length limit, hundreds of empty table rows or one phrase over and over.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from .text import clean, is_known_word

THINK = re.compile(r"<think>\s*</think>\s*", re.IGNORECASE)
FENCE = re.compile(r"\A\s*```(?:markdown|md)?[ \t]*\n(.*?)\n?```\s*\Z", re.DOTALL | re.IGNORECASE)
STRESS = "\u0301"  # a stress mark over a vowel
#: "Стаъя" (and its case forms) for "Статья": the model misreads "ть" as "ъ".
STATYA = re.compile(r"\b(ста)(ъ)(я|и|е|ю|ей|ям|ями|ях)\b", re.IGNORECASE)
WORD = re.compile(r"[^\W\d_]+(?:['ʼʻ’‘-][^\W\d_]+)*")
#: Latin letters drawn like a Cyrillic one: written in a mostly Cyrillic word, they are it.
LOOKALIKES = str.maketrans(
    "AaBCcEeHKkMmOoPpTtXxYy",
    "АаВСсЕеНКкМмОоРрТтХхУу",
)
EMPTY_ROW = re.compile(r"^\s*\|(?:[\s:-]*\|)+\s*$")
DELIMITER = re.compile(r"^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$")
#: Stuck: the last REPEAT_WORDS words repeated REPEAT_TIMES or more times in a row, or a
#: shorter phrase repeated over as many words.
REPEAT_WORDS = 8
REPEAT_TIMES = 4


@dataclass(frozen=True)
class Cleaned:
    text: str
    empty_rows_cut: int  # empty table rows cut from the end of a table


def clean_answer(answer: str) -> Cleaned:
    """The answer as text: unwrapped, without stress marks, its apostrophes and mixed-alphabet
    words fixed, "Стаъя" read as "Статья", and empty rows closing a table cut."""
    text = THINK.sub("", answer).replace("\r\n", "\n").replace("\r", "\n")
    fence = FENCE.match(text)
    if fence:
        text = fence.group(1)
    text = unicodedata.normalize("NFD", text).replace(STRESS, "")
    text = unicodedata.normalize("NFC", text)
    text = STATYA.sub(_statya, text)
    text = WORD.sub(_cyrillic_word, text)
    text, cut = _cut_empty_rows(text)
    return Cleaned(clean(text), cut)


def _statya(match: re.Match[str]) -> str:
    stem, hard, ending = match.groups()
    soft = "ТЬ" if hard.isupper() or (stem.isupper() and ending.isupper()) else "ть"
    return f"{stem}{soft}{ending}"


def _cyrillic_word(match: re.Match[str]) -> str:
    """A word written mostly in Cyrillic with a few Latin lookalikes ("еtkазадиган"): the
    Latin letters become Cyrillic. A Latin word, or one with a Latin letter that has no
    Cyrillic twin, is kept."""
    word = match.group(0)
    cyrillic = sum(1 for c in word if "Ѐ" <= c <= "ӿ")
    latin = [c for c in word if c.isascii() and c.isalpha()]
    if not latin or cyrillic <= len(latin):
        return word
    if any(c.translate(LOOKALIKES) == c for c in latin):
        return word
    return word.translate(LOOKALIKES)


def _cut_empty_rows(text: str) -> tuple[str, int]:
    """Empty rows ("| | | |") closing a table are cut; a header row left empty above its
    delimiter row stays (a table going on from the page before has none)."""
    lines = text.split("\n")
    kept: list[str] = []
    cut = 0
    for index, line in enumerate(lines):
        if EMPTY_ROW.match(line) and not DELIMITER.match(line):
            following = next((ln for ln in lines[index + 1 :] if ln.strip()), "")
            if not DELIMITER.match(following) and _rest_is_empty_rows(lines[index + 1 :]):
                cut += 1
                continue
        kept.append(line)
    while kept and not kept[-1].strip():
        kept.pop()
    return "\n".join(kept), cut


def _rest_is_empty_rows(lines: list[str]) -> bool:
    """Every row of the table from here on is empty (the rows until a line that is not a
    table row, or the end)."""
    for line in lines:
        if not line.strip() or "|" not in line:
            return True
        if not EMPTY_ROW.match(line):
            return False
    return True


@dataclass(frozen=True)
class Repetition:
    start: int  # where the repeated phrase first begins, in the text
    end: int  # where its first copy ends
    phrase: str


def find_repetition(text: str) -> Repetition | None:
    """The phrase the text ends repeating, when the model got stuck: the text ends with a
    phrase said REPEAT_TIMES times or more in a row, over REPEAT_WORDS * REPEAT_TIMES words
    or more (the last 8 words 4 times, a shorter phrase over as many words, or a longer one
    4 times); the last copy may be cut off by the length limit. Rows of a table that share
    their wording but not their numbers are not a repetition."""
    words = list(re.finditer(r"\S+", text))
    tokens = [word.group() for word in words]
    total = len(tokens)
    needed = REPEAT_WORDS * REPEAT_TIMES
    for size in range(1, total // REPEAT_TIMES + 1):
        # The repeating run: from the end back while each word equals the one a phrase later.
        start = total - size
        while start > 0 and tokens[start - 1] == tokens[start - 1 + size]:
            start -= 1
        run = total - start
        if run >= max(needed, REPEAT_TIMES * size):
            phrase = " ".join(tokens[start : start + size])
            return Repetition(words[start].start(), words[start + size - 1].end(), phrase)
    return None


def cut_repetition(text: str, repetition: Repetition) -> str:
    """The text up to the repetition, with the repeated phrase once."""
    return text[: repetition.end].rstrip()


def known_words(text: str) -> int:
    """How many different words of the text are known Uzbek or Russian words: how much of a
    page an answer has read."""
    return len({w.lower() for w in WORD.findall(text) if is_known_word(w.lower())})
