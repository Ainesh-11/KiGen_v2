"""The kigen-nets and kigen-erc commands."""

import json
from pathlib import Path

from kigen.cli import erc_main, main
from kigen.erc import run_erc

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


def test_erc_lists_violations_and_fails_on_errors(capsys):
    assert erc_main([str(fixture("hier_basic"))]) == 1
    out = capsys.readouterr().out

    assert "***** Sheet /child/" in out
    assert "ERROR pin_not_connected [/child/]" in out
    assert "Errors 4" in out


def test_erc_json_is_kicad_shaped(capsys):
    erc_main([str(fixture("hier_basic")), "--json"])
    data = json.loads(capsys.readouterr().out)

    assert {sheet["path"] for sheet in data["sheets"]} == {"/", "/child/"}


def test_erc_compare_with_saved_kicad_report(capsys):
    name = "erc_hier_dangling"
    golden = FIXTURES / name / f"{name}.erc.json"

    assert erc_main([str(fixture(name)), "--compare", str(golden)]) == 0
    assert "KiCad and KiGen agree" in capsys.readouterr().out


def test_erc_compare_reports_differences(tmp_path, capsys):
    name = "hier_basic"
    golden = json.loads((FIXTURES / name / f"{name}.erc.json").read_text(encoding="utf-8"))
    golden["sheets"][0]["violations"] = golden["sheets"][0]["violations"][1:]
    edited = tmp_path / "edited.json"
    edited.write_text(json.dumps(golden), encoding="utf-8")

    assert erc_main([str(fixture(name)), "--compare", str(edited)]) == 1
    assert "only KiGen" in capsys.readouterr().out


def test_erc_missing_file(capsys):
    assert erc_main(["does-not-exist.kicad_sch"]) == 2


def test_erc_counts_exclusions(tmp_path, capsys):
    import shutil

    shutil.copytree(FIXTURES / "erc_bus_checks", tmp_path / "erc_bus_checks")
    schematic = tmp_path / "erc_bus_checks" / "erc_bus_checks.kicad_sch"
    report = run_erc(schematic)
    schematic.with_suffix(".kicad_pro").write_text(
        json.dumps({"erc": {"erc_exclusions": [[report.violations[0].exclusion_key, ""], "gone|0|0||||"]}})
    )

    erc_main([str(schematic)])
    out = capsys.readouterr().out

    assert "Excluded in the project: 1" in out
    assert "match no violation: 1" in out
