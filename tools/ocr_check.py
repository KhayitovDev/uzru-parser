"""Check OCR on your own scans with your model (manual; nothing here runs in CI).

    UZRU_OCR_URL=http://gpu-server:8000/v1 UZRU_OCR_KEY=... UZRU_OCR_MODEL=glm-ocr-uz \\
        python tools/ocr_check.py scans/*.pdf scans/*.jpg

Each file is parsed with the model through :func:`uzru_parser.openai_ocr`. For each file it
prints the pages read, partial (the model got stuck twice) and empty, the time taken, and per
language the share of words that are not known Uzbek or Russian words (a rough measure of
misread words: names, numbers and rare terms count too). Keep the scans out of the
repository: they are your documents. If the model cannot be reached, the file is skipped and
the reason printed.
"""

from __future__ import annotations

import os
import re
import sys
import time
import urllib.error
from collections import Counter
from pathlib import Path

from uzru_parser import Parser, openai_ocr
from uzru_parser.text import is_known_word

WORD = re.compile(r"[^\W\d_]{3,}(?:['ʼʻ’-][^\W\d_]+)*")


def main(paths: list[str]) -> int:
    url, key, model = (
        os.environ.get(name, "") for name in ("UZRU_OCR_URL", "UZRU_OCR_KEY", "UZRU_OCR_MODEL")
    )
    if not url or not model:
        print("Set UZRU_OCR_URL, UZRU_OCR_KEY and UZRU_OCR_MODEL first.")
        return 2
    workers = int(os.environ.get("UZRU_OCR_WORKERS", "2"))
    parser = Parser(ocr=openai_ocr(url, key, model), ocr_workers=workers)
    for name in paths:
        path = Path(name)
        started = time.monotonic()
        try:
            document = parser.parse(path)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
            print(f"{path.name}: skipped, the model could not be reached ({error})")
            continue
        seconds = time.monotonic() - started
        statuses = Counter(
            page.extra["ocr"]["status"] for page in document.pages if "ocr" in page.extra
        )
        print(
            f"{path.name}: {len(document.pages)} pages, read {statuses['read']}, "
            f"partial {statuses['partial']}, empty {statuses['empty']}, {seconds:.1f} s"
        )
        unknown: Counter[str] = Counter()
        total: Counter[str] = Counter()
        for block in document.blocks:
            if block.extra.get("source") != "ocr":
                continue
            language = block.language.language
            language = language if language in ("uz", "ru") else "other"
            for word in WORD.findall(block.text):
                total[language] += 1
                unknown[language] += not is_known_word(word.lower())
        for language in sorted(total):
            share = unknown[language] / total[language]
            print(f"  {language}: {total[language]} words, {share:.1%} not known")
        partial = [
            p.number for p in document.pages if p.extra.get("ocr", {}).get("status") == "partial"
        ]
        if partial:
            print(f"  partial pages: {partial}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
