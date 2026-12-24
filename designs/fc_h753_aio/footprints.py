"""Footprints KiCad has none for, from the manufacturers' land patterns.

Run ``python designs/fc_h753_aio/footprints.py`` to write
``footprints/KiGen_FC.pretty``; the tests fail if the committed files are
not what this writes.

* BMP390 (LGA-10, 2.0 x 2.0 mm): Bosch BST-BMP390-DS002-07 7.2 says to use
  the package's bottom-view pads (figure 26) as the land pattern.  Side
  pads 0.275 x 0.250 mm (6x), top/bottom pads 0.250 x 0.275 mm (4x), 0.100
  mm from the body edge, 0.5 mm pitch.  The bottom view numbers 1-2 along
  the top, 3-5 down the right, 6-7 along the bottom, 8-10 up the left; the
  footprint is that view mirrored left to right (seen from the top), so
  pin 1's corner is top right, as Bosch's top view shows it.
* BSZ018N04LS6 (PG-TSDSON-8 FL, 3.3 x 3.3 mm): Infineon's footprint
  drawing for PG-TSDSON-8-25 (the outline named on the datasheet, figure 1),
  copper and stencil apertures as dimensioned there.  Drain (5-8) is one
  copper area at the top with four fingers, source (1-3) three fingers
  joined by a bar at the bottom left, gate (4) bottom right.  KiGen numbers
  each piece of copper with its pin, so every symbol pin has a pad; pieces
  of one terminal touch, and the netlist puts them on one net.  Copper has
  no paste of its own: the paste is Infineon's 13 apertures.
* WSLP3921 (current shunt): Vishay's solder pads, with Kelvin sense pads
  net-tied to them (see ``wslp3921``).
* ABM8AIG (HSE crystal): Abracon's land pattern (see ``abm8aig``).
* Battery and motor solder pads, sized from the wire gauge (see ``wire_pads``).

One is KiCad's own with a change (see ``DERIVED``):

* LMR33630 (HSOP-8 with thermal vias): KiCad's
  ``Texas_HSOP-8-1EP_3.9x4.9mm_P1.27mm_ThermalVias`` without its copy of
  the exposed pad on the far layer.  The vias stay: they take the heat to
  the inner planes (GND, see ``board.STACKUP``) and the pours.  The far
  side of the FC board under a buck is the MCU's, and a bare 2.95 x 4.9 mm
  GND pad there would land on its pins.
"""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT / "src"))

WIRE_AWG = {"battery": 12, "motor": 16,   # battery 180 A peak, motors 45 A continuous (user confirmed)
            "stack": 20}                 # ESC board to FC board battery pair, 3.6 A (calc.fc_battery_current_a)

from kigen.footprint_gen import COPPER_NO_PASTE, PASTE_ONLY, FootprintDef, Pad, footprint  # noqa: E402

LIBRARY_NAME = "KiGen_FC"
LIBRARY_PATH = HERE / "footprints" / f"{LIBRARY_NAME}.pretty"

BMP390_DATASHEET = "https://www.bosch-sensortec.com/media/boschsensortec/downloads/datasheets/bst-bmp390-ds002.pdf"
TSDSON_FOOTPRINT = ("https://www.infineon.com/assets/row/public/packages/202/footprint_download/"
                    "infineon-pg-tsdson-8-25-fpd-pdf-footprint-en.pdf")

# -- BMP390 -----------------------------------------------------------------------

BMP390_BODY = 2.0
BMP390_EDGE = 0.100                  # pad edge to body edge
BMP390_SIDE_PAD = (0.275, 0.250)     # x, y: pads on the left and right edges
BMP390_END_PAD = (0.250, 0.275)      # x, y: pads on the top and bottom edges
BMP390_PITCH = 0.5


