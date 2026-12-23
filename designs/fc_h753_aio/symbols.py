"""KiCad symbols for the flight controller parts KiCad's libraries lack.

The pins come from ``parts.PIN_TABLES`` (each from the part's datasheet);
this file only says where each pin is drawn and which footprint the part
uses.  ``python designs/fc_h753_aio/symbols.py`` writes
``symbols/KiGen_FC.kicad_sym``; the tests check that the file is what this
code makes, that every pin matches its table, and that KiCad accepts it.

Footprints (checked against each datasheet's package drawing):

* ICM-42688-P: KiCad ``LGA-14_3x2.5mm_P0.5mm_LayoutBorder3x4y``. Same pin
  order, and the pad centres are TDK's (+-1.1625 mm, +-0.9125 mm).
* DRV8328C: KiCad ``WQFN-28-1EP_4x4mm_P0.4mm_EP2.7x2.7mm``. Same pin order,
  0.4 mm pitch, 0.2 mm pads. Its thermal pad is 2.7 mm square; TI's example
  land is 2.6 mm (the package's pad is 2.6 +- 0.1 mm).
* BMP390: none in KiCad (its 2 x 2 mm LGA-10 footprints have three pads on
  the top and bottom edges; the BMP390 has two there and three per side).
  ``KiGen_FC:Bosch_LGA-10_2x2mm_P0.5mm_BMP390``, made by ``footprints.py``
  from Bosch's figure 26.
* BSZ018N04LS6: none in KiCad (PG-TSDSON-8 FL).
  ``KiGen_FC:Infineon_PG-TSDSON-8_FL_3.3x3.3mm_P0.65mm``, made by
  ``footprints.py`` from Infineon's footprint drawing.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIBRARY_NAME = "KiGen_FC"
LIBRARY_PATH = HERE / "symbols" / f"{LIBRARY_NAME}.kicad_sym"
ROOT = HERE.parent.parent

if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from kigen.symbol_gen import PinDef, SymbolDef, box_symbol, library, symbol_from_template  # noqa: E402


def _parts():
    name = "fc_parts"

    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, HERE / "parts.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)

    return sys.modules[name]


def _pins(table: str) -> list[PinDef]:
    return [PinDef(number, name, kind) for number, name, kind in _parts().PIN_TABLES[table]]


# KiCad's 3.3 x 3.3 mm NexFET symbol: the standard N-MOSFET drawing (gate
# left, drain top, source bottom) with the same S S S G / D pin pattern.
MOSFET_TEMPLATE = "Transistor_FET:CSD17581Q3A"


def definitions() -> list[SymbolDef]:
    parts = _parts().PARTS
    return [
        SymbolDef(
            name="ICM-42688-P",
            reference="U",
            pins=_pins("ICM-42688-P"),
            layout={
                "left": ["12", "13", "14", "1"],
                "right": ["4", "9"],
                "top": ["8", "5"],
                "bottom": ["6", "7", "2", "3", "10", "11"],
            },
            footprint="Package_LGA:LGA-14_3x2.5mm_P0.5mm_LayoutBorder3x4y",
            datasheet=parts["imu1"].source.url,
            description="6-axis IMU (gyroscope + accelerometer), SPI/I2C/I3C, LGA-14 2.5x3x0.91 mm",
            keywords="IMU gyroscope accelerometer TDK InvenSense",
            fp_filters="LGA*3x2.5mm*P0.5mm*LayoutBorder3x4y*",
        ),
        SymbolDef(
            name="BMP390",
            reference="U",
            pins=_pins("BMP390"),
            layout={
                "left": ["6", "2", "4", "5"],
                "right": ["7"],
                "top": ["10", "1"],
                "bottom": ["3", "8", "9"],  # VSS: one visible, two stacked
            },
            footprint=parts["baro"].footprint,
            datasheet=parts["baro"].source.url,
            description="Barometric pressure sensor, I2C/SPI, LGA-10 2.0x2.0x0.75 mm",
            keywords="pressure barometer altimeter Bosch",
        ),
        SymbolDef(
            name="DRV8328C",
            reference="U",
            value="DRV8328CRUYR",
            pins=_pins("DRV8328C"),
            layout={
                "left": ["22", "25", "21", "24", "20", "23", None, "26", "18", "27"],
                "right": ["5", "7", "6", "8", None, "9", "11", "10", "12", None, "13", "15", "14", "16", None, "17"],
                "top": ["1", "3", "2", "4", "19"],
                "bottom": ["28", "29"],  # GND and the thermal pad, stacked
            },
            footprint="Package_DFN_QFN:WQFN-28-1EP_4x4mm_P0.4mm_EP2.7x2.7mm",
            datasheet=parts["gate_driver"].source.url,
            description="4.5-60 V three-phase BLDC gate driver, 6x PWM, 3.3 V/80 mA LDO, WQFN-28 4x4 mm",
            keywords="BLDC gate driver three-phase half-bridge",
            fp_filters="WQFN*28*4x4mm*P0.4mm*",
        ),
    ]


def mosfet_definition() -> SymbolDef:
    parts = _parts().PARTS
    return SymbolDef(
        name="BSZ018N04LS6",
        reference="Q",
        pins=_pins("BSZ018N04LS6"),
        layout={},
        footprint=parts["fet"].footprint,
        datasheet=parts["fet"].source.url,
        description="40 V 1.8 mOhm N-channel MOSFET, OptiMOS 6, PG-TSDSON-8 FL 3.3x3.3 mm",
        keywords="N-MOS power MOSFET OptiMOS Infineon",
    )


def build(template_libraries) -> str:
    """The library text; ``template_libraries`` is a
    :class:`kigen.writer.SymbolLibraries` holding the MOSFET template."""
    nodes = [box_symbol(definition) for definition in definitions()]
    nodes.append(symbol_from_template(template_libraries.symbol(MOSFET_TEMPLATE).node, mosfet_definition()))
    return library(nodes)


def main() -> int:
    from kigen.writer import SymbolLibraries

    templates = SymbolLibraries(ROOT / "tests" / "fixtures" / "symbols")
    LIBRARY_PATH.parent.mkdir(parents=True, exist_ok=True)
    LIBRARY_PATH.write_text(build(templates), encoding="utf-8")
    print(LIBRARY_PATH)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
