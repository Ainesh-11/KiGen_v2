"""The flight controller's own symbols (designs/fc_h753_aio/symbols.py):
each matches its datasheet pin table and its footprint, the committed
library is what the generator makes, and KiCad accepts them."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

from kigen.sexpr import Atom, ListNode, parse
from kigen.writer import Schematic, SymbolLibraries

ROOT = Path(__file__).resolve().parent.parent
DESIGN = ROOT / "designs" / "fc_h753_aio"
SYMBOLS = Path(__file__).parent / "fixtures" / "symbols"
FOOTPRINTS = Path(__file__).parent / "fixtures" / "footprints"


def _load(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, DESIGN / file)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


fc = sys.modules.get("fc_parts") or _load("fc_parts", "parts.py")
fc_symbols = _load("fc_symbols", "symbols.py")
NAMES = sorted(fc.PIN_TABLES)
PART_OF = {part.lib_id.split(":")[1]: part for part in fc.PARTS.values() if (part.lib_id or "").startswith("KiGen_FC:")}


@pytest.fixture(scope="module")
def libs() -> SymbolLibraries:
    return SymbolLibraries(fc_symbols.LIBRARY_PATH, SYMBOLS)


def test_committed_library_is_generated():
    """Regenerate with: python designs/fc_h753_aio/symbols.py"""
    expected = fc_symbols.build(SymbolLibraries(SYMBOLS))

    assert fc_symbols.LIBRARY_PATH.read_text(encoding="utf-8") == expected


def test_library_holds_exactly_the_tabled_parts(libs):
    assert sorted(libs.names("KiGen_FC")) == NAMES


@pytest.mark.parametrize("name", NAMES)
def test_pins_match_the_datasheet_table(libs, name):
    pins = libs.symbol(f"KiGen_FC:{name}").model.pins
    table = {number: (pin_name, kind) for number, pin_name, kind in fc.PIN_TABLES[name]}

    assert sorted(pin.number for pin in pins) == sorted(table)
    assert {pin.number: pin.name for pin in pins} == {number: pin_name for number, (pin_name, _) in table.items()}

    # Pins drawn at one point are one stack: one name, one visible pin with
    # the table's type, the others hidden and passive.
    stacks: dict[tuple[float, float], list] = {}

    for pin in pins:
        stacks.setdefault((pin.x, pin.y), []).append(pin)

    for stack in stacks.values():
        visible = [pin for pin in stack if not pin.hidden]

        assert len({pin.name for pin in stack}) == 1, [pin.number for pin in stack]
        assert len(visible) == 1, [pin.number for pin in stack]
        assert visible[0].electrical_type == table[visible[0].number][1]
        assert all(pin.electrical_type == "passive" for pin in stack if pin.hidden)


def test_stacks_only_join_pins_the_datasheet_lets_share_a_net(libs):
    """Every stack, i.e. every set of pins that become one net."""
    stacked = {}

    for name in NAMES:
        groups: dict[tuple[float, float], list[str]] = {}

        for pin in libs.symbol(f"KiGen_FC:{name}").model.pins:
            groups.setdefault((pin.x, pin.y), []).append(pin.number)

        stacked[name] = sorted(sorted(group, key=int) for group in groups.values() if len(group) > 1)

    assert stacked == {
        "BMP390": [["3", "8", "9"]],                          # VSS
        "BSZ018N04LS6": [["1", "2", "3"], ["5", "6", "7", "8"]],  # S, D
        "DRV8328C": [["28", "29"]],                           # GND and the thermal pad
        # RESV: "No Connect or Connect to GND" (2, 3, 10, 11), "Connect to GND" (7)
        "ICM-42688-P": [["2", "3", "7", "10", "11"]],
    }


def _pads(footprint: str) -> list[str]:
    library, name = footprint.split(":")
    folder = DESIGN / "footprints" if library == "KiGen_FC" else FOOTPRINTS
    tree = parse((folder / f"{library}.pretty" / f"{name}.kicad_mod").read_text(encoding="utf-8"))
    return [
        item.items[1].value
        for item in tree.items
        if isinstance(item, ListNode) and item.items and item.items[0] == Atom("pad") and item.items[1].value
    ]


@pytest.mark.parametrize("name", NAMES)
def test_footprint_fields_and_pads(libs, name):
    symbol = libs.symbol(f"KiGen_FC:{name}")
    part = PART_OF[name]
    footprint = symbol.model.properties.get("Footprint", "")

    if part.footprint.count(":") == 1:
        assert footprint == part.footprint
        # Every pin has its pad and every pad its pin.
        # (A terminal drawn as several pieces repeats its number.)
        assert set(_pads(footprint)) == {pin.number for pin in symbol.model.pins}
    else:
        # No KiCad footprint yet: the field stays empty, not a guess.
        assert footprint == "" and "to be made" in part.footprint


@pytest.mark.parametrize("name", NAMES)
def test_pins_are_on_the_grid_and_apart(libs, name):
    pins = libs.symbol(f"KiGen_FC:{name}").model.pins
    points = {(round(pin.x, 4), round(pin.y, 4)) for pin in pins}

    for x, y in points:
        assert abs(x / 1.27 - round(x / 1.27)) < 1e-6 and abs(y / 1.27 - round(y / 1.27)) < 1e-6

    for a in points:
        for b in points:
            if a != b:
                assert max(abs(a[0] - b[0]), abs(a[1] - b[1])) >= 2.54 - 1e-6, (a, b)


@pytest.mark.kicad
def test_kicad_accepts_the_fc_symbols(libs, tmp_path):
    from test_symbol_gen import _kicad_cli, kicad_library_issues, wire_pin_to_pin

    cli = _kicad_cli()
    sch = Schematic("fc_symbols", libs, paper="A2")

    for name in NAMES:
        wire_pin_to_pin(sch, sch.place(f"KiGen_FC:{name}"), sch.place(f"KiGen_FC:{name}"), name.replace("-", "_"))

    assert kicad_library_issues(sch, tmp_path / "project", {"KiGen_FC": fc_symbols.LIBRARY_PATH}, cli) == []
