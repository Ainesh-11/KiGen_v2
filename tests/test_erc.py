"""Behaviour of :mod:`kigen.erc` beyond the KiCad goldens: project settings,
editor semantics, the report API and the KiCad report quirks KiGen models."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from kigen.erc import ErcSettings, compare_erc_reports, run_erc

FIXTURES = Path(__file__).parent / "fixtures" / "kicad"


def _copy_fixture(name: str, target: Path) -> Path:
    shutil.copytree(FIXTURES / name, target / name)
    return target / name / f"{name}.kicad_sch"


def _codes(report) -> set[str]:
    return {violation.code for violation in report.violations}


def test_unconnected_pins_are_errors_with_kicad_messages():
    report = run_erc(FIXTURES / "unconnected_and_no_connect" / "unconnected_and_no_connect.kicad_sch")
    unconnected = report.by_code("pin_not_connected")

    assert unconnected
    assert all(violation.severity == "error" for violation in unconnected)
    assert all(violation.message == "Pin not connected" for violation in unconnected)
    assert unconnected[0].items[0].description.startswith("Symbol R")
    assert report.errors() and report.warnings()


def test_project_rule_severities_are_applied(tmp_path):
    schematic = _copy_fixture("unconnected_and_no_connect", tmp_path)
    project = schematic.with_suffix(".kicad_pro")
    project.write_text(
        json.dumps({"erc": {"rule_severities": {"pin_not_connected": "ignore", "endpoint_off_grid": "error"}}}),
        encoding="utf-8",
    )

    report = run_erc(schematic)

    assert "pin_not_connected" not in _codes(report)
    assert report.by_code("endpoint_off_grid")
    assert all(violation.severity == "error" for violation in report.by_code("endpoint_off_grid"))


def test_explicit_settings_override_the_project():
    settings = ErcSettings()
    settings.severities["pin_not_connected"] = "warning"
    report = run_erc(FIXTURES / "unconnected_and_no_connect" / "unconnected_and_no_connect.kicad_sch", settings)

    assert {violation.severity for violation in report.by_code("pin_not_connected")} == {"warning"}


def test_editor_semantics_keep_bus_entries_connected():
    """kicad-cli cuts a bus at its first bus entry; the editor splits it, so
    every entry stays on the bus."""
    schematic = FIXTURES / "bus_vector_and_group" / "bus_vector_and_group.kicad_sch"
    editor = run_erc(schematic)
    cli = run_erc(schematic, cli_semantics=True)

    assert not editor.by_code("unconnected_wire_endpoint")
    assert len(cli.by_code("unconnected_wire_endpoint")) == 3


def test_sub_sheet_violations_keep_their_sheet():
    """Each violation records the sheet it is on, while the KiCad-format
    report files wire and label markers under the root sheet, as KiCad
    does."""
    report = run_erc(FIXTURES / "erc_hier_dangling" / "erc_hier_dangling.kicad_sch", cli_semantics=True)
    floating = report.by_code("wire_dangling")

    assert {violation.sheet for violation in floating} == {"/", "/one/", "/A/", "/B/"}
    assert {violation.report_sheet for violation in floating} == {"/"}

    exported = report.to_kicad_json()
    root = next(sheet for sheet in exported["sheets"] if sheet["path"] == "/")
    assert sum(violation["type"] == "wire_dangling" for violation in root["violations"]) == 4


def test_shared_sheet_checked_once_on_its_last_instance():
    """A sheet file used twice is checked once per driver; KiCad meets the
    last instance (in sheet order) first."""
    report = run_erc(FIXTURES / "erc_hier_dangling" / "erc_hier_dangling.kicad_sch", cli_semantics=True)
    sheets = {violation.sheet for violation in report.by_code("pin_not_connected")}

    assert "/B/" in sheets
    assert "/A/" not in sheets


def test_kicad_json_export_has_kicad_shape():
    report = run_erc(FIXTURES / "hier_basic" / "hier_basic.kicad_sch")
    exported = report.to_kicad_json()

    assert exported["coordinate_units"] == "mm"
    for sheet in exported["sheets"]:
        for violation in sheet["violations"]:
            assert set(violation) >= {"description", "items", "severity", "type"}
            assert 1 <= len(violation["items"]) <= 2


def test_markers_kicad_hides_are_reported_separately():
    """KiCad's marker list merges markers at different points with the same
    distance from the origin; KiGen still reports them."""
    directory = FIXTURES / "multi_unit"
    report = run_erc(directory / "multi_unit.kicad_sch", cli_semantics=True)
    comparison = compare_erc_reports(report, directory / "multi_unit.erc.json")

    assert report.by_code("missing_unit")
    assert {key[0] for key in comparison.hidden_by_kicad} >= {"missing_unit"}
    assert comparison.identical


def test_netclass_directive_on_rule_area_is_not_dangling(tmp_path):
    schematic = tmp_path / "rule_area.kicad_sch"
    schematic.write_text(
        """(kicad_sch (version 20250114) (generator "eeschema") (uuid "11111111-1111-1111-1111-111111111111")
  (paper "A4")
  (lib_symbols)
  (rule_area (polyline (pts (xy 50.8 50.8) (xy 50.8 76.2) (xy 76.2 76.2) (xy 76.2 50.8))
    (stroke (width 0) (type default)) (fill (type none)) (uuid "22222222-2222-2222-2222-222222222222")))
  (netclass_flag "" (length 2.54) (shape round) (at 50.8 63.5 0)
    (effects (font (size 1.27 1.27))) (uuid "33333333-3333-3333-3333-333333333333")
    (property "Netclass" "POWER" (at 0 0 0) (effects (font (size 1.27 1.27)))))
  (netclass_flag "" (length 2.54) (shape round) (at 101.6 63.5 0)
    (effects (font (size 1.27 1.27))) (uuid "44444444-4444-4444-4444-444444444444")
    (property "Netclass" "POWER" (at 0 0 0) (effects (font (size 1.27 1.27)))))
)
""",
        encoding="utf-8",
    )

    dangling = run_erc(schematic).by_code("label_dangling")

    assert [violation.position for violation in dangling] == [(1016000, 635000)]


# A violation exclusion as KiCad 9 saves it in .kicad_pro; kicad-cli
# accepts this one (see test_erc_golden.test_live_kicad_applies_kigen_exclusion_keys).
NOT_A_BUS_MEMBER = (
    "net_not_bus_member|850000|300000|9ed369b2-381a-5b75-92b2-44d8f6c063d3|"
    "82442e10-c57b-5593-a759-bea1d8bccffb|/71f01733-e2b8-5a7a-aeb4-1999b4b31854||"
)


def _with_exclusions(tmp_path: Path, exclusions: list) -> Path:
    schematic = _copy_fixture("erc_bus_checks", tmp_path)
    schematic.with_suffix(".kicad_pro").write_text(
        json.dumps({"erc": {"erc_exclusions": exclusions}}), encoding="utf-8"
    )
    return schematic


def test_exclusion_keys_are_kicads():
    report = run_erc(FIXTURES / "erc_bus_checks" / "erc_bus_checks.kicad_sch", cli_semantics=True)

    assert NOT_A_BUS_MEMBER in {violation.exclusion_key for violation in report.violations}


def test_project_exclusions_are_applied(tmp_path):
    schematic = _with_exclusions(tmp_path, [[NOT_A_BUS_MEMBER, "R2 is a test point"], "pin_to_pin|0|0|x|y|||"])
    before = run_erc(FIXTURES / "erc_bus_checks" / "erc_bus_checks.kicad_sch", cli_semantics=True)
    report = run_erc(schematic, cli_semantics=True)

    assert len(report.violations) == len(before.violations) - 1
    assert [(v.code, v.excluded, v.comment) for v in report.excluded] == [
        ("net_not_bus_member", True, "R2 is a test point")
    ]
    assert report.stale_exclusions == ["pin_to_pin|0|0|x|y|||"]
    assert len(report.by_code("net_not_bus_member")) == 1

    exported = report.to_kicad_json(include_exclusions=True)
    excluded = [v for sheet in exported["sheets"] for v in sheet["violations"] if v.get("excluded")]
    assert [v["comment"] for v in excluded] == ["R2 is a test point"]
    assert not any(v.get("excluded") for sheet in report.to_kicad_json()["sheets"] for v in sheet["violations"])


def test_comparison_ignores_kicad_exclusions(tmp_path):
    schematic = _with_exclusions(tmp_path, [[NOT_A_BUS_MEMBER, ""]])
    golden = json.loads((FIXTURES / "erc_bus_checks" / "erc_bus_checks.erc.json").read_text(encoding="utf-8"))

    for sheet in golden["sheets"]:
        for violation in sheet["violations"]:
            if violation["type"] == "net_not_bus_member" and violation["items"][0].get("uuid") == "9ed369b2-381a-5b75-92b2-44d8f6c063d3":
                violation["excluded"] = True

    comparison = compare_erc_reports(run_erc(schematic, cli_semantics=True), golden)

    assert comparison.identical
