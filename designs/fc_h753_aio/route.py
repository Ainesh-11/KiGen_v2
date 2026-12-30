"""Autoroute a board of the stack and keep the result as ``routes/<name>.ses``.

    python route.py fc_h753 [--passes 40] [--resume] [--finish]

The board is written with its planes and the locked plane fanout and no
routes, exported as a Specctra design by KiCad itself (kigen.kicad_cli),
adapted where the format cannot carry KiCad's rules (kigen.routing.
prepare_design), and routed by Freerouting (``KIGEN_FREEROUTING``: the
path of its jar; 1.9 is the release whose command line honours the pass
limit).  KiGen's finishing router (kigen.finish) then joins what the
autorouter left, ripping up and rerouting its tracks where it must;
``--finish`` runs only that step on the committed session.  ``board.py``
then builds the board from the code and the session, and the tests check
it with KiCad's DRC.

Freerouting is GPL and not part of KiGen: it runs as a separate program.
"""

from __future__ import annotations

import argparse
import dataclasses
import shutil
import tempfile
from pathlib import Path

import board
from kigen import finish, pcb, routing
from kigen.copper import Shape
from kigen.kicad_cli import export_dsn

# The router keeps its clearance from a via's pad, KiCad also from its
# hole.  A 0.45 mm via grown to 0.5 mm for the router keeps JLCPCB's
# 0.45 mm pad-hole to via-hole spacing beside a plated pad (0.2 mm ring +
# 0.1 mm clearance + 0.15 mm); KiCad's 0.2 mm edge clearance is the
# router's 0.1 mm and an outline 0.1 mm in.
VIA_GROWTH = {"Via[0-5]_450:200_um": 0.5,
              # The ESC's small via: 0.3 mm grown to 0.35 keeps KiCad's
              # 0.2 mm from its 0.15 mm hole to other copper (0.025 + 0.1
              # clearance + 0.075 ring).
              "Via[0-5]_300:150_um": 0.35,
              "Via[0-5]_600:300_um": 0.6}


def via_growth(name: str) -> dict[str, dict[str, float]]:
    """VIA_GROWTH, and more on each layer whose own minimum clearance is
    above the board's (board.layer_minimum): the router keeps a via's class
    clearance on every layer, its layer rules hold only for tracks."""
    base = board.SETUP[name][1].min_clearance
    extra = {layer: 2 * (least - base) for layer, least in board.layer_minimum(name).items()}
    return {via: {"*": d, **{layer: round(d + e, 4) for layer, e in extra.items()}} for via, d in VIA_GROWTH.items()}
EDGE_INSET = 0.1
# JLCPCB's 0.28 mm from a component hole (board.HOLE_RULES): kept by
# keepouts round the holes of plane-net pads (the plane connects them).
HOLE_CLEARANCE = 0.29
# Nets routed first, a group at a time, by net-name prefix: a repeated
# sheet's instances are small local problems Freerouting solves far better
# than the whole board at once (the ESC's four channels: 16 connections
# left over all four, against 82 for the board in one run).  Each group
# starts from the routes of those before it (route_groups); the last one's
# session starts the whole-board run.  The plane nets and every net with
# locked copper stay in each group's design, so their fanout still blocks.
# A group is a prefix or a tuple of them.
GROUPS = {"esc_4in1": ("/esc1/", "/esc2/", "/esc3/", "/esc4/")}
# Freerouting runs a group gets, by pass limit: the same design gives the
# same result, but the pass limit changes it widely (ESC channel 1: 11, 3
# and 6 connections open after 20, 30 and 40 passes).  The session
# leaving the fewest open is kept.
GROUP_PASSES = (20, 30, 40)


def hole_keepouts(name: str):
    from kigen import pcb

    nets = board.netlist(name)
    placements = board.LAYOUTS[name](nets).placements
    layers = pcb.copper_names(len(board.SETUP[name][0].coppers))
    plane_nets = {net for _, net in board.PLANES.get(name, [])}
    return routing.hole_keepouts(board.board_pads(nets, placements, layers), plane_nets, HOLE_CLEARANCE,
                                 min_drill=0.35)


