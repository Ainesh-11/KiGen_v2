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
from dataclasses import dataclass, field, replace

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
    # Ripping an autorouted item costs this per mm crossed, times the
    # square of one more than the times its net was ripped before (so two
    # nets that want one place do not trade it for ever); None: never rip.
    rip_cost: float | None = 20.0
    rounds: int = 4
    # A rip-up is kept only if, once the nets it cut have been joined again
    # where they can be without more ripping, fewer connections are left
    # open; else it is undone.  Off: the cut nets wait for the next round
    # (and one join may cost several).
    transactional: bool = True
    # With transactional: a trade that leaves as many open stands too (it
    # may clear the way for another net; the ripping history keeps it from
    # cycling, and the best round is what is kept).
    sideways: bool = False
    # Each rip adds this to the cost of every cell the ripped copper used
    # (and its neighbours), for every net: contested places grow dear, and
    # the net with a cheaper way round takes it (PathFinder's history).
    history_cost: float = 10.0
    # A* weight on the distance still to go: above 1 searches far fewer
    # cells for a path a little longer than the shortest.
    greed: float = 1.5
    # Local repair, for what rip-up rounds leave: all autorouted copper
    # within a margin of a stuck connection's gap goes (each margin in
    # turn, until one works), and the nets it touched are routed again
    # there, without ripping, in up to ``repair_orders`` orders until one
    # joins them all.
    repair_margins: tuple[float, ...] = (0.5, 1.0, 1.5)
    repair_orders: int = 24
    # Seconds the local repair may take in all (each try in a dense area
    # can take minutes); None: no limit.
    repair_seconds: float | None = None
    via: FanoutRules = field(default_factory=FanoutRules)
    # Least track width and clearance per layer, mm (heavier inner copper
    # than outer); a net's own values hold where larger.
    layer_minimum: dict[str, float] = field(default_factory=dict)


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
    live: list[object] = list(routes.tracks) + _merge_vias(list(routes.vias), rules.via.hole_to_hole)
    # An autorouter's piece too near a fixed via or track of another net
    # goes, and its net is routed again (Freerouting, given a pour as a pin
    # of its net, ran tracks of that net past other nets' vias inside the
    # pour).  Pads are left out: their outlines here are approximate.
    reach = max([rules.max_clearance] + list(rules.layer_minimum.values())) + 0.1

    def too_near(item) -> bool:
        if isinstance(item, Track):
            on = [(item.layer, Shape((item.start, item.end), item.width / 2))]
        else:
            on = [(layer, Shape((item.at,), item.diameter / 2)) for layer in _via_layers(item, layers)]
        for layer, shape in on:
            for other, net, owner in hard.near_copper(layer, shape, reach):
                if net == item.net or not net or isinstance(owner, PadCopper):
                    continue
                need = max(clearance(item.net, net), rules.layer_minimum.get(layer, 0.0))
                if distance(shape, other) < need - 1e-3:
                    return True
        return False

    near = [i for i in live if too_near(i)]
    if near:
        gone = {id(i) for i in near}
        live = [i for i in live if id(i) not in gone]
        if log:
            log(f"dropped {len(near)} routed pieces too near fixed copper: "
                f"{sorted({i.net for i in near})}")
    for item in live:
        add(soft, item)
    via_ok = _via_check(hard, layers, outline, clearance, rules.via, keepouts)
    ripped_count: dict[str, int] = {}
    history: dict[tuple[str, int, int], float] = {}

    def remember(item) -> None:
        g = rules.grid
        if isinstance(item, Track):
            (ax, ay), (bx, by) = item.start, item.end
            n = max(1, math.ceil(math.dist(item.start, item.end) / g))
            cells = {(round((ax + (bx - ax) * k / n) / g), round((ay + (by - ay) * k / n) / g)) for k in range(n + 1)}
            on = [item.layer]
        else:
            cells = {(round(item.at[0] / g), round(item.at[1] / g))}
            on = list(routing_layers)
        for layer in on:
            for i, j in cells:
                for di in (-1, 0, 1):
                    for dj in (-1, 0, 1):
                        key = (layer, i + di, j + dj)
                        history[key] = history.get(key, 0.0) + rules.history_cost

    def apart_now():
        tracks = fixed.tracks + [i for i in live if isinstance(i, Track)]
        vias = fixed.vias + [i for i in live if isinstance(i, Via)]
        return clusters(pads, tracks, vias, layers, plane_layers)

    def snapshot():
        return Routes([i for i in live if isinstance(i, Track)], [i for i in live if isinstance(i, Via)])

    def net_pieces(net: str):
        return clusters([p for p in pads if p.net == net],
                        [t for t in fixed.tracks + live if isinstance(t, Track) and t.net == net],
                        [v for v in fixed.vias + live if isinstance(v, Via) and v.net == net],
                        layers, plane_layers).get(net, [])

    no_rip = replace(rules, rip_cost=None)

    def rejoin(net: str) -> list[object]:
        """Join ``net``'s pieces where free copper allows (no ripping);
        returns what it laid."""
        laid: list[object] = []
        parts = net_pieces(net)
        while len(parts) > 1:
            parts = sorted(parts, key=len)
            others = [i for p in parts[1:] for i in p]
            found = None
            for w in [width(net)] + ([rules.neck_width] if rules.neck_width and rules.neck_width < width(net) else []):
                found = _route(_Net(net, w), parts[0], others, hard, soft, via_ok, layers, routing_layers,
                               outline, clearance, keepouts, no_rip, ripped_count, history=history)
                if found is not None:
                    break
            if found is None:
                break
            for item in found[0]:
                live.append(item)
                add(soft, item)
                laid.append(item)
            parts = net_pieces(net)
        return laid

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
                                   outline, clearance, keepouts, rules, ripped_count, history=history)
                    if found is not None:
                        break
                if found is None:
                    if log:
                        log(f"  {net}: no path")
                    break
                items, rip = found
                victims = {item.net for item in rip}
                touched = {net} | victims
                before = sum(len(net_pieces(n)) - 1 for n in touched) if rip and rules.transactional else 0
                removed: list[object] = []
                added: list[object] = []
                for item in rip:
                    if item in live:
                        live.remove(item)
                        soft.remove(item)
                        removed.append(item)
                        remember(item)
                # What a cut leaves dangling goes too, so a broken net is
                # routed again from its pads (and may take another way),
                # not patched across the same place.
                for victim in victims:
                    mine = [i for i in live if i.net == victim]
                    anchors = [p for p in pads if p.net == victim] + \
                        [i for i in fixed.tracks + fixed.vias if i.net == victim]
                    keep = set(map(id, _trim_leaves(mine, anchors, layers, (plane_layers or {}).get(victim, set()))))
                    for item in mine:
                        if id(item) not in keep:
                            live.remove(item)
                            soft.remove(item)
                            removed.append(item)
                for item in items:
                    live.append(item)
                    add(soft, item)
                    added.append(item)
                if rip and rules.transactional:
                    for victim in sorted(victims):
                        added += rejoin(victim)
                    after = sum(len(net_pieces(n)) - 1 for n in touched)
                    if after > before or (after == before and not rules.sideways):
                        for item in added:
                            if item in live:
                                live.remove(item)
                                soft.remove(item)
                        for item in removed:
                            live.append(item)
                            add(soft, item)
                        if log:
                            log(f"  {net}: undone (ripping {sorted(victims)} left {after} apart, not {before})")
                        break
                for victim in victims:
                    ripped_count[victim] = ripped_count.get(victim, 0) + 1
                if log:
                    log(f"  {net}: {len(items)} items, {len(rip)} ripped ({sorted({r.net for r in rip})})")
                parts = clusters([p for p in pads if p.net == net],
                                 [t for t in fixed.tracks + live if isinstance(t, Track) and t.net == net],
                                 [v for v in fixed.vias + live if isinstance(v, Via) and v.net == net],
                                 layers, plane_layers).get(net, [])
    # Back to the best round, then local repair of what it left apart.
    pieces = apart_now()
    total = sum(len(p) - 1 for p in pieces.values() if len(p) > 1)
    if best_apart is not None and total > best_apart:
        live[:] = best.tracks + best.vias
    soft = Obstacles()
    for item in live:
        add(soft, item)

    def net_parts(net: str):
        return clusters([p for p in pads if p.net == net],
                        [t for t in fixed.tracks + live if isinstance(t, Track) and t.net == net],
                        [v for v in fixed.vias + live if isinstance(v, Via) and v.net == net],
                        layers, plane_layers).get(net, [])

    def item_shape(item) -> Shape:
        if isinstance(item, Track):
            return Shape((item.start, item.end), item.width / 2)
        if isinstance(item, Via):
            return Shape((item.at,), item.diameter / 2)
        return item.shape

    def restore(state: list[object]) -> None:
        nonlocal soft
        live[:] = state
        soft = Obstacles()
        for item in live:
            add(soft, item)

    no_rip = FinishRules(**{**rules.__dict__, "rip_cost": None})
    import time
    deadline = None if rules.repair_seconds is None else time.monotonic() + rules.repair_seconds
    for net in sorted(n for n, p in apart_now().items() if len(p) > 1):
        if deadline is not None and time.monotonic() > deadline:
            if log:
                log("repair: out of time")
            break
        parts = sorted(net_parts(net), key=len)
        if len(parts) < 2:
            continue
        # The gap: the nearest items of the smallest piece and the rest.
        gap = min(((a, b) for a in parts[0] for b in (i for p in parts[1:] for i in p)),
                  key=lambda ab: distance(item_shape(ab[0]), item_shape(ab[1])))
        x0, y0, x1, y1 = (min(item_shape(i).bounds()[k] for i in gap) if k < 2 else
                          max(item_shape(i).bounds()[k] for i in gap) for k in range(4))
        for m in rules.repair_margins:
            rip_box = Shape(((x0 - m, y0 - m), (x1 + m, y0 - m), (x1 + m, y1 + m), (x0 - m, y1 + m)), 0.0)
            before = list(live)
            victims = [i for i in live if distance(item_shape(i), rip_box) <= 0.0]
            # Tracks are cut at the box (what is outside stays), vias go.
            cut = [i for i in live if all(i is not v for v in victims)]
            box = (x0 - m, y0 - m, x1 + m, y1 + m)
            for v in victims:
                if isinstance(v, Track):
                    grow = v.width / 2 + rules.max_clearance
                    cut += _outside(v, (box[0] - grow, box[1] - grow, box[2] + grow, box[3] + grow))
            ends = [p for v in victims if isinstance(v, Via) for p in (v.at,)]
            area = (min([box[0]] + [p[0] for p in ends]) - 1.0, min([box[1]] + [p[1] for p in ends]) - 1.0,
                    max([box[2]] + [p[0] for p in ends]) + 1.0, max([box[3]] + [p[1] for p in ends]) + 1.0)
            inside = Shape(((area[0], area[1]), (area[2], area[1]), (area[2], area[3]), (area[0], area[3])), 0.0)
            affected = sorted({v.net for v in victims} | {net})
            # Leftovers inside the area that now lead nowhere go too.
            for name in affected:
                mine = [i for i in cut if i.net == name and distance(item_shape(i), inside) <= 0.0]
                outside = [i for i in cut if i.net == name and distance(item_shape(i), inside) > 0.0]
                anchors = [p for p in pads if p.net == name] + [i for i in fixed.tracks + fixed.vias if i.net == name]
                keep = set(map(id, _trim_leaves(mine, anchors + outside, layers, (plane_layers or {}).get(name, set()))))
                cut = [i for i in cut if not (i.net == name and i in mine and id(i) not in keep)]
            restore(cut)
            todo = [n for n in affected if len(net_parts(n)) > 1]
            orders = [todo[k:] + todo[:k] for k in range(len(todo))]
            orders = sorted(orders, key=lambda o: o[0] != net) + [list(reversed(o)) for o in orders]
            import random
            shuffler = random.Random(len(todo))
            while len(orders) < rules.repair_orders and len(todo) > 2:
                orders.append(shuffler.sample(todo, len(todo)))
            done_ok = False
            blocked: dict[str, int] = {}
            for order in orders[:rules.repair_orders]:
                restore(cut)
                ok = True
                for name in order:
                    parts_n = net_parts(name)
                    while ok and len(parts_n) > 1:
                        parts_n = sorted(parts_n, key=len)
                        others = [i for p in parts_n[1:] for i in p]
                        found = None
                        for w in [width(name)] + ([rules.neck_width] if rules.neck_width and rules.neck_width < width(name)
                                                  else []):
                            found = _route(_Net(name, w), parts_n[0], others, hard, soft, via_ok, layers,
                                           routing_layers, outline, clearance, keepouts, no_rip, ripped_count, area)
                            if found is not None:
                                break
                        if found is None:
                            ok = False
                            blocked[name] = blocked.get(name, 0) + 1
                            break
                        for item in found[0]:
                            live.append(item)
                            add(soft, item)
                        parts_n = net_parts(name)
                    if not ok:
                        break
                if ok:
                    done_ok = True
                    break

            if log:
                log(f"repair {net} at {m} mm: {'joined' if done_ok else 'no order joins'} {affected}; "
                    f"blocked by {dict(blocked)}")
            if done_ok:
                break
            restore(before)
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


