"""Copper that is not in a footprint: tracks, vias and zones.

KiGen writes these into a ``.kicad_pcb`` itself.  Routes come from a
Specctra session (``.ses``), the file an autorouter such as Freerouting
writes for a board exported as a Specctra design (``.dsn``); KiCad's own
"Import Specctra Session" reads the same file, and the tests compare the
two.  Zones (planes and pours) are written unfilled: KiCad's zone filler
fills them, as pcbnew does on "Fill all zones".
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from .copper import Keepout, Obstacles, PadCopper, Shape, distance
from .sexpr import Atom, ListNode, parse

__all__ = [
    "FanoutRules",
    "Outline",
    "fanout",
    "Track",
    "Via",
    "Zone",
    "Routes",
    "read_session",
    "track_node",
    "via_node",
    "zone_node",
    "net_class_clearance",
    "apply_fills",
    "fill_webs",
    "web_cut",
    "fill_keepout_node",
    "prepare_design",
    "hole_keepouts",
    "StitchRules",
    "stitch",
    "prune_dangling",
    "without_loops",
    "join_deeper",
    "drop_wiring",
    "stopped_nets",
    "run_freerouting",
    "FreeroutingStopped",
]


@dataclass(frozen=True)
class Track:
    net: str
    layer: str
    width: float
    start: tuple[float, float]
    end: tuple[float, float]


@dataclass(frozen=True)
class Via:
    net: str
    at: tuple[float, float]
    diameter: float
    drill: float
    layers: tuple[str, str] = ("F.Cu", "B.Cu")


@dataclass
class Zone:
    """A copper zone on one layer.  ``polygon`` in board millimetres."""

    net: str
    layer: str
    polygon: list[tuple[float, float]]
    clearance: float = 0.2
    min_thickness: float = 0.15
    thermal_gap: float = 0.25
    thermal_bridge_width: float = 0.3
    priority: int = 0
    connect: str = "thermal"  # thermal | solid | none
    name: str = ""
    # The routers keep other nets out of it (prepare_design's ``areas``):
    # copper whose fill a track across would cut in two.
    whole: bool = False


@dataclass
class Routes:
    tracks: list[Track] = field(default_factory=list)
    vias: list[Via] = field(default_factory=list)
    unplaced: list[PadCopper] = field(default_factory=list)  # fanout: pads with no room


# -- Specctra session ------------------------------------------------------------------

_UNITS = {"um": 1e-3, "mm": 1.0, "mil": 0.0254, "inch": 25.4, "cm": 10.0}
# KiCad names its via padstacks "Via[<first>-<last>]_<diameter>:<drill>_um"
# (layer indices in the DSN's layer order).
_VIA_NAME = re.compile(r"Via\[(\d+)-(\d+)\]_(\d+(?:\.\d+)?):(\d+(?:\.\d+)?)_um$")


def _value(item) -> str:
    return item.value if isinstance(item, Atom) else str(item)


def _child(node: ListNode, name: str) -> ListNode | None:
    for item in node.items[1:]:
        if isinstance(item, ListNode) and item.items and _value(item.items[0]) == name:
            return item
    return None


def _children(node: ListNode, name: str) -> list[ListNode]:
    return [item for item in node.items[1:]
            if isinstance(item, ListNode) and item.items and _value(item.items[0]) == name]


def _scale(resolution: ListNode | None) -> float:
    """Millimetres per session unit: ``(resolution um 10)`` is 0.1 um."""
    if resolution is None:
        return 1e-3
    unit, per = _value(resolution.items[1]), float(_value(resolution.items[2]))
    return _UNITS[unit] / per


def read_session(path: Path, layers: list[str]) -> Routes:
    """The wires and vias of a Specctra session.  ``layers`` are the board's
    copper layers in the design's order (F.Cu, In1.Cu, ..., B.Cu); session
    y grows upwards, KiCad's downwards."""
    root = parse(Path(path).read_text(encoding="utf-8"))
    routes_node = _child(root, "routes")
    if routes_node is None:
        raise ValueError(f"{path}: no routes")
    scale = _scale(_child(routes_node, "resolution"))

    def point(x, y) -> tuple[float, float]:
        return (round(float(_value(x)) * scale, 6), round(-float(_value(y)) * scale, 6))

    routes = Routes()
    network = _child(routes_node, "network_out")
    for net in _children(network, "net") if network is not None else []:
        name = _value(net.items[1])
        for wire in _children(net, "wire"):
            for path_node in _children(wire, "path"):
                layer, width = _value(path_node.items[1]), float(_value(path_node.items[2])) * scale
                coords = path_node.items[3:]
                points = [point(coords[i], coords[i + 1]) for i in range(0, len(coords) - 1, 2)]
                for a, b in zip(points, points[1:]):
                    if a != b:
                        routes.tracks.append(Track(name, layer, round(width, 6), a, b))
        for via in _children(net, "via"):
            padstack = _value(via.items[1])
            match = _VIA_NAME.match(padstack)
            if not match:
                raise ValueError(f"{path}: via padstack {padstack!r} is not one of KiCad's")
            first, last, diameter, drill = match.groups()
            routes.vias.append(Via(name, point(via.items[2], via.items[3]), float(diameter) / 1000,
                                   float(drill) / 1000, (layers[int(first)], layers[int(last)])))
    return routes


# -- board items ------------------------------------------------------------------------

def _n(value: float) -> Atom:
    text = f"{value:.6f}".rstrip("0").rstrip(".")
    return Atom("0" if text in ("", "-0") else text)


def _q(text: str) -> Atom:
    return Atom(text, quoted=True)


def _list(*items) -> ListNode:
    return ListNode([item if isinstance(item, (Atom, ListNode)) else Atom(str(item)) for item in items])


def track_node(track: Track, net_code: int, uuid: str, *, locked: bool = False) -> ListNode:
    """A ``segment``; ``locked`` ones an autorouter keeps as they are."""
    return _list("segment", _list("start", _n(track.start[0]), _n(track.start[1])),
                 _list("end", _n(track.end[0]), _n(track.end[1])), _list("width", _n(track.width)),
                 *([_list("locked", "yes")] if locked else []),
                 _list("layer", _q(track.layer)), _list("net", net_code), _list("uuid", _q(uuid)))


def via_node(via: Via, net_code: int, uuid: str, *, locked: bool = False) -> ListNode:
    return _list("via", _list("at", _n(via.at[0]), _n(via.at[1])), _list("size", _n(via.diameter)),
                 _list("drill", _n(via.drill)), _list("layers", _q(via.layers[0]), _q(via.layers[1])),
                 *([_list("locked", "yes")] if locked else []),
                 _list("net", net_code), _list("uuid", _q(uuid)))


def zone_node(zone: Zone, net_code: int, uuid: str) -> ListNode:
    connect = _list("connect_pads", _list("clearance", _n(zone.clearance)))
    if zone.connect != "thermal":
        connect.items.insert(1, Atom({"solid": "yes", "none": "no"}[zone.connect]))
    node = _list("zone", _list("net", net_code), _list("net_name", _q(zone.net)), _list("layer", _q(zone.layer)),
                 _list("uuid", _q(uuid)))
    if zone.name:
        node.items.append(_list("name", _q(zone.name)))
    node.items += [
        _list("hatch", "edge", "0.5"),
        *([_list("priority", zone.priority)] if zone.priority else []),
        connect,
        _list("min_thickness", _n(zone.min_thickness)),
        _list("filled_areas_thickness", "no"),
        _list("fill", "yes", _list("thermal_gap", _n(zone.thermal_gap)),
              # 0: KiCad removes every island not connected to the zone's net.
              _list("thermal_bridge_width", _n(zone.thermal_bridge_width)), _list("island_removal_mode", 0)),
        _list("polygon", _list("pts", *(_list("xy", _n(x), _n(y)) for x, y in zone.polygon))),
    ]
    return node


def apply_fills(zones: list[ListNode], filled_board: ListNode) -> int:
    """Copy KiCad's fill (the ``filled_polygon`` nodes, and the fill
    flag) from ``filled_board`` (a board KiCad's zone filler saved) into
    KiGen's own ``zones``, matched by uuid, so the board keeps KiGen's text
    with KiCad's fill.  Returns the number of zones filled."""
    fills = {}
    for node in filled_board.items:
        if isinstance(node, ListNode) and node.items and _value(node.items[0]) == "zone":
            uuid = _child(node, "uuid")
            polygons = _children(node, "filled_polygon")
            if uuid is not None and polygons:
                fills[_value(uuid.items[1])] = polygons
    done = 0
    for zone in zones:
        polygons = fills.get(_value(_child(zone, "uuid").items[1]))
        if polygons:
            zone.items = [item for item in zone.items
                          if not (isinstance(item, ListNode) and item.items
                                  and _value(item.items[0]) == "filled_polygon")] + polygons
            done += 1
    return done


