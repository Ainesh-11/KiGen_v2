"""Copper geometry, the Specctra session reader and the plane fanout."""

import math
import os
import re

import pytest

from kigen import copper, pcb, routing
from kigen.copper import Shape, distance
from kigen.sexpr import dumps, parse

LAYERS = ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"]


# -- geometry ---------------------------------------------------------------------------

def test_distance_between_rounded_shapes():
    a = Shape(((0.0, 0.0),), 0.5)               # disc
    b = Shape(((3.0, 0.0),), 0.5)
    assert distance(a, b) == pytest.approx(2.0)
    seg = Shape(((0.0, 2.0), (4.0, 2.0)), 0.25)  # track
    assert distance(a, seg) == pytest.approx(2.0 - 0.5 - 0.25)
    square = Shape(((1, 1), (2, 1), (2, 2), (1, 2)))
    assert distance(Shape(((1.5, 1.5),)), square) == pytest.approx(0.0)   # inside
    assert distance(Shape(((4.0, 1.5),), 1.0), square) == pytest.approx(1.0)
    assert distance(Shape(((2.5, 1.5),), 1.0), square) < 0                # overlap


def test_crossing_segments_touch():
    a = Shape(((0, 0), (2, 2)), 0.1)
    b = Shape(((0, 2), (2, 0)), 0.1)
    assert distance(a, b) == pytest.approx(-0.2)


def _pad(text: str, ref="U1", placement=pcb.Placement("U1", 10, 20, 0, False), nets=None):
    fp = parse(f'(footprint "T" (layer "F.Cu") {text})')
    return copper.footprint_copper(ref, fp, placement, nets or {}, LAYERS)


def test_pad_shapes_in_footprint_coordinates():
    rect, = _pad('(pad "1" smd rect (at 1 0) (size 2 1) (layers "F.Cu" "F.Mask"))')
    assert rect.shape.bounds() == pytest.approx((10, 19.5, 12, 20.5))
    assert rect.layers == {"F.Cu"} and rect.smd
    rr, = _pad('(pad "1" smd roundrect (at 0 0) (size 2 1) (layers "F.Cu") (roundrect_rratio 0.25))')
    assert rr.shape.radius == pytest.approx(0.25) and rr.shape.bounds() == pytest.approx((9, 19.5, 11, 20.5))
    oval, = _pad('(pad "1" thru_hole oval (at 0 0) (size 1 2) (drill 0.6) (layers "*.Cu" "*.Mask"))')
    assert oval.shape.points == ((10.0, 19.5), (10.0, 20.5)) and oval.shape.radius == pytest.approx(0.5)
    assert oval.layers == set(LAYERS) and oval.hole.radius == pytest.approx(0.3)


def test_pads_turn_and_flip_with_the_footprint():
    # Rotated 90: KiCad turns counter-clockwise on screen (y down), so +x goes to -y.
    p, = _pad('(pad "1" smd rect (at 1 0) (size 0.4 0.2) (layers "F.Cu"))',
              placement=pcb.Placement("U1", 10, 20, 90, False))
    assert p.shape.bounds() == pytest.approx((9.9, 18.8, 10.1, 19.2))
    # On the back: y mirrored, F.Cu becomes B.Cu.
    p, = _pad('(pad "1" smd rect (at 0 1) (size 0.4 0.2) (layers "F.Cu"))',
              placement=pcb.Placement("U1", 10, 20, 0, True))
    assert p.shape.bounds() == pytest.approx((9.8, 18.9, 10.2, 19.1)) and p.layers == {"B.Cu"}


def test_copperless_pads_are_left_out():
    assert _pad('(pad "" smd rect (at 0 0) (size 1 1) (layers "F.Paste"))') == []
    npth, = _pad('(pad "" np_thru_hole circle (at 0 0) (size 1 1) (drill 1) (layers "*.Cu" "*.Mask"))')
    assert not npth.layers and not npth.plated and npth.hole.radius == pytest.approx(0.5)


# -- Specctra session -------------------------------------------------------------------

SESSION = """(session test.ses
  (base_design test.dsn)
  (routes
    (resolution um 10)
    (parser (host_cad "KiCad's Pcbnew") (host_version "9.0"))
    (library_out
      (padstack "Via[0-3]_450:200_um" (shape (circle F.Cu 4500 0 0)) (attach off)))
    (network_out
      (net GND
        (via "Via[0-3]_450:200_um" 1100000 -1200000))
      (net "/SIG A"
        (wire (path F.Cu 2000 1000000 -1000000 1010000 -1000000 1010000 -1015000))
        (wire (path In2.Cu 1500 1010000 -1015000 1020000 -1015000))))))
"""


def test_session_routes_in_board_millimetres(tmp_path):
    path = tmp_path / "test.ses"
    path.write_text(SESSION)
    routes = routing.read_session(path, LAYERS)
    assert routes.vias == [routing.Via("GND", (110.0, 120.0), 0.45, 0.2, ("F.Cu", "B.Cu"))]
    assert routes.tracks == [
        routing.Track("/SIG A", "F.Cu", 0.2, (100.0, 100.0), (101.0, 100.0)),
        routing.Track("/SIG A", "F.Cu", 0.2, (101.0, 100.0), (101.0, 101.5)),
        routing.Track("/SIG A", "In2.Cu", 0.15, (101.0, 101.5), (102.0, 101.5)),
    ]


def _flat(node) -> str:
    return " ".join(dumps(node).split())


def test_board_items_are_kicad_9_syntax():
    track = routing.track_node(routing.Track("A", "F.Cu", 0.2, (1, 2), (3, 4)), 5, "u1")
    assert _flat(track) == '(segment (start 1 2) (end 3 4) (width 0.2) (layer "F.Cu") (net 5) (uuid "u1") )'
    via = routing.via_node(routing.Via("A", (1, 2), 0.45, 0.2), 5, "u2")
    assert _flat(via) == '(via (at 1 2) (size 0.45) (drill 0.2) (layers "F.Cu" "B.Cu") (net 5) (uuid "u2") )'
    zone = _flat(routing.zone_node(routing.Zone("GND", "In1.Cu", [(0, 0), (1, 0), (1, 1)]), 3, "u3"))
    assert zone.startswith('(zone (net 3) (net_name "GND") (layer "In1.Cu")') and "(xy 1 1)" in zone


# -- fanout -----------------------------------------------------------------------------

OUTLINE = routing.Outline(0, 0, 20, 20, 1.0)


def test_outline_depth_follows_the_rounded_corners():
    assert OUTLINE.depth((10, 10)) == pytest.approx(10)
    assert OUTLINE.depth((10, 0.3)) == pytest.approx(0.3)
    assert OUTLINE.depth((0.5, 0.5)) == pytest.approx(1 - math.hypot(0.5, 0.5))
    assert OUTLINE.depth((-1, 10)) == pytest.approx(-1)


def _two_caps():
    pads = []
    for ref, x in (("C1", 8.0), ("C2", 12.0)):
        fp = parse('(footprint "C" (layer "F.Cu")'
                   ' (pad "1" smd roundrect (at -0.5 0) (size 0.6 0.6) (layers "F.Cu") (roundrect_rratio 0.25))'
                   ' (pad "2" smd roundrect (at 0.5 0) (size 0.6 0.6) (layers "F.Cu") (roundrect_rratio 0.25)))')
        pads += copper.footprint_copper(ref, fp, pcb.Placement(ref, x, 10, 0, False), {"1": "+3V3", "2": "GND"}, LAYERS)
    return pads


