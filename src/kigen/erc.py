"""Electrical rules check (ERC), ported from KiCad 9.

The checks, their order, their severities and their quirks follow KiCad 9's
``CONNECTION_GRAPH::RunERC`` and ``ERC_TESTER`` (eeschema/connection_graph.cpp,
eeschema/erc/erc.cpp).  KiGen's ERC is validated the same way as its
connectivity: against ``kicad-cli sch erc`` reports (see
``tests/test_erc_golden.py``).

Checks that depend on the user's KiCad installation rather than on the
design (symbol and footprint library tables, simulation models, the drawing
sheet) are not run: ``lib_symbol_issues``, ``lib_symbol_mismatch``,
``footprint_link_issues``, ``footprint_filter``, ``simulation_model_issue``.

``bus_to_bus_conflict`` is not run either: KiCad 9 never reports it (see
``_Erc.run_connection_graph_checks``).

Usage::

    from kigen.erc import run_erc
    report = run_erc("board.kicad_sch")
    for violation in report.violations:
        print(violation)
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from kigen.connectivity import (  # noqa: I001
    _shown_text,
    ConnectivityResult,
    Priority,
    Subgraph,
    _Conn,
    _Item,
    analyze_connectivity,
    escape_net_name,
    unescape_net_name,
)
from kigen.geometry import segment_hit, to_iu
from kigen.items import parse_bus_aliases, parse_rule_areas

# ---------------------------------------------------------------------------
# settings
# ---------------------------------------------------------------------------

PIN_TYPES = [
    "input",
    "output",
    "bidirectional",
    "tri_state",
    "passive",
    "free",
    "unspecified",
    "power_in",
    "power_out",
    "open_collector",
    "open_emitter",
    "no_connect",
]

PIN_TYPE_TEXT = {
    "input": "Input",
    "output": "Output",
    "bidirectional": "Bidirectional",
    "tri_state": "Tri-state",
    "passive": "Passive",
    "free": "Free",
    "unspecified": "Unspecified",
    "power_in": "Power input",
    "power_out": "Power output",
    "open_collector": "Open collector",
    "open_emitter": "Open emitter",
    "no_connect": "Unconnected",
}

OK, WARNING, ERROR = 0, 1, 2

# ERC_SETTINGS::m_defaultPinMap (rows/columns in PIN_TYPES order).
_W, _E = WARNING, ERROR
DEFAULT_PIN_MAP = [
    # I   O   Bi  3S  Pas NIC UnS PwI PwO OC  OE  NC
    [OK, OK, OK, OK, OK, OK, _W, OK, OK, OK, OK, _E],  # input
    [OK, _E, OK, _W, OK, OK, _W, OK, _E, _E, _E, _E],  # output
    [OK, OK, OK, OK, OK, OK, _W, OK, _W, OK, _W, _E],  # bidirectional
    [OK, _W, OK, OK, OK, OK, _W, _W, _E, _W, _W, _E],  # tri_state
    [OK, OK, OK, OK, OK, OK, _W, OK, OK, OK, OK, _E],  # passive
    [OK, OK, OK, OK, OK, OK, OK, OK, OK, OK, OK, _E],  # free
    [_W, _W, _W, _W, _W, OK, _W, _W, _W, _W, _W, _E],  # unspecified
    [OK, OK, OK, _W, OK, OK, _W, OK, OK, OK, OK, _E],  # power_in
    [OK, _E, _W, _E, OK, OK, _W, OK, _E, _E, _E, _E],  # power_out
    [OK, _E, OK, _W, OK, OK, _W, OK, _E, OK, OK, _E],  # open_collector
    [OK, _E, _W, _W, OK, OK, _W, OK, _E, OK, OK, _E],  # open_emitter
    [_E, _E, _E, _E, _E, _E, _E, _E, _E, _E, _E, _E],  # no_connect
]

# ERC_SETTINGS::m_PinTypeWeights (sorting is descending).
PIN_TYPE_WEIGHTS = {
    "free": 11,
    "unspecified": 10,
    "passive": 9,
    "open_collector": 8,
    "open_emitter": 7,
    "input": 6,
    "tri_state": 5,
    "bidirectional": 4,
    "output": 3,
    "power_in": 2,
    "power_out": 1,
    "no_connect": 0,
}

DRIVING_PIN_TYPES = {"output", "power_out", "passive", "tri_state", "bidirectional"}
DRIVING_POWER_PIN_TYPES = {"power_out"}
DRIVEN_PIN_TYPES = {"input", "power_in"}

# Default severities (ERC_SETTINGS constructor): everything is an error
# except these.
DEFAULT_SEVERITIES = {
    "endpoint_off_grid": "warning",
    "pin_to_pin": "warning",
    "similar_labels": "warning",
    "similar_power": "warning",
    "similar_label_and_power": "warning",
    "single_global_label": "ignore",
    "same_local_global_label": "warning",
    "global_label_dangling": "warning",
    "multiple_net_names": "warning",
    "net_not_bus_member": "warning",
    "lib_symbol_issues": "warning",
    "lib_symbol_mismatch": "warning",
    "footprint_link_issues": "warning",
    "footprint_filter": "ignore",
    "no_connect_connected": "warning",
    "no_connect_dangling": "warning",
    "missing_unit": "warning",
    "missing_input_pin": "warning",
    "missing_bidi_pin": "warning",
    "simulation_model_issue": "ignore",
    "four_way_junction": "ignore",
    "label_multiple_wires": "warning",
    "unconnected_wire_endpoint": "warning",
}

DEFAULT_CONNECTION_GRID_MILS = 50.0


@dataclass
class ErcSettings:
    severities: dict[str, str] = field(default_factory=dict)
    pin_map: list[list[int]] = field(default_factory=lambda: [row[:] for row in DEFAULT_PIN_MAP])
    connection_grid: int = to_iu(DEFAULT_CONNECTION_GRID_MILS * 0.0254)
    # ``erc_exclusions``: KiCad's serialized marker -> the user's comment.
    exclusions: dict[str, str] = field(default_factory=dict)

    def severity(self, code: str) -> str:
        return self.severities.get(code, DEFAULT_SEVERITIES.get(code, "error"))

    def enabled(self, code: str) -> bool:
        return self.severity(code) != "ignore"

    def pin_map_value(self, first: str, second: str) -> int:
        return self.pin_map[_pin_index(first)][_pin_index(second)]

    @classmethod
    def from_project(cls, project_file: str | Path | None) -> "ErcSettings":
        """Read ``erc`` and ``schematic.connection_grid_size`` from a
        ``.kicad_pro``; defaults when there is none."""
        settings = cls()

        if project_file is None or not Path(project_file).exists():
            return settings

        try:
            data = json.loads(Path(project_file).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return settings

        erc = data.get("erc") or {}

        for key, value in (erc.get("rule_severities") or {}).items():
            if value in {"error", "warning", "ignore", "exclusion"}:
                settings.severities[key] = value

        pin_map = erc.get("pin_map")

        if (
            isinstance(pin_map, list)
            and len(pin_map) == len(PIN_TYPES)
            and all(isinstance(row, list) and len(row) == len(PIN_TYPES) for row in pin_map)
        ):
            settings.pin_map = [
                [value if isinstance(value, int) and 0 <= value <= 3 else default for value, default in zip(row, defaults)]
                for row, defaults in zip(pin_map, DEFAULT_PIN_MAP)
            ]

        for entry in erc.get("erc_exclusions") or []:
            if isinstance(entry, list) and entry:
                settings.exclusions[str(entry[0])] = str(entry[1]) if len(entry) > 1 and entry[1] else ""
            elif isinstance(entry, str):
                settings.exclusions[entry] = ""

        grid = (data.get("schematic") or {}).get("connection_grid_size")

        if isinstance(grid, (int, float)) and grid > 0:
            settings.connection_grid = to_iu(grid * 0.0254)

        return settings


def _pin_index(pin_type: str) -> int:
    try:
        return PIN_TYPES.index(pin_type)
    except ValueError:
        return PIN_TYPES.index("unspecified")


# ---------------------------------------------------------------------------
# report
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ErcItem:
    description: str
    position: tuple[int, int]  # internal units (100 nm)
    # The item's KIID. None for items KiCad gives a fresh one on every load
    # (symbol pins without a ``(pin ... (uuid ...))`` entry).
    uuid: str | None = None

    @property
    def position_mm(self) -> tuple[float, float]:
        return self.position[0] / 10000, self.position[1] / 10000


@dataclass
class Violation:
    code: str  # KiCad's settings key, e.g. "pin_not_connected"
    severity: str  # "error" | "warning" | "exclusion"
    message: str
    sheet: str  # human-readable path of the sheet it is on, e.g. "/power/"
    items: list[ErcItem]
    position: tuple[int, int]  # the marker, in IU
    # The sheet KiCad's report lists it under: ``sheet`` for checks that
    # record their item's sheet, the root sheet for all others.
    report_sheet: str | None = None
    sheet_path: str | None = None  # KIID path of ``sheet``
    # The sheet paths KiCad stores on the marker (``ERC_ITEM``): the sheet it
    # is bound to and its main and auxiliary items' sheets, or None.
    specific_path: str | None = None
    main_path: str | None = None
    aux_path: str | None = None
    excluded: bool = False
    comment: str = ""  # the exclusion's comment

    @property
    def exclusion_key(self) -> str:
        """``SCH_MARKER::SerializeToString``: how ``.kicad_pro`` names this
        violation in ``erc_exclusions``."""
        uuids = [item.uuid or "?" for item in self.items[:2]]
        uuids += [NIL_UUID] * (2 - len(uuids))
        return "|".join(
            [
                self.code,
                str(self.position[0]),
                str(self.position[1]),
                *uuids,
                self.specific_path or "",
                self.main_path or "",
                self.aux_path or "",
            ]
        )

    def __str__(self) -> str:
        x, y = self.position[0] / 10000, self.position[1] / 10000
        things = "; ".join(item.description for item in self.items)
        return f"{self.severity.upper()} {self.code} [{self.sheet}] at ({x:g}, {y:g}): {self.message} ({things})"


@dataclass
class ErcReport:
    """``violations`` are the active ones; those matched by an exclusion
    saved in the project are in ``excluded``, and saved exclusions that no
    longer match anything in ``stale_exclusions``."""

    violations: list[Violation]
    connectivity: ConnectivityResult
    settings: ErcSettings
    excluded: list[Violation] = field(default_factory=list)
    stale_exclusions: list[str] = field(default_factory=list)

    def errors(self) -> list[Violation]:
        return [v for v in self.violations if v.severity == "error"]

    def warnings(self) -> list[Violation]:
        return [v for v in self.violations if v.severity == "warning"]

    def by_code(self, code: str) -> list[Violation]:
        return [v for v in self.violations if v.code == code]

    def to_kicad_json(self, include_exclusions: bool = False) -> dict:
        """The same shape as ``kicad-cli sch erc --format json``
        (``--severity-exclusions`` with ``include_exclusions``)."""
        sheets: dict[str, list] = defaultdict(list)
        violations = self.violations + (self.excluded if include_exclusions else [])

        for violation in violations:
            entry = {
                "description": violation.message,
                "items": [
                    {
                        "description": item.description,
                        "pos": {"x": item.position[0] / 1e6, "y": item.position[1] / 1e6},
                        **({"uuid": item.uuid} if item.uuid else {}),
                    }
                    # ``RC_ITEM::GetJsonViolation`` writes the main and
                    # auxiliary items only.
                    for item in violation.items[:2]
                ],
                "severity": violation.severity,
                "type": violation.code,
            }

            if violation.excluded:
                entry["excluded"] = True

                if violation.comment:
                    entry["comment"] = violation.comment

            sheets[violation.report_sheet or violation.sheet].append(entry)

        return {
            "coordinate_units": "mm",
            "sheets": [{"path": path, "violations": violations} for path, violations in sheets.items()],
            "source": "KiGen",
        }


NIL_UUID = "00000000-0000-0000-0000-000000000000"

# Checks whose markers KiCad does not bind to a sheet
# (``ERC_ITEM::SetSheetSpecificPath``); every other check does.
_UNBOUND_CODES = {"endpoint_off_grid", "duplicate_sheet_names", "different_unit_footprint"}

# Checks that also record their auxiliary item's sheet.
_AUX_SHEET_CODES = {
    "multiple_net_names",
    "pin_to_pin",
    "different_unit_net",
    "same_local_global_label",
    "similar_labels",
    "similar_power",
    "similar_label_and_power",
}

# Checks whose markers KiCad gives their main item's sheet
# (``SetItemsSheetPaths``); ``ERC_REPORT`` lists every other marker under the
# root sheet, wherever its items are.
_LOCATED_CODES = {
    "multiple_net_names",
    "no_connect_connected",
    "no_connect_dangling",
    "pin_not_connected",
    "single_global_label",
    "hier_label_mismatch",
    "missing_unit",
    "missing_input_pin",
    "missing_bidi_pin",
    "missing_power_pin",
    "pin_to_pin",
    "pin_not_driven",
    "power_pin_not_driven",
    "different_unit_net",
    "same_local_global_label",
    "similar_labels",
    "similar_power",
    "similar_label_and_power",
}

DEFAULT_MESSAGES = {
    "pin_not_connected": "Pin not connected",
    "pin_not_driven": "Input pin not driven by any Output pins",
    "power_pin_not_driven": "Input Power pin not driven by any Output Power pins",
    "hier_label_mismatch": "Mismatch between hierarchical labels and sheet pins",
    "no_connect_connected": "A pin with a \"no connection\" flag is connected",
    "no_connect_dangling": "Unconnected \"no connection\" flag",
    "label_dangling": "Label not connected to anything",
    "global_label_dangling": "Global label not connected anywhere else in the schematic",
    "similar_labels": "Labels are similar (lower/upper case difference only)",
    "similar_power": "Power pins are similar (lower/upper case difference only)",
    "similar_label_and_power": "Power pin and label are similar (lower/upper case difference only)",
    "single_global_label": "Global label only appears once in the schematic",
    "same_local_global_label": "Local and global labels have same name",
    "different_unit_footprint": "Different footprint assigned in another unit of the symbol",
    "different_unit_net": "Different net assigned to a shared pin in another unit of the symbol",
    "multiple_net_names": "More than one name given to this bus or net",
    "net_not_bus_member": "Net is graphically connected to a bus but not a bus member",
    "bus_to_net_conflict": "Invalid connection between bus and net items",
    "bus_to_bus_conflict": "Buses are graphically connected but share no bus members",
    "wire_dangling": "Wires not connected to anything",
    "duplicate_sheet_names": "Duplicate sheet names within a given sheet",
    "endpoint_off_grid": "Symbol pin or wire end off connection grid",
    "four_way_junction": "Four items connected at a single point",
    "label_multiple_wires": "Label connects more than one wire",
    "unconnected_wire_endpoint": "Unconnected wire endpoint",
    "missing_unit": "Unplaced units",
    "missing_input_pin": "Symbol has input pins that are not placed",
    "missing_bidi_pin": "Symbol has bidirectional pins that are not placed",
    "missing_power_pin": "Symbol has power input pins that are not placed",
}


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _pin_type(item: _Item) -> str:
    return item.pin.electrical_type if item.pin.electrical_type in PIN_TYPE_TEXT else "unspecified"


def _pin_visible(item: _Item) -> bool:
    return not item.pin.library_pin.hidden


def _is_stacked(first: _Item, second: _Item) -> bool:
    """``SCH_PIN::IsStacked``."""
    connectable = {"passive", "free"}
    a, b = _pin_type(first), _pin_type(second)
    return (
        first.pin.symbol is second.pin.symbol
        and first.points[0] == second.points[0]
        and (first.pin.name or "") == (second.pin.name or "")
        and (a == b or a in connectable or b in connectable)
    )


def _priority(item: _Item) -> int:
    """``CONNECTION_SUBGRAPH::GetDriverPriority`` (annotation not considered)."""
    if item.kind == "pin":
        return Priority.POWER_PIN if item.pin.is_global_power else Priority.PIN

    return {
        "sheet_pin": Priority.SHEET_PIN,
        "hier_label": Priority.HIER_LABEL,
        "label": Priority.LOCAL_LABEL,
        "global_label": Priority.GLOBAL,
    }.get(item.kind, Priority.NONE)


def _strnum_key(text: str):
    """``StrNumCmp`` ordering: digit runs compare numerically."""
    parts = []
    number = ""

    for char in text or "":
        if char.isdigit():
            number += char
            continue

        if number:
            parts.append((0, int(number), ""))
            number = ""

        parts.append((1, 0, char.upper()))

    if number:
        parts.append((0, int(number), ""))

    return parts


def _describe(item: _Item) -> str:
    if item.kind == "pin":
        pin = item.pin
        hidden = "Hidden pin" if pin.library_pin.hidden else "Pin"
        name = pin.shown_name
        parts = ([name] if name and name != "~" else []) + [
            PIN_TYPE_TEXT.get(pin.electrical_type, "Unspecified"),
            (pin.library_pin.graphic_style or "line").replace("_", " ").capitalize(),
        ]
        return f"Symbol {pin.reference} {hidden} {pin.shown_number} [{', '.join(parts)}]"

    if item.kind in {"wire", "bus"}:
        (x1, y1), (x2, y2) = item.start, item.end
        length = math.hypot(x2 - x1, y2 - y1) / 10000
        direction = "Horizontal " if y1 == y2 else "Vertical " if x1 == x2 else ""
        noun = "Wire" if item.kind == "wire" else "Bus"
        return f"{direction}{noun}, length {length:.4f} mm"

    names = {
        "label": "Label",
        "global_label": "Global Label",
        "hier_label": "Hierarchical Label",
        "directive": "Directive Label",
    }

    if item.kind in names:
        return f"{names[item.kind]} '{item.text}'"

    if item.kind == "sheet_pin":
        return f"Hierarchical Sheet Pin {item.text}"

    if item.kind == "no_connect":
        return "No Connect"

    if item.kind == "junction":
        return "Junction"

    if item.kind == "bus_entry":
        return "Bus to Wire Entry"

    return item.kind


def _position(item: _Item) -> tuple[int, int]:
    if item.kind in {"wire", "bus"}:
        return item.start

    if item.kind == "bus_entry" and item.source is not None:
        return item.source.start

    return item.points[0]


def _screen_key(item: _Item) -> tuple:
    """Identifies an item on its *screen* (file), the same for every sheet
    instance of that file, like KiCad's item pointers."""
    pin_number = item.pin.number if item.pin is not None else None
    symbol_uuid = getattr(item.pin.symbol, "uuid", None) if item.pin is not None else None
    return (id(item.sheet.schematic), item.kind, item.points[0], item.text, pin_number, symbol_uuid)


