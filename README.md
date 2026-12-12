# uzru-parser

CPU-first document parser and chunker for **Russian** and **Uzbek** (Latin and Cyrillic)
documents, built for retrieval-augmented generation (RAG). A Python API on top of a small
Rust core: no GPU, no machine-learning models to download, no network calls. Scanned pages
and pictures can be read with your own OCR model (see [OCR](#ocr)).

> **Alpha (0.2.0).** The API may change before 1.0.

## Installation

```bash
pip install uzru-parser            # DOCX support
pip install "uzru-parser[pdf]"     # DOCX and PDF support
pip install "uzru-parser[layout]"  # PDF support plus the optional layout model (ONNX Runtime)
```

PDF support uses [PyMuPDF](https://github.com/pymupdf/PyMuPDF), installed by the `pdf` extra.
PyMuPDF is licensed under **AGPL-3.0** (or a commercial licence from Artifex): check that this
fits your use before installing the extra. Without it, parsing a PDF raises an `ImportError`
that explains how to install it. On Alpine Linux, PyMuPDF also needs the C++ runtime:
`apk add libstdc++`.

Wheels are published for Linux (x86_64, aarch64, musl), macOS (Intel and Apple Silicon) and
Windows (x64), for CPython 3.10 and newer.

## Quick start

**Input**: `sample.docx`, a short Uzbek document with a title and two numbered sections:

```text
Ijara shartnomasi                                   (Heading 1)

1. Umumiy qoidalar                                  (Heading 2)
Ushbu shartnoma ijaraga beruvchi va ijarachi o‘rtasida turar joyni
vaqtincha foydalanishga berish shartlarini belgilaydi.

2. Tomonlarning majburiyatlari                      (Heading 2)
Ijarachi ijara haqini har oyning 10-sanasigacha to‘laydi va turar joyni
ozoda saqlaydi.
```

**Code**:

```python
import json
from uzru_parser import Chunker, parse

document = parse("sample.docx")  # or "sample.pdf" with the pdf extra
chunks = Chunker(max_tokens=600, overlap=80).chunk(document)

for chunk in chunks:
    print(json.dumps(chunk.to_dict(), ensure_ascii=False, indent=2))
```

**Output**: one JSON object per chunk, each section with the headings above it:

```json
{
  "chunk_id": "61725848e421179b-0000",
  "document_id": "61725848e421179b",
  "text": "Ijara shartnomasi\n\n1. Umumiy qoidalar\n\nUshbu shartnoma ijaraga beruvchi va ijarachi oʻrtasida turar joyni vaqtincha foydalanishga berish shartlarini belgilaydi.",
  "language": "uz",
  "script": "latin",
  "page_start": 1,
  "page_end": 1,
  "heading_path": [
    "Ijara shartnomasi",
    "1. Umumiy qoidalar"
  ],
  "chunk_index": 0,
  "token_count": 44,
  "metadata": {
    "content_type": "prose",
    "content_types": [
      "prose"
    ],
    "language_source": "chunk"
  }
}
{
  "chunk_id": "61725848e421179b-0001",
  "document_id": "61725848e421179b",
  "text": "2. Tomonlarning majburiyatlari\n\nIjarachi ijara haqini har oyning 10-sanasigacha toʻlaydi va turar joyni ozoda saqlaydi.",
  "language": "uz",
  "script": "latin",
  "page_start": 1,
  "page_end": 1,
  "heading_path": [
    "Ijara shartnomasi",
    "2. Tomonlarning majburiyatlari"
  ],
  "chunk_index": 1,
  "token_count": 33,
  "metadata": {
    "content_type": "prose",
    "content_types": [
      "prose"
    ],
    "language_source": "chunk"
  }
}
```

`ensure_ascii=False` keeps Cyrillic and Uzbek letters readable instead of `\u` escapes.
`document.to_dict()` gives the whole parsed document (pages, blocks, language) the same way.

## Output

- **`Document`**: `metadata` (source, format, title, author, page count), `pages`
  (with a `needs_ocr` flag), `blocks`, and the document `language`.
- **Blocks**: `heading` (with `level`), `paragraph`, `list` (items in `extra["items"]`),
  `table`, `footnote`; each with its text, the raw extracted text, page, bounding box (PDF)
  and its own language. `extra["role"]` marks material set apart from the running text:
  `title_page`, `toc`, `back_matter`, `figure`, `formula`, `caption`, `image`. A document
  whose first page opens with its title (an act's issuer and name) gets it as
  `metadata.title`, not as a heading.
- **Chunks**: text of at most `max_tokens` (estimated, or your own `token_counter`), the
  `heading_path` of headings above it, page range, language and script, and `metadata`.
  Headings start new chunks; title page, contents and back matter are left out of chunk
  text. Tables are cut only between rows; a chunk that goes on with a table starts with its
  header rows again, and overlap never repeats table rows.
- **Chunk metadata**: `content_type` (`prose`, `list`, `table`, `formula`, `figure`, `image`
  or `mixed`) and `content_types`; `tables` with the `header` and `rows` of each table part
  in the chunk and whether it is `continued` from the previous chunk; `is_appendix` for
  chunks under an appendix label ("1-ILOVA", "Приложение № 2"); `source_title`;
  `language_source` (`chunk`, or `document` when the chunk's text alone tells no language,
  as a table of chemical names); `footnotes`.
- **Quality warnings**: `metadata.extra["quality"]["warnings"]` lists what could not be read
  well: `no_text_layer` (scanned pages), `low_confidence_pages`, `pictures_not_read`
  (formulas or charts set as pictures: their place in the text is kept as `[image]`),
  `language_uncertain`, `little_or_no_text`; with OCR also `ocr_partial_pages`,
  `ocr_empty_pages` and `ocr_pictures_skipped` (see [OCR](#ocr)).
- **Language**: `ru`, `uz` (`latin` or `cyrillic` script), `mixed` or `unknown`, per block
  and per chunk.
- **PDF details**: `metadata.extra["pdf_route"]` says how the PDF was read (`tagged`,
  `rules` or `rules+layout_model`, see below), `pdf_tags` what its structure tags were,
  `styles` the body and heading styles found; each page's `extra` holds its `confidence`
  (0 to 1) and the `issues` behind it; tables list merged cells in `extra["spans"]`.

## PDF routes

- **Tagged PDFs** (for example Word's "Save as PDF" with document structure tags): the
  author's headings, paragraphs, lists, tables and notes are read from the tags, after
  checking that they cover the text and follow the page. Needs PyMuPDF 1.26.6 or newer.
- **Other PDFs** are rebuilt from the layout: a style profile of the whole document (body
  and heading styles), headings that need a heading style and a second signal (numbering,
  bookmarks or contents, space around them), an XY-cut reading order for columns, ruled and
  unruled tables, and a confidence score per page.
- **Optional layout model** (off by default): with the `layout` extra,
  `Parser(layout_model=True)` lets [PP-DocLayout-S](https://huggingface.co/PaddlePaddle/PP-DocLayout-S)
  (Apache-2.0, 4.7 MB as ONNX, about 20 ms a page on a CPU) correct the pages with low
  confidence: tables, figures, formulas, headers and footers, titles, reading order. Point
  `UZRU_LAYOUT_MODEL` at the ONNX file (or pass its path as `layout_model`); without the
  file or ONNX Runtime the parser runs as usual and says why in
  `metadata.extra["layout_model"]`.

## OCR

Scanned pages and pictures hold no text layer. Give the parser your OCR model and they are
read too: uzru finds what needs reading, renders it, calls your model, cleans the answer and
places the text in the document like any other text (headings, lists, tables, chunks).
Without OCR nothing changes: such pages are marked `needs_ocr`.

Any model served with the OpenAI-compatible Chat Completions API (vLLM, SGLang, Ollama,
LM Studio, OpenAI, ...) works with the built-in connector, which uses only the standard
library:

```python
from uzru_parser import Chunker, Parser, openai_ocr

ocr = openai_ocr(
    base_url="http://gpu-server:8000/v1",  # your server's API root
    api_key="...",  # its key
    model="glm-ocr-uz",  # the served model's name
    prompt="Text Recognition:",  # the default
)
parser = Parser(ocr=ocr, ocr_workers=4, on_ocr_progress=lambda done, total: print(done, total))
document = parser.parse("scan.pdf")
chunks = Chunker(max_tokens=400, overlap=50).chunk(document)
```

Or bring your own function: it takes an `OcrImage` (`png` bytes, `page`, `width`, `height`,
`attempt`) and returns the text (Markdown or plain), or an `OcrResult(text, truncated)`:

```python
from uzru_parser import OcrImage, OcrResult, Parser


def my_ocr(image: OcrImage) -> str | OcrResult:
    return call_my_model(image.png)


document = Parser(ocr=my_ocr).parse_bytes(data, "pdf", "document.pdf")
```

- **What is read**: in a PDF, scanned pages and pictures covering at least a quarter of a
  text page (`ocr_min_picture=0.25`); in a DOCX, such pictures, inline or floating, their
  text placed where the picture stands; in an XLSX, pictures on a sheet, under the sheet's
  heading; image files (`.png`, `.jpg`/`.jpeg`, `.tif`/`.tiff` with several pages, `.bmp`,
  `.webp`). Logos, stamps and icons (small pictures) are left alone; EMF and WMF pictures
  are skipped with the warning `ocr_pictures_skipped`.
- **Images**: PNG, 200 dpi, the long side at most 2600 pixels (small pages and pictures are
  enlarged to 1600). A page lying sideways is turned upright (when the direction cannot be
  told, both ways are read and the answer with more known words kept); the PDF's own
  rotation is respected.
- **The answer** is cleaned: a `<think></think>` or a Markdown fence around it, stress marks,
  apostrophes, Latin look-alike letters inside Cyrillic words, "Стаъя" read for "Статья",
  empty table rows running on at the end. Its `#` lines are heading candidates, judged like
  any other line. A sentence broken by a page break is one paragraph; a table going on over
  the next page (an empty or repeated header, as many columns) is one table, its header
  repeated in later chunks.
- **A stuck model** (the answer repeating one phrase, or cut off at its length limit) is
  asked once more with a 1600-pixel image (`attempt=2`); if it gets stuck again, the better
  answer is kept up to the repetition and the page is reported `partial`.
- **Report**: each page read has `page.extra["ocr"] = {"status": "read" | "partial" |
  "empty", "attempts": n, "rotated": degrees}` (with `"pictures": n` for pictures on a text
  page) and `needs_ocr` False; OCR blocks have `extra["source"] = "ocr"` and no bounding
  box. An empty answer is not an error.
- **Errors** of your function (a timeout, an HTTP error, anything) leave `parse()` as they
  are, unchanged, and no further page is started. Retry as you see fit.
- **Threads**: `ocr_workers` calls your function from that many threads; pages are rendered
  only as they are read, results placed by page (the same document whatever finishes
  first), and `on_ocr_progress(done, total)` is called on your thread, first with `(0,
  total)`. PyMuPDF's lock is not held while your model works, so other documents go on.
- **PyMuPDF**: PDFs and image types other than PNG need the `pdf` extra; a PNG (and a DOCX
  with PNG pictures) is read without it. To check your model on your own scans:
  `UZRU_OCR_URL=... UZRU_OCR_KEY=... UZRU_OCR_MODEL=... python tools/ocr_check.py scans/*`.

## Supported formats

| Format | Reader | Notes |
|---|---|---|
| DOCX | python-docx | Word styles, outline levels, bold subheadings, Word list numbering, tables |
| XLSX | built in | Each visible sheet a heading and a table; formula values, dates, merged cells |
| Markdown (`.md`, `.markdown`) | built in | Headings, lists, pipe tables, code, quotes, front matter title |
| TXT | built in | UTF-8/UTF-16/cp1251; chapter and article lines as headings, numbered lines as lists |
| PDF | PyMuPDF (`pdf` extra) | Text-based PDFs; structure tags when present; headings, lists, ruled and unruled tables, footnotes, contents pages; scanned pages with OCR |
| Images (`.png`, `.jpg`, `.jpeg`, `.tif`, `.tiff`, `.bmp`, `.webp`) | your OCR model | Read with `ocr`; without it, empty pages marked `needs_ocr`; PNG without PyMuPDF, the others with the `pdf` extra |

## Limitations

- OCR needs your own model (`ocr=`); without it, scanned or image-only pages produce no
  text and get `needs_ocr = True`. OCR quality is your model's: uzru cleans the answer but
  cannot tell a misread number. OCR text has no fonts or positions, so its headings come
  from their wording and numbering only, and DOCX page numbers stay approximate.
- PDF layout: single-column pages are the main target; two- and three-column pages, also
  with different column layouts above and below, are reordered; complex layouts may need
  the optional layout model, which was trained on Chinese and English documents.
- DOCX page numbers are approximate (taken from page breaks).
- English text is labelled `unknown` (also the whole document when most of it is English).
- Formulas and charts are reduced to `formula` / `figure` blocks; small pictures inside the
  text become `[image]` placeholders (OCR reads only pictures of a quarter page or more).
  EMF/WMF pictures are not read.
- PDF parsing from several threads is safe but serialised (PyMuPDF is not thread-safe); use
  processes for parallelism.

## Development

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[pdf,dev]"
pytest && ruff check . && mypy
cargo test
```

See [ARCHITECTURE.md](https://github.com/KhayitovDev/uzru-parser/blob/main/ARCHITECTURE.md)
for the design and
[CHANGELOG.md](https://github.com/KhayitovDev/uzru-parser/blob/main/CHANGELOG.md) for changes.

## Licence

- Source code: [MIT](https://github.com/KhayitovDev/uzru-parser/blob/main/LICENSE).
- Bundled data files (language model and word list in `src/data/`): CC BY-SA 4.0, because
  they are adapted from CC BY-SA 4.0 corpora
  ([notice](https://github.com/KhayitovDev/uzru-parser/blob/main/src/data/LICENSE)).
- Optional PDF backend: PyMuPDF, AGPL-3.0 or commercial licence from Artifex.

Third-party sources, their licences and the required notices are listed in
[THIRD_PARTY.md](https://github.com/KhayitovDev/uzru-parser/blob/main/THIRD_PARTY.md).
