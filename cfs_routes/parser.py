"""
PDF words → structured route records.

The CFS Preferred IFR Routes PDF uses a tabular layout:
  AD  ALT  DIRECTION  AD  LIMITATIONS  PROC  ROUTE OF FLIGHT

Column meanings:
  AD (col1)    — departure/arrival airport ICAO
  ALT          — H, L, or H&L
  DIRECTION    — "ARR FR" or "DEP TO", followed by a cardinal (N/S/E/W/NE/NW/SE/SW)
  AD (col2)    — specific ICAO airport (when not a cardinal)
  LIMITATIONS  — free text: altitude/speed/type constraints (may wrap over several lines)
  PROC         — "RNAV" or blank
  ROUTE        — route of flight string (may wrap over several lines)

The parser works on positioned words (pdfplumber's extract_words), not on flat text:
each word is assigned to a column using the x positions of the table header, which
is repeated at the top of every page. Visual lines whose AD/ALT/DIRECTION cells are
empty continue the previous record, also across page breaks.
"""
from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

CARDINALS = {"N", "S", "E", "W", "NE", "NW", "SE", "SW"}
ALTITUDES = {"H", "L", "H&L"}

# Column keys, in header order.
COLUMNS = ("ad", "alt", "direction", "dest", "limitations", "proc", "route")
HEADER_WORDS = ("AD", "ALT", "DIRECTION", "AD", "LIMITATIONS", "PROC", "ROUTE")
OVFL_HEADER_WORDS = ("DIRECTION", "ALT", "NAVAID")

# Words are matched to a column if they start at most this far left of the header word.
COLUMN_TOLERANCE = 3.0
# Words whose tops differ by less than this belong to the same visual line.
LINE_TOLERANCE = 2.0

RE_FIR_HEADER = re.compile(r"^(CZ\w{2})\s+(\w[\w\s]*?)\s+FIR\s*$", re.IGNORECASE)
RE_OVFL_TITLE = re.compile(r"^OVERFLIGHTS?\b", re.IGNORECASE)
RE_FROM_LOCATION = re.compile(r"^FROM\s+LOCATION\b", re.IGNORECASE)
# Section markers like "= FIXED RNAV ROUTES" end the mandatory routes tables.
RE_SECTION_MARKER = re.compile(r"^=\s+")
# Amendment marker printed in the margin, e.g. "Sep. 16, 2026".
RE_MONTH = re.compile(r"^[A-Z][a-z]{2}\.?$")
RE_DAY = re.compile(r"^\d{1,2},$")
RE_YEAR = re.compile(r"^\d{4}$")
# A valid route token: navaid/fix/airway name, or a named arrival (LAFLEUR, EAUCLAIRE).
RE_ROUTE_TOKEN = re.compile(r"^[A-Z][A-Z0-9]{1,8}$")
RE_ICAO = re.compile(r"^[CKY][A-Z0-9]{2,3}$")


@dataclass(frozen=True)
class Word:
    text: str
    x0: float
    top: float


@dataclass
class Page:
    words: list[Word]
    # Right edge of the page box: words starting beyond it are margin notes (amendment dates).
    right: float = float("inf")


@dataclass
class RouteRecord:
    fir_code: str
    airport: str
    altitude: str
    direction_type: str    # ARR, DEP, OVFL
    direction: str         # cardinal or ""
    destination: str | None  # ICAO if specific airport
    limitations: str | None
    procedure: str | None
    route: str
    raw_line: str


@dataclass
class FirSection:
    fir_code: str
    fir_name: str
    routes: list[RouteRecord] = field(default_factory=list)


def _normalize_direction_type(raw: str) -> str:
    raw = raw.strip().upper()
    if raw in ("ARR FR", "ARR"):
        return "ARR"
    if raw in ("DEP TO", "DEP"):
        return "DEP"
    return "OVFL"