def _seg_closest(a, b, c, d):
    """The nearest points of segments ab and cd, and their distance."""
    def onto(p, s0, s1):
        dx, dy = s1[0] - s0[0], s1[1] - s0[1]
        n = dx * dx + dy * dy
        t = 0.0 if n == 0 else max(0.0, min(1.0, ((p[0] - s0[0]) * dx + (p[1] - s0[1]) * dy) / n))
        return (s0[0] + t * dx, s0[1] + t * dy)

    def crosses():
        def side(p, q, r):
            return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
        return side(a, b, c) * side(a, b, d) < 0 and side(c, d, a) * side(c, d, b) < 0

    if crosses():
        return a, a, 0.0
    best = None
    for p, q in ((a, onto(a, c, d)), (b, onto(b, c, d)), (onto(c, a, b), c), (onto(d, a, b), d)):
        gap = math.dist(p, q)
        if best is None or gap < best[2]:
            best = (p, q, gap)
    return best


def _fill_rings(points: list[tuple[float, float]]) -> list[list[tuple[float, float]]]:
    """The rings of a KiCad fill polygon: KiCad stores an outline and its
    holes as one ring, each hole reached by a slit (an edge there and
    back); the slits are dropped and the rest walked into rings."""
    key = lambda p: (round(p[0], 6), round(p[1], 6))  # noqa: E731
    edges = [(key(points[i]), key(points[(i + 1) % len(points)])) for i in range(len(points))]
    edges = [e for e in edges if e[0] != e[1]]
    count: dict = {}
    for e in edges:
        count[e] = count.get(e, 0) + 1
    kept = [e for e in edges if (e[1], e[0]) not in count]
    out: dict = {}
    for e in kept:
        out.setdefault(e[0], []).append(e)
    rings = []
    while out:
        start = next(iter(out))
        ring, at = [], start
        while at in out:
            e = out[at].pop()
            if not out[at]:
                del out[at]
            ring.append(e[0])
            at = e[1]
        if len(ring) >= 3:
            rings.append(ring)
    return rings


def fill_webs(zone: ListNode, min_width: float, slack: float = 1e-3,
              covered: Callable[[str, str, tuple[float, float]], bool] | None = None) -> list[tuple[str, tuple, tuple, float]]:
    """Webs of a filled ``zone`` (a board node KiCad filled) narrower than
    ``min_width``: KiCad's fill keeps its clearance round each other net's
    via and track but leaves the copper between two such knockouts however
    thin it comes (KiCad's DRC: connection width).  Returns (layer, p, q,
    width): the web's narrowest place, p and q on its two edges, which lie
    on two different rings of the fill (holes, or a hole and the outline).
    ``covered(net, layer, point)`` says the zone's own net has copper there
    (a pad in a thermal relief, whose spokes part its knockout in four):
    KiCad measures the net's copper all together, so no web there."""
    net_name = _child(zone, "net_name")
    net = _value(net_name.items[1]) if net_name is not None else ""
    found = []
    for polygon in _children(zone, "filled_polygon"):
        layer = _value(_child(polygon, "layer").items[1])
        pts = [(float(_value(xy.items[1])), float(_value(xy.items[2])))
               for xy in _children(_child(polygon, "pts"), "xy")]
        rings = _fill_rings(pts)
        segments = [(r, a, b) for r, ring in enumerate(rings) for a, b in zip(ring, ring[1:] + ring[:1])]
        cell = max(min_width, 0.05)
        grid: dict = {}
        for i, (_, a, b) in enumerate(segments):
            for gx in range(math.floor((min(a[0], b[0]) - min_width) / cell), math.floor((max(a[0], b[0]) + min_width) / cell) + 1):
                for gy in range(math.floor((min(a[1], b[1]) - min_width) / cell), math.floor((max(a[1], b[1]) + min_width) / cell) + 1):
                    grid.setdefault((gx, gy), []).append(i)
        seen = set()
        for bucket in grid.values():
            for x in range(len(bucket)):
                for y in range(x + 1, len(bucket)):
                    i, j = bucket[x], bucket[y]
                    if (i, j) in seen:
                        continue
                    seen.add((i, j))
                    (ri, a, b), (rj, c, d) = segments[i], segments[j]
                    if ri == rj:
                        continue    # a ring's own narrows: KiCad's min_thickness takes those
                    p, q, gap = _seg_closest(a, b, c, d)
                    if slack < gap < min_width - slack and not (
                            covered and covered(net, layer, ((p[0] + q[0]) / 2, (p[1] + q[1]) / 2))):
                        found.append((layer, p, q, gap))
    # One per web: the narrowest of those near each other.
    found.sort(key=lambda w: w[3])
    webs: list = []
    for w in found:
        mid = ((w[1][0] + w[2][0]) / 2, (w[1][1] + w[2][1]) / 2)
        if not any(v[0] == w[0] and math.dist(mid, ((v[1][0] + v[2][0]) / 2, (v[1][1] + v[2][1]) / 2)) < 2 * min_width
                   for v in webs):
            webs.append(w)
    return webs


def web_cut(p, q, min_width: float, reach: float = 0.3) -> list[tuple[float, float]]:
    """A rectangle across the web from ``p`` to ``q``: ``reach`` past each
    edge (into the knockouts, where there is no copper) and twice
    ``min_width`` along the web."""
    gap = math.dist(p, q)
    ux, uy = ((q[0] - p[0]) / gap, (q[1] - p[1]) / gap) if gap > 0 else (1.0, 0.0)
    nx, ny = -uy, ux
    mx, my = (p[0] + q[0]) / 2, (p[1] + q[1]) / 2
    half_long, half_wide = gap / 2 + reach, min_width
    return [(mx + sx * half_long * ux + sy * half_wide * nx, my + sx * half_long * uy + sy * half_wide * ny)
            for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1))]


def fill_keepout_node(layer: str, polygon: list[tuple[float, float]], uuid: str, name: str = "") -> ListNode:
    """A rule area on ``layer`` that keeps zone fill out (tracks, vias and
    pads allowed)."""
    node = _list("zone", _list("net", 0), _list("net_name", _q("")), _list("layer", _q(layer)), _list("uuid", _q(uuid)))
    if name:
        node.items.append(_list("name", _q(name)))
    node.items += [
        _list("hatch", "edge", "0.5"),
        _list("connect_pads", _list("clearance", "0")),
        _list("min_thickness", "0.25"),
        _list("filled_areas_thickness", "no"),
        _list("keepout", _list("tracks", "allowed"), _list("vias", "allowed"), _list("pads", "allowed"),
              _list("copperpour", "not_allowed"), _list("footprints", "allowed")),
        _list("fill", _list("thermal_gap", "0.5"), _list("thermal_bridge_width", "0.5")),
        _list("polygon", _list("pts", *(_list("xy", _n(x), _n(y)) for x, y in polygon))),
    ]
    return node


def net_class_clearance(classes) -> Callable[[str, str], float]:
    """The clearance KiCad keeps between two nets: the larger of their net
    classes' (``kigen.pcb.NetClass`` list, ``Default`` first; patterns are
    KiCad's wildcards, the first class that matches wins)."""
    from fnmatch import fnmatchcase

    default = classes[0]
    known: dict[str, float] = {}

    def of(net: str) -> float:
        if net not in known:
            known[net] = next((c for c in classes[1:] if any(fnmatchcase(net, p) for p in c.patterns)),
                              default).clearance
        return known[net]

    return lambda a, b: max(of(a), of(b))


# -- plane fanout -----------------------------------------------------------------------

@dataclass(frozen=True)
class Outline:
    """A rectangular board outline with rounded corners."""

    x0: float
    y0: float
    x1: float
    y1: float
    corner_radius: float = 0.0

    def depth(self, p: tuple[float, float]) -> float:
        """How far inside the outline ``p`` is (negative: outside)."""
        cx, cy = (self.x0 + self.x1) / 2, (self.y0 + self.y1) / 2
        hx, hy = (self.x1 - self.x0) / 2, (self.y1 - self.y0) / 2
        r = self.corner_radius
        qx, qy = abs(p[0] - cx) - (hx - r), abs(p[1] - cy) - (hy - r)
        outside = math.hypot(max(qx, 0.0), max(qy, 0.0))
        return -(outside + min(max(qx, qy), 0.0) - r)


