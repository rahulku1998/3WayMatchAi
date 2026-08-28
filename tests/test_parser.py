"""Reading the workbook: header detection, coercion, dates, totals cross-check."""

from __future__ import annotations

import datetime as _dt
from decimal import Decimal

import pytest
from openpyxl import Workbook

from sap_dpr_agent.errors import ParseError, ValidationError
from sap_dpr_agent.excel.parser import ParseTrace, parse_workbook

from helpers import write_dpr_workbook


def test_parses_a_normal_report(config, workbook):
    trace = ParseTrace()
    doc = parse_workbook(workbook, config.excel, trace=trace)

    assert doc.production_date == _dt.date(2026, 8, 27)
    assert [r.well for r in doc.rows] == ["W-101", "W-102", "W-103", "W-104", "NORTH-01"]
    assert doc.rows[0].measures["oil"] == Decimal("12.5")
    assert doc.rows[0].measures["gas"] == Decimal("3400")
    assert doc.rows[1].is_zero()
    assert doc.rows[0].remarks == "flowing"
    assert trace.sheet == "DPR"
    assert trace.columns["well"] == 1  # zero-based: column B
    assert not doc.warnings


def test_stops_at_the_totals_row_and_ignores_the_trailing_note(config, tmp_path):
    path = write_dpr_workbook(tmp_path / "d.xlsx", trailing_note=True)
    doc = parse_workbook(path, config.excel)
    assert len(doc.rows) == 5
    assert "provisional" not in " ".join(r.well for r in doc.rows)


def test_totals_mismatch_is_reported_not_silently_accepted(config, tmp_path):
    # The workbook's own TOTAL disagrees with the rows: the agent must say so.
    path = write_dpr_workbook(
        tmp_path / "bad_totals.xlsx", totals_override=(999.0, 1.0, 1.0)
    )
    doc = parse_workbook(path, config.excel)
    assert any("totals mismatch for oil" in w for w in doc.warnings)


def test_finds_the_header_wherever_it_sits(config, tmp_path):
    path = write_dpr_workbook(tmp_path / "deep.xlsx", preamble_rows=9)
    trace = ParseTrace()
    doc = parse_workbook(path, config.excel, trace=trace)
    assert trace.header_row == 10  # zero-based
    assert len(doc.rows) == 5


def test_picks_the_sheet_that_holds_the_table(config, tmp_path):
    path = write_dpr_workbook(tmp_path / "multi.xlsx", extra_sheet=True)
    trace = ParseTrace()
    parse_workbook(path, config.excel, trace=trace)
    assert trace.sheet == "DPR"
    assert trace.sheet_scores["Cover"] == 0


def test_reads_a_text_date(config, tmp_path):
    path = write_dpr_workbook(
        tmp_path / "textdate.xlsx",
        production_date=_dt.date(2026, 3, 4),
        date_as_text=True,
        date_label="Production Date",
    )
    doc = parse_workbook(path, config.excel)
    assert doc.production_date == _dt.date(2026, 3, 4)  # dayfirst


def test_falls_back_to_the_supplied_date_when_the_file_has_none(config, tmp_path):
    wb = Workbook()
    ws = wb.active
    ws.append(["Well No", "Oil", "Gas"])
    ws.append(["W-101", 1, 2])
    path = tmp_path / "nodate.xlsx"
    wb.save(path)

    trace = ParseTrace()
    doc = parse_workbook(
        path, config.excel, fallback_date=_dt.date(2026, 1, 5), trace=trace
    )
    assert doc.production_date == _dt.date(2026, 1, 5)
    assert "fallback" in trace.date_source


def test_missing_date_without_fallback_is_an_error(config, tmp_path):
    wb = Workbook()
    ws = wb.active
    ws.append(["Well No", "Oil", "Gas"])
    ws.append(["W-101", 1, 2])
    path = tmp_path / "nodate.xlsx"
    wb.save(path)
    with pytest.raises(ParseError, match="production date"):
        parse_workbook(path, config.excel)


def test_non_numeric_production_is_rejected_with_the_row_number(config, tmp_path):
    rows = [("W-101", "twelve", 3400, 2.1, 24)]
    path = write_dpr_workbook(tmp_path / "junk.xlsx", rows=rows, include_totals=False)
    with pytest.raises(ValidationError, match=r"row 5 oil"):
        parse_workbook(path, config.excel)


def test_value_over_the_configured_maximum_is_rejected(config, tmp_path):
    # 240 hours in a day is a typo, and typos must not reach SAP.
    rows = [("W-101", 12.0, 3400, 2.1, 240)]
    path = write_dpr_workbook(tmp_path / "hours.xlsx", rows=rows, include_totals=False)
    with pytest.raises(ValidationError, match="exceeds the configured maximum"):
        parse_workbook(path, config.excel)


def test_negative_production_is_rejected(config, tmp_path):
    rows = [("W-101", -5.0, 3400, 2.1, 24)]
    path = write_dpr_workbook(tmp_path / "neg.xlsx", rows=rows, include_totals=False)
    with pytest.raises(ValidationError, match="below the configured minimum"):
        parse_workbook(path, config.excel)


def test_null_tokens_become_zero(config, tmp_path):
    rows = [("W-101", "NIL", "-", "", 24)]
    path = write_dpr_workbook(tmp_path / "nulls.xlsx", rows=rows, include_totals=False)
    doc = parse_workbook(path, config.excel)
    assert doc.rows[0].measures["oil"] == Decimal("0")
    assert doc.rows[0].measures["gas"] == Decimal("0")


def test_no_table_at_all_names_the_sheets_it_looked_at(config, tmp_path):
    wb = Workbook()
    wb.active.append(["nothing", "useful", "here"])
    path = tmp_path / "empty.xlsx"
    wb.save(path)
    with pytest.raises(ParseError, match="no production table found"):
        parse_workbook(path, config.excel)


def test_a_row_with_figures_but_no_well_name_is_an_error(config, tmp_path):
    rows = [("W-101", 1.0, 2.0, 3.0, 4), ("", 9.0, 9.0, 9.0, 9)]
    path = write_dpr_workbook(tmp_path / "orphan.xlsx", rows=rows, include_totals=False)
    with pytest.raises(ValidationError, match="blank well name"):
        parse_workbook(path, config.excel)


def test_alternative_header_wording_still_matches(config, tmp_path):
    path = write_dpr_workbook(
        tmp_path / "alt.xlsx",
        headers=("#", "WELLBORE", "OIL PRODUCTION (BBL)", "GAS PRODUCTION", "WATER", "PROD HOURS", "STATUS"),
    )
    doc = parse_workbook(path, config.excel)
    assert len(doc.rows) == 5
    assert doc.rows[0].measures["oil"] == Decimal("12.5")


def test_csv_input_is_supported(config, tmp_path):
    path = tmp_path / "dpr.csv"
    path.write_text(
        "Date,27.08.2026\n"
        "Well No,Oil,Gas,Water,Hours\n"
        "W-101,12.5,3400,2.1,24\n"
        "W-102,0,0,0,0\n",
        encoding="utf-8",
    )
    doc = parse_workbook(path, config.excel)
    assert doc.production_date == _dt.date(2026, 8, 27)
    assert len(doc.rows) == 2
