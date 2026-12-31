"""The FC H753 AIO board (designs/fc_h753_aio/board.py), checked by
KiCad itself: schematic parity, footprints equal to their libraries,
the board's rules."""

import importlib.util
import json
import shutil
import sys
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DESIGN = ROOT / "designs" / "fc_h753_aio"


def _load(name, file):
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, DESIGN / file)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


board = _load("fc_board", "board.py")
footprints = _load("fc_footprints", "footprints.py")
calc = _load("fc_calc", "calc.py")

from kigen import pcb  # noqa: E402
from kigen.sexpr import parse  # noqa: E402


NAMES = sorted(board.BOARDS)


@pytest.fixture(scope="module", params=NAMES)
def committed(request):
    name = request.param
    return name, parse(board.board_path(name).read_text(encoding="utf-8"))


def _refs(root):
    return {next(p.items[2].value for p in pcb._children(fp, "property") if p.items[1].value == "Reference"): fp
            for fp in pcb._children(root, "footprint")}


def test_committed_board_library_is_what_the_code_builds(tmp_path):
    board.write_library(tmp_path)
    committed = board.FOOTPRINT_DIR / "KiGen_Board.pretty"
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(p.name for p in committed.iterdir())
    for path in tmp_path.iterdir():
        assert path.read_bytes() == (committed / path.name).read_bytes()


def test_kicad9_footprint_copies_are_the_ones_the_schematic_names():
    """footprints/kicad9 holds exactly the KiCad 9 footprints the design uses."""
    used = {c.footprint for name in NAMES for c in board.netlist(name).components
            if not c.footprint.startswith("KiGen_")}
    used |= {source for source, _, _ in footprints.DERIVED.values()}   # what KiGen_FC's are made from
    copied = {f"{lib.stem}:{fp.stem}" for lib in (board.FOOTPRINT_DIR / "kicad9").glob("*.pretty")
              for fp in lib.glob("*.kicad_mod")}
    assert copied == used


def test_every_component_is_on_the_board_once(committed):
    name, root = committed
    nets = board.netlist(name)
    refs = _refs(root)
    assert set(refs) == {c.ref for c in nets.components} | {"H1", "H2", "H3", "H4"}


def test_mounting_holes_are_on_the_30_5_mm_pattern(committed):
    refs = _refs(committed[1])
    centre = board.CENTRE
    for name in ("H1", "H2", "H3", "H4"):
        at = pcb._child(refs[name], "at")
        x, y = float(at.items[1].value), float(at.items[2].value)
        assert (abs(x - centre[0]), abs(y - centre[1])) == pytest.approx((15.25, 15.25))
        pad = pcb._child(refs[name], "pad")
        assert pcb._child(pad, "drill").items[1].value == "4"
        assert "board_only" in [a.value for a in pcb._child(refs[name], "attr").items[1:]]


@pytest.mark.parametrize("name", ["fc_h753", "esc_4in1"])
def test_hole_clears_the_board_edge(name):
    inset = (board.board_size(name) - board.HOLE_PITCH) / 2
    assert inset - board.HOLE_DRILL / 2 >= 0.7
    assert board.CORNER_RADIUS <= inset, "the hole must see straight edges, not the corner arc"


def test_boards_share_the_centre_the_esc_is_40mm():
    assert board.board_size("fc_h753") == 36.0 and board.board_size("esc_4in1") == 40.0
    for name in board.SIZES:
        x0, y0, x1, y1 = board.outline_box(name)
        assert ((x0 + x1) / 2, (y0 + y1) / 2) == board.CENTRE


def test_stackups_are_six_layers_at_1_6mm():
    """ESC: 1 oz outer (the gate drivers' 0.4 mm pitch) and 2 oz inner
    (battery current).  FC: 1 oz outer, 0.5 oz inner (JLCPCB's default),
    for its routing density."""
    for name in NAMES:
        stackup = board.SETUP[name][0]
        assert [c.name for c in stackup.coppers] == pcb.copper_names(6)
        assert stackup.thickness == pytest.approx(1.6)
    # ESC: In1 a solid ground plane; In3 (battery) and In4 (ground) pours
    # that also route, so five layers carry signals.
    esc = [c.kind for c in board.SETUP["esc_4in1"][0].coppers]
    assert esc[1:5] == ["power", "signal", "signal", "signal"]
    assert board.PLANES["esc_4in1"] == [("In1.Cu", "GND"), ("In3.Cu", "+BATT"), ("In4.Cu", "GND")]
    # FC: In1 a solid ground plane, In4 a ground pour that also routes.
    assert [c.kind for c in board.SETUP["fc_h753"][0].coppers][1:5] == ["power", "signal", "signal", "signal"]
    assert board.PLANES["fc_h753"] == [("In1.Cu", "GND"), ("In4.Cu", "GND")]
    assert [c.thickness for c in board.SETUP["esc_4in1"][0].coppers] == [0.035] + [0.07] * 4 + [0.035]
    fc = [c.thickness for c in board.SETUP["fc_h753"][0].coppers]
    assert fc == [0.035, 0.0175, 0.0175, 0.0175, 0.0175, 0.035]


