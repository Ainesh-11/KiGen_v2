"""The flight controller schematic, built with kigen.writer.

Every connection here traces to a document: MCU pins to the firmware that
drives them (``parts.AM32_G0_A``), part pins to datasheet pin tables, and
component values to ``calc.py``.  The tests verify the result with KiGen and
with kicad-cli.

Two boards on the 30.5 mm stack pattern, two KiCad projects:

* ``esc_4in1`` (ESC board): ``battery`` (battery pads, TVS, the bulk
  capacitor on its leads, current shunt and amplifier) and ``esc`` four
  times (STM32G051 running AM32, DRV8328C, six MOSFETs).
* ``fc_h753`` (FC board): ``power`` (5 V and 9 V bucks, USB/5 V power
  mux, 3.3 V buck, the sensors' LDO), ``mcu`` (STM32H753, crystal, USB-C,
  microSD, debug port, LEDs, battery voltage sense; buses leave as
  ports), ``sensors`` (ICM-42688-P and BMI088 on SPI, BMP390 on I2C),
  ``io`` (CAN transceiver, GPS, CAN, RC and VTX connectors), and the
  pull-ups on the lines the ESCs share.

Each board carries the same stack connector (``STACK_PINOUT``) and the
battery pair (``STACK_POWER``).  ``root`` is the whole system as one
schematic, both boards' sheets joined by net name, so the tests can
check connections that cross the stack; it is not written to disk.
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
footprints = _load("fc_footprints", "footprints.py")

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
    ("220n", 63): "Capacitor_SMD:C_0603_1608Metric",
    ("22u", 10): "Capacitor_SMD:C_1210_3225Metric",
    ("22u", 16): "Capacitor_SMD:C_1210_3225Metric",
    ("22u", 25): "Capacitor_SMD:C_1210_3225Metric",
    ("10u", 16): "Capacitor_SMD:C_0805_2012Metric",
    ("220n", 16): "Capacitor_SMD:C_0402_1005Metric",
    ("1u", 16): "Capacitor_SMD:C_0402_1005Metric",
    ("100u", 16): "Capacitor_SMD:C_1210_3225Metric",
    ("2.2u", 10): "Capacitor_SMD:C_0402_1005Metric",
    ("10p", 10): "Capacitor_SMD:C_0402_1005Metric",
    ("10u", 10): "Capacitor_SMD:C_0603_1608Metric",
    ("10n", 10): "Capacitor_SMD:C_0402_1005Metric",
    ("4.7n", 35): "Capacitor_SMD:C_0402_1005Metric",
}


def _ohms(value: float) -> str:
    """KiCad-style resistor value: 3.3 -> '3.3', 10e3 -> '10k', 0.25e-3 -> '0.25m'."""
    if value < 1:
        return f"{value * 1e3:g}m"

    for scale, suffix in ((1e6, "M"), (1e3, "k"), (1, "")):
        if value >= scale:
            number = value / scale
            text = f"{number:g}"
            return f"{text}{suffix}"

    return f"{value:g}"


def _uf(value: float) -> str:
    if value >= 1:
        return f"{value:g}u"

    if value >= 1e-3:
        return f"{value * 1000:g}n"

    return f"{value * 1e6:g}p"


def resistor(sch: Schematic, ohms: float, net_1: str, net_2: str):
    part = sch.place("Device:R", value=_ohms(ohms), footprint=R_0402)
    sch.connect(net_1, part[1])
    sch.connect(net_2, part[2])
    return part


# Hidden field linking a decoupling capacitor to the pin it serves, as
# "<symbol uuid>:<pin number>" (references change on annotation, the uuid
# does not).  The board's placement puts the capacitor by that pin.
DECOUPLES = "KiGen_Decouples"


def capacitor(sch: Schematic, microfarads: float, working_v: float, net_1: str, net_2: str, *, voltage=None,
              serves=None):
    """A capacitor from ``net_1`` to ``net_2``; ``serves``: the pin it
    decouples (or filters), for the board's placement."""
    value = _uf(microfarads)
    voltage = voltage or calc.rated(working_v)
    footprint = C_FOOTPRINTS[(value, int(voltage) if voltage == int(voltage) else voltage)]
    fields = {"Voltage": f"{voltage:g}V", "Dielectric": "X7R"}
    if serves is not None:
        fields[DECOUPLES] = f"{serves.part.uuid}:{serves.number}"
    part = sch.place("Device:C", value=value, footprint=footprint, fields=fields)
    sch.connect(net_1, part[1])
    sch.connect(net_2, part[2])
    return part


