"""Well-master mapping: unknown wells, duplicates, inactive wells, zero rows."""

from __future__ import annotations

import datetime as _dt
from decimal import Decimal

import pytest

from sap_dpr_agent.errors import ConfigError, WellMappingError
from sap_dpr_agent.models import DprDocument, RowStatus, WellProduction
from sap_dpr_agent.wells import WellMaster, apply_well_master, load_well_master

from helpers import write_well_master


def make_doc(*wells: tuple[str, float]) -> DprDocument:
    return DprDocument(
        production_date=_dt.date(2026, 8, 27),
        rows=[
            WellProduction(
                well=name,
                sap_well="",
                measures={"oil": Decimal(str(oil))},
                source_row=i + 5,
            )
            for i, (name, oil) in enumerate(wells)
        ],
    )


def test_csv_master_round_trip(tmp_path):
    path = write_well_master(tmp_path / "wm.csv")
    master = WellMaster.load(path)
    assert len(master) == 5
    assert master.lookup("W-101") == "WELL0000000101"


def test_lookup_is_tolerant_of_spacing_and_case(tmp_path):
    master = WellMaster.load(write_well_master(tmp_path / "wm.csv"))
    assert master.lookup("w-101") == "WELL0000000101"
    assert master.lookup(" W 101 ") == "WELL0000000101"
    assert master.lookup("W101") == "WELL0000000101"
    assert master.lookup("W-999") is None


def test_yaml_master_with_inactive_wells(tmp_path):
    path = tmp_path / "wm.yaml"
    path.write_text(
        "wells:\n"
        "  W-101: WELL101\n"
        "  W-102:\n"
        "    sap_well: WELL102\n"
        "    active: false\n",
        encoding="utf-8",
    )
    master = WellMaster.load(path)
    assert master.lookup("W-102") == "WELL102"
    assert master.is_inactive("W-102")
    assert not master.is_inactive("W-101")


def test_unknown_well_fails_loudly(config):
    doc = make_doc(("W-101", 1.0), ("W-XXX", 2.0))
    master = load_well_master(config.wells)
    with pytest.raises(WellMappingError, match="W-XXX"):
        apply_well_master(doc, master, config.wells)


def test_unknown_well_can_be_skipped(config):
    config.wells.on_unknown = "skip"
    doc = make_doc(("W-101", 1.0), ("W-XXX", 2.0))
    result = apply_well_master(doc, load_well_master(config.wells), config.wells)
    assert [r.sap_well for r in result.rows] == ["WELL0000000101"]
    assert any("W-XXX" in w for w in result.warnings)


def test_passthrough_sends_the_report_name(config):
    config.wells.on_unknown = "passthrough"
    doc = make_doc(("W-XXX", 2.0))
    result = apply_well_master(doc, load_well_master(config.wells), config.wells)
    assert result.rows[0].sap_well == "W-XXX"


def test_duplicate_wells_fail_by_default(config):
    doc = make_doc(("W-101", 1.0), ("W 101", 2.0))
    with pytest.raises(WellMappingError, match="both map to SAP well"):
        apply_well_master(doc, load_well_master(config.wells), config.wells)


def test_duplicate_wells_can_be_summed(config):
    config.wells.on_duplicate = "sum"
    doc = make_doc(("W-101", 1.5), ("W 101", 2.5))
    result = apply_well_master(doc, load_well_master(config.wells), config.wells)
    assert len(result.rows) == 1
    assert result.rows[0].measures["oil"] == Decimal("4.0")


def test_duplicate_wells_can_keep_the_first(config):
    config.wells.on_duplicate = "first"
    doc = make_doc(("W-101", 1.5), ("W 101", 2.5))
    result = apply_well_master(doc, load_well_master(config.wells), config.wells)
    assert len(result.rows) == 1
    assert result.rows[0].measures["oil"] == Decimal("1.5")


def test_zero_rows_can_be_skipped(config):
    config.wells.skip_zero_rows = True
    doc = make_doc(("W-101", 0.0), ("W-102", 3.0))
    result = apply_well_master(doc, load_well_master(config.wells), config.wells)
    assert [r.sap_well for r in result.rows] == ["WELL0000000102"]


def test_inactive_wells_are_dropped(config, tmp_path):
    path = tmp_path / "wm2.csv"
    path.write_text(
        "excel_well,sap_well,active\nW-101,WELL101,1\nW-102,WELL102,0\n", encoding="utf-8"
    )
    config.wells.master_file = path
    doc = make_doc(("W-101", 1.0), ("W-102", 2.0))
    result = apply_well_master(doc, load_well_master(config.wells), config.wells)
    assert [r.sap_well for r in result.rows] == ["WELL101"]
    assert doc.rows[0].status is RowStatus.PENDING


def test_everything_skipped_is_an_error(config):
    config.wells.on_unknown = "skip"
    doc = make_doc(("W-AAA", 1.0), ("W-BBB", 2.0))
    with pytest.raises(WellMappingError, match="no wells left"):
        apply_well_master(doc, load_well_master(config.wells), config.wells)


def test_missing_master_file_without_passthrough_is_a_config_error(config, tmp_path):
    config.wells.master_file = None
    with pytest.raises(ConfigError, match="every well would be unknown"):
        load_well_master(config.wells)


def test_normalisation_regex_is_applied_before_lookup(config, tmp_path):
    path = tmp_path / "wm3.csv"
    path.write_text("excel_well,sap_well\nW-101,WELL101\n", encoding="utf-8")
    config.wells.master_file = path
    config.wells.normalise_regex = r"^WELL[ -]?"
    config.wells.normalise_replacement = "W-"
    doc = make_doc(("WELL 101", 1.0))
    result = apply_well_master(doc, load_well_master(config.wells), config.wells)
    assert result.rows[0].sap_well == "WELL101"
