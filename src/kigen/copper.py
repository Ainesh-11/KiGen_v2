"""Board copper as geometry, for clearance checks while routing.

Every piece of copper is a convex polygon grown by a radius (a Minkowski
sum with a disc).  That holds each KiCad pad shape exactly or, for a few
shapes, a little larger:

- rect: its four corners, radius 0
- roundrect: the rectangle shrunk by the corner radius, plus that radius
- circle: its centre, plus the radius
- oval: the segment between its two end centres, plus half the width
- trapezoid, custom: the convex hull of the outline (or primitives), plus
  any stroke: never smaller than the pad
- vias: a point and a radius; tracks: a segment and half the width

The distance between two such shapes is the distance between their
polygons less both radii: exact, and cheap for the handful of points a pad
has.  Drilled holes are kept as shapes too, for KiCad's hole clearance
and hole-to-hole rules.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from . import pcb
from .sexpr import ListNode

__all__ = ["Shape", "PadCopper", "Keepout", "distance", "inset_polygon", "footprint_copper", "footprint_keepouts", "Obstacles"]

Point = tuple[float, float]


@dataclass(frozen=True)
class Shape:
    points: tuple[Point, ...]   # a convex polygon, a segment or a point
    radius: float = 0.0

    def bounds(self) -> tuple[float, float, float, float]:
        xs = [p[0] for p in self.points]
        ys = [p[1] for p in self.points]
        r = self.radius
        return (min(xs) - r, min(ys) - r, max(xs) + r, max(ys) + r)


def inset_polygon(points, d: float) -> list[Point]:
    """A convex polygon moved in by ``d`` on every side (each edge's line
    offset inwards, neighbours meeting where their lines cross)."""
    n = len(points)
    area = sum(points[i][0] * points[(i + 1) % n][1] - points[(i + 1) % n][0] * points[i][1] for i in range(n))
    sign = 1.0 if area > 0 else -1.0  # inwards is to the left of a counter-clockwise edge
    lines = []
    for i in range(n):
        (ax, ay), (bx, by) = points[i], points[(i + 1) % n]
        length = math.hypot(bx - ax, by - ay)
        nx, ny = -(by - ay) / length * sign, (bx - ax) / length * sign
        lines.append(((ax + nx * d, ay + ny * d), (bx - ax, by - ay)))
    out = []
    for i in range(n):
        (p, r), (q, s_) = lines[i - 1], lines[i]
        cross = r[0] * s_[1] - r[1] * s_[0]
        t = ((q[0] - p[0]) * s_[1] - (q[1] - p[1]) * s_[0]) / cross
        out.append((p[0] + t * r[0], p[1] + t * r[1]))
    return out


def _segment_distance(p: Point, q: Point, a: Point, b: Point) -> float:
    """Distance between segments pq and ab."""
    if _segments_cross(p, q, a, b):
        return 0.0
    return min(_point_segment(p, a, b), _point_segment(q, a, b), _point_segment(a, p, q), _point_segment(b, p, q))


def _point_segment(p: Point, a: Point, b: Point) -> float:
    ax, ay = a
    dx, dy = b[0] - ax, b[1] - ay
    length = dx * dx + dy * dy
    t = 0.0 if length == 0 else max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / length))
    return math.hypot(p[0] - ax - t * dx, p[1] - ay - t * dy)


def _cross(o: Point, a: Point, b: Point) -> float:
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def _segments_cross(p: Point, q: Point, a: Point, b: Point) -> bool:
    d1, d2 = _cross(a, b, p), _cross(a, b, q)
    d3, d4 = _cross(p, q, a), _cross(p, q, b)
    return (d1 * d2 < 0) and (d3 * d4 < 0)


def _inside(p: Point, polygon: tuple[Point, ...]) -> bool:
    """Inside (or on) a convex polygon of three or more points."""
    if len(polygon) < 3:
        return False
    sign = 0
    for i, a in enumerate(polygon):
        c = _cross(a, polygon[(i + 1) % len(polygon)], p)
        if abs(c) < 1e-12:
            continue
        if sign == 0:
            sign = 1 if c > 0 else -1
        elif (c > 0) != (sign > 0):
            return False
    return True


def _edges(points: tuple[Point, ...]) -> list[tuple[Point, Point]]:
    if len(points) == 1:
        return [(points[0], points[0])]
    if len(points) == 2:
        return [(points[0], points[1])]
    return [(points[i], points[(i + 1) % len(points)]) for i in range(len(points))]


def polygon_distance(a: tuple[Point, ...], b: tuple[Point, ...]) -> float:
    if _inside(a[0], b) or _inside(b[0], a):
        return 0.0
    return min(_segment_distance(p, q, r, s) for p, q in _edges(a) for r, s in _edges(b))


def distance(a: Shape, b: Shape) -> float:
    """Edge-to-edge distance; negative when they overlap."""
    return polygon_distance(a.points, b.points) - a.radius - b.radius


def hull(points: list[Point]) -> tuple[Point, ...]:
    """Convex hull, counter-clockwise (Andrew's monotone chain)."""
    pts = sorted(set((round(x, 9), round(y, 9)) for x, y in points))
    if len(pts) <= 2:
        return tuple(pts)
    lower: list[Point] = []
    for p in pts:
        while len(lower) >= 2 and _cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper: list[Point] = []
    for p in reversed(pts):
        while len(upper) >= 2 and _cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return tuple(lower[:-1] + upper[:-1])


# -- pads -------------------------------------------------------------------------------

@dataclass(frozen=True)
class PadCopper:
    ref: str
    number: str
    net: str
    layers: frozenset[str]          # board copper layers the pad is on
    shape: Shape                    # board coordinates
    hole: Shape | None = None       # the drill, if any
    plated: bool = True

    @property
    def smd(self) -> bool:
        return self.hole is None


def _f(node: ListNode | None, index: int, default: float = 0.0) -> float:
    if node is None or len(node.items) <= index:
        return default
    return float(node.items[index].value)


def _pad_outline(pad: ListNode) -> tuple[list[Point], float]:
    """The pad's convex outline points and radius, in pad coordinates (its
    centre at the origin, before its rotation)."""
    shape = pad.items[3].value
    size = pcb._child(pad, "size")
    w, h = _f(size, 1) / 2, _f(size, 2, _f(size, 1)) / 2
    if shape == "circle":
        return [(0.0, 0.0)], w
    if shape == "oval":
        if w >= h:
            return [(-(w - h), 0.0), (w - h, 0.0)], h
        return [(0.0, -(h - w)), (0.0, h - w)], w
    if shape == "roundrect":
        r = min(w, h) * 2 * _f(pcb._child(pad, "roundrect_rratio"), 1, 0.25)
        r = min(r, w, h)
        return [(-(w - r), -(h - r)), (w - r, -(h - r)), (w - r, h - r), (-(w - r), h - r)], r
    if shape == "trapezoid":
        delta = pcb._child(pad, "rect_delta")
        dx, dy = _f(delta, 1) / 2, _f(delta, 2) / 2
        return [(-w - dy, -h - dx), (w + dy, -h + dx), (w - dy, h - dx), (-w + dy, h + dx)], 0.0
    if shape == "custom":
        points: list[Point] = []
        radius = 0.0
        anchor = pcb._child(pcb._child(pad, "options"), "anchor") if pcb._child(pad, "options") is not None else None
        if anchor is not None and anchor.items[1].value == "circle":
            points.append((0.0, 0.0))
            radius = w
        else:
            points += [(-w, -h), (w, -h), (w, h), (-w, h)]
        primitives = pcb._child(pad, "primitives")
        for item in primitives.items[1:] if primitives is not None else []:
            if not isinstance(item, ListNode):
                continue
            stroke = _f(pcb._child(item, "width"), 1) / 2
            for xy in pcb._children(pcb._child(item, "pts") or ListNode([]), "xy"):
                points.append((_f(xy, 1), _f(xy, 2)))
            for key in ("start", "end", "center", "mid"):
                node = pcb._child(item, key)
                if node is not None:
                    points.append((_f(node, 1), _f(node, 2)))
            radius = max(radius, stroke)
        # The hull's radius must cover the anchor disc and every stroke.
        return list(hull(points)), radius
    return [(-w, -h), (w, -h), (w, h), (-w, h)], 0.0  # rect


def _to_board(points: list[Point], pad_x: float, pad_y: float, pad_angle: float,
              placement: pcb.Placement) -> tuple[Point, ...]:
    out = []
    for x, y in points:
        dx, dy = pcb.rotate(x, y, pad_angle)
        fx, fy = pad_x + dx, pad_y + dy
        if placement.back:
            fy = -fy
        bx, by = pcb.rotate(fx, fy, placement.rotation)
        out.append((round(placement.x + bx, 6), round(placement.y + by, 6)))
    return tuple(out)


def _pad_layers(names: set[str], copper: list[str], back: bool) -> frozenset[str]:
    if "*.Cu" in names:
        return frozenset(copper)
    out = set()
    if "F&B.Cu" in names:
        out |= {"F.Cu", "B.Cu"}
    for name in names:
        if name.endswith(".Cu") and name not in ("*.Cu", "F&B.Cu"):
            out.add(name)
    if back:
        out = {pcb._flip_layer(name) if name in ("F.Cu", "B.Cu") else name for name in out}
    return frozenset(out)


def footprint_copper(ref: str, library_fp: ListNode, placement: pcb.Placement, nets: dict[str, str],
                     copper_layers: list[str]) -> list[PadCopper]:
    """Every copper pad (and drill) of a placed footprint.  ``nets`` maps
    pad number to net name (a pad with none gets "")."""
    out = []
    for pad in pcb._children(library_fp, "pad"):
        kind = pad.items[2].value
        layers_node = pcb._child(pad, "layers")
        names = {item.value for item in layers_node.items[1:]} if layers_node is not None else set()
        layers = _pad_layers(names, copper_layers, placement.back)
        at = pcb._child(pad, "at")
        x, y, angle = _f(at, 1), _f(at, 2), _f(at, 3)
        hole = None
        drill = pcb._child(pad, "drill")
        if drill is not None and kind in ("thru_hole", "np_thru_hole"):
            if len(drill.items) > 1 and drill.items[1].value == "oval":
                dw, dh = _f(drill, 2) / 2, _f(drill, 3, _f(drill, 2)) / 2
                pts = [(-(dw - dh), 0.0), (dw - dh, 0.0)] if dw >= dh else [(0.0, -(dh - dw)), (0.0, dh - dw)]
                hole = Shape(_to_board(pts, x, y, angle, placement), min(dw, dh))
            else:
                hole = Shape(_to_board([(0.0, 0.0)], x, y, angle, placement), _f(drill, 1) / 2)
            if kind == "np_thru_hole":
                layers = frozenset()  # no copper (KiCad's NPTH pads here have none)
        if not layers and hole is None:
            continue
        points, radius = _pad_outline(pad)
        shape = Shape(_to_board(points, x, y, angle, placement), radius)
        number = pad.items[1].value
        out.append(PadCopper(ref, number, nets.get(number, ""), layers, shape, hole, kind != "np_thru_hole"))
    return out


@dataclass(frozen=True)
class Keepout:
    """A rule area: what it keeps out of ``shape`` on ``layers``."""

    shape: Shape
    layers: frozenset[str]
    tracks: bool = True
    vias: bool = True


def footprint_keepouts(library_fp: ListNode, placement: pcb.Placement, copper_layers: list[str]) -> list[Keepout]:
    """A placed footprint's keepout areas (as their convex hulls, which
    cover them)."""
    out = []
    for zone in pcb._children(library_fp, "zone"):
        keepout = pcb._child(zone, "keepout")
        if keepout is None:
            continue
        rules = {item.items[0].value: item.items[1].value for item in keepout.items[1:] if isinstance(item, ListNode)}
        layer_node = pcb._child(zone, "layers") or pcb._child(zone, "layer")
        names = {item.value for item in layer_node.items[1:]}
        layers = _pad_layers(names, copper_layers, placement.back)
        polygon = pcb._child(zone, "polygon")
        points = [(_f(xy, 1), _f(xy, 2)) for xy in pcb._children(pcb._child(polygon, "pts"), "xy")]
        shape = Shape(hull(list(_to_board(points, 0.0, 0.0, 0.0, placement))))
        out.append(Keepout(shape, layers, rules.get("tracks") == "not_allowed", rules.get("vias") == "not_allowed"))
    return out


# -- obstacle index ---------------------------------------------------------------------

@dataclass
class Obstacles:
    """Copper and holes on a board, in a coarse grid for quick lookups."""

    cell: float = 1.0
    copper: dict[str, dict[tuple[int, int], list[tuple[Shape, str, object]]]] = field(default_factory=dict)
    holes: dict[tuple[int, int], list[tuple[Shape, str, object]]] = field(default_factory=dict)

    def _keys(self, box):
        c = self.cell
        for i in range(math.floor(box[0] / c), math.floor(box[2] / c) + 1):
            for j in range(math.floor(box[1] / c), math.floor(box[3] / c) + 1):
                yield (i, j)

    def add_copper(self, layer: str, shape: Shape, net: str, owner: object = None) -> None:
        grid = self.copper.setdefault(layer, {})
        for key in self._keys(shape.bounds()):
            grid.setdefault(key, []).append((shape, net, owner))

    def add_hole(self, shape: Shape, net: str, owner: object = None) -> None:
        for key in self._keys(shape.bounds()):
            self.holes.setdefault(key, []).append((shape, net, owner))

    def remove(self, owner: object) -> None:
        """Take out everything ``owner`` added."""
        for grid in self.copper.values():
            for key, items in grid.items():
                if any(o is owner for _, _, o in items):
                    grid[key] = [item for item in items if item[2] is not owner]
        for key, items in self.holes.items():
            if any(o is owner for _, _, o in items):
                self.holes[key] = [item for item in items if item[2] is not owner]

    def near_copper(self, layer: str, shape: Shape, reach: float):
        box = shape.bounds()
        box = (box[0] - reach, box[1] - reach, box[2] + reach, box[3] + reach)
        grid = self.copper.get(layer, {})
        seen = set()
        for key in self._keys(box):
            for item in grid.get(key, ()):
                if id(item[0]) not in seen:
                    seen.add(id(item[0]))
                    yield item

    def near_holes(self, shape: Shape, reach: float):
        box = shape.bounds()
        box = (box[0] - reach, box[1] - reach, box[2] + reach, box[3] + reach)
        seen = set()
        for key in self._keys(box):
            for item in self.holes.get(key, ()):
                if id(item[0]) not in seen:
                    seen.add(id(item[0]))
                    yield item
