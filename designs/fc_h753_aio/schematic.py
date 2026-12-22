"""The flight controller schematic, built with kigen.writer.

Every connection here traces to a document: MCU pins to the firmware that
drives them (``parts.AM32_G0_A``), part pins to datasheet pin tables, and
component values to ``calc.py``.  The tests verify the result with KiGen and
with kicad-cli.

Sheets:

* ``esc``: one ESC channel (STM32G051 running AM32, DRV8328C, six MOSFETs),
  placed four times.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent

if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from kigen.writer import Schematic, SymbolLibraries  # noqa: E402


def _load(name: str, file: str):
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, HERE / file)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)

    return sys.modules[name]


parts = _load("fc_parts", "parts.py")
calc = _load("fc_calc", "calc.py")

R_0402 = "Resistor_SMD:R_0402_1005Metric"
C_FOOTPRINTS = {
    # (value, voltage) -> package; sizes in which X7R parts of that rating are
    # commonly made (to be confirmed with the BOM).
    ("100n", 10): "Capacitor_SMD:C_0402_1005Metric",
    ("100n", 63): "Capacitor_SMD:C_0603_1608Metric",
    ("1u", 10): "Capacitor_SMD:C_0402_1005Metric",
    ("1u", 35): "Capacitor_SMD:C_0603_1608Metric",
    ("4.7u", 10): "Capacitor_SMD:C_0603_1608Metric",
    ("470n", 63): "Capacitor_SMD:C_0805_2012Metric",
    ("10u", 35): "Capacitor_SMD:C_1206_3216Metric",
    ("10u", 63): "Capacitor_SMD:C_1210_3225Metric",
}


def _ohms(value: float) -> str:
    """KiCad-style resistor value: 3.3 -> '3.3', 10e3 -> '10k', 200e3 -> '200k'."""
    for scale, suffix in ((1e6, "M"), (1e3, "k"), (1, "")):
        if value >= scale:
            number = value / scale
            text = f"{number:g}"
            return f"{text}{suffix}"

    return f"{value:g}"


def _uf(value: float) -> str:
    if value >= 1:
        return f"{value:g}u"

    return f"{value * 1000:g}n"


def resistor(sch: Schematic, ohms: float, net_1: str, net_2: str):
    part = sch.place("Device:R", value=_ohms(ohms), footprint=R_0402)
    sch.connect(net_1, part[1])
    sch.connect(net_2, part[2])
    return part


def capacitor(sch: Schematic, microfarads: float, working_v: float, net_1: str, net_2: str):
    value = _uf(microfarads)
    voltage = calc.rated(working_v)
    footprint = C_FOOTPRINTS[(value, int(voltage) if voltage == int(voltage) else voltage)]
    part = sch.place("Device:C", value=value, footprint=footprint, fields={"Voltage": f"{voltage:g}V", "Dielectric": "X7R"})
    sch.connect(net_1, part[1])
    sch.connect(net_2, part[2])
    return part


def test_point(sch: Schematic, net: str):
    part = sch.place("Connector:TestPoint", value=net, footprint="TestPoint:TestPoint_Pad_D1.0mm")
    sch.connect(net, part[1])
    return part


# -- ESC channel --------------------------------------------------------------

PHASES = ("A", "B", "C")
# DRV8328C pins per phase (TI SLVSFF3C table 6-1, C/D column).
DRV_PHASE_PINS = {
    "A": {"BST": "BSTA", "GH": "GHA", "SH": "SHA", "GL": "GLA", "INH": "INHA", "INL": "INLA"},
    "B": {"BST": "BSTB", "GH": "GHB", "SH": "SHB", "GL": "GLB", "INH": "INHB", "INL": "INLB"},
    "C": {"BST": "BSTC", "GH": "GHC", "SH": "SHC", "GL": "GLC", "INH": "INHC", "INL": "INLC"},
}
# G051 pins that AM32 G0_A does not use.
ESC_MCU_UNUSED = ("PC14", "PC15", "PA0", "PA1", "PA4", "PA15", "PB5", "PB8", "PC6")
# Pads that carry two GPIOs on the UFQFPN28; AM32 remaps PA11/PA12 to
# PA9/PA10 (Mcu/g071/Src/peripherals.c, LL_SYSCFG_EnablePinRemap).
SHARED_PADS = {"PA9": "PA9/PA11", "PA10": "PA10/PA12"}

ESC_PORTS = {
    "DSHOT": "input",      # from the FC, AM32 input PB4
    "TELEM": "output",     # AM32 telemetry, open drain (serial_telemetry.c)
    "NSLEEP": "input",     # DRV8328 nSLEEP, pulled up on the FC side
    "NFAULT": "output",    # DRV8328 nFAULT, open drain
}


def _mcu_pin(mcu, gpio: str, function: str):
    """Select ``function`` on the pin carrying ``gpio``."""
    if gpio in SHARED_PADS:
        return mcu.use_alternate(SHARED_PADS[gpio], f"{function} ({gpio})")

    return mcu.use_alternate(gpio, function)


def esc_channel(libs: SymbolLibraries) -> Schematic:
    sch = Schematic("esc", libs, paper="A3", title="ESC channel: STM32G051 (AM32 G0_A) + DRV8328C")
    sch.power_net("GND")
    sch.power_net("+BATT")

    for net, shape in ESC_PORTS.items():
        sch.port(net, shape)

    am32 = {role: (gpio, function) for gpio, (role, function) in parts.AM32_G0_A.items()}
    mcu = sch.place(parts.PARTS["esc_mcu"].lib_id, "U1", parts.PARTS["esc_mcu"].mpn)
    drv = sch.place(parts.PARTS["gate_driver"].lib_id, "U2", parts.PARTS["gate_driver"].mpn,
                    footprint=parts.PARTS["gate_driver"].footprint)

    # Supplies: the DRV8328's AVDD (3.3 V, 80 mA) runs the MCU.
    sch.connect("VDD_ESC", mcu["VDD"], drv["AVDD"])
    sch.connect("GND", mcu["VSS"], drv[28], drv[29], drv["LSS"], drv["DRVOFF"])
    sch.connect("+BATT", drv["PVDD"])
    sch.connect("NSLEEP", drv["nSLEEP"])
    sch.connect("NFAULT", drv["nFAULT"])

    for microfarads in calc.C_MCU_VDD_UF:
        capacitor(sch, microfarads, calc.VDD_ESC, "VDD_ESC", "GND")

    capacitor(sch, calc.C_AVDD_UF, calc.VDD_ESC, "VDD_ESC", "GND")
    capacitor(sch, calc.DRV["c_pvdd_small_uf"], calc.V_MAX, "+BATT", "GND")
    capacitor(sch, calc.C_PVDD_BULK_UF, calc.V_MAX, "+BATT", "GND")
    capacitor(sch, calc.DRV["c_cp_nf"] / 1000, calc.V_MAX, "CPH", "CPL")
    sch.connect("CPH", drv["CPH"])
    sch.connect("CPL", drv["CPL"])
    capacitor(sch, calc.C_GVDD_UF, calc.DRV["gvdd_max"], "GVDD", "GND")
    sch.connect("GVDD", drv["GVDD"])

    # Reset and programming.
    sch.connect("NRST", mcu["PF2"])
    capacitor(sch, calc.C_NRST_UF, calc.VDD_ESC, "NRST", "GND")
    sch.connect("SWDIO", mcu.use_alternate("PA13", "SYS_SWDIO"))
    sch.connect("SWCLK", mcu.use_alternate("PA14", "SYS_SWCLK"))

    for net in ("SWDIO", "SWCLK", "NRST", "VDD_ESC"):
        test_point(sch, net)

    # Firmware interfaces.
    sch.connect("DSHOT", _mcu_pin(mcu, *am32["DShot input"]))
    sch.connect("TELEM", _mcu_pin(mcu, *am32["ESC telemetry"]))
    # No current shunt per ESC (the FC measures battery current): the input
    # is held at 0 V, which AM32 reads as 0 A (CURRENT_OFFSET 0).
    sch.connect("ISENSE", _mcu_pin(mcu, *am32["current sense"]))
    resistor(sch, 10e3, "ISENSE", "GND")
    # Battery voltage, scaled as AM32's TBS_12S_G051 target expects.
    sch.connect("VSENSE", _mcu_pin(mcu, *am32["voltage sense"]))
    resistor(sch, calc.R_VBAT_TOP, "+BATT", "VSENSE")
    resistor(sch, calc.R_VBAT_BOTTOM, "VSENSE", "GND")

    # Virtual neutral for the back-EMF comparator.
    sch.connect("BEMF_N", _mcu_pin(mcu, *am32["virtual neutral"]))
    resistor(sch, calc.R_NEUTRAL_BOTTOM, "BEMF_N", "GND")

    motor = sch.place("Connector_Generic:Conn_01x03", "J1", "MOTOR")

    for index, phase in enumerate(PHASES):
        sch.new_row()
        pins = DRV_PHASE_PINS[phase]
        node = f"PHASE_{phase}"
        high = sch.place(parts.PARTS["fet"].lib_id, value=parts.PARTS["fet"].mpn.removesuffix("ATMA1"))
        low = sch.place(parts.PARTS["fet"].lib_id, value=parts.PARTS["fet"].mpn.removesuffix("ATMA1"))

        # Half bridge: high side from +BATT to the phase, low side to GND
        # (LSS; there is no shunt).
        sch.connect("+BATT", high[5])
        sch.connect(node, high[1], low[5], drv[pins["SH"]], motor[index + 1])
        sch.connect("GND", low[1])
        resistor(sch, calc.R_GATE, f"GH_{phase}", f"GATE_H{phase}")
        resistor(sch, calc.R_GATE, f"GL_{phase}", f"GATE_L{phase}")
        sch.connect(f"GH_{phase}", drv[pins["GH"]])
        sch.connect(f"GL_{phase}", drv[pins["GL"]])
        sch.connect(f"GATE_H{phase}", high[4])
        sch.connect(f"GATE_L{phase}", low[4])
        capacitor(sch, calc.C_BST_UF, calc.DRV["gvdd_max"], f"BST_{phase}", node)
        sch.connect(f"BST_{phase}", drv[pins["BST"]])
        capacitor(sch, calc.C_PVDD_BULK_UF, calc.V_MAX, "+BATT", "GND")

        # PWM: AM32 drives each high and low gate input separately (6x PWM).
        sch.connect(f"INH_{phase}", drv[pins["INH"]], _mcu_pin(mcu, *am32[f"phase {phase} high"]))
        sch.connect(f"INL_{phase}", drv[pins["INL"]], _mcu_pin(mcu, *am32[f"phase {phase} low"]))

        # Back-EMF: the phase divided to its comparator input, and one leg
        # of the neutral.
        sch.connect(f"BEMF_{phase}", _mcu_pin(mcu, *am32[f"phase {phase} back-EMF"]))
        resistor(sch, calc.R_BEMF_TOP, node, f"BEMF_{phase}")
        resistor(sch, calc.R_BEMF_BOTTOM, f"BEMF_{phase}", "GND")
        resistor(sch, calc.R_NEUTRAL_LEG, node, "BEMF_N")

    sch.no_connect(*(mcu[gpio] for gpio in ESC_MCU_UNUSED))
    return sch
