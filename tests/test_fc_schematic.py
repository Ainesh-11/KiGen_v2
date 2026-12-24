"""The flight controller schematic (designs/fc_h753_aio/schematic.py): every
firmware pin and datasheet connection checked on the saved files, and KiCad
reads the same nets with no ERC violation."""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
from pathlib import Path

import pytest

from kigen.connectivity import analyze_connectivity
from kigen.writer import Schematic, SymbolLibraries

ROOT = Path(__file__).resolve().parent.parent
DESIGN = ROOT / "designs" / "fc_h753_aio"
SYMBOLS = Path(__file__).parent / "fixtures" / "symbols"


def _footprint_table(folder: Path) -> None:
    """Give kicad-cli (which sees only ``folder``) the KiGen_FC footprints."""
    shutil.copytree(DESIGN / "footprints" / "KiGen_FC.pretty", folder / "KiGen_FC.pretty", dirs_exist_ok=True)
    (folder / "fp-lib-table").write_text(
        '(fp_lib_table\n  (version 7)\n  (lib (name "KiGen_FC")(type "KiCad")(uri "${KIPRJMOD}/KiGen_FC.pretty")'
        '(options "")(descr ""))\n)\n'
    )


def _load(name: str, file: str):
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, DESIGN / file)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)

    return sys.modules[name]


fc = _load("fc_parts", "parts.py")
calc = _load("fc_calc", "calc.py")
footprints = _load("fc_footprints", "footprints.py")
schematic = _load("fc_schematic", "schematic.py")


@pytest.fixture(scope="module")
def libs() -> SymbolLibraries:
    return SymbolLibraries(SYMBOLS, DESIGN / "symbols")


def _esc_bench(libs) -> Schematic:
    """Four ESC channels, their ports on one connector."""
    esc = schematic.esc_channel(libs)
    root = Schematic("esc_bench", libs, paper="A3")

    for net in ("GND", "+BATT", "+3V3"):
        root.power_net(net)

    j = root.place("Connector_Generic:Conn_01x08", "J10", "FC")
    blocks = [root.add_sheet(esc, f"esc{i}") for i in range(1, 5)]
    root.connect("+BATT", j[1])
    root.connect("GND", j[2])
    root.connect("+3V3", j[3])
    root.connect("ESC_TELEM", j[4], *(block["TELEM"] for block in blocks))
    root.connect("ESC_NSLEEP", j[5], *(block["NSLEEP"] for block in blocks))
    root.connect("ESC_NFAULT", j[6], *(block["NFAULT"] for block in blocks))
    schematic.resistor(root, 10e3, "+3V3", "ESC_NSLEEP")
    schematic.resistor(root, 10e3, "+3V3", "ESC_NFAULT")
    root.connect("DSHOT12", j[7], blocks[0]["DSHOT"], blocks[1]["DSHOT"])
    root.connect("DSHOT34", j[8], blocks[2]["DSHOT"], blocks[3]["DSHOT"])

    for net in ("+BATT", "GND", "+3V3"):
        root.power_flag(net)

    return root


@pytest.fixture(scope="module")
def bench(libs, tmp_path_factory):
    root = _esc_bench(libs)
    path = root.save(tmp_path_factory.mktemp("esc") / "esc_bench.kicad_sch")
    return root, path, analyze_connectivity(path)


def test_esc_bench_verifies(bench):
    root, _, _ = bench
    verification = root.verify()

    assert verification.ok, verification.problems()
    assert not verification.erc_warnings


def _nodes(result, name: str) -> set[tuple[str, str]]:
    net = result.net(name)

    if net is None:
        raise AssertionError(f"no net {name!r}")

    return set(net.nodes)


def _symbol(libs, lib_id):
    return libs.symbol(lib_id).model


def test_am32_pins_carry_their_signals(libs, bench):
    """Each AM32 G0_A pin is on the net of its job (first instance)."""
    _, _, result = bench
    mcu = _symbol(libs, fc.PARTS["esc_mcu"].lib_id)
    number = {}

    for pin in mcu.pins:
        for name in pin.name.split("/"):
            number[name] = pin.number

    expected = {
        "PA10": "INH_A", "PB1": "INL_A", "PA9": "INH_B", "PB0": "INL_B", "PA8": "INH_C", "PA7": "INL_C",
        "PB4": "DSHOT12", "PB6": "ESC_TELEM", "PB7": "BEMF_A", "PB3": "BEMF_B", "PA2": "BEMF_C",
        "PA3": "BEMF_N", "PA5": "ISENSE", "PA6": "VSENSE",
    }

    assert set(expected) == set(fc.AM32_G0_A)

    for gpio, net in expected.items():
        full = f"/{net}" if net.startswith(("DSHOT", "ESC_")) else f"/esc1/{net}"
        assert ("U1", number[gpio]) in _nodes(result, full), (gpio, full)


def test_six_pwm_lines_reach_the_matching_driver_inputs(libs, bench):
    _, _, result = bench
    drv = {pin.name: pin.number for pin in _symbol(libs, fc.PARTS["gate_driver"].lib_id).pins}

    for phase in "ABC":
        assert ("U2", drv[f"INH{phase}"]) in _nodes(result, f"/esc1/INH_{phase}")
        assert ("U2", drv[f"INL{phase}"]) in _nodes(result, f"/esc1/INL_{phase}")


def _values(root: Schematic, sheet: str = "/esc1/") -> dict[str, str]:
    """Reference -> value of the parts in one sheet instance (references
    are renumbered across the hierarchy)."""
    for design, instance in root._hierarchy():
        if instance.human == sheet:
            return {instance.references[id(part)]: part.value for part in design.parts}

    raise AssertionError(f"no sheet {sheet}")


def _passives_between(result, values, a: str, b: str) -> list[str]:
    """Values of two-pin parts with one pin on each net."""
    on_a = {ref for ref, _ in _nodes(result, a)}
    on_b = {ref for ref, _ in _nodes(result, b)}
    return sorted(values[ref] for ref in on_a & on_b if ref in values and ref[0] in "RC")


