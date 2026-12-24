"""The flight controller's own footprints (designs/fc_h753_aio/footprints.py)
against the manufacturers' drawings, the symbols, and KiCad."""

from __future__ import annotations

import importlib.util
import shutil
import sys
from collections import Counter
from pathlib import Path

import pytest

from kigen.footprint_gen import check_board, footprint
from kigen.writer import SymbolLibraries

ROOT = Path(__file__).resolve().parents[1]
DESIGN = ROOT / "designs" / "fc_h753_aio"


def _load(name: str, file: str):
    spec = importlib.util.spec_from_file_location(name, DESIGN / file)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


fp = _load("fc_footprints", "footprints.py")
fc = _load("fc_parts", "parts.py")


def _copper(definition, number=None):
    return [p for p in definition.pads if p.is_copper and (number is None or p.number == number)]


def _apertures(definition):
    return [p for p in definition.pads if not p.number]


def test_committed_library_is_what_the_code_builds():
    built = fp.build()
    committed = {path.name: path.read_text(encoding="utf-8") for path in fp.LIBRARY_PATH.glob("*.kicad_mod")}

    assert built == committed, "stale: run python designs/fc_h753_aio/footprints.py"


def test_parts_and_symbols_name_these_footprints():
    names = {f"KiGen_FC:{d().name}" for d in fp.DEFINITIONS}
    libs = SymbolLibraries(DESIGN / "symbols")

    assert fc.PARTS["shunt"].footprint in names

    for key, symbol in (("baro", "BMP390"), ("fet", "BSZ018N04LS6")):
        assert fc.PARTS[key].footprint in names
        assert libs.symbol(f"KiGen_FC:{symbol}").model.properties["Footprint"] == fc.PARTS[key].footprint


@pytest.mark.parametrize("symbol, make", [("KiGen_FC:BMP390", fp.bmp390), ("KiGen_FC:BSZ018N04LS6", fp.tsdson8_fl),
                                          ("Device:R_Shunt", fp.wslp3921), ("Device:Crystal_GND24", fp.abm8aig)])
def test_every_pin_has_copper_and_every_pad_a_pin(symbol, make):
    libs = SymbolLibraries(DESIGN / "symbols", ROOT / "tests" / "fixtures" / "symbols")
    pins = {pin.number for pin in libs.symbol(symbol).model.pins}
    assert {pad.number for pad in _copper(make())} == pins


# -- BMP390: Bosch BST-BMP390-DS002-07 figure 26 -------------------------------------

# The bottom view as drawn: number -> (x, y) with y up, and the pad size.
BOSCH_BOTTOM_VIEW = {
    "1": (-0.25, 0.7625), "2": (0.25, 0.7625),
    "3": (0.7625, 0.5), "4": (0.7625, 0), "5": (0.7625, -0.5),
    "6": (0.25, -0.7625), "7": (-0.25, -0.7625),
    "8": (-0.7625, -0.5), "9": (-0.7625, 0), "10": (-0.7625, 0.5),
}


def test_bmp390_pads_are_the_bottom_view_seen_from_the_top():
    pads = {pad.number: pad for pad in _copper(fp.bmp390())}

    for number, (x, y) in BOSCH_BOTTOM_VIEW.items():
        # Seen from the top, x is mirrored; KiCad's y points down.
        assert (pads[number].x, pads[number].y) == (pytest.approx(-x), pytest.approx(-y)), number


def test_bmp390_pad_sizes_and_edge_distance():
    for pad in _copper(fp.bmp390()):
        side = abs(pad.x) > abs(pad.y)
        assert (pad.width, pad.height) == ((0.275, 0.250) if side else (0.250, 0.275)), pad.number
        # 0.100 mm from pad edge to body edge.
        outer = abs(pad.x) + pad.width / 2 if side else abs(pad.y) + pad.height / 2
        assert outer == pytest.approx(0.9)


def test_bmp390_pin1_is_at_the_marked_corner():
    """Bosch's top view marks pin 1 top right; pin 1 is the top pad nearer it."""
    pad = _copper(fp.bmp390(), "1")[0]
    assert pad.x > 0 and pad.y < 0 and abs(pad.y) > abs(pad.x)


# -- PG-TSDSON-8 FL: Infineon footprint drawing PG-TSDSON-8-25 ------------------------


def _box(pads):
    return (min(p.box[0] for p in pads), min(p.box[1] for p in pads),
            max(p.box[2] for p in pads), max(p.box[3] for p in pads))


def test_tsdson_terminal_outlines():
    d = fp.tsdson8_fl()
    drain = [p for p in _copper(d) if p.number in "5678"]
    source = [p for p in _copper(d) if p.number in "123"]
    gate = _copper(d, "4")

    assert _box(drain) == pytest.approx((-1.145, -1.9, 1.145, 0.46))
    assert _box(source) == pytest.approx((-1.145, 1.0, 0.495, 1.9))
    assert _box(gate) == pytest.approx((0.805, 1.0, 1.145, 1.9))
    # Copper areas: the drain body and four fingers; the source bar and three.
    assert sum(p.width * p.height for p in drain) == pytest.approx(2.29 * 1.71 + 4 * 0.34 * 0.65)
    assert sum(p.width * p.height for p in source) == pytest.approx(1.64 * 0.45 + 3 * 0.34 * 0.45)
    # Source bar to gate: the only gap between two terminals in a row.
    assert _box(gate)[0] - _box(source)[2] == pytest.approx(0.31)


