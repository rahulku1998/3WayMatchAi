"""The SAP driver, exercised against the in-process fake SAP GUI."""

from __future__ import annotations

import datetime as _dt
from decimal import Decimal

import pytest

from sap_dpr_agent.errors import SubmissionRejectedError, TransactionError
from sap_dpr_agent.models import DprDocument, RowStatus, WellProduction
from sap_dpr_agent.sap.driver import DprTransactionDriver, DriverOptions, render
from sap_dpr_agent.sap.fake import FakeSapGui, build_fake_session
from sap_dpr_agent.sap.session import SapSession


def make_document(count: int = 5) -> DprDocument:
    rows = [
        WellProduction(
            well=f"W-{100 + i}",
            sap_well=f"WELL{100 + i}",
            measures={
                "oil": Decimal(f"{10 + i}.5"),
                "gas": Decimal(f"{1000 + i}"),
                "water": Decimal("1.25"),
                "hours": Decimal("24"),
            },
            source_row=5 + i,
        )
        for i in range(count)
    ]
    return DprDocument(production_date=_dt.date(2026, 8, 27), rows=rows)


def build(config, gui: FakeSapGui, **options) -> DprTransactionDriver:
    session = SapSession(build_fake_session(gui))
    return DprTransactionDriver(
        session,
        config.sap.transaction,
        config.excel,
        variables=config.sap.variables,
        options=DriverOptions(**options),
    )


def test_render_substitutes_and_reports_unknown_placeholders():
    assert render("{a}-{b}", {"a": "1", "b": "2"}) == "1-2"
    with pytest.raises(TransactionError, match="unknown placeholder"):
        render("{nope}", {"a": "1"})


def test_submit_types_every_well_and_saves(config):
    gui = FakeSapGui(table_id=config.sap.transaction.entry.id, rows_visible=3)
    driver = build(config, gui)
    document = make_document(5)

    result = driver.submit(document)

    assert result.submitted
    assert result.rows_entered == 5
    assert result.document_number == "4500001234"
    assert gui.saved and gui.save_count == 1
    assert gui.transaction == "JPRA_DPR"
    # Every well landed in column 0, in report order, across page boundaries.
    assert gui.column_values(0) == ["WELL100", "WELL101", "WELL102", "WELL103", "WELL104"]
    assert all(row.status is RowStatus.SUBMITTED for row in document.rows)


def test_quantities_are_typed_exactly_as_read(config):
    gui = FakeSapGui(table_id=config.sap.transaction.entry.id, rows_visible=10)
    driver = build(config, gui)
    document = make_document(1)
    document.rows[0].measures["oil"] = Decimal("12.500")
    document.rows[0].measures["gas"] = Decimal("3400")

    driver.submit(document)

    assert gui.cells[(0, 1)] == "12.5"   # trailing zeros trimmed, value unchanged
    assert gui.cells[(0, 2)] == "3400"
    assert gui.cells[(0, 4)] == "24"     # hours, 2 decimals configured


def test_the_production_date_reaches_the_selection_screen(config):
    gui = FakeSapGui(table_id=config.sap.transaction.entry.id)
    driver = build(config, gui)
    driver.submit(make_document(1))
    assert gui.elements["wnd[0]/usr/ctxtP_BUDAT"].text == "27.08.2026"


def test_table_control_scrolls_between_pages(config):
    config.sap.transaction.entry.rows_per_page = 2
    gui = FakeSapGui(table_id=config.sap.transaction.entry.id, rows_visible=2)
    driver = build(config, gui)
    driver.submit(make_document(5))
    # 5 rows over pages of 2 means the scrollbar ended on the third page.
    assert gui.elements[config.sap.transaction.entry.id].verticalScrollbar.position == 4
    assert gui.column_values(0) == [f"WELL{100 + i}" for i in range(5)]


def test_an_error_status_after_save_raises_and_does_not_claim_success(config):
    gui = FakeSapGui(
        table_id=config.sap.transaction.entry.id,
        rows_visible=10,
        fail_on_well="WELL102",
    )
    driver = build(config, gui)
    with pytest.raises(SubmissionRejectedError, match="not valid on this date"):
        driver.submit(make_document(5))
    assert not gui.saved


