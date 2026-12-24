"""kigen.pcb: placing KiCad 9 footprints on a board, checked against
pcbnew's own placement of the same footprints."""

import json
from pathlib import Path

import pytest

from kigen import pcb
from kigen.netlist import Netlist, NetlistComponent, NetlistNet, NetlistNode
from kigen.sexpr import Atom, ListNode, parse

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures" / "pcb"
FOOTPRINTS = ROOT / "designs" / "fc_h753_aio" / "footprints"
LIBRARIES = {p.stem: p for p in (FOOTPRINTS / "kicad9").glob("*.pretty")}
LIBRARIES["KiGen_FC"] = FOOTPRINTS / "KiGen_FC.pretty"
# Footprints the design no longer uses but the pcbnew cases keep (THT).
LIBRARIES["Capacitor_THT"] = Path(__file__).parent / "fixtures" / "footprints" / "Capacitor_THT.pretty"
CASES = json.loads((FIXTURES / "pcbnew_placements.json").read_text())


def _reference(fp):
    return next(p.items[2].value for p in pcb._children(fp, "property") if p.items[1].value == "Reference")


@pytest.fixture(scope="module")
def pcbnew_footprints():
    board = parse((FIXTURES / "pcbnew_placements.kicad_pcb").read_text(encoding="utf-8"))
    return {_reference(fp): fp for fp in pcb._children(board, "footprint")}


_IGNORED = {"uuid", "path", "sheetname", "sheetfile", "model", "embedded_fonts", "net", "pinfunction", "pintype"}


def _canonical(node):
    """Items as comparable values: numbers rounded to 0.01 um (pcbnew
    stores nm and rounds a rotated text's offset), UUIDs and links
    dropped, and item order ignored (KiCad sorts graphics when it saves)."""
    def walk(item):
        if isinstance(item, Atom):
            if item.value == "F&B.Cu":
                # A footprint pcbnew loads outside a board writes its NPTH
                # layers as *.Cu; on a board (and in the library) they stay
                # F&B.Cu, which KiCad's DRC library check confirms.
                return "*.Cu"
            try:
                return pcb.fmt(round(float(item.value), 5))
            except ValueError:
                return item.value
        return [walk(child) for child in item.items if pcb._head(child) not in _IGNORED]

    return sorted(json.dumps(walk(item)) for item in node.items[2:] if pcb._head(item) not in _IGNORED)


@pytest.mark.parametrize("index", range(len(CASES)), ids=[f"{c[1]}@{c[2]}{'-back' if c[3] else ''}" for c in CASES])
def test_placement_matches_pcbnew(index, pcbnew_footprints):
    library, name, angle, back = CASES[index]
    ref = f"U{index + 1}"
    lib_id = f"{library}:{name}"
    library_fp = pcb.load_footprint(lib_id, LIBRARIES)
    fields = {p.items[1].value: p.items[2].value for p in pcb._children(library_fp, "property")}
    component = NetlistComponent(ref=ref, value=name, datasheet=fields.get("Datasheet", ""),
                                 description=fields.get("Description", ""))

    mine = pcb.place_footprint(library_fp, lib_id, component, pcb.Placement(ref, 20 + 30 * index, 40, angle, back), {})

    assert _canonical(mine) == _canonical(pcbnew_footprints[ref])


def test_cases_cover_both_sides_odd_angles_tht_npth_and_zones():
    names = {(c[1], c[3]) for c in CASES}
    assert any(back for _, back in names) and any(not back for _, back in names)
    assert {c[2] % 90 for c in CASES} - {0}, "an angle off the 90-degree grid"
    texts = {name: (LIBRARIES[lib] / f"{name}.kicad_mod").read_text() for lib, name, _, _ in CASES}
    assert any(" thru_hole " in t for t in texts.values())
    assert any("np_thru_hole" in t for t in texts.values())
    assert any("(zone" in t for t in texts.values())
    assert any("net_tie_pad_groups" in t for t in texts.values())


# ---------------------------------------------------------------------------
# Small rules
# ---------------------------------------------------------------------------


