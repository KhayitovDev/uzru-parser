"""Optional OCR: the caller's model reads one image at a time; uzru does the rest.

The caller gives :class:`~uzru_parser.Parser` a function that reads one image (an
:class:`OcrImage`) and returns its text, or an :class:`OcrResult`; :func:`openai_ocr` makes
one for any server with the OpenAI-compatible Chat Completions API (vLLM, SGLang, Ollama,
OpenAI, ...). uzru finds what needs reading (scanned pages, pictures, image files), renders
it, calls the function (from several threads if asked), retries a page whose answer got
stuck, cleans the answer and places its text in the document like any other text.
"""

from __future__ import annotations

import base64
import json
import urllib.request
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass

from .ocr_text import clean_answer, cut_repetition, find_repetition, known_words
from .structure import RawBlock

#: Pages are rendered at RENDER_DPI, with their long side at most MAX_LONG_SIDE pixels; a
#: small page or picture is enlarged to at least MIN_LONG_SIDE (normal pages are never
#: shrunk below their RENDER_DPI size, only very large ones to MAX_LONG_SIDE).
RENDER_DPI = 200
MAX_LONG_SIDE = 2600
MIN_LONG_SIDE = 1600
#: The long side of the image given on a second attempt, after an answer got stuck.
RETRY_LONG_SIDE = 1600
#: A picture is read when it covers at least this share of its page and its short side is at
#: least MIN_PICTURE_PIXELS (logos, stamps and icons are smaller).
MIN_PICTURE_SHARE = 0.25
MIN_PICTURE_PIXELS = 300
DEFAULT_PROMPT = "Text Recognition:"
#: Items are keyed ``page * KEY_SPAN + index``: index 0 is the page itself, 1... its pictures.
KEY_SPAN = 1000
#: The sideways check looks at a grey picture this many pixels on its long side.
CHECK_LONG_SIDE = 1000
#: A pixel darker than this is ink; a line with less than INK_GAP of the fullest line's ink
#: is a gap between text lines.
INK_LEVEL = 128
INK_GAP = 0.05
#: Sideways: blank columns (gaps between text lines turned upright) at least SIDEWAYS_RATIO
#: times as common as blank rows, and at least SIDEWAYS_MIN_GAPS of the inked area.
SIDEWAYS_RATIO = 2.0
SIDEWAYS_MIN_GAPS = 0.15
#: Sideways text lines are thin strips of inked columns between blank ones: the strips at
#: most 1 / SIDEWAYS_RATIO as wide as the strips of inked rows are tall.
#: The edge where text lines start is straight: its spread below EDGE_RATIO of the other's.
EDGE_RATIO = 0.5
_DARK = bytes(range(INK_LEVEL))


@dataclass(frozen=True)
class OcrImage:
    """One image to read: a PNG, the 1-based page it comes from, its size in pixels, and
    which attempt this is (1, or 2 when the first answer got stuck)."""

    png: bytes
    page: int
    width: int
    height: int
    attempt: int = 1


@dataclass(frozen=True)
class OcrResult:
    """An OCR model's answer: its text, and whether the model hit its length limit."""

    text: str
    truncated: bool = False


OcrFunction = Callable[[OcrImage], "str | OcrResult"]
#: Renders item ``key`` as (png, width, height): ``long_side`` pixels on its long side when
#: given, turned by ``rotation`` degrees clockwise.
Render = Callable[[int, int | None, int], tuple[bytes, int, int]]


@dataclass(frozen=True)
class OcrSettings:
    read: OcrFunction
    workers: int = 1
    progress: Callable[[int, int], None] | None = None
    min_picture: float = MIN_PICTURE_SHARE


def render_scale(width: float, height: float, long_side: int | None, dpi: float | None) -> float:
    """How much to enlarge an item ``width`` x ``height`` (points when ``dpi`` is given,
    pixels when not) for reading: to ``long_side`` pixels when asked, otherwise to ``dpi``
    (1:1 for an image) within MIN_LONG_SIDE and MAX_LONG_SIDE."""
    longest = max(width, height, 1.0)
    if long_side is not None:
        return long_side / longest
    scale = dpi / 72 if dpi else 1.0
    pixels = longest * scale
    if pixels > MAX_LONG_SIDE:
        return MAX_LONG_SIDE / longest
    if pixels < MIN_LONG_SIDE:
        return MIN_LONG_SIDE / longest
    return scale