def test_point(sch: Schematic, net: str):
    part = sch.place("Connector:TestPoint", value=net, footprint="TestPoint:TestPoint_Pad_D1.0mm", in_bom=False)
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
        capacitor(sch, microfarads, calc.VDD_ESC, "VDD_ESC", "GND", serves=mcu["VDD"])

    capacitor(sch, calc.C_AVDD_UF, calc.VDD_ESC, "VDD_ESC", "GND", serves=drv["AVDD"])
    capacitor(sch, calc.DRV["c_pvdd_small_uf"], calc.V_MAX, "+BATT", "GND", serves=drv["PVDD"])
    capacitor(sch, calc.C_PVDD_BULK_UF, calc.V_MAX, "+BATT", "GND", serves=drv["PVDD"])
    capacitor(sch, calc.DRV["c_cp_nf"] / 1000, calc.V_MAX, "CPH", "CPL")
    sch.connect("CPH", drv["CPH"])
    sch.connect("CPL", drv["CPL"])
    capacitor(sch, calc.C_GVDD_UF, calc.DRV["gvdd_max"], "GVDD", "GND", serves=drv["GVDD"])
    sch.connect("GVDD", drv["GVDD"])

    # Reset and programming.
    sch.connect("NRST", mcu["PF2"])
    capacitor(sch, calc.C_NRST_UF, calc.VDD_ESC, "NRST", "GND", serves=mcu["PF2"])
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

    motor = sch.place("Connector_Generic:Conn_01x03", "J1", "MOTOR", footprint="KiGen_FC:" + footprints.motor_pads().name)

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
        bridge = parts.PARTS["bridge_cap"]
        for _ in range(calc.BRIDGE_CAPS_PER_PHASE):
            # At the high side's drain: the bridge's switching loop.
            part = capacitor(sch, bridge.ratings["uf"], calc.V_MAX, "+BATT", "GND", serves=high[5])
            part.fields["MPN"] = bridge.mpn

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


# -- power ----------------------------------------------------------------------

SENSOR_RAIL = "+3V3S"  # the LP5907's low-noise rail for the IMUs and barometer


def _buck(sch: Schematic, rail) -> None:
    """One LMR33630ADDA: TI SNVSAN3F figure 9-1 and table 9-2."""
    buck = calc.BUCK
    tag = rail.name.strip("+")
    spec = parts.PARTS["reg_5v"]
    u = sch.place(spec.lib_id, value=spec.mpn, footprint=spec.footprint)
    # EN may connect directly to VIN (pin table); PG is not used.
    vin_max = calc.vin_range(rail)[3]
    sch.connect(rail.supply, u["VIN"], u["EN"])
    sch.connect("GND", u[1])
    sch.no_connect(u["PG"])
    capacitor(sch, buck["c_in_uf"], vin_max, rail.supply, "GND", serves=u["VIN"])
    capacitor(sch, buck["c_hf_nf"] / 1000, vin_max, rail.supply, "GND", serves=u["VIN"])
    sch.connect(f"SW_{tag}", u["SW"])
    sch.connect(f"BOOT_{tag}", u["BOOT"])
    capacitor(sch, buck["c_boot_nf"] / 1000, 5.0, f"BOOT_{tag}", f"SW_{tag}")
    sch.connect(f"VCC_{tag}", u["VCC"])
    capacitor(sch, buck["c_vcc_uf"], 5.0, f"VCC_{tag}", "GND", serves=u["VCC"])
    choice = parts.PARTS[f"inductor_{rail.inductor_uh:g}u"]
    inductor = sch.place(choice.lib_id, value=f"{rail.inductor_uh:g}u", footprint=choice.footprint,
                         fields={"MPN": choice.mpn, "Isat_min": f"{buck['isc_max']:g}A"})
    sch.connect(f"SW_{tag}", inductor[1])
    sch.connect(rail.name, inductor[2])
    sch.connect(f"FB_{tag}", u["FB"])
    resistor(sch, buck["rfbt"], rail.name, f"FB_{tag}")
    resistor(sch, rail.rfbb, f"FB_{tag}", "GND")
    value, count = buck["c_out_uf"]

    for _ in range(count):
        capacitor(sch, value, rail.vout, rail.name, "GND", voltage=calc.output_cap_rating(rail.vout),
                  serves=inductor[2])

    # The inductor is passive: tell ERC the rail is driven.
    sch.power_flag(rail.name)