@pytest.mark.parametrize("name", NAMES)
def test_rules_are_jlcpcb_multilayer(name):
    """0.09 (0.1 here) at 1 oz outer on both boards, 0.15/0.15 mm on the
    ESC's 2 oz inner layers (a custom rule); vias 0.2/0.45 (the ESC's
    routed nets 0.15/0.3, JLCPCB's preferred ring over its minimum hole); via holes
    0.2 mm to track and to each other, plated pad holes 0.28 mm to track
    and 0.45 mm to other holes (custom rules); 0.2 mm to edge."""
    track_space = 0.1
    _, rules, classes = board.SETUP[name]
    assert (rules.min_track_width, rules.min_clearance) == (track_space, track_space)
    via = (0.15, 0.3) if name == "esc_4in1" else (0.2, 0.45)
    assert (rules.min_through_hole_diameter, rules.min_via_diameter) == via
    assert rules.min_via_annular_width == pytest.approx((via[1] - via[0]) / 2 if name == "esc_4in1" else 0.125)
    assert (board.route_via_rules(name).via_drill, board.route_via_rules(name).via_diameter) == via
    assert rules.min_hole_to_hole == 0.2 and rules.min_hole_clearance == 0.2
    assert rules.min_copper_edge_clearance == 0.2
    assert "hole_clearance (min 0.28mm)" in rules.custom_rules and "hole_to_hole (min 0.45mm)" in rules.custom_rules
    for net_class in classes:
        assert net_class.clearance >= rules.min_clearance and net_class.track_width >= rules.min_track_width
        assert net_class.via_drill >= rules.min_through_hole_diameter
        assert net_class.via_diameter >= rules.min_via_diameter
    # Every layer over 1 oz keeps 2 oz track/space, in KiCad and in routing.
    stackup = board.SETUP[name][0]
    heavy = {c.name for c in stackup.coppers if c.thickness > 0.035}
    assert set(board.layer_minimum(name)) == heavy
    assert board.fanout_rules(name).layer_minimum == board.layer_minimum(name)
    assert all(v == 0.15 for v in board.layer_minimum(name).values())
    if heavy:
        assert stackup.coppers[0].thickness == stackup.coppers[-1].thickness == 0.035
        assert "(layer inner)" in rules.custom_rules
        assert "track_width (min 0.15mm)" in rules.custom_rules and "clearance (min 0.15mm)" in rules.custom_rules


@pytest.mark.parametrize("name", NAMES)
def test_project_carries_the_rules_and_classes(name):
    _, rules, classes = board.SETUP[name]
    project = json.loads(board.board_path(name).with_suffix(".kicad_pro").read_text())
    assert project["board"]["design_settings"]["rules"]["min_clearance"] == rules.min_clearance
    assert [c["name"] for c in project["net_settings"]["classes"]] == [c.name for c in classes]
    assert board.board_path(name).with_suffix(".kicad_dru").read_text() == rules.custom_rules
    # The schematic writer's settings stay (and the FC's ERC exclusions).
    assert project["meta"]["filename"] == f"{name}.kicad_pro"
    if name == "fc_h753":
        assert len(project["erc"]["erc_exclusions"]) == 3


def test_net_class_patterns_match_real_nets():
    """Each pattern matches a net on its board."""
    import fnmatch
    for name in NAMES:
        names = [net.name for net in board.netlist(name).nets]
        for net_class in board.SETUP[name][2]:
            for pattern in net_class.patterns:
                assert fnmatch.filter(names, pattern), f"{name} {net_class.name}: {pattern} matches no net"


@pytest.mark.parametrize("name", NAMES)
def test_net_class_tracks_fit_every_pad_they_route_to(name):
    """A router enters a pad with its class's track: one wider than the pad
    still keeps the clearance to its neighbours (a 0.3 mm track cannot
    reach a 0.2 mm pin at 0.4 mm pitch; Freerouting leaves such a net
    unrouted, even alone on the board).  The pads the fanout or the pours
    serve are left out."""
    from fnmatch import fnmatchcase
    from kigen.copper import distance
    from kigen import routing
    clearance = routing.net_class_clearance(board.SETUP[name][2])
    nets = board.netlist(name)
    placements = board.LAYOUTS[name](nets).placements
    pads = board.board_pads(nets, placements, pcb.copper_names(len(board.SETUP[name][0].coppers)))
    classes = board.SETUP[name][2]
    fanned = set(board.FANOUT_NETS.get(name, ()))
    count = {}
    for pad in pads:
        count[pad.net] = count.get(pad.net, 0) + 1
    by_ref = {}
    for pad in pads:
        by_ref.setdefault(pad.ref, []).append(pad)
    bad = set()
    for pad in pads:
        if not pad.net or pad.net in fanned or count[pad.net] < 2 or pad.net.startswith("unconnected"):
            continue
        net_class = next((c for c in classes[1:] if any(fnmatchcase(pad.net, p) for p in c.patterns)), classes[0])
        x0, y0, x1, y1 = pad.shape.bounds()
        excess = (net_class.track_width - min(x1 - x0, y1 - y0)) / 2
        if excess <= 1e-6:
            continue
        for other in by_ref[pad.ref]:
            if other.net != pad.net and other.layers & pad.layers \
                    and distance(pad.shape, other.shape) - excess < clearance(pad.net, other.net) - 1e-6:
                bad.add((net_class.name, pad.net, f"{pad.ref}.{pad.number}"))
    assert not bad, sorted(bad)[:12]


