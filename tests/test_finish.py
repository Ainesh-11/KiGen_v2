"""The finishing router: KiCad's connectivity, the maze search, rip-up,
and the session it writes."""

from __future__ import annotations

from kigen import copper, finish, routing
from kigen.copper import Shape, distance

T, V = routing.Track, routing.Via
LAYERS = ["F.Cu", "In1.Cu", "B.Cu"]


def _pad(ref, net, centre, half=0.3, layers=("F.Cu",)):
    x, y = centre
    box = ((x - half, y - half), (x + half, y - half), (x + half, y + half), (x - half, y + half))
    return copper.PadCopper(ref, "1", net, frozenset(layers), Shape(box, 0.0))


def _pieces(pads, routes, planes=None):
    return {net: len(p) for net, p in finish.clusters(pads, routes.tracks, routes.vias, LAYERS, planes).items()}


def test_clusters_follow_kicads_rules():
    a, b, c = _pad("R1", "N", (0, 0)), _pad("R2", "N", (4, 0)), _pad("R3", "N", (8, 0), layers=("B.Cu",))
    track = T("N", "F.Cu", 0.2, (0.35, 0), (3.65, 0))       # its round ends overlap both pads
    assert _pieces([a, b, c], routing.Routes([track], [])) == {"N": 2}
    # A track that ends on the middle of another track joins nothing.
    d = _pad("R4", "N", (2.0, 2.0))
    stub = T("N", "F.Cu", 0.2, (2.0, 0), (2.0, 1.65))
    assert _pieces([a, b, c, d], routing.Routes([track, stub], [])) == {"N": 3}
    # Through a via to the bottom pad: one piece.
    via = V("N", (6.0, 0), 0.45, 0.2)
    more = [T("N", "F.Cu", 0.2, (4.35, 0), (6.0, 0)), T("N", "B.Cu", 0.2, (6.0, 0), (7.65, 0))]
    assert _pieces([a, b, c], routing.Routes([track] + more, [via])) == {"N": 1}
    # A plane joins the vias and through pads on it; a track on it does not count.
    g1, g2 = _pad("C1", "GND", (0, 3)), _pad("C2", "GND", (6, 3))
    vias = [V("GND", (0.0, 3.0), 0.45, 0.2), V("GND", (6.0, 3.0), 0.45, 0.2)]
    assert _pieces([g1, g2], routing.Routes([], vias), {"GND": {"In1.Cu"}}) == {"GND": 1}
    assert _pieces([g1, g2], routing.Routes([], vias)) == {"GND": 2}


def _check_clearance(pads, routes, clearance):
    """Every new track keeps ``clearance`` from other nets' copper."""
    for t in routes.tracks:
        line = Shape((t.start, t.end), t.width / 2)
        for p in pads:
            if p.net != t.net and t.layer in p.layers:
                assert distance(line, p.shape) >= clearance - 1e-6
        for u in routes.tracks:
            if u.net != t.net and u.layer == t.layer:
                assert distance(line, Shape((u.start, u.end), u.width / 2)) >= clearance - 1e-6


OUTLINE = routing.Outline(-2.0, -3.0, 10.0, 3.0)
RULES = finish.FinishRules(grid=0.05, rounds=3, via=routing.FanoutRules(via_diameter=0.45, via_drill=0.2))


def test_finish_routes_round_a_wall():
    """Two pads with another net's wall between them on the top layer:
    the route goes round it or under it, keeping the clearance."""
    a, b = _pad("R1", "N", (0, 0)), _pad("R2", "N", (6, 0))
    wall = T("X", "F.Cu", 0.2, (3.0, -2.5), (3.0, 2.5))
    x1, x2 = _pad("R3", "X", (3.0, -2.6), 0.1), _pad("R4", "X", (3.0, 2.6), 0.1)
    pads = [a, b, x1, x2]
    done, left = finish.finish(pads, routing.Routes([], []), LAYERS, ["F.Cu", "B.Cu"], OUTLINE,
                               lambda n, m: 0.1, lambda n: 0.1, rules=RULES, fixed=routing.Routes([wall], []))
    assert left == []
    assert _pieces(pads, routing.Routes([wall] + done.tracks, done.vias)) == {"N": 1, "X": 1}
    _check_clearance(pads, routing.Routes([wall] + done.tracks, done.vias), 0.1)


