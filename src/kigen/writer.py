"""Write KiCad 9 schematics from an explicit design intent, and prove them.

A design is described as *which pins go on which net*; the writer turns that
into a ``.kicad_sch`` file and :meth:`Schematic.verify` reads the file back
with KiGen's KiCad-exact connectivity engine to prove that KiCad will see
exactly those nets (and, optionally, asks ``kicad-cli`` too).  Nothing is
inferred:

* symbols are copied from real KiCad symbol libraries (derived symbols are
  flattened the way KiCad caches them, ``LIB_SYMBOL::Flatten``);
* a pin is addressed by its number, or by its name only when that name is
  unique on the placed unit; an ambiguous or unknown pin is an error;
* every visible pin must be connected or explicitly marked no-connect before
  the schematic verifies (``strict``);
* a pin can be put on only one net.

Each connected pin gets a short wire stub pointing away from the symbol body,
ending in a net label, or in a power symbol for power nets.  So no wire ever
crosses another and connectivity never depends on drawing details.

Usage::

    from kigen.writer import Schematic, SymbolLibraries

    libs = SymbolLibraries("/usr/share/kicad/symbols")
    sch = Schematic("demo", libs)
    r1 = sch.place("Device:R", value="10k", footprint="Resistor_SMD:R_0603_1608Metric")
    led = sch.place("Device:LED")
    sch.power_net("+3V3")
    sch.power_net("GND")
    sch.connect("+3V3", r1[1])
    sch.connect("LED_A", r1[2], led["A"])
    sch.connect("GND", led["K"])
    sch.save("demo.kicad_sch")
    sch.verify().raise_for_problems()
"""

from __future__ import annotations

import copy
import json
import re
import uuid as uuid_module
from dataclasses import dataclass, field
from pathlib import Path

from kigen.geometry import Point, Transform, library_point, symbol_transform, to_iu, to_mm
from kigen.library import LibrarySymbol
from kigen.pins import LibraryPin
from kigen.sexpr import Atom, ListNode, dumps, parse

KICAD_SCH_VERSION = "20250114"
GRID = to_iu(1.27)  # KiCad's default 50 mil connection grid
STUB = to_iu(2.54)  # wire from a pin to its label / power symbol
POWER_VALUE_OFFSET = to_iu(3.81)  # a power symbol's value text, from its pin

# Paper sizes (mm, landscape) and the margins KiGen keeps free: the frame and
# the title block in the bottom-right corner.
PAPERS = {"A4": (297, 210), "A3": (420, 297), "A2": (594, 420), "A1": (841, 594), "A0": (1189, 841)}
_MARGIN = to_iu(25.4)
_TITLE_BLOCK_HEIGHT = to_iu(40.0)

_MANDATORY_FIELDS = ("Reference", "Value", "Footprint", "Datasheet", "Description")
# Fields a derived symbol inherits from its parent when it leaves them empty.
_INHERITED_WHEN_EMPTY = set(_MANDATORY_FIELDS) | {"ki_keywords", "ki_fp_filters"}

_BUS_SYNTAX = re.compile(r"[{}]|\[\d+\.\.\d+\]")


class DesignError(ValueError):
    """The design asks for something that cannot be drawn unambiguously."""


# ---------------------------------------------------------------------------
# symbol libraries
# ---------------------------------------------------------------------------


@dataclass
class CachedSymbol:
    """A library symbol as a schematic caches it (flattened, named after its
    ``lib_id``), with KiGen's model of it."""

    lib_id: str
    node: ListNode
    model: LibrarySymbol

    @property
    def is_power(self) -> bool:
        return self.model.is_power


def _head(node) -> str | None:
    if isinstance(node, ListNode) and node.items and isinstance(node.items[0], Atom):
        return node.items[0].value

    return None


def _children(node: ListNode, name: str) -> list[ListNode]:
    return [item for item in node.items if _head(item) == name]


def _matching_paren(text: str, start: int) -> int:
    """Index of the ``)`` closing the list that opens at ``text[start]``."""
    depth = 0
    in_string = False
    escaped = False

    for index in range(start, len(text)):
        char = text[index]

        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue

        if char == '"':
            in_string = True
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1

            if depth == 0:
                return index

    raise ValueError("unbalanced S-expression")


class SymbolLibraries:
    """KiCad symbol libraries (``.kicad_sym`` files, or directories of them),
    indexed lazily: a library file is read when one of its symbols is first
    needed, and only the requested symbol blocks are parsed."""

    _TOP_SYMBOL = re.compile(r'^\t\(symbol "((?:[^"\\]|\\.)*)"', re.MULTILINE)

    def __init__(self, *paths: str | Path):
        self.files: dict[str, Path] = {}

        for path in map(Path, paths):
            if path.is_dir():
                for file in sorted(path.glob("*.kicad_sym")):
                    self.files.setdefault(file.stem, file)
            elif path.suffix == ".kicad_sym":
                self.files.setdefault(path.stem, path)
            else:
                raise FileNotFoundError(f"not a symbol library or a directory of them: {path}")

        self._texts: dict[str, str] = {}
        self._offsets: dict[str, dict[str, int]] = {}
        self._flat: dict[str, CachedSymbol] = {}

    def _library(self, library: str) -> tuple[str, dict[str, int]]:
        if library not in self._texts:
            if library not in self.files:
                raise DesignError(f"symbol library {library!r} not found (have {len(self.files)} libraries)")

            text = self.files[library].read_text(encoding="utf-8")
            self._texts[library] = text
            self._offsets[library] = {
                match.group(1).replace('\\"', '"'): match.start() + 1 for match in self._TOP_SYMBOL.finditer(text)
            }

        return self._texts[library], self._offsets[library]

    def names(self, library: str) -> list[str]:
        return sorted(self._library(library)[1])

    def _raw(self, library: str, name: str) -> ListNode:
        text, offsets = self._library(library)

        if name not in offsets:
            close = [candidate for candidate in offsets if candidate.lower() == name.lower()]
            hint = f" (did you mean {close[0]!r}?)" if close else ""
            raise DesignError(f"symbol {name!r} not found in library {library!r}{hint}")

        start = offsets[name]
        return parse(text[start:_matching_paren(text, start) + 1])

    def _flatten(self, library: str, name: str, seen: tuple[str, ...] = ()) -> ListNode:
        """``LIB_SYMBOL::Flatten``, on the S-expression; the result keeps the
        bare symbol name."""
        if name in seen:
            raise DesignError(f"symbol {library}:{name} extends itself")

        node = self._raw(library, name)
        extends = _children(node, "extends")

        if not extends:
            return node

        parent_name = extends[0].items[1].value
        result = copy.deepcopy(self._flatten(library, parent_name, (*seen, name)))
        result.items[1] = Atom(name, quoted=True)

        # Units are named after the symbol: "<name>_<unit>_<body style>".
        for unit in _children(result, "symbol"):
            unit_name = unit.items[1].value

            if unit_name.startswith(parent_name + "_"):
                unit.items[1] = Atom(name + unit_name[len(parent_name):], quoted=True)

        for prop in _children(node, "property"):
            prop_name, prop_value = prop.items[1].value, prop.items[2].value
            existing = [index for index, item in enumerate(result.items) if _head(item) == "property"
                        and item.items[1].value == prop_name]

            if prop_name in _INHERITED_WHEN_EMPTY and not prop_value:
                continue

            if existing:
                result.items[existing[0]] = copy.deepcopy(prop)
            else:
                last = max(index for index, item in enumerate(result.items) if _head(item) == "property")
                result.items.insert(last + 1, copy.deepcopy(prop))

        # Simulation / BOM / board flags, pin name and number settings and the
        # graphics all come from the parent (already in the copy).
        return result

    def symbol(self, lib_id: str) -> CachedSymbol:
        if lib_id not in self._flat:
            if ":" not in lib_id:
                raise DesignError(f"lib_id must be 'Library:Symbol', got {lib_id!r}")

            library, name = lib_id.split(":", 1)
            node = copy.deepcopy(self._flatten(library, name))
            node.items[1] = Atom(lib_id, quoted=True)
            self._flat[lib_id] = CachedSymbol(lib_id, node, LibrarySymbol.from_sexpr(node))

        return self._flat[lib_id]


# ---------------------------------------------------------------------------
# design model
# ---------------------------------------------------------------------------


