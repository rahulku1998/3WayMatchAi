"""Map workbook well names onto the identifiers SAP expects.

Field staff write ``W-101``, ``W 101`` and ``W101`` for the same well; SAP wants
exactly one of them. The well master is the single place that decides.
"""

from __future__ import annotations

import csv
import logging
from decimal import Decimal
from pathlib import Path

import yaml

from .config import WellsConfig
from .errors import ConfigError, WellMappingError
from .models import DprDocument, RowStatus, WellProduction
from .util.text import clean, normalise_well, well_key

log = logging.getLogger(__name__)

_SOURCE_ALIASES = ("excel_well", "well", "report_well", "source", "dpr_well", "name")
_TARGET_ALIASES = ("sap_well", "sap_id", "target", "well_id", "sap")
_ACTIVE_ALIASES = ("active", "enabled", "in_scope")


class WellMaster:
    """Lookup table from report well name to SAP well id."""

    def __init__(self, mapping: dict[str, str], *, inactive: set[str] | None = None) -> None:
        # Two indexes: exact normalised name, and a loose key that ignores
        # spaces/dashes so "W-101" and "W 101" both resolve.
        self._exact: dict[str, str] = {}
        self._loose: dict[str, str] = {}
        self._loose_ambiguous: set[str] = set()
        self.inactive = {normalise_well(w) for w in (inactive or set())}

        for source, target in mapping.items():
            norm = normalise_well(source)
            self._exact[norm] = target
            key = well_key(source)
            if key in self._loose and self._loose[key] != target:
                self._loose_ambiguous.add(key)
            else:
                self._loose[key] = target

    def __len__(self) -> int:
        return len(self._exact)

    @property
    def empty(self) -> bool:
        return not self._exact

    def lookup(self, well: str, *, pattern: str = "", replacement: str = "") -> str | None:
        norm = normalise_well(well, pattern=pattern, replacement=replacement)
        if norm in self._exact:
            return self._exact[norm]
        key = well_key(norm)
        if key in self._loose_ambiguous:
            raise WellMappingError(
                f"well {well!r} matches more than one master entry once spaces and "
                "dashes are ignored. Fix the well master so the names are distinct."
            )
        return self._loose.get(key)

    def is_inactive(self, well: str) -> bool:
        return normalise_well(well) in self.inactive

    @classmethod
    def empty_master(cls) -> WellMaster:
        return cls({})

    @classmethod
    def load(cls, path: Path) -> WellMaster:
        """Load a well master from CSV or YAML."""
        if not path.exists():
            raise ConfigError(f"wells.master_file not found: {path}")
        suffix = path.suffix.lower()
        if suffix in {".yaml", ".yml"}:
            return cls._load_yaml(path)
        if suffix in {".csv", ".txt"}:
            return cls._load_csv(path)
        raise ConfigError(
            f"wells.master_file {path.name}: expected .csv, .yaml or .yml"
        )

    @classmethod
    def _load_yaml(cls, path: Path) -> WellMaster:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict):
            raise ConfigError(f"{path}: expected a mapping of report well -> SAP well")
        wells = raw.get("wells", raw)
        if not isinstance(wells, dict):
            raise ConfigError(f"{path}: 'wells' must be a mapping")
        mapping: dict[str, str] = {}
        inactive: set[str] = set()
        for source, target in wells.items():
            if isinstance(target, dict):
                sap = clean(target.get("sap_well") or target.get("sap_id") or "")
                if not target.get("active", True):
                    inactive.add(clean(source))
            else:
                sap = clean(target)
            if not sap:
                raise ConfigError(f"{path}: well {source!r} has no SAP id")
            mapping[clean(source)] = sap
        return cls(mapping, inactive=inactive)

    @classmethod
    def _load_csv(cls, path: Path) -> WellMaster:
        mapping: dict[str, str] = {}
        inactive: set[str] = set()
        with path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            if reader.fieldnames is None:
                raise ConfigError(f"{path}: file is empty")
            headers = {(h or "").strip().lower(): (h or "") for h in reader.fieldnames}
            source_col = next((headers[a] for a in _SOURCE_ALIASES if a in headers), None)
            target_col = next((headers[a] for a in _TARGET_ALIASES if a in headers), None)
            active_col = next((headers[a] for a in _ACTIVE_ALIASES if a in headers), None)
            if not source_col or not target_col:
                raise ConfigError(
                    f"{path}: needs a source column ({'/'.join(_SOURCE_ALIASES[:3])}) and "
                    f"a target column ({'/'.join(_TARGET_ALIASES[:3])}). "
                    f"Found: {reader.fieldnames}"
                )
            for line_no, row in enumerate(reader, start=2):
                source = clean(row.get(source_col))
                target = clean(row.get(target_col))
                if not source:
                    continue
                if not target:
                    raise ConfigError(f"{path} line {line_no}: {source!r} has no SAP id")
                mapping[source] = target
                if active_col is not None:
                    flag = clean(row.get(active_col)).lower()
                    if flag in {"0", "false", "no", "n", "inactive"}:
                        inactive.add(source)
        if not mapping:
            raise ConfigError(f"{path}: no well mappings found")
        return cls(mapping, inactive=inactive)


