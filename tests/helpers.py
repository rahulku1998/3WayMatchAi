"""Builders for synthetic DPR workbooks, configs, and well masters."""

from __future__ import annotations

import datetime as _dt
from pathlib import Path

from openpyxl import Workbook

DEFAULT_WELLS = [
    ("W-101", 12.5, 3400, 2.1, 24),
    ("W-102", 0, 0, 0, 0),
    ("W-103", 8.25, 1200.5, 0.75, 18),
    ("W-104", 31.0, 9800, 14.6, 24),
    ("NORTH-01", 5.125, 640, 0.2, 12),
]


def write_dpr_workbook(
    path: Path,
    *,
    rows=DEFAULT_WELLS,
    production_date: _dt.date | None = None,
    date_label: str = "Date",
    date_as_text: bool = False,
    include_totals: bool = True,
    totals_override: tuple[float, float, float] | None = None,
    preamble_rows: int = 2,
    sheet_title: str = "DPR",
    headers=("Sl No", "Well No", "Oil (m3)", "Gas (m3)", "Water (m3)", "Hours", "Remarks"),
    trailing_note: bool = True,
    extra_sheet: bool = False,
) -> Path:
    """Write a workbook shaped like a real daily production report."""
    production_date = production_date or _dt.date(2026, 8, 27)
    wb = Workbook()
    ws = wb.active
    ws.title = sheet_title

    if extra_sheet:
        other = wb.create_sheet("Cover", 0)
        other["A1"] = "Daily Production Report"
        other["A3"] = "Prepared by Field Operations"

    ws.cell(row=1, column=1, value="DAILY PRODUCTION REPORT")
    ws.cell(row=2, column=1, value=date_label)
    ws.cell(
        row=2,
        column=2,
        value=production_date.strftime("%d.%m.%Y") if date_as_text else production_date,
    )
    for i in range(preamble_rows - 2):
        ws.cell(row=3 + i, column=1, value=f"Field: BLOCK-{i}")

    header_row = preamble_rows + 2
    for col, name in enumerate(headers, start=1):
        ws.cell(row=header_row, column=col, value=name)

    r = header_row + 1
    for index, (well, oil, gas, water, hours) in enumerate(rows, start=1):
        ws.cell(row=r, column=1, value=index)
        ws.cell(row=r, column=2, value=well)
        ws.cell(row=r, column=3, value=oil)
        ws.cell(row=r, column=4, value=gas)
        ws.cell(row=r, column=5, value=water)
        ws.cell(row=r, column=6, value=hours)
        ws.cell(row=r, column=7, value="flowing" if oil else "shut in")
        r += 1

    if include_totals:
        totals = totals_override or (
            sum(x[1] for x in rows),
            sum(x[2] for x in rows),
            sum(x[3] for x in rows),
        )
        ws.cell(row=r, column=2, value="TOTAL")
        ws.cell(row=r, column=3, value=totals[0])
        ws.cell(row=r, column=4, value=totals[1])
        ws.cell(row=r, column=5, value=totals[2])
        r += 1

    if trailing_note:
        r += 3
        ws.cell(row=r, column=1, value="Note: figures are provisional")

    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path


def base_config_dict(tmp_path: Path, **overrides) -> dict:
    """A complete, valid configuration usable in tests."""
    cfg = {
        "run": {
            "dry_run": False,
            "production_date_offset_days": -1,
            "work_dir": str(tmp_path / "work"),
            "log_dir": str(tmp_path / "log"),
            "screenshot_dir": str(tmp_path / "shots"),
        },
        "mail": {
            "source": "folder",
            "watch_dir": str(tmp_path / "inbox"),
            "folder_path": "Inbox",
            "lookback_hours": 48,
            "subject_patterns": ["dpr", "daily production"],
            "attachment_patterns": [r"\.xlsx?$"],
        },
        "excel": {
            "measures": {
                "oil": {"aliases": ["oil", "oil production"], "required": True, "decimals": 3},
                "gas": {"aliases": ["gas", "gas production"], "required": True, "decimals": 3},
                "water": {"aliases": ["water"], "required": False, "decimals": 3},
                "hours": {"aliases": ["hours", "prod hours"], "required": False, "decimals": 2,
                          "max_value": 24},
            },
            "well_aliases": ["well", "well no", "well name", "wellbore"],
        },
        "wells": {
            "master_file": str(tmp_path / "well_master.csv"),
            "on_unknown": "fail",
        },
        "sap": {
            "connection": {"mode": "attach"},
            "transaction": {
                "code": "JPRA_DPR",
                "selection_steps": [
                    {"action": "set_text", "id": "wnd[0]/usr/ctxtP_BUDAT",
                     "value": "{production_date}"},
                    {"action": "send_vkey", "vkey": 8},
                ],
                "entry": {
                    "type": "table_control",
                    "id": "wnd[0]/usr/tblSAPLZDPRTCTRL",
                    "rows_per_page": 3,
                    "confirm_row_vkey": 0,
                    "columns": {
                        "well": {"element": "ctxtWELL", "column_index": 0},
                        "oil": {"element": "txtOIL", "column_index": 1},
                        "gas": {"element": "txtGAS", "column_index": 2},
                        "water": {"element": "txtWATER", "column_index": 3},
                        "hours": {"element": "txtHRS", "column_index": 4},
                    },
                },
                "save_steps": [{"action": "send_vkey", "vkey": 11}],
                "success_patterns": [r"document \d+ saved", "saved"],
                "document_regex": r"(?P<document>\d{6,})",
                "popups": [
                    {"description": "confirm", "match_title": "^Information$",
                     "press": "wnd[1]/tbar[0]/btn[0]"},
                    {"description": "error", "match_title": "Error", "treat_as_error": True},
                ],
            },
        },
        "ledger": {"path": str(tmp_path / "ledger.sqlite3")},
        "notify": {"enabled": False},
    }
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(cfg.get(key), dict):
            cfg[key].update(value)
        else:
            cfg[key] = value
    return cfg


def write_well_master(path: Path, wells=None) -> Path:
    wells = wells or {
        "W-101": "WELL0000000101",
        "W-102": "WELL0000000102",
        "W-103": "WELL0000000103",
        "W-104": "WELL0000000104",
        "NORTH-01": "WELL0000000201",
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["excel_well,sap_well,active"]
    lines += [f"{k},{v},1" for k, v in wells.items()]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


