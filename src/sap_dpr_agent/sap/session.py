"""Attach to (or start) a scriptable SAP GUI session and wrap it safely.

Everything here goes through the SAP GUI Scripting API -- the interface SAP
ships and supports for exactly this purpose. It drives the same screens a person
would use, so it inherits that user's authorisations: the agent can never post
something its SAP user is not allowed to post.
"""

from __future__ import annotations

import datetime as _dt
import logging
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..config import SapConnectionConfig, resolve_secret
from ..errors import (
    ElementNotFoundError,
    SapConnectionError,
    SapLoginError,
    SapScriptingDisabledError,
)
from ..util.logging_setup import register_secret
from ..util.text import clean

log = logging.getLogger(__name__)

# Virtual keys used by the flow; the full list lives in SAP note 587202.
VKEY_ENTER = 0
VKEY_F3_BACK = 3
VKEY_F8_EXECUTE = 8
VKEY_F12_CANCEL = 12
VKEY_CTRL_S_SAVE = 11
VKEY_SHIFT_F3_EXIT = 15

# Multiple-logon dialog options.
MULTI_LOGON_END_OTHERS = "wnd[1]/usr/radMULTI_LOGON_OPT1"
MULTI_LOGON_KEEP_OTHERS = "wnd[1]/usr/radMULTI_LOGON_OPT2"


@dataclass(frozen=True)
class StatusMessage:
    """The SAP status bar after an action."""

    type: str = ""  # S success, W warning, E error, A abort, I info
    text: str = ""
    message_id: str = ""
    number: str = ""

    @property
    def is_error(self) -> bool:
        return self.type.upper() in {"E", "A"}

    @property
    def is_warning(self) -> bool:
        return self.type.upper() == "W"

    @property
    def is_success(self) -> bool:
        return self.type.upper() == "S"

    def describe(self) -> str:
        code = f" [{self.message_id}{self.number}]" if self.message_id else ""
        return f"{self.type or '-'}{code}: {self.text}" if self.text else f"{self.type or '-'}: (no message)"