def _check_rules(routes, pads, rules, clearance=0.15):
    others = [(layer, p.shape, p.net) for p in pads for layer in p.layers]
    for via in routes.vias:
        v, h = Shape((via.at,), via.diameter / 2), Shape((via.at,), via.drill / 2)
        assert OUTLINE.depth(via.at) >= rules.edge_clearance + via.diameter / 2 - 1e-9
        for layer, shape, net in others:
            if net != via.net:
                assert distance(v, shape) >= clearance - 1e-9
                assert distance(h, shape) >= rules.hole_clearance - 1e-9
            else:
                assert distance(v, shape) >= rules.pad_gap - 1e-9  # not in a pad
        for other in routes.vias:
            if other is not via:
                assert math.dist(via.at, other.at) - via.drill >= rules.hole_to_hole - 1e-9
    for track in routes.tracks:
        t = Shape((track.start, track.end), track.width / 2)
        for layer, shape, net in others:
            if layer == track.layer and net != track.net:
                assert distance(t, shape) >= clearance - 1e-9


def test_fanout_gives_each_plane_pad_a_via_within_the_rules():
    pads = _two_caps()
    rules = routing.FanoutRules()
    routes = routing.fanout(pads, ["GND", "+3V3"], LAYERS, OUTLINE, lambda a, b: 0.15, rules)
    assert len(routes.vias) == 4 and not routes.unplaced
    # Each pad's stub starts at its centre and ends on a via of its net.
    ends = {(v.net, v.at) for v in routes.vias}
    for track in routes.tracks:
        assert (track.net, track.end) in ends
    _check_rules(routes, pads, rules)


def test_fanout_via_keeps_an_inner_layers_own_minimum():
    """Another net's copper on In1.Cu round a GND pad: the via lands just
    clear of it, at the board's 0.1 mm, or at In1's own 0.15 mm (2 oz
    inner under 1 oz outer) when the rules give one."""
    pads = [p for p in _two_caps() if p.ref == "C1"]
    box = ((7.7, 9.2), (9.3, 9.2), (9.3, 10.8), (7.7, 10.8))
    pads.append(copper.PadCopper("Z1", "1", "X", frozenset({"In1.Cu"}), Shape(box, 0.0)))
    inner = [p for p in pads if p.net == "X"]

    def closest(rules):
        routes = routing.fanout(pads, ["GND"], LAYERS, OUTLINE, lambda a, b: 0.1, rules)
        assert len(routes.vias) == 1 and not routes.unplaced
        via = Shape((routes.vias[0].at,), routes.vias[0].diameter / 2)
        return min(distance(via, p.shape) for p in inner)

    assert 0.1 - 1e-9 <= closest(routing.FanoutRules(reuse=0.0)) < 0.15
    assert closest(routing.FanoutRules(reuse=0.0, layer_minimum={"In1.Cu": 0.15})) >= 0.15 - 1e-9


def test_fanout_joins_a_ground_pin_to_its_exposed_pad():
    """A QFN's exposed pad (2.7 mm, GND) and a ground pin 0.2 mm off it,
    between signal pins at 0.4 mm pitch: with to_own_pad the pin is
    stubbed into the exposed pad, which holds the via; without, the pin
    takes a via of its own outside the pin ring."""
    def rect(cx, cy, w, h):
        return Shape(((cx - w / 2, cy - h / 2), (cx + w / 2, cy - h / 2), (cx + w / 2, cy + h / 2),
                      (cx - w / 2, cy + h / 2)), 0.0)
    pads = [copper.PadCopper("U1", "29", "GND", frozenset({"F.Cu"}), rect(10, 10, 2.7, 2.7)),
            copper.PadCopper("U1", "17", "GND", frozenset({"F.Cu"}), rect(11.96, 10.2, 0.82, 0.2))]
    pads += [copper.PadCopper("U1", str(n), f"S{n}", frozenset({"F.Cu"}), rect(11.96, y, 0.82, 0.2))
             for n, y in ((16, 10.6), (18, 9.8))]
    joined = routing.fanout(pads, ["GND"], LAYERS, OUTLINE, lambda a, b: 0.1,
                            routing.FanoutRules(via_in_pad=True, to_own_pad=True, stub_width=0.1))
    assert [v.at for v in joined.vias] == [(10.0, 10.0)]
    (stub,) = joined.tracks
    assert stub.start == (11.96, 10.2) and 8.65 < stub.end[0] < 11.35 and stub.end[1] == 10.2
    for pin in pads[2:]:
        assert distance(Shape((stub.start, stub.end), 0.05), pin.shape) >= 0.1 - 1e-9
    alone = routing.fanout(pads, ["GND"], LAYERS, OUTLINE, lambda a, b: 0.1,
                           routing.FanoutRules(via_in_pad=True, stub_width=0.1))
    assert len(alone.vias) == 2


def test_fanout_shares_a_near_via_of_the_same_net():
    # C2 turned round beside C1: the GND pads 1 mm apart share one via.
    pads = [p for p in _two_caps() if p.ref == "C1"]
    fp = parse('(footprint "C" (layer "F.Cu")'
               ' (pad "1" smd roundrect (at -0.5 0) (size 0.6 0.6) (layers "F.Cu") (roundrect_rratio 0.25))'
               ' (pad "2" smd roundrect (at 0.5 0) (size 0.6 0.6) (layers "F.Cu") (roundrect_rratio 0.25)))')
    pads += copper.footprint_copper("C2", fp, pcb.Placement("C2", 10.0, 10, 180, False), {"1": "+3V3", "2": "GND"}, LAYERS)
    rules = routing.FanoutRules(reuse=1.5)
    routes = routing.fanout(pads, ["GND"], LAYERS, OUTLINE, lambda a, b: 0.15, rules)
    assert len(routes.vias) == 1 and len(routes.tracks) == 2
    _check_rules(routes, pads, rules)


def test_fanout_puts_a_via_in_a_pad_that_holds_it():
    """With via_in_pad, a 1210 pad (2.7 x 1.15 mm) takes its via at its
    centre with no stub; a 0201 pad (0.4 mm), too small to hold a 0.45 mm
    via whole, still gets one beside it."""
    big = parse('(footprint "C" (layer "F.Cu")'
                ' (pad "1" smd roundrect (at -1.5 0) (size 1.15 2.7) (layers "F.Cu") (roundrect_rratio 0.2))'
                ' (pad "2" smd roundrect (at 1.5 0) (size 1.15 2.7) (layers "F.Cu") (roundrect_rratio 0.2)))')
    small = parse('(footprint "R" (layer "F.Cu")'
                  ' (pad "1" smd roundrect (at -0.32 0) (size 0.4 0.4) (layers "F.Cu") (roundrect_rratio 0.25))'
                  ' (pad "2" smd roundrect (at 0.32 0) (size 0.4 0.4) (layers "F.Cu") (roundrect_rratio 0.25)))')
    pads = copper.footprint_copper("C1", big, pcb.Placement("C1", 10, 10, 0, False), {"1": "VIN", "2": "GND"}, LAYERS)
    pads += copper.footprint_copper("R1", small, pcb.Placement("R1", 10, 14, 0, False), {"1": "X", "2": "GND"}, LAYERS)
    rules = routing.FanoutRules(via_in_pad=True, reuse=0.0)
    routes = routing.fanout(pads, ["GND"], LAYERS, OUTLINE, lambda a, b: 0.15, rules)
    at = {v.at for v in routes.vias}
    assert (11.5, 10.0) in at and len(routes.vias) == 2
    assert [t.start for t in routes.tracks] == [(10.32, 14.0)]


