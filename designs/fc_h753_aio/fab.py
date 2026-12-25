"""JLCPCB files for each routed board of the stack.

    python fab.py

Writes ``fab/<name>/<name>-gerbers.zip`` (Gerbers and drill),
``<name>-bom.csv`` and ``<name>-cpl.csv`` from the committed project by
KiCad itself (kigen.fab).  A board without a routing session is skipped:
its copper is not finished.
"""

from __future__ import annotations

from pathlib import Path

import board
from kigen import fab

FAB_DIR = Path(__file__).resolve().parent / "fab"
HOLES = tuple(f"H{i}" for i in range(1, len(board.hole_positions()) + 1))


def write(name: str, output: Path = FAB_DIR) -> dict[str, Path]:
    path = board.board_path(name)
    return fab.export_fab(path, path.with_suffix(".kicad_sch"), Path(output) / name,
                          len(board.SETUP[name][0].coppers), exclude_refs=HOLES)


if __name__ == "__main__":
    for name in board.BOARDS:
        if board.route_path(name).exists():
            for kind, path in write(name).items():
                print(kind, path)
        else:
            print(f"{name}: not routed, no fab files")