class SapSession:
    """A thin, logged wrapper over a ``GuiSession`` COM object.

    Every method is written against the scripting object model rather than
    pywin32 specifics, so the test suite can drive it with an in-process fake.
    """

    def __init__(
        self,
        com_session: Any,
        *,
        step_delay_ms: int = 0,
        screenshot_dir: Path | None = None,
        dry_run: bool = False,
    ) -> None:
        self._session = com_session
        self._delay = max(0, step_delay_ms) / 1000.0
        self._screenshot_dir = screenshot_dir
        self.dry_run = dry_run
        self.actions: list[str] = []

    # -- low level ---------------------------------------------------------- #

    @property
    def com(self) -> Any:
        return self._session

    def _pause(self) -> None:
        if self._delay:
            time.sleep(self._delay)

    def _record(self, action: str) -> None:
        self.actions.append(action)
        log.debug("sap: %s", action)

    def find(self, element_id: str, *, optional: bool = False) -> Any:
        """Resolve a screen element id, or raise :class:`ElementNotFoundError`."""
        try:
            element = self._session.findById(element_id)
        except Exception as exc:
            if optional:
                log.debug("optional element %s not present (%s)", element_id, exc)
                return None
            raise ElementNotFoundError(
                f"screen element {element_id!r} not found on the current screen "
                f"({self.where()}). Re-run `sap-dpr discover` on this screen and "
                "correct the field map."
            ) from exc
        if element is None and not optional:
            raise ElementNotFoundError(f"screen element {element_id!r} resolved to nothing")
        return element

    def exists(self, element_id: str) -> bool:
        return self.find(element_id, optional=True) is not None

    # -- actions ------------------------------------------------------------ #

    def set_text(self, element_id: str, value: str, *, optional: bool = False) -> bool:
        element = self.find(element_id, optional=optional)
        if element is None:
            return False
        element.text = value
        self._record(f"set_text {element_id} = {value!r}")
        self._pause()
        return True

    def set_checkbox(self, element_id: str, value: bool, *, optional: bool = False) -> bool:
        element = self.find(element_id, optional=optional)
        if element is None:
            return False
        element.selected = bool(value)
        self._record(f"set_checkbox {element_id} = {value}")
        self._pause()
        return True

    def select_radio(self, element_id: str, *, optional: bool = False) -> bool:
        element = self.find(element_id, optional=optional)
        if element is None:
            return False
        element.select()
        self._record(f"select_radio {element_id}")
        self._pause()
        return True

    def select_combo(self, element_id: str, key: str, *, optional: bool = False) -> bool:
        element = self.find(element_id, optional=optional)
        if element is None:
            return False
        element.key = key
        self._record(f"select_combo {element_id} = {key!r}")
        self._pause()
        return True

    def select_tab(self, element_id: str, *, optional: bool = False) -> bool:
        element = self.find(element_id, optional=optional)
        if element is None:
            return False
        element.select()
        self._record(f"select_tab {element_id}")
        self._pause()
        return True

    def press(self, element_id: str, *, optional: bool = False) -> bool:
        element = self.find(element_id, optional=optional)
        if element is None:
            return False
        element.press()
        self._record(f"press {element_id}")
        self._pause()
        return True

    def send_vkey(self, vkey: int, window: str = "wnd[0]") -> None:
        self.find(window).sendVKey(vkey)
        self._record(f"send_vkey {vkey} on {window}")
        self._pause()

    def get_text(self, element_id: str, *, optional: bool = False) -> str:
        element = self.find(element_id, optional=optional)
        if element is None:
            return ""
        return clean(getattr(element, "text", ""))

    def maximize(self, window: str = "wnd[0]") -> None:
        try:
            self.find(window).maximize()
            self._record(f"maximize {window}")
        except Exception as exc:  # pragma: no cover - cosmetic
            log.debug("could not maximize %s: %s", window, exc)

    def start_transaction(self, code: str) -> None:
        """Open a transaction from any screen (``/n`` cancels what is running)."""
        try:
            self._session.StartTransaction(code)
        except Exception:
            # Older/locked-down installations expose SendCommand only.
            self._session.SendCommand(f"/n{code}")
        self._record(f"start_transaction {code}")
        self._pause()
        log.info("opened transaction %s (now on %s)", code, self.where())

    # -- introspection ------------------------------------------------------ #

    def status(self, status_bar_id: str = "wnd[0]/sbar") -> StatusMessage:
        bar = self.find(status_bar_id, optional=True)
        if bar is None:
            return StatusMessage()
        return StatusMessage(
            type=clean(getattr(bar, "messageType", "")),
            text=clean(getattr(bar, "text", "")),
            message_id=clean(getattr(bar, "messageId", "")),
            number=clean(getattr(bar, "messageNumber", "")),
        )

    def window_count(self) -> int:
        try:
            return int(self._session.Children.Count)
        except Exception:  # pragma: no cover
            return 1

    def popup_open(self) -> bool:
        """True when a modal window (``wnd[1]`` or deeper) is on top."""
        return self.exists("wnd[1]")

    def window_title(self, window: str = "wnd[1]") -> str:
        element = self.find(window, optional=True)
        if element is None:
            return ""
        return clean(getattr(element, "text", ""))

    def window_text(self, window: str = "wnd[1]") -> str:
        """Concatenate the label texts inside a modal window."""
        element = self.find(window, optional=True)
        if element is None:
            return ""
        parts: list[str] = []
        self._collect_text(element, parts, depth=0)
        return " ".join(p for p in parts if p)

    def _collect_text(self, element: Any, parts: list[str], depth: int) -> None:
        if depth > 6 or len(parts) > 120:
            return
        text = clean(getattr(element, "text", ""))
        if text:
            parts.append(text)
        try:
            children = element.Children
            count = int(children.Count)
        except Exception:
            return
        for i in range(count):
            try:
                self._collect_text(children.Item(i), parts, depth + 1)
            except Exception:  # pragma: no cover
                continue

    def where(self) -> str:
        """A short 'you are here' string for logs and error messages."""
        try:
            info = self._session.Info
            return (
                f"{clean(info.SystemName)}/{clean(info.Client)} "
                f"tx={clean(info.Transaction)} program={clean(info.Program)} "
                f"screen={info.ScreenNumber}"
            )
        except Exception:  # pragma: no cover
            return "unknown screen"

    def screenshot(self, name: str) -> Path | None:
        """Capture the active window; used whenever something goes wrong."""
        if self._screenshot_dir is None:
            return None
        try:
            self._screenshot_dir.mkdir(parents=True, exist_ok=True)
            stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
            path = self._screenshot_dir / f"{stamp}_{name}.png"
            self.find("wnd[0]").hardCopy(str(path))
            log.info("screenshot written to %s", path)
            return path
        except Exception as exc:
            log.debug("could not take a screenshot: %s", exc)
            return None