def _outward(pin: LibraryPin, transform: Transform) -> Point:
    """Unit vector (schematic, Y-down) pointing from the pin's connection
    point away from the symbol body.  A library pin at angle ``a`` points
    from its connection point towards the body."""
    angle = int(pin.rotation or 0) % 360
    towards_body = {0: (1, 0), 90: (0, -1), 180: (-1, 0), 270: (0, 1)}[angle]
    return transform.apply(-towards_body[0], -towards_body[1])


@dataclass(eq=False)
class Pin:
    part: Part
    library_pin: LibraryPin

    @property
    def number(self) -> str:
        return self.library_pin.number

    @property
    def name(self) -> str:
        return self.library_pin.shown_name

    @property
    def point(self) -> Point:
        dx, dy = self.part.transform.apply(*self.library_pin.position)
        return self.part.anchor[0] + dx, self.part.anchor[1] + dy

    @property
    def outward(self) -> Point:
        return _outward(self.library_pin, self.part.transform)

    def __repr__(self) -> str:
        label = f" {self.name}" if self.name and self.name != self.number else ""
        return f"<Pin {self.part.reference}.{self.number}{label}>"


@dataclass(eq=False)
class Part:
    """A placed symbol unit."""

    schematic: Schematic
    symbol: CachedSymbol
    reference: str
    value: str
    footprint: str
    unit: int
    rotation: int
    mirror: str | None
    fields: dict[str, str]
    at: Point | None  # anchor, IU; None until auto-placed
    uuid: str
    alternates: dict[str, str] = field(default_factory=dict)
    in_bom: bool = True
    dnp: bool = False
    on_board: bool = True

    @property
    def lib_id(self) -> str:
        return self.symbol.lib_id

    @property
    def transform(self) -> Transform:
        return symbol_transform(self.rotation, (self.mirror,) if self.mirror else ())

    @property
    def anchor(self) -> Point:
        if self.at is None:
            raise DesignError(f"{self.reference} is not placed yet (positions are assigned by save())")

        return self.at

    @property
    def pins(self) -> list[Pin]:
        """The unit's pins (body style 1), hidden ones included."""
        seen: set[str] = set()
        pins = []

        for library_pin in self.symbol.model.pins_for(self.unit, 1):
            if library_pin.number not in seen:
                seen.add(library_pin.number)
                pins.append(Pin(self, library_pin))

        return pins

    def pin(self, key: str | int) -> Pin:
        """A pin by number, or by name when exactly one pin of the unit has
        that name.  Anything else is an error: no guessing."""
        key = str(key)
        pins = self.pins
        by_number = [pin for pin in pins if pin.number == key]

        if by_number:
            return by_number[0]

        by_name = [pin for pin in pins if pin.name == key]

        if len(by_name) == 1:
            return by_name[0]

        if by_name:
            numbers = ", ".join(pin.number for pin in by_name)
            raise DesignError(
                f"{self.reference}: {len(by_name)} pins are named {key!r} (numbers {numbers}); "
                "use pin numbers or pins_named()"
            )

        alternate = [pin for pin in pins if key in pin.library_pin.alternates]

        if alternate:
            numbers = ", ".join(f"{pin.number} ({pin.name})" for pin in alternate)
            raise DesignError(
                f"{self.reference}: {key!r} is an alternate function of pin(s) {numbers}; "
                "address the pin and select the function with use_alternate()"
            )

        raise DesignError(f"{self.reference} ({self.lib_id} unit {self.unit}) has no pin {key!r}")

    __getitem__ = pin

    def stack(self, pin: Pin) -> list[Pin]:
        """The pins drawn at the same place as ``pin`` (KiCad libraries stack
        e.g. several ``VSS`` pins, one visible and the rest hidden); KiCad
        connects them all to whatever touches that point."""
        position = pin.library_pin.position
        return [other for other in self.pins if other.library_pin.position == position]

    def pins_named(self, name: str) -> list[Pin]:
        """Every pin of the unit with this name (e.g. all ``GND`` pins)."""
        found = [pin for pin in self.pins if pin.name == name]

        if not found:
            raise DesignError(f"{self.reference} has no pin named {name!r}")

        return found

    def use_alternate(self, key: str | int, function: str) -> Pin:
        """Select one of a pin's alternate functions (e.g. an STM32 pin's
        ``USART1_TX``), as the schematic editor does; the function must exist
        in the library."""
        pin = self.pin(key)

        if function != pin.library_pin.name and function not in pin.library_pin.alternates:
            have = ", ".join(sorted(pin.library_pin.alternates)) or "none"
            raise DesignError(f"{pin!r} has no alternate function {function!r} (alternates: {have})")

        if function == pin.library_pin.name:
            self.alternates.pop(pin.number, None)
        else:
            self.alternates[pin.number] = function

        return pin

    def __repr__(self) -> str:
        return f"<Part {self.reference} {self.lib_id} unit {self.unit}>"


_PORT_SHAPES = ("input", "output", "bidirectional", "tri_state", "passive")


@dataclass(frozen=True)
class _PortInfo:
    """What connect() needs to know about a sheet pin (as for a library pin)."""

    shape: str
    hidden: bool = False
    electrical_type: str = "passive"


@dataclass(eq=False)
class SheetPin:
    """A pin of a sheet block: one of the child sheet's ports."""

    part: SheetBlock
    number: str  # the port (net) name
    library_pin: _PortInfo
    side: int  # -1: left edge, 1: right edge
    row: int

    @property
    def name(self) -> str:
        return self.number

    @property
    def point(self) -> Point:
        x, y = self.part.anchor
        edge = x if self.side < 0 else x + self.part.width
        # Two grid steps apart, so that neighbouring labels stay clear.
        return edge, y + 2 * STUB * (self.row + 1)

    @property
    def outward(self) -> Point:
        return self.side, 0

    def __repr__(self) -> str:
        return f"<SheetPin {self.part.name}.{self.number}>"


@dataclass(eq=False)
class SheetBlock:
    """A child sheet placed on its parent: a box with one pin per port.
    Input ports are on the left edge, all others on the right."""

    schematic: Schematic  # the parent
    child: Schematic
    name: str
    uuid: str
    at: Point | None

    @property
    def reference(self) -> str:  # for messages shared with Part
        return f"sheet {self.name}"

    @property
    def anchor(self) -> Point:
        if self.at is None:
            raise DesignError(f"sheet {self.name} is not placed yet (positions are assigned by save())")

        return self.at

    @property
    def pins(self) -> list[SheetPin]:
        rows = {-1: 0, 1: 0}
        pins = []

        for port, shape in self.child.ports.items():
            side = -1 if shape == "input" else 1
            pins.append(SheetPin(self, port, _PortInfo(shape), side, rows[side]))
            rows[side] += 1

        return pins

    @property
    def width(self) -> int:
        left = max((len(pin.number) for pin in self.pins if pin.side < 0), default=0)
        right = max((len(pin.number) for pin in self.pins if pin.side > 0), default=0)
        text = max(_text_length("x" * (left + right)) + to_iu(5.08), _text_length(self.name), to_iu(25.4))
        return _snap(text)

    @property
    def height(self) -> int:
        rows = max([pin.row + 1 for pin in self.pins] or [0])
        return max(2 * STUB * (rows + 1), to_iu(10.16))

    def pin(self, port: str) -> SheetPin:
        for pin in self.pins:
            if pin.number == port:
                return pin

        have = ", ".join(self.child.ports) or "none"
        raise DesignError(f"sheet {self.name} has no port {port!r} (ports: {have})")

    __getitem__ = pin

    def stack(self, pin: SheetPin) -> list[SheetPin]:
        return [pin]

    def __repr__(self) -> str:
        return f"<SheetBlock {self.name} ({self.child.name})>"


@dataclass
class _Instance:
    """One use of a sheet design: its KIID path, human path, page and the
    references its parts get there."""

    path: str
    human: str
    page: int
    references: dict[int, str]  # id(part) -> reference


@dataclass
class _Terminal:
    """What a stub ends in: a label (signal nets) or a power symbol."""

    net: str
    point: Point
    direction: Point
    uuid: str
    power: CachedSymbol | None = None
    power_uuid: str = ""
    kind: str = "label"  # label | hierarchical_label | global_label | power
    shape: str = "bidirectional"


@dataclass(frozen=True)
class Allowance:
    """An ERC violation accepted on purpose (see :meth:`Schematic.allow`)."""

    code: str
    pins: tuple  # the Pins it concerns
    reason: str