def test_numbers_are_written_as_kicad_writes_them():
    assert pcb.fmt(10.0) == "10"
    assert pcb.fmt(-0.825) == "-0.825"
    assert pcb.fmt(1e-9) == "0"
    assert pcb.fmt(-1e-9) == "0"
    assert pcb.fmt(3.8999999999) == "3.9"


def test_rotation_is_counter_clockwise_on_screen():
    x, y = pcb.rotate(1, 0, 90)
    assert (round(x, 9), round(y, 9)) == (0, -1)  # +x turns to screen-up (-y)


def test_back_side_angles_and_layers():
    """A pad at library angle 30 on a footprint flipped and shown at 90:
    stored pad angle is 90 - 30; a text at 0 is stored at 180 + 90."""
    library_fp = parse("""(footprint "T" (layer "F.Cu")
        (property "Reference" "REF**" (at 0 -1 0) (layer "F.SilkS") (effects (font (size 1 1) (thickness 0.15))))
        (property "Value" "T" (at 0 1 0) (layer "F.Fab") (effects (font (size 1 1) (thickness 0.15))))
        (attr smd)
        (fp_line (start -1 -0.5) (end 1 -0.5) (stroke (width 0.12) (type solid)) (layer "F.SilkS"))
        (pad "1" smd roundrect (at -1 0.25 30) (size 1 0.5) (layers "F.Cu" "F.Paste" "F.Mask")
             (roundrect_rratio 0.25) (chamfer_ratio 0.2) (chamfer top_left)))""")
    fp = pcb.place_footprint(library_fp, "L:T", NetlistComponent(ref="X1"), pcb.Placement("X1", 5, 6, 90, True), {})

    assert pcb._child(fp, "layer").items[1].value == "B.Cu"
    assert [a.value for a in pcb._child(fp, "at").items[1:]] == ["5", "6", "90"]
    pad = pcb._child(fp, "pad")
    assert [a.value for a in pcb._child(pad, "at").items[1:]] == ["-1", "-0.25", "60"]
    assert [a.value for a in pcb._child(pad, "layers").items[1:]] == ["B.Cu", "B.Mask", "B.Paste"]
    assert [a.value for a in pcb._child(pad, "chamfer").items[1:]] == ["bottom_left"]
    line = pcb._child(fp, "fp_line")
    assert [a.value for a in pcb._child(line, "start").items[1:]] == ["-1", "0.5"]
    assert pcb._child(line, "layer").items[1].value == "B.SilkS"
    ref = pcb._children(fp, "property")[0]
    assert [a.value for a in pcb._child(ref, "at").items[1:]] == ["0", "1", "-90"]
    assert pcb._child(pcb._child(ref, "effects"), "justify").items[1].value == "mirror"


# ---------------------------------------------------------------------------
# Boards from netlists
# ---------------------------------------------------------------------------


def _netlist():
    nets = [
        NetlistNet("+3V3", [NetlistNode("R1", "1", None, "passive"), NetlistNode("C1", "1", None, "passive")]),
        NetlistNet("GND", [NetlistNode("C1", "2", None, "passive")]),
        NetlistNet("/sig/OUT", [NetlistNode("R1", "2", None, "passive")]),
    ]
    components = [
        NetlistComponent(ref="R1", value="10k", footprint="Resistor_SMD:R_0402_1005Metric",
                         uuid_path="/aaaa/1111", sheet_path="/sig/", sheet_file="sig.kicad_sch",
                         fields={"MPN": "RC0402"}),
        NetlistComponent(ref="C1", value="100n", footprint="Capacitor_SMD:C_0402_1005Metric",
                         uuid_path="/2222", sheet_path="/", sheet_file="top.kicad_sch"),
    ]
    return Netlist(nets=nets, components=components)


def _board(**placements):
    board = pcb.Board(stackup=_stackup(), width=20, height=10, corner_radius=1)
    pcb.build_board(_netlist(), {"R1": pcb.Placement("R1", 105, 105), "C1": pcb.Placement("C1", 110, 105, 90, True),
                                 **placements}, LIBRARIES, board)
    return board


