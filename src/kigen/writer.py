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


@dataclass
class _Terminal:
    """What a stub ends in: a label (signal nets) or a power symbol."""

    net: str
    point: Point
    direction: Point
    uuid: str
    power: CachedSymbol | None = None
    power_reference: str = ""
    power_uuid: str = ""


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

    @property
    def ok(self) -> bool:
        return not (self.net_problems or self.unassigned_pins or self.erc_errors or self.kicad_netlist_differences)

    def problems(self) -> list[str]:
        lines = [f"net {net}: {problem}" for net, problem in self.net_problems.items()]
        lines += [f"pin not connected and not marked no-connect: {pin}" for pin in self.unassigned_pins]
        lines += [f"ERC error: {error}" for error in self.erc_errors]
        lines += [f"kicad-cli netlist: {difference}" for difference in self.kicad_netlist_differences]
        return lines

    def raise_for_problems(self) -> Verification:
        if not self.ok:
            raise DesignError(f"{self.path} does not verify:\n  " + "\n  ".join(self.problems()))

        return self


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
        self.power_flags: list[str] = []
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
    ) -> Part:
        """Place one unit of a library symbol.  ``at`` is in mm (the symbol
        anchor, which should be on the 1.27 mm grid); without it the part is
        positioned by :meth:`save`.  ``reference`` defaults to the library's
        prefix and the next free number."""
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
        )
        self.parts.append(part)
        return part

    def _pins(self, items) -> list[Pin]:
        pins: list[Pin] = []

        for item in items:
            if isinstance(item, Pin):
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

    def power_net(self, net: str, symbol: str | None = None) -> None:
        """Draw ``net`` with power symbols (a global net named ``net``).  The
        symbol defaults to ``power:<net>`` when the library has it, else
        ``power:GND`` for ground-like names and ``power:VCC`` otherwise, with
        its value set to ``net`` (KiCad names power nets after the value)."""
        self._check_net_name(net)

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

    def no_connect(self, *pins) -> None:
        """Mark pins as intentionally unconnected."""
        for pin in self._pins(pins):
            stack = pin.part.stack(pin)
            self._check_drawable(pin, stack)

            for member in stack:
                if self._net_of.get((id(member.part), member.number)) is not None:
                    raise DesignError(f"{member!r} is connected; it cannot be marked no-connect")

            for member in stack:
                if not any(nc.part is member.part and nc.number == member.number for nc in self.no_connects):
                    self.no_connects.append(member)

    def power_flag(self, net: str) -> None:
        """Add a ``PWR_FLAG`` on a power net: it tells ERC the net is driven
        (e.g. by a connector or a regulator outside the schematic)."""
        if net not in self.power_nets:
            raise DesignError(f"power_flag({net!r}): declare the net with power_net() first")

        self.libraries.symbol("power:PWR_FLAG")
        self.power_flags.append(net)

    # -- layout ------------------------------------------------------------

    def _connected_pins(self, part: Part) -> list[tuple[Pin, str]]:
        return [(pin, net) for net, pins in self.nets.items() for pin in pins if pin.part is part]

    def _extent(self, part: Part, anchor: Point = (0, 0)) -> tuple[int, int, int, int]:
        """Bounding box of a placed part, its pins and their stubs and labels
        (IU, absolute for ``anchor``)."""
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
            points.append((x + ox * reach, y + oy * reach))

        if not points:
            points = [anchor]

        xs = [x for x, _ in points]
        ys = [y for _, y in points]
        return min(xs), min(ys), max(xs), max(ys)

    def _layout(self) -> None:
        """Place the parts that have no position: in rows, left to right,
        keeping clear of each other and of the title block."""
        pending = [part for part in self.parts if part.at is None]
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

    def _try_layout(self, pending: list[Part], width: int, height: int) -> dict[Part, Point] | None:
        occupied = [self._extent(part, part.at) for part in self.parts if part.at is not None]

        # The PWR_FLAGs go along the top margin (see _render_flag).
        for count in range(1, len(self.power_flags) + 1):
            x, top = _flag_spot(count)
            occupied.append((x - to_iu(5.08), top - to_iu(7.62), x + to_iu(5.08), top + STUB + to_iu(7.62)))

        for box in occupied:
            if box[2] > width - _MARGIN or box[3] > height - _MARGIN:
                return None

        gap = to_iu(5.08)
        x, y = _MARGIN, _MARGIN
        row_height = 0
        result: dict[Part, Point] = {}

        for part in pending:
            box = self._extent(part)
            w, h = box[2] - box[0], box[3] - box[1]

            while True:
                if x + w > width - _MARGIN:
                    x, y = _MARGIN, y + row_height + gap
                    row_height = 0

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
            row_height = max(row_height, h)

        return result

    # -- rendering ---------------------------------------------------------

    def _terminals(self) -> list[_Terminal]:
        terminals: list[_Terminal] = []
        power_count = 0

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
                    power_count += 1
                    terminal.power = self.libraries.symbol(self.power_nets[net])
                    terminal.power_reference = f"#PWR{power_count:03d}"
                    terminal.power_uuid = self._drawn_uuid()

                terminals.append(terminal)

        return terminals

    def render(self) -> str:
        if any(part.at is None for part in self.parts):
            self._layout()

        self._render_counter = 0

        paper = self.paper or getattr(self, "_chosen_paper", "A4")
        root_path = f"/{self.file_uuid}"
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
            lines.append(self._render_terminal(terminal, root_path))

        flag_count = 0

        for net in self.power_flags:
            flag_count += 1
            lines.extend(self._render_flag(net, flag_count, root_path))

        marked: set[Point] = set()

        for pin in self.no_connects:
            x, y = pin.point

            if (x, y) in marked:
                continue

            marked.add((x, y))
            lines.append(f"\t(no_connect (at {_fmt(x)} {_fmt(y)}) (uuid {_q(self._drawn_uuid())}))")

        for part in self.parts:
            lines.append(self._render_part(part, root_path))

        lines.append('\t(sheet_instances (path "/" (page "1")))')
        lines.append("\t(embedded_fonts no)")
        lines.append(")")
        return "\n".join(lines) + "\n"

    def _render_terminal(self, terminal: _Terminal, root_path: str) -> str:
        x, y = terminal.point
        pin_x, pin_y = x - terminal.direction[0] * STUB, y - terminal.direction[1] * STUB
        wire = (
            f"\t(wire (pts (xy {_fmt(pin_x)} {_fmt(pin_y)}) (xy {_fmt(x)} {_fmt(y)})) "
            f"(stroke (width 0) (type default)) (uuid {_q(terminal.uuid)}))"
        )

        if terminal.power is None:
            angle = {(1, 0): 0, (0, -1): 90, (-1, 0): 180, (0, 1): 270}[terminal.direction]
            justify = "left" if angle in (0, 90) else "right"
            return wire + "\n" + (
                f"\t(label {_q(terminal.net)} (at {_fmt(x)} {_fmt(y)} {angle}) "
                f"(effects (font (size 1.27 1.27)) (justify {justify} bottom)) (uuid {_q(self._drawn_uuid())}))"
            )

        return wire + "\n" + self._render_power(
            terminal.power, terminal.net, terminal.power_reference, terminal.power_uuid, (x, y), terminal.direction,
            root_path,
        )

    def _render_power(
        self, symbol: CachedSymbol, value: str, reference: str, uuid: str, point: Point, direction: Point,
        root_path: str,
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
            f"(property \"Reference\" {_q(reference)} (at {_fmt(x)} {_fmt(y)} 0) "
            f"(effects (font (size 1.27 1.27)) (hide yes))) "
            f"(property \"Value\" {_q(value)} (at {_fmt(x + direction[0] * to_iu(3.81))} "
            f"{_fmt(y + direction[1] * to_iu(3.81))} 90) (effects (font (size 1.27 1.27)) "
            f"(justify {_value_justify(rotation, direction)}))) "
            f"(property \"Footprint\" \"\" (at {_fmt(x)} {_fmt(y)} 0) (effects (font (size 1.27 1.27)) (hide yes))) "
            f"(property \"Datasheet\" \"\" (at {_fmt(x)} {_fmt(y)} 0) (effects (font (size 1.27 1.27)) (hide yes))) "
            f"(pin {_q(pin.number)} (uuid {_q(self._drawn_uuid())})) "
            f"(instances (project {_q(self.name)} (path {_q(root_path)} (reference {_q(reference)}) (unit 1)))))"
        )

    def _render_flag(self, net: str, count: int, root_path: str) -> list[str]:
        """A PWR_FLAG joined by a wire to a power symbol of ``net``, placed
        in a free spot along the top margin."""
        flag = self.libraries.symbol("power:PWR_FLAG")
        power = self.libraries.symbol(self.power_nets[net])
        x, top = _flag_spot(count)
        bottom = top + STUB
        wire = (
            f"\t(wire (pts (xy {_fmt(x)} {_fmt(top)}) (xy {_fmt(x)} {_fmt(bottom)})) "
            f"(stroke (width 0) (type default)) (uuid {_q(self._drawn_uuid())}))"
        )
        return [
            wire,
            self._render_power(flag, "PWR_FLAG", f"#FLG{count:03d}", self._drawn_uuid(), (x, top), (0, -1), root_path),
            self._render_power(
                power, net, f"#PWR{900 + count:03d}", self._drawn_uuid(), (x, bottom), (0, 1), root_path
            ),
        ]

    def _render_part(self, part: Part, root_path: str) -> str:
        x, y = part.anchor
        transform = part.transform
        properties = part.symbol.model.properties
        values = {
            "Reference": part.reference,
            "Value": part.value,
            "Footprint": part.footprint,
            "Datasheet": properties.get("Datasheet", ""),
            "Description": properties.get("Description", ""),
        }
        values.update(part.fields)
        field_nodes = {
            prop.items[1].value: prop for prop in _children(part.symbol.node, "property")
        }
        property_text = []

        for name, value in values.items():
            node = field_nodes.get(name)
            fx, fy, angle = 0.0, 0.0, 0
            hidden = name not in ("Reference", "Value")

            if node is not None:
                at = _children(node, "at")

                if at:
                    fx, fy = float(at[0].items[1].value), float(at[0].items[2].value)
                    angle = int(float(at[0].items[3].value)) if len(at[0].items) > 3 else 0

                effects = _children(node, "effects")
                hidden = hidden or bool(effects and any(_head(item) == "hide" for item in effects[0].items))

            dx, dy = transform.apply(*library_point(fx, fy))
            property_text.append(
                f"(property {_q(name)} {_q(value)} (at {_fmt(x + dx)} {_fmt(y + dy)} {angle}) "
                f"(effects (font (size 1.27 1.27)){' (hide yes)' if hidden else ''}))"
            )

        pin_text = " ".join(
            f"(pin {_q(pin.number)}"
            + (f" (alternate {_q(part.alternates[pin.number])})" if pin.number in part.alternates else "")
            + f" (uuid {_q(self._drawn_uuid())}))"
            for pin in part.pins
        )
        mirror = f" (mirror {part.mirror})" if part.mirror else ""
        return (
            f"\t(symbol (lib_id {_q(part.lib_id)}) (at {_fmt(x)} {_fmt(y)} {part.rotation}){mirror} "
            f"(unit {part.unit}) (exclude_from_sim no) (in_bom yes) (on_board yes) (dnp no) "
            f"(uuid {_q(part.uuid)}) {' '.join(property_text)} {pin_text} "
            f"(instances (project {_q(self.name)} (path {_q(root_path)} (reference {_q(part.reference)}) "
            f"(unit {part.unit})))))"
        )

    def save(self, path: str | Path, *, project: bool = False) -> Path:
        """Write the schematic (deterministic: the same design gives the same
        bytes).  With ``project``, also write a minimal ``.kicad_pro`` next to
        it, unless one exists, so KiCad opens it as a project."""
        path = Path(path)
        text = self.render()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

        if project and not path.with_suffix(".kicad_pro").exists():
            path.with_suffix(".kicad_pro").write_text(
                json.dumps({"meta": {"filename": path.with_suffix(".kicad_pro").name, "version": 1}}, indent=2) + "\n",
                encoding="utf-8",
            )

        self._path = path
        return path

    # -- verification ------------------------------------------------------

    def unassigned_pins(self) -> list[Pin]:
        """Visible pins that are neither on a net nor marked no-connect."""
        assigned = {(id(pin.part), pin.number) for pins in self.nets.values() for pin in pins}
        assigned |= {(id(pin.part), pin.number) for pin in self.no_connects}
        return [
            pin
            for part in self.parts
            for pin in part.pins
            if not pin.library_pin.hidden
            and pin.library_pin.electrical_type != "no_connect"
            and (id(part), pin.number) not in assigned
        ]

    def verify(self, *, strict: bool = True, erc: bool = True, kicad: bool = False, cli: str | None = None) -> Verification:
        """Read the saved file back and prove that KiCad sees the intended
        nets: each intended net's pins, and no other visible pin, on one net
        of the expected name.  ``strict`` also requires every visible pin to
        be connected or marked no-connect; ``erc`` runs KiGen's ERC (errors
        fail the check); ``kicad`` also compares kicad-cli's netlist."""
        from kigen.connectivity import analyze_connectivity
        from kigen.erc import run_erc

        if self._path is None:
            raise DesignError("save() the schematic before verify()")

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
        intended_of_pin = {
            (pin.part.reference, pin.number): net for net, pins in self.nets.items() for pin in pins
        }

        for net, pins in self.nets.items():
            expected_name = net if net in self.power_nets else f"/{net}"
            found = {net_of_pin.get((pin.part.reference, pin.number)) for pin in pins}

            if len(found) != 1 or None in found:
                verification.net_problems[net] = f"its pins are on different nets in the file: {sorted(map(str, found))}"
                continue

            actual = found.pop()

            if actual != expected_name:
                verification.net_problems[net] = f"KiCad names it {actual!r}, expected {expected_name!r}"

            strangers = sorted(
                f"{reference}.{number}"
                for (reference, number), name in net_of_pin.items()
                if name == actual
                and intended_of_pin.get((reference, number)) != net
                and (reference, number) not in implicit
            )

            if strangers:
                verification.net_problems[net] = f"also connects {', '.join(strangers)}"

        if strict:
            verification.unassigned_pins = [repr(pin) for pin in self.unassigned_pins()]

        if erc:
            report = run_erc(result)
            verification.erc_errors = [str(violation) for violation in report.errors()]
            verification.erc_warnings = [str(violation) for violation in report.warnings()]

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


def _text_length(text: str) -> int:
    """Rough width of a 1.27 mm label (KiCad's stroke font is about 0.8 em
    per character), plus the label's margin."""
    return to_iu(1.27 * 0.8 * len(text) + 1.27)


def _overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int], gap: int) -> bool:
    return not (a[2] + gap <= b[0] or b[2] + gap <= a[0] or a[3] + gap <= b[1] or b[3] + gap <= a[1])