def test_tsdson_fingers_sit_on_the_pin_pitch():
    d = fp.tsdson8_fl()
    fingers = {p.number: p.x for p in _copper(d) if p.width == pytest.approx(0.34) and p.height < 0.9}

    # Top view: pin 1 bottom left, 4 bottom right, 5 top right, 8 top left.
    assert fingers == pytest.approx({"1": -0.975, "2": -0.325, "3": 0.325, "5": 0.975, "6": 0.325,
                                     "7": -0.325, "8": -0.975})
    assert _copper(d, "4")[0].x == pytest.approx(0.975)


def test_tsdson_paste_is_infineons_apertures():
    d = fp.tsdson8_fl()
    apertures = _apertures(d)

    # 4 on the drain fingers, 3 on its body, 2 on the source bar, 3 on its
    # fingers, 1 on the gate.
    assert len(apertures) == 13
    assert all(p.radius == 0.075 for p in apertures)
    assert not any("F.Paste" in p.layers for p in _copper(d))

    # Each aperture lies on the copper of one terminal.
    def inside(a, pads):
        return any(p.box[0] - 1e-9 <= a.box[0] and a.box[2] <= p.box[2] + 1e-9 for p in pads) and \
            _box(pads)[1] - 1e-9 <= a.box[1] and a.box[3] <= _box(pads)[3] + 1e-9

    terminals = {"D": [p for p in _copper(d) if p.number in "5678"],
                 "S": [p for p in _copper(d) if p.number in "123"], "G": _copper(d, "4")}
    assert Counter(next(t for t, pads in terminals.items() if inside(a, pads)) for a in apertures) == \
        {"D": 7, "S": 5, "G": 1}


# -- KiCad -----------------------------------------------------------------------------


def _symbol_nets(symbol: str) -> dict[str, str]:
    """Pad number -> net: pins of one name share a net, as the schematic
    connects stacked pins."""
    pins = SymbolLibraries(DESIGN / "symbols").symbol(f"KiGen_FC:{symbol}").model.pins
    return {pin.number: pin.name for pin in pins}


def _board(tmp_path, nets_for_fet=None):
    placements = [
        (footprint(fp.bmp390()), 100, 100, _symbol_nets("BMP390")),
        (footprint(fp.tsdson8_fl()), 110, 100, nets_for_fet or _symbol_nets("BSZ018N04LS6")),
    ]
    path = tmp_path / "check.kicad_pcb"
    path.write_text(check_board(placements), encoding="utf-8")
    return path


@pytest.mark.kicad
def test_kicad_loads_the_library(tmp_path):
    from kigen.kicad_cli import _run
    from test_writer import _kicad_cli

    shutil.copytree(fp.LIBRARY_PATH, tmp_path / fp.LIBRARY_PATH.name)
    result = _run(_kicad_cli(), ["fp", "export", "svg", "-o", "out", fp.LIBRARY_PATH.name], tmp_path)

    expected = [d().name for d in fp.DEFINITIONS] + list(fp.DERIVED)
    assert sorted(p.stem for p in (tmp_path / "out").glob("*.svg")) == sorted(expected), \
        result.stdout + result.stderr


@pytest.mark.kicad
def test_kicad_drc_is_clean_with_the_symbols_nets(tmp_path):
    from kigen.kicad_cli import run_drc_json
    from test_writer import _kicad_cli

    report = run_drc_json(_board(tmp_path), cli=_kicad_cli())

    assert report["violations"] == []
    # Only the BMP390's three VSS pads wait for tracks; the MOSFET's pieces
    # of one terminal touch, so KiCad counts them connected.
    unconnected = {item["description"].split(" of ")[0] for u in report["unconnected_items"] for item in u["items"]}
    assert unconnected == {"Pad 3 [VSS]", "Pad 8 [VSS]", "Pad 9 [VSS]"}


@pytest.mark.kicad
def test_kicad_drc_sees_touching_pads_of_two_nets(tmp_path):
    """The check bites: a drain finger on its own net shorts to the drain."""
    from kigen.kicad_cli import run_drc_json
    from test_writer import _kicad_cli

    nets = dict(_symbol_nets("BSZ018N04LS6"), **{"6": "OTHER"})
    report = run_drc_json(_board(tmp_path, nets), cli=_kicad_cli())

    assert "shorting_items" in {v["type"] for v in report["violations"]}


# -- WSLP3921 shunt: Vishay doc 30176 solder pad dimensions ------------------------------


def test_wslp3921_power_pads_are_vishays():
    d = fp.wslp3921()
    one, four = _copper(d, "1")[0], _copper(d, "4")[0]

    assert (one.width, one.height) == (four.width, four.height) == (2.70, 6.20)   # d x b
    assert four.box[0] - one.box[2] == pytest.approx(5.60)                     # l
    assert d.body == (10.0, 5.20)                                              # L x W


