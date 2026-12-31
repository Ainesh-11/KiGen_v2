"""The two boards of the FC H753 stack: outline, mounting, stackup, design
rules and placement, written as ``kicad/fc/fc_h753.kicad_pcb`` and
``kicad/esc/esc_4in1.kicad_pcb`` from the committed schematics.

Decisions (asked and answered):

* two stacked boards, FC over ESC (one 36 x 36 mm board cannot hold the
  parts), the bulk capacitor on leads off the PCB;
* 36 x 36 mm outline around the 30.5 x 30.5 mm stack pattern;
* 4.0 mm holes for M3 soft-mount grommets;
* 6 copper layers: 1 oz outer and 2 oz inner on the ESC board (2 oz
  outer rules, 0.15/0.15 mm, could not route the gate drivers' 0.4 mm
  pitch pins; the battery current is in the 2 oz inner pours); 1 oz outer
  and 0.5 oz inner on the FC board (it draws 3.6 A at most, and 2 oz rules
  left it too dense to route);
* JLCPCB's published multilayer rules (jlcpcb.com/capabilities/pcb-capabilities,
  read 2026-12-24): track/space 0.09/0.09 mm at 1 oz outer (0.1 here) and
  0.15/0.15 mm at 2 oz (outer; the page gives no inner figures, so the
  ESC's 2 oz inner layers take the 2 oz value), vias 0.2 mm drill /
  0.45 mm pad without the small-via surcharge, via hole to track 0.2 mm,
  via hole to hole 0.2 mm, PTH to track 0.28 mm, pad hole to hole
  0.45 mm, 0.2 mm copper to routed edge, 0.15 mm pad-to-silkscreen,
  0.1 mm solder-mask bridge.

The nets come from the schematic through KiGen's connectivity (the same
netlist KiCad exports); nothing here names a connection.
"""

from __future__ import annotations

import dataclasses
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "src"))

from kigen import pcb, routing  # noqa: E402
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

# Outline and mounting.  Both boards share the centre (the 30.5 mm holes
# and the stack parts line up); the ESC is bigger: its power stage keeps
# each motor pad's area for phase vias (ESC_STACKED), which 36 x 36 could
# not hold with everything else.
CENTRE = (118.0, 118.0)
SIZES = {"fc_h753": 36.0, "esc_4in1": 40.0}
HOLE_PITCH = 30.5
HOLE_DRILL = 4.0      # M3 grommet
HOLE_KEEPOUT = 0.5    # copper-free ring beyond the hole edge
CORNER_RADIUS = 2.5   # <= the hole's inset, so the holes see straight edges


def board_size(name: str) -> float:
    return SIZES[name]


def origin(name: str) -> tuple[float, float]:
    """The board's top-left corner."""
    return (CENTRE[0] - SIZES[name] / 2, CENTRE[1] - SIZES[name] / 2)


def outline_box(name: str) -> tuple[float, float, float, float]:
    x0, y0 = origin(name)
    return (x0, y0, x0 + SIZES[name], y0 + SIZES[name])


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

# Stackups: six layers, 1.6 mm nominal (dielectrics to confirm with
# JLCPCB's build-up, see parts.OPEN_ITEMS).  In1 and In4 are ground planes
# on both boards.
ESC_STACKUP = pcb.Stackup(  # 1 oz outer (the drivers' fine pitch), 2 oz (0.07 mm) inner: battery current
    coppers=[
        pcb.CopperLayer("F.Cu", thickness=0.035),
        pcb.CopperLayer("In1.Cu", kind="power"),   # ground plane
        pcb.CopperLayer("In2.Cu"),                 # signals
        pcb.CopperLayer("In3.Cu"),                 # battery pour round the routes (a routing layer too)
        pcb.CopperLayer("In4.Cu"),                 # ground pour round the routes (second routing layer inside)
        pcb.CopperLayer("B.Cu", thickness=0.035),
    ],
    dielectrics=[
        pcb.Dielectric("prepreg", 0.235),
        pcb.Dielectric("core", 0.24),
        pcb.Dielectric("prepreg", 0.28),
        pcb.Dielectric("core", 0.24),
        pcb.Dielectric("prepreg", 0.235),
    ],
)
FC_STACKUP = pcb.Stackup(  # 1 oz outer, 0.5 oz inner (JLCPCB's default): 3.6 A at most, routing density
    coppers=[
        pcb.CopperLayer("F.Cu", thickness=0.035),
        pcb.CopperLayer("In1.Cu", thickness=0.0175, kind="power"),  # ground plane
        pcb.CopperLayer("In2.Cu", thickness=0.0175),                # signals
        pcb.CopperLayer("In3.Cu", thickness=0.0175),                # signals, +3V3 pour
        pcb.CopperLayer("In4.Cu", thickness=0.0175),  # ground pour round the routes (fifth routing layer)
        pcb.CopperLayer("B.Cu", thickness=0.035),
    ],
    dielectrics=[
        pcb.Dielectric("prepreg", 0.20),
        pcb.Dielectric("core", 0.40),
        pcb.Dielectric("prepreg", 0.24),
        pcb.Dielectric("core", 0.40),
        pcb.Dielectric("prepreg", 0.20),
    ],
)

# JLCPCB, read 2026-12-24: via hole to track 0.2 mm, via hole to hole
# 0.2 mm, PTH to track 0.28 mm, pad hole to hole 0.45 mm.  KiCad has one
# global value for each; the plated pads' stricter ones are custom rules.
# Holes up to 0.35 mm in a pad (the bucks' thermal vias) are vias.
HOLE_RULES = """(version 1)
(rule "Plated pad hole clearance (JLCPCB PTH to track)"
  (constraint hole_clearance (min 0.28mm))
  (condition "A.Type == 'Pad' && A.Pad_Type == 'Through-hole' && A.Hole_Size_X > 0.35mm"))
(rule "Pad hole to hole (JLCPCB)"
  (constraint hole_to_hole (min 0.45mm))
  (condition "(A.Type == 'Pad' && A.Hole_Size_X > 0.35mm) || (B.Type == 'Pad' && B.Hole_Size_X > 0.35mm)"))
"""


def _rules(track_space: float, inner_space: float | None = None, via: tuple[float, float] = (0.45, 0.2),
           annular: float = 0.125) -> pcb.DesignRules:
    """``inner_space``: the inner layers' own track/space, where heavier
    copper than the outer layers' needs more (a custom rule)."""
    inner = "" if inner_space is None else f"""(rule "Inner layer track and space (heavier copper)"
  (layer inner)
  (constraint track_width (min {inner_space}mm))
  (constraint clearance (min {inner_space}mm)))
"""
    return pcb.DesignRules(
        min_clearance=track_space,
        min_track_width=track_space,
        min_via_diameter=via[0],
        min_through_hole_diameter=via[1],
        min_via_annular_width=annular,
        min_hole_clearance=0.2,
        min_hole_to_hole=0.2,
        min_copper_edge_clearance=0.2,
        min_silk_clearance=0.15,
        min_text_height=1.0,
        min_text_thickness=0.15,
        solder_mask_min_width=0.1,
        custom_rules=HOLE_RULES + inner,
    )


# JLCPCB multilayer track/space: 0.09/0.09 mm at 1 oz outer, taken as 0.1
# for margin; 0.15/0.15 mm at 2 oz, which the ESC's inner layers keep.
ESC_INNER_SPACE = 0.15
# The ESC's routed nets take small vias: a 0.45 mm via does not fit beside
# the gate drivers' 0.4 mm pitch pins (channel 4 alone: 11-15 connections
# left with 0.45 mm vias, 3-6 with 0.3 mm).  JLCPCB's multilayer minimum
# is a 0.15 mm hole in a 0.25 mm pad, the pad preferably 0.15 mm over the
# hole: 0.3 / 0.15 mm.  Under a 0.2 mm hole or 0.45 mm pad it costs more
# (parts.OPEN_ITEMS).  The plane fanout and stitching keep their vias.
ESC_VIA = (0.3, 0.15)
ESC_RULES = _rules(0.1, ESC_INNER_SPACE, via=ESC_VIA, annular=(ESC_VIA[0] - ESC_VIA[1]) / 2)
FC_RULES = _rules(0.1)


def layer_minimum(name: str) -> dict[str, float]:
    """Inner layers whose track/space is above the board's (heavier copper)."""
    if name != "esc_4in1":
        return {}
    return {c.name: ESC_INNER_SPACE for c in ESC_STACKUP.coppers[1:-1]}