def large_picture(box: tuple[float, float, float, float], page_area: float, share: float) -> bool:
    """A picture worth reading: ``share`` of its page or more, and not tiny (in points)."""
    width, height = box[2] - box[0], box[3] - box[1]
    short_pixels = min(width, height) * RENDER_DPI / 72
    return (
        page_area > 0 and width * height >= share * page_area and short_pixels >= MIN_PICTURE_PIXELS
    )


class OcrFailure(BaseException):  # noqa: N818 - carries the caller's exception, not an error of its own
    """An exception raised by the caller's OCR function, carried past the readers' own error
    handling (which turns a damaged file into DocumentError) to the Parser, which raises the
    original exception again, unchanged."""

    def __init__(self, error: BaseException) -> None:
        super().__init__(error)
        self.error = error


@dataclass(frozen=True)
class PageText:
    """What OCR made of one item: its cleaned text, and how it went."""

    text: str
    status: str  # "read", "partial" (the model got stuck twice) or "empty"
    attempts: int
    rotated: int = 0

    def report(self) -> dict[str, object]:
        return {"status": self.status, "attempts": self.attempts, "rotated": self.rotated}


@dataclass(frozen=True)
class _Answer:
    text: str
    stuck: bool
    kept: str  # the text to keep if no better answer comes


def read_all(
    keys: list[int],
    render: Render,
    settings: OcrSettings,
    page_of: Callable[[int], int] = lambda key: key,
    turn_of: Callable[[int], int | None] | None = None,
) -> dict[int, PageText]:
    """Read every item: in the calling thread, or from ``settings.workers`` threads, each
    rendering its own item only when it starts (so no more images are held than workers).
    ``turn_of`` tells how far to turn an item that lies sideways (0, 90 or 270 degrees
    clockwise; ``None`` when it lies sideways one way or the other: both are read, and the
    answer with more known words kept). Results are keyed by item, never by the order they
    finish in; progress is reported on the calling thread. An exception from the caller's
    function stops the reading: no further item is started, and it leaves as
    :class:`OcrFailure`."""
    results: dict[int, PageText] = {}
    total = len(keys)
    if settings.progress is not None:
        settings.progress(0, total)

    def one(key: int) -> PageText:
        turn = turn_of(key) if turn_of is not None else 0
        if turn is None:
            return best_rotation(key, render, settings.read, page_of(key), (90, 270))[1]
        return _read_one(key, render, settings.read, page_of(key), turn)

    if settings.workers <= 1 or total <= 1:
        for key in keys:
            results[key] = one(key)
            if settings.progress is not None:
                settings.progress(len(results), total)
        return results
    pool = ThreadPoolExecutor(max_workers=settings.workers, thread_name_prefix="uzru-ocr")
    pending: dict[Future[PageText], int] = {}
    queue = list(keys)
    try:
        while queue or pending:
            while queue and len(pending) < settings.workers:
                key = queue.pop(0)
                pending[pool.submit(one, key)] = key
            done, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in sorted(done, key=lambda f: pending[f]):
                key = pending.pop(future)
                results[key] = future.result()  # raises the item's OcrFailure here
                if settings.progress is not None:
                    settings.progress(len(results), total)
    finally:
        # On a failure, start nothing more; items already being read finish in the
        # background (a thread cannot be stopped) and their answers are not used.
        pool.shutdown(wait=not pending, cancel_futures=True)
    return results


def _read_one(
    key: int,
    render: Render,
    read: OcrFunction,
    page: int,
    rotation: int,
    first: _Answer | None = None,
) -> PageText:
    if first is None:
        first = _ask(key, render, read, page, None, rotation, 1)
    if not first.stuck:
        return _done(first.text, 1, rotation)
    second = _ask(key, render, read, page, RETRY_LONG_SIDE, rotation, 2)
    if not second.stuck:
        return _done(second.text, 2, rotation)
    best = max((first, second), key=lambda answer: known_words(answer.kept))
    return PageText(best.kept, "partial", 2, rotation)