def bmp390() -> FootprintDef:
    side_x = BMP390_BODY / 2 - BMP390_EDGE - BMP390_SIDE_PAD[0] / 2   # 0.7625
    end_y = BMP390_BODY / 2 - BMP390_EDGE - BMP390_END_PAD[1] / 2     # 0.7625
    p = BMP390_PITCH
    # Top view (the bottom view mirrored in x).
    places = {
        "1": (p / 2, -end_y), "2": (-p / 2, -end_y),
        "3": (-side_x, -p), "4": (-side_x, 0), "5": (-side_x, p),
        "6": (-p / 2, end_y), "7": (p / 2, end_y),
        "8": (side_x, p), "9": (side_x, 0), "10": (side_x, -p),
    }
    pads = []

    for number, (x, y) in places.items():
        w, h = BMP390_SIDE_PAD if abs(x) > abs(y) else BMP390_END_PAD
        pads.append(Pad(number, x, y, w, h))

    return FootprintDef(
        name="Bosch_LGA-10_2x2mm_P0.5mm_BMP390",
        description="Bosch BMP390 LGA-10 2.0x2.0x0.75 mm, land pattern = package pads "
                    "(BST-BMP390-DS002-07 figure 26, 7.2)",
        tags="LGA-10 BMP390 BMP388 Bosch",
        datasheet=BMP390_DATASHEET,
        body=(BMP390_BODY, BMP390_BODY),
        pads=pads,
        # Pads sit 0.1 mm inside the body edge: the courtyard is IPC's
        # 0.25 mm beyond the 2.05 mm maximum body.
        courtyard_clearance=0.25 + 0.025,
    )


# -- PG-TSDSON-8 FL (BSZ018N04LS6) ---------------------------------------------------

TSDSON_BODY = 3.3
PITCH = 0.65
FINGER_W = 0.34
OUTER_X = 1.145
XS = (-1.5 * PITCH, -0.5 * PITCH, 0.5 * PITCH, 1.5 * PITCH)   # pin columns, left to right


def _rect(number, x1, y1, x2, y2, layers=COPPER_NO_PASTE, radius=0.0) -> Pad:
    return Pad(number, round((x1 + x2) / 2, 6), round((y1 + y2) / 2, 6), round(x2 - x1, 6), round(y2 - y1, 6),
               layers, radius)


def tsdson8_fl() -> FootprintDef:
    w = FINGER_W / 2
    pads = [
        # Drain: body from y -1.25 to 0.46, the four 0.65 mm fingers above
        # it to y -1.9.  Top view: pin 5 opposite the gate, 8 top left.
        _rect("5", -OUTER_X, -1.25, OUTER_X, 0.46),
        *(_rect(n, x - w, -1.9, x + w, -1.25) for n, x in zip(("8", "7", "6", "5"), XS)),
        # Source: a 0.45 mm bar (y 1.0 to 1.45) over three 0.45 mm fingers.
        _rect("1", -OUTER_X, 1.0, XS[2] + w, 1.45),
        *(_rect(n, x - w, 1.45, x + w, 1.9) for n, x in zip(("1", "2", "3"), XS[:3])),
        # Gate.
        _rect("4", XS[3] - w, 1.0, XS[3] + w, 1.9),
    ]
    r = 0.075   # "all undimensioned radii is 0.075 mm"

    def aperture(x, y, width, height):
        return Pad("", x, y, width, height, PASTE_ONLY, r)

    pads += [aperture(x, -1.55, 0.24, 0.6) for x in XS]                         # drain fingers
    pads += [aperture(x, -0.35, 0.24, 1.4) for x in (XS[0], XS[3])]             # drain sides
    pads.append(aperture(0, -0.35, 1.09, 1.4))                                  # drain centre
    pads += [aperture(-0.76, 1.225, 0.668, 0.35), aperture(0.11, 1.225, 0.668, 0.35)]  # source bar
    pads += [aperture(x, 1.7, 0.24, 0.3) for x in XS[:3]]                       # source fingers
    pads.append(aperture(XS[3], 1.5, 0.24, 0.7))                                # gate

    return FootprintDef(
        name="Infineon_PG-TSDSON-8_FL_3.3x3.3mm_P0.65mm",
        description="Infineon PG-TSDSON-8 FL (TSDSON-8-25/-26) 3.3x3.3 mm, 0.65 mm pitch, "
                    "Infineon footprint drawing PG-TSDSON-8-25",
        tags="TSDSON-8 FL S3O8 Infineon OptiMOS",
        datasheet=TSDSON_FOOTPRINT,
        body=(3.4, 3.4),   # D, E maximum
        pads=pads,
    )