# ---------------------------------------------------------------------------
# the checker
# ---------------------------------------------------------------------------


class _Erc:
    def __init__(self, result: ConnectivityResult, settings: ErcSettings):
        self.result = result
        self.settings = settings
        self.violations: list[Violation] = []
        self.subgraph_of: dict[int, Subgraph] = {}
        self.items_by_sheet: dict[str, list[_Item]] = defaultdict(list)
        self.instances = {instance.kiid_path: instance for instance in result.hierarchy.instances}
        self.aliases: dict[str, list[str]] = {}
        self.root_human_path = result.hierarchy.root_instance.human_path

        for instance in result.hierarchy.instances:
            self.aliases.update(parse_bus_aliases(instance.schematic))

        for subgraph in result.subgraphs:
            final = subgraph

            while final.absorbed_by is not None:
                final = final.absorbed_by

            for item in subgraph.items:
                # An absorbed subgraph shares its items with the absorbing one.
                if id(item) not in self.subgraph_of:
                    self.items_by_sheet[subgraph.sheet.kiid_path].append(item)

                self.subgraph_of[id(item)] = final

        self.nets: dict[str, list[Subgraph]] = defaultdict(list)

        for subgraph in result.driver_subgraphs:
            if subgraph.absorbed or subgraph.connection is None:
                continue

            self.nets[subgraph.connection.full_name].append(subgraph)

        self.global_label_cache: set[str] = set()
        self.local_label_cache: set[tuple[str, str]] = set()

        for subgraph in result.driver_subgraphs:
            driver = subgraph.driver

            if driver is None or not subgraph.strong:
                continue

            name = driver.text if driver.kind != "pin" else (driver.pin.symbol.value or "")

            if driver.kind in {"label", "hier_label"}:
                self.local_label_cache.add((subgraph.sheet.kiid_path, escape_net_name(name)))
            elif driver.kind == "global_label" or driver.kind == "pin":
                self.global_label_cache.add(escape_net_name(name))

        self._dangling = {}

        for kiid_path, items in self.items_by_sheet.items():
            self._dangling[kiid_path] = self._dangling_state(items)

    # -- reporting -----------------------------------------------------------

    def report(
        self,
        code: str,
        sheet_path: str,
        items: list[_Item],
        position: tuple[int, int],
        message: str | None = None,
        severity: str | None = None,
        located: bool | None = None,
    ) -> None:
        """Record a violation.  ``located`` says whether KiCad gives the marker
        its main item's sheet (``ERC_ITEM::SetItemsSheetPaths``); reports
        list located violations under that sheet and all others under the
        root sheet.  It defaults by ``code``."""
        severity = severity or self.settings.severity(code)

        if severity == "ignore":
            return

        instance = self.instances.get(sheet_path)
        human = instance.human_path if instance is not None else sheet_path
        report_sheet = human
        is_located = code in _LOCATED_CODES if located is None else located

        if not is_located:
            report_sheet = self.root_human_path

        aux_path = None

        if is_located and code in _AUX_SHEET_CODES and len(items) > 1:
            aux_path = items[1].sheet.kiid_path

        self.violations.append(
            Violation(
                code=code,
                severity=severity,
                message=message or DEFAULT_MESSAGES.get(code, code),
                sheet=human,
                items=[ErcItem(_describe(item), _position(item), item.uuid) for item in items],
                position=position,
                report_sheet=report_sheet,
                sheet_path=sheet_path,
                specific_path=None if code in _UNBOUND_CODES else sheet_path,
                main_path=sheet_path if is_located else None,
                aux_path=aux_path,
            )
        )

    # -- dangling states (SCH_ITEM::UpdateDanglingState) ----------------------

    def _dangling_state(self, items: list[_Item]) -> dict[int, object]:
        by_point: dict[tuple[int, int], list[tuple[str, _Item]]] = defaultdict(list)
        wires: list[_Item] = []
        buses: list[_Item] = []

        for item in items:
            kind = item.kind

            if kind == "wire":
                by_point[item.start].append(("WIRE_END", item))
                by_point[item.end].append(("WIRE_END", item))
                wires.append(item)
            elif kind == "bus":
                by_point[item.start].append(("BUS_END", item))
                by_point[item.end].append(("BUS_END", item))
                buses.append(item)
            elif kind == "junction":
                by_point[item.points[0]].append(("JUNCTION_END", item))
            elif kind == "pin":
                by_point[item.points[0]].append(("PIN_END", item))
            elif kind in {"label", "global_label", "hier_label", "directive"}:
                by_point[item.points[0]].append(("LABEL_END", item))
            elif kind == "sheet_pin":
                by_point[item.points[0]].append(("SHEET_LABEL_END", item))
            elif kind == "no_connect":
                by_point[item.points[0]].append(("NO_CONNECT_END", item))
            elif kind == "bus_entry" and item.source is not None:
                by_point[item.source.start].append(("WIRE_ENTRY_END", item))
                by_point[item.source.end].append(("WIRE_ENTRY_END", item))

        state: dict[int, object] = {}

        for item in items:
            kind = item.kind

            if kind in {"wire", "bus"}:

                def end_dangling(point, line=item) -> bool:
                    for end_type, other in by_point.get(point, []):
                        if other is line:
                            continue

                        if line.kind == "wire" and end_type not in {"BUS_END", "BUS_ENTRY_END"}:
                            return False

                        if line.kind == "bus" and end_type not in {"WIRE_END", "PIN_END"}:
                            return False

                    return True

                state[id(item)] = (end_dangling(item.start), end_dangling(item.end))
            elif kind == "pin":
                dangling = True

                for end_type, other in by_point.get(item.points[0], []):
                    if other.kind == "pin" and other.pin.symbol is item.pin.symbol:
                        continue

                    if end_type in {"PIN_END", "LABEL_END", "SHEET_LABEL_END", "WIRE_END", "NO_CONNECT_END", "JUNCTION_END"}:
                        dangling = False
                        break

                state[id(item)] = dangling
            elif kind in {"label", "global_label", "hier_label", "directive", "sheet_pin"}:
                point = item.points[0]
                dangling = True

                for end_type, other in by_point.get(point, []):
                    if other is item:
                        continue

                    if end_type in {"PIN_END", "LABEL_END", "SHEET_LABEL_END", "NO_CONNECT_END"}:
                        dangling = False
                        break

                if dangling:
                    dangling = not any(segment_hit(point, bus.start, bus.end, 1) for bus in buses)

                if dangling:
                    dangling = not any(segment_hit(point, wire.start, wire.end, 1) for wire in wires)

                state[id(item)] = dangling
            elif kind == "bus_entry" and item.source is not None:
                start, end = item.source.start, item.source.end
                has_wire = [False, False]
                has_bus = [False, False]

                for wire in wires:
                    for point in (wire.start, wire.end):
                        if point == start:
                            has_wire[0] = True
                        elif point == end:
                            has_wire[1] = True

                for bus in buses:
                    if segment_hit(start, bus.start, bus.end, 0):
                        has_bus[0] = True
                    elif segment_hit(end, bus.start, bus.end, 0):
                        has_bus[1] = True

                start_dangling = end_dangling_flag = True

                if (has_wire[0] and has_bus[1]) or (has_wire[1] and has_bus[0]):
                    start_dangling = end_dangling_flag = False
                elif has_wire[0] or has_bus[0]:
                    start_dangling = False
                elif has_wire[1] or has_bus[1]:
                    end_dangling_flag = False

                state[id(item)] = (start_dangling, end_dangling_flag)

        return state

    def dangling(self, item: _Item):
        return self._dangling[item.sheet.kiid_path].get(id(item), False)

    # -- CONNECTION_GRAPH::RunERC ---------------------------------------------

    def run_connection_graph_checks(self) -> None:
        # KiCad checks a subgraph once per *screen* driver (the first in its
        # subgraph list).  An item's per-sheet connections live in an
        # ``unordered_map`` which (libstdc++, few sheets) iterates in reverse
        # insertion order, so of the instances of one sheet file it meets the
        # last one in sheet-list order first.
        sheet_rank = {instance.kiid_path: index for index, instance in enumerate(self.result.hierarchy.kicad_order())}
        chosen: dict[tuple, Subgraph] = {}

        for subgraph in self.result.subgraphs:
            if subgraph.absorbed or subgraph.is_bus_member or subgraph.driver is None:
                continue

            key = _screen_key(subgraph.driver)
            current = chosen.get(key)

            if current is None or sheet_rank.get(subgraph.sheet.kiid_path, 0) > sheet_rank.get(current.sheet.kiid_path, 0):
                chosen[key] = subgraph

        for subgraph in self.result.subgraphs:
            if subgraph.absorbed or subgraph.is_bus_member:
                continue

            if subgraph.driver is not None and chosen.get(_screen_key(subgraph.driver)) is not subgraph:
                continue

            self.check_multiple_drivers(subgraph)
            self.check_bus_to_net(subgraph)
            self.check_bus_entry_membership(subgraph)
            # ``ercCheckBusToBusConflicts`` needs a global label and a sheet
            # pin / hierarchical label whose *item* connections are buses,
            # but during ERC only the driver's connection is typed, so KiCad 9
            # never reports bus_to_bus_conflict (checked with kicad-cli on
            # group and vector buses); KiGen does not either.
            self.check_floating_wires(subgraph)
            self.check_dangling_wire_endpoints(subgraph)
            self.check_no_connects(subgraph)
            self.check_labels(subgraph)

        self.check_directive_labels()
        self.check_hier_sheets()
        self.check_single_global_label()

    def check_multiple_drivers(self, subgraph: Subgraph) -> None:
        if not subgraph.multiple_drivers or subgraph.driver is None:
            return

        engine_name = self._driver_name

        for driver in subgraph.drivers:
            if driver is subgraph.driver:
                continue

            if driver.kind in {"global_label", "hier_label", "label"} or (
                driver.kind == "pin" and driver.pin.is_global_power
            ):
                primary = engine_name(subgraph.driver, subgraph)
                secondary = engine_name(driver, subgraph)

                if primary == secondary:
                    continue

                self.report(
                    "multiple_net_names",
                    subgraph.sheet.kiid_path,
                    [subgraph.driver, driver],
                    driver.points[0],
                    f"Both {unescape_net_name(primary)} and {unescape_net_name(secondary)} are attached to the same "
                    f"items; {unescape_net_name(primary)} will be used in the netlist",
                )
                return

    @staticmethod
    def _driver_name(item: _Item, subgraph: Subgraph | None = None) -> str:
        """``CONNECTION_SUBGRAPH::GetNameForDriver`` (the engine records it
        for a subgraph's drivers)."""
        if subgraph is not None and id(item) in subgraph.driver_names:
            return subgraph.driver_names[id(item)]

        if item.kind == "pin" and item.pin.is_global_power:
            # ``SCH_PIN::GetDefaultNetName``: a power symbol's value, else the
            # hidden power pin's own name.
            if item.pin.is_on_power_symbol:
                return escape_net_name(_shown_text(item.pin.symbol.value or "", item.sheet, None))

            return escape_net_name(item.pin.library_pin.name or "")

        return item.name_cache or escape_net_name(item.text)

    def check_bus_to_net(self, subgraph: Subgraph) -> None:
        net_item = bus_item = None

        for item in subgraph.items:
            if item.kind in {"wire", "bus"}:
                if item.kind == "bus":
                    bus_item = bus_item or item
                else:
                    net_item = net_item or item
            elif item.kind in {"label", "global_label", "sheet_pin", "hier_label"}:
                connection = _Conn(subgraph.sheet)
                connection.configure(self._driver_name(item), self.aliases)

                if connection.is_bus:
                    bus_item = bus_item or item
                else:
                    net_item = net_item or item

        if net_item is not None and bus_item is not None:
            self.report("bus_to_net_conflict", subgraph.sheet.kiid_path, [net_item, bus_item], _position(net_item))

    def _connected_bus(self, entry: _Item) -> _Item | None:
        """``SCH_BUS_WIRE_ENTRY::m_connected_bus_item``: at each end of the
        entry, the last bus line (in file order) ending there, else a bus
        line passing through it; the later end wins."""
        if entry.source is None:
            return None

        buses = sorted(
            (item for item in self.items_by_sheet.get(entry.sheet.kiid_path, []) if item.kind == "bus"),
            key=lambda item: item.order,
        )
        connected = None

        for point in (entry.source.start, entry.source.end):
            ending = [bus for bus in buses if point in (bus.start, bus.end)]

            if ending:
                connected = ending[-1]
                continue

            crossing = next((bus for bus in buses if segment_hit(point, bus.start, bus.end, 0)), None)

            if crossing is not None:
                connected = crossing

        return connected

    def _erc_net_name(self, subgraph: Subgraph) -> str:
        """``m_driver_connection->Name()`` during ERC: ``RunERC`` re-resolves
        each subgraph's driver first, which renames its connection after the
        driver alone (a lone pin gives ``Net-(...)``, not ``unconnected-``)."""
        if subgraph.driver is None:
            return subgraph.connection.full_name if subgraph.connection is not None else ""

        connection = _Conn(subgraph.sheet, subgraph.driver)
        connection.configure(self._driver_name(subgraph.driver, subgraph), self.aliases)
        connection.set_driver(subgraph.driver)
        return connection.full_name

    def check_bus_entry_membership(self, subgraph: Subgraph) -> None:
        """``ercCheckBusToBusEntryConflicts``: a net drawn onto a bus through a
        bus entry must be one of the bus's members."""
        if not self.settings.enabled("net_not_bus_member") or subgraph.connection is None:
            return

        entry = next((item for item in subgraph.items if item.kind == "bus_entry"), None)
        bus = self._connected_bus(entry) if entry is not None else None

        if bus is None:
            return

        bus_graph = self.subgraph_of.get(id(bus))
        bus_connection = bus_graph.connection if bus_graph is not None else None

        if bus_connection is None:
            return

        def full_local_name(connection: _Conn) -> str:
            return connection.local_prefix + connection.local_name + connection.suffix

        # The entry's connection keeps the local name it was given when first
        # cloned from the driver connection, before hierarchy propagation
        # renamed the net (``SCH_CONNECTION::Clone`` only sets an empty one).
        entry_connection = _Conn(subgraph.sheet)

        if subgraph.driver is not None:
            entry_connection.configure(self._driver_name(subgraph.driver, subgraph), self.aliases)

        names = {full_local_name(entry_connection)}
        base = subgraph.sheet.human_path

        for driver in subgraph.drivers:
            names.add(base + self._driver_name(driver, subgraph))

        for member in bus_connection.members:
            candidates = member.members if member.type in {"bus", "group"} else [member]

            if any(full_local_name(candidate) in names for candidate in candidates):
                return

        if subgraph.driver is not None and _priority(subgraph.driver) >= Priority.POWER_PIN:
            return

        self.report(
            "net_not_bus_member",
            subgraph.sheet.kiid_path,
            [entry, bus],
            _position(entry),
            f"Net {unescape_net_name(self._erc_net_name(subgraph))} is graphically connected to bus "
            f"{unescape_net_name(bus_connection.full_name)} but is not a member of that bus",
        )

    def check_floating_wires(self, subgraph: Subgraph) -> None:
        if subgraph.driver is not None:
            return

        wires = [item for item in subgraph.items if item.kind in {"wire", "bus_entry"}]

        if wires:
            self.report("wire_dangling", subgraph.sheet.kiid_path, wires[:4], _position(wires[0]))

    def check_dangling_wire_endpoints(self, subgraph: Subgraph) -> None:
        for item in subgraph.items:
            if item.kind == "wire":
                start_dangling, end_dangling = self.dangling(item)

                if start_dangling:
                    self.report("unconnected_wire_endpoint", subgraph.sheet.kiid_path, [item], item.start,
                                "Unconnected wire endpoint")

                if end_dangling:
                    self.report("unconnected_wire_endpoint", subgraph.sheet.kiid_path, [item], item.end,
                                "Unconnected wire endpoint")
            elif item.kind == "bus_entry" and item.source is not None:
                start_dangling, end_dangling = self.dangling(item)

                if start_dangling:
                    self.report("unconnected_wire_endpoint", subgraph.sheet.kiid_path, [item], item.source.start,
                                "Unconnected wire to bus entry")

                if end_dangling:
                    self.report("unconnected_wire_endpoint", subgraph.sheet.kiid_path, [item], item.source.end,
                                "Unconnected wire to bus entry")

    def _name_of(self, subgraph: Subgraph) -> str:
        return subgraph.connection.full_name if subgraph.connection is not None else ""

    def check_no_connects(self, subgraph: Subgraph) -> None:
        sheet = subgraph.sheet.kiid_path
        unique_pins: list[_Item] = []
        unique_labels: list[_Item] = []
        own_pin: _Item | None = None

        def process(graph: Subgraph) -> None:
            nonlocal own_pin

            for item in graph.items:
                if item.kind == "pin":
                    if graph is subgraph:
                        own_pin = item

                    if not any(_is_stacked(item, other) for other in unique_pins):
                        unique_pins.append(item)
                elif item.kind in {"label", "global_label", "hier_label"}:
                    unique_labels.append(item)

        neighbours = self.nets.get(self._name_of(subgraph)) if subgraph.driver is not None else None

        if neighbours:
            for graph in neighbours:
                process(graph)
        else:
            process(subgraph)

        if subgraph.no_connect is not None:
            nc_point = subgraph.no_connect.points[0]

            if any(item.points[0] == nc_point for item in subgraph.items if item.kind in {"sheet_pin", "hier_label"}):
                return

            for item in self.items_by_sheet[sheet]:
                if item.kind == "pin" and item.points[0] == nc_point and _pin_type(item) == "no_connect":
                    return

            if len(unique_pins) > 1 and self.settings.enabled("no_connect_connected"):
                if own_pin is not None:
                    self.report("no_connect_connected", sheet, [own_pin, subgraph.no_connect], own_pin.points[0])
                else:
                    self.report("no_connect_connected", sheet, [subgraph.no_connect], nc_point)

            if not unique_pins and not unique_labels:
                self.report("no_connect_dangling", sheet, [subgraph.no_connect], nc_point)

            return

        has_other = False
        pins: list[_Item] = []

        for item in subgraph.items:
            if item.kind == "pin":
                if not has_other and pins and not item.pin.is_on_power_symbol:
                    if any(not _is_stacked(item, other) for other in pins):
                        has_other = True

                pins.append(item)
            elif _priority(item) != Priority.NONE:
                has_other = True

        pin = pins[0] if pins else None

        for test in pins:
            if _pin_type(test) == "power_in" and not test.pin.is_global_power:
                pin = test
                break

        if pin is not None and not has_other and not pin.pin.is_global_power and not pin.pin.is_on_power_symbol:
            final = self.subgraph_of.get(id(pin), subgraph)

            if final.connection is not None:
                if (
                    final.connection.full_name in self.global_label_cache
                    or (sheet, final.connection.bare_name) in self.local_label_cache
                ):
                    has_other = True

        if pin is not None and not has_other and _pin_type(pin) not in {"no_connect", "free"}:
            self.report("pin_not_connected", sheet, [pin], pin.points[0])

        if len(pins) > 1:
            for test in pins:
                if test.pin.is_on_power_symbol and self.dangling(test):
                    self.report("pin_not_connected", sheet, [test], test.points[0])

    def check_labels(self, subgraph: Subgraph) -> None:
        if subgraph.connection is None or subgraph.driver is None:
            return

        if subgraph.connection.is_bus:
            return

        sheet = subgraph.sheet.kiid_path
        has_nc = subgraph.no_connect is not None
        label_map: dict[str, list[_Item]] = defaultdict(list)
        pin_count = sum(1 for item in subgraph.items if item.kind == "pin")

        def code_for(kind: str) -> str:
            return "global_label_dangling" if kind == "global_label" else "label_dangling"

        for item in subgraph.items:
            if item.kind in {"label", "global_label", "hier_label"}:
                label_map[item.kind].append(item)

                if self.dangling(item):
                    self.report(code_for(item.kind), sheet, [item], item.points[0])
                    return

        if not label_map:
            return

        for parents in subgraph.bus_parents.values():
            for parent in parents:
                if parent.no_connect is not None:
                    has_nc = True
                    break

                ancestor = parent.hier_parent

                while ancestor is not None:
                    if ancestor.no_connect is not None:
                        has_nc = True
                        break

                    ancestor = ancestor.hier_parent

        if pin_count > 1:
            return

        net_name = self._name_of(subgraph)

        for kind in ("label", "global_label", "hier_label"):
            for label in label_map.get(kind, []):
                all_pins = pin_count

                for neighbour in self.nets.get(net_name, []):
                    if neighbour is subgraph:
                        continue

                    if neighbour.no_connect is not None:
                        has_nc = True

                    all_pins += sum(1 for item in neighbour.items if item.kind == "pin")

                if (all_pins == 1 and not has_nc) or all_pins == 0:
                    self.report(code_for(kind), sheet, [label], label.points[0])

    def check_directive_labels(self) -> None:
        for kiid_path, items in self.items_by_sheet.items():
            areas = None

            for item in items:
                if item.kind == "directive" and self.dangling(item):
                    if areas is None:
                        areas = parse_rule_areas(item.sheet.schematic)

                    # ``SCH_DIRECTIVE_LABEL::IsDangling``: not when attached
                    # to a rule area's border (within 5 IU, CollideEdge).
                    if any(_on_outline(item.points[0], outline, 5) for outline in areas):
                        continue

                    self.report("label_dangling", kiid_path, [item], item.points[0])

    def check_hier_sheets(self) -> None:
        for instance in self.result.hierarchy.instances:
            items = self.items_by_sheet.get(instance.kiid_path, [])

            if instance.parent is None:
                for item in items:
                    if item.kind == "hier_label":
                        self.report(
                            "pin_not_connected",
                            instance.kiid_path,
                            [item],
                            item.points[0],
                            f'Hierarchical label "{item.text}" in root sheet cannot be connected to '
                            "non-existent parent sheet",
                        )

            sheet_pins: dict[str, list[_Item]] = defaultdict(list)

            for item in items:
                if item.kind == "sheet_pin":
                    sheet_pins[item.sheet_block.uuid or ""].append(item)

            for child in instance.children:
                block_uuid = child.sheet.uuid if child.sheet is not None else ""
                pins = sheet_pins.get(block_uuid or "", [])
                by_name: dict[str, _Item] = {}

                for pin in pins:
                    by_name[pin.text] = pin

                    if self.dangling(pin):
                        self.report("pin_not_connected", instance.kiid_path, [pin], pin.points[0])

                if not self.settings.enabled("hier_label_mismatch"):
                    continue

                labels: dict[str, _Item] = {}
                matched: set[str] = set()

                for item in self.items_by_sheet.get(child.kiid_path, []):
                    if item.kind == "hier_label":
                        if item.text in by_name:
                            matched.add(item.text)
                        else:
                            labels[item.text] = item

                for name in sorted(set(by_name) - matched):
                    pin = by_name[name]
                    self.report(
                        "hier_label_mismatch",
                        instance.kiid_path,
                        [pin],
                        pin.points[0],
                        f"Sheet pin {name} has no matching hierarchical label inside the sheet",
                    )

                for name in sorted(labels):
                    label = labels[name]
                    self.report(
                        "hier_label_mismatch",
                        child.kiid_path,
                        [label],
                        label.points[0],
                        f"Hierarchical label {name} has no matching sheet pin in the parent sheet",
                    )

    def check_single_global_label(self) -> None:
        if not self.settings.enabled("single_global_label"):
            return

        counts: dict[str, list] = {}

        for instance in self.result.hierarchy.instances:
            for item in self.items_by_sheet.get(instance.kiid_path, []):
                if item.kind == "global_label":
                    entry = counts.setdefault(escape_net_name(item.text), [0, item, instance.kiid_path])
                    entry[0] += 1

        for count, item, sheet in counts.values():
            if count == 1:
                self.report("single_global_label", sheet, [item], item.points[0])

    # -- ERC_TESTER ----------------------------------------------------------

    def run_tester_checks(self) -> None:
        self.test_duplicate_sheet_names()
        self.test_multiunit_footprints()
        self.test_missing_units()
        self.test_mult_unit_pin_conflicts()
        self.test_pin_to_pin()
        self.test_similar_labels()
        self.test_same_local_global_label()
        self.test_no_connect_pins()
        self.test_off_grid_endpoints()
        self.test_four_way_junction()
        self.test_label_multiple_wires()

    def _screens(self):
        """One sheet instance per schematic file (KiCad's SCH_SCREENS)."""
        seen: set[int] = set()

        for instance in self.result.hierarchy.instances:
            if id(instance.schematic) in seen:
                continue

            seen.add(id(instance.schematic))
            yield instance

    def test_duplicate_sheet_names(self) -> None:
        if not self.settings.enabled("duplicate_sheet_names"):
            return

        for instance in self._screens():
            blocks = [child.sheet for child in instance.children if child.sheet is not None]

            for index, first in enumerate(blocks):
                for second in blocks[index + 1:]:
                    if (first.name or "").lower() == (second.name or "").lower():
                        self.violations.append(
                            Violation(
                                "duplicate_sheet_names",
                                self.settings.severity("duplicate_sheet_names"),
                                DEFAULT_MESSAGES["duplicate_sheet_names"],
                                instance.human_path,
                                [
                                    ErcItem(f"Hierarchical Sheet {first.name}", (to_iu(first.x), to_iu(first.y)), first.uuid),
                                    ErcItem(
                                        f"Hierarchical Sheet {second.name}", (to_iu(second.x), to_iu(second.y)), second.uuid
                                    ),
                                ],
                                (to_iu(first.x), to_iu(first.y)),
                                self.root_human_path,
                                instance.kiid_path,
                            )
                        )

    def _symbols_by_reference(self) -> dict[str, list[tuple]]:
        """Annotated symbol units per reference: (instance, symbol, library symbol, first pin item)."""
        symbols: dict[str, list[tuple]] = defaultdict(list)
        seen: set[tuple] = set()

        for instance in self.result.hierarchy.instances:
            for item in self.items_by_sheet.get(instance.kiid_path, []):
                if item.kind != "pin":
                    continue

                key = (instance.kiid_path, id(item.pin.symbol))

                if key in seen:
                    continue

                seen.add(key)
                reference = item.pin.reference or ""

                if not reference or reference.startswith("#") or reference.endswith("?"):
                    continue

                symbols[reference].append((instance, item.pin.symbol, item.pin.library_symbol, item))

        return symbols

    def test_multiunit_footprints(self) -> None:
        if not self.settings.enabled("different_unit_footprint"):
            return

        for reference, units in self._symbols_by_reference().items():
            if len(units) < 2:
                continue

            first_instance, first_symbol, _library, _item = units[0]
            footprint = first_symbol.properties.get("Footprint", "")

            if not footprint:
                continue

            for instance, symbol, _library, _item in units[1:]:
                other = symbol.properties.get("Footprint", "")

                if other and other != footprint:
                    self.violations.append(
                        Violation(
                            "different_unit_footprint",
                            self.settings.severity("different_unit_footprint"),
                            f"Different footprints assigned to {reference} and {reference}",
                            instance.human_path,
                            [ErcItem(f"Symbol {reference}", (to_iu(symbol.x or 0), to_iu(symbol.y or 0)), symbol.uuid)],
                            (to_iu(symbol.x or 0), to_iu(symbol.y or 0)),
                            self.root_human_path,
                            instance.kiid_path,
                        )
                    )

    def test_missing_units(self) -> None:
        for reference, units in sorted(self._symbols_by_reference().items()):
            instance, symbol, library, _item = units[0]

            if library is None or len(units) == library.unit_count:
                continue

            placed = {unit_symbol.unit for _i, unit_symbol, _l, _p in units}
            missing = sorted(set(range(1, library.unit_count + 1)) - placed)
            position = (to_iu(symbol.x or 0), to_iu(symbol.y or 0))
            item = ErcItem(f"Symbol {reference} [{symbol.value}]", position, symbol.uuid)

            def report(code: str, unit_set: list[int], text: str) -> None:
                if not unit_set or not self.settings.enabled(code):
                    return

                letters = [_unit_name(unit) for unit in unit_set[:3]]
                listing = "[ " + ", ".join(letters) + (", ..." if len(unit_set) > 3 else "") + " ]"
                self.violations.append(
                    Violation(
                        code,
                        self.settings.severity(code),
                        text % (reference, listing),
                        instance.human_path,
                        [item],
                        position,
                        instance.human_path,
                        instance.kiid_path,
                        specific_path=instance.kiid_path,
                        main_path=instance.kiid_path,
                    )
                )

            report("missing_unit", missing, "Symbol %s has unplaced units %s")
            power, inputs, bidi = [], [], []

            for unit in missing:
                types = {pin.electrical_type for pin in library.pins_for(unit, 1)}

                if "power_in" in types:
                    power.append(unit)

                if "bidirectional" in types:
                    bidi.append(unit)

                if "input" in types:
                    inputs.append(unit)

            report("missing_power_pin", power, "Symbol %s has input power pins in units %s that are not placed.")
            report("missing_input_pin", inputs, "Symbol %s has input pins in units %s that are not placed.")
            report("missing_bidi_pin", bidi, "Symbol %s has bidirectional pins in units %s that are not placed.")

    def _net_pin_items(self):
        for name, subgraphs in self.nets.items():
            yield name, subgraphs, [
                (item, subgraph.sheet) for subgraph in subgraphs for item in subgraph.items if item.kind == "pin"
            ]

    def test_mult_unit_pin_conflicts(self) -> None:
        if not self.settings.enabled("different_unit_net"):
            return

        seen: dict[str, tuple[str, _Item]] = {}

        for name, _subgraphs, pins in self._net_pin_items():
            for item, sheet in pins:
                library = item.pin.library_symbol

                if library is None or library.unit_count < 2:
                    continue

                key = f"{item.pin.reference}:{item.pin.shown_number}"

                if key not in seen:
                    seen[key] = (name, item)
                elif seen[key][0] != name:
                    self.report(
                        "different_unit_net",
                        sheet.kiid_path,
                        [item, seen[key][1]],
                        item.points[0],
                        f"Pin {item.pin.shown_number} is connected to both {name} and {seen[key][0]}",
                    )

    def test_pin_to_pin(self) -> None:
        settings = self.settings

        for _name, subgraphs, pins in self._net_pin_items():
            has_no_connect = any(subgraph.no_connect is not None for subgraph in subgraphs)
            pins = sorted(
                pins,
                key=lambda pair: (_strnum_key(pair[0].pin.reference or ""), _strnum_key(pair[0].pin.number)),
            )
            power_net = any(_pin_type(item) == "power_in" for item, _sheet in pins)
            needs_driver: tuple | None = None
            needs_driver_type = "unspecified"
            has_driver = False
            mismatches: list[tuple[int, int, int]] = []
            counts: dict[int, int] = {}

            for ref_index, (ref_item, ref_sheet) in enumerate(pins):
                ref_type = _pin_type(ref_item)

                if ref_type in DRIVEN_PIN_TYPES:
                    if (
                        needs_driver is None
                        or (not _pin_visible(needs_driver[0]) and _pin_visible(ref_item))
                        or (
                            power_net != (needs_driver_type == "power_in")
                            and power_net == (ref_type == "power_in")
                        )
                    ):
                        needs_driver = (ref_item, ref_sheet)
                        needs_driver_type = ref_type

                drivers = DRIVING_POWER_PIN_TYPES if power_net else DRIVING_PIN_TYPES
                has_driver |= ref_type in drivers

                for test_index in range(ref_index + 1, len(pins)):
                    test_item, test_sheet = pins[test_index]

                    if _is_stacked(ref_item, test_item) and ref_sheet is test_sheet:
                        continue

                    test_type = _pin_type(test_item)
                    has_driver |= test_type in drivers
                    value = settings.pin_map_value(ref_type, test_type)

                    if value not in (OK, 3) and settings.enabled("pin_to_pin"):
                        mismatches.append((ref_index, test_index, value))
                        counts[ref_index] = PIN_TYPE_WEIGHTS[ref_type]
                        counts[test_index] = PIN_TYPE_WEIGHTS[test_type]

            # std::multimap<size_t, iterator, greater>: by weight descending,
            # insertion order (iterator order) for ties.
            for pin_index in sorted(counts, key=lambda index: (-counts[index], index)):
                if not mismatches:
                    break

                item, sheet = pins[pin_index]
                position = item.points[0]
                nearest = None
                nearest_value = OK
                smallest = math.inf
                remaining = []

                for mismatch in mismatches:
                    first, second, value = mismatch

                    if pin_index == first:
                        other = second
                    elif pin_index == second:
                        other = first
                    else:
                        remaining.append(mismatch)
                        continue

                    other_item, other_sheet = pins[other]

                    if other_sheet is not sheet:
                        if math.isinf(smallest):
                            nearest, nearest_value = other, value
                    else:
                        distance = math.dist(position, other_item.points[0])

                        if math.isinf(smallest) or distance < smallest:
                            smallest = distance
                            nearest, nearest_value = other, value

                mismatches = remaining

                if nearest is not None:
                    other_item, _other_sheet = pins[nearest]
                    self.report(
                        "pin_to_pin",
                        sheet.kiid_path,
                        [item, other_item],
                        position,
                        f"Pins of type {PIN_TYPE_TEXT[_pin_type(item)]} and "
                        f"{PIN_TYPE_TEXT[_pin_type(other_item)]} are connected",
                        severity="error" if nearest_value == ERROR else "warning",
                    )

            if needs_driver is not None and not has_driver and not has_no_connect:
                code = "power_pin_not_driven" if power_net else "pin_not_driven"
                item, sheet = needs_driver
                self.report(code, sheet.kiid_path, [item], item.points[0])

    def test_similar_labels(self) -> None:
        general: dict[str, list[tuple[str, _Item, str]]] = defaultdict(list)

        for _name, subgraphs in self.nets.items():
            for subgraph in subgraphs:
                sheet = subgraph.sheet.kiid_path

                for item in subgraph.items:
                    if item.kind in {"label", "hier_label", "global_label"}:
                        text = item.text
                    elif item.kind == "pin" and item.pin.is_global_power:
                        text = item.pin.symbol.value or ""
                    else:
                        continue

                    normalized = text.lower()
                    general[normalized].append((text, item, sheet))

                    for other_text, other_item, other_sheet in general[normalized]:
                        if text == other_text:
                            continue

                        if item.kind == "label" and other_item.kind == "label" and sheet != other_sheet:
                            continue

                        if item.kind == "pin" and other_item.kind == "pin":
                            code = "similar_power"
                        elif item.kind == "pin" or other_item.kind == "pin":
                            code = "similar_label_and_power"
                        else:
                            code = "similar_labels"

                        self.report(code, sheet, [item, other_item], item.points[0])

    def test_same_local_global_label(self) -> None:
        if not self.settings.enabled("same_local_global_label"):
            return

        globals_: dict[str, tuple[_Item, str]] = {}
        locals_: dict[str, tuple[_Item, str]] = {}

        for _name, subgraphs in self.nets.items():
            for subgraph in subgraphs:
                for item in subgraph.items:
                    if item.kind == "label":
                        locals_.setdefault(item.text, (item, subgraph.sheet.kiid_path))
                    elif item.kind == "global_label":
                        globals_.setdefault(item.text, (item, subgraph.sheet.kiid_path))

        for text, (global_item, sheet) in globals_.items():
            if text in locals_:
                self.report("same_local_global_label", sheet, [global_item, locals_[text][0]], global_item.points[0])

    def test_no_connect_pins(self) -> None:
        if not self.settings.enabled("no_connect_connected"):
            return

        for instance in self.result.hierarchy.instances:
            items = self.items_by_sheet.get(instance.kiid_path, [])
            pin_map: dict[tuple[int, int], list[_Item]] = {}

            for item in items:
                if item.kind == "pin" and _pin_type(item) == "no_connect":
                    pin_map.setdefault(item.points[0], []).append(item)

            for item in items:
                if item.kind == "pin":
                    if _pin_type(item) != "no_connect" and item.points[0] in pin_map:
                        pin_map[item.points[0]].append(item)
                elif item.kind != "no_connect":
                    points = [item.start, item.end] if item.kind in {"wire", "bus"} else item.points

                    if item.kind == "bus_entry" and item.source is not None:
                        points = [item.source.start, item.source.end]

                    for point in points:
                        if point in pin_map:
                            pin_map[point].append(item)

            for point, connected in pin_map.items():
                if len(connected) > 1:
                    self.report(
                        "no_connect_connected",
                        instance.kiid_path,
                        connected[:4],
                        point,
                        "Pin with 'no connection' type is connected",
                        located=False,
                    )

    def test_off_grid_endpoints(self) -> None:
        if not self.settings.enabled("endpoint_off_grid"):
            return

        grid = self.settings.connection_grid

        def off(point) -> bool:
            return point[0] % grid != 0 or point[1] % grid != 0

        for instance in self._screens():
            items = self.items_by_sheet.get(instance.kiid_path, [])
            symbol_pins: dict[int, list[_Item]] = defaultdict(list)

            for item in items:
                if item.kind == "pin":
                    symbol_pins[id(item.pin.symbol)].append(item)

            for pins in symbol_pins.values():
                pins.sort(key=_symbol_pin_order(pins[0].pin.symbol, pins[0].pin.library_symbol))

                for pin in pins:
                    if off(pin.points[0]):
                        self.report("endpoint_off_grid", instance.kiid_path, [pin], pin.points[0])
                        break

            for item in items:
                if item.kind in {"wire", "bus"}:
                    if off(item.start):
                        self.report("endpoint_off_grid", instance.kiid_path, [item], item.start)
                    elif off(item.end):
                        self.report("endpoint_off_grid", instance.kiid_path, [item], item.end)
                elif item.kind == "bus_entry" and item.source is not None:
                    for point in (item.source.start, item.source.end):
                        if off(point):
                            self.report("endpoint_off_grid", instance.kiid_path, [item], point)

    def test_four_way_junction(self) -> None:
        if not self.settings.enabled("four_way_junction"):
            return

        for instance in self.result.hierarchy.instances:
            connections: dict[tuple[int, int], list[_Item]] = defaultdict(list)

            for item in self.items_by_sheet.get(instance.kiid_path, []):
                if item.kind == "pin":
                    entry = connections[item.points[0]]

                    if any(other.kind == "pin" and other.pin.symbol is item.pin.symbol for other in entry):
                        continue

                    entry.append(item)
                elif item.kind in {"wire", "bus"}:
                    connections[item.start].append(item)
                    connections[item.end].append(item)

            for point, connected in connections.items():
                if len(connected) >= 4:
                    self.report("four_way_junction", instance.kiid_path, connected[:4], point,
                                "Four items connected at %d, %d" % point)

    def test_label_multiple_wires(self) -> None:
        if not self.settings.enabled("label_multiple_wires"):
            return

        for instance in self.result.hierarchy.instances:
            items = self.items_by_sheet.get(instance.kiid_path, [])
            lines = [item for item in items if item.kind in {"wire", "bus"}]
            labels: dict[tuple[int, int], list[_Item]] = defaultdict(list)

            for item in items:
                if item.kind == "label":
                    labels[item.points[0]].append(item)

            for point, at_point in labels.items():
                crossing = [
                    line
                    for line in lines
                    if segment_hit(point, line.start, line.end, 0) and point not in (line.start, line.end)
                ]

                if len(crossing) > 1:
                    self.report(
                        "label_multiple_wires",
                        instance.kiid_path,
                        [at_point[0]] + crossing[:2],
                        point,
                        "Label connects more than one wire at %d, %d" % point,
                    )


