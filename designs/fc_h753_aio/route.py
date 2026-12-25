"""Autoroute a board of the stack and keep the result as ``routes/<name>.ses``.

    python route.py fc_h753 [--passes 40]

The board is written with its planes and the locked plane fanout and no
routes, exported as a Specctra design by KiCad itself (kigen.kicad_cli),
adapted where the format cannot carry KiCad's rules (kigen.routing.
prepare_design), and routed by Freerouting (``KIGEN_FREEROUTING``: the
path of its jar; 1.9 is the release whose command line honours the pass
limit).  ``board.py`` then builds the board from the code and the
session, and the tests check it with KiCad's DRC.

Freerouting is GPL and not part of KiGen: it runs as a separate program.
"""

from __future__ import annotations

import argparse
import shutil
import tempfile
from pathlib import Path

import board
from kigen import routing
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


def route(name: str, passes: int = 40, session: Path | None = None, resume: bool = False) -> Path:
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
                                                   keepouts=hole_keepouts(name)),
                            encoding="utf-8")
        routed = routing.run_freerouting(prepared, work / f"{name}.ses", passes=passes)
        session.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(routed, session)
    return session


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("name", choices=sorted(board.PLANES))
    parser.add_argument("--passes", type=int, default=40)
    parser.add_argument("--session", type=Path, help="write here instead of routes/<name>.ses")
    parser.add_argument("--resume", action="store_true", help="start from the committed session's routes")
    args = parser.parse_args()
    print(route(args.name, args.passes, args.session, args.resume))
