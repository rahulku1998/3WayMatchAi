"""Normalisation helpers for header matching, quantities, and dates.

DPR workbooks are typed by humans, so every value that comes out of a cell is
treated as suspect until it has been through here.
"""

from __future__ import annotations

import datetime as _dt
import re
import unicodedata
from decimal import Decimal, InvalidOperation

_WS = re.compile(r"\s+")
_PARENS = re.compile(r"\((?:[^()]*)\)")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")
_NUM_CLEAN = re.compile(r"[, \s']")
_TRAILING_UNIT = re.compile(
    r"^([-+]?[0-9.,]+)\s*[a-z%³²µ][a-z0-9%/³²µ]*\.?$", re.IGNORECASE
)


def clean(value: object) -> str:
    """Trim, collapse whitespace, and normalise unicode of any cell value."""
    if value is None:
        return ""
    text = str(value)
    text = unicodedata.normalize("NFKC", text)
    text = text.replace(" ", " ")
    return _WS.sub(" ", text).strip()


def norm_header(value: object) -> str:
    """Aggressively normalise a header cell for alias comparison.

    ``"Oil Prod. (m3)"`` and ``"OIL_PRODUCTION"`` both collapse toward tokens
    that can be compared without the caller having to spell out every variant.
    """
    text = clean(value).lower()
    text = _PARENS.sub(" ", text)  # drop units in brackets
    text = _NON_ALNUM.sub(" ", text)
    return _WS.sub(" ", text).strip()


def header_matches(cell: object, aliases: list[str]) -> bool:
    """True when a header cell matches any configured alias.

    A match is exact-on-normalised-text, or the alias appearing as a whole-word
    prefix of the header (so ``oil`` matches ``oil production`` but never
    ``spoiled``).
    """
    text = norm_header(cell)
    if not text:
        return False
    for alias in aliases:
        a = norm_header(alias)
        if not a:
            continue
        if text == a:
            return True
        if text.startswith(a + " ") or text.endswith(" " + a):
            return True
        if f" {a} " in f" {text} ":
            return True
    return False


def is_null_token(value: object, null_tokens: list[str]) -> bool:
    """True when the cell means 'no value' (blank, dash, NIL, shut-in, ...)."""
    if value is None:
        return True
    text = clean(value).lower()
    return text in null_tokens


def to_decimal(value: object, *, field: str = "value") -> Decimal:
    """Coerce a cell to :class:`Decimal`, or raise :class:`ValueError`.

    Handles ``1,234.5``, ``1 234,5`` is *not* guessed at (ambiguous), trailing
    units like ``12.5 m3``, and Excel's native numeric types.
    """
    if isinstance(value, bool):
        raise ValueError(f"{field}: boolean {value!r} is not a quantity")
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        # str() on a float gives the shortest repr that round-trips, which is
        # what the human saw in Excel.
        return Decimal(str(value))

    text = clean(value)
    if not text:
        raise ValueError(f"{field}: empty")

    unit_match = _TRAILING_UNIT.match(text)
    if unit_match:
        text = unit_match.group(1)

    text = _NUM_CLEAN.sub("", text)
    if text.count(".") > 1:
        raise ValueError(f"{field}: {value!r} has more than one decimal point")
    try:
        return Decimal(text)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{field}: {value!r} is not a number") from exc


def format_quantity(value: Decimal, decimals: int) -> str:
    """Render a quantity the way SAP expects it typed into an input field."""
    quantised = value.quantize(Decimal(1).scaleb(-decimals)) if decimals >= 0 else value
    text = format(quantised, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


_DATE_FORMATS_DAYFIRST = (
    "%d.%m.%Y",
    "%d/%m/%Y",
    "%d-%m-%Y",
    "%d.%m.%y",
    "%d/%m/%y",
    "%d-%m-%y",
    "%d-%b-%Y",
    "%d %b %Y",
    "%d-%B-%Y",
    "%d %B %Y",
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%Y%m%d",
)

_DATE_FORMATS_MONTHFIRST = (
    "%m/%d/%Y",
    "%m-%d-%Y",
    "%m/%d/%y",
    "%m-%d-%y",
    "%b %d, %Y",
    "%b %d %Y",
    "%B %d, %Y",
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%Y%m%d",
)

_DATE_IN_TEXT = re.compile(
    r"(\d{1,4}[.\-/]\d{1,2}[.\-/]\d{2,4})"
    r"|(\d{1,2}[ \-][A-Za-z]{3,9}[ \-]\d{2,4})"
    r"|([A-Za-z]{3,9} \d{1,2},? \d{4})"
)


def parse_date(value: object, *, dayfirst: bool = True) -> _dt.date | None:
    """Best-effort date parse of a cell or a label like ``Date: 27.08.2026``."""
    if value is None:
        return None
    if isinstance(value, _dt.datetime):
        return value.date()
    if isinstance(value, _dt.date):
        return value

    text = clean(value)
    if not text:
        return None

    formats = _DATE_FORMATS_DAYFIRST if dayfirst else _DATE_FORMATS_MONTHFIRST

    candidates = [text]
    match = _DATE_IN_TEXT.search(text)
    if match:
        candidates.append(match.group(0))

    for candidate in candidates:
        candidate = candidate.strip().strip(":,")
        for fmt in formats:
            try:
                return _dt.datetime.strptime(candidate, fmt).date()
            except ValueError:
                continue
    return None


def strip_date_label(text: str, labels: list[str]) -> str:
    """Remove a leading ``Date:``-style label so the remainder can be parsed."""
    cleaned = clean(text)
    lowered = cleaned.lower()
    for label in sorted(labels, key=len, reverse=True):
        lab = label.lower().strip()
        if lowered.startswith(lab):
            return cleaned[len(lab):].lstrip(" :\t-").strip()
    return cleaned


def normalise_well(name: object, *, pattern: str = "", replacement: str = "") -> str:
    """Canonical form of a well identifier for matching against the master list."""
    text = clean(name).upper()
    if pattern:
        text = re.sub(pattern, replacement, text, flags=re.IGNORECASE)
    return _WS.sub(" ", text).strip()


def well_key(name: object) -> str:
    """Loose key used for fuzzy master-list lookups (ignores spaces and dashes)."""
    return _NON_ALNUM.sub("", clean(name).lower())


def truncate(text: str, limit: int = 200) -> str:
    text = clean(text)
    return text if len(text) <= limit else text[: limit - 1] + "…"