# Track widths are what the routers lay; the current itself is in the
# pours and planes (power_copper).  What a track carries is a tap: a
# driver's supply or switch-node pin, a bootstrap capacitor, a sense
# divider, all at 0.4-0.5 mm pitch pins a wider track cannot reach.  Every
# ESC class lays the 1 oz minimum: Freerouting leaves a track wider than the
# gate drivers' 0.2 mm pins unrouted, even alone on the board, and between
# 0.4 mm pitch pins only 0.1/0.1 leaves it room to escape them all.  On the
# 2 oz inner layers every class is 0.15/0.15 (layer_minimum).
ESC_NET_CLASSES = [  # every class's vias small (ESC_VIA): their pins are fine-pitch, the current in pours
    pcb.NetClass("Default", clearance=0.1, track_width=0.1, via_diameter=ESC_VIA[0], via_drill=ESC_VIA[1]),
    # Battery and motor phases: copper pours carry the current.
    pcb.NetClass("HighCurrent", clearance=0.1, track_width=0.1, via_diameter=ESC_VIA[0], via_drill=ESC_VIA[1],
                 patterns=["+BATT", "/battery/BAT_N", "/battery/ISNS_*", "/esc*/PHASE_*"]),
    # Gate-drive and logic supplies: tens of mA on average (gate charge at
    # the PWM rate, the ESC MCU), pulses of under 1 A for tens of ns; 0.1 mm
    # of 1 oz copper carries about 0.45 A continuous at a 10 C rise (IPC-2221).
    pcb.NetClass("Power", clearance=0.1, track_width=0.1, via_diameter=ESC_VIA[0], via_drill=ESC_VIA[1],
                 patterns=["/esc*/GVDD", "/esc*/VDD_ESC"]),
    pcb.NetClass("Gate", clearance=0.1, track_width=0.1, via_diameter=ESC_VIA[0], via_drill=ESC_VIA[1],
                 patterns=["/esc*/GH_*", "/esc*/GL_*", "/esc*/BST_*"]),
]
FC_NET_CLASSES = [
    pcb.NetClass("Default", clearance=0.1, track_width=0.1, via_diameter=0.45, via_drill=0.2),
    # The battery to the bucks: 2 A at most (3.6 A from 5 V at 90 % from a
    # 9.9 V pack); 0.6 mm of 1 oz outer copper carries 2.2 A at a 10 C rise
    # (IPC-2221).
    pcb.NetClass("HighCurrent", clearance=0.2, track_width=0.6, via_diameter=0.6, via_drill=0.3,
                 patterns=["+BATT"]),
    # Rails and switch nodes.  +3V3 is a pour (In3.Cu): its pins need only
    # short fanouts, often at 0.5 mm pitch, so it keeps the default width.
    pcb.NetClass("Power", clearance=0.1, track_width=0.3, via_diameter=0.6, via_drill=0.3,
                 patterns=["+9V", "+5V", "VBUS", "/power/SW_*", "/power/+5V_BUCK"]),
]

# name: (stackup, rules, net classes)
SETUP = {
    "fc_h753": (FC_STACKUP, FC_RULES, FC_NET_CLASSES),
    "esc_4in1": (ESC_STACKUP, ESC_RULES, ESC_NET_CLASSES),
}


def netlist(name: str, directory: Path | None = None) -> Netlist:
    """A board's schematic netlist, components included.  ``directory`` is
    the board's project folder (default: the committed one)."""
    folder = Path(directory) if directory is not None else PROJECT_DIR / BOARDS[name][0]
    result = analyze_connectivity(folder / f"{name}.kicad_sch", cli_semantics=True)
    return netlist_from_connectivity(result)


def hole_positions() -> list[tuple[float, float]]:
    cx, cy = CENTRE
    h = HOLE_PITCH / 2
    return [(cx - h, cy - h), (cx + h, cy - h), (cx + h, cy + h), (cx - h, cy + h)]


def staging_placements(nets: Netlist, gap: float = 1.0, row_width: float = 140.0,
                       name: str = "esc_4in1") -> dict[str, pcb.Placement]:
    """Every footprint beside the board, grouped by sheet, in rows, none
    overlapping: the starting point a layout is made from (what KiCad's
    "Update PCB from schematic" does)."""
    placements: dict[str, pcb.Placement] = {}
    x0 = outline_box(name)[2] + 10.0
    y = origin(name)[1]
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


# -- copper outside the footprints -------------------------------------------------------
#
# A board's routing is three parts, all rebuilt from the code and one
# committed file: whole-board ground planes (zones, filled by KiCad's
# filler), a via beside every surface pad of a plane net (kigen.routing.
# fanout, written locked), and the tracks and vias of the autorouter's
# session ``routes/<name>.ses`` (``route.py`` makes it).  A session holds
# only what the router added: the locked fanout stays the code's.

ROUTES_DIR = HERE / "routes"
PLANES = {  # name: [(layer, net)], each over the whole board
    "fc_h753": [("In1.Cu", "GND"), ("In4.Cu", "GND")],
    "esc_4in1": [("In1.Cu", "GND"), ("In3.Cu", "+BATT"), ("In4.Cu", "GND")],
}
POUR_MIN_THICKNESS = 0.2
# Boards whose solid planes also keep that width: the ESC's, full of vias,
# would leave fingers under its 0.15 mm minimum between them.
WIDE_PLANES = {"esc_4in1"}
# Their minimum fill width: at 0.2 mm KiCad still left a 0.12 mm neck to a
# patch of the In3 pour boxed in by ground vias; at 0.3 mm the patch is cut
# off and removed as an island.
WIDE_PLANE_THICKNESS = 0.3
FANOUT_NETS = {"fc_h753": ("GND",), "esc_4in1": ("GND", "+BATT")}
# A via in each pad that holds one whole (JLCPCB fills and caps vias in
# pads on 6-layer boards by default); else a via beside it, stubs up to
# 4 mm in 32 directions: the 0.5 mm-pitch parts' ground pins need room.
FANOUT = routing.FanoutRules(max_stub=4.0, directions=32, via_in_pad=True)


# Ground pins stubbed into their part's exposed pad, not given vias outside
# the pin ring (FanoutRules.to_own_pad): the ESC's gate drivers need the
# ring for their signal pins.  The FC keeps its own vias: its routed
# session was made round them.
OWN_PAD_FANOUT = {"esc_4in1"}


# Boards whose plane fanout takes the routed nets' via (the default
# class's) in place of FANOUT's 0.45/0.2 mm: the ESC's, 0.3/0.15 mm, a
# quarter of the area by the gate drivers' and MCUs' pin rings.
SMALL_FANOUT_VIAS = {"esc_4in1"}
# Connections the committed route leaves open, to draw by hand in KiCad
# (net: connections): the autorouters stall there (the board-wide
# nSLEEP/nFAULT runs through the centre, and esc3's INL_A walled in at
# its gate driver).  The routed board's DRC must show exactly these.
HAND_FINISH = {"esc_4in1": {"/ESC_NSLEEP": 1, "/esc2/GL_B": 1, "/esc4/GL_B": 1, "/esc4/INH_C": 1}}


def fanout_rules(name: str) -> routing.FanoutRules:
    """FANOUT with the board's inner-layer minimum (its vias reach every
    layer), OWN_PAD_FANOUT and SMALL_FANOUT_VIAS."""
    rules = dataclasses.replace(FANOUT, layer_minimum=layer_minimum(name), to_own_pad=name in OWN_PAD_FANOUT)
    if name in SMALL_FANOUT_VIAS:
        default = SETUP[name][2][0]
        rules = dataclasses.replace(rules, via_diameter=default.via_diameter, via_drill=default.via_drill)
    return rules


def route_via_rules(name: str) -> routing.FanoutRules:
    """fanout_rules with the routed nets' via (the default class's): what
    the finishing router lays."""
    default = SETUP[name][2][0]
    return dataclasses.replace(fanout_rules(name), via_diameter=default.via_diameter, via_drill=default.via_drill)

# Signal pins escaped before the autorouter (signal_fanout), by part
# value: e.g. the ESC's 0.4 and 0.5 mm-pitch QFNs, {"esc_4in1":
# ("DRV8328CRUYR", "STM32G051G8U6")}.  Off until a full route shows it
# helps: on channel 1 alone it cut Freerouting's gaps from 18 to 12, but
# about half the driver pins find no room for a via, and an escape the
# router leaves unused is a dangling via KiCad reports.  Stubs as wide as
# the pins; no via in a pin.
SIGNAL_FANOUT: dict[str, tuple[str, ...]] = {}
SIGNAL_FANOUT_RULES = routing.FanoutRules(stub_width=0.2, max_stub=2.5, directions=32, reuse=0.0, knee=1.0)


# The ESC's power copper (power_copper): pours that carry the motor and
# battery current on the outer layers, and the through vias that join them
# to the planes (kigen.routing.stitch: 0.6/0.3 mm, about 2 A each).
STITCH = routing.StitchRules(pitch=0.8, escape_width=0.1)  # a 0.1 mm track out of a field from any pad it surrounds
STRIP_PITCH = 0.8      # via strip rows, GND and +BATT alternating
GATE_BAND = 0.65       # strip vias kept this far (centre) from the gate pins' row: the gates' tracks cross there
POUR_CLEARANCE = 0.2


