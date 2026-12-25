"""The placer's rules, on small hand-made footprints: courtyards, the
board edge, holes and the far side, decoupling pins, refinement."""

from __future__ import annotations

import math

import pytest

from kigen import pcb
from kigen.netlist import Netlist, NetlistComponent, NetlistNet, NetlistNode
from kigen.placement import Footprint, Placer, PlacementError, served_pins, silk_box
from kigen.sexpr import parse

OUTLINE = (0.0, 0.0, 20.0, 20.0)


def _chip(ref: str, half: float = 1.0) -> Footprint:
    """A two-pad part, courtyard ``2 half`` x ``half`` (half-height), pads at x = +-half/2."""
    return Footprint(ref, "T:chip", (-half, -half / 2, half, half / 2),
                     [("1", -half / 2, 0.0), ("2", half / 2, 0.0)],
                     copper=[((-half / 2 - 0.2, -0.2, -half / 2 + 0.2, 0.2), True, False),
                             ((half / 2 - 0.2, -0.2, half / 2 + 0.2, 0.2), True, False)])


def _ic(ref: str, pins: int = 4) -> Footprint:
    """A 4 x 4 mm part with ``pins`` pads down its left side."""
    pads = [(str(i + 1), -1.5, -1.5 + i) for i in range(pins)]
    copper = [((x - 0.2, y - 0.2, x + 0.2, y + 0.2), True, False) for _, x, y in pads]
    return Footprint(ref, "T:ic", (-2.0, -2.0, 2.0, 2.0), pads, copper=copper)


def _netlist(nets: dict[str, list[tuple[str, str, str]]], sheets: dict[str, str] | None = None) -> Netlist:
    """nets: name -> [(ref, pin, pintype)]."""
    refs = sorted({ref for nodes in nets.values() for ref, _, _ in nodes})
    sheets = sheets or {}
    components = [NetlistComponent(ref=r, sheet_path=sheets.get(r, "/")) for r in refs]
    return Netlist([NetlistNet(name, [NetlistNode(ref, pin, pintype=kind) for ref, pin, kind in nodes])
                    for name, nodes in nets.items()], components)


def _placer(footprints, netlist=None, **kw) -> Placer:
    return Placer(OUTLINE, {f.ref: f for f in footprints}, netlist, grid=0.25, **kw)


# -- fitting ----------------------------------------------------------------------


def test_courtyards_on_one_side_may_not_overlap_but_sides_are_separate():
    placer = _placer([_chip("A"), _chip("B"), _chip("C")])
    placer.fix("A", 5, 5)
    with pytest.raises(PlacementError, match="overlaps A"):
        placer.fix("B", 6, 5)
    placer.fix("C", 5, 5, back=True)          # under A: allowed
    placer.fix("B", 7.0, 5)                    # boxes touching edge to edge: allowed
    assert placer.overlaps() == []


def test_the_usable_area_is_the_outline_less_the_margin():
    placer = _placer([_chip("A")], margin=0.5)
    assert placer.fits("A", pcb.Placement("A", 1.5, 5, 0, False)) is None
    assert placer.fits("A", pcb.Placement("A", 1.4, 5, 0, False)) == "outside the board"


def test_keepouts_bind_the_sides_they_name():
    placer = _placer([_chip("A"), _chip("B")], keepouts=[((4, 4, 6, 6), "F")])
    assert placer.fits("A", pcb.Placement("A", 5, 5, 0, False)) == "in a keep-out"
    assert placer.fits("B", pcb.Placement("B", 5, 5, 0, True)) is None


def test_rotation_turns_the_box():
    placer = _placer([_chip("A", half=2.0)])
    assert placer.box_of("A", pcb.Placement("A", 10, 10, 90, False)) == pytest.approx((9, 8, 11, 12))


def test_flush_puts_the_placed_box_against_the_edge():
    placer = _placer([_chip("A", half=2.0)], margin=0.1)
    p = placer.flush("A", x=10, bottom=True, rotation=90, back=True)
    assert placer.box_of("A")[3] == pytest.approx(19.9)
    assert p.back and p.rotation == 90


