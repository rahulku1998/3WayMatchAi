"""Configuration loading and validation.

Everything site-specific lives in YAML: mailbox search terms, workbook column
aliases, well-master mapping, and -- most importantly -- the SAP GUI element ids
of the DPR transaction screen. Nothing about a particular SAP system is
hard-coded in Python, because screen element ids differ between installations
and even between releases of the same transaction.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .errors import ConfigError, CredentialError

log = logging.getLogger(__name__)

# --------------------------------------------------------------------------- #
# small typed-access helpers
# --------------------------------------------------------------------------- #


def _req(data: dict[str, Any], key: str, where: str) -> Any:
    if key not in data or data[key] is None:
        raise ConfigError(f"{where}: missing required key {key!r}")
    return data[key]


def _as_dict(value: Any, where: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"{where}: expected a mapping, got {type(value).__name__}")
    return value


def _as_list(value: Any, where: str) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, (str, bytes)):
        raise ConfigError(f"{where}: expected a list, got a string")
    if not isinstance(value, list):
        raise ConfigError(f"{where}: expected a list, got {type(value).__name__}")
    return value


def _as_str_list(value: Any, where: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    return [str(v) for v in _as_list(value, where)]


def _compile(patterns: list[str], where: str) -> list[re.Pattern[str]]:
    out = []
    for pat in patterns:
        try:
            out.append(re.compile(pat, re.IGNORECASE))
        except re.error as exc:
            raise ConfigError(f"{where}: invalid regex {pat!r}: {exc}") from exc
    return out


def _expand(value: str) -> str:
    """Expand ``${ENV_VAR}`` references inside a config string."""
    return re.sub(
        r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}",
        lambda m: os.environ.get(m.group(1), ""),
        value,
    )


# --------------------------------------------------------------------------- #
# credentials
# --------------------------------------------------------------------------- #


def resolve_secret(reference: str | None, *, purpose: str = "secret") -> str:
    """Resolve a secret reference to its value.

    Supported forms:

    ``env:SAP_PASSWORD``
        Read from an environment variable.
    ``keyring:service/username``
        Read from the OS credential store (Windows Credential Manager) via the
        optional ``keyring`` package.
    ``prompt``
        Ask on the terminal (interactive use only).
    ``sso`` / ``none`` / empty
        No secret -- SAP GUI single sign-on or a pre-authenticated session.

    A literal password in the config file is deliberately *not* supported.
    """
    if not reference or reference.lower() in {"sso", "none"}:
        return ""

    scheme, _, rest = reference.partition(":")
    scheme = scheme.strip().lower()

    if scheme == "env":
        name = rest.strip()
        if not name:
            raise CredentialError(f"{purpose}: 'env:' reference has no variable name")
        value = os.environ.get(name)
        if not value:
            raise CredentialError(
                f"{purpose}: environment variable {name!r} is not set or empty"
            )
        return value

    if scheme == "keyring":
        try:
            import keyring  # type: ignore[import-not-found]
        except ImportError as exc:  # pragma: no cover - depends on host
            raise CredentialError(
                f"{purpose}: keyring reference used but the 'keyring' package "
                "is not installed (pip install keyring)"
            ) from exc
        service, _, user = rest.partition("/")
        if not service or not user:
            raise CredentialError(
                f"{purpose}: keyring reference must be 'keyring:service/username'"
            )
        value = keyring.get_password(service, user)
        if not value:
            raise CredentialError(
                f"{purpose}: no keyring entry for service={service!r} user={user!r}"
            )
        return value

    if reference.strip().lower() == "prompt":
        import getpass

        return getpass.getpass(f"{purpose}: ")

    raise CredentialError(
        f"{purpose}: unsupported secret reference {reference!r}. "
        "Use env:NAME, keyring:service/user, prompt, or sso."
    )


# --------------------------------------------------------------------------- #
# config sections
# --------------------------------------------------------------------------- #


@dataclass
class RunConfig:
    """Global run behaviour."""

    dry_run: bool = True
    #: Production day relative to the mail's received date. DPR mails that land
    #: on the 28th at 09:30 normally report the 27th, hence -1.
    production_date_offset_days: int = -1
    work_dir: Path = Path("./var/dpr")
    log_dir: Path = Path("./var/log")
    screenshot_dir: Path = Path("./var/screenshots")
    keep_downloads_days: int = 90
    fail_on_warnings: bool = False

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RunConfig:
        d = _as_dict(data, "run")
        return cls(
            dry_run=bool(d.get("dry_run", True)),
            production_date_offset_days=int(d.get("production_date_offset_days", -1)),
            work_dir=Path(_expand(str(d.get("work_dir", "./var/dpr")))),
            log_dir=Path(_expand(str(d.get("log_dir", "./var/log")))),
            screenshot_dir=Path(_expand(str(d.get("screenshot_dir", "./var/screenshots")))),
            keep_downloads_days=int(d.get("keep_downloads_days", 90)),
            fail_on_warnings=bool(d.get("fail_on_warnings", False)),
        )


@dataclass
class MailConfig:
    """How to find the DPR mail and pull its attachment."""

    source: str = "outlook"  # outlook | folder
    store: str = ""  # Outlook account/store name; empty = default
    folder_path: str = "Inbox"  # e.g. "Inbox/Production Reports"
    watch_dir: Path | None = None  # used when source == "folder"
    lookback_hours: int = 18
    subject_patterns: list[re.Pattern[str]] = field(default_factory=list)
    sender_patterns: list[re.Pattern[str]] = field(default_factory=list)
    attachment_patterns: list[re.Pattern[str]] = field(default_factory=list)
    require_unread: bool = False
    mark_as_read: bool = False
    move_to_folder: str = ""
    pick: str = "latest"  # latest | earliest
    expected_arrival: str = "09:30"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MailConfig:
        d = _as_dict(data, "mail")
        source = str(d.get("source", "outlook")).lower()
        if source not in {"outlook", "folder"}:
            raise ConfigError(f"mail.source: expected 'outlook' or 'folder', got {source!r}")

        watch_dir = d.get("watch_dir")
        if source == "folder" and not watch_dir:
            raise ConfigError("mail.watch_dir is required when mail.source is 'folder'")

        pick = str(d.get("pick", "latest")).lower()
        if pick not in {"latest", "earliest"}:
            raise ConfigError(f"mail.pick: expected 'latest' or 'earliest', got {pick!r}")

        subject = _as_str_list(d.get("subject_patterns"), "mail.subject_patterns")
        attach = _as_str_list(
            d.get("attachment_patterns", [r"\.xlsx?$"]), "mail.attachment_patterns"
        )
        if not subject:
            raise ConfigError(
                "mail.subject_patterns must list at least one regex that identifies "
                "the DPR mail (e.g. 'daily production report')"
            )

        senders = _as_str_list(d.get("sender_patterns"), "mail.sender_patterns")
        if senders and source == "folder":
            # A watched directory has no sender to check against, so enforcing an
            # address allowlist there would reject every file. Say so once rather
            # than failing at 09:45 with "no DPR mail found".
            log.warning(
                "mail.sender_patterns is ignored when mail.source is 'folder' -- "
                "a dropped file has no sender. Restrict who can write to %s instead.",
                watch_dir,
            )
            senders = []

        return cls(
            source=source,
            store=str(d.get("store", "")),
            folder_path=str(d.get("folder_path", "Inbox")),
            watch_dir=Path(_expand(str(watch_dir))) if watch_dir else None,
            lookback_hours=int(d.get("lookback_hours", 18)),
            subject_patterns=_compile(subject, "mail.subject_patterns"),
            sender_patterns=_compile(senders, "mail.sender_patterns"),
            attachment_patterns=_compile(attach, "mail.attachment_patterns"),
            require_unread=bool(d.get("require_unread", False)),
            mark_as_read=bool(d.get("mark_as_read", False)),
            move_to_folder=str(d.get("move_to_folder", "")),
            pick=pick,
            expected_arrival=str(d.get("expected_arrival", "09:30")),
        )


@dataclass
class MeasureConfig:
    """One numeric column of the DPR (oil, gas, water, hours, ...)."""

    name: str
    aliases: list[str]
    required: bool = True
    decimals: int = 3
    min_value: float | None = 0.0
    max_value: float | None = None
    blank_as_zero: bool = True

    @classmethod
    def from_dict(cls, name: str, data: dict[str, Any]) -> MeasureConfig:
        d = _as_dict(data, f"excel.measures.{name}")
        aliases = _as_str_list(d.get("aliases", [name]), f"excel.measures.{name}.aliases")
        if not aliases:
            raise ConfigError(f"excel.measures.{name}.aliases must not be empty")
        return cls(
            name=name,
            aliases=aliases,
            required=bool(d.get("required", True)),
            decimals=int(d.get("decimals", 3)),
            min_value=(None if d.get("min_value", 0.0) is None else float(d.get("min_value", 0.0))),
            max_value=(None if d.get("max_value") is None else float(d["max_value"])),
            blank_as_zero=bool(d.get("blank_as_zero", True)),
        )


@dataclass
class ExcelConfig:
    """How to read the workbook."""

    sheet: str = ""  # empty = auto-detect the sheet with the best header match
    header_scan_rows: int = 40
    well_aliases: list[str] = field(default_factory=lambda: ["well", "well no", "well name"])
    remarks_aliases: list[str] = field(default_factory=lambda: ["remark", "remarks", "status"])
    measures: list[MeasureConfig] = field(default_factory=list)
    stop_row_patterns: list[re.Pattern[str]] = field(default_factory=list)
    blank_rows_end_table: int = 3
    date_label_aliases: list[str] = field(
        default_factory=lambda: ["date", "production date", "report date", "for the date"]
    )
    date_cell: str = ""  # explicit override, e.g. "B3"
    dayfirst: bool = True
    null_tokens: list[str] = field(
        default_factory=lambda: ["", "-", "--", "nil", "n/a", "na", "none", "shut in", "si"]
    )
    verify_totals: bool = True
    totals_tolerance: float = 0.01
    max_wells: int = 2000

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ExcelConfig:
        d = _as_dict(data, "excel")
        measures_raw = _as_dict(d.get("measures"), "excel.measures")
        if not measures_raw:
            raise ConfigError(
                "excel.measures must define at least one production measure "
                "(e.g. oil / gas / water)"
            )
        measures = [MeasureConfig.from_dict(k, v) for k, v in measures_raw.items()]

        well_aliases = _as_str_list(
            d.get("well_aliases", ["well", "well no", "well name"]), "excel.well_aliases"
        )
        if not well_aliases:
            raise ConfigError("excel.well_aliases must not be empty")

        stop = _as_str_list(
            d.get("stop_row_patterns", [r"^total", r"^grand\s*total", r"^sum\b"]),
            "excel.stop_row_patterns",
        )
        return cls(
            sheet=str(d.get("sheet", "")),
            header_scan_rows=int(d.get("header_scan_rows", 40)),
            well_aliases=well_aliases,
            remarks_aliases=_as_str_list(
                d.get("remarks_aliases", ["remark", "remarks", "status"]),
                "excel.remarks_aliases",
            ),
            measures=measures,
            stop_row_patterns=_compile(stop, "excel.stop_row_patterns"),
            blank_rows_end_table=int(d.get("blank_rows_end_table", 3)),
            date_label_aliases=_as_str_list(
                d.get(
                    "date_label_aliases",
                    ["date", "production date", "report date", "for the date"],
                ),
                "excel.date_label_aliases",
            ),
            date_cell=str(d.get("date_cell", "")),
            dayfirst=bool(d.get("dayfirst", True)),
            null_tokens=[
                str(t).strip().lower()
                for t in _as_str_list(
                    d.get(
                        "null_tokens",
                        ["", "-", "--", "nil", "n/a", "na", "none", "shut in", "si"],
                    ),
                    "excel.null_tokens",
                )
            ],
            verify_totals=bool(d.get("verify_totals", True)),
            totals_tolerance=float(d.get("totals_tolerance", 0.01)),
            max_wells=int(d.get("max_wells", 2000)),
        )

    def measure(self, name: str) -> MeasureConfig | None:
        for m in self.measures:
            if m.name == name:
                return m
        return None


@dataclass
class WellsConfig:
    """Workbook well name -> SAP well id mapping policy."""

    master_file: Path | None = None
    on_unknown: str = "fail"  # fail | skip | passthrough
    on_duplicate: str = "fail"  # fail | sum | first
    skip_zero_rows: bool = False
    normalise_regex: str = ""
    normalise_replacement: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WellsConfig:
        d = _as_dict(data, "wells")
        on_unknown = str(d.get("on_unknown", "fail")).lower()
        if on_unknown not in {"fail", "skip", "passthrough"}:
            raise ConfigError(
                f"wells.on_unknown: expected fail|skip|passthrough, got {on_unknown!r}"
            )
        on_duplicate = str(d.get("on_duplicate", "fail")).lower()
        if on_duplicate not in {"fail", "sum", "first"}:
            raise ConfigError(
                f"wells.on_duplicate: expected fail|sum|first, got {on_duplicate!r}"
            )
        master = d.get("master_file")
        norm = str(d.get("normalise_regex", ""))
        if norm:
            _compile([norm], "wells.normalise_regex")
        return cls(
            master_file=Path(_expand(str(master))) if master else None,
            on_unknown=on_unknown,
            on_duplicate=on_duplicate,
            skip_zero_rows=bool(d.get("skip_zero_rows", False)),
            normalise_regex=norm,
            normalise_replacement=str(d.get("normalise_replacement", "")),
        )


@dataclass
class SapConnectionConfig:
    """How to reach a scriptable SAP GUI session."""

    mode: str = "attach"  # attach | launch
    sap_logon_id: str = ""
    saplogon_path: str = r"C:\Program Files (x86)\SAP\FrontEnd\SAPgui\saplogon.exe"
    connection_index: int = 0
    session_index: int = 0
    client: str = ""
    user: str = ""
    password_ref: str = "sso"
    language: str = "EN"
    startup_timeout_seconds: int = 60
    step_delay_ms: int = 0

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SapConnectionConfig:
        d = _as_dict(data, "sap.connection")
        mode = str(d.get("mode", "attach")).lower()
        if mode not in {"attach", "launch"}:
            raise ConfigError(f"sap.connection.mode: expected attach|launch, got {mode!r}")
        if mode == "launch" and not d.get("sap_logon_id"):
            raise ConfigError(
                "sap.connection.sap_logon_id is required when mode is 'launch' "
                "(the entry name shown in SAP Logon)"
            )
        return cls(
            mode=mode,
            sap_logon_id=str(d.get("sap_logon_id", "")),
            saplogon_path=str(
                d.get(
                    "saplogon_path",
                    r"C:\Program Files (x86)\SAP\FrontEnd\SAPgui\saplogon.exe",
                )
            ),
            connection_index=int(d.get("connection_index", 0)),
            session_index=int(d.get("session_index", 0)),
            client=str(d.get("client", "")),
            user=_expand(str(d.get("user", ""))),
            password_ref=str(d.get("password_ref", "sso")),
            language=str(d.get("language", "EN")),
            startup_timeout_seconds=int(d.get("startup_timeout_seconds", 60)),
            step_delay_ms=int(d.get("step_delay_ms", 0)),
        )


@dataclass
class FieldStep:
    """A single scripted action on the SAP screen."""

    action: str
    id: str = ""
    value: str = ""
    vkey: int = 0
    optional: bool = False
    description: str = ""

    VALID_ACTIONS = {
        "set_text",
        "set_checkbox",
        "select_radio",
        "press",
        "send_vkey",
        "select_tab",
        "select_combo",
        "assert_text",
        "maximize",
    }

    @classmethod
    def from_dict(cls, data: Any, where: str) -> FieldStep:
        d = _as_dict(data, where)
        action = str(_req(d, "action", where)).lower()
        if action not in cls.VALID_ACTIONS:
            raise ConfigError(
                f"{where}.action: {action!r} is not one of "
                f"{sorted(cls.VALID_ACTIONS)}"
            )
        needs_id = action in {
            "set_text",
            "set_checkbox",
            "select_radio",
            "press",
            "select_tab",
            "select_combo",
            "assert_text",
        }
        if needs_id and not d.get("id"):
            raise ConfigError(f"{where}: action {action!r} requires an 'id'")
        if action == "send_vkey" and "vkey" not in d:
            raise ConfigError(f"{where}: action 'send_vkey' requires a 'vkey'")
        return cls(
            action=action,
            id=str(d.get("id", "")),
            value="" if d.get("value") is None else str(d.get("value")),
            vkey=int(d.get("vkey", 0)),
            optional=bool(d.get("optional", False)),
            description=str(d.get("description", "")),
        )


@dataclass
class ColumnBinding:
    """Where one measure lives in the SAP entry grid."""

    measure: str
    element: str  # table control child id prefix, or ALV column name
    column_index: int = 0  # table control column position (ignored for ALV)

    @classmethod
    def from_dict(cls, measure: str, data: Any, where: str) -> ColumnBinding:
        if isinstance(data, str):
            return cls(measure=measure, element=data)
        d = _as_dict(data, where)
        return cls(
            measure=measure,
            element=str(_req(d, "element", where)),
            column_index=int(d.get("column_index", 0)),
        )


@dataclass
class EntryConfig:
    """How well rows are typed into the transaction."""

    type: str = "table_control"  # table_control | alv_grid | field_loop
    id: str = ""
    columns: dict[str, ColumnBinding] = field(default_factory=dict)
    rows_per_page: int = 0
    first_row_index: int = 0
    confirm_row_vkey: int | None = None
    scroll_vkey: int | None = None
    per_row_steps: list[FieldStep] = field(default_factory=list)
    per_row_save: bool = False

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> EntryConfig:
        d = _as_dict(data, "transaction.entry")
        etype = str(d.get("type", "table_control")).lower()
        if etype not in {"table_control", "alv_grid", "field_loop"}:
            raise ConfigError(
                "transaction.entry.type: expected table_control|alv_grid|field_loop, "
                f"got {etype!r}"
            )
        columns_raw = _as_dict(d.get("columns"), "transaction.entry.columns")
        columns = {
            name: ColumnBinding.from_dict(name, spec, f"transaction.entry.columns.{name}")
            for name, spec in columns_raw.items()
        }
        if etype in {"table_control", "alv_grid"}:
            if not d.get("id"):
                raise ConfigError(f"transaction.entry.id is required for type {etype!r}")
            if "well" not in columns:
                raise ConfigError(
                    "transaction.entry.columns must contain a 'well' binding so the "
                    "agent knows where to type the well id"
                )
        if etype == "table_control" and int(d.get("rows_per_page", 0)) <= 0:
            raise ConfigError(
                "transaction.entry.rows_per_page must be a positive number of visible "
                "rows for a table control (count them on the screen)"
            )
        per_row = [
            FieldStep.from_dict(s, f"transaction.entry.per_row_steps[{i}]")
            for i, s in enumerate(_as_list(d.get("per_row_steps"), "transaction.entry.per_row_steps"))
        ]
        if etype == "field_loop" and not per_row:
            raise ConfigError(
                "transaction.entry.per_row_steps is required for type 'field_loop'"
            )
        confirm = d.get("confirm_row_vkey")
        scroll = d.get("scroll_vkey")
        return cls(
            type=etype,
            id=str(d.get("id", "")),
            columns=columns,
            rows_per_page=int(d.get("rows_per_page", 0)),
            first_row_index=int(d.get("first_row_index", 0)),
            confirm_row_vkey=None if confirm is None else int(confirm),
            scroll_vkey=None if scroll is None else int(scroll),
            per_row_steps=per_row,
            per_row_save=bool(d.get("per_row_save", False)),
        )


@dataclass
class PopupRule:
    """How to answer a modal window that SAP throws up mid-flow."""

    match_title: re.Pattern[str] | None = None
    match_text: re.Pattern[str] | None = None
    press: str = ""
    vkey: int | None = None
    treat_as_error: bool = False
    description: str = ""

    @classmethod
    def from_dict(cls, data: Any, where: str) -> PopupRule:
        d = _as_dict(data, where)
        title = d.get("match_title")
        text = d.get("match_text")
        if not title and not text:
            raise ConfigError(f"{where}: needs match_title and/or match_text")
        if not d.get("press") and d.get("vkey") is None and not d.get("treat_as_error"):
            raise ConfigError(
                f"{where}: needs 'press' (button id), 'vkey', or treat_as_error: true"
            )
        return cls(
            match_title=_compile([str(title)], f"{where}.match_title")[0] if title else None,
            match_text=_compile([str(text)], f"{where}.match_text")[0] if text else None,
            press=str(d.get("press", "")),
            vkey=None if d.get("vkey") is None else int(d["vkey"]),
            treat_as_error=bool(d.get("treat_as_error", False)),
            description=str(d.get("description", "")),
        )


@dataclass
class TransactionConfig:
    """The scripted flow of the DPR transaction itself."""

    code: str = "JPRA_DPR"
    date_format: str = "%d.%m.%Y"
    open_steps: list[FieldStep] = field(default_factory=list)
    selection_steps: list[FieldStep] = field(default_factory=list)
    entry: EntryConfig = field(default_factory=EntryConfig)
    save_steps: list[FieldStep] = field(default_factory=list)
    exit_steps: list[FieldStep] = field(default_factory=list)
    popups: list[PopupRule] = field(default_factory=list)
    success_patterns: list[re.Pattern[str]] = field(default_factory=list)
    document_regex: re.Pattern[str] | None = None
    status_bar_id: str = "wnd[0]/sbar"
    max_rows_per_document: int = 0

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TransactionConfig:
        d = _as_dict(data, "transaction")
        code = str(d.get("code", "JPRA_DPR")).strip()
        if not code:
            raise ConfigError("transaction.code must not be empty")

        def steps(key: str) -> list[FieldStep]:
            return [
                FieldStep.from_dict(s, f"transaction.{key}[{i}]")
                for i, s in enumerate(_as_list(d.get(key), f"transaction.{key}"))
            ]

        save_steps = steps("save_steps")
        if not save_steps:
            raise ConfigError(
                "transaction.save_steps must not be empty -- the agent has to know how "
                "to post the document (usually a send_vkey with vkey 11 for Ctrl+S)"
            )
        success = _as_str_list(d.get("success_patterns"), "transaction.success_patterns")
        if not success:
            raise ConfigError(
                "transaction.success_patterns must list at least one regex that matches "
                "the SAP status-bar message shown after a successful save"
            )
        doc_re = d.get("document_regex")
        return cls(
            code=code,
            date_format=str(d.get("date_format", "%d.%m.%Y")),
            open_steps=steps("open_steps"),
            selection_steps=steps("selection_steps"),
            entry=EntryConfig.from_dict(_as_dict(d.get("entry"), "transaction.entry")),
            save_steps=save_steps,
            exit_steps=steps("exit_steps"),
            popups=[
                PopupRule.from_dict(p, f"transaction.popups[{i}]")
                for i, p in enumerate(_as_list(d.get("popups"), "transaction.popups"))
            ],
            success_patterns=_compile(success, "transaction.success_patterns"),
            document_regex=(
                _compile([str(doc_re)], "transaction.document_regex")[0] if doc_re else None
            ),
            status_bar_id=str(d.get("status_bar_id", "wnd[0]/sbar")),
            max_rows_per_document=int(d.get("max_rows_per_document", 0)),
        )


@dataclass
class SapConfig:
    connection: SapConnectionConfig = field(default_factory=SapConnectionConfig)
    transaction: TransactionConfig = field(default_factory=TransactionConfig)
    variables: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any], field_map: dict[str, Any] | None) -> SapConfig:
        d = _as_dict(data, "sap")
        tx_raw = _as_dict(field_map, "field_map") if field_map is not None else None
        if tx_raw is None:
            tx_raw = _as_dict(d.get("transaction"), "sap.transaction")
        if not tx_raw:
            raise ConfigError(
                "No SAP field map found. Point 'sap.field_map_file' at the YAML you "
                "produced with `sap-dpr discover`, or inline it under 'sap.transaction'."
            )
        # The field map file may wrap the flow under a 'transaction' key.
        if "transaction" in tx_raw:
            tx_raw = _as_dict(tx_raw["transaction"], "field_map.transaction")
        variables = {
            str(k): _expand(str(v))
            for k, v in _as_dict(d.get("variables"), "sap.variables").items()
        }
        return cls(
            connection=SapConnectionConfig.from_dict(_as_dict(d.get("connection"), "sap.connection")),
            transaction=TransactionConfig.from_dict(tx_raw),
            variables=variables,
        )


@dataclass
class LedgerConfig:
    path: Path = Path("./var/dpr_ledger.sqlite3")
    resubmit_policy: str = "block"  # block | allow | warn

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LedgerConfig:
        d = _as_dict(data, "ledger")
        policy = str(d.get("resubmit_policy", "block")).lower()
        if policy not in {"block", "allow", "warn"}:
            raise ConfigError(
                f"ledger.resubmit_policy: expected block|allow|warn, got {policy!r}"
            )
        return cls(
            path=Path(_expand(str(d.get("path", "./var/dpr_ledger.sqlite3")))),
            resubmit_policy=policy,
        )


@dataclass
class NotifyConfig:
    enabled: bool = False
    to: list[str] = field(default_factory=list)
    cc: list[str] = field(default_factory=list)
    on_success: bool = True
    on_failure: bool = True
    subject_prefix: str = "[SAP DPR]"
    send_mode: str = "send"  # send | draft

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> NotifyConfig:
        d = _as_dict(data, "notify")
        mode = str(d.get("send_mode", "send")).lower()
        if mode not in {"send", "draft"}:
            raise ConfigError(f"notify.send_mode: expected send|draft, got {mode!r}")
        enabled = bool(d.get("enabled", False))
        to = _as_str_list(d.get("to"), "notify.to")
        if enabled and not to:
            raise ConfigError("notify.to must list at least one recipient when enabled")
        return cls(
            enabled=enabled,
            to=to,
            cc=_as_str_list(d.get("cc"), "notify.cc"),
            on_success=bool(d.get("on_success", True)),
            on_failure=bool(d.get("on_failure", True)),
            subject_prefix=str(d.get("subject_prefix", "[SAP DPR]")),
            send_mode=mode,
        )


@dataclass
class AgentConfig:
    """Root configuration object."""

    run: RunConfig
    mail: MailConfig
    excel: ExcelConfig
    wells: WellsConfig
    sap: SapConfig
    ledger: LedgerConfig
    notify: NotifyConfig
    source_path: Path | None = None

    @classmethod
    def from_dict(
        cls, data: dict[str, Any], *, base_dir: Path | None = None, source: Path | None = None
    ) -> AgentConfig:
        d = _as_dict(data, "<root>")
        base = base_dir or Path.cwd()

        sap_raw = _as_dict(d.get("sap"), "sap")
        field_map: dict[str, Any] | None = None
        fm_ref = sap_raw.get("field_map_file")
        if fm_ref:
            fm_path = Path(_expand(str(fm_ref)))
            if not fm_path.is_absolute():
                fm_path = base / fm_path
            if not fm_path.exists():
                raise ConfigError(f"sap.field_map_file: {fm_path} does not exist")
            field_map = _as_dict(
                yaml.safe_load(fm_path.read_text(encoding="utf-8")), str(fm_path)
            )

        cfg = cls(
            run=RunConfig.from_dict(d.get("run", {})),
            mail=MailConfig.from_dict(d.get("mail", {})),
            excel=ExcelConfig.from_dict(d.get("excel", {})),
            wells=WellsConfig.from_dict(d.get("wells", {})),
            sap=SapConfig.from_dict(sap_raw, field_map),
            ledger=LedgerConfig.from_dict(d.get("ledger", {})),
            notify=NotifyConfig.from_dict(d.get("notify", {})),
            source_path=source,
        )
        cfg._resolve_paths(base)
        cfg._cross_validate()
        return cls_finalise(cfg)

    # -- internals ---------------------------------------------------------- #

    def _resolve_paths(self, base: Path) -> None:
        def rel(p: Path) -> Path:
            return p if p.is_absolute() else (base / p)

        self.run.work_dir = rel(self.run.work_dir)
        self.run.log_dir = rel(self.run.log_dir)
        self.run.screenshot_dir = rel(self.run.screenshot_dir)
        self.ledger.path = rel(self.ledger.path)
        if self.wells.master_file:
            self.wells.master_file = rel(self.wells.master_file)
        if self.mail.watch_dir:
            self.mail.watch_dir = rel(self.mail.watch_dir)

    def _cross_validate(self) -> None:
        """Catch mistakes that only show up when sections are read together."""
        bound = set(self.sap.transaction.entry.columns)
        measures = {m.name for m in self.excel.measures}
        unknown = bound - measures - {"well", "remarks"}
        if unknown:
            raise ConfigError(
                "transaction.entry.columns binds measures that excel.measures does not "
                f"define: {sorted(unknown)}. Define them under excel.measures or remove "
                "the binding."
            )
        required_unbound = {
            m.name for m in self.excel.measures if m.required
        } - bound
        if required_unbound and self.sap.transaction.entry.type != "field_loop":
            raise ConfigError(
                "these required measures have no SAP column binding: "
                f"{sorted(required_unbound)}. Add them to transaction.entry.columns, "
                "or set required: false under excel.measures."
            )


def cls_finalise(cfg: AgentConfig) -> AgentConfig:
    """Hook for post-construction normalisation (kept separate for testability)."""
    return cfg


def load_config(path: str | Path) -> AgentConfig:
    """Load and validate the agent configuration from a YAML file."""
    p = Path(path).expanduser()
    if not p.exists():
        raise ConfigError(f"config file not found: {p}")
    try:
        raw = yaml.safe_load(p.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"{p}: invalid YAML: {exc}") from exc
    if raw is None:
        raise ConfigError(f"{p}: file is empty")
    if not isinstance(raw, dict):
        raise ConfigError(f"{p}: top level must be a mapping")
    return AgentConfig.from_dict(raw, base_dir=p.parent.resolve(), source=p.resolve())
