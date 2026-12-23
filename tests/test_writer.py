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


def test_layout_keeps_value_text_clear(libs, tmp_path):
    """A part's visible Reference/Value text counts in its extent: a long
    value right of a symbol must not reach the next part."""
    sch = Schematic("text", libs)
    first = sch.place("Device:LED", "D1", "A_VERY_LONG_LED_PART_NUMBER")
    second = sch.place("Device:LED", "D2", "X")
    sch.connect("N1", first["A"], second["A"])
    sch.connect("N2", first["K"], second["K"])
    sch.save(tmp_path / "text.kicad_sch")
    box = sch._extent(first, first.at)

    # The LED's Value is centred under it, about 1 mm per character: the
    # extent spans the whole 27-character text.
    assert box[2] - box[0] > 27 * 10000
    assert not any(
        a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]
        for a, b in [(box, sch._extent(second, second.at))]
    )


def test_new_row_starts_a_row(libs, tmp_path):
    sch = Schematic("rows", libs, paper="A3")
    resistors = [sch.place("Device:R", value="1k") for _ in range(3)]
    sch.new_row()
    below = sch.place("Device:R", value="2k")

    for part in (*resistors, below):
        sch.connect(f"N_{part.reference}", part[1], part[2])

    sch.no_connect()
    sch.save(tmp_path / "rows.kicad_sch")

    assert len({part.at[1] for part in resistors}) == 1
    assert below.at[1] > max(sch._extent(part, part.at)[3] for part in resistors)
    assert below.at[0] < resistors[1].at[0]


# -- hierarchical sheets -----------------------------------------------------


def _hierarchy(libs: SymbolLibraries) -> Schematic:
    """A root with a connector, a power sheet (with a nested filter sheet)
    and one channel design placed twice."""
    channel = Schematic("channel", libs)
    channel.port("IN", "input")
    channel.power_net("GND")
    resistor = channel.place("Device:R", "R1", "1k")
    led = channel.place("Device:LED", "D1")
    channel.connect("IN", resistor[1])
    channel.connect("MID", resistor[2], led["A"])
    channel.connect("GND", led["K"])

    filter_sheet = Schematic("filter", libs)
    filter_sheet.port("RAW", "passive")
    filter_sheet.port("CLEAN", "output")
    filter_sheet.power_net("GND")
    capacitor = filter_sheet.place("Device:C", "C1", "10u")
    series = filter_sheet.place("Device:R", "R1", "10")
    filter_sheet.connect("RAW", series[1])
    filter_sheet.connect("CLEAN", series[2], capacitor[1])
    filter_sheet.connect("GND", capacitor[2])

    power = Schematic("power", libs)
    power.port("VIN", "input")
    power.power_net("GND")
    power.power_net("+3V3")
    regulator = power.place("Regulator_Linear:AMS1117-3.3", "U1")
    bulk = power.place("Device:C", "C1", "10u")
    nested = power.add_sheet(filter_sheet)
    power.connect("VIN_F", regulator["VI"], bulk[1], nested["CLEAN"])
    power.connect("VIN", nested["RAW"])
    power.connect("GND", regulator["GND"], bulk[2])
    power.connect("+3V3", regulator["VO"])
    power.power_flag("VIN_F")  # ERC does not see through the filter resistor

    root = Schematic("hier", libs)
    root.power_net("GND")
    root.power_net("+5V")
    connector = root.place("Connector_Generic:Conn_01x04", "J1")
    supply = root.add_sheet(power)
    chan_a = root.add_sheet(channel, "chan_a")
    chan_b = root.add_sheet(channel, "chan_b")
    root.connect("+5V", connector[1], supply["VIN"])
    root.connect("GND", connector[4])
    root.connect("CTRL_A", connector[2], chan_a["IN"])
    root.connect("CTRL_B", connector[3], chan_b["IN"])
    root.power_flag("+5V")
    root.power_flag("GND")
    return root


def test_hierarchy_verifies(libs, tmp_path):
    root = _hierarchy(libs)
    root.save(tmp_path / "hier.kicad_sch")
    verification = root.verify()

    assert verification.ok, verification.problems()
    assert not verification.erc_warnings
    assert sorted(path.name for path in tmp_path.glob("*.kicad_sch")) == [
        "channel.kicad_sch", "filter.kicad_sch", "hier.kicad_sch", "power.kicad_sch",
    ]

    nets = {net.name: net.nodes for net in analyze_connectivity(tmp_path / "hier.kicad_sch").nets}

    # Sheet-local nets are named by sheet path; ports take the parent's name.
    assert nets["/chan_a/MID"] == [("D1", "2"), ("R2", "2")]
    assert nets["/chan_b/MID"] == [("D2", "2"), ("R3", "2")]
    assert nets["/CTRL_A"] == [("J1", "2"), ("R2", "1")]
    assert nets["/CTRL_B"] == [("J1", "3"), ("R3", "1")]
    # +5V runs into the power sheet and on into the nested filter.
    assert nets["+5V"] == [("J1", "1"), ("R1", "1")]
    assert nets["/power/VIN_F"] == [("C1", "1"), ("C2", "1"), ("R1", "2"), ("U1", "3")]