def _box(shapes) -> tuple[float, float, float, float]:
    bounds = [s.bounds() for s in shapes]
    return (min(b[0] for b in bounds), min(b[1] for b in bounds), max(b[2] for b in bounds), max(b[3] for b in bounds))


def _rect(box) -> list[tuple[float, float]]:
    x0, y0, x1, y1 = (round(v, 4) for v in box)
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def power_copper(name: str, nets: Netlist, placements: dict[str, pcb.Placement], pads) \
        -> tuple[list[routing.Zone], list[tuple[str, "Shape"]]]:
    """The power pours (zones, solid to their pads) and the areas to fill
    with through vias (kigen.routing.stitch), in order.

    ESC, per phase: the low side's drain joined to its motor pad on F.Cu;
    the high side's source run out under the pad on B.Cu, the pad's area
    a field of phase vias; the low side's sources (GND, F.Cu) and the high
    side's drain (+BATT, B.Cu) out into the via strip inboard of the
    stack, whose rows of vias alternate GND and +BATT so each net's copper
    meets its own vias straight across from the MOSFETs.  The rows stop
    short of each phase's gate pins, whose tracks leave across the strip.
    Battery: vias in the +BATT pad, through the BAT_N pad and the shunt's
    pad beneath it, and from the shunt's GND pad out beside the battery
    pads to the ground planes."""
    from kigen.copper import Shape

    if name != "esc_4in1" or not ESC_STACKED:
        return [], []
    zones: list[routing.Zone] = []
    areas: list[tuple[str, Shape]] = []

    def pour(net, layer, box, label, priority=0, whole=False):
        # Overlapping pours of a net on a layer need distinct priorities (KiCad).
        # ``whole``: the routers keep other nets out: a track across would
        # cut the pour from its vias (a strip's tracks cut two MOSFETs' GND
        # pours off; the gate tracks cross the strips between the via rows
        # on In2).
        zones.append(routing.Zone(net, layer, _rect(box), clearance=POUR_CLEARANCE, min_thickness=POUR_MIN_THICKNESS,
                                  connect="solid", name=label, priority=priority, whole=whole))

    def area(net, box):
        areas.append((net, Shape(tuple(_rect(box)))))

    by_ref: dict[str, list] = {}
    for pad in pads:
        by_ref.setdefault(pad.ref, []).append(pad)

    def bounds(ref, keep):
        return _box(p.shape for p in by_ref[ref] if keep(p))

    placer = _placer(name, nets)
    placer.placements.update(placements)
    rows = []          # strip rows: (net, box)
    for index, (edge, _) in MOTOR_CORNERS.items():
        sheet = f"/esc{index}/"
        right = edge == "right"
        roles = _fet_roles(nets, sheet)
        motor = _refs(nets, sheet, "MOTOR")[0]
        stack = [placer.box_of(q) for q in roles.values()]
        sx0, sx1 = min(b[0] for b in stack), max(b[2] for b in stack)
        strip = (sx0 - VIA_STRIP, sx0) if right else (sx1, sx1 + VIA_STRIP)
        k = 0
        for number, phase in (("1", "A"), ("2", "B"), ("3", "C")):
            net = f"{sheet}PHASE_{phase}"
            low, high = roles[(phase, "L")], roles[(phase, "H")]
            mp = bounds(motor, lambda p: p.number == number)
            ld = bounds(low, lambda p: p.net == net)
            ls = bounds(low, lambda p: p.net == "GND")
            hs = bounds(high, lambda p: p.net == net)
            hd = bounds(high, lambda p: p.net == "+BATT")
            lg = bounds(low, lambda p: p.number == "4")
            hg = bounds(high, lambda p: p.number == "4")
            row = placer.box_of(low)
            inner = mp[0] if right else mp[2]
            pour(net, "F.Cu", _box([Shape(tuple(_rect(ld))), Shape(tuple(_rect(mp)))]), f"{net} F", whole=True)
            pour(net, "B.Cu", mp, f"{net} B pad", whole=True)
            pour(net, "B.Cu", (min(hs[0], inner), hs[1], max(hs[2], inner), hs[3]), f"{net} B", priority=1,
                 whole=True)
            area(net, mp)
            # Strip rows, clear of the gates' side of the row.
            if (lg[1] + lg[3]) / 2 > (row[1] + row[3]) / 2:
                ylo, yhi = row[1] + 0.45, min(lg[1], hg[1]) - GATE_BAND
            else:
                ylo, yhi = max(lg[3], hg[3]) + GATE_BAND, row[3] - 0.45
            n = int((yhi - ylo) / STRIP_PITCH + 1e-9) + 1
            y_mid = (ylo + yhi) / 2
            ys = [y_mid + (i - (n - 1) / 2) * STRIP_PITCH for i in range(n)]
            band = (strip[0], ys[0] - STITCH.via_diameter / 2, strip[1], ys[-1] + STITCH.via_diameter / 2)
            for kind, side, pads_box in (("GND", "F.Cu", ls), ("+BATT", "B.Cu", hd)):
                pour(kind, side, pads_box, f"{kind} {low if kind == 'GND' else high}", whole=True)
                join = (band[0], band[1], max(band[2], pads_box[0] + 0.01), band[3]) if right else \
                    (min(band[0], pads_box[2] - 0.01), band[1], band[2], band[3])
                pour(kind, side, join, f"{kind} strip {sheet}{phase}", priority=1, whole=True)
            for y in ys:
                kind = ("GND", "+BATT")[k % 2]
                k += 1
                rows.append((kind, (strip[0], y - STITCH.via_diameter / 2 - 1e-3, strip[1], y + STITCH.via_diameter / 2 + 1e-3)))
    # Vias in the bridge capacitors' pads (a capacitor in the strip joins
    # its pour on its own side and the other side's through them), then
    # the strip rows.
    fets = {c.ref for c in nets.components if c.value == "BSZ018N04LS6"}
    bridge = sorted({cap for cap, pin in served_pins(nets, DECOUPLES).items() if pin[0] in fets}, key=pcb._ref_key)
    for cap in bridge:
        for pad in by_ref[cap]:
            area(pad.net, pad.shape.bounds())
    for kind, box in rows:
        area(kind, box)

    # Battery input.
    battery = next(c.ref for c in nets.components if c.value == "BATTERY")
    shunt = next(c.ref for c in nets.components if c.sheet_path == "/battery/" and len(by_ref.get(c.ref, ())) == 4)
    plus = bounds(battery, lambda p: p.net == "+BATT")
    minus = bounds(battery, lambda p: p.net != "+BATT")
    s_minus = bounds(shunt, lambda p: p.net == "/battery/BAT_N")
    s_gnd = bounds(shunt, lambda p: p.net == "GND")
    area("+BATT", plus)
    area("/battery/BAT_N", (max(minus[0], s_minus[0]), max(minus[1], s_minus[1]),
                            min(minus[2], s_minus[2]), min(minus[3], s_minus[3])))
    # The shunt's GND pad lies under the +BATT pad: its copper runs out to
    # the side away from the BAT_N pad, where the vias can go.
    away = -1 if (s_gnd[0] + s_gnd[2]) / 2 < (s_minus[0] + s_minus[2]) / 2 else 1
    reach = 5.0
    gnd = (s_gnd[0] - reach, s_gnd[1], s_gnd[2], s_gnd[3]) if away < 0 else (s_gnd[0], s_gnd[1], s_gnd[2] + reach, s_gnd[3])
    pour("GND", "B.Cu", gnd, "GND shunt")
    area("GND", gnd)
    for pad in by_ref[next(c.ref for c in nets.components if c.value == "STACK_BATT")]:
        area(pad.net, pad.shape.bounds())
    return zones, areas


def _poured(pad, zones) -> bool:
    """``pad`` meets a pour of its own net on its layer."""
    b = pad.shape.bounds()
    for z in zones:
        if z.net == pad.net and z.layer in pad.layers:
            xs = [p[0] for p in z.polygon]
            ys = [p[1] for p in z.polygon]
            if b[0] < max(xs) and b[2] > min(xs) and b[1] < max(ys) and b[3] > min(ys):
                return True
    return False


def zone_pads(zones):
    """Each pour as a pad of its exact outline (a convex polygon): what
    the routers and the clean-up see of a pour, copper of its net that
    joins what lies in it (KiCad's fill does) and that other nets keep
    clear of."""
    from kigen.copper import PadCopper, Shape

    return [PadCopper("~pour", z.name, z.net, frozenset({z.layer}), Shape(tuple(z.polygon), 0.0)) for z in zones]


