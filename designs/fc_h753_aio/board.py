"""The two boards of the FC H753 stack: outline, mounting, stackup, design
rules and placement, written as ``kicad/fc/fc_h753.kicad_pcb`` and
``kicad/esc/esc_4in1.kicad_pcb`` from the committed schematics.

Decisions (asked and answered):

* two stacked boards, FC over ESC (one 36 x 36 mm board cannot hold the
  parts), the bulk capacitor on leads off the PCB;
* 36 x 36 mm outline around the 30.5 x 30.5 mm stack pattern;
* 4.0 mm holes for M3 soft-mount grommets;
* 6 copper layers, 2 oz on every layer;
* JLCPCB's published multilayer rules (jlcpcb.com/capabilities/pcb-capabilities,
  read 2026-12-24): 0.15/0.15 mm track/space at 2 oz on multilayer boards,
  vias 0.2 mm drill / 0.45 mm pad without the small-via surcharge,
  PTH-to-track 0.28 mm, hole-to-hole 0.5 mm, 0.2 mm copper to routed edge,
  0.15 mm pad-to-silkscreen, 0.1 mm solder-mask bridge.

The nets come from the schematic through KiGen's connectivity (the same
netlist KiCad exports); nothing here names a connection.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "src"))

from kigen import pcb  # noqa: E402
from kigen.connectivity import analyze_connectivity  # noqa: E402
from kigen.netlist import Netlist, netlist_from_connectivity  # noqa: E402

PROJECT_DIR = HERE / "kicad"
# Board name -> (project folder, title).  The same outline, holes and
# stackup for both.
BOARDS = {
    "fc_h753": ("fc", "FC H753 (stack top)"),
    "esc_4in1": ("esc", "4-in-1 ESC (stack bottom)"),
}


def board_path(name: str, directory: Path = PROJECT_DIR) -> Path:
    return Path(directory) / BOARDS[name][0] / f"{name}.kicad_pcb"

# Footprint libraries: KiCad 9's own (the files this design uses, copied
# from the kicad/kicad:9.0 image) and KiGen's generated ones.
FOOTPRINT_DIR = HERE / "footprints"
LIBRARIES = {path.stem: path for path in sorted((FOOTPRINT_DIR / "kicad9").glob("*.pretty"))}
LIBRARIES["KiGen_FC"] = FOOTPRINT_DIR / "KiGen_FC.pretty"
LIBRARIES["KiGen_Board"] = FOOTPRINT_DIR / "KiGen_Board.pretty"

# Outline and mounting.
BOARD_SIZE = 36.0
HOLE_PITCH = 30.5
HOLE_DRILL = 4.0      # M3 grommet
HOLE_KEEPOUT = 0.5    # copper-free ring beyond the hole edge
CORNER_RADIUS = 2.5   # <= the hole's inset, so the holes see straight edges
ORIGIN = (100.0, 100.0)
HOLE_FOOTPRINT = "MountingHole_4.0mm_M3_Grommet"


def board_footprints() -> dict[str, "pcb.ListNode"]:
    """KiGen_Board: footprints of things on the board and not in the
    schematic (written by :func:`write_library`)."""
    return {
        HOLE_FOOTPRINT: pcb.mounting_hole_footprint(
            HOLE_FOOTPRINT, HOLE_DRILL, HOLE_KEEPOUT,
            "Non-plated 4.0 mm hole for an M3 soft-mount grommet, 0.5 mm copper keepout"),
    }


def write_library(directory: Path = FOOTPRINT_DIR / "KiGen_Board.pretty") -> Path:
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    for name, node in board_footprints().items():
        (directory / f"{name}.kicad_mod").write_text(pcb.library_text(node), encoding="utf-8")
    return directory

# Stackup: 6 layers, 2 oz (0.07 mm) copper everywhere, 1.6 mm nominal.
STACKUP = pcb.Stackup(
    coppers=[
        pcb.CopperLayer("F.Cu"),
        pcb.CopperLayer("In1.Cu", kind="power"),   # ground plane
        pcb.CopperLayer("In2.Cu"),                 # signals
        pcb.CopperLayer("In3.Cu", kind="power"),   # battery / power
        pcb.CopperLayer("In4.Cu", kind="power"),   # ground plane
        pcb.CopperLayer("B.Cu"),
    ],
    dielectrics=[
        pcb.Dielectric("prepreg", 0.20),
        pcb.Dielectric("core", 0.24),
        pcb.Dielectric("prepreg", 0.28),
        pcb.Dielectric("core", 0.24),
        pcb.Dielectric("prepreg", 0.20),
    ],
)

RULES = pcb.DesignRules(
    min_clearance=0.15,
    min_track_width=0.15,
    min_via_diameter=0.45,
    min_through_hole_diameter=0.2,
    min_via_annular_width=0.125,
    min_hole_clearance=0.28,
    min_hole_to_hole=0.5,
    min_copper_edge_clearance=0.3,
    min_silk_clearance=0.15,
    min_text_height=1.0,
    min_text_thickness=0.15,
    solder_mask_min_width=0.1,
)

NET_CLASSES = [
    pcb.NetClass("Default", clearance=0.15, track_width=0.2, via_diameter=0.45, via_drill=0.2),
    # Battery and motor phases: copper pours in the layout; tracks, if any, wide.
    pcb.NetClass("HighCurrent", clearance=0.2, track_width=1.0, via_diameter=0.6, via_drill=0.3,
                 patterns=["+BATT", "/battery/BAT_N", "/battery/ISNS_*", "/esc*/PHASE_*"]),
    pcb.NetClass("Power", clearance=0.15, track_width=0.4, via_diameter=0.6, via_drill=0.3,
                 patterns=["+9V", "+5V", "+3V3", "+3V3S", "VBUS", "/power/SW_*", "/power/+5V_BUCK",
                           "/esc*/GVDD", "/esc*/VDD_ESC"]),
    pcb.NetClass("Gate", clearance=0.15, track_width=0.3, via_diameter=0.45, via_drill=0.2,
                 patterns=["/esc*/GH_*", "/esc*/GL_*", "/esc*/BST_*"]),
]


def netlist(name: str, directory: Path | None = None) -> Netlist:
    """A board's schematic netlist, components included.  ``directory`` is
    the board's project folder (default: the committed one)."""
    folder = Path(directory) if directory is not None else PROJECT_DIR / BOARDS[name][0]
    result = analyze_connectivity(folder / f"{name}.kicad_sch", cli_semantics=True)
    return netlist_from_connectivity(result)


