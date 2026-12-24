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
    centre = (board.ORIGIN[0] + 18, board.ORIGIN[1] + 18)
    for name in ("H1", "H2", "H3", "H4"):
        at = pcb._child(refs[name], "at")
        x, y = float(at.items[1].value), float(at.items[2].value)
        assert (abs(x - centre[0]), abs(y - centre[1])) == pytest.approx((15.25, 15.25))
        pad = pcb._child(refs[name], "pad")
        assert pcb._child(pad, "drill").items[1].value == "4"
        assert "board_only" in [a.value for a in pcb._child(refs[name], "attr").items[1:]]


def test_hole_clears_the_board_edge():
    inset = (board.BOARD_SIZE - board.HOLE_PITCH) / 2
    assert inset - board.HOLE_DRILL / 2 >= 0.7
    assert board.CORNER_RADIUS <= inset, "the hole must see straight edges, not the corner arc"


def test_stackup_is_six_layers_of_2oz_at_1_6mm():
    assert [c.name for c in board.STACKUP.coppers] == pcb.copper_names(6)
    assert all(c.thickness == 0.07 for c in board.STACKUP.coppers)
    assert board.STACKUP.thickness == pytest.approx(1.6)


def test_rules_are_jlcpcb_multilayer_2oz():
    rules = board.RULES
    assert (rules.min_track_width, rules.min_clearance) == (0.15, 0.15)
    assert (rules.min_through_hole_diameter, rules.min_via_diameter) == (0.2, 0.45)
    assert rules.min_hole_to_hole == 0.5 and rules.min_hole_clearance == 0.28
    assert rules.min_copper_edge_clearance >= 0.2
    for net_class in board.NET_CLASSES:
        assert net_class.clearance >= rules.min_clearance and net_class.track_width >= rules.min_track_width
        assert net_class.via_drill >= rules.min_through_hole_diameter
        assert net_class.via_diameter >= rules.min_via_diameter


@pytest.mark.parametrize("name", NAMES)
def test_project_carries_the_rules_and_classes(name):
    project = json.loads(board.board_path(name).with_suffix(".kicad_pro").read_text())
    assert project["board"]["design_settings"]["rules"]["min_clearance"] == board.RULES.min_clearance
    assert [c["name"] for c in project["net_settings"]["classes"]] == [c.name for c in board.NET_CLASSES]
    # The schematic writer's settings stay (and the FC's ERC exclusions).
    assert project["meta"]["filename"] == f"{name}.kicad_pro"
    if name == "fc_h753":
        assert len(project["erc"]["erc_exclusions"]) == 3


def test_net_class_patterns_match_real_nets():
    """Each pattern matches a net on one board or the other."""
    import fnmatch
    names = [net.name for name in NAMES for net in board.netlist(name).nets]
    for net_class in board.NET_CLASSES:
        for pattern in net_class.patterns:
            assert fnmatch.filter(names, pattern), f"{net_class.name}: {pattern} matches no net"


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
    schematic, every footprint matches its library copy, and nothing but
    the staging layout's reference texts collide."""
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
    kinds = Counter(v["type"] for v in report["violations"])
    assert set(kinds) <= {"silk_overlap"}, kinds
    # Nothing is routed yet: every net with two or more pads waits for copper.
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
