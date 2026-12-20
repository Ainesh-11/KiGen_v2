"""The kigen-nets command."""

import json
from pathlib import Path

from kigen.cli import main

FIXTURES = Path(__file__).parent / "fixtures" / "kicad"


def fixture(name: str) -> Path:
    return FIXTURES / name / f"{name}.kicad_sch"


def test_prints_nets_and_diagnostics(capsys):
    assert main([str(fixture("hier_basic"))]) == 0
    captured = capsys.readouterr()

    assert "/child/IN: R1.2, R10.1" in captured.out
    assert "multiple_net_names" in captured.err


def test_json_output(capsys):
    assert main([str(fixture("power_symbols")), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    names = {net["name"] for net in data["nets"]}

    assert {"+5V", "GND", "+12V"} <= names


def test_compare_with_netlist(capsys):
    name = "bus_hierarchy"
    assert main([str(fixture(name)), "--compare", str(FIXTURES / name / f"{name}.net")]) == 0
    assert "agree" in capsys.readouterr().out


def test_compare_reports_differences(capsys):
    # The kicad-cli netlist of a cli_* fixture differs from KiGen (editor) nets.
    name = "cli_tee_junction_unsplit"
    assert main([str(fixture(name)), "--compare", str(FIXTURES / name / f"{name}.net")]) == 1
    assert "DIFFER" in capsys.readouterr().out


def test_strict_exit_status():
    assert main([str(fixture("tee_without_junction")), "--strict"]) == 1
    assert main([str(fixture("tee_split_wires")), "--strict"]) == 0


def test_missing_file(capsys):
    assert main(["does-not-exist.kicad_sch"]) == 2
