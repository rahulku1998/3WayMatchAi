"""The shipped example configuration must actually be valid."""

from __future__ import annotations

import shutil
from pathlib import Path

import yaml

from sap_dpr_agent.config import load_config
from sap_dpr_agent.wells import load_well_master

REPO = Path(__file__).resolve().parents[1]
CONFIG_DIR = REPO / "config"


def test_the_example_files_exist():
    assert (CONFIG_DIR / "config.example.yaml").exists()
    assert (CONFIG_DIR / "field_map.example.yaml").exists()
    assert (CONFIG_DIR / "well_master.example.csv").exists()


def test_the_example_config_and_field_map_load_together(tmp_path, monkeypatch):
    monkeypatch.setenv("SAP_USER", "DPRBOT")
    for source, target in (
        ("config.example.yaml", "config.yaml"),
        ("field_map.example.yaml", "field_map.yaml"),
        ("well_master.example.csv", "well_master.csv"),
    ):
        shutil.copy(CONFIG_DIR / source, tmp_path / target)

    cfg = load_config(tmp_path / "config.yaml")

    assert cfg.sap.transaction.code == "JPRA_DPR"
    assert cfg.sap.connection.user == "DPRBOT"
    assert cfg.run.dry_run is True, "the shipped example must default to dry run"
    assert cfg.sap.transaction.entry.type == "table_control"
    assert set(cfg.sap.transaction.entry.columns) == {"well", "oil", "gas", "water", "hours"}
    assert cfg.ledger.resubmit_policy == "block"


def test_the_example_well_master_loads(tmp_path):
    shutil.copy(CONFIG_DIR / "well_master.example.csv", tmp_path / "wm.csv")
    from sap_dpr_agent.config import WellsConfig

    cfg = WellsConfig(master_file=tmp_path / "wm.csv")
    master = load_well_master(cfg)
    assert master.lookup("W-101") == "WELL0000000101"
    assert master.is_inactive("SOUTH-07")


def test_the_example_field_map_answers_the_common_dialogs():
    data = yaml.safe_load((CONFIG_DIR / "field_map.example.yaml").read_text())
    popups = data["transaction"]["popups"]
    assert any(p.get("treat_as_error") for p in popups), (
        "the example must show how to mark an error dialog, so nobody scripts a "
        "blind click past a real SAP error"
    )
