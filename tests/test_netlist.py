"""KiCad netlist reading and comparison (kigen.netlist)."""

from pathlib import Path

from kigen.connectivity import analyze_connectivity
from kigen.netlist import (
    Netlist,
    NetlistNet,
    NetlistNode,
    compare_netlists,
    compare_with_kicad,
    netlist_from_connectivity,
    parse_netlist,
)

FIXTURES = Path(__file__).parent / "fixtures" / "kicad"


def test_parse_kicad_netlist():
    netlist = parse_netlist(FIXTURES / "pin_alternates" / "pin_alternates.net")

    assert netlist.nets
    assert all(net.name for net in netlist.nets)
    node = next(
        node
        for net in netlist.nets
        for node in net.nodes
        if node.ref == "U1" and node.pinfunction == "USART1_TX"
    )
    assert node.pintype == "bidirectional"
    assert netlist.net_of("U1", node.pin) is not None


def test_parse_netlist_from_text():
    text = (
        '(export (version "E") (nets (net (code "1") (name "/A{slash}B") (class "Default")'
        ' (node (ref "R1") (pin "1") (pintype "passive")))))'
    )
    netlist = parse_netlist(text)

    assert netlist.nets[0].name == "/A{slash}B"  # names stay escaped, as in the file
    assert netlist.nets[0].pins == {("R1", "1")}


def test_compare_reports_each_kind_of_difference():
    expected = Netlist(
        nets=[
            NetlistNet("A", [NetlistNode("R1", "1", None, "passive"), NetlistNode("R2", "1", None, "passive")]),
            NetlistNet("B", [NetlistNode("R3", "1", None, "passive")]),
        ]
    )
    actual = Netlist(
        nets=[
            NetlistNet("A", [NetlistNode("R1", "1", None, "input")]),
            NetlistNet("C", [NetlistNode("R3", "1", None, "passive")]),
        ]
    )
    comparison = compare_netlists(expected, actual)
    kinds = sorted(difference.kind for difference in comparison.differences)

    assert not comparison.ok
    assert kinds == ["extra_net", "missing_net", "nodes", "pin_attribute"]
    assert "KiGen has these pins in ['C']" in comparison.summary()


def test_compare_with_kicad_on_a_fixture():
    name = "hidden_power_and_nc_pins"
    comparison = compare_with_kicad(FIXTURES / name / f"{name}.kicad_sch", FIXTURES / name / f"{name}.net")

    assert comparison.ok, comparison.summary()


def test_netlist_from_connectivity_skips_power_symbols():
    result = analyze_connectivity(FIXTURES / "power_symbols" / "power_symbols.kicad_sch")
    netlist = netlist_from_connectivity(result)

    assert not any(node.ref.startswith("#") for net in netlist.nets for node in net.nodes)
