"""Dump the live SAP screen so the field map can be written from fact, not guesswork.

Run ``sap-dpr discover`` with the DPR transaction open. It walks the screen's
element tree, prints every id you can script, enumerates table-control columns
with the indexes the driver needs, and writes a starter field-map YAML.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..util.text import clean, truncate
from .session import SapSession

log = logging.getLogger(__name__)

INPUT_TYPES = {
    "GuiTextField",
    "GuiCTextField",
    "GuiPasswordField",
    "GuiCheckBox",
    "GuiRadioButton",
    "GuiComboBox",
    "GuiButton",
    "GuiTab",
    "GuiTableControl",
    "GuiShell",
    "GuiStatusbar",
    "GuiOkCodeField",
}

CONTAINER_TYPES = {
    "GuiMainWindow",
    "GuiModalWindow",
    "GuiSimpleContainer",
    "GuiCustomControl",
    "GuiContainerShell",
    "GuiScrollContainer",
    "GuiUserArea",
    "GuiSplitterShell",
    "GuiTabStrip",
    "GuiTab",
    "GuiToolbar",
    "GuiTitlebar",
    "GuiBox",
    "GuiSplitterContainer",
}


@dataclass
class Element:
    id: str
    type: str
    name: str = ""
    text: str = ""
    tooltip: str = ""
    changeable: bool = True
    depth: int = 0

    def line(self) -> str:
        pad = "  " * self.depth
        bits = [f"{pad}{self.type:<18} {self.id}"]
        if self.text:
            bits.append(f'text={truncate(self.text, 60)!r}')
        if self.tooltip and self.tooltip != self.text:
            bits.append(f"tip={truncate(self.tooltip, 40)!r}")
        if not self.changeable:
            bits.append("(read-only)")
        return "  ".join(bits)


@dataclass
class TableInfo:
    id: str
    kind: str  # table_control | alv_grid
    rows_visible: int = 0
    row_count: int = 0
    columns: list[tuple[int, str, str]] = field(default_factory=list)  # index, id/name, title

    def describe(self) -> str:
        lines = [
            f"{self.kind} {self.id}",
            f"  visible rows : {self.rows_visible}",
            f"  row count    : {self.row_count}",
            "  columns:",
        ]
        for index, name, title in self.columns:
            lines.append(f"    [{index:>2}] {name:<28} {title}")
        return "\n".join(lines)


@dataclass
class ScreenDump:
    where: str = ""
    elements: list[Element] = field(default_factory=list)
    tables: list[TableInfo] = field(default_factory=list)

    def text(self, *, inputs_only: bool = True) -> str:
        lines = [f"screen: {self.where}", ""]
        for element in self.elements:
            if inputs_only and element.type not in INPUT_TYPES:
                continue
            lines.append(element.line())
        if self.tables:
            lines.append("")
            lines.append("=== tables ===")
            for table in self.tables:
                lines.append(table.describe())
                lines.append("")
        return "\n".join(lines)


def dump_screen(session: SapSession, *, window: str = "wnd[0]", max_depth: int = 12) -> ScreenDump:
    """Walk the element tree of the given window."""
    dump = ScreenDump(where=session.where())
    root = session.find(window, optional=True)
    if root is None:
        return dump
    _walk(session, root, dump, depth=0, max_depth=max_depth)
    return dump


def _walk(session: SapSession, node: Any, dump: ScreenDump, depth: int, max_depth: int) -> None:
    if depth > max_depth or len(dump.elements) > 4000:
        return

    element_type = _attr(node, "type", "")
    element_id = _attr(node, "id", "")
    element = Element(
        id=element_id,
        type=element_type,
        name=_attr(node, "name", ""),
        text=clean(_attr(node, "text", "")),
        tooltip=clean(_attr(node, "tooltip", "")),
        changeable=_bool_attr(node, "changeable", True),
        depth=depth,
    )
    dump.elements.append(element)

    if element_type == "GuiTableControl":
        dump.tables.append(_describe_table_control(node, element_id))
    elif element_type in {"GuiShell", "GuiGridView"} and _attr(node, "subType", "") == "GridView":
        dump.tables.append(_describe_alv_grid(node, element_id))

    # Leaf inputs have no children worth walking.
    if (
        element_type not in CONTAINER_TYPES
        and element_type not in {"GuiShell", "GuiTableControl"}
        and not _has_children(node)
    ):
        return

    try:
        children = node.Children
        count = int(children.Count)
    except Exception:
        return
    for i in range(count):
        try:
            _walk(session, children.Item(i), dump, depth + 1, max_depth)
        except Exception as exc:  # pragma: no cover - odd controls
            log.debug("could not walk child %d of %s: %s", i, element_id, exc)


def _describe_table_control(node: Any, element_id: str) -> TableInfo:
    info = TableInfo(
        id=element_id,
        kind="table_control",
        rows_visible=_int_attr(node, "visibleRowCount", 0),
        row_count=_int_attr(node, "rowCount", 0),
    )
    try:
        columns = node.Columns
        for index in range(int(columns.Count)):
            column = columns.ElementAt(index)
            title = clean(_attr(column, "title", "")) or clean(_attr(column, "name", ""))
            # The scriptable child id of the first cell tells us what to put in
            # transaction.entry.columns[*].element.
            child_name = ""
            try:
                cell = column.ElementAt(0)
                cell_id = _attr(cell, "id", "")
                child_name = cell_id.rsplit("/", 1)[-1].split("[")[0]
            except Exception:
                child_name = clean(_attr(column, "name", ""))
            info.columns.append((index, child_name, title))
    except Exception as exc:  # pragma: no cover - depends on the control
        log.debug("could not enumerate columns of %s: %s", element_id, exc)
    return info


def _describe_alv_grid(node: Any, element_id: str) -> TableInfo:
    info = TableInfo(
        id=element_id,
        kind="alv_grid",
        rows_visible=_int_attr(node, "visibleRowCount", 0),
        row_count=_int_attr(node, "rowCount", 0),
    )
    try:
        order = node.ColumnOrder
        for index in range(int(order.Count)):
            name = clean(order.ElementAt(index))
            try:
                title = clean(node.getColumnTitles(name).ElementAt(0))
            except Exception:
                title = ""
            info.columns.append((index, name, title))
    except Exception as exc:  # pragma: no cover
        log.debug("could not enumerate ALV columns of %s: %s", element_id, exc)
    return info


def _attr(node: Any, name: str, default: str) -> str:
    try:
        value = getattr(node, name)
        return "" if value is None else str(value)
    except Exception:
        return default


def _int_attr(node: Any, name: str, default: int) -> int:
    try:
        return int(getattr(node, name))
    except Exception:
        return default


def _bool_attr(node: Any, name: str, default: bool) -> bool:
    try:
        return bool(getattr(node, name))
    except Exception:
        return default


def _has_children(node: Any) -> bool:
    try:
        return int(node.Children.Count) > 0
    except Exception:
        return False


# --------------------------------------------------------------------------- #
# starter field map
# --------------------------------------------------------------------------- #

_SKELETON = '''# Field map for {transaction} -- generated by `sap-dpr discover`
# Screen at capture time: {where}
#
# Every id below was read off the live screen. Delete what you do not need,
# then fill in the four things discovery cannot infer:
#   1. which selection field takes the production date
#   2. which grid column takes the well and each measure
#   3. what SAP's status bar says after a successful save
#   4. which dialogs can appear, and which button answers them
#
# Verify with:  sap-dpr submit --config config/config.yaml --dry-run

transaction:
  code: {transaction}
  date_format: "%d.%m.%Y"

  # Fields on the initial/selection screen, then whatever executes it.
  selection_steps:
{selection_steps}
    - action: send_vkey
      vkey: 8              # F8 = Execute. Use 0 for Enter if that is what the screen wants.

  entry:
{entry}

  save_steps:
    - action: send_vkey
      vkey: 11             # Ctrl+S = Save

  exit_steps:
    - action: send_vkey
      vkey: 3              # F3 = Back
      optional: true

  # REQUIRED: the status-bar text SAP shows after a good save. Do one manual
  # submission, copy the message, and turn it into a regex.
  success_patterns:
    - "saved"
    - "posted"
  document_regex: "(?P<document>\\\\d{{6,}})"

  popups:
    - description: generic confirmation
      match_title: "^(Information|Confirm|Confirmation)$"
      press: "wnd[1]/tbar[0]/btn[0]"
    - description: hard error dialog -- never click past this one
      match_title: "(Error|Fehler)"
      treat_as_error: true
'''

_ENTRY_TABLE = """    type: table_control
    id: "{table_id}"
    rows_per_page: {rows}
    columns:
      # measure: {{element: <child id>, column_index: <index from the dump>}}
{columns}
    confirm_row_vkey: 0    # Enter after each row; set to null if the screen does not need it
