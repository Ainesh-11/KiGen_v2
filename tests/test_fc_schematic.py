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


def _load(name: str, file: str):
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, DESIGN / file)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)

    return sys.modules[name]


fc = _load("fc_parts", "parts.py")
calc = _load("fc_calc", "calc.py")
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

    assert between("+BATT", "GND").count("10u") == 4  # PVDD bulk + one per half bridge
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
    violations = [(sheet["path"], v["type"]) for sheet in report["sheets"] for v in sheet["violations"]]

    assert [sheet["path"] for sheet in report["sheets"]] == ["/", "/esc1/", "/esc2/", "/esc3/", "/esc4/"]
    assert violations == []
