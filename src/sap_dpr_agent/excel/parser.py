"""Understand a DPR workbook: find the table, read the wells, check the totals.

The workbook is written by people, so nothing about its shape is assumed. The
parser locates the header row by scoring every candidate row against the column
aliases in the config, reads until the table visibly ends, and then re-checks
its own work against the report's own TOTAL row before anything is handed to
SAP.
"""

from __future__ import annotations

import datetime as _dt
import logging
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from ..config import ExcelConfig
from ..errors import ParseError, ValidationError
from ..models import DprDocument, WellProduction
from ..util.text import (
    clean,
    header_matches,
    is_null_token,
    norm_header,
    parse_date,
    strip_date_label,
    to_decimal,
)
from .loader import Matrix, load_sheets

log = logging.getLogger(__name__)


@dataclass
class ParseTrace:
    """A record of how the parser interpreted the file -- shown by `validate`."""

    sheet: str = ""
    sheet_scores: dict[str, int] = field(default_factory=dict)
    header_row: int = 0
    header_cells: list[str] = field(default_factory=list)
    columns: dict[str, int] = field(default_factory=dict)
    date_source: str = ""
    first_data_row: int = 0
    last_data_row: int = 0
    stop_reason: str = ""
    totals_row: int | None = None
    skipped_rows: list[str] = field(default_factory=list)

    def describe(self) -> str:
        cols = ", ".join(f"{k}=col{v + 1}" for k, v in sorted(self.columns.items(), key=lambda kv: kv[1]))
        lines = [
            f"sheet          : {self.sheet!r}",
            f"header row     : {self.header_row + 1}",
            f"columns        : {cols}",
            f"data rows      : {self.first_data_row + 1}..{self.last_data_row + 1}",
            f"stopped because: {self.stop_reason}",
            f"production date: {self.date_source}",
        ]
        if self.totals_row is not None:
            lines.append(f"totals row     : {self.totals_row + 1}")
        if self.skipped_rows:
            lines.append("skipped        :")
            lines.extend(f"  - {s}" for s in self.skipped_rows)
        return "\n".join(lines)


# --------------------------------------------------------------------------- #
# header / sheet detection
# --------------------------------------------------------------------------- #

_WELL_SCORE = 10
_MEASURE_SCORE = 5
_REMARKS_SCORE = 1


def _score_row(row: list[Any], cfg: ExcelConfig) -> tuple[int, dict[str, int]]:
    """Score one row as a header candidate and return the columns it would give."""
    columns: dict[str, int] = {}
    score = 0

    for idx, cell in enumerate(row):
        if not clean(cell):
            continue
        if "well" not in columns and header_matches(cell, cfg.well_aliases):
            columns["well"] = idx
            score += _WELL_SCORE
            continue
        for measure in cfg.measures:
            if measure.name in columns:
                continue
            if header_matches(cell, measure.aliases):
                columns[measure.name] = idx
                score += _MEASURE_SCORE
                break
        else:
            if "remarks" not in columns and header_matches(cell, cfg.remarks_aliases):
                columns["remarks"] = idx
                score += _REMARKS_SCORE

    if "well" not in columns:
        return 0, {}
    if not any(m.name in columns for m in cfg.measures):
        return 0, {}
    return score, columns


def _find_header(rows: Matrix, cfg: ExcelConfig) -> tuple[int, dict[str, int], int]:
    """Return ``(row_index, columns, score)`` for the best header candidate."""
    best = (-1, {}, 0)  # type: tuple[int, dict[str, int], int]
    limit = min(len(rows), cfg.header_scan_rows)
    for r in range(limit):
        score, columns = _score_row(rows[r], cfg)
        if score > best[2]:
            best = (r, columns, score)
    return best


