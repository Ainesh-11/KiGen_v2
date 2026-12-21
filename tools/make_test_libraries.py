"""Copy the symbols KiGen's writer tests use into small libraries.

The tests must not depend on a KiCad installation, so ``tests/fixtures/symbols``
holds trimmed copies of the official KiCad symbol libraries: the symbols
listed below, each with the symbols it extends, copied verbatim.

Usage::

    python tools/make_test_libraries.py --symbols /path/to/kicad-symbols
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from kigen.writer import _matching_paren  # noqa: E402

TARGET = ROOT / "tests" / "fixtures" / "symbols"

SYMBOLS = {
    "Device": ["R", "C", "LED", "Filter_EMI_C"],
    "power": ["GND", "+3V3", "+5V", "VCC", "PWR_FLAG"],
    "Regulator_Linear": ["AMS1117-3.3"],
    "MCU_ST_STM32H7": ["STM32H753VITx"],
    "Amplifier_Operational": ["LM2904"],
    "Connector_Generic": ["Conn_01x04"],
}

_HEADER = '(kicad_symbol_lib\n\t(version 20241209)\n\t(generator "kicad_symbol_editor")\n\t(generator_version "9.0")\n'


def _blocks(text: str, names: list[str]) -> list[str]:
    offsets = {m.group(1): m.start() + 1 for m in re.finditer(r'^\t\(symbol "([^"]+)"', text, re.MULTILINE)}
    wanted: list[str] = []
    queue = list(names)

    while queue:
        name = queue.pop(0)

        if name in wanted:
            continue

        wanted.append(name)
        start = offsets[name]
        block = text[start:_matching_paren(text, start) + 1]
        parent = re.search(r'^\t\t\(extends "([^"]+)"\)', "\t" + block, re.MULTILINE)

        if parent:
            queue.append(parent.group(1))

    # Keep the library's own order (parents usually come first).
    return ["\t" + text[offsets[n]:_matching_paren(text, offsets[n]) + 1] for n in sorted(wanted, key=offsets.get)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--symbols", type=Path, required=True, help="KiCad symbol library directory")
    args = parser.parse_args(argv)
    TARGET.mkdir(parents=True, exist_ok=True)

    for library, names in SYMBOLS.items():
        text = (args.symbols / f"{library}.kicad_sym").read_text(encoding="utf-8")
        body = "\n".join(_blocks(text, names))
        (TARGET / f"{library}.kicad_sym").write_text(_HEADER + body + "\n)\n", encoding="utf-8")
        print(f"{library}: {', '.join(names)}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
