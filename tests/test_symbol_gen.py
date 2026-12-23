"""Generated library symbols (kigen.symbol_gen): pins as given, on the grid,
loadable by KiGen and accepted by KiCad."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from kigen.symbol_gen import PinDef, SymbolDef, SymbolError, box_symbol, library, symbol_from_template
from kigen.writer import Schematic, SymbolLibraries

SYMBOLS = Path(__file__).parent / "fixtures" / "symbols"

PINS = [
    PinDef("1", "VCC", "power_in"),
    PinDef("2", "IN", "input"),
    PinDef("3", "OUT", "output"),
    PinDef("4", "GND", "power_in"),
    PinDef("5", "GND", "power_in"),
    PinDef("6", "EN", "input"),
]
LAYOUT = {"left": ["2", None, "6"], "right": ["3"], "top": ["1"], "bottom": ["4", "5"]}


def _example(**changes) -> SymbolDef:
    values = dict(name="TEST_IC", reference="U", pins=list(PINS), layout=dict(LAYOUT),
                  footprint="Package_SO:SOIC-8_3.9x4.9mm_P1.27mm", description="test")
    values.update(changes)
    return SymbolDef(**values)


def _load(tmp_path, *nodes) -> SymbolLibraries:
    path = tmp_path / "Gen.kicad_sym"
    path.write_text(library(list(nodes)), encoding="utf-8")
    return SymbolLibraries(path)


def test_box_symbol_has_every_pin_as_given(tmp_path):
    symbol = _load(tmp_path, box_symbol(_example())).symbol("Gen:TEST_IC")
    pins = {pin.number: pin for pin in symbol.model.pins}

    assert sorted(pins) == ["1", "2", "3", "4", "5", "6"]
    assert {number: pins[number].name for number in pins} == {pin.number: pin.name for pin in PINS}
    assert symbol.model.properties["Footprint"] == "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm"
    assert symbol.model.properties["Reference"] == "U"

    # Visible pins keep their type; the second GND is stacked on the first,
    # hidden and passive, so it joins the first pin's net by position only.
    assert [(pins[n].electrical_type, pins[n].hidden) for n in "12346"] == [
        ("power_in", False), ("input", False), ("output", False), ("power_in", False), ("input", False),
    ]
    assert (pins["5"].electrical_type, pins["5"].hidden) == ("passive", True)
    assert (pins["5"].x, pins["5"].y) == (pins["4"].x, pins["4"].y)


def test_pins_are_on_their_sides_and_on_the_grid(tmp_path):
    pins = {pin.number: pin for pin in _load(tmp_path, box_symbol(_example())).symbol("Gen:TEST_IC").model.pins}

    # Pin rotation points from the connection point into the body.
    assert pins["2"].x < 0 and pins["2"].rotation == 0
    assert pins["3"].x > 0 and pins["3"].rotation == 180
    assert pins["1"].y > 0 and pins["1"].rotation == 270
    assert pins["4"].y < 0 and pins["4"].rotation == 90
    # The gap in the left column: EN is two grid steps below IN.
    assert pins["2"].y - pins["6"].y == pytest.approx(2 * 2.54)

    for pin in pins.values():
        assert round(pin.x / 1.27, 6) == round(pin.x / 1.27) and round(pin.y / 1.27, 6) == round(pin.y / 1.27)


def test_layout_must_place_every_pin_once():
    with pytest.raises(SymbolError, match="missing \\['6'\\]"):
        box_symbol(_example(layout={"left": ["2"], "right": ["3"], "top": ["1"], "bottom": ["4", "5"]}))

    with pytest.raises(SymbolError, match="twice \\['2'\\]"):
        box_symbol(_example(layout={**LAYOUT, "right": ["3", "2"]}))

    with pytest.raises(SymbolError, match="unknown \\['9'\\]"):
        box_symbol(_example(layout={**LAYOUT, "right": ["3", "9"]}))

    with pytest.raises(SymbolError, match="unknown type"):
        box_symbol(_example(pins=[*PINS[:5], PinDef("6", "EN", "inputt")]))

    with pytest.raises(SymbolError, match="listed twice"):
        box_symbol(_example(pins=[*PINS, PinDef("6", "X", "input")]))


def test_generation_is_deterministic():
    assert library([box_symbol(_example())]) == library([box_symbol(_example())])


def test_template_symbol_takes_the_new_pins(tmp_path):
    """KiCad's MOSFET drawing with a pin table of another 8-pin package."""
    template = SymbolLibraries(SYMBOLS).symbol("Transistor_FET:CSD17581Q3A").node
    pins = [PinDef("1", "G", "input"), *(PinDef(str(n), "S", "passive") for n in (2, 3, 4)),
            *(PinDef(str(n), "D", "passive") for n in (5, 6, 7, 8))]
    node = symbol_from_template(template, SymbolDef(name="FET", reference="Q", pins=pins, layout={},
                                                    footprint="X:Y", description="a FET"))
    symbol = _load(tmp_path, node).symbol("Gen:FET")
    by_number = {pin.number: pin for pin in symbol.model.pins}

    assert sorted(by_number, key=int) == [str(n) for n in range(1, 9)]
    assert [n for n, pin in sorted(by_number.items()) if not pin.hidden] == ["1", "2", "5"]
    assert by_number["1"].name == "G" and by_number["1"].x < 0
    assert {(by_number[n].x, by_number[n].y) for n in "234"} == {(by_number["2"].x, by_number["2"].y)}
    assert symbol.model.properties["Value"] == "FET"
    assert symbol.model.properties["Footprint"] == "X:Y"

    with pytest.raises(SymbolError, match="visible pins"):
        symbol_from_template(template, SymbolDef(name="F", reference="Q", layout={},
                                                 pins=[PinDef("1", "GATE", "input")]))


