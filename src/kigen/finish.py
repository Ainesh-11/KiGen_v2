"""Finish what an autorouter leaves: KiCad's connectivity and a maze router.

``clusters`` groups a board's copper into connected pieces per net, by
the rules KiCad applies: pads of a net that overlap, a track whose round
end overlaps a pad or a via, tracks whose ends meet, and everything a
net's plane touches.  ``finish`` then joins each net's pieces with tracks
and vias found by a grid search (A*) over the routing layers: every cell
of a track keeps the net-class clearance from all other copper, the
keepouts and the board edge, a layer change happens only where a via
keeps the via rules (the same check as the plane fanout), and each
finished segment is checked exactly before it is accepted.  Pure Python,
for the few connections a router could not make.
"""

from __future__ import annotations

import heapq
import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from .copper import Keepout, Obstacles, PadCopper, Shape, distance
from .routing import FanoutRules, Outline, Routes, Track, Via, _centre, _via_check

__all__ = ["clusters", "finish", "FinishRules", "session_text", "append_to_session", "replace_routes"]


# -- connectivity -----------------------------------------------------------------------

def _via_layers(via: Via, layers: list[str]) -> list[str]:
    a, b = layers.index(via.layers[0]), layers.index(via.layers[1])
    return layers[min(a, b):max(a, b) + 1]