def _parse_direction_field(raw: str) -> tuple[str, str | None]:
    """
    Return (direction, destination) from the raw direction field.
    If it looks like an ICAO code → (direction="", destination=ICAO)
    Otherwise → (direction=raw.upper(), destination=None)
    """
    val = raw.strip().upper()
    if val in CARDINALS:
        return val, None
    if RE_ICAO.match(val):
        return "", val
    m = re.match(r"^([CK][A-Z]{2,3})\b", val)
    if m:
        return "", m.group(1)
    return val, None


def _drop_margin_words(words: list[Word], right: float) -> list[Word]:
    """Remove words outside the page box and any "Mon. DD, YYYY" amendment date."""
    words = [w for w in words if w.x0 < right]
    out: list[Word] = []
    i = 0
    while i < len(words):
        if (
            i + 2 < len(words)
            and RE_MONTH.match(words[i].text)
            and RE_DAY.match(words[i + 1].text)
            and RE_YEAR.match(words[i + 2].text)
        ):
            i += 3
            continue
        out.append(words[i])
        i += 1
    return out


def group_lines(page: Page) -> list[list[Word]]:
    """Group a page's words into visual lines (top to bottom, left to right)."""
    lines: list[list[Word]] = []
    for w in sorted(page.words, key=lambda w: (w.top, w.x0)):
        if lines and abs(w.top - lines[-1][0].top) < LINE_TOLERANCE:
            lines[-1].append(w)
        else:
            lines.append([w])
    result = []
    for line in lines:
        line = _drop_margin_words(sorted(line, key=lambda w: w.x0), page.right)
        if line:
            result.append(line)
    return result


def _starts_with(line: list[Word], expected: tuple[str, ...]) -> bool:
    return tuple(w.text.upper() for w in line[: len(expected)]) == expected


def _column_starts(header: list[Word]) -> list[float]:
    return [w.x0 - COLUMN_TOLERANCE for w in header[: len(HEADER_WORDS)]]


def _split_columns(line: list[Word], starts: list[float]) -> dict[str, list[str]]:
    cells: dict[str, list[str]] = {c: [] for c in COLUMNS}
    for w in line:
        idx = 0
        for i, x in enumerate(starts):
            if w.x0 >= x:
                idx = i
        cells[COLUMNS[idx]].append(w.text)
    return cells


def _join_fragments(parts: list[str]) -> str:
    """Join wrapped text fragments; "N0250-" + "N0319" → "N0250-N0319"."""
    out = ""
    for p in parts:
        if not out:
            out = p
        elif len(out) > 1 and out.endswith("-") and not out.endswith(" -"):
            out += p
        else:
            out += " " + p
    return out