def hole_positions() -> list[tuple[float, float]]:
    cx, cy = ORIGIN[0] + BOARD_SIZE / 2, ORIGIN[1] + BOARD_SIZE / 2
    h = HOLE_PITCH / 2
    return [(cx - h, cy - h), (cx + h, cy - h), (cx + h, cy + h), (cx - h, cy + h)]


def staging_placements(nets: Netlist, gap: float = 1.0, row_width: float = 140.0) -> dict[str, pcb.Placement]:
    """Every footprint beside the board, grouped by sheet, in rows, none
    overlapping: the starting point a layout is made from (what KiCad's
    "Update PCB from schematic" does)."""
    placements: dict[str, pcb.Placement] = {}
    x0 = ORIGIN[0] + BOARD_SIZE + 10.0
    y = ORIGIN[1]
    by_sheet: dict[str, list] = {}
    for component in nets.components:
        by_sheet.setdefault(component.sheet_path or "/", []).append(component)

    for sheet in sorted(by_sheet):
        x, row_height = x0, 0.0
        for component in sorted(by_sheet[sheet], key=lambda c: pcb._ref_key(c.ref)):
            box = pcb.courtyard_box(pcb.load_footprint(component.footprint, LIBRARIES))
            w, h = box[2] - box[0], box[3] - box[1]
            if x + w > x0 + row_width:
                x, y, row_height = x0, y + row_height + gap, 0.0
            placements[component.ref] = pcb.Placement(component.ref, x - box[0], y - box[1])
            x += w + gap
            row_height = max(row_height, h)
        y += row_height + 3 * gap
    return placements


def build(name: str, directory: Path | None = None,
          placements: dict[str, pcb.Placement] | None = None) -> pcb.Board:
    nets = netlist(name, directory)
    board = pcb.Board(
        stackup=STACKUP,
        width=BOARD_SIZE,
        height=BOARD_SIZE,
        corner_radius=CORNER_RADIUS,
        origin=ORIGIN,
        title=BOARDS[name][1],
        revision="A",
    )
    pcb.build_board(nets, placements or staging_placements(nets), LIBRARIES, board)
    hole = board_footprints()[HOLE_FOOTPRINT]
    for index, (x, y) in enumerate(hole_positions(), start=1):
        board.footprints.append(pcb.place_board_item(hole, f"KiGen_Board:{HOLE_FOOTPRINT}", f"H{index}", x, y))
    return board


def write_board(directory: Path, name: str) -> Path:
    """Write board ``name`` into its project folder ``directory`` and merge
    its rules and net classes into the project file the schematic writer
    made."""
    directory = Path(directory)
    path = directory / f"{name}.kicad_pcb"
    path.write_text(pcb.board_text(build(name, directory)), encoding="utf-8")
    project_file = directory / f"{name}.kicad_pro"
    existing = json.loads(project_file.read_text(encoding="utf-8")) if project_file.exists() else {}
    project = pcb.project_settings(RULES, NET_CLASSES, existing)
    project_file.write_text(json.dumps(project, indent=2) + "\n", encoding="utf-8")
    return path


if __name__ == "__main__":
    print(write_library())
    for board_name, (folder, _) in BOARDS.items():
        print(write_board(PROJECT_DIR / folder, board_name))
