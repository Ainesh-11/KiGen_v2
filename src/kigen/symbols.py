from dataclasses import dataclass, field

from kigen.geometry import Point, Transform, symbol_transform, to_iu
from kigen.library import LibrarySymbol
from kigen.sexpr import Atom, ListNode


@dataclass(frozen=True)
class SymbolInstance:
    """Per-sheet-instance data from a symbol's ``(instances ...)`` block.

    ``path`` is the KiCad KIID path of the sheet instance, e.g.
    ``/<root uuid>`` for the root sheet or ``/<root uuid>/<sheet uuid>``.
    """

    path: str
    reference: str | None = None
    unit: int | None = None
    project: str | None = None


@dataclass
class PlacedSymbol:
    lib_id: str | None = None
    # ``(lib_name "X")``: the key of this symbol's cached library symbol when
    # it differs from ``lib_id`` (KiCad writes it when the placed symbol's
    # copy of the library symbol no longer matches the library).
    lib_name: str | None = None
    uuid: str | None = None
    reference: str | None = None
    value: str | None = None
    x: float | None = None
    y: float | None = None
    rotation: float | None = None
    mirror_x: bool = False
    mirror_y: bool = False
    unit: int = 1
    body_style: int = 1
    in_bom: bool = True
    on_board: bool = True
    dnp: bool = False
    properties: dict[str, str] = field(default_factory=dict)
    instances: list[SymbolInstance] = field(default_factory=list)
    # Selected alternate pin functions: pin number -> alternate name.
    pin_alternates: dict[str, str] = field(default_factory=dict)
    # Pin numbers of the symbol's own ``(pin ...)`` entries, in file order.
    pin_numbers: list[str] = field(default_factory=list)
    # UUIDs of those entries: pin number -> uuid (KiCad gives pins without
    # an entry a fresh UUID on every load).
    pin_uuids: dict[str, str] = field(default_factory=dict)
    # Mirror axes in file order (KiCad applies them after the rotation).
    mirrors: tuple[str, ...] = ()

    @classmethod
    def from_sexpr(cls, node: ListNode) -> "PlacedSymbol":
        if not node.items:
            raise ValueError("Empty symbol node")

        first = node.items[0]

        if not isinstance(first, Atom) or first.value != "symbol":
            raise ValueError("Expected a symbol node")

        symbol = cls()

        symbol.lib_id = _find_value(node, "lib_id")
        symbol.lib_name = _find_value(node, "lib_name")
        symbol.uuid = _find_value(node, "uuid")
        symbol.properties = _properties(node)
        symbol.reference = symbol.properties.get("Reference")
        symbol.value = symbol.properties.get("Value")

        at = _find_list(node, "at")

        if at is not None:
            symbol.x = _number_at(at, 1)
            symbol.y = _number_at(at, 2)
            symbol.rotation = _number_at(at, 3)

        mirrors: list[str] = []

        for item in _find_lists(node, "mirror"):
            for axis in item.items[1:]:
                if isinstance(axis, Atom):
                    mirrors.append(axis.value)

        symbol.mirrors = tuple(mirrors)
        symbol.mirror_x = "x" in mirrors
        symbol.mirror_y = "y" in mirrors

        unit = _find_value(node, "unit")
        symbol.unit = int(unit) if unit is not None and unit.lstrip("-").isdigit() else 1

        # KiCad 9 writes "(convert N)" for the De Morgan body style; newer
        # versions may use "(body_style N)".
        style = _find_value(node, "body_style") or _find_value(node, "convert")
        symbol.body_style = int(style) if style is not None and style.isdigit() else 1

        symbol.in_bom = _find_value(node, "in_bom") != "no"
        symbol.on_board = _find_value(node, "on_board") != "no"
        symbol.dnp = _find_value(node, "dnp") == "yes"

        for pin in _find_lists(node, "pin"):
            number = _atom(pin, 1)
            alternate = _find_value(pin, "alternate")

            if number is not None:
                symbol.pin_numbers.append(number)
                pin_uuid = _find_value(pin, "uuid")

                if pin_uuid is not None:
                    symbol.pin_uuids[number] = pin_uuid

            if number is not None and alternate is not None:
                symbol.pin_alternates[number] = alternate

        symbol.instances = _instances(node)

        return symbol

    # -- placement ---------------------------------------------------------

    @property
    def position(self) -> Point:
        if self.x is None or self.y is None:
            raise ValueError("Placed symbol has no position")

        return to_iu(self.x), to_iu(self.y)

    @property
    def transform(self) -> Transform:
        return symbol_transform(self.rotation, self.mirrors)

    def pin_position(self, library_pin_position: Point) -> Point:
        """Absolute connection point of a library pin, in internal units."""
        ox, oy = self.position
        dx, dy = self.transform.apply(*library_pin_position)
        return ox + dx, oy + dy

    # -- per-instance data -------------------------------------------------

    def instance_for(self, path: str | None) -> SymbolInstance | None:
        if path is None:
            return None

        for instance in self.instances:
            if instance.path == path:
                return instance

        return None

    def reference_for(self, path: str | None = None) -> str | None:
        """Reference designator for a sheet instance (``GetRef``)."""
        instance = self.instance_for(path)

        if instance is not None and instance.reference:
            return instance.reference

        return self.reference

    def unit_for(self, path: str | None = None) -> int:
        """Selected unit for a sheet instance (``GetUnitSelection``)."""
        instance = self.instance_for(path)

        if instance is not None and instance.unit is not None:
            return instance.unit

        return self.unit

    def resolve_library_symbol(
        self,
        schematic,
    ) -> LibrarySymbol | None:
        key = self.lib_name or self.lib_id

        if key is None:
            return None

        return schematic.get_library_symbol(key)