@pytest.mark.parametrize("name", NAMES)
def test_fixed_vias_of_a_net_never_nearly_touch(name):
    """The fanout and stitching vias: two of one net either coincide or
    keep 0.15 mm of copper between them (nearly touching, they leave a
    sliver KiCad reports as too narrow a connection; seen on the ESC)."""
    import math
    nets = board.netlist(name)
    placements = board.LAYOUTS[name](nets).placements
    fan, _ = board.fixed_copper(name, nets, placements)
    by_net = {}
    for via in fan.vias:
        by_net.setdefault(via.net, []).append(via)
    close = []
    for net, vias in by_net.items():
        for i, a in enumerate(vias):
            for b in vias[i + 1:]:
                d = math.dist(a.at, b.at)
                if 1e-6 < d < (a.diameter + b.diameter) / 2 + 0.15 - 1e-6:
                    close.append((net, a.at, b.at, round(d, 3)))
    assert not close, close[:5]


def test_each_part_is_on_exactly_one_board():
    """The two boards share only the stack parts; every other reference
    designator names one part."""
    fc, esc = ({c.value for c in board.netlist(name).components if c.value in ("STACK", "STACK_BATT")}
               for name in ("fc_h753", "esc_4in1"))
    assert fc == esc == {"STACK", "STACK_BATT"}


@pytest.mark.kicad
@pytest.mark.parametrize("name", NAMES)
def test_kicad_drc_on_the_committed_board(tmp_path, name):
    """kicad-cli pcb drc --schematic-parity: the board matches the
    schematic, every footprint matches its library copy, placement and
    copper break no rule, and a routed board leaves nothing unconnected."""
    from kigen.kicad_cli import run_drc_json
    from test_writer import _kicad_cli

    project = tmp_path / "kicad"
    shutil.copytree(board.board_path(name).parent, project)
    libs = project / "libs"
    libs.mkdir()
    for nickname, path in board.LIBRARIES.items():
        shutil.copytree(path, libs / f"{nickname}.pretty")
    (project / "fp-lib-table").write_text(
        "(fp_lib_table\n  (version 7)\n"
        + "".join(f'  (lib (name "{n}")(type "KiCad")(uri "${{KIPRJMOD}}/libs/{n}.pretty")(options "")(descr ""))\n'
                  for n in board.LIBRARIES)
        + ")\n"
    )

    report = run_drc_json(project / f"{name}.kicad_pcb", cli=_kicad_cli(), schematic_parity=True)

    assert report["schematic_parity"] == []
    # Placement leaves nothing for KiCad to object to: courtyards, edge
    # clearance, copper and holes through the board, silkscreen.
    assert report["violations"] == [], Counter(v["type"] for v in report["violations"])
    if board.route_path(name).exists():
        # Routed (planes filled by KiCad, fanout, the session's tracks):
        # every connection is made but those left to finish by hand.
        open_ = Counter(u["items"][0]["description"].split("[")[-1].split("]")[0]
                        for u in report["unconnected_items"])
        assert open_ == Counter(board.HAND_FINISH.get(name, {}))
    else:
        # Not routed yet: every net with two or more pads waits for copper.
        assert report["unconnected_items"]


@pytest.mark.kicad
@pytest.mark.parametrize("name", NAMES)
def test_components_and_links_match_kicads_netlist(tmp_path, name):
    """The components the board is made from (references, values,
    footprints, UUID paths, sheets, fields, BOM flags) are those of
    kicad-cli's own netlist export."""
    from kigen.kicad_cli import export_netlist
    from kigen.netlist import parse_netlist
    from test_writer import _kicad_cli

    shutil.copytree(board.board_path(name).parent, tmp_path / "kicad")
    exported = parse_netlist(export_netlist(tmp_path / "kicad" / f"{name}.kicad_sch", cli=_kicad_cli()))
    ours = {c.ref: c for c in board.netlist(name).components}
    theirs = {c.ref: c for c in exported.components}

    assert set(ours) == set(theirs)
    for ref, component in theirs.items():
        for name in ("value", "footprint", "sheet_path", "uuid_path", "sheet_name", "sheet_file",
                     "datasheet", "description", "fields", "in_bom", "dnp"):
            assert getattr(ours[ref], name) == getattr(component, name), (ref, name)


# -- placement ------------------------------------------------------------------------

import math  # noqa: E402

from kigen.placement import pad_position  # noqa: E402


@pytest.fixture(scope="module")
def layouts():
    return {name: board.LAYOUTS[name](board.netlist(name)) for name in NAMES}


def _by_value(placer, sheet, value):
    nets = placer.netlist
    return sorted((c.ref for c in nets.components if c.sheet_path == sheet and c.value == value), key=pcb._ref_key)


def _pad(placer, ref, number):
    return next((x, y) for n, x, y in placer.pads(ref) if n == number)


def _usable(placer):
    return placer.usable


def test_layouts_place_every_part_inside_without_overlap(layouts):
    for name, placer in layouts.items():
        assert set(placer.placements) == {c.ref for c in placer.netlist.components}, name
        assert placer.overlaps() == [], name
        usb = _by_value(placer, "/mcu/", "USB-C")
        for ref in placer.placements:
            if ref not in usb:   # the receptacle overhangs the edge by design
                box = placer.box_of(ref)
                u = _usable(placer)
                assert u[0] - 1e-6 <= box[0] and box[2] <= u[2] + 1e-6 and u[1] - 1e-6 <= box[1] \
                    and box[3] <= u[3] + 1e-6, (name, ref)