def test_an_unrecognised_status_message_is_treated_as_not_saved(config):
    gui = FakeSapGui(
        table_id=config.sap.transaction.entry.id,
        rows_visible=10,
        success_message="Processing complete",  # matches no success pattern
    )
    driver = build(config, gui)
    with pytest.raises(TransactionError, match="does not recognise"):
        driver.submit(make_document(2))


def test_a_configured_popup_is_answered(config):
    gui = FakeSapGui(table_id=config.sap.transaction.entry.id, rows_visible=10)
    gui.queue_popup("Information", "Document will be posted")
    driver = build(config, gui)
    result = driver.submit(make_document(2))
    assert result.submitted
    assert "press:wnd[1]/tbar[0]/btn[0]" in gui.actions


def test_an_unknown_popup_stops_the_run(config):
    gui = FakeSapGui(table_id=config.sap.transaction.entry.id, rows_visible=10)
    gui.queue_popup("Period Closed", "Posting period 08 is closed")
    driver = build(config, gui)
    with pytest.raises(TransactionError, match="unhandled SAP dialog"):
        driver.submit(make_document(1))


def test_a_popup_marked_as_error_rejects_the_submission(config):
    gui = FakeSapGui(table_id=config.sap.transaction.entry.id, rows_visible=10)
    gui.queue_popup("Error", "Well is locked")
    driver = build(config, gui)
    with pytest.raises(SubmissionRejectedError, match="Well is locked"):
        driver.submit(make_document(1))


def test_dry_run_fills_the_screen_but_never_saves(config):
    gui = FakeSapGui(table_id=config.sap.transaction.entry.id, rows_visible=10)
    driver = build(config, gui, dry_run=True)
    result = driver.submit(make_document(3))

    assert not result.submitted
    assert result.rows_entered == 3
    assert not gui.saved
    assert gui.save_count == 0
    assert "dry run" in result.status_message


def test_large_reports_split_into_several_documents(config):
    config.sap.transaction.max_rows_per_document = 2
    gui = FakeSapGui(table_id=config.sap.transaction.entry.id, rows_visible=10)
    driver = build(config, gui)
    result = driver.submit(make_document(5))
    assert gui.save_count == 3           # 2 + 2 + 1
    assert result.rows_entered == 5
    assert result.submitted


def test_alv_grid_entry(config):
    entry = config.sap.transaction.entry
    entry.type = "alv_grid"
    entry.id = "wnd[0]/usr/cntlGRID/shellcont/shell"
    for name, binding in entry.columns.items():
        binding.element = name.upper()

    gui = FakeSapGui(table_id="unused")
    gui.add_field(entry.id, "GuiShell")
    driver = build(config, gui)
    result = driver.submit(make_document(3))

    assert result.submitted
    assert gui.grid_cells[(0, "WELL")] == "WELL100"
    assert gui.grid_cells[(2, "OIL")] == "12.5"


def test_field_loop_entry_saves_each_well(config):
    entry = config.sap.transaction.entry
    entry.type = "field_loop"
    entry.per_row_save = True
    from sap_dpr_agent.config import FieldStep

    entry.per_row_steps = [
        FieldStep(action="set_text", id="wnd[0]/usr/ctxtWELL", value="{well}"),
        FieldStep(action="set_text", id="wnd[0]/usr/txtOIL", value="{oil}"),
        FieldStep(action="send_vkey", vkey=11),
    ]

    gui = FakeSapGui(table_id="wnd[0]/usr/tblNONE")
    driver = build(config, gui)
    result = driver.submit(make_document(3))

    assert result.submitted
    assert gui.save_count >= 3
    assert gui.elements["wnd[0]/usr/ctxtWELL"].text == "WELL102"


def test_assert_text_catches_being_on_the_wrong_screen(config):
    from sap_dpr_agent.config import FieldStep

    config.sap.transaction.selection_steps.insert(
        0,
        FieldStep(action="assert_text", id="wnd[0]/usr/lblTITLE", value="Daily Production"),
    )
    gui = FakeSapGui(table_id=config.sap.transaction.entry.id)
    gui.add_field("wnd[0]/usr/lblTITLE").text = "Material Master"
    driver = build(config, gui)
    with pytest.raises(TransactionError, match="not on the screen the field map describes"):
        driver.submit(make_document(1))