def battery(libs: SymbolLibraries) -> Schematic:
    """ESC board: battery input, protection and current sense."""
    sch = Schematic("battery", libs, paper="A4", title="Battery input: TVS, bulk capacitor, current sense")

    for net in ("GND", "+BATT", "+3V3"):
        sch.power_net(net)

    sch.port("CURRENT", "output")

    # Battery input.  The shunt is on the low side: the INA181's inputs
    # stand 26 V at most (SBOS793H 6.1), less than the TVS clamp, so it
    # sits in the return between the board's GND and the pack's negative
    # pad.  TVS and bulk capacitor are on the board side, where the ESCs'
    # ripple current flows without passing the shunt.
    battery_pads = sch.place("Connector_Generic:Conn_01x02", "J1", "BATTERY",
                             footprint="KiGen_FC:" + footprints.battery_pads().name)
    sch.connect("+BATT", battery_pads[1])
    sch.connect("BAT_N", battery_pads[2])
    sch.power_flag("+BATT")
    tvs = sch.place(parts.PARTS["tvs"].lib_id, value=parts.PARTS["tvs"].mpn)
    sch.connect("+BATT", tvs[4])  # IN: 4-6 stacked
    sch.connect("GND", tvs[1])  # GND: 1-3 and the pad stacked
    # The 12.5 mm electrolytic is soldered on short leads to the battery
    # pads' board side, as FPV ESCs ship it: in the BOM, not on the PCB.
    choice = parts.PARTS["bulk_cap"]
    bulk = sch.place(choice.lib_id, value=_uf(calc.C_BULK_UF), on_board=False,
                     fields={"MPN": choice.mpn, "Voltage": f"{calc.C_BULK_V:g}V",
                             "Note": "on leads at the battery pads, not on the PCB"})
    sch.connect("+BATT", bulk[1])
    sch.connect("GND", bulk[2])
    shunt = sch.place(parts.PARTS["shunt"].lib_id, value=_ohms(calc.R_SHUNT), footprint=parts.PARTS["shunt"].footprint,
                      fields={"MPN": parts.PARTS["shunt"].mpn, "Note": "Kelvin: route pads 2-3 as a pair"})
    # Discharge current returns from GND to BAT_N: GND is the positive end.
    sch.connect("GND", shunt[1])
    sch.connect("BAT_N", shunt[4])
    sch.connect("ISNS_P", shunt[2])
    sch.connect("ISNS_N", shunt[3])
    sch.power_flag("GND")

    # INA181A2, unidirectional: REF to GND (SBOS793H 7.4.2), 0.1 uF on VS.
    # It sits by the shunt (Kelvin lines stay short) and runs from the FC's
    # +3V3 over the stack connector, so its output suits the FC's ADC.
    amp = sch.place(parts.PARTS["current_amp"].lib_id, value=parts.PARTS["current_amp"].mpn)
    sch.connect("ISNS_P", amp["+"])
    sch.connect("ISNS_N", amp["-"])
    sch.connect("GND", amp["GND"], amp["REF"])
    sch.connect("+3V3", amp["V+"])
    sch.connect("CURRENT", amp[1])
    capacitor(sch, 0.1, 3.3, "+3V3", "GND", serves=amp["V+"])
    return sch


def power(libs: SymbolLibraries) -> Schematic:
    """FC board: the rails, from the battery pair and USB."""
    sch = Schematic("power", libs, paper="A3", title="Power: 5 V / 9 V bucks, power mux, 3.3 V")

    for net in ("GND", "+BATT", "+5V", "+9V", "+3V3", "VBUS", SENSOR_RAIL):
        sch.power_net(net)

    for name in ("+5V_BUCK", "+9V"):
        if name != "+5V_BUCK":
            sch.new_row()
        _buck(sch, calc.RAILS[name])

    # TPS2116 power mux, priority mode (SLVSFG1A 7.3.1): the 5 V buck on
    # VIN1 has priority, USB VBUS on VIN2 takes over when the battery is
    # absent.  Reverse blocking keeps the buck's output off VBUS and VBUS
    # off the bucks (whose body diodes would feed it into +BATT).
    sch.new_row()
    mux = sch.place(parts.PARTS["power_mux"].lib_id, value=parts.PARTS["power_mux"].mpn)
    sch.connect("+5V_BUCK", mux["VIN1"], mux["MODE"])
    sch.connect("VBUS", mux["VIN2"])
    sch.connect("+5V", mux[2])  # VOUT: 2 and 7 stacked
    sch.connect("GND", mux["GND"])
    sch.connect("PR1", mux["PR1"])
    sch.no_connect(mux["ST"])
    resistor(sch, calc.R_PR1[0], "+5V_BUCK", "PR1")
    resistor(sch, calc.R_PR1[1], "PR1", "GND")
    capacitor(sch, calc.MUX["c_in_uf"], calc.USB_VBUS_MAX, "VBUS", "GND", serves=mux["VIN2"])
    capacitor(sch, calc.MUX["c_out_uf"], calc.USB_VBUS_MAX, "+5V", "GND", serves=mux[2])
    sch.power_flag("VBUS")  # the mux's VOUT drives +5V


    # LP5907MFX-3.3 from +5V: 1 uF in and out, EN to IN (SNVS798Q 6.3.1; stable with 1 uF ceramics).
    ldo = sch.place(parts.PARTS["ldo_sensors"].lib_id, value=parts.PARTS["ldo_sensors"].mpn)
    sch.connect("+5V", ldo["IN"], ldo["EN"])
    sch.connect("GND", ldo["GND"])
    sch.connect(SENSOR_RAIL, ldo["OUT"])
    capacitor(sch, 1.0, 5.0, "+5V", "GND", serves=ldo["IN"])
    capacitor(sch, 1.0, 3.3, SENSOR_RAIL, "GND", serves=ldo["OUT"])

    sch.new_row()
    _buck(sch, calc.RAILS["+3V3"])
    return sch