def load_well_master(cfg: WellsConfig) -> WellMaster:
    if cfg.master_file is None:
        if cfg.on_unknown != "passthrough":
            raise ConfigError(
                "wells.master_file is not set, so every well would be unknown. "
                "Either point it at a mapping file or set wells.on_unknown: passthrough "
                "to send the workbook's own well names straight to SAP."
            )
        return WellMaster.empty_master()
    master = WellMaster.load(cfg.master_file)
    log.info("loaded %d well mappings from %s", len(master), cfg.master_file.name)
    return master


def apply_well_master(
    document: DprDocument, master: WellMaster, cfg: WellsConfig
) -> DprDocument:
    """Resolve SAP well ids, drop out-of-scope rows, and collapse duplicates.

    Mutates and returns ``document`` so the caller keeps one object throughout.
    """
    resolved: list[WellProduction] = []
    unknown: list[str] = []
    seen: dict[str, WellProduction] = {}
    duplicates: list[str] = []

    for row in document.rows:
        if master.is_inactive(row.well):
            row.status = RowStatus.SKIPPED
            row.message = "marked inactive in the well master"
            document.warnings.append(f"row {row.source_row}: {row.well} skipped (inactive)")
            continue

        target = master.lookup(
            row.well,
            pattern=cfg.normalise_regex,
            replacement=cfg.normalise_replacement,
        )

        if target is None:
            if cfg.on_unknown == "fail":
                unknown.append(f"{row.well!r} (row {row.source_row})")
                continue
            if cfg.on_unknown == "skip":
                row.status = RowStatus.SKIPPED
                row.message = "no entry in the well master"
                document.warnings.append(
                    f"row {row.source_row}: {row.well} skipped (not in well master)"
                )
                continue
            target = normalise_well(
                row.well, pattern=cfg.normalise_regex, replacement=cfg.normalise_replacement
            )

        row.sap_well = target

        if cfg.skip_zero_rows and row.is_zero():
            row.status = RowStatus.SKIPPED
            row.message = "all measures are zero"
            document.warnings.append(
                f"row {row.source_row}: {row.well} skipped (zero production)"
            )
            continue

        if target in seen:
            first = seen[target]
            if cfg.on_duplicate == "fail":
                duplicates.append(
                    f"{row.well!r} (row {row.source_row}) and {first.well!r} "
                    f"(row {first.source_row}) both map to SAP well {target!r}"
                )
                continue
            if cfg.on_duplicate == "first":
                row.status = RowStatus.SKIPPED
                row.message = f"duplicate of row {first.source_row}"
                document.warnings.append(
                    f"row {row.source_row}: {row.well} skipped (duplicate of "
                    f"row {first.source_row})"
                )
                continue
            # sum
            for measure, value in row.measures.items():
                first.measures[measure] = first.measures.get(measure, Decimal("0")) + value
            document.warnings.append(
                f"row {row.source_row}: {row.well} summed into row {first.source_row} "
                f"(both are SAP well {target})"
            )
            continue

        seen[target] = row
        resolved.append(row)

    if unknown:
        raise WellMappingError(
            "these wells are not in the well master:\n  - "
            + "\n  - ".join(unknown)
            + "\nAdd them to the master file, or set wells.on_unknown to 'skip'."
        )
    if duplicates:
        raise WellMappingError(
            "duplicate wells in the report:\n  - "
            + "\n  - ".join(duplicates)
            + "\nSet wells.on_duplicate to 'sum' or 'first' if this is expected."
        )
    if not resolved:
        raise WellMappingError(
            "no wells left to submit after applying the well master "
            f"({len(document.rows)} rows were read from the workbook)"
        )

    document.rows = resolved
    return document