@dataclass(frozen=True)
class FanoutRules:
    via_diameter: float = 0.45
    via_drill: float = 0.2
    stub_width: float = 0.25
    hole_clearance: float = 0.2      # via drill edge to other-net copper
    hole_to_hole: float = 0.2        # via drill edge to another via's
    pad_hole_to_hole: float = 0.45   # via drill edge to a pad's drill
    edge_clearance: float = 0.2      # copper to board edge
    pad_gap: float = 0.1             # via copper to its own net's pads: no via in a pad
    joint_width: float = 0.1         # KiCad's minimum connection width: a via never just touches a pad
    max_stub: float = 2.5            # pad centre to via centre
    reuse: float = 1.2               # join a same-net via this near instead of adding one
    # A new via keeps this much copper between itself and its own net's
    # vias (two nearly touching leave a sliver KiCad reports as too narrow
    # a connection).
    same_net_via_gap: float = 0.15
    step: float = 0.05
    directions: int = 16
    # A via in the pad, where the pad holds it whole (the board house
    # fills and caps it: JLCPCB's default on 6-layer boards).
    via_in_pad: bool = False
    # Fine-pitch pins: the stub may first leave the pin straight outward
    # (away from its part's centre) to a knee up to this far past the pin's
    # end, then turn to the via: the usual QFN fan, where straight stubs
    # from neighbouring 0.4 mm pins block each other's vias.  0: no knee.
    knee: float = 0.0
    # Least clearance per layer, mm (heavier inner copper than outer): a
    # via has copper on every layer, so it keeps each layer's minimum.
    layer_minimum: dict[str, float] = field(default_factory=dict)
    # A pad may join a larger pad of its own part and net that holds a via
    # in its middle (a QFN's ground pins and its exposed pad) by a straight
    # stub, instead of a via of its own outside the pin ring, where it
    # blocks the signal pins' way out.  Needs via_in_pad.
    to_own_pad: bool = False


def fanout(pads: list[PadCopper], plane_nets: Iterable[str], layers: list[str], outline: Outline,
           clearance: Callable[[str, str], float], rules: FanoutRules = FanoutRules(),
           keepouts: Iterable[Shape | Keepout] = (), obstacles: Obstacles | None = None, strict: bool = True) -> Routes:
    """A via by each surface pad of a plane net, joined to it by a short
    stub (or, with ``rules.via_in_pad``, in the pad where it fits), so the
    pad reaches the plane layers.  ``clearance(a, b)`` is the
    copper clearance between nets ``a`` and ``b``.  Every via and stub
    keeps KiCad's clearance, hole and edge rules against all ``pads``,
    ``keepouts`` (a ``Shape`` keeps all copper out on every layer; a
    ``Keepout`` what its rules say on its layers) and each other.  A pad with no
    room within ``rules.max_stub`` raises, or with ``strict=False`` is
    listed in ``unplaced``."""
    planes = set(plane_nets)
    if obstacles is None:
        obstacles = _pad_obstacles(pads)
    keepouts = [k if isinstance(k, Keepout) else Keepout(k, frozenset(layers)) for k in keepouts]
    # Pads already on the planes: plated through-holes, and surface pads
    # touching a plated hole of the same footprint and net (thermal vias).
    plated = [pad for pad in pads if pad.hole is not None and pad.plated and pad.layers]

    def on_plane(pad: PadCopper) -> bool:
        return any(h.ref == pad.ref and h.net == pad.net and distance(h.shape, pad.shape) <= 0 for h in plated)

    todo = [pad for pad in pads if pad.smd and pad.net in planes and not on_plane(pad)]
    # Each part's centre (its pads' mean), for the knee's outward direction.
    sums: dict[str, list[float]] = {}
    for pad in pads:
        c = _centre(pad.shape)
        acc = sums.setdefault(pad.ref, [0.0, 0.0, 0.0])
        acc[0] += c[0]; acc[1] += c[1]; acc[2] += 1
    part_centre = {ref: (x / n, y / n) for ref, (x, y, n) in sums.items()}

    def knees(pad: PadCopper, centre):
        """Bend points to try, nearest first: the centre itself (a straight
        stub), then along the pin's long axis, outward, past its end."""
        yield centre, 0.0
        if rules.knee <= 0:
            return
        x0, y0, x1, y1 = pad.shape.bounds()
        pc = part_centre.get(pad.ref, centre)
        if x1 - x0 >= y1 - y0:
            sign = 1.0 if centre[0] >= pc[0] else -1.0
            axis, half = (sign, 0.0), (x1 - x0) / 2
        else:
            sign = 1.0 if centre[1] >= pc[1] else -1.0
            axis, half = (0.0, sign), (y1 - y0) / 2
        e = 0.0
        while e <= rules.knee + 1e-9:
            d = half + e
            yield (round(centre[0] + axis[0] * d, 4), round(centre[1] + axis[1] * d, 4)), d
            e += 0.1
    # Fine-pitch pins first, while there is room: smallest pad first.
    todo.sort(key=lambda pad: (_area(pad.shape), pad.ref, pad.number))
    # Pads big enough to hold a via in their middle, by part and net.
    holders: dict[tuple[str, str], list[PadCopper]] = {}
    for pad in todo:
        if _inset(_centre(pad.shape), pad.shape) >= rules.via_diameter / 2 - 1e-9:
            holders.setdefault((pad.ref, pad.net), []).append(pad)
    routes = Routes()
    vias: dict[str, list[tuple[float, float]]] = {}
    via_r, drill_r = rules.via_diameter / 2, rules.via_drill / 2
    reach = max(rules.hole_to_hole, rules.pad_hole_to_hole, rules.hole_clearance, 0.5) + via_r

    def stub_ok(pad: PadCopper, start, end) -> bool:
        stub = Shape((start, end), rules.stub_width / 2)
        layer = next(iter(pad.layers))
        for shape, net, _ in obstacles.near_copper(layer, stub, reach):
            if net != pad.net and distance(stub, shape) < clearance(pad.net, net) - 1e-9:
                return False
        return not any(k.tracks and layer in k.layers and distance(stub, k.shape) < -1e-9 for k in keepouts)

    check = _via_check(obstacles, layers, outline, clearance, rules, keepouts)

    def via_ok(pad: PadCopper, p) -> bool:
        apart = rules.via_diameter + rules.same_net_via_gap
        if any(math.dist(p, v) < apart - 1e-9 for v in vias.get(pad.net, ())):
            return False
        return check(pad.net, p, same_net_pad_gap=rules.pad_gap)

    for pad in todo:
        centre = _centre(pad.shape)
        apart = rules.via_diameter + rules.same_net_via_gap
        if rules.via_in_pad and _inset(centre, pad.shape) >= via_r - 1e-9 \
                and check(pad.net, centre, own=pad) \
                and all(math.dist(centre, v) >= apart - 1e-9 for v in vias.get(pad.net, ())):
            p = (round(centre[0], 4), round(centre[1], 4))
            via = Via(pad.net, p, rules.via_diameter, rules.via_drill, (layers[0], layers[-1]))
            routes.vias.append(via)
            vias.setdefault(pad.net, []).append(p)
            for layer in layers:
                obstacles.add_copper(layer, Shape((p,), via_r), pad.net, via)
            obstacles.add_hole(Shape((p,), drill_r), pad.net, via)
            continue
        # A larger pad of the part's own on the net, holding a via: a stub
        # into it is enough.
        if rules.to_own_pad and rules.via_in_pad:
            joined = False
            for big in sorted(holders.get((pad.ref, pad.net), ()), key=lambda b: distance(b.shape, pad.shape)):
                if big is pad or _area(big.shape) <= _area(pad.shape):
                    continue
                x0, y0, x1, y1 = big.shape.bounds()
                m = rules.stub_width / 2 + 0.01
                end = (round(min(max(centre[0], x0 + m), x1 - m), 4), round(min(max(centre[1], y0 + m), y1 - m), 4))
                if _inset(end, big.shape) < 0 or not stub_ok(pad, centre, end):
                    continue
                track = Track(pad.net, next(iter(pad.layers)), rules.stub_width, centre, end)
                routes.tracks.append(track)
                obstacles.add_copper(track.layer, Shape((centre, end), rules.stub_width / 2), pad.net, track)
                joined = True
                break
            if joined:
                continue
        # A same-net via in reach: a stub to it is enough.
        near = sorted((math.dist(centre, v), v) for v in vias.get(pad.net, ()) if math.dist(centre, v) <= rules.reuse)
        joined = False
        for _, v in near:
            if stub_ok(pad, centre, v):
                track = Track(pad.net, next(iter(pad.layers)), rules.stub_width, centre, v)
                routes.tracks.append(track)
                obstacles.add_copper(track.layer, Shape((centre, v), rules.stub_width / 2), pad.net, track)
                joined = True
                break
        if joined:
            continue
        best = None
        for knee, run in knees(pad, centre):
            if best is not None and run >= best[0]:
                break
            if knee != centre and not stub_ok(pad, centre, knee):
                continue
            for k in range(rules.directions):
                angle = 2 * math.pi * k / rules.directions
                u = (math.cos(angle), math.sin(angle))
                t = rules.step
                while run + t <= rules.max_stub + 1e-9 and (best is None or run + t < best[0]):
                    p = (round(knee[0] + u[0] * t, 4), round(knee[1] + u[1] * t, 4))
                    if distance(Shape((p,), via_r), pad.shape) >= rules.pad_gap - 1e-9:
                        if via_ok(pad, p) and stub_ok(pad, knee, p):
                            best = (run + t, p, knee)
                            break
                    t += rules.step
        if best is None:
            if strict:
                raise ValueError(f"no room for a {pad.net} via by {pad.ref} pad {pad.number}")
            routes.unplaced.append(pad)
            continue
        _, p, knee = best
        via = Via(pad.net, p, rules.via_diameter, rules.via_drill, (layers[0], layers[-1]))
        routes.vias.append(via)
        vias.setdefault(pad.net, []).append(p)
        for layer in layers:
            obstacles.add_copper(layer, Shape((p,), via_r), pad.net, via)
        obstacles.add_hole(Shape((p,), drill_r), pad.net, via)
        for a, b in ((centre, knee), (knee, p)) if knee != centre else ((centre, p),):
            track = Track(pad.net, next(iter(pad.layers)), rules.stub_width, a, b)
            routes.tracks.append(track)
            obstacles.add_copper(track.layer, Shape((a, b), rules.stub_width / 2), pad.net, track)
    return routes


