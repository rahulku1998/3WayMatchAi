"""Mail the run result back through the same Outlook profile that fed the agent."""

from __future__ import annotations

import contextlib
import html
import logging

from ..config import NotifyConfig
from ..models import RunReport, RunStatus

log = logging.getLogger(__name__)

_STATUS_COLOUR = {
    RunStatus.SUCCESS: "#137333",
    RunStatus.PARTIAL: "#a05a00",
    RunStatus.DRY_RUN: "#1a5fb4",
    RunStatus.SKIPPED: "#5f6368",
    RunStatus.FAILED: "#b3261e",
}


def build_subject(report: RunReport, cfg: NotifyConfig) -> str:
    date = report.production_date.strftime("%d-%b-%Y") if report.production_date else "unknown date"
    label = {
        RunStatus.SUCCESS: "submitted",
        RunStatus.PARTIAL: "PARTIALLY submitted",
        RunStatus.FAILED: "FAILED",
        RunStatus.SKIPPED: "skipped",
        RunStatus.DRY_RUN: "dry run",
    }[report.status]
    return f"{cfg.subject_prefix} DPR {date} {label}"


def build_report_html(report: RunReport) -> str:
    """A short, scannable summary of one run."""
    colour = _STATUS_COLOUR.get(report.status, "#5f6368")
    date = report.production_date.strftime("%d-%b-%Y") if report.production_date else "-"
    doc = report.submission.document_number if report.submission else ""

    rows = []
    if report.document:
        for row in report.document.rows[:200]:
            measures = "".join(
                f"<td align='right' style='padding:2px 10px'>{html.escape(str(v))}</td>"
                for _, v in sorted(row.measures.items())
            )
            rows.append(
                f"<tr><td style='padding:2px 10px'>{html.escape(row.well)}</td>"
                f"<td style='padding:2px 10px'>{html.escape(row.sap_well)}</td>"
                f"{measures}"
                f"<td style='padding:2px 10px'>{html.escape(row.status.value)}</td></tr>"
            )
        headers = "".join(
            f"<th align='right' style='padding:2px 10px'>{html.escape(m)}</th>"
            for m in sorted(report.document.rows[0].measures)
        )
    else:
        headers = ""

    totals = ""
    if report.document:
        totals = ", ".join(
            f"{k}={v}" for k, v in sorted(report.document.totals().items())
        )

    problems = ""
    if report.errors:
        problems += "<p><b>Errors</b></p><ul>" + "".join(
            f"<li style='color:#b3261e'>{html.escape(e)}</li>" for e in report.errors
        ) + "</ul>"
    if report.warnings:
        problems += "<p><b>Warnings</b></p><ul>" + "".join(
            f"<li style='color:#a05a00'>{html.escape(w)}</li>" for w in report.warnings
        ) + "</ul>"

    steps = "".join(
        f"<li>{'&#10003;' if s['ok'] else '&#10007;'} {html.escape(s['name'])}"
        + (f" &mdash; {html.escape(s['detail'])}" if s.get("detail") else "")
        + "</li>"
        for s in report.steps
    )

    return f"""
<div style="font-family:Segoe UI,Arial,sans-serif;font-size:13px;color:#202124">
  <h2 style="margin:0 0 6px 0;color:{colour}">
    DPR {html.escape(date)} &mdash; {html.escape(report.status.value.upper())}
  </h2>
  <table style="border-collapse:collapse;margin:8px 0">
    <tr><td style="padding:2px 12px 2px 0"><b>Production date</b></td><td>{html.escape(date)}</td></tr>
    <tr><td style="padding:2px 12px 2px 0"><b>SAP document</b></td><td>{html.escape(doc) or '&mdash;'}</td></tr>
    <tr><td style="padding:2px 12px 2px 0"><b>Wells</b></td><td>{len(report.document.rows) if report.document else 0}</td></tr>
    <tr><td style="padding:2px 12px 2px 0"><b>Totals</b></td><td>{html.escape(totals) or '&mdash;'}</td></tr>
    <tr><td style="padding:2px 12px 2px 0"><b>Source mail</b></td><td>{html.escape(report.mail.subject if report.mail else '&mdash;')}</td></tr>
    <tr><td style="padding:2px 12px 2px 0"><b>Duration</b></td><td>{report.duration_seconds:.0f}s</td></tr>
  </table>
  {problems}
  <p><b>Steps</b></p><ul style="margin:4px 0">{steps}</ul>
  <p><b>Wells submitted</b></p>
  <table style="border-collapse:collapse;font-size:12px">
    <tr style="background:#f1f3f4">
      <th align="left" style="padding:2px 10px">Report well</th>
      <th align="left" style="padding:2px 10px">SAP well</th>
      {headers}
      <th align="left" style="padding:2px 10px">Status</th>
    </tr>
    {''.join(rows)}
  </table>
  <p style="color:#5f6368;font-size:11px;margin-top:14px">
    Sent automatically by the SAP DPR submission agent.
  </p>
</div>
"""


def send_report(report: RunReport, cfg: NotifyConfig) -> bool:
    """Send (or draft) the summary mail. Never raises -- notification is best effort."""
    if not cfg.enabled:
        return False
    if report.status is RunStatus.SUCCESS and not cfg.on_success:
        return False
    if report.status in {RunStatus.FAILED, RunStatus.PARTIAL} and not cfg.on_failure:
        return False

    try:
        import pythoncom  # type: ignore[import-not-found]
        import win32com.client  # type: ignore[import-not-found]
    except ImportError:
        log.warning("notify.enabled is on but pywin32 is not installed; skipping the mail")
        return False

    try:
        with contextlib.suppress(Exception):  # pragma: no cover
            pythoncom.CoInitialize()
        outlook = win32com.client.Dispatch("Outlook.Application")
        mail = outlook.CreateItem(0)  # olMailItem
        mail.To = "; ".join(cfg.to)
        if cfg.cc:
            mail.CC = "; ".join(cfg.cc)
        mail.Subject = build_subject(report, cfg)
        mail.HTMLBody = build_report_html(report)
        if cfg.send_mode == "draft":
            mail.Save()
            log.info("run summary saved to Drafts")
        else:
            mail.Send()
            log.info("run summary mailed to %s", ", ".join(cfg.to))
        return True
    except Exception as exc:  # pragma: no cover - environment specific
        log.warning("could not send the run summary: %s", exc)
        return False
