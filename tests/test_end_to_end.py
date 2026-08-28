"""Whole-agent runs: watched folder in, simulated SAP out."""

from __future__ import annotations

import datetime as _dt
from pathlib import Path

import pytest
import yaml

from sap_dpr_agent.agent import DprAgent
from sap_dpr_agent.config import AgentConfig
from sap_dpr_agent.models import RunStatus

from helpers import base_config_dict, write_dpr_workbook, write_well_master

NOW = _dt.datetime(2026, 8, 28, 9, 45)


@pytest.fixture
def site(tmp_path: Path):
    """A configured site with a DPR workbook already sitting in the inbox."""
    write_well_master(tmp_path / "well_master.csv")
    inbox = tmp_path / "inbox"
    write_dpr_workbook(inbox / "Daily Production Report 27-08-2026.xlsx")
    data = base_config_dict(tmp_path)
    cfg = AgentConfig.from_dict(data, base_dir=tmp_path)
    return cfg, tmp_path


def run(cfg, **kwargs):
    return DprAgent(cfg, simulate=True, now=NOW, **kwargs).run()


def test_a_complete_run_submits_and_reports(site):
    cfg, _ = site
    report = run(cfg, dry_run=False)

    assert report.status is RunStatus.SUCCESS, report.errors
    assert report.production_date == _dt.date(2026, 8, 27)
    assert len(report.document.rows) == 5
    assert report.submission.document_number == "4500009999"
    assert report.submission.rows_entered == 5
    assert not report.errors
    assert [s["name"] for s in report.steps] == [
        "fetch mail",
        "read workbook",
        "map wells",
        "duplicate check",
        "submit to SAP",
    ]


def test_the_workbook_is_copied_out_of_the_inbox(site):
    cfg, tmp_path = site
    report = run(cfg, dry_run=False)
    assert report.workbook.parent == cfg.run.work_dir
    assert report.workbook.exists()
    # the original is left alone unless move_to_folder is configured
    assert list((tmp_path / "inbox").glob("*.xlsx"))


def test_a_second_run_of_the_same_day_is_blocked(site):
    cfg, _ = site
    first = run(cfg, dry_run=False)
    assert first.status is RunStatus.SUCCESS

    second = run(cfg, dry_run=False)
    assert second.status is RunStatus.SKIPPED
    assert any("already submitted" in w for w in second.warnings)


def test_force_overrides_the_duplicate_block(site):
    cfg, _ = site
    run(cfg, dry_run=False)
    forced = run(cfg, dry_run=False, skip_ledger=True)
    assert forced.status is RunStatus.SUCCESS


def test_resubmit_policy_warn_allows_a_correction(site):
    cfg, _ = site
    cfg.ledger.resubmit_policy = "warn"
    run(cfg, dry_run=False)
    again = run(cfg, dry_run=False)
    assert again.status is RunStatus.SUCCESS
    assert any("resubmitting" in w for w in again.warnings)


def test_a_dry_run_changes_nothing(site):
    cfg, _ = site
    report = run(cfg, dry_run=True)
    assert report.status is RunStatus.DRY_RUN
    assert not report.submission.submitted

    # ...and leaves the day free to be submitted for real afterwards.
    real = run(cfg, dry_run=False)
    assert real.status is RunStatus.SUCCESS


def test_an_unknown_well_stops_the_run_before_sap(site):
    cfg, tmp_path = site
    write_dpr_workbook(
        tmp_path / "inbox" / "DPR new well.xlsx",
        rows=[("W-101", 1.0, 2.0, 3.0, 4), ("W-NEW", 5.0, 6.0, 7.0, 8)],
    )
    report = run(cfg, dry_run=False)
    assert report.status is RunStatus.FAILED
    assert any("W-NEW" in e for e in report.errors)
    assert report.submission is None


def test_a_typo_in_the_workbook_stops_the_run(site):
    cfg, tmp_path = site
    write_dpr_workbook(
        tmp_path / "inbox" / "DPR typo.xlsx",
        rows=[("W-101", 12.0, 3400, 2.1, 240)],  # 240 hours in a day
    )
    report = run(cfg, dry_run=False)
    assert report.status is RunStatus.FAILED
    assert any("exceeds the configured maximum" in e for e in report.errors)


def test_an_empty_inbox_fails_with_a_readable_message(site, tmp_path):
    cfg, tmp_path = site
    for path in (tmp_path / "inbox").glob("*"):
        path.unlink()
    report = run(cfg, dry_run=False)
    assert report.status is RunStatus.FAILED
    assert any("no DPR mail found" in e for e in report.errors)


