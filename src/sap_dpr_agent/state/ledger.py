"""A local ledger of what has been submitted, so a day is never posted twice.

The DPR is a document with financial and regulatory weight. A retry after a
network wobble, a second scheduler firing, or a well-meaning manual re-run must
not silently create a duplicate posting, so every successful submission is
recorded here and checked before the next one starts.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from ..models import DprDocument, RunReport, RunStatus

log = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at        TEXT NOT NULL,
    finished_at       TEXT,
    status            TEXT NOT NULL,
    production_date   TEXT,
    dry_run           INTEGER NOT NULL DEFAULT 0,
    workbook          TEXT,
    mail_subject      TEXT,
    wells             INTEGER,
    document_number   TEXT,
    error             TEXT,
    report_json       TEXT
);

CREATE TABLE IF NOT EXISTS submissions (
    production_date   TEXT NOT NULL,
    document_number   TEXT NOT NULL DEFAULT '',
    submitted_at      TEXT NOT NULL,
    run_id            INTEGER,
    wells             INTEGER NOT NULL DEFAULT 0,
    content_hash      TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (production_date, document_number)
);

CREATE INDEX IF NOT EXISTS idx_runs_date ON runs (production_date);
"""


@dataclass(frozen=True)
class PastSubmission:
    production_date: _dt.date
    document_number: str
    submitted_at: str
    wells: int
    content_hash: str

    def describe(self) -> str:
        doc = f" as document {self.document_number}" if self.document_number else ""
        return (
            f"{self.production_date:%Y-%m-%d} was already submitted{doc} on "
            f"{self.submitted_at} ({self.wells} wells)"
        )


def content_hash(document: DprDocument) -> str:
    """Stable fingerprint of the numbers being submitted.

    Lets a re-run distinguish "the same report again" from "a corrected report",
    which are very different situations for the person reading the alert.
    """
    payload = {
        "date": document.production_date.isoformat(),
        "rows": sorted(
            (row.sap_well, {k: str(v) for k, v in sorted(row.measures.items())})
            for row in document.rows
        ),
    }
    encoded = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]


class Ledger:
    """SQLite-backed run history."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path))
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> Ledger:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    # -- queries ------------------------------------------------------------ #

    def find_submission(self, production_date: _dt.date) -> PastSubmission | None:
        row = self._conn.execute(
            "SELECT * FROM submissions WHERE production_date = ? "
            "ORDER BY submitted_at DESC LIMIT 1",
            (production_date.isoformat(),),
        ).fetchone()
        if row is None:
            return None
        return PastSubmission(
            production_date=_dt.date.fromisoformat(row["production_date"]),
            document_number=row["document_number"],
            submitted_at=row["submitted_at"],
            wells=row["wells"],
            content_hash=row["content_hash"],
        )

    def recent_runs(self, limit: int = 10) -> list[sqlite3.Row]:
        return list(
            self._conn.execute(
                "SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        )

    # -- writes ------------------------------------------------------------- #

    def record_run(self, report: RunReport) -> int:
        cursor = self._conn.execute(
            "INSERT INTO runs (started_at, finished_at, status, production_date, "
            "dry_run, workbook, mail_subject, wells, document_number, error, report_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                report.started_at.isoformat(timespec="seconds"),
                report.finished_at.isoformat(timespec="seconds") if report.finished_at else None,
                report.status.value,
                report.production_date.isoformat() if report.production_date else None,
                int(report.dry_run),
                str(report.workbook) if report.workbook else None,
                report.mail.subject if report.mail else None,
                len(report.document.rows) if report.document else 0,
                report.submission.document_number if report.submission else "",
                "; ".join(report.errors)[:2000] or None,
                json.dumps(report.to_dict(), default=str),
            ),
        )
        run_id = int(cursor.lastrowid or 0)

        if (
            report.status is RunStatus.SUCCESS
            and not report.dry_run
            and report.production_date is not None
            and report.document is not None
            and report.submission is not None
            and report.submission.submitted
        ):
            self._conn.execute(
                "INSERT OR REPLACE INTO submissions (production_date, document_number, "
                "submitted_at, run_id, wells, content_hash) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    report.production_date.isoformat(),
                    report.submission.document_number,
                    _dt.datetime.now().isoformat(timespec="seconds"),
                    run_id,
                    len(report.document.rows),
                    content_hash(report.document),
                ),
            )
            log.info(
                "ledger: recorded %s as submitted (document %r)",
                report.production_date,
                report.submission.document_number,
            )

        self._conn.commit()
        return run_id