def _merge_vias(vias: list[Via], hole_to_hole: float) -> list[Via]:
    """Without the second of two vias of a net whose holes are nearer than
    ``hole_to_hole`` though each centre is inside the other's copper (one
    via's tracks still end on the other)."""
    kept: list[Via] = []
    for via in vias:
        if not any(v.net == via.net and math.dist(v.at, via.at) < (v.drill + via.drill) / 2 + hole_to_hole
                   and math.dist(v.at, via.at) <= min(v.diameter, via.diameter) / 2 for v in kept):
            kept.append(via)
    return kept


def _outside(track: Track, box: tuple[float, float, float, float]) -> list[Track]:
    """The parts of ``track`` outside ``box`` (Liang-Barsky clipping)."""
    (ax, ay), (bx, by) = track.start, track.end
    dx, dy = bx - ax, by - ay
    t0, t1 = 0.0, 1.0
    for p, q in ((-dx, ax - box[0]), (dx, box[2] - ax), (-dy, ay - box[1]), (dy, box[3] - ay)):
        if abs(p) < 1e-12:
            if q < 0:
                return [track]
            continue
        t = q / p
        if p < 0:
            t0 = max(t0, t)
        else:
            t1 = min(t1, t)
    if t0 >= t1:
        return [track]
    at = lambda t: (round(ax + dx * t, 6), round(ay + dy * t, 6))  # noqa: E731
    out = []
    if t0 > 1e-9 and math.hypot(dx, dy) * t0 > 1e-3:
        out.append(Track(track.net, track.layer, track.width, track.start, at(t0)))
    if t1 < 1 - 1e-9 and math.hypot(dx, dy) * (1 - t1) > 1e-3:
        out.append(Track(track.net, track.layer, track.width, at(t1), track.end))
    return out