def _kicad_cli():
    from kigen.kicad_cli import find_kicad_cli

    cli = find_kicad_cli()

    if cli is None:
        pytest.skip("kicad-cli not available (set KIGEN_KICAD_CLI)")

    return cli


def wire_pin_to_pin(sch: Schematic, first, second, prefix: str) -> None:
    """Two copies of one symbol, each drawn pin wired to the same pin of
    the other copy: one net per pin position, and stacked pins share their
    visible pin's net, as KiCad connects them."""
    stacks: dict[tuple[float, float], list[str]] = {}

    for pin in first.symbol.model.pins:
        stacks.setdefault((pin.x, pin.y), []).append(pin.number)

    for numbers in stacks.values():
        sch.connect(f"{prefix}_{numbers[0]}", *(part[number] for number in numbers for part in (first, second)))


def kicad_library_issues(sch: Schematic, directory: Path, libraries: dict[str, Path], cli) -> list:
    """Save ``sch`` as a project whose sym-lib-table names ``libraries``,
    check that KiCad reads the nets KiGen intended, and return KiCad's
    library violations (a cached symbol differing from its library, a
    library that does not load).  Other ERC findings are expected: the
    test circuits join like pins, so inputs are undriven."""
    from kigen.kicad_cli import run_erc_json

    directory.mkdir(parents=True, exist_ok=True)
    path = sch.save(directory / f"{sch.name}.kicad_sch", project=True)

    for name, file in libraries.items():
        shutil.copy(file, directory / f"{name}.kicad_sym")

    (directory / "sym-lib-table").write_text(
        "(sym_lib_table\n  (version 7)\n"
        + "".join(
            f'  (lib (name "{name}")(type "KiCad")(uri "${{KIPRJMOD}}/{name}.kicad_sym")(options "")(descr ""))\n'
            for name in libraries
        )
        + ")\n"
    )
    verification = sch.verify(kicad=True, cli=cli)
    assert verification.kicad_checked
    assert not verification.net_problems, verification.net_problems
    assert not verification.unassigned_pins, verification.unassigned_pins
    assert not verification.kicad_netlist_differences, verification.kicad_netlist_differences

    report = json.loads(run_erc_json(path, directory / "erc.json", cli=cli).read_text())
    assert report["kicad_version"].startswith("9.")
    return [
        (violation["type"], violation["description"])
        for sheet in report["sheets"]
        for violation in sheet["violations"]
        if violation["type"].startswith("lib_")
    ]


@pytest.mark.kicad
def test_kicad_accepts_generated_symbols(tmp_path):
    cli = _kicad_cli()
    template = SymbolLibraries(SYMBOLS).symbol("Transistor_FET:CSD17581Q3A").node
    fet = symbol_from_template(template, SymbolDef(
        name="FET", reference="Q", layout={},
        pins=[*(PinDef(str(n), "S", "passive") for n in (1, 2, 3)), PinDef("4", "G", "input"),
              *(PinDef(str(n), "D", "passive") for n in (5, 6, 7, 8))],
    ))
    lib_file = tmp_path / "Gen.kicad_sym"
    lib_file.write_text(library([box_symbol(_example()), fet]), encoding="utf-8")
    libs = SymbolLibraries(lib_file, SYMBOLS)
    sch = Schematic("gen", libs)
    wire_pin_to_pin(sch, sch.place("Gen:TEST_IC"), sch.place("Gen:TEST_IC"), "IC")
    wire_pin_to_pin(sch, sch.place("Gen:FET"), sch.place("Gen:FET"), "Q")

    assert kicad_library_issues(sch, tmp_path / "project", {"Gen": lib_file}, cli) == []

    # Control: KiCad does compare the library with the schematic's copy (a
    # moved pin is a mismatch; it does not compare pin names).
    moved = tmp_path / "moved.kicad_sym"
    text = lib_file.read_text(encoding="utf-8")
    start = text.index("(at ", text.index('(pin input line'))
    moved.write_text(text[:start] + "(at -30.48 10.16 0)" + text[text.index(")", start) + 1:], encoding="utf-8")
    issues = kicad_library_issues(sch, tmp_path / "moved", {"Gen": moved}, cli)

    assert {kind for kind, _ in issues} == {"lib_symbol_mismatch"}


def test_field_text_ends_before_top_and_bottom_pins(tmp_path):
    """A long Value under a narrow box must not run under its bottom pins
    (whose wires leave downwards); the same for the Reference above."""
    from kigen.symbol_gen import CHAR_WIDTH

    pins = [PinDef("1", "A", "input"), PinDef("2", "B", "input"), PinDef("3", "VCC", "power_in"),
            PinDef("4", "GND", "power_in")]
    layout = {"left": ["1"], "right": ["2"], "top": ["3"], "bottom": ["4"]}
    definition = _example(pins=pins, layout=layout, value="A_LONG_PART_NUMBER", reference="LONGREF")
    symbol = _load(tmp_path, box_symbol(definition)).symbol("Gen:TEST_IC")
    by_number = {pin.number: pin for pin in symbol.model.pins}
    fields = {}

    for prop in symbol.node.items:
        if getattr(prop, "items", None) and prop.items[0].value == "property":
            at = next(item for item in prop.items if getattr(item, "items", None) and item.items[0].value == "at")
            text = str(prop)
            fields[prop.items[1].value] = (float(at.items[1].value), "right" in text, prop.items[2].value)

    for name, pin, extra in (("Value", "4", ""), ("Reference", "3", "00")):
        x, right, text = fields[name]
        width = len(text + extra) * CHAR_WIDTH
        start, end = (x - width, x) if right else (x, x + width)
        assert end < by_number[pin].position[0] or start > by_number[pin].position[0], name
