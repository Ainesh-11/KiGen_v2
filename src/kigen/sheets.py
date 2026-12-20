"""Hierarchical sheet blocks: ``(sheet (at ..) (size ..) (pin ..) ...)``."""

from dataclasses import dataclass, field

from kigen.geometry import Point, to_iu
from kigen.sexpr import Atom, ListNode


@dataclass(frozen=True)
class SheetPin:
    """A pin on a sheet block; it connects to the hierarchical label of the
    same name inside the sheet."""

    name: str
    shape: str | None
    x: float
    y: float
    rotation: float | None = None
    uuid: str | None = None

    @property
    def position(self) -> Point:
        return to_iu(self.x), to_iu(self.y)


@dataclass
class Sheet:
    uuid: str | None
    name: str
    file_name: str
    x: float = 0.0
    y: float = 0.0
    width: float = 0.0
    height: float = 0.0
    pins: list[SheetPin] = field(default_factory=list)
    on_board: bool = True
    in_bom: bool = True
    dnp: bool = False
    # Sheet instance path (of the *parent* sheet) -> page number.
    pages: dict[str, str] = field(default_factory=dict)


def parse_sheet(node: ListNode) -> Sheet:
    if not node.items or not isinstance(node.items[0], Atom) or node.items[0].value != "sheet":
        raise ValueError("Expected a sheet node")

    properties: dict[str, str] = {}

    for item in _lists(node, "property"):
        if len(item.items) >= 3 and isinstance(item.items[1], Atom) and isinstance(item.items[2], Atom):
            properties.setdefault(item.items[1].value, item.items[2].value)

    # KiCad 6 used "Sheet name" / "Sheet file"; KiCad 7+ uses "Sheetname" /
    # "Sheetfile".
    name = properties.get("Sheetname", properties.get("Sheet name", ""))
    file_name = properties.get("Sheetfile", properties.get("Sheet file", ""))

    if not file_name:
        raise ValueError(f"Sheet {name!r} has no Sheetfile property")

    at = _list(node, "at")
    size = _list(node, "size")
    pins: list[SheetPin] = []

    for pin in _lists(node, "pin"):
        pin_name = _atom(pin, 1)
        pin_at = _list(pin, "at")

        if pin_name is None or pin_at is None or len(pin_at.items) < 3:
            raise ValueError("Sheet pin needs a name and a position")

        pins.append(
            SheetPin(
                name=pin_name,
                shape=_atom(pin, 2),
                x=float(pin_at.items[1].value),
                y=float(pin_at.items[2].value),
                rotation=float(pin_at.items[3].value) if len(pin_at.items) > 3 else None,
                uuid=_value(pin, "uuid"),
            )
        )

    pages: dict[str, str] = {}

    for instances in _lists(node, "instances"):
        for project in _lists(instances, "project"):
            for path in _lists(project, "path"):
                path_value = _atom(path, 1)
                page = _list(path, "page")

                if path_value is not None:
                    pages[path_value] = _atom(page, 1) if page is not None else ""

    return Sheet(
        uuid=_value(node, "uuid"),
        name=name,
        file_name=file_name,
        x=float(at.items[1].value) if at is not None else 0.0,
        y=float(at.items[2].value) if at is not None else 0.0,
        width=float(size.items[1].value) if size is not None else 0.0,
        height=float(size.items[2].value) if size is not None else 0.0,
        pins=pins,
        on_board=_value(node, "on_board") != "no",
        in_bom=_value(node, "in_bom") != "no",
        dnp=_value(node, "dnp") == "yes",
        pages=pages,
    )


def parse_sheets(schematic) -> list[Sheet]:
    return [parse_sheet(node) for node in schematic.get_sections("sheet")]


def _lists(node: ListNode, name: str) -> list[ListNode]:
    return [
        item
        for item in node.items[1:]
        if isinstance(item, ListNode)
        and item.items
        and isinstance(item.items[0], Atom)
        and item.items[0].value == name
    ]


def _list(node: ListNode, name: str) -> ListNode | None:
    matches = _lists(node, name)
    return matches[0] if matches else None


def _atom(node: ListNode, index: int) -> str | None:
    if len(node.items) <= index:
        return None

    value = node.items[index]
    return value.value if isinstance(value, Atom) else None


def _value(node: ListNode, name: str) -> str | None:
    found = _list(node, name)
    return _atom(found, 1) if found is not None else None
