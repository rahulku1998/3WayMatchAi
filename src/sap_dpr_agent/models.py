"""Domain objects that flow between the mail, Excel, and SAP stages."""

from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any


class RunStatus(str, Enum):
    """Outcome of a whole agent run."""

    SUCCESS = "success"
    PARTIAL = "partial"
    FAILED = "failed"
    SKIPPED = "skipped"
    DRY_RUN = "dry_run"


class RowStatus(str, Enum):
    """Outcome for one well row."""

    PENDING = "pending"
    SUBMITTED = "submitted"
    SKIPPED = "skipped"
    REJECTED = "rejected"


@dataclass(frozen=True)
class MailMessage:
    """A candidate DPR mail located in the mailbox."""

    entry_id: str
    subject: str
    sender: str
    received: _dt.datetime
    attachment_names: tuple[str, ...] = ()

    def describe(self) -> str:
        return (
            f"{self.received:%Y-%m-%d %H:%M} | {self.sender} | {self.subject!r} "
            f"| attachments={list(self.attachment_names)}"
        )


@dataclass(frozen=True)
class FetchedWorkbook:
    """A DPR workbook downloaded to local disk, plus the mail it came from."""

    path: Path
    source_mail: MailMessage | None
    downloaded_at: _dt.datetime

    @property
    def origin(self) -> str:
        if self.source_mail is None:
            return f"file:{self.path.name}"
        return f"mail:{self.source_mail.subject}"


@dataclass
class WellProduction:
    """One well's production figures for a single production day.

    Quantities are :class:`~decimal.Decimal` so the values typed into SAP are
    exactly the values that were in the workbook -- no binary-float drift on a
    number that ends up in a financial/regulatory report.
    """

    well: str
    """Well identifier as written in the workbook (normalised whitespace/case)."""

    sap_well: str
    """Well identifier as SAP knows it (after well-master mapping)."""

    measures: dict[str, Decimal] = field(default_factory=dict)
    """Logical measure name (``oil``/``gas``/``water``/...) -> quantity."""

    remarks: str = ""
    source_row: int = 0
    status: RowStatus = RowStatus.PENDING
    message: str = ""

    def get(self, measure: str) -> Decimal:
        return self.measures.get(measure, Decimal("0"))

    def is_zero(self) -> bool:
        """True when every measure is zero (typically a shut-in well)."""
        return all(v == 0 for v in self.measures.values())

    def describe(self) -> str:
        vals = ", ".join(f"{k}={v}" for k, v in sorted(self.measures.items()))
        return f"{self.well} -> {self.sap_well} [{vals}]"


@dataclass
class DprDocument:
    """The full parsed contents of one daily production report."""

    production_date: _dt.date
    rows: list[WellProduction]
    source: FetchedWorkbook | None = None
    sheet_name: str = ""
    header_row: int = 0
    totals_in_file: dict[str, Decimal] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def totals(self) -> dict[str, Decimal]:
        """Sum of every measure across all rows."""
        out: dict[str, Decimal] = {}
        for row in self.rows:
            for measure, value in row.measures.items():
                out[measure] = out.get(measure, Decimal("0")) + value
        return out

    def wells(self) -> list[str]:
        return [r.well for r in self.rows]

    def describe(self) -> str:
        tot = ", ".join(f"{k}={v}" for k, v in sorted(self.totals().items()))
        return (
            f"DPR {self.production_date:%Y-%m-%d}: {len(self.rows)} wells, "
            f"totals[{tot}] from {self.sheet_name!r} row {self.header_row}"
        )


@dataclass
class SubmissionResult:
    """What SAP said after a save attempt."""

    submitted: bool
    document_number: str = ""
    documents: list[str] = field(default_factory=list)
    status_type: str = ""
    status_message: str = ""
    rows_entered: int = 0
    screenshot: Path | None = None

    def describe(self) -> str:
        head = "submitted" if self.submitted else "not submitted"
        doc = f" doc={self.document_number}" if self.document_number else ""
        return f"{head}{doc} ({self.status_type}) {self.status_message}".strip()


@dataclass
class RunReport:
    """Everything the agent did in one run -- the object that gets logged/mailed."""

    started_at: _dt.datetime
    finished_at: _dt.datetime | None = None
    status: RunStatus = RunStatus.FAILED
    production_date: _dt.date | None = None
    dry_run: bool = False
    mail: MailMessage | None = None
    workbook: Path | None = None
    document: DprDocument | None = None
    submission: SubmissionResult | None = None
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    steps: list[dict[str, Any]] = field(default_factory=list)

    def add_step(self, name: str, ok: bool, detail: str = "") -> None:
        self.steps.append(
            {
                "name": name,
                "ok": ok,
                "detail": detail,
                "at": _dt.datetime.now().isoformat(timespec="seconds"),
            }
        )

    @property
    def duration_seconds(self) -> float:
        if self.finished_at is None:
            return 0.0
        return (self.finished_at - self.started_at).total_seconds()

    def to_dict(self) -> dict[str, Any]:
        return {
            "started_at": self.started_at.isoformat(timespec="seconds"),
            "finished_at": (
                self.finished_at.isoformat(timespec="seconds") if self.finished_at else None
            ),
            "duration_seconds": round(self.duration_seconds, 1),
            "status": self.status.value,
            "dry_run": self.dry_run,
            "production_date": (
                self.production_date.isoformat() if self.production_date else None
            ),
            "mail": self.mail.describe() if self.mail else None,
            "workbook": str(self.workbook) if self.workbook else None,
            "wells": len(self.document.rows) if self.document else 0,
            "totals": (
                {k: str(v) for k, v in self.document.totals().items()} if self.document else {}
            ),
            "document_number": self.submission.document_number if self.submission else "",
            "status_message": self.submission.status_message if self.submission else "",
            "errors": list(self.errors),
            "warnings": list(self.warnings),
            "steps": list(self.steps),
        }