def test_a_named_file_bypasses_the_mailbox(site, tmp_path):
    cfg, tmp_path = site
    other = write_dpr_workbook(
        tmp_path / "manual.xlsx", rows=[("W-101", 9.0, 9.0, 9.0, 9)]
    )
    report = run(cfg, dry_run=False, workbook=other)
    assert report.status is RunStatus.SUCCESS
    assert report.mail is None
    assert len(report.document.rows) == 1


def test_the_date_can_be_overridden_and_the_mismatch_is_flagged(site):
    cfg, _ = site
    report = run(cfg, dry_run=False, production_date=_dt.date(2026, 8, 26))
    assert report.production_date == _dt.date(2026, 8, 26)
    assert any("--date" in w for w in report.warnings)


def test_fail_on_warnings_refuses_a_suspicious_report(site, tmp_path):
    cfg, tmp_path = site
    cfg.run.fail_on_warnings = True
    for path in (tmp_path / "inbox").glob("*"):
        path.unlink()
    write_dpr_workbook(
        tmp_path / "inbox" / "DPR bad totals.xlsx", totals_override=(999.0, 1.0, 1.0)
    )
    report = run(cfg, dry_run=False)
    assert report.status is RunStatus.FAILED
    assert any("totals mismatch" in e for e in report.errors)


def test_every_run_is_written_to_the_ledger(site):
    from sap_dpr_agent.state.ledger import Ledger

    cfg, _ = site
    run(cfg, dry_run=True)
    run(cfg, dry_run=False)
    with Ledger(cfg.ledger.path) as ledger:
        rows = ledger.recent_runs(10)
    assert [r["status"] for r in rows] == ["success", "dry_run"]


# -- CLI -------------------------------------------------------------------- #


def test_cli_submit_simulated(tmp_path, capsys):
    write_well_master(tmp_path / "well_master.csv")
    write_dpr_workbook(tmp_path / "inbox" / "DPR 27-08-2026.xlsx")
    config_file = tmp_path / "config.yaml"
    config_file.write_text(yaml.safe_dump(base_config_dict(tmp_path)), encoding="utf-8")

    from sap_dpr_agent.cli import main

    code = main(["submit", "--config", str(config_file), "--simulate", "--submit"])
    out = capsys.readouterr().out
    assert code == 0
    assert "SUCCESS" in out
    assert "4500009999" in out


def test_cli_validate_explains_what_it_read(tmp_path, capsys):
    write_well_master(tmp_path / "well_master.csv")
    workbook = write_dpr_workbook(tmp_path / "dpr.xlsx")
    config_file = tmp_path / "config.yaml"
    config_file.write_text(yaml.safe_dump(base_config_dict(tmp_path)), encoding="utf-8")

    from sap_dpr_agent.cli import main

    code = main(["validate", "--config", str(config_file), "--file", str(workbook)])
    out = capsys.readouterr().out
    assert code == 0
    assert "header row     : 4" in out
    assert "W-101 -> WELL0000000101" in out
    assert "27-Aug-2026" in out


def test_cli_check_mail_shows_the_decision(tmp_path, capsys):
    write_well_master(tmp_path / "well_master.csv")
    write_dpr_workbook(tmp_path / "inbox" / "DPR 27-08-2026.xlsx")
    write_dpr_workbook(tmp_path / "inbox" / "Some other file.xlsx")
    config_file = tmp_path / "config.yaml"
    config_file.write_text(yaml.safe_dump(base_config_dict(tmp_path)), encoding="utf-8")

    from sap_dpr_agent.cli import main

    code = main(["check-mail", "--config", str(config_file)])
    out = capsys.readouterr().out
    assert code == 0
    assert "would process: " in out
    assert "rejected on: subject" in out


def test_cli_history(tmp_path, capsys):
    write_well_master(tmp_path / "well_master.csv")
    write_dpr_workbook(tmp_path / "inbox" / "DPR 27-08-2026.xlsx")
    config_file = tmp_path / "config.yaml"
    config_file.write_text(yaml.safe_dump(base_config_dict(tmp_path)), encoding="utf-8")

    from sap_dpr_agent.cli import main

    main(["submit", "--config", str(config_file), "--simulate", "--submit"])
    capsys.readouterr()
    code = main(["history", "--config", str(config_file)])
    out = capsys.readouterr().out
    assert code == 0
    assert "success" in out
    assert "2026-08-27" in out


def test_cli_reports_a_bad_config_path(capsys):
    from sap_dpr_agent.cli import main

    with pytest.raises(SystemExit) as exc:
        main(["validate", "--config", "/nonexistent/config.yaml"])
    assert exc.value.code == 2