def _instances(node: ListNode) -> list[SymbolInstance]:
    instances: list[SymbolInstance] = []

    for block in _find_lists(node, "instances"):
        for project in _find_lists(block, "project"):
            project_name = _atom(project, 1)

            for path in _find_lists(project, "path"):
                path_value = _atom(path, 1)

                if path_value is None:
                    continue

                unit = _find_value(path, "unit")
                instances.append(
                    SymbolInstance(
                        path=path_value,
                        reference=_find_value(path, "reference"),
                        unit=int(unit) if unit is not None and unit.isdigit() else None,
                        project=project_name,
                    )
                )

    return instances


def _properties(node: ListNode) -> dict[str, str]:
    properties: dict[str, str] = {}

    for item in _find_lists(node, "property"):
        name = _atom(item, 1)
        value = _atom(item, 2)

        if name is not None and value is not None and name not in properties:
            properties[name] = value

    return properties


def _atom(node: ListNode, index: int) -> str | None:
    if len(node.items) <= index:
        return None

    value = node.items[index]
    return value.value if isinstance(value, Atom) else None


def _find_lists(node: ListNode, name: str) -> list[ListNode]:
    return [
        item
        for item in node.items[1:]
        if isinstance(item, ListNode)
        and item.items
        and isinstance(item.items[0], Atom)
        and item.items[0].value == name
    ]


def _find_list(node: ListNode, name: str) -> ListNode | None:
    matches = _find_lists(node, name)
    return matches[0] if matches else None


def _find_value(node: ListNode, name: str) -> str | None:
    section = _find_list(node, name)

    if section is None or len(section.items) < 2:
        return None

    value = section.items[1]

    if isinstance(value, Atom):
        return value.value

    return None


def _find_property(node: ListNode, property_name: str) -> str | None:
    return _properties(node).get(property_name)


def _number_at(node: ListNode, index: int) -> float | None:
    if len(node.items) <= index:
        return None

    value = node.items[index]

    if not isinstance(value, Atom):
        return None

    try:
        return float(value.value)
    except ValueError:
        return None