# -- MCU ------------------------------------------------------------------------

# Port shape of each signal leaving the MCU sheet, seen from the sheet.
# Pixhawk Debug Mini, pins 1-6 (PX4 docs, DS-009): TX and RX are the FMU's.
DEBUG_PINOUT = ("+3V3", "CONSOLE_TX", "CONSOLE_RX", "SWDIO", "SWCLK", "GND")

MCU_PORTS = {
    "IMU1_SCK": "output", "IMU1_MISO": "input", "IMU1_MOSI": "output", "IMU1_CS": "output", "IMU1_INT": "input",
    "IMU2_SCK": "output", "IMU2_MISO": "input", "IMU2_MOSI": "output", "IMU2_CS_ACC": "output",
    "IMU2_CS_GYR": "output", "IMU2_INT_ACC": "input", "IMU2_INT_GYR": "input",
    "BARO_SCL": "output", "BARO_SDA": "bidirectional", "BARO_INT": "input",
    "I2C_EXT_SCL": "output", "I2C_EXT_SDA": "bidirectional",
    "GPS_TX": "output", "GPS_RX": "input", "RC_TX": "output", "RC_RX": "input",
    "VTX_TX": "output", "VTX_RX": "input", "ESC_TELEM": "input",
    "CAN_RX": "input", "CAN_TX": "output", "CAN_STB": "output",
    "DSHOT1": "output", "DSHOT2": "output", "DSHOT3": "output", "DSHOT4": "output",
    "ESC_NSLEEP": "output", "ESC_NFAULT": "input", "CURRENT": "input",
}
H753_POWER = {"VDD": "+3V3", "VBAT": "+3V3", "VDDA": "+3V3", "VREF+": "+3V3", "VSS": "GND", "VSSA": "GND"}