def _select_sheet(
    sheets: dict[str, Matrix], cfg: ExcelConfig
) -> tuple[str, Matrix, int, dict[str, int], dict[str, int]]:
    """Pick the sheet holding the production table."""
    scores: dict[str, int] = {}
    best_name = ""
    best_rows: Matrix = []
    best_header = -1
    best_cols: dict[str, int] = {}
    best_score = 0

    if cfg.sheet:
        wanted = cfg.sheet.strip().lower()
        for name, rows in sheets.items():
            if name.strip().lower() == wanted:
                header, cols, score = _find_header(rows, cfg)
                scores[name] = score
                if header < 0:
                    raise ParseError(
                        f"sheet {name!r} was selected by config but no header row was "
                        f"found in its first {cfg.header_scan_rows} rows. Check "
                        "excel.well_aliases and excel.measures against the real headings."
                    )
                return name, rows, header, cols, scores
        raise ParseError(
            f"configured sheet {cfg.sheet!r} not found. Sheets in the file: "
            f"{sorted(sheets)}"
        )

    for name, rows in sheets.items():
        header, cols, score = _find_header(rows, cfg)
        scores[name] = score
        if score > best_score:
            best_name, best_rows, best_header, best_cols, best_score = (
                name,
                rows,
                header,
                cols,
                score,
            )

    if best_score == 0:
        raise ParseError(
            "no production table found in any sheet. The parser looks for a row "
            f"containing a well column ({cfg.well_aliases[:3]}...) and at least one "
            f"measure column ({[m.name for m in cfg.measures]}). "
            f"Sheets inspected: {sorted(sheets)}"
        )
    return best_name, best_rows, best_header, best_cols, scores


# --------------------------------------------------------------------------- #
# production date
# --------------------------------------------------------------------------- #


def _cell_ref_to_index(ref: str) -> tuple[int, int]:
    """``"B3"`` -> ``(row=2, col=1)``."""
    ref = ref.strip().upper()
    letters = "".join(ch for ch in ref if ch.isalpha())
    digits = "".join(ch for ch in ref if ch.isdigit())
    if not letters or not digits:
        raise ParseError(f"excel.date_cell: {ref!r} is not a cell reference like 'B3'")
    col = 0
    for ch in letters:
        col = col * 26 + (ord(ch) - ord("A") + 1)
    return int(digits) - 1, col - 1


def _get(rows: Matrix, r: int, c: int) -> Any:
    if 0 <= r < len(rows) and 0 <= c < len(rows[r]):
        return rows[r][c]
    return None


def _find_production_date(
    rows: Matrix, cfg: ExcelConfig, header_row: int
) -> tuple[_dt.date | None, str]:
    """Locate the production date in the report header block."""
    if cfg.date_cell:
        r, c = _cell_ref_to_index(cfg.date_cell)
        value = _get(rows, r, c)
        parsed = parse_date(strip_date_label(clean(value), cfg.date_label_aliases), dayfirst=cfg.dayfirst)
        if parsed is None:
            raise ParseError(
                f"excel.date_cell {cfg.date_cell} contains {value!r}, which is not a date"
            )
        return parsed, f"cell {cfg.date_cell} ({value!r})"

    limit = min(len(rows), max(header_row + 2, cfg.header_scan_rows))

    # 1. a labelled cell: "Date: 27.08.2026", or "Date" with the value beside/below it
    for r in range(limit):
        for c in range(len(rows[r])):
            cell = rows[r][c]
            text = clean(cell)
            if not text or not header_matches(cell, cfg.date_label_aliases):
                continue
            remainder = strip_date_label(text, cfg.date_label_aliases)
            if remainder:
                parsed = parse_date(remainder, dayfirst=cfg.dayfirst)
                if parsed:
                    return parsed, f"label in row {r + 1} col {c + 1} ({text!r})"
            for dr, dc in ((0, 1), (0, 2), (1, 0), (0, 3)):
                neighbour = _get(rows, r + dr, c + dc)
                parsed = parse_date(neighbour, dayfirst=cfg.dayfirst)
                if parsed:
                    return (
                        parsed,
                        f"label {text!r} at row {r + 1} col {c + 1}, value at "
                        f"row {r + dr + 1} col {c + dc + 1} ({neighbour!r})",
                    )

    # 2. any parseable date above the table
    for r in range(min(limit, header_row if header_row > 0 else limit)):
        for c in range(len(rows[r])):
            cell = rows[r][c]
            if isinstance(cell, (_dt.date, _dt.datetime)):
                return parse_date(cell), f"date cell at row {r + 1} col {c + 1}"
            parsed = parse_date(cell, dayfirst=cfg.dayfirst)
            if parsed and clean(cell):
                return parsed, f"date-like text at row {r + 1} col {c + 1} ({clean(cell)!r})"

    return None, "not found in workbook"