def _via_check(obstacles: Obstacles, layers: list[str], outline: Outline, clearance, rules, keepouts):
    """``ok(net, p)``: a via of ``net`` at ``p`` (``rules.via_diameter`` /
    ``via_drill``) keeps the edge clearance, the keepouts, other nets'
    copper on every layer (clearance, and hole clearance from its drill)
    and the hole-to-hole spacing (``pad_hole_to_hole`` from a pad's hole).
    With ``same_net_pad_gap`` it also keeps that far from the net's own
    surface pads (a via beside a pad, not in it).  It never just touches a
    pad of its net other than ``own`` (the pad a via in a pad stands in):
    KiCad sees a joint there narrower than ``joint_width``."""
    via_r, drill_r = rules.via_diameter / 2, rules.via_drill / 2
    reach = max(rules.hole_to_hole, rules.pad_hole_to_hole, rules.hole_clearance, 0.5) + via_r
    # The via keepouts in 1 mm buckets, so a check looks only at its own.
    buckets: dict[tuple[int, int], list] = {}
    for k in keepouts:
        if k.vias and k.layers:
            x0, y0, x1, y1 = k.shape.bounds()
            for i in range(math.floor(x0), math.floor(x1) + 1):
                for j in range(math.floor(y0), math.floor(y1) + 1):
                    buckets.setdefault((i, j), []).append(k)

    # A via touching or just overlapping another pad of its net joins it
    # by a sliver: overlaps up to this depth leave a joint under the
    # connection width.
    joint = getattr(rules, "joint_width", 0.1)
    sliver = via_r - math.sqrt(max(via_r ** 2 - (joint / 2) ** 2, 0.0))

    def ok(net_name: str, p, same_net_pad_gap: float | None = None, own=None) -> bool:
        if outline.depth(p) < rules.edge_clearance + via_r - 1e-9:
            return False
        copper = Shape((p,), via_r)
        hole = Shape((p,), drill_r)
        near = {id(k): k for i in range(math.floor(p[0] - via_r), math.floor(p[0] + via_r) + 1)
                for j in range(math.floor(p[1] - via_r), math.floor(p[1] + via_r) + 1) for k in buckets.get((i, j), ())}
        if any(distance(copper, k.shape) < -1e-9 for k in near.values()):
            return False
        for layer in layers:
            for shape, net, owner in obstacles.near_copper(layer, copper, reach):
                if net != net_name:
                    if distance(copper, shape) < max(clearance(net_name, net),
                                                     rules.layer_minimum.get(layer, 0.0)) - 1e-9:
                        return False
                    if distance(hole, shape) < rules.hole_clearance - 1e-9:
                        return False
                elif isinstance(owner, PadCopper) and owner is not own:
                    gap = distance(copper, shape)
                    if same_net_pad_gap is not None and owner.smd and gap < same_net_pad_gap - 1e-9:
                        return False
                    if -sliver - 1e-9 < gap <= 1e-6:
                        return False
        for shape, _, owner in obstacles.near_holes(hole, reach):
            need = rules.pad_hole_to_hole if isinstance(owner, PadCopper) else rules.hole_to_hole
            if distance(hole, shape) < need - 1e-9:
                return False
        return True

    return ok


def _pad_obstacles(pads: Iterable[PadCopper]) -> Obstacles:
    obstacles = Obstacles()
    for pad in pads:
        for layer in pad.layers:
            obstacles.add_copper(layer, pad.shape, pad.net, pad)
        if pad.hole is not None:
            obstacles.add_hole(pad.hole, pad.net, pad)
    return obstacles


pad_obstacles = _pad_obstacles   # every pad as an obstacle (for fanout(obstacles=...))


def _inset(p: tuple[float, float], area: Shape) -> float:
    """How far ``p`` is inside ``area`` (negative: outside).  ``area``
    is convex."""
    from .copper import _inside, _point_segment

    pts = area.points
    if len(pts) >= 3:
        edges = min(_point_segment(p, pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts)))
        return (edges if _inside(p, pts) else -edges) + area.radius
    if len(pts) == 2:
        return area.radius - _point_segment(p, pts[0], pts[1])
    return area.radius - math.dist(p, pts[0])


@dataclass(frozen=True)
class StitchRules:
    """Vias that carry current between layers (JLCPCB fills and caps a
    via in a pad on 6-layer boards by default)."""

    via_diameter: float = 0.6
    via_drill: float = 0.3
    pitch: float = 0.95                # centre to centre
    hole_clearance: float = 0.2
    hole_to_hole: float = 0.2
    pad_hole_to_hole: float = 0.45
    edge_clearance: float = 0.2
    # Same-net copper a via neither lies in nor keeps this far from: KiCad
    # reads the sliver between them as a connection narrower than its
    # minimum width.
    same_net_gap: float = 0.15
    # Least clearance per layer, mm (as FanoutRules.layer_minimum).
    layer_minimum: dict[str, float] = field(default_factory=dict)
    # A track this wide must still get out of a via field from each pad of
    # another (routed) net the field surrounds: through vias wall in a pad
    # on another layer under a big pad.  None: no check.
    escape_width: float | None = None


def _same_net_ok(obstacles: Obstacles, layers: list[str], net: str, p, via_r: float, gap: float) -> bool:
    """A via of ``net`` at ``p`` is wholly inside, or ``gap`` clear of,
    each same-net pad, track and via near it, on every layer."""
    copper = Shape((p,), via_r)
    for layer in layers:
        for shape, other, owner in obstacles.near_copper(layer, copper, gap + via_r):
            if other != net:
                continue
            d = distance(copper, shape)
            if d >= gap - 1e-9:
                continue
            if isinstance(owner, PadCopper) and _inset(p, shape) >= via_r - 1e-9:
                continue                      # in the pad
            return False
    return True


def stitch(areas: Iterable[tuple[str, Shape]], pads: list[PadCopper], layers: list[str], outline: Outline,
           clearance: Callable[[str, str], float], rules: StitchRules = StitchRules(),
           keepouts: Iterable[Shape | Keepout] = (), fixed: Routes | None = None) -> Routes:
    """Through vias on a ``rules.pitch`` grid inside each (net, area): a
    pad or a pour outline of that net (convex), each via wholly inside its
    area and keeping KiCad's clearance, hole and edge rules against every
    other net's pads on every layer, the ``fixed`` copper (a fanout), the
    keepouts and the vias placed before it, and lying in or
    ``rules.same_net_gap`` clear of its own net's copper.  Zones are not obstacles:
    their fill keeps its clearance from the vias."""
    obstacles = _pad_obstacles(pads)
    for track in (fixed.tracks if fixed else ()):
        obstacles.add_copper(track.layer, Shape((track.start, track.end), track.width / 2), track.net, track)
    for via in (fixed.vias if fixed else ()):
        for layer in layers:
            obstacles.add_copper(layer, Shape((via.at,), via.diameter / 2), via.net, via)
        obstacles.add_hole(Shape((via.at,), via.drill / 2), via.net, via)
    keepouts = [k if isinstance(k, Keepout) else Keepout(k, frozenset(layers)) for k in keepouts]
    check = _via_check(obstacles, layers, outline, clearance, rules, keepouts)
    via_r, drill_r = rules.via_diameter / 2, rules.via_drill / 2
    routes = Routes()
    for net, area in areas:
        x0, y0, x1, y1 = area.bounds()
        nx = max(0, int((x1 - x0 - 2 * via_r) / rules.pitch + 1e-9))
        ny = max(0, int((y1 - y0 - 2 * via_r) / rules.pitch + 1e-9))
        # Centre the grid in the area's bounds.
        gx = (x0 + x1) / 2 - nx * rules.pitch / 2
        gy = (y0 + y1) / 2 - ny * rules.pitch / 2
        for i in range(nx + 1):
            for j in range(ny + 1):
                p = (round(gx + i * rules.pitch, 4), round(gy + j * rules.pitch, 4))
                if _inset(p, area) < via_r - 1e-9 or not check(net, p) \
                        or not _same_net_ok(obstacles, layers, net, p, via_r, rules.same_net_gap):
                    continue
                via = Via(net, p, rules.via_diameter, rules.via_drill, (layers[0], layers[-1]))
                routes.vias.append(via)
                for layer in layers:
                    obstacles.add_copper(layer, Shape((p,), via_r), net, via)
                obstacles.add_hole(Shape((p,), drill_r), net, via)
    if rules.escape_width:
        drop = walled_in(routes.vias, pads, clearance, rules.escape_width, [area for _, area in areas],
                         fixed.vias if fixed else (), {net for net, _ in areas})
        routes = Routes(routes.tracks, [v for v in routes.vias if id(v) not in drop], routes.unplaced)
    return routes