def test_driver_support_components(bench):
    root, _, result = bench
    values = _values(root)

    def between(a, b):
        return _passives_between(result, values, a, b)

    assert between("+BATT", "GND").count("10u") == 1 + 3 * calc.BRIDGE_CAPS_PER_PHASE  # PVDD bulk + the bridges
    assert between("+BATT", "GND").count("100n") == 1
    assert between("/esc1/CPH", "/esc1/CPL") == ["470n"]
    assert between("/esc1/GVDD", "GND") == ["10u"]
    assert sorted(between("/esc1/VDD_ESC", "GND")) == ["100n", "1u", "4.7u"]
    assert between("/esc1/NRST", "GND") == ["100n"]

    for phase in "ABC":
        assert between(f"/esc1/BST_{phase}", f"/esc1/PHASE_{phase}") == ["1u"]
        assert between(f"/esc1/GH_{phase}", f"/esc1/GATE_H{phase}") == ["3.3"]
        assert between(f"/esc1/GL_{phase}", f"/esc1/GATE_L{phase}") == ["3.3"]
        assert between(f"/esc1/PHASE_{phase}", f"/esc1/BEMF_{phase}") == ["10k"]
        assert between(f"/esc1/BEMF_{phase}", "GND") == ["1k"]
        assert between(f"/esc1/PHASE_{phase}", "/esc1/BEMF_N") == ["10k"]

    assert between("/esc1/BEMF_N", "GND") == ["330"]
    assert between("+BATT", "/esc1/VSENSE") == ["200k"]
    assert between("/esc1/VSENSE", "GND") == ["10k"]
    assert between("/esc1/ISENSE", "GND") == ["10k"]


def test_half_bridges(libs, bench):
    _, _, result = bench
    drv = {pin.name: pin.number for pin in _symbol(libs, fc.PARTS["gate_driver"].lib_id).pins}

    for phase in "ABC":
        node = _nodes(result, f"/esc1/PHASE_{phase}")
        fets = {ref for ref, _ in node if ref.startswith("Q")}

        assert ("U2", drv[f"SH{phase}"]) in node
        assert len(fets) == 2
        # One FET's source (1, with 2 and 3 stacked) and the other's drain
        # (5, with 6-8) on the phase node.
        assert sorted(pin for ref, pin in node if ref in fets) == ["1", "2", "3", "5", "6", "7", "8"]

    # The DRV8328's ground, thermal pad, LSS and DRVOFF all on GND.
    gnd = _nodes(result, "GND")
    assert {("U2", "28"), ("U2", "29"), ("U2", drv["LSS"]), ("U2", drv["DRVOFF"])} <= gnd


def test_each_channel_has_its_own_local_nets(bench):
    _, _, result = bench

    for net in ("VDD_ESC", "PHASE_A", "BEMF_N", "GVDD"):
        nets = [result.net(f"/esc{i}/{net}") for i in range(1, 5)]
        assert len({frozenset(n.nodes) for n in nets}) == 4

    # Shared: the wired-OR telemetry and fault lines reach all four.
    assert len([ref for ref, _ in _nodes(result, "/ESC_TELEM") if ref.startswith("U")]) == 4
    assert len([ref for ref, _ in _nodes(result, "/ESC_NFAULT") if ref.startswith("U")]) == 4


def test_unused_esc_mcu_pins_are_marked(libs):
    esc = schematic.esc_channel(libs)
    mcu = next(part for part in esc.parts if part.reference == "U1")
    marked = {pin.library_pin.name for pin in esc.no_connects if pin.part is mcu}

    assert marked == set(schematic.ESC_MCU_UNUSED)


def test_schematic_is_deterministic(libs, tmp_path):
    first = _esc_bench(libs).save(tmp_path / "a" / "esc_bench.kicad_sch")
    second = _esc_bench(libs).save(tmp_path / "b" / "esc_bench.kicad_sch")

    for name in ("esc_bench.kicad_sch", "esc.kicad_sch"):
        assert (first.parent / name).read_bytes() == (second.parent / name).read_bytes()


@pytest.mark.kicad
def test_kicad_agrees_on_the_esc_channels(libs, tmp_path):
    from kigen.kicad_cli import run_erc_json
    from test_writer import _kicad_cli

    cli = _kicad_cli()
    root = _esc_bench(libs)
    path = root.save(tmp_path / "esc_bench.kicad_sch", project=True)
    libraries = {name: SYMBOLS / f"{name}.kicad_sym"
                 for name in ("Device", "power", "Connector", "Connector_Generic", "MCU_ST_STM32G0")}
    libraries["KiGen_FC"] = DESIGN / "symbols" / "KiGen_FC.kicad_sym"

    for name, file in libraries.items():
        shutil.copy(file, tmp_path / f"{name}.kicad_sym")

    _footprint_table(tmp_path)
    (tmp_path / "sym-lib-table").write_text(
        "(sym_lib_table\n  (version 7)\n"
        + "".join(
            f'  (lib (name "{name}")(type "KiCad")(uri "${{KIPRJMOD}}/{name}.kicad_sym")(options "")(descr ""))\n'
            for name in libraries
        )
        + ")\n"
    )
    verification = root.verify(kicad=True, cli=cli)
    assert verification.kicad_checked and verification.ok, verification.problems()

    report = json.loads(run_erc_json(path, tmp_path / "erc.json", cli=cli).read_text())
    violations = [(sheet["path"], v["type"]) for sheet in report["sheets"] for v in sheet["violations"] if not v.get("excluded")]

    assert [sheet["path"] for sheet in report["sheets"]] == ["/", "/esc1/", "/esc2/", "/esc3/", "/esc4/"]
    assert violations == []


# -- power sheet ----------------------------------------------------------------


def _power_bench(libs) -> Schematic:
    """The FC board's power sheet and the ESC board's battery sheet, joined
    as the stack joins them."""
    root = Schematic("power_bench", libs)
    root.power_net("GND")
    j = root.place("Connector_Generic:Conn_01x02", "J10", "ADC")
    root.add_sheet(schematic.power(libs), "power")
    battery = root.add_sheet(schematic.battery(libs), "battery")
    root.connect("CURRENT", j[1], battery["CURRENT"])
    root.connect("GND", j[2])
    return root


@pytest.fixture(scope="module")
def power_bench(libs, tmp_path_factory):
    root = _power_bench(libs)
    path = root.save(tmp_path_factory.mktemp("power") / "power_bench.kicad_sch")
    return root, analyze_connectivity(path)


def test_power_bench_verifies(power_bench):
    root, _ = power_bench
    verification = root.verify()

    assert verification.ok, verification.problems()
    assert not verification.erc_warnings
    assert not verification.implicit_connections


def _parts_of(root: Schematic, sheet: str) -> dict[str, object]:
    for design, instance in root._hierarchy():
        if instance.human == sheet:
            return {instance.references[id(part)]: part for part in design.parts}

    raise AssertionError(f"no sheet {sheet}")


def _net(name: str) -> str:
    """Power nets are global; the rest are local to the power sheet."""
    return name if name in ("GND", "+BATT", "+5V", "+9V", "+3V3", "VBUS") else f"/power/{name}"