# Corridors kept for a plane on a routing layer (pour_layers), by board
# and layer: (trunk width, spur width) in mm.  The routes on that layer
# cut its fill (the ESC's +BATT on In3 fell in two halves and islands), so
# a tree through its net's fixed vias stays free of every route: wide
# between the via clusters (the battery input, the strips' rows), narrow
# out to each lone via.  The rest of the plane fills round the routes.
CORRIDORS = {"esc_4in1": {"In3.Cu": (2.0, 0.8)}}
# Vias closer than this are one cluster; a cluster of MAJOR_CLUSTER vias
# or more is on the trunk.
CLUSTER_LINK = 1.5
MAJOR_CLUSTER = 3


def corridor_tree(points: list[tuple[float, float]], link: float = CLUSTER_LINK,
                  major: int = MAJOR_CLUSTER) -> list[tuple[tuple[float, float], tuple[float, float], bool]]:
    """Segments joining ``points``: (a, b, trunk).  The trunk is a minimum
    spanning tree within and over the clusters (points within ``link`` of
    each other, single linkage) of ``major`` points or more, by their
    nearest points;
    every other point then joins the tree at its nearest point, nearest
    first (a minimum spanning tree grown from the trunk)."""
    import math

    clusters: list[list[tuple[float, float]]] = []
    for p in points:
        hit = [c for c in clusters if any(math.dist(p, q) <= link for q in c)]
        clusters = [c for c in clusters if c not in hit] + [[p] + [q for c in hit for q in c]]
    big = [c for c in clusters if len(c) >= major] or clusters[:1]
    segments: list = []
    for c in big:  # within a cluster: its own spanning tree, on the trunk
        inside, left = [c[0]], c[1:]
        while left:
            a, b = min(((a, b) for a in inside for b in left), key=lambda t: math.dist(t[0], t[1]))
            segments.append((a, b, True))
            inside.append(b)
            left.remove(b)
    tree = list(big[0]) if big else []
    joined = [big[0]] if big else []
    rest = big[1:]
    while rest:
        a, b, c = min(((a, b, c) for c in rest for a in (q for j in joined for q in j) for b in c),
                      key=lambda t: math.dist(t[0], t[1]))
        segments.append((a, b, True))
        joined.append(c)
        rest.remove(c)
        tree += c
    loose = [p for p in points if p not in tree]
    while loose:
        a, b = min(((a, b) for a in tree for b in loose), key=lambda t: math.dist(t[0], t[1]))
        segments.append((a, b, False))
        tree.append(b)
        loose.remove(b)
    return segments


def plane_corridors(name: str) -> list[tuple[str, "Shape"]]:
    """(layer, capsule) corridors of CORRIDORS[name]: corridor_tree through
    each plane net's fixed vias on that layer."""
    from kigen.copper import Shape

    board_copper = _Copper(name)
    out = []
    for layer, (trunk, spur) in CORRIDORS.get(name, {}).items():
        net = next(n for l, n in board.PLANES[name] if l == layer)
        points = sorted({v.at for v in board_copper.fan.vias if v.net == net})
        for a, b, wide in corridor_tree(points):
            out.append((layer, Shape((a, b), (trunk if wide else spur) / 2)))
    return out


def _capsule_polygon(shape, sides: int = 8) -> list[tuple[float, float]]:
    """A capsule (a segment and a radius) as a polygon round it."""
    import math

    (ax, ay), (bx, by) = shape.points[0], shape.points[-1]
    r = shape.radius / math.cos(math.pi / (2 * sides))  # the polygon holds the capsule
    angle = math.atan2(by - ay, bx - ax)
    half = [angle + math.pi / 2 + math.pi * i / sides for i in range(sides + 1)]
    return ([(bx + r * math.cos(t - math.pi), by + r * math.sin(t - math.pi)) for t in half] +
            [(ax + r * math.cos(t), ay + r * math.sin(t)) for t in half])


def whole_pours(name: str) -> list[tuple[str, str, list[tuple[float, float]]]]:
    """(net, layer, polygon) of the pours the routers keep other nets out of."""
    return [(z.net, z.layer, z.polygon) for z in _Copper(name).pours if z.whole]


def pour_layers(name: str) -> list[str]:
    """Signal layers that also carry a plane zone: the zone fills round
    the routes, so the router may use the layer."""
    kinds = {c.name: c.kind for c in board.SETUP[name][0].coppers}
    return [layer for layer, _ in board.PLANES.get(name, []) if kinds[layer] != "power"]


