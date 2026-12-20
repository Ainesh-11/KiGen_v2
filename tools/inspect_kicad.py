"""Print an overview of a KiCad schematic file.

    python tools/inspect_kicad.py [path/to/file.kicad_sch]
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from kigen.inspect import inspect_schematic  # noqa: E402

SCHEMATIC = Path(__file__).parent.parent / "examples" / "KiGenTest.kicad_sch"


if __name__ == "__main__":
    inspect_schematic(Path(sys.argv[1]) if len(sys.argv) > 1 else SCHEMATIC)