# --------------------------------------------------------------------------- #
# connecting
# --------------------------------------------------------------------------- #


def _scripting_engine() -> Any:
    try:
        import win32com.client  # type: ignore[import-not-found]
    except ImportError as exc:
        raise SapConnectionError(
            "SAP GUI scripting needs pywin32 on Windows (pip install pywin32)"
        ) from exc

    try:
        sapgui = win32com.client.GetObject("SAPGUI")
    except Exception as exc:
        raise SapConnectionError(
            "SAP Logon is not running (the 'SAPGUI' automation object is not "
            "available). Start SAP Logon first, or set sap.connection.mode: launch."
        ) from exc

    try:
        engine = sapgui.GetScriptingEngine
    except Exception as exc:
        raise SapScriptingDisabledError(
            "SAP GUI scripting is disabled on this client. Enable it in "
            "SAP Logon > Options > Accessibility & Scripting > Scripting, and ask "
            "Basis to set the profile parameter sapgui/user_scripting = TRUE on the "
            "application server."
        ) from exc
    if engine is None:
        raise SapScriptingDisabledError("SAP GUI returned no scripting engine")
    return engine


def _wait_for_engine(timeout: int) -> Any:
    deadline = time.time() + timeout
    last: Exception | None = None
    while time.time() < deadline:
        try:
            return _scripting_engine()
        except SapConnectionError as exc:
            last = exc
            time.sleep(2.0)
    raise SapConnectionError(
        f"SAP Logon did not become scriptable within {timeout}s"
    ) from last


def connect(
    cfg: SapConnectionConfig,
    *,
    screenshot_dir: Path | None = None,
    dry_run: bool = False,
) -> SapSession:
    """Return a ready-to-drive :class:`SapSession`, logging on if necessary."""
    engine = _launch(cfg) if cfg.mode == "launch" else _scripting_engine()

    try:
        connection_count = int(engine.Children.Count)
    except Exception as exc:  # pragma: no cover
        raise SapConnectionError(f"could not enumerate SAP connections: {exc}") from exc

    if connection_count == 0:
        raise SapConnectionError(
            "SAP Logon is running but no system is open. Log on to the system first, "
            "or set sap.connection.mode: launch with sap_logon_id."
        )
    if cfg.connection_index >= connection_count:
        raise SapConnectionError(
            f"sap.connection.connection_index={cfg.connection_index} but only "
            f"{connection_count} connection(s) are open"
        )

    connection = engine.Children(cfg.connection_index)
    try:
        session_count = int(connection.Children.Count)
    except Exception as exc:  # pragma: no cover
        raise SapConnectionError(f"could not enumerate SAP sessions: {exc}") from exc
    if cfg.session_index >= session_count:
        raise SapConnectionError(
            f"sap.connection.session_index={cfg.session_index} but the connection has "
            f"{session_count} session(s)"
        )

    session = SapSession(
        connection.Children(cfg.session_index),
        step_delay_ms=cfg.step_delay_ms,
        screenshot_dir=screenshot_dir,
        dry_run=dry_run,
    )
    ensure_logged_on(session, cfg)
    log.info("SAP session ready: %s", session.where())
    return session