def mcu(libs: SymbolLibraries) -> Schematic:
    sch = Schematic("mcu", libs, paper="A2", title="MCU: STM32H753, clock, USB-C, microSD, SWD, LEDs")

    for net in ("GND", "+3V3", "+BATT", "VBUS"):
        sch.power_net(net)

    for net, shape in MCU_PORTS.items():
        sch.port(net, shape)

    spec = parts.PARTS["mcu"]
    u = sch.place(spec.lib_id, value=spec.mpn, footprint=spec.footprint)
    used = set()

    for signal, (number, _port, function) in parts.H753_PINS.items():
        pin = u[number] if function == "GPIO" else u.use_alternate(number, function)
        sch.connect(signal, pin)
        used.add(number)

    # Supplies (DS12117 figure 14): every VDD, VSS, VDDA, VBAT pin connected;
    # VREF+ tied to VDDA (figure 90).
    for pin in u.pins:
        if pin.name in H753_POWER:
            sch.connect(H753_POWER[pin.name], pin)
            used.add(pin.number)

    h = calc.H753

    vdd = u.pins_named("VDD")
    if len(vdd) != h["vdd_pins"]:
        raise ValueError(f"{len(vdd)} VDD pins, expected {h['vdd_pins']}")

    for pin in vdd:
        capacitor(sch, h["c_vdd_nf"] / 1000, 3.3, "+3V3", "GND", serves=pin)

    capacitor(sch, h["c_vdd_bulk_uf"], 3.3, "+3V3", "GND", serves=vdd[0])

    for vcap in u.pins_named("VCAP"):
        sch.connect(f"VCAP{vcap.number}", vcap)
        capacitor(sch, h["c_vcap_uf"], 3.3, f"VCAP{vcap.number}", "GND", serves=vcap)  # VCORE <= 1.4 V
        used.add(vcap.number)

    for value in h["c_vdda_uf"]:
        capacitor(sch, value, 3.3, "+3V3", "GND", serves=u["VDDA"])

    sch.connect("NRST", u["NRST"])
    capacitor(sch, h["c_nrst_uf"], 3.3, "NRST", "GND", serves=u["NRST"])
    sch.connect("BOOT0", u["BOOT0"])
    resistor(sch, calc.R_BOOT0, "BOOT0", "GND")
    used |= {u["NRST"].number, u["BOOT0"].number}

    # Unused I/O: left open (no-connect flags).
    sch.no_connect(*[pin for pin in u.pins if pin.number not in used])

    # HSE crystal with its load capacitors (AN2867).
    sch.new_row()
    crystal = sch.place(parts.PARTS["hse"].lib_id, value="8MHz", footprint=parts.PARTS["hse"].footprint,
                        fields={"MPN": parts.PARTS["hse"].mpn, "CL": f"{calc.HSE_CL_PF:g}pF"})
    sch.connect("HSE_IN", crystal[1])
    sch.connect("HSE_OUT", crystal[3])
    sch.connect("GND", crystal[2])
    load = calc.hse_load_cap_pf() * 1e-6
    capacitor(sch, load, 3.3, "HSE_IN", "GND", serves=crystal[1])
    capacitor(sch, load, 3.3, "HSE_OUT", "GND", serves=crystal[3])

    # Pixhawk Debug Mini (JST SH, 6 pin) with nRST on a pad beside it.
    debug = parts.PARTS["debug"]
    connector = sch.place(debug.lib_id, value="DEBUG", footprint=debug.footprint, fields={"MPN": debug.mpn})
    for index, net in enumerate(DEBUG_PINOUT, start=1):
        sch.connect(net, connector[index])
    nrst = sch.place("Connector:TestPoint", value="NRST", footprint="TestPoint:TestPoint_Pad_D1.0mm", in_bom=False)
    sch.connect("NRST", nrst[1])

    # Status LEDs, sunk by the MCU.
    for colour in ("RED", "GREEN", "BLUE"):
        led = sch.place("Device:LED", value=colour.lower(), footprint="LED_SMD:LED_0603_1608Metric")
        sch.connect(f"LED_{colour}", led["K"])
        sch.connect(f"LED_{colour}_A", led["A"])
        resistor(sch, calc.R_LED, "+3V3", f"LED_{colour}_A")

    # Battery voltage: 100k/10k to PC0, filtered.
    resistor(sch, calc.R_VBAT_FC[0], "+BATT", "VBAT_SENSE")
    resistor(sch, calc.R_VBAT_FC[1], "VBAT_SENSE", "GND")
    capacitor(sch, 0.1, 3.3, "VBAT_SENSE", "GND", serves=u[parts.H753_PINS["VBAT_SENSE"][0]])

    # USB-C, USB 2.0 sink.
    sch.new_row()
    usb = sch.place(parts.PARTS["usb"].lib_id, value="USB-C", footprint=parts.PARTS["usb"].footprint,
                    fields={"MPN": parts.PARTS["usb"].mpn})
    sch.connect("VBUS", usb["A4"])  # VBUS: A4, A9, B4, B9 stacked
    sch.connect("GND", usb["A1"], usb["SHIELD"])  # GND: A1, A12, B1, B12 stacked
    sch.connect("USB_DP", *usb.pins_named("D+"))
    sch.connect("USB_DM", *usb.pins_named("D-"))
    sch.connect("CC1", usb["CC1"])
    sch.connect("CC2", usb["CC2"])
    sch.no_connect(usb["SBU1"], usb["SBU2"])
    resistor(sch, calc.R_CC, "CC1", "GND")
    resistor(sch, calc.R_CC, "CC2", "GND")
    esd = sch.place(parts.PARTS["usb_esd"].lib_id, value=parts.PARTS["usb_esd"].mpn)
    sch.connect("USB_DP", esd[1], esd[6])  # I/O1: flow-through
    sch.connect("USB_DM", esd[3], esd[4])  # I/O2
    sch.connect("VBUS", esd["VBUS"])
    sch.connect("GND", esd["GND"])
    resistor(sch, calc.R_VBUS_SENSE[0], "VBUS", "USB_VBUS")
    resistor(sch, calc.R_VBUS_SENSE[1], "USB_VBUS", "GND")

    # microSD on SDMMC1.
    sd = sch.place(parts.PARTS["sd"].lib_id, value="microSD", footprint=parts.PARTS["sd"].footprint,
                   fields={"MPN": parts.PARTS["sd"].mpn})
    for net, pin in (("SD_D0", "DAT0"), ("SD_D1", "DAT1"), ("SD_D2", "DAT2"), ("SD_D3", "DAT3/CD"),
                     ("SD_CK", "CLK"), ("SD_CMD", "CMD")):
        sch.connect(net, sd[pin])
    sch.connect("+3V3", sd["VDD"])
    # The detect switch closes when a card is in: SD_DET low = card present.
    sch.connect("GND", sd["VSS"], sd["SHIELD"], sd["DET_A"])
    sch.connect("SD_DET", sd["DET_B"])

    for net in ("SD_CMD", "SD_D0", "SD_D1", "SD_D2", "SD_D3"):
        resistor(sch, calc.R_SD_PULLUP, "+3V3", net)

    resistor(sch, calc.R_SD_DETECT, "+3V3", "SD_DET")

    for value in calc.C_SD_UF:
        capacitor(sch, value, 3.3, "+3V3", "GND", serves=sd["VDD"])

    return sch


# -- sensors -------------------------------------------------------------------

SENSOR_PORTS = {
    "IMU1_SCK": "input", "IMU1_MISO": "output", "IMU1_MOSI": "input", "IMU1_CS": "input", "IMU1_INT": "output",
    "IMU2_SCK": "input", "IMU2_MISO": "output", "IMU2_MOSI": "input", "IMU2_CS_ACC": "input",
    "IMU2_CS_GYR": "input", "IMU2_INT_ACC": "output", "IMU2_INT_GYR": "output",
    "BARO_SCL": "input", "BARO_SDA": "bidirectional", "BARO_INT": "output",
}