def test_a_via_in_a_pad_keeps_off_the_nets_other_pads():
    """A via that would stand in a pad just touching another pad of its
    net on the far side (KiCad then sees a joint narrower than its
    connection width) goes beside its pad instead."""
    top = parse('(footprint "R" (layer "F.Cu")'
                ' (pad "1" smd rect (at 0 0) (size 0.64 0.54) (layers "F.Cu")))')
    bottom = parse('(footprint "C" (layer "F.Cu")'
                   ' (pad "1" smd rect (at 0 0) (size 1.15 1.8) (layers "F.Cu")))')
    pads = copper.footprint_copper("R1", top, pcb.Placement("R1", 10, 10, 0, False), {"1": "GND"}, LAYERS)
    pads += copper.footprint_copper("C1", bottom, pcb.Placement("C1", 10.725, 10, 0, True), {"1": "GND"}, LAYERS)
    rules = routing.FanoutRules(via_in_pad=True, reuse=0.0, via_diameter=0.3, via_drill=0.15)
    routes = routing.fanout(pads[:1], ["GND"], LAYERS, OUTLINE, lambda a, b: 0.15, rules,
                            obstacles=routing.pad_obstacles(pads))
    assert len(routes.vias) == 1 and routes.vias[0].at != (10.0, 10.0)
    assert all(copper.distance(copper.Shape((v.at,), 0.15), pads[1].shape) >= rules.pad_gap - 1e-9
               for v in routes.vias)
    # Alone, it takes the pad's centre.
    alone = routing.fanout(pads[:1], ["GND"], LAYERS, OUTLINE, lambda a, b: 0.15, rules)
    assert [v.at for v in alone.vias] == [(10.0, 10.0)]


def test_fanout_knee_leaves_a_fine_pitch_pin_straight_then_turns():
    """A QFN pin (0.8 x 0.2 mm) between neighbours at 0.4 mm pitch, the
    spot straight past its end taken: a straight stub from its centre
    clips a neighbour, so without a knee it gets no via; with one, the
    stub runs out along the pin, away from the part's centre, then turns."""
    fp = parse('(footprint "U" (layer "F.Cu")'
               ' (pad "9" smd rect (at -2 0) (size 2 2) (layers "F.Cu"))'
               ' (pad "1" smd rect (at 0 -0.4) (size 0.8 0.2) (layers "F.Cu"))'
               ' (pad "2" smd rect (at 0 0) (size 0.8 0.2) (layers "F.Cu"))'
               ' (pad "3" smd rect (at 0 0.4) (size 0.8 0.2) (layers "F.Cu"))'
               ' (pad "4" smd rect (at 1.25 0) (size 0.3 0.3) (layers "F.Cu")))')
    pads = copper.footprint_copper("U1", fp, pcb.Placement("U1", 10, 10, 0, False),
                                   {"9": "GND", "1": "A", "2": "B", "3": "C", "4": "D"}, LAYERS)
    straight = routing.fanout(pads, ["B"], LAYERS, OUTLINE, lambda a, b: 0.15,
                              routing.FanoutRules(stub_width=0.2, reuse=0.0), strict=False)
    assert [p.number for p in straight.unplaced] == ["2"]
    rules = routing.FanoutRules(stub_width=0.2, reuse=0.0, knee=1.0)
    routes = routing.fanout(pads, ["B"], LAYERS, OUTLINE, lambda a, b: 0.15, rules)
    assert len(routes.vias) == 1 and len(routes.tracks) == 2
    first, second = routes.tracks
    assert first.start == (10.0, 10.0) and first.end[1] == 10.0 and first.end[0] >= 10.4
    assert second.start == first.end and second.end == routes.vias[0].at
    _check_rules(routes, pads, rules)


def test_fanout_skips_pads_on_a_plated_hole_and_respects_keepouts():
    fp = parse('(footprint "Q" (layer "F.Cu")'
               ' (pad "9" smd rect (at 0 0) (size 2 2) (layers "F.Cu"))'
               ' (pad "9" thru_hole circle (at 0 0) (size 0.6 0.6) (drill 0.3) (layers "*.Cu")))')
    pads = copper.footprint_copper("Q1", fp, pcb.Placement("Q1", 10, 10, 0, False), {"9": "GND"}, LAYERS)
    assert routing.fanout(pads, ["GND"], LAYERS, OUTLINE, lambda a, b: 0.15).vias == []
    caps = _two_caps()
    # Everything but a narrow window is kept out: no room, so strict raises.
    block = [Shape(((0, 0), (20, 0), (20, 20), (0, 20)))]
    with pytest.raises(ValueError, match="no room"):
        routing.fanout(caps, ["GND"], LAYERS, OUTLINE, lambda a, b: 0.15, keepouts=block)
    loose = routing.fanout(caps, ["GND"], LAYERS, OUTLINE, lambda a, b: 0.15, keepouts=block, strict=False)
    assert len(loose.unplaced) == 2 and not loose.vias


def test_net_class_clearance_takes_the_larger_class():
    classes = [pcb.NetClass("Default", clearance=0.1, track_width=0.1, via_diameter=0.45, via_drill=0.2),
               pcb.NetClass("HV", clearance=0.3, track_width=0.5, via_diameter=0.6, via_drill=0.3,
                            patterns=["+BATT", "/esc*/PHASE_*"])]
    gap = routing.net_class_clearance(classes)
    assert gap("A", "B") == 0.1
    assert gap("A", "+BATT") == gap("/esc2/PHASE_U", "B") == 0.3
    assert gap("/esc2/PHASE", "B") == 0.1


def test_fills_are_copied_by_uuid():
    zone = routing.zone_node(routing.Zone("GND", "In1.Cu", [(0, 0), (1, 0), (1, 1)]), 1, "u-1")
    other = routing.zone_node(routing.Zone("GND", "In4.Cu", [(0, 0), (1, 0), (1, 1)]), 1, "u-2")
    filled = parse('(kicad_pcb (zone (net 1) (uuid "u-1") (filled_polygon (layer "In1.Cu") (pts (xy 0 0))))'
                   ' (zone (uuid "u-3") (filled_polygon (pts))))')
    assert routing.apply_fills([zone, other], filled) == 1
    assert "filled_polygon" in dumps(zone) and "filled_polygon" not in dumps(other)
    assert routing.apply_fills([zone], filled) == 1 and dumps(zone).count("filled_polygon") == 1


