"""KiCad 9 connectivity engine.

This module reproduces how KiCad 9 (``eeschema/connection_graph.cpp``)
turns a schematic into nets, so that KiGen never has to *guess* an
electrical connection.  The rules, all verified against ``kicad-cli``:

Geometry (per sheet instance)
    * Coordinates are integers in 100 nm units; items connect only when
      their connection points are *exactly* equal.
    * Connection points: wire/bus ends, symbol pin ends, junctions,
      no-connect markers, label anchors, sheet-pin anchors, bus-entry ends.
    * A wire end touching the *middle* of another wire does **not**
      connect (a T needs the through-wire to be split, which KiCad does
      when a junction is placed there).
    * On load KiCad splits wires at junctions and bus entries and merges
      collinear overlapping wires; KiGen applies the same normalisation and
      reports it as a diagnostic.
    * Labels (local/global/hierarchical/directive) also attach to a wire
      whose *interior* passes through their anchor (within 1 IU).  Pins,
      junctions and sheet pins never do.

Naming and merging
    * Driver priority: global label > power pin > local label >
      hierarchical label > sheet pin > pin.  Power pins are pins of power
      symbols (named by the symbol's Value) and hidden ``power_in`` pins of
      ordinary symbols (named by the pin name).
    * Ties are broken alphabetically (pin names containing ``-Pad`` last).
    * Global labels and power pins are global: equal names are one net.
      Local and hierarchical labels are scoped to a sheet *instance*: equal
      names on the same sheet are one net (``/Sheet/NAME``).
    * Sheet pins connect to the hierarchical label of the same name in the
      child sheet instance; the best driver along that chain names the net.
    * A net driven only by a single pin is ``unconnected-(REF-PadN)``;
      otherwise unnamed nets are ``Net-(REF-PadN)``.

Buses
    * A bus never connects to a wire directly.  A net joins a bus member
      when it carries a label whose name is a member of a bus on the same
      sheet (``D[0..7]`` has members ``D0``..``D7``; ``CTRL{CLK EN}`` has
      ``CTRL.CLK`` and ``CTRL.EN``; ``{ALIAS}`` expands a ``bus_alias``).
    * Buses cross sheets through bus sheet pins / hierarchical labels; their
      members are matched by index (vectors) or by member name (groups).
    * Pins of electrical type ``no_connect`` never connect to anything.
"""

from __future__ import annotations

import gc
import re
from collections import defaultdict
from dataclasses import dataclass, field
from enum import IntEnum
from math import gcd
from pathlib import Path

from kigen.geometry import (
    Point,
    point_to_mm,
    segment_hit,
    strictly_inside_segment,
    to_iu,
    to_mm,
)
from kigen.global_labels import GlobalLabel, parse_global_labels
from kigen.hierarchical_labels import HierarchicalLabel, parse_hierarchical_labels
from kigen.hierarchy import SchematicHierarchy, SheetInstance
from kigen.items import (
    parse_bus_aliases,
    parse_bus_entries,
    parse_buses,
    parse_directive_labels,
    parse_no_connects,
)
from kigen.junctions import Junction, parse_junctions
from kigen.labels import Label, parse_labels
from kigen.library import LibrarySymbol
from kigen.pins import LibraryPin
from kigen.schematic import KiCadSchematic
from kigen.sexpr import Atom, ListNode
from kigen.sheets import Sheet, SheetPin, parse_sheets
from kigen.symbols import PlacedSymbol
from kigen.wires import WireSegment, parse_wires

# ---------------------------------------------------------------------------
# Public data model
# ---------------------------------------------------------------------------


class Priority(IntEnum):
    """``CONNECTION_SUBGRAPH::PRIORITY`` from KiCad 9."""

    INVALID = -1
    NONE = 0
    PIN = 1
    SHEET_PIN = 2
    HIER_LABEL = 3
    LOCAL_LABEL = 4
    POWER_PIN = 5
    GLOBAL = 6


@dataclass(eq=False)
class ResolvedPin:
    """A library pin placed on the schematic, in one sheet instance."""

    symbol: PlacedSymbol
    library_pin: LibraryPin
    x: float
    y: float
    sheet: SheetInstance | None = None
    reference: str | None = None
    unit: int = 1
    library_symbol: LibrarySymbol | None = None
    alternate: str | None = None

    @property
    def position(self) -> Point:
        return to_iu(self.x), to_iu(self.y)

    @property
    def number(self) -> str:
        return self.library_pin.number

    @property
    def name(self) -> str | None:
        return self.library_pin.name

    @property
    def shown_name(self) -> str:
        """``SCH_PIN::GetShownName``: the selected alternate, else the name."""
        if self.alternate:
            return self.alternate

        return self.library_pin.shown_name

    @property
    def shown_number(self) -> str:
        return self.library_pin.shown_number

    @property
    def electrical_type(self) -> str:
        if self.alternate and self.alternate in self.library_pin.alternates:
            alternate_type = self.library_pin.alternates[self.alternate].electrical_type

            if alternate_type:
                return alternate_type

        return self.library_pin.electrical_type or "unspecified"

    @property
    def is_on_power_symbol(self) -> bool:
        return bool(self.library_symbol and self.library_symbol.is_power)

    @property
    def is_global_power(self) -> bool:
        """``SCH_PIN::IsGlobalPower``: a power input that is hidden or belongs
        to a power symbol."""
        return self.electrical_type == "power_in" and (
            self.library_pin.hidden or self.is_on_power_symbol
        )

    @property
    def in_netlist(self) -> bool:
        """KiCad omits ``#`` references (power symbols, flags) from netlists."""
        return not (self.reference or "").startswith("#")

    @property
    def on_board(self) -> bool:
        sheet_on_board = self.sheet.on_board if self.sheet is not None else True
        return self.symbol.on_board and sheet_on_board

    def __repr__(self) -> str:
        return f"ResolvedPin({self.reference}.{self.number} @ ({self.x}, {self.y}))"


@dataclass
class Diagnostic:
    severity: str  # "error" | "warning" | "info"
    code: str
    message: str
    sheet: str | None = None
    position: tuple[float, float] | None = None

    def __str__(self) -> str:
        where = f" [{self.sheet}]" if self.sheet else ""
        at = f" at ({self.position[0]:g}, {self.position[1]:g})" if self.position else ""
        return f"{self.severity.upper()} {self.code}{where}{at}: {self.message}"


class ConnectivityError(ValueError):
    """Raised in strict mode when the schematic has warnings or errors."""

    def __init__(self, diagnostics: list[Diagnostic]):
        self.diagnostics = diagnostics
        super().__init__("\n".join(str(diagnostic) for diagnostic in diagnostics))


@dataclass
class Net:
    name: str
    pins: list[ResolvedPin] = field(default_factory=list)
    labels: list[str] = field(default_factory=list)
    global_labels: list[str] = field(default_factory=list)
    hierarchical_labels: list[str] = field(default_factory=list)
    power_names: list[str] = field(default_factory=list)
    sheets: list[str] = field(default_factory=list)
    has_no_connect: bool = False
    code: int = 0

    @property
    def nodes(self) -> list[tuple[str, str]]:
        """``(reference, pin number)`` pairs as KiCad's netlist lists them:
        power/flag symbols (``#`` references) and off-board symbols
        excluded, duplicates removed, sorted."""
        nodes = {
            (pin.reference or "", pin.shown_number)
            for pin in self.pins
            if pin.in_netlist and pin.on_board
        }
        return sorted(nodes)


@dataclass(eq=False)
class Subgraph:
    """A set of items connected on one sheet instance."""

    sheet: SheetInstance
    items: list["_Item"]
    code: int
    drivers: list["_Item"] = field(default_factory=list)
    driver: "_Item | None" = None
    strong: bool = False
    local_driver: bool = True
    multiple_drivers: bool = False
    no_connect: "_Item | None" = None
    absorbed_by: "Subgraph | None" = None
    absorbed_subgraphs: list["Subgraph"] = field(default_factory=list)
    connection: "_Conn | None" = None
    dirty: bool = True
    # bus member connection -> net subgraphs (same sheet) carrying that member
    bus_neighbors: dict = field(default_factory=dict)
    # bus member connection -> bus subgraphs this net is a member of
    bus_parents: dict = field(default_factory=dict)
    # A virtual net created for one member of a bus label (KiCad's
    # generateBusAliasMembers); it has no items of its own.
    is_bus_member: bool = False
    # ``GetNameForDriver`` of each final driver, by ``id(item)``.
    driver_names: dict[int, str] = field(default_factory=dict)
    # The sheet-pin subgraph on the parent sheet this one was reached from
    # during hierarchy propagation (KiCad's m_hier_parent).
    hier_parent: "Subgraph | None" = None

    @property
    def absorbed(self) -> bool:
        return self.absorbed_by is not None

    @property
    def is_bus(self) -> bool:
        return self.connection is not None and self.connection.is_bus

    @property
    def name(self) -> str | None:
        return self.connection.full_name if self.connection else None

    @property
    def pins(self) -> list[ResolvedPin]:
        return [item.pin for item in self.items if item.pin is not None]

    @property
    def hier_pins(self) -> list["_Item"]:
        return [item for item in self.items if item.kind == "sheet_pin"]

    @property
    def hier_ports(self) -> list["_Item"]:
        return [item for item in self.items if item.kind == "hier_label"]