def fixed_copper(name: str, nets: Netlist, placements: dict[str, pcb.Placement], pads=None):
    """The code's own copper beside the planes: (the locked fanout and
    stitching vias, the power pours).  Pads in a pour of their net get no
    fanout via: the pour's vias serve them."""
    stackup, _, classes = SETUP[name]
    layers = pcb.copper_names(len(stackup.coppers))
    pads = pads if pads is not None else board_pads(nets, placements, layers)
    zones, areas = power_copper(name, nets, placements, pads)
    fan = routing.Routes()
    if FANOUT_NETS.get(name):
        fan = plane_fanout(name, nets, placements, pads, skip=lambda p: _poured(p, zones))
    if areas:
        outline = routing.Outline(*outline_box(name), CORNER_RADIUS)
        stitch_rules = dataclasses.replace(STITCH, layer_minimum=layer_minimum(name))
        stitched = routing.stitch(areas, pads, layers, outline, routing.net_class_clearance(classes), stitch_rules,
                                  keepouts=keepouts(nets, placements, layers), fixed=fan)
        fan = routing.Routes(fan.tracks, fan.vias + stitched.vias, fan.unplaced)
    escape = signal_fanout(name, nets, placements, pads, fan, zones)
    fan = routing.Routes(fan.tracks + escape.tracks, fan.vias + escape.vias, fan.unplaced + escape.unplaced)
    return fan, zones


def signal_fanout(name: str, nets: Netlist, placements: dict[str, pcb.Placement], pads, fixed: routing.Routes,
                  zones) -> routing.Routes:
    """A stub and a via by each routed signal pin of the parts
    SIGNAL_FANOUT names, clear of the pads, pours and ``fixed`` copper:
    the autorouter then starts from a via on any layer.  Freerouting
    otherwise seals 0.4 mm-pitch pins in behind its own first tracks and
    leaves them open."""
    values = SIGNAL_FANOUT.get(name)
    if not values:
        return routing.Routes()
    stackup, _, classes = SETUP[name]
    layers = pcb.copper_names(len(stackup.coppers))
    refs = {c.ref for c in nets.components if c.value in values}
    count: dict[str, int] = {}
    for pad in pads:
        count[pad.net] = count.get(pad.net, 0) + 1
    skip = PLANE_NETS | set(FANOUT_NETS.get(name, ()))
    todo = [p for p in pads if p.ref in refs and p.net and p.net not in skip and count[p.net] > 1
            and not p.net.startswith("unconnected") and not _poured(p, zones)]
    obstacles = routing.pad_obstacles(pads + zone_pads(zones))
    for via in fixed.vias:
        for layer in layers:
            obstacles.add_copper(layer, routing.Shape((via.at,), via.diameter / 2), via.net, via)
        obstacles.add_hole(routing.Shape((via.at,), via.drill / 2), via.net, via)
    for track in fixed.tracks:
        obstacles.add_copper(track.layer, routing.Shape((track.start, track.end), track.width / 2), track.net, track)
    return routing.fanout(todo, {p.net for p in todo}, layers, routing.Outline(*outline_box(name), CORNER_RADIUS),
                          routing.net_class_clearance(classes), SIGNAL_FANOUT_RULES,
                          keepouts=keepouts(nets, placements, layers), strict=False, obstacles=obstacles)


def route_path(name: str) -> Path:
    return ROUTES_DIR / f"{name}.ses"


def hand_path(name: str) -> Path:
    """Edits drawn over the router's session: where it left a pin walled
    in, the connection drawn by hand and the tracks it crosses re-drawn."""
    return ROUTES_DIR / f"{name}.hand.json"


def apply_hand(name: str, routes: routing.Routes) -> routing.Routes:
    """The session's routes with the board's hand edits (hand_path): the
    tracks and vias listed under "remove"/"remove_vias" taken out (each
    must be there), those under "tracks"/"vias" added (the board's routed
    via, ESC_VIA on the ESC)."""
    path = hand_path(name)
    if not path.exists():
        return routes
    edit = json.loads(path.read_text(encoding="utf-8"))
    key = lambda net, layer, a, b: (net, layer, tuple(sorted((tuple(round(c, 4) for c in a), tuple(round(c, 4) for c in b)))))
    gone = {key(*r) for r in edit.get("remove", [])}
    gone_vias = {(net, tuple(round(c, 4) for c in at)) for net, at in edit.get("remove_vias", [])}
    tracks = [t for t in routes.tracks if key(t.net, t.layer, t.start, t.end) not in gone]
    vias = [v for v in routes.vias if (v.net, tuple(round(c, 4) for c in v.at)) not in gone_vias]
    if len(routes.tracks) - len(tracks) != len(gone) or len(routes.vias) - len(vias) != len(gone_vias):
        raise ValueError(f"{path}: an edit removes copper the session does not have")
    diameter, drill = SETUP[name][2][0].via_diameter, SETUP[name][2][0].via_drill
    tracks += [routing.Track(net, layer, width, tuple(a), tuple(b)) for net, layer, width, a, b in edit.get("tracks", [])]
    vias += [routing.Via(net, tuple(at), diameter, drill) for net, at in edit.get("vias", [])]
    return routing.Routes(tracks, vias, routes.unplaced)


def board_pads(nets: Netlist, placements: dict[str, pcb.Placement], layers: list[str]):
    """The copper pads of every component, as kigen.copper shapes."""
    from kigen import copper

    _, by_ref = pcb.pad_nets_for(nets)
    pads = []
    for c in nets.components:
        named = {pin: pad.name for pin, pad in by_ref.get(c.ref, {}).items()}
        pads += copper.footprint_copper(c.ref, pcb.load_footprint(c.footprint, LIBRARIES), placements[c.ref],
                                        named, layers)
    return pads


def keepouts(nets: Netlist, placements: dict[str, pcb.Placement], layers: list[str]):
    """The mounting holes' copper keepout rings and the footprints' own
    keepout areas."""
    from kigen import copper

    out = [copper.Shape(((x, y),), HOLE_DRILL / 2 + HOLE_KEEPOUT) for x, y in hole_positions()]
    for c in nets.components:
        out += copper.footprint_keepouts(pcb.load_footprint(c.footprint, LIBRARIES), placements[c.ref], layers)
    return out


def plane_fanout(name: str, nets: Netlist, placements: dict[str, pcb.Placement], pads=None, skip=None):
    """kigen.routing.fanout for the board's plane nets (strict=False: a pad
    left without a via is the autorouter's).  Pads ``skip`` says are given
    no via (they stay obstacles)."""
    stackup, _, classes = SETUP[name]
    layers = pcb.copper_names(len(stackup.coppers))
    outline = routing.Outline(*outline_box(name), CORNER_RADIUS)
    pads = pads if pads is not None else board_pads(nets, placements, layers)
    todo = [p for p in pads if not (skip and skip(p))]
    return routing.fanout(todo, FANOUT_NETS.get(name, ()), layers, outline,
                          routing.net_class_clearance(classes), fanout_rules(name),
                          keepouts=keepouts(nets, placements, layers), strict=False,
                          obstacles=routing.pad_obstacles(pads))


def copper_items(name: str, nets: Netlist, placements: dict[str, pcb.Placement], net_names: list[str],
                 routed: bool | Path = True) -> list[pcb.ListNode]:
    """Zones, the locked fanout and (``routed``) the session's routes, as
    board nodes with stable uuids.  ``routed`` may name a session other
    than the committed one."""
    codes = {net: code for code, net in enumerate(net_names, start=1)}
    x0, y0, x1, y1 = outline_box(name)
    items = []
    kinds = {c.name: c.kind for c in SETUP[name][0].coppers}
    for layer, net in PLANES.get(name, []):
        # A pour among routes: fingers narrower than JLCPCB's 0.09 mm
        # between tracks must go, so its fill keeps 0.2 mm or more.
        thickness = WIDE_PLANE_THICKNESS if name in WIDE_PLANES else \
            POUR_MIN_THICKNESS if kinds[layer] != "power" else routing.Zone.min_thickness
        zone = routing.Zone(net, layer, [(x0, y0), (x1, y0), (x1, y1), (x0, y1)], name=f"{net} plane {layer}",
                            min_thickness=thickness)
        items.append(routing.zone_node(zone, codes[net], pcb._uuid(name, "zone", layer, net)))
    layers = pcb.copper_names(len(SETUP[name][0].coppers))
    pads = board_pads(nets, placements, layers)
    fan, pours = fixed_copper(name, nets, placements, pads)
    items += [routing.zone_node(z, codes[z.net], pcb._uuid(name, "pour", z.layer, z.name)) for z in pours]
    items += [routing.via_node(v, codes[v.net], pcb._uuid(name, "fanout-via", i), locked=True)
              for i, v in enumerate(fan.vias)]
    items += [routing.track_node(t, codes[t.net], pcb._uuid(name, "fanout-track", i), locked=True)
              for i, t in enumerate(fan.tracks)]
    session = routed if isinstance(routed, Path) else route_path(name)
    if routed and session.exists():
        planes: dict[str, set[str]] = {}
        for layer, net in PLANES.get(name, []):
            planes.setdefault(net, set()).add(layer)
        # The router's clean-up can leave pieces that lead nowhere.
        routes = routing.prune_dangling(routing.read_session(session, layers), pads + zone_pads(pours), fan, planes)
        if session == route_path(name):  # the edits are drawn over the committed session
            routes = apply_hand(name, routes)
        # Ends grazing a pad or pour reach into it (KiCad's connection width).
        # Keeping clear of other nets' copper: a pour's fill keeps clear of
        # another net's via in it.
        from kigen.copper import Shape
        vias = fan.vias + routes.vias
        others = [(p.net, p.layers, p.shape) for p in pads] + \
            [(v.net, frozenset(layers), Shape((v.at,), v.diameter / 2)) for v in vias] + \
            [(t.net, frozenset((t.layer,)), Shape((t.start, t.end), t.width / 2)) for t in fan.tracks + routes.tracks]
        routes = routing.join_deeper(routes, pads + zone_pads(pours), others=others,
                                     clearance=routing.net_class_clearance(SETUP[name][2]))
        items += [routing.via_node(v, codes[v.net], pcb._uuid(name, "via", i)) for i, v in enumerate(routes.vias)]
        items += [routing.track_node(t, codes[t.net], pcb._uuid(name, "track", i))
                  for i, t in enumerate(routes.tracks)]
    return items