@pytest.mark.parametrize("name", sorted(calc.RAILS))
def test_buck_connections(power_bench, name):
    root, result = power_bench
    spec = calc.RAILS[name]
    rail, supply = _net(name), _net(spec.supply)
    tag = name.strip("+")
    parts_by_ref = _parts_of(root, "/power/")
    values = {ref: part.value for ref, part in parts_by_ref.items()}

    def between(a, b):
        return _passives_between(result, values, a, b)

    regulator = {ref for ref, _ in _nodes(result, f"/power/FB_{tag}") if ref.startswith("U")}
    assert len(regulator) == 1
    (u,) = regulator
    # Pin numbers of the LMR33630ADDA symbol: 2 VIN, 3 EN, 5 FB, 6 VCC, 7 BOOT, 8 SW.
    assert {(u, "2"), (u, "3")} <= _nodes(result, supply)
    assert {"10u", "220n"} <= set(between(supply, "GND"))
    assert (u, "8") in _nodes(result, f"/power/SW_{tag}")
    assert (u, "7") in _nodes(result, f"/power/BOOT_{tag}")
    assert (u, "6") in _nodes(result, f"/power/VCC_{tag}")
    assert between(f"/power/BOOT_{tag}", f"/power/SW_{tag}") == ["100n"]
    assert between(f"/power/VCC_{tag}", "GND") == ["1u"]
    assert between(rail, f"/power/FB_{tag}") == ["100k"]
    assert between(f"/power/FB_{tag}", "GND") == [schematic._ohms(spec.rfbb)]

    inductors = [ref for ref, _ in _nodes(result, f"/power/SW_{tag}") if ref.startswith("L")]
    assert len(inductors) == 1 and (inductors[0], "2") in _nodes(result, rail)
    assert values[inductors[0]] == f"{spec.inductor_uh:g}u"
    chosen = fc.PARTS[f"inductor_{spec.inductor_uh:g}u"]
    assert parts_by_ref[inductors[0]].fields["MPN"] == chosen.mpn
    assert parts_by_ref[inductors[0]].footprint == chosen.footprint

    outputs = [ref for ref, _ in _nodes(result, rail) if ref.startswith("C") and ref in values
               and (ref, "2") in _nodes(result, "GND") and values[ref] == "22u"]
    assert len(outputs) == 4
    assert {parts_by_ref[ref].fields["Voltage"] for ref in outputs} == {f"{calc.output_cap_rating(spec.vout):g}V"}


def test_battery_input_and_current_sense(power_bench):
    root, result = power_bench
    battery = _parts_of(root, "/battery/")
    values = {ref: part.value for ref, part in {**_parts_of(root, "/power/"), **battery}.items()}

    def between(a, b):
        return _passives_between(result, values, a, b)

    # Shunt: current terminals GND (1) and BAT_N (4), sense 2 at the GND end.
    shunt = next(ref for ref, value in values.items() if value == schematic._ohms(calc.R_SHUNT))
    part = battery[shunt]
    assert part.fields["MPN"] == fc.PARTS["shunt"].mpn
    assert (shunt, "1") in _nodes(result, "GND") and (shunt, "4") in _nodes(result, "/battery/BAT_N")
    assert (shunt, "2") in _nodes(result, "/battery/ISNS_P") and (shunt, "3") in _nodes(result, "/battery/ISNS_N")

    # INA181: + on the GND end, so discharge reads positive; REF grounded.
    amp = next(ref for ref, value in values.items() if value.startswith("INA181"))
    assert (amp, "3") in _nodes(result, "/battery/ISNS_P") and (amp, "4") in _nodes(result, "/battery/ISNS_N")
    assert {(amp, "2"), (amp, "5")} <= _nodes(result, "GND")
    assert (amp, "1") in _nodes(result, "/CURRENT")

    # TVS and bulk capacitor across the board's supply, not the shunt.
    tvs = next(ref for ref, value in values.items() if value.startswith("TVS2700"))
    assert (tvs, "4") in _nodes(result, "+BATT") and (tvs, "1") in _nodes(result, "GND")
    # The bulk capacitor is on its leads, off the PCB: in the BOM, out of
    # the netlist (KiCad leaves off-board symbols out).
    bulk = next(ref for ref, part in battery.items() if part.value == "1000u")
    assert battery[bulk].fields["MPN"] == fc.PARTS["bulk_cap"].mpn
    assert not battery[bulk].on_board and battery[bulk].in_bom
    assert "1000u" not in between("+BATT", "GND")

    # The power mux: buck on VIN1 (priority, MODE to VIN1), VBUS on VIN2.
    mux = next(ref for ref, value in values.items() if value.startswith("TPS2116"))
    assert {(mux, "3"), (mux, "5")} <= _nodes(result, "/power/+5V_BUCK")
    assert (mux, "6") in _nodes(result, "VBUS") and (mux, "2") in _nodes(result, "+5V")
    assert (mux, "4") in _nodes(result, "/power/PR1")
    assert between("/power/+5V_BUCK", "/power/PR1") == ["100k"]
    assert between("/power/PR1", "GND") == ["30.1k"]
    assert "100u" in between("+5V", "GND") and "1u" in between("VBUS", "GND")

    # The sensor LDO from +5V.
    ldo = next(ref for ref, value in values.items() if value.startswith("LP5907"))
    assert {(ldo, "1"), (ldo, "3")} <= _nodes(result, "+5V")
    assert (ldo, "5") in _nodes(result, schematic.SENSOR_RAIL)


@pytest.mark.kicad
def test_kicad_agrees_on_the_power_sheet(libs, tmp_path):
    from kigen.kicad_cli import run_erc_json
    from test_writer import _kicad_cli

    cli = _kicad_cli()
    root = _power_bench(libs)
    path = root.save(tmp_path / "power_bench.kicad_sch", project=True)
    libraries = ("Device", "power", "Connector_Generic", "Power_Protection", "Power_Management",
                 "Amplifier_Current", "Regulator_Switching", "Regulator_Linear")

    for name in libraries:
        shutil.copy(SYMBOLS / f"{name}.kicad_sym", tmp_path / f"{name}.kicad_sym")

    _footprint_table(tmp_path)
    (tmp_path / "sym-lib-table").write_text(
        "(sym_lib_table\n  (version 7)\n"
        + "".join(
            f'  (lib (name "{name}")(type "KiCad")(uri "${{KIPRJMOD}}/{name}.kicad_sym")(options "")(descr ""))\n'
            for name in libraries
        )
        + ")\n"
    )
    verification = root.verify(kicad=True, cli=cli)
    assert verification.kicad_checked and verification.ok, verification.problems()

    report = json.loads(run_erc_json(path, tmp_path / "erc.json", cli=cli).read_text())
    assert [v["type"] for sheet in report["sheets"] for v in sheet["violations"] if not v.get("excluded")] == []


