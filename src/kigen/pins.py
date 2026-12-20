from dataclasses import dataclass, field

from kigen.geometry import Point, library_point
from kigen.sexpr import Atom, ListNode


@dataclass(frozen=True)
class PinAlternate:
    """An alternate pin function, e.g. ``PA9`` acting as ``USART1_TX``."""

    name: str
    electrical_type: str | None = None
    graphic_style: str | None = None


@dataclass
class LibraryPin:
    number: str
    name: str | None = None
    electrical_type: str | None = None
    graphic_style: str | None = None
    x: float | None = None
    y: float | None = None
    rotation: float | None = None
    length: float | None = None
    # Unit and body style come from the enclosing "NAME_<unit>_<style>"
    # sub-symbol.  0 means "common to all units / styles".
    unit: int = 0
    body_style: int = 0
    hidden: bool = False
    alternates: dict[str, PinAlternate] = field(default_factory=dict)

    @property
    def position(self) -> Point:
        """Connection point in internal units (Y-down, relative to the
        symbol anchor, before the symbol transform)."""
        if self.x is None or self.y is None:
            raise ValueError(f"Pin {self.number} has no position")

        return library_point(self.x, self.y)

    @property
    def shown_name(self) -> str:
        """KiCad's ``GetShownName``: ``~`` means an empty name."""
        if self.name is None or self.name == "~":
            return ""

        return self.name

    @property
    def shown_number(self) -> str:
        return "" if self.number == "~" else self.number

    @property
    def is_power_input(self) -> bool:
        return self.electrical_type == "power_in"

    @classmethod
    def from_sexpr(
        cls,
        node: ListNode,
        unit: int = 0,
        body_style: int = 0,
    ) -> "LibraryPin":
        if not node.items:
            raise ValueError("Empty pin node")

        first = node.items[0]

        if not isinstance(first, Atom) or first.value != "pin":
            raise ValueError("Expected a pin node")

        electrical_type = _atom_at(node, 1)
        graphic_style = _atom_at(node, 2)

        at = _find_list(node, "at")
        length_node = _find_list(node, "length")
        name_node = _find_list(node, "name")
        number_node = _find_list(node, "number")

        number = _value_at(number_node, 1)

        if number is None:
            raise ValueError("Pin has no number")

        name = _value_at(name_node, 1)

        return cls(
            number=number,
            name=name,
            electrical_type=electrical_type,
            graphic_style=graphic_style,
            x=_number_at(at, 1),
            y=_number_at(at, 2),
            rotation=_number_at(at, 3),
            length=_number_at(length_node, 1),
            unit=unit,
            body_style=body_style,
            hidden=_is_hidden(node),
            alternates=_parse_alternates(node),
        )


def _is_hidden(node: ListNode) -> bool:
    # KiCad 9 writes "(hide yes)"; KiCad 6-8 wrote a bare "hide" token.
    for item in node.items[1:]:
        if isinstance(item, Atom) and item.value == "hide":
            return True

        if (
            isinstance(item, ListNode)
            and item.items
            and isinstance(item.items[0], Atom)
            and item.items[0].value == "hide"
        ):
            value = _atom_at(item, 1)
            return value is None or value == "yes"

    return False


def _parse_alternates(node: ListNode) -> dict[str, PinAlternate]:
    alternates: dict[str, PinAlternate] = {}

    for item in node.items[1:]:
        if (
            isinstance(item, ListNode)
            and item.items
            and isinstance(item.items[0], Atom)
            and item.items[0].value == "alternate"
        ):
            name = _atom_at(item, 1)

            if name is not None:
                alternates[name] = PinAlternate(
                    name=name,
                    electrical_type=_atom_at(item, 2),
                    graphic_style=_atom_at(item, 3),
                )

    return alternates


def _find_list(node: ListNode, name: str) -> ListNode | None:
    for item in node.items[1:]:
        if not isinstance(item, ListNode):
            continue

        if not item.items:
            continue

        first = item.items[0]

        if isinstance(first, Atom) and first.value == name:
            return item

    return None


def _atom_at(node: ListNode, index: int) -> str | None:
    if len(node.items) <= index:
        return None

    value = node.items[index]

    if isinstance(value, Atom):
        return value.value

    return None


def _value_at(
    node: ListNode | None,
    index: int,
) -> str | None:
    if node is None:
        return None

    return _atom_at(node, index)


def _number_at(
    node: ListNode | None,
    index: int,
) -> float | None:
    value = _value_at(node, index)

    if value is None:
        return None

    try:
        return float(value)
    except ValueError:
        return None