def _symbol_pin_order(symbol, library_symbol):
    """Sort key for a symbol's pins in ``SCH_SYMBOL::GetPins`` order.

    ``SCH_SYMBOL::UpdatePins`` keeps the pins written in the schematic (its
    ``(pin ...)`` entries, in file order) and appends the library's other pins
    in library order."""
    written: dict[str, int] = {}

    for index, number in enumerate(symbol.pin_numbers):
        written.setdefault(number, index)

    library_order = (
        {id(pin): index for index, pin in enumerate(library_symbol.pins)} if library_symbol is not None else {}
    )

    def key(item) -> tuple[int, int]:
        number = item.pin.number

        if number in written:
            return (0, written[number])

        return (1, library_order.get(id(item.pin.library_pin), 0))

    return key


def _on_outline(point, outline, accuracy: int) -> bool:
    """Is ``point`` within ``accuracy`` of the closed polygon's edges?"""
    count = len(outline)

    return any(
        segment_hit(point, outline[index], outline[(index + 1) % count], accuracy) for index in range(count)
    )


def _unit_name(unit: int) -> str:
    """``LIB_SYMBOL::GetUnitDisplayName`` default: A, B, ... Z, AA, ..."""
    name = ""

    while unit > 0:
        unit, remainder = divmod(unit - 1, 26)
        name = chr(ord("A") + remainder) + name

    return name