def _stackup(count=4):
    return pcb.Stackup([pcb.CopperLayer(n) for n in pcb.copper_names(count)],
                       [pcb.Dielectric("core" if i % 2 else "prepreg", 0.2) for i in range(count - 1)])


def test_pads_get_the_nets_of_their_pins():
    board = _board()
    nets = {}
    for fp in board.footprints:
        for pad in pcb._children(fp, "pad"):
            net = pcb._child(pad, "net")
            nets[(_reference(fp), pad.items[1].value)] = (net.items[1].value, net.items[2].value)

    assert board.nets == ["+3V3", "GND", "/sig/OUT"]
    assert nets == {("R1", "1"): ("1", "+3V3"), ("R1", "2"): ("3", "/sig/OUT"),
                    ("C1", "1"): ("1", "+3V3"), ("C1", "2"): ("2", "GND")}


def test_footprints_link_to_their_symbols():
    r1 = next(fp for fp in _board().footprints if _reference(fp) == "R1")
    assert pcb._child(r1, "path").items[1].value == "/aaaa/1111"
    assert pcb._child(r1, "sheetname").items[1].value == "/sig/"
    assert pcb._child(r1, "sheetfile").items[1].value == "sig.kicad_sch"
    fields = {p.items[1].value: p.items[2].value for p in pcb._children(r1, "property")}
    assert fields["Value"] == "10k" and fields["MPN"] == "RC0402"


def test_a_pin_without_a_pad_is_an_error():
    netlist = _netlist()
    netlist.nets[1].nodes.append(NetlistNode("R1", "3", None, "passive"))
    with pytest.raises(ValueError, match=r"R1: pins \['3'\] have no pad"):
        pcb.build_board(netlist, {"R1": pcb.Placement("R1", 0, 0), "C1": pcb.Placement("C1", 5, 0)},
                        LIBRARIES, pcb.Board(stackup=_stackup(), width=10, height=10))


def test_every_component_needs_a_placement():
    with pytest.raises(ValueError, match="no placement for C1"):
        pcb.build_board(_netlist(), {"R1": pcb.Placement("R1", 0, 0)}, LIBRARIES,
                        pcb.Board(stackup=_stackup(), width=10, height=10))


def test_board_text_is_deterministic_and_parses():
    first, second = pcb.board_text(_board()), pcb.board_text(_board())
    assert first == second
    root = parse(first)
    assert pcb._head(root) == "kicad_pcb"
    assert [n.items[2].value for n in pcb._children(root, "net")] == ["", "+3V3", "GND", "/sig/OUT"]
    layers = [entry.items[1].value for entry in pcb._child(root, "layers").items[1:]]
    assert layers[:4] == ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"]


def test_stackup_thickness_and_shape():
    stackup = _stackup(6)
    assert stackup.thickness == pytest.approx(6 * 0.07 + 5 * 0.2 + 0.02)
    with pytest.raises(ValueError):
        pcb.Stackup([pcb.CopperLayer("F.Cu")], [])
    with pytest.raises(ValueError):
        pcb.Stackup([pcb.CopperLayer(n) for n in ("F.Cu", "In1.Cu", "B.Cu")], [pcb.Dielectric("core", 1)] * 2)


def test_rounded_outline_is_closed():
    board = pcb.Board(stackup=_stackup(), width=36, height=36, corner_radius=2.5, origin=(100, 100))
    ends = []
    for item in pcb._outline(board):
        start = tuple(float(v.value) for v in pcb._child(item, "start").items[1:])
        end = tuple(float(v.value) for v in pcb._child(item, "end").items[1:])
        ends.append((start, end))
    for (_, end), (start, _) in zip(ends, ends[1:] + ends[:1]):
        assert end == pytest.approx(start)


def test_courtyard_box_and_placed_box():
    library_fp = pcb.load_footprint("Resistor_SMD:R_0402_1005Metric", LIBRARIES)
    box = pcb.courtyard_box(library_fp)
    assert box == pytest.approx((-0.93, -0.47, 0.93, 0.47))
    assert pcb.placed_box(box, pcb.Placement("R", 10, 20, 90)) == pytest.approx((9.53, 19.07, 10.47, 20.93))
