"""The flight controller schematic, built with kigen.writer.

Every connection here traces to a document: MCU pins to the firmware that
drives them (``parts.AM32_G0_A``), part pins to datasheet pin tables, and
component values to ``calc.py``.  The tests verify the result with KiGen and
with kicad-cli.

Sheets:

* ``esc``: one ESC channel (STM32G051 running AM32, DRV8328C, six MOSFETs),
  placed four times.
* ``mcu``: the STM32H753 with its supplies, crystal, USB-C, microSD, SWD,
  status LEDs and battery voltage sense; the buses leave it as ports.
* ``power``: battery input (TVS, bulk capacitor, current shunt), the 5 V
  and 9 V bucks, the USB/5 V power mux, the 3.3 V buck and the sensors'
  3.3 V LDO.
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


def capacitor(sch: Schematic, microfarads: float, working_v: float, net_1: str, net_2: str, *, voltage=None):
    value = _uf(microfarads)
    voltage = voltage or calc.rated(working_v)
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


# -- power ----------------------------------------------------------------------

SENSOR_RAIL = "+3V3S"  # the LP5907's low-noise rail for the IMUs and barometer


def _buck(sch: Schematic, rail) -> None:
    """One LMR33630ADDA: TI SNVSAN3F figure 9-1 and table 9-2."""
    buck = calc.BUCK
    tag = rail.name.strip("+")
    u = sch.place(parts.PARTS["reg_5v"].lib_id, value=parts.PARTS["reg_5v"].mpn)
    # EN may connect directly to VIN (pin table); PG is not used.
    vin_max = calc.vin_range(rail)[3]
    sch.connect(rail.supply, u["VIN"], u["EN"])
    sch.connect("GND", u[1])
    sch.no_connect(u["PG"])
    capacitor(sch, buck["c_in_uf"], vin_max, rail.supply, "GND")
    capacitor(sch, buck["c_hf_nf"] / 1000, vin_max, rail.supply, "GND")
    sch.connect(f"SW_{tag}", u["SW"])
    sch.connect(f"BOOT_{tag}", u["BOOT"])
    capacitor(sch, buck["c_boot_nf"] / 1000, 5.0, f"BOOT_{tag}", f"SW_{tag}")
    sch.connect(f"VCC_{tag}", u["VCC"])
    capacitor(sch, buck["c_vcc_uf"], 5.0, f"VCC_{tag}", "GND")
    inductor = sch.place("Device:L", value=f"{rail.inductor_uh:g}u",
                         fields={"Isat_min": f"{buck['isc_max']:g}A", "Note": "part to be chosen (BOM)"})
    sch.connect(f"SW_{tag}", inductor[1])
    sch.connect(rail.name, inductor[2])
    sch.connect(f"FB_{tag}", u["FB"])
    resistor(sch, buck["rfbt"], rail.name, f"FB_{tag}")
    resistor(sch, rail.rfbb, f"FB_{tag}", "GND")
    value, count = buck["c_out_uf"]

    for _ in range(count):
        capacitor(sch, value, rail.vout, rail.name, "GND", voltage=calc.output_cap_rating(rail.vout))

    # The inductor is passive: tell ERC the rail is driven.
    sch.power_flag(rail.name)


def power(libs: SymbolLibraries) -> Schematic:
    sch = Schematic("power", libs, paper="A3", title="Power: battery input, current sense, 5 V / 9 V / 3.3 V")

    for net in ("GND", "+BATT", "+5V", "+9V", "+3V3", "VBUS", SENSOR_RAIL):
        sch.power_net(net)

    sch.port("CURRENT", "output")

    # Battery input.  The shunt is on the low side: the INA181's inputs
    # stand 26 V at most (SBOS793H 6.1), less than the TVS clamp, so it
    # sits in the return between the board's GND and the pack's negative
    # pad.  TVS and bulk capacitor are on the board side, where the ESCs'
    # ripple current flows without passing the shunt.
    battery = sch.place("Connector_Generic:Conn_01x02", "J1", "BATTERY")
    sch.connect("+BATT", battery[1])
    sch.connect("BAT_N", battery[2])
    sch.power_flag("+BATT")
    tvs = sch.place(parts.PARTS["tvs"].lib_id, value=parts.PARTS["tvs"].mpn)
    sch.connect("+BATT", tvs[4])  # IN: 4-6 stacked
    sch.connect("GND", tvs[1])  # GND: 1-3 and the pad stacked
    bulk = sch.place("Device:C_Polarized", value=_uf(calc.C_BULK_UF),
                     fields={"Voltage": f"{calc.C_BULK_V:g}V", "Note": "low-ESR electrolytic on the battery leads"})
    sch.connect("+BATT", bulk[1])
    sch.connect("GND", bulk[2])
    shunt = sch.place("Device:R_Shunt", value=_ohms(calc.R_SHUNT), fields={"Note": "part and Kelvin layout open"})
    # Discharge current returns from GND to BAT_N: GND is the positive end.
    sch.connect("GND", shunt[1])
    sch.connect("BAT_N", shunt[4])
    sch.connect("ISNS_P", shunt[2])
    sch.connect("ISNS_N", shunt[3])
    sch.power_flag("GND")

    # INA181A2, unidirectional: REF to GND (SBOS793H 7.4.2), 0.1 uF on VS.
    amp = sch.place(parts.PARTS["current_amp"].lib_id, value=parts.PARTS["current_amp"].mpn)
    sch.connect("ISNS_P", amp["+"])
    sch.connect("ISNS_N", amp["-"])
    sch.connect("GND", amp["GND"], amp["REF"])
    sch.connect("+3V3", amp["V+"])
    sch.connect("CURRENT", amp[1])
    capacitor(sch, 0.1, 3.3, "+3V3", "GND")

    for name in ("+5V_BUCK", "+9V"):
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
    capacitor(sch, calc.MUX["c_in_uf"], calc.USB_VBUS_MAX, "VBUS", "GND")
    capacitor(sch, calc.MUX["c_out_uf"], calc.USB_VBUS_MAX, "+5V", "GND")
    sch.power_flag("VBUS")  # the mux's VOUT drives +5V


    # LP5907MFX-3.3 from +5V: 1 uF in and out, EN to IN (SNVS798Q 6.3.1; stable with 1 uF ceramics).
    ldo = sch.place(parts.PARTS["ldo_sensors"].lib_id, value=parts.PARTS["ldo_sensors"].mpn)
    sch.connect("+5V", ldo["IN"], ldo["EN"])
    sch.connect("GND", ldo["GND"])
    sch.connect(SENSOR_RAIL, ldo["OUT"])
    capacitor(sch, 1.0, 5.0, "+5V", "GND")
    capacitor(sch, 1.0, 3.3, SENSOR_RAIL, "GND")

    sch.new_row()
    _buck(sch, calc.RAILS["+3V3"])
    return sch


# -- MCU ------------------------------------------------------------------------

# Port shape of each signal leaving the MCU sheet, seen from the sheet.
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

    for _ in range(h["vdd_pins"]):
        capacitor(sch, h["c_vdd_nf"] / 1000, 3.3, "+3V3", "GND")

    capacitor(sch, h["c_vdd_bulk_uf"], 3.3, "+3V3", "GND")

    for vcap in u.pins_named("VCAP"):
        sch.connect(f"VCAP{vcap.number}", vcap)
        capacitor(sch, h["c_vcap_uf"], 3.3, f"VCAP{vcap.number}", "GND")  # VCORE <= 1.4 V
        used.add(vcap.number)

    for value in h["c_vdda_uf"]:
        capacitor(sch, value, 3.3, "+3V3", "GND")

    sch.connect("NRST", u["NRST"])
    capacitor(sch, h["c_nrst_uf"], 3.3, "NRST", "GND")
    sch.connect("BOOT0", u["BOOT0"])
    resistor(sch, calc.R_BOOT0, "BOOT0", "GND")
    used |= {u["NRST"].number, u["BOOT0"].number}

    # Unused I/O: left open (no-connect flags).
    sch.no_connect(*[pin for pin in u.pins if pin.number not in used])

    # HSE crystal with its load capacitors (AN2867).
    sch.new_row()
    crystal = sch.place(parts.PARTS["hse"].lib_id, value="8MHz",
                        footprint="Crystal:Crystal_SMD_3225-4Pin_3.2x2.5mm",
                        fields={"Note": "CL to be confirmed (OPEN_ITEMS)"})
    sch.connect("HSE_IN", crystal[1])
    sch.connect("HSE_OUT", crystal[3])
    sch.connect("GND", crystal[2])
    load = calc.hse_load_cap_pf() * 1e-6
    capacitor(sch, load, 3.3, "HSE_IN", "GND")
    capacitor(sch, load, 3.3, "HSE_OUT", "GND")

    # SWD header.
    swd = sch.place("Connector_Generic:Conn_01x05", value="SWD")
    for index, net in enumerate(("+3V3", "SWDIO", "SWCLK", "NRST", "GND"), start=1):
        sch.connect(net, swd[index])

    # Status LEDs, sunk by the MCU.
    for colour in ("RED", "GREEN", "BLUE"):
        led = sch.place("Device:LED", value=colour.lower(), footprint="LED_SMD:LED_0603_1608Metric")
        sch.connect(f"LED_{colour}", led["K"])
        sch.connect(f"LED_{colour}_A", led["A"])
        resistor(sch, calc.R_LED, "+3V3", f"LED_{colour}_A")

    # Battery voltage: 100k/10k to PC0, filtered.
    resistor(sch, calc.R_VBAT_FC[0], "+BATT", "VBAT_SENSE")
    resistor(sch, calc.R_VBAT_FC[1], "VBAT_SENSE", "GND")
    capacitor(sch, 0.1, 3.3, "VBAT_SENSE", "GND")

    # USB-C, USB 2.0 sink.
    sch.new_row()
    usb = sch.place(parts.PARTS["usb"].lib_id, value="USB-C", footprint=None)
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
    sd = sch.place(parts.PARTS["sd"].lib_id, value="microSD", footprint=None)
    for net, pin in (("SD_D0", "DAT0"), ("SD_D1", "DAT1"), ("SD_D2", "DAT2"), ("SD_D3", "DAT3/CD"),
                     ("SD_CK", "CLK"), ("SD_CMD", "CMD")):
        sch.connect(net, sd[pin])
    sch.connect("+3V3", sd["VDD"])
    sch.connect("GND", sd["VSS"], sd["SHIELD"], sd["DET_A"])
    sch.connect("SD_DET", sd["DET_B"])

    for net in ("SD_CMD", "SD_D0", "SD_D1", "SD_D2", "SD_D3"):
        resistor(sch, calc.R_SD_PULLUP, "+3V3", net)

    resistor(sch, calc.R_SD_DETECT, "+3V3", "SD_DET")

    for value in calc.C_SD_UF:
        capacitor(sch, value, 3.3, "+3V3", "GND")

    return sch