def test_heavier_inner_copper_keeps_its_own_minimum():
    """The top is walled off; the way under is a slot in another net's
    copper on B.Cu.  A 0.1 mm track with 0.1 mm clearance fits a 0.35 mm
    slot; with B.Cu's minimum at 0.15 mm (2 oz under 1 oz) it does not,
    and through a 0.5 mm slot the track on B.Cu is 0.15 mm wide and keeps
    0.15 mm."""
    a, b = _pad("R1", "N", (0, 0), layers=("F.Cu", "B.Cu")), _pad("R2", "N", (6, 0), layers=("F.Cu", "B.Cu"))
    top = T("W", "F.Cu", 0.2, (3.0, -3.5), (3.0, 3.5))

    def slot(width):
        edge = (width + 0.1) / 2
        return [T("X", "B.Cu", 0.1, (3.0, -3.5), (3.0, -edge)), T("X", "B.Cu", 0.1, (3.0, edge), (3.0, 3.5))]

    def run(width, least):
        rules = finish.FinishRules(grid=0.025, rounds=1, via=RULES.via, layer_minimum=least)
        fixed = routing.Routes([top] + slot(width), [])
        return finish.finish([a, b], routing.Routes([], []), LAYERS, ["F.Cu", "B.Cu"], OUTLINE,
                             lambda n, m: 0.1, lambda n: 0.1, rules=rules, fixed=fixed), fixed

    (done, left), _ = run(0.35, {})
    assert left == [] and {t.width for t in done.tracks if t.layer == "B.Cu"} == {0.1}
    (done, left), _ = run(0.35, {"B.Cu": 0.15})
    assert left
    (done, left), fixed = run(0.5, {"B.Cu": 0.15})
    under = [t for t in done.tracks if t.layer == "B.Cu"]
    assert left == [] and under and {t.width for t in under} == {0.15}
    for t in under:
        for u in fixed.tracks:
            if u.layer == "B.Cu":
                gap = distance(Shape((t.start, t.end), t.width / 2), Shape((u.start, u.end), u.width / 2))
                assert gap >= 0.15 - 1e-6


def test_tracks_keep_the_hole_clearance_of_a_small_via():
    """A 0.3 / 0.15 mm via of another net on the way: 0.1 mm from its
    copper is 0.175 mm from its hole, under KiCad's 0.2 mm hole clearance;
    the route keeps 0.2 from the hole."""
    a, b = _pad("R1", "N", (0, 0)), _pad("R2", "N", (6, 0))
    via = V("X", (3.0, 0.0), 0.3, 0.15)
    done, left = finish.finish([a, b], routing.Routes([], []), LAYERS, ["F.Cu"], OUTLINE,
                               lambda n, m: 0.1, lambda n: 0.1, rules=RULES, fixed=routing.Routes([], [via]))
    assert left == []
    hole = Shape((via.at,), via.drill / 2)
    gaps = [distance(Shape((t.start, t.end), t.width / 2), hole) for t in done.tracks]
    assert min(gaps) >= 0.2 - 1e-6 and min(gaps) < 0.25


def test_an_autorouted_track_too_near_a_fixed_via_is_routed_again():
    """An autorouter's track straight past another net's fixed via, 0.02
    mm from it: it goes, and the net is routed again keeping 0.1 mm."""
    a, b = _pad("R1", "N", (0, 0)), _pad("R2", "N", (6, 0))
    via = V("X", (3.0, 0.22), 0.3, 0.15)
    close = T("N", "F.Cu", 0.1, (0.0, 0.0), (6.0, 0.0))
    logged = []
    done, left = finish.finish([a, b], routing.Routes([close], []), LAYERS, ["F.Cu"], OUTLINE,
                               lambda n, m: 0.1, lambda n: 0.1, rules=RULES, fixed=routing.Routes([], [via]),
                               log=logged.append)
    assert left == [] and close not in done.tracks
    assert any("dropped 1 routed pieces" in line for line in logged)
    disc = Shape((via.at,), via.diameter / 2)
    assert min(distance(Shape((t.start, t.end), t.width / 2), disc) for t in done.tracks) >= 0.1 - 1e-6


def test_a_rip_up_that_costs_as_much_as_it_joins_is_undone():
    """One routing layer, and net Y's autorouted track across the whole
    board between N's pads: N can join only by cutting Y.  Where Y then
    finds a way back (round N's pad) the trade stands.  With N's pads at
    the board's edges Y has none: the trade gains nothing, so it is undone
    and Y stays whole; without transactions the cut stands (until Y cuts
    N back in the next round)."""
    y1, y2 = _pad("R3", "Y", (3.0, -2.6), 0.1), _pad("R4", "Y", (3.0, 2.6), 0.1)
    cross = T("Y", "F.Cu", 0.1, (3.0, -2.55), (3.0, 2.55))

    def run(n_at, transactional=True, log=None):
        pads = [_pad("R1", "N", n_at[0]), _pad("R2", "N", n_at[1]), y1, y2]
        rules = finish.FinishRules(grid=0.05, rounds=1, via=RULES.via, transactional=transactional)
        return finish.finish(pads, routing.Routes([cross], []), LAYERS, ["F.Cu"], OUTLINE,
                             lambda n, m: 0.1, lambda n: 0.1, rules=rules, log=log)

    done, left = run(((0, 0), (6, 0)))
    assert left == [] and cross not in done.tracks
    edges = ((-1.65, 0), (9.65, 0))
    said: list[str] = []
    done, left = run(edges, log=said.append)
    assert cross in done.tracks and dict(left) == {"N": 2}
    assert any("N: undone" in s for s in said)
    said.clear()
    run(edges, transactional=False, log=said.append)
    assert any("ripped (['Y'])" in s for s in said) and not any("undone" in s for s in said)