def _done(text: str, attempts: int, rotation: int) -> PageText:
    return PageText(text, "read" if text.strip() else "empty", attempts, rotation)


def _ask(
    key: int,
    render: Render,
    read: OcrFunction,
    page: int,
    long_side: int | None,
    rotation: int,
    attempt: int,
) -> _Answer:
    png, width, height = render(key, long_side, rotation)
    try:
        answer = read(OcrImage(png, page, width, height, attempt))
    except BaseException as error:  # the caller's own exception: passed on unchanged
        raise OcrFailure(error) from None
    return judge(answer)


def judge(answer: str | OcrResult) -> _Answer:
    """An answer cleaned, and whether the model got stuck: it repeats a phrase, or it hit
    its length limit for another reason than empty table rows (which are cut, and are no
    reason to ask again)."""
    if isinstance(answer, OcrResult):
        raw, truncated = answer.text, answer.truncated
    else:
        raw, truncated = str(answer or ""), False
    cleaned = clean_answer(raw)
    repetition = find_repetition(cleaned.text)
    if repetition is not None:
        return _Answer(cleaned.text, True, cut_repetition(cleaned.text, repetition))
    stuck = truncated and not cleaned.empty_rows_cut
    return _Answer(cleaned.text, stuck, cleaned.text)


def best_rotation(
    key: int, render: Render, read: OcrFunction, page: int, rotations: tuple[int, int]
) -> tuple[int, PageText]:
    """For a sideways item whose direction the picture does not tell: read it turned both
    ways and keep the answer with more known Uzbek and Russian words."""
    answers = [
        (rotation, _ask(key, render, read, page, None, rotation, 1)) for rotation in rotations
    ]
    rotation, answer = max(answers, key=lambda pair: known_words(pair[1].kept))
    return rotation, _read_one(key, render, read, page, rotation, first=answer)


