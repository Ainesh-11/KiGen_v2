"""Fabrication and assembly files, written by KiCad itself.

``export_fab`` runs ``kicad-cli`` on a board and its schematic for a
board house that takes KiCad's standard outputs (JLCPCB's are the
defaults here):

* Gerbers of every copper, mask, paste and silkscreen layer and the
  outline (Protel extensions), and Excellon drill files with a map,
  zipped together for upload;
* the bill of materials, grouped by value, footprint and part fields,
  as ``Comment, Designator, Footprint, Manufacturer Part, LCSC Part #``;
* the component placement list as ``Designator, Mid X, Mid Y, Layer,
  Rotation`` (KiCad's own positions and rotations; the board house
  checks rotations against its own package library before assembly).

The CSV files are KiGen's text from KiCad's exports, so they are
deterministic; Gerbers carry KiCad's time stamps.
"""

from __future__ import annotations

import csv
import io
import shutil
import tempfile
import zipfile
from pathlib import Path

from .kicad_cli import _run, find_kicad_cli

__all__ = ["export_fab", "jlcpcb_bom", "jlcpcb_cpl", "BOM_FIELDS"]

# Schematic fields grouped into one BOM line (KiGen's schematics carry
# MPN on chosen parts, Voltage and Dielectric on capacitors).
BOM_FIELDS = ["Value", "Footprint", "MPN", "Voltage", "Dielectric"]


def _layers(copper_count: int) -> list[str]:
    inner = [f"In{i}.Cu" for i in range(1, copper_count - 1)]
    return (["F.Cu", *inner, "B.Cu", "F.Paste", "B.Paste", "F.SilkS", "B.SilkS", "F.Mask", "B.Mask", "Edge.Cuts"])


def jlcpcb_bom(kicad_csv: str) -> str:
    """KiCad's grouped BOM (``Refs`` then ``BOM_FIELDS``) as JLCPCB's
    columns.  The comment is the value with the voltage and dielectric
    a capacitor needs; the LCSC column is left for the board house's
    matching (or a later pick)."""
    rows = list(csv.DictReader(io.StringIO(kicad_csv)))
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["Comment", "Designator", "Footprint", "Manufacturer Part", "LCSC Part #"])
    for row in rows:
        comment = " ".join(v for v in (row["Value"], row.get("Voltage", ""), row.get("Dielectric", "")) if v)
        footprint = row["Footprint"].split(":")[-1]
        writer.writerow([comment, row["Refs"], footprint, row.get("MPN", ""), ""])
    return out.getvalue()


def jlcpcb_cpl(kicad_csv: str) -> str:
    """KiCad's position CSV (``Ref,Val,Package,PosX,PosY,Rot,Side``, mm)
    as JLCPCB's placement list.  Y is KiCad's (up is positive in the
    position file)."""
    rows = list(csv.DictReader(io.StringIO(kicad_csv)))
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["Designator", "Mid X", "Mid Y", "Layer", "Rotation"])
    for row in rows:
        side = "Top" if row["Side"].strip().lower() == "top" else "Bottom"
        writer.writerow([row["Ref"], f"{float(row['PosX']):.4f}mm", f"{float(row['PosY']):.4f}mm", side,
                         f"{float(row['Rot']):g}"])
    return out.getvalue()


def export_fab(board: Path, schematic: Path, output: Path, copper_count: int, cli: str | None = None,
               exclude_refs: tuple[str, ...] = ()) -> dict[str, Path]:
    """Write ``<name>-gerbers.zip``, ``<name>-bom.csv`` and
    ``<name>-cpl.csv`` for ``board`` (its project folder holds
    ``schematic``) into ``output``.  The placement list holds the BOM's
    parts only, less ``exclude_refs``."""
    cli = cli or find_kicad_cli()
    if cli is None:
        raise RuntimeError("kicad-cli not found (set KIGEN_KICAD_CLI)")
    board, schematic, output = Path(board).resolve(), Path(schematic).resolve(), Path(output)
    output.mkdir(parents=True, exist_ok=True)
    name = board.stem
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp) / "work"
        shutil.copytree(board.parent, work, ignore=shutil.ignore_patterns("*-backups", ".git"))
        steps = [
            ["pcb", "export", "gerbers", "-o", "gerbers/", "-l", ",".join(_layers(copper_count)),
             "--subtract-soldermask", board.name],
            ["pcb", "export", "drill", "-o", "gerbers/", "--format", "excellon", "--excellon-units", "mm",
             "--generate-map", "--map-format", "gerberx2", board.name],
            ["pcb", "export", "pos", "-o", "pos.csv", "--format", "csv", "--units", "mm", "--side", "both",
             "--exclude-dnp", board.name],
            ["sch", "export", "bom", "-o", "bom.csv", "--fields", ",".join(["Reference", *BOM_FIELDS]),
             "--labels", ",".join(["Refs", *BOM_FIELDS]), "--group-by", ",".join(BOM_FIELDS),
             "--ref-range-delimiter", "", "--exclude-dnp", schematic.name],
        ]
        for args in steps:
            result = _run(cli, args, work)
            if result.returncode:
                raise RuntimeError(f"kicad-cli {' '.join(args[:3])} failed:\n{result.stdout}\n{result.stderr}")
        gerbers = sorted((work / "gerbers").iterdir())
        archive = output / f"{name}-gerbers.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
            for path in gerbers:
                z.write(path, path.name)
        bom_text = jlcpcb_bom((work / "bom.csv").read_text(encoding="utf-8"))
        assembled = {ref for row in csv.DictReader(io.StringIO(bom_text)) for ref in row["Designator"].split(",")}
        # Only what is assembled: not board items or parts kept out of the
        # BOM (solder pads for wires, test points).
        lines = (work / "pos.csv").read_text(encoding="utf-8").splitlines(keepends=True)
        positions = lines[0] + "".join(
            line for line in lines[1:]
            if (ref := next(csv.reader([line]))[0]) in assembled and ref not in exclude_refs)
        bom = output / f"{name}-bom.csv"
        cpl = output / f"{name}-cpl.csv"
        bom.write_text(bom_text, encoding="utf-8")
        cpl.write_text(jlcpcb_cpl(positions), encoding="utf-8")
    return {"gerbers": archive, "bom": bom, "cpl": cpl}