@dataclass
class Verification:
    """The outcome of :meth:`Schematic.verify`."""

    path: Path
    # Intended net -> problem text, for nets KiCad will not see as intended.
    net_problems: dict[str, str] = field(default_factory=dict)
    # Pins that are neither connected nor marked no-connect.
    unassigned_pins: list[str] = field(default_factory=list)
    # Hidden power pins KiCad connects by name (informational).
    implicit_connections: dict[str, list[str]] = field(default_factory=dict)
    erc_errors: list[str] = field(default_factory=list)
    erc_warnings: list[str] = field(default_factory=list)
    kicad_netlist_differences: list[str] = field(default_factory=list)
    kicad_checked: bool = False
    # ERC violations accepted with allow(), with their reasons
    # (informational), and allowances that matched no violation (a problem:
    # the design no longer does what the reason describes).
    erc_allowed: list[str] = field(default_factory=list)
    unmatched_allowances: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not (
            self.net_problems
            or self.unassigned_pins
            or self.erc_errors
            or self.kicad_netlist_differences
            or self.unmatched_allowances
        )

    def problems(self) -> list[str]:
        lines = [f"net {net}: {problem}" for net, problem in self.net_problems.items()]
        lines += [f"pin not connected and not marked no-connect: {pin}" for pin in self.unassigned_pins]
        lines += [f"ERC error: {error}" for error in self.erc_errors]
        lines += [f"kicad-cli netlist: {difference}" for difference in self.kicad_netlist_differences]
        lines += [f"ERC allowance matches no violation: {allowance}" for allowance in self.unmatched_allowances]
        return lines

    def raise_for_problems(self) -> Verification:
        if not self.ok:
            raise DesignError(f"{self.path} does not verify:\n  " + "\n  ".join(self.problems()))

        return self


def _is_kigen_exclusion(entry) -> bool:
    return isinstance(entry, list) and len(entry) > 1 and str(entry[1]).startswith("KiGen: ")