def walled_in(vias: list[Via], pads: list[PadCopper], clearance: Callable[[str, str], float], width: float,
              areas: Iterable[Shape], fixed_vias: Iterable[Via] = (), skip_nets: Iterable[str] = (),
              cell: float = 0.05, reach: float = 4.0) -> set[int]:
    """The ids of the ``vias`` (a field filling ``areas``) to leave out so
    that a ``width`` track can get from each pad of another routed net
    (two or more pads, not in ``skip_nets``) out of the field on one of its
    layers: the fewest vias, along the cheapest corridor from the pad to a
    point outside every area.  Other nets' pads on the
    layer and the ``fixed_vias`` are walls; where no corridor exists within
    ``reach`` of the pad, nothing is left out for it."""
    import heapq

    skip = set(skip_nets)
    count: dict[str, int] = {}
    for pad in pads:
        count[pad.net] = count.get(pad.net, 0) + 1
    fixed_vias = list(fixed_vias)
    areas = list(areas)
    drop: set[int] = set()
    for pad in pads:
        if not pad.net or pad.net in skip or count[pad.net] < 2 or pad.net.startswith("unconnected-"):
            continue
        b = pad.shape.bounds()
        cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
        near = [v for v in vias if id(v) not in drop and v.net != pad.net
                and abs(v.at[0] - cx) <= reach + 1 and abs(v.at[1] - cy) <= reach + 1]
        if not near:
            continue
        box = Shape(((cx - reach, cy - reach), (cx + reach, cy - reach), (cx + reach, cy + reach),
                     (cx - reach, cy + reach)), 0.0)
        fields = [a for a in areas if distance(a, box) <= 0]
        half = width / 2
        x0, y0 = cx - reach, cy - reach
        n = int(2 * reach / cell) + 1
        best = None
        for layer in sorted(pad.layers):
            walls = [(q.shape, clearance(pad.net, q.net)) for q in pads
                     if q.net != pad.net and layer in q.layers
                     and q.shape.bounds()[0] < cx + reach + 1 and q.shape.bounds()[2] > cx - reach - 1
                     and q.shape.bounds()[1] < cy + reach + 1 and q.shape.bounds()[3] > cy - reach - 1]
            walls += [(Shape((v.at,), v.diameter / 2), clearance(pad.net, v.net)) for v in fixed_vias
                      if v.net != pad.net and abs(v.at[0] - cx) < reach + 1 and abs(v.at[1] - cy) < reach + 1]
            reach_of = [(v, v.diameter / 2 + clearance(pad.net, v.net) + half) for v in near]

            def state(i, j):
                p = (x0 + i * cell, y0 + j * cell)
                dot = Shape((p,), half)
                if distance(dot, pad.shape) <= 0:
                    return "start", ()
                if any(distance(dot, w) < c - 1e-9 for w, c in walls):
                    return "wall", ()
                blockers = tuple(id(v) for v, r in reach_of if math.dist(p, v.at) < r - 1e-9)
                out = all(distance(Shape((p,), 0.0), a) > 0 for a in fields)
                return ("goal" if out and not blockers else "free"), blockers

            cache: dict[tuple[int, int], tuple] = {}

            def look(i, j):
                if (i, j) not in cache:
                    cache[(i, j)] = state(i, j)
                return cache[(i, j)]

            ci, cj = int(round((cx - x0) / cell)), int(round((cy - y0) / cell))
            heap = [(0, ci, cj)]
            cost = {(ci, cj): 0}
            back: dict[tuple[int, int], tuple[int, int]] = {}
            found = None
            while heap:
                c, i, j = heapq.heappop(heap)
                if c > cost.get((i, j), math.inf):
                    continue
                kind, _ = look(i, j)
                if kind == "goal":
                    found = (i, j)
                    break
                for di, dj in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    a, bj = i + di, j + dj
                    if not (0 <= a < n and 0 <= bj < n):
                        continue
                    k2, blockers = look(a, bj)
                    if k2 == "wall":
                        continue
                    nc = c + 1 + 1000 * len(blockers)
                    if nc < cost.get((a, bj), math.inf):
                        cost[(a, bj)] = nc
                        back[(a, bj)] = (i, j)
                        heapq.heappush(heap, (nc, a, bj))
            if found is None:
                continue
            removed = set()
            at = found
            while at in back:
                removed |= set(look(*at)[1])
                at = back[at]
            if best is None or len(removed) < len(best):
                best = removed
            if not best:
                break
        if best:
            drop |= best
    return drop


def _centre(shape: Shape) -> tuple[float, float]:
    xs = [p[0] for p in shape.points]
    ys = [p[1] for p in shape.points]
    return (round(sum(xs) / len(xs), 6), round(sum(ys) / len(ys), 6))


def _area(shape: Shape) -> float:
    b = shape.bounds()
    return (b[2] - b[0]) * (b[3] - b[1])


# -- the autorouter ---------------------------------------------------------------------

def hole_keepouts(pads: Iterable[PadCopper], nets: Iterable[str], clearance: float, *,
                  min_drill: float = 0.0, sides: int = 24) -> list[tuple[str, list[tuple[float, float]]]]:
    """Areas around the plated holes of pads on ``nets`` (nets a plane
    connects, so no route need reach them) that keep other copper
    ``clearance`` from the hole: what a Specctra design cannot say (its
    router keeps clearance from a pad's copper, not its hole).  Holes
    narrower than ``min_drill`` (vias in a pad) are left out."""
    from .copper import hull

    wanted = set(nets)
    out = []
    for pad in pads:
        if pad.net not in wanted or pad.hole is None or not pad.plated or 2 * pad.hole.radius < min_drill - 1e-9:
            continue
        r = pad.hole.radius + clearance
        ring = [(x + r * math.cos(2 * math.pi * k / sides) / math.cos(math.pi / sides),
                 y + r * math.sin(2 * math.pi * k / sides) / math.cos(math.pi / sides))
                for x, y in pad.hole.points for k in range(sides)]
        polygon = hull(ring)
        out += [(layer, polygon) for layer in sorted(pad.layers)]
    return out


