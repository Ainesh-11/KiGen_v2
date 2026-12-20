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

from kigen.erc import compare_erc_reports, run_erc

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
