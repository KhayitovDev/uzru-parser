# Changelog

## 0.4.0 (2026-12-12)

Optional OCR with your own model: scanned pages, pictures and image files give text.

- `Parser(ocr=...)` takes a function that reads one image (`OcrImage`: PNG bytes, page,
  size, attempt) and returns its text or an `OcrResult(text, truncated)`;
  `openai_ocr(base_url, api_key, model, prompt="Text Recognition:")` makes one for any
  OpenAI-compatible Chat Completions server (vLLM, SGLang, Ollama, ...), standard library
  only. `ocr_workers` reads pages from several threads, `on_ocr_progress(done, total)`
  reports progress on the calling thread, `ocr_min_picture` sets the picture size read.
  Without `ocr` every document parses exactly as in 0.3.6.
- PDF: scanned pages are read on both routes (tagged and rules), and pictures covering a
  quarter of a text page or more; a scanned page's own text layer (a stamp, noise) gives way
  to the OCR text. PyMuPDF's lock is not held while the model works. Pages render at 200 dpi
  (long side 1600 to 2600 pixels); the page's rotation is respected and a page lying
  sideways is turned upright (both ways read when the direction cannot be told).
- DOCX: large pictures, inline or floating, are read where they stand; XLSX: pictures on a
  sheet, under its heading. Small pictures (logos, stamps) are left alone; EMF/WMF are
  skipped with the warning `ocr_pictures_skipped`.
- Image files: `.png`, `.jpg`, `.jpeg`, `.tif`/`.tiff` (every page), `.bmp`, `.webp`. Without
  `ocr` they give empty pages marked `needs_ocr`. PNG works without PyMuPDF; the other types
  need the `pdf` extra (the same message as for PDF says so).
- The answer is cleaned (think tags, Markdown fences, stress marks, apostrophes, Latin
  look-alikes inside Cyrillic words, "Стаъя" → "Статья", empty table rows running on) and
  read as Markdown, its `#` lines as heading candidates. OCR text counts for the title, the
  language and the document id; a sentence broken by a page break is one paragraph, and a
  table going on over the next page (empty or repeated header, same columns) is one table.
- A model stuck repeating itself (or cut off by its length limit) is asked once more at
  1600 pixels; stuck twice, the better answer is kept up to the repetition and the page is
  `partial`.
- Reporting: `page.extra["ocr"]` (`status`, `attempts`, `rotated`), `needs_ocr` False on
  pages read, blocks with `extra["source"] = "ocr"`, warnings `ocr_partial_pages` and
  `ocr_empty_pages`; `no_text_layer` lists only pages not read.
- An exception raised by the OCR function leaves `parse()` unchanged (never a
  `DocumentError`), and no further page is started.
- `tools/ocr_check.py`: check your model on your own scans (pages read, partial, unknown
  words per language).

## 0.3.6 (2026-12-12)

- Plain text: a line of a table aligned with spaces is cut at the table's column
  positions, so a cell ending a single space before the next column is a cell of its own
  ("15 йилдан ортиқ | 27% | икки йилда", not "15 йилдан ортиқ 27% | — | икки йилда"); "—"
  only for a column range that is blank. A word running across a column position is not
  cut.
- Plain text: every line of a text table (aligned, tab- or "|"-separated) is one row; it is
  no longer joined with the row above as a header written over two lines.

## 0.3.5 (2026-12-12)

- Tables: every cell keeps its column in the text. An empty cell in a data row is written
  "—", so the values after it no longer move into its column ("A-2 | 11 | — | 31 | 41",
  not "A-2 | 11 | 31 | 41"); empty cells closing a row are left out. Block text,
  `document.text` and chunk text are written by one function (`uzru_parser.cells`), so
  they always read the same. A real "0" or "-" is kept.
- Merged cells: written once across the columns they cover (a section title across the
  table stays one cell) and repeated in the rows they cover down, so each row reads on its
  own; a long merged text is written "〃" there. A row holding a single note or title is
  written alone.
