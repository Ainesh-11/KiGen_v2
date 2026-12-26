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
VIA_GROWTH = {"Via[0-5]_450:200_um": 0.5}
EDGE_INSET = 0.1
# JLCPCB's 0.28 mm from a component hole (board.HOLE_RULES): kept by
# keepouts round the holes of plane-net pads (the plane connects them).
HOLE_CLEARANCE = 0.29


def hole_keepouts(name: str):
    from kigen import pcb

    nets = board.netlist(name)
    placements = board.LAYOUTS[name](nets).placements
    layers = pcb.copper_names(len(board.SETUP[name][0].coppers))
    plane_nets = {net for _, net in board.PLANES.get(name, [])}
    return routing.hole_keepouts(board.board_pads(nets, placements, layers), plane_nets, HOLE_CLEARANCE,
                                 min_drill=0.35)


def pour_layers(name: str) -> list[str]:
    """Signal layers that also carry a plane zone: the zone fills round
    the routes, so the router may use the layer."""
    kinds = {c.name: c.kind for c in board.SETUP[name][0].coppers}
    return [layer for layer, _ in board.PLANES.get(name, []) if kinds[layer] != "power"]


def finish_session(name: str, session: Path, rounds: int = 10, log=print) -> list[tuple[str, int]]:
    """Run the finishing router on ``session`` (rewritten in place) and
    return the nets still apart."""
    from fnmatch import fnmatchcase

    nets = board.netlist(name)
    placements = board.LAYOUTS[name](nets).placements
    stackup, _, classes = board.SETUP[name]
    layers = pcb.copper_names(len(stackup.coppers))
    kinds = {c.name: c.kind for c in stackup.coppers}
    pads = board.board_pads(nets, placements, layers)
    fan, pours = board.fixed_copper(name, nets, placements, pads)
    pads = pads + board.zone_pads(pours)
    planes: dict[str, set[str]] = {}
    for layer, net in board.PLANES.get(name, []):
        planes.setdefault(net, set()).add(layer)
    # Only a solid plane joins what it touches; a pour may not reach.  A
    # net with no solid plane (the ESC's +BATT) counts its pour as one:
    # KiCad's DRC then checks the fill reached.
    solid = {net: {l for l in ls if kinds[l] == "power"} or set(ls) for net, ls in planes.items()}
    routes = routing.prune_dangling(routing.read_session(session, layers), pads, fan, planes)

    def width(net: str) -> float:
        for net_class in classes[1:]:
            if any(fnmatchcase(net, pattern) for pattern in net_class.patterns):
                return net_class.track_width
        return classes[0].track_width

    outline = routing.Outline(*board.outline_box(name), board.CORNER_RADIUS)
    keep = board.keepouts(nets, placements, layers) + [
        routing.Keepout(Shape(tuple(polygon), 0.0), frozenset({layer})) for layer, polygon in hole_keepouts(name)]
    rules = finish.FinishRules(rounds=rounds, via=board.FANOUT)
    done, left = finish.finish(pads, routes, layers, [l for l in layers if kinds[l] != "power"], outline,
                               routing.net_class_clearance(classes), width, keep, solid, rules, log, fixed=fan)
    done = routing.prune_dangling(done, pads, fan, planes)
    Path(session).write_text(finish.replace_routes(Path(session).read_text(encoding="utf-8"), done, layers),
                             encoding="utf-8")
    return left


def route(name: str, passes: int = 40, session: Path | None = None, resume: bool = False,
          timeout: float = 3600) -> Path:
    """Route ``name``; with ``resume`` the design carries the committed
    session's routes (unlocked) and the router works on what is left."""
    session = Path(session or board.route_path(name))
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp) / "work"
        shutil.copytree(board.board_path(name).parent, work)
        path = board.write_board(work, name, routed=resume, fill=False)
        design = export_dsn(path, work / f"{name}.raw.dsn")
        prepared = work / f"{name}.dsn"
        prepared.write_text(routing.prepare_design(design.read_text(encoding="utf-8"),
                                                   edge_inset=EDGE_INSET, via_growth=VIA_GROWTH,
                                                   keepouts=hole_keepouts(name),
                                                   open_layers=pour_layers(name)),
                            encoding="utf-8")
        routed = routing.run_freerouting(prepared, work / f"{name}.ses", passes=passes, timeout=timeout)
        session.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(routed, session)
    finish_session(name, session)
    return session


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("name", choices=sorted(board.PLANES))
    parser.add_argument("--passes", type=int, default=40)
    parser.add_argument("--session", type=Path, help="write here instead of routes/<name>.ses")
    parser.add_argument("--resume", action="store_true", help="start from the committed session's routes")
    parser.add_argument("--finish", action="store_true", help="only the finishing router, on the session")
    parser.add_argument("--rounds", type=int, default=10, help="finishing router's rip-up rounds")
    parser.add_argument("--timeout", type=float, default=3600, help="Freerouting's time limit, seconds")
    args = parser.parse_args()
    if args.finish:
        session = Path(args.session or board.route_path(args.name))
        if args.session and not session.exists():
            shutil.copy(board.route_path(args.name), session)
        print("still apart:", finish_session(args.name, session, args.rounds))
    else:
        print(route(args.name, args.passes, args.session, args.resume, args.timeout))
