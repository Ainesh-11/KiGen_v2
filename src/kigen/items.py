"""Parsers for the remaining connectable schematic items.

* ``(no_connect (at x y))``            -> :class:`NoConnect`
* ``(bus (pts (xy ..) (xy ..)))``      -> :class:`BusSegment`
* ``(bus_entry (at x y) (size dx dy))``-> :class:`BusEntry`
* ``(netclass_flag "text" (at x y r))``-> :class:`DirectiveLabel`
* ``(bus_alias "NAME" (members ...))`` -> ``{name: [members]}``
"""

from dataclasses import dataclass

from kigen.geometry import Point, to_iu
from kigen.sexpr import Atom, ListNode


@dataclass(frozen=True)
class NoConnect:
    x: float
    y: float

    @property
    def position(self) -> Point:
        return to_iu(self.x), to_iu(self.y)


@dataclass(frozen=True)
class BusSegment:
    x1: float
    y1: float
    x2: float
    y2: float

    @property
    def start(self) -> Point:
        return to_iu(self.x1), to_iu(self.y1)

    @property
    def end(self) -> Point:
        return to_iu(self.x2), to_iu(self.y2)


@dataclass(frozen=True)
class BusEntry:
    """A wire-to-bus entry.  Its two connection points are ``(at)`` and
    ``(at) + (size)``; whichever end touches a bus is the bus side."""

    x: float
    y: float
    dx: float
    dy: float

    @property
    def start(self) -> Point:
        return to_iu(self.x), to_iu(self.y)

    @property
    def end(self) -> Point:
        return to_iu(self.x) + to_iu(self.dx), to_iu(self.y) + to_iu(self.dy)


@dataclass(frozen=True)
class DirectiveLabel:
    """A net-class directive flag.  It attaches to a net like a label but
    never names or drives it."""

    text: str
    x: float
    y: float
    rotation: float | None = None

    @property
    def position(self) -> Point:
        return to_iu(self.x), to_iu(self.y)


def parse_no_connects(schematic) -> list[NoConnect]:
    result: list[NoConnect] = []

    for node in schematic.get_sections("no_connect"):
        x, y, _ = _at(node, "no_connect")
        result.append(NoConnect(x, y))

    return result


def parse_buses(schematic) -> list[BusSegment]:
    result: list[BusSegment] = []

    for node in schematic.get_sections("bus"):
        points = _points(node)

        if len(points) != 2:
            raise ValueError("Bus must contain exactly two points")

        (x1, y1), (x2, y2) = points
        result.append(BusSegment(x1, y1, x2, y2))

    return result


def parse_bus_entries(schematic) -> list[BusEntry]:
    result: list[BusEntry] = []

    for node in schematic.get_sections("bus_entry"):
        x, y, _ = _at(node, "bus_entry")
        size = _find_list(node, "size")

        if size is None or len(size.items) < 3:
            raise ValueError("Bus entry has no size")

        result.append(BusEntry(x, y, _number(size.items[1]), _number(size.items[2])))

    return result


def parse_directive_labels(schematic) -> list[DirectiveLabel]:
    result: list[DirectiveLabel] = []

    for node in schematic.get_sections("netclass_flag"):
        text = node.items[1].value if len(node.items) > 1 and isinstance(node.items[1], Atom) else ""
        x, y, rotation = _at(node, "netclass_flag")
        result.append(DirectiveLabel(text, x, y, rotation))

    return result


def parse_bus_aliases(schematic) -> dict[str, list[str]]:
    """Bus aliases defined in a schematic file.  KiCad makes every alias
    visible on every sheet of the design."""
    aliases: dict[str, list[str]] = {}

    for node in schematic.get_sections("bus_alias"):
        if len(node.items) < 2 or not isinstance(node.items[1], Atom):
            continue

        members_node = _find_list(node, "members")
        members = []

        if members_node is not None:
            members = [item.value for item in members_node.items[1:] if isinstance(item, Atom)]

        aliases[node.items[1].value] = members

    return aliases


def _find_list(node: ListNode, name: str) -> ListNode | None:
    for item in node.items[1:]:
        if (
            isinstance(item, ListNode)
            and item.items
            and isinstance(item.items[0], Atom)
            and item.items[0].value == name
        ):
            return item

    return None


def _number(node) -> float:
    if not isinstance(node, Atom):
        raise ValueError("Coordinate must be an atom")

    try:
        return float(node.value)
    except ValueError as exc:
        raise ValueError(f"Invalid coordinate: {node.value}") from exc


def _at(node: ListNode, kind: str) -> tuple[float, float, float | None]:
    at = _find_list(node, "at")

    if at is None or len(at.items) < 3:
        raise ValueError(f"{kind} has no valid at section")

    rotation = _number(at.items[3]) if len(at.items) > 3 else None
    return _number(at.items[1]), _number(at.items[2]), rotation


def _points(node: ListNode) -> list[tuple[float, float]]:
    pts = _find_list(node, "pts")

    if pts is None:
        return []

    return [
        (_number(item.items[1]), _number(item.items[2]))
        for item in pts.items[1:]
        if isinstance(item, ListNode) and len(item.items) >= 3
    ]


def parse_rule_areas(schematic) -> list[list[Point]]:
    """Outlines (closed polygons, IU) of the ``(rule_area (polyline ...))``
    sections: netclass directive labels on their border apply to the area."""
    outlines: list[list[Point]] = []

    for node in schematic.get_sections("rule_area"):
        polyline = _find_list(node, "polyline")

        if polyline is None:
            continue

        points = [(to_iu(x), to_iu(y)) for x, y in _points(polyline)]

        if points:
            outlines.append(points)

    return outlines