DESIGN = """(pcb x.dsn
  (resolution um 10)
  (unit um)
  (structure
    (boundary
      (path pcb 0  0 0  10000 0  10000 -10000  0 -10000  0 0)
    )
    (plane GND (polygon In1.Cu 0  0 0  10000 0  10000 -10000  0 -10000))
    (plane GND (polygon In4.Cu 0  0 0  10000 0
            10000 -10000  0 -10000))
    (via "Via[0-5]_450:200_um")
    (rule
      (width 100)
      (clearance 100)
      (clearance 25 (type smd_smd))
    )
  )
  (library
    (padstack "Via[0-5]_450:200_um"
      (shape (circle F.Cu 450 0 0))
      (shape (circle B.Cu 450 0 0))
      (attach off)
    )
  )
  (network
    (net A
      (pins U1-1 U2-1)
    )
    (net B
      (pins U1-2 U2-2)
    )
    (net C
      (pins U1-3 U2-3)
    )
    (net D
      (pins U1-4 U2-4)
    )
    (class kicad_default A B
      (circuit
        (use_via "Via[0-5]_450:200_um")
      )
      (rule
        (width 100)
        (clearance 100)
      )
    )
    (class Wide C
      D
      (rule
        (width 300)
        (clearance 100)
      )
    )
  )
  (wiring
    (wire (path F.Cu 100  0 0  1000 0)(net B)(type protect))
    (via "Via[0-5]_450:200_um" 500 -500 (net A)(type protect))
  )
)
"""


def test_design_preparation():
    out = routing.prepare_design(DESIGN, drop_nets=["B"], edge_inset=0.1,
                                 via_growth={"Via[0-5]_450:200_um": 0.5}, open_layers=["In4.Cu"],
                                 keepouts=[("F.Cu", [(1, 1), (2, 1), (2, 2)])])
    assert "(net A" in out and "(net B" not in out and "U1-2" not in out
    # Nor in a class or the wiring; a class left with no nets goes.
    assert "(class kicad_default A\n" in out and "(class Wide C" in out
    assert '500 -500 (net A)(type protect)' in out and "(path F.Cu 100  0 0  1000 0)" not in out
    # KiCad wraps a long member list: every line of it counts.
    assert "(class Wide D\n" in routing.prepare_design(DESIGN, drop_nets=["C"])
    assert "(class Wide" not in routing.prepare_design(DESIGN, drop_nets=["C", "D"])
    assert out.count("(circle F.Cu 500 0 0)") == 1 and "450 0 0" not in out
    assert "(path pcb 0  100 -100 9900 -100 9900 -9900 100 -9900 100 -100)" in out
    assert "polygon In1.Cu" in out and "In4.Cu" not in out
    assert '(keepout "" (polygon F.Cu 0  1000 -1000  2000 -1000  2000 -2000))' in out
    parse(out)


def test_via_growth_per_layer():
    """The router keeps a via's class clearance on every layer: a layer
    whose own minimum is larger gets the via grown more there."""
    out = routing.prepare_design(DESIGN, via_growth={"Via[0-5]_450:200_um": {"B.Cu": 0.6, "*": 0.5}})
    assert "(circle F.Cu 500 0 0)" in out and "(circle B.Cu 600 0 0)" in out
    out = routing.prepare_design(DESIGN, via_growth={"Via[0-5]_450:200_um": {"B.Cu": 0.6}})
    assert "(circle F.Cu 450 0 0)" in out and "(circle B.Cu 600 0 0)" in out


def test_heavier_inner_copper_raises_each_class_there():
    """2 oz inner layers under 1 oz outer ones: every class gets the inner
    minimum on each such layer, keeping its own value where larger, and
    so does each pair of classes (Freerouting keeps a class's layer rule
    only within the class); the board-wide rule stays as KiCad wrote it."""
    out = routing.prepare_design(DESIGN, layer_minimum={"In2.Cu": 0.15, "In3.Cu": 0.15})
    assert out.count("(layer_rule In2.Cu (rule (width 150) (clearance 150)))") == 1
    assert out.count("(layer_rule In2.Cu (rule (width 300) (clearance 150)))") == 1
    classes = re.findall(r"\(class (\S+)", out)
    pairs = re.findall(r"\(class_class \(classes (\S+) (\S+)\)", out)
    assert len(pairs) == len(classes) * (len(classes) - 1) // 2 and len(classes) >= 2
    assert out.count("(rule (clearance 150))") == 2 * len(pairs)
    assert out.count("layer_rule") == 4 + 2 * len(pairs)
    assert out.split("(library")[0].count("layer_rule") == 0
    parse(out)


def test_dropping_a_class_drops_its_pairs():
    """A design prepared twice (pairs written, then nets dropped): when
    every net of a class goes, so does the class and each pair naming it
    (Freerouting warns of a pair whose class is missing)."""
    out = routing.prepare_design(DESIGN, layer_minimum={"In2.Cu": 0.15})
    assert "(class_class (classes kicad_default Wide)" in out
    out = routing.prepare_design(out, drop_nets=["C", "D"])
    assert "(class Wide" not in out and "class_class" not in out and "(class kicad_default" in out
    parse(out)


def _session(nets: dict[str, str], padstack: str) -> str:
    body = "".join(f"      (net {n}\n        (wire (path F.Cu 1000  {p}))\n      )\n" for n, p in nets.items())
    return ("(session s\n  (base_design s)\n  (placement\n    (resolution um 10)\n  )\n  (was_is\n  )\n"
            "  (routes \n    (resolution um 10)\n    (parser\n    )\n    (library_out \n"
            f'      (padstack "{padstack}"\n        (shape (circle F.Cu 4500 0 0))\n      )\n    )\n'
            f"    (network_out \n{body}    )\n  )\n)\n")


def test_sessions_merge_by_net():
    """Groups routed apart join in one session: each net from the session
    that routed it, every via padstack once."""
    one = _session({"/a/X": "0 0 100 0", "GND": "5 5 6 6"}, "V1")
    two = _session({"/b/X": "0 9 100 9", "GND": "7 7 8 8"}, "V2")
    out = routing.merge_sessions([(one, lambda n: n.startswith("/a/")), (two, lambda n: n.startswith("/b/"))])
    parse(out)
    assert "(net /a/X" in out and "(net /b/X" in out and "(net GND" not in out
    assert "0 9 100 9" in out and '(padstack "V1"' in out and '(padstack "V2"' in out
    with pytest.raises(ValueError):
        routing.merge_sessions([(one, lambda n: True), (two, lambda n: n == "GND")])


def _square_pad(ref, number, net, centre, half=0.3, layers=("F.Cu",), hole=None):
    x, y = centre
    box = ((x - half, y - half), (x + half, y - half), (x + half, y + half), (x - half, y + half))
    return copper.PadCopper(ref, number, net, frozenset(layers), Shape(box, 0.0), hole, hole is not None)


