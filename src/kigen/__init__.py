"""KiGen: programmatic KiCad 9 schematic analysis and generation."""

from kigen.connectivity import (
    ConnectivityError,
    ConnectivityResult,
    Diagnostic,
    Net,
    analyze_connectivity,
    build_nets,
)
from kigen.netlist import compare_netlists, compare_with_kicad, netlist_from_connectivity, parse_netlist

__version__ = "0.2.0"

__all__ = [
    "ConnectivityError",
    "ConnectivityResult",
    "Diagnostic",
    "Net",
    "analyze_connectivity",
    "build_nets",
    "compare_netlists",
    "compare_with_kicad",
    "netlist_from_connectivity",
    "parse_netlist",
]