# -- MCU sheet ------------------------------------------------------------------

MCU_SUPPLIES = ("GND", "+3V3", "+BATT", "VBUS")


def _mcu_bench(libs) -> Schematic:
    root = Schematic("mcu_bench", libs)
    supply = root.place("Connector_Generic:Conn_01x04", "J20", "SUPPLY")

    for index, net in enumerate(MCU_SUPPLIES, start=1):
        root.power_net(net)
        root.connect(net, supply[index])
        root.power_flag(net)

    block = root.add_sheet(schematic.mcu(libs), "mcu")
    nets = list(schematic.MCU_PORTS)

    for start in range(0, len(nets), 8):
        chunk = nets[start:start + 8]
        header = root.place(f"Connector_Generic:Conn_01x0{len(chunk)}", f"J{30 + start // 8}", "BUS")

        for index, net in enumerate(chunk, start=1):
            root.connect(net, header[index], block[net])

    return root


@pytest.fixture(scope="module")
def mcu_bench(libs, tmp_path_factory):
    root = _mcu_bench(libs)
    path = root.save(tmp_path_factory.mktemp("mcu") / "mcu_bench.kicad_sch")
    return root, analyze_connectivity(path)


def _mcu_net(signal: str) -> str:
    return f"/{signal}" if signal in schematic.MCU_PORTS else f"/mcu/{signal}"


def test_mcu_bench_verifies(mcu_bench):
    root, _ = mcu_bench
    verification = root.verify()

    assert verification.ok, verification.problems()
    assert not verification.erc_warnings
    assert not verification.implicit_connections


def test_every_assigned_h753_pin_is_on_its_net(mcu_bench):
    _, result = mcu_bench

    for signal, (number, _, _) in fc.H753_PINS.items():
        assert ("U1", number) in _nodes(result, _mcu_net(signal)), signal


def test_h753_supplies_and_decoupling(mcu_bench):
    root, result = mcu_bench
    values = {ref: part.value for ref, part in _parts_of(root, "/mcu/").items()}

    def between(a, b):
        return _passives_between(result, values, a, b)

    # VDD 11, 27, 50, 75, 100; VBAT 6; VDDA 21; VREF+ 20.
    assert {("U1", n) for n in ("6", "11", "20", "21", "27", "50", "75", "100")} <= _nodes(result, "+3V3")
    assert {("U1", n) for n in ("10", "19")} <= _nodes(result, "GND")
    decoupling = between("+3V3", "GND")
    assert decoupling.count("100n") >= 5 + 1 + 1  # VDD pins, VDDA/VREF+, SD card
    assert {"4.7u", "1u"} <= set(decoupling)

    for vcap in ("48", "73"):
        assert ("U1", vcap) in _nodes(result, f"/mcu/VCAP{vcap}")
        assert between(f"/mcu/VCAP{vcap}", "GND") == ["2.2u"]

    assert between("/mcu/NRST", "GND") == ["100n"]
    assert between("/mcu/BOOT0", "GND") == ["10k"]
    assert between("/mcu/HSE_IN", "GND") == ["10p"] and between("/mcu/HSE_OUT", "GND") == ["10p"]
    crystal = next(ref for ref, _ in _nodes(result, "/mcu/HSE_IN") if ref.startswith("Y"))
    assert (crystal, "3") in _nodes(result, "/mcu/HSE_OUT") and (crystal, "2") in _nodes(result, "GND")


def test_usb_and_sd(mcu_bench):
    root, result = mcu_bench
    values = {ref: part.value for ref, part in _parts_of(root, "/mcu/").items()}

    def between(a, b):
        return _passives_between(result, values, a, b)

    assert between("/mcu/CC1", "GND") == ["5.1k"] and between("/mcu/CC2", "GND") == ["5.1k"]
    assert between("VBUS", "/mcu/USB_VBUS") == ["20k"] and between("/mcu/USB_VBUS", "GND") == ["33k"]
    usb = next(ref for ref, value in values.items() if value == "USB-C")
    assert {(usb, "A6"), (usb, "B6")} <= _nodes(result, "/mcu/USB_DP")
    assert {(usb, "A7"), (usb, "B7")} <= _nodes(result, "/mcu/USB_DM")

    for net in ("SD_CMD", "SD_D0", "SD_D1", "SD_D2", "SD_D3"):
        assert between("+3V3", f"/mcu/{net}") == ["47k"], net

    assert between("+BATT", "/mcu/VBAT_SENSE") == ["100k"]
    assert sorted(between("/mcu/VBAT_SENSE", "GND")) == ["100n", "10k"]


def test_unused_h753_pins_are_marked(mcu_bench):
    root, _ = mcu_bench
    design = next(design for design, instance in root._hierarchy() if instance.human == "/mcu/")
    u = next(part for part in design.parts if part.value == fc.PARTS["mcu"].mpn)
    marked = {pin.number for pin in design.no_connects if pin.part is u}
    assigned = {number for number, _, _ in fc.H753_PINS.values()}

    assert not marked & assigned
    assert {"1", "22", "77", "90"} <= marked  # PE2, PA0, PA15, PB4


@pytest.mark.kicad
def test_kicad_agrees_on_the_mcu_sheet(libs, tmp_path):
    from kigen.kicad_cli import run_erc_json
    from test_writer import _kicad_cli

    cli = _kicad_cli()
    root = _mcu_bench(libs)
    path = root.save(tmp_path / "mcu_bench.kicad_sch", project=True)
    libraries = ("Device", "power", "Connector_Generic", "Connector", "Power_Protection", "MCU_ST_STM32H7")

    for name in libraries:
        shutil.copy(SYMBOLS / f"{name}.kicad_sym", tmp_path / f"{name}.kicad_sym")

    _footprint_table(tmp_path)
    (tmp_path / "sym-lib-table").write_text(
        "(sym_lib_table\n  (version 7)\n"
        + "".join(
            f'  (lib (name "{name}")(type "KiCad")(uri "${{KIPRJMOD}}/{name}.kicad_sym")(options "")(descr ""))\n'
            for name in libraries
        )
        + ")\n"
    )
    verification = root.verify(kicad=True, cli=cli)
    assert verification.kicad_checked and verification.ok, verification.problems()

    report = json.loads(run_erc_json(path, tmp_path / "erc.json", cli=cli).read_text())
    assert [v["type"] for sheet in report["sheets"] for v in sheet["violations"] if not v.get("excluded")] == []


