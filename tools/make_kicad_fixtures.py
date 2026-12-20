"""Generate the KiCad golden fixtures used by ``tests/test_kicad_golden.py``.

Each fixture is a small, hand-built schematic (``.kicad_sch``, plus child
sheets for hierarchy cases) that isolates one connectivity rule.  The golden
netlist next to it (``<name>.net``) is exported by **real KiCad**
(``kicad-cli sch export netlist --format kicadsexpr``), never written by hand.
KiGen's tests then require KiGen to produce exactly the same nets, nodes, pin
functions and pin types.

Usage (needs KiCad 9's ``kicad-cli``, natively or via the ``kicad/kicad:9.0``
docker image, and the official KiCad symbol libraries)::

    python tools/make_kicad_fixtures.py --symbols /path/to/kicad-symbols
    python tools/make_kicad_fixtures.py --symbols ... --only orientations

Fixture names starting with ``cli_`` capture a known kicad-cli 9 deviation
from the schematic editor (see ``EDITOR_VS_CLI`` below); the tests assert
KiGen's editor behaviour for those instead of exact equality.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Callable
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(ROOT / "src"))

from kicad_fixture_builder import SchematicBuilder  # noqa: E402
from kigen.kicad_cli import export_netlist, run_erc_json  # noqa: E402

from kigen.geometry import symbol_transform, to_iu, to_mm  # noqa: E402
from kigen.library import LibrarySymbol  # noqa: E402
from kigen.sexpr import parse  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures" / "kicad"

# Fixtures where kicad-cli 9 differs from the schematic editor.  Both run
# SCHEMATIC::CleanUp on load, but kicad-cli has no schematic holder, so
#   * a junction on the middle of a wire truncates the wire instead of
#     splitting it (SCH_SCREEN::BreakSegment never adds the tail), and
#   * collinear overlapping wires are flagged deleted but the merged wire is
#     never added to the screen (so the originals stay, unmerged).
# KiGen follows the editor (what the user sees and what the PCB update uses)
# and reports a warning.  Each such fixture has an "editor twin": the same
# circuit drawn the way the editor saves it after clean-up (wires already
# split / merged).  The tests require KiGen's netlist for the ``cli_`` fixture
# to equal KiCad's golden netlist for its twin.
EDITOR_VS_CLI = {
    "cli_tee_junction_unsplit": "tee_split_wires",
    "cli_cross_junction_unsplit": "cross_split_wires",
    "cli_overlapping_wires": "overlapping_wires_merged",
}


class Fixture:
    def __init__(self, name: str, symbols: Path):
        self.name = name
        self.symbols = symbols
        self.directory = FIXTURES / name
        self.root = self.builder(name)
        self.children: list[tuple[SchematicBuilder, str]] = []

    def builder(self, seed: str, instance_paths: list[str] | None = None) -> SchematicBuilder:
        return SchematicBuilder(
            seed=seed,
            project=self.name,
            symbols_dir=self.symbols,
            instance_paths=instance_paths or [],
        )

    def child(self, file_name: str, instance_paths: list[str]) -> SchematicBuilder:
        builder = self.builder(f"{self.name}/{file_name}", instance_paths)
        self.children.append((builder, file_name))
        return builder

    def write(self) -> Path:
        self.directory.mkdir(parents=True, exist_ok=True)

        for stale in self.directory.glob("*"):
            stale.unlink()

        root_path = self.root.write(self.directory / f"{self.name}.kicad_sch")

        for builder, file_name in self.children:
            builder.write(self.directory / file_name, root=False)

        return root_path


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def library_symbol(builder: SchematicBuilder, lib_id: str) -> LibrarySymbol:
    builder.add_library_symbol(lib_id)
    return LibrarySymbol.from_sexpr(parse(builder._lib_symbols[lib_id]))


def pin_points(
    builder: SchematicBuilder,
    lib_id: str,
    x: float,
    y: float,
    rotation: int = 0,
    mirror: str | None = None,
    unit: int = 1,
    body_style: int = 1,
) -> dict[str, tuple[float, float]]:
    """Absolute pin positions (mm) for a symbol placed this way.  Labels are
    put exactly on these points; if KiGen's transform were wrong, KiCad would
    leave those labels dangling and the golden netlist would disagree."""
    symbol = library_symbol(builder, lib_id)
    transform = symbol_transform(rotation, (mirror,) if mirror else ())
    anchor_x, anchor_y = to_iu(x), to_iu(y)
    points = {}

    for pin in symbol.pins_for(unit, body_style):
        dx, dy = transform.apply(*pin.position)
        points[pin.number] = (to_mm(anchor_x + dx), to_mm(anchor_y + dy))

    return points


def resistor(builder: SchematicBuilder, reference: str, x: float, y: float, **kwargs) -> tuple:
    builder.symbol("Device:R", reference, "1k", x, y, pins=("1", "2"), **kwargs)
    points = pin_points(builder, "Device:R", x, y, kwargs.get("rotation", 0), kwargs.get("mirror"))
    return points["1"], points["2"]


def stub(builder: SchematicBuilder, point: tuple[float, float], dx: float = 5.08, dy: float = 0.0) -> tuple:
    end = (round(point[0] + dx, 4), round(point[1] + dy, 4))
    builder.wire(*point, *end)
    return end


HIDDEN_POWER_SYMBOL = """(symbol "KiGen_Test:HIDDEN_PWR"
\t(pin_names (offset 1.016))
\t(exclude_from_sim no)
\t(in_bom yes)
\t(on_board yes)
\t(property "Reference" "U" (at 0 8.89 0) (effects (font (size 1.27 1.27))))
\t(property "Value" "HIDDEN_PWR" (at 0 -8.89 0) (effects (font (size 1.27 1.27))))
\t(property "Footprint" "" (at 0 0 0) (effects (font (size 1.27 1.27)) (hide yes)))
\t(property "Datasheet" "" (at 0 0 0) (effects (font (size 1.27 1.27)) (hide yes)))
\t(property "Description" "Test symbol: hidden power pins and a no-connect pin" (at 0 0 0) (effects (font (size 1.27 1.27)) (hide yes)))
\t(symbol "HIDDEN_PWR_0_1"
\t\t(rectangle (start -5.08 6.35) (end 5.08 -6.35) (stroke (width 0.254) (type default)) (fill (type background)))
\t)
\t(symbol "HIDDEN_PWR_1_1"
\t\t(pin passive line (at -7.62 2.54 0) (length 2.54) (name "IN" (effects (font (size 1.27 1.27)))) (number "1" (effects (font (size 1.27 1.27)))))
\t\t(pin passive line (at 7.62 2.54 180) (length 2.54) (name "OUT" (effects (font (size 1.27 1.27)))) (number "2" (effects (font (size 1.27 1.27)))))
\t\t(pin power_in line (at 0 8.89 270) (length 2.54) (hide yes) (name "VCC" (effects (font (size 1.27 1.27)))) (number "3" (effects (font (size 1.27 1.27)))))
\t\t(pin power_in line (at 0 -8.89 90) (length 2.54) (hide yes) (name "GND" (effects (font (size 1.27 1.27)))) (number "4" (effects (font (size 1.27 1.27)))))
\t\t(pin no_connect line (at -7.62 -2.54 0) (length 2.54) (name "NC" (effects (font (size 1.27 1.27)))) (number "5" (effects (font (size 1.27 1.27)))))
\t\t(pin passive line (at 7.62 -2.54 180) (length 2.54) (name "~" (effects (font (size 1.27 1.27)))) (number "6" (effects (font (size 1.27 1.27)))))
\t)
\t(embedded_fonts no)
)"""


# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------

DEFINITIONS: dict[str, Callable[[Fixture], None]] = {}


def fixture(name: str):
    def register(function: Callable[[Fixture], None]):
        DEFINITIONS[name] = function
        return function

    return register


# -- wires, junctions, labels ------------------------------------------------


@fixture("label_on_wire_middle")
def _(f: Fixture) -> None:
    """A local label anywhere on a wire names (and joins) it."""
    b = f.root
    _, a = resistor(b, "R1", 50, 50)
    _, c = resistor(b, "R2", 80, 50)
    _, d = resistor(b, "R3", 110, 50)
    b.wire(*a, *c)
    b.label("MID", 65, a[1])
    b.wire(*d, 120, d[1])
    b.label("MID", 115, d[1])


@fixture("tee_without_junction")
def _(f: Fixture) -> None:
    """A wire ending on the middle of another wire does NOT connect."""
    b = f.root
    _, a = resistor(b, "R1", 50, 50)
    _, c = resistor(b, "R2", 80, 50)
    t, _ = resistor(b, "R3", 65, 70)
    b.wire(*a, *c)
    b.wire(65, a[1], *t)


@fixture("tee_split_wires")
def _(f: Fixture) -> None:
    """Three wires sharing an end point connect, junction or not."""
    b = f.root
    _, a = resistor(b, "R1", 50, 50)
    _, c = resistor(b, "R2", 80, 50)
    t, _ = resistor(b, "R3", 65, 70)
    b.wire(*a, 65, a[1])
    b.wire(65, a[1], *c)
    b.wire(65, a[1], *t)
    b.junction(65, a[1])


@fixture("cli_tee_junction_unsplit")
def _(f: Fixture) -> None:
    """Junction on the middle of a wire: the editor splits the wire (all
    three resistors connect); kicad-cli 9 truncates it."""
    b = f.root
    _, a = resistor(b, "R1", 50, 50)
    _, c = resistor(b, "R2", 80, 50)
    t, _ = resistor(b, "R3", 65, 70)
    b.wire(*a, *c)
    b.wire(65, a[1], *t)
    b.junction(65, a[1])


@fixture("cli_cross_junction_unsplit")
def _(f: Fixture) -> None:
    b = f.root
    _, a = resistor(b, "R1", 50, 50)
    _, c = resistor(b, "R2", 80, 50)
    _, top = resistor(b, "R3", 65, 35)
    bottom, _ = resistor(b, "R4", 65, 75)
    b.wire(*a, *c)
    b.wire(*top, *bottom)
    b.junction(65, a[1])


@fixture("cross_split_wires")
def _(f: Fixture) -> None:
    """Editor twin of cli_cross_junction_unsplit: four wires end at the junction."""
    b = f.root
    _, a = resistor(b, "R1", 50, 50)
    _, c = resistor(b, "R2", 80, 50)
    _, top = resistor(b, "R3", 65, 35)
    bottom, _ = resistor(b, "R4", 65, 75)
    b.wire(*a, 65, a[1])
    b.wire(65, a[1], *c)
    b.wire(*top, 65, a[1])
    b.wire(65, a[1], *bottom)
    b.junction(65, a[1])


@fixture("crossing_without_junction")
def _(f: Fixture) -> None:
    """Two wires crossing without a junction stay separate."""
    b = f.root
    _, a = resistor(b, "R1", 50, 50)
    _, c = resistor(b, "R2", 80, 50)
    _, top = resistor(b, "R3", 65, 35)
    bottom, _ = resistor(b, "R4", 65, 75)
    b.wire(*a, *c)
    b.wire(*top, *bottom)


@fixture("pin_on_wire_middle")
def _(f: Fixture) -> None:
    """A pin touching the middle of a wire is NOT connected."""
    b = f.root
    _, a = resistor(b, "R1", 50, 50)
    resistor(b, "R2", 65, a[1] + 3.81)
    b.wire(*a, 90, a[1])


@fixture("label_on_crossing_wires")
def _(f: Fixture) -> None:
    """A label where two wires overlap connects both of them."""
    b = f.root
    _, a = resistor(b, "R1", 50, 50)
    _, c = resistor(b, "R2", 80, 50)
    _, top = resistor(b, "R3", 65, 35)
    bottom, _ = resistor(b, "R4", 65, 75)
    b.wire(*a, *c)
    b.wire(*top, *bottom)
    b.label("XL", 65, a[1])


@fixture("cli_overlapping_wires")
def _(f: Fixture) -> None:
    """Collinear overlapping wires: the editor merges them on load (so R1.2 and
    R2.2 connect); kicad-cli 9 does not (see EDITOR_VS_CLI)."""
    b = f.root
    _, a = resistor(b, "R1", 50, 50)
    _, c = resistor(b, "R2", 90, 50)
    b.wire(a[0], a[1], 75, a[1])
    b.wire(65, a[1], c[0], c[1])


@fixture("overlapping_wires_merged")
def _(f: Fixture) -> None:
    """Editor twin of cli_overlapping_wires: the two wires merged into one."""
    b = f.root
    _, a = resistor(b, "R1", 50, 50)
    _, c = resistor(b, "R2", 90, 50)
    b.wire(*a, *c)


@fixture("rounding")
def _(f: Fixture) -> None:
    """Coordinates are rounded to 100 nm before exact matching."""
    b = f.root
    _, a = resistor(b, "R1", 50, 50)
    resistor(b, "R2", 80, 50)
    _, q = resistor(b, "R3", 110, 50)
    b.wire(a[0], a[1] + 0.00004, 70, 70)  # rounds onto R1.2
    b.wire(q[0], q[1] + 0.0001, 120, 70)  # one IU away from R3.2: no connection


# -- naming ------------------------------------------------------------------


@fixture("label_merging")
def _(f: Fixture) -> None:
    """Equal local labels on a sheet join; local + global of one name join;
    two labels on one net: global beats local, then alphabetical."""
    b = f.root
    pairs = [resistor(b, f"R{index + 1}", 30 + 25 * index, 50) for index in range(8)]

    def labelled(index: int, kind: str, text: str, offset: float = 5.08) -> None:
        end = stub(b, pairs[index][1], dx=offset)
        getattr(b, kind)(text, *end)

    labelled(0, "label", "SDA")
    labelled(1, "label", "SDA")
    labelled(2, "label", "SCL")
    labelled(3, "global_label", "SCL")
    labelled(4, "label", "Y")
    b.label("X", pairs[4][1][0] + 2.54, pairs[4][1][1])
    labelled(5, "global_label", "B_NET")
    b.global_label("A_NET", pairs[5][1][0] + 2.54, pairs[5][1][1])
    labelled(6, "global_label", "B_NET")
    labelled(7, "label", "LOCAL_LOSES")
    b.global_label("GLOBAL_WINS", pairs[7][1][0] + 2.54, pairs[7][1][1])


@fixture("power_symbols")
def _(f: Fixture) -> None:
    """Power symbols are global and named by their Value; a power symbol
    beats a local label but loses to a global label."""
    b = f.root
    p1, a = resistor(b, "R1", 40, 50)
    p2, c = resistor(b, "R2", 70, 50)
    p3, d = resistor(b, "R3", 100, 50)
    p4, e = resistor(b, "R4", 130, 50)
    b.power("GND", "#PWR01", *a)
    b.power("GND", "#PWR02", *c)
    b.power("GND", "#PWR03", *d, value="AGND")
    b.power("+5V", "#PWR04", *p1)
    b.power("VCC", "#PWR05", *p2, value="+5V")
    end = stub(b, e)
    b.label("GND", *end)
    end = stub(b, p3, dx=-5.08)
    b.power("+3V3", "#PWR06", *p3)
    b.global_label("V3_GLOBAL", *end)
    b.power("+12V", "#PWR07", *p4)
    b.label("TWELVE", *stub(b, p4, dx=-5.08))


@fixture("unconnected_and_no_connect")
def _(f: Fixture) -> None:
    b = f.root
    p1, _ = resistor(b, "R1", 50, 50)
    b.no_connect(*p1)
    resistor(b, "R2", 80, 50)
    _, a = resistor(b, "R3", 110, 50)
    end = stub(b, a)
    b.no_connect(*end)


@fixture("escaping")
def _(f: Fixture) -> None:
    """Net-name escaping: '/' -> {slash}; bus-like text on a wire."""
    b = f.root
    _, a = resistor(b, "R1", 50, 50)
    _, c = resistor(b, "R2", 80, 50)
    _, d = resistor(b, "R3", 110, 50)
    b.label("A/B C", *stub(b, a))
    b.global_label("D{x}/E", *stub(b, c))
    b.label("~{RESET}", *stub(b, d))


@fixture("annotation_and_exclusion")
def _(f: Fixture) -> None:
    """Unannotated (R?) and board-excluded symbols."""
    b = f.root
    _, a = resistor(b, "R1", 50, 50)
    q, _ = resistor(b, "R?", 50, 70)
    b.wire(*a, *q)
    _, c = resistor(b, "R3", 90, 50, on_board=False)
    d, _ = resistor(b, "R4", 90, 70)
    b.wire(*c, *d)
    _, e = resistor(b, "R5", 130, 50, dnp=True)
    g, _ = resistor(b, "R6", 130, 70)
    b.wire(*e, *g)


# -- symbols -----------------------------------------------------------------


@fixture("orientations")
def _(f: Fixture) -> None:
    """Every rotation x mirror of an asymmetric 3-pin symbol; each pin gets a
    label exactly on the computed pin point."""
    b = f.root
    lib_id = "Transistor_BJT:Q_NPN_BCE"
    pin_names = {"1": "B", "2": "C", "3": "E"}
    index = 0

    for mirror in (None, "x", "y"):
        for rotation in (0, 90, 180, 270):
            index += 1
            x = 30 + 30 * (index - 1) % 120
            y = 40 + 40 * ((index - 1) // 4)
            reference = f"Q{index}"
            b.symbol(lib_id, reference, "Q_NPN_BCE", x, y, rotation=rotation, mirror=mirror, pins=("1", "2", "3"))

            for number, point in pin_points(b, lib_id, x, y, rotation, mirror).items():
                b.label(f"{reference}_{pin_names[number]}", *point)

    # Off-grid placement of a passive.
    b.symbol("Device:R", "R1", "1k", 33.17, 141.93, rotation=90, pins=("1", "2"))

    for number, point in pin_points(b, "Device:R", 33.17, 141.93, 90).items():
        b.label(f"R1_{number}", *point)


@fixture("multi_unit")
def _(f: Fixture) -> None:
    """Multi-unit symbol: pins come from the placed unit only; default net
    names carry the unit letter and pin name."""
    b = f.root
    lib_id = "Amplifier_Operational:LM2904"
    b.symbol(lib_id, "U1", "LM2904", 50, 50, unit=1)
    b.symbol(lib_id, "U1", "LM2904", 100, 50, unit=2)
    b.symbol(lib_id, "U1", "LM2904", 150, 50, unit=3)
    b.symbol(lib_id, "U2", "LM2904", 50, 100, unit=1)
    unit_a = pin_points(b, lib_id, 50, 50, unit=1)
    unit_b = pin_points(b, lib_id, 100, 50, unit=2)
    unit_c = pin_points(b, lib_id, 150, 50, unit=3)
    b.wire(*unit_a["1"], *unit_b["5"])          # output A -> +input B, unnamed
    b.power("+5V", "#PWR01", *unit_c["8"])
    b.power("GND", "#PWR02", *unit_c["4"])
    b.label("FEEDBACK", *unit_b["6"])
    b.label("FEEDBACK", *unit_b["7"])


@fixture("de_morgan")
def _(f: Fixture) -> None:
    """Body style (De Morgan) selects a different pin set/geometry."""
    b = f.root
    lib_id = "74xx:74LS00"
    b.symbol(lib_id, "U1", "74LS00", 50, 50, unit=1, body_style=2)
    b.symbol(lib_id, "U1", "74LS00", 100, 50, unit=2, body_style=1)
    b.symbol(lib_id, "U1", "74LS00", 150, 50, unit=5)

    for unit, x, style in ((1, 50, 2), (2, 100, 1)):
        for number, point in pin_points(b, lib_id, x, 50, unit=unit, body_style=style).items():
            b.label(f"G{unit}_{number}", *point)

    power = pin_points(b, lib_id, 150, 50, unit=5)
    b.power("+5V", "#PWR01", *power["14"])
    b.power("GND", "#PWR02", *power["7"])


@fixture("hidden_power_and_nc_pins")
def _(f: Fixture) -> None:
    """Hidden power_in pins are global nets named after the pin; a
    no_connect-type pin never connects to anything."""
    b = f.root
    lib_id = "KiGen_Test:HIDDEN_PWR"
    b.add_library_symbol(lib_id, HIDDEN_POWER_SYMBOL)
    b.symbol(lib_id, "U1", "HIDDEN_PWR", 60, 60)
    b.symbol(lib_id, "U2", "HIDDEN_PWR", 120, 60)
    u1 = pin_points(b, lib_id, 60, 60)
    u2 = pin_points(b, lib_id, 120, 60)
    r1_top, _ = resistor(b, "R1", 60, 100)
    b.global_label("VCC", *stub(b, r1_top, dx=-5.08))
    r2_top, _ = resistor(b, "R2", 30, 80)
    b.wire(*u1["5"], *r2_top)                     # NC pin wired to R2.1
    b.wire(*u1["2"], *u2["1"])                    # OUT -> IN, unnamed net
    b.wire(*u2["6"], u2["6"][0] + 5.08, u2["6"][1])
    b.power("GND", "#PWR01", u2["6"][0] + 5.08, u2["6"][1])


@fixture("pin_alternates")
def _(f: Fixture) -> None:
    """Selected alternate pin functions (STM32H753): the netlist reports the
    alternate as pinfunction and its electrical type; stacked hidden pins."""
    b = f.root
    lib_id = "MCU_ST_STM32H7:STM32H753VIHx"
    symbol = library_symbol(b, lib_id)
    by_name = {pin.name: pin for pin in symbol.pins}

    def alternate(pin_name: str, prefix: str) -> str:
        return next(name for name in by_name[pin_name].alternates if name.startswith(prefix))

    alternates = {
        by_name["PA9"].number: alternate("PA9", "USART1_TX"),
        by_name["PA10"].number: alternate("PA10", "USART1_RX"),
        by_name["PB6"].number: alternate("PB6", "I2C1_SCL"),
        by_name["PB7"].number: alternate("PB7", "I2C1_SDA"),
        by_name["PH0"].number: "RCC_OSC_IN",
    }
    b.symbol(lib_id, "U1", "STM32H753VIHx", 100, 100, alternates=alternates)
    points = pin_points(b, lib_id, 100, 100)
    b.label("UART_TX", *stub(b, points[by_name["PA9"].number]))
    b.global_label("UART_RX", *stub(b, points[by_name["PA10"].number]))
    # PB6/PB7 joined by an unnamed wire: default name uses the pin name.
    b.wire(*points[by_name["PB6"].number], points[by_name["PB6"].number][0] + 7.62, points[by_name["PB6"].number][1])
    b.wire(
        points[by_name["PB6"].number][0] + 7.62, points[by_name["PB6"].number][1],
        points[by_name["PB7"].number][0] + 7.62, points[by_name["PB7"].number][1],
    )
    b.wire(*points[by_name["PB7"].number], points[by_name["PB7"].number][0] + 7.62, points[by_name["PB7"].number][1])
    vss = next(pin for pin in symbol.pins if pin.name == "VSS" and not pin.hidden)
    b.power("GND", "#PWR01", *points[vss.number])
    vcap = [pin for pin in symbol.pins if pin.name == "VCAP"]
    c_top = (points[vcap[0].number][0] - 10.16, points[vcap[0].number][1])
    b.wire(*points[vcap[0].number], *c_top)
    b.symbol("Device:C", "C1", "2.2u", c_top[0], c_top[1] + 3.81, pins=("1", "2"))


# -- hierarchy ---------------------------------------------------------------


@fixture("hier_basic")
def _(f: Fixture) -> None:
    """Sheet pin <-> hierarchical label; root label vs child label naming."""
    b = f.root
    sheet_uuid = b.sheet(
        "child", "child.kicad_sch", 100, 40, 30, 30,
        pins=[("IN", "input", 100, 50, 180), ("OUT", "output", 130, 50, 0), ("AUX", "bidirectional", 100, 60, 180)],
    )
    _, a = resistor(b, "R1", 70, 46.19)  # pin 2 at (70, 50)
    b.wire(*a, 100, 50)
    _, c = resistor(b, "R2", 160, 46.19)
    b.wire(130, 50, *c)
    b.label("SIG_OUT", 145, 50)
    _, d = resistor(b, "R3", 70, 56.19)
    b.wire(*d, 100, 60)
    child = f.child("child.kicad_sch", [f"/{b.file_uuid}/{sheet_uuid}"])
    p, q = resistor(child, "R10", 60, 60)
    child.wire(40, p[1], *p)
    child.hierarchical_label("IN", 40, p[1], rotation=180, shape="input")
    child.wire(*q, 90, q[1])
    child.hierarchical_label("OUT", 90, q[1], shape="output")
    s, _ = resistor(child, "R11", 110, 90)
    child.wire(40, s[1], *s)
    child.hierarchical_label("AUX", 40, s[1], rotation=180)
    child.label("CHILD_NAME", 50, s[1])


@fixture("hier_multi_instance")
def _(f: Fixture) -> None:
    """One child file used by two sheets: per-instance references and
    per-instance local nets; globals/power shared."""
    b = f.root
    first = b.sheet("CH1", "amp.kicad_sch", 100, 30, 30, 20, pins=[("IN", "input", 100, 40, 180)], page="2")
    second = b.sheet("CH2", "amp.kicad_sch", 100, 70, 30, 20, pins=[("IN", "input", 100, 80, 180)], page="3")
    _, a = resistor(b, "R1", 70, 36.19)
    b.wire(*a, 100, 40)
    b.label("A_IN", 90, 40)
    _, c = resistor(b, "R2", 70, 76.19)
    b.wire(*c, 100, 80)
    paths = [f"/{b.file_uuid}/{first}", f"/{b.file_uuid}/{second}"]
    child = f.child("amp.kicad_sch", paths)
    child.symbol("Device:R", "R101", "10k", 60, 60, pins=("1", "2"), references=["R101", "R201"])
    child.symbol("Device:R", "R102", "10k", 90, 67.62, pins=("1", "2"), references=["R102", "R202"])
    p, q = pin_points(child, "Device:R", 60, 60)["1"], pin_points(child, "Device:R", 60, 60)["2"]
    s, t = pin_points(child, "Device:R", 90, 67.62)["1"], pin_points(child, "Device:R", 90, 67.62)["2"]
    child.wire(40, p[1], *p)
    child.hierarchical_label("IN", 40, p[1], rotation=180, shape="input")
    child.wire(*q, *s)
    child.label("MID", *q)
    child.power("GND", "#PWR0101", *t)
    child.symbol("Device:R", "R103", "10k", 120, 60, pins=("1", "2"), references=["R103", "R203"])
    u, v = pin_points(child, "Device:R", 120, 60)["1"], pin_points(child, "Device:R", 120, 60)["2"]
    child.global_label("VREF", *stub(child, u))
    child.power("GND", "#PWR0102", *v)


@fixture("erc_hier_dangling")
def _(f: Fixture) -> None:
    """ERC markers in sub-sheets (one plain child, one file used twice):
    dangling wire ends, floating wires, dangling labels, unconnected pins."""
    b = f.root
    single = b.sheet("one", "one.kicad_sch", 100, 30, 30, 20, page="2")
    first = b.sheet("A", "twice.kicad_sch", 100, 70, 30, 20, page="3")
    second = b.sheet("B", "twice.kicad_sch", 100, 110, 30, 20, page="4")
    _, a = resistor(b, "R1", 60, 60)
    b.wire(*a, 60, 80)
    b.wire(30, 30, 40, 30)
    b.label("ROOT_DANGLING", 50, 40)
    one = f.child("one.kicad_sch", [f"/{b.file_uuid}/{single}"])
    _, c = resistor(one, "R10", 60, 60)
    one.wire(*c, 60, 80)
    one.wire(30, 30, 40, 30)
    one.label("ONE_DANGLING", 50, 40)
    paths = [f"/{b.file_uuid}/{first}", f"/{b.file_uuid}/{second}"]
    twice = f.child("twice.kicad_sch", paths)
    twice.symbol("Device:R", "R20", "10k", 60, 60, pins=("1", "2"), references=["R20", "R30"])
    d = pin_points(twice, "Device:R", 60, 60)["2"]
    twice.wire(*d, 60, 80)
    twice.wire(30, 30, 40, 30)
    twice.label("TWICE_DANGLING", 50, 40)


@fixture("hier_nested")
def _(f: Fixture) -> None:
    """root -> mid -> leaf; names chosen by the best driver along the chain."""
    b = f.root
    mid_uuid = b.sheet("mid", "mid.kicad_sch", 100, 40, 30, 30, pins=[("M", "bidirectional", 100, 50, 180), ("N", "bidirectional", 100, 60, 180)])
    _, a = resistor(b, "R1", 70, 46.19)
    b.wire(*a, 100, 50)
    _, c = resistor(b, "R2", 70, 56.19)
    b.wire(*c, 100, 60)
    b.label("TOP_N", 90, 60)
    mid_path = f"/{b.file_uuid}/{mid_uuid}"
    mid = f.child("mid.kicad_sch", [mid_path])
    leaf_uuid = mid.sheet("leaf", "leaf.kicad_sch", 100, 40, 30, 30, pins=[("L", "bidirectional", 100, 50, 180), ("K", "bidirectional", 100, 60, 180)], page="3")
    mid.wire(40, 50, 100, 50)
    mid.hierarchical_label("M", 40, 50, rotation=180)
    mid.wire(40, 60, 70, 60)
    mid.wire(70, 60, 100, 60)
    mid.hierarchical_label("N", 40, 60, rotation=180)
    m, _ = resistor(mid, "R20", 70, 80)
    mid.wire(*m, m[0], 60)
    leaf = f.child("leaf.kicad_sch", [f"{mid_path}/{leaf_uuid}"])
    p, q = resistor(leaf, "R30", 60, 60)
    leaf.wire(40, p[1], *p)
    leaf.hierarchical_label("L", 40, p[1], rotation=180)
    leaf.power("GND", "#PWR0301", *q)
    s, t = resistor(leaf, "R31", 90, 60)
    leaf.wire(80, s[1], *s)
    leaf.hierarchical_label("K", 80, s[1], rotation=180)
    leaf.global_label("LEAF_GLOBAL", *stub(leaf, t))


@fixture("hier_edge_cases")
def _(f: Fixture) -> None:
    """Sheet pin without a hierarchical label (and vice versa); two sheet
    pins wired together on the parent."""
    b = f.root
    sheet_uuid = b.sheet(
        "child", "child.kicad_sch", 100, 40, 30, 40,
        pins=[("A", "input", 100, 50, 180), ("B", "output", 100, 60, 180), ("ORPHAN", "input", 100, 70, 180)],
    )
    _, a = resistor(b, "R1", 70, 46.19)
    b.wire(*a, 95, 50)
    b.wire(95, 50, 100, 50)
    b.wire(95, 50, 95, 60)
    b.wire(95, 60, 100, 60)
    b.junction(95, 50)
    _, c = resistor(b, "R2", 70, 66.19)
    b.wire(*c, 100, 70)
    child = f.child("child.kicad_sch", [f"/{b.file_uuid}/{sheet_uuid}"])
    p, _ = resistor(child, "R10", 60, 60)
    child.wire(40, p[1], *p)
    child.hierarchical_label("A", 40, p[1], rotation=180, shape="input")
    s, _ = resistor(child, "R11", 90, 60)
    child.wire(80, s[1], *s)
    child.hierarchical_label("B", 80, s[1], rotation=180, shape="output")
    u, _ = resistor(child, "R12", 120, 60)
    child.wire(110, u[1], *u)
    child.hierarchical_label("NO_PIN", 110, u[1], rotation=180)


# -- buses -------------------------------------------------------------------


@fixture("bus_vector_and_group")
def _(f: Fixture) -> None:
    """Bus members join nets by label name; bus entries alone do not."""
    b = f.root
    b.bus(40, 30, 160, 30)
    b.label("D[0..3]", 45, 30)
    for index in range(4):
        x = 60 + 25 * index
        b.bus_entry(x, 30, 2.54, 2.54)
        top, _ = resistor(b, f"R{index + 1}", x + 2.54, 40)
        b.wire(x + 2.54, 32.54, *top)
        if index < 3:
            b.label(f"D{index}", x + 2.54, 34)
    for index in range(2):
        _, bottom = resistor(b, f"R{index + 11}", 60 + 25 * index, 80)
        b.label(f"D{index}", *stub(b, bottom))
    b.bus(40, 110, 160, 110)
    b.label("CTRL{CLK EN}", 45, 110)
    _, e = resistor(b, "R21", 60, 120)
    b.label("CTRL.CLK", *stub(b, e))
    _, g = resistor(b, "R22", 90, 120)
    b.label("CTRL.CLK", *stub(b, g))


@fixture("erc_bus_checks")
def _(f: Fixture) -> None:
    """ERC bus checks: nets on bus entries that are or are not bus members
    (a power net is exempt), and buses whose global label and sheet pin
    share no member.  Buses end at every entry, as the editor saves them."""
    b = f.root
    xs = [60, 85, 110, 135]
    points = [40, *xs, 160]
    for start, end in zip(points, points[1:]):
        b.bus(start, 30, end, 30)
    b.label("D[0..3]", 45, 30)
    for index, x in enumerate(xs):
        b.bus_entry(x, 30, 2.54, 2.54)
        if index == 3:
            b.wire(x + 2.54, 32.54, x + 2.54, 40)
            b.power("+5V", "#PWR01", x + 2.54, 40, rotation=180)
            continue
        top, _ = resistor(b, f"R{index + 1}", x + 2.54, 40)
        b.wire(x + 2.54, 32.54, *top)
        if index == 0:
            b.label("D1", x + 2.54, 34)
        elif index == 1:
            b.label("X", x + 2.54, 34)
    sheet_uuid = b.sheet(
        "child", "child.kicad_sch", 100, 60, 30, 50,
        pins=[
            ("{C D}", "bidirectional", 100, 70, 180),
            ("{A B}", "bidirectional", 100, 100, 180),
            ("S{P Q}", "bidirectional", 100, 90, 180),
        ],
    )
    b.bus(40, 70, 100, 70)
    b.global_label("{A B}", 50, 70)
    b.bus(40, 100, 100, 100)
    b.global_label("{A B}", 50, 100)
    b.bus(40, 90, 100, 90)
    b.label("T{P Q}", 50, 90)
    child = f.child("child.kicad_sch", [f"/{b.file_uuid}/{sheet_uuid}"])
    child.bus(40, 50, 60, 50)
    child.hierarchical_label("{C D}", 40, 50, rotation=180)
    child.bus(40, 80, 60, 80)
    child.hierarchical_label("{A B}", 40, 80, rotation=180)
    # A group bus renamed by its parent (T{P Q}): the member net S.P drawn
    # onto it through an entry is still a member (KiCad compares the names
    # the entry had before the rename).
    child.bus(40, 110, 70, 110)
    child.bus(70, 110, 100, 110)
    child.hierarchical_label("S{P Q}", 40, 110, rotation=180)
    child.bus_entry(70, 110, 2.54, 2.54)
    top, _ = resistor(child, "R30", 72.54, 120)
    child.wire(72.54, 112.54, *top)
    child.label("S.P", 72.54, 114)


@fixture("bus_hierarchy")
def _(f: Fixture) -> None:
    """Buses through sheet pins: vector members match by index (DATA0 <-> D0),
    group members by name; a bus alias expands inside a group."""
    b = f.root
    sheet_uuid = b.sheet(
        "child", "child.kicad_sch", 120, 40, 30, 40,
        pins=[("D[0..3]", "bidirectional", 120, 50, 180), ("{SPI}", "bidirectional", 120, 70, 180)],
    )
    b.bus(60, 50, 120, 50)
    b.label("DATA[0..3]", 70, 50)
    for index in range(4):
        _, bottom = resistor(b, f"R{index + 1}", 30 + 20 * index, 20)
        b.label(f"DATA{index}", *stub(b, bottom))
    b.bus(60, 70, 120, 70)
    b.label("{SPI}", 70, 70)
    b._items.append('(bus_alias "SPI" (members "MOSI" "MISO" "SCK"))')
    _, m = resistor(b, "R5", 30, 100)
    b.label("MOSI", *stub(b, m))
    child = f.child("child.kicad_sch", [f"/{b.file_uuid}/{sheet_uuid}"])
    child.bus(40, 50, 100, 50)
    child.hierarchical_label("D[0..3]", 40, 50, rotation=180)
    for index in range(4):
        _, bottom = resistor(child, f"R{index + 10}", 30 + 20 * index, 80)
        child.label(f"D{index}", *stub(child, bottom))
    child.bus(40, 110, 100, 110)
    child.hierarchical_label("{SPI}", 40, 110, rotation=180)
    _, s = resistor(child, "R20", 30, 130)
    child.label("MOSI", *stub(child, s))
    _, t = resistor(child, "R21", 60, 130)
    child.label("SCK", *stub(child, t))
    child._items.append('(bus_alias "SPI" (members "MOSI" "MISO" "SCK"))')


# ---------------------------------------------------------------------------


_DATE = re.compile(r'\(date "[^"]*"\)')


def generate(name: str, symbols: Path) -> Path:
    fixture_object = Fixture(name, symbols)
    DEFINITIONS[name](fixture_object)
    schematic = fixture_object.write()
    netlist = export_netlist(schematic)
    # Make regeneration reproducible: drop the export time stamp.
    netlist.write_text(_DATE.sub('(date "")', netlist.read_text(encoding="utf-8")), encoding="utf-8")
    # KiCad's own ERC report, for tests/test_erc_golden.py.
    run_erc_json(schematic)
    return netlist


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--symbols", type=Path, required=True, help="KiCad symbol library directory (*.kicad_sym)")
    parser.add_argument("--only", nargs="*", help="fixture names to regenerate")
    args = parser.parse_args(argv)
    names = args.only or list(DEFINITIONS)

    for name in names:
        netlist = generate(name, args.symbols)
        print(f"{name}: {netlist.relative_to(ROOT)}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