@pytest.mark.parametrize("edge, back", [(e, b) for e in ("left", "right", "top", "bottom") for b in (False, True)])
def test_facing_turns_plus_y_to_the_edge(edge, back):
    from kigen.placement import pad_position
    placer = _placer([])
    rotation = placer.facing(edge, back)
    x, y = pad_position(Footprint("", "", (0, 0, 0, 0), []), 0, 1, pcb.Placement("", 0, 0, rotation, back))
    assert (round(x), round(y)) == {"left": (-1, 0), "right": (1, 0), "top": (0, -1), "bottom": (0, 1)}[edge]


def test_an_edge_line_lands_on_the_board_edge():
    """A receptacle whose drawing puts the board edge at footprint y = 3:
    that line is on the edge, the courtyard may overhang it."""
    usb = Footprint("J", "T:usb", (-4, -4, 4, 4), [("1", 0, -2)])
    placer = _placer([usb])
    p = placer.at_edge("J", "bottom", 10, edge_line=3.0)
    assert (p.x, p.y) == (10, 17)
    assert placer.box_of("J")[3] == pytest.approx(21)   # past the edge


# -- the far side --------------------------------------------------------------------


def _lib(text: str):
    return parse(text)


THT = """(footprint "T:tht" (layer "F.Cu")
  (fp_rect (start -1 -1) (end 1 1) (layer "F.CrtYd"))
  (pad "1" thru_hole circle (at 0 0) (size 1 1) (drill 0.6) (layers "*.Cu" "*.Mask")))"""

VIAS = """(footprint "T:vias" (layer "F.Cu")
  (fp_rect (start -2 -2) (end 2 2) (layer "F.CrtYd"))
  (pad "9" smd rect (at 0 0) (size 2 2) (layers "F.Cu" "F.Mask"))
  (pad "9" thru_hole circle (at 0.5 0.5) (size 0.6 0.6) (drill 0.3) (layers "*.Cu"))
  (pad "9" smd rect (at 0 0) (size 2.5 2.5) (layers "B.Cu")))"""

NO_FAR = VIAS.replace('\n  (pad "9" smd rect (at 0 0) (size 2.5 2.5) (layers "B.Cu"))', "")


def test_a_lead_through_the_board_reserves_the_far_side():
    tht = Footprint.from_node("J", "T:tht", _lib(THT))
    assert tht.through                      # the lead: courtyard-like on the far side
    placer = _placer([tht, _chip("C")])
    placer.fix("J", 10, 10)
    assert placer.fits("C", pcb.Placement("C", 10, 10, 0, True)).startswith("overlaps J")


def test_a_tented_via_needs_only_copper_clearance_on_the_far_side():
    vias = Footprint.from_node("U", "T:vias", _lib(NO_FAR))
    assert not vias.through
    placer = _placer([vias, _chip("C"), _chip("D")])
    placer.fix("U", 10, 10, back=True)        # the via comes through at (10.5, 9.5): y mirrored
    # A part over the via but with its pads clear of it fits; one with a pad on it does not.
    assert placer.fits("C", pcb.Placement("C", 10.5, 12.0, 0, False)) is None
    assert "copper meets U" in placer.fits("D", pcb.Placement("D", 11.0, 9.5, 0, False))


def test_far_copper_reserves_the_far_side_only_when_it_is_open():
    tented = Footprint.from_node("U", "T:vias", _lib(VIAS))
    assert not tented.through                # KiCad's HSOP: the far pad under mask
    assert any(far and not own for _, own, far in tented.copper)
    open_pad = Footprint.from_node("U", "T:vias", _lib(VIAS.replace('(layers "B.Cu"))', '(layers "B.Cu" "B.Mask"))')))
    assert open_pad.through
    placer = _placer([open_pad, _chip("C")])
    placer.fix("U", 10, 10)
    assert placer.fits("C", pcb.Placement("C", 10, 10, 0, True)) is not None