def _trim_leaves(items: list[object], anchors: list[object], layers: list[str], planes: set[str]) -> list[object]:
    """``items`` without the branches that lead nowhere: repeatedly drop
    an item that meets at most one other piece of copper (``anchors`` -
    pads, fixed copper - and items on a plane of the net stay).  Unlike
    KiCad's dangling check this also takes a dead end at a via."""
    nodes = list(items) + list(anchors)
    count = len(items)
    links: list[set[int]] = [set() for _ in nodes]
    for i in range(len(nodes)):
        for j in range(i + 1, len(nodes)):
            if i >= count and j >= count:
                continue
            if _touch(nodes[i], nodes[j], layers) or _touch(nodes[j], nodes[i], layers):
                links[i].add(j)
                links[j].add(i)

    def on_plane(item) -> bool:
        if isinstance(item, Via):
            return bool(planes & set(_via_layers(item, layers)))
        return isinstance(item, Track) and item.layer in planes

    alive = set(range(count))
    changed = True
    while changed:
        changed = False
        for i in list(alive):
            if on_plane(nodes[i]):
                continue
            if len([j for j in links[i] if j in alive or j >= count]) <= 1:
                alive.discard(i)
                changed = True
    return [nodes[i] for i in sorted(alive)]


def _route(net: _Net, source: list[object], target: list[object], obstacles: Obstacles, soft: Obstacles, via_ok,
           layers: list[str], routing_layers: list[str], outline: Outline, clearance, keepouts: list[Keepout],
           rules: FinishRules, ripped_count: dict[str, int], region: tuple[float, float, float, float] | None = None,
           history: dict[tuple[str, int, int], float] | None = None):
    g = rules.grid
    least = rules.layer_minimum
    reach = max([rules.max_clearance, *least.values()]) + rules.margin

    def w_on(layer: str) -> float:
        return max(net.width, least.get(layer, 0.0))

    def space(layer: str, other_net: str) -> float:
        return max(clearance(net.name, other_net), least.get(layer, 0.0))

    def point(cell) -> tuple[float, float]:
        return (round(cell[0] * g, 6), round(cell[1] * g, 6))

    hole_gap = rules.via.hole_clearance

    def clear(layer: str, shape: Shape, margin: float) -> bool:
        for other, other_net, _ in obstacles.near_copper(layer, shape, reach):
            if other_net != net.name and distance(shape, other) < space(layer, other_net) + margin - 1e-9:
                return False
        # A small via's hole lies near its copper's edge: KiCad's hole
        # clearance can be the tighter rule.
        for other, other_net, _ in obstacles.near_holes(shape, reach):
            if other_net != net.name and distance(shape, other) < hole_gap + margin - 1e-9:
                return False
        x0, y0, x1, y1 = shape.bounds()
        for (kx0, ky0, kx1, ky1), k in local_keepouts.get(layer, ()):
            if x1 < kx0 - margin or x0 > kx1 + margin or y1 < ky0 - margin or y0 > ky1 + margin:
                continue
            if distance(shape, k.shape) < margin - 1e-9:
                return False
        return True

    def conflicts(layer: str, shape: Shape, margin: float) -> list:
        """The rippable items ``shape`` would be too near."""
        return [owner for other, other_net, owner in soft.near_copper(layer, shape, reach)
                if other_net != net.name and distance(shape, other) < space(layer, other_net) + margin - 1e-9] + \
            [owner for other, other_net, owner in soft.near_holes(shape, reach)
             if other_net != net.name and distance(shape, other) < hole_gap + margin - 1e-9]

    def via_conflicts(at, diameter: float, drill: float) -> list:
        """The rippable items a via at ``at`` would be too near: by its
        copper on every layer, and by its hole (hole clearance)."""
        copper_, hole = Shape((at,), diameter / 2), Shape((at,), drill / 2)
        out = [o for layer in layers for o in conflicts(layer, copper_, 0.0)]
        for layer in layers:
            out += [owner for other, other_net, owner in soft.near_copper(layer, hole, reach)
                    if other_net != net.name and distance(hole, other) < hole_gap - 1e-9]
        return out

    def penalty(items) -> float:
        return sum(rules.rip_cost * (1 + ripped_count.get(o.net, 0)) ** 2 for o in {id(o): o for o in items}.values())

    free: dict[tuple[str, int, int], float | None] = {}

    def cell_cost(layer: str, cell) -> float | None:
        """None: blocked; else the extra cost of ripping what is in the way."""
        key = (layer, cell[0], cell[1])
        if key not in free:
            p = point(cell)
            w = w_on(layer)
            shape = Shape((p,), w / 2)
            if outline.depth(p) < rules.via.edge_clearance + w / 2 or not clear(layer, shape, rules.margin):
                free[key] = None
            else:
                free[key] = penalty(conflicts(layer, shape, rules.margin)) if rules.rip_cost is not None else (
                    0.0 if not conflicts(layer, shape, rules.margin) else None)
                if free[key] is not None and history:
                    free[key] += history.get(key, 0.0)
        return free[key]

    def cell_ok(layer: str, cell) -> bool:
        return cell_cost(layer, cell) is not None

    vias_at: dict[tuple[int, int], float | None] = {}

    reuse: set[tuple[float, float]] = set()
    widest = max(w_on(layer) for layer in routing_layers)

    def own_via(p) -> str:
        """"reuse": a via of the net already takes a track ending at
        ``p`` on every layer; "near": one is too near for another; else ""."""
        probe = Shape((p,), 0.0)
        for index in (obstacles, soft):
            for _, other_net, owner in index.near_holes(probe, rules.via.via_diameter + rules.via.hole_to_hole):
                if other_net != net.name or not isinstance(owner, Via):
                    continue
                gap = math.dist(p, owner.at)
                if gap <= owner.diameter / 2 - widest / 2 - 1e-6 and owner.layers == (layers[0], layers[-1]):
                    return "reuse"
                if gap < (owner.drill + rules.via.via_drill) / 2 + rules.via.hole_to_hole - 1e-9:
                    return "near"
        return ""

    def via_cost(cell) -> float | None:
        if cell not in vias_at:
            p = point(cell)
            mine = own_via(p)
            if mine == "reuse":
                reuse.add(p)
                vias_at[cell] = 0.0
            elif mine == "near" or not via_ok(net.name, p):
                vias_at[cell] = None
            else:
                shape = Shape((p,), rules.via.via_diameter / 2)
                hits = via_conflicts(p, rules.via.via_diameter, rules.via.via_drill)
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
                    out[layer].append(("area", Shape((item.at,), item.diameter / 2 - w_on(layer) / 2)))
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
    if region is None:
        region = (min(b[0] for b in boxes) - rules.window, min(b[1] for b in boxes) - rules.window,
                  max(b[2] for b in boxes) + rules.window, max(b[3] for b in boxes) + rules.window)
    lo = (math.floor(region[0] / g), math.floor(region[1] / g))
    hi = (math.ceil(region[2] / g), math.ceil(region[3] / g))
    # The keepouts that matter here, by layer, with their bounds.
    local_keepouts: dict[str, list] = {}
    for k in keepouts:
        if not k.tracks:
            continue
        b = k.shape.bounds()
        if b[2] < region[0] - 1 or b[0] > region[2] + 1 or b[3] < region[1] - 1 or b[1] > region[3] + 1:
            continue
        for layer in k.layers:
            local_keepouts.setdefault(layer, []).append((b, k))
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
        return clear(layer, Shape((a, b), w_on(layer) / 2), 0.0)   # hard copper only: soft is ripped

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
                items = _items(net, path, layers, rules, reuse)
                if items is not None and all(
                        segment_ok(t.layer, t.start, t.end) for t in items if isinstance(t, Track)):
                    rip: dict[int, object] = {}
                    for t in items:
                        if isinstance(t, Track):
                            hits = conflicts(t.layer, Shape((t.start, t.end), t.width / 2), 0.0)
                        else:
                            hits = via_conflicts(t.at, t.diameter, t.drill)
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


def _items(net: _Net, path, layers: list[str], rules: FinishRules, reuse: set = frozenset()):
    """Straight runs as tracks, layer changes as vias (none where a via of
    the net is already, ``reuse``)."""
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
                items.append(Track(net.name, run[0][0], max(net.width, rules.layer_minimum.get(run[0][0], 0.0)), a, b))

    for layer, p in path[1:]:
        if layer != run[-1][0]:
            flush()
            if p not in reuse:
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