def _drop_kigen_exclusions(project_file: Path) -> None:
    """Remove the ERC exclusions an earlier save() wrote (a design whose
    allowances are gone must not keep them)."""
    try:
        data = json.loads(project_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return

    entries = (data.get("erc") or {}).get("erc_exclusions") or []

    if any(_is_kigen_exclusion(entry) for entry in entries):
        data["erc"]["erc_exclusions"] = [entry for entry in entries if not _is_kigen_exclusion(entry)]
        project_file.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _fmt(iu: int | float) -> str:
    text = f"{to_mm(iu):.4f}".rstrip("0").rstrip(".")
    return "0" if text in {"-0", ""} else text


def _q(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{escaped}"'


def _snap(value: int, step: int = 2 * GRID) -> int:
    return -(-value // step) * step


class Schematic:
    """One KiCad 9 schematic sheet, built from explicit connections."""

    def __init__(
        self,
        name: str,
        libraries: SymbolLibraries,
        *,
        title: str | None = None,
        paper: str | None = None,
        seed: str | None = None,
    ):
        if paper is not None and paper not in PAPERS:
            raise DesignError(f"paper must be one of {', '.join(PAPERS)}")

        self.name = name
        self.libraries = libraries
        self.title = title if title is not None else name
        self.paper = paper
        self.seed = seed if seed is not None else name
        self._counter = 0
        self.file_uuid = self._new_uuid()
        self.parts: list[Part] = []
        self.nets: dict[str, list[Pin]] = {}
        self.power_nets: dict[str, str] = {}  # net -> power symbol lib_id
        self.no_connects: list[Pin] = []
        self.allowances: list[Allowance] = []
        self._pin_uuids: dict[str, tuple[int, str]] = {}  # drawn pin KIID -> (id(part), number)
        self._unmatched_allowances: list[str] = []
        self.power_flags: list[str] = []
        self.ports: dict[str, str] = {}  # net -> sheet pin shape
        self.global_nets: set[str] = set()
        self.blocks: list[SheetBlock] = []
        # Items that start a new row in the automatic layout (new_row()).
        self._row_starts: set[int] = set()
        self._break_pending = False
        self.used_by: list[SheetBlock] = []  # blocks that place this design
        self._net_of: dict[tuple[int, str], str] = {}
        self._render_counter = 0
        self._path: Path | None = None

    # -- identifiers -------------------------------------------------------

    def _new_uuid(self) -> str:
        """Deterministic UUIDs: the same design always gives the same file."""
        self._counter += 1
        return str(uuid_module.uuid5(uuid_module.NAMESPACE_URL, f"kigen/{self.seed}/{self._counter}"))

    def _drawn_uuid(self) -> str:
        """UUIDs of drawn items (wires, labels, power symbols, pins),
        numbered afresh on every render so re-saving gives the same file."""
        self._render_counter += 1
        return str(uuid_module.uuid5(uuid_module.NAMESPACE_URL, f"kigen/{self.seed}/drawn/{self._render_counter}"))

    def _next_reference(self, prefix: str) -> str:
        used = {part.reference for part in self.parts}
        number = 1

        while f"{prefix}{number}" in used:
            number += 1

        return f"{prefix}{number}"

    # -- building ----------------------------------------------------------

    def new_row(self) -> None:
        """Start a new row of the automatic layout with the next part or
        sheet placed: keeps a functional group together."""
        self._break_pending = True

    def _mark_row(self, item) -> None:
        if self._break_pending:
            self._row_starts.add(id(item))
            self._break_pending = False

    def place(
        self,
        lib_id: str,
        reference: str | None = None,
        value: str | None = None,
        *,
        footprint: str | None = None,
        at: tuple[float, float] | None = None,
        rotation: int = 0,
        mirror: str | None = None,
        unit: int = 1,
        fields: dict[str, str] | None = None,
        in_bom: bool = True,
        dnp: bool = False,
        on_board: bool = True,
    ) -> Part:
        """Place one unit of a library symbol.  ``at`` is in mm (the symbol
        anchor, which should be on the 1.27 mm grid); without it the part is
        positioned by :meth:`save`.  ``reference`` defaults to the library's
        prefix and the next free number.  ``in_bom=False`` leaves the part
        out of the bill of materials (a bare test pad); ``dnp`` marks it
        "do not populate"; ``on_board=False`` keeps it off the PCB (a part
        soldered on wires)."""
        symbol = self.libraries.symbol(lib_id)

        if symbol.is_power:
            raise DesignError(f"{lib_id} is a power symbol; declare the net with power_net() instead")

        if not 1 <= unit <= symbol.model.unit_count:
            raise DesignError(f"{lib_id} has units 1..{symbol.model.unit_count}, not {unit}")

        if rotation not in (0, 90, 180, 270):
            raise DesignError("rotation must be 0, 90, 180 or 270")

        if mirror not in (None, "x", "y"):
            raise DesignError("mirror must be None, 'x' or 'y'")

        prefix = symbol.model.reference_prefix or "U"
        reference = reference or self._next_reference(prefix)

        if reference.endswith("?"):
            raise DesignError(f"reference {reference!r} must be annotated")

        # '#' references are for symbols outside the netlist (logos, flags).
        if reference.startswith("#") != prefix.startswith("#"):
            raise DesignError(f"reference {reference!r} does not suit {lib_id} (prefix {prefix!r})")

        for part in self.parts:
            if part.reference == reference:
                if part.lib_id != lib_id:
                    raise DesignError(f"{reference} is already used for {part.lib_id}")

                if part.unit == unit:
                    raise DesignError(f"{reference} unit {unit} is already placed")

        anchor = None

        if at is not None:
            anchor = (to_iu(at[0]), to_iu(at[1]))

            if anchor[0] % GRID or anchor[1] % GRID:
                raise DesignError(f"{reference}: position {at} is not on the 1.27 mm grid")

        part = Part(
            schematic=self,
            symbol=symbol,
            reference=reference,
            value=value if value is not None else symbol.model.properties.get("Value", ""),
            footprint=footprint if footprint is not None else symbol.model.properties.get("Footprint", ""),
            unit=unit,
            rotation=rotation,
            mirror=mirror,
            fields=dict(fields or {}),
            at=anchor,
            uuid=self._new_uuid(),
            in_bom=in_bom,
            dnp=dnp,
            on_board=on_board,
        )
        self.parts.append(part)
        self._mark_row(part)
        return part

    def _pins(self, items) -> list[Pin]:
        pins: list[Pin] = []

        for item in items:
            if isinstance(item, (Pin, SheetPin)):
                pins.append(item)
            elif isinstance(item, (list, tuple)):
                pins.extend(self._pins(item))
            else:
                raise DesignError(f"expected a Pin (e.g. part['3']), got {item!r}")

        for pin in pins:
            if pin.part.schematic is not self:
                raise DesignError(f"{pin!r} belongs to another schematic")

        return pins

    @staticmethod
    def _check_net_name(net: str) -> None:
        if not net or any(char.isspace() for char in net):
            raise DesignError(f"net name {net!r} must be non-empty and contain no whitespace")

        if _BUS_SYNTAX.search(net) or "/" in net:
            raise DesignError(f"net name {net!r} uses bus or sheet-path syntax")

    def _check_kind(self, net: str, kind: str) -> None:
        kinds = {
            "power": net in self.power_nets,
            "port": net in self.ports,
            "global": net in self.global_nets,
        }

        for other, taken in kinds.items():
            if taken and other != kind:
                raise DesignError(f"net {net!r} is already a {other} net on {self.name}")

    def port(self, net: str, shape: str = "bidirectional") -> None:
        """Make ``net`` one of this sheet's ports: it is drawn with
        hierarchical labels, and every block that places this sheet gets a
        pin for it.  ``shape`` is KiCad's: input, output, bidirectional,
        tri_state or passive (inputs go on the block's left edge)."""
        self._check_net_name(net)
        self._check_kind(net, "port")

        if shape not in _PORT_SHAPES:
            raise DesignError(f"port shape must be one of {', '.join(_PORT_SHAPES)}")

        self.ports[net] = shape

    def global_net(self, net: str) -> None:
        """Draw ``net`` with global labels: it joins every global label of
        that name on any sheet."""
        self._check_net_name(net)
        self._check_kind(net, "global")
        self.global_nets.add(net)

    def add_sheet(self, child: Schematic, name: str | None = None, *, at: tuple[float, float] | None = None) -> SheetBlock:
        """Place ``child`` as a sub-sheet.  The same design may be placed
        several times (each placement is a separate instance, with its own
        references, as KiCad does)."""
        if child is self or self in child._descendants():
            raise DesignError(f"placing {child.name} on {self.name} would make the hierarchy a loop")

        if child.libraries is not self.libraries:
            raise DesignError("a sheet and its sub-sheets must share one SymbolLibraries")

        name = name or child.name

        if not name or any(block.name.lower() == name.lower() for block in self.blocks):
            raise DesignError(f"{self.name} already has a sheet named {name!r} (KiCad requires unique names)")

        anchor = None

        if at is not None:
            anchor = (to_iu(at[0]), to_iu(at[1]))

            if anchor[0] % GRID or anchor[1] % GRID:
                raise DesignError(f"sheet {name}: position {at} is not on the 1.27 mm grid")

        block = SheetBlock(self, child, name, self._new_uuid(), anchor)
        self.blocks.append(block)
        self._mark_row(block)
        child.used_by.append(block)
        return block

    def _descendants(self) -> list[Schematic]:
        found: list[Schematic] = []

        for block in self.blocks:
            if block.child not in found:
                found.append(block.child)

            for design in block.child._descendants():
                if design not in found:
                    found.append(design)

        return found

    def power_net(self, net: str, symbol: str | None = None) -> None:
        """Draw ``net`` with power symbols (a global net named ``net``).  The
        symbol defaults to ``power:<net>`` when the library has it, else
        ``power:GND`` for ground-like names and ``power:VCC`` otherwise, with
        its value set to ``net`` (KiCad names power nets after the value)."""
        self._check_net_name(net)
        self._check_kind(net, "power")

        if symbol is None:
            try:
                symbol = f"power:{net}" if self.libraries.symbol(f"power:{net}").is_power else None
            except DesignError:
                symbol = None

            symbol = symbol or ("power:GND" if "GND" in net.upper() else "power:VCC")

        if not self.libraries.symbol(symbol).is_power:
            raise DesignError(f"{symbol} is not a power symbol")

        self.power_nets[net] = symbol

    def connect(self, net: str, *pins) -> list[Pin]:
        """Put pins on ``net``.  A pin already on another net is an error."""
        self._check_net_name(net)
        pins = self._pins(pins)

        if not pins:
            raise DesignError(f"connect({net!r}) needs at least one pin")

        for pin in pins:
            if pin.library_pin.electrical_type == "no_connect":
                raise DesignError(f"{pin!r} is a no-connect pin")

            stack = pin.part.stack(pin)
            self._check_drawable(pin, stack)

            for member in stack:
                key = id(member.part), member.number
                owner = self._net_of.get(key)

                if owner is not None and owner != net:
                    joined = "" if member is pin else f" (it is stacked with {pin!r})"
                    raise DesignError(f"{member!r}{joined} is already on net {owner!r}, cannot also go on {net!r}")

                if any(nc.part is member.part and nc.number == member.number for nc in self.no_connects):
                    raise DesignError(f"{member!r} is marked no-connect")

            for member in stack:
                key = id(member.part), member.number

                if key not in self._net_of:
                    self._net_of[key] = net
                    self.nets.setdefault(net, []).append(member)

        return pins

    @staticmethod
    def _check_drawable(pin: Pin, stack: list[Pin]) -> None:
        if all(member.library_pin.hidden for member in stack):
            if pin.library_pin.electrical_type == "power_in":
                raise DesignError(f"{pin!r} is a hidden power pin; KiCad connects it to the net {pin.name!r} by name")

            raise DesignError(f"{pin!r} is hidden and has no visible pin at its place; it cannot be wired")

    def allow(self, code: str, *pins, reason: str) -> None:
        """Accept an ERC violation of rule ``code`` (KiCad's settings key,
        e.g. ``"pin_to_pin"``) that concerns ``pins`` and no other pin of
        this sheet, because the datasheet wires it so; ``reason`` says why.
        :meth:`save` records each matching violation, in every sheet
        instance, as an exclusion in the root's ``.kicad_pro`` with the
        reason as its comment, so KiCad's ERC and KiGen's agree; an
        allowance that matches nothing makes :meth:`verify` fail."""
        if not reason or not reason.strip():
            raise DesignError("allow() needs a reason")

        resolved = tuple(self._pins(pins))

        if not resolved:
            raise DesignError("allow() needs the pins the violation concerns")

        self.allowances.append(Allowance(code, resolved, reason.strip()))

    def no_connect(self, *pins) -> None:
        """Mark pins as intentionally unconnected."""
        for pin in self._pins(pins):
            if isinstance(pin, SheetPin):
                raise DesignError(f"{pin!r}: a sheet pin cannot be marked no-connect; leave the port out of the sheet")

            stack = pin.part.stack(pin)
            self._check_drawable(pin, stack)

            for member in stack:
                if self._net_of.get((id(member.part), member.number)) is not None:
                    raise DesignError(f"{member!r} is connected; it cannot be marked no-connect")

            for member in stack:
                if not any(nc.part is member.part and nc.number == member.number for nc in self.no_connects):
                    self.no_connects.append(member)

    def power_flag(self, net: str) -> None:
        """Add a ``PWR_FLAG`` on a net: it tells ERC the net is driven (e.g.
        by a connector outside the schematic, or through a filter or fuse,
        which ERC does not see through).  On a signal net the flag is joined
        to it by a label."""
        self._check_net_name(net)

        if net in self.power_flags:
            raise DesignError(f"{net!r} already has a PWR_FLAG")

        self.libraries.symbol("power:PWR_FLAG")
        self.power_flags.append(net)

    # -- layout ------------------------------------------------------------

    def _connected_pins(self, part: Part) -> list[tuple[Pin, str]]:
        return [(pin, net) for net, pins in self.nets.items() for pin in pins if pin.part is part]

    def _extent(self, part: Part | SheetBlock, anchor: Point = (0, 0)) -> tuple[int, int, int, int]:
        """Bounding box of a placed part, its pins and their stubs and labels
        (IU, absolute for ``anchor``)."""
        if isinstance(part, SheetBlock):
            return self._block_extent(part, anchor)

        points: list[Point] = []
        transform = part.transform

        def add(x_mm: float, y_mm: float) -> None:
            dx, dy = transform.apply(*library_point(x_mm, y_mm))
            points.append((anchor[0] + dx, anchor[1] + dy))

        def visit(node: ListNode, include: bool) -> None:
            for item in node.items:
                head = _head(item)

                if head == "symbol":
                    unit, style = _unit_suffix(item.items[1].value)
                    visit(item, (unit in (0, part.unit)) and style in (0, 1))
                elif not include:
                    continue
                elif head in ("xy", "start", "end", "mid", "center") and len(item.items) >= 3:
                    add(float(item.items[1].value), float(item.items[2].value))
                elif head in ("rectangle", "polyline", "arc", "circle", "bezier", "pts", "text_box"):
                    visit(item, True)

                    if head == "circle":
                        centre = _children(item, "center")
                        radius = _children(item, "radius")

                        if centre and radius:
                            cx, cy = float(centre[0].items[1].value), float(centre[0].items[2].value)
                            r = float(radius[0].items[1].value)
                            add(cx - r, cy - r)
                            add(cx + r, cy + r)

        visit(part.symbol.node, True)

        # The visible Reference and Value text (see _field_layout).  A
        # reference may be renumbered across sheet instances: allow two
        # more digits.
        texts = {"Reference": part.reference + "00", "Value": part.value}

        for name, (fx, fy, angle, justify, hidden) in _field_layout(part, texts).items():
            if hidden or name not in texts:
                continue

            dx, dy = transform.apply(*library_point(fx, fy))
            cx, cy = anchor[0] + dx, anchor[1] + dy
            low, high = _text_span(texts[name], justify)
            half = to_iu(1.27)

            if angle in (90, 270):
                # Vertical text runs upwards (y decreases) from its anchor.
                points += [(cx - half, cy - high), (cx + half, cy - low)]
            else:
                points += [(cx + low, cy - half), (cx + high, cy + half)]

        nets = dict((id(pin.library_pin), net) for pin, net in self._connected_pins(part))

        for pin in part.pins:
            if pin.library_pin.hidden:
                continue

            px, py = transform.apply(*pin.library_pin.position)
            x, y = anchor[0] + px, anchor[1] + py
            points.append((x, y))
            ox, oy = pin.outward
            net = nets.get(id(pin.library_pin))
            reach = STUB + (_text_length(net) if net else 0)

            if net in self.power_nets:
                reach += POWER_VALUE_OFFSET  # the symbol between the stub and its value

            points.append((x + ox * reach, y + oy * reach))

        if not points:
            points = [anchor]

        xs = [x for x, _ in points]
        ys = [y for _, y in points]
        return min(xs), min(ys), max(xs), max(ys)

    def _block_extent(self, block: SheetBlock, anchor: Point) -> tuple[int, int, int, int]:
        nets = {pin.number: net for net, pins in self.nets.items() for pin in pins if pin.part is block}
        reach = {-1: 0, 1: 0}

        for pin in block.pins:
            net = nets.get(pin.number)

            if net is not None:
                # Stub, label and the label's flag shape.
                extra = STUB + _text_length(net) + to_iu(2.54)
                reach[pin.side] = max(reach[pin.side], extra)

        text = to_iu(2.54)  # sheet name above, file name below
        x, y = anchor
        return x - reach[-1], y - text, x + block.width + reach[1], y + block.height + text

    @property
    def _items(self) -> list[Part | SheetBlock]:
        return [*self.parts, *self.blocks]

    def _layout(self) -> None:
        """Place the parts and sheets that have no position: in rows, left to
        right, keeping clear of each other and of the title block."""
        pending = [item for item in self._items if item.at is None]
        paper = self.paper or "A4"

        for candidate in ([paper] if self.paper else list(PAPERS)):
            width, height = (to_iu(size) for size in PAPERS[candidate])
            placed = self._try_layout(pending, width, height)

            if placed is not None:
                paper = candidate
                break
        else:
            raise DesignError(
                f"the parts do not fit on {self.paper or 'an A0 sheet'}; give a larger paper or split the design"
            )

        for part, anchor in placed.items():
            part.at = anchor

        self._chosen_paper = paper

    def _try_layout(self, pending: list, width: int, height: int) -> dict | None:
        occupied = [self._extent(item, item.at) for item in self._items if item.at is not None]

        # The PWR_FLAGs go along the top margin (see _render_flag).
        for count, net in enumerate(self.power_flags, 1):
            x, top = _flag_spot(count)
            below = to_iu(7.62) if net in self.power_nets else _text_length(net) + to_iu(2.54)
            occupied.append((x - to_iu(5.08), top - to_iu(7.62), x + to_iu(5.08), top + STUB + below))

        for box in occupied:
            if box[2] > width - _MARGIN or box[3] > height - _MARGIN:
                return None

        gap = to_iu(5.08)
        x, y = _MARGIN, _MARGIN
        # The lowest edge of the current row, as placed (snapping can move
        # a part down by up to one grid step).
        row_bottom = _MARGIN - gap
        result: dict = {}

        for part in pending:
            box = self._extent(part)
            w, h = box[2] - box[0], box[3] - box[1]

            if id(part) in self._row_starts and x > _MARGIN:
                x, y = _MARGIN, row_bottom + gap

            while True:
                if x + w > width - _MARGIN:
                    x, y = _MARGIN, row_bottom + gap

                if y + h > height - _MARGIN - _TITLE_BLOCK_HEIGHT:
                    return None

                anchor = (_snap(x - box[0]), _snap(y - box[1]))
                placed_box = (box[0] + anchor[0], box[1] + anchor[1], box[2] + anchor[0], box[3] + anchor[1])

                if not any(_overlap(placed_box, other, gap) for other in occupied):
                    break

                x += to_iu(2.54)

            result[part] = anchor
            occupied.append(placed_box)
            x = placed_box[2] + gap
            row_bottom = max(row_bottom, placed_box[3])

        return result

    # -- hierarchy ---------------------------------------------------------

    @property
    def file_name(self) -> str:
        """The file this design is saved to when it is a sub-sheet."""
        stem = re.sub(r"[^A-Za-z0-9_.+-]+", "_", self.name).strip("_") or "sheet"
        return f"{stem}.kicad_sch"

    def _hierarchy(self) -> list[tuple[Schematic, _Instance]]:
        """Every sheet instance, depth first from this (root) design, with
        KiCad's KIID paths, human sheet paths and page numbers; parts get
        references that are unique across the whole hierarchy (the first
        instance keeps the references given, later ones are renumbered)."""
        if self.used_by:
            raise DesignError(f"{self.name} is a sub-sheet; save and verify its root design")

        order: list[tuple[Schematic, _Instance]] = []

        def walk(design: Schematic, path: str, human: str) -> None:
            instance = _Instance(path, human, len(order) + 1, {})
            order.append((design, instance))

            for block in design.blocks:
                walk(block.child, f"{path}/{block.uuid}", f"{human}{block.name}/")

        walk(self, f"/{self.file_uuid}", "/")

        files: dict[str, Schematic] = {}

        for design, _ in order[1:]:
            other = files.setdefault(design.file_name, design)

            if other is not design:
                raise DesignError(f"sheets {other.name!r} and {design.name!r} would both be saved as {design.file_name}")

        # Reserve each given reference for its first instance, then renumber.
        owner: dict[str, tuple[str, str]] = {}

        for design, instance in order:
            for part in design.parts:
                owner.setdefault(part.reference, (instance.path, part.reference))

        used = set(owner)

        for design, instance in order:
            renamed: dict[str, str] = {}

            for part in design.parts:
                if owner[part.reference] == (instance.path, part.reference):
                    final = part.reference
                elif part.reference in renamed:
                    final = renamed[part.reference]
                else:
                    prefix = re.sub(r"\d+$", "", part.reference)
                    number = 1

                    while f"{prefix}{number}" in used:
                        number += 1

                    final = f"{prefix}{number}"
                    used.add(final)

                renamed[part.reference] = final
                instance.references[id(part)] = final

        return order

    # -- rendering ---------------------------------------------------------

    def _terminals(self) -> list[_Terminal]:
        terminals: list[_Terminal] = []
        drawn: set[tuple[int, Point]] = set()

        for net, pins in self.nets.items():
            for pin in pins:
                # One stub per place: stacked and hidden pins share it.
                if pin.library_pin.hidden or (id(pin.part), pin.point) in drawn:
                    continue

                drawn.add((id(pin.part), pin.point))
                ox, oy = pin.outward
                px, py = pin.point
                end = (px + ox * STUB, py + oy * STUB)
                terminal = _Terminal(net, end, (ox, oy), self._drawn_uuid())

                if net in self.power_nets:
                    terminal.kind = "power"
                    terminal.power = self.libraries.symbol(self.power_nets[net])
                    terminal.power_uuid = self._drawn_uuid()
                elif net in self.ports:
                    terminal.kind = "hierarchical_label"
                    terminal.shape = self.ports[net]
                elif net in self.global_nets:
                    terminal.kind = "global_label"

                terminals.append(terminal)

        return terminals

    def render(self) -> str:
        """The root sheet's text (see :meth:`render_all` for sub-sheets)."""
        return self.render_all()[f"{self.name}.kicad_sch"]

    def render_all(self, root_file: str | None = None) -> dict[str, str]:
        """Every file of the design: the root (named ``root_file``, default
        ``<name>.kicad_sch``) and one file per sub-sheet design."""
        order = self._hierarchy()
        instances: dict[int, list[_Instance]] = {}
        designs: list[Schematic] = []

        for design, instance in order:
            if id(design) not in instances:
                designs.append(design)

            instances.setdefault(id(design), []).append(instance)

        pages = {instance.path: instance.page for _, instance in order}
        counters = {"#PWR": 0, "#FLG": 0}

        def next_reference(prefix: str) -> str:
            counters[prefix] += 1
            return f"{prefix}{counters[prefix]:03d}"

        files = {}

        for design in designs:
            name = (root_file or f"{self.name}.kicad_sch") if design is self else design.file_name
            files[name] = design._render_file(instances[id(design)], pages, next_reference, self.name, design is self)

        return files

    def _render_file(self, instances: list[_Instance], pages: dict[str, int], next_reference, project: str, root: bool) -> str:
        for port, shape in self.ports.items():
            if port not in self.nets:
                raise DesignError(f"port {port!r} of sheet {self.name} is not connected to anything inside it")

        for net in self.power_flags:
            if net not in self.nets and net not in self.power_nets:
                raise DesignError(f"power_flag({net!r}) on {self.name}: no pin is on that net")

        if any(item.at is None for item in self._items):
            self._layout()

        self._render_counter = 0
        self._pin_uuids = {}
        self._project = project
        self._instances_now = instances
        self._symbol_reference = next_reference

        paper = self.paper or getattr(self, "_chosen_paper", "A4")
        terminals = self._terminals()
        lib_ids = {part.lib_id: part.symbol for part in self.parts}

        for terminal in terminals:
            if terminal.power is not None:
                lib_ids.setdefault(terminal.power.lib_id, terminal.power)

        flag_symbol = self.libraries.symbol("power:PWR_FLAG") if self.power_flags else None

        if flag_symbol is not None:
            lib_ids.setdefault(flag_symbol.lib_id, flag_symbol)

        lines = [
            "(kicad_sch",
            f"\t(version {KICAD_SCH_VERSION})",
            '\t(generator "kigen")',
            '\t(generator_version "9.0")',
            f"\t(uuid {_q(self.file_uuid)})",
            f"\t(paper {_q(paper)})",
            f"\t(title_block (title {_q(self.title)}))",
            "\t(lib_symbols",
        ]

        for lib_id in sorted(lib_ids):
            lines.append("\t\t" + dumps(lib_ids[lib_id].node).rstrip("\n").replace("\n", "\n\t\t"))

        lines.append("\t)")

        for terminal in terminals:
            lines.append(self._render_terminal(terminal))

        flag_count = 0

        for net in self.power_flags:
            flag_count += 1
            lines.extend(self._render_flag(net, flag_count))

        marked: set[Point] = set()

        for pin in self.no_connects:
            x, y = pin.point

            if (x, y) in marked:
                continue

            marked.add((x, y))
            lines.append(f"\t(no_connect (at {_fmt(x)} {_fmt(y)}) (uuid {_q(self._drawn_uuid())}))")

        for part in self.parts:
            lines.append(self._render_part(part))

        for block in self.blocks:
            lines.append(self._render_block(block, pages))

        if root:
            lines.append('\t(sheet_instances (path "/" (page "1")))')

        lines.append("\t(embedded_fonts no)")
        lines.append(")")
        return "\n".join(lines) + "\n"

    def _instances_text(self, references: list[str], unit: int) -> str:
        paths = " ".join(
            f"(path {_q(instance.path)} (reference {_q(reference)}) (unit {unit}))"
            for instance, reference in zip(self._instances_now, references)
        )
        return f"(instances (project {_q(self._project)} {paths}))"

    def _render_terminal(self, terminal: _Terminal) -> str:
        x, y = terminal.point
        pin_x, pin_y = x - terminal.direction[0] * STUB, y - terminal.direction[1] * STUB
        wire = (
            f"\t(wire (pts (xy {_fmt(pin_x)} {_fmt(pin_y)}) (xy {_fmt(x)} {_fmt(y)})) "
            f"(stroke (width 0) (type default)) (uuid {_q(terminal.uuid)}))"
        )

        if terminal.power is not None:
            references = [self._symbol_reference("#PWR") for _ in self._instances_now]
            return wire + "\n" + self._render_power(
                terminal.power, terminal.net, references, terminal.power_uuid, (x, y), terminal.direction
            )

        angle = {(1, 0): 0, (0, -1): 90, (-1, 0): 180, (0, 1): 270}[terminal.direction]
        justify = "left" if angle in (0, 90) else "right"

        if terminal.kind == "label":
            return wire + "\n" + (
                f"\t(label {_q(terminal.net)} (at {_fmt(x)} {_fmt(y)} {angle}) "
                f"(effects (font (size 1.27 1.27)) (justify {justify} bottom)) (uuid {_q(self._drawn_uuid())}))"
            )

        # Hierarchical and global labels: the flag shape points at the pin.
        return wire + "\n" + (
            f"\t({terminal.kind} {_q(terminal.net)} (shape {terminal.shape}) (at {_fmt(x)} {_fmt(y)} {angle}) "
            f"(effects (font (size 1.27 1.27)) (justify {justify})) (uuid {_q(self._drawn_uuid())}))"
        )

    def _render_power(
        self, symbol: CachedSymbol, value: str, references: list[str], uuid: str, point: Point, direction: Point
    ) -> str:
        """A power symbol whose pin is at ``point`` and whose body points
        along ``direction``."""
        pin = symbol.model.pins[0]
        rotation = 0

        for candidate in (0, 90, 180, 270):
            transform = symbol_transform(candidate)
            body = _outward(pin, transform)

            if (-body[0], -body[1]) == direction:
                rotation = candidate
                break

        dx, dy = symbol_transform(rotation).apply(*pin.position)
        x, y = point[0] - dx, point[1] - dy
        return (
            f"\t(symbol (lib_id {_q(symbol.lib_id)}) (at {_fmt(x)} {_fmt(y)} {rotation}) (unit 1) "
            f"(exclude_from_sim no) (in_bom yes) (on_board yes) (dnp no) (uuid {_q(uuid)}) "
            f"(property \"Reference\" {_q(references[0])} (at {_fmt(x)} {_fmt(y)} 0) "
            f"(effects (font (size 1.27 1.27)) (hide yes))) "
            f"(property \"Value\" {_q(value)} (at {_fmt(x + direction[0] * POWER_VALUE_OFFSET)} "
            f"{_fmt(y + direction[1] * POWER_VALUE_OFFSET)} 90) (effects (font (size 1.27 1.27)) "
            f"(justify {_value_justify(rotation, direction)}))) "
            f"(property \"Footprint\" \"\" (at {_fmt(x)} {_fmt(y)} 0) (effects (font (size 1.27 1.27)) (hide yes))) "
            f"(property \"Datasheet\" \"\" (at {_fmt(x)} {_fmt(y)} 0) (effects (font (size 1.27 1.27)) (hide yes))) "
            f"(pin {_q(pin.number)} (uuid {_q(self._drawn_uuid())})) "
            f"{self._instances_text(references, 1)})"
        )

    def _render_flag(self, net: str, count: int) -> list[str]:
        """A PWR_FLAG joined by a wire to a power symbol of ``net``, placed
        in a free spot along the top margin."""
        flag = self.libraries.symbol("power:PWR_FLAG")
        x, top = _flag_spot(count)
        bottom = top + STUB
        flags = [self._symbol_reference("#FLG") for _ in self._instances_now]

        if net not in self.power_nets:
            terminal = _Terminal(net, (x, bottom), (0, 1), self._drawn_uuid())

            if net in self.ports:
                terminal.kind, terminal.shape = "hierarchical_label", self.ports[net]
            elif net in self.global_nets:
                terminal.kind = "global_label"

            return [
                self._render_terminal(terminal),
                self._render_power(flag, "PWR_FLAG", flags, self._drawn_uuid(), (x, top), (0, -1)),
            ]

        power = self.libraries.symbol(self.power_nets[net])
        wire = (
            f"\t(wire (pts (xy {_fmt(x)} {_fmt(top)}) (xy {_fmt(x)} {_fmt(bottom)})) "
            f"(stroke (width 0) (type default)) (uuid {_q(self._drawn_uuid())}))"
        )
        powers = [self._symbol_reference("#PWR") for _ in self._instances_now]
        return [
            wire,
            self._render_power(flag, "PWR_FLAG", flags, self._drawn_uuid(), (x, top), (0, -1)),
            self._render_power(power, net, powers, self._drawn_uuid(), (x, bottom), (0, 1)),
        ]

    def _render_part(self, part: Part) -> str:
        x, y = part.anchor
        transform = part.transform
        properties = part.symbol.model.properties
        references = [instance.references[id(part)] for instance in self._instances_now]
        values = {
            "Reference": references[0],
            "Value": part.value,
            "Footprint": part.footprint,
            "Datasheet": properties.get("Datasheet", ""),
            "Description": properties.get("Description", ""),
        }
        values.update(part.fields)
        property_text = []

        layout = _field_layout(part, values)

        for name, value in values.items():
            fx, fy, angle, justify, hidden = layout.get(name, (0.0, 0.0, 0, (), True))
            hidden = hidden or name not in ("Reference", "Value")
            justify_text = f" (justify {' '.join(justify)})" if justify else ""
            dx, dy = transform.apply(*library_point(fx, fy))
            property_text.append(
                f"(property {_q(name)} {_q(value)} (at {_fmt(x + dx)} {_fmt(y + dy)} {angle}) "
                f"(effects (font (size 1.27 1.27)){justify_text}{' (hide yes)' if hidden else ''}))"
            )

        pin_uuids = [self._drawn_uuid() for _ in part.pins]

        for pin, kiid in zip(part.pins, pin_uuids):
            self._pin_uuids[kiid] = (id(part), pin.number)

        pin_text = " ".join(
            f"(pin {_q(pin.number)}"
            + (f" (alternate {_q(part.alternates[pin.number])})" if pin.number in part.alternates else "")
            + f" (uuid {_q(kiid)}))"
            for pin, kiid in zip(part.pins, pin_uuids)
        )
        mirror = f" (mirror {part.mirror})" if part.mirror else ""
        return (
            f"\t(symbol (lib_id {_q(part.lib_id)}) (at {_fmt(x)} {_fmt(y)} {part.rotation}){mirror} "
            f"(unit {part.unit}) (exclude_from_sim no) (in_bom {'yes' if part.in_bom else 'no'}) "
            f"(on_board {'yes' if part.on_board else 'no'}) (dnp {'yes' if part.dnp else 'no'}) "
            f"(uuid {_q(part.uuid)}) {' '.join(property_text)} {pin_text} "
            f"{self._instances_text(references, part.unit)})"
        )

    def _render_block(self, block: SheetBlock, pages: dict[str, int]) -> str:
        x, y = block.anchor
        width, height = block.width, block.height
        pin_text = " ".join(
            f"(pin {_q(pin.number)} {pin.library_pin.shape} (at {_fmt(pin.point[0])} {_fmt(pin.point[1])} "
            f"{180 if pin.side < 0 else 0}) (uuid {_q(self._drawn_uuid())}) "
            f"(effects (font (size 1.27 1.27)) (justify {'left' if pin.side < 0 else 'right'})))"
            for pin in block.pins
        )
        paths = " ".join(
            f"(path {_q(instance.path)} (page {_q(str(pages[f'{instance.path}/{block.uuid}']))}))"
            for instance in self._instances_now
        )
        return (
            f"\t(sheet (at {_fmt(x)} {_fmt(y)}) (size {_fmt(width)} {_fmt(height)}) "
            f"(exclude_from_sim no) (in_bom yes) (on_board yes) (dnp no) (fields_autoplaced yes) "
            f"(stroke (width 0.1524) (type solid)) (fill (color 0 0 0 0.0000)) (uuid {_q(block.uuid)}) "
            f"(property \"Sheetname\" {_q(block.name)} (at {_fmt(x)} {_fmt(y - to_iu(0.7116))} 0) "
            f"(effects (font (size 1.27 1.27)) (justify left bottom))) "
            f"(property \"Sheetfile\" {_q(block.child.file_name)} (at {_fmt(x)} {_fmt(y + height + to_iu(0.5884))} 0) "
            f"(effects (font (size 1.27 1.27)) (justify left top))) "
            f"{pin_text} (instances (project {_q(self._project)} {paths})))"
        )

    def save(self, path: str | Path, *, project: bool = False) -> Path:
        """Write the schematic and its sub-sheets (deterministic: the same
        design gives the same bytes); sub-sheets go next to ``path``, one
        file per sheet design.  With ``project``, also write a minimal
        ``.kicad_pro`` next to it, unless one exists, so KiCad opens it as a
        project."""
        path = Path(path)
        files = self.render_all(path.name)
        path.parent.mkdir(parents=True, exist_ok=True)

        for name, text in files.items():
            (path.parent / name).write_text(text, encoding="utf-8")

        project_file = path.with_suffix(".kicad_pro")
        designs = {id(design): design for design, _ in self._hierarchy()}.values()
        allowances = any(design.allowances for design in designs)

        if (project or allowances) and not project_file.exists():
            project_file.write_text(
                json.dumps({"meta": {"filename": project_file.name, "version": 1}}, indent=2) + "\n",
                encoding="utf-8",
            )

        self._path = path

        if allowances:
            self._write_allowances(project_file, designs)
        elif project_file.exists():
            _drop_kigen_exclusions(project_file)

        return path

    def _write_allowances(self, project_file: Path, designs) -> None:
        """Match every allow() of the hierarchy against KiGen's ERC of the
        saved files and store the matches as the project's ERC exclusions
        (replacing those KiGen wrote before; others are kept)."""
        from kigen.connectivity import analyze_connectivity
        from kigen.erc import ErcSettings, run_erc

        data = json.loads(project_file.read_text(encoding="utf-8"))
        erc = data.setdefault("erc", {})
        kept = [entry for entry in erc.get("erc_exclusions") or [] if not _is_kigen_exclusion(entry)]
        settings = ErcSettings.from_project(project_file)
        settings.exclusions = {}
        report = run_erc(analyze_connectivity(self._path), settings)
        owner = {}

        for design in designs:
            for kiid, pin in design._pin_uuids.items():
                owner[kiid] = (design, pin)

        entries = []

        for design in designs:
            design._unmatched_allowances = []

            for allowance in design.allowances:
                wanted = {(id(pin.part), pin.number) for pin in allowance.pins}
                matched = False

                for violation in report.violations:
                    if violation.code != allowance.code:
                        continue

                    mine = {owner[item.uuid][1] for item in violation.items
                            if item.uuid in owner and owner[item.uuid][0] is design}

                    if mine and mine <= wanted:
                        entries.append([violation.exclusion_key, f"KiGen: {allowance.reason}"])
                        matched = True

                if not matched:
                    names = ", ".join(repr(pin) for pin in allowance.pins)
                    design._unmatched_allowances.append(f"{design.name}: {allowance.code} on {names}")

        erc["erc_exclusions"] = kept + sorted(entries)
        project_file.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    # -- verification ------------------------------------------------------

    def unassigned_pins(self) -> list[Pin | SheetPin]:
        """Visible pins and sheet pins of this sheet that are neither on a
        net nor marked no-connect."""
        assigned = {(id(pin.part), pin.number) for pins in self.nets.values() for pin in pins}
        assigned |= {(id(pin.part), pin.number) for pin in self.no_connects}
        return [
            pin
            for item in self._items
            for pin in item.pins
            if not pin.library_pin.hidden
            and pin.library_pin.electrical_type != "no_connect"
            and (id(item), pin.number) not in assigned
        ]

    def _intended_nets(self, order: list[tuple[Schematic, _Instance]]):
        """Join the nets of all sheet instances as the design means them:
        through sheet pins, and by name for power and global nets.  Returns
        groups of ``(pins as (reference, number), expected KiCad name, label)``."""
        parent: dict = {}

        def find(key):
            while parent.setdefault(key, key) != key:
                parent[key] = parent[parent[key]]
                key = parent[key]

            return key

        def union(a, b):
            parent[find(a)] = find(b)

        by_path = {instance.path: (design, instance) for design, instance in order}
        depth = {instance.path: instance.human.count("/") for _, instance in order}

        for design, instance in order:
            for net, pins in design.nets.items():
                key = (instance.path, net)
                find(key)

                if net in design.power_nets or net in design.global_nets:
                    union(key, ("global", net))

                for pin in pins:
                    if isinstance(pin, SheetPin):
                        union(key, (f"{instance.path}/{pin.part.uuid}", pin.number))

        groups: dict = {}

        for key in list(parent):
            if key[0] != "global" and key[0] in by_path:
                groups.setdefault(find(key), []).append(key)

        result = []

        for members in groups.values():
            pins: list[tuple[str, str]] = []
            names = set()

            for path, net in members:
                design, instance = by_path[path]

                if net in design.power_nets or net in design.global_nets:
                    names.add(net)

                for pin in design.nets[net]:
                    if isinstance(pin, Pin):
                        pins.append((instance.references[id(pin.part)], pin.number))

            shallowest = min(members, key=lambda member: (depth[member[0]], member[0], member[1]))
            human = by_path[shallowest[0]][1].human
            # Nets of the root sheet are named as given; others by sheet path.
            label = shallowest[1] if human == "/" else human + shallowest[1]

            if len(names) == 1:
                expected = names.pop()
            elif names:
                expected = None
                label = "+".join(sorted(names))
            else:
                expected = human + shallowest[1]

            result.append((pins, expected, label))

        return sorted(result, key=lambda group: group[2])

    def verify(self, *, strict: bool = True, erc: bool = True, kicad: bool = False, cli: str | None = None) -> Verification:
        """Read the saved files back and prove that KiCad sees the intended
        nets: each intended net's pins, and no other visible pin, on one net
        of the expected name, across every sheet instance.  ``strict`` also
        requires every visible pin and sheet pin to be connected or marked
        no-connect; ``erc`` runs KiGen's ERC (errors fail the check);
        ``kicad`` also compares kicad-cli's netlist."""
        from kigen.connectivity import analyze_connectivity
        from kigen.erc import run_erc

        if self._path is None:
            raise DesignError("save() the schematic before verify()")

        order = self._hierarchy()
        result = analyze_connectivity(self._path)
        verification = Verification(self._path)
        net_of_pin: dict[tuple[str, str], str] = {}
        hidden_pins: dict[str, list[str]] = {}
        implicit: set[tuple[str, str]] = set()

        for net in result.nets:
            for pin in net.pins:
                if (pin.reference or "").startswith("#"):
                    continue

                key = (pin.reference, pin.library_pin.number)
                net_of_pin[key] = net.name

                # Hidden power inputs join the net named after them.
                if pin.library_pin.hidden and pin.library_pin.electrical_type == "power_in":
                    hidden_pins.setdefault(net.name, []).append(f"{pin.reference}.{pin.shown_number}")
                    implicit.add(key)

        verification.implicit_connections = hidden_pins
        groups = self._intended_nets(order)
        intended_of_pin = {pin: label for pins, _, label in groups for pin in pins}

        for pins, expected_name, label in groups:
            if expected_name is None:
                verification.net_problems[label] = "joins differently named power or global nets"
                continue

            if not pins:
                continue  # sheet pins only: nothing for KiCad to list

            found = {net_of_pin.get(pin) for pin in pins}

            if len(found) != 1 or None in found:
                verification.net_problems[label] = f"its pins are on different nets in the file: {sorted(map(str, found))}"
                continue

            actual = found.pop()

            if actual != expected_name:
                verification.net_problems[label] = f"KiCad names it {actual!r}, expected {expected_name!r}"

            strangers = sorted(
                f"{reference}.{number}"
                for (reference, number), name in net_of_pin.items()
                if name == actual
                and intended_of_pin.get((reference, number)) != label
                and (reference, number) not in implicit
            )

            if strangers:
                verification.net_problems[label] = f"also connects {', '.join(strangers)}"

        if strict:
            reported: set[int] = set()

            for design, instance in order:
                if id(design) in reported:
                    continue  # report each sheet design once

                reported.add(id(design))

                for pin in design.unassigned_pins():
                    if isinstance(pin, SheetPin):
                        verification.unassigned_pins.append(f"{instance.human}{pin.part.name}: port {pin.number}")
                    else:
                        reference = instance.references[id(pin.part)]
                        label = f" {pin.name}" if pin.name and pin.name != pin.number else ""
                        verification.unassigned_pins.append(f"<Pin {reference}.{pin.number}{label}>")

        if erc:
            report = run_erc(result)
            verification.erc_errors = [str(violation) for violation in report.errors()]
            verification.erc_warnings = [str(violation) for violation in report.warnings()]
            verification.erc_allowed = [f"{violation} [{violation.comment}]" for violation in report.excluded]

        for design in {id(design): design for design, _ in order}.values():
            verification.unmatched_allowances += design._unmatched_allowances

        if kicad:
            from kigen.kicad_cli import export_netlist, find_kicad_cli
            from kigen.netlist import compare_with_kicad

            cli = cli or find_kicad_cli()

            if cli is None:
                raise DesignError("kicad-cli not found (set KIGEN_KICAD_CLI)")

            netlist = export_netlist(self._path, self._path.with_suffix(".net"), cli=cli)
            comparison = compare_with_kicad(self._path, netlist)
            verification.kicad_checked = True
            verification.kicad_netlist_differences = [str(difference) for difference in comparison.differences]

        return verification


def _flag_spot(count: int) -> Point:
    """Where the ``count``-th PWR_FLAG's pin goes: along the top margin."""
    return _MARGIN + to_iu(15.24) * (count - 1), _MARGIN


def _value_justify(rotation: int, direction: Point) -> str:
    """Justification of a power symbol's value so that the text runs away
    from the pin.  The field (angle 90) turns with the symbol: ``left`` runs
    along local (0, -1) and ``right`` along (0, 1), rotated as the symbol is
    (KiCad keeps text readable without changing the side it is on)."""
    return "left" if symbol_transform(rotation).apply(0, -1) == direction else "right"


def _unit_suffix(name: str) -> tuple[int, int]:
    parts = name.rsplit("_", 2)

    try:
        return int(parts[1]), int(parts[2])
    except (IndexError, ValueError):
        return 0, 0


def _text_span(text: str, justify) -> tuple[int, int]:
    """The run of a 1.27 mm text along its direction, relative to its
    anchor, for KiCad's horizontal justification."""
    length = _text_length(text)

    if "left" in justify:
        return 0, length

    if "right" in justify:
        return -length, 0

    return -length // 2, length - length // 2


def _field_layout(part, texts: dict[str, str]) -> dict:
    """Name -> (x, y, angle, justify words, hidden) of each library field, in
    library coordinates.  The library places Reference and Value for its
    own short value; a longer value on the same line as the Reference is
    moved right until the two texts no longer overlap."""
    layout = {}

    for prop in _children(part.symbol.node, "property"):
        name = prop.items[1].value
        fx, fy, angle = 0.0, 0.0, 0
        at = _children(prop, "at")

        if at:
            fx, fy = float(at[0].items[1].value), float(at[0].items[2].value)
            angle = int(float(at[0].items[3].value)) if len(at[0].items) > 3 else 0

        effects = _children(prop, "effects")
        hidden = bool(effects and any(_head(item) == "hide" for item in effects[0].items))
        justify: tuple[str, ...] = ()

        for node in _children(effects[0], "justify") if effects else []:
            justify += tuple(item.value for item in node.items[1:] if isinstance(item, Atom))

        layout[name] = (fx, fy, angle, justify, hidden)

    reference, value = layout.get("Reference"), layout.get("Value")

    if (
        reference and value and not reference[4] and not value[4]
        and reference[2] == value[2] == 0 and reference[1] == value[1]
        and part.rotation == 0 and not part.mirror
    ):
        ref_low, ref_high = _text_span(texts.get("Reference", ""), reference[3])
        val_low, val_high = _text_span(texts.get("Value", ""), value[3])
        ref_box = (to_iu(reference[0]) + ref_low, to_iu(reference[0]) + ref_high)
        val_box = (to_iu(value[0]) + val_low, to_iu(value[0]) + val_high)
        gap = to_iu(1.27)

        if val_box[0] < ref_box[1] + gap and ref_box[0] < val_box[1] + gap and to_iu(value[0]) >= to_iu(reference[0]):
            shift = ref_box[1] + gap - val_box[0]
            layout["Value"] = (value[0] + shift / to_iu(1), *value[1:])

    return layout


def _text_length(text: str) -> int:
    """Rough width of a 1.27 mm label (KiCad's stroke font is about 0.8 em
    per character), plus the label's margin."""
    return to_iu(1.27 * 0.8 * len(text) + 1.27)


def _overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int], gap: int) -> bool:
    return not (a[2] + gap <= b[0] or b[2] + gap <= a[0] or a[3] + gap <= b[1] or b[3] + gap <= a[1])
