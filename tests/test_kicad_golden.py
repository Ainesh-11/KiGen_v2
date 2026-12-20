"""KiGen against real KiCad: golden netlists exported by kicad-cli 9.

Every directory under ``tests/fixtures/kicad`` holds a schematic that isolates
one connectivity rule, plus ``<name>.net`` exported from it by
``kicad-cli sch export netlist --format kicadsexpr`` (see
``tools/make_kicad_fixtures.py``).  Nothing in the golden files was written by
hand, so these tests compare KiGen with KiCad itself, not with our idea of
KiCad.

* ``test_matches_kicad_netlist``: KiGen must produce exactly KiCad's nets:
  names, member pins, pin functions and pin types.
* ``test_editor_semantics``: the ``cli_*`` fixtures hit two places where
  kicad-cli 9 differs from the schematic editor (see ``EDITOR_VS_CLI``).
  KiGen follows the editor, so it is compared with the KiCad netlist of the
  fixture's *editor twin*, the same circuit as the editor saves it.
* ``test_rule_*``: the rules spelled out one by one, so a failure says which
  rule broke, not only that some net differs.
* ``test_live_kicad_cli`` (marker ``kicad``): re-exports every fixture with
  the installed kicad-cli and checks the stored golden netlist is still what
  KiCad produces.  Skipped when no kicad-cli is available.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from kigen.kicad_cli import export_netlist, find_kicad_cli  # noqa: E402
from make_kicad_fixtures import EDITOR_VS_CLI  # noqa: E402

from kigen.connectivity import ConnectivityError, analyze_connectivity  # noqa: E402
from kigen.netlist import compare_netlists, netlist_from_connectivity, parse_netlist  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures" / "kicad"
ALL = sorted(path.name for path in FIXTURES.iterdir() if path.is_dir())
EXACT = [name for name in ALL if name not in EDITOR_VS_CLI]


def schematic(name: str) -> Path:
    return FIXTURES / name / f"{name}.kicad_sch"


def golden(name: str):
    return parse_netlist(FIXTURES / name / f"{name}.net")


_results: dict[str, object] = {}


def analyze(name: str):
    if name not in _results:
        _results[name] = analyze_connectivity(schematic(name))
    return _results[name]


def pins(result, net_name: str) -> set[tuple[str, str]]:
    net = result.net(net_name)
    assert net is not None, f"no net {net_name!r}; nets: {sorted(n.name for n in result.nets)}"
    # Like KiCad's netlist: power-flag / power-symbol pins (#PWR..) are left out.
    return {(pin.reference, pin.number) for pin in net.pins if not pin.reference.startswith("#")}


def net_name(result, reference: str, number: str) -> str:
    net = result.net_for_pin(reference, number)
    assert net is not None, f"{reference}.{number} is in no net"
    return net.name


def codes(result) -> set[str]:
    return {diagnostic.code for diagnostic in result.diagnostics}


# ---------------------------------------------------------------------------
# whole-netlist equality with KiCad
# ---------------------------------------------------------------------------


def test_fixture_set_is_complete():
    assert len(ALL) >= 25
    for name in ALL:
        assert schematic(name).exists(), name
        assert (FIXTURES / name / f"{name}.net").exists(), name

    for cli_name, twin in EDITOR_VS_CLI.items():
        assert cli_name in ALL and twin in ALL


@pytest.mark.parametrize("name", EXACT)
def test_matches_kicad_netlist(name):
    comparison = compare_netlists(golden(name), netlist_from_connectivity(analyze(name)))
    assert comparison.ok, comparison.summary()


@pytest.mark.parametrize("name", sorted(EDITOR_VS_CLI))
def test_editor_semantics(name):
    twin = EDITOR_VS_CLI[name]
    result = analyze(name)

    # KiGen == what KiCad produces once the editor has cleaned the drawing up.
    comparison = compare_netlists(golden(twin), netlist_from_connectivity(result))
    assert comparison.ok, comparison.summary()

    # The fixture still captures the kicad-cli deviation ...
    assert not compare_netlists(golden(name), netlist_from_connectivity(result)).ok

    # ... and KiGen tells the user about the construct.
    assert codes(result) & {"junction_splits_wire", "overlapping_wires"}


# ---------------------------------------------------------------------------
# the rules, one at a time
# ---------------------------------------------------------------------------


def test_rule_wires_connect_only_at_their_ends():
    # A wire ending on the middle of another wire (no junction): no connection.
    result = analyze("tee_without_junction")
    assert net_name(result, "R3", "2") == "unconnected-(R3-Pad2)"
    assert pins(result, "Net-(R1-Pad2)") == {("R1", "2"), ("R2", "2")}
    assert "unconnected_t" in codes(result)

    # Two wires crossing without a junction stay separate nets.
    result = analyze("crossing_without_junction")
    assert pins(result, "Net-(R1-Pad2)") == {("R1", "2"), ("R2", "2")}
    assert pins(result, "Net-(R3-Pad2)") == {("R3", "2"), ("R4", "1")}

    # Three wires sharing an end point connect, junction or not.
    result = analyze("tee_split_wires")
    assert pins(result, "Net-(R1-Pad2)") == {("R1", "2"), ("R2", "2"), ("R3", "1")}


def test_rule_pin_on_wire_middle_is_not_connected():
    result = analyze("pin_on_wire_middle")
    assert all(net.name.startswith("unconnected-") for net in result.nets)
    assert "pin_on_wire_middle" in codes(result)


def test_rule_label_attaches_to_wire_middle():
    result = analyze("label_on_wire_middle")
    assert pins(result, "/MID") == {("R1", "2"), ("R2", "2"), ("R3", "2")}

    # A label where two wires cross (no junction) joins both wires.
    result = analyze("label_on_crossing_wires")
    assert pins(result, "/XL") == {("R1", "2"), ("R2", "2"), ("R3", "2"), ("R4", "1")}


def test_rule_coordinates_are_exact_after_rounding_to_100nm():
    result = analyze("rounding")
    assert all(len(net.pins) == 1 for net in result.nets)


def test_rule_label_naming_and_merging():
    result = analyze("label_merging")
    assert pins(result, "/SDA") == {("R1", "2"), ("R2", "2")}  # same local label joins
    assert pins(result, "SCL") == {("R3", "2"), ("R4", "2")}  # local + global of one name
    assert pins(result, "/X") == {("R5", "2")}  # two locals: alphabetical
    assert pins(result, "A_NET") == {("R6", "2"), ("R7", "2")}
    assert pins(result, "GLOBAL_WINS") == {("R8", "2")}  # global beats local
    assert "multiple_net_names" in codes(result)


def test_rule_power_symbols_name_nets():
    result = analyze("power_symbols")
    assert pins(result, "+5V") == {("R1", "1"), ("R2", "1")}
    assert pins(result, "GND") == {("R1", "2"), ("R2", "2"), ("R4", "2")}
    assert net_name(result, "R4", "1") == "+12V"  # power pin beats a local label


def test_rule_hidden_power_pins_and_nc_pins():
    result = analyze("hidden_power_and_nc_pins")
    assert ("U1", "3") in pins(result, "VCC") and ("U2", "3") in pins(result, "VCC")
    assert ("U1", "4") in pins(result, "GND") and ("U2", "4") in pins(result, "GND")
    # A no_connect-type pin never joins anything, not even a wire on it.
    assert net_name(result, "U1", "5") == "unconnected-(U1-NC-Pad5)"


def test_rule_no_connect_marker_and_unconnected_names():
    netlist = netlist_from_connectivity(analyze("unconnected_and_no_connect"))
    node = next(node for node in netlist.net("unconnected-(R1-Pad1)").nodes)
    assert node.pintype == "passive+no_connect"


def test_rule_escaped_names():
    result = analyze("escaping")
    assert result.net("/A{slash}B C") is not None
    assert result.net("/~{RESET}") is not None


def test_rule_annotation_and_exclusion():
    result = analyze("annotation_and_exclusion")
    assert "unannotated_symbol" in codes(result)


def test_rule_symbol_transforms_and_units():
    # 4 rotations x 3 mirror options of an asymmetric transistor, all wired by
    # labels placed on KiGen-computed pin positions: KiCad agrees with each.
    assert len(analyze("orientations").nets) == len(golden("orientations").nets)
    result = analyze("multi_unit")
    assert pins(result, "/FEEDBACK") == {("U1", "6"), ("U1", "7")}
    result = analyze("de_morgan")
    assert pins(result, "/G2_6") == {("U1", "6")}


def test_rule_pin_alternates():
    netlist = netlist_from_connectivity(analyze("pin_alternates"))
    functions = {node.pinfunction for net in netlist.nets for node in net.nodes if node.ref == "U1"}
    assert {"USART1_TX", "USART1_RX", "I2C1_SCL", "I2C1_SDA"} <= functions


def test_rule_hierarchy():
    result = analyze("hier_basic")
    assert pins(result, "/child/IN") == {("R1", "2"), ("R10", "1")}
    assert pins(result, "/SIG_OUT") == {("R2", "2"), ("R10", "2")}  # parent local label wins
    assert pins(result, "/child/CHILD_NAME") == {("R3", "2"), ("R11", "1")}

    result = analyze("hier_multi_instance")
    assert pins(result, "/CH1/MID") == {("R101", "2"), ("R102", "1")}
    assert pins(result, "/CH2/MID") == {("R201", "2"), ("R202", "1")}
    assert pins(result, "VREF") == {("R103", "1"), ("R203", "1")}

    result = analyze("hier_nested")
    assert pins(result, "/TOP_N") == {("R2", "2"), ("R20", "1"), ("R31", "1")}

    result = analyze("hier_edge_cases")
    assert "hier_label_mismatch" in codes(result)
    assert pins(result, "/child/A") == {("R1", "2"), ("R10", "1"), ("R11", "1")}


def test_rule_buses():
    result = analyze("bus_vector_and_group")
    assert pins(result, "/D0") == {("R1", "1"), ("R11", "2")}
    assert pins(result, "/CTRL.CLK") == {("R21", "2"), ("R22", "2")}

    result = analyze("bus_hierarchy")
    assert pins(result, "/DATA2") == {("R3", "2"), ("R12", "2")}  # vector member by index
    assert pins(result, "/MOSI") == {("R5", "2"), ("R20", "2")}  # alias member by name


def test_strict_mode_raises_on_warnings():
    with pytest.raises(ConnectivityError) as error:
        analyze_connectivity(schematic("tee_without_junction"), strict=True)

    assert any(d.code == "unconnected_t" for d in error.value.diagnostics)
    analyze_connectivity(schematic("tee_split_wires"), strict=True)


# ---------------------------------------------------------------------------
# live KiCad
# ---------------------------------------------------------------------------


@pytest.mark.kicad
@pytest.mark.parametrize("name", ALL)
def test_live_kicad_cli(name, tmp_path):
    cli = find_kicad_cli()

    if cli is None:
        pytest.skip("kicad-cli not available (set KIGEN_KICAD_CLI)")

    work = tmp_path / name
    shutil.copytree(FIXTURES / name, work)
    exported = parse_netlist(export_netlist(work / f"{name}.kicad_sch", cli=cli))
    comparison = compare_netlists(golden(name), exported)
    assert comparison.ok, "stored golden netlist is stale:\n" + comparison.summary()
