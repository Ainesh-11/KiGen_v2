"""Check KiGen against real KiCad on any set of KiCad 9 projects.

For every root schematic found (a ``.kicad_sch`` next to a ``.kicad_pro`` of
the same name), the netlist is exported with ``kicad-cli`` and compared with
KiGen's nets: names, member pins, pin functions and pin types.

    python tools/validate_against_kicad.py PATH [PATH ...] [--verbose]

PATH may be a project directory (searched recursively) or a root schematic.
To reproduce the validation on KiCad's own demo projects::

    git clone --depth 1 https://gitlab.com/kicad/code/kicad.git
    python tools/validate_against_kicad.py kicad/demos

Needs kicad-cli 9 (native, or ``KIGEN_KICAD_CLI=docker:kicad/kicad:9.0``).
Exit status 1 if any project differs.
"""

from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from kigen.connectivity import analyze_connectivity  # noqa: E402
from kigen.kicad_cli import export_netlist, find_kicad_cli  # noqa: E402
from kigen.netlist import compare_netlists, netlist_from_connectivity, parse_netlist  # noqa: E402


def root_schematics(path: Path) -> list[Path]:
    if path.is_file():
        return [path]

    return sorted(
        project.with_suffix(".kicad_sch")
        for project in path.rglob("*.kicad_pro")
        if project.with_suffix(".kicad_sch").exists()
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("paths", nargs="+", type=Path)
    parser.add_argument("--verbose", "-v", action="store_true", help="show every difference and diagnostic")
    parser.add_argument("--kicad-cli", help="kicad-cli path or docker:<image> (default: auto)")
    args = parser.parse_args(argv)
    cli = args.kicad_cli or find_kicad_cli()

    if cli is None:
        print("kicad-cli not found (install KiCad 9, or set KIGEN_KICAD_CLI)", file=sys.stderr)
        return 2

    schematics = [schematic for path in args.paths for schematic in root_schematics(path)]
    identical = 0

    for schematic in schematics:
        label = str(schematic)

        with tempfile.TemporaryDirectory(prefix="kigen-validate-") as temp:
            copy = Path(temp) / schematic.parent.name
            shutil.copytree(schematic.parent, copy, ignore=shutil.ignore_patterns("*-backups", ".git"))

            try:
                expected = parse_netlist(export_netlist(copy / schematic.name, cli=cli))
            except RuntimeError as error:
                print(f"SKIP  {label}: kicad-cli failed: {str(error).splitlines()[0]}")
                continue

        start = time.perf_counter()
        result = analyze_connectivity(schematic)
        comparison = compare_netlists(expected, netlist_from_connectivity(result))
        elapsed = time.perf_counter() - start

        if comparison.ok:
            identical += 1
            print(f"OK    {label} ({comparison.expected_nets} nets, {elapsed:.2f}s)")
        else:
            print(f"DIFF  {label}: " + comparison.summary(limit=200 if args.verbose else 8))

        if args.verbose:
            for diagnostic in result.diagnostics:
                print(f"      {diagnostic}")

    print(f"{identical}/{len(schematics)} identical to KiCad")
    return 0 if identical == len(schematics) else 1


if __name__ == "__main__":
    raise SystemExit(main())
