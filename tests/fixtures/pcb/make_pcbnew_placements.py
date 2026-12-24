"""Regenerate pcbnew_placements.kicad_pcb with KiCad 9's own pcbnew.

Run inside the KiCad image, with the footprint libraries and this folder
mounted at /w (the libraries as /w/<Library>.pretty):

    docker run --rm -v <dir>:/w --entrypoint python3 kicad/kicad:9.0 /w/make_pcbnew_placements.py

Each case is (library, footprint, angle, back): the footprint is placed
at (20 + 30 i, 40) with that angle as KiCad shows it, on the bottom side
through pcbnew's own Flip, and U<i+1> as its reference.
"""

import json

import pcbnew

board = pcbnew.BOARD()
board.SetCopperLayerCount(6)

for index, (library, name, angle, back) in enumerate(json.load(open("/w/pcbnew_placements.json"))):
    footprint = pcbnew.FootprintLoad(f"/w/{library}.pretty", name)
    footprint.SetReference(f"U{index + 1}")
    footprint.SetPosition(pcbnew.VECTOR2I(pcbnew.FromMM(20 + 30 * index), pcbnew.FromMM(40)))
    # A flip negates the angle, so set the negated one before flipping.
    footprint.SetOrientationDegrees(-angle if back else angle)
    board.Add(footprint)

    if back:
        footprint.Flip(footprint.GetPosition(), pcbnew.FLIP_DIRECTION_TOP_BOTTOM)

board.Save("/w/pcbnew_placements.kicad_pcb")
