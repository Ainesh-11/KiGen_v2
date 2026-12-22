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
    "Device": ["R", "C", "LED", "Filter_EMI_C", "C_Polarized", "L", "FerriteBead", "D_TVS", "D_Schottky", "R_Shunt"],
    "power": ["GND", "+3V3", "+5V", "VCC", "PWR_FLAG", "+BATT", "+9V", "VBUS"],
    "Regulator_Linear": ["AMS1117-3.3"],
    "MCU_ST_STM32H7": ["STM32H753VITx"],
    "Amplifier_Operational": ["LM2904"],
    "Connector_Generic": ["Conn_01x02", "Conn_01x03", "Conn_01x04", "Conn_01x05", "Conn_01x06", "Conn_01x08"],
    # The flight controller's library-backed parts (designs/fc_h753_aio).
    "MCU_ST_STM32G0": ["STM32G051G8Ux"],
    "Sensor_Motion": ["BMI088"],
    "Interface_CAN_LIN": ["TCAN334G"],
    "Regulator_Switching": ["LMR33630ADDA"],
    "Regulator_Linear+": ["LP5907MFX-3.3"],
    "Amplifier_Current": ["INA181"],
    "Power_Protection": ["USBLC6-2SC6", "TVS2700DRV"],
    "Power_Management": ["TPS2116DRL"],
    "Connector": ["USB_C_Receptacle_USB2.0_16P", "Micro_SD_Card_Det_Hirose_DM3AT", "TestPoint"],
    "Device+": ["Crystal_GND24"],
    "Transistor_FET": ["CSD17581Q3A"],  # drawing template for the bridge MOSFET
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

    merged: dict[str, list[str]] = {}

    for library, names in SYMBOLS.items():  # "Lib+" adds to an earlier entry
        merged.setdefault(library.rstrip("+"), []).extend(names)

    for library, names in merged.items():
        text = (args.symbols / f"{library}.kicad_sym").read_text(encoding="utf-8")
        body = "\n".join(_blocks(text, names))
        (TARGET / f"{library}.kicad_sym").write_text(_HEADER + body + "\n)\n", encoding="utf-8")
        print(f"{library}: {', '.join(names)}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
