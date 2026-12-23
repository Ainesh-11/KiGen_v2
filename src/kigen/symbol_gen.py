"""Make KiCad 9 library symbols from pin tables.

A symbol is generated from data that can be checked: each pin's number, name
and electrical type as the part's datasheet gives them, and the side of the
box it goes on.  Nothing about the part is invented here; this module only
draws.

* :func:`box_symbol` draws the usual IC box. Pins on each side follow the
  order given, on the 2.54 mm grid; ``None`` in a side's list leaves a gap.
* Pins of one name on one side are stacked, as KiCad's libraries do. The
  first is visible; the others are hidden and made ``passive``, so a hidden
  power input never joins a net by its name.
* :func:`symbol_from_template` reuses the graphics of an existing library
  symbol, e.g. KiCad's MOSFET drawing, with new pins and fields.

Output goes through :func:`kigen.sexpr.dumps`, so it is formatted as KiCad
writes it, and the same input always gives the same bytes.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field

from kigen.sexpr import Atom, ListNode, dumps, parse

GRID = 2.54
PIN_LENGTH = 2.54
CHAR_WIDTH = 1.27 * 0.85  # generous width of one 1.27 mm character
LIBRARY_VERSION = "20241209"

PIN_TYPES = {
    "input", "output", "bidirectional", "tri_state", "passive", "free", "unspecified",
    "power_in", "power_out", "open_collector", "open_emitter", "no_connect",
}
SIDES = ("left", "right", "top", "bottom")


class SymbolError(ValueError):
    pass


@dataclass(frozen=True)
class PinDef:
    number: str
    name: str
    type: str


@dataclass
class SymbolDef:
    name: str
    reference: str
    pins: list[PinDef]
    # side -> pin numbers in drawing order (left/right top to bottom,
    # top/bottom left to right); None leaves a one-grid gap.
    layout: dict[str, list[str | None]]
    value: str | None = None
    footprint: str = ""
    datasheet: str = ""
    description: str = ""
    keywords: str = ""
    fp_filters: str = ""
    extra_fields: dict[str, str] = field(default_factory=dict)


def _q(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _n(value: float) -> str:
    text = f"{value:.4f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def _effects(*, hide: bool = False, justify: str | None = None) -> str:
    parts = "(effects (font (size 1.27 1.27))"
    parts += f" (justify {justify})" if justify else ""
    parts += " (hide yes)" if hide else ""
    return parts + ")"


def _property(name: str, value: str, x: float, y: float, *, hide: bool, justify: str | None = None) -> str:
    return f"(property {_q(name)} {_q(value)} (at {_n(x)} {_n(y)} 0) {_effects(hide=hide, justify=justify)})"


def _pin(pin_type: str, x: float, y: float, angle: int, name: str, number: str, *, hidden: bool, length: float) -> str:
    hide = " (hide yes)" if hidden else ""
    return (
        f"(pin {pin_type} line (at {_n(x)} {_n(y)} {angle}) (length {_n(length)}){hide} "
        f"(name {_q(name)} {_effects()}) (number {_q(number)} {_effects()}))"
    )


def _check_pins(definition: SymbolDef) -> dict[str, PinDef]:
    by_number: dict[str, PinDef] = {}

    for pin in definition.pins:
        if pin.number in by_number:
            raise SymbolError(f"{definition.name}: pin {pin.number} is listed twice")

        if pin.type not in PIN_TYPES:
            raise SymbolError(f"{definition.name}: pin {pin.number} has unknown type {pin.type!r}")

        by_number[pin.number] = pin

    placed = [number for side in definition.layout.values() for number in side if number is not None]

    for side in definition.layout:
        if side not in SIDES:
            raise SymbolError(f"{definition.name}: unknown side {side!r}")

    missing = sorted(set(by_number) - set(placed), key=_sort_key)
    unknown = sorted(set(placed) - set(by_number), key=_sort_key)
    twice = sorted({number for number in placed if placed.count(number) > 1}, key=_sort_key)

    if missing or unknown or twice:
        raise SymbolError(
            f"{definition.name}: layout does not place every pin once "
            f"(missing {missing}, unknown {unknown}, twice {twice})"
        )

    return by_number


def _sort_key(number: str):
    return (0, int(number), "") if number.isdigit() else (1, 0, number)


def _slots(definition: SymbolDef, by_number: dict[str, PinDef], side: str) -> list[list[PinDef] | None]:
    """The side's drawing positions; a stack of same-named pins shares one."""
    slots: list[list[PinDef] | None] = []
    index: dict[str, list[PinDef]] = {}

    for number in definition.layout.get(side, []):
        if number is None:
            slots.append(None)
            continue

        pin = by_number[number]

        if pin.name in index:
            index[pin.name].append(pin)
        else:
            index[pin.name] = [pin]
            slots.append(index[pin.name])

    return slots