def _launch(cfg: SapConnectionConfig) -> Any:
    """Start SAP Logon (if needed) and open the configured system entry."""
    try:
        engine = _scripting_engine()
    except SapConnectionError:
        log.info("starting SAP Logon: %s", cfg.saplogon_path)
        if not Path(cfg.saplogon_path).exists():
            raise SapConnectionError(
                f"sap.connection.saplogon_path does not exist: {cfg.saplogon_path}"
            ) from None
        subprocess.Popen([cfg.saplogon_path])  # noqa: S603 - path comes from config
        engine = _wait_for_engine(cfg.startup_timeout_seconds)

    if int(engine.Children.Count) == 0:
        log.info("opening SAP connection %r", cfg.sap_logon_id)
        try:
            engine.OpenConnection(cfg.sap_logon_id, True)
        except Exception as exc:
            raise SapConnectionError(
                f"could not open SAP connection {cfg.sap_logon_id!r}: {exc}. "
                "The name must match the entry shown in SAP Logon exactly."
            ) from exc
        deadline = time.time() + cfg.startup_timeout_seconds
        while int(engine.Children.Count) == 0 and time.time() < deadline:
            time.sleep(1.0)
    return engine


def ensure_logged_on(session: SapSession, cfg: SapConnectionConfig) -> None:
    """Fill in the logon screen if the session is sitting on it."""
    if not session.exists("wnd[0]/usr/txtRSYST-BNAME"):
        return  # already inside the system

    if not cfg.user:
        raise SapLoginError(
            "SAP is showing the logon screen but sap.connection.user is not set"
        )
    password = resolve_secret(cfg.password_ref, purpose="SAP password")
    if not password:
        raise SapLoginError(
            "SAP is showing the logon screen and no password is available. Set "
            "sap.connection.password_ref (env:... or keyring:...), or leave the "
            "session logged on for the agent to attach to."
        )
    register_secret(password)

    log.info("logging on to SAP as %s (client %s)", cfg.user, cfg.client or "default")
    if cfg.client:
        session.set_text("wnd[0]/usr/txtRSYST-MANDT", cfg.client, optional=True)
    session.set_text("wnd[0]/usr/txtRSYST-BNAME", cfg.user)
    session.set_text("wnd[0]/usr/pwdRSYST-BCODE", password)
    if cfg.language:
        session.set_text("wnd[0]/usr/txtRSYST-LANGU", cfg.language, optional=True)
    session.send_vkey(VKEY_ENTER)

    _handle_logon_popups(session)

    status = session.status()
    if status.is_error:
        raise SapLoginError(f"SAP rejected the logon -- {status.describe()}")
    if session.exists("wnd[0]/usr/txtRSYST-BNAME"):
        raise SapLoginError(
            f"still on the SAP logon screen after submitting credentials "
            f"({status.describe()})"
        )


def _handle_logon_popups(session: SapSession) -> None:
    """Deal with the dialogs that can appear straight after a logon."""
    for _ in range(4):
        if not session.popup_open():
            return
        title = session.window_title("wnd[1]").lower()
        text = session.window_text("wnd[1]").lower()

        if "password" in text and ("expired" in text or "change" in text):
            raise SapLoginError(
                "the SAP password for this user has expired and must be changed by a "
                "person before the agent can run"
            )

        if session.exists(MULTI_LOGON_KEEP_OTHERS):
            # Keep the user's own sessions alive; only this extra logon is new.
            log.warning("SAP multiple-logon dialog: continuing without ending other sessions")
            session.select_radio(MULTI_LOGON_KEEP_OTHERS)
            session.press("wnd[1]/tbar[0]/btn[0]")
            continue

        if "license" in title or "copyright" in title or "system news" in title:
            session.press("wnd[1]/tbar[0]/btn[0]", optional=True)
            continue

        # Anything else: press the green tick if there is one, otherwise stop and
        # let the caller decide rather than clicking blindly through a warning.
        if session.exists("wnd[1]/tbar[0]/btn[0]"):
            log.warning("dismissing logon dialog %r", session.window_title("wnd[1]"))
            session.press("wnd[1]/tbar[0]/btn[0]")
            continue
        raise SapLoginError(
            f"unexpected dialog after logon: {session.window_title('wnd[1]')!r} -- "
            f"{session.window_text('wnd[1]')[:200]!r}"
        )