def test_dangling_pieces_go_as_kicad_sees_them():
    """A pad takes a track whose round end overlaps it; tracks join only
    at their ends; a piece that leads nowhere goes, and so does what then
    leads nowhere."""
    T = routing.Track
    a, b = _square_pad("R1", "1", "N", (0, 0)), _square_pad("R2", "1", "N", (5, 0))
    good = [T("N", "F.Cu", 0.2, (0.35, 0), (2.5, 0)), T("N", "F.Cu", 0.2, (2.5, 0), (4.7, 0))]
    spur = [T("N", "F.Cu", 0.2, (2.5, 0), (2.5, 1)), T("N", "F.Cu", 0.2, (2.5, 1), (2.6, 1.5))]
    along = [T("N", "F.Cu", 0.2, (1.0, 0), (1.0, -1))]          # ends on a track, not at its end
    near = [T("N", "F.Cu", 0.2, (4.66, 0.5), (4.66, 2))]       # 0.06 off a track's end
    routes = routing.Routes(good + spur + along + near, [], [])
    kept = routing.prune_dangling(routes, [a, b])
    assert kept.tracks == good
    # A plane on the layer, or a via of the net, holds an end.
    assert routing.prune_dangling(routes, [a, b], plane_layers={"N": {"F.Cu"}}).tracks == routes.tracks
    fixed = routing.Routes([], [routing.Via("N", (2.6, 1.5), 0.45, 0.2)], [])
    assert routing.prune_dangling(routing.Routes(good + spur, [], []), [a, b], fixed).tracks == good + spur


def test_hole_keepouts_ring_plane_holes_only():
    hole = Shape(((10.0, 10.0), (10.0, 11.0)), 0.3)
    pads = [_square_pad("J1", "S1", "GND", (10, 10.5), 0.5, ("F.Cu", "B.Cu"), hole),
            _square_pad("J1", "1", "SIG", (12, 10.5), 0.5, ("F.Cu", "B.Cu"), Shape(((12.0, 10.5),), 0.3)),
            _square_pad("U1", "9", "GND", (14, 10.5), 0.5, ("F.Cu", "B.Cu"), Shape(((14.0, 10.5),), 0.15))]
    areas = routing.hole_keepouts(pads, {"GND"}, 0.28, min_drill=0.35)
    assert sorted(layer for layer, _ in areas) == ["B.Cu", "F.Cu"]
    polygon = Shape(tuple(areas[0][1]), 0.0)
    # Covers the hole grown by the clearance, and not much more.
    for point in [(10, 9.42), (10, 11.58), (9.42, 10.5), (10.58, 10.5)]:
        assert distance(Shape((point,), 0.0), polygon) <= 1e-9
    assert distance(Shape(((10, 9.35),), 0.0), polygon) > 0


def test_stitch_fills_an_area_with_vias_that_keep_the_rules():
    """Vias on the pitch grid inside a 3 x 2 mm pad, none near the other
    net's pad beside it or on the far layer, none over the board edge."""
    big = copper.PadCopper("Q1", "5", "P", frozenset({"B.Cu"}),
                           Shape(((3.5, 4.0), (6.5, 4.0), (6.5, 6.0), (3.5, 6.0)), 0.0), None, False)
    other = _square_pad("R1", "1", "N", (7.0, 5.0), 0.3, ("B.Cu",))
    top = _square_pad("J1", "1", "M", (4.0, 5.0), 0.4, ("F.Cu",))
    outline = routing.Outline(0, 0, 20, 20, 0)
    rules = routing.StitchRules(via_diameter=0.6, via_drill=0.3, pitch=0.95)
    gap = lambda a, b: 0.15
    routes = routing.stitch([("P", big.shape)], [big, other, top], ["F.Cu", "B.Cu"], outline, gap, rules)
    assert len(routes.vias) >= 4
    for v in routes.vias:
        via = Shape((v.at,), 0.3)
        assert routing._inset(v.at, big.shape) >= 0.3 - 1e-9
        assert distance(via, other.shape) >= 0.15 - 1e-9 and distance(via, top.shape) >= 0.15 - 1e-9
    for a, b in zip(routes.vias, routes.vias[1:]):
        assert math.dist(a.at, b.at) >= 0.95 - 1e-9
    # Only the pad itself counts: nothing outside it.
    assert all(3.8 <= v.at[0] <= 6.2 for v in routes.vias)


def test_stitch_keeps_off_same_net_copper_it_does_not_lie_in():
    """A via just beside its own net's pad on the far layer would leave a
    sliver KiCad reads as a too-narrow connection: none within the gap,
    unless wholly in the pad."""
    area = copper.PadCopper("J1", "1", "P", frozenset({"F.Cu"}),
                            Shape(((0.0, 0.0), (4.0, 0.0), (4.0, 1.0), (0.0, 1.0)), 0.0), None, False)
    # Same net on B.Cu: covers x 0..1.2 (vias there lie in it), then a gap.
    under = copper.PadCopper("C1", "1", "P", frozenset({"B.Cu"}),
                             Shape(((0.0, -0.5), (1.2, -0.5), (1.2, 1.5), (0.0, 1.5)), 0.0), None, False)
    outline = routing.Outline(-5, -5, 10, 10, 0)
    rules = routing.StitchRules(via_diameter=0.6, via_drill=0.3, pitch=0.2, same_net_gap=0.15)
    routes = routing.stitch([("P", area.shape)], [area, under], ["F.Cu", "B.Cu"], outline, lambda a, b: 0.2, rules)
    assert routes.vias
    for v in routes.vias:
        d = distance(Shape((v.at,), 0.3), under.shape)
        inside = routing._inset(v.at, under.shape) >= 0.3 - 1e-9
        assert inside or d >= 0.15 - 1e-9, v.at


def _field_over_a_pad(escape_width):
    """A 6 x 6 mm pad of P on F.Cu, a via field in it, and a small pad of
    the routed net S on B.Cu under its middle (S's other pad far off)."""
    big = copper.PadCopper("J1", "1", "P", frozenset({"F.Cu"}),
                           Shape(((0.0, 0.0), (6.0, 0.0), (6.0, 6.0), (0.0, 6.0)), 0.0), None, False)
    sense = _square_pad("R1", "2", "S", (3.0, 3.0), 0.4, ("B.Cu",))
    far = _square_pad("U1", "3", "S", (15.0, 15.0), 0.4, ("B.Cu",))
    outline = routing.Outline(-5, -5, 20, 20, 0)
    rules = routing.StitchRules(via_diameter=0.6, via_drill=0.3, pitch=0.8, escape_width=escape_width)
    pads = [big, sense, far]
    return routing.stitch([("P", big.shape)], pads, ["F.Cu", "B.Cu"], outline, lambda a, b: 0.15, rules), pads


def test_a_via_field_leaves_a_way_out_for_a_pad_it_surrounds():
    """Through vias of a big pad's field wall in another net's pad under it
    on the far layer (the ESC's shunt sense pad under a battery pad): with
    escape_width the field leaves out the fewest vias along one corridor,
    so a track of that width gets out; without it, it does not."""
    gap = lambda a, b: 0.15
    walled, pads = _field_over_a_pad(None)
    assert routing.walled_in(walled.vias, pads, gap, 0.1, [pads[0].shape], skip_nets={"P"})
    open_, pads = _field_over_a_pad(0.1)
    assert not routing.walled_in(open_.vias, pads, gap, 0.1, [pads[0].shape], skip_nets={"P"})
    removed = {v.at for v in walled.vias} - {v.at for v in open_.vias}
    assert 1 <= len(removed) <= 5 and {v.at for v in open_.vias} <= {v.at for v in walled.vias}