def test_sheet_instances_get_unique_references(libs, tmp_path):
    """The first instance keeps the given references; later instances (and
    other sheets reusing a reference) are renumbered, per instance path."""
    root = _hierarchy(libs)
    root.save(tmp_path / "hier.kicad_sch")
    channel = (tmp_path / "channel.kicad_sch").read_text()

    assert channel.count('(reference "R2")') == 1 and channel.count('(reference "R3")') == 1
    assert channel.count('(reference "D1")') == 1 and channel.count('(reference "D2")') == 1
    # Every symbol in the channel file lists both instance paths.
    assert channel.count(f'(path "/{root.file_uuid}/') == 2 * channel.count("(symbol (lib_id")


def test_hierarchy_is_deterministic(libs, tmp_path):
    first = _hierarchy(libs).render_all()
    second = _hierarchy(libs).render_all()

    assert first == second


def test_hierarchy_catches_a_port_left_open(libs, tmp_path):
    root = _hierarchy(libs)
    channel = root.blocks[1].child
    channel.port("EN", "input")
    channel.connect("EN", channel.place("Device:R", "R5")[1])
    channel.no_connect(channel.parts[-1][2])
    root.save(tmp_path / "hier.kicad_sch")
    verification = root.verify(erc=False)

    assert "/chan_a: port EN" in verification.unassigned_pins
    assert "/chan_b: port EN" in verification.unassigned_pins


def test_hierarchy_catches_an_unintended_connection(libs, tmp_path):
    """Two parts that touch inside a sheet placed twice: verify() names the
    joined nets of each instance by sheet path.  Same-named local nets on
    different sheets stay apart, as intended."""
    child = Schematic("child", libs)
    r1 = child.place("Device:R", "R1", at=(50.8, 50.8))
    r2 = child.place("Device:R", "R2", at=(50.8, 50.8 + 3.81 + 2.54 + 3.81))
    child.connect("A", r1[2])
    child.connect("B", r2[1])
    child.no_connect(r1[1], r2[2])
    root = Schematic("top", libs)
    root.add_sheet(child, "a")
    root.add_sheet(child, "b")
    resistor = root.place("Device:R", "R9")
    root.connect("A", resistor[1])
    root.connect("B", resistor[2])
    root.save(tmp_path / "top.kicad_sch")
    verification = root.verify(erc=False)

    assert set(verification.net_problems) == {"/a/A", "/a/B", "/b/A", "/b/B"}
    assert "A" not in verification.net_problems and "B" not in verification.net_problems


def test_hierarchy_rules(libs):
    child = Schematic("child", libs)
    child.port("A")
    root = Schematic("root", libs)
    block = root.add_sheet(child)

    with pytest.raises(DesignError, match="already has a sheet"):
        root.add_sheet(child)

    with pytest.raises(DesignError, match="loop"):
        child.add_sheet(root)

    with pytest.raises(DesignError, match="no port"):
        block["B"]

    with pytest.raises(DesignError, match="cannot be marked no-connect"):
        root.no_connect(block["A"])

    with pytest.raises(DesignError, match="already a port net"):
        child.power_net("A")

    with pytest.raises(DesignError, match="not connected to anything inside"):
        root.render_all()

    with pytest.raises(DesignError, match="is a sub-sheet"):
        child.render_all()

    with pytest.raises(DesignError, match="must share one SymbolLibraries"):
        root.add_sheet(Schematic("other", SymbolLibraries(SYMBOLS)))


@pytest.mark.kicad
def test_kicad_agrees_on_the_hierarchy(libs, tmp_path):
    """kicad-cli reads the same nets and finds no ERC violation at all."""
    from kigen.kicad_cli import run_erc_json

    cli = _kicad_cli()
    root = _hierarchy(libs)
    path = root.save(tmp_path / "hier.kicad_sch", project=True)
    libraries = ["Connector_Generic", "Device", "Regulator_Linear", "power"]

    # Configured libraries: KiCad also checks every sheet's symbol cache.
    for library in libraries:
        shutil.copy(SYMBOLS / f"{library}.kicad_sym", tmp_path)

    (tmp_path / "sym-lib-table").write_text(
        "(sym_lib_table\n  (version 7)\n"
        + "".join(
            f'  (lib (name "{library}")(type "KiCad")(uri "${{KIPRJMOD}}/{library}.kicad_sym")(options "")(descr ""))\n'
            for library in libraries
        )
        + ")\n"
    )
    verification = root.verify(kicad=True, cli=cli)

    assert verification.kicad_checked and verification.ok, verification.problems()

    report = json.loads(run_erc_json(path, tmp_path / "erc.json", cli=cli).read_text())
    violations = [
        (sheet["path"], violation["type"]) for sheet in report["sheets"] for violation in sheet["violations"]
    ]

    assert [sheet["path"] for sheet in report["sheets"]] == ["/", "/power/", "/power/filter/", "/chan_a/", "/chan_b/"]
    assert violations == []