class _Copper:
    """A board's fixed copper as the routers see it: pads (pours as pads
    of their shape), the locked fanout, and the plane layers that join."""

    def __init__(self, name: str):
        self.name = name
        self.nets = board.netlist(name)
        self.placements = board.LAYOUTS[name](self.nets).placements
        stackup, _, self.classes = board.SETUP[name]
        self.layers = pcb.copper_names(len(stackup.coppers))
        self.kinds = {c.name: c.kind for c in stackup.coppers}
        pads = board.board_pads(self.nets, self.placements, self.layers)
        self.fan, self.pours = board.fixed_copper(name, self.nets, self.placements, pads)
        self.pads = pads + board.zone_pads(self.pours)
        self.planes: dict[str, set[str]] = {}
        for layer, net in board.PLANES.get(name, []):
            self.planes.setdefault(net, set()).add(layer)
        # Only a solid plane joins what it touches; a pour may not reach.  A
        # net with no solid plane (the ESC's +BATT) counts its pour as one:
        # KiCad's DRC then checks the fill reached.
        self.solid = {net: {l for l in ls if self.kinds[l] == "power"} or set(ls)
                      for net, ls in self.planes.items()}

    def routes(self, session: Path) -> routing.Routes:
        return routing.prune_dangling(routing.read_session(session, self.layers), self.pads, self.fan, self.planes)

    def apart(self, session: Path, keep=lambda net: True) -> int:
        """Connections ``session`` leaves open among the nets ``keep`` accepts."""
        routes = self.routes(session)
        pieces = finish.clusters(self.pads, routes.tracks + self.fan.tracks, routes.vias + self.fan.vias,
                                 self.layers, self.solid)
        return sum(len(p) - 1 for net, p in pieces.items() if keep(net))


def finish_session(name: str, session: Path, rounds: int = 10, log=print, sideways: bool = True,
                   repair_seconds: float | None = 1800,
                   repair_margins: tuple[float, ...] | None = None) -> list[tuple[str, int]]:
    """Run the finishing router on ``session`` (rewritten in place) and
    return the nets still apart."""
    from fnmatch import fnmatchcase

    board_copper = _Copper(name)
    nets, placements, classes = board_copper.nets, board_copper.placements, board_copper.classes
    layers, kinds, pads, fan = board_copper.layers, board_copper.kinds, board_copper.pads, board_copper.fan
    planes, solid = board_copper.planes, board_copper.solid
    routes = board_copper.routes(session)

    def width(net: str) -> float:
        for net_class in classes[1:]:
            if any(fnmatchcase(net, pattern) for pattern in net_class.patterns):
                return net_class.track_width
        return classes[0].track_width

    outline = routing.Outline(*board.outline_box(name), board.CORNER_RADIUS)
    keep = board.keepouts(nets, placements, layers) + [
        routing.Keepout(Shape(tuple(polygon), 0.0), frozenset({layer})) for layer, polygon in hole_keepouts(name)] + [
        routing.Keepout(shape, frozenset({layer})) for layer, shape in plane_corridors(name)]
    rules = finish.FinishRules(rounds=rounds, via=board.route_via_rules(name), layer_minimum=board.layer_minimum(name),
                               sideways=sideways, repair_seconds=repair_seconds)
    if repair_margins:
        rules = dataclasses.replace(rules, repair_margins=tuple(repair_margins))
    done, left = finish.finish(pads, routes, layers, [l for l in layers if kinds[l] != "power"], outline,
                               routing.net_class_clearance(classes), width, keep, solid, rules, log, fixed=fan)
    done = routing.prune_dangling(done, pads, fan, planes)
    Path(session).write_text(finish.replace_routes(Path(session).read_text(encoding="utf-8"), done, layers),
                             encoding="utf-8")
    return left


def _design(name: str, work: Path, routed: bool | Path, drop_nets=()) -> str:
    """The board (with ``routed``'s routes) as a Specctra design adapted to
    KiCad's rules."""
    path = board.write_board(work, name, routed=routed, fill=False)
    design = export_dsn(path, work / f"{name}.raw.dsn")
    return routing.prepare_design(design.read_text(encoding="utf-8"), drop_nets=drop_nets,
                                  edge_inset=EDGE_INSET, via_growth=via_growth(name),
                                  keepouts=hole_keepouts(name) + [(layer, _capsule_polygon(shape))
                                                                  for layer, shape in plane_corridors(name)],
                                  open_layers=pour_layers(name), layer_minimum=board.layer_minimum(name),
                                  areas=whole_pours(name))