def test_a_via_field_keeps_its_vias_round_pads_needing_no_route():
    """A pad of the field's own net, of a poured net or alone on its net
    needs no way out: no via is left out for it."""
    walled, pads = _field_over_a_pad(None)
    gap = lambda a, b: 0.15
    assert not routing.walled_in(walled.vias, pads, gap, 0.1, [pads[0].shape], skip_nets={"P", "S"})
    assert not routing.walled_in(walled.vias, pads[:2], gap, 0.1, [pads[0].shape], skip_nets={"P"})


def test_fanout_skipped_pads_stay_obstacles():
    """Pads given no via (a pour serves them) still keep other nets'
    vias off them: fanout(obstacles=pad_obstacles(all pads))."""
    target = _square_pad("U1", "1", "P", (5.0, 5.0), 1.0, ("F.Cu",))
    # The other net's pad on the far layer, straight under the only spot.
    under = _square_pad("R1", "1", "N", (5.0, 5.0), 1.6, ("B.Cu",))
    outline = routing.Outline(0, 0, 20, 20, 0)
    rules = routing.FanoutRules(via_in_pad=True, max_stub=0.3)
    gap = lambda a, b: 0.15
    alone = routing.fanout([target], {"P"}, ["F.Cu", "B.Cu"], outline, gap, rules, strict=False)
    assert alone.vias                                    # nothing in the way
    kept = routing.fanout([target], {"P"}, ["F.Cu", "B.Cu"], outline, gap, rules, strict=False,
                          obstacles=routing.pad_obstacles([target, under]))
    assert not kept.vias and kept.unplaced == [target]


# -- against KiCad ----------------------------------------------------------------------

_PADS = """
import json, sys, pcbnew
board = pcbnew.LoadBoard(sys.argv[1])
out = []
for fp in board.GetFootprints():
    for p in fp.Pads():
        if p.GetAttribute() == pcbnew.PAD_ATTRIB_NPTH:
            continue
        layers = [pcbnew.LayerName(l) for l in p.GetLayerSet().CuStack()]
        side = pcbnew.F_Cu if p.IsOnLayer(pcbnew.F_Cu) else pcbnew.B_Cu
        if not layers:
            continue
        bb = p.GetEffectiveShape(side).BBox()
        out.append([fp.GetReference(), p.GetNumber(), layers,
                    [pcbnew.ToMM(v) for v in (bb.GetLeft(), bb.GetTop(), bb.GetRight(), bb.GetBottom())]])
json.dump(out, open(sys.argv[2], "w"))
"""


@pytest.mark.parametrize("name", ["fc_h753", "esc_4in1"])
def test_pad_copper_matches_kicads(tmp_path, name):
    """Every copper pad of the committed boards, as KiCad places it: the
    same layers, and a shape whose bounds are KiCad's (custom pads: bounds
    that cover KiCad's)."""
    import json
    import shutil
    import sys
    from pathlib import Path

    from kigen.kicad_cli import run_pcbnew
    from test_writer import _kicad_cli

    cli = _kicad_cli()
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "designs" / "fc_h753_aio"))
    import board

    shutil.copy(board.board_path(name), tmp_path / "board.kicad_pcb")
    run_pcbnew(_PADS, tmp_path, ["board.kicad_pcb", "pads.json"], cli)
    kicad = json.loads((tmp_path / "pads.json").read_text())

    nets = board.netlist(name)
    layers = pcb.copper_names(len(board.SETUP[name][0].coppers))
    placements = board.LAYOUTS[name](nets).placements
    mine: dict[tuple[str, str], list] = {}
    for c in nets.components:
        for pad in copper.footprint_copper(c.ref, pcb.load_footprint(c.footprint, board.LIBRARIES),
                                           placements[c.ref], {}, layers):
            if pad.layers:
                mine.setdefault((c.ref, pad.number), []).append(pad)
    exact = covered = 0
    for ref, number, kicad_layers, box in kicad:
        if ref.startswith("H"):
            continue
        candidates = mine[(ref, number)]
        centre = ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
        pad = min(candidates, key=lambda p: math.dist(centre, (
            (p.shape.bounds()[0] + p.shape.bounds()[2]) / 2, (p.shape.bounds()[1] + p.shape.bounds()[3]) / 2)))
        assert set(kicad_layers) & set(layers) == pad.layers, (ref, number)
        b = pad.shape.bounds()
        grow = [box[0] - b[0], box[1] - b[1], b[2] - box[2], b[3] - box[3]]
        assert min(grow) > -1e-3, (ref, number, grow)
        if max(grow) < 1e-3:
            exact += 1
        else:
            covered += 1
    assert exact > 10 * covered and exact + covered > 400


def test_a_stub_on_one_pad_goes():
    """A track whose two ends touch one pad and nothing else carries nothing."""
    T = routing.Track
    a, b = _square_pad("R1", "1", "N", (0, 0)), _square_pad("R2", "1", "N", (5, 0))
    joined = T("N", "F.Cu", 0.2, (0.35, 0), (4.65, 0))
    stub = T("N", "F.Cu", 0.1, (0.25, 0.25), (0.32, 0.32))
    kept = routing.prune_dangling(routing.Routes([joined, stub], []), [a, b])
    assert kept.tracks == [joined]


def test_run_freerouting_timeout_ends_the_router_too(tmp_path, monkeypatch):
    """A timeout kills the router's whole process group (xvfb-run's java
    outlived it before)."""
    import subprocess

    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "java").write_text("#!/bin/sh\nsleep 317 &\nwait\n")
    (fake / "java").chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}:{os.environ['PATH']}")
    monkeypatch.setenv("DISPLAY", ":0")
    design = tmp_path / "d.dsn"
    design.write_text("(pcb)")
    with pytest.raises(subprocess.TimeoutExpired):
        routing.run_freerouting(design, tmp_path / "d.ses", jar="x.jar", timeout=0.5)
    left = subprocess.run(["pgrep", "-f", "sleep 317"], capture_output=True, text=True).stdout.split()
    assert left == []


def test_a_track_that_closes_a_loop_is_dropped():
    """Two ways between the same two points: the track closing the loop
    goes, longer tracks first.  A loop through a via counts too; other
    nets and layers apart do not."""
    T, V = routing.Track, routing.Via
    a, m, b = (0.0, 0.0), (0.5, 0.2), (1.0, 0.0)
    routes = routing.Routes([T("N", "F.Cu", 0.1, a, b), T("N", "F.Cu", 0.1, a, m), T("N", "F.Cu", 0.1, m, b)], [])
    kept = routing.without_loops(routes).tracks
    assert kept == [T("N", "F.Cu", 0.1, a, m), T("N", "F.Cu", 0.1, m, b)]
    through = routing.Routes([T("N", "F.Cu", 0.1, a, b), T("N", "B.Cu", 0.1, a, b)], [V("N", a, 0.3, 0.15), V("N", b, 0.3, 0.15)])
    assert len(routing.without_loops(through).tracks) == 1
    apart = routing.Routes([T("N", "F.Cu", 0.1, a, b), T("M", "F.Cu", 0.1, a, b), T("N", "B.Cu", 0.1, a, b)], [])
    assert len(routing.without_loops(apart).tracks) == 3