def test_silk_grows_the_box_by_half_the_gap():
    node = _lib("""(footprint "T:s" (layer "F.Cu")
      (fp_rect (start -1 -1) (end 1 1) (layer "F.CrtYd"))
      (fp_line (start -1.5 0) (end 1.5 0) (stroke (width 0.1)) (layer "F.SilkS")))""")
    assert silk_box(node) == pytest.approx((-1.55, -0.05, 1.55, 0.05))
    assert Footprint.from_node("S", "T:s", node, silk_gap=0.2).box == pytest.approx((-1.65, -1, 1.65, 1))


# -- searching ------------------------------------------------------------------------


def test_place_near_takes_the_nearest_free_spot():
    placer = _placer([_chip("A"), _chip("B")])
    placer.fix("A", 10, 10)
    p = placer.place_near("B", (10, 10), sides=(False,), rotations=(0,))
    assert math.hypot(p.x - 10, p.y - 10) == pytest.approx(1.0)   # beside A, boxes touching
    assert placer.overlaps() == []


def test_place_near_reports_no_room():
    placer = _placer([_ic("U"), _chip("C", half=12)])
    with pytest.raises(PlacementError, match="no room"):
        placer.place_near("C", (10, 10), sides=(False,), rotations=(0,))


def test_place_connected_goes_by_the_pads_it_shares_nets_with():
    nets = _netlist({"A": [("U", "1", "power_in"), ("C", "1", "passive")],
                     "GND": [("U", "2", "power_in"), ("C", "2", "passive")]})
    placer = _placer([_ic("U"), _chip("C")], nets)
    placer.fix("U", 10, 10)
    placer.place_connected("C", ignore={"GND"}, sides=(False,))
    pad = next((x, y) for n, x, y in placer.pads("C") if n == "1")
    assert math.dist(pad, (8.5, 8.5)) < 2.5


def test_wire_length_counts_a_side_change_as_a_via():
    nets = _netlist({"A": [("U", "1", "power_in"), ("C", "1", "passive")]})
    placer = _placer([_ic("U"), _chip("C")], nets, via_cost=1.0)
    placer.fix("U", 10, 10)
    top = placer.wire_length("C", pcb.Placement("C", 8.5, 8.5, 0, False))
    bottom = placer.wire_length("C", pcb.Placement("C", 8.5, 8.5, 0, True))
    assert bottom - top == pytest.approx(1.0)


# -- decoupling -----------------------------------------------------------------------


def _decoupling_board():
    nets = _netlist({
        "+3V3": [("U1", "1", "power_in"), ("U1", "2", "power_in"), ("U2", "1", "input"),
                 ("C1", "1", "passive"), ("C2", "1", "passive"), ("C3", "1", "passive")],
        "OUT": [("L1", "2", "passive"), ("C4", "1", "passive"), ("U2", "2", "power_in")],
        "GND": [("C1", "2", "passive"), ("C2", "2", "passive"), ("C3", "2", "passive"), ("C4", "2", "passive")],
    }, sheets={"U2": "/other/"})
    parts = [_ic("U1"), _ic("U2"), _chip("L1", half=1.5), _chip("C1"), _chip("C2"), _chip("C3"), _chip("C4")]
    placer = _placer(parts, nets)
    placer.fix("U1", 5, 5)
    placer.fix("U2", 15, 15)
    placer.fix("L1", 15, 5)
    return placer


def test_decoupling_is_two_pads_one_on_ground():
    placer = _decoupling_board()
    assert placer.decoupling("C1", {"GND"}) == "+3V3"
    assert placer.decoupling("U1", {"GND"}) is None
    assert placer.decoupling("L1", {"GND"}) is None


def test_pins_go_to_power_inputs_of_the_own_sheet_spread_over_them():
    placer = _decoupling_board()
    sheets = {"U1": "/", "U2": "/other/", "L1": "/", "C1": "/", "C2": "/", "C3": "/", "C4": "/"}
    pins = placer.assign_pins(["C1", "C2", "C3", "C4"], {"GND"}, sheets)
    # U1's two power pins share the three capacitors; U2's input pin (other
    # sheet, not a power input) gets none.
    assert pins["C1"] == ("U1", "1") and pins["C2"] == ("U1", "2") and pins["C3"] == ("U1", "1")
    # A buck's output capacitor goes by its inductor before a power input.
    assert pins["C4"] == ("L1", "2")