def best_run(name: str, text: str, work: Path, label: str, passes, timeout: float, keep=lambda net: True,
             log=print) -> Path:
    """Freerouting on design ``text`` once per pass limit in ``passes``, in
    parallel (folders ``work``/``label``-<limit>); the session leaving the
    fewest connections open among the nets ``keep`` accepts.  A run that
    stops on Freerouting's warnings, or overruns ``timeout``, is passed
    over."""
    import os
    import subprocess
    from concurrent.futures import ThreadPoolExecutor

    stops: list[str] = []
    runs = []
    for limit in passes:
        folder = work / f"{label}-{limit}"
        folder.mkdir()
        (folder / f"{name}.dsn").write_text(text, encoding="utf-8")
        runs.append((limit, folder))

    def run(job):
        limit, folder = job
        try:
            return routing.run_freerouting(folder / f"{name}.dsn", folder / f"{name}.ses", passes=limit,
                                           timeout=timeout)
        except routing.FreeroutingStopped as stop:
            log(f"{label} ({limit} passes): {stop}")
            stops.append(str(stop))
            return None
        except subprocess.TimeoutExpired:
            log(f"{label} ({limit} passes): over {timeout:.0f} s")
            return None

    with ThreadPoolExecutor(max_workers=max(1, (os.cpu_count() or 2) - 1)) as pool:
        sessions = list(pool.map(run, runs))
    board_copper = _Copper(name)
    best = None
    for (limit, _), session in zip(runs, sessions):
        if session is None:
            continue
        left = board_copper.apart(session, keep)
        log(f"{label} ({limit} passes): {left} apart")
        if best is None or left < best[0]:
            best = (left, session)
    if best is None:
        raise NoRun(f"no Freerouting run of {label} finished", stops)
    return best[1]


class NoRun(RuntimeError):
    """No Freerouting run of a stage finished; ``stops``: the warnings of
    those it stopped."""

    def __init__(self, message: str, stops=()):
        super().__init__(message)
        self.stops = list(stops)


def route_groups(name: str, work: Path, timeout: float, passes=GROUP_PASSES, log=print) -> Path | bool:
    """Route GROUPS[name] one after another, each starting from the routes
    of those before it, whose nets it keeps (so it routes round them,
    where routing each alone then merging left the channels crossing);
    later groups' nets and the rest are left out.  Each group gets a
    Freerouting run for each pass limit in ``passes``, in parallel, and the
    run leaving the fewest connections open over the groups so far is kept.
    Returns the last group's session (False with no groups)."""
    import re

    groups = [(group,) if isinstance(group, str) else tuple(group) for group in GROUPS[name]]
    plane_nets = {net for _, net in board.PLANES.get(name, [])}
    start: Path | bool = False
    for g, group in enumerate(groups):
        done = tuple(p for earlier in groups[:g + 1] for p in earlier)
        prefix = "+".join(group)
        design = _design(name, work, start)
        network = design[design.index("(network"):]
        names = [n.strip('"') for n in re.findall(r"(?m)^\s*\(net (\S+)\s*$", network)]
        # Nets with locked copper (the fanout) stay too: left out, their
        # vias would be gone and the groups' routes run across them.
        wiring = design[design.index("(wiring"):] if "(wiring" in design else ""
        locked = set(re.findall(r'\(net "?([^")\s]+)"?\)\s*\(type (?:protect|fix)\)', wiring))
        drop = [n for n in names if not n.startswith(done) and n not in plane_nets and n not in locked]
        text = routing.prepare_design(design, drop_nets=drop)
        start = best_run(name, text, work, f"group{g}", passes, timeout, lambda net: net.startswith(done),
                         lambda line: log(line.replace(f"group{g}", f"{prefix} over {g + 1} groups")))
    return start