def sensors(libs: SymbolLibraries) -> Schematic:
    sch = Schematic("sensors", libs, paper="A3", title="Sensors: ICM-42688-P, BMI088, BMP390")
    rail = SENSOR_RAIL

    for net in ("GND", rail):
        sch.power_net(net)

    for net, shape in SENSOR_PORTS.items():
        sch.port(net, shape)

    # ICM-42688-P on SPI1 (DS-000347 rev 1.8 figure 7, table 10).
    icm = sch.place(parts.PARTS["imu1"].lib_id, value=parts.PARTS["imu1"].mpn, footprint=parts.PARTS["imu1"].footprint)
    sch.connect("IMU1_SCK", icm["AP_SCL/AP_SCLK"])
    sch.connect("IMU1_MOSI", icm["AP_SDA/AP_SDIO/AP_SDI"])
    sch.connect("IMU1_MISO", icm["AP_SDO/AP_AD0"])
    sch.connect("IMU1_CS", icm["AP_CS"])
    sch.connect("IMU1_INT", icm["INT1/INT"])
    sch.connect(rail, icm["VDD"], icm["VDDIO"])
    # GND; RESV 7 "connect to GND"; RESV 2, 3, 10, 11 "no connect or GND"
    # (stacked in the symbol); FSYNC "connect to GND if not used".
    sch.connect("GND", icm["GND"], icm[7], icm[2], icm["INT2/FSYNC/CLKIN"])
    sch.allow("pin_to_pin", icm["INT2/FSYNC/CLKIN"],
              reason="ICM-42688-P FSYNC unused: DS-000347 table 10 says connect to GND")

    for value in calc.C_ICM_VDD_UF:
        capacitor(sch, value, 3.3, rail, "GND", serves=icm["VDD"])

    capacitor(sch, calc.C_ICM_VDDIO_UF, 3.3, rail, "GND", serves=icm["VDDIO"])

    # BMI088 on SPI2 (BST-BMI088-DS001 figure 8): SDO1 and SDO2 both drive
    # MISO, PS to GND selects SPI, pin 2 (NC) to GND, unused INT2/INT4 left
    # unconnected (table 14).
    sch.new_row()
    bmi = sch.place(parts.PARTS["imu2"].lib_id, value=parts.PARTS["imu2"].mpn, footprint=parts.PARTS["imu2"].footprint)
    sch.connect("IMU2_SCK", bmi["SCK/SCL"])
    sch.connect("IMU2_MOSI", bmi["SDI/SDA"])
    sch.connect("IMU2_MISO", bmi["SDO1"], bmi["SDO2"])
    sch.allow("pin_to_pin", bmi["SDO1"], bmi["SDO2"],
              reason="BMI088 SDO1/SDO2 are tri-state: only the part whose CSB is low drives MISO "
                     "(BST-BMI088-DS001 figure 8 ties them)")
    sch.connect("IMU2_CS_ACC", bmi["~{CSB1}"])
    sch.connect("IMU2_CS_GYR", bmi["~{CSB2}"])
    sch.connect("IMU2_INT_ACC", bmi["INT1"])
    sch.connect("IMU2_INT_GYR", bmi["INT3"])
    sch.no_connect(bmi["INT2"], bmi["INT4"])
    sch.connect(rail, bmi["VDD"], bmi["VDDIO"])
    sch.connect("GND", bmi[4], bmi["GNDIO"], bmi["PS"])  # GNDA 4 (2 stacked)

    for pin in ("VDD", "VDDIO"):
        capacitor(sch, calc.C_BMI_UF, 3.3, rail, "GND", serves=bmi[pin])

    # BMP390 on I2C2 (BST-BMP390-DS002-07 figure 25): CSB to VDDIO selects
    # I2C (5.1), SDO to GND sets 0x76, pull-ups to VDDIO.
    sch.new_row()
    bmp = sch.place(parts.PARTS["baro"].lib_id, value=parts.PARTS["baro"].mpn)
    sch.connect("BARO_SCL", bmp["SCK"])
    sch.connect("BARO_SDA", bmp["SDI"])
    sch.connect("BARO_INT", bmp["INT"])
    sch.connect(rail, bmp["VDD"], bmp["VDDIO"], bmp["CSB"])
    sch.connect("GND", bmp[3], bmp["SDO"])  # VSS 3 (8, 9 stacked)
    sch.allow("pin_to_pin", bmp["SDO"], reason="BMP390 SDO to GND sets I2C address 0x76 (DS002-07 5.2)")

    for pin in ("VDD", "VDDIO"):
        capacitor(sch, calc.C_BMP_UF, 3.3, rail, "GND", serves=bmp[pin])

    resistor(sch, calc.R_I2C_BARO, rail, "BARO_SCL")
    resistor(sch, calc.R_I2C_BARO, rail, "BARO_SDA")
    return sch


