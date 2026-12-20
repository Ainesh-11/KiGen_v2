"""``kigen-nets``: print the nets of a KiCad 9 schematic, and check them
against KiCad.

Examples::

    kigen-nets board.kicad_sch                 # nets + diagnostics
    kigen-nets board.kicad_sch --json          # machine-readable
    kigen-nets board.kicad_sch --compare board.net   # vs a KiCad export
    kigen-nets board.kicad_sch --kicad         # export with kicad-cli, compare
    kigen-nets board.kicad_sch --strict        # exit 1 on any warning

Exit status: 0 on success; 1 if the comparison found differences, or with
``--strict`` if there was any warning or error; 2 on bad input.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

from kigen.connectivity import ConnectivityResult, analyze_connectivity
from kigen.netlist import compare_netlists, netlist_from_connectivity, parse_netlist


_PROJECT_FILES = (".kicad_sch", ".kicad_pro", ".kicad_sym", "sym-lib-table")


def _kicad_netlist(schematic: Path, cli: str | None):
    from kigen.kicad_cli import export_netlist, find_kicad_cli

    cli = cli or find_kicad_cli()

    if cli is None:
        raise SystemExit("kigen-nets: kicad-cli not found (install KiCad 9, or set KIGEN_KICAD_CLI)")

    # Export from a copy of the project's schematic files, so nothing is
    # written next to the user's design.
    def ignore(directory: str, names: list[str]) -> set[str]:
        base = Path(directory)
        return {
            name
            for name in names
            if (base / name).is_dir() and (name.startswith(".") or name.endswith("-backups"))
            or (base / name).is_file() and not name.endswith(_PROJECT_FILES)
        }

    with tempfile.TemporaryDirectory(prefix="kigen-") as temp:
        copy = Path(temp) / schematic.parent.name
        shutil.copytree(schematic.parent, copy, ignore=ignore)
        return parse_netlist(export_netlist(copy / schematic.name, cli=cli))


def _as_json(result: ConnectivityResult) -> dict:
    netlist = netlist_from_connectivity(result)

    return {
        "nets": [
            {
                "name": net.name,
                "code": net.code,
                "nodes": [
                    {
                        "ref": node.ref,
                        "pin": node.pin,
                        "pinfunction": node.pinfunction,
                        "pintype": node.pintype,
                    }
                    for node in net.nodes
                ],
            }
            for net in netlist.nets
        ],
        "diagnostics": [
            {
                "severity": diagnostic.severity,
                "code": diagnostic.code,
                "message": diagnostic.message,
                "sheet": diagnostic.sheet,
                "position": diagnostic.position,
            }
            for diagnostic in result.diagnostics
        ],
    }


def _print_text(result: ConnectivityResult, show_unconnected: bool) -> None:
    netlist = netlist_from_connectivity(result)
    hidden = 0

    for net in netlist.nets:
        if not show_unconnected and net.name.startswith("unconnected-"):
            hidden += 1
            continue

        nodes = ", ".join(
            f"{node.ref}.{node.pin}" + (f"({node.pinfunction})" if node.pinfunction else "")
            for node in net.nodes
        )
        print(f"{net.name}: {nodes}")

    if hidden:
        print(f"({hidden} single-pin unconnected nets not shown; use --all)")

    for diagnostic in result.diagnostics:
        print(diagnostic, file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="kigen-nets",
        description="Compute the nets of a KiCad 9 schematic exactly as KiCad does.",
    )
    parser.add_argument("schematic", type=Path, help="root .kicad_sch of the design")
    parser.add_argument("--json", action="store_true", help="print nets and diagnostics as JSON")
    parser.add_argument("--all", action="store_true", help="also list unconnected single-pin nets")
    parser.add_argument("--strict", action="store_true", help="exit 1 on any warning or error diagnostic")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--compare", type=Path, metavar="NET", help="compare with a KiCad .net (kicadsexpr) export")
    group.add_argument("--kicad", action="store_true", help="export a netlist with kicad-cli and compare with it")
    parser.add_argument("--kicad-cli", metavar="CLI", help="kicad-cli path or docker:<image> (default: auto)")
    args = parser.parse_args(argv)

    if not args.schematic.is_file():
        print(f"kigen-nets: {args.schematic}: no such file", file=sys.stderr)
        return 2

    result = analyze_connectivity(args.schematic.resolve())
    status = 0

    if args.compare or args.kicad:
        expected = parse_netlist(args.compare) if args.compare else _kicad_netlist(args.schematic.resolve(), args.kicad_cli)
        comparison = compare_netlists(expected, netlist_from_connectivity(result))
        print(("KiCad and KiGen agree: " if comparison.ok else "KiCad and KiGen DIFFER: ") + comparison.summary(limit=50))

        for diagnostic in result.diagnostics:
            print(diagnostic, file=sys.stderr)

        status = 0 if comparison.ok else 1
    elif args.json:
        json.dump(_as_json(result), sys.stdout, indent=2)
        print()
    else:
        _print_text(result, args.all)

    if args.strict and (result.errors() or result.warnings()):
        status = 1

    return status


if __name__ == "__main__":
    raise SystemExit(main())