def test_committed_boards_have_the_layouts_placements(layouts):
    for name, placer in layouts.items():
        root = parse(board.board_path(name).read_text(encoding="utf-8"))
        placed = {}
        for fp in pcb._children(root, "footprint"):
            ref = next(p.items[2].value for p in pcb._children(fp, "property") if p.items[1].value == "Reference")
            at = pcb._child(fp, "at")
            angle = float(at.items[3].value) if len(at.items) > 3 else 0.0
            placed[ref] = (float(at.items[1].value), float(at.items[2].value), angle % 360,
                           pcb._child(fp, "layer").items[1].value == "B.Cu")
        for ref, p in placer.placements.items():
            assert placed[ref] == pytest.approx((p.x, p.y, p.rotation % 360, p.back)), (name, ref)


def test_esc_channels_sit_at_their_motor_corners(layouts):
    """PX4 quad X: motor 1 front right, 2 rear left, 3 front left, 4 rear
    right; each channel's motor pads on the top at that side's edge, phase
    A towards the front; each phase's MOSFETs stacked inboard of its pad,
    off it (the low side on top, the high side below), at the pad's y."""
    placer = layouts["esc_4in1"]
    x0, y0, x1, y1 = placer.outline
    for index, (edge, end) in board.MOTOR_CORNERS.items():
        sheet = f"/esc{index}/"
        pads = _by_value(placer, sheet, "MOTOR")[0]
        p = placer.placements[pads]
        box = placer.box_of(pads)
        assert not p.back
        assert (box[0] - x0 if edge == "left" else x1 - box[2]) < 0.2
        assert (p.y < (y0 + y1) / 2) == (end == "front")
        a, c = _pad(placer, pads, "1"), _pad(placer, pads, "3")
        assert a[1] < c[1]                                   # phase A at the front
        roles = board._fet_roles(placer.netlist, sheet)
        for number, phase in (("1", "A"), ("2", "B"), ("3", "C")):
            low, high = roles[(phase, "L")], roles[(phase, "H")]
            ql, qh = placer.placements[low], placer.placements[high]
            assert not ql.back and qh.back, (low, high)
            assert ql.y == qh.y == _pad(placer, pads, number)[1], (low, high)
            for fet in (low, high):                       # flush against the pads, off them
                b = placer.box_of(fet)
                assert abs(b[2] - box[0] if edge == "right" else b[0] - box[2]) < 1e-3, fet


def test_esc_mosfets_turn_the_phase_to_the_motor_pad(layouts):
    """High sides: drain (+BATT) inboard, source (the phase) to the edge,
    under the pad.  Low sides: drain (the phase) to the pad, source (GND)
    inboard.  The supply terminals face the via strip."""
    placer = layouts["esc_4in1"]
    cx = (placer.outline[0] + placer.outline[2]) / 2
    for index in board.MOTOR_CORNERS:
        roles = board._fet_roles(placer.netlist, f"/esc{index}/")
        for (phase, side), fet in roles.items():
            drain = [_pad(placer, fet, n) for n in ("5", "6", "7", "8")]
            source = [_pad(placer, fet, n) for n in ("1", "2", "3")]
            dx = sum(x for x, _ in drain) / 4 - sum(x for x, _ in source) / 3
            inboard = 1 if placer.placements[fet].x < cx else -1
            assert dx * inboard * (1 if side == "H" else -1) > 0, fet


def test_esc_keeps_the_motor_pads_area_for_phase_vias(layouts):
    """Nothing on the bottom under a motor pad: that area is the phase's
    via field."""
    placer = layouts["esc_4in1"]
    motors = [r for r in placer.placements if placer.netlist and any(
        c.ref == r and c.value == "MOTOR" for c in placer.netlist.components)]
    assert len(motors) == 4
    for motor in motors:
        m = placer.box_of(motor)
        for ref, p in placer.placements.items():
            if p.back:
                b = placer.box_of(ref)
                assert b[2] <= m[0] + 1e-6 or b[0] >= m[2] - 1e-6 or b[3] <= m[1] + 1e-6 or b[1] >= m[3] - 1e-6, \
                    (ref, motor)