def parse_pdf_pages(pages: list[Page]) -> list[FirSection]:
    """Parse positioned PDF words (one Page per PDF page) into FirSection objects."""
    sections: list[FirSection] = []
    current_fir: FirSection | None = None
    starts: list[float] | None = None  # column x starts while inside a main table
    record: dict | None = None

    def flush() -> None:
        nonlocal record
        if record is not None:
            route = " ".join(record["route"]).strip()
            if route:
                record["fir"].routes.append(RouteRecord(
                    fir_code=record["fir"].fir_code,
                    airport=record["airport"],
                    altitude=record["altitude"],
                    direction_type=record["direction_type"],
                    direction=record["direction"],
                    destination=record["destination"],
                    limitations=_join_fragments(record["limitations"]) or None,
                    procedure=" ".join(record["procedure"]) or None,
                    route=route,
                    raw_line="\n".join(record["raw"]),
                ))
            else:
                logger.warning("Dropping row without a route: %s", " | ".join(record["raw"]))
        record = None

    for page in pages:
        # The table header is repeated on each page; ignore everything until it shows up.
        # An open record is kept so that a route wrapping onto the next page is completed.
        starts = None
        for line in group_lines(page):
            text = " ".join(w.text for w in line)

            m = RE_FIR_HEADER.match(text)
            if m:
                flush()
                fir_code = m.group(1).upper()
                current_fir = next((s for s in sections if s.fir_code == fir_code), None)
                if current_fir is None:
                    current_fir = FirSection(fir_code=fir_code, fir_name=f"{m.group(2).strip()} FIR")
                    sections.append(current_fir)
                starts = None
                continue

            if _starts_with(line, HEADER_WORDS):
                starts = _column_starts(line)
                continue

            if (
                _starts_with(line, OVFL_HEADER_WORDS)
                or RE_OVFL_TITLE.match(text)
                or RE_SECTION_MARKER.match(text)
            ):
                flush()
                starts = None
                continue

            if starts is None or current_fir is None or RE_FROM_LOCATION.match(text):
                continue

            cells = _split_columns(line, starts)

            if cells["ad"] or cells["alt"] or cells["direction"]:
                flush()
                dir_words = cells["direction"] + cells["dest"]
                altitude = " ".join(cells["alt"]).upper()
                if (
                    len(cells["ad"]) != 1
                    or altitude not in ALTITUDES
                    or not dir_words
                    or dir_words[0].upper() not in ("ARR", "DEP", "OVFLT")
                ):
                    logger.warning("Unrecognised table line: %s", text)
                    continue
                kind = dir_words[0]
                rest = dir_words[1:]
                if rest and rest[0].upper() in ("FR", "TO"):
                    kind += " " + rest[0]
                    rest = rest[1:]
                direction, destination = _parse_direction_field(" ".join(rest))
                record = {
                    "fir": current_fir,
                    "airport": cells["ad"][0].upper(),
                    "altitude": altitude,
                    "direction_type": _normalize_direction_type(kind),
                    "direction": direction,
                    "destination": destination,
                    "limitations": [" ".join(cells["limitations"])] if cells["limitations"] else [],
                    "procedure": list(cells["proc"]),
                    "route": list(cells["route"]),
                    "raw": [text],
                }
                continue

            if cells["dest"]:
                flush()
                logger.warning("Unrecognised table line: %s", text)
                continue

            # Continuation line: wrapped limitations and/or route.
            if record is None:
                logger.warning("Continuation line without a row: %s", text)
                continue
            if cells["limitations"]:
                record["limitations"].append(" ".join(cells["limitations"]))
            record["procedure"].extend(cells["proc"])
            record["route"].extend(cells["route"])
            record["raw"].append(text)

    flush()
    return sections


# --- Guard rails --------------------------------------------------------------

LIMITATION_WORDS = {"BLW", "ABV", "OF", "OR", "TRACK", "VIA", "NORTH", "SOUTH", "THAN", "TYPE"}
RE_DANGLING_LIMITATION = re.compile(r"(?:&|\bOR|\bTHAN|,|-)$")


def find_suspicious_routes(sections: list[FirSection]) -> list[str]:
    """
    Return human-readable warnings for records that look mis-parsed.
    A sudden jump in their number between cycles points at a PDF layout change.
    """
    warnings: list[str] = []
    seen: Counter = Counter()

    for sec in sections:
        for r in sec.routes:
            label = (
                f"{r.airport} {r.altitude} {r.direction_type} "
                f"{r.destination or r.direction} [{r.limitations or ''}] {r.route}"
            )
            tokens = r.route.split()
            bad = [t for t in tokens if not RE_ROUTE_TOKEN.match(t)]
            if bad:
                warnings.append(f"unexpected route token(s) {bad}: {label}")
            lim_words = [t for t in tokens if t in LIMITATION_WORDS]
            if lim_words:
                warnings.append(f"limitation word(s) {lim_words} in route: {label}")
            if r.limitations and RE_DANGLING_LIMITATION.search(r.limitations):
                warnings.append(f"limitations look truncated: {label}")
            seen[(sec.fir_code, r.airport, r.direction_type, r.destination or r.direction,
                  r.altitude, r.limitations, r.route)] += 1

    for key, n in seen.items():
        if n > 1:
            warnings.append(f"duplicate row x{n}: {' '.join(str(k) for k in key[1:])}")

    return warnings