# -- sensors sheet --------------------------------------------------------------


def _sensors_bench(libs) -> Schematic:
    root = Schematic("sensors_bench", libs)
    supply = root.place("Connector_Generic:Conn_01x02", "J20", "SUPPLY")

    for index, net in enumerate(("GND", schematic.SENSOR_RAIL), start=1):
        root.power_net(net)
        root.connect(net, supply[index])
        root.power_flag(net)

    block = root.add_sheet(schematic.sensors(libs), "sensors")
    nets = list(schematic.SENSOR_PORTS)

    for start in range(0, len(nets), 5):
        chunk = nets[start:start + 5]
        header = root.place(f"Connector_Generic:Conn_01x0{len(chunk)}", f"J{30 + start // 5}", "BUS")

        for index, net in enumerate(chunk, start=1):
            root.connect(net, header[index], block[net])

    return root


@pytest.fixture(scope="module")
def sensors_bench(libs, tmp_path_factory):
    root = _sensors_bench(libs)
    path = root.save(tmp_path_factory.mktemp("sensors") / "sensors_bench.kicad_sch")
    return root, analyze_connectivity(path)


def test_sensors_bench_verifies(sensors_bench):
    root, _ = sensors_bench
    verification = root.verify()

    assert verification.ok, verification.problems()
    assert not verification.erc_warnings
    # Exactly the three datasheet connections KiCad flags, each with its reason.
    assert len(verification.erc_allowed) == 3
    assert all("KiGen: " in line for line in verification.erc_allowed)


def test_sensor_ports_match_the_mcu(sensors_bench):
    """Every sensor port is an MCU port, in the opposite direction."""
    opposite = {"input": "output", "output": "input", "bidirectional": "bidirectional"}

    for net, shape in schematic.SENSOR_PORTS.items():
        assert schematic.MCU_PORTS[net] == opposite[shape], net


def test_icm42688p_spi_wiring(sensors_bench):
    """DS-000347 rev 1.8 table 10 and figure 7 (pin numbers)."""
    root, result = sensors_bench
    values = {ref: part.value for ref, part in _parts_of(root, "/sensors/").items()}
    icm = next(ref for ref, value in values.items() if value == fc.PARTS["imu1"].mpn)
    pins = {"/IMU1_MISO": "1", "/IMU1_INT": "4", "/IMU1_CS": "12", "/IMU1_SCK": "13", "/IMU1_MOSI": "14"}

    for net, number in pins.items():
        assert (icm, number) in _nodes(result, net), net

    assert {(icm, n) for n in ("5", "8")} <= _nodes(result, schematic.SENSOR_RAIL)
    assert {(icm, n) for n in ("2", "3", "6", "7", "9", "10", "11")} <= _nodes(result, "GND")
    assert sorted(_passives_between(result, values, schematic.SENSOR_RAIL, "GND")).count("10n") == 1


def test_bmi088_spi_wiring(sensors_bench):
    """BST-BMI088-DS001 table 14 and figure 8."""
    root, result = sensors_bench
    values = {ref: part.value for ref, part in _parts_of(root, "/sensors/").items()}
    bmi = next(ref for ref, value in values.items() if value == fc.PARTS["imu2"].mpn)
    pins = {"/IMU2_SCK": {"8"}, "/IMU2_MOSI": {"9"}, "/IMU2_MISO": {"10", "15"}, "/IMU2_CS_ACC": {"14"},
            "/IMU2_CS_GYR": {"5"}, "/IMU2_INT_ACC": {"16"}, "/IMU2_INT_GYR": {"12"}}

    for net, numbers in pins.items():
        assert {(bmi, n) for n in numbers} <= _nodes(result, net), net

    assert {(bmi, n) for n in ("3", "11")} <= _nodes(result, schematic.SENSOR_RAIL)
    assert {(bmi, n) for n in ("2", "4", "6", "7")} <= _nodes(result, "GND")  # PS low: SPI


def test_bmp390_i2c_wiring(sensors_bench):
    """BST-BMP390-DS002-07 figure 25: CSB high selects I2C, SDO low is 0x76."""
    root, result = sensors_bench
    values = {ref: part.value for ref, part in _parts_of(root, "/sensors/").items()}
    bmp = next(ref for ref, value in values.items() if value == fc.PARTS["baro"].mpn)

    assert (bmp, "2") in _nodes(result, "/BARO_SCL") and (bmp, "4") in _nodes(result, "/BARO_SDA")
    assert {(bmp, n) for n in ("1", "6", "10")} <= _nodes(result, schematic.SENSOR_RAIL)
    assert {(bmp, n) for n in ("3", "5", "8", "9")} <= _nodes(result, "GND")
    assert calc.BMP390_ADDRESS == 0x76

    for net in ("/BARO_SCL", "/BARO_SDA"):
        assert _passives_between(result, values, schematic.SENSOR_RAIL, net) == ["4.7k"]


@pytest.mark.kicad
def test_kicad_agrees_on_the_sensors_sheet(libs, tmp_path):
    from kigen.kicad_cli import run_erc_json
    from test_writer import _kicad_cli

    cli = _kicad_cli()
    root = _sensors_bench(libs)
    path = root.save(tmp_path / "sensors_bench.kicad_sch", project=True)
    libraries = {name: SYMBOLS for name in ("Device", "power", "Connector_Generic", "Sensor_Motion")}
    libraries["KiGen_FC"] = DESIGN / "symbols"

    for name, folder in libraries.items():
        shutil.copy(folder / f"{name}.kicad_sym", tmp_path / f"{name}.kicad_sym")

    _footprint_table(tmp_path)
    (tmp_path / "sym-lib-table").write_text(
        "(sym_lib_table\n  (version 7)\n"
        + "".join(
            f'  (lib (name "{name}")(type "KiCad")(uri "${{KIPRJMOD}}/{name}.kicad_sym")(options "")(descr ""))\n'
            for name in libraries
        )
        + ")\n"
    )
    verification = root.verify(kicad=True, cli=cli)
    assert verification.kicad_checked and verification.ok, verification.problems()

    report = json.loads(run_erc_json(path, tmp_path / "erc.json", cli=cli).read_text())
    violations = [v for sheet in report["sheets"] for v in sheet["violations"]]
    assert [v["type"] for v in violations if not v.get("excluded")] == []
    # KiCad excludes exactly the allowances KiGen recorded.
    assert sorted(v["comment"] for v in violations if v.get("excluded")) == sorted(
        line.rsplit("[", 1)[1].rstrip("]") for line in verification.erc_allowed
    )


# -- CAN and connectors sheet ----------------------------------------------------------


