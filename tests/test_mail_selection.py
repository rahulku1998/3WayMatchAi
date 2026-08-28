"""Choosing the right mail out of a busy inbox."""

from __future__ import annotations

import datetime as _dt
from pathlib import Path

import pytest

from sap_dpr_agent.config import MailConfig
from sap_dpr_agent.errors import MailNotFoundError
from sap_dpr_agent.models import MailMessage
from sap_dpr_agent.outlook.base import matching_attachments, safe_filename, select_message

NOW = _dt.datetime(2026, 8, 28, 10, 0)


def cfg(**overrides) -> MailConfig:
    data = {
        "source": "outlook",
        "folder_path": "Inbox",
        "lookback_hours": 18,
        "subject_patterns": ["daily production report", r"\bDPR\b"],
        "attachment_patterns": [r"\.xlsx?$"],
    }
    data.update(overrides)
    return MailConfig.from_dict(data)


def mail(subject, *, hours_ago=0.5, sender="ops@company.com", attachments=("dpr.xlsx",)):
    return MailMessage(
        entry_id=subject,
        subject=subject,
        sender=sender,
        received=NOW - _dt.timedelta(hours=hours_ago),
        attachment_names=attachments,
    )


def test_picks_the_dpr_out_of_other_mail():
    chosen = select_message(
        [
            mail("Re: lunch"),
            mail("Daily Production Report 27-08-2026"),
            mail("Invoice"),
        ],
        cfg(),
        now=NOW,
    )
    assert chosen.subject.startswith("Daily Production Report")


def test_picks_the_latest_when_a_correction_arrives():
    chosen = select_message(
        [
            mail("DPR 27-08-2026", hours_ago=1.0),
            mail("DPR 27-08-2026 REVISED", hours_ago=0.2),
        ],
        cfg(),
        now=NOW,
    )
    assert "REVISED" in chosen.subject


def test_can_be_told_to_take_the_earliest():
    chosen = select_message(
        [
            mail("DPR one", hours_ago=1.0),
            mail("DPR two", hours_ago=0.2),
        ],
        cfg(pick="earliest"),
        now=NOW,
    )
    assert chosen.subject == "DPR one"


def test_yesterdays_mail_is_out_of_the_window():
    with pytest.raises(MailNotFoundError, match="outside the 18h window"):
        select_message([mail("DPR old", hours_ago=30)], cfg(), now=NOW)


def test_sender_allowlist_is_enforced():
    with pytest.raises(MailNotFoundError, match="not allowed"):
        select_message(
            [mail("DPR", sender="stranger@elsewhere.com")],
            cfg(sender_patterns=[r"@company\.com$"]),
            now=NOW,
        )


def test_a_dpr_without_a_workbook_is_not_processed():
    with pytest.raises(MailNotFoundError, match="no attachment matched"):
        select_message([mail("DPR", attachments=("body.png",))], cfg(), now=NOW)


def test_the_error_lists_what_was_considered():
    with pytest.raises(MailNotFoundError) as exc:
        select_message([mail("Re: lunch"), mail("Invoice")], cfg(), now=NOW)
    assert "subject did not match" in str(exc.value)


def test_workbook_attachments_beat_matching_images():
    names = ["chart.xls.png", "DPR-27-08-2026.xlsx", "logo.xlsx"]
    picked = matching_attachments(names, cfg())
    assert picked[0] == "DPR-27-08-2026.xlsx"


def test_attachment_names_are_made_safe_for_disk():
    assert safe_filename("DPR 27/08/2026.xlsx", prefix="20260828_") == "20260828_DPR_27_08_2026.xlsx"


def test_a_hostile_attachment_name_cannot_escape_the_download_directory():
    # A sender controls the attachment name, so it must never become a path.
    unsafe = safe_filename("../../Windows/System32/evil.xlsx")
    assert "/" not in unsafe and "\\" not in unsafe
    assert not unsafe.startswith(".")
    assert (Path("/tmp/dl") / unsafe).parent == Path("/tmp/dl")