def test_place_by_pin_puts_the_pad_by_the_pin():
    placer = _decoupling_board()
    placer.place_by_pin("C1", ("U1", "1"), "+3V3")
    assert placer.pin_cost("C1", ("U1", "1"), "+3V3") < 2.0


def test_refine_swaps_interchangeable_parts_into_place():
    placer = _decoupling_board()
    # Each capacitor at the other's pin.
    placer.fix("C1", 9.0, 18.0)      # far from U1
    placer.fix("C4", 3.0, 8.5)       # near U1, far from L1
    pins = {"C1": ("U1", "1"), "C4": ("L1", "2")}
    before = placer.pin_cost("C1", pins["C1"], "+3V3") + placer.pin_cost("C4", pins["C4"], "OUT")
    after = placer.refine(pins, {"GND"}, lambda a, b: True)
    assert after < before - 5
    assert placer.overlaps() == []


def test_served_pins_resolve_in_the_capacitors_own_sheet_instance():
    components = [
        NetlistComponent(ref="U1", uuid_path="/s1/u"), NetlistComponent(ref="U2", uuid_path="/s2/u"),
        NetlistComponent(ref="C1", uuid_path="/s1/c", fields={"Link": "u:7"}),
        NetlistComponent(ref="C2", uuid_path="/s2/c", fields={"Link": "u:7"}),
    ]
    assert served_pins(Netlist([], components), "Link") == {"C1": ("U1", "7"), "C2": ("U2", "7")}
    components.append(NetlistComponent(ref="C3", uuid_path="/s3/c", fields={"Link": "u:7"}))
    with pytest.raises(PlacementError, match="names no part"):
        served_pins(Netlist([], components), "Link")


def _lga(ref: str) -> Footprint:
    """A 2 x 2 mm leadless part: eight 0.35 x 0.6 mm pads at 0.5 mm pitch."""
    pads = [(str(i + 1), x, y) for i, (x, y) in enumerate(
        [(-0.75, -0.25), (-0.75, 0.25), (0.75, -0.25), (0.75, 0.25), (-0.25, -0.75), (0.25, -0.75),
         (-0.25, 0.75), (0.25, 0.75)])]
    copper = [((x - 0.3, y - 0.175, x + 0.3, y + 0.175) if abs(x) > abs(y) else (x - 0.175, y - 0.3, x + 0.175, y + 0.3),
               True, False) for _, x, y in pads]
    return Footprint(ref, "T:lga", (-1.3, -1.3, 1.3, 1.3), pads, copper=copper)


def test_escape_room_round_leadless_fine_pitch_parts():
    """A leadless fine-pitch part's courtyard grows by ``escape``; a part
    with leads (long pads) or a coarse pitch does not."""
    assert _lga("U1").leadless_fine_pitch()
    assert not _ic("U2").leadless_fine_pitch()          # 1 mm pitch
    assert not _chip("C1").leadless_fine_pitch()        # two pads
    plain = Placer(OUTLINE, {"U1": _lga("U1"), "C1": _chip("C1")})
    roomy = Placer(OUTLINE, {"U1": _lga("U1"), "C1": _chip("C1")}, escape=0.15)
    at = pcb.Placement("U1", 10.0, 10.0, 0.0, False)
    assert plain.box_of("U1", at) == (8.7, 8.7, 11.3, 11.3)
    assert roomy.box_of("U1", at) == pytest.approx((8.55, 8.55, 11.45, 11.45))
    assert roomy.box_of("C1", pcb.Placement("C1", 5.0, 5.0)) == plain.box_of("C1", pcb.Placement("C1", 5.0, 5.0))
    for placer in (plain, roomy):
        placer.fix("U1", 10.0, 10.0)
    # Courtyards touching: fits without escape room, not with it.
    assert plain.fits("C1", pcb.Placement("C1", 12.3, 10.0)) is None
    assert roomy.fits("C1", pcb.Placement("C1", 12.3, 10.0)) == "overlaps U1"