def test_wslp3921_kelvin_pads_touch_their_power_pads_only():
    d = fp.wslp3921()
    pads = {p.number: p for p in _copper(d)}

    assert d.net_ties == [("1", "2"), ("3", "4")]
    # Each sense pad starts at its power pad's inner edge, under the element:
    # copper only, no mask opening or paste.
    assert pads["2"].box[0] == pytest.approx(pads["1"].box[2])
    assert pads["3"].box[2] == pytest.approx(pads["4"].box[0])
    assert pads["2"].layers == pads["3"].layers == ("F.Cu",)
    assert pads["3"].box[0] - pads["2"].box[2] > 4


SHUNT_NETS = {"1": "GND", "2": "ISNS_P", "3": "ISNS_N", "4": "BAT_N"}   # schematic.power()


@pytest.mark.kicad
def test_kicad_drc_accepts_the_kelvin_net_ties(tmp_path):
    """With the schematic's four nets, the touching sense pads are allowed
    by the net tie; without it, DRC reports both shorts."""
    import dataclasses

    from kigen.kicad_cli import run_drc_json
    from test_writer import _kicad_cli

    for name, definition, shorts in (("tied", fp.wslp3921(), 0),
                                     ("untied", dataclasses.replace(fp.wslp3921(), net_ties=[]), 2)):
        folder = tmp_path / name
        folder.mkdir()
        path = folder / "shunt.kicad_pcb"
        path.write_text(check_board([(footprint(definition), 100, 100, SHUNT_NETS)]), encoding="utf-8")
        report = run_drc_json(path, cli=_kicad_cli())
        found = [v["type"] for v in report["violations"]]

        assert found.count("shorting_items") == shorts, (name, found)
        if not shorts:
            assert found == [] and report["unconnected_items"] == []


# -- ABM8AIG crystal: Abracon recommended land pattern ------------------------------------


def test_abm8aig_pads_are_abracons():
    pads = {p.number: p for p in _copper(fp.abm8aig())}

    assert all((p.width, p.height) == (1.4, 1.2) for p in pads.values())
    assert pads["2"].x - pads["1"].x == pytest.approx(2.2)
    assert pads["1"].y - pads["4"].y == pytest.approx(1.6)
    # Top view: 1 bottom left, 2 bottom right, 3 top right, 4 top left (y down).
    assert pads["1"].x < 0 < pads["1"].y and pads["3"].x > 0 > pads["3"].y
    assert fc.PARTS["hse"].footprint == "KiGen_FC:" + fp.abm8aig().name


# -- Battery and motor solder pads: sized from the wire ---------------------------------


@pytest.mark.parametrize("make, gauge, count", [(fp.battery_pads, 12, 2), (fp.motor_pads, 16, 3)])
def test_wire_pads_follow_the_gauge(make, gauge, count):
    d = fp.awg_diameter_mm(gauge)
    pads = _copper(make())

    assert [p.number for p in pads] == [str(i) for i in range(1, count + 1)]
    assert all(p.width >= 2 * d - 0.05 and p.height >= 4 * d - 0.05 for p in pads)
    assert all(p.layers == ("F.Cu", "F.Mask") for p in pads)               # hand soldered: no paste
    gaps = [b.box[0] - a.box[2] for a, b in zip(pads, pads[1:])]
    assert min(gaps) >= max(d, 1.0) - 0.05


def test_awg_diameters():
    assert fp.awg_diameter_mm(12) == pytest.approx(2.053, abs=0.002)
    assert fp.awg_diameter_mm(16) == pytest.approx(1.291, abs=0.002)


def test_derived_footprints_are_kicads_with_the_named_change():
    """The HSOP without its far pad: KiCad's footprint, the B.Cu-only pad
    gone, every other item as KiCad has it (name and description aside)."""
    from kigen import pcb
    from kigen.sexpr import dumps, parse

    for name, (source, _description, _change) in fp.DERIVED.items():
        library = source.partition(":")[0]
        original = pcb.load_footprint(source, {library: fp.KICAD_COPIES / f"{library}.pretty"})
        made = parse((fp.LIBRARY_PATH / f"{name}.kicad_mod").read_text(encoding="utf-8"))
        assert made.items[1].value == name

        def items(node, drop_far):
            kept = []
            for item in node.items[2:]:
                head = pcb._head(item)
                if head == "descr":
                    continue
                if drop_far and head == "pad" and \
                        [a.value for a in pcb._child(item, "layers").items[1:]] == ["B.Cu"]:
                    continue
                kept.append(dumps(item))
            return kept

        assert items(made, False) == items(original, True)
        far = [item for item in original.items if pcb._head(item) == "pad"
               and [a.value for a in pcb._child(item, "layers").items[1:]] == ["B.Cu"]]
        assert len(far) == 1                      # the exposed pad's copy
        assert not any(pcb._head(item) == "pad" and "B.Cu" == pcb._child(item, "layers").items[1].value
                       and len(pcb._child(item, "layers").items) == 2 for item in made.items)

