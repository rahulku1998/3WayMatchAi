"""Normalisation of the messy values that come out of hand-typed spreadsheets."""

from __future__ import annotations

import datetime as _dt
from decimal import Decimal

import pytest

from sap_dpr_agent.util.text import (
    format_quantity,
    header_matches,
    is_null_token,
    norm_header,
    normalise_well,
    parse_date,
    strip_date_label,
    to_decimal,
    well_key,
)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("Oil (m3)", "oil"),
        ("OIL_PRODUCTION", "oil production"),
        ("  Well   No.  ", "well no"),
        ("Gas Prod. (MSCM)", "gas prod"),
        (None, ""),
    ],
)
def test_norm_header(raw, expected):
    assert norm_header(raw) == expected


def test_header_matches_whole_words_only():
    assert header_matches("Oil Production (m3)", ["oil"])
    assert header_matches("OIL", ["oil production", "oil"])
    assert not header_matches("Spoiled", ["oil"])
    assert not header_matches("", ["oil"])


@pytest.mark.parametrize(
    "raw,expected",
    [
        (12.5, "12.5"),
        (0, "0"),
        ("1,234.75", "1234.75"),
        ("  42 ", "42"),
        ("12.5 m3", "12.5"),
        (Decimal("3.140"), "3.140"),
        ("-3", "-3"),
    ],
)
def test_to_decimal(raw, expected):
    assert to_decimal(raw) == Decimal(expected)


@pytest.mark.parametrize("raw", ["abc", "", "1.2.3", True, "12/5"])
def test_to_decimal_rejects_junk(raw):
    with pytest.raises(ValueError):
        to_decimal(raw)


def test_to_decimal_keeps_exact_value():
    # 0.1 + 0.2 style drift must never reach a posted document.
    assert str(to_decimal(0.1)) == "0.1"
    assert to_decimal("1234567.891") == Decimal("1234567.891")


@pytest.mark.parametrize(
    "value,decimals,expected",
    [
        (Decimal("12.5"), 3, "12.5"),
        (Decimal("12.000"), 3, "12"),
        (Decimal("0"), 2, "0"),
        (Decimal("1234.5678"), 2, "1234.57"),
        (Decimal("24"), 2, "24"),
    ],
)
def test_format_quantity(value, decimals, expected):
    assert format_quantity(value, decimals) == expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("27.08.2026", _dt.date(2026, 8, 27)),
        ("27/08/2026", _dt.date(2026, 8, 27)),
        ("2026-08-27", _dt.date(2026, 8, 27)),
        ("27-Aug-2026", _dt.date(2026, 8, 27)),
        ("Date: 27.08.2026", _dt.date(2026, 8, 27)),
        ("DPR for 27-08-2026 (Block A)", _dt.date(2026, 8, 27)),
        (_dt.datetime(2026, 8, 27, 9, 30), _dt.date(2026, 8, 27)),
        ("not a date", None),
        (None, None),
    ],
)
def test_parse_date(raw, expected):
    assert parse_date(raw, dayfirst=True) == expected


def test_parse_date_dayfirst_matters():
    assert parse_date("03/04/2026", dayfirst=True) == _dt.date(2026, 4, 3)
    assert parse_date("03/04/2026", dayfirst=False) == _dt.date(2026, 3, 4)


def test_strip_date_label():
    assert strip_date_label("Production Date : 27.08.2026", ["production date", "date"]) == "27.08.2026"
    assert strip_date_label("27.08.2026", ["date"]) == "27.08.2026"


def test_is_null_token():
    tokens = ["", "-", "nil", "shut in"]
    assert is_null_token(None, tokens)
    assert is_null_token("  NIL ", tokens)
    assert is_null_token("Shut In", tokens)
    assert not is_null_token("0", tokens)


def test_well_normalisation():
    assert normalise_well("  w-101 ") == "W-101"
    assert normalise_well("WELL 101", pattern=r"^WELL[ -]?", replacement="W-") == "W-101"
    assert well_key("W-101") == well_key("w 101") == well_key("W101")
