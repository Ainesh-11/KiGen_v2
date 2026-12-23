"""kigen.footprint_gen: footprints from pad tables."""

from __future__ import annotations

import pytest

from kigen.footprint_gen import (
    COPPER,
    COPPER_NO_PASTE,
    PASTE_ONLY,
    SILK_WIDTH,
    FootprintDef,
    FootprintError,
    Pad,
    check_board,
    courtyard,
    footprint,
    silk_lines,
)
from kigen.sexpr import Atom, ListNode, parse


def _two_pads(**changes) -> FootprintDef:
    values = dict(
        name="TEST_2", description="test",
        pads=[Pad("1", -0.5, 0, 0.6, 0.6), Pad("2", 0.5, 0, 0.6, 0.6)],
        body=(1.6, 0.8),
    )
    values.update(changes)
    return FootprintDef(**values)


def _items(text: str, head: str) -> list[ListNode]:
    tree = parse(text)
    return [item for item in tree.items if isinstance(item, ListNode) and item.items and item.items[0] == Atom(head)]


def _value(node: ListNode, head: str):
    return next(item for item in node.items if isinstance(item, ListNode) and item.items[0] == Atom(head))


def test_pads_are_written_as_given():
    text = footprint(_two_pads())
    pads = _items(text, "pad")

    assert [pad.items[1].value for pad in pads] == ["1", "2"]
    at = _value(pads[0], "at")
    size = _value(pads[0], "size")
    assert [float(a.value) for a in at.items[1:]] == [-0.5, 0]
    assert [float(a.value) for a in size.items[1:]] == [0.6, 0.6]
    assert [a.value for a in _value(pads[0], "layers").items[1:]] == list(COPPER)


def test_rounded_pad_ratio():
    text = footprint(_two_pads(pads=[Pad("1", 0, 0, 0.3, 0.6, radius=0.075)]))
    pad = _items(text, "pad")[0]

    assert pad.items[3] == Atom("roundrect")
    assert float(_value(pad, "roundrect_rratio").items[1].value) == pytest.approx(0.25)


def test_courtyard_encloses_body_and_pads_on_a_grid():
    # Pads reach past the body in x: the courtyard follows them.
    definition = _two_pads(pads=[Pad("1", -1.0, 0, 0.6, 0.6), Pad("2", 1.0, 0, 0.6, 0.6)])
    x1, y1, x2, y2 = courtyard(definition)

    assert (x1, x2) == (pytest.approx(-1.55), pytest.approx(1.55))   # 1.3 + 0.25
    assert (y1, y2) == (pytest.approx(-0.65), pytest.approx(0.65))   # body 0.4 + 0.25
    assert all(abs(v * 100 - round(v * 100)) < 1e-6 for v in (x1, y1, x2, y2))


def test_silk_keeps_clear_of_copper():
    """Silk segments run along the body, broken where they would pass
    within silk_clearance of a pad."""
    definition = _two_pads(pads=[Pad("1", -0.5, -0.35, 0.6, 0.3), Pad("2", 0.5, 0.35, 0.6, 0.3)])
    gap = definition.silk_clearance + SILK_WIDTH / 2 - 1e-9

    for x1, y1, x2, y2 in silk_lines(definition):
        for pad in definition.pads:
            bx1, by1, bx2, by2 = pad.box
            # Distance from the segment (axis-aligned) to the pad box.
            dx = max(bx1 - max(x1, x2), min(x1, x2) - bx2, 0)
            dy = max(by1 - max(y1, y2), min(y1, y2) - by2, 0)
            assert max(dx, dy) >= gap, ((x1, y1, x2, y2), pad.number)


def test_pin1_chamfer_on_the_fab_outline():
    text = footprint(_two_pads())
    fab = [line for line in _items(text, "fp_line") if _value(line, "layer").items[1].value == "F.Fab"]

    assert len(fab) == 5   # four sides and the chamfer


def test_overlapping_pads_of_two_numbers_are_refused():
    with pytest.raises(FootprintError, match="overlap"):
        footprint(_two_pads(pads=[Pad("1", 0, 0, 0.6, 0.6), Pad("2", 0.2, 0, 0.6, 0.6)]))


def test_pieces_of_one_terminal_may_touch():
    pads = [Pad("1", 0, 0, 0.6, 0.6), Pad("2", 0.6, 0, 0.6, 0.6), Pad("1", 0, 0.1, 0.2, 0.2)]
    assert footprint(_two_pads(pads=pads))


@pytest.mark.parametrize("pad, message", [
    (Pad("", 0, 0, 0.2, 0.2, COPPER), "aperture"),
    (Pad("1", 0, 0, 0.2, 0.2, PASTE_ONLY), "no copper"),
    (Pad("1", 0, 0, 0, 0.2), "no area"),
    (Pad("1", 0, 0, 0.2, 0.2, radius=0.2), "radius"),
])
def test_bad_pads_are_refused(pad, message):
    with pytest.raises(FootprintError, match=message):
        footprint(_two_pads(pads=[Pad("1", 1, 1, 0.3, 0.3), pad]))


def test_missing_pin1_is_refused():
    with pytest.raises(FootprintError, match="pin-1"):
        footprint(_two_pads(pin1="7"))


def test_check_board_gives_each_pad_its_net():
    text = check_board([(footprint(_two_pads(pads=[Pad("1", 0, 0, 0.3, 0.3, COPPER_NO_PASTE)])), 100, 100, {"1": "A"})])
    tree = parse(text)
    nets = [item for item in tree.items if isinstance(item, ListNode) and item.items[0] == Atom("net")]
    fp = next(item for item in tree.items if isinstance(item, ListNode) and item.items[0] == Atom("footprint"))
    pad = next(item for item in fp.items if isinstance(item, ListNode) and item.items[0] == Atom("pad"))

    assert [n.items[2].value for n in nets] == ["", "A"]
    assert _value(pad, "net").items[2].value == "A"
    assert [float(a.value) for a in _value(fp, "at").items[1:]] == [100, 100]
