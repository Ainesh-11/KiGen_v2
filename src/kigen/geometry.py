"""Exact KiCad schematic geometry.

KiCad stores schematic coordinates in millimetres but works internally in
integer "internal units" (IU) of 100 nm (``schIUScale.IU_PER_MM == 10000``).
Every coordinate is converted with ``KiROUND`` (round half away from zero)
when a file is loaded, and connectivity is decided by *exact* integer
equality of connection points.  KiGen does the same, so two points are
connected in KiGen if and only if KiCad considers them connected.

Symbol placement follows KiCad's ``TRANSFORM``: library symbols are drawn
Y-up, the schematic is Y-down, and the 2x2 integer matrix for a placed
symbol is built from its ``(at x y angle)`` rotation followed by an
optional ``(mirror x|y)``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

IU_PER_MM = 10_000

Point = tuple[int, int]


def to_iu(mm: float) -> int:
    """Convert millimetres to KiCad schematic internal units (KiROUND)."""
    value = mm * IU_PER_MM

    if value < 0:
        return -int(math.floor(-value + 0.5))

    return int(math.floor(value + 0.5))


def to_mm(iu: int) -> float:
    return iu / IU_PER_MM


def point_to_mm(point: Point) -> tuple[float, float]:
    return to_mm(point[0]), to_mm(point[1])


@dataclass(frozen=True)
class Transform:
    """KiCad's ``TRANSFORM``: ``x' = x1*x + y1*y``, ``y' = x2*x + y2*y``.

    Applied to *internal* library coordinates, i.e. after the library's
    Y axis has been inverted.
    """

    x1: int = 1
    y1: int = 0
    x2: int = 0
    y2: int = 1

    def apply(self, x: int, y: int) -> Point:
        return self.x1 * x + self.y1 * y, self.x2 * x + self.y2 * y

    def then(self, other: "Transform") -> "Transform":
        """Return ``other * self`` (apply ``self`` first, then ``other``).

        This is exactly how ``SCH_SYMBOL::SetOrientation`` composes an
        incremental transform (mirror) with the current one.
        """
        return Transform(
            x1=self.x1 * other.x1 + self.x2 * other.y1,
            y1=self.y1 * other.x1 + self.y2 * other.y1,
            x2=self.x1 * other.x2 + self.x2 * other.y2,
            y2=self.y1 * other.x2 + self.y2 * other.y2,
        )


# From SCH_IO_KICAD_SEXPR_PARSER::parseSchematicSymbol (KiCad 9).
_ROTATIONS: dict[int, Transform] = {
    0: Transform(1, 0, 0, 1),
    90: Transform(0, 1, -1, 0),
    180: Transform(-1, 0, 0, -1),
    270: Transform(0, -1, 1, 0),
}

# From SCH_SYMBOL::SetOrientation (KiCad 9).
MIRROR_X = Transform(1, 0, 0, -1)
MIRROR_Y = Transform(-1, 0, 0, 1)


def symbol_transform(rotation: float | None, mirrors: tuple[str, ...] = ()) -> Transform:
    """Build the transform for a placed symbol.

    ``mirrors`` holds the ``(mirror ...)`` axes in file order.  KiCad only
    accepts rotations of 0, 90, 180 and 270 degrees for symbols.
    """
    angle = 0 if rotation is None else rotation

    if angle != int(angle) or int(angle) % 90 != 0:
        raise ValueError(f"Symbol rotation must be a multiple of 90 degrees, got {rotation}")

    transform = _ROTATIONS[int(angle) % 360]

    for axis in mirrors:
        if axis == "x":
            transform = transform.then(MIRROR_X)
        elif axis == "y":
            transform = transform.then(MIRROR_Y)
        else:
            raise ValueError(f"Unknown mirror axis: {axis!r}")

    return transform


def library_point(x_mm: float, y_mm: float) -> Point:
    """Library (Y-up, mm) to internal (Y-down, IU) coordinates."""
    return to_iu(x_mm), -to_iu(y_mm)


def distance_squared_to_segment(point: Point, start: Point, end: Point) -> float:
    px, py = point
    ax, ay = start
    bx, by = end
    dx = bx - ax
    dy = by - ay
    length_squared = dx * dx + dy * dy

    if length_squared == 0:
        return float((px - ax) ** 2 + (py - ay) ** 2)

    t = ((px - ax) * dx + (py - ay) * dy) / length_squared
    t = max(0.0, min(1.0, t))
    cx = ax + t * dx
    cy = ay + t * dy
    return (px - cx) ** 2 + (py - cy) ** 2


def segment_hit(point: Point, start: Point, end: Point, accuracy: int = 1) -> bool:
    """KiCad ``TestSegmentHit``: is ``point`` within ``accuracy`` IU of the
    segment (endpoints included)?"""
    return distance_squared_to_segment(point, start, end) <= accuracy * accuracy


def strictly_inside_segment(point: Point, start: Point, end: Point) -> bool:
    """Exact test: ``point`` lies on the segment but is not an endpoint."""
    if point == start or point == end:
        return False

    px, py = point
    ax, ay = start
    bx, by = end

    if (bx - ax) * (py - ay) - (by - ay) * (px - ax) != 0:
        return False

    return min(ax, bx) <= px <= max(ax, bx) and min(ay, by) <= py <= max(ay, by)