# --------------------------------------------------------------------------- #
# table body
# --------------------------------------------------------------------------- #


def _is_blank_row(row: list[Any]) -> bool:
    return all(not clean(cell) for cell in row)


def _is_stop_row(well_text: str, cfg: ExcelConfig) -> bool:
    normalised = norm_header(well_text)
    return any(p.search(normalised) or p.search(well_text) for p in cfg.stop_row_patterns)


def _read_measures(
    row: list[Any], columns: dict[str, int], cfg: ExcelConfig, row_no: int
) -> tuple[dict[str, Decimal], list[str]]:
    """Coerce every configured measure out of one spreadsheet row."""
    values: dict[str, Decimal] = {}
    problems: list[str] = []

    for measure in cfg.measures:
        idx = columns.get(measure.name)
        if idx is None:
            if measure.required:
                problems.append(f"column for {measure.name!r} not found in the header")
            continue
        raw = _get([row], 0, idx)
        if is_null_token(raw, cfg.null_tokens):
            if measure.blank_as_zero:
                values[measure.name] = Decimal("0")
            elif measure.required:
                problems.append(f"row {row_no}: {measure.name} is blank and has no default")
            continue
        try:
            value = to_decimal(raw, field=f"row {row_no} {measure.name}")
        except ValueError as exc:
            problems.append(str(exc))
            continue
        if measure.min_value is not None and value < Decimal(str(measure.min_value)):
            problems.append(
                f"row {row_no}: {measure.name}={value} is below the configured "
                f"minimum {measure.min_value}"
            )
            continue
        if measure.max_value is not None and value > Decimal(str(measure.max_value)):
            problems.append(
                f"row {row_no}: {measure.name}={value} exceeds the configured "
                f"maximum {measure.max_value} -- looks like a typo or a unit mismatch"
            )
            continue
        values[measure.name] = value

    return values, problems


def _read_totals_row(
    row: list[Any], columns: dict[str, int], cfg: ExcelConfig
) -> dict[str, Decimal]:
    """Read the report's own TOTAL row.

    A blank cell here means "this column is not totalled", which is different
    from a stated zero -- treating it as zero would raise a false mismatch on
    every report that only totals the volume columns.
    """
    totals: dict[str, Decimal] = {}
    for measure in cfg.measures:
        idx = columns.get(measure.name)
        if idx is None:
            continue
        raw = _get([row], 0, idx)
        if is_null_token(raw, cfg.null_tokens):
            continue
        try:
            totals[measure.name] = to_decimal(raw, field=f"total {measure.name}")
        except ValueError:
            log.debug("totals row value for %s is not a number: %r", measure.name, raw)
    return totals