def join_deeper(routes: Routes, pads: Iterable[PadCopper], depth: float = 0.25,
                others: Iterable[tuple[str, frozenset, Shape]] = (),
                clearance: Callable[[str, str], float] | None = None) -> Routes:
    """``routes`` with each track end that meets a pad or pour of its net
    only by its round cap (the end point outside the copper or less than
    half the track's width inside a pad's edge, or within ``depth`` of a
    pour's edge) carried on into it: to a pad's centre, or
    into a pour (a ``~pour`` pad: a convex polygon) to ``depth`` inside its
    edge.  KiCad measures the copper joining them, and a cap grazing an
    edge is under its minimum connection width.  The new piece lies in
    copper of its own net, and keeps ``clearance`` from ``others`` (net,
    layers, shape: other copper, such as another net's via inside a pour,
    which the fill keeps clear of): into a pour it takes the nearest point
    inside that does, or none."""
    from .copper import inset_polygon

    def inside(point, polygon) -> bool:
        n, sign = len(polygon), 0
        for i in range(n):
            (ax, ay), (bx, by) = polygon[i], polygon[(i + 1) % n]
            c = (bx - ax) * (point[1] - ay) - (by - ay) * (point[0] - ax)
            if abs(c) < 1e-12:
                continue
            if sign == 0:
                sign = 1 if c > 0 else -1
            elif (c > 0) != (sign > 0):
                return False
        return True

    def nearest(point, polygon):
        best, at = math.inf, point
        for i in range(len(polygon)):
            (ax, ay), (bx, by) = polygon[i], polygon[(i + 1) % len(polygon)]
            dx, dy = bx - ax, by - ay
            t = max(0.0, min(1.0, ((point[0] - ax) * dx + (point[1] - ay) * dy) / (dx * dx + dy * dy or 1)))
            q = (ax + t * dx, ay + t * dy)
            if math.dist(point, q) < best:
                best, at = math.dist(point, q), q
        return at

    def pad_depth(point, pad) -> float:
        """How far ``point`` lies inside the (rounded) polygon pad."""
        pts = list(pad.shape.points)
        edge = min(math.dist(point, nearest(point, [q, r])) for q, r in zip(pts, pts[1:] + pts[:1]))
        return pad.shape.radius + (edge if inside(point, pts) else -edge)

    near: dict[tuple[str, int, int], list] = {}
    for item in others:
        x0, y0, x1, y1 = item[2].bounds()
        for layer in item[1]:
            for i in range(math.floor(x0), math.floor(x1) + 1):
                for j in range(math.floor(y0), math.floor(y1) + 1):
                    near.setdefault((layer, i, j), []).append(item)

    def clear(t: Track) -> bool:
        if clearance is None:
            return True
        line = Shape((t.start, t.end), t.width / 2)
        x0, y0, x1, y1 = line.bounds()
        seen = set()
        for i in range(math.floor(x0 - 1), math.floor(x1 + 1) + 1):
            for j in range(math.floor(y0 - 1), math.floor(y1 + 1) + 1):
                for item in near.get((t.layer, i, j), ()):
                    if id(item) in seen or item[0] == t.net:
                        continue
                    seen.add(id(item))
                    if distance(line, item[2]) < clearance(t.net, item[0]) - 1e-6:
                        return False
        return True

    def targets(end, core, step: float = 0.05, reach: float = 2.0):
        """Points of ``core``'s edge, nearest ``end`` first, within ``reach``."""
        points = [nearest(end, core)]
        for q, r in zip(core, core[1:] + core[:1]):
            n = max(1, math.ceil(math.dist(q, r) / step))
            points += [(q[0] + (r[0] - q[0]) * k / n, q[1] + (r[1] - q[1]) * k / n) for k in range(n)]
        return sorted((p for p in points if math.dist(end, p) <= reach), key=lambda p: math.dist(end, p))

    by_net: dict[str, list[PadCopper]] = {}
    for pad in pads:
        if pad.net:
            by_net.setdefault(pad.net, []).append(pad)
    added = []
    for t in routes.tracks:
        for end in (t.start, t.end):
            cap = Shape((end,), t.width / 2)
            for pad in by_net.get(t.net, ()):
                if t.layer not in pad.layers or distance(cap, pad.shape) > 0:
                    continue
                if pad.ref == "~pour" and len(pad.shape.points) >= 3:
                    core = inset_polygon(pad.shape.points, depth)
                    if not inside(end, core):
                        for target in targets(end, core):
                            piece = Track(t.net, t.layer, t.width, end, (round(target[0], 6), round(target[1], 6)))
                            if clear(piece):
                                added.append(piece)
                                break
                elif pad.ref != "~pour" and (distance(Shape((end,), 0.0), pad.shape) > 0 or (
                        len(pad.shape.points) >= 3 and pad_depth(end, pad) < t.width / 2 - 1e-9)):
                    xs = [p[0] for p in pad.shape.points]
                    ys = [p[1] for p in pad.shape.points]
                    centre = (round(sum(xs) / len(xs), 6), round(sum(ys) / len(ys), 6))
                    piece = Track(t.net, t.layer, t.width, end, centre)
                    if clear(piece):
                        added.append(piece)
                break
    added = [t for t in added if math.dist(t.start, t.end) > 1e-6]
    return Routes(list(routes.tracks) + added, list(routes.vias), list(routes.unplaced))


def without_loops(routes: Routes, shortest: float = 1e-3) -> Routes:
    """``routes`` without the tracks shorter than ``shortest`` mm (their
    neighbours' ends moved onto one point: written to a design at 1 um
    they become zero-length wires) and without each track that closes a
    loop of its net (both ends already joined by tracks meeting end to end
    and vias at their centres), as an autorouter's session can hold.
    Freerouting warns of either when it reads a design, and a warning
    stops it on a dialog.  Longer tracks go first; a stub a loop leaves is
    prune_dangling's."""
    tracks = list(routes.tracks)
    while True:
        tiny = next((t for t in tracks if math.dist(t.start, t.end) < shortest), None)
        if tiny is None:
            break
        tracks.remove(tiny)
        moved = []
        for t in tracks:
            if t.net == tiny.net and t.layer == tiny.layer:
                t = Track(t.net, t.layer, t.width, tiny.start if math.dist(t.start, tiny.end) <= 1e-4 else t.start,
                          tiny.start if math.dist(t.end, tiny.end) <= 1e-4 else t.end)
            moved.append(t)
        tracks = [t for t in moved if t.start != t.end]
    parent: dict = {}

    def find(node):
        while parent.setdefault(node, node) != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    def key(net, layer, point):
        return (net, layer, round(point[0], 4), round(point[1], 4))

    for v in routes.vias:
        joined = [key(v.net, layer, v.at) for layer in {t.layer for t in tracks if t.net == v.net}]
        for node in joined[1:]:
            parent[find(node)] = find(joined[0])
    kept = []
    for t in sorted(tracks, key=lambda t: math.dist(t.start, t.end)):
        a, b = find(key(t.net, t.layer, t.start)), find(key(t.net, t.layer, t.end))
        if a != b:
            parent[a] = b
            kept.append(t)
    order = {id(t): i for i, t in enumerate(tracks)}
    kept.sort(key=lambda t: order[id(t)])
    return Routes(kept, list(routes.vias), list(routes.unplaced))


def prune_dangling(routes: Routes, pads: Iterable[PadCopper], fixed: Routes | None = None,
                   plane_layers: dict[str, set[str]] | None = None) -> Routes:
    """``routes`` without the track pieces that lead nowhere (an end that
    touches no copper of its net, as KiCad sees it: a pad or via its round
    end overlaps, the end of another track), as an autorouter's clean-up
    can leave, and the vias met on fewer than two layers (KiCad's dangling
    via).
    ``fixed`` copper (a locked fanout) and the pads count as connections,
    and so does a net's plane on that layer (``plane_layers``: net to
    layers).  Repeats until every end is connected.  Runs without_loops
    first."""
    routes = without_loops(routes)
    pads = [p for p in pads if p.net]
    planes = plane_layers or {}
    fixed = fixed or Routes([], [], [])
    tracks = list(routes.tracks)
    vias = list(fixed.vias) + list(routes.vias)

    def touches(track: Track, end: tuple[float, float], others: list[Track]) -> bool:
        if track.layer in planes.get(track.net, ()):
            return True
        # KiCad: a pad or via takes a track whose round end overlaps it;
        # tracks join only where their ends meet, not along a track.
        cap = track.width / 2 + 1e-6
        point = Shape((end,), 0.0)
        for v in vias:
            if v.net == track.net and math.dist(v.at, end) <= v.diameter / 2 + cap:
                return True
        for o in others:
            if o is not track and o.net == track.net and o.layer == track.layer and \
                    min(math.dist(end, o.start), math.dist(end, o.end)) <= 1e-4:
                return True
        for p in pads:
            if p.net == track.net and track.layer in p.layers and distance(point, p.shape) <= cap:
                return True
        return False

    own_vias = list(routes.vias)

    def on_one_pad(track: Track, others: list[Track]) -> bool:
        """Both ends on one pad and on nothing else: a stub that carries
        nothing (KiCad calls its outer end unconnected)."""
        cap = track.width / 2 + 1e-6
        for end in (track.start, track.end):
            for o in others:
                if o is not track and o.net == track.net and o.layer == track.layer and \
                        min(math.dist(end, o.start), math.dist(end, o.end)) <= 1e-4:
                    return False
            if any(v.net == track.net and math.dist(v.at, end) <= v.diameter / 2 + cap for v in vias):
                return False
        hit = [p for p in pads if p.net == track.net and track.layer in p.layers and
               all(distance(Shape((end,), 0.0), p.shape) <= cap for end in (track.start, track.end))]
        return len(hit) == 1

    def on_one_via(track: Track, others: list[Track]) -> bool:
        """Both ends on one via (the outer one only by the round end), the
        outer end on nothing else: a stub KiCad calls unconnected."""
        cap = track.width / 2 + 1e-6
        for v in vias:
            if v.net != track.net or max(math.dist(v.at, track.start), math.dist(v.at, track.end)) > \
                    v.diameter / 2 + cap:
                continue
            outer = max((track.start, track.end), key=lambda e: math.dist(v.at, e))
            if any(o is not track and o.net == track.net and o.layer == track.layer and
                   min(math.dist(outer, o.start), math.dist(outer, o.end)) <= 1e-4 for o in others):
                return False
            if any(w is not v and w.net == track.net and math.dist(w.at, outer) <= w.diameter / 2 + cap for w in vias):
                return False
            if any(p.net == track.net and track.layer in p.layers and
                   distance(Shape((outer,), 0.0), p.shape) <= cap for p in pads):
                return False
            return True
        return False

    def via_layers(via: Via, everything: list[Track]) -> set[str]:
        """The layers on which something of its net meets ``via``."""
        out = set()
        out |= {layer for layer in planes.get(via.net, ())}
        for t in everything:
            if t.net == via.net and min(math.dist(via.at, t.start), math.dist(via.at, t.end)) \
                    <= via.diameter / 2 + t.width / 2 + 1e-6:
                out.add(t.layer)
        point = Shape((via.at,), 0.0)
        for p in pads:
            if p.net == via.net and (distance(point, p.shape) <= 1e-6 or p.hole is not None and
                                     distance(Shape((via.at,), via.diameter / 2), p.shape) <= 1e-6):
                out |= set(p.layers)
        return out

    while True:
        vias = list(fixed.vias) + own_vias
        everything = tracks + list(fixed.tracks)
        keep = [t for t in tracks if touches(t, t.start, everything) and touches(t, t.end, everything)
                and not on_one_pad(t, everything) and not on_one_via(t, everything)]
        # KiCad: a via must be met on two layers or more.  One met on a
        # single layer that joins tracks there gives way to short tracks
        # to its centre (where their ends then meet).
        keep_vias, joins = [], []
        for v in own_vias:
            met = via_layers(v, keep + list(fixed.tracks))
            if len(met) >= 2:
                keep_vias.append(v)
                continue
            near = [t for t in keep if t.net == v.net and t.layer in met and
                    min(math.dist(v.at, t.start), math.dist(v.at, t.end)) <= v.diameter / 2 + t.width / 2 + 1e-6]
            if len(near) >= 2:
                for t in near:
                    end = min((t.start, t.end), key=lambda e: math.dist(v.at, e))
                    if math.dist(end, v.at) > 1e-4:
                        joins.append(Track(t.net, t.layer, t.width, end, v.at))
        if not joins and len(keep) == len(tracks) and len(keep_vias) == len(own_vias):
            return Routes(keep, keep_vias, list(routes.unplaced))
        tracks, own_vias = keep + joins, keep_vias


