"""Command line interface.

    sap-dpr submit    --config config/config.yaml [--dry-run]
    sap-dpr validate  --config config/config.yaml [--file report.xlsx]
    sap-dpr check-mail --config config/config.yaml
    sap-dpr discover  --config config/config.yaml --out var/discovery
    sap-dpr history   --config config/config.yaml
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import logging
import sys
from pathlib import Path

from . import __version__
from .agent import DprAgent
from .config import AgentConfig, load_config
from .errors import ConfigError, DprAgentError
from .models import RunStatus
from .util.logging_setup import setup_logging
from .util.text import parse_date

log = logging.getLogger("sap_dpr_agent.cli")

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_CONFIG = 2


# --------------------------------------------------------------------------- #
# argument parsing
# --------------------------------------------------------------------------- #


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sap-dpr",
        description="Submit the daily production report from Outlook into SAP.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Typical first run:\n"
            "  sap-dpr validate --config config/config.yaml --file yesterday.xlsx\n"
            "  sap-dpr discover --config config/config.yaml   # with JPRA_DPR open\n"
            "  sap-dpr submit   --config config/config.yaml --dry-run\n"
            "  sap-dpr submit   --config config/config.yaml --submit\n"
        ),
    )
    parser.add_argument("--version", action="version", version=f"sap-dpr {__version__}")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    parser.add_argument("-q", "--quiet", action="store_true", help="warnings and errors only")
    sub = parser.add_subparsers(dest="command", required=True)

    def with_config(p: argparse.ArgumentParser) -> argparse.ArgumentParser:
        p.add_argument(
            "-c",
            "--config",
            type=Path,
            default=Path("config/config.yaml"),
            help="path to config.yaml (default: config/config.yaml)",
        )
        return p

    submit = with_config(sub.add_parser("submit", help="run the full submission"))
    mode = submit.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        dest="dry_run",
        action="store_true",
        default=None,
        help="fill the SAP screen but do not save (default comes from run.dry_run)",
    )
    mode.add_argument(
        "--submit",
        dest="dry_run",
        action="store_false",
        help="actually post the document to SAP",
    )
    submit.add_argument("--file", type=Path, help="use this workbook instead of reading mail")
    submit.add_argument("--date", help="override the production date (e.g. 27.08.2026)")
    submit.add_argument(
        "--simulate",
        action="store_true",
        help="drive an in-process fake SAP instead of a real system (no SAP needed)",
    )
    submit.add_argument(
        "--force",
        action="store_true",
        help="submit even if the ledger says this day was already posted",
    )
    submit.add_argument("--json", action="store_true", help="print the run report as JSON")

    validate = with_config(sub.add_parser("validate", help="check the config and a workbook"))
    validate.add_argument("--file", type=Path, help="workbook to parse (otherwise config only)")
    validate.add_argument("--date", help="fallback production date if the file has none")

    check_mail = with_config(sub.add_parser("check-mail", help="show which mail would be used"))
    check_mail.add_argument("--limit", type=int, default=25, help="messages to inspect")

    discover = with_config(
        sub.add_parser("discover", help="dump the current SAP screen and draft a field map")
    )
    discover.add_argument(
        "--out", type=Path, default=Path("var/discovery"), help="output directory"
    )
    discover.add_argument(
        "--transaction", help="open this transaction first (default: the configured one)"
    )
    discover.add_argument("--window", default="wnd[0]", help="window to dump")
    discover.add_argument("--all", action="store_true", help="include non-input elements")

    history = with_config(sub.add_parser("history", help="recent runs from the ledger"))
    history.add_argument("--limit", type=int, default=10)

    return parser


# --------------------------------------------------------------------------- #
# commands
# --------------------------------------------------------------------------- #


def _load(args: argparse.Namespace) -> AgentConfig:
    try:
        return load_config(args.config)
    except ConfigError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        raise SystemExit(EXIT_CONFIG) from exc


def _parse_cli_date(value: str | None) -> _dt.date | None:
    if not value:
        return None
    parsed = parse_date(value, dayfirst=True)
    if parsed is None:
        print(f"could not read --date {value!r}; use 27.08.2026 or 2026-08-27", file=sys.stderr)
        raise SystemExit(EXIT_CONFIG)
    return parsed


def cmd_submit(args: argparse.Namespace) -> int:
    cfg = _load(args)
    setup_logging(
        cfg.run.log_dir,
        level=logging.DEBUG if args.verbose else logging.INFO,
        quiet=args.quiet,
    )

    agent = DprAgent(
        cfg,
        dry_run=args.dry_run,
        simulate=args.simulate,
        workbook=args.file,
        production_date=_parse_cli_date(args.date),
        skip_ledger=args.force,
    )
    report = agent.run()

    if args.json:
        print(json.dumps(report.to_dict(), indent=2, default=str))
    else:
        print(_format_report(report))

    return EXIT_OK if report.status is not RunStatus.FAILED else EXIT_FAILED


def _format_report(report) -> str:
    lines = ["", "=" * 68, f"  DPR run: {report.status.value.upper()}", "=" * 68]
    if report.production_date:
        lines.append(f"  production date : {report.production_date:%d-%b-%Y}")
    if report.mail:
        lines.append(f"  source mail     : {report.mail.subject}")
    if report.workbook:
        lines.append(f"  workbook        : {report.workbook.name}")
    if report.document:
        lines.append(f"  wells           : {len(report.document.rows)}")
        totals = ", ".join(f"{k}={v}" for k, v in sorted(report.document.totals().items()))
        lines.append(f"  totals          : {totals}")
    if report.submission and report.submission.document_number:
        lines.append(f"  SAP document    : {report.submission.document_number}")
    if report.submission and report.submission.status_message:
        lines.append(f"  SAP said        : {report.submission.status_message}")
    lines.append(f"  duration        : {report.duration_seconds:.0f}s")

    if report.steps:
        lines.append("")
        lines.append("  steps:")
        for step in report.steps:
            mark = "OK  " if step["ok"] else "FAIL"
            lines.append(f"    [{mark}] {step['name']}: {step['detail']}")
    if report.warnings:
        lines.append("")
        lines.append("  warnings:")
        lines.extend(f"    ! {w}" for w in report.warnings)
    if report.errors:
        lines.append("")
        lines.append("  errors:")
        lines.extend(f"    x {e}" for e in report.errors)
    lines.append("=" * 68)
    return "\n".join(lines)


def _fmt_totals(totals) -> str:
    return ", ".join(f"{k}={v}" for k, v in sorted(totals.items())) or "-"


def cmd_validate(args: argparse.Namespace) -> int:
    cfg = _load(args)
    setup_logging(None, level=logging.DEBUG if args.verbose else logging.INFO, quiet=args.quiet)

    print(f"config OK: {cfg.source_path}")
    print(f"  mail source     : {cfg.mail.source} ({cfg.mail.folder_path})")
    print(f"  subject patterns: {[p.pattern for p in cfg.mail.subject_patterns]}")
    print(f"  measures        : {[m.name for m in cfg.excel.measures]}")
    print(f"  transaction     : {cfg.sap.transaction.code}")
    print(f"  entry type      : {cfg.sap.transaction.entry.type} ({cfg.sap.transaction.entry.id})")
    print(f"  column bindings : {sorted(cfg.sap.transaction.entry.columns)}")
    print(f"  dry run default : {cfg.run.dry_run}")
    print(f"  ledger          : {cfg.ledger.path}")

    if cfg.wells.master_file:
        from .wells import load_well_master

        try:
            master = load_well_master(cfg.wells)
            print(f"  well master     : {len(master)} wells from {cfg.wells.master_file.name}")
        except DprAgentError as exc:
            print(f"  well master     : ERROR {exc}", file=sys.stderr)
            return EXIT_CONFIG

    if not args.file:
        print("\n(pass --file <workbook.xlsx> to also check the parsing)")
        return EXIT_OK

    from .excel.parser import ParseTrace, parse_workbook
    from .wells import apply_well_master, load_well_master

    trace = ParseTrace()
    try:
        document = parse_workbook(
            args.file,
            cfg.excel,
            fallback_date=_parse_cli_date(args.date),
            trace=trace,
        )
    except DprAgentError as exc:
        print(f"\nworkbook {args.file.name}: FAILED\n{exc}", file=sys.stderr)
        print("\nwhat the parser saw:\n" + trace.describe(), file=sys.stderr)
        return EXIT_FAILED

    print(f"\nworkbook {args.file.name}: parsed")
    print(trace.describe())
    print()
    print(f"  production date : {document.production_date:%d-%b-%Y}")
    print(f"  wells           : {len(document.rows)}")
    print(f"  totals (parsed) : {_fmt_totals(document.totals())}")
    if document.totals_in_file:
        print(f"  totals (in file): {_fmt_totals(document.totals_in_file)}")

    try:
        master = load_well_master(cfg.wells)
        document = apply_well_master(document, master, cfg.wells)
        print(f"  after mapping   : {len(document.rows)} wells to submit")
    except DprAgentError as exc:
        print(f"\nwell mapping: FAILED\n{exc}", file=sys.stderr)
        return EXIT_FAILED

    print()
    print("  first rows as they would be typed into SAP:")
    for row in document.rows[:10]:
        print(f"    {row.describe()}")
    if len(document.rows) > 10:
        print(f"    ... and {len(document.rows) - 10} more")

    if document.warnings:
        print("\n  warnings:")
        for warning in document.warnings:
            print(f"    ! {warning}")
    return EXIT_OK


def cmd_check_mail(args: argparse.Namespace) -> int:
    cfg = _load(args)
    setup_logging(None, level=logging.DEBUG if args.verbose else logging.INFO, quiet=args.quiet)

    from .outlook import create_mail_source
    from .outlook.base import (
        matches_sender,
        matches_subject,
        matching_attachments,
        select_message,
        within_window,
    )

    source = create_mail_source(cfg.mail)
    try:
        candidates = source.list_candidates(limit=args.limit)
    except DprAgentError as exc:
        print(f"could not read the mailbox: {exc}", file=sys.stderr)
        return EXIT_FAILED

    now = _dt.datetime.now()
    print(f"{len(candidates)} message(s) in {cfg.mail.folder_path!r}\n")
    for message in candidates:
        reasons = []
        if not within_window(message.received, now, cfg.mail):
            reasons.append(f"older than {cfg.mail.lookback_hours}h")
        if not matches_subject(message.subject, cfg.mail):
            reasons.append("subject")
        if not matches_sender(message.sender, cfg.mail):
            reasons.append("sender")
        if not matching_attachments(list(message.attachment_names), cfg.mail):
            reasons.append("attachment")
        mark = "MATCH " if not reasons else "skip  "
        print(f"  [{mark}] {message.describe()}")
        if reasons:
            print(f"            rejected on: {', '.join(reasons)}")

    print()
    try:
        chosen = select_message(candidates, cfg.mail, now=now)
    except DprAgentError as exc:
        print(f"no mail would be processed: {exc}", file=sys.stderr)
        return EXIT_FAILED
    print(f"would process: {chosen.describe()}")
    attachments = matching_attachments(list(chosen.attachment_names), cfg.mail)
    print(f"would download: {attachments[0]}")
    return EXIT_OK


def cmd_discover(args: argparse.Namespace) -> int:
    cfg = _load(args)
    setup_logging(
        cfg.run.log_dir, level=logging.DEBUG if args.verbose else logging.INFO, quiet=args.quiet
    )

    from .sap.discovery import dump_screen, write_dump
    from .sap.session import connect

    try:
        session = connect(cfg.sap.connection, screenshot_dir=cfg.run.screenshot_dir)
    except DprAgentError as exc:
        print(f"could not reach SAP: {exc}", file=sys.stderr)
        return EXIT_FAILED

    transaction = args.transaction or cfg.sap.transaction.code
    if args.transaction:
        session.start_transaction(transaction)

    dump = dump_screen(session, window=args.window)
    print(dump.text(inputs_only=not args.all))

    text_path, yaml_path = write_dump(dump, args.out, transaction=transaction)
    print()
    print(f"full element tree : {text_path}")
    print(f"starter field map : {yaml_path}")
    print()
    print("Next: edit the field map, point sap.field_map_file at it, then run")
    print("  sap-dpr submit --config <config> --dry-run")
    return EXIT_OK


def cmd_history(args: argparse.Namespace) -> int:
    setup_logging(None, level=logging.WARNING, quiet=True)
    cfg = _load(args)

    from .state.ledger import Ledger

    with Ledger(cfg.ledger.path) as ledger:
        rows = ledger.recent_runs(args.limit)
    if not rows:
        print("no runs recorded yet")
        return EXIT_OK

    print(f"{'started':<20} {'status':<9} {'prod date':<11} {'wells':>5}  document / error")
    print("-" * 96)
    for row in rows:
        detail = row["document_number"] or (row["error"] or "")[:48]
        print(
            f"{row['started_at']:<20} {row['status']:<9} "
            f"{row['production_date'] or '-':<11} {row['wells'] or 0:>5}  {detail}"
        )
    return EXIT_OK


COMMANDS = {
    "submit": cmd_submit,
    "validate": cmd_validate,
    "check-mail": cmd_check_mail,
    "discover": cmd_discover,
    "history": cmd_history,
}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    # Console logging first, so warnings raised while loading the config (and
    # -q/-v) are honoured before any command reconfigures with its log directory.
    setup_logging(
        None, level=logging.DEBUG if args.verbose else logging.INFO, quiet=args.quiet
    )
    try:
        return COMMANDS[args.command](args)
    except SystemExit:
        raise
    except DprAgentError as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_FAILED
    except KeyboardInterrupt:  # pragma: no cover
        print("interrupted", file=sys.stderr)
        return EXIT_FAILED


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