def parse_workbook(
    path: Path,
    cfg: ExcelConfig,
    *,
    fallback_date: _dt.date | None = None,
    trace: ParseTrace | None = None,
) -> DprDocument:
    """Parse a DPR workbook into a :class:`DprDocument`.

    Raises :class:`ParseError` when the file cannot be understood and
    :class:`ValidationError` when it is understood but the numbers do not hold
    together.
    """
    trace = trace if trace is not None else ParseTrace()

    sheets = load_sheets(path)
    sheet_name, rows, header_row, columns, scores = _select_sheet(sheets, cfg)
    trace.sheet = sheet_name
    trace.sheet_scores = scores
    trace.header_row = header_row
    trace.columns = dict(columns)
    trace.header_cells = [clean(c) for c in rows[header_row]]

    missing_required = [
        m.name for m in cfg.measures if m.required and m.name not in columns
    ]
    if missing_required:
        raise ParseError(
            f"sheet {sheet_name!r} row {header_row + 1} is the best header match but "
            f"these required measures have no column: {missing_required}. "
            f"Headers found: {[h for h in trace.header_cells if h]}"
        )

    production_date, date_source = _find_production_date(rows, cfg, header_row)
    trace.date_source = date_source
    if production_date is None:
        if fallback_date is None:
            raise ParseError(
                "could not determine the production date from the workbook and no "
                "fallback was supplied. Set excel.date_cell to the cell holding it."
            )
        production_date = fallback_date
        trace.date_source = f"fallback ({fallback_date:%Y-%m-%d}) -- not found in workbook"
        log.warning("production date not found in workbook; using %s", fallback_date)

    well_col = columns["well"]
    remarks_col = columns.get("remarks")

    entries: list[WellProduction] = []
    problems: list[str] = []
    totals_in_file: dict[str, Decimal] = {}
    blank_streak = 0
    stop_reason = "reached end of sheet"
    first_data_row = header_row + 1
    last_data_row = header_row

    for r in range(header_row + 1, len(rows)):
        row = rows[r]
        row_no = r + 1

        if _is_blank_row(row):
            blank_streak += 1
            if blank_streak >= cfg.blank_rows_end_table:
                stop_reason = f"{blank_streak} consecutive blank rows at row {row_no}"
                break
            continue
        blank_streak = 0

        well_text = clean(_get(rows, r, well_col))

        if _is_stop_row(well_text, cfg):
            totals_in_file = _read_totals_row(row, columns, cfg)
            trace.totals_row = r
            stop_reason = f"totals row {row_no} ({well_text!r})"
            break

        if not well_text:
            if any(clean(_get(rows, r, columns[m.name])) for m in cfg.measures if m.name in columns):
                trace.skipped_rows.append(
                    f"row {row_no}: has production figures but no well name"
                )
                problems.append(f"row {row_no}: production figures with a blank well name")
            continue

        values, row_problems = _read_measures(row, columns, cfg, row_no)
        problems.extend(row_problems)
        if row_problems:
            continue

        entries.append(
            WellProduction(
                well=well_text,
                sap_well="",  # filled in by the well-master mapping stage
                measures=values,
                remarks=clean(_get(rows, r, remarks_col)) if remarks_col is not None else "",
                source_row=row_no,
            )
        )
        last_data_row = r
        if len(entries) > cfg.max_wells:
            raise ParseError(
                f"more than excel.max_wells ({cfg.max_wells}) rows read from "
                f"{sheet_name!r} -- the table end was probably not detected. "
                "Add a stop_row_patterns entry or set excel.max_wells higher."
            )

    trace.first_data_row = first_data_row
    trace.last_data_row = last_data_row
    trace.stop_reason = stop_reason

    if problems:
        raise ValidationError(
            "the workbook could not be read cleanly:\n  - " + "\n  - ".join(problems)
        )
    if not entries:
        raise ParseError(
            f"no well rows found under the header at {sheet_name!r} row {header_row + 1}"
        )

    document = DprDocument(
        production_date=production_date,
        rows=entries,
        sheet_name=sheet_name,
        header_row=header_row + 1,
        totals_in_file=totals_in_file,
    )

    if cfg.verify_totals and totals_in_file:
        document.warnings.extend(_check_totals(document, cfg))

    log.info("parsed %s", document.describe())
    return document


def _check_totals(document: DprDocument, cfg: ExcelConfig) -> list[str]:
    """Cross-check the parsed rows against the report's own TOTAL row.

    A mismatch means rows were missed or double-counted, which is exactly the
    failure mode that would otherwise be posted to SAP unnoticed.
    """
    warnings: list[str] = []
    computed = document.totals()
    tolerance = Decimal(str(cfg.totals_tolerance))

    for measure, stated in document.totals_in_file.items():
        mine = computed.get(measure, Decimal("0"))
        delta = abs(mine - stated)
        if delta > tolerance:
            warnings.append(
                f"totals mismatch for {measure}: workbook says {stated}, the "
                f"{len(document.rows)} parsed rows sum to {mine} (difference {delta}). "
                "Rows may have been missed or the table end mis-detected."
            )
    if not warnings and document.totals_in_file:
        log.info(
            "totals cross-check passed for %s",
            ", ".join(sorted(document.totals_in_file)),
        )
    return warnings