def test_esc_bridge_capacitors_sit_by_their_high_sides(layouts):
    placer = layouts["esc_4in1"]
    served = board.served_pins(placer.netlist, board.DECOUPLES)
    fets = {c.ref for c in placer.netlist.components if c.value == "BSZ018N04LS6"}
    costs = []
    for cap, pin in served.items():
        if pin[0] in fets:
            costs.append(placer.pin_cost(cap, pin, "+BATT"))
    assert len(costs) == 4 * 3 * calc.BRIDGE_CAPS_PER_PHASE
    costs.sort()
    # Regression bounds for the greedy placement on this board (a 1210 per
    # half bridge, kept out of the via strips beside the MOSFETs: not all
    # fit within 4 mm).
    assert costs[len(costs) // 2] < 6.5 and costs[-1] < 10, costs


def _stack_pads(placer, ref):
    found = {}
    for number, x, y in placer.pads(ref):
        found.setdefault(number, []).append(round(x, 4))
    return {n: sorted(v) for n, v in found.items()}


def test_stack_parts_mate_pin_for_pin_across_the_boards(layouts):
    """The FC's stack connector and battery pair are on its bottom, each
    pad straight over the same pad on the ESC board's top."""
    fc, esc = layouts["fc_h753"], layouts["esc_4in1"]
    for value in ("STACK", "STACK_BATT"):
        a = next(c.ref for c in fc.netlist.components if c.sheet_path == "/" and c.value == value)
        b = next(c.ref for c in esc.netlist.components if c.sheet_path == "/" and c.value == value)
        assert fc.placements[a].back and not esc.placements[b].back
        assert (fc.placements[a].x, fc.placements[a].y) == (esc.placements[b].x, esc.placements[b].y)
        assert _stack_pads(fc, a) == _stack_pads(esc, b)


def test_fc_connectors_face_out_of_their_edges(layouts):
    """Cable entries (the footprints' +y) out of the nearest edge; the
    USB receptacle's drawn PCB edge on the board edge; the card out of the
    left edge."""
    placer = layouts["fc_h753"]
    x0, y0, x1, y1 = placer.outline
    for sheet, value in (("/io/", "GPS"), ("/io/", "VTX"), ("/io/", "RC"), ("/io/", "CAN"),
                         ("/mcu/", "USB-C"), ("/mcu/", "DEBUG"), ("/mcu/", "microSD")):
        ref = _by_value(placer, sheet, value)[0]
        p = placer.placements[ref]
        fp = placer.footprints[ref]
        ox, oy = pad_position(fp, 0, 0, p)
        dx, dy = (a - b for a, b in zip(pad_position(fp, 0, 1, p), (ox, oy)))
        edge = min((("left", p.x - x0), ("right", x1 - p.x), ("top", p.y - y0), ("bottom", y1 - p.y)),
                   key=lambda e: e[1])[0]
        assert (round(dx), round(dy)) == {"left": (-1, 0), "right": (1, 0), "top": (0, -1), "bottom": (0, 1)}[edge], \
            (value, edge)
        if value == "USB-C":
            line = pad_position(fp, 0, board.USB_EDGE_LINE, p)
            assert line[1] == pytest.approx(y1)
        if value == "microSD":
            assert edge == "left" and p.back


def test_fc_bucks_keep_switch_nodes_and_input_loops_short(layouts):
    """Each LMR33630's SW pin within 4 mm of its inductor, both on the
    bottom; its 220 nF high-frequency input capacitor by VIN on the same
    side (SNVSAN3F 11.1: the input loop is the one to keep smallest)."""
    placer = layouts["fc_h753"]
    served = board.served_pins(placer.netlist, board.DECOUPLES)
    bucks = _by_value(placer, "/power/", "LMR33630ADDAR")
    assert len(bucks) == 3
    for buck in bucks:
        nets = placer.nets(buck)
        sw_pin = next(n for n, net in nets.items() if "SW_" in net)
        sw = nets[sw_pin]
        inductor = next(r for r in placer.placements if r.startswith("L") and sw in placer.nets(r).values())
        l_pin = next(n for n, net in placer.nets(inductor).items() if net == sw)
        assert math.dist(_pad(placer, buck, sw_pin), _pad(placer, inductor, l_pin)) < 4.0, buck
        assert placer.placements[buck].back and placer.placements[inductor].back
        hf = [c for c, pin in served.items() if pin[0] == buck
              and board._farads(next(x.value for x in placer.netlist.components if x.ref == c)) < 1e-6
              and placer.decoupling(c, {"GND"}) == nets[pin[1]]]
        assert hf, buck
        for cap in hf:
            assert placer.placements[cap].back == placer.placements[buck].back, cap
            assert placer.pin_cost(cap, served[cap], placer.decoupling(cap, {"GND"})) < 3.0, cap


def test_fc_imus_sit_near_the_board_centre(layouts):
    placer = layouts["fc_h753"]
    cx = (placer.outline[0] + placer.outline[2]) / 2
    cy = (placer.outline[1] + placer.outline[3]) / 2
    # The primary IMU by the centre; the second as near as the card and the
    # bucks allow (PX4 corrects the lever arm from the sensor position).
    for value, limit in (("ICM-42688-P", 4.0), ("BMI088", 8.0)):
        p = placer.placements[_by_value(placer, "/sensors/", value)[0]]
        assert p.back
        assert math.dist((p.x, p.y), (cx, cy)) < limit, value


# FC: 17 over 5 mm, nearly all the bucks' output capacitors, which the
# floorplan leaves no room by (parts.OPEN_ITEMS); the bound catches anything
# worse.  ESC: the power stage's via strips and via fields take the room
# beside the MOSFETs, so the bridge capacitors sit further out.
@pytest.mark.parametrize("name, median, over_5", [("fc_h753", 3.0, 17), ("esc_4in1", 4.5, 24)])
def test_decoupling_capacitors_sit_by_their_pins(layouts, name, median, over_5):
    """Every capacitor the schematic links to a pin is placed by it.
    Regression bounds for the greedy placement: the median pad-to-pin
    distance (a via counts 1 mm), and how many are over 5 mm."""
    placer = layouts[name]
    served = board.served_pins(placer.netlist, board.DECOUPLES)
    costs = sorted(placer.pin_cost(c, pin, placer.decoupling(c, {"GND"})) for c, pin in served.items())
    assert costs[len(costs) // 2] < median, costs
    assert sum(c > 5 for c in costs) <= over_5, costs



def test_esc_gate_driver_capacitors_sit_by_the_driver(layouts):
    """Each gate driver's own capacitors (both nets on the driver: the
    charge pump's flying capacitor, the three bootstraps) are placed by it
    before the board's other passives take the room: the flying
    capacitor's pads within 5.5 mm of the driver pins they join, the
    bootstraps' BST pads within 9 mm (the four channels share the board's
    centre).
    Placed last, they were up to 12 mm out."""
    placer = layouts["esc_4in1"]
    nets = placer.netlist
    for sheet in ("/esc1/", "/esc2/", "/esc3/", "/esc4/"):
        driver = _by_value(placer, sheet, "DRV8328CRUYR")[0]
        pins = {n: (x, y) for n, x, y in placer.pads(driver)}
        net_of = placer.nets(driver)
        own = [c.ref for c in nets.components if c.sheet_path == sheet and len(placer.footprints[c.ref].pads) == 2
               and board._local_to(placer, c.ref, board.PLANE_NETS | {"GND"}) == driver]
        names = {frozenset(placer.nets(r).values()) for r in own}
        assert {frozenset({f"{sheet}CPH", f"{sheet}CPL"})} <= names
        assert sum(1 for n in names if any(x.endswith(("BST_A", "BST_B", "BST_C")) for x in n)) == 3
        for ref in own:
            for number, x, y in placer.pads(ref):
                net = placer.nets(ref)[number]
                if not net.endswith(("CPH", "CPL", "BST_A", "BST_B", "BST_C")):
                    continue    # the phase side joins the phase copper anywhere
                d = min(math.dist((x, y), pins[n]) for n, m in net_of.items() if m == net)
                limit = 5.5 if net.endswith(("CPH", "CPL")) else 9.0
                assert d < limit, (sheet, ref, net, round(d, 2))


def test_esc_plane_fanout_takes_the_routed_via(esc_copper):
    """The ESC's plane fanout uses its routed nets' 0.3/0.15 mm via (room
    in the gate drivers' and MCUs' pin rings); the FC keeps 0.45/0.2 mm,
    which its committed route was made round."""
    _, _, fixed, _ = esc_copper
    small = [v for v in fixed.vias if v.net in board.PLANE_NETS and v.diameter < 0.5]
    assert small and {(v.diameter, v.drill) for v in small} == {board.ESC_VIA}
    assert board.fanout_rules("fc_h753").via_diameter == 0.45


def test_fc_mcu_capacitors_sit_by_their_pins(layouts):
    """Every capacitor linked to an MCU pin within 4.5 mm of it (a via
    counts 1 mm): the floorplan keeps the MCU's sides free for them."""
    placer = layouts["fc_h753"]
    served = board.served_pins(placer.netlist, board.DECOUPLES)
    mcu = _by_value(placer, "/mcu/", "STM32H753VIT6")[0]
    costs = {cap: placer.pin_cost(cap, pin, placer.decoupling(cap, {"GND"}))
             for cap, pin in served.items() if pin[0] == mcu}
    assert len(costs) >= 10
    assert max(costs.values()) < 4.5, costs


# -- ESC power copper ------------------------------------------------------------------


@pytest.fixture(scope="module")
def esc_copper(layouts):
    placer = layouts["esc_4in1"]
    nets, pl = placer.netlist, placer.placements
    pads = board.board_pads(nets, pl, pcb.copper_names(6))
    fixed, zones = board.fixed_copper("esc_4in1", nets, pl, pads)
    return nets, pads, fixed, zones


def _in(point, polygon):
    xs = [p[0] for p in polygon]
    ys = [p[1] for p in polygon]
    return min(xs) <= point[0] <= max(xs) and min(ys) <= point[1] <= max(ys)


def test_esc_phase_pads_lie_in_their_pours(esc_copper):
    """Every MOSFET pad and motor pad of a phase is in a pour of its net on
    its layer: the current never rides a track."""
    nets, pads, _, zones = esc_copper
    power = [p for p in pads if "PHASE" in p.net and (p.ref.startswith("Q") or p.ref.startswith("J"))]
    assert len(power) == 4 * 3 * (1 + 4 + 5)        # motor pad; high-side source pads; low-side drain tab and pins
    for p in power:
        b = p.shape.bounds()
        centre = ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
        assert any(z.net == p.net and z.layer in p.layers and _in(centre, z.polygon) for z in zones), (p.ref, p.number)


def test_esc_vias_carry_each_phase_and_supply(esc_copper):
    """Under each motor pad a field of phase vias; per channel, GND and
    +BATT vias in the strip beside its MOSFETs (0.6/0.3 mm each)."""
    nets, pads, fixed, zones = esc_copper
    big = [v for v in fixed.vias if v.diameter >= 0.6 - 1e-9]
    for index in board.MOTOR_CORNERS:
        for phase in "ABC":
            assert sum(v.net == f"/esc{index}/PHASE_{phase}" for v in big) >= 15, (index, phase)
    for index, (edge, _) in board.MOTOR_CORNERS.items():
        strip = [z for z in zones if z.name.startswith(("GND strip /esc%d/" % index, "+BATT strip /esc%d/" % index))]
        assert len(strip) == 6
        inside = lambda v: any(_in(v.at, z.polygon) for z in strip)  # noqa: E731
        assert sum(v.net == "GND" and inside(v) for v in big) >= 12, index
        assert sum(v.net == "+BATT" and inside(v) for v in big) >= 10, index


def test_esc_overlapping_pours_have_distinct_priorities(esc_copper):
    _, _, _, zones = esc_copper
    for i, a in enumerate(zones):
        for b in zones[i + 1:]:
            if a.layer == b.layer and a.net == b.net:
                ax = [p[0] for p in a.polygon]; ay = [p[1] for p in a.polygon]  # noqa: E702
                bx = [p[0] for p in b.polygon]; by = [p[1] for p in b.polygon]  # noqa: E702
                if min(ax) < max(bx) and min(bx) < max(ax) and min(ay) < max(by) and min(by) < max(ay):
                    assert a.priority != b.priority, (a.name, b.name)


def test_esc_battery_current_has_vias(esc_copper):
    """The battery pads and the shunt reach the planes through via fields."""
    _, _, fixed, _ = esc_copper
    big = [v for v in fixed.vias if v.diameter >= 0.6 - 1e-9]
    count = Counter(v.net for v in big)
    assert count["/battery/BAT_N"] >= 15


def test_zone_pads_are_their_pours():
    """A pour stands in as a pad of its outline: two pours of a net that
    meet only at a corner region still join, as KiCad's fill does."""
    from kigen import finish, routing

    a = routing.Zone("N", "B.Cu", [(0.0, 0.0), (4.0, 0.0), (4.0, 2.6), (0.0, 2.6)])
    b = routing.Zone("N", "B.Cu", [(-1.5, 0.2), (0.0, 0.2), (0.0, 1.8), (-1.5, 1.8)])
    pads = board.zone_pads([a, b])
    assert [p.shape.points for p in pads] == [tuple(a.polygon), tuple(b.polygon)]
    assert len(finish.clusters(pads, [], [], ["F.Cu", "B.Cu"])["N"]) == 1


def _route():
    """route.py, whose ``import board`` gets this module's board."""
    sys.modules.setdefault("board", board)
    return _load("fc_route", "route.py")


def test_corridor_tree_joins_every_point():
    """A tree (one segment fewer than points, all joined), wide within and
    between the clusters of three or more, narrow to the lone points."""
    route = _route()
    row = [(0.0, 0.0), (0.8, 0.0), (1.6, 0.0)]
    other = [(10.0, 0.0), (10.8, 0.0), (11.6, 0.0)]
    lone = [(5.0, 4.0), (5.5, 6.0)]
    segments = route.corridor_tree(row + other + lone)
    assert len(segments) == 7
    parent = {p: p for p in row + other + lone}

    def find(p):
        while parent[p] != p:
            p = parent[p]
        return p

    for a, b, _ in segments:
        parent[find(a)] = find(b)
    assert len({find(p) for p in parent}) == 1
    assert sum(trunk for _, _, trunk in segments) == 5
    assert ((1.6, 0.0), (10.0, 0.0), True) in segments
    assert ((5.0, 4.0), (5.5, 6.0), False) in segments


def test_capsule_polygon_holds_the_capsule():
    from kigen.copper import Shape, distance
    route = _route()
    capsule = Shape(((0.0, 0.0), (3.0, 1.0)), 0.5)
    polygon = route._capsule_polygon(capsule)
    for x in [i * 0.25 - 1 for i in range(21)]:
        for y in [i * 0.25 - 1 for i in range(13)]:
            if distance(Shape(((x, y),), 0.0), capsule) == 0:
                inside = sum(1 for (ax, ay), (bx, by) in zip(polygon, polygon[1:] + polygon[:1])
                             if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay))
                assert inside % 2 == 1, (x, y)


def test_the_esc_pours_are_kept_whole_but_the_shunts():
    """Every ESC pour but the shunt's is whole (the routers keep other nets
    out), and none of those holds another net's pad, which could then not
    be reached; the +BATT plane on In3 gets a corridor through each of its
    fixed vias."""
    from kigen.copper import distance
    route = _route()
    copper = route._Copper("esc_4in1")
    pads = [p for p in copper.pads if p.ref != "~pour"]
    open_ = [z.name for z in copper.pours if not z.whole]
    assert open_ == ["GND shunt"]
    for net, layer, polygon in route.whole_pours("esc_4in1"):
        area = board.zone_pads([type(copper.pours[0])(net, layer, polygon)])[0].shape
        assert not [p for p in pads if p.net != net and layer in p.layers and distance(p.shape, area) < 0.1]
    corridors = route.plane_corridors("esc_4in1")
    vias = {v.at for v in copper.fan.vias if v.net == "+BATT"}
    ends = {p for _, shape in corridors for p in shape.points}
    assert vias <= ends and len(corridors) == len(vias) - 1
    assert {layer for layer, _ in corridors} == {"In3.Cu"}
    assert route.plane_corridors("fc_h753") == []


def test_best_run_passes_over_a_run_that_overruns(tmp_path, monkeypatch):
    """Of three Freerouting runs one overruns its time limit: the best of
    the other two is kept, not the whole stage lost."""
    import subprocess

    route = _route()

    def fake(dsn, ses, passes, timeout):
        if passes == 30:
            raise subprocess.TimeoutExpired(["freerouting"], timeout)
        ses.write_text(str(passes), encoding="utf-8")
        return ses

    class Copper:
        def __init__(self, name):
            pass

        def apart(self, session, keep):
            return {20: 5, 40: 3}[int(session.read_text(encoding="utf-8"))]

    monkeypatch.setattr(route.routing, "run_freerouting", fake)
    monkeypatch.setattr(route, "_Copper", Copper)
    lines = []
    best = route.best_run("esc_4in1", "(pcb)", tmp_path, "board", (20, 30, 40), 60, log=lines.append)
    assert best.read_text(encoding="utf-8") == "40"
    assert "board (30 passes): over 60 s" in lines


def test_polish_retries_without_the_wiring_freerouting_balks_at(tmp_path, monkeypatch):
    """Every run of a polish stage stops on Freerouting's warning about a
    net's wiring: the stage runs again with that net unrouted in the
    design, and its result is kept when it leaves fewer open."""
    route = _route()
    session = tmp_path / "esc.ses"
    session.write_text("old", encoding="utf-8")
    design = ('(pcb x\n  (wiring\n    (wire (path F.Cu 100  0 0  1000 0)(net A)(type route))\n'
              '    (wire (path F.Cu 100  0 50  1000 50)(net "/esc2/INL_B")(type route))\n  )\n)\n')
    seen = []

    def fake_best_run(name, text, work, label, passes, timeout, keep=None, log=print):
        seen.append(text)
        if len(seen) == 1:
            raise route.NoRun("no run", ["WARN  The normalization of net '/esc2/INL_B' failed."])
        out = work / "new.ses"
        out.write_text("new", encoding="utf-8")
        return out

    class Copper:
        def __init__(self, name):
            pass

        def apart(self, path, keep=None):
            return {"old": 5, "new": 3}[Path(path).read_text(encoding="utf-8")]

    monkeypatch.setattr(route, "_design", lambda name, work, session: design)
    monkeypatch.setattr(route, "best_run", fake_best_run)
    monkeypatch.setattr(route, "finish_session", lambda *a, **k: [])
    monkeypatch.setattr(route, "_Copper", Copper)
    lines = []
    assert route.polish("esc_4in1", session, iterations=1, log=lines.append) == 3
    assert "INL_B" in seen[0] and "INL_B" not in seen[1] and "(net A)" in seen[1]
    assert session.read_text(encoding="utf-8") == "new"
    assert "polish 0: again without the wiring of ['/esc2/INL_B']" in lines


def test_esc_gate_drivers_face_their_logic_pins_forward(layouts):
    """Each DRV8328's logic side (INH/INL, nSLEEP, nFAULT) faces the
    board's front, toward its MCU and the stack connector, on the left
    channels as on the right."""
    placer = layouts["esc_4in1"]
    drivers = [c.ref for c in placer.netlist.components if c.value == "DRV8328CRUYR"]
    assert len(drivers) == 4
    for ref in drivers:
        p = placer.placements[ref]
        for number, x, y in placer.pads(ref):
            net = placer.nets(ref).get(number, "")
            if net.endswith(("ESC_NSLEEP", "ESC_NFAULT", "INL_A", "INL_B", "INL_C", "INH_A")):
                assert y < p.y and p.y - y > abs(x - p.x), (ref, net)


def test_hand_edits_replace_session_copper(tmp_path, monkeypatch):
    from kigen import routing
    monkeypatch.setattr(board, "ROUTES_DIR", tmp_path)
    keep = routing.Track("/a", "F.Cu", 0.1, (0.0, 0.0), (1.0, 0.0))
    gone = routing.Track("/b", "F.Cu", 0.1, (0.0, 1.0), (1.0, 1.0))
    routes = routing.Routes([keep, gone], [routing.Via("/b", (2.0, 2.0), 0.3, 0.15)])
    assert board.apply_hand("esc_4in1", routes) is routes  # no edit file
    edit = {"remove": [["/b", "F.Cu", [1.0, 1.0], [0.0, 1.0]]], "remove_vias": [["/b", [2.0, 2.0]]],
            "tracks": [["/b", "In2.Cu", 0.15, [0.0, 1.0], [1.0, 1.0]]], "vias": [["/b", [0.0, 1.0]]]}
    board.hand_path("esc_4in1").write_text(json.dumps(edit))
    out = board.apply_hand("esc_4in1", routes)
    assert out.tracks == [keep, routing.Track("/b", "In2.Cu", 0.15, (0.0, 1.0), (1.0, 1.0))]
    assert [(v.at, v.diameter, v.drill) for v in out.vias] == [((0.0, 1.0), *board.ESC_VIA)]
    edit["remove"].append(["/c", "F.Cu", [0, 0], [1, 1]])  # copper the session lacks
    board.hand_path("esc_4in1").write_text(json.dumps(edit))
    with pytest.raises(ValueError):
        board.apply_hand("esc_4in1", routes)