def _io_bench(libs) -> Schematic:
    root = Schematic("io_bench", libs)
    supply = root.place("Connector_Generic:Conn_01x04", "J20", "SUPPLY")

    for index, net in enumerate(("GND", "+3V3", "+5V", "+9V"), start=1):
        root.power_net(net)
        root.connect(net, supply[index])
        root.power_flag(net)

    block = root.add_sheet(schematic.io(libs), "io")
    nets = list(schematic.IO_PORTS)

    for start in range(0, len(nets), 4):
        chunk = nets[start:start + 4]
        header = root.place(f"Connector_Generic:Conn_01x0{len(chunk)}", f"J{30 + start // 4}", "BUS")

        for index, net in enumerate(chunk, start=1):
            root.connect(net, header[index], block[net])

    return root


@pytest.fixture(scope="module")
def io_bench(libs, tmp_path_factory):
    root = _io_bench(libs)
    path = root.save(tmp_path_factory.mktemp("io") / "io_bench.kicad_sch")
    return root, analyze_connectivity(path)


def test_io_bench_verifies(io_bench):
    root, _ = io_bench
    verification = root.verify()

    assert verification.ok, verification.problems()
    assert not verification.erc_warnings and not verification.erc_allowed


def test_io_ports_match_the_mcu():
    opposite = {"input": "output", "output": "input", "bidirectional": "bidirectional"}

    for net, shape in schematic.IO_PORTS.items():
        assert schematic.MCU_PORTS[net] == opposite[shape], net


def test_tcan334_wiring(io_bench):
    """SLLSEQ7F table 4-1 and figure 7-1: SHDN low (normal), STB from the MCU."""
    root, result = io_bench
    values = {ref: part.value for ref, part in _parts_of(root, "/io/").items()}
    can = next(ref for ref, value in values.items() if value == fc.PARTS["can"].mpn)
    pins = {"/CAN_TX": "1", "/CAN_RX": "4", "/CAN_STB": "8", "/io/CANH": "7", "/io/CANL": "6", "+3V3": "3"}

    for net, number in pins.items():
        assert (can, number) in _nodes(result, net), net

    assert {(can, "2"), (can, "5")} <= _nodes(result, "GND")
    assert "100n" in _passives_between(result, values, "+3V3", "GND")


def test_can_split_termination(io_bench):
    """SLLSEQ7F 7.2.2: two RTERM/2 halves, the centre to GND through a capacitor."""
    root, result = io_bench
    values = {ref: part.value for ref, part in _parts_of(root, "/io/").items()}

    assert _passives_between(result, values, "/io/CANH", "/io/CAN_SPLIT") == ["60.4"]
    assert _passives_between(result, values, "/io/CAN_SPLIT", "/io/CANL") == ["60.4"]
    assert _passives_between(result, values, "/io/CAN_SPLIT", "GND") == ["4.7n"]
    assert 118 <= 2 * calc.R_CAN_HALF <= 122   # ISO 11898 120 ohm


def test_external_i2c_pullups_meet_fast_mode():
    """UM10204: 3 mA at 0.4 V sets the minimum; 300 ns rise leaves room for the cable."""
    assert calc.R_I2C_EXT >= calc.i2c_min_pullup_ohm(3.3)
    assert calc.i2c_max_bus_pf(calc.R_I2C_EXT) >= 150


def test_connectors_are_jst_gh_parts(io_bench):
    """Each connector names the JST part its footprint is drawn for, and the
    supply pin stays within one GH contact's 1 A rating at the 9 V buck's
    output (9 W)."""
    root, _ = io_bench
    by_value = {part.value: part for part in _parts_of(root, "/io/").values()}

    count = {4: 0, 6: 0}

    for name, nets in fc.CONNECTORS.items():
        part, chosen = by_value[name], fc.PARTS[f"jst_gh_{len(nets)}"]
        assert part.fields["MPN"] == chosen.mpn == f"SM{len(nets):02d}B-GHS-TB"
        assert part.footprint == chosen.footprint and f"JST_GH_{chosen.mpn}_" in part.footprint
        count[len(nets)] += 1

    assert count == {4: fc.PARTS["jst_gh_4"].quantity, 6: fc.PARTS["jst_gh_6"].quantity}
    assert fc.PARTS["jst_gh_4"].ratings["contact_a"] == 1.0


def test_connectors_follow_the_pixhawk_order(io_bench):
    """Each JST-GH connector: supply first, GND last, pins as parts.CONNECTORS."""
    root, result = io_bench
    parts_by_value = {part.value: ref for ref, part in _parts_of(root, "/io/").items()}

    for name, nets in fc.CONNECTORS.items():
        ref = parts_by_value[name]
        assert nets[0] in {"+5V", "+9V"} and nets[-1] == "GND"

        for number, net in enumerate(nets, start=1):
            key = net if net.startswith("+") or net == "GND" else (
                f"/{net}" if net in schematic.IO_PORTS else f"/io/{net}")
            assert (ref, str(number)) in _nodes(result, key), (name, number, net)


@pytest.mark.kicad
def test_kicad_agrees_on_the_io_sheet(libs, tmp_path):
    from kigen.kicad_cli import run_erc_json
    from test_writer import _kicad_cli

    cli = _kicad_cli()
    root = _io_bench(libs)
    path = root.save(tmp_path / "io_bench.kicad_sch", project=True)

    for name in ("Device", "power", "Connector_Generic", "Interface_CAN_LIN"):
        shutil.copy(SYMBOLS / f"{name}.kicad_sym", tmp_path / f"{name}.kicad_sym")

    _footprint_table(tmp_path)
    (tmp_path / "sym-lib-table").write_text(
        "(sym_lib_table\n  (version 7)\n"
        + "".join(
            f'  (lib (name "{name}")(type "KiCad")(uri "${{KIPRJMOD}}/{name}.kicad_sym")(options "")(descr ""))\n'
            for name in ("Device", "power", "Connector_Generic", "Interface_CAN_LIN")
        )
        + ")\n"
    )
    verification = root.verify(kicad=True, cli=cli)
    assert verification.kicad_checked and verification.ok, verification.problems()

    report = json.loads(run_erc_json(path, tmp_path / "erc.json", cli=cli).read_text())
    assert [(v["type"], v["description"]) for sheet in report["sheets"] for v in sheet["violations"]] == []


# -- root sheet: the whole board ---------------------------------------------------------


@pytest.fixture(scope="module")
def board(libs, tmp_path_factory):
    root = schematic.root(libs)
    path = root.save(tmp_path_factory.mktemp("board") / "fc_h753_aio.kicad_sch")
    return root, analyze_connectivity(path)


