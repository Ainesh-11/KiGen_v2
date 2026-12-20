from dataclasses import dataclass, field

from kigen.pins import LibraryPin
from kigen.sexpr import Atom, ListNode


@dataclass
class LibrarySymbol:
    name: str
    properties: dict[str, str] = field(default_factory=dict)
    pins: list[LibraryPin] = field(default_factory=list)
    # "(power)" marks a power symbol (its pin's net is named after the
    # placed symbol's Value and is global).  KiCad 9 only has global power
    # symbols; the scope string is kept for forward compatibility.
    is_power: bool = False
    power_scope: str | None = None
    unit_count: int = 1
    extends: str | None = None

    @property
    def reference_prefix(self) -> str:
        return self.properties.get("Reference", "")

    def pins_for(self, unit: int, body_style: int) -> list[LibraryPin]:
        """Pins that exist on a placed ``unit`` / ``body_style``.

        Mirrors ``SCH_SYMBOL::UpdatePins`` (body-style filter) and
        ``SCH_SYMBOL::GetPins`` (unit filter); 0 means "all".
        """
        selected: list[LibraryPin] = []

        for pin in self.pins:
            if pin.body_style and body_style and pin.body_style != body_style:
                continue

            if unit and pin.unit and pin.unit != unit:
                continue

            selected.append(pin)

        return selected

    @classmethod
    def from_sexpr(cls, node: ListNode) -> "LibrarySymbol":
        if not node.items:
            raise ValueError("Empty library symbol node")

        first = node.items[0]

        if not isinstance(first, Atom) or first.value != "symbol":
            raise ValueError("Expected a library symbol node")

        if len(node.items) < 2:
            raise ValueError("Library symbol has no name")

        name = node.items[1]

        if not isinstance(name, Atom):
            raise ValueError("Library symbol name must be an atom")

        properties: dict[str, str] = {}
        pins: list[LibraryPin] = []
        is_power = False
        power_scope: str | None = None
        extends: str | None = None
        units: set[int] = set()

        for item in node.items[2:]:
            if not isinstance(item, ListNode) or not item.items:
                continue

            head = item.items[0]

            if not isinstance(head, Atom):
                continue

            if head.value == "property" and len(item.items) >= 3:
                property_name = item.items[1]
                property_value = item.items[2]

                if isinstance(property_name, Atom) and isinstance(property_value, Atom):
                    properties[property_name.value] = property_value.value

            elif head.value == "power":
                is_power = True
                scope = item.items[1] if len(item.items) > 1 else None
                power_scope = scope.value if isinstance(scope, Atom) else "global"

            elif head.value == "extends" and len(item.items) > 1:
                parent = item.items[1]

                if isinstance(parent, Atom):
                    extends = parent.value

            elif head.value == "pin":
                # Pins directly in the top-level symbol are common to all
                # units and body styles.
                pins.append(LibraryPin.from_sexpr(item))

            elif head.value == "symbol" and len(item.items) >= 2:
                unit, body_style = _unit_and_style(item.items[1])

                if unit:
                    units.add(unit)

                for child in item.items[2:]:
                    if (
                        isinstance(child, ListNode)
                        and child.items
                        and isinstance(child.items[0], Atom)
                        and child.items[0].value == "pin"
                    ):
                        pins.append(LibraryPin.from_sexpr(child, unit=unit, body_style=body_style))

        return cls(
            name=name.value,
            properties=properties,
            pins=pins,
            is_power=is_power,
            power_scope=power_scope if is_power else None,
            unit_count=max(units) if units else 1,
            extends=extends,
        )


def _unit_and_style(name_node) -> tuple[int, int]:
    """Parse ``"<symbol name>_<unit>_<body style>"`` sub-symbol names."""
    if not isinstance(name_node, Atom):
        return 0, 0

    parts = name_node.value.rsplit("_", 2)

    if len(parts) != 3:
        return 0, 0

    try:
        return int(parts[1]), int(parts[2])
    except ValueError:
        return 0, 0