def _close(text: str, i: int) -> int:
    """The index just past the s-expression opening at ``text[i]``."""
    depth = 0
    while True:
        c = text[i]
        if c == '"':
            i = text.index('"', i + 1) + 1
            continue
        depth += {"(": 1, ")": -1}.get(c, 0)
        i += 1
        if depth == 0:
            return i


def _edit_children(text: str, section: str, head: str, edit) -> str:
    """Replace each child of the first ``section`` that starts with
    ``head`` by ``edit(child)`` ("" removes it, with its line)."""
    start = text.index(section)
    end = _close(text, start)
    body, out, pos = text[start:end], [], 0
    i = len(section)
    while (j := body.find("(", i, len(body) - 1)) >= 0:
        k = _close(body, j)
        child = body[j:k]
        new = edit(child) if child.startswith(head) else child
        if new:
            out.append(body[pos:j] + new)
        else:
            line = body.rfind("\n", pos, j)
            out.append(body[pos:line if line >= 0 and not body[line:j].strip() else j])
        pos, i = k, k
    out.append(body[pos:])
    return text[:start] + "".join(out) + text[end:]


def drop_wiring(text: str, nets: Iterable[str]) -> str:
    """Specctra design ``text`` without the wires and vias of ``nets`` in
    its wiring section (the router routes them afresh)."""
    drop = set(nets)
    if "(wiring" not in text or not drop:
        return text

    def edit(block: str) -> str:
        m = re.search(r"\(net (\S+?)\)", block)
        return "" if m and m.group(1).strip('"') in drop else block
    return _edit_children(text, "(wiring", "(", edit)


def stopped_nets(message: str) -> list[str]:
    """The nets a Freerouting warning names (``net 'X'``)."""
    return sorted(set(re.findall(r"net '([^']+)'", message)))


def _dsn_name(net: str) -> str:
    """A net's name as KiCad writes it in a design: quoted when it holds
    a character Specctra would split on."""
    return f'"{net}"' if re.search(r'[\s()"]', net) else net