def test_a_track_under_a_micron_is_dropped_and_its_neighbours_meet():
    T = routing.Track
    routes = routing.Routes([T("N", "F.Cu", 0.1, (0.0, 0.0), (1.0, 0.0)),
                             T("N", "F.Cu", 0.1, (1.0, 0.0), (1.0, 0.0004)),
                             T("N", "F.Cu", 0.1, (1.0, 0.0004), (2.0, 0.0))], [])
    kept = routing.without_loops(routes).tracks
    assert kept == [T("N", "F.Cu", 0.1, (0.0, 0.0), (1.0, 0.0)), T("N", "F.Cu", 0.1, (1.0, 0.0), (2.0, 0.0))]


def _fake_java(folder, script):
    """A ``java`` on PATH that runs ``script`` (sh) in Freerouting's place."""
    bin_ = folder / "bin"
    bin_.mkdir()
    (bin_ / "java").write_text("#!/bin/sh\n" + script)
    (bin_ / "java").chmod(0o755)
    return str(bin_)


def test_freerouting_that_warns_as_it_reads_is_stopped(tmp_path, monkeypatch):
    """Freerouting shows its import warnings in a message box and waits:
    the run stops at once with them, not at the timeout."""
    import time
    path = _fake_java(tmp_path, 'mkdir -p logs\n'
                      'echo "x [main] INFO  Opening design" >> logs/freerouting.log\n'
                      'echo "x [main] WARN  The normalization of net \'N\' failed." >> logs/freerouting.log\n'
                      'sleep 600\n')
    monkeypatch.setenv("PATH", path + ":" + os.environ["PATH"])
    monkeypatch.setenv("DISPLAY", ":0")
    design = tmp_path / "b.dsn"
    design.write_text("(pcb)")
    began = time.monotonic()
    with pytest.raises(routing.FreeroutingStopped, match="normalization of net 'N'"):
        routing.run_freerouting(design, tmp_path / "b.ses", jar="fr.jar", timeout=300)
    assert time.monotonic() - began < 60


def test_freerouting_warnings_while_routing_are_not_a_stop(tmp_path, monkeypatch):
    path = _fake_java(tmp_path, 'mkdir -p logs\n'
                      'echo "x [main] INFO  Starting auto-routing..." >> logs/freerouting.log\n'
                      'echo "x [t] WARN  FloatLine: Parameter is null" >> logs/freerouting.log\n'
                      'sleep 12\n'
                      'while [ "$1" != "-do" ]; do shift; done; echo "(session)" > "$2"\n')
    monkeypatch.setenv("PATH", path + ":" + os.environ["PATH"])
    monkeypatch.setenv("DISPLAY", ":0")
    design = tmp_path / "b.dsn"
    design.write_text("(pcb)")
    assert routing.run_freerouting(design, tmp_path / "b.ses", jar="fr.jar", timeout=300).read_text() == "(session)\n"


def test_areas_are_pins_of_their_net():
    """A pour the routers must not cut: a pin of its net on a component of
    its own (its polygon closed, y up), so other nets keep clear and its
    own may join it."""
    out = routing.prepare_design(DESIGN, areas=[("A", "F.Cu", [(0.0, 0.0), (1.0, 0.0), (1.0, 2.0)])])
    assert "(pin KIGEN_AREA_0 0 0 0)" in out
    assert "(shape (polygon F.Cu 0  0 0  1000 0  1000 -2000  0 0))" in out
    assert "(place KIGEN_AREAS 0 0 front 0)" in out
    net_a = out[out.index("(net A"):]
    assert net_a[:net_a.index(")")].split("(pins ")[1].startswith("KIGEN_AREAS-0 ")
    parse(out)


def test_ends_that_graze_their_pad_or_pour_reach_into_it():
    """A track whose round end only grazes its pad goes on to the pad's
    centre; one meeting a pour at its edge goes on to ``depth`` inside;
    an end well inside, or another net's copper, is left alone."""
    from kigen.copper import PadCopper
    T = routing.Track
    pad = PadCopper("R1", "1", "N", frozenset({"F.Cu"}), Shape(((0.0, 0.0), (0.5, 0.0), (0.5, 0.5), (0.0, 0.5)), 0.0))
    pour = PadCopper("~pour", "P", "N", frozenset({"F.Cu"}), Shape(((2.0, 0.0), (4.0, 0.0), (4.0, 2.0), (2.0, 2.0)), 0.0))
    other = PadCopper("R2", "1", "M", frozenset({"F.Cu"}), Shape(((5.0, 0.0), (5.5, 0.0), (5.5, 0.5), (5.0, 0.5)), 0.0))
    graze = T("N", "F.Cu", 0.1, (-1.0, 0.25), (-0.04, 0.25))
    edge = T("N", "F.Cu", 0.1, (1.0, 1.0), (2.0, 1.0))
    deep = T("N", "F.Cu", 0.1, (1.0, 1.5), (3.0, 1.5))
    foreign = T("N", "F.Cu", 0.1, (6.0, 0.25), (5.54, 0.25))
    corner = T("N", "F.Cu", 0.1, (0.5, -1.0), (0.5, 0.0))
    centred = T("N", "F.Cu", 0.1, (0.25, -1.0), (0.25, 0.25))
    # just outside the rounded corner of a pad with rounded corners
    rounded = PadCopper("R3", "1", "N", frozenset({"F.Cu"}), Shape(((0.0, 3.0), (0.5, 3.0), (0.5, 3.5), (0.0, 3.5)), 0.07))
    outside = T("N", "F.Cu", 0.1, (-1.0, 2.9), (-0.06, 2.95))
    out = routing.join_deeper(routing.Routes([graze, edge, deep, foreign, corner, centred, outside], []),
                              [pad, pour, other, rounded], depth=0.25)
    added = out.tracks[7:]
    assert T("N", "F.Cu", 0.1, (-0.04, 0.25), (0.25, 0.25)) in added
    assert T("N", "F.Cu", 0.1, (2.0, 1.0), (2.25, 1.0)) in added
    assert T("N", "F.Cu", 0.1, (0.5, 0.0), (0.25, 0.25)) in added
    assert T("N", "F.Cu", 0.1, (-0.06, 2.95), (0.25, 3.25)) in added
    assert len(added) == 4


def test_an_end_reaches_into_its_pour_clear_of_another_nets_via():
    """Another net's via inside the pour, just past the nearest point
    ``depth`` in: the piece goes to the nearest point that keeps the
    clearance from it, and with none in reach, none goes."""
    from kigen.copper import PadCopper
    T = routing.Track
    pour = PadCopper("~pour", "P", "N", frozenset({"B.Cu"}), Shape(((2.0, 0.0), (6.0, 0.0), (6.0, 4.0), (2.0, 4.0)), 0.0))
    edge = T("N", "B.Cu", 0.1, (1.0, 2.0), (2.0, 2.0))
    via = (("M", frozenset({"F.Cu", "B.Cu"}), Shape(((2.55, 2.0),), 0.3)))
    out = routing.join_deeper(routing.Routes([edge], []), [pour], depth=0.25, others=[via],
                              clearance=lambda a, b: 0.1)
    piece = out.tracks[1]
    assert piece.start == (2.0, 2.0) and piece.end[0] == pytest.approx(2.25)
    assert distance(Shape((piece.start, piece.end), 0.05), via[2]) >= 0.1 - 1e-6
    straight = routing.join_deeper(routing.Routes([edge], []), [pour], depth=0.25)
    assert straight.tracks[1] == T("N", "B.Cu", 0.1, (2.0, 2.0), (2.25, 2.0))
    walled = [("M", frozenset({"B.Cu"}), Shape(((2.0, -1.0), (2.0, 5.0)), 0.3))]
    assert len(routing.join_deeper(routing.Routes([edge], []), [pour], depth=0.25, others=walled,
                                   clearance=lambda a, b: 0.1).tracks) == 1