# -- CAN and connectors ------------------------------------------------------------

IO_PORTS = {
    "CAN_TX": "input", "CAN_RX": "output", "CAN_STB": "input",
    "GPS_TX": "input", "GPS_RX": "output", "I2C_EXT_SCL": "input", "I2C_EXT_SDA": "bidirectional",
    "RC_TX": "input", "RC_RX": "output", "VTX_TX": "input", "VTX_RX": "output",
}


def io(libs: SymbolLibraries) -> Schematic:
    sch = Schematic("io", libs, paper="A3", title="CAN transceiver and external connectors")

    for net in ("GND", "+3V3", "+5V", "+9V"):
        sch.power_net(net)

    for net, shape in IO_PORTS.items():
        sch.port(net, shape)

    # TCAN334G (SLLSEQ7F figure 7-1): 3.3 V, TXD/RXD to FDCAN1, STB from the
    # MCU (high: standby), SHDN low (normal operation).
    can = sch.place(parts.PARTS["can"].lib_id, value=parts.PARTS["can"].mpn, footprint=parts.PARTS["can"].footprint)
    sch.connect("CAN_TX", can["TXD"])
    sch.connect("CAN_RX", can["RXD"])
    sch.connect("CAN_STB", can["STB"])
    sch.connect("GND", can["GND"], can["SHDN"])
    sch.connect("+3V3", can["VCC"])
    sch.connect("CANH", can["CANH"])
    sch.connect("CANL", can["CANL"])
    capacitor(sch, calc.C_CAN_UF, 3.3, "+3V3", "GND", serves=can["VCC"])

    # Split termination (7.2.2): this board ends the bus.
    resistor(sch, calc.R_CAN_HALF, "CANH", "CAN_SPLIT")
    resistor(sch, calc.R_CAN_HALF, "CAN_SPLIT", "CANL")
    capacitor(sch, calc.C_CAN_SPLIT_UF, calc.CAN_BUS_V_MAX, "CAN_SPLIT", "GND")

    # External I2C pull-ups (the GPS's compass).
    resistor(sch, calc.R_I2C_EXT, "+3V3", "I2C_EXT_SCL")
    resistor(sch, calc.R_I2C_EXT, "+3V3", "I2C_EXT_SDA")

    sch.new_row()

    for name, nets in parts.CONNECTORS.items():
        count = len(nets)
        part = parts.PARTS[f"jst_gh_{count}"]
        header = sch.place(part.lib_id, value=name, footprint=part.footprint, fields={"MPN": part.mpn})

        for index, net in enumerate(nets, start=1):
            sch.connect(net, header[index])

    return sch


# -- root ------------------------------------------------------------------------------

ROOT_POWER_NETS = ("GND", "+BATT", "+5V", "+9V", "+3V3", "VBUS", SENSOR_RAIL)


# The stack: the same connector on both boards, pin n to pin n by cable.
STACK_PINOUT = ("GND", "+3V3", "CURRENT", "ESC_TELEM", "DSHOT1", "DSHOT2", "DSHOT3", "DSHOT4",
                "ESC_NSLEEP", "ESC_NFAULT")
STACK_POWER = ("+BATT", "GND")  # soldered 20 AWG pair, pads 1-2
ESC_ROOT_POWER_NETS = ("GND", "+BATT", "+3V3")


def _stack(sch: Schematic) -> None:
    part = parts.PARTS["stack"]
    connector = sch.place(part.lib_id, value="STACK", footprint=part.footprint, fields={"MPN": part.mpn})
    for pin, net in enumerate(STACK_PINOUT, start=1):
        sch.connect(net, connector[pin])
    pads = sch.place("Connector_Generic:Conn_01x02", value="STACK_BATT", in_bom=False,
                     footprint="KiGen_FC:" + footprints.stack_power_pads().name)
    for pin, net in enumerate(STACK_POWER, start=1):
        sch.connect(net, pads[pin])


def _fc_sheets(sch: Schematic, libs: SymbolLibraries):
    power_block = sch.add_sheet(power(libs), "power")
    mcu_block = sch.add_sheet(mcu(libs), "mcu")
    sensors_block = sch.add_sheet(sensors(libs), "sensors")
    io_block = sch.add_sheet(io(libs), "io")

    for net in SENSOR_PORTS:
        sch.connect(net, mcu_block[net], sensors_block[net])

    for net in IO_PORTS:
        sch.connect(net, mcu_block[net], io_block[net])

    for net in ("CURRENT", "ESC_TELEM", "ESC_NSLEEP", "ESC_NFAULT") + tuple(f"DSHOT{i}" for i in range(1, 5)):
        sch.connect(net, mcu_block[net])

    resistor(sch, calc.R_ESC_TELEM, "+3V3", "ESC_TELEM")
    resistor(sch, calc.R_ESC_NSLEEP, "+3V3", "ESC_NSLEEP")
    resistor(sch, calc.R_ESC_NFAULT, "+3V3", "ESC_NFAULT")
    return power_block