@dataclass(repr=False)
class ConnectivityResult:
    nets: list[Net]
    subgraphs: list[Subgraph]
    diagnostics: list[Diagnostic]
    hierarchy: SchematicHierarchy
    # The final, non-absorbed subgraphs that have a driver, i.e. the members
    # of KiCad's net map (``CONNECTION_GRAPH::GetNetMap``).  Used by ERC.
    driver_subgraphs: list[Subgraph] = field(default_factory=list)

    def __repr__(self) -> str:
        # The full structure is cyclic and huge; keep reprs (and test
        # failure messages) short.
        return f"<ConnectivityResult: {len(self.nets)} nets, {len(self.diagnostics)} diagnostics>"

    def net(self, name: str) -> Net | None:
        for net in self.nets:
            if net.name == name:
                return net

        return None

    def net_for_pin(self, reference: str, number: str) -> Net | None:
        for net in self.nets:
            for pin in net.pins:
                if pin.reference == reference and pin.number == number:
                    return net

        return None

    def errors(self) -> list[Diagnostic]:
        return [d for d in self.diagnostics if d.severity == "error"]

    def warnings(self) -> list[Diagnostic]:
        return [d for d in self.diagnostics if d.severity == "warning"]


# ---------------------------------------------------------------------------
# Pin placement
# ---------------------------------------------------------------------------


def resolve_pin_position(
    symbol: PlacedSymbol,
    pin: LibraryPin,
) -> tuple[float, float]:
    """Absolute pin connection point in millimetres (exact KiCad transform)."""
    if pin.x is None or pin.y is None:
        raise ValueError("Library pin has no position")

    x, y = symbol.pin_position(pin.position)
    return to_mm(x), to_mm(y)


def resolve_symbol_pins(
    schematic,
    symbol: PlacedSymbol,
    sheet: SheetInstance | None = None,
) -> list[ResolvedPin]:
    """Pins of one placed symbol, honouring its unit and body style."""
    library_symbol = symbol.resolve_library_symbol(schematic)

    if library_symbol is None:
        return []

    path = sheet.kiid_path if sheet is not None else _root_path(schematic)
    unit = symbol.unit_for(path)
    reference = symbol.reference_for(path)
    resolved: list[ResolvedPin] = []

    for pin in library_symbol.pins_for(unit, symbol.body_style):
        x, y = resolve_pin_position(symbol, pin)
        resolved.append(
            ResolvedPin(
                symbol=symbol,
                library_pin=pin,
                x=x,
                y=y,
                sheet=sheet,
                reference=reference,
                unit=unit,
                library_symbol=library_symbol,
                alternate=symbol.pin_alternates.get(pin.number),
            )
        )

    return resolved


def resolve_all_pins(
    schematic,
    sheet: SheetInstance | None = None,
) -> list[ResolvedPin]:
    resolved: list[ResolvedPin] = []

    for symbol in schematic.placed_symbols():
        resolved.extend(resolve_symbol_pins(schematic, symbol, sheet))

    return resolved


def _root_path(schematic) -> str | None:
    uuid = getattr(schematic, "uuid", None)
    return f"/{uuid}" if uuid else None


# ---------------------------------------------------------------------------
# Low-level geometric helpers (KiCad semantics, exact integer matching)
# ---------------------------------------------------------------------------


def _wire_ends(wire: WireSegment) -> tuple[Point, Point]:
    return (to_iu(wire.x1), to_iu(wire.y1)), (to_iu(wire.x2), to_iu(wire.y2))


def find_coincident_pins(
    pins: list[ResolvedPin],
) -> list[tuple[ResolvedPin, ResolvedPin]]:
    """Pairs of pins whose connection points coincide exactly."""
    connections: list[tuple[ResolvedPin, ResolvedPin]] = []

    for index, first in enumerate(pins):
        for second in pins[index + 1:]:
            if first.position == second.position:
                connections.append((first, second))

    return connections


def find_pin_wire_connections(
    pins: list[ResolvedPin],
    wires: list[WireSegment],
) -> list[tuple[ResolvedPin, WireSegment]]:
    """A pin connects to a wire only at one of the wire's *ends*."""
    connections: list[tuple[ResolvedPin, WireSegment]] = []

    for pin in pins:
        for wire in wires:
            if pin.position in _wire_ends(wire):
                connections.append((pin, wire))

    return connections


def find_wire_connections(
    wires: list[WireSegment],
) -> list[tuple[WireSegment, WireSegment]]:
    """Wires connect when they share an end point.  A wire end lying on the
    middle of another wire is *not* a connection in KiCad."""
    connections: list[tuple[WireSegment, WireSegment]] = []

    for index, first in enumerate(wires):
        first_ends = set(_wire_ends(first))

        for second in wires[index + 1:]:
            if first_ends & set(_wire_ends(second)):
                connections.append((first, second))

    return connections


def find_junction_wire_connections(
    junctions: list[Junction],
    wires: list[WireSegment],
) -> list[tuple[Junction, WireSegment]]:
    """A junction connects every wire that ends at it or passes through it
    (KiCad splits a wire at a junction when the schematic is loaded)."""
    connections: list[tuple[Junction, WireSegment]] = []

    for junction in junctions:
        point = (to_iu(junction.x), to_iu(junction.y))

        for wire in wires:
            start, end = _wire_ends(wire)

            if point in (start, end) or strictly_inside_segment(point, start, end):
                connections.append((junction, wire))

    return connections


def _label_connections(labels, pins: list[ResolvedPin], wires: list[WireSegment]) -> list[tuple[object, int]]:
    connections: list[tuple[object, int]] = []

    for label in labels:
        point = (to_iu(label.x), to_iu(label.y))

        for index, pin in enumerate(pins):
            if pin.position == point:
                connections.append((label, index))

        for index, wire in enumerate(wires):
            if segment_hit(point, *_wire_ends(wire)):
                connections.append((label, len(pins) + index))

    return connections


def find_label_connections(
    labels: list[Label],
    pins: list[ResolvedPin],
    wires: list[WireSegment],
) -> list[tuple[Label, int]]:
    """Index pairs ``(label, i)``: ``i < len(pins)`` is a pin index, else
    ``len(pins) + wire index``.  Labels attach anywhere along a wire."""
    return _label_connections(labels, pins, wires)


def find_global_label_connections(
    labels: list[GlobalLabel],
    pins: list[ResolvedPin],
    wires: list[WireSegment],
) -> list[tuple[GlobalLabel, int]]:
    return _label_connections(labels, pins, wires)


def find_hierarchical_label_connections(
    labels: list[HierarchicalLabel],
    pins: list[ResolvedPin],
    wires: list[WireSegment],
) -> list[tuple[HierarchicalLabel, int]]:
    return _label_connections(labels, pins, wires)


def resolve_net_name(
    labels: list[str],
    default_name: str,
) -> str:
    """Strict helper: the single label name, or ``default_name``.

    Raises when the labels disagree.  (KiCad itself does not raise: see
    :func:`analyze_connectivity` for KiCad's driver-priority naming, and its
    ``multiple_net_names`` diagnostic.)
    """
    unique_labels = list(dict.fromkeys(labels))

    if not unique_labels:
        return default_name

    if len(unique_labels) == 1:
        return unique_labels[0]

    raise ValueError(
        "Conflicting labels on the same net: "
        + ", ".join(unique_labels)
    )


def merge_global_label_nets(
    nets: list[Net],
) -> list[Net]:
    """Merge nets that share global labels, including transitive matches."""
    parent = list(range(len(nets)))
    label_to_net: dict[str, int] = {}

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(first: int, second: int) -> None:
        first_root = find(first)
        second_root = find(second)

        if first_root != second_root:
            parent[second_root] = first_root

    for index, net in enumerate(nets):
        for label in net.global_labels:
            if label in label_to_net:
                union(index, label_to_net[label])
            else:
                label_to_net[label] = index

    merged: dict[int, Net] = {}

    for index, net in enumerate(nets):
        root = find(index)

        if root not in merged:
            merged[root] = Net(name=net.name)

        target = merged[root]
        target.pins.extend(net.pins)

        for source, destination in (
            (net.labels, target.labels),
            (net.global_labels, target.global_labels),
            (net.hierarchical_labels, target.hierarchical_labels),
        ):
            for label in source:
                if label not in destination:
                    destination.append(label)

        if target.name.startswith("NET_") and net.global_labels:
            target.name = net.global_labels[0]

    return list(merged.values())


# ---------------------------------------------------------------------------
# Name helpers
# ---------------------------------------------------------------------------


def escape_net_name(text: str) -> str:
    """``EscapeString(text, CTX_NETNAME)``."""
    return text.replace("/", "{slash}").replace("\n", "").replace("\r", "")


def unescape_net_name(text: str) -> str:
    """The inverse of :func:`escape_net_name` (KiCad's ``UnescapeString``)."""
    return text.replace("{slash}", "/")


_SUPER_SUB_OVERBAR = "_^~"
_DIGITS = "0123456789"


def _is_escaped(text: str, position: int) -> bool:
    count = 0

    while position > 0 and text[position - 1] == "\\":
        count += 1
        position -= 1

    return count % 2 == 1


def parse_bus_vector(text: str) -> tuple[str, list[str]] | None:
    """``NET_SETTINGS::ParseBusVector``: ``D[0..7]`` -> ``("D", [D0..D7])``.

    Returns ``None`` when ``text`` is not a bus vector.  ``D[7..0]`` gives
    the same members as ``D[0..7]`` (KiCad always counts upwards)."""
    length = len(text)
    index = 0
    prefix: list[str] = []
    braces = 0
    in_quotes = False

    while index < length:
        char = text[index]

        if char == '"' and not _is_escaped(text, index):
            in_quotes = not in_quotes
            index += 1
            continue

        if in_quotes:
            if char == "\\" and index + 1 < length:
                index += 1

            prefix.append(text[index])
            index += 1
            continue

        if char == "{":
            if index > 0 and text[index - 1] in _SUPER_SUB_OVERBAR:
                braces += 1
                prefix.append("{")
                index += 1
                continue

            return None

        if char == "}":
            braces -= 1
            prefix.append("}")
            index += 1
            continue

        if char == "\\" and index + 1 < length and text[index + 1] == " ":
            prefix.append(" ")
            index += 2
            continue

        if char in " ]":
            return None

        if char == "[":
            if braces > 0:
                joined = "".join(prefix)
                start = joined.rfind("{")

                if start > 0 and joined[start - 1] in _SUPER_SUB_OVERBAR:
                    prefix = list(joined[: start - 1])

            break

        prefix.append(char)
        index += 1

    index += 1  # '['

    if index >= length:
        return None

    digits = ""
    begin = end = 0

    while index < length:
        if text[index] == "." and index + 1 < length and text[index + 1] == ".":
            begin = int(digits) if digits else 0
            index += 2
            break

        if text[index] not in _DIGITS:
            return None

        digits += text[index]
        index += 1

    digits = ""

    if index >= length:
        return None

    while index < length:
        if text[index] == "]":
            end = int(digits) if digits else 0
            index += 1
            break

        if text[index] not in _DIGITS:
            return None

        digits += text[index]
        index += 1

    suffix = ""

    while index < length:
        char = text[index]

        if char == "}":
            braces -= 1
        elif char in "+-PN":
            suffix += char
        else:
            return None

        index += 1

    if braces != 0 or begin == end:
        return None

    if begin > end:
        begin, end = end, begin

    name = "".join(prefix)
    return name, [f"{name}{number}{suffix}" for number in range(begin, end + 1)]


