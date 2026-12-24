"""The flight controller's component selection (designs/fc_h753_aio/parts.py)
checked against its requirements, KiCad's libraries and the ESC firmware."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from kigen.writer import SymbolLibraries

ROOT = Path(__file__).resolve().parent.parent
SYMBOLS = Path(__file__).parent / "fixtures" / "symbols"
FC_SYMBOLS = ROOT / "designs" / "fc_h753_aio" / "symbols"


def _load(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "designs" / "fc_h753_aio" / file)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses look their module up
    spec.loader.exec_module(module)
    return module


fc = _load("fc_parts", "parts.py")
footprints = _load("fc_footprints", "footprints.py")


@pytest.fixture(scope="module")
def libs() -> SymbolLibraries:
    return SymbolLibraries(SYMBOLS, FC_SYMBOLS)


def test_every_part_names_its_source():
    for key, part in fc.PARTS.items():
        assert part.source.document and part.source.url.startswith("https://"), key
        assert part.quantity >= 1, key


@pytest.mark.parametrize("key", [key for key, part in fc.PARTS.items() if part.lib_id])
def test_library_parts_exist_in_kicad(libs, key):
    part = fc.PARTS[key]
    symbol = libs.symbol(part.lib_id)

    if part.footprint and part.footprint.count(":") == 1:
        library_footprint = symbol.model.properties.get("Footprint", "")
        # A design footprint made from the library's own counts as it.
        name = part.footprint.partition(":")[2]
        made_from = footprints.DERIVED[name][0] if name in footprints.DERIVED else None
        assert library_footprint in ("", part.footprint, made_from), f"{key}: library says {library_footprint}"


def test_every_part_has_a_symbol():
    assert all(part.lib_id for part in fc.PARTS.values())


def test_own_symbols_are_exactly_the_pin_tables():
    """KiCad has no symbol for four parts; each is drawn from its table."""
    own = {part.lib_id.split(":")[1] for part in fc.PARTS.values() if (part.lib_id or "").startswith("KiGen_FC:")}

    assert own == set(fc.PIN_TABLES) == {"ICM-42688-P", "BMP390", "DRV8328C", "BSZ018N04LS6"}


@pytest.mark.parametrize("name", sorted(fc.PIN_TABLES))
def test_pin_tables_are_complete(name):
    numbers = [int(number) for number, _, _ in fc.PIN_TABLES[name]]

    assert numbers == list(range(1, len(numbers) + 1)), "pins must be numbered 1..N without gaps"
    allowed = {"input", "output", "bidirectional", "tri_state", "passive", "power_in", "power_out",
               "open_collector", "open_emitter", "no_connect", "free", "unspecified"}
    assert all(kind in allowed for _, _, kind in fc.PIN_TABLES[name])


def test_battery_path_ratings_have_margin():
    """Everything on the battery bus must stand 6S plus switching spikes."""
    need = fc.BATTERY_V_MAX * fc.VOLTAGE_MARGIN  # 35.3 V

    assert fc.PARTS["fet"].ratings["vds_max"] >= need
    assert fc.PARTS["gate_driver"].ratings["pvdd_max"] >= need
    assert fc.PARTS["current_amp"].ratings["vcm_max"] >= fc.BATTERY_V_MAX

    for key in ("reg_5v", "reg_9v", "reg_3v3"):
        assert fc.PARTS[key].ratings["vin_max"] >= need, key


def test_gate_drive_suits_the_mosfets():
    driver, fet = fc.PARTS["gate_driver"].ratings, fc.PARTS["fet"].ratings

    # The gate never sees more than the driver's GVDD, and GVDD stays at or
    # above the 10 V at which RDS(on) is specified.
    assert driver["gvdd_max"] < fet["vgs_max"]
    assert driver["gvdd_min"] >= 10.0


def test_driver_ldo_can_power_the_esc_mcu():
    # STM32G0 at 64 MHz draws well under 20 mA; the DRV8328C's AVDD gives 80 mA.
    assert fc.PARTS["gate_driver"].ratings["avdd_ma"] >= 80


def test_am32_pins_exist_on_the_esc_mcu(libs):
    """AM32's G0_A group fixes the ESC MCU's pins: each must exist on the
    chosen package and offer the peripheral function the firmware uses."""
    symbol = libs.symbol(fc.PARTS["esc_mcu"].lib_id)
    pins: dict[str, list] = {}

    for pin in symbol.model.pins:
        for name in pin.name.split("/"):
            pins.setdefault(name, []).append(pin)

    for port, (signal, function) in fc.AM32_G0_A.items():
        assert port in pins, f"{port} ({signal}) is not on {symbol.lib_id}"
        # Alternates on shared pads read "TIM1_CH3 (PA10)".
        functions = {alternate.split(" ")[0] for pin in pins[port] for alternate in pin.alternates}
        assert function in functions, f"{port} ({signal}) has no {function}"


def test_driver_has_six_pwm_inputs_for_g0_a():
    names = {name for _, name, _ in fc.PIN_TABLES["DRV8328C"]}

    assert {"INHA", "INHB", "INHC", "INLA", "INLB", "INLC"} <= names
    assert "AVDD" in names  # only the C/D variants have the LDO


def test_h753_pins_offer_their_functions(libs):
    """Each assigned pin has the expected port name at its LQFP100 number
    and offers the peripheral function used (DS12117 table 8, and the KiCad
    symbol's alternates)."""
    symbol = libs.symbol(fc.PARTS["mcu"].lib_id)
    by_number = {pin.number: pin for pin in symbol.model.pins}
    numbers = [number for number, _, _ in fc.H753_PINS.values()]

    assert len(numbers) == len(set(numbers)), "a pin is assigned twice"

    for signal, (number, port, function) in fc.H753_PINS.items():
        pin = by_number[number]
        assert pin.name.split("_")[0] == port, f"{signal}: pin {number} is {pin.name}, not {port}"
        assert function == "GPIO" or function in pin.alternates, f"{signal}: {port} has no {function}"


def test_h753_interrupts_use_distinct_exti_lines():
    lines = [int(fc.H753_PINS[signal][1][2:]) for signal in fc.H753_INTERRUPTS]

    assert len(lines) == len(set(lines))


def test_h753_peripherals_are_consistent():
    """A bus's pins all come from one peripheral instance, and no instance
    serves two buses."""
    groups = {}

    for signal, (_, _, function) in fc.H753_PINS.items():
        if function != "GPIO" and "_" in function:
            bus = signal.rsplit("_", 1)[0]
            groups.setdefault(bus, set()).add(function.split("_")[0])

    instances = {}

    for bus, peripherals in groups.items():
        assert len(peripherals) == 1, (bus, peripherals)

        for peripheral in peripherals:
            if peripheral.startswith(("SPI", "I2C", "USART", "UART", "FDCAN", "SDMMC")):
                assert instances.setdefault(peripheral, bus) == bus, f"{peripheral} serves {bus} and {instances[peripheral]}"
