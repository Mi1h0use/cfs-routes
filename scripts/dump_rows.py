"""
Debug helper: show how pdfplumber sees the rows of a CFS routes PDF.

Prints the extract_text() lines matching PATTERN on pages containing AIRPORT,
then the words with x0/x1/top around them:

    python scripts/dump_rows.py path/to/cfs.pdf CYUL 'KESLU|VODIX'
"""
from __future__ import annotations

import re
import sys

import pdfplumber


def inspect(path: str, airport: str, pattern: re.Pattern) -> None:
    with pdfplumber.open(path) as pdf:
        for pno, page in enumerate(pdf.pages):
            text = page.extract_text(x_tolerance=3, y_tolerance=3) or ""
            if airport not in text:
                continue
            lines = text.splitlines()
            hits = [i for i, ln in enumerate(lines) if pattern.search(ln)]
            if not hits:
                continue
            print(f"===== page {pno} =====")
            shown = sorted({j for i in hits for j in (i - 1, i, i + 1) if 0 <= j < len(lines)})
            for j in shown:
                print(f"  {j:3d}| {lines[j]}")

            words = page.extract_words(x_tolerance=3, y_tolerance=3)
            hit_tops = [w["top"] for w in words if pattern.search(w["text"])]
            print("  --- words ---")
            for w in words:
                if any(abs(w["top"] - t) <= 12 for t in hit_tops):
                    print(f"    top={w['top']:7.2f} x0={w['x0']:6.1f} x1={w['x1']:6.1f}  {w['text']}")


def main() -> None:
    args = sys.argv[1:]
    if len(args) >= 2:
        inspect(args[0], args[1], re.compile(args[2] if len(args) > 2 else "."))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