def clusters(pads: Iterable[PadCopper], tracks: Iterable[Track], vias: Iterable[Via], layers: list[str],
             plane_layers: dict[str, set[str]] | None = None) -> dict[str, list[list[object]]]:
    """Each net's connected pieces (lists of pads, tracks and vias), by
    KiCad's rules; pieces with no pad are left out (they connect
    nothing)."""
    planes = plane_layers or {}
    items: list[object] = [p for p in pads if p.net] + list(tracks) + list(vias)
    parent = list(range(len(items)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def join(i: int, j: int) -> None:
        parent[find(i)] = find(j)

    by_net: dict[str, list[int]] = {}
    for index, item in enumerate(items):
        by_net.setdefault(item.net, []).append(index)

    def on(item, layer: str) -> bool:
        if isinstance(item, PadCopper):
            return layer in item.layers
        if isinstance(item, Via):
            return layer in _via_layers(item, layers)
        return item.layer == layer

    for net, members in by_net.items():
        plane = {layer: None for layer in planes.get(net, ())}
        for i in members:
            for layer in plane:
                if on(items[i], layer) and not isinstance(items[i], Track):
                    if plane[layer] is None:
                        plane[layer] = i
                    else:
                        join(i, plane[layer])
        for x, i in enumerate(members):
            a = items[i]
            for j in members[x + 1:]:
                b = items[j]
                if _touch(a, b, layers) or _touch(b, a, layers):
                    join(i, j)

    pieces: dict[int, list[object]] = {}
    for index, item in enumerate(items):
        pieces.setdefault(find(index), []).append(item)
    out: dict[str, list[list[object]]] = {}
    for piece in pieces.values():
        if any(isinstance(item, PadCopper) for item in piece):
            out.setdefault(piece[0].net, []).append(piece)
    return out


def _touch(a, b, layers: list[str]) -> bool:
    if isinstance(a, Track):
        ends = (Shape((a.start,), 0.0), Shape((a.end,), 0.0))
        cap = a.width / 2 + 1e-6
        if isinstance(b, Track):
            return b.layer == a.layer and min(math.dist(e, f) for e in (a.start, a.end)
                                              for f in (b.start, b.end)) <= 1e-4
        if isinstance(b, Via):
            return a.layer in _via_layers(b, layers) and min(math.dist(b.at, e) for e in (a.start, a.end)) \
                <= b.diameter / 2 + cap
        if isinstance(b, PadCopper):
            return a.layer in b.layers and min(distance(e, b.shape) for e in ends) <= cap
        return False
    if isinstance(a, Via) and isinstance(b, PadCopper):
        if not set(_via_layers(a, layers)) & set(b.layers):
            return False
        return distance(Shape((a.at,), 0.0), b.shape) <= 1e-6 or \
            math.dist(a.at, _centre(b.shape)) <= a.diameter / 2 + 1e-6
    if isinstance(a, Via) and isinstance(b, Via):
        return math.dist(a.at, b.at) <= (a.diameter + b.diameter) / 2 and \
            bool(set(_via_layers(a, layers)) & set(_via_layers(b, layers)))
    if isinstance(a, PadCopper) and isinstance(b, PadCopper):
        return bool(a.layers & b.layers) and distance(a.shape, b.shape) <= 1e-6
    return False


# -- the maze router --------------------------------------------------------------------

@dataclass(frozen=True)
class FinishRules:
    grid: float = 0.05            # mm per cell
    via_cost: float = 1.0         # mm of track a layer change is worth
    margin: float = 0.01          # extra clearance per cell (segments are checked exactly after)
    max_expansions: int = 1_500_000
    max_clearance: float = 0.3    # the largest net-class clearance (how far to look for obstacles)
    window: float = 4.0           # search within the pieces' bounds grown by this, mm
    # When a net's own width finds no way (a wide rail into a fine-pitch
    # pin), it necks down to this; None: never.
    neck_width: float | None = 0.1
    # Ripping an autorouted item costs this (per mm crossed, times one more
    # for each time it was ripped before); None: never rip.
    rip_cost: float | None = 20.0
    rounds: int = 4
    # A* weight on the distance still to go: above 1 searches far fewer
    # cells for a path a little longer than the shortest.
    greed: float = 1.5
    via: FanoutRules = field(default_factory=FanoutRules)


@dataclass
class _Net:
    name: str
    width: float


def finish(pads: list[PadCopper], routes: Routes, layers: list[str], routing_layers: list[str], outline: Outline,
           clearance: Callable[[str, str], float], width: Callable[[str], float],
           keepouts: Iterable[Shape | Keepout] = (), plane_layers: dict[str, set[str]] | None = None,
           rules: FinishRules = FinishRules(), log: Callable[[str], None] | None = None,
           fixed: Routes | None = None) -> tuple[Routes, list[tuple[str, int]]]:
    """Join each net's pieces (``clusters``).  ``fixed`` copper (a locked
    fanout) stays; ``routes`` (an autorouter's) may be ripped up where a
    connection has no other way, its nets then routed again, for
    ``rules.rounds`` rounds.  ``width(net)`` is the net's track width.
    Returns the routes that replace ``routes`` (the best round: fewest
    pieces apart) and the nets, with their number of pieces, still apart."""
    keepouts = [k if isinstance(k, Keepout) else Keepout(k, frozenset(layers)) for k in keepouts]
    fixed = fixed or Routes()
    hard = Obstacles()
    for pad in pads:
        for layer in pad.layers:
            hard.add_copper(layer, pad.shape, pad.net, pad)
        if pad.hole is not None:
            hard.add_hole(pad.hole, pad.net, pad)
    soft = Obstacles()

    def add(index: Obstacles, item) -> None:
        if isinstance(item, Track):
            index.add_copper(item.layer, Shape((item.start, item.end), item.width / 2), item.net, item)
        else:
            for layer in _via_layers(item, layers):
                index.add_copper(layer, Shape((item.at,), item.diameter / 2), item.net, item)
            index.add_hole(Shape((item.at,), item.drill / 2), item.net, item)

    for item in fixed.tracks + fixed.vias:
        add(hard, item)
    live: list[object] = list(routes.tracks) + list(routes.vias)
    for item in live:
        add(soft, item)
    via_ok = _via_check(hard, layers, outline, clearance, rules.via, keepouts)
    ripped_count: dict[int, int] = {}

    def apart_now():
        tracks = fixed.tracks + [i for i in live if isinstance(i, Track)]
        vias = fixed.vias + [i for i in live if isinstance(i, Via)]
        return clusters(pads, tracks, vias, layers, plane_layers)

    def snapshot():
        return Routes([i for i in live if isinstance(i, Track)], [i for i in live if isinstance(i, Via)])

    best, best_apart = snapshot(), None
    for round_ in range(rules.rounds):
        pieces = apart_now()
        apart = {net: len(p) for net, p in pieces.items() if len(p) > 1}
        total = sum(n - 1 for n in apart.values())
        if best_apart is None or total < best_apart:
            best, best_apart = snapshot(), total
        if log:
            log(f"round {round_}: {total} apart")
        if not apart:
            break
        for net in sorted(apart):
            parts = clusters([p for p in pads if p.net == net],
                             [t for t in fixed.tracks + live if isinstance(t, Track) and t.net == net],
                             [v for v in fixed.vias + live if isinstance(v, Via) and v.net == net],
                             layers, plane_layers).get(net, [])
            while len(parts) > 1:
                parts = sorted(parts, key=len)
                others = [i for p in parts[1:] for i in p]
                found = None
                for w in [width(net)] + ([rules.neck_width] if rules.neck_width and rules.neck_width < width(net)
                                         else []):
                    found = _route(_Net(net, w), parts[0], others, hard, soft, via_ok, layers, routing_layers,
                                   outline, clearance, keepouts, rules, ripped_count)
                    if found is not None:
                        break
                if found is None:
                    if log:
                        log(f"  {net}: no path")
                    break
                items, rip = found
                for item in rip:
                    if item in live:
                        live.remove(item)
                        soft.remove(item)
                        ripped_count[id(item)] = ripped_count.get(id(item), 0) + 1
                for item in items:
                    live.append(item)
                    add(soft, item)
                if log:
                    log(f"  {net}: {len(items)} items, {len(rip)} ripped ({sorted({r.net for r in rip})})")
                parts = clusters([p for p in pads if p.net == net],
                                 [t for t in fixed.tracks + live if isinstance(t, Track) and t.net == net],
                                 [v for v in fixed.vias + live if isinstance(v, Via) and v.net == net],
                                 layers, plane_layers).get(net, [])
    pieces = apart_now()
    total = sum(len(p) - 1 for p in pieces.values() if len(p) > 1)
    if best_apart is None or total <= best_apart:
        best = snapshot()
        left = [(net, len(p)) for net, p in sorted(pieces.items()) if len(p) > 1]
    else:
        tracks = fixed.tracks + best.tracks
        vias = fixed.vias + best.vias
        left = [(net, len(p)) for net, p in sorted(clusters(pads, tracks, vias, layers, plane_layers).items())
                if len(p) > 1]
    return best, left


def _route(net: _Net, source: list[object], target: list[object], obstacles: Obstacles, soft: Obstacles, via_ok,
           layers: list[str], routing_layers: list[str], outline: Outline, clearance, keepouts: list[Keepout],
           rules: FinishRules, ripped_count: dict[int, int]):
    g, w = rules.grid, net.width
    reach = rules.max_clearance + rules.margin

    def point(cell) -> tuple[float, float]:
        return (round(cell[0] * g, 6), round(cell[1] * g, 6))

    def clear(layer: str, shape: Shape, margin: float) -> bool:
        for other, other_net, _ in obstacles.near_copper(layer, shape, reach):
            if other_net != net.name and distance(shape, other) < clearance(net.name, other_net) + margin - 1e-9:
                return False
        return not any(k.tracks and layer in k.layers and distance(shape, k.shape) < margin - 1e-9 for k in keepouts)

    def conflicts(layer: str, shape: Shape, margin: float) -> list:
        """The rippable items ``shape`` would be too near."""
        return [owner for other, other_net, owner in soft.near_copper(layer, shape, reach)
                if other_net != net.name and distance(shape, other) < clearance(net.name, other_net) + margin - 1e-9]

    def penalty(items) -> float:
        return sum(rules.rip_cost * (1 + ripped_count.get(id(o), 0)) for o in {id(o): o for o in items}.values())

    free: dict[tuple[str, int, int], float | None] = {}

    def cell_cost(layer: str, cell) -> float | None:
        """None: blocked; else the extra cost of ripping what is in the way."""
        key = (layer, cell[0], cell[1])
        if key not in free:
            p = point(cell)
            shape = Shape((p,), w / 2)
            if outline.depth(p) < rules.via.edge_clearance + w / 2 or not clear(layer, shape, rules.margin):
                free[key] = None
            else:
                free[key] = penalty(conflicts(layer, shape, rules.margin)) if rules.rip_cost is not None else (
                    0.0 if not conflicts(layer, shape, rules.margin) else None)
        return free[key]

    def cell_ok(layer: str, cell) -> bool:
        return cell_cost(layer, cell) is not None

    vias_at: dict[tuple[int, int], float | None] = {}

    def via_cost(cell) -> float | None:
        if cell not in vias_at:
            p = point(cell)
            if not via_ok(net.name, p):
                vias_at[cell] = None
            else:
                shape = Shape((p,), rules.via.via_diameter / 2)
                hits = [o for layer in layers for o in conflicts(layer, shape, 0.0)]
                vias_at[cell] = penalty(hits) if rules.rip_cost is not None else (None if hits else 0.0)
        return vias_at[cell]

    def anchors(items) -> dict[str, list]:
        """Per routing layer: (kind, shape or point) a track may end on."""
        out: dict[str, list] = {layer: [] for layer in routing_layers}
        for item in items:
            if isinstance(item, PadCopper):
                for layer in item.layers & set(routing_layers):
                    out[layer].append(("area", item.shape))
            elif isinstance(item, Via):
                for layer in set(_via_layers(item, layers)) & set(routing_layers):
                    out[layer].append(("area", Shape((item.at,), item.diameter / 2 - w / 2)))
            elif item.layer in routing_layers:
                out[item.layer] += [("point", item.start), ("point", item.end)]
        return out

    def cells_of(anchor_list, layer):
        for kind, what in anchor_list:
            if kind == "area":
                x0, y0, x1, y1 = what.bounds()
                for i in range(math.ceil(x0 / g), math.floor(x1 / g) + 1):
                    for j in range(math.ceil(y0 / g), math.floor(y1 / g) + 1):
                        if distance(Shape((point((i, j)),), 0.0), what) <= 1e-9:
                            yield (i, j), None
            else:
                c = (round(what[0] / g), round(what[1] / g))
                for i in range(c[0] - 1, c[0] + 2):
                    for j in range(c[1] - 1, c[1] + 2):
                        yield (i, j), what

    src, dst = anchors(source), anchors(target)
    # Search only round the two pieces.
    boxes = [what.bounds() if kind == "area" else (*what, *what)
             for side in (src, dst) for anchor_list in side.values() for kind, what in anchor_list]
    if not boxes:
        return None
    lo = (math.floor((min(b[0] for b in boxes) - rules.window) / g), math.floor((min(b[1] for b in boxes) - rules.window) / g))
    hi = (math.ceil((max(b[2] for b in boxes) + rules.window) / g), math.ceil((max(b[3] for b in boxes) + rules.window) / g))
    goals: dict[tuple[str, int, int], tuple | None] = {}
    for layer, anchor_list in dst.items():
        for cell, end in cells_of(anchor_list, layer):
            goals[(layer, *cell)] = end
    if not goals:
        return None
    gx = [k[1] for k in goals]
    gy = [k[2] for k in goals]
    box = (min(gx), min(gy), max(gx), max(gy))

    def h(cell) -> float:
        dx = max(box[0] - cell[0], 0, cell[0] - box[2])
        dy = max(box[1] - cell[1], 0, cell[1] - box[3])
        return math.hypot(dx, dy) * g * rules.greed

    def segment_ok(layer, a, b) -> bool:
        return clear(layer, Shape((a, b), w / 2), 0.0)   # hard copper only: soft is ripped

    heap, came, cost = [], {}, {}
    for layer, anchor_list in src.items():
        for cell, start in cells_of(anchor_list, layer):
            if not cell_ok(layer, cell):
                continue
            if start is not None and not segment_ok(layer, start, point(cell)):
                continue
            key = (layer, *cell)
            if key not in cost:
                cost[key] = 0.0
                came[key] = ("start", start)
                heapq.heappush(heap, (h(cell), 0.0, key))
    steps = [(1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)]
    expanded = 0
    while heap:
        _, c, key = heapq.heappop(heap)
        if c > cost.get(key, math.inf) + 1e-12:
            continue
        layer, i, j = key
        if key in goals:
            end = goals[key]
            if end is None or segment_ok(layer, point((i, j)), end):
                path = _path(key, came, point, end)
                items = _items(net, path, layers, rules)
                if items is not None and all(
                        segment_ok(t.layer, t.start, t.end) for t in items if isinstance(t, Track)):
                    rip: dict[int, object] = {}
                    for t in items:
                        if isinstance(t, Track):
                            hits = conflicts(t.layer, Shape((t.start, t.end), w / 2), 0.0)
                        else:
                            hits = [o for layer_ in layers
                                    for o in conflicts(layer_, Shape((t.at,), t.diameter / 2), 0.0)]
                        rip.update({id(o): o for o in hits})
                    return items, list(rip.values())
        expanded += 1
        if expanded > rules.max_expansions:
            return None
        for di, dj in steps:
            nxt = (i + di, j + dj)
            if not (lo[0] <= nxt[0] <= hi[0] and lo[1] <= nxt[1] <= hi[1]):
                continue
            extra = cell_cost(layer, nxt)
            if extra is None:
                continue
            nk = (layer, *nxt)
            nc = c + g * (1.4142135623730951 if di and dj else 1.0) + extra * g
            if nc < cost.get(nk, math.inf) - 1e-12:
                cost[nk], came[nk] = nc, key
                heapq.heappush(heap, (nc + h(nxt), nc, nk))
        vc = via_cost((i, j))
        if vc is not None:
            for other in routing_layers:
                if other == layer or not cell_ok(other, (i, j)):
                    continue
                nk = (other, i, j)
                nc = c + rules.via_cost + vc
                if nc < cost.get(nk, math.inf) - 1e-12:
                    cost[nk], came[nk] = nc, key
                    heapq.heappush(heap, (nc + h((i, j)), nc, nk))
    return None


def _path(key, came, point, end):
    """[(layer, (x, y)), ...] from the source to ``key`` (then ``end``)."""
    out = []
    while True:
        prev = came[key]
        out.append((key[0], point((key[1], key[2]))))
        if isinstance(prev, tuple) and prev and prev[0] == "start":
            if prev[1] is not None:
                out.append((key[0], prev[1]))
            break
        key = prev
    out.reverse()
    if end is not None:
        out.append((out[-1][0], end))
    return out


def _items(net: _Net, path, layers: list[str], rules: FinishRules):
    """Straight runs as tracks, layer changes as vias."""
    items: list[object] = []
    run = [path[0]]

    def flush():
        pts = [p for _, p in run]
        # Keep only the corners.
        corners = [pts[0]]
        for a, b, c in zip(pts, pts[1:], pts[2:]):
            if abs((b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])) > 1e-9:
                corners.append(b)
        if len(pts) > 1:
            corners.append(pts[-1])
        for a, b in zip(corners, corners[1:]):
            if a != b:
                items.append(Track(net.name, run[0][0], net.width, a, b))

    for layer, p in path[1:]:
        if layer != run[-1][0]:
            flush()
            items.append(Via(net.name, p, rules.via.via_diameter, rules.via.via_drill, (layers[0], layers[-1])))
            run = [(layer, p)]
        else:
            run.append((layer, p))
    flush()
    return items


# -- writing a session ------------------------------------------------------------------

def session_text(routes: Routes, layers: list[str], resolution: float = 10.0) -> str:
    """``routes`` as Specctra session ``(net ...)`` blocks for a
    ``network_out`` (um at ``resolution`` per um, y upwards), with KiCad's
    via padstack names."""
    k = 1000.0 * resolution

    def xy(p):
        return f"{round(p[0] * k)} {round(-p[1] * k)}"

    nets: dict[str, list[str]] = {}
    for t in routes.tracks:
        nets.setdefault(t.net, []).append(
            f"        (wire\n          (path {t.layer} {round(t.width * k)}\n            {xy(t.start)}\n"
            f"            {xy(t.end)}\n          )\n        )\n")
    for v in routes.vias:
        first, last = layers.index(v.layers[0]), layers.index(v.layers[1])
        name = f"Via[{first}-{last}]_{round(v.diameter * 1000)}:{round(v.drill * 1000)}_um"
        nets.setdefault(v.net, []).append(f'        (via "{name}" {xy(v.at)}\n        )\n')
    return "".join(f"      (net {_quote(net)}\n{''.join(body)}      )\n" for net, body in nets.items())


def _network_out(text: str) -> tuple[int, int, float]:
    import re

    m = re.search(r"\(resolution um (\d+(?:\.\d+)?)\)", text)
    start = text.index("(network_out")
    depth, i = 0, start
    while True:
        depth += {"(": 1, ")": -1}.get(text[i], 0)
        if depth == 0:
            break
        i += 1
    return text.index("\n", start) + 1, text.rindex("\n", start, i) + 1, float(m.group(1)) if m else 10.0


def append_to_session(text: str, routes: Routes, layers: list[str]) -> str:
    """A session's text with ``routes`` added to its ``network_out``."""
    _, close, resolution = _network_out(text)
    return text[:close] + session_text(routes, layers, resolution) + text[close:]


def replace_routes(text: str, routes: Routes, layers: list[str]) -> str:
    """A session's text with ``routes`` in place of all its wires and vias."""
    open_, close, resolution = _network_out(text)
    return text[:open_] + session_text(routes, layers, resolution) + text[close:]


def _quote(name: str) -> str:
    return f'"{name}"' if any(c in name for c in ' ()"') else name