"""

_ENTRY_ALV = """    type: alv_grid
    id: "{table_id}"
    columns:
      # measure: <ALV column technical name>
{columns}
    confirm_row_vkey: 0
"""

_ENTRY_PLACEHOLDER = """    # No grid was found on this screen. Either navigate to the entry screen and
    # re-run discover, or use a per-well loop:
    type: field_loop
    per_row_steps:
      - action: set_text
        id: "wnd[0]/usr/ctxtWELL"
        value: "{well}"
      - action: set_text
        id: "wnd[0]/usr/txtOIL"
        value: "{oil}"
      - action: send_vkey
        vkey: 0
    per_row_save: false
"""


def build_field_map_skeleton(
    dump: ScreenDump, transaction: str, *, measures: list[str] | None = None
) -> str:
    """Produce a starter field-map YAML from a screen dump."""
    measures = measures or ["oil", "gas", "water"]

    selection_lines = []
    for element in dump.elements:
        if element.type not in {"GuiTextField", "GuiCTextField"} or not element.changeable:
            continue
        if "/usr/" not in element.id:
            continue
        hint = element.tooltip or element.text or element.name
        selection_lines.append(f'    # {hint}')
        selection_lines.append('    - action: set_text')
        selection_lines.append(f'      id: "{element.id}"')
        selection_lines.append('      value: "{production_date}"   # <-- change if this is not the date field')
        if len(selection_lines) >= 12:
            break
    if not selection_lines:
        selection_lines = [
            '    - action: set_text',
            '      id: "wnd[0]/usr/ctxtP_BUDAT"   # <-- replace with the real date field',
            '      value: "{production_date}"',
        ]

    if dump.tables:
        table = dump.tables[0]
        if table.kind == "table_control":
            columns = "\n".join(
                f"      {name}: {{element: \"{col_name or 'txtFIELD'}\", column_index: {index}}}"
                for name, (index, col_name, _title) in zip(
                    ["well", *measures], table.columns[: len(measures) + 1], strict=False
                )
            ) or "      well: {element: \"ctxtWELL\", column_index: 0}"
            entry = _ENTRY_TABLE.format(
                table_id=table.id,
                rows=table.rows_visible or 10,
                columns=columns,
            )
        else:
            columns = "\n".join(
                f'      {name}: "{col_name}"'
                for name, (_index, col_name, _title) in zip(
                    ["well", *measures], table.columns[: len(measures) + 1], strict=False
                )
            ) or '      well: "WELL_ID"'
            entry = _ENTRY_ALV.format(table_id=table.id, columns=columns)
    else:
        entry = _ENTRY_PLACEHOLDER

    return _SKELETON.format(
        transaction=transaction,
        where=dump.where,
        selection_steps="\n".join(selection_lines),
        entry=entry,
    )


def write_dump(dump: ScreenDump, out_dir: Path, *, transaction: str) -> tuple[Path, Path]:
    """Write ``screen.txt`` and ``field_map.generated.yaml`` into ``out_dir``."""
    out_dir.mkdir(parents=True, exist_ok=True)
    text_path = out_dir / "screen.txt"
    yaml_path = out_dir / "field_map.generated.yaml"
    text_path.write_text(dump.text(inputs_only=False), encoding="utf-8")
    yaml_path.write_text(
        build_field_map_skeleton(dump, transaction), encoding="utf-8"
    )
    return text_path, yaml_path