- Two-level headers (an upper label merged over several columns) are one line with a full
  label per column ("Kod | 1-chorak Reja | 1-chorak Fakt | ..."), repeated as such when a
  table goes on in a new chunk; cells written "Label: value" get the full label too.
- DOCX: a table cell is read in its grid column, and merged cells are recorded, so a cell
  merged across columns no longer moves the cells after it to the left.
- Plain text: lines aligned in columns with spaces (three or more lines, parts starting at
  the same positions) are a table, an empty cell kept as "—"; lines set out in short parts
  but not in columns keep their line breaks; prose is joined as before.
- Markdown: links keep their address: "[guide](https://x.uz)" is "guide (https://x.uz)",
  written once when the text is the address.

## 0.3.4 (2026-12-11)

Fixes found by Contextly (RAG over Uzbek and Russian documents, `max_tokens=400`,
`overlap=50`): every chunk now says on its own where it belongs.

- DOCX: a digit raised with `w:position` (how lex.uz and LibreOffice write "11¹"), set on
  the run or by its character style, is a Unicode superscript, and a lowered one a
  subscript: "11¹-modda" no longer reads "111-modda", and it is an article heading.
- Markdown: `#` and setext headings are always headings at their own level, never read
  again as list items ("## 3. A") or joined with the text or the heading next to them;
  inline code, links and emphasis are removed from heading text, apostrophes and dashes
  kept. Heading paths follow the levels ("5. Data it stores > 5.2 synced_pages ...").
- Tables: a row too long for one chunk is cut between cells, each written
  "Label: value", a long cell between sentences ("(continued) Label: ..."); every chunk
  the row goes on in starts with the table's title, its section rows and the row's key
  ("T/r: 2 | Loyiha ID: UIB-002"). Excel and DOCX tables alike.
- Tables: a header longer than a quarter of `max_tokens` is indexed once as a chunk of its
  own, and the rows repeat its short labels (without their "(...)" explanations, cut to
  about 40 characters), or name each cell when even those are too long. Labels explained
  in brackets are recognised as a header.
- XLSX: template rows holding only a running number (other cells empty or formulas
  without a value) are skipped, counted in `metadata.extra["empty_rows_skipped"]`.
- Plain text: a line holding only a row number ("9.3.3") starts a row, kept whole with
  the lines up to the next number (a table copied out of Word).
- Chunking: the rest of a section cut over chunks no longer joins the next section at its
  level, so it keeps its own heading path (Markdown laws with `###` articles).
- PDF and DOCX output is otherwise unchanged.

## 0.3.3 (2026-12-11)

- DOCX: a document saved by LibreOffice as "Office Open XML Text" no longer fails with
  "WD_PARAGRAPH_ALIGNMENT has no XML mapping for 'start'". Paragraph alignment is read as
  written, so "start" and "end" are accepted; centred lines are found as before.

## 0.3.2 (2026-12-11)

- Release: PyPI uploads no longer add sigstore attestations, whose service failed every
  upload of 0.3.1, so 0.3.1 never reached PyPI. The Intel macOS release test installs
  PyMuPDF 1.x, which still has a ready-made package for that platform (2.x is built from
  source there, which took half an hour). The package is the same as 0.3.0.

## 0.3.1 (2026-12-11)

- Release builds: the macOS Apple Silicon wheel is built on GitHub's current macOS runner
  (`macos-latest`); the `macos-14` runner it used was retired, which stopped the 0.3.0
  release before it reached PyPI. The package is the same as 0.3.0 (below).

## 0.3.0 (2026-12-11)