def test_finish_rips_up_an_autorouted_track_in_the_way():
    """Only rippable copper blocks the way: a channel of fixed copper,
    closed across, on both layers, by autorouted tracks of net Y.  The
    finisher rips one out to join N, and Y stays (or is made) whole."""
    walls = [T("W", layer, 0.2, (-1.5, y), (7.5, y)) for layer in ("F.Cu", "B.Cu") for y in (-1.1, 1.1)]
    wpads = [_pad(f"W{i}", "W", (-1.6, y), 0.1, ("F.Cu", "B.Cu")) for i, y in enumerate((-1.1, 1.1))]
    a, b = _pad("R1", "N", (0, 0), 0.2), _pad("R2", "N", (6, 0), 0.2)
    y1, y2 = _pad("R3", "Y", (3.0, -0.7), 0.1, ("F.Cu", "B.Cu")), _pad("R4", "Y", (3.0, 0.7), 0.1, ("F.Cu", "B.Cu"))
    cross = [T("Y", layer, 0.1, (3.0, -0.65), (3.0, 0.65)) for layer in ("F.Cu", "B.Cu")]
    pads = [a, b, y1, y2] + wpads
    done, left = finish.finish(pads, routing.Routes(cross, []), LAYERS, ["F.Cu", "B.Cu"], OUTLINE,
                               lambda n, m: 0.1, lambda n: 0.1, rules=RULES, fixed=routing.Routes(walls, []))
    assert left == []
    assert sum(t in done.tracks for t in cross) <= 1
    everything = routing.Routes(walls + done.tracks, done.vias)
    assert _pieces(pads, everything) == {"N": 1, "Y": 1, "W": 1}
    _check_clearance(pads, everything, 0.1)


def test_session_text_reads_back():
    routes = routing.Routes([T("/a b", "F.Cu", 0.1, (1.0, 2.0), (3.0, 2.5))], [V("/a b", (3.0, 2.5), 0.45, 0.2)])
    base = "(session x\n  (routes\n    (resolution um 10)\n    (network_out\n    )\n  )\n)\n"
    text = finish.append_to_session(base, routes, LAYERS)
    import pathlib, tempfile
    with tempfile.TemporaryDirectory() as d:
        path = pathlib.Path(d) / "s.ses"
        path.write_text(text)
        back = routing.read_session(path, LAYERS)
        assert back.tracks == routes.tracks and back.vias == routes.vias
        path.write_text(finish.replace_routes(text, routing.Routes([], back.vias), LAYERS))
        again = routing.read_session(path, LAYERS)
        assert again.tracks == [] and again.vias == routes.vias


def test_trim_leaves_takes_dead_ends_at_vias():
    """A chain from a pad that ends in a via with a stub on the other
    layer leads nowhere and goes; a chain between two pads stays."""
    a, b = _pad("R1", "N", (0, 0)), _pad("R2", "N", (4, 0))
    joined = [T("N", "F.Cu", 0.1, (0.3, 0), (3.7, 0))]
    antenna = [T("N", "F.Cu", 0.1, (0, 0.3), (0, 2.0)), V("N", (0.0, 2.0), 0.45, 0.2),
               T("N", "B.Cu", 0.1, (0.0, 2.0), (0.1, 2.1))]
    kept = finish._trim_leaves(joined + antenna, [a, b], LAYERS, set())
    assert kept == joined


def test_outside_clips_a_track_at_a_box():
    t = T("N", "F.Cu", 0.1, (0.0, 0.0), (10.0, 0.0))
    parts = finish._outside(t, (4.0, -1.0, 6.0, 1.0))
    assert [(p.start, p.end) for p in parts] == [((0.0, 0.0), (4.0, 0.0)), ((6.0, 0.0), (10.0, 0.0))]
    assert finish._outside(t, (4.0, 1.0, 6.0, 2.0)) == [t]
    assert finish._outside(t, (-1.0, -1.0, 11.0, 1.0)) == []


def test_vias_of_a_net_are_reused_not_stacked():
    assert finish._merge_vias([V("N", (0.0, 0.0), 0.45, 0.2), V("N", (0.04, 0.05), 0.45, 0.2),
                               V("M", (0.04, 0.05), 0.45, 0.2), V("N", (1.0, 0.0), 0.45, 0.2)], 0.2) == [
        V("N", (0.0, 0.0), 0.45, 0.2), V("M", (0.04, 0.05), 0.45, 0.2), V("N", (1.0, 0.0), 0.45, 0.2)]