# -- ERC allowances -------------------------------------------------------------


def _tied_outputs(libs, *, allow: bool, reason: str = "both amplifiers are disabled but one (test)"):
    """Two INA181 outputs on one net: KiCad's pin_to_pin error."""
    sheet = Schematic("allow", libs)
    sheet.power_net("GND")
    sheet.power_net("+3V3")
    amps = [sheet.place("Amplifier_Current:INA181", value="INA181") for _ in range(2)]
    out = sheet.place("Connector_Generic:Conn_01x02", value="OUT")

    for amp in amps:
        sheet.connect("GND", amp["GND"], amp["REF"], amp["+"], amp["-"])
        sheet.connect("+3V3", amp["V+"])

    sheet.connect("OUT", amps[0][1], amps[1][1], out[1])
    sheet.connect("GND", out[2])
    supply = sheet.place("Connector_Generic:Conn_01x02", value="SUPPLY")
    sheet.connect("+3V3", supply[1])
    sheet.connect("GND", supply[2])
    sheet.power_flag("+3V3")
    sheet.power_flag("GND")

    if allow:
        sheet.allow("pin_to_pin", amps[0][1], amps[1][1], reason=reason)

    return sheet


def test_unallowed_conflict_fails(libs, tmp_path):
    sheet = _tied_outputs(libs, allow=False)
    sheet.save(tmp_path / "allow.kicad_sch")
    verification = sheet.verify()

    assert not verification.ok
    assert any("pin_to_pin" in error for error in verification.erc_errors)


def test_allowance_becomes_a_project_exclusion(libs, tmp_path):
    sheet = _tied_outputs(libs, allow=True)
    path = sheet.save(tmp_path / "allow.kicad_sch")
    verification = sheet.verify()

    assert verification.ok, verification.problems()
    assert not verification.erc_errors
    assert len(verification.erc_allowed) == 1 and "KiGen: both amplifiers" in verification.erc_allowed[0]

    project = json.loads(path.with_suffix(".kicad_pro").read_text())
    (entry,) = project["erc"]["erc_exclusions"]
    assert entry[0].startswith("pin_to_pin|") and entry[1].startswith("KiGen: ")

    # Saving again gives the same project (no duplicates, deterministic).
    before = path.with_suffix(".kicad_pro").read_text()
    sheet.save(path)
    assert path.with_suffix(".kicad_pro").read_text() == before


def test_allowance_without_reason_is_refused(libs):
    with pytest.raises(DesignError, match="reason"):
        _tied_outputs(libs, allow=True, reason=" ")


def test_allowance_that_matches_nothing_fails(libs, tmp_path):
    sheet = Schematic("stale", libs)
    a = sheet.place("Device:R", value="1k")
    sheet.connect("A", a[1])
    sheet.connect("B", a[2])
    sheet.allow("pin_to_pin", a[1], reason="nothing conflicts here")
    sheet.save(tmp_path / "stale.kicad_sch")
    verification = sheet.verify(strict=False)

    assert not verification.ok
    assert verification.unmatched_allowances


def test_removed_allowance_removes_its_exclusion(libs, tmp_path):
    path = _tied_outputs(libs, allow=True).save(tmp_path / "allow.kicad_sch")
    sheet = _tied_outputs(libs, allow=False)
    sheet.save(path)

    assert json.loads(path.with_suffix(".kicad_pro").read_text())["erc"]["erc_exclusions"] == []
    assert not sheet.verify().ok


@pytest.mark.kicad
def test_kicad_honours_the_allowance(libs, tmp_path):
    from kigen.kicad_cli import run_erc_json

    cli = _kicad_cli()
    sheet = _tied_outputs(libs, allow=True)
    path = sheet.save(tmp_path / "allow.kicad_sch")
    _copy_libraries(tmp_path, "Amplifier_Current", "Connector_Generic", "power")
    report = json.loads(run_erc_json(path, tmp_path / "erc.json", cli=cli).read_text())
    violations = [v for s in report["sheets"] for v in s["violations"]]

    assert [v["type"] for v in violations if not v.get("excluded")] == []
    assert [(v["type"], v["comment"]) for v in violations if v.get("excluded")] == [
        ("pin_to_pin", "KiGen: both amplifiers are disabled but one (test)")
    ]


def _copy_libraries(directory: Path, *names: str) -> None:
    for name in names:
        shutil.copy(SYMBOLS / f"{name}.kicad_sym", directory / f"{name}.kicad_sym")

    (directory / "sym-lib-table").write_text(
        "(sym_lib_table\n  (version 7)\n"
        + "".join(
            f'  (lib (name "{name}")(type "KiCad")(uri "${{KIPRJMOD}}/{name}.kicad_sym")(options "")(descr ""))\n'
            for name in names
        )
        + ")\n"
    )
