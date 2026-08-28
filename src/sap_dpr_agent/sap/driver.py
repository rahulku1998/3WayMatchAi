"""Drive the DPR transaction (JPRA_DPR by default) from a parsed workbook.

The flow is data-driven: which fields to fill, which grid holds the well rows,
how to save, and which status-bar message means success all come from the field
map YAML. That is deliberate -- the element ids of a Z-enabled or IS-Oil DPR
screen differ between systems, so they are configuration, not code.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from ..config import (
    ColumnBinding,
    EntryConfig,
    ExcelConfig,
    FieldStep,
    PopupRule,
    TransactionConfig,
)
from ..errors import ElementNotFoundError, SubmissionRejectedError, TransactionError
from ..models import DprDocument, RowStatus, SubmissionResult, WellProduction
from ..util.text import clean, format_quantity
from .session import SapSession, StatusMessage

log = logging.getLogger(__name__)

_PLACEHOLDER = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")


def render(template: str, context: dict[str, str]) -> str:
    """Substitute ``{name}`` placeholders, failing loudly on an unknown one."""
    missing: list[str] = []

    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in context:
            missing.append(key)
            return match.group(0)
        return context[key]

    out = _PLACEHOLDER.sub(replace, template)
    if missing:
        raise TransactionError(
            f"field map value {template!r} uses unknown placeholder(s) "
            f"{sorted(set(missing))}. Available: {sorted(context)}"
        )
    return out


@dataclass
class DriverOptions:
    dry_run: bool = False
    stop_before_save: bool = False
    max_popup_rounds: int = 6


class DprTransactionDriver:
    """Executes one DPR submission against an open SAP session."""

    def __init__(
        self,
        session: SapSession,
        tx: TransactionConfig,
        excel: ExcelConfig,
        *,
        variables: dict[str, str] | None = None,
        options: DriverOptions | None = None,
    ) -> None:
        self.session = session
        self.tx = tx
        self.excel = excel
        self.variables = dict(variables or {})
        self.options = options or DriverOptions()

    # -- context ------------------------------------------------------------ #

    def _base_context(self, document: DprDocument) -> dict[str, str]:
        import datetime as _dt

        today = _dt.date.today()
        context = {
            "production_date": document.production_date.strftime(self.tx.date_format),
            "production_date_iso": document.production_date.isoformat(),
            "production_day": f"{document.production_date.day:02d}",
            "production_month": f"{document.production_date.month:02d}",
            "production_year": str(document.production_date.year),
            "today": today.strftime(self.tx.date_format),
            "today_iso": today.isoformat(),
            "well_count": str(len(document.rows)),
        }
        totals = document.totals()
        for measure, value in totals.items():
            cfg = self.excel.measure(measure)
            decimals = cfg.decimals if cfg else 3
            context[f"total_{measure}"] = format_quantity(value, decimals)
        context.update(self.variables)
        return context

    def _row_context(
        self, base: dict[str, str], row: WellProduction, index: int
    ) -> dict[str, str]:
        context = dict(base)
        context["well"] = row.sap_well
        context["source_well"] = row.well
        context["remarks"] = row.remarks
        context["row_index"] = str(index)
        context["row_number"] = str(index + 1)
        context["source_row"] = str(row.source_row)
        for measure in self.excel.measures:
            context[measure.name] = format_quantity(
                row.get(measure.name), measure.decimals
            )
        return context

    def _quantity_text(self, row: WellProduction, measure: str) -> str:
        cfg = self.excel.measure(measure)
        decimals = cfg.decimals if cfg else 3
        return format_quantity(row.measures.get(measure, Decimal("0")), decimals)

    # -- step execution ----------------------------------------------------- #

    def run_steps(self, steps: list[FieldStep], context: dict[str, str], label: str) -> None:
        for i, step in enumerate(steps):
            where = f"{label}[{i}] {step.action}"
            try:
                self._run_step(step, context)
            except ElementNotFoundError:
                if step.optional:
                    log.info("%s: element %s not present, skipped", where, step.id)
                    continue
                raise
            self.handle_popups(context)

    def _run_step(self, step: FieldStep, context: dict[str, str]) -> None:
        value = render(step.value, context) if step.value else ""
        element_id = render(step.id, context) if step.id else ""

        if step.action == "set_text":
            self.session.set_text(element_id, value, optional=step.optional)
        elif step.action == "set_checkbox":
            self.session.set_checkbox(
                element_id, value.strip().lower() in {"1", "true", "yes", "x"},
                optional=step.optional,
            )
        elif step.action == "select_radio":
            self.session.select_radio(element_id, optional=step.optional)
        elif step.action == "select_tab":
            self.session.select_tab(element_id, optional=step.optional)
        elif step.action == "select_combo":
            self.session.select_combo(element_id, value, optional=step.optional)
        elif step.action == "press":
            self.session.press(element_id, optional=step.optional)
        elif step.action == "send_vkey":
            self.session.send_vkey(step.vkey)
        elif step.action == "maximize":
            self.session.maximize()
        elif step.action == "assert_text":
            actual = self.session.get_text(element_id, optional=step.optional)
            if value and value.lower() not in actual.lower():
                raise TransactionError(
                    f"screen check failed: {element_id} shows {actual!r}, expected it "
                    f"to contain {value!r}. The transaction is not on the screen the "
                    "field map describes."
                )
        else:  # pragma: no cover - guarded by config validation
            raise TransactionError(f"unsupported action {step.action!r}")

    # -- popups ------------------------------------------------------------- #

    def handle_popups(self, context: dict[str, str]) -> None:
        """Answer any modal window using the configured rules."""
        for _ in range(self.options.max_popup_rounds):
            if not self.session.popup_open():
                return
            title = self.session.window_title("wnd[1]")
            text = self.session.window_text("wnd[1]")
            rule = self._match_popup(title, text)
            if rule is None:
                self.session.screenshot("unexpected-popup")
                raise TransactionError(
                    f"unhandled SAP dialog: title={title!r} text={text[:300]!r}. "
                    "Add a matching entry under transaction.popups in the field map."
                )
            if rule.treat_as_error:
                self.session.screenshot("popup-error")
                raise SubmissionRejectedError(
                    f"SAP refused the entry: {title!r} -- {text[:300]}"
                )
            log.info("answering dialog %r with rule %r", title, rule.description or rule.press)
            if rule.press:
                self.session.press(render(rule.press, context))
            elif rule.vkey is not None:
                self.session.send_vkey(rule.vkey, window="wnd[1]")
        raise TransactionError(
            f"a SAP dialog kept reappearing after {self.options.max_popup_rounds} "
            "attempts; aborting rather than clicking in a loop"
        )

    def _match_popup(self, title: str, text: str) -> PopupRule | None:
        for rule in self.tx.popups:
            if rule.match_title and not rule.match_title.search(title):
                continue
            if rule.match_text and not rule.match_text.search(text):
                continue
            return rule
        return None

    # -- row entry ---------------------------------------------------------- #

    def enter_rows(self, rows: list[WellProduction], context: dict[str, str]) -> int:
        entry = self.tx.entry
        if entry.type == "table_control":
            return self._enter_table_control(rows, context, entry)
        if entry.type == "alv_grid":
            return self._enter_alv_grid(rows, context, entry)
        return self._enter_field_loop(rows, context, entry)

    def _cell_id(self, entry: EntryConfig, binding: ColumnBinding, row_in_page: int) -> str:
        return f"{entry.id}/{binding.element}[{binding.column_index},{row_in_page}]"

    def _values_for(self, row: WellProduction, entry: EntryConfig) -> list[tuple[ColumnBinding, str]]:
        out: list[tuple[ColumnBinding, str]] = []
        for name, binding in entry.columns.items():
            if name == "well":
                value = row.sap_well
            elif name == "remarks":
                value = row.remarks
            else:
                value = self._quantity_text(row, name)
            out.append((binding, value))
        # Always type the key first: SAP validates the well and may repaint the row.
        out.sort(key=lambda item: 0 if item[0].measure == "well" else 1)
        return out

    def _enter_table_control(
        self, rows: list[WellProduction], context: dict[str, str], entry: EntryConfig
    ) -> int:
        per_page = entry.rows_per_page
        current_page = -1
        entered = 0

        for index, row in enumerate(rows):
            page, row_in_page = divmod(index, per_page)
            if page != current_page:
                if page > 0:
                    self._scroll_table(entry, page * per_page)
                current_page = page

            target_row = row_in_page + entry.first_row_index
            for binding, value in self._values_for(row, entry):
                self.session.set_text(self._cell_id(entry, binding, target_row), value)

            if entry.confirm_row_vkey is not None:
                self.session.send_vkey(entry.confirm_row_vkey)
                self.handle_popups(context)
                self._raise_on_error(f"entering well {row.sap_well}")

            row.status = RowStatus.PENDING
            entered += 1
            log.debug("typed row %d/%d: %s", index + 1, len(rows), row.describe())

        return entered

    def _scroll_table(self, entry: EntryConfig, position: int) -> None:
        """Move a table control down so the next block of rows is addressable."""
        table = self.session.find(entry.id)
        try:
            table.verticalScrollbar.position = position
            log.debug("scrolled %s to row %d", entry.id, position)
            return
        except Exception as exc:
            log.debug("scrollbar move failed on %s (%s)", entry.id, exc)
        if entry.scroll_vkey is not None:
            self.session.send_vkey(entry.scroll_vkey)
            return
        raise TransactionError(
            f"could not scroll table control {entry.id} to row {position}. Set "
            "transaction.entry.scroll_vkey (usually 82 for Page Down) in the field map."
        )

    def _enter_alv_grid(
        self, rows: list[WellProduction], context: dict[str, str], entry: EntryConfig
    ) -> int:
        grid = self.session.find(entry.id)
        entered = 0
        visible = _int_attr(grid, "visibleRowCount", 0)

        for index, row in enumerate(rows):
            if visible and index >= visible:
                try:
                    grid.firstVisibleRow = max(0, index - visible + 1)
                except Exception as exc:  # pragma: no cover - grid dependent
                    log.debug("could not scroll the grid: %s", exc)

            for binding, value in self._values_for(row, entry):
                try:
                    grid.setCurrentCell(index, binding.element)
                    grid.modifyCell(index, binding.element, value)
                except Exception as exc:
                    self.session.screenshot("alv-entry-failed")
                    raise TransactionError(
                        f"could not write {value!r} into ALV column "
                        f"{binding.element!r} at row {index}: {exc}"
                    ) from exc

            if entry.confirm_row_vkey is not None:
                self.session.send_vkey(entry.confirm_row_vkey)
                self.handle_popups(context)
                self._raise_on_error(f"entering well {row.sap_well}")
                grid = self.session.find(entry.id)

            entered += 1
            log.debug("typed grid row %d/%d: %s", index + 1, len(rows), row.describe())

        return entered

    def _enter_field_loop(
        self, rows: list[WellProduction], context: dict[str, str], entry: EntryConfig
    ) -> int:
        entered = 0
        for index, row in enumerate(rows):
            row_context = self._row_context(context, row, index)
            self.run_steps(entry.per_row_steps, row_context, f"entry.per_row_steps[{index}]")
            self._raise_on_error(f"entering well {row.sap_well}")
            if entry.per_row_save:
                result = self._save(row_context)
                row.status = (
                    RowStatus.SUBMITTED if result.submitted else RowStatus.REJECTED
                )
                row.message = result.status_message
            entered += 1
        return entered

    # -- saving ------------------------------------------------------------- #

    def _raise_on_error(self, during: str) -> None:
        status = self.session.status(self.tx.status_bar_id)
        if status.is_error:
            self.session.screenshot("entry-error")
            raise SubmissionRejectedError(f"SAP error while {during}: {status.describe()}")
        if status.is_warning:
            log.warning("SAP warning while %s: %s", during, status.describe())

    def _save(self, context: dict[str, str]) -> SubmissionResult:
        self.run_steps(self.tx.save_steps, context, "save_steps")
        self.handle_popups(context)
        status = self.session.status(self.tx.status_bar_id)
        return self._interpret_save(status)

    def _interpret_save(self, status: StatusMessage) -> SubmissionResult:
        message = status.text

        if status.is_error:
            shot = self.session.screenshot("save-rejected")
            raise SubmissionRejectedError(
                f"SAP did not save the DPR: {status.describe()}"
                + (f" (screenshot: {shot})" if shot else "")
            )

        matched = any(p.search(message) for p in self.tx.success_patterns)
        if not matched:
            shot = self.session.screenshot("save-unrecognised")
            raise TransactionError(
                "the save produced a status message the agent does not recognise: "
                f"{status.describe()!r}. Treating it as NOT saved. Add the message to "
                "transaction.success_patterns once you have confirmed in SAP what it "
                "means." + (f" (screenshot: {shot})" if shot else "")
            )

        document_number = ""
        if self.tx.document_regex:
            found = self.tx.document_regex.search(message)
            if found:
                groups = found.groupdict()
                document_number = clean(groups.get("document") or found.group(0))

        log.info("SAP accepted the DPR: %s", status.describe())
        return SubmissionResult(
            submitted=True,
            document_number=document_number,
            documents=[document_number] if document_number else [],
            status_type=status.type,
            status_message=message,
        )

    # -- public entry point -------------------------------------------------- #

    def submit(self, document: DprDocument) -> SubmissionResult:
        """Run the whole transaction for ``document`` and report what SAP said."""
        context = self._base_context(document)

        self.session.start_transaction(self.tx.code)
        self.handle_popups(context)
        self.run_steps(self.tx.open_steps, context, "open_steps")

        chunks = _chunk(document.rows, self.tx.max_rows_per_document)
        results: list[SubmissionResult] = []

        for chunk_no, chunk in enumerate(chunks, start=1):
            if chunk_no > 1:
                log.info("starting document %d of %d", chunk_no, len(chunks))
                self.session.start_transaction(self.tx.code)
                self.handle_popups(context)
                self.run_steps(self.tx.open_steps, context, "open_steps")

            self.run_steps(self.tx.selection_steps, context, "selection_steps")
            self._raise_on_error("opening the DPR entry screen")

            entered = self.enter_rows(chunk, context)
            log.info("entered %d well rows", entered)

            if self.options.dry_run or self.options.stop_before_save:
                log.warning(
                    "DRY RUN: %d rows are on the screen but the save step was skipped",
                    entered,
                )
                self._abandon(context)
                results.append(
                    SubmissionResult(
                        submitted=False,
                        status_type="I",
                        status_message=f"dry run -- {entered} rows entered, not saved",
                        rows_entered=entered,
                    )
                )
                continue

            if self.tx.entry.per_row_save:
                result = SubmissionResult(
                    submitted=True,
                    status_type="S",
                    status_message=f"{entered} wells saved individually",
                    rows_entered=entered,
                )
            else:
                result = self._save(context)
                result.rows_entered = entered

            for row in chunk:
                if row.status is RowStatus.PENDING:
                    row.status = (
                        RowStatus.SUBMITTED if result.submitted else RowStatus.REJECTED
                    )
            results.append(result)

            self.run_steps(self.tx.exit_steps, context, "exit_steps")

        return _combine(results)

    def _abandon(self, context: dict[str, str]) -> None:
        """Leave the transaction without saving (dry run / after a failure)."""
        try:
            self.session.send_vkey(15)  # Shift+F3, exit
            self.handle_popups(context)
        except Exception as exc:  # pragma: no cover - best effort
            log.debug("could not leave the transaction cleanly: %s", exc)


def _int_attr(obj: Any, name: str, default: int) -> int:
    try:
        return int(getattr(obj, name))
    except Exception:
        return default


def _chunk(rows: list[WellProduction], size: int) -> list[list[WellProduction]]:
    if size <= 0 or len(rows) <= size:
        return [rows]
    return [rows[i : i + size] for i in range(0, len(rows), size)]


def _combine(results: list[SubmissionResult]) -> SubmissionResult:
    if len(results) == 1:
        return results[0]
    documents = [d for r in results for d in r.documents]
    return SubmissionResult(
        submitted=all(r.submitted for r in results),
        document_number=", ".join(documents),
        documents=documents,
        status_type=results[-1].status_type if results else "",
        status_message="; ".join(r.status_message for r in results if r.status_message),
        rows_entered=sum(r.rows_entered for r in results),
    )