def build(name: str, directory: Path | None = None,
          placements: dict[str, pcb.Placement] | None = None, routed: bool | Path = True) -> pcb.Board:
    nets = netlist(name, directory)
    board = pcb.Board(
        stackup=SETUP[name][0],
        width=board_size(name),
        height=board_size(name),
        corner_radius=CORNER_RADIUS,
        origin=origin(name),
        title=BOARDS[name][1],
        revision="A",
    )
    if placements is None:
        layout = LAYOUTS.get(name)
        placements = layout(nets).placements if layout else staging_placements(nets, name=name)
    # Too dense for readable references on the silkscreen: they stay on the
    # fabrication layers (assembly drawing).
    pcb.build_board(nets, placements, LIBRARIES, board, reference_on_silk=False)
    hole = board_footprints()[HOLE_FOOTPRINT]
    for index, (x, y) in enumerate(hole_positions(), start=1):
        board.footprints.append(pcb.place_board_item(hole, f"KiGen_Board:{HOLE_FOOTPRINT}", f"H{index}", x, y))
    board.copper = copper_items(name, nets, placements, board.nets, routed)
    board.kigen_pads = board_pads(nets, placements, pcb.copper_names(len(SETUP[name][0].coppers)))
    return board


def write_board(directory: Path, name: str, routed: bool | Path = True, fill: bool = True) -> Path:
    """Write board ``name`` into its project folder ``directory`` and merge
    its rules and net classes into the project file the schematic writer
    made.  Zones are filled by KiCad's own filler (``fill``; needs KiCad,
    see kigen.kicad_cli), its fill copied into KiGen's text."""
    directory = Path(directory)
    path = directory / f"{name}.kicad_pcb"
    board = build(name, directory, routed=routed)
    path.write_text(pcb.board_text(board), encoding="utf-8")
    project_file = directory / f"{name}.kicad_pro"
    existing = json.loads(project_file.read_text(encoding="utf-8")) if project_file.exists() else {}
    _, rules, classes = SETUP[name]
    project = pcb.project_settings(rules, classes, existing)
    project_file.write_text(json.dumps(project, indent=2) + "\n", encoding="utf-8")
    rules_file = directory / f"{name}.kicad_dru"
    if rules.custom_rules:
        rules_file.write_text(rules.custom_rules, encoding="utf-8")
    elif rules_file.exists():
        rules_file.unlink()
    # The filler reads the clearances from the project: fill after it is written.
    zones = [n for n in board.copper if n.items and getattr(n.items[0], "value", None) == "zone"]
    if zones and fill:
        _fill(path, board, zones, rules.min_track_width, getattr(board, "kigen_pads", []))
    return path


def _fill(path: Path, board: pcb.Board, zones: list, min_width: float, pads=(), rounds: int = 3) -> None:
    """Fill the zones with KiCad's filler.  KiCad leaves a web of fill
    between two knockouts however thin it comes: each web narrower than
    ``min_width`` (KiCad's minimum connection width) gets a rule area
    keeping fill out across it, and the zones are filled again."""
    import tempfile

    from kigen.kicad_cli import fill_zones, find_kicad_cli
    from kigen.sexpr import parse

    if find_kicad_cli() is None:
        print(f"warning: {path.name}: zones left unfilled (no KiCad; set KIGEN_KICAD_CLI)", file=sys.stderr)
        return
    from kigen.copper import Shape, distance

    def covered(net, layer, point):
        spot = Shape((point,), 0.0)
        return any(p.net == net and layer in p.layers and distance(spot, p.shape) <= 1e-6 for p in pads)

    cuts = 0
    for round_ in range(rounds + 1):
        with tempfile.TemporaryDirectory() as temp:
            filled = fill_zones(path, Path(temp) / "filled.kicad_pcb")
            done = routing.apply_fills(zones, parse(filled.read_text(encoding="utf-8")))
        webs = [w for zone in zones for w in routing.fill_webs(zone, min_width, covered=covered)]
        if webs and round_ < rounds:
            for layer, p, q, _ in webs:
                board.copper.append(routing.fill_keepout_node(
                    layer, routing.web_cut(p, q, min_width), pcb._uuid(path.stem, "web", cuts), f"web {cuts}"))
                cuts += 1
        path.write_text(pcb.board_text(board), encoding="utf-8")
        if not webs:
            break
    else:
        print(f"warning: {path.name}: {len(webs)} fill web(s) under {min_width} mm left", file=sys.stderr)
    if done < len(zones):
        print(f"warning: {path.name}: {len(zones) - done} zone(s) have no fill", file=sys.stderr)




# ---------------------------------------------------------------------------
# Placement
# ---------------------------------------------------------------------------
#
# Board coordinates: x right, y down (KiCad), the board's front (the
# aircraft's nose) at the top edge.  PX4 quad X: motor 1 front right,
# 2 rear left, 3 front left, 4 rear right (PX4 airframe reference); each
# ESC channel sits at its motor's corner so the motor leads are short.

from kigen.placement import Footprint, Placer, pad_position, served_pins  # noqa: E402

DECOUPLES = "KiGen_Decouples"   # schematic.DECOUPLES: the pin a capacitor serves

EDGE_MARGIN = 0.1     # courtyard to edge: pads keep 0.35 mm (courtyards are pad + 0.25)
MOTOR_CORNERS = {1: ("right", "front"), 2: ("left", "rear"), 3: ("left", "front"), 4: ("right", "rear")}
# Stack parts at the same spot on both boards (the cable and the pair run straight up).
STACK_AT = (118.0, 102.8)       # STACK connector, top side
STACK_ROTATION = 180
ROW_PULL = 2.0                  # FC: cost per mm of a buck off its inductor's row (keeps room for its input capacitor)
MCU_OFFSET = -4.5               # FC: MCU centre from the board centre (x), mm
USB_EDGE_LINE = 3.675           # GCT USB4105 footprint: its "PCB Edge" line, footprint y
STACK_BATT_AT = (127.5, 133.6)  # STACK_BATT pads, top side
PLANE_NETS = {"GND", "+BATT"}  # inner planes: say nothing about where a part belongs
# ESC power stage.  False: the MOSFET pair of each phase on the bottom under
# its motor pad (about 8-10 phase vias: some 20 A a phase).  True: the
# pair stacked on both sides inboard of the pad, the pad's area a via
# field; needs the 40 x 40 ESC.
ESC_STACKED = True
DRIVER_BACK = 1.0   # mm round a gate driver's courtyard its MCU stays out of, on the back
VIA_STRIP = 2.4     # ESC_STACKED: kept free inboard of each MOSFET stack for its GND and +BATT vias, mm
# Escape room round leadless fine-pitch parts (Placer.escape): courtyards
# alone leave 0.465 mm pad to pad, one 0.1/0.1 track; 0.15 more gives two.
# The FC's IMU had a pad column whose capacitors left one track's room
# for three connections.  (ESC: 0.8 mm fits and routes no better.)
# Kept clear on top in front of an ESC gate driver's logic side while its
# MCU is placed (mm).  1.0 moves the rear MCUs (U5, U9) 1 mm forward, as
# far from their drivers as the front ones (on the bottom); off until a
# route on that placement beats the committed one.
LOGIC_BAND = 0.0
ESCAPE = {"fc_h753": 0.15, "esc_4in1": 0.15}