- One entry point for every format: `Parser.parse` reads `.xlsx`, `.md`, `.markdown` and
  `.txt` besides `.pdf` and `.docx` (suffixes in any letter case), and the new
  `Parser.parse_bytes(data, kind, name=None)` reads a file's content without a temporary
  file (with the file's path as `name` it gives the same document as `parse`). They give
  the same block model as DOCX, so they are chunked like DOCX: heading paths, lists, tables
  cut between rows with their column labels repeated. PDF and DOCX results are unchanged.
- XLSX (no new dependency): every visible sheet is a heading (its page number is the
  sheet's) and a table; title lines above the table are paragraphs; hidden sheets are left
  out; formulas give the value Excel stored, never the formula; dates read dd.mm.yyyy,
  percentages and decimals as formatted; merged cells are read once and recorded as spans;
  empty rows and columns are dropped; sheets are streamed, so large workbooks stay within
  memory. `metadata.extra` lists `sheets`, `hidden_sheets` and `formulas_without_value`.
- Markdown: ATX and setext headings, paragraphs (wrapped lines joined), nested lists with
  their labels, GFM pipe tables (first row the header), fenced and indented code kept
  verbatim as `code` blocks, block quotes, front matter (its title is the document title),
  horizontal rules; inline markup, links, images and HTML tags are removed, their words
  kept.
- Plain text: UTF-8 (with or without a byte-order mark), UTF-16 (with its mark), cp1251,
  else latin-1; paragraphs at blank lines, wrapped lines joined; chapter and article lines
  ("1-bob", "11¹-modda.", "Статья 5.") and lines in capitals are headings, numbered lines
  ("1.", "a)", "9.3.3.") list items, runs of "|"- or tab-separated lines tables.
- Markdown and plain text keep the text as written: apostrophes (oʻ, o', o’) and
  superscripts are not rewritten. Empty, blank or binary files raise `DocumentError`; an
  unknown suffix raises one that lists the supported types.
- DOCX: raised and lowered digits keep their place. An inserted article written "11" with a
  raised "1" reads "11¹-modda", not "111-modda" (article 111), so a search for "11¹" finds
  it, and "H₂O" keeps its subscript. Digits and + - ( ) = in a raised or lowered run, set on
  the run or by its character style, are written as Unicode superscripts or subscripts in
  paragraphs, headings, tables and text boxes; other raised text (a footnote mark "*") is
  kept as it is.
- Tables with section rows: a numbered section title written across the table ("1-boʻlim.
  ...", "9.3 ...") or a sentence is no longer taken for a header row. A table split over
  several chunks repeats only its column labels and the section rows above the chunk's
  first row ("9-boʻlim. ...", "9.3 ..."), also listed as `context` in the chunk's `tables`
  metadata, so the chunks of different sections no longer open with the same text. An
  item row ("9.3.3") stays in one chunk with the rows that go on with it.

## 0.2.1 (2026-10-05)

- PDF tables printed by browsers: a cell whose text wraps over several lines is one row again.
  Browsers fill a box behind every line of text, and the table reader took the boxes' edges
  for table rules, so each wrapped line became a row and the row's number and points were
  repeated on every line. On pages with such boxes tables are read again ignoring them.
- A table continued on the next page is joined even when that part leaves a column empty, so
  every chunk holding part of the table starts with its header row.

## 0.2.0 (2026-10-04)

Measured with `tools/evaluate.py` on ten real Uzbek and Russian documents (legal acts,
textbooks, an FAQ): heading-path accuracy rose from 0.02–0.88 to 0.90–1.00 per document,
tables found in the sanitary-rules PDF from 6 to 11 of 12, table rows repeated by overlap
from 18 to 0, at the same speed and memory.

- PDF reading order: justified lines stored word by word are rebuilt before the XY-cut, and
  a column needs several rows, so a stretched line stays in its sentence.
- Centred multi-line titles and stamps are one block; "." spacer paragraphs are dropped.
- Tables: a table cut by a page break is joined (repeated header dropped, a cut cell's rest
  put back); a page number in a table frame is no row; values starting in lowercase are no
  longer taken for words cut between cells, so ruled tables keep all their columns.
- Chunking: tables are cut between rows with the header repeated and no overlap rows;
  chunk metadata (`content_type`, `tables` with header and rows, `is_appendix`,
  `source_title`, `language_source`); a chunk without its own language takes the
  document's.
- Headings: signatures, diagram labels and text that only looks like a heading are vetoed;
  unreliable PDF heading tags are ignored; appendix stamps give their label as a heading;
  titles nest under their label; sections typed as list items and sequences with a missing
  member are found; the document's opening title and a contents title leave the outline;
  recurring end-of-chapter headings sit beside the sections; a byte-order mark no longer
  hides a DOCX title; long numbered titles and "II." after an item-numbered paragraph are
  kept.
- Pictures inside the text are kept as `[image]` placeholders; documents report quality
  warnings (`no_text_layer`, `low_confidence_pages`, `pictures_not_read`, ...).
- The document title is taken from the content first; a file title is used only when the
  document says it too.
- `tools/evaluate.py`: quality evaluation of a folder of documents, with optional
  hand-made heading outlines (`--gold DIR`).

Then checked on 21 other files never used while developing (Uzbek legal acts, Russian
decrees converted from scans, technical specifications, an English book, slide decks),
which found these generic faults, now fixed:

- Language: English documents were labelled `uz` (a few Uzbek-looking lines decided), and
  their chunks then took `uz` too; a document mostly in no known language is `unknown`.
- DOCX: a cell merged down over rows was repeated in every row it covers (a header read
  three times); a placeholder title property ("Untitled") is ignored; a bold line that looks
  like an outline-level title is its sibling, not its child.
- Appendices: the stamp ("... qaroriga") now opens its appendix after the label instead of
  ending the previous chapter, also when its lines are separate blocks; the label heading no
  longer swallows it.
- Chunking: a short text under a heading stays with the first subsection instead of making
  a chunk of a few tokens.
- PDF: bullets glued to their text ("■Always ...", "✦ ...") start list items and keep their
  wrapped lines (Rust core); a book's running titles on every other page, and a short
  section's single one, are removed; a picture placeholder no longer turns the title above
  it into a caption.
- Headings: section numbers overrule contradicting Word outline levels; plain "I. / II. /
  III." chapter lines are chapters; "УТВЕРЖДЕНА" / "TASDIQLANGAN" stamps are no headings;
  a heading-style line right under another heading counts; bookmark levels are not
  overridden by a look-alike numbered style; the opening headings of a styled document are
  its title only when they are siblings or their level does not come back.
- Titles: a PDF's file title is also accepted when its words all appear on the cover; a
  logo letter is no title.

## 0.1.0 (2026-10-04)

First public alpha release.

**Features:** PDF and DOCX parsing for Russian and Uzbek (Latin and Cyrillic) into typed
blocks (headings with levels, paragraphs, lists, tables, footnotes) with per-block language;
structural chunking with heading paths, page ranges and overlap; a Rust core for
normalization, hyphenation repair, language detection, numbering and sentence splitting.

**Packaging:** PDF support is the optional `pdf` extra (`pip install "uzru-parser[pdf]"`)
because PyMuPDF is AGPL-3.0; `import uzru_parser` and DOCX parsing work without it. One abi3
wheel per platform covers CPython 3.10 and newer. Unreadable files raise `DocumentError`.

**PDF structure:** tagged PDFs are read from their structure tags (`pdf_route = "tagged"`);
other PDFs get a style profile of the whole document, headings that need a heading style and
a second signal (or a numbered heading word such as "1-ILOVA"), XY-cut reading order for
columns, ruled and unruled tables scored against each other, and a confidence score per page.
An optional layout model (PP-DocLayout-S through ONNX Runtime, the `layout` extra, off by
default) corrects low-confidence pages.

**Limitations:** no OCR (scanned pages get `needs_ocr`); titles broken across two columns or
pages may be split; DOCX page numbers are approximate; English is labelled `unknown`;
formulas and charts become `formula` / `figure` blocks; PDF parsing in threads is serialised.

### Changes in detail

- PDF: tagged route (headings, lists, tables with merged cells, notes from the structure tree;
  page headers caught inside a tagged paragraph are dropped); metadata `pdf_route`,
  `pdf_tags`, `styles`; page `extra` with `confidence` and `issues`.
- PDF headings: heading styles may be followed by another heading style; titles wrapped over
  several lines or blocks are one heading; numbered articles may wrap over six lines; inserted
  articles ("10¹-modda") and parts numbered in words ("BIRINCHI BOʻLIM", "ЧАСТЬ ПЕРВАЯ").
- PDF paragraphs: short lines ending with ";" close an enumeration item; a sentence left open
  at a page end goes on before a capital; ragged lines broken before a long word run on.
- PDF tables: only thin bars and stroked paths count as table rules (browser line
  backgrounds made fake tables), and ruled tables are only searched for when the page has
  rules both ways (faster pages without tables).
- Rust core: Unicode normalization (Uzbek apostrophes), PDF hyphenation repair, language/script detection.
- Python: `Document` model, PyMuPDF-based PDF parser, `Parser` / `parse` API.
- Structure detection: headings (numbering, font size, bold, capitals) and lists.
- Structural chunker with heading paths, overlap and sentence/line/word fallbacks.
- Rust: numbering detection, sentence splitting, token estimate.
- DOCX parser (styles, lists, tables, approximate pages from page breaks).
- PDF: ruled-table detection, running header/footer and page-number removal, per-page `needs_ocr` flag.
- Rust: table-of-contents dot leaders collapse to a single ellipsis during normalization.
- Faster language detection (about 2.5x) and a single-pass normalizer; shared character helpers.
- Hyphenation keeps "по-русски" style adverbs and acronym suffixes ("BMT-ning").
- Numbering recognizes "ПРИЛОЖЕНИЕ № 1" and roman sections ("I. Общие положения").
- DOCX: paragraph styles are resolved once per style (about 4x faster on a 6-page FAQ).
- Numbering: Uzbek order ("1-modda", "12-bob", "I BOʻLIM"), `§` sections, and legal hierarchy (part > chapter > paragraph > article); long article titles stay headings.
- Language detection recognizes short Uzbek Latin phrases ("q" without "u", typical endings).
- Language detection: removed English-prone Uzbek endings and ignore marker words that cover under 5% of a text.
- Pipeline reordered: character cleanup first, then line-to-paragraph rebuilding, hyphens,
  page analysis, headings, language, chunks.
- Look-alike Cyrillic/Latin letters fixed per word (UTS #39 pairs); 9 apostrophe variants;
  symbol-font characters mapped by font (Symbol / Wingdings), none left in the output.
- Paragraphs rebuilt from lines using document statistics; figure labels grouped.
- Hyphens of compounds that the document writes whole are kept.
- Headings from bookmarks, contents page, numbering ("I-BOB", "5.3.Title"), font; real-word
  and two-signal rules; "N." items are list items unless used as headings; parent/child
  levels enforced.
- Contents detected by shape on all its pages; glued footnote numbers ("1И.") split.
- Tables: split header rows merged, repeated header cells dropped, running text rejected.
- Short blocks take their neighbours' language; tiny chunks merged; headings never alone.
- All thresholds and word lists in `config.py`; cleanup counts and heading sources in
  `document.metadata.extra`.
- Structure: outline entries (chapter plans) become lists; heading vetoes for formulas,
  captions (`role="caption"`), text inside tables or labelled drawings, run-in titles and
  ":" labels; levels from the look of numbered headings, rival chapter words share a level,
  restarting numbers nest, no level gaps; wrapped titles joined; recurring heading text gets
  one decision.
- PDF: line shading is not a figure; justified lines stored word by word, inline formula
  pieces and lone list markers are rejoined; formula and chart fragments become
  `role="formula"` blocks; tables grow over merged rows closed by their ruling; several
  contents sections per book with their titles; title from the title page; thread-safe
  (PyMuPDF work serialised under a lock).
- DOCX: bold standalone paragraphs, `w:outlineLvl` and `w:keepNext` give subheadings; Word
  list numbering kept ("1.", "a)", "•"); leading centred bold lines become the title.
- Chunking: lead-ins stay with their lists, overlap never opens with orphan list items;
  title page, contents and back matter stay out of chunk text.