def parse_bus_group(text: str) -> tuple[str, list[str]] | None:
    """``NET_SETTINGS::ParseBusGroup``: ``CTRL{CLK EN}`` -> ``("CTRL", [CLK, EN])``.

    Members are separated by spaces or commas and may themselves be bus
    vectors or bus alias names."""
    length = len(text)
    index = 0
    prefix: list[str] = []
    braces = 0
    in_quotes = False

    while index < length:
        char = text[index]

        if char == '"' and not _is_escaped(text, index):
            in_quotes = not in_quotes
            index += 1
            continue

        if in_quotes:
            if char == "\\" and index + 1 < length:
                index += 1

            prefix.append(text[index])
            index += 1
            continue

        if char == "{":
            if index > 0 and text[index - 1] in _SUPER_SUB_OVERBAR:
                braces += 1
                prefix.append("{")
                index += 1
                continue

            break

        if char == "}":
            braces -= 1
            prefix.append("}")
            index += 1
            continue

        if char == "\\" and index + 1 < length and text[index + 1] == " ":
            prefix.append(" ")
            index += 2
            continue

        if char in " []":
            return None

        prefix.append(char)
        index += 1

    if braces != 0:
        return None

    name = "".join(prefix)
    index += 1  # '{'

    if index >= length:
        return None

    members: list[str] = []
    current = ""
    in_quotes = False

    def flush() -> None:
        if current:
            members.append(escape_net_name(current.replace(" ", "\\ ")))

    while index < length:
        char = text[index]

        if char == '"' and not _is_escaped(text, index):
            in_quotes = not in_quotes
            index += 1
            continue

        if in_quotes:
            if char == "\\" and index + 1 < length:
                index += 1

            current += text[index]
            index += 1
            continue

        if char == "{":
            if index > 0 and text[index - 1] in _SUPER_SUB_OVERBAR:
                braces += 1
                current += "{"
                index += 1
                continue

            return None

        if char == "}":
            if braces:
                braces -= 1
                current += "}"
                index += 1
                continue

            flush()
            return name, members

        if char == "\\" and index + 1 < length and text[index + 1] == " ":
            current += " "
            index += 2
            continue

        if char in " ,":
            flush()
            current = ""
            index += 1
            continue

        current += char
        index += 1

    return None


def is_bus_name(text: str) -> bool:
    """``SCH_CONNECTION::IsBusLabel``: a bus vector or a bus group."""
    unescaped = unescape_net_name(text)
    return parse_bus_vector(unescaped) is not None or parse_bus_group(unescaped) is not None


def _letter_sub_reference(unit: int) -> str:
    """``LIB_SYMBOL::LetterSubReference`` with the default 'A' first id."""
    suffix = ""

    while True:
        remainder = (unit - 1) % 26
        suffix = chr(ord("A") + remainder) + suffix
        unit = (unit - remainder) // 26

        if unit <= 0:
            return suffix


_TEXT_VAR = re.compile(r"\$\{([^}]*)\}")


def _shown_text(text: str, sheet: SheetInstance, diagnostics: list[Diagnostic] | None) -> str:
    if text == "~":
        return ""

    def replace(match: re.Match) -> str:
        token = match.group(1)

        if token == "SHEETNAME":
            return sheet.names[-1] if sheet.names else ""

        if token == "SHEETPATH":
            return sheet.human_path

        if token == "FILENAME" and sheet.schematic.source_path is not None:
            return Path(sheet.schematic.source_path).name

        if diagnostics is not None:
            diagnostics.append(
                Diagnostic(
                    "warning",
                    "unresolved_text_variable",
                    f"Text variable ${{{token}}} in {text!r} is not resolved by KiGen",
                    sheet.human_path,
                )
            )

        return match.group(0)

    return _TEXT_VAR.sub(replace, text)


# ---------------------------------------------------------------------------
# Engine internals
# ---------------------------------------------------------------------------


@dataclass(eq=False)
class _Item:
    kind: str  # wire bus junction no_connect label global_label hier_label
    #            directive sheet_pin pin bus_entry
    points: list[Point]
    sheet: SheetInstance
    text: str = ""
    pin: ResolvedPin | None = None
    sheet_block: Sheet | None = None
    sheet_pin: SheetPin | None = None
    start: Point | None = None
    end: Point | None = None
    source: object | None = None
    annotated: bool = True
    name_cache: str | None = None
    conn: "_Conn | None" = None
    # Position of the item's file section: KiCad keeps drivers in a set
    # ordered by object address, which follows load (file) order.
    order: int = 0
    uuid: str | None = None  # the item's KIID, where the file gives one

    @property
    def is_label(self) -> bool:
        return self.kind in {"label", "global_label", "hier_label", "directive"}

    @property
    def is_line(self) -> bool:
        return self.kind in {"wire", "bus"}

    @property
    def propagates(self) -> bool:
        """``SCH_PIN::ConnectionPropagatesTo``: no-connect pins join nothing."""
        return not (self.kind == "pin" and self.pin.electrical_type == "no_connect")


class _Conn:
    """The parts of KiCad's ``SCH_CONNECTION`` that decide net names.

    Mutated in place (``clone_from``) exactly as KiCad mutates connections,
    because bus member objects are shared between subgraphs and are used as
    identity keys for bus neighbour links."""

    def __init__(self, sheet: SheetInstance, parent: _Item | None = None):
        self.sheet = sheet
        self.parent = parent
        self.driver: _Item | None = None
        self.type = "none"  # none | net | bus | group
        self.name = ""
        self.prefix = ""
        self.suffix = ""
        self.local_name = ""
        self.local_prefix = ""
        self.bus_prefix = ""
        self.vector_prefix = ""
        self.vector_index = 0
        self.members: list[_Conn] = []

    def copy(self) -> "_Conn":
        """C++ copy constructor: the member objects are shared."""
        other = _Conn.__new__(_Conn)
        other.__dict__.update(self.__dict__)
        other.members = list(self.members)
        return other

    @property
    def is_bus(self) -> bool:
        return self.type in {"bus", "group"}

    @property
    def bare_name(self) -> str:
        """``Name(true)``."""
        if not self.name:
            return "<NO NET>"

        return self.prefix + self.name + self.suffix

    @property
    def full_name(self) -> str:
        """``Name()``: the sheet path is prepended unless the driver is a
        global label or a pin."""
        bare = self.bare_name
        prepend = self.parent is not None and self.type != "none"

        if self.driver is not None and self.driver.kind in {"global_label", "pin"}:
            prepend = False

        return self.sheet.human_path + bare if prepend else bare

    def configure(self, label: str, aliases: dict[str, list[str]]) -> None:
        """``ConfigureFromLabel``."""
        self.members = []
        self.name = label
        self.local_name = label
        self.local_prefix = self.prefix
        unescaped = unescape_net_name(label)
        vector = parse_bus_vector(unescaped)

        if vector is not None:
            self.type = "bus"
            self.vector_prefix = vector[0]

            for index, member_name in enumerate(vector[1]):
                member = _Conn(self.sheet, self.parent)
                member.type = "net"
                member.prefix = self.prefix
                member.local_name = member_name
                member.local_prefix = self.prefix
                member.vector_index = index
                member.name = member_name
                self.members.append(member)

            return

        group = parse_bus_group(unescaped)

        if group is not None:
            self.type = "group"
            self.bus_prefix = group[0]
            prefix = group[0] + "." if group[0] else ""

            for member_name in group[1]:
                alias = aliases.get(member_name)
                names = [escape_net_name(name) for name in alias] if alias is not None else [member_name]

                for name in names:
                    member = _Conn(self.sheet, self.parent)
                    member.prefix = prefix
                    member.configure(name, aliases)
                    self.members.append(member)

            return

        self.type = "net"

    def set_driver(self, driver: _Item | None) -> None:
        self.driver = driver

        for member in self.members:
            member.set_driver(driver)

    def clone_from(self, other: "_Conn") -> None:
        """``SCH_CONNECTION::Clone``."""
        if other is self:
            return

        self.driver = other.driver
        self.sheet = other.sheet
        self.name = other.name
        self.type = other.type

        if not self.local_name:
            self.local_name = other.local_name
            self.local_prefix = other.prefix

        self.prefix = other.prefix
        self.suffix = other.suffix
        self.vector_prefix = other.vector_prefix

        if other.type == "bus":
            if not self.members:
                self.members = list(other.members)
            else:
                for mine, theirs in zip(self.members, other.members):
                    mine.clone_from(theirs)
        elif other.type == "group":
            if not self.members:
                self.members = list(other.members)
            else:
                for mine in self.members:
                    for theirs in other.members:
                        if theirs.local_name == mine.local_name:
                            mine.clone_from(theirs)
                            break

    def __repr__(self) -> str:
        return f"_Conn({self.type} {self.full_name!r})"