def run_erc(source, settings: ErcSettings | None = None, *, cli_semantics: bool = False) -> ErcReport:
    """Run KiCad's electrical rules check on a schematic.

    ``source`` is a root ``.kicad_sch`` path or a :class:`ConnectivityResult`.
    ``settings`` default to the project's ``.kicad_pro`` next to the root
    schematic (rule severities, pin conflict map, connection grid,
    exclusions: excluded violations go to ``report.excluded``).
    ``cli_semantics`` is passed to :func:`analyze_connectivity`."""
    if isinstance(source, ConnectivityResult):
        result = source
    else:
        result = analyze_connectivity(source, cli_semantics=cli_semantics)

    if settings is None:
        root = result.hierarchy.root.source_path
        project = Path(root).with_suffix(".kicad_pro") if root else None
        settings = ErcSettings.from_project(project)

    checker = _Erc(result, settings)
    checker.run_connection_graph_checks()
    checker.run_tester_checks()
    return _apply_exclusions(ErcReport(checker.violations, result, settings))


def _apply_exclusions(report: ErcReport) -> ErcReport:
    """``SCHEMATIC::ResolveERCExclusions``: a violation whose serialized
    marker is saved in ``erc_exclusions`` is excluded, as kicad-cli's report
    leaves it out unless asked for exclusions."""
    remaining = dict(report.settings.exclusions)
    active: list[Violation] = []

    for violation in report.violations:
        key = violation.exclusion_key

        if key in remaining:
            violation.excluded = True
            violation.comment = remaining.pop(key)
            report.excluded.append(violation)
        else:
            active.append(violation)

    report.violations = active
    report.stale_exclusions = list(remaining)
    return report