def _esc_sheets(sch: Schematic, libs: SymbolLibraries) -> None:
    battery_block = sch.add_sheet(battery(libs), "battery")
    channel = esc_channel(libs)
    escs = [sch.add_sheet(channel, f"esc{i}") for i in range(1, calc.ESC_COUNT + 1)]
    sch.connect("CURRENT", battery_block["CURRENT"])

    # Motor n on DShot n (PX4 maps outputs 1-4 to TIM1 CH1-4 in order).
    for index, block in enumerate(escs, start=1):
        sch.connect(f"DSHOT{index}", block["DSHOT"])

    sch.connect("ESC_TELEM", *(block["TELEM"] for block in escs))
    sch.connect("ESC_NSLEEP", *(block["NSLEEP"] for block in escs))
    sch.connect("ESC_NFAULT", *(block["NFAULT"] for block in escs))


def fc_root(libs: SymbolLibraries) -> Schematic:
    """The FC board."""
    sch = Schematic("fc_h753", libs, paper="A3", title="STM32H753 flight controller (stack top board)")
    for net in ROOT_POWER_NETS:
        sch.power_net(net)
    _fc_sheets(sch, libs)
    _stack(sch)
    # The battery reaches this board on the stack pair (passive pads).
    sch.power_flag("+BATT")
    sch.power_flag("GND")
    return sch


def esc_root(libs: SymbolLibraries) -> Schematic:
    """The ESC board."""
    sch = Schematic("esc_4in1", libs, paper="A3", title="4-in-1 ESC, AM32 (stack bottom board)")
    for net in ESC_ROOT_POWER_NETS:
        sch.power_net(net)
    _esc_sheets(sch, libs)
    _stack(sch)
    # +3V3 comes from the FC board over the stack connector.
    sch.power_flag("+3V3")
    return sch


def root(libs: SymbolLibraries) -> Schematic:
    """The whole system as one schematic (both boards' sheets, joined by
    net name as the stack joins them), for checks across the stack."""
    sch = Schematic("fc_h753_aio", libs, paper="A3", title="STM32H753 flight controller with 4-in-1 ESC")

    for net in ROOT_POWER_NETS:
        sch.power_net(net)

    _fc_sheets(sch, libs)
    _esc_sheets(sch, libs)
    return sch


# -- the KiCad project -------------------------------------------------------------------

PROJECT_DIR = HERE / "kicad"
# name: (folder, builder) for each board's KiCad project.
PROJECTS = {
    "fc_h753": ("fc", fc_root),
    "esc_4in1": ("esc", esc_root),
}
# KiCad's own libraries come from the user's global tables; only KiGen_FC
# (symbols and footprints) is the project's.
SYM_LIB_TABLE = (
    "(sym_lib_table\n  (version 7)\n"
    '  (lib (name "KiGen_FC")(type "KiCad")(uri "${KIPRJMOD}/../../symbols/KiGen_FC.kicad_sym")'
    '(options "")(descr "KiGen-generated symbols"))\n)\n'
)


FP_LIB_TABLE = (
    "(fp_lib_table\n  (version 7)\n"
    '  (lib (name "KiGen_FC")(type "KiCad")(uri "${KIPRJMOD}/../../footprints/KiGen_FC.pretty")'
    '(options "")(descr "KiGen-generated footprints"))\n'
    '  (lib (name "KiGen_Board")(type "KiCad")(uri "${KIPRJMOD}/../../footprints/KiGen_Board.pretty")'
    '(options "")(descr "KiGen board-only footprints (mounting holes)"))\n)\n'
)


def write_project(libs: SymbolLibraries, directory: Path = PROJECT_DIR) -> dict[str, Path]:
    """Write both boards' KiCad projects, ``<directory>/fc`` and
    ``<directory>/esc`` (every sheet, the .kicad_pro with its ERC
    allowances and board rules, sym-lib-table, fp-lib-table and the
    .kicad_pcb made from the schematic), and return the root schematics."""
    board_module = _load("fc_board", "board.py")
    written = {}
    for name, (folder, build) in PROJECTS.items():
        target = Path(directory) / folder
        target.mkdir(parents=True, exist_ok=True)
        written[name] = build(libs).save(target / f"{name}.kicad_sch", project=True)
        (target / "sym-lib-table").write_text(SYM_LIB_TABLE, encoding="utf-8")
        (target / "fp-lib-table").write_text(FP_LIB_TABLE, encoding="utf-8")
        board_module.write_board(target, name)
    return written


def main() -> int:
    libs = SymbolLibraries(ROOT / "tests" / "fixtures" / "symbols", HERE / "symbols")
    for path in write_project(libs).values():
        print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
