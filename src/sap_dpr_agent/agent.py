"""The orchestrator: mail -> workbook -> validation -> SAP -> ledger -> notification.

Each stage is recorded on the :class:`RunReport` as it completes, so a failure
half way through still produces a report that says exactly how far the agent got
and what it did or did not post.
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import logging
from pathlib import Path

from .config import AgentConfig
from .errors import AlreadySubmittedError, DprAgentError, ValidationError
from .excel.parser import ParseTrace, parse_workbook
from .models import (
    DprDocument,
    FetchedWorkbook,
    RunReport,
    RunStatus,
    SubmissionResult,
)
from .notify.mailer import send_report
from .outlook import create_mail_source
from .sap.driver import DprTransactionDriver, DriverOptions
from .sap.session import SapSession, connect
from .state.ledger import Ledger, content_hash
from .wells import apply_well_master, load_well_master

log = logging.getLogger(__name__)


class DprAgent:
    """One end-to-end DPR submission."""

    def __init__(
        self,
        cfg: AgentConfig,
        *,
        dry_run: bool | None = None,
        simulate: bool = False,
        workbook: Path | None = None,
        production_date: _dt.date | None = None,
        skip_ledger: bool = False,
        now: _dt.datetime | None = None,
    ) -> None:
        self.cfg = cfg
        self.dry_run = cfg.run.dry_run if dry_run is None else dry_run
        self.simulate = simulate
        self.workbook_override = workbook
        self.date_override = production_date
        self.skip_ledger = skip_ledger
        self.now = now or _dt.datetime.now()
        self.trace = ParseTrace()

    # -- stages ------------------------------------------------------------- #

    def _fetch(self, report: RunReport) -> FetchedWorkbook:
        if self.workbook_override is not None:
            path = self.workbook_override
            if not path.exists():
                raise ValidationError(f"--file {path} does not exist")
            log.info("using the workbook given on the command line: %s", path)
            report.add_step("fetch mail", True, f"skipped, using {path.name}")
            return FetchedWorkbook(path=path, source_mail=None, downloaded_at=self.now)

        source = create_mail_source(self.cfg.mail)
        try:
            fetched = source.fetch(self.cfg.run.work_dir, self.cfg.mail, now=self.now)
        finally:
            self._mail_source = source  # kept for after_success
        report.mail = fetched.source_mail
        report.add_step(
            "fetch mail",
            True,
            fetched.source_mail.describe() if fetched.source_mail else fetched.path.name,
        )
        return fetched

    def _parse(self, fetched: FetchedWorkbook, report: RunReport) -> DprDocument:
        fallback = None
        if fetched.source_mail is not None:
            fallback = (
                fetched.source_mail.received.date()
                + _dt.timedelta(days=self.cfg.run.production_date_offset_days)
            )
        elif self.date_override is not None:
            fallback = self.date_override

        document = parse_workbook(
            fetched.path, self.cfg.excel, fallback_date=fallback, trace=self.trace
        )
        document.source = fetched

        if self.date_override is not None and self.date_override != document.production_date:
            report.warnings.append(
                f"the workbook says {document.production_date:%Y-%m-%d} but --date "
                f"{self.date_override:%Y-%m-%d} was given; using the command-line date"
            )
            document.production_date = self.date_override

        report.production_date = document.production_date
        report.document = document
        report.warnings.extend(document.warnings)
        report.add_step("read workbook", True, document.describe())
        return document

    def _map_wells(self, document: DprDocument, report: RunReport) -> DprDocument:
        master = load_well_master(self.cfg.wells)
        before = len(document.rows)
        document = apply_well_master(document, master, self.cfg.wells)
        report.warnings = list(dict.fromkeys(report.warnings + document.warnings))
        report.add_step(
            "map wells",
            True,
            f"{len(document.rows)} of {before} rows will be submitted",
        )
        return document

    def _check_ledger(self, document: DprDocument, ledger: Ledger, report: RunReport) -> None:
        if self.skip_ledger or self.dry_run:
            return
        previous = ledger.find_submission(document.production_date)
        if previous is None:
            report.add_step("duplicate check", True, "not submitted before")
            return

        policy = self.cfg.ledger.resubmit_policy
        same = previous.content_hash == content_hash(document)
        detail = previous.describe() + (
            " with identical figures" if same else " with DIFFERENT figures"
        )

        if policy == "block":
            raise AlreadySubmittedError(
                detail
                + ".\nRe-run with --force if this really needs to be submitted again, "
                "or set ledger.resubmit_policy: warn."
            )
        if policy == "warn":
            report.warnings.append("resubmitting: " + detail)
            log.warning("resubmitting a day that is already in the ledger: %s", detail)
        report.add_step("duplicate check", True, detail)

    def _submit(self, document: DprDocument, report: RunReport) -> SubmissionResult:
        session = self._open_session()
        driver = DprTransactionDriver(
            session,
            self.cfg.sap.transaction,
            self.cfg.excel,
            variables=self.cfg.sap.variables,
            options=DriverOptions(dry_run=self.dry_run),
        )
        result = driver.submit(document)
        report.submission = result
        report.add_step(
            "submit to SAP",
            result.submitted,
            result.describe(),
        )
        return result

    def _open_session(self) -> SapSession:
        if self.simulate:
            from .sap.fake import FakeSapGui, build_fake_session

            entry = self.cfg.sap.transaction.entry
            gui = FakeSapGui(
                table_id=entry.id or "wnd[0]/usr/tblSIM",
                rows_visible=entry.rows_per_page or 10,
                success_message="DPR document 4500009999 saved",
                save_vkey=next(
                    (s.vkey for s in self.cfg.sap.transaction.save_steps if s.action == "send_vkey"),
                    11,
                ),
            )
            log.warning("SIMULATION MODE: driving an in-process fake, not a real SAP system")
            self._fake_gui = gui
            return SapSession(build_fake_session(gui), dry_run=self.dry_run)

        return connect(
            self.cfg.sap.connection,
            screenshot_dir=self.cfg.run.screenshot_dir,
            dry_run=self.dry_run,
        )

    # -- run ---------------------------------------------------------------- #

    def run(self) -> RunReport:
        report = RunReport(started_at=self.now, dry_run=self.dry_run)
        self._mail_source = None
        ledger = Ledger(self.cfg.ledger.path)

        try:
            fetched = self._fetch(report)
            report.workbook = fetched.path

            document = self._parse(fetched, report)
            document = self._map_wells(document, report)

            if report.warnings and self.cfg.run.fail_on_warnings:
                raise ValidationError(
                    "run.fail_on_warnings is set and the run produced warnings:\n  - "
                    + "\n  - ".join(report.warnings)
                )

            self._check_ledger(document, ledger, report)

            result = self._submit(document, report)

            if self.dry_run:
                report.status = RunStatus.DRY_RUN
            elif result.submitted:
                report.status = RunStatus.SUCCESS
                if self._mail_source is not None and report.mail is not None:
                    self._mail_source.after_success(report.mail)
            else:
                report.status = RunStatus.PARTIAL

        except AlreadySubmittedError as exc:
            report.status = RunStatus.SKIPPED
            report.warnings.append(str(exc))
            report.add_step("duplicate check", False, str(exc))
            log.warning("skipping: %s", exc)

        except DprAgentError as exc:
            report.status = RunStatus.FAILED
            report.errors.append(str(exc))
            report.add_step(type(exc).__name__, False, str(exc))
            log.error("%s: %s", type(exc).__name__, exc)

        except Exception as exc:  # pragma: no cover - unexpected
            report.status = RunStatus.FAILED
            report.errors.append(f"{type(exc).__name__}: {exc}")
            report.add_step("unexpected error", False, f"{type(exc).__name__}: {exc}")
            log.exception("unexpected failure")

        finally:
            report.finished_at = _dt.datetime.now()
            try:
                ledger.record_run(report)
            finally:
                ledger.close()
            if self._mail_source is not None:
                with contextlib.suppress(Exception):  # pragma: no cover
                    self._mail_source.close()

        send_report(report, self.cfg.notify)
        return report