def _match_bus_member(bus: _Conn, search: _Conn) -> _Conn | None:
    """``CONNECTION_GRAPH::matchBusMember``: vectors match by index, groups
    by member name."""
    if bus.type == "bus":
        for member in bus.members:
            if member.vector_index == search.vector_index:
                return member

        return None

    for member in bus.members:
        if member.type == "bus":
            for sub_member in member.members:
                if sub_member.local_name == search.local_name:
                    return sub_member
        elif member.local_name == search.local_name:
            return member

    return None


class _UnionFind:
    def __init__(self, size: int):
        self.parent = list(range(size))

    def find(self, index: int) -> int:
        while self.parent[index] != index:
            self.parent[index] = self.parent[self.parent[index]]
            index = self.parent[index]

        return index

    def union(self, first: int, second: int) -> None:
        first_root = self.find(first)
        second_root = self.find(second)

        if first_root != second_root:
            self.parent[max(first_root, second_root)] = min(first_root, second_root)


class _SegmentGrid:
    """Bucket grid so point-on-segment queries do not scan every wire."""

    CELL = 101600  # 10.16 mm

    def __init__(self) -> None:
        self.cells: dict[tuple[int, int], list] = defaultdict(list)

    def add(self, payload, start: Point, end: Point) -> None:
        cell = self.CELL

        if start[0] > end[0]:
            start, end = end, start

        x0 = (start[0] - 1) // cell
        x1 = (end[0] + 1) // cell

        if start[0] == end[0] or start[1] == end[1]:
            column_spans = [(x0, x1, min(start[1], end[1]), max(start[1], end[1]))]
        else:
            # Diagonal: only the cells the segment passes through, column by
            # column (a long diagonal's bounding box can be huge).
            slope = (end[1] - start[1]) / (end[0] - start[0])
            column_spans = []

            for cx in range(x0, x1 + 1):
                left = max(start[0], cx * cell)
                right = min(end[0], (cx + 1) * cell)

                if left > right:
                    left = right = min(max(start[0], cx * cell), end[0])

                ya = start[1] + slope * (left - start[0])
                yb = start[1] + slope * (right - start[0])
                column_spans.append((cx, cx, int(min(ya, yb)), int(max(ya, yb)) + 1))

        for first_column, last_column, low, high in column_spans:
            y0 = (low - 1) // cell
            y1 = (high + 1) // cell

            for cx in range(first_column, last_column + 1):
                for cy in range(y0, y1 + 1):
                    self.cells[(cx, cy)].append(payload)

    def near(self, point: Point) -> list:
        return self.cells.get((point[0] // self.CELL, point[1] // self.CELL), [])


@dataclass
class _Line:
    start: Point
    end: Point
    is_bus: bool
    stroke: tuple = ()
    uuid: str | None = None


def _direction(start: Point, end: Point) -> tuple[int, int]:
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    divisor = gcd(dx, dy) or 1
    dx //= divisor
    dy //= divisor

    if dx < 0 or (dx == 0 and dy < 0):
        dx, dy = -dx, -dy

    return dx, dy


def _normalise_lines(
    lines: list[_Line],
    break_points: list[tuple[Point, str]],
    sheet: SheetInstance,
    diagnostics: list[Diagnostic],
    cli_semantics: bool = False,
) -> list[_Line]:
    """KiCad's load-time ``SCHEMATIC::CleanUp`` (editor behaviour):

    1. break every wire/bus that passes through a junction or a bus-entry end;
    2. drop zero-length lines;
    3. merge collinear lines of the same layer and stroke that overlap.

    Merging lines that merely *touch* end-to-end is skipped: KiCad only does
    it where no third item meets, so it never changes connectivity.

    With ``cli_semantics`` it reproduces ``kicad-cli`` 9 instead, which has no
    editor to commit the split pieces to: a line broken at interior points
    keeps only its piece from the start to the nearest point, and nothing is
    merged.
    """
    grid = _SegmentGrid()

    for index, line in enumerate(lines):
        grid.add(index, line.start, line.end)

    # 1. split (each line is split at all of its interior break points)
    cuts: dict[int, list[tuple[Point, str]]] = defaultdict(list)

    for point, reason in break_points:
        for index in grid.near(point):
            line = lines[index]

            if strictly_inside_segment(point, line.start, line.end):
                cuts[index].append((point, reason))

    if cuts:
        result: list[_Line] = []

        for index, line in enumerate(lines):
            if index not in cuts:
                result.append(line)
                continue

            points = sorted(
                {point for point, _ in cuts[index]},
                key=lambda p: (p[0] - line.start[0]) ** 2 + (p[1] - line.start[1]) ** 2,
            )

            if cli_semantics:
                result.append(_Line(line.start, points[0], line.is_bus, line.stroke, line.uuid))
                continue

            # ``SCH_LINE::BreakAt``: the line keeps its start (and KIID); each
            # new piece is a copy with a fresh KIID.
            previous = line.start
            piece_uuid = line.uuid

            for point in points:
                result.append(_Line(previous, point, line.is_bus, line.stroke, piece_uuid))
                previous = point
                piece_uuid = None

            result.append(_Line(previous, line.end, line.is_bus, line.stroke))

            if not line.is_bus:
                for point, reason in cuts[index]:
                    if reason == "junction":
                        diagnostics.append(
                            Diagnostic(
                                "warning",
                                "junction_splits_wire",
                                "A junction lies on the middle of a wire. KiCad's editor splits "
                                "the wire there when loading (KiGen does the same); kicad-cli 9 "
                                "instead truncates the wire, so its netlist can differ. Split "
                                "the wire.",
                                sheet.human_path,
                                point_to_mm(point),
                            )
                        )

        lines = result

    # 2. zero-length lines
    lines = [line for line in lines if line.start != line.end]

    if cli_semantics:
        return lines

    # 3. merge overlapping collinear lines
    groups: dict[tuple, list[_Line]] = defaultdict(list)

    for line in lines:
        dx, dy = _direction(line.start, line.end)
        offset = dx * line.start[1] - dy * line.start[0]
        groups[(line.is_bus, line.stroke, dx, dy, offset)].append(line)

    merged: list[_Line] = []

    for (is_bus, stroke, dx, dy, _), group in groups.items():
        if len(group) == 1:
            merged.extend(group)
            continue

        def project(point: Point) -> int:
            return point[0] * dx + point[1] * dy

        spans = []

        for line in group:
            a, b = project(line.start), project(line.end)
            spans.append((min(a, b), max(a, b), line))

        spans.sort(key=lambda span: (span[0], span[1]))
        current_high = spans[0][1]
        current_members = [spans[0][2]]

        def flush() -> None:
            if len(current_members) == 1:
                merged.append(current_members[0])
                return

            points = [p for member in current_members for p in (member.start, member.end)]
            low = min(points, key=project)
            high = max(points, key=project)
            # The merged line is a copy of the first one (same KIID).
            merged.append(_Line(low, high, is_bus, stroke, current_members[0].uuid))
            diagnostics.append(
                Diagnostic(
                    "warning",
                    "overlapping_wires" if not is_bus else "overlapping_buses",
                    f"{len(current_members)} collinear {'buses' if is_bus else 'wires'} overlap; "
                    "KiCad merges them into one when loading",
                    sheet.human_path,
                    point_to_mm(low),
                )
            )

        for low, high, line in spans[1:]:
            if low < current_high:
                current_high = max(current_high, high)
                current_members.append(line)
            else:
                flush()
                current_high = high
                current_members = [line]

        flush()

    return merged


def _stroke_keys(schematic: KiCadSchematic, kind: str) -> list[tuple]:
    """Stroke (width, type, color) per wire/bus, in file order."""
    keys: list[tuple] = []

    for node in schematic.get_sections(kind):
        stroke = None

        for item in node.items[1:]:
            if getattr(item, "items", None) and getattr(item.items[0], "value", None) == "stroke":
                stroke = item
                break

        if stroke is None:
            keys.append(())
            continue

        parts = []

        for child in stroke.items[1:]:
            values = tuple(
                atom.value for atom in getattr(child, "items", [])[1:] if hasattr(atom, "value")
            )
            parts.append((getattr(child.items[0], "value", ""), values))

        keys.append(tuple(sorted(parts)))

    return keys


def _section_uuids(schematic, name: str) -> list[str | None]:
    """KIIDs of the top-level ``name`` sections, in file order."""
    if schematic.root is None:
        return []

    uuids: list[str | None] = []

    for node in schematic.root.items:
        if isinstance(node, ListNode) and node.items and isinstance(node.items[0], Atom) and node.items[0].value == name:
            uuid = None

            for child in node.items[1:]:
                if (
                    isinstance(child, ListNode)
                    and len(child.items) > 1
                    and isinstance(child.items[0], Atom)
                    and child.items[0].value == "uuid"
                ):
                    uuid = getattr(child.items[1], "value", None)
                    break

            uuids.append(uuid)

    return uuids


def _section_orders(schematic, name: str) -> list[int]:
    """File positions of the top-level ``name`` sections, in order."""
    if schematic.root is None:
        return []

    return [
        index
        for index, node in enumerate(schematic.root.items)
        if isinstance(node, ListNode) and node.items and isinstance(node.items[0], Atom) and node.items[0].value == name
    ]


def _collect_items(
    sheet: SheetInstance, diagnostics: list[Diagnostic], cli_semantics: bool = False
) -> list[_Item]:
    schematic = sheet.schematic
    path = sheet.kiid_path
    human = sheet.human_path
    items: list[_Item] = []
    symbol_orders = _section_orders(schematic, "symbol")

    def _uuids(section: str) -> list[str | None]:
        # Padded, so a parser that skips a malformed section shifts nothing
        # into a zip that would silently drop items.
        return [*_section_uuids(schematic, section), *([None] * 100000)]

    # -- symbols / pins -----------------------------------------------------
    for symbol_index, symbol in enumerate(schematic.placed_symbols()):
        symbol_order = symbol_orders[symbol_index] if symbol_index < len(symbol_orders) else 0
        library_symbol = symbol.resolve_library_symbol(schematic)

        if library_symbol is None:
            diagnostics.append(
                Diagnostic(
                    "error",
                    "missing_library_symbol",
                    f"Symbol {symbol.reference_for(path)!r} uses "
                    f"{symbol.lib_name or symbol.lib_id!r}, which is not in the schematic's "
                    "lib_symbols",
                    human,
                    (symbol.x or 0.0, symbol.y or 0.0),
                )
            )
            continue

        reference = symbol.reference_for(path) or ""
        annotated = bool(reference) and not reference.endswith("?")

        if not annotated and not reference.startswith("#"):
            diagnostics.append(
                Diagnostic(
                    "warning",
                    "unannotated_symbol",
                    f"Symbol {reference!r} ({symbol.lib_id}) is not annotated; its pins do not "
                    "drive or join named nets until it is",
                    human,
                    (symbol.x or 0.0, symbol.y or 0.0),
                )
            )

        for pin in resolve_symbol_pins(schematic, symbol, sheet):
            items.append(
                _Item(
                    "pin",
                    [pin.position],
                    sheet,
                    pin=pin,
                    source=symbol,
                    annotated=annotated,
                    order=symbol_order,
                    uuid=symbol.pin_uuids.get(pin.library_pin.number),
                )
            )

    # -- wires & buses (normalised as KiCad does on load) -------------------
    lines: list[_Line] = []

    for wire, stroke, uuid in zip(parse_wires(schematic), _stroke_keys(schematic, "wire"), _uuids("wire")):
        start, end = _wire_ends(wire)
        lines.append(_Line(start, end, False, stroke, uuid))

    for bus, stroke, uuid in zip(parse_buses(schematic), _stroke_keys(schematic, "bus"), _uuids("bus")):
        lines.append(_Line(bus.start, bus.end, True, stroke, uuid))

    junctions = parse_junctions(schematic)
    entries = parse_bus_entries(schematic)
    break_points: list[tuple[Point, str]] = [
        ((to_iu(junction.x), to_iu(junction.y)), "junction") for junction in junctions
    ]

    for entry in entries:
        break_points.append((entry.start, "bus_entry"))
        break_points.append((entry.end, "bus_entry"))

    lines = _normalise_lines(lines, break_points, sheet, diagnostics, cli_semantics)
    bus_grid = _SegmentGrid()

    for index, line in enumerate(lines):
        kind = "bus" if line.is_bus else "wire"
        # Lines keep their file order (wires, then buses) in ``order``.
        item = _Item(kind, [line.start, line.end], sheet, start=line.start, end=line.end, order=index, uuid=line.uuid)
        items.append(item)

        if line.is_bus:
            bus_grid.add(item, line.start, line.end)

    def on_bus(point: Point) -> bool:
        return any(segment_hit(point, bus.start, bus.end) for bus in bus_grid.near(point))

    for junction, uuid in zip(junctions, _uuids("junction")):
        point = (to_iu(junction.x), to_iu(junction.y))
        items.append(_Item("junction", [point], sheet, source=junction, uuid=uuid))

    for no_connect, uuid in zip(parse_no_connects(schematic), _uuids("no_connect")):
        items.append(_Item("no_connect", [no_connect.position], sheet, source=no_connect, uuid=uuid))

    # A wire-to-bus entry belongs to the wire side: its end touching a bus
    # connects to nothing (KiCad: SCH_BUS_WIRE_ENTRY::ConnectionPropagatesTo).
    for entry, uuid in zip(entries, _uuids("bus_entry")):
        points = [point for point in (entry.start, entry.end) if not on_bus(point)]

        if points:
            items.append(_Item("bus_entry", points, sheet, source=entry, uuid=uuid))

    # -- labels -------------------------------------------------------------
    label_sources = (
        ("label", parse_labels(schematic), "label"),
        ("global_label", parse_global_labels(schematic), "global_label"),
        ("hier_label", parse_hierarchical_labels(schematic), "hierarchical_label"),
        ("directive", parse_directive_labels(schematic), "netclass_flag"),
    )

    for kind, labels, section in label_sources:
        orders = _section_orders(schematic, section)
        uuids = _uuids(section)

        for index, label in enumerate(labels):
            point = (to_iu(label.x), to_iu(label.y))
            order = orders[index] if index < len(orders) else 0
            items.append(_Item(kind, [point], sheet, text=label.text, source=label, order=order, uuid=uuids[index]))

    # -- sheet pins ----------------------------------------------------------
    sheet_orders = _section_orders(schematic, "sheet")

    for block_index, block in enumerate(parse_sheets(schematic)):
        for sheet_pin in block.pins:
            items.append(
                _Item(
                    "sheet_pin",
                    [sheet_pin.position],
                    sheet,
                    text=sheet_pin.name,
                    sheet_block=block,
                    sheet_pin=sheet_pin,
                    order=sheet_orders[block_index] if block_index < len(sheet_orders) else 0,
                    uuid=sheet_pin.uuid,
                )
            )

    return items


_ATTACHED_KINDS = {"pin", "label", "global_label", "hier_label", "directive", "sheet_pin", "no_connect"}


def _build_subgraphs(
    sheet: SheetInstance,
    items: list[_Item],
    diagnostics: list[Diagnostic],
    next_code: int,
) -> list[Subgraph]:
    union = _UnionFind(len(items))
    by_point: dict[Point, list[int]] = defaultdict(list)

    for index, item in enumerate(items):
        if not item.propagates:
            continue

        for point in item.points:
            by_point[point].append(index)

    # Items sharing a connection point are connected, except that wires and
    # buses never connect to each other directly.
    for indices in by_point.values():
        if len(indices) < 2:
            continue

        bridges = [index for index in indices if not items[index].is_line]

        if bridges:
            for other in indices:
                union.union(bridges[0], other)
        else:
            wires = [index for index in indices if items[index].kind == "wire"]
            buses = [index for index in indices if items[index].kind == "bus"]

            for group in (wires, buses):
                for other in group[1:]:
                    union.union(group[0], other)

    line_grid = _SegmentGrid()

    for index, item in enumerate(items):
        if item.is_line:
            line_grid.add(index, item.start, item.end)

    # Labels also attach to a line passing through their anchor
    # (SCH_LABEL_BASE::UpdateDanglingState, buses first), and to every line
    # there when two or more lines overlap the anchor.
    for index, item in enumerate(items):
        if not item.is_label:
            continue

        point = item.points[0]
        hits = [
            line_index
            for line_index in line_grid.near(point)
            if segment_hit(point, items[line_index].start, items[line_index].end)
        ]

        if len(hits) >= 2:
            for line_index in hits:
                union.union(index, line_index)
            continue

        dangling = not any(
            other != index and items[other].kind in _ATTACHED_KINDS for other in by_point.get(point, [])
        )

        if dangling and hits:
            union.union(index, hits[0])

    # Geometric diagnostics: T without a junction, pin on a wire's middle.
    for index, item in enumerate(items):
        if item.kind == "wire":
            candidates = [(item.start, "wire end"), (item.end, "wire end")]
        elif item.kind == "pin" and item.propagates:
            candidates = [(item.points[0], f"pin {item.pin.reference}.{item.pin.number}")]
        else:
            continue

        for point, what in candidates:
            for line_index in line_grid.near(point):
                line = items[line_index]

                if (
                    line_index != index
                    and line.kind == "wire"
                    and strictly_inside_segment(point, line.start, line.end)
                    and union.find(line_index) != union.find(index)
                ):
                    diagnostics.append(
                        Diagnostic(
                            "warning",
                            "unconnected_t" if item.kind == "wire" else "pin_on_wire_middle",
                            f"The {what} touches the middle of a wire but is NOT connected "
                            "(KiCad only connects at wire ends; add a junction)",
                            sheet.human_path,
                            point_to_mm(point),
                        )
                    )

    groups: dict[int, list[_Item]] = defaultdict(list)

    for index, item in enumerate(items):
        groups[union.find(index)].append(item)

    # A label touching nothing names nothing.  KiCad draws it with a dangling
    # marker; this is the geometric check, not ERC's "label_dangling" (which
    # also flags labels on nets with fewer than two pins).
    for members in groups.values():
        if len(members) == 1 and members[0].is_label:
            label = members[0]
            diagnostics.append(
                Diagnostic(
                    "warning",
                    "unattached_label",
                    f"Label '{label.text}' is not connected to any wire, pin or sheet pin",
                    sheet.human_path,
                    point_to_mm(label.points[0]),
                )
            )

    subgraphs: list[Subgraph] = []

    for offset, root in enumerate(sorted(groups)):
        members = groups[root]
        subgraph = Subgraph(sheet=sheet, items=members, code=next_code + offset)
        subgraph.no_connect = next((m for m in members if m.kind == "no_connect"), None)
        subgraphs.append(subgraph)

    return subgraphs


def _ordered_add(mapping: dict, key, value) -> None:
    values = mapping.setdefault(key, [])

    if value not in values:
        values.append(value)


class _Engine:
    def __init__(self, hierarchy: SchematicHierarchy, cli_semantics: bool = False):
        self.hierarchy = hierarchy
        self.cli_semantics = cli_semantics
        self.diagnostics: list[Diagnostic] = []
        self.subgraphs: list[Subgraph] = []
        self.instance_by_child: dict[tuple[str, str], SheetInstance] = {}
        self.pins_by_symbol: dict[tuple[str, int], list[ResolvedPin]] = defaultdict(list)
        self.aliases: dict[str, list[str]] = {}
        self.by_sheet: dict[str, list[Subgraph]] = defaultdict(list)
        seen_files: set[int] = set()

        for instance in hierarchy.instances:
            if instance.parent is not None and instance.sheet is not None:
                self.instance_by_child[(instance.parent.kiid_path, instance.sheet.uuid or "")] = instance

            if id(instance.schematic) not in seen_files:
                seen_files.add(id(instance.schematic))
                self.aliases.update(parse_bus_aliases(instance.schematic))

    # -- names -------------------------------------------------------------

    def default_net_name(self, item: _Item, force_no_connect: bool) -> str:
        """``SCH_PIN::GetDefaultNetName``."""
        pin = item.pin
        assert pin is not None

        if pin.is_global_power:
            if pin.is_on_power_symbol:
                return escape_net_name(_shown_text(pin.symbol.value or "", item.sheet, None))

            return escape_net_name(pin.library_pin.name or "")

        unconnected = force_no_connect or pin.electrical_type == "no_connect"
        name = "unconnected-(" if unconnected else "Net-("
        siblings = self.pins_by_symbol[(item.sheet.kiid_path, id(pin.symbol))]
        has_multiple = any(
            other.shown_name == pin.shown_name
            and other.shown_number != pin.shown_number
            and unconnected == (other.electrical_type == "no_connect")
            for other in siblings
        )
        reference = pin.reference or ""
        lib_name = pin.library_pin.shown_name
        lib_number = pin.library_pin.shown_number

        if reference.endswith("?") or not reference:
            return f"{name}{pin.symbol.uuid}-Pad{pin.library_pin.number})"

        if lib_name and lib_name != lib_number:
            unit_count = pin.library_symbol.unit_count if pin.library_symbol else 1
            reference_with_unit = reference + (_letter_sub_reference(pin.unit) if unit_count > 1 else "")
            name += reference_with_unit + "-" + escape_net_name(lib_name)

            if unconnected or has_multiple:
                name += "-Pad" + escape_net_name(lib_number)

            return name + ")"

        return f"{name}{reference}-Pad{escape_net_name(lib_number)})"

    def driver_name(self, item: _Item, subgraph: Subgraph | None = None) -> str:
        """``CONNECTION_SUBGRAPH::GetNameForDriver`` (bare, escaped)."""
        if item.kind == "pin":
            force = subgraph is not None and subgraph.no_connect is not None
            return self.default_net_name(item, force)

        if item.name_cache is None:
            item.name_cache = escape_net_name(_shown_text(item.text, item.sheet, self.diagnostics))

        return item.name_cache

    def priority(self, item: _Item | None) -> Priority:
        """``CONNECTION_SUBGRAPH::GetDriverPriority``."""
        if item is None:
            return Priority.NONE

        if item.kind == "sheet_pin":
            return Priority.SHEET_PIN

        if item.kind == "hier_label":
            return Priority.HIER_LABEL

        if item.kind == "label":
            return Priority.LOCAL_LABEL

        if item.kind == "global_label":
            return Priority.GLOBAL

        if item.kind == "pin":
            pin = item.pin
            assert pin is not None

            if pin.is_global_power:
                return Priority.POWER_PIN

            library_reference = pin.library_symbol.reference_prefix if pin.library_symbol else ""

            if not pin.on_board or library_reference.startswith("#"):
                return Priority.NONE

            return Priority.PIN

        return Priority.NONE

    @staticmethod
    def is_driver(item: _Item) -> bool:
        """``SCH_CONNECTION::IsDriver``."""
        if item.kind in {"label", "global_label", "hier_label", "sheet_pin"}:
            return True

        if item.kind == "pin":
            return item.pin.is_global_power or item.annotated

        return False

    def item_connection(self, item: _Item) -> _Conn:
        if item.conn is None:
            item.conn = _Conn(item.sheet, item)

        return item.conn

    def default_connection(self, item: _Item, subgraph: Subgraph) -> _Conn | None:
        """``CONNECTION_GRAPH::getDefaultConnection``."""
        if item.kind == "pin":
            if not item.pin.is_global_power:
                return None
        elif item.kind not in {"label", "global_label", "hier_label"}:
            return None

        connection = _Conn(subgraph.sheet, item)
        connection.configure(self.driver_name(item, subgraph), self.aliases)
        return connection

    # -- driver resolution -------------------------------------------------

    def _bus_members(self, item: _Item, subgraph: Subgraph) -> set[str]:
        connection = _Conn(subgraph.sheet, item)
        connection.configure(self.driver_name(item, subgraph), self.aliases)
        return {member.bare_name for member in connection.members}

    def resolve_drivers(self, subgraph: Subgraph) -> bool:
        """``CONNECTION_SUBGRAPH::ResolveDrivers``."""
        highest = Priority.INVALID
        candidates: list[_Item] = []
        strong_drivers: list[_Item] = []

        # ``m_drivers`` is a std::set of item pointers: load order.
        for item in sorted(subgraph.drivers, key=lambda driver: driver.order):
            priority = self.priority(item)

            if priority == Priority.PIN and not item.pin.in_netlist:
                continue

            if priority >= Priority.HIER_LABEL and item not in strong_drivers:
                strong_drivers.append(item)

            if priority > highest:
                candidates = [item]
                highest = priority
            elif candidates and priority == highest:
                candidates.append(item)

        if highest >= Priority.HIER_LABEL:
            subgraph.strong = True

        subgraph.local_driver = highest < Priority.POWER_PIN
        subgraph.driver = None

        if candidates:
            def sort_key(candidate: _Item) -> tuple:
                name = self.driver_name(candidate, subgraph)
                on_power = candidate.kind == "pin" and candidate.pin.is_on_power_symbol
                return (0 if on_power else 1, "-Pad" in name, name)

            ordered = sorted(candidates, key=sort_key)

            # Between bus labels KiCad never picks a subset over a superset.
            if len(ordered) > 1 and all(c.kind != "pin" and is_bus_name(self.driver_name(c, subgraph)) for c in ordered):
                member_sets = {id(c): self._bus_members(c, subgraph) for c in ordered}
                ordered.sort(key=lambda c: -len(member_sets[id(c)]))

            if len(ordered) > 1 and highest == Priority.SHEET_PIN:
                for candidate in ordered:
                    if candidate.sheet_pin is not None and candidate.sheet_pin.shape == "output":
                        subgraph.driver = candidate
                        break

            if subgraph.driver is None:
                subgraph.driver = ordered[0]

        if len(strong_drivers) > 1:
            subgraph.multiple_drivers = True

        if subgraph.strong:
            subgraph.drivers = strong_drivers

        subgraph.driver_names = {id(item): self.driver_name(item, subgraph) for item in subgraph.drivers}

        if subgraph.driver is not None:
            connection = self.item_connection(subgraph.driver)
            connection.configure(self.driver_name(subgraph.driver, subgraph), self.aliases)
            connection.set_driver(subgraph.driver)
            subgraph.connection = connection
        elif not subgraph.is_bus_member:
            subgraph.connection = None

        return subgraph.driver is not None

    def _bus_member_subgraphs(self, driver_subgraphs: list[Subgraph]) -> list[Subgraph]:
        """``generateBusAliasMembers``: one virtual net per member of each bus
        label that drives a subgraph.  Same-named members of different buses
        on one sheet then merge, which is how KiCad ties overlapping buses
        (``IO[0..31]`` and ``IO[8..15]``) together."""
        virtual: list[Subgraph] = []

        for subgraph in driver_subgraphs:
            driver = subgraph.driver

            if driver is None or not driver.is_label or not subgraph.connection.is_bus:
                continue

            dummy = _Conn(subgraph.sheet, driver)
            dummy.configure(_shown_text(driver.text, subgraph.sheet, None), self.aliases)

            for member in dummy.members:
                if member.type != "net":
                    continue

                connection = _Conn(subgraph.sheet, driver)
                connection.name = member.local_prefix + member.local_name + member.suffix
                connection.type = "net"
                virtual.append(
                    Subgraph(
                        sheet=subgraph.sheet,
                        items=[],
                        code=0,
                        strong=True,
                        connection=connection,
                        is_bus_member=True,
                    )
                )

        return virtual

    # -- main ----------------------------------------------------------------

    def run(self) -> ConnectivityResult:
        for issue in self.hierarchy.issues:
            self.diagnostics.append(Diagnostic("error", issue.code, issue.message, issue.sheet))

        code = 1

        for instance in self.hierarchy.instances:
            items = _collect_items(instance, self.diagnostics, self.cli_semantics)

            for item in items:
                if item.pin is not None:
                    self.pins_by_symbol[(instance.kiid_path, id(item.pin.symbol))].append(item.pin)

            subgraphs = _build_subgraphs(instance, items, self.diagnostics, code)
            code += len(subgraphs)
            self.subgraphs.extend(subgraphs)

        for subgraph in self.subgraphs:
            subgraph.drivers = [item for item in subgraph.items if self.is_driver(item)]

        driver_subgraphs = [sg for sg in self.subgraphs if self.resolve_drivers(sg)]
        by_name: dict[str, list[Subgraph]] = defaultdict(list)

        for subgraph in driver_subgraphs:
            full_name = subgraph.connection.full_name
            by_name[full_name].append(subgraph)

            if subgraph.connection.type == "bus":
                by_name[full_name.split("[", 1)[0] + "[]"].append(subgraph)

        for subgraph in self._bus_member_subgraphs(driver_subgraphs):
            by_name[subgraph.connection.bare_name].append(subgraph)
            driver_subgraphs.append(subgraph)

        self._process_subgraphs(driver_subgraphs, by_name)
        driver_subgraphs = [sg for sg in driver_subgraphs if not sg.absorbed]
        self._propagate(driver_subgraphs)
        self._link_multiple_bus_parents(driver_subgraphs)
        self._unconnected_names(driver_subgraphs)
        self._driver_conflict_diagnostics(driver_subgraphs)
        self._hierarchy_diagnostics()
        nets = self._make_nets(driver_subgraphs)
        return ConnectivityResult(nets, self.subgraphs, self.diagnostics, self.hierarchy, driver_subgraphs)

    def _default_connections(self, subgraph: Subgraph) -> list[_Conn]:
        """``add_connections_to_check`` in ``processSubGraphs``."""
        result: list[_Conn] = []
        own = subgraph.connection

        for item in subgraph.items:
            if item is subgraph.driver:
                continue

            connection = self.default_connection(item, subgraph)

            if connection is None or connection.type != own.type:
                continue

            if connection.bare_name == own.bare_name:
                continue

            result.append(connection)

        return result

    def _process_subgraphs(self, driver_subgraphs: list[Subgraph], by_name: dict[str, list[Subgraph]]) -> None:
        """``CONNECTION_GRAPH::processSubGraphs``.  ``by_name`` is KiCad's
        ``m_net_name_to_subgraphs_map`` as ``collectAllDriverValues`` and
        ``generateBusAliasMembers`` left it."""
        by_sheet: dict[str, list[Subgraph]] = defaultdict(list)

        for subgraph in driver_subgraphs:
            by_sheet[subgraph.sheet.kiid_path].append(subgraph)

        invalidated: list[Subgraph] = []

        for subgraph in driver_subgraphs:
            if subgraph.absorbed:
                continue

            connection = subgraph.connection
            name = connection.full_name

            if not subgraph.strong:
                same_name = by_name.get(name, [])

                if len(same_name) <= 1 and connection.type == "bus":
                    same_name = by_name.get(name.split("[", 1)[0] + "[]", same_name)

                if len(same_name) > 1:
                    suffix = 1

                    def create_new_name() -> str:
                        nonlocal suffix
                        text = str(suffix)

                        if connection.type == "group":
                            prefix = connection.bus_prefix or "BUS"
                            members = connection.full_name[len(connection.bus_prefix):]
                            new = f"{prefix}_{text}{members}"
                            connection.configure(new, self.aliases)
                        else:
                            new = f"{connection.full_name}_{text}"
                            connection.suffix = "_" + text

                        suffix += 1
                        return new

                    new_name = create_new_name()

                    while new_name in by_name:
                        new_name = create_new_name()

                    if subgraph in same_name:
                        same_name.remove(subgraph)

                    by_name[new_name].append(subgraph)
                elif subgraph.driver is not None and subgraph.driver.kind == "sheet_pin":
                    conflict = any(
                        candidate.sheet.kiid_path == subgraph.sheet.kiid_path
                        for candidate in by_name.get(connection.bare_name, [])
                    )

                    if not conflict:
                        subgraph.strong = True

            subgraph.dirty = True

            if not subgraph.strong:
                continue

            candidates = [
                candidate
                for candidate in by_sheet[subgraph.sheet.kiid_path]
                if not candidate.absorbed and candidate.strong and candidate is not subgraph
            ]
            to_check: list[_Conn] = [connection.copy()] + self._default_connections(subgraph)
            checked: set[int] = set()
            index = 0

            while index < len(to_check):
                member = to_check[index]
                index += 1

                if id(member) in checked:
                    continue

                checked.add(id(member))

                if member.is_bus:
                    to_check.extend(member.members)

                test_name = member.bare_name

                for candidate in candidates:
                    if candidate.absorbed or candidate is subgraph:
                        continue

                    match = candidate.connection.bare_name == test_name

                    if not match:
                        if not candidate.multiple_drivers:
                            continue

                        for driver in candidate.drivers:
                            if driver is candidate.driver or driver.kind == "sheet_pin":
                                continue

                            if driver.kind == "pin":
                                if driver.pin.is_global_power and self.default_net_name(driver, False) == test_name:
                                    match = True
                                    break
                            elif self.driver_name(driver, subgraph) == test_name:
                                match = True
                                break

                    if not match:
                        continue

                    if connection.is_bus and candidate.connection.type == "net":
                        _ordered_add(subgraph.bus_neighbors, member, candidate)
                        _ordered_add(candidate.bus_parents, member, subgraph)
                    elif not connection.is_bus or connection.type == candidate.connection.type:
                        to_check.extend(self._default_connections(candidate))
                        self._absorb(subgraph, candidate)

                        if subgraph not in invalidated:
                            invalidated.append(subgraph)

        for subgraph in invalidated:
            if not subgraph.absorbed:
                self.resolve_drivers(subgraph)

    def _absorb(self, target: Subgraph, other: Subgraph) -> None:
        """``CONNECTION_SUBGRAPH::Absorb``."""
        for item in other.items:
            target.items.append(item)

            if self.is_driver(item) and item not in target.drivers:
                target.drivers.append(item)

            if item.kind == "no_connect" and target.no_connect is None:
                target.no_connect = item

        target.absorbed_subgraphs.append(other)
        target.absorbed_subgraphs.extend(other.absorbed_subgraphs)

        for key, value in other.bus_neighbors.items():
            target.bus_neighbors.setdefault(key, value)

        for key, value in other.bus_parents.items():
            target.bus_parents.setdefault(key, value)

        target.multiple_drivers = target.multiple_drivers or other.multiple_drivers

        def set_absorbed_by(child: Subgraph) -> None:
            child.absorbed_by = target

            for grandchild in child.absorbed_subgraphs:
                set_absorbed_by(grandchild)

        other.dirty = False
        other.driver = None
        other.connection = None
        set_absorbed_by(other)

    def _propagate(self, driver_subgraphs: list[Subgraph]) -> None:
        """Global secondary-driver renaming and hierarchy propagation
        (``buildConnectionGraph`` / ``propagateToNeighbors``)."""
        self.by_sheet = defaultdict(list)

        for subgraph in driver_subgraphs:
            self.by_sheet[subgraph.sheet.kiid_path].append(subgraph)

        global_subgraphs = [sg for sg in driver_subgraphs if not sg.local_driver]

        for subgraph in driver_subgraphs:
            if not subgraph.dirty:
                continue

            if not subgraph.local_driver and subgraph.multiple_drivers:
                for driver in subgraph.drivers:
                    if driver is subgraph.driver:
                        continue

                    secondary_name = self.driver_name(driver, subgraph)

                    if secondary_name == subgraph.connection.full_name:
                        continue

                    secondary_is_global = self.priority(driver) >= Priority.POWER_PIN

                    for candidate in global_subgraphs:
                        if candidate is subgraph:
                            continue

                        if not secondary_is_global and candidate.sheet.kiid_path != subgraph.sheet.kiid_path:
                            continue

                        for candidate_driver in candidate.drivers:
                            if self.driver_name(candidate_driver, candidate) == secondary_name:
                                candidate.connection.clone_from(subgraph.connection)
                                candidate.dirty = False
                                self._propagate_to_neighbors(candidate, False)

            self._propagate_to_neighbors(subgraph, False)

        for subgraph in driver_subgraphs:
            if subgraph.dirty:
                self._propagate_to_neighbors(subgraph, True)

    def _propagate_to_neighbors(self, subgraph: Subgraph, force: bool) -> None:
        """``CONNECTION_GRAPH::propagateToNeighbors``."""
        connection = subgraph.connection
        visited: list[Subgraph] = []
        visited_ids: set[int] = set()
        search: list[Subgraph] = []
        stale_members: list[_Conn] = []

        def visit(parent: Subgraph) -> None:
            for pin_item in parent.hier_pins:
                child = self.instance_by_child.get((parent.sheet.kiid_path, pin_item.sheet_block.uuid or ""))

                if child is None:
                    continue

                pin_name = self.driver_name(pin_item, parent)

                for candidate in self.by_sheet.get(child.kiid_path, []):
                    if not candidate.strong or not candidate.hier_ports or id(candidate) in visited_ids:
                        continue

                    if any(self.driver_name(port, candidate) == pin_name for port in candidate.hier_ports):
                        candidate.hier_parent = parent
                        search.append(candidate)

            if parent.sheet.parent is None or parent.sheet.sheet is None:
                return

            grand = parent.sheet.parent
            block_uuid = parent.sheet.sheet.uuid

            for port in parent.hier_ports:
                port_name = self.driver_name(port, parent)

                for candidate in self.by_sheet.get(grand.kiid_path, []):
                    if (
                        not candidate.hier_pins
                        or id(candidate) in visited_ids
                        or candidate.connection.type != parent.connection.type
                    ):
                        continue

                    for pin_item in candidate.hier_pins:
                        if pin_item.sheet_block.uuid != block_uuid:
                            continue

                        if self.driver_name(pin_item, candidate) == port_name:
                            search.append(candidate)
                            break

        def propagate_bus_neighbors(parent_graph: Subgraph) -> None:
            for member_key in sorted(parent_graph.bus_neighbors, key=lambda c: c.full_name):
                neighbors = parent_graph.bus_neighbors.get(member_key)

                if neighbors is None:
                    continue

                for neighbor in list(neighbors):
                    while neighbor.absorbed:
                        neighbor = neighbor.absorbed_by

                    parent = parent_graph.connection
                    member = _match_bus_member(parent, member_key)

                    if member is None:
                        # Try harder: we might match on a secondary driver.
                        for other in neighbors:
                            if other.multiple_drivers:
                                for driver in other.drivers:
                                    default = self.default_connection(driver, other)

                                    if default is not None:
                                        member = _match_bus_member(parent, default)

                                    if member is not None:
                                        break

                            if member is not None:
                                break

                    if member is None:
                        continue

                    neighbor_connection = neighbor.connection

                    if neighbor_connection is None:
                        continue

                    neighbor_name = neighbor_connection.full_name

                    if neighbor_name == member.full_name:
                        continue

                    # Already updated from a different sheet?  Keep it.
                    if neighbor_connection.sheet != neighbor.sheet:
                        if neighbor_connection.sheet != parent.sheet:
                            continue

                        temporary = _Conn(neighbor.sheet, None)
                        temporary.configure(neighbor_name, self.aliases)

                        if _match_bus_member(parent, temporary) is not None:
                            continue

                    if neighbor_connection.type != "net":
                        continue

                    if self.priority(neighbor.driver) >= Priority.POWER_PIN:
                        member.clone_from(neighbor_connection)

                        if member not in stale_members:
                            stale_members.append(member)
                    else:
                        neighbor_connection.clone_from(member)
                        neighbor.dirty = True
                        self._propagate_to_neighbors(neighbor, force)

                        if neighbor_connection.full_name != member.full_name:
                            member.clone_from(neighbor_connection)

                            if member not in stale_members:
                                stale_members.append(member)

        if connection.is_bus:
            propagate_bus_neighbors(subgraph)

        hier_pins = subgraph.hier_pins
        hier_ports = subgraph.hier_ports

        if not force and hier_pins and hier_ports:
            return

        if not hier_pins and not hier_ports:
            subgraph.dirty = False
            return

        visited.append(subgraph)
        visited_ids.add(id(subgraph))
        visit(subgraph)
        index = 0

        while index < len(search):
            child = search[index]
            index += 1

            if id(child) not in visited_ids:
                visited.append(child)
                visited_ids.add(id(child))
                visit(child)

            child.dirty = False

        best = subgraph
        highest = self.priority(subgraph.driver)
        best_strong = highest >= Priority.HIER_LABEL
        best_name = subgraph.connection.full_name

        if highest < Priority.POWER_PIN:
            for candidate in visited:
                if candidate is subgraph:
                    continue

                priority = self.priority(candidate.driver)
                candidate_strong = priority >= Priority.HIER_LABEL
                candidate_name = candidate.connection.full_name
                shorter = candidate.sheet.depth < best.sheet.depth
                as_good = candidate.sheet.depth <= best.sheet.depth

                if (
                    priority >= Priority.POWER_PIN
                    or (not best_strong and candidate_strong)
                    or (priority > highest and candidate_strong)
                    or (priority == highest and candidate_strong and shorter)
                    or (
                        best_strong == candidate_strong
                        and as_good
                        and priority == highest
                        and candidate_name < best_name
                    )
                ):
                    best = candidate
                    highest = priority
                    best_strong = candidate_strong
                    best_name = candidate_name

        best_connection = best.connection

        for member_graph in visited:
            member_graph.connection.clone_from(best_connection)

            if best_connection.is_bus:
                propagate_bus_neighbors(member_graph)

        if best_connection.is_bus and stale_members:
            for stale in list(stale_members):
                for member_graph in visited:
                    member = _match_bus_member(member_graph.connection, stale)

                    if member is None:
                        continue

                    member.clone_from(stale)
                    propagate_bus_neighbors(member_graph)

        subgraph.dirty = False

    def _link_multiple_bus_parents(self, driver_subgraphs: list[Subgraph]) -> None:
        """Nets that are members of two or more buses tie those buses' members
        together (the post-propagation pass in ``buildConnectionGraph``)."""
        for subgraph in driver_subgraphs:
            if len(subgraph.bus_parents) < 2 or subgraph.connection.type != "net":
                continue

            connection = subgraph.connection

            for link_member, parents in list(subgraph.bus_parents.items()):
                for parent in parents:
                    while parent.absorbed:
                        parent = parent.absorbed_by

                    match = _match_bus_member(parent.connection, link_member)

                    if match is None or connection.full_name == match.full_name:
                        continue

                    old_name = match.full_name
                    match.clone_from(connection)

                    for other in driver_subgraphs:
                        if other.connection is not None and other.connection.full_name == old_name:
                            other.connection.clone_from(connection)

    def _unconnected_names(self, driver_subgraphs: list[Subgraph]) -> None:
        for subgraph in driver_subgraphs:
            if (
                not subgraph.strong
                and len(subgraph.drivers) == 1
                and subgraph.driver is not None
                and subgraph.driver.kind == "pin"
            ):
                subgraph.connection.configure(self.default_net_name(subgraph.driver, True), self.aliases)

    def _driver_conflict_diagnostics(self, driver_subgraphs: list[Subgraph]) -> None:
        """KiCad ERC ``multiple_net_names`` (``ercCheckMultipleDrivers``): a
        subgraph with several strong drivers whose names differ.  Like KiCad,
        reported once per driver item (not once per sheet instance)."""
        seen: set[tuple] = set()

        for subgraph in driver_subgraphs:
            if subgraph.absorbed or subgraph.driver is None:
                continue

            driver_item = subgraph.driver
            key = (
                (id(driver_item.source), driver_item.kind, driver_item.pin.number if driver_item.pin else None)
                if driver_item.source is not None
                else (id(driver_item), "", None)
            )

            if key in seen:
                continue

            seen.add(key)

            if not subgraph.multiple_drivers:
                continue

            primary = self.driver_name(subgraph.driver, subgraph)

            for driver in subgraph.drivers:
                if driver is subgraph.driver:
                    continue

                if not (
                    driver.kind in {"label", "global_label", "hier_label"}
                    or (driver.kind == "pin" and driver.pin.is_global_power)
                ):
                    continue

                secondary = self.driver_name(driver, subgraph)

                if secondary == primary:
                    continue

                self.diagnostics.append(
                    Diagnostic(
                        "warning",
                        "multiple_net_names",
                        f"Both {primary} and {secondary} are attached to the same items; "
                        f"{primary} will be used in the netlist (net {subgraph.connection.full_name!r})",
                        subgraph.sheet.human_path,
                        point_to_mm(driver.points[0]),
                    )
                )
                break

    def _hierarchy_diagnostics(self) -> None:
        for instance in self.hierarchy.instances:
            if instance.parent is None or instance.sheet is None:
                continue

            pin_names = {pin.name for pin in instance.sheet.pins}
            port_names = {label.text for label in parse_hierarchical_labels(instance.schematic)}

            for name in sorted(port_names - pin_names):
                self.diagnostics.append(
                    Diagnostic(
                        "warning",
                        "hier_label_mismatch",
                        f"Hierarchical label {name!r} has no matching pin on sheet "
                        f"{instance.sheet.name!r}",
                        instance.human_path,
                    )
                )

            for name in sorted(pin_names - port_names):
                self.diagnostics.append(
                    Diagnostic(
                        "warning",
                        "hier_label_mismatch",
                        f"Sheet pin {name!r} has no matching hierarchical label in "
                        f"{instance.sheet.file_name}",
                        instance.parent.human_path,
                    )
                )

    def _make_nets(self, driver_subgraphs: list[Subgraph]) -> list[Net]:
        nets: dict[str, Net] = {}

        for subgraph in driver_subgraphs:
            if subgraph.is_bus_member and not subgraph.items:
                continue

            if subgraph.is_bus:
                if not subgraph.pins:
                    continue

                # KiCad still exports these pins, under the bus's name.
                self.diagnostics.append(
                    Diagnostic(
                        "error",
                        "pin_on_bus",
                        f"Pins {', '.join(f'{p.reference}.{p.number}' for p in subgraph.pins)} are "
                        f"connected to bus {subgraph.connection.full_name!r} instead of a net",
                        subgraph.sheet.human_path,
                        point_to_mm(subgraph.driver.points[0]) if subgraph.driver else None,
                    )
                )

            name = subgraph.connection.full_name
            net = nets.get(name)

            if net is None:
                net = nets[name] = Net(name=name)

            for item in subgraph.items:
                if item.pin is not None:
                    net.pins.append(item.pin)

                    if item.pin.is_global_power:
                        power_name = self.default_net_name(item, False)

                        if power_name not in net.power_names:
                            net.power_names.append(power_name)
                elif item.kind in {"label", "global_label", "hier_label"}:
                    if is_bus_name(item.text):
                        continue

                    target = {
                        "label": net.labels,
                        "global_label": net.global_labels,
                        "hier_label": net.hierarchical_labels,
                    }[item.kind]

                    if item.text not in target:
                        target.append(item.text)

            if subgraph.no_connect is not None:
                net.has_no_connect = True

            if subgraph.sheet.human_path not in net.sheets:
                net.sheets.append(subgraph.sheet.human_path)

        ordered = sorted(nets.values(), key=lambda net: _natural_key(net.name))

        for code, net in enumerate(ordered, start=1):
            net.code = code

        return ordered


def _natural_key(text: str) -> list:
    return [(0, int(part), "") if part.isdigit() else (1, 0, part) for part in re.split(r"(\d+)", text)]


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------


def _as_hierarchy(source) -> SchematicHierarchy:
    if isinstance(source, SchematicHierarchy):
        return source

    if isinstance(source, (str, Path)):
        return SchematicHierarchy.load(source)

    if isinstance(source, KiCadSchematic):
        return SchematicHierarchy.from_root(source)

    raise TypeError(f"Cannot analyse {type(source).__name__}")


def analyze_connectivity(source, *, strict: bool = False, cli_semantics: bool = False) -> ConnectivityResult:
    """Compute KiCad-equivalent nets for a schematic or a whole hierarchy.

    ``source`` may be a path to the root ``.kicad_sch``, a loaded
    :class:`KiCadSchematic` (sub-sheets are loaded relative to its file), or
    a :class:`SchematicHierarchy`.

    With ``strict=True`` any warning or error diagnostic raises
    :class:`ConnectivityError` instead of being returned.

    By default lines are normalised as KiCad's *editor* does when it opens a
    file.  ``cli_semantics=True`` reproduces ``kicad-cli`` 9 instead, which
    truncates lines at interior junctions and bus entries rather than
    splitting them (see :func:`_normalise_lines`); use it only to compare
    with ``kicad-cli`` output.
    """
    # Loading and analysing a large design allocates millions of small
    # objects; Python's cyclic GC would rescan them over and over (several
    # times the actual work).  Pause it for the run; it resumes afterwards.
    enabled = gc.isenabled()
    gc.disable()

    try:
        result = _Engine(_as_hierarchy(source), cli_semantics).run()
    finally:
        if enabled:
            gc.enable()

    if strict:
        problems = [d for d in result.diagnostics if d.severity in {"error", "warning"}]

        if problems:
            raise ConnectivityError(problems)

    return result


def build_nets(schematic, *, strict: bool = False) -> list[Net]:
    """The nets of a schematic, named and merged exactly as KiCad 9 does."""
    return analyze_connectivity(schematic, strict=strict).nets