def _placer(name: str, nets: Netlist) -> Placer:
    footprints = {c.ref: Footprint.load(c.ref, c.footprint, LIBRARIES, silk_gap=SETUP[name][1].min_silk_clearance)
                  for c in nets.components}
    outline = outline_box(name)
    hole = board_footprints()[HOLE_FOOTPRINT]
    box = pcb.courtyard_box(hole)
    keepouts = [((x + box[0], y + box[1], x + box[2], y + box[3]), "both") for x, y in hole_positions()]
    return Placer(outline, footprints, nets, keepouts=keepouts, margin=EDGE_MARGIN, grid=0.25, escape=ESCAPE[name])


def _orient(placer: Placer, ref: str, x: float, y: float, back: bool, want) -> float:
    """The rotation (of 0/90/180/270) whose pads satisfy ``want(pads)``,
    ``pads`` mapping number to board (x, y)."""
    from kigen.placement import pad_position
    fp = placer.footprints[ref]
    for rotation in (0, 90, 180, 270):
        p = pcb.Placement(ref, x, y, rotation, back)
        pads: dict[str, list[tuple[float, float]]] = {}
        for number, px, py in fp.pads:
            pads.setdefault(number, []).append(pad_position(fp, px, py, p))
        # Each number at the centre of its pads.
        centres = {n: (sum(x for x, _ in v) / len(v), sum(y for _, y in v) / len(v)) for n, v in pads.items()}
        if want(centres):
            return rotation
    raise ValueError(f"no rotation of {ref} meets the condition")


def _refs(nets: Netlist, sheet: str, value: str) -> list[str]:
    return sorted((c.ref for c in nets.components if c.sheet_path == sheet and c.value == value), key=pcb._ref_key)


def _fet_roles(nets: Netlist, sheet: str) -> dict[tuple[str, str], str]:
    """(phase, "H"/"L") -> MOSFET reference, from the nets on its pins."""
    roles = {}
    pins = {}
    for net in nets.nets:
        for node in net.nodes:
            pins.setdefault(node.ref, {})[node.pin] = net.name
    for ref in _refs(nets, sheet, "BSZ018N04LS6"):
        gate = pins[ref]["4"]                       # /escN/GATE_HA ...
        side, phase = gate[-2], gate[-1]
        roles[(phase, side)] = ref
    return roles


def _logic_forward(placer: Placer, ref: str, pin_net: str = "ESC_NSLEEP") -> tuple[float, ...]:
    """The rotations (top side) that put ``ref``'s pin on ``pin_net`` on
    the side of the part facing the board's front (up, -y)."""
    number = next(n for n, net in placer.nets(ref).items() if net.endswith(pin_net))
    fp = placer.footprints[ref]
    out = []
    for rotation in (0, 90, 180, 270):
        x, y = next(pad_position(fp, px, py, pcb.Placement(ref, 0.0, 0.0, rotation, False))
                    for n, px, py in fp.pads if n == number)
        if y < 0 and abs(y) > abs(x):
            out.append(rotation)
    return tuple(out)


def esc_layout(nets: Netlist) -> Placer:
    placer = _placer("esc_4in1", nets)
    x0, y0, x1, y1 = outline_box("esc_4in1")
    cx = CENTRE[0]
    inset = (board_size("esc_4in1") - HOLE_PITCH) / 2 + HOLE_DRILL / 2 + HOLE_KEEPOUT  # hole keep-out edge from the board edge
    motor = placer.footprints[_refs(nets, "/esc1/", "MOTOR")[0]]
    fet = placer.footprints[_refs(nets, "/esc1/", "BSZ018N04LS6")[0]]
    # A channel's length along the edge: its motor pads or three MOSFETs side by side.
    span = max(motor.box[2] - motor.box[0], 3 * (fet.box[2] - fet.box[0]))
    centres = {"front": y0 + inset + span / 2 + EDGE_MARGIN, "rear": y1 - inset - span / 2 - EDGE_MARGIN}

    # Fixed: stack parts, battery pads (rear edge), shunt under them.
    root = {c.value: c.ref for c in nets.components if c.sheet_path == "/"}
    placer.fix(root["STACK"], *STACK_AT, rotation=STACK_ROTATION)
    placer.fix(root["STACK_BATT"], *STACK_BATT_AT)
    battery = _refs(nets, "/battery/", "BATTERY")[0]
    placer.flush(battery, x=cx, bottom=True)
    shunt = next(c.ref for c in nets.components if c.sheet_path == "/battery/" and c.value == "0.2m")
    placer.flush(shunt, x=cx, bottom=True, back=True)

    served = served_pins(nets, DECOUPLES)
    blocks = {}
    strips = []    # ESC_STACKED: the via strips, open to the bridge capacitors only
    for index, (edge, end) in MOTOR_CORNERS.items():
        sheet = f"/esc{index}/"
        cy = centres[end]
        inward = 1 if edge == "left" else -1
        xedge = x0 if edge == "left" else x1
        # Motor pads on top at the edge, pads along the edge, phase A at the front.
        pads = _refs(nets, sheet, "MOTOR")[0]
        rotation = _orient(placer, pads, 0, 0, False, lambda p: p["1"][1] < p["3"][1])
        placer.flush(pads, y=cy, rotation=rotation, left=edge == "left", right=edge == "right")
        if ESC_STACKED:
            # Each phase's MOSFETs stacked inboard of its motor pad, off the
            # pads: the low side on top with its drain (the phase) facing the
            # pad, joined to it on F.Cu; the high side below it on the bottom
            # with its source (the phase) facing the edge, so the bottom phase
            # copper runs out under the motor pad, which is all via field.
            # Low-side sources (GND) and high-side drains (+BATT) face the
            # board centre, where a strip is kept for their vias.
            roles = _fet_roles(nets, sheet)
            motor_pads = dict((n, (x, y)) for n, x, y in placer.pads(pads))
            motor_box = placer.box_of(pads)

            def drains(s):
                def want(p):
                    drain = [p[n] for n in ("5", "6", "7", "8")]
                    source = [p[n] for n in ("1", "2", "3")]
                    dx = sum(x for x, _ in drain) / 4 - sum(x for x, _ in source) / 3
                    dy = sum(y for _, y in drain) / 4 - sum(y for _, y in source) / 3
                    return dx * s > 0 and abs(dx) > abs(dy)
                return want

            stack = []
            for number, phase in (("1", "A"), ("2", "B"), ("3", "C")):
                py = motor_pads[number][1]
                for ref, back, facing in ((roles[(phase, "L")], False, -inward), (roles[(phase, "H")], True, inward)):
                    rotation = _orient(placer, ref, 0, 0, back, drains(facing))
                    rel = placer.box_of(ref, pcb.Placement(ref, 0, 0, rotation, back))
                    fx = motor_box[0] - rel[2] if edge == "right" else motor_box[2] - rel[0]
                    placer.fix(ref, round(fx, 4), py, rotation, back=back)
                    stack.append(placer.box_of(ref))
            sx0, sy0 = min(b[0] for b in stack), min(b[1] for b in stack)
            sx1, sy1 = max(b[2] for b in stack), max(b[3] for b in stack)
            strip = (sx0 - VIA_STRIP, sy0, sx0, sy1) if edge == "right" else (sx1, sy0, sx1 + VIA_STRIP, sy1)
            strips.append((strip, "both"))
            placer.keepouts.append(strips[-1])
            placer.keepouts.append((motor_box, "B"))   # under the motor pads: phase vias

            inner = strip[0] if edge == "right" else strip[2]
            blocks[index] = (inner + inward * 3.0, cy)
            # Gate driver on top, inboard of the stack; the ESC MCU by it on
            # either side (the top's centre holds only six of the eight).
            driver = _refs(nets, sheet, "DRV8328CRUYR")[0]
            # Its logic side (the MCU's six inputs, nSLEEP, nFAULT) faces
            # the board's front, where its MCU and the stack connector are:
            # facing the MOSFETs, those pins wrapped round the chip, and the
            # left channels' (esc2, esc3) left INL_A and nSLEEP walled in.
            placer.place_near(driver, (inner + inward * 2.7, cy), sides=(False,),
                              rotations=_logic_forward(placer, driver))
            # Not back to back with the driver: two QFNs there leave neither
            # room for an escape via (Freerouting then leaves a channel's
            # driver nets open even with the board to themselves).
            dx0, dy0, dx1, dy1 = placer.box_of(driver)
            back = ((dx0 - DRIVER_BACK, dy0 - DRIVER_BACK, dx1 + DRIVER_BACK, dy1 + DRIVER_BACK), "B")
            placer.keepouts.append(back)
            # A band on top in front of its logic side: an MCU there, on
            # the driver's side, filled it with its own lines, which the
            # board-wide nSLEEP and nFAULT then could not cross.
            band = ((dx0, dy0 - LOGIC_BAND, dx1, dy0), "F")
            if LOGIC_BAND:
                placer.keepouts.append(band)
            mcu = _refs(nets, sheet, "STM32G051G8U6")[0]
            placer.place_connected(mcu, ignore=PLANE_NETS, sides=(False, True), rotations=(0, 90, 180, 270))
            placer.keepouts.remove(back)
            if LOGIC_BAND:
                placer.keepouts.remove(band)
        else:
            # MOSFETs on the bottom under the pads: one row per phase at its
            # pad, low side at the edge, high side inboard with its drain
            # (+BATT) facing the board centre, the switch node between them.
            roles = _fet_roles(nets, sheet)
            motor_pads = dict((n, (x, y)) for n, x, y in placer.pads(pads))

            def towards_centre(p, s=inward):
                drain = [p[n] for n in ("5", "6", "7", "8")]
                source = [p[n] for n in ("1", "2", "3")]
                dx = sum(x for x, _ in drain) / 4 - sum(x for x, _ in source) / 3
                dy = sum(y for _, y in drain) / 4 - sum(y for _, y in source) / 3
                return dx * s > 0 and abs(dx) > abs(dy)

            for number, phase in (("1", "A"), ("2", "B"), ("3", "C")):
                py = motor_pads[number][1]
                low, high = roles[(phase, "L")], roles[(phase, "H")]
                r_low = _orient(placer, low, 0, 0, True, towards_centre)
                p_low = placer.flush(low, y=py, rotation=r_low, back=True,
                                     left=edge == "left", right=edge == "right")
                r_high = _orient(placer, high, 0, 0, True, towards_centre)
                rel = placer.box_of(high, pcb.Placement(high, 0, 0, r_high, True))
                low_box = placer.box_of(low)
                hx = low_box[2] - rel[0] if edge == "left" else low_box[0] - rel[2]
                placer.fix(high, round(hx, 4), py, r_high, back=True)

            blocks[index] = (xedge + inward * 9.0, cy)
            # Gate driver and ESC MCU on top, inboard of the pads.
            driver = _refs(nets, sheet, "DRV8328CRUYR")[0]
            placer.place_near(driver, (xedge + inward * 9.5, cy), sides=(False,))
            mcu = _refs(nets, sheet, "STM32G051G8U6")[0]
            placer.place_connected(mcu, ignore=PLANE_NETS, sides=(False,), rotations=(0, 90, 180, 270))

    # The bridge capacitors once every MOSFET is down (a channel's must not
    # take the next one's room), each by its high side's drain: the
    # half-bridge's switching loop.  Stacked: on either side (on top, by
    # the low side's sources; the loop closes through the planes).
    fets = {c.ref for c in nets.components if c.value == "BSZ018N04LS6"}
    for cap, pin in sorted(served.items(), key=lambda item: pcb._ref_key(item[0])):
        if pin[0] in fets:
            placer.place_by_pin(cap, pin, placer.decoupling(cap, {"GND"}),
                                sides=(True, False) if ESC_STACKED else (True,))

    # Battery sheet's small parts by the battery pads and shunt.
    for component in nets.components:
        if component.sheet_path == "/battery/" and component.ref not in placer.placements:
            placer.place_connected(component.ref, ignore={"GND"}, fallback=(cx, y1 - 8))

    # The rest: decoupling by the pins the schematic names (the bridge
    # capacitors by their high side's drain), the others by what they
    # connect to, +BATT and GND being planes here.
    def fallback(component):
        index = int(component.sheet_path[4]) if component.sheet_path.startswith("/esc") else None
        return blocks.get(index, CENTRE)

    _place_rest(placer, nets, {"GND"}, fallback, ignore=PLANE_NETS, local_first=True)

    assert not placer.overlaps()
    return placer