def test_board_verifies(board):
    root, _ = board
    verification = root.verify()

    assert verification.ok, verification.problems()
    assert not verification.erc_warnings
    # Only the sensors sheet's three datasheet connections.
    assert len(verification.erc_allowed) == 3


def test_every_mcu_port_has_one_partner_sheet():
    """Each MCU port goes to exactly one sheet, the four ESC lines to the
    channels (DSHOTn one each, the shared lines to all four)."""
    partners = {net: [] for net in schematic.MCU_PORTS}

    for name, ports in (("sensors", schematic.SENSOR_PORTS), ("io", schematic.IO_PORTS),
                        ("power", {"CURRENT": "output"})):
        for net in ports:
            partners[net].append(name)

    for net in ("ESC_TELEM", "ESC_NSLEEP", "ESC_NFAULT") + tuple(f"DSHOT{i}" for i in range(1, 5)):
        partners[net].append("esc")

    assert {net: len(names) for net, names in partners.items() if len(names) != 1} == {}


def test_dshot_n_drives_esc_n(board):
    """DShot output n (TIM1 CHn) reaches the AM32 input (PB4) of channel n only."""
    root, result = board
    h753 = next(ref for ref, part in _parts_of(root, "/mcu/").items() if part.value == fc.PARTS["mcu"].mpn)

    for index in range(1, calc.ESC_COUNT + 1):
        nodes = _nodes(result, f"/DSHOT{index}")
        number = fc.H753_PINS[f"DSHOT{index}"][0]
        assert (h753, number) in nodes

        for other in range(1, calc.ESC_COUNT + 1):
            g051 = next(ref for ref, part in _parts_of(root, f"/esc{other}/").items()
                        if part.value == fc.PARTS["esc_mcu"].mpn)
            assert any(ref == g051 for ref, _ in nodes) == (other == index), (index, other)


def test_shared_esc_lines_join_all_four_and_are_pulled_up(board):
    root, result = board
    values = {ref: part.value for ref, part in _parts_of(root, "/").items()}
    drivers = {ref for i in range(1, 5) for ref, part in _parts_of(root, f"/esc{i}/").items()
               if part.value == fc.PARTS["gate_driver"].mpn}
    g051s = {ref for i in range(1, 5) for ref, part in _parts_of(root, f"/esc{i}/").items()
             if part.value == fc.PARTS["esc_mcu"].mpn}
    assert len(drivers) == len(g051s) == 4

    for net, members, ohms in (("/ESC_NSLEEP", drivers, calc.R_ESC_NSLEEP),
                               ("/ESC_NFAULT", drivers, calc.R_ESC_NFAULT),
                               ("/ESC_TELEM", g051s, calc.R_ESC_TELEM)):
        assert members <= {ref for ref, _ in _nodes(result, net)}, net
        assert _passives_between(result, values, "+3V3", net) == [schematic._ohms(ohms)], net


def test_committed_project_is_what_the_code_builds(libs, tmp_path):
    """designs/fc_h753_aio/kicad holds exactly what write_project writes."""
    schematic.write_project(libs, tmp_path)
    built = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*") if p.is_file())
    committed = sorted(str(p.relative_to(schematic.PROJECT_DIR)) for p in schematic.PROJECT_DIR.rglob("*") if p.is_file())

    assert built == committed

    for name in built:
        assert (tmp_path / name).read_bytes() == (schematic.PROJECT_DIR / name).read_bytes(), (
            f"{name} is stale: run python designs/fc_h753_aio/schematic.py")


# Recorded ERC exclusions per board: the sensors sheet's three on the FC.
EXCLUSIONS = {"fc_h753": 3, "esc_4in1": 0}


@pytest.mark.kicad
@pytest.mark.parametrize("name", sorted(schematic.PROJECTS))
def test_kicad_agrees_on_the_committed_board(libs, tmp_path, name):
    """kicad-cli on each project as committed: no violation except the
    recorded exclusions, and its netlist matches KiGen's."""
    from kigen.kicad_cli import run_erc_json
    from test_writer import _kicad_cli

    cli = _kicad_cli()
    folder, build = schematic.PROJECTS[name]
    shutil.copytree(DESIGN / "kicad" / folder, tmp_path / folder)
    path = tmp_path / folder / f"{name}.kicad_sch"
    # kicad-cli sees only the project folder (in docker): put the libraries
    # there, KiCad's by the names of the user's global table.
    libraries = sorted(SYMBOLS.glob("*.kicad_sym")) + [DESIGN / "symbols" / "KiGen_FC.kicad_sym"]

    for lib in libraries:
        shutil.copy(lib, path.parent / lib.name)

    _footprint_table(path.parent)
    (path.parent / "sym-lib-table").write_text(
        "(sym_lib_table\n  (version 7)\n"
        + "".join(f'  (lib (name "{lib.stem}")(type "KiCad")(uri "${{KIPRJMOD}}/{lib.name}")(options "")(descr ""))\n'
                  for lib in libraries)
        + ")\n"
    )

    report = json.loads(run_erc_json(path, tmp_path / "erc.json", cli=cli).read_text())
    violations = [v for sheet in report["sheets"] for v in sheet["violations"]]
    assert [v["type"] for v in violations if not v.get("excluded")] == []
    assert len(violations) == EXCLUSIONS[name]
    assert all(v["comment"].startswith("KiGen: ") for v in violations)

    # KiCad's netlist of the board matches KiGen's, per instance.
    root = build(libs)
    assert root.save(path, project=True).read_bytes() == (DESIGN / "kicad" / folder / path.name).read_bytes()
    verification = root.verify(kicad=True, cli=cli)
    assert verification.kicad_checked and verification.ok, verification.problems()


@pytest.mark.parametrize("folder", sorted(f for f, _ in schematic.PROJECTS.values()))
def test_committed_library_tables_find_kigen_libraries(folder):
    project = schematic.PROJECT_DIR / folder
    for table, check in (("sym-lib-table", Path.is_file), ("fp-lib-table", Path.is_dir)):
        text = (project / table).read_text()
        uris = [part.split('"', 1)[0] for part in text.split('(uri "')[1:]]
        assert uris
        for uri in uris:
            assert check((project / uri.replace("${KIPRJMOD}/", "")).resolve()), (table, uri)


# -- the stack: two boards, one system -------------------------------------------------


@pytest.fixture(scope="module")
def boards(libs, tmp_path_factory):
    """Each board's root, saved and analysed."""
    built = {}
    for name, (folder, build) in schematic.PROJECTS.items():
        root = build(libs)
        path = root.save(tmp_path_factory.mktemp(folder) / f"{name}.kicad_sch")
        built[name] = (root, analyze_connectivity(path))
    return built


