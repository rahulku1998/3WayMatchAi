"""The discover command: read the live screen, draft a field map from it."""

from __future__ import annotations

import yaml

from sap_dpr_agent.sap.discovery import build_field_map_skeleton, dump_screen, write_dump
from sap_dpr_agent.sap.fake import FakeElement, FakeSapGui, build_fake_session
from sap_dpr_agent.sap.session import SapSession


def screen_with_fields() -> SapSession:
    gui = FakeSapGui(table_id="wnd[0]/usr/tblZDPRTC")
    window = gui.elements["wnd[0]"]
    window.type = "GuiMainWindow"

    date_field = FakeElement(
        id="wnd[0]/usr/ctxtP_BUDAT",
        type="GuiCTextField",
        tooltip="Production date",
        gui=gui,
    )
    plant_field = FakeElement(
        id="wnd[0]/usr/ctxtP_WERKS", type="GuiCTextField", tooltip="Plant", gui=gui
    )
    gui.elements[date_field.id] = date_field
    gui.elements[plant_field.id] = plant_field
    window.children = [date_field, plant_field, gui.elements["wnd[0]/usr/tblZDPRTC"]]
    return SapSession(build_fake_session(gui))


def test_dump_lists_the_scriptable_elements():
    dump = dump_screen(screen_with_fields())
    ids = [e.id for e in dump.elements]
    assert "wnd[0]/usr/ctxtP_BUDAT" in ids
    assert "wnd[0]/usr/tblZDPRTC" in ids
    text = dump.text(inputs_only=True)
    assert "GuiCTextField" in text
    assert "Production date" in text


def test_a_table_control_is_reported_as_a_table():
    dump = dump_screen(screen_with_fields())
    assert [t.id for t in dump.tables] == ["wnd[0]/usr/tblZDPRTC"]
    assert dump.tables[0].kind == "table_control"


def test_the_generated_field_map_is_valid_yaml_and_names_the_transaction():
    dump = dump_screen(screen_with_fields())
    skeleton = build_field_map_skeleton(dump, "JPRA_DPR")
    parsed = yaml.safe_load(skeleton)

    assert parsed["transaction"]["code"] == "JPRA_DPR"
    assert parsed["transaction"]["entry"]["id"] == "wnd[0]/usr/tblZDPRTC"
    assert parsed["transaction"]["save_steps"][0]["vkey"] == 11
    assert parsed["transaction"]["success_patterns"]


def test_write_dump_produces_both_files(tmp_path):
    dump = dump_screen(screen_with_fields())
    text_path, yaml_path = write_dump(dump, tmp_path / "out", transaction="JPRA_DPR")
    assert text_path.exists() and yaml_path.exists()
    assert yaml.safe_load(yaml_path.read_text())["transaction"]["code"] == "JPRA_DPR"


def test_a_screen_without_a_grid_suggests_the_per_well_loop():
    gui = FakeSapGui(table_id="wnd[0]/usr/tblNONE")
    gui.elements["wnd[0]"].children = []
    del gui.elements["wnd[0]/usr/tblNONE"]
    dump = dump_screen(SapSession(build_fake_session(gui)))
    skeleton = build_field_map_skeleton(dump, "JPRA_DPR")
    assert "field_loop" in skeleton
    assert yaml.safe_load(skeleton)["transaction"]["entry"]["type"] == "field_loop"