# -- WSLP3921 current shunt, Kelvin sensed -------------------------------------------

# Vishay WSLP3921/WSLP5931 datasheet (doc 30176, rev 29-Aug-2025), "solder
# pad dimensions": pads d = 2.70 mm by b = 6.20 mm, l = 5.60 mm apart; body
# L 10.0 x W 5.20 mm.  Sense pads (2, 3) on the pads' inner edges where
# Vishay draws the "typical sensing traces"; copper only (under the
# resistive element: no mask opening, no paste), net-tied to their power
# pads (1, 4) as KiCad's R_Shunt symbol numbers them.
WSLP3921_PAD = (2.70, 6.20)
WSLP3921_GAP = 5.60
WSLP3921_BODY = (10.0, 5.20)
SENSE_PAD = (0.5, 0.6)
VISHAY_WSLP = "https://www.vishay.com/docs/30176/wslp3921-wslp5931.pdf"


def wslp3921() -> FootprintDef:
    pad_w, pad_h = WSLP3921_PAD
    x = WSLP3921_GAP / 2 + pad_w / 2
    inner = WSLP3921_GAP / 2
    sw, sh = SENSE_PAD
    sense_y = pad_h / 2 - sh / 2
    return FootprintDef(
        name="R_Shunt_Vishay_WSLP3921_KelvinConnection",
        description="Vishay WSLP3921 power metal strip resistor, 10.0x5.2 mm, Kelvin sense pads on the inner "
                    "pad edges (doc 30176 solder pad dimensions)",
        tags="shunt current sense Kelvin WSLP3921 Vishay",
        datasheet=VISHAY_WSLP,
        body=WSLP3921_BODY,
        pads=[
            Pad("1", -x, 0, pad_w, pad_h),
            Pad("2", -inner + sw / 2, sense_y, sw, sh, ("F.Cu",)),
            Pad("3", inner - sw / 2, sense_y, sw, sh, ("F.Cu",)),
            Pad("4", x, 0, pad_w, pad_h),
        ],
        net_ties=[("1", "2"), ("3", "4")],
    )


# -- ABM8AIG crystal, 3.2 x 2.5 mm ---------------------------------------------------

# Abracon ABM8AIG datasheet (rev. 06-13-19), "recommended land pattern":
# pads 1.4 x 1.2 mm on a 2.2 mm (x) by 1.6 mm (y) grid.  Top view: 1
# bottom left (crystal), 2 bottom right (GND), 3 top right (crystal), 4 top
# left (GND), as KiCad's Crystal_GND24 numbers them.  KiCad's
# Crystal_SMD_3225-4Pin is TXC's pattern, rows 1.7 mm apart.
ABM8AIG_PAD = (1.4, 1.2)
ABM8AIG_PITCH = (2.2, 1.6)
ABM8AIG_BODY = (3.2, 2.5)
ABRACON_ABM8AIG = "https://abracon.com/AIGcrystals/ABM8AIG.pdf"


def abm8aig() -> FootprintDef:
    w, h = ABM8AIG_PAD
    x, y = ABM8AIG_PITCH[0] / 2, ABM8AIG_PITCH[1] / 2
    return FootprintDef(
        name="Crystal_SMD_Abracon_ABM8AIG-4Pin_3.2x2.5mm",
        description="Abracon ABM8AIG crystal, 3.2x2.5 mm, 4 pads (recommended land pattern, rev. 06-13-19)",
        tags="crystal 3225 ABM8AIG Abracon",
        datasheet=ABRACON_ABM8AIG,
        body=ABM8AIG_BODY,
        pads=[
            Pad("1", -x, y, w, h),
            Pad("2", x, y, w, h),
            Pad("3", x, -y, w, h),
            Pad("4", -x, -y, w, h),
        ],
    )