def _stack_nets(root, result, value):
    """{pin: net} of the stack part with ``value`` on a board's root sheet."""
    refs = [ref for ref, part in _parts_of(root, "/").items() if part.value == value]
    assert len(refs) == 1, (value, refs)
    found = {}
    for net in result.nets:
        for pin in net.pins:
            if pin.reference == refs[0]:
                found[pin.shown_number] = net.name
    return found


def test_both_boards_verify(boards):
    for name, (root, _) in boards.items():
        verification = root.verify()
        assert verification.ok, (name, verification.problems())
        assert not verification.erc_warnings, name
        assert len(verification.erc_allowed) == EXCLUSIONS[name]


@pytest.mark.parametrize("value, pinout", [("STACK", schematic.STACK_PINOUT), ("STACK_BATT", schematic.STACK_POWER)])
def test_stack_connectors_carry_the_same_nets_pin_for_pin(boards, value, pinout):
    """The cable joins pin n to pin n: each pin is the same net on both
    boards (root nets are /NAME; power nets are global)."""
    expected = {str(pin): (net if net in ("GND", "+3V3", "+BATT") else f"/{net}")
                for pin, net in enumerate(pinout, start=1)}
    for name, (root, result) in boards.items():
        assert _stack_nets(root, result, value) == expected, name


def test_every_signal_between_the_boards_crosses_the_stack():
    """A net named on both boards' roots is on the stack connector or the
    battery pair: nothing else joins the boards."""
    fc_ports = set(schematic.MCU_PORTS) - set(schematic.SENSOR_PORTS) - set(schematic.IO_PORTS)
    assert fc_ports == set(schematic.STACK_PINOUT) - {"GND", "+3V3"}
    assert set(schematic.STACK_POWER) | {"+3V3"} >= set(schematic.ESC_ROOT_POWER_NETS)


def test_stack_contacts_and_battery_pair_carry_their_currents():
    """The SH contacts carry signals only; the FC's battery current (all
    its rails at full load, empty 3S) goes on the 20 AWG pair, which a
    single SH contact could not carry."""
    amps = calc.fc_battery_current_a()
    assert amps > calc.SH_CONTACT_A * schematic.STACK_PINOUT.count("+BATT") + 1
    assert "+BATT" not in schematic.STACK_PINOUT
    assert amps < calc.AWG20_A_MAX
    assert fc.PARTS["stack"].ratings["contact_a"] == calc.SH_CONTACT_A
    assert fc.PARTS["stack"].ratings["v_max"] >= 3.3
    assert footprints.WIRE_AWG["stack"] == calc.STACK_POWER_AWG


def _footprint_pads(names: set[str]) -> dict[str, set[str]]:
    """Numbered pads of each footprint: KiGen_FC's from the design, the rest
    from the KiCad 9 image's own library (the release the symbols are from;
    KiCad's development library renames some pads, e.g. USB-C shells S1 -> SH)."""
    import io
    import re
    import subprocess
    import tarfile

    from test_writer import _kicad_cli

    cli = _kicad_cli()
    if not cli.startswith("docker:"):
        pytest.skip("footprint check reads the KiCad 9 docker image's library")

    def pads(text: str) -> set[str]:
        return {n for n in re.findall(r'\(pad "([^"]*)"', text) if n}

    found = {}
    stock = sorted(n for n in names if not n.startswith("KiGen_FC:"))
    files = [f"{n.split(':')[0]}.pretty/{n.split(':')[1]}.kicad_mod" for n in stock]
    archive = subprocess.run(
        ["docker", "run", "--rm", "--entrypoint", "tar", cli.removeprefix("docker:"),
         "-C", "/usr/share/kicad/footprints", "-cf", "-", *files],
        capture_output=True, check=True,
    ).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        for name, file in zip(stock, files):
            found[name] = pads(tar.extractfile(file).read().decode("utf-8"))

    for name in names - set(stock):
        path = DESIGN / "footprints" / "KiGen_FC.pretty" / f"{name.split(':')[1]}.kicad_mod"
        found[name] = pads(path.read_text(encoding="utf-8"))

    return found


@pytest.mark.kicad
def test_every_pin_has_a_pad_in_its_kicad9_footprint(boards):
    """Every placed symbol has a footprint, and every pin of it a pad of the
    same number: a pin without one is a net Pcbnew cannot connect."""
    pins: dict[tuple[str, str], set[str]] = {}
    designs = [design for root, _ in boards.values() for design, _instance in root._hierarchy()]

    for design in designs:
        for part in design.parts:
            if part.lib_id.startswith("power:") or part.lib_id.startswith("KiGen:") or not part.on_board:
                continue
            if not part.footprint:
                assert part.value in fc.FOOTPRINT_OPEN, f"{part.lib_id} ({part.value}) has no footprint"
                continue
            pins.setdefault((part.lib_id, part.footprint), set()).update(p.number for p in part.symbol.model.pins)

    pads = _footprint_pads({footprint for _, footprint in pins})
    missing = {key: sorted(want - pads[key[1]]) for key, want in pins.items() if want - pads[key[1]]}

    assert not missing


def test_debug_port_is_pixhawk_debug_mini(mcu_bench):
    """JST SH 6 pin: 1 VREF, 2 console TX, 3 console RX, 4 SWDIO, 5 SWCLK,
    6 GND (PX4 docs, Pixhawk DS-009); console on UART8 (PE1 TX, PE0 RX);
    nRST on a pad beside it."""
    root, result = mcu_bench
    by_value = {part.value: (ref, part) for ref, part in _parts_of(root, "/mcu/").items()}
    ref, part = by_value["DEBUG"]

    assert part.fields["MPN"] == fc.PARTS["debug"].mpn == "SM06B-SRSS-TB"
    assert "JST_SH_SM06B-SRSS-TB" in part.footprint
    expected = ["+3V3", "/mcu/CONSOLE_TX", "/mcu/CONSOLE_RX", "/mcu/SWDIO", "/mcu/SWCLK", "GND"]
    for pin, net in enumerate(expected, start=1):
        assert (ref, str(pin)) in _nodes(result, net), (pin, net)

    assert ("U1", "98") in _nodes(result, "/mcu/CONSOLE_TX") and fc.H753_PINS["CONSOLE_TX"][2] == "UART8_TX"
    assert ("U1", "97") in _nodes(result, "/mcu/CONSOLE_RX") and fc.H753_PINS["CONSOLE_RX"][2] == "UART8_RX"
    pad, _ = by_value["NRST"]
    assert (pad, "1") in _nodes(result, "/mcu/NRST")