def _offsets(count: int) -> list[float]:
    """Grid positions for ``count`` slots, centred on 0 (a half grid off
    centre for even counts keeps every pin on the 1.27 mm grid)."""
    start = -(count - 1) / 2
    return [round((start + i) * GRID, 4) for i in range(count)]


def _text_width(names) -> float:
    return max((len(name) for name in names), default=0) * CHAR_WIDTH


def _round_up(value: float, step: float = GRID) -> float:
    steps = -(-round(value / step, 6) // 1)
    return steps * step


def box_symbol(definition: SymbolDef) -> ListNode:
    """An IC box with the pins on the sides the layout gives."""
    by_number = _check_pins(definition)
    slots = {side: _slots(definition, by_number, side) for side in SIDES}

    def names(side):
        return [stack[0].name for stack in slots[side] if stack]

    rows = max(len(slots["left"]), len(slots["right"]), 1)
    columns = max(len(slots["top"]), len(slots["bottom"]), 1)
    # Room for the side pins' names facing each other, and for the top and
    # bottom pins' names (drawn vertically) to clear the side names.
    inner = _text_width(names("left")) + _text_width(names("right")) + 2 * GRID
    width = max(_round_up(inner, 2 * GRID), (columns + 1) * GRID)
    vertical = max(_text_width(names("top")), _text_width(names("bottom")))
    height = max((rows + 1) * GRID, _round_up(2 * vertical + 2 * GRID + rows * GRID, 2 * GRID))
    half_w, half_h = width / 2, _round_up(height / 2)
    half_w = _round_up(half_w)

    pins_text: list[str] = []

    def emit(stack, x, y, angle):
        first = stack[0]
        pins_text.append(_pin(first.type, x, y, angle, first.name, first.number, hidden=False, length=PIN_LENGTH))

        for other in stack[1:]:
            pins_text.append(_pin("passive", x, y, angle, other.name, other.number, hidden=True, length=PIN_LENGTH))

    for side, angle in (("left", 0), ("right", 180)):
        x = -half_w - PIN_LENGTH if side == "left" else half_w + PIN_LENGTH
        ys = [round(-o, 4) for o in _offsets(len(slots[side]))]

        for stack, y in zip(slots[side], ys):
            if stack:
                emit(stack, x, y, angle)

    for side, angle in (("top", 270), ("bottom", 90)):
        y = half_h + PIN_LENGTH if side == "top" else -half_h - PIN_LENGTH

        for stack, x in zip(slots[side], _offsets(len(slots[side]))):
            if stack:
                emit(stack, x, y, angle)

    name = definition.name
    # Reference above and Value below the box, clear of any top or bottom
    # pins and their numbers.
    # pins and their numbers.  A text that would run under the top or bottom
    # pins (and the wires that leave them) ends left of the first one.
    top = half_h + (PIN_LENGTH if slots["top"] else 0) + 1.27
    bottom = -half_h - (PIN_LENGTH if slots["bottom"] else 0) - 1.27

    def place(text: str, side: str) -> tuple[float, str]:
        xs = [x for stack, x in zip(slots[side], _offsets(len(slots[side]))) if stack]
        # Reference: allow two more digits for renumbering across instances.
        width = _text_width([text + ("00" if side == "top" else "")])

        if not xs or -half_w + width < min(xs) - GRID:
            return -half_w, "left"

        return round(min(xs) - 1.27, 4), "right"

    reference_x, reference_justify = place(definition.reference, "top")
    value_x, value_justify = place(definition.value or name, "bottom")
    fields = [
        _property("Reference", definition.reference, reference_x, top, hide=False, justify=f"{reference_justify} bottom"),
        _property("Value", definition.value or name, value_x, bottom, hide=False, justify=f"{value_justify} top"),
        _property("Footprint", definition.footprint, 0, 0, hide=True),
        _property("Datasheet", definition.datasheet, 0, 0, hide=True),
        _property("Description", definition.description, 0, 0, hide=True),
    ]
    fields += [_property(key, value, 0, 0, hide=True) for key, value in definition.extra_fields.items()]

    if definition.keywords:
        fields.append(_property("ki_keywords", definition.keywords, 0, 0, hide=True))

    if definition.fp_filters:
        fields.append(_property("ki_fp_filters", definition.fp_filters, 0, 0, hide=True))

    text = (
        f"(symbol {_q(name)} (exclude_from_sim no) (in_bom yes) (on_board yes) {' '.join(fields)} "
        f"(symbol {_q(name + '_0_1')} (rectangle (start {_n(-half_w)} {_n(half_h)}) (end {_n(half_w)} {_n(-half_h)}) "
        f"(stroke (width 0.254) (type default)) (fill (type background)))) "
        f"(symbol {_q(name + '_1_1')} {' '.join(pins_text)}) (embedded_fonts no))"
    )
    return parse(text)


def _head(node) -> str | None:
    if isinstance(node, ListNode) and node.items and isinstance(node.items[0], Atom):
        return node.items[0].value

    return None


def symbol_from_template(template: ListNode, definition: SymbolDef) -> ListNode:
    """A copy of ``template`` (a flattened library symbol) named
    ``definition.name``, with its fields set from ``definition`` and every
    template pin whose name appears in ``definition.pins`` joined by the
    other pins of that name, stacked and hidden.  The template's own pin
    numbers are replaced: pins are matched by name, in the order listed."""
    by_number = {pin.number: pin for pin in definition.pins}

    if len(by_number) != len(definition.pins):
        raise SymbolError(f"{definition.name}: duplicate pin numbers")

    node = copy.deepcopy(template)
    old_name = node.items[1].value.split(":")[-1]  # units are named without the library
    node.items[1] = Atom(definition.name, quoted=True)
    wanted = {
        "Reference": definition.reference,
        "Value": definition.value or definition.name,
        "Footprint": definition.footprint,
        "Datasheet": definition.datasheet,
        "Description": definition.description,
        "ki_keywords": definition.keywords,
        "ki_fp_filters": definition.fp_filters,
    }
    seen_fields: set[str] = set()
    template_pins: list[ListNode] = []

    for item in node.items:
        head = _head(item)

        if head == "property":
            key = item.items[1].value

            if key in wanted:
                item.items[2] = Atom(wanted[key], quoted=True)
                seen_fields.add(key)
        elif head == "symbol":
            item.items[1] = Atom(item.items[1].value.replace(old_name, definition.name, 1), quoted=True)

            for child in item.items:
                if _head(child) == "pin":
                    template_pins.append((item, child))

    for key, value in wanted.items():
        if key not in seen_fields and value:
            node.items.insert(2, parse(f"(property {_q(key)} {_q(value)} (at 0 0 0) {_effects(hide=True)})"))

    groups: dict[str, list[PinDef]] = {}

    for pin in definition.pins:
        groups.setdefault(pin.name, []).append(pin)

    visible = {}

    for unit, pin in template_pins:
        name = next(child.items[1].value for child in pin.items if _head(child) == "name")
        hidden = any(_head(child) == "hide" for child in pin.items)

        if not hidden and name in groups and name not in visible:
            visible[name] = (unit, pin)

    if set(visible) != set(groups):
        raise SymbolError(
            f"{definition.name}: template {old_name} has visible pins {sorted(visible)}, "
            f"pin table needs {sorted(groups)}"
        )

    # Drop every template pin, then add the table's pins at the visible
    # template pin of their name.
    for unit, pin in template_pins:
        unit.items.remove(pin)

    for name, pins in groups.items():
        unit, pin = visible[name]

        for index, definition_pin in enumerate(pins):
            new = copy.deepcopy(pin)
            new.items[1] = Atom(definition_pin.type if index == 0 else "passive")

            for child in new.items:
                if _head(child) == "number":
                    child.items[1] = Atom(definition_pin.number, quoted=True)

            if index > 0:
                position = next(i for i, child in enumerate(new.items) if _head(child) == "length") + 1
                new.items.insert(position, parse("(hide yes)"))

            unit.items.append(new)

    return node


def library(symbols: list[ListNode], generator: str = "kigen") -> str:
    """A ``.kicad_sym`` library holding ``symbols`` in the order given."""
    header = ListNode([
        Atom("kicad_symbol_lib"),
        parse(f"(version {LIBRARY_VERSION})"),
        parse(f"(generator {_q(generator)})"),
        parse('(generator_version "9.0")'),
        *symbols,
    ])
    return dumps(header)
