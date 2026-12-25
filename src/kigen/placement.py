"""Placing footprints on a board: fixed parts where the design puts them,
the rest as near as possible to the pads they connect to.

A :class:`Placer` keeps, for each side, the courtyard boxes already on the
board, and refuses any placement whose courtyard leaves the outline (less
its corners' keep-outs) or overlaps another on the same side.  Courtyards
are compared as their bounding boxes, which is conservative: what the
placer accepts, KiCad's ``courtyards_overlap`` check accepts.

``place_near`` looks for the free position nearest a target on a spiral of
grid points, trying each allowed side and rotation; ``place_connected``
takes the target from the placed pads the footprint shares nets with,
weighting each net by the inverse of its size, so a decoupling capacitor
lands by the pin it serves and not at the middle of a 100-pad ground net.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

from kigen import pcb
from kigen.netlist import Netlist
from kigen.sexpr import ListNode

Box = tuple[float, float, float, float]

# A hole's pad on the far side, grown like a courtyard (pad + 0.25 mm).
THROUGH_CLEARANCE = 0.25


class PlacementError(ValueError):
    pass


def _overlap(a: Box, b: Box, eps: float = 1e-6) -> bool:
    return a[0] < b[2] - eps and b[0] < a[2] - eps and a[1] < b[3] - eps and b[1] < a[3] - eps


def _inside(inner: Box, outer: Box, eps: float = 1e-6) -> bool:
    return (inner[0] >= outer[0] - eps and inner[1] >= outer[1] - eps
            and inner[2] <= outer[2] + eps and inner[3] <= outer[3] + eps)


@dataclass
class Footprint:
    """What the placer needs of a footprint: courtyard box and pads."""

    ref: str
    lib_id: str
    box: Box                                   # footprint coordinates, top side
    pads: list[tuple[str, float, float]]       # number, x, y (footprint coordinates)
    through: list[Box] = field(default_factory=list)  # lead and peg holes: the far side's room, as a courtyard
    copper: list[tuple[Box, bool, bool]] = field(default_factory=list)  # pad copper boxes: on its own side, on the far side

    def leadless_fine_pitch(self, max_pitch: float = 0.5) -> bool:
        """Pads at ``max_pitch`` or finer and no leads out (LGA, QFN, DFN):
        its signal pads (narrower than 0.5 mm) are all under 1 mm long, so
        tracks leave them only round the part's edge."""
        signal = [(b[2] - b[0], b[3] - b[1], (b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
                  for b, own, _ in self.copper if own and min(b[2] - b[0], b[3] - b[1]) < 0.5]
        if len(signal) < 6 or any(max(w, h) > 1.0 for w, h, _, _ in signal):
            return False
        return min(math.hypot(a[2] - b[2], a[3] - b[3]) for i, a in enumerate(signal)
                   for b in signal[i + 1:]) <= max_pitch + 1e-6

    @classmethod
    def load(cls, ref: str, lib_id: str, libraries: dict[str, Path], *, silk_gap: float = 0.0) -> "Footprint":
        node = pcb.load_footprint(lib_id, libraries)
        return cls.from_node(ref, lib_id, node, silk_gap=silk_gap)

    @classmethod
    def from_node(cls, ref: str, lib_id: str, node: ListNode, *, silk_gap: float = 0.0) -> "Footprint":
        """``silk_gap`` > 0 grows the box to hold the silkscreen graphics
        padded by half the gap, so footprints whose boxes do not overlap
        keep their silkscreen ``silk_gap`` apart."""
        pads = []
        through: list[Box] = []
        copper: list[tuple[Box, bool, bool]] = []
        for pad in pcb._children(node, "pad"):
            at = pcb._child(pad, "at")
            x, y = float(at.items[1].value), float(at.items[2].value)
            pads.append((pad.items[1].value, x, y))
            size = pcb._child(pad, "size")
            w, h = float(size.items[1].value) / 2, float(size.items[2].value) / 2
            angle = float(at.items[3].value) % 180 if len(at.items) > 3 else 0.0
            if abs(angle - 90) < 1e-6:
                w, h = h, w
            elif angle > 1e-6:
                w = h = math.hypot(w, h)
            layers = pcb._child(pad, "layers")
            names = {item.value for item in layers.items[1:]} if layers is not None else set()
            both = bool(names & {"*.Cu", "F&B.Cu"})
            own, far = both or "F.Cu" in names, both or "B.Cu" in names
            copper.append(((x - w, y - h, x + w, y + h), own, far))
            if far and names & {"*.Mask", "B.Mask"}:
                # Open copper on the far side: a lead or peg through the
                # board, or an exposed pad there.  The far side keeps clear
                # of it as of a courtyard.  A tented via (copper only) needs
                # just copper clearance there, which ``copper`` gives.
                r = max(w, h) + THROUGH_CLEARANCE
                through.append((x - r, y - r, x + r, y + r))
        box = pcb.courtyard_box(node)
        if silk_gap > 0:
            silk = silk_box(node)
            if silk is not None:
                g = silk_gap / 2
                box = (min(box[0], silk[0] - g), min(box[1], silk[1] - g),
                       max(box[2], silk[2] + g), max(box[3], silk[3] + g))
        return cls(ref, lib_id, box, pads, through, copper)


def silk_box(library_fp: ListNode, side: str = "F") -> Box | None:
    """The extent of a library footprint's silkscreen graphics (with their
    stroke width), in footprint coordinates; None when it has none.  Text
    is left out: the boards hide reference text on the silkscreen."""
    xs: list[float] = []
    ys: list[float] = []
    for item in library_fp.items:
        head = pcb._head(item)
        if head not in ("fp_line", "fp_rect", "fp_poly", "fp_circle", "fp_arc"):
            continue
        layer = pcb._child(item, "layer")
        if layer is None or layer.items[1].value != f"{side}.SilkS":
            continue
        stroke = pcb._child(item, "stroke")
        width = pcb._child(stroke, "width") if stroke is not None else None
        w = float(width.items[1].value) / 2 if width is not None else 0.0
        if head == "fp_circle":
            cx, cy = (float(v.value) for v in pcb._child(item, "center").items[1:3])
            ex, ey = (float(v.value) for v in pcb._child(item, "end").items[1:3])
            r = math.hypot(ex - cx, ey - cy) + w
            xs += [cx - r, cx + r]
            ys += [cy - r, cy + r]
            continue
        for x, y in pcb._points(item):
            xs += [x - w, x + w]
            ys += [y - w, y + w]
    if not xs:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def pad_position(fp: Footprint, x: float, y: float, placement: pcb.Placement) -> tuple[float, float]:
    """Where a footprint-coordinate point lands on the board."""
    if placement.back:
        y = -y
    dx, dy = pcb.rotate(x, y, placement.rotation)
    return (placement.x + dx, placement.y + dy)


@dataclass
class Placer:
    """Courtyard bookkeeping for one board."""

    outline: Box                                   # board edge (xmin, ymin, xmax, ymax)
    footprints: dict[str, Footprint]
    netlist: Netlist | None = None
    # (box, side "F"/"B"/"both"[, refs the keep-out does not apply to])
    keepouts: list[tuple] = field(default_factory=list)
    margin: float = 0.0                            # courtyard to edge
    grid: float = 0.1
    via_cost: float = 1.0                          # mm of wire a change of side is worth
    copper_clearance: float = 0.2                  # pad to a far part's through pad
    placements: dict[str, pcb.Placement] = field(default_factory=dict)
    edge_exempt: dict[str, Box] = field(default_factory=dict)  # ref -> box allowed beyond the edge
    # Room for escape routing: the courtyard of a leadless fine-pitch part
    # (Footprint.leadless_fine_pitch) is grown by this, so other parts'
    # pads keep that much more from its pads than courtyards alone give.
    escape: float = 0.0
    _boxes: dict[str, list[tuple[str, Box]]] = field(default_factory=lambda: {"F": [], "B": []})

    CELL = 2.0  # spatial hash cell, mm

    def __post_init__(self) -> None:
        self._relative: dict[tuple[str, float, bool], Box] = {}
        self._cells: dict[tuple[str, int, int], list[tuple[str, Box]]] = {}
        self._copper: dict[tuple[str, int, int], list[tuple[str, Box]]] = {}
        self._pads_on: dict[str, list[tuple[str, float, float]]] = {}  # net -> placed pads (ref, x, y)
        self._nets_of: dict[str, dict[str, str]] = {}
        self._net_size: dict[str, int] = {}
        self._pintype: dict[tuple[str, str], str] = {}
        if self.netlist is not None:
            for net in self.netlist.nets:
                self._net_size[net.name] = len(net.nodes)
                for node in net.nodes:
                    self._nets_of.setdefault(node.ref, {})[node.pin] = net.name
                    self._pintype[(node.ref, node.pin)] = (node.pintype or "").split("+")[0]

    # -- queries --------------------------------------------------------------

    @property
    def usable(self) -> Box:
        m = self.margin
        return (self.outline[0] + m, self.outline[1] + m, self.outline[2] - m, self.outline[3] - m)

    def box_of(self, ref: str, placement: pcb.Placement | None = None) -> Box:
        placement = placement or self.placements[ref]
        key = (ref, placement.rotation % 360, placement.back)
        relative = self._relative.get(key)
        if relative is None:
            relative = pcb.placed_box(self.footprints[ref].box,
                                      pcb.Placement(ref, 0.0, 0.0, placement.rotation, placement.back))
            if self.escape > 0 and self.footprints[ref].leadless_fine_pitch():
                e = self.escape
                relative = (relative[0] - e, relative[1] - e, relative[2] + e, relative[3] + e)
            self._relative[key] = relative
        x, y = placement.x, placement.y
        return (relative[0] + x, relative[1] + y, relative[2] + x, relative[3] + y)

    def copper_boxes(self, ref: str, placement: pcb.Placement) -> list[tuple[str, Box]]:
        """``ref``'s pad copper as (side, board box), on each side it has
        copper."""
        side = "B" if placement.back else "F"
        far = "F" if placement.back else "B"
        found = []
        for box, own, other in self.footprints[ref].copper:
            placed = pcb.placed_box(box, placement)
            if own:
                found.append((side, placed))
            if other:
                found.append((far, placed))
        return found

    def through_boxes(self, ref: str, placement: pcb.Placement) -> list[Box]:
        return [pcb.placed_box(hole, placement) for hole in self.footprints[ref].through]

    def _cell_keys(self, side: str, box: Box):
        c = self.CELL
        for i in range(math.floor(box[0] / c), math.floor(box[2] / c) + 1):
            for j in range(math.floor(box[1] / c), math.floor(box[3] / c) + 1):
                yield (side, i, j)

    def fits(self, ref: str, placement: pcb.Placement, *, ignore_edge: bool = False) -> str | None:
        """Why ``placement`` does not fit, or None."""
        box = self.box_of(ref, placement)
        side = "B" if placement.back else "F"
        if not ignore_edge and not _inside(box, self.usable):
            return "outside the board"
        for key in self._cell_keys(side, box):
            for other, other_box in self._cells.get(key, ()):
                if other != ref and _overlap(box, other_box):
                    return f"overlaps {other}"
        far = "F" if side == "B" else "B"
        for hole in self.through_boxes(ref, placement):
            for key in self._cell_keys(far, hole):
                for other, other_box in self._cells.get(key, ()):
                    if other != ref and _overlap(hole, other_box):
                        return f"its holes meet {other} on the far side"
        c = self.copper_clearance
        for copper_side, pad in self.copper_boxes(ref, placement):
            grown = (pad[0] - c, pad[1] - c, pad[2] + c, pad[3] + c)
            for key in self._cell_keys(copper_side, grown):
                for other, other_pad in self._copper.get(key, ()):
                    if other != ref and _overlap(grown, other_pad):
                        return f"its copper meets {other}'s on {copper_side}.Cu"
        for keepout, keep_side, *exempt in self.keepouts:
            if exempt and ref in exempt[0]:
                continue
            if keep_side in (side, "both") and _overlap(box, keepout):
                return "in a keep-out"
        return None

    def pads(self, ref: str) -> list[tuple[str, float, float]]:
        """A placed footprint's pads in board coordinates."""
        fp, placement = self.footprints[ref], self.placements[ref]
        return [(number, *pad_position(fp, x, y, placement)) for number, x, y in fp.pads]

    def nets(self, ref: str) -> dict[str, str]:
        return self._nets_of.get(ref, {})

    # -- placing --------------------------------------------------------------

    def fix(self, ref: str, x: float, y: float, rotation: float = 0.0, back: bool = False,
            *, beyond_edge: bool = False) -> pcb.Placement:
        """Put ``ref`` exactly here, or raise.  ``beyond_edge`` lets the
        courtyard cross the outline (a connector that overhangs it)."""
        placement = pcb.Placement(ref, x, y, rotation, back)
        reason = self.fits(ref, placement, ignore_edge=beyond_edge)
        if reason:
            raise PlacementError(f"{ref} at ({x:g}, {y:g}) {'B' if back else 'F'}: {reason}")
        self._commit(ref, placement)
        return placement

    def flush(self, ref: str, *, x: float | None = None, y: float | None = None,
              left: bool = False, right: bool = False, top: bool = False, bottom: bool = False,
              rotation: float = 0.0, back: bool = False) -> pcb.Placement:
        """Fix ``ref`` with its box against the usable area's named edge(s);
        ``x``/``y`` give the other coordinate."""
        box = self.box_of(ref, pcb.Placement(ref, 0.0, 0.0, rotation, back))
        usable = self.usable
        if left:
            x = usable[0] - box[0]
        if right:
            x = usable[2] - box[2]
        if top:
            y = usable[1] - box[1]
        if bottom:
            y = usable[3] - box[3]
        if x is None or y is None:
            raise ValueError("flush needs both coordinates")
        return self.fix(ref, round(x, 4), round(y, 4), rotation, back)

    def facing(self, edge: str, back: bool) -> float:
        """The rotation that turns a footprint's +y towards ``edge``
        ("left", "right", "top" = smaller y, "bottom")."""
        want = {"left": (-1, 0), "right": (1, 0), "top": (0, -1), "bottom": (0, 1)}[edge]
        for rotation in (0, 90, 180, 270):
            fp = Footprint("", "", (0, 0, 0, 0), [])
            x, y = pad_position(fp, 0.0, 1.0, pcb.Placement("", 0.0, 0.0, rotation, back))
            if abs(x - want[0]) < 1e-9 and abs(y - want[1]) < 1e-9:
                return rotation
        raise AssertionError(edge)

    def at_edge(self, ref: str, edge: str, along: float, *, back: bool = False,
                edge_line: float | None = None) -> pcb.Placement:
        """Fix ``ref`` with its +y side towards ``edge`` and its origin at
        ``along`` on the other axis: flush with the usable area, or, with
        ``edge_line`` (the footprint y of the board edge the part's drawing
        gives, e.g. a USB receptacle's), with that line on the board edge."""
        rotation = self.facing(edge, back)
        if edge_line is None:
            sides = {edge: True}
            if edge in ("left", "right"):
                return self.flush(ref, y=along, rotation=rotation, back=back, **sides)
            return self.flush(ref, x=along, rotation=rotation, back=back, **sides)
        o = self.outline
        depth = edge_line
        x, y = {"left": (o[0] + depth, along), "right": (o[2] - depth, along),
                "top": (along, o[1] + depth), "bottom": (along, o[3] - depth)}[edge]
        return self.fix(ref, x, y, rotation, back, beyond_edge=True)

    def _commit(self, ref: str, placement: pcb.Placement) -> None:
        if ref in self.placements:
            raise PlacementError(f"{ref} is already placed")
        self.placements[ref] = placement
        side, box = ("B" if placement.back else "F"), self.box_of(ref, placement)
        self._boxes[side].append((ref, box))
        for key in self._cell_keys(side, box):
            self._cells.setdefault(key, []).append((ref, box))
        for copper_side, pad in self.copper_boxes(ref, placement):
            for key in self._cell_keys(copper_side, pad):
                self._copper.setdefault(key, []).append((ref, pad))
        far = "F" if side == "B" else "B"
        for hole in self.through_boxes(ref, placement):
            self._boxes[far].append((ref, hole))
            for key in self._cell_keys(far, hole):
                self._cells.setdefault(key, []).append((ref, hole))
        for number, x, y in self.pads(ref):
            net = self.nets(ref).get(number)
            if net is not None:
                self._pads_on.setdefault(net, []).append((ref, x, y, placement.back))

    def remove(self, ref: str) -> None:
        placement = self.placements.pop(ref)
        side = "B" if placement.back else "F"
        for side in ("F", "B"):
            self._boxes[side] = [(r, b) for r, b in self._boxes[side] if r != ref]
        for grid in (self._cells, self._copper):
            for entries in grid.values():
                entries[:] = [entry for entry in entries if entry[0] != ref]
        for net, pads in self._pads_on.items():
            pads[:] = [pad for pad in pads if pad[0] != ref]

    def place_near(self, ref: str, target: tuple[float, float], *, sides: tuple[bool, ...] = (False, True),
                   rotations: tuple[float, ...] = (0, 90, 180, 270), max_radius: float = 60.0,
                   cost=None, slack: float = 0.0) -> pcb.Placement:
        """The free placement nearest ``target`` (the footprint origin as
        close as possible), trying ``sides`` (False = top) and
        ``rotations``.  ``cost(placement)`` may add to the distance."""
        best: tuple[float, pcb.Placement] | None = None
        step = self.grid
        tx, ty = round(target[0] / step) * step, round(target[1] / step) * step
        rings = int(max_radius / step)
        for ring in range(rings + 1):
            # Points on the square ring at Chebyshev distance ``ring``.
            if best is not None and ring * step - slack > best[0] + 1e-9:
                break
            for dx, dy in _ring(ring):
                x, y = tx + dx * step, ty + dy * step
                distance = math.hypot(x - target[0], y - target[1])
                if best is not None and distance - slack >= best[0]:
                    continue
                for back in sides:
                    for rotation in rotations:
                        placement = pcb.Placement(ref, round(x, 4), round(y, 4), rotation, back)
                        if self.fits(ref, placement):
                            continue
                        total = distance + (cost(placement) if cost else 0.0)
                        if best is None or total < best[0]:
                            best = (total, placement)
        if best is None:
            raise PlacementError(f"no room for {ref} within {max_radius} mm of {target}")
        self._commit(ref, best[1])
        return best[1]

    def _weight(self, net: str) -> float:
        return 1.0 / max(self._net_size.get(net, 2) - 1, 1)

    def connected_target(self, ref: str, ignore: set[str] = frozenset()) -> tuple[float, float] | None:
        """The weighted centre of the placed pads ``ref`` shares nets with."""
        sx = sy = total = 0.0
        for net in set(self.nets(ref).values()) - set(ignore):
            weight = self._weight(net)
            for other, x, y, _ in self._pads_on.get(net, ()):
                if other != ref:
                    sx, sy, total = sx + weight * x, sy + weight * y, total + weight
        if total == 0:
            return None
        return (sx / total, sy / total)

    def wire_length(self, ref: str, placement: pcb.Placement, ignore: set[str] = frozenset()) -> float:
        """Sum over ``ref``'s pads of the distance to the nearest placed pad
        of the same net, the larger nets counting less."""
        fp = self.footprints[ref]
        total = 0.0
        for number, x, y in fp.pads:
            net = self.nets(ref).get(number)
            if net is None or net in ignore:
                continue
            others = [(ox, oy, ob) for other, ox, oy, ob in self._pads_on.get(net, ()) if other != ref]
            if not others:
                continue
            px, py = pad_position(fp, x, y, placement)
            nearest = min(math.hypot(ox - px, oy - py) + (self.via_cost if ob != placement.back else 0.0)
                          for ox, oy, ob in others)
            total += nearest * self._weight(net) ** 0.5
        return total

    def place_connected(self, ref: str, *, ignore: set[str] = frozenset(), fallback=None,
                        sides: tuple[bool, ...] = (False, True), rotations=(0, 90, 180, 270),
                        max_radius: float = 60.0) -> pcb.Placement:
        """Place ``ref`` by the pads it connects to (``ignore``: nets such as
        GND that say nothing about where a part belongs)."""
        target = self.connected_target(ref, ignore) or fallback
        if target is None:
            raise PlacementError(f"{ref}: nothing placed to place it by")
        return self.place_near(ref, target, sides=sides, rotations=rotations, max_radius=max_radius,
                               cost=lambda p: 0.5 * self.wire_length(ref, p, ignore))

    # -- decoupling -----------------------------------------------------------

    def decoupling(self, ref: str, ground: set[str]) -> str | None:
        """The supply net of a decoupling capacitor: a two-pad part with one
        pad on a ground net and the other not."""
        nets = self.nets(ref)
        if len(self.footprints[ref].pads) != 2 or len(nets) != 2:
            return None
        grounded = [net for net in nets.values() if net in ground]
        others = [net for net in nets.values() if net not in ground]
        return others[0] if len(grounded) == 1 and len(others) == 1 else None

    def assign_pins(self, caps: list[str], ground: set[str], sheet_of: dict[str, str],
                    inductor_prefix: str = "L") -> dict[str, tuple[str, str]]:
        """A pin, (ref, pad number), for each decoupling capacitor, among the
        placed pads on its net that are not on two-pad passives (bar
        inductors).  Best first: an inductor's pad (a buck's output), a
        power input, a passive pin of a larger part (a crystal's load
        capacitors), any other pin; the capacitor's own sheet before the
        others; then the pin with fewest capacitors so far, and reference
        and pad order."""
        load: dict[tuple[str, str], int] = {}
        found: dict[str, tuple[str, str]] = {}
        for cap in caps:
            net = self.decoupling(cap, ground)
            if net is None:
                continue
            pins = set()
            for other, x, y, _ in self._pads_on.get(net, ()):
                fp = self.footprints[other]
                inductor = other.startswith(inductor_prefix) and len(fp.pads) == 2
                if other == cap or (len(fp.pads) <= 2 and not inductor):
                    continue
                for number, px, py in self.pads(other):
                    if abs(px - x) < 1e-9 and abs(py - y) < 1e-9 and self.nets(other).get(number) == net:
                        pins.add((other, number))
                        break
            if not pins:
                continue

            def rank(pin: tuple[str, str]):
                other, number = pin
                inductor = other.startswith(inductor_prefix) and len(self.footprints[other].pads) == 2
                kind = self._pintype.get(pin, "")
                role = 0 if inductor else 1 if kind == "power_in" else 2 if kind == "passive" else 3
                return (sheet_of.get(other) != sheet_of.get(cap), role, load.get(pin, 0),
                        pcb._ref_key(other), _pad_key(number))

            pick = min(pins, key=rank)
            load[pick] = load.get(pick, 0) + 1
            found[cap] = pick
        return found

    def place_by_pin(self, ref: str, pin: tuple[str, str], net: str, *,
                     sides: tuple[bool, ...] = (False, True), max_radius: float = 60.0) -> pcb.Placement:
        """Place ``ref`` with its pad on ``net`` as near the pin as it fits
        (a change of side costs ``via_cost``)."""
        other, number = pin
        target = next((x, y) for n, x, y in self.pads(other) if n == number)
        other_back = self.placements[other].back
        fp = self.footprints[ref]
        mine = [(x, y) for n, x, y in fp.pads if self.nets(ref).get(n) == net]

        def cost(p: pcb.Placement) -> float:
            px, py = pad_position(fp, *mine[0], p)
            # The origin's distance (place_near's own term) is replaced by the pad's.
            return (math.hypot(px - target[0], py - target[1]) - math.hypot(p.x - target[0], p.y - target[1])
                    + (self.via_cost if p.back != other_back else 0.0))

        reach = math.hypot(*mine[0])
        return self.place_near(ref, target, sides=sides, max_radius=max_radius, cost=cost, slack=reach)

    def pin_cost(self, ref: str, pin: tuple[str, str], net: str,
                 placement: pcb.Placement | None = None) -> float:
        """Distance from ``ref``'s pad on ``net`` to ``pin``, plus a via if
        they are on different sides."""
        placement = placement or self.placements[ref]
        fp = self.footprints[ref]
        mine = next((x, y) for n, x, y in fp.pads if self.nets(ref).get(n) == net)
        px, py = pad_position(fp, *mine, placement)
        other, number = pin
        tx, ty = next((x, y) for n, x, y in self.pads(other) if n == number)
        return math.hypot(px - tx, py - ty) + (self.via_cost if placement.back != self.placements[other].back else 0.0)

    def refine(self, pins: dict[str, tuple[str, str]], ground: set[str], interchangeable,
               passes: int = 4) -> float:
        """Improve the capacitors' placement after a greedy pass: swap the
        places of interchangeable ones (``interchangeable(a, b)``: same
        footprint and value) on one side when that brings them nearer their
        pins, and lift and re-place each by its pin on its side.  Sides stay
        as the greedy pass chose them (a floorplan may have fixed them).
        Returns the total pin cost."""
        caps = [cap for cap in pins if cap in self.placements]
        nets = {cap: self.decoupling(cap, ground) for cap in caps}

        def total() -> float:
            return sum(self.pin_cost(c, pins[c], nets[c]) for c in caps)

        def swapped(a: str, b: str, pa: pcb.Placement, pb: pcb.Placement) -> float:
            return (self.pin_cost(a, pins[a], nets[a], pcb.Placement(a, pb.x, pb.y, pb.rotation, pb.back))
                    + self.pin_cost(b, pins[b], nets[b], pcb.Placement(b, pa.x, pa.y, pa.rotation, pa.back)))

        best = total()
        for _ in range(passes):
            for i, a in enumerate(caps):
                for b in caps[i + 1:]:
                    pa, pb = self.placements[a], self.placements[b]
                    if pa.back != pb.back or not interchangeable(a, b):
                        continue
                    now = self.pin_cost(a, pins[a], nets[a]) + self.pin_cost(b, pins[b], nets[b])
                    if swapped(a, b, pa, pb) < now - 1e-6:
                        self.remove(a)
                        self.remove(b)
                        self._commit(a, pcb.Placement(a, pb.x, pb.y, pb.rotation, pb.back))
                        self._commit(b, pcb.Placement(b, pa.x, pa.y, pa.rotation, pa.back))
            for cap in sorted(caps, key=lambda c: -self.pin_cost(c, pins[c], nets[c])):
                old = self.placements[cap]
                before = self.pin_cost(cap, pins[cap], nets[cap])
                self.remove(cap)
                self.place_by_pin(cap, pins[cap], nets[cap], sides=(old.back,))
                if self.pin_cost(cap, pins[cap], nets[cap]) > before + 1e-6:
                    self.remove(cap)
                    self._commit(cap, old)
            now = total()
            if now > best - 1e-3:
                best = min(best, now)
                break
            best = now
        return best

    # -- checks ---------------------------------------------------------------

    def overlaps(self) -> list[tuple[str, str]]:
        found = []
        for side in ("F", "B"):
            boxes = self._boxes[side]
            for i, (a, box_a) in enumerate(boxes):
                for b, box_b in boxes[i + 1:]:
                    if a != b and _overlap(box_a, box_b):
                        found.append((a, b))
        return found

    def utilisation(self) -> dict[str, float]:
        area = (self.outline[2] - self.outline[0]) * (self.outline[3] - self.outline[1])
        return {side: sum((b[2] - b[0]) * (b[3] - b[1]) for _, b in boxes) / area
                for side, boxes in self._boxes.items()}


def served_pins(netlist: Netlist, field_name: str) -> dict[str, tuple[str, str]]:
    """The pins capacitors name in a field ``"<symbol uuid>:<pin number>"``:
    capacitor reference -> (reference, pin number) of the part with that
    symbol uuid in the capacitor's own sheet instance."""
    by_path = {c.uuid_path: c.ref for c in netlist.components if c.uuid_path}
    found = {}
    for component in netlist.components:
        link = component.fields.get(field_name)
        if not link:
            continue
        uuid, _, pin = link.partition(":")
        prefix = component.uuid_path.rsplit("/", 1)[0]
        target = by_path.get(f"{prefix}/{uuid}")
        if target is None:
            raise PlacementError(f"{component.ref}: {field_name} names no part of its sheet ({link})")
        found[component.ref] = (target, pin)
    return found


def _pad_key(number: str):
    return (0, int(number), "") if number.isdigit() else (1, 0, number)


def _ring(radius: int):
    if radius == 0:
        yield (0, 0)
        return
    for d in range(-radius, radius + 1):
        yield (d, -radius)
        yield (d, radius)
    for d in range(-radius + 1, radius):
        yield (-radius, d)
        yield (radius, d)
