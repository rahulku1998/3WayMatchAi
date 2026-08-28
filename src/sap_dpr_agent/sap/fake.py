"""An in-process stand-in for SAP GUI scripting.

Two jobs:

* the test suite drives the real :class:`~sap_dpr_agent.sap.driver.DprTransactionDriver`
  against it, so the entry logic is covered without a SAP system;
* ``sap-dpr submit --simulate`` replays a whole run offline, which is how you
  check a new field map before pointing it at production.

It implements only the slice of the scripting object model this agent uses.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

_CELL = re.compile(r"^(?P<table>.+?)/(?P<child>[A-Za-z0-9_\-]+)\[(?P<col>\d+),(?P<row>\d+)\]$")


class FakeChildren:
    def __init__(self, items: list[FakeElement]) -> None:
        self._items = items

    @property
    def Count(self) -> int:
        return len(self._items)

    def Item(self, index: int) -> FakeElement:
        return self._items[index]

    def ElementAt(self, index: int) -> FakeElement:
        return self._items[index]


@dataclass
class FakeElement:
    """A scriptable screen element."""

    id: str
    type: str = "GuiTextField"
    text: str = ""
    tooltip: str = ""
    name: str = ""
    selected: bool = False
    changeable: bool = True
    key: str = ""
    gui: FakeSapGui | None = None
    children: list[FakeElement] = field(default_factory=list)

    @property
    def Children(self) -> FakeChildren:
        return FakeChildren(self.children)

    def press(self) -> None:
        if self.gui is not None:
            self.gui.on_press(self.id)

    def select(self) -> None:
        self.selected = True
        if self.gui is not None:
            self.gui.on_press(self.id)

    def sendVKey(self, vkey: int) -> None:  # noqa: N802 - COM naming
        if self.gui is not None:
            self.gui.on_vkey(vkey, self.id)

    def maximize(self) -> None:
        return None

    def hardCopy(self, path: str, *_args: Any) -> str:  # noqa: N802 - COM naming
        from pathlib import Path

        Path(path).write_bytes(b"fake-screenshot")
        return path

    # ALV grid surface -------------------------------------------------------
    def modifyCell(self, row: int, column: str, value: str) -> None:  # noqa: N802
        if self.gui is not None:
            self.gui.grid_cells[(row, column)] = value

    def setCurrentCell(self, row: int, column: str) -> None:  # noqa: N802
        return None

    @property
    def rowCount(self) -> int:  # noqa: N802
        if self.gui is None:
            return 0
        return max((r for r, _ in self.gui.grid_cells), default=-1) + 1

    @property
    def visibleRowCount(self) -> int:  # noqa: N802
        return 0


class FakeScrollbar:
    """Moving a real table control repaints its cells; this one does too."""

    def __init__(self, gui: FakeSapGui) -> None:
        self._gui = gui
        self._position = 0

    @property
    def position(self) -> int:
        return self._position

    @position.setter
    def position(self, value: int) -> None:
        self._gui.on_scroll(int(value))
        self._position = int(value)


class FakeTable(FakeElement):
    """A table control whose scrollbar the driver can move."""

    def __init__(self, id: str, gui: FakeSapGui, rows_visible: int) -> None:
        super().__init__(id=id, type="GuiTableControl", gui=gui)
        self.verticalScrollbar = FakeScrollbar(gui)
        self.visible_rows = rows_visible

    @property
    def visibleRowCount(self) -> int:  # noqa: N802
        return self.visible_rows


@dataclass
class FakeInfo:
    SystemName: str = "DEV"
    Client: str = "800"
    User: str = "DPRBOT"
    Transaction: str = ""
    Program: str = "SAPLZDPR"
    ScreenNumber: int = 100


class FakeSapGui:
    """A tiny SAP screen that records everything typed into it."""

    def __init__(
        self,
        *,
        table_id: str = "wnd[0]/usr/tblSAPLZDPRTCTRL",
        rows_visible: int = 10,
        success_message: str = "DPR document 4500001234 saved",
        success_type: str = "S",
        save_vkey: int = 11,
        popups: list[dict[str, str]] | None = None,
        fail_on_well: str = "",
    ) -> None:
        self.table_id = table_id
        self.rows_visible = rows_visible
        self.success_message = success_message
        self.success_type = success_type
        self.save_vkey = save_vkey
        self.fail_on_well = fail_on_well

        self.elements: dict[str, FakeElement] = {}
        self.cells: dict[tuple[int, int], str] = {}  # (absolute_row, col) -> value
        self.grid_cells: dict[tuple[int, str], str] = {}
        self.actions: list[str] = []
        self.saved: bool = False
        self.save_count: int = 0
        self.transaction: str = ""
        self.info = FakeInfo()
        self._pending_popups = list(popups or [])
        self._status = ("", "")

        self._element("wnd[0]", "GuiMainWindow")
        self._element("wnd[0]/sbar", "GuiStatusbar")
        self._table = FakeTable(table_id, self, rows_visible)
        self.elements[table_id] = self._table

    # -- construction -------------------------------------------------------- #

    def _element(self, element_id: str, element_type: str = "GuiTextField") -> FakeElement:
        element = self.elements.get(element_id)
        if element is None:
            element = FakeElement(id=element_id, type=element_type, gui=self)
            self.elements[element_id] = element
        return element

    def add_field(self, element_id: str, element_type: str = "GuiTextField") -> FakeElement:
        return self._element(element_id, element_type)

    def queue_popup(self, title: str, text: str = "", button: str = "wnd[1]/tbar[0]/btn[0]") -> None:
        self._pending_popups.append({"title": title, "text": text, "button": button})

    # -- scripting surface ---------------------------------------------------- #

    def findById(self, element_id: str, *_args: Any) -> FakeElement:  # noqa: N802
        if element_id in self.elements:
            return self.elements[element_id]

        match = _CELL.match(element_id)
        if match and match.group("table") == self.table_id:
            # Table-control cells materialise on demand, like the real control.
            element = FakeElement(id=element_id, type="GuiTextField", gui=self)
            self.elements[element_id] = element
            return element

        if element_id.startswith("wnd[0]/usr/") or element_id.startswith("wnd[0]/tbar"):
            return self._element(element_id)

        raise KeyError(f"element not found: {element_id}")

    @property
    def Children(self) -> FakeChildren:  # noqa: N802
        windows = [self.elements["wnd[0]"]]
        if "wnd[1]" in self.elements:
            windows.append(self.elements["wnd[1]"])
        return FakeChildren(windows)

    @property
    def Info(self) -> FakeInfo:  # noqa: N802
        self.info.Transaction = self.transaction
        return self.info

    def StartTransaction(self, code: str) -> None:  # noqa: N802
        self.transaction = code
        self.actions.append(f"start:{code}")
        self._open_next_popup()

    def SendCommand(self, command: str) -> None:  # noqa: N802
        self.actions.append(f"command:{command}")

    # -- behaviour ------------------------------------------------------------ #

    def on_press(self, element_id: str) -> None:
        self.actions.append(f"press:{element_id}")
        if element_id.startswith("wnd[1]"):
            self._close_popup()

    def on_vkey(self, vkey: int, window: str) -> None:
        self.actions.append(f"vkey:{vkey}@{window}")
        if window.startswith("wnd[1]"):
            self._close_popup()
            return
        if vkey == self.save_vkey:
            self._save()
        elif vkey == 0:
            self._commit_typed_cells()

    def on_scroll(self, position: int) -> None:
        """Commit what is on screen, then clear it -- the control has repainted."""
        self._commit_typed_cells()
        self.actions.append(f"scroll:{position}")
        for key in [k for k in self.elements if _CELL.match(k) and k.startswith(self.table_id)]:
            del self.elements[key]

    def _commit_typed_cells(self) -> None:
        for element_id, element in self.elements.items():
            match = _CELL.match(element_id)
            if not match or match.group("table") != self.table_id:
                continue
            row = int(match.group("row")) + self._table.verticalScrollbar.position
            col = int(match.group("col"))
            if element.text:
                self.cells[(row, col)] = element.text

    def _save(self) -> None:
        self._commit_typed_cells()
        if self.fail_on_well and any(
            value == self.fail_on_well for value in self.cells.values()
        ):
            self._status = ("E", f"Well {self.fail_on_well} is not valid on this date")
            return
        self.saved = True
        self.save_count += 1
        self._status = (self.success_type, self.success_message)
        self._open_next_popup()

    def _open_next_popup(self) -> None:
        if not self._pending_popups:
            return
        spec = self._pending_popups.pop(0)
        window = FakeElement(
            id="wnd[1]", type="GuiModalWindow", text=spec.get("title", ""), gui=self
        )
        label = FakeElement(
            id="wnd[1]/usr/lbl", type="GuiLabel", text=spec.get("text", ""), gui=self
        )
        window.children = [label]
        self.elements["wnd[1]"] = window
        self.elements["wnd[1]/usr/lbl"] = label
        self.elements[spec.get("button", "wnd[1]/tbar[0]/btn[0]")] = FakeElement(
            id=spec.get("button", "wnd[1]/tbar[0]/btn[0]"), type="GuiButton", gui=self
        )

    def _close_popup(self) -> None:
        for key in [k for k in self.elements if k.startswith("wnd[1]")]:
            del self.elements[key]

    # -- assertions for tests -------------------------------------------------- #

    def status(self) -> tuple[str, str]:
        return self._status

    def row_values(self, row: int) -> dict[int, str]:
        return {col: value for (r, col), value in self.cells.items() if r == row}

    def column_values(self, col: int) -> list[str]:
        rows = sorted(r for (r, c) in self.cells if c == col)
        return [self.cells[(r, col)] for r in rows]


class _StatusProxy:
    """Gives the status bar element the attribute names the real one has."""

    def __init__(self, gui: FakeSapGui) -> None:
        self._gui = gui

    @property
    def messageType(self) -> str:  # noqa: N802
        return self._gui.status()[0]

    @property
    def text(self) -> str:
        return self._gui.status()[1]

    @property
    def messageId(self) -> str:  # noqa: N802
        return "ZDPR"

    @property
    def messageNumber(self) -> str:  # noqa: N802
        return "001"


def build_fake_session(gui: FakeSapGui) -> Any:
    """Wire the status-bar proxy in and hand back something ``SapSession`` accepts."""
    gui.elements["wnd[0]/sbar"] = _StatusProxy(gui)  # type: ignore[assignment]
    return gui