_SI = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3}


def _farads(value: str) -> float:
    number = value.rstrip("FfpnumPNUM")
    unit = value[len(number):len(number) + 1].lower()
    try:
        return float(number) * _SI.get(unit, 1.0)
    except ValueError:
        return float("inf")


def _place_rest(placer: Placer, nets: Netlist, ground: set[str], fallback, first=(),
                ignore: set[str] | None = None, per_sheet: bool = False, local_first: bool = False) -> None:
    """Everything not yet placed: the remaining multi-pad parts (ICs,
    crystals) by what they connect to, then each decoupling capacitor by
    the pin it is given, smallest value first (the high-frequency ones
    nearest), then the rest by what they connect to, biggest first.
    Sheets in ``first`` order go first within each step; ``ignore``: nets
    that say nothing about where a part belongs (default ``ground``).
    ``local_first``: before the decoupling, the two-pad parts whose nets
    (ground aside) all reach one multi-pad part (a charge pump's flying
    capacitor, a bootstrap capacitor, the decoupling of a supply only that
    part uses), each by that part's pins (a decoupling capacitor by the
    pin it serves)."""
    by_ref = {c.ref: c for c in nets.components}
    sheet_of = {c.ref: c.sheet_path for c in nets.components}
    rank = {sheet: i for i, sheet in enumerate(first)}
    ignore = ground if ignore is None else ignore

    def area(ref: str) -> float:
        b = placer.footprints[ref].box
        return (b[2] - b[0]) * (b[3] - b[1])

    def remaining():
        return [c.ref for c in nets.components if c.ref not in placer.placements and c.ref in todo]

    pins = served_pins(nets, DECOUPLES)
    for cap, (other, number) in pins.items():
        if placer.nets(other).get(number) != placer.decoupling(cap, ground):
            raise ValueError(f"{cap} serves {other}.{number}, which is not on its net")
    # One sheet at a time (``per_sheet``: a sheet's parts take the room by
    # its own ICs before the next sheet's), else the whole board per step.
    sheets = sorted({c.sheet_path for c in nets.components if c.ref not in placer.placements},
                    key=lambda sheet: (rank.get(sheet, len(rank)), sheet))
    groups = [{c.ref for c in nets.components if c.sheet_path == sheet} for sheet in sheets] if per_sheet \
        else [{c.ref for c in nets.components}]
    for todo in groups:
        _place_group(placer, by_ref, sheet_of, rank, ground, ignore, fallback, pins, remaining, area, local_first)
    same = lambda a, b: (by_ref[a].footprint, by_ref[a].value) == (by_ref[b].footprint, by_ref[b].value)  # noqa: E731
    placer.refine(pins, ground, same)


def _local_to(placer: Placer, ref: str, ignore: set[str]) -> str | None:
    """The placed multi-pad part every net of the two-pad ``ref`` reaches
    (``ignore`` aside), if there is one."""
    names = [n for n in set(placer.nets(ref).values()) if n and n not in ignore]
    if len(placer.footprints[ref].pads) != 2 or not names:
        return None
    reach = None
    for net in names:
        parts = {other for other, *_ in placer._pads_on.get(net, ())
                 if other != ref and other in placer.placements and len(placer.footprints[other].pads) > 2}
        reach = parts if reach is None else reach & parts
    return min(reach, key=pcb._ref_key) if reach else None


def _place_group(placer, by_ref, sheet_of, rank, ground, ignore, fallback, pins, remaining, area,
                 local_first=False) -> None:
    big = sorted((r for r in remaining() if len(placer.footprints[r].pads) > 2),
                 key=lambda r: (rank.get(sheet_of[r], len(rank)), -area(r), pcb._ref_key(r)))
    for ref in big:
        placer.place_connected(ref, ignore=ignore, fallback=fallback(by_ref[ref]))

    if local_first:
        local = sorted((r for r in remaining() if _local_to(placer, r, ignore | ground)),
                       key=lambda r: (rank.get(sheet_of[r], len(rank)), -area(r), pcb._ref_key(r)))
        for ref in local:
            if placer.decoupling(ref, ground) and ref in pins:
                placer.place_by_pin(ref, pins[ref], placer.decoupling(ref, ground))
            else:
                placer.place_connected(ref, ignore=ignore, fallback=fallback(by_ref[ref]))

    caps = sorted((r for r in remaining() if placer.decoupling(r, ground)),
                  key=lambda r: (_farads(by_ref[r].value), rank.get(sheet_of[r], len(rank)), pcb._ref_key(r)))
    # The pin each serves, from the schematic; the others get one.
    pins.update(placer.assign_pins([c for c in caps if c not in pins], ground, sheet_of))
    for cap in caps:
        if cap in pins:
            placer.place_by_pin(cap, pins[cap], placer.decoupling(cap, ground))

    for ref in sorted(remaining(), key=lambda r: (rank.get(sheet_of[r], len(rank)), -area(r), pcb._ref_key(r))):
        placer.place_connected(ref, ignore=ignore, fallback=fallback(by_ref[ref]))


def _value_ref(nets: Netlist, sheet: str, value: str) -> str:
    refs = _refs(nets, sheet, value)
    if len(refs) != 1:
        raise ValueError(f"{len(refs)} parts {value!r} on {sheet}")
    return refs[0]