def route(name: str, passes: int = 40, session: Path | None = None, resume: bool = False,
          timeout: float = 3600, rounds: int = 10) -> Path:
    """Route ``name``; with ``resume`` the design carries the committed
    session's routes (unlocked) and the router works on what is left.
    Without it, a board with GROUPS routes those first (route_groups) and
    the whole-board run starts from them."""
    session = Path(session or board.route_path(name))
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp) / "work"
        shutil.copytree(board.board_path(name).parent, work)
        start: bool | Path = resume
        if not resume and GROUPS.get(name):
            start = route_groups(name, work, timeout)
        prepared = work / f"{name}.dsn"
        prepared.write_text(_design(name, work, start), encoding="utf-8")
        routed = best_run(name, prepared.read_text(encoding="utf-8"), work, "board",
                          (passes, passes + 10, passes + 20), timeout)
        session.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(routed, session)
    finish_session(name, session, rounds=rounds)
    return session


def polish(name: str, session: Path, iterations: int = 3, passes: int = 20, timeout: float = 3600,
           rounds: int = 7, log=print) -> int:
    """Hand ``session``'s routes back to Freerouting (unlocked: it rips up
    and reroutes round what is left open), finish again, and keep the
    result only when it leaves fewer connections open; ``iterations``
    times or until one leaves none.  Returns the connections left open.
    The finishing router alone stalls at a few dozen on the ESC: its local
    repair rips up a crowd of nets it cannot put back."""
    session = Path(session)
    board_copper = _Copper(name)
    best = board_copper.apart(session)
    log(f"polish: {best} apart")
    for k in range(iterations):
        if best == 0:
            break
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp) / "work"
            shutil.copytree(board.board_path(name).parent, work)
            text = _design(name, work, session)
            limits = (passes, passes + 10, passes + 20)
            try:
                routed = best_run(name, text, work, f"polish{k}", limits, timeout, log=log)
            except NoRun as none:
                # Freerouting balks at some net's wiring as it reads it
                # (it failed to normalise it): that net goes to it unrouted.
                nets = sorted({n for stop in none.stops for n in routing.stopped_nets(stop)})
                if not nets:
                    log(f"polish {k}: {none}; stopping")
                    break
                log(f"polish {k}: again without the wiring of {nets}")
                try:
                    routed = best_run(name, routing.drop_wiring(text, nets), work, f"polish{k}b", limits, timeout,
                                      log=log)
                except NoRun as again:
                    log(f"polish {k}: {again}; stopping")
                    break
            trial = session.with_suffix(f".polish{k}.ses")
            shutil.copy(routed, trial)
        finish_session(name, trial, rounds=rounds, log=log, repair_seconds=600)
        left = board_copper.apart(trial)
        log(f"polish {k}: {left} apart (best {best})")
        if left < best:
            best = left
            shutil.copy(trial, session)
        trial.unlink()
    return best


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("name", choices=sorted(board.PLANES))
    parser.add_argument("--passes", type=int, default=40)
    parser.add_argument("--session", type=Path, help="write here instead of routes/<name>.ses")
    parser.add_argument("--resume", action="store_true", help="start from the committed session's routes")
    parser.add_argument("--finish", action="store_true", help="only the finishing router, on the session")
    parser.add_argument("--polish", type=int, default=0, metavar="N",
                        help="only polish the session: N rounds of Freerouting from it and the finisher")
    parser.add_argument("--rounds", type=int, default=10, help="finishing router's rip-up rounds")
    parser.add_argument("--no-sideways", dest="sideways", action="store_false",
                        help="finishing router: undo trades that leave as many connections open")
    parser.add_argument("--timeout", type=float, default=3600, help="Freerouting's time limit, seconds")
    parser.add_argument("--repair-seconds", type=float, default=1800,
                        help="with --finish: the local repair's time limit, seconds (0: none)")
    parser.add_argument("--repair-margins", type=float, nargs="+", metavar="MM",
                        help="with --finish: the areas round a gap the repair rips, widest last")
    args = parser.parse_args()
    if args.polish:
        print("apart:", polish(args.name, Path(args.session or board.route_path(args.name)), args.polish,
                               args.passes, args.timeout, args.rounds))
    elif args.finish:
        session = Path(args.session or board.route_path(args.name))
        if args.session and not session.exists():
            shutil.copy(board.route_path(args.name), session)
        print("still apart:", finish_session(args.name, session, args.rounds, sideways=args.sideways,
                                                    repair_seconds=args.repair_seconds or None,
                                                    repair_margins=args.repair_margins))
    else:
        print(route(args.name, args.passes, args.session, args.resume, args.timeout, args.rounds))
