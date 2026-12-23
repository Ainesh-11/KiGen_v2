"""Generate KiCad 9 footprints (``.kicad_mod``) from pad tables.

A footprint here is what a datasheet's land pattern drawing gives: pads
(number, centre, size, shape and layers) and the package body.  The rest
is derived, following KiCad's library conventions (KLC F5):

* F.Fab: the body outline with a chamfer at pin 1, and ``${REFERENCE}``.
* F.SilkS: the body outline grown until it clears every pad by
  ``silk_clearance``, broken where it would still cross one, and a pin-1
  mark outside the body.
* F.CrtYd: a rectangle around body and pads, ``courtyard_clearance`` out,
  on a 0.01 mm grid.

Coordinates are millimetres, KiCad's: x to the right, y down, seen from the
top of the board.  Several pads may share a number (one terminal drawn as
several pieces); pads with an empty number are stencil apertures and must
be on F.Paste only.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

COPPER = ("F.Cu", "F.Paste", "F.Mask")
COPPER_NO_PASTE = ("F.Cu", "F.Mask")
PASTE_ONLY = ("F.Paste",)

FAB_WIDTH = 0.1
SILK_WIDTH = 0.12
COURTYARD_WIDTH = 0.05


class FootprintError(ValueError):
    pass


@dataclass(frozen=True)
class Pad:
    number: str
    x: float
    y: float
    width: float
    height: float
    layers: tuple[str, ...] = COPPER
    radius: float = 0.0  # corner radius; 0 is a plain rectangle

    @property
    def box(self) -> tuple[float, float, float, float]:
        return (self.x - self.width / 2, self.y - self.height / 2, self.x + self.width / 2, self.y + self.height / 2)

    @property
    def is_copper(self) -> bool:
        return "F.Cu" in self.layers


@dataclass
class FootprintDef:
    name: str
    description: str
    pads: list[Pad]
    body: tuple[float, float]           # width, height, centred on the origin
    pin1: str = "1"                     # the pad whose corner gets the pin-1 marks
    tags: str = ""
    datasheet: str = ""
    courtyard_clearance: float = 0.25
    silk_clearance: float = 0.2
    extra_fields: dict[str, str] = field(default_factory=dict)
    # Pads of different numbers (nets) that are meant to touch, such as a
    # shunt's Kelvin sense pads on its power pads: KiCad's net-tie groups.
    net_ties: list[tuple[str, ...]] = field(default_factory=list)


def _f(value: float) -> str:
    text = f"{round(value, 6):.6f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def _q(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _round_out(value: float, step: float = 0.01) -> float:
    return math.ceil(round(value / step, 6)) * step


def validate(definition: FootprintDef) -> None:
    copper = [pad for pad in definition.pads if pad.is_copper]

    if not copper:
        raise FootprintError(f"{definition.name}: no copper pads")

    for pad in definition.pads:
        if pad.width <= 0 or pad.height <= 0:
            raise FootprintError(f"{definition.name}: pad {pad.number!r} has no area")

        if pad.radius < 0 or pad.radius > min(pad.width, pad.height) / 2 + 1e-9:
            raise FootprintError(f"{definition.name}: pad {pad.number!r} radius out of range")

        if not pad.number and pad.layers != PASTE_ONLY:
            raise FootprintError(f"{definition.name}: an unnumbered pad must be a paste aperture (F.Paste only)")

        if pad.number and not pad.is_copper:
            raise FootprintError(f"{definition.name}: numbered pad {pad.number!r} has no copper")

    if not any(pad.number == definition.pin1 for pad in copper):
        raise FootprintError(f"{definition.name}: no pad {definition.pin1!r} for the pin-1 mark")

    numbers = {pad.number for pad in copper}

    for group in definition.net_ties:
        if len(group) < 2 or not set(group) <= numbers:
            raise FootprintError(f"{definition.name}: net tie {group} needs two or more of the pads")

    tied = {frozenset((a, b)) for group in definition.net_ties for a in group for b in group if a != b}

    # Pads of two numbers may touch (pieces of one terminal, or a net tie)
    # but not overlap, unless they are tied.
    for i, a in enumerate(copper):
        for b in copper[i + 1:]:
            if a.number != b.number and frozenset((a.number, b.number)) not in tied \
                    and _overlap(a.box, b.box) > 1e-9:
                raise FootprintError(f"{definition.name}: pads {a.number} and {b.number} overlap")


def _overlap(a, b) -> float:
    """Overlap area of two boxes (0 when they only touch)."""
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return max(w, 0) * max(h, 0)


def copper_box(definition: FootprintDef) -> tuple[float, float, float, float]:
    boxes = [pad.box for pad in definition.pads if pad.is_copper]
    return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))


def courtyard(definition: FootprintDef) -> tuple[float, float, float, float]:
    bw, bh = definition.body
    box = copper_box(definition)
    c = definition.courtyard_clearance
    return (
        -_round_out(max(bw / 2, -box[0]) + c), -_round_out(max(bh / 2, -box[1]) + c),
        _round_out(max(bw / 2, box[2]) + c), _round_out(max(bh / 2, box[3]) + c),
    )


def _clip(start: float, end: float, blocked: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """The parts of [start, end] outside every blocked interval."""
    pieces = [(start, end)]

    for lo, hi in blocked:
        pieces = [p for a, b in pieces for p in ((a, min(b, lo)), (max(a, hi), b)) if p[1] - p[0] > 1e-9]

    return [p for p in pieces if p[1] - p[0] >= 0.1]  # drop slivers


def silk_lines(definition: FootprintDef) -> list[tuple[float, float, float, float]]:
    """Body outline segments on F.SilkS, each clear of all copper."""
    bw, bh = definition.body
    gap = definition.silk_clearance + SILK_WIDTH / 2
    half_w, half_h = bw / 2 + SILK_WIDTH / 2, bh / 2 + SILK_WIDTH / 2
    boxes = [pad.box for pad in definition.pads if pad.is_copper]
    lines = []

    for y in (-half_h, half_h):
        blocked = [(b[0] - gap, b[2] + gap) for b in boxes if b[1] - gap < y < b[3] + gap]
        lines += [(a, y, b, y) for a, b in _clip(-half_w, half_w, blocked)]

    for x in (-half_w, half_w):
        blocked = [(b[1] - gap, b[3] + gap) for b in boxes if b[0] - gap < x < b[2] + gap]
        lines += [(x, a, x, b) for a, b in _clip(-half_h, half_h, blocked)]

    return lines


def pin1_corner(definition: FootprintDef) -> tuple[float, float]:
    """The body corner nearest to pin 1 (signs of x and y)."""
    pad = next(p for p in definition.pads if p.number == definition.pin1 and p.is_copper)
    return (1.0 if pad.x > 0 else -1.0, 1.0 if pad.y > 0 else -1.0)


def pin1_mark(definition: FootprintDef) -> tuple[float, float, float, float]:
    """A short silk line outside the body at pin 1's corner, along the
    side pin 1 is nearer, clear of copper."""
    sx, sy = pin1_corner(definition)
    box = copper_box(definition)
    bw, bh = definition.body
    gap = definition.silk_clearance + SILK_WIDTH / 2
    # Outside both the body's silk outline and the copper.
    x = sx * max(bw / 2 + SILK_WIDTH / 2, (box[2] if sx > 0 else -box[0]) + gap)
    y = sy * max(bh / 2 + SILK_WIDTH / 2, (box[3] if sy > 0 else -box[1]) + gap)
    length = 0.5
    return (x, y, x, y - sy * length) if abs(x) - bw / 2 >= abs(y) - bh / 2 else (x, y, x - sx * length, y)


def _line(x1, y1, x2, y2, layer, width) -> str:
    return (f"\t(fp_line\n\t\t(start {_f(x1)} {_f(y1)})\n\t\t(end {_f(x2)} {_f(y2)})\n"
            f"\t\t(stroke\n\t\t\t(width {_f(width)})\n\t\t\t(type solid)\n\t\t)\n\t\t(layer {_q(layer)})\n\t)\n")


def _property(name, value, x, y, layer, hide=False) -> str:
    hidden = "\t\t(hide yes)\n" if hide else ""
    return (f"\t(property {_q(name)} {_q(value)}\n\t\t(at {_f(x)} {_f(y)} 0)\n\t\t(layer {_q(layer)})\n{hidden}"
            f"\t\t(effects\n\t\t\t(font\n\t\t\t\t(size 1 1)\n\t\t\t\t(thickness 0.15)\n\t\t\t)\n\t\t)\n\t)\n")


def _pad(pad: Pad) -> str:
    layers = " ".join(_q(layer) for layer in pad.layers)

    if pad.radius > 0:
        shape = "roundrect"
        ratio = f"\t\t(roundrect_rratio {_f(pad.radius / min(pad.width, pad.height))})\n"
    else:
        shape, ratio = "rect", ""

    return (f"\t(pad {_q(pad.number)} smd {shape}\n\t\t(at {_f(pad.x)} {_f(pad.y)})\n"
            f"\t\t(size {_f(pad.width)} {_f(pad.height)})\n\t\t(layers {layers})\n{ratio}\t)\n")


def footprint(definition: FootprintDef) -> str:
    """The ``.kicad_mod`` text of ``definition``."""
    validate(definition)
    bw, bh = definition.body
    court = courtyard(definition)
    parts = [
        f"(footprint {_q(definition.name)}\n\t(version 20241229)\n\t(generator \"kigen\")\n"
        f"\t(generator_version \"1\")\n\t(layer \"F.Cu\")\n",
        _property("Reference", "REF**", 0, court[1] - 0.7, "F.SilkS"),
        _property("Value", definition.name, 0, court[3] + 0.7, "F.Fab"),
        _property("Datasheet", definition.datasheet, 0, 0, "F.Fab", hide=True),
        _property("Description", definition.description, 0, 0, "F.Fab", hide=True),
    ]
    parts += [_property(key, value, 0, 0, "F.Fab", hide=True) for key, value in definition.extra_fields.items()]

    if definition.tags:
        parts.append(f"\t(tags {_q(definition.tags)})\n")

    parts.append("\t(attr smd)\n")

    if definition.net_ties:
        groups = " ".join(_q(", ".join(group)) for group in definition.net_ties)
        parts.append(f"\t(net_tie_pad_groups {groups})\n")

    # Fab: the body, chamfered at pin 1's corner.
    sx, sy = pin1_corner(definition)
    chamfer = min(0.25 * min(bw, bh), 0.5)
    corners = [(-bw / 2, -bh / 2), (bw / 2, -bh / 2), (bw / 2, bh / 2), (-bw / 2, bh / 2)]
    outline = []

    for cx, cy in corners:
        if (cx > 0) == (sx > 0) and (cy > 0) == (sy > 0):
            # Two points instead of the corner, in drawing order.
            a = (cx - math.copysign(chamfer, cx), cy)
            b = (cx, cy - math.copysign(chamfer, cy))
            outline += [a, b] if (cx > 0) == (cy < 0) else [b, a]
        else:
            outline.append((cx, cy))

    for (x1, y1), (x2, y2) in zip(outline, outline[1:] + outline[:1]):
        parts.append(_line(x1, y1, x2, y2, "F.Fab", FAB_WIDTH))

    for line in silk_lines(definition) + [pin1_mark(definition)]:
        parts.append(_line(*line, "F.SilkS", SILK_WIDTH))

    x1, y1, x2, y2 = court
    for line in ((x1, y1, x2, y1), (x2, y1, x2, y2), (x2, y2, x1, y2), (x1, y2, x1, y1)):
        parts.append(_line(*line, "F.CrtYd", COURTYARD_WIDTH))

    parts.append(
        "\t(fp_text user \"${REFERENCE}\"\n\t\t(at 0 0 0)\n\t\t(layer \"F.Fab\")\n"
        f"\t\t(effects\n\t\t\t(font\n\t\t\t\t(size {_f(min(0.5, bw / 4))} {_f(min(0.5, bw / 4))})\n"
        f"\t\t\t\t(thickness {_f(min(0.5, bw / 4) * 0.15)})\n\t\t\t)\n\t\t)\n\t)\n"
    )
    parts += [_pad(pad) for pad in definition.pads]
    parts.append("\t(embedded_fonts no)\n)\n")
    return "".join(parts)


# -- a board to check footprints with KiCad's DRC --------------------------------------

_BOARD_LAYERS = '''	(layers
		(0 "F.Cu" signal)
		(2 "B.Cu" signal)
		(9 "F.Adhes" user "F.Adhesive")
		(11 "B.Adhes" user "B.Adhesive")
		(13 "F.Paste" user)
		(15 "B.Paste" user)
		(5 "F.SilkS" user "F.Silkscreen")
		(7 "B.SilkS" user "B.Silkscreen")
		(1 "F.Mask" user)
		(3 "B.Mask" user)
		(17 "Dwgs.User" user "User.Drawings")
		(19 "Cmts.User" user "User.Comments")
		(25 "Edge.Cuts" user)
		(27 "Margin" user)
		(31 "F.CrtYd" user "F.Courtyard")
		(29 "B.CrtYd" user "B.Courtyard")
		(35 "F.Fab" user)
		(33 "B.Fab" user)
	)
'''


def check_board(placements: list[tuple[str, float, float, dict[str, str]]]) -> str:
    """A minimal ``.kicad_pcb`` holding the given footprints, for
    ``kicad-cli pcb drc``.  Each placement is ``(kicad_mod text, x, y,
    {pad number: net})``: pads of one terminal get one net, so DRC checks
    that touching copper belongs together and everything else is apart."""
    nets = sorted({net for *_, mapping in placements for net in mapping.values()})
    index = {net: i + 1 for i, net in enumerate(nets)}
    out = [
        '(kicad_pcb\n\t(version 20241229)\n\t(generator "kigen")\n\t(generator_version "1")\n'
        '\t(general\n\t\t(thickness 1.6)\n\t\t(legacy_teardrops no)\n\t)\n\t(paper "A4")\n',
        _BOARD_LAYERS,
        '\t(setup\n\t\t(pad_to_mask_clearance 0)\n\t\t(allow_soldermask_bridges_in_footprints no)\n\t)\n',
        '\t(net 0 "")\n',
        *(f'\t(net {i} {_q(net)})\n' for net, i in index.items()),
    ]

    for k, (text, x, y, mapping) in enumerate(placements):
        text = text.replace('\t(layer "F.Cu")\n',
                            f'\t(layer "F.Cu")\n\t(uuid "00000000-0000-0000-0000-{k:012d}")\n\t(at {_f(x)} {_f(y)})\n', 1)
        text = text.replace('"REF**"', f'"U{k + 1}"')

        def with_net(match, mapping=mapping):
            number, body = match.group(1), match.group(0)

            if number in mapping:
                net = mapping[number]
                body = body.replace("\t\t(layers", f"\t\t(net {index[net]} {_q(net)})\n\t\t(layers", 1)

            return body

        text = re.sub(r'\t\(pad "([^"]*)" smd.*?\n\t\)\n', with_net, text, flags=re.S)
        out.append("\t" + text.replace("\n", "\n\t").rstrip("\t"))

    xs = [x for _, x, _, _ in placements]
    ys = [y for _, _, y, _ in placements]
    out.append(
        f"\t(gr_rect\n\t\t(start {_f(min(xs) - 10)} {_f(min(ys) - 10)})\n\t\t(end {_f(max(xs) + 10)} {_f(max(ys) + 10)})\n"
        "\t\t(stroke\n\t\t\t(width 0.05)\n\t\t\t(type default)\n\t\t)\n\t\t(fill no)\n\t\t(layer \"Edge.Cuts\")\n\t)\n)\n"
    )
    return "".join(out)