def _mate(placer: Placer, ref: str, x: float, y: float, top_rotation: float) -> None:
    """Fix ``ref`` on the bottom at (x, y), turned so each pad is at the
    same x as the same pad of its mate on the top of the board below
    (placed at (x, y) with ``top_rotation``): the cable or wire pair then
    runs straight down."""
    from kigen.placement import pad_position
    fp = placer.footprints[ref]
    mate = pcb.Placement(ref, x, y, top_rotation, False)
    def columns(p: pcb.Placement) -> dict[str, list[float]]:
        found: dict[str, list[float]] = {}
        for number, px, py in fp.pads:
            found.setdefault(number, []).append(round(pad_position(fp, px, py, p)[0], 6))
        return {number: sorted(xs) for number, xs in found.items()}

    want = columns(pcb.Placement(ref, x, y, top_rotation, False))
    for rotation in (0, 90, 180, 270):
        p = pcb.Placement(ref, x, y, rotation, True)
        if columns(p) == want:
            placer.fix(ref, x, y, rotation, back=True)
            return
    raise ValueError(f"{ref} cannot mate pad for pad")


# Edge band between the corner keep-outs, as (start, end) along an edge.
def _band(name: str = "fc_h753") -> tuple[float, float]:
    inset = (board_size(name) - HOLE_PITCH) / 2 + HOLE_DRILL / 2 + HOLE_KEEPOUT
    return inset + EDGE_MARGIN, board_size(name) - inset - EDGE_MARGIN


def fc_layout(nets: Netlist) -> Placer:
    """FC board: MCU left of centre on the top, its capacitors around it,
    with the connectors on the top edges (cable entry outwards; RC and CAN
    down the right); on the bottom the microSD (card out of the left edge),
    the stack parts over their mates, the sensors near the centre and the
    three bucks along the right."""
    placer = _placer("fc_h753", nets)
    x0, y0 = origin("fc_h753")
    cx, cy = CENTRE
    start, end = _band()
    ref = lambda sheet, value: _value_ref(nets, sheet, value)  # noqa: E731

    def along(r: str, edge: str, where: str | float) -> float:
        """Origin position along ``edge`` putting the part at the band's
        start, end or middle, or starting at board coordinate ``where``."""
        rotation = placer.facing(edge, False)
        box = placer.box_of(r, pcb.Placement(r, 0, 0, rotation, False))
        lo, hi = (box[0], box[2]) if edge in ("top", "bottom") else (box[1], box[3])
        if not isinstance(where, str):
            return where - lo
        return {"start": x0 + start - lo, "end": x0 + end - hi,
                "middle": x0 + (start + end) / 2 - (lo + hi) / 2}[where]

    # Top: connectors on the edges, cable entry outwards.
    for value, edge, where in (("GPS", "top", "start"), ("VTX", "top", "end")):
        r = ref("/io/", value)
        placer.at_edge(r, edge, along(r, edge, where))
    # RC and CAN down the right edge below the VTX connector, which takes
    # the front-right corner; the rear-right corner is the debug port's.
    # The left of the top stays free for the MCU's left-side capacitors.
    previous = ref("/io/", "VTX")
    for value in ("RC", "CAN"):
        r = ref("/io/", value)
        placer.at_edge(r, "right", along(r, "right", placer.box_of(previous)[3]))
        previous = r
    # USB at the rear left: its shell pins come through the board, and the
    # right of the bottom is the bucks'.  Debug beside it at the rear right.
    usb = ref("/mcu/", "USB-C")
    placer.at_edge(usb, "bottom", along(usb, "bottom", "start"), edge_line=USB_EDGE_LINE)
    debug = ref("/mcu/", "DEBUG")
    placer.at_edge(debug, "bottom", along(debug, "bottom", "end"))
    # MCU left of centre: the bucks' thermal vias come through to the top at
    # the right, clear of its pins; its left-side capacitors go beside it.
    placer.fix(ref("/mcu/", "STM32H753VIT6"), cx + MCU_OFFSET, cy)

    # Bottom: stack parts over their mates on the ESC board.
    root = {c.value: c.ref for c in nets.components if c.sheet_path == "/"}
    _mate(placer, root["STACK"], *STACK_AT, STACK_ROTATION)
    _mate(placer, root["STACK_BATT"], *STACK_BATT_AT, 0)
    placer.at_edge(ref("/mcu/", "microSD"), "left", cy, back=True)

    bottom = (True,)
    # Bucks in rows along the right of the bottom, the inductors against
    # the edge: 9 V (from +BATT) at the rear by the battery pair, 5 V in the
    # middle, 3.3 V (from +5 V) at the front.  Each buck by its inductor.
    served = served_pins(nets, DECOUPLES)
    by_ref = {c.ref: c for c in nets.components}
    rows = ("+3V3", "+5V_BUCK", "+9V")
    inductors = [next(c.ref for c in nets.components if c.sheet_path == "/power/" and c.ref.startswith("L")
                      and any(n.split("/")[-1] == rail for n in placer.nets(c.ref).values()))
                 for rail in rows]
    heights = [placer.box_of(r, pcb.Placement(r, 0, 0, 0, True)) for r in inductors]
    total = sum(b[3] - b[1] for b in heights)
    gap = ((end - start) - total) / (len(rows) - 1)
    y = y0 + start
    placed_rows = []
    for inductor, box in zip(inductors, heights):
        placed_rows.append((inductor, round(y - box[1], 4)))
        y += box[3] - box[1] + gap
    for inductor, row_y in placed_rows:
        placer.flush(inductor, y=row_y, right=True, back=True)
    # The bucks, rear row first: the USB pins and the battery pair crowd it.
    bucks = []
    for inductor, row_y in reversed(placed_rows):
        sw = next(n for n in placer.nets(inductor).values() if "SW_" in n)
        buck = next(c.ref for c in nets.components if c.ref.startswith("U") and sw in placer.nets(c.ref).values())
        placer.place_near(buck, (placer.box_of(inductor)[0] - 3.0, row_y), sides=bottom,
                          cost=lambda p, b=buck, y=row_y: 2.0 * placer.wire_length(b, p, {"GND"}) + ROW_PULL * abs(p.y - y))
        bucks.append((buck, sw))
        # Its high-frequency input capacitor straight away, before the next
        # buck can crowd its VIN pin.
        hf = min(((c, p) for c, p in served.items() if p[0] == buck),
                 key=lambda item: (_farads(by_ref[item[0]].value), pcb._ref_key(item[0])))
        placer.place_by_pin(*hf, placer.decoupling(hf[0], {"GND"}), sides=bottom)

    # Sensors by the board centre (the IMUs as near it as the card and the
    # bucks allow), the barometer at the front, away from the bucks' heat.
    placer.place_near(ref("/sensors/", "ICM-42688-P"), (cx + 2, cy - 2), sides=bottom)
    placer.place_near(ref("/sensors/", "BMI088"), (cx + 2, cy + 3), sides=bottom)
    placer.place_near(ref("/sensors/", "BMP390"), (cx + 2, y0 + 8), sides=bottom)

    # The rest of the bucks' loops before anything else takes the room:
    # every buck's other capacitors on its pins, smallest value first across
    # the bucks; the boot capacitors (BOOT to SW); one output capacitor at
    # each inductor's output, either side (the rest of a rail's go with the
    # other capacitors: there is no room for all of them by the inductors).
    order = {buck: index for index, (buck, _) in enumerate(bucks)}
    for cap, pin in sorted(((c, p) for c, p in served.items() if p[0] in order and c not in placer.placements),
                           key=lambda item: (_farads(by_ref[item[0]].value), order[item[1][0]], pcb._ref_key(item[0]))):
        placer.place_by_pin(cap, pin, placer.decoupling(cap, {"GND"}), sides=bottom)
    for buck, sw in bucks:
        boot = next(c.ref for c in nets.components if len(placer.nets(c.ref)) == 2 and c.ref not in placer.placements
                    and {n.split("/")[-1].split("_")[0] for n in placer.nets(c.ref).values()} == {"BOOT", "SW"}
                    and sw in placer.nets(c.ref).values())
        placer.place_connected(boot, sides=bottom)
    for buck, sw in bucks:
        inductor = next(r for r, _ in placed_rows if sw in placer.nets(r).values())
        cap, pin = min(((c, p) for c, p in served.items() if p[0] == inductor), key=lambda item: pcb._ref_key(item[0]))
        placer.place_by_pin(cap, pin, placer.decoupling(cap, {"GND"}), sides=(True, False))

    # The rest: the power sheet first, so its capacitors get the room by
    # their bucks.
    _place_rest(placer, nets, {"GND"}, lambda c: (cx, cy), first=("/power/", "/sensors/", "/mcu/"))

    assert not placer.overlaps()
    return placer


# Each board's layout: its Placer, whose placements build() uses.
LAYOUTS = {"esc_4in1": esc_layout, "fc_h753": fc_layout}


if __name__ == "__main__":
    print(write_library())
    for board_name, (folder, _) in BOARDS.items():
        print(write_board(PROJECT_DIR / folder, board_name))
