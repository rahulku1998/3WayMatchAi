"""Turn a workbook file into plain Python matrices, one per sheet."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from ..errors import WorkbookError

log = logging.getLogger(__name__)

Matrix = list[list[Any]]


def load_sheets(path: Path, *, max_rows: int = 20000, max_cols: int = 200) -> dict[str, Matrix]:
    """Read every sheet of ``path`` into a ``{sheet_name: rows}`` mapping.

    Cached formula results are used (``data_only=True``): the agent must submit
    the number the sender saw, not re-evaluate their formulas.
    """
    if not path.exists():
        raise WorkbookError(f"workbook not found: {path}")

    suffix = path.suffix.lower()
    if suffix in {".xlsx", ".xlsm"}:
        return _load_openpyxl(path, max_rows=max_rows, max_cols=max_cols)
    if suffix == ".xls":
        return _load_xls(path, max_rows=max_rows, max_cols=max_cols)
    if suffix == ".csv":
        return _load_csv(path, max_rows=max_rows)
    raise WorkbookError(
        f"unsupported workbook type {suffix!r} ({path.name}). "
        "Expected .xlsx, .xlsm, .xls or .csv."
    )


def _load_openpyxl(path: Path, *, max_rows: int, max_cols: int) -> dict[str, Matrix]:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:  # pragma: no cover - dependency is declared
        raise WorkbookError("openpyxl is required to read .xlsx files") from exc

    try:
        wb = load_workbook(path, data_only=True, read_only=True)
    except Exception as exc:
        raise WorkbookError(f"could not open {path.name}: {exc}") from exc

    sheets: dict[str, Matrix] = {}
    try:
        for ws in wb.worksheets:
            rows: Matrix = []
            for r, row in enumerate(ws.iter_rows(values_only=True)):
                if r >= max_rows:
                    log.warning(
                        "sheet %r truncated at %d rows while reading %s",
                        ws.title,
                        max_rows,
                        path.name,
                    )
                    break
                rows.append(list(row[:max_cols]))
            sheets[ws.title] = rows
    finally:
        wb.close()

    if not sheets:
        raise WorkbookError(f"{path.name} contains no worksheets")
    return sheets


def _load_xls(path: Path, *, max_rows: int, max_cols: int) -> dict[str, Matrix]:
    try:
        import xlrd  # type: ignore[import-not-found]
    except ImportError as exc:
        raise WorkbookError(
            f"{path.name} is a legacy .xls file. Install support with "
            "`pip install xlrd==1.2.0`, or ask the sender for .xlsx."
        ) from exc

    import datetime as _dt

    try:
        book = xlrd.open_workbook(str(path))
    except Exception as exc:
        raise WorkbookError(f"could not open {path.name}: {exc}") from exc

    sheets: dict[str, Matrix] = {}
    for sheet in book.sheets():
        rows: Matrix = []
        for r in range(min(sheet.nrows, max_rows)):
            row: list[Any] = []
            for c in range(min(sheet.ncols, max_cols)):
                cell = sheet.cell(r, c)
                value: Any = cell.value
                if cell.ctype == xlrd.XL_CELL_DATE:
                    parts = xlrd.xldate_as_tuple(cell.value, book.datemode)
                    value = _dt.datetime(*parts)
                elif cell.ctype == xlrd.XL_CELL_EMPTY:
                    value = None
                row.append(value)
            rows.append(row)
        sheets[sheet.name] = rows
    return sheets


def _load_csv(path: Path, *, max_rows: int) -> dict[str, Matrix]:
    import csv

    rows: Matrix = []
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        for r, row in enumerate(csv.reader(fh)):
            if r >= max_rows:
                break
            rows.append(list(row))
    return {path.stem: rows}