# ---------------------------------------------------------------------------
# comparing with a KiCad report
# ---------------------------------------------------------------------------

# Violation types whose outcome depends on the machine (installed symbol and
# footprint libraries, simulator models, project text variables); KiGen does
# not run these checks.
ENVIRONMENT_CODES = frozenset(
    {
        "lib_symbol_issues",
        "lib_symbol_mismatch",
        "footprint_link_issues",
        "footprint_filter",
        "simulation_model_issue",
        "unresolved_variable",
    }
)


@dataclass
class ReportComparison:
    """KiGen's ERC against a ``kicad-cli sch erc --format json`` report.

    Violations are matched by type, report sheet and the positions of their
    reported items (KiCad's JSON has no marker positions)."""

    matched: int
    missing: list[tuple]  # in KiCad's report only
    extra: list[tuple]  # in KiGen's only
    hidden_by_kicad: list[tuple]  # KiGen's, dropped by KiCad's marker list bug
    severity_mismatches: list[tuple]

    @property
    def identical(self) -> bool:
        return not (self.missing or self.extra or self.severity_mismatches)


def _comparison_key(code: str, sheet: str, positions) -> tuple:
    return (code, sheet, tuple(sorted(positions)))


def compare_erc_reports(report: ErcReport, kicad_report: dict | str | Path) -> ReportComparison:
    """Compare ``report`` with KiCad's JSON ERC report (a dict or a path).

    Environment-dependent types (:data:`ENVIRONMENT_CODES`) are ignored, and
    so are KiCad's excluded violations (``"excluded": true``, which
    ``--severity-all`` includes): they are compared with nothing, as KiGen
    keeps its own in ``report.excluded``.
    KiCad's marker list drops a marker when another marker on the same sheet
    lies at a *different* point the same distance from the origin
    (``CompareMarkers`` compares positions with ``VECTOR2::operator<``, which
    compares lengths); such KiGen violations are listed in
    ``hidden_by_kicad`` instead of ``extra``.
    """
    if not isinstance(kicad_report, dict):
        kicad_report = json.loads(Path(kicad_report).read_text(encoding="utf-8"))

    expected: dict[tuple, int] = defaultdict(int)
    expected_severity: dict[tuple, str] = {}
    other_markers: list[tuple[int, int]] = []

    for sheet in kicad_report.get("sheets", []):
        for violation in sheet.get("violations", []):
            positions = [
                (round(item["pos"]["x"] * 1e6), round(item["pos"]["y"] * 1e6)) for item in violation.get("items", [])
            ]

            if violation["type"] in ENVIRONMENT_CODES or violation.get("excluded"):
                other_markers.extend(positions[:1])
                continue

            key = _comparison_key(violation["type"], sheet["path"], positions)
            expected[key] += 1
            expected_severity[key] = violation.get("severity", "")

    actual: dict[tuple, list[Violation]] = defaultdict(list)
    markers_by_sheet: dict[str, list[tuple[int, int]]] = defaultdict(list)

    for violation in report.violations:
        positions = [item.position for item in violation.items[:2]]
        actual[_comparison_key(violation.code, violation.report_sheet or violation.sheet, positions)].append(violation)
        markers_by_sheet[violation.sheet].append(violation.position)

    for violation in report.excluded:
        markers_by_sheet[violation.sheet].append(violation.position)

    def hidden(violation: Violation) -> bool:
        x, y = violation.position
        length = x * x + y * y
        return any(
            other != violation.position and other[0] ** 2 + other[1] ** 2 == length
            for other in markers_by_sheet[violation.sheet] + other_markers
        )

    matched = 0
    missing: list[tuple] = []
    extra: list[tuple] = []
    hidden_by_kicad: list[tuple] = []
    severity_mismatches: list[tuple] = []

    for key in sorted(set(expected) | set(actual), key=repr):
        # Match the violations KiCad cannot have hidden first.
        ours = sorted(actual.get(key, []), key=hidden)
        common = min(expected.get(key, 0), len(ours))
        matched += common

        if common and ours[0].severity != expected_severity[key]:
            severity_mismatches.append((key, expected_severity[key], ours[0].severity))

        missing.extend([key] * (expected.get(key, 0) - common))

        for violation in ours[common:]:
            (hidden_by_kicad if hidden(violation) else extra).append(key)

    return ReportComparison(matched, missing, extra, hidden_by_kicad, severity_mismatches)
