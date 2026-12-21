"""The schematic writer: libraries, pin addressing, drawing, verification.

Every schematic the writer saves is read back by KiGen's KiCad-exact
connectivity engine; the ``kicad`` tests also ask kicad-cli.  The symbol
libraries in ``tests/fixtures/symbols`` are verbatim excerpts of KiCad's
(``tools/make_test_libraries.py``)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from kigen.connectivity import analyze_connectivity
from kigen.writer import DesignError, Schematic, SymbolLibraries

SYMBOLS = Path(__file__).parent / "fixtures" / "symbols"


@pytest.fixture(scope="module")
def libs() -> SymbolLibraries:
    return SymbolLibraries(SYMBOLS)


def _led_circuit(libs: SymbolLibraries) -> Schematic:
    sch = Schematic("led", libs)
    r1 = sch.place("Device:R", value="1k", footprint="Resistor_SMD:R_0603_1608Metric")
    led = sch.place("Device:LED")
    sch.power_net("+3V3")
    sch.power_net("GND")
    sch.connect("+3V3", r1[1])
    sch.connect("LED_A", r1[2], led["A"])
    sch.connect("GND", led["K"])
    sch.power_flag("+3V3")
    sch.power_flag("GND")
    return sch


# -- libraries ---------------------------------------------------------------


def test_derived_symbols_are_flattened_like_kicad(libs):
    """``LIB_SYMBOL::Flatten``: the parent's body and pins under the derived
    name, the derived symbol's own fields, the parent's where it has none."""
    symbol = libs.symbol("Regulator_Linear:AMS1117-3.3")
    parent = libs.symbol("Regulator_Linear:AP1117-15")
    units = [item.items[1].value for item in symbol.node.items if getattr(item, "items", None)
             and getattr(item.items[0], "value", None) == "symbol"]

    assert symbol.node.items[1].value == "Regulator_Linear:AMS1117-3.3"
    assert units and all(name.startswith("AMS1117-3.3_") for name in units)
    assert not any(getattr(item.items[0], "value", None) == "extends" for item in symbol.node.items
                   if getattr(item, "items", None))
    assert symbol.model.properties["Value"] == "AMS1117-3.3"
    assert [(pin.number, pin.name) for pin in symbol.model.pins] == [
        (pin.number, pin.name) for pin in parent.model.pins
    ]


def test_unknown_symbols_are_errors(libs):
    with pytest.raises(DesignError, match="did you mean 'R'"):
        libs.symbol("Device:r")

    with pytest.raises(DesignError, match="library 'Nope' not found"):
        libs.symbol("Nope:R")


# -- pins --------------------------------------------------------------------


def test_pins_by_number_or_unique_name(libs):
    sch = Schematic("pins", libs)
    mcu = sch.place("MCU_ST_STM32H7:STM32H753VITx")

    assert mcu["14"].name == "NRST"
    assert mcu["NRST"].number == "14"
    assert len(mcu.pins_named("VDD")) > 1

    with pytest.raises(DesignError, match="pins are named 'VDD'"):
        mcu["VDD"]

    with pytest.raises(DesignError, match="alternate function"):
        mcu["USART1_TX"]

    with pytest.raises(DesignError, match="no pin 'PZ9'"):
        mcu["PZ9"]


def test_alternate_functions_must_exist(libs):
    sch = Schematic("alt", libs)
    mcu = sch.place("MCU_ST_STM32H7:STM32H753VITx")
    tx = mcu.use_alternate("PA9", "USART1_TX")

    assert mcu.alternates == {tx.number: "USART1_TX"}

    with pytest.raises(DesignError, match="no alternate function 'I2C9_SDA'"):
        mcu.use_alternate("PA9", "I2C9_SDA")


def test_multi_unit_symbols_expose_their_unit_pins(libs):
    sch = Schematic("units", libs)
    a = sch.place("Amplifier_Operational:LM2904", "U1", unit=1)
    power = sch.place("Amplifier_Operational:LM2904", "U1", unit=3)

    assert {pin.number for pin in a.pins} == {"1", "2", "3"}
    assert {pin.number for pin in power.pins} == {"4", "8"}

    with pytest.raises(DesignError, match="already placed"):
        sch.place("Amplifier_Operational:LM2904", "U1", unit=1)


# -- intent rules ------------------------------------------------------------


def test_a_pin_goes_on_one_net_only(libs):
    sch = Schematic("nets", libs)
    r1 = sch.place("Device:R")
    sch.connect("A", r1[1])
    sch.connect("A", r1[1])  # repeating is harmless

    with pytest.raises(DesignError, match="already on net 'A'"):
        sch.connect("B", r1[1])

    with pytest.raises(DesignError, match="is connected"):
        sch.no_connect(r1[1])

    sch.no_connect(r1[2])

    with pytest.raises(DesignError, match="marked no-connect"):
        sch.connect("C", r1[2])


@pytest.mark.parametrize("name", ["", "A B", "D[0..3]", "{A B}", "/x"])
def test_net_names_cannot_be_ambiguous(libs, name):
    sch = Schematic("names", libs)
    r1 = sch.place("Device:R")

    with pytest.raises(DesignError):
        sch.connect(name, r1[1])


def test_power_symbols_are_chosen_and_checked(libs):
    sch = Schematic("power", libs)
    sch.power_net("+3V3")
    sch.power_net("AGND")
    sch.power_net("VBAT")

    assert sch.power_nets == {"+3V3": "power:+3V3", "AGND": "power:GND", "VBAT": "power:VCC"}

    with pytest.raises(DesignError, match="not a power symbol"):
        sch.power_net("X", symbol="Device:R")

    with pytest.raises(DesignError, match="power symbol"):
        sch.place("power:GND")


# -- files -------------------------------------------------------------------


def test_led_circuit_verifies(libs, tmp_path):
    sch = _led_circuit(libs)
    path = sch.save(tmp_path / "led.kicad_sch")
    verification = sch.verify()

    assert verification.ok, verification.problems()
    assert not verification.erc_warnings

    result = analyze_connectivity(path)
    assert sorted(result.net("/LED_A").nodes) == [("D1", "2"), ("R1", "2")]
    assert sorted(result.net("GND").nodes) == [("D1", "1")]
    assert sorted(result.net("+3V3").nodes) == [("R1", "1")]


def test_saving_is_deterministic(libs, tmp_path):
    first = _led_circuit(libs).save(tmp_path / "a" / "led.kicad_sch").read_bytes()
    sch = _led_circuit(libs)
    second = sch.save(tmp_path / "b" / "led.kicad_sch").read_bytes()
    again = sch.save(tmp_path / "c" / "led.kicad_sch").read_bytes()

    assert first == second == again


def test_unassigned_pins_fail_strict_verification(libs, tmp_path):
    sch = Schematic("open", libs)
    r1 = sch.place("Device:R")
    sch.connect("A", r1[1])
    sch.save(tmp_path / "open.kicad_sch")
    verification = sch.verify(erc=False)

    assert verification.unassigned_pins == ["<Pin R1.2>"]
    assert not verification.ok
    assert sch.verify(strict=False, erc=False).ok

    with pytest.raises(DesignError, match="does not verify"):
        verification.raise_for_problems()


def test_verification_catches_an_unintended_connection(libs, tmp_path):
    """Two parts placed so that R2's pin sits on the end of R1's stub: KiCad
    would join them, and verify() says so."""
    sch = Schematic("touch", libs)
    r1 = sch.place("Device:R", at=(50.8, 50.8))
    r2 = sch.place("Device:R", at=(50.8, 50.8 + 3.81 + 2.54 + 3.81))
    sch.connect("A", r1[2])
    sch.connect("B", r2[1])
    sch.no_connect(r1[1], r2[2])
    sch.save(tmp_path / "touch.kicad_sch")
    verification = sch.verify(erc=False)

    assert set(verification.net_problems) == {"A", "B"}


def test_stm32_pins_with_alternates_verify(libs, tmp_path):
    sch = Schematic("mcu", libs)
    mcu = sch.place("MCU_ST_STM32H7:STM32H753VITx", value="STM32H753VIT6",
                    footprint="Package_QFP:LQFP-100_14x14mm_P0.5mm")
    sch.power_net("+3V3")
    sch.power_net("GND")
    uart = sch.place("Connector_Generic:Conn_01x04", value="UART")
    sch.connect("UART_TX", mcu.use_alternate("PA9", "USART1_TX"), uart[1])
    sch.connect("UART_RX", mcu.use_alternate("PA10", "USART1_RX"), uart[2])
    sch.connect("+3V3", uart[3])
    sch.connect("GND", uart[4])
    # LQFP-100: VREF+ is bonded to VDDA and there is no VDD33USB / VDDLDO
    # pin, so asking for them is an error, not a silent no-op.
    with pytest.raises(DesignError, match="no pin 'VDD33USB'"):
        mcu["VDD33USB"]

    sch.connect("+3V3", mcu.pins_named("VDD"), mcu["VDDA"], mcu["VBAT"])
    sch.connect("GND", mcu.pins_named("VSS"), mcu["VSSA"])
    sch.power_flag("+3V3")
    sch.power_flag("GND")
    sch.no_connect(sch.unassigned_pins())
    path = sch.save(tmp_path / "mcu.kicad_sch")
    verification = sch.verify()

    assert verification.ok, verification.problems()
    text = path.read_text()
    assert '(alternate "USART1_TX")' in text
    result = analyze_connectivity(path)
    tx = [pin for pin in result.net("/UART_TX").pins if pin.reference == "U1"][0]
    assert tx.shown_name == "USART1_TX"


# -- KiCad itself ------------------------------------------------------------


def _kicad_cli():
    from kigen.kicad_cli import find_kicad_cli

    cli = find_kicad_cli()

    if cli is None:
        pytest.skip("kicad-cli not available (set KIGEN_KICAD_CLI)")

    return cli


@pytest.mark.kicad
def test_kicad_netlist_agrees(libs, tmp_path):
    sch = _led_circuit(libs)
    sch.save(tmp_path / "led.kicad_sch")
    verification = sch.verify(kicad=True, cli=_kicad_cli())

    assert verification.kicad_checked and verification.ok, verification.problems()


@pytest.mark.kicad
def test_kicad_accepts_the_cached_symbols(libs, tmp_path):
    """With the libraries configured, KiCad's ERC compares each cached
    symbol with its own (flattened) library copy: no mismatch allowed."""
    from kigen.kicad_cli import run_erc_json

    cli = _kicad_cli()
    sch = Schematic("cache", libs, paper="A2")
    lib_ids = [
        "Device:R", "Device:C", "Device:LED", "Device:Filter_EMI_C", "Regulator_Linear:AMS1117-3.3",
        "MCU_ST_STM32H7:STM32H753VITx", "Connector_Generic:Conn_01x04",
    ]

    for lib_id in lib_ids:
        sch.place(lib_id)

    sch.place("Amplifier_Operational:LM2904", "U9", unit=2)
    sch.power_net("GND")
    sch.power_net("+5V")
    sch.connect("GND", sch.parts[0][1])
    sch.connect("+5V", sch.parts[0][2])
    sch.power_flag("GND")
    sch.power_flag("+5V")
    directory = tmp_path / "cache"
    path = sch.save(directory / "cache.kicad_sch")
    libraries = sorted({lib_id.split(":")[0] for lib_id in lib_ids} | {"Amplifier_Operational", "power"})

    for library in libraries:
        shutil.copy(SYMBOLS / f"{library}.kicad_sym", directory)

    (directory / "sym-lib-table").write_text(
        "(sym_lib_table\n  (version 7)\n"
        + "".join(
            f'  (lib (name "{library}")(type "KiCad")(uri "${{KIPRJMOD}}/{library}.kicad_sym")(options "")(descr ""))\n'
            for library in libraries
        )
        + ")\n"
    )
    (directory / "cache.kicad_pro").write_text(json.dumps({"meta": {"filename": "cache.kicad_pro", "version": 1}}))
    report = json.loads(run_erc_json(path, tmp_path / "erc.json", cli=cli).read_text())
    library_issues = [
        (violation["type"], violation["description"])
        for sheet in report["sheets"]
        for violation in sheet["violations"]
        if violation["type"].startswith("lib_")
    ]

    # KiCad really checked this file (and found the unwired pins) ...
    assert report["kicad_version"].startswith("9.")
    assert any(violation["type"] == "pin_not_connected" for sheet in report["sheets"] for violation in sheet["violations"])
    # ... and every cached symbol equals its library copy.
    assert not library_issues


@pytest.mark.parametrize(
    ("rotation", "direction", "justify"),
    [
        # Checked on kicad-cli renders: the value runs away from the pin.
        (0, (0, -1), "left"),     # +3V3 above a pin
        (0, (0, 1), "right"),     # GND below a pin
        (270, (-1, 0), "right"),  # GND left of a pin
        (90, (-1, 0), "left"),    # +3V3 left of a pin
        (180, (0, 1), "left"),    # +3V3 below a pin
    ],
)
def test_power_values_run_away_from_the_pin(rotation, direction, justify):
    from kigen.writer import _value_justify

    assert _value_justify(rotation, direction) == justify


def test_power_flags_stay_inside_the_frame(libs, tmp_path):
    sch = _led_circuit(libs)
    text = sch.save(tmp_path / "led.kicad_sch").read_text()
    flags = [line for line in text.splitlines() if 'lib_id "power:PWR_FLAG"' in line]

    assert len(flags) == 2
    assert all(float(line.split("(at ")[1].split()[1]) >= 25.4 for line in flags)
