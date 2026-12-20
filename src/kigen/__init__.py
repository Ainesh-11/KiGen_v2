"""KiGen: programmatic KiCad 9 schematic analysis and generation."""

from kigen.connectivity import (
    ConnectivityError,
    ConnectivityResult,
    Diagnostic,
    Net,
    analyze_connectivity,
    build_nets,
)
from kigen.erc import ErcReport, ErcSettings, Violation, compare_erc_reports, run_erc
from kigen.netlist import compare_netlists, compare_with_kicad, netlist_from_connectivity, parse_netlist

__version__ = "0.3.0"

__all__ = [
    "ConnectivityError",
    "ConnectivityResult",
    "Diagnostic",
    "ErcReport",
    "ErcSettings",
    "Net",
    "analyze_connectivity",
    "build_nets",
    "Violation",
    "compare_erc_reports",
    "compare_netlists",
    "compare_with_kicad",
    "netlist_from_connectivity",
    "parse_netlist",
    "run_erc",
]
