"""KiGen's electrical rules check against KiCad's own.

Every fixture in ``tests/fixtures/kicad`` carries ``<name>.erc.json``, the
report of ``kicad-cli sch erc --format json --severity-all`` (KiCad 9),
written by ``tools/make_kicad_fixtures.py``.  KiGen must report exactly the
same violations: same type, severity, sheet and items.

The goldens come from ``kicad-cli``, so KiGen runs with
``cli_semantics=True`` here (see ``analyze_connectivity``).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kigen.erc import ENVIRONMENT_CODES, compare_erc_reports, run_erc

FIXTURES = Path(__file__).parent / "fixtures" / "kicad"
CASES = sorted(path.name for path in FIXTURES.iterdir() if (path / f"{path.name}.erc.json").exists())

# Differences that come from KiCad internals KiGen does not reproduce, with
# the violation still found: which item KiCad shows depends on R-tree order.
KNOWN_DIFFERENCES = {
    # A label on two crossing wires: KiCad names the wires in R-tree order.
    "label_on_crossing_wires": {"label_multiple_wires"},
}


def test_every_fixture_has_an_erc_golden():
    assert CASES
    assert len(CASES) == len([path for path in FIXTURES.iterdir() if path.is_dir()])


@pytest.mark.parametrize("name", CASES)
def test_erc_matches_kicad(name):
    directory = FIXTURES / name
    report = run_erc(directory / f"{name}.kicad_sch", cli_semantics=True)
    comparison = compare_erc_reports(report, directory / f"{name}.erc.json")
    allowed = KNOWN_DIFFERENCES.get(name, set())

    missing = [key for key in comparison.missing if key[0] not in allowed]
    extra = [key for key in comparison.extra if key[0] not in allowed]

    assert not missing, f"KiCad reports, KiGen does not: {missing}"
    assert not extra, f"KiGen reports, KiCad does not: {extra}"
    assert not comparison.severity_mismatches
    assert comparison.matched > 0


def test_known_differences_still_differ():
    """If KiGen starts matching, the exception should be removed."""
    for name, codes in KNOWN_DIFFERENCES.items():
        directory = FIXTURES / name
        report = run_erc(directory / f"{name}.kicad_sch", cli_semantics=True)
        comparison = compare_erc_reports(report, directory / f"{name}.erc.json")
        assert {key[0] for key in comparison.missing + comparison.extra} == codes


@pytest.mark.kicad
@pytest.mark.parametrize("name", CASES)
def test_live_kicad_erc(name, tmp_path):
    """The stored report is what today's kicad-cli says."""
    import json

    from kigen.kicad_cli import find_kicad_cli, run_erc_json

    cli = find_kicad_cli()

    if cli is None:
        pytest.skip("kicad-cli not available (set KIGEN_KICAD_CLI)")

    fresh = json.loads(run_erc_json(FIXTURES / name / f"{name}.kicad_sch", tmp_path / "erc.json", cli=cli).read_text())
    stored = json.loads((FIXTURES / name / f"{name}.erc.json").read_text())

    def violations(report):
        # KiCad invents UUIDs for pins the schematic does not list.
        for sheet in report["sheets"]:
            for violation in sheet["violations"]:
                for item in violation["items"]:
                    item.pop("uuid", None)

        return sorted(
            json.dumps(violation, sort_keys=True) for sheet in report["sheets"] for violation in sheet["violations"]
        )

    assert violations(fresh) == violations(stored), "stored ERC golden is stale"


@pytest.mark.parametrize("name", CASES)
def test_items_are_kicads_items(name):
    """Every violation names the same items as KiCad's, by UUID (KiCad
    invents UUIDs for pins the schematic does not list; KiGen leaves those
    out)."""
    import json
    from collections import Counter

    directory = FIXTURES / name
    report = run_erc(directory / f"{name}.kicad_sch", cli_semantics=True)
    golden = json.loads((directory / f"{name}.erc.json").read_text())

    def keyed(violations):
        return Counter(
            (code, tuple(uuids))
            for code, uuids in violations
            if all(uuids) and code not in KNOWN_DIFFERENCES.get(name, set())
        )

    from kigen.erc import _comparison_key

    # Markers KiCad's report drops (see compare_erc_reports) have no
    # counterpart.
    hidden = set(compare_erc_reports(report, directory / f"{name}.erc.json").hidden_by_kicad)
    ours = keyed(
        (violation.code, [item.uuid for item in violation.items[:2]])
        for violation in report.violations
        if _comparison_key(
            violation.code, violation.report_sheet or violation.sheet, [item.position for item in violation.items[:2]]
        )
        not in hidden
    )
    theirs = keyed(
        (violation["type"], [item.get("uuid") for item in violation["items"]])
        for sheet in golden["sheets"]
        for violation in sheet["violations"]
    )
    # KiCad's own UUIDs for unlisted pins never equal KiGen's (None), so
    # compare KiGen's keyed violations with KiCad's.
    assert ours and not ours - theirs


@pytest.mark.kicad
@pytest.mark.parametrize("name", ["erc_bus_checks", "hier_multi_instance", "unconnected_and_no_connect"])
def test_live_kicad_applies_kigen_exclusion_keys(name, tmp_path):
    """Exclusions KiGen writes are the ones KiCad saves: with every keyed
    violation excluded in the project, kicad-cli reports only the rest."""
    import json
    import shutil

    from kigen.kicad_cli import find_kicad_cli, run_erc_json

    cli = find_kicad_cli()

    if cli is None:
        pytest.skip("kicad-cli not available (set KIGEN_KICAD_CLI)")

    work = tmp_path / name
    shutil.copytree(FIXTURES / name, work)
    schematic = work / f"{name}.kicad_sch"
    report = run_erc(schematic, cli_semantics=True)
    keyed = [violation for violation in report.violations if None not in [i.uuid for i in violation.items[:2]]]
    unkeyed = {(v.code, v.items[0].position) for v in report.violations} - {(v.code, v.items[0].position) for v in keyed}
    assert keyed
    schematic.with_suffix(".kicad_pro").write_text(
        json.dumps({"erc": {"erc_exclusions": [[v.exclusion_key, "ok"] for v in keyed]}}), encoding="utf-8"
    )

    kicad = json.loads(run_erc_json(schematic, tmp_path / "erc.json", cli=cli).read_text())
    active = {
        (violation["type"], (round(violation["items"][0]["pos"]["x"] * 1e6), round(violation["items"][0]["pos"]["y"] * 1e6)))
        for sheet in kicad["sheets"]
        for violation in sheet["violations"]
        if not violation.get("excluded") and violation["type"] not in ENVIRONMENT_CODES
    }
    assert active <= unkeyed

    again = run_erc(schematic, cli_semantics=True)
    assert len(again.excluded) == len(keyed) and not again.stale_exclusions
