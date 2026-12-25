"""Fabrication outputs: KiCad's exports in the board house's columns."""

import csv
import io
import zipfile

import pytest

from kigen import fab

KICAD_BOM = '''"Refs","Value","Footprint","MPN","Voltage","Dielectric"
"C1,C9","10u","Capacitor_SMD:C_1210_3225Metric","","63V","X7R"
"U1","STM32H753VIT6","Package_QFP:LQFP-100_14x14mm_P0.5mm","","",""
"L1","10u","KiGen_FC:L_Coilcraft_XAL6060-XXX","XGL6060-103MEC","",""
'''

KICAD_POS = '''Ref,Val,Package,PosX,PosY,Rot,Side
"C1","10u","C_1210_3225Metric",120.5,-125.25,180.0,bottom
"U1","STM32H753VIT6","LQFP-100_14x14mm_P0.5mm",113.5,-118.0,90.0,top
'''


def test_bom_in_jlcpcb_columns():
    rows = list(csv.reader(io.StringIO(fab.jlcpcb_bom(KICAD_BOM))))
    assert rows[0] == ["Comment", "Designator", "Footprint", "Manufacturer Part", "LCSC Part #"]
    assert rows[1] == ["10u 63V X7R", "C1,C9", "C_1210_3225Metric", "", ""]
    assert rows[2] == ["STM32H753VIT6", "U1", "LQFP-100_14x14mm_P0.5mm", "", ""]
    assert rows[3] == ["10u", "L1", "L_Coilcraft_XAL6060-XXX", "XGL6060-103MEC", ""]


def test_placements_in_jlcpcb_columns():
    rows = list(csv.reader(io.StringIO(fab.jlcpcb_cpl(KICAD_POS))))
    assert rows == [["Designator", "Mid X", "Mid Y", "Layer", "Rotation"],
                    ["C1", "120.5000mm", "-125.2500mm", "Bottom", "180"],
                    ["U1", "113.5000mm", "-118.0000mm", "Top", "90"]]


@pytest.mark.kicad
def test_fab_files_of_the_fc_board(tmp_path):
    """Every layer of the six-layer board in the Gerber archive with the
    drill file; the BOM covers each schematic part once (less those kept
    out of it) and the placement list the same parts."""
    import sys
    from pathlib import Path

    from test_writer import _kicad_cli

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "designs" / "fc_h753_aio"))
    import board

    path = board.board_path("fc_h753")
    out = fab.export_fab(path, path.with_suffix(".kicad_sch"), tmp_path, 6, cli=_kicad_cli(),
                         exclude_refs=("H1", "H2", "H3", "H4"))
    names = zipfile.ZipFile(out["gerbers"]).namelist()
    for layer in ["F_Cu", "In1_Cu", "In2_Cu", "In3_Cu", "In4_Cu", "B_Cu", "F_Mask", "B_Mask", "F_Paste",
                  "B_Paste", "F_Silkscreen", "B_Silkscreen", "Edge_Cuts"]:
        assert any(f"-{layer}." in n for n in names), layer
    assert "fc_h753.drl" in names
    refs = {c.ref for c in board.netlist("fc_h753").components}
    bom = list(csv.DictReader(out["bom"].open()))
    assembled = [r for row in bom for r in row["Designator"].split(",")]
    assert len(assembled) == len(set(assembled))
    # Everything but what the schematic keeps out of the BOM: the battery
    # wire's solder pads and the reset test point (bare pads).
    assert refs - set(assembled) == {"J2", "TP1"}
    cpl = list(csv.DictReader(out["cpl"].open()))
    assert sorted(row["Designator"] for row in cpl) == sorted(assembled)