# -- Wire solder pads (battery and motor leads) ------------------------------------------

# No part to follow: sized from the wire.  Conductor diameter from the AWG
# definition, d = 0.127 mm x 92 ** ((36 - n) / 39); pad 2 d wide and 4 d
# long (room to tin and lay the wire), d apart; copper and mask only, as
# the leads are hand soldered.  Gauges: calc.WIRE_AWG.


def awg_diameter_mm(gauge: int) -> float:
    return 0.127 * 92 ** ((36 - gauge) / 39)


def wire_pads(count: int, gauge: int, label: str) -> FootprintDef:
    d = awg_diameter_mm(gauge)
    w, h = round(2 * d, 1), round(4 * d, 1)
    pitch = round(w + max(d, 1.0), 1)
    x0 = -(count - 1) * pitch / 2
    return FootprintDef(
        name=f"SolderWire_SMD_{gauge}AWG_1x{count:02d}_P{pitch:g}mm",
        description=f"{label}: {count} SMD solder pads for {gauge} AWG wire ({d:.2f} mm conductor), "
                    f"{w:g} x {h:g} mm, pitch {pitch:g} mm, no paste",
        tags=f"solder wire pad {gauge}AWG",
        body=(round((count - 1) * pitch + w, 2), h),
        pads=[Pad(str(i + 1), round(x0 + i * pitch, 3), 0, w, h, COPPER_NO_PASTE) for i in range(count)],
    )


def battery_pads() -> FootprintDef:
    return wire_pads(2, WIRE_AWG["battery"], "Battery leads")


def motor_pads() -> FootprintDef:
    return wire_pads(3, WIRE_AWG["motor"], "Motor leads")


def stack_power_pads() -> FootprintDef:
    return wire_pads(2, WIRE_AWG["stack"], "Battery pair between the stacked boards")


DEFINITIONS = (bmp390, tsdson8_fl, wslp3921, abm8aig, battery_pads, motor_pads, stack_power_pads)

KICAD_COPIES = HERE / "footprints" / "kicad9"

HSOP_NO_FAR_PAD = "Texas_HSOP-8-1EP_3.9x4.9mm_P1.27mm_ThermalVias_NoFarPad"


def _without_far_pads(node) -> None:
    """Drop the pads that are copper on the far layer only."""
    from kigen import pcb
    node.items[:] = [item for item in node.items
                     if not (pcb._head(item) == "pad"
                             and [a.value for a in pcb._child(item, "layers").items[1:]] == ["B.Cu"])]


# name -> (KiCad footprint it is made from, description, change)
DERIVED = {
    HSOP_NO_FAR_PAD: ("Package_SO:Texas_HSOP-8-1EP_3.9x4.9mm_P1.27mm_ThermalVias",
                      "KiCad's Texas_HSOP-8-1EP_3.9x4.9mm_P1.27mm_ThermalVias without the exposed pad's "
                      "copy on the far layer: thermal vias to the inner planes only",
                      _without_far_pads),
}


def derived(name: str) -> str:
    from kigen import pcb
    from kigen.sexpr import Atom
    source, description, change = DERIVED[name]
    library = source.partition(":")[0]
    node = pcb.load_footprint(source, {library: KICAD_COPIES / f"{library}.pretty"})
    node.items[1] = Atom(name, quoted=True)
    pcb._child(node, "descr").items[1] = Atom(description, quoted=True)
    change(node)
    return pcb.library_text(node)


def build() -> dict[str, str]:
    """File name -> text for every footprint of the library."""
    texts = {f"{d.name}.kicad_mod": footprint(d) for d in (make() for make in DEFINITIONS)}
    texts.update({f"{name}.kicad_mod": derived(name) for name in DERIVED})
    return texts


def main() -> int:
    LIBRARY_PATH.mkdir(parents=True, exist_ok=True)

    for name, text in build().items():
        (LIBRARY_PATH / name).write_text(text, encoding="utf-8")

    print(LIBRARY_PATH)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
