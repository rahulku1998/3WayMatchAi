"""Duplicate protection: the same production day must never post twice."""

from __future__ import annotations

import datetime as _dt
from decimal import Decimal

from sap_dpr_agent.models import (
    DprDocument,
    RunReport,
    RunStatus,
    SubmissionResult,
    WellProduction,
)
from sap_dpr_agent.state.ledger import Ledger, content_hash


def make_report(
    date: _dt.date,
    *,
    status: RunStatus = RunStatus.SUCCESS,
    document_number: str = "4500001234",
    dry_run: bool = False,
    oil: str = "12.5",
) -> RunReport:
    document = DprDocument(
        production_date=date,
        rows=[
            WellProduction(
                well="W-101", sap_well="WELL101", measures={"oil": Decimal(oil)}
            )
        ],
    )
    return RunReport(
        started_at=_dt.datetime(2026, 8, 28, 9, 45),
        finished_at=_dt.datetime(2026, 8, 28, 9, 46),
        status=status,
        production_date=date,
        dry_run=dry_run,
        document=document,
        submission=SubmissionResult(submitted=True, document_number=document_number),
    )


def test_a_successful_run_is_remembered(tmp_path):
    with Ledger(tmp_path / "l.db") as ledger:
        ledger.record_run(make_report(_dt.date(2026, 8, 27)))
        found = ledger.find_submission(_dt.date(2026, 8, 27))
    assert found is not None
    assert found.document_number == "4500001234"
    assert "already submitted" in found.describe()


def test_a_failed_run_does_not_block_a_retry(tmp_path):
    with Ledger(tmp_path / "l.db") as ledger:
        ledger.record_run(make_report(_dt.date(2026, 8, 27), status=RunStatus.FAILED))
        assert ledger.find_submission(_dt.date(2026, 8, 27)) is None


def test_a_dry_run_does_not_count_as_submitted(tmp_path):
    with Ledger(tmp_path / "l.db") as ledger:
        ledger.record_run(
            make_report(_dt.date(2026, 8, 27), status=RunStatus.DRY_RUN, dry_run=True)
        )
        assert ledger.find_submission(_dt.date(2026, 8, 27)) is None


def test_other_days_are_unaffected(tmp_path):
    with Ledger(tmp_path / "l.db") as ledger:
        ledger.record_run(make_report(_dt.date(2026, 8, 27)))
        assert ledger.find_submission(_dt.date(2026, 8, 26)) is None


def test_content_hash_separates_a_repeat_from_a_correction():
    same_a = make_report(_dt.date(2026, 8, 27), oil="12.5").document
    same_b = make_report(_dt.date(2026, 8, 27), oil="12.5").document
    corrected = make_report(_dt.date(2026, 8, 27), oil="13.0").document
    assert content_hash(same_a) == content_hash(same_b)
    assert content_hash(same_a) != content_hash(corrected)


def test_history_is_kept_for_every_run(tmp_path):
    with Ledger(tmp_path / "l.db") as ledger:
        ledger.record_run(make_report(_dt.date(2026, 8, 26)))
        ledger.record_run(make_report(_dt.date(2026, 8, 27), status=RunStatus.FAILED))
        rows = ledger.recent_runs(10)
    assert len(rows) == 2
    assert rows[0]["status"] == "failed"       # newest first
    assert rows[1]["production_date"] == "2026-08-26"


def test_the_ledger_survives_being_reopened(tmp_path):
    path = tmp_path / "l.db"
    with Ledger(path) as ledger:
        ledger.record_run(make_report(_dt.date(2026, 8, 27)))
    with Ledger(path) as ledger:
        assert ledger.find_submission(_dt.date(2026, 8, 27)) is not None