def prepare_design(text: str, *, drop_nets: Iterable[str] = (), edge_inset: float = 0.0,
                   via_growth: dict[str, float | dict[str, float]] | None = None,
                   keepouts: Iterable[tuple[str, list[tuple[float, float]]]] = (),
                   open_layers: Iterable[str] = (),
                   layer_minimum: dict[str, float] | None = None,
                   areas: Iterable[tuple[str, str, list[tuple[float, float]]]] = ()) -> str:
    """Adapt a KiCad Specctra design (DSN text) to KiCad's rules where the
    format cannot say them: ``drop_nets`` leave the network (nets another
    step connects), the boundary moves in by ``edge_inset`` mm (the edge
    clearance beyond the router's own), and each via padstack named in
    ``via_growth`` grows to that diameter in mm, or per layer (a dict of
    layer to diameter, ``"*"`` for the rest: the router keeps a via's
    class clearance on every layer, not a layer's own) (so the router's via
    spacing holds KiCad's hole rules; the session's vias are read back at
    their real size).  ``keepouts`` are (layer, polygon in board mm) areas
    the router keeps all copper out of.  ``open_layers`` lose their planes
    (zones KiCad exports as solid copper): signal layers whose pour fills
    round the routes, so the router may use them.  ``layer_minimum`` maps a
    layer to the least track width and clearance in mm its copper allows
    (heavier inner copper than outer): each net class keeps its own values
    where they are larger.  ``areas`` are (net, layer, convex polygon in
    board mm) copper the router keeps other nets out of and its own net may
    join: pins of a placed component of their own (KiCad writes a zone as a
    plane, which Freerouting routes across).  Units are the design's own
    (``(unit um)``; KiCad writes y upwards)."""
    unit = re.search(r"\(unit (\w+)\)", text)
    per_mm = 1.0 / _UNITS[unit.group(1) if unit else "um"]
    drop = set(drop_nets)
    if drop:
        out, lines, i = [], text.split("\n"), 0
        while i < len(lines):
            m = re.match(r"\s*\(net (\S+)\s*$", lines[i])
            if m and m.group(1).strip('"') in drop:
                depth = lines[i].count("(") - lines[i].count(")")
                i += 1
                while depth > 0:
                    depth += lines[i].count("(") - lines[i].count(")")
                    i += 1
                continue
            out.append(lines[i])
            i += 1
        text = "\n".join(out)

        def edit_class(block: str) -> str:
            # The members run to the class's first sub-expression, over
            # as many lines as KiCad wrapped them.
            at = block.index("(", 1)
            words = block[:at].split()
            kept = [n for n in words[2:] if n.strip('"') not in drop]
            indent = block[:at][len(block[:at].rstrip(" ")):]
            return "" if not kept else " ".join(words[:2] + kept) + "\n" + indent + block[at:]

        def edit_wire(block: str) -> str:
            m = re.search(r"\(net (\S+?)\)", block)
            return "" if m and m.group(1).strip('"') in drop else block
        text = _edit_children(text, "(network", "(class ", edit_class)
        # Pairs (a design prepared before) naming a class now gone go too:
        # Freerouting warns of them.
        present = set(re.findall(r"\(class (\S+)", text))

        def edit_pair(block: str) -> str:
            m = re.search(r"\(classes (\S+) (\S+?)\)", block)
            return block if not m or {m.group(1), m.group(2)} <= present else ""
        text = _edit_children(text, "(network", "(class_class ", edit_pair)
        if "(wiring" in text:
            text = _edit_children(text, "(wiring", "(", edit_wire)
    for layer in open_layers:
        while True:
            m = re.search(r"\(plane \S+ \(polygon " + re.escape(layer) + r" ", text)
            if not m:
                break
            depth, i = 0, m.start()
            while True:
                depth += {"(": 1, ")": -1}.get(text[i], 0)
                i += 1
                if depth == 0:
                    break
            end = text.index("\n", i) + 1 if text[i:].startswith("\n") or text[i:i + 1].isspace() else i
            start = text.rindex("\n", 0, m.start()) + 1
            text = text[:start] + text[end:] if not text[start:m.start()].strip() else text[:m.start()] + text[i:]
    if layer_minimum:
        # A class's rule; the structure's own rule (with its smd_smd line) is left as KiCad wrote it.
        def per_layer(m):
            width, gap = float(m.group(2)), float(m.group(3))
            return m.group(0) + "".join(
                f"\n{m.group(1)}(layer_rule {layer} (rule (width {max(width, least * per_mm):g})"
                f" (clearance {max(gap, least * per_mm):g})))" for layer, least in layer_minimum.items())
        text = re.sub(r"(?m)^( *)\(rule\s*\(width ([\d.]+)\)\s*\(clearance ([\d.]+)\)\s*\)", per_layer, text)
        # Freerouting holds a class's layer rule against its own class and
        # the default only: between two classes it keeps their board-wide
        # clearance.  A class_class pair per two classes carries the layers'.
        network = text.index("(network")
        depth, end = 0, network
        for end in range(network, len(text)):
            depth += {"(": 1, ")": -1}.get(text[end], 0)
            if depth == 0:
                break
        classes = []
        for m in re.finditer(r"\(class (\S+)", text[network:end]):
            body = text[network + m.end():end]
            gap = re.search(r"\(rule\s*\(width [\d.]+\)\s*\(clearance ([\d.]+)\)", body)
            classes.append((m.group(1), float(gap.group(1)) if gap else 0.0))
        pairs = "".join(
            f"    (class_class (classes {a} {b})\n" + "".join(
                f"      (layer_rule {layer} (rule (clearance {max(ga, gb, least * per_mm):g})))\n"
                for layer, least in layer_minimum.items()) + "    )\n"
            for i, (a, ga) in enumerate(classes) for b, gb in classes[i + 1:])
        line = text.rindex("\n", 0, end) + 1
        text = text[:line] + pairs + text[line:]
    for name, diameter in (via_growth or {}).items():
        def grow(c, diameter=diameter):
            d = diameter.get(c.group(2), diameter.get("*")) if isinstance(diameter, dict) else diameter
            return c.group(0) if d is None else f"{c.group(1)}{c.group(2)} {d * per_mm:g}"
        text = re.sub(r'(\(padstack "' + re.escape(name) + r'"[\s\S]*?\(attach off\))',
                      lambda m: re.sub(r"(\(circle )(\S+) [\d.]+", grow, m.group(1)), text)
    areas = list(areas)
    if areas:
        def um(p):
            return f"{round(p[0] * per_mm) + 0} {round(-p[1] * per_mm) + 0}"
        image = "    (image KIGEN_AREAS\n" + "".join(
            f"      (pin KIGEN_AREA_{i} {i} 0 0)\n" for i in range(len(areas))) + "    )\n"
        stacks = "".join(f"    (padstack KIGEN_AREA_{i}\n      (shape (polygon {layer} 0  "
                         + "  ".join(um(p) for p in polygon) + f"  {um(polygon[0])}))\n      (attach off)\n    )\n"
                         for i, (_, layer, polygon) in enumerate(areas))
        at = text.index("(library") + len("(library")
        at = text.index("\n", at) + 1
        text = text[:at] + image + stacks + text[at:]
        component = "    (component KIGEN_AREAS\n      (place KIGEN_AREAS 0 0 front 0)\n    )\n"
        if "(placement" in text:
            at = text.index("\n", text.index("(placement")) + 1
            text = text[:at] + component + text[at:]
        else:
            at = text.rindex("\n", 0, text.index("(library")) + 1
            text = text[:at] + "  (placement\n" + component + "  )\n" + text[at:]
        for i, (net, _, _) in enumerate(areas):
            m = re.search(r"\(net " + re.escape(_dsn_name(net)) + r"\s*\n\s*\(pins ", text)
            if m:
                text = text[:m.end()] + f"KIGEN_AREAS-{i} " + text[m.end():]
    areas = [f'    (keepout "" (polygon {layer} 0  '
             + "  ".join(f"{x * per_mm:.0f} {-y * per_mm:.0f}" for x, y in polygon) + "))\n"
             for layer, polygon in keepouts]
    if areas:
        at = text.index("    (via ", text.index("(structure"))
        text = text[:at] + "".join(areas) + text[at:]
    if edge_inset:
        def shrink(m):
            nums = [float(v) for v in m.group(2).split()]
            pts = list(zip(nums[0::2], nums[1::2]))
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
            fx = (max(xs) - cx - edge_inset * per_mm) / (max(xs) - cx)
            fy = (max(ys) - cy - edge_inset * per_mm) / (max(ys) - cy)
            return m.group(1) + " ".join(f"{cx + (x - cx) * fx:.0f} {cy + (y - cy) * fy:.0f}" for x, y in pts)
        text = re.sub(r"(\(boundary\s*\(path pcb 0\s+)([-\d\s.]+)", shrink, text, count=1)
    return text


def merge_sessions(parts: list[tuple[str, Callable[[str], bool]]]) -> str:
    """One Specctra session from several of the same design: from each
    (session text, keep) the nets ``keep`` accepts (each net from one
    session only), and every via padstack they name.  The first session
    gives the frame (placement and resolution)."""
    nets: dict[str, str] = {}
    padstacks: dict[str, str] = {}
    for text, keep in parts:
        if "(library_out" in text:
            _edit_children(text, "(library_out", "(padstack ",
                           lambda b: padstacks.setdefault(b.split()[1], b))
        def take(block: str) -> str:
            name = block.split()[1].strip('"')
            if keep(name):
                if name in nets:
                    raise ValueError(f"net {name} kept from two sessions")
                nets[name] = block
            return block
        _edit_children(text, "(network_out", "(net ", take)
    frame = parts[0][0]
    out = _edit_children(frame, "(network_out", "(net ", lambda b: "")
    at = _close(out, out.index("(network_out")) - 1
    out = out[:at] + "".join(f"  {b}\n    " for b in nets.values()) + out[at:]
    if "(library_out" in out:
        out = _edit_children(out, "(library_out", "(padstack ", lambda b: "")
        at = _close(out, out.index("(library_out")) - 1
        out = out[:at] + "".join(f"  {b}\n    " for b in padstacks.values()) + out[at:]
    return out


class FreeroutingStopped(RuntimeError):
    """Freerouting stopped on a design it warned of (run_freerouting)."""


def run_freerouting(design: Path, session: Path, *, passes: int = 20, jar: str | None = None,
                    timeout: float = 3600) -> Path:
    """Route ``design`` with Freerouting (``KIGEN_FREEROUTING``: the path
    of its jar; 1.9 is the release whose command line honours the pass
    limit), writing ``session``.  Without a display it runs under
    ``xvfb-run``.  Returns ``session``.
    A design Freerouting warns of as it reads it (its log, before routing
    starts) stops it on a message box no one will close: that raises
    FreeroutingStopped with the warnings, at once."""
    import os
    import shutil
    import signal
    import subprocess
    import tempfile
    import time

    jar = jar or os.environ.get("KIGEN_FREEROUTING")
    if not jar:
        raise RuntimeError("set KIGEN_FREEROUTING to the Freerouting jar")
    command = ["java", "-jar", jar, "-de", str(Path(design).resolve()), "-do", str(Path(session).resolve()),
               "-mp", str(passes)]
    if not os.environ.get("DISPLAY") and shutil.which("xvfb-run"):
        command = ["xvfb-run", "-a", "-s", "-screen 0 1280x1024x24", *command]
    # Freerouting writes its log folder in the working directory: the design's.
    folder = Path(design).resolve().parent
    log = folder / "logs" / "freerouting.log"
    start = log.stat().st_size if log.exists() else 0
    with tempfile.TemporaryFile("w+") as out:
        # Its own process group, so a stop ends java too, not only xvfb-run.
        process = subprocess.Popen(command, stdout=out, stderr=subprocess.STDOUT, text=True, cwd=folder,
                                   start_new_session=True)
        deadline = time.monotonic() + timeout
        quiet_since, size = time.monotonic(), -1
        try:
            while process.poll() is None:
                if time.monotonic() > deadline:
                    raise subprocess.TimeoutExpired(command, timeout)
                time.sleep(1)
                text = log.read_text(encoding="utf-8", errors="replace")[start:] if log.exists() else ""
                if len(text) != size:
                    quiet_since, size = time.monotonic(), len(text)
                warnings = [line for line in text.splitlines() if " WARN " in line or " ERROR " in line]
                if warnings and "Starting auto-routing" not in text and time.monotonic() - quiet_since > 10:
                    raise FreeroutingStopped(f"Freerouting warned of {design} as it read it:\n" + "\n".join(warnings))
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
        out.seek(0)
        stdout, stderr = out.read(), ""
    if not Path(session).exists():
        raise RuntimeError(f"Freerouting wrote no session:\n{stdout[-2000:]}\n{stderr[-2000:]}")
    return Path(session)