def test_a_stub_reaching_only_the_rim_of_its_via_goes():
    """A track from a via's centre to just its rim (its round end on the
    via and on nothing else) carries nothing: KiCad calls the end
    unconnected.  One whose outer end meets another track stays."""
    T = routing.Track
    via = routing.Via("N", (0.0, 0.0), 0.3, 0.15)
    stub = T("N", "F.Cu", 0.1, (0.0, 0.0), (0.2, 0.0))
    first = T("N", "B.Cu", 0.1, (0.0, 0.0), (0.2, 0.0))
    onward = T("N", "B.Cu", 0.1, (0.2, 0.0), (3.0, 0.0))
    end = Shape(((2.9, -0.1), (3.1, -0.1), (3.1, 0.1), (2.9, 0.1)), 0.0)
    from kigen.copper import PadCopper
    pads = [PadCopper("R1", "1", "N", frozenset({"B.Cu"}), end),
            PadCopper("R2", "1", "N", frozenset({"F.Cu", "B.Cu"}), Shape(((-3.0, 0.0),), 0.3), hole=0.3)]
    tie = T("N", "F.Cu", 0.1, (-3.0, 0.0), (0.0, 0.0))
    out = routing.prune_dangling(routing.Routes([stub, first, onward, tie], [via]), pads)
    assert stub not in out.tracks
    assert first in out.tracks and onward in out.tracks and via in out.vias


def test_a_via_met_on_one_layer_gives_way_to_tracks_meeting_at_its_centre():
    """Two tracks of one layer whose ends meet only through a via (and a
    stub that leads nowhere, its other layer): the stub and the via go and
    the tracks are carried to the via's centre, where they meet."""
    from kigen.copper import PadCopper
    T = routing.Track
    via = routing.Via("N", (0.0, 0.0), 0.3, 0.15)
    a = T("N", "In2.Cu", 0.15, (-3.0, 0.0), (-0.05, 0.05))
    b = T("N", "In2.Cu", 0.15, (0.0, 0.0), (3.0, 0.0))
    stub = T("N", "F.Cu", 0.1, (0.0, 0.0), (0.1, 0.17))
    pads = [PadCopper("R1", "1", "N", frozenset({"In2.Cu"}), Shape(((-3.0, 0.0),), 0.2)),
            PadCopper("R2", "1", "N", frozenset({"In2.Cu"}), Shape(((3.0, 0.0),), 0.2))]
    out = routing.prune_dangling(routing.Routes([a, b, stub], [via]), pads)
    assert out.vias == [] and stub not in out.tracks
    assert a in out.tracks and b in out.tracks
    assert T("N", "In2.Cu", 0.15, (-0.05, 0.05), (0.0, 0.0)) in out.tracks


def _filled(points, net="GND", layer="In1.Cu"):
    pts = " ".join(f"(xy {x} {y})" for x, y in points)
    return parse(f'(zone (net 1) (net_name "{net}") (layer "{layer}") (uuid "u") '
                 f'(filled_polygon (layer "{layer}") (pts {pts})))')


def _fractured(outline, holes):
    """KiCad's way: one ring, each hole reached by a slit from the
    outline's first point and back."""
    points = list(outline)
    for hole in holes:
        points += [hole[0], *hole[1:], hole[0], outline[0]]
    return points


OUTER = [(0, 0), (10, 0), (10, 10), (0, 10)]


def test_a_web_between_two_knockouts_is_found():
    """A knockout pointing at another, 0.03 mm short of it: the fill
    between is a web narrower than 0.1 mm, found once, at its narrowest;
    KiCad's slits between the rings are no web."""
    left = [(2, 4), (2, 6), (4.985, 6), (4.985, 4)]
    right = [(5.015, 5), (6, 6), (8, 6), (8, 4), (6, 4)]
    webs = routing.fill_webs(_filled(_fractured(OUTER, [left, right])), 0.1)
    assert len(webs) == 1
    layer, p, q, width = webs[0]
    assert layer == "In1.Cu" and width == pytest.approx(0.03)
    assert {round(p[0], 3), round(q[0], 3)} == {4.985, 5.015}


def test_knockouts_far_enough_apart_leave_no_web():
    left = [(2, 4), (2, 6), (4.9, 6), (4.9, 4)]
    right = [(5.1, 4), (5.1, 6), (8, 6), (8, 4)]
    assert routing.fill_webs(_filled(_fractured(OUTER, [left, right])), 0.1) == []


def test_a_web_on_the_zones_own_pad_is_none():
    """Between the gaps of a thermal relief lies the zone's own pad:
    KiCad measures the net's copper together, so it is no web."""
    left = [(2, 4), (2, 6), (4.985, 6), (4.985, 4)]
    right = [(5.015, 4), (5.015, 6), (8, 6), (8, 4)]
    zone = _filled(_fractured(OUTER, [left, right]))
    on_pad = lambda net, layer, p: net == "GND" and abs(p[0] - 5) < 0.5  # noqa: E731
    assert routing.fill_webs(zone, 0.1, covered=on_pad) == []


def test_a_web_cut_spans_the_web_into_both_knockouts():
    cut = routing.web_cut((4.985, 5.0), (5.015, 5.0), 0.1)
    xs, ys = [x for x, _ in cut], [y for _, y in cut]
    assert min(xs) == pytest.approx(4.685) and max(xs) == pytest.approx(5.315)
    assert min(ys) == pytest.approx(4.9) and max(ys) == pytest.approx(5.1)
    node = routing.fill_keepout_node("In3.Cu", cut, "u1", "web 0")
    text = dumps(node)
    assert "(copperpour not_allowed)" in text and "(tracks allowed)" in text and '(layer "In3.Cu")' in text


def test_a_nets_wiring_is_dropped_from_a_design():
    """The wires and vias of the nets a Freerouting warning names leave
    the design's wiring; the others stay."""
    text = ('(pcb x\n  (network\n    (net A (pins U1-1 U2-1))\n  )\n  (wiring\n'
            '    (wire (path F.Cu 100  0 0  1000 0)(net A)(type route))\n'
            '    (wire (path F.Cu 100  0 50  1000 50)(net "/esc2/INL_B")(type route))\n'
            '    (via "Via[0-5]_300:150_um" 500 500 (net "/esc2/INL_B")(type route))\n  )\n)\n')
    warning = "2026-12-30 06:02:49.166 [main] WARN  The normalization of net '/esc2/INL_B' failed."
    assert routing.stopped_nets(warning) == ["/esc2/INL_B"]
    out = routing.drop_wiring(text, routing.stopped_nets(warning))
    assert "INL_B" not in out and "(net A)(type route)" in out
    parse(out)
    assert routing.drop_wiring(text, []) == text