def openai_ocr(
    base_url: str,
    api_key: str,
    model: str,
    prompt: str = DEFAULT_PROMPT,
    timeout: float = 300.0,
    max_tokens: int | None = None,
) -> OcrFunction:
    """An OCR function for a model served with the OpenAI-compatible Chat Completions API
    (vLLM, SGLang, Ollama, LM Studio, OpenAI, ...): ``base_url`` is the API root
    ("http://gpu-server:8000/v1"), ``api_key`` its key and ``model`` the served model's
    name. Each image goes as a base64 ``image_url`` with ``prompt``, at temperature 0, so the
    same page gives the same answer; ``finish_reason: "length"`` marks the answer truncated.
    Network errors and HTTP errors are raised as they are (urllib's), for the caller to
    retry. Only the standard library is used."""
    url = base_url.rstrip("/") + "/chat/completions"

    def read(image: OcrImage) -> OcrResult:
        picture = base64.b64encode(image.png).decode("ascii")
        body: dict[str, object] = {
            "model": model,
            "temperature": 0,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:image/png;base64,{picture}"},
                        },
                        {"type": "text", "text": prompt},
                    ],
                }
            ],
        }
        if max_tokens is not None:
            body["max_tokens"] = max_tokens
        request = urllib.request.Request(  # noqa: S310 - the caller's own server
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            reply = json.loads(response.read().decode("utf-8"))
        choice = reply["choices"][0]
        text = choice.get("message", {}).get("content") or ""
        return OcrResult(text, truncated=choice.get("finish_reason") == "length")

    return read


def join_tables(raws: list[RawBlock]) -> list[RawBlock]:
    """A table read by OCR that goes on over the next page: the next page's first block is a
    table with as many columns and an empty or repeated header. It joins the table before it
    (its header row dropped), so the real header is the table's header in every chunk."""
    joined: list[RawBlock] = []
    for raw in raws:
        previous = joined[-1] if joined else None
        if previous is not None and _continues_table(previous, raw):
            assert previous.rows is not None and raw.rows is not None
            previous.rows.extend(raw.rows[1:])
            previous.page_end = raw.page
            continue
        joined.append(raw)
    return joined


def _continues_table(previous: RawBlock, raw: RawBlock) -> bool:
    if previous.source != "ocr" or raw.source != "ocr" or not previous.rows or not raw.rows:
        return False
    if raw.page != (previous.page_end or previous.page) + 1:
        return False
    header = raw.rows[0]
    if len(header) != len(previous.rows[0]):
        return False
    return not any(cell.strip() for cell in header) or header == previous.rows[0]


def ocr_report(texts: list[PageText], whole_page: bool) -> dict[str, object]:
    """``Page.extra["ocr"]``: how the page (or the pictures on it) was read."""
    statuses = {text.status for text in texts}
    status = next((s for s in ("partial", "read") if s in statuses), "empty")
    report: dict[str, object] = {
        "status": status,
        "attempts": max(text.attempts for text in texts),
        "rotated": next((text.rotated for text in texts if text.rotated), 0),
    }
    if not whole_page:
        report["pictures"] = len(texts)
    return report


def turn_needed(grey: bytes, width: int, height: int) -> int | None:
    """How far to turn a page (a grey picture, one byte a pixel) so its text lines lie
    across: 0 when they do (or there is too little ink to tell), 90 or 270 (clockwise) when
    the page lies sideways, ``None`` when it lies sideways and the direction cannot be told.
    Text lines leave blank rows between them; turned sideways, blank columns. The direction
    is the edge where the lines start: straight for left-aligned text, ragged at the end."""
    if width <= 0 or height <= 0 or len(grey) < width * height:
        return 0
    rows = [
        width - len(grey[r * width : (r + 1) * width].translate(None, _DARK)) for r in range(height)
    ]
    columns = [
        height - len(grey[c : width * height : width].translate(None, _DARK)) for c in range(width)
    ]
    row_span, column_span = _inked(rows), _inked(columns)
    if row_span is None or column_span is None:
        return 0
    row_counts = rows[row_span[0] : row_span[1]]
    column_counts = columns[column_span[0] : column_span[1]]
    blank_rows, blank_columns = _gap_share(row_counts), _gap_share(column_counts)
    if blank_columns < SIDEWAYS_MIN_GAPS or blank_columns < SIDEWAYS_RATIO * blank_rows:
        return 0
    if SIDEWAYS_RATIO * _strip(column_counts) > _strip(row_counts):
        return 0  # wide blocks of text side by side, not text lines
    # Sideways: each inked column crosses one text line; where does its ink start and end?
    starts: list[int] = []
    ends: list[int] = []
    top, bottom = column_span[0], column_span[1]
    fullest = max(columns)
    for c in range(top, bottom):
        if columns[c] < INK_GAP * fullest:
            continue
        column = grey[c : width * height : width]
        inked = [r for r in range(row_span[0], row_span[1]) if column[r] < INK_LEVEL]
        if inked:
            starts.append(inked[0])
            ends.append(inked[-1])
    if len(starts) < 10:
        return None
    top_spread, bottom_spread = _spread(starts), _spread(ends)
    if top_spread < EDGE_RATIO * bottom_spread:
        return 270  # the lines start at the top: the page was turned clockwise
    if bottom_spread < EDGE_RATIO * top_spread:
        return 90
    return None


def _inked(counts: list[int]) -> tuple[int, int] | None:
    inked = [i for i, count in enumerate(counts) if count]
    if len(inked) < 10:
        return None
    return inked[0], inked[-1] + 1


def _gap_share(counts: list[int]) -> float:
    fullest = max(counts, default=0)
    if not fullest:
        return 0.0
    return sum(1 for count in counts if count < INK_GAP * fullest) / len(counts)


def _strip(counts: list[int]) -> float:
    """The middle length of the runs of inked lines between gaps."""
    fullest = max(counts, default=0)
    runs: list[int] = []
    run = 0
    for count in counts:
        if count >= INK_GAP * fullest and fullest:
            run += 1
        elif run:
            runs.append(run)
            run = 0
    if run:
        runs.append(run)
    return float(sorted(runs)[len(runs) // 2]) if runs else 0.0


def _spread(values: list[int]) -> float:
    ordered = sorted(values)
    low = ordered[len(ordered) // 5]
    high = ordered[(4 * len(ordered)) // 5]
    return float(high - low)
