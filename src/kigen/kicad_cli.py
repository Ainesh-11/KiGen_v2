"""Run the real KiCad ``kicad-cli`` to produce reference netlists.

KiGen's connectivity engine is validated against KiCad itself: whatever
``kicad-cli sch export netlist`` says is connected is the ground truth.
``kigen-nets --kicad design.kicad_sch`` uses this to check any schematic.

Resolution order for the KiCad executable:

1. ``KIGEN_KICAD_CLI`` environment variable.  Either a path to
   ``kicad-cli`` or ``docker:<image>`` (e.g. ``docker:kicad/kicad:9.0``).
2. ``kicad-cli`` on ``PATH``.
3. Docker with the ``kicad/kicad:9.0`` image already pulled.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

DEFAULT_IMAGE = "kicad/kicad:9.0"


def _docker_image_available(image: str) -> bool:
    if shutil.which("docker") is None:
        return False

    result = subprocess.run(
        ["docker", "image", "inspect", image],
        capture_output=True,
        check=False,
    )
    return result.returncode == 0


def find_kicad_cli() -> str | None:
    """Return ``"<path>"`` or ``"docker:<image>"``, or ``None``."""
    configured = os.environ.get("KIGEN_KICAD_CLI")

    if configured:
        return configured

    native = shutil.which("kicad-cli")

    if native:
        return native

    if _docker_image_available(DEFAULT_IMAGE):
        return f"docker:{DEFAULT_IMAGE}"

    return None


def _run(cli: str, args: list[str], workdir: Path) -> subprocess.CompletedProcess:
    if cli.startswith("docker:"):
        image = cli.removeprefix("docker:")
        command = [
            "docker", "run", "--rm", "-u", "root",
            "-v", f"{workdir.resolve()}:/w", "-w", "/w",
            image, "kicad-cli", *args,
        ]
    else:
        command = [cli, *args]

    return subprocess.run(command, cwd=workdir, capture_output=True, text=True, check=False)


def export_netlist(schematic: Path, output: Path | None = None, cli: str | None = None) -> Path:
    """Export a KiCad s-expression netlist for ``schematic``.

    The schematic's directory is used as the working directory so that
    sub-sheet file references resolve exactly as they do in KiCad.
    """
    cli = cli or find_kicad_cli()

    if cli is None:
        raise RuntimeError("kicad-cli not found (set KIGEN_KICAD_CLI)")

    schematic = Path(schematic).resolve()
    workdir = schematic.parent
    output = Path(output).resolve() if output else schematic.with_suffix(".net")

    # Inside docker only the schematic directory is mounted, so write the
    # netlist there first and move it afterwards.
    temp_name = schematic.stem + ".kigen-oracle.net"
    result = _run(
        cli,
        ["sch", "export", "netlist", "--format", "kicadsexpr", "-o", temp_name, schematic.name],
        workdir,
    )
    produced = workdir / temp_name

    if result.returncode != 0 or not produced.exists():
        raise RuntimeError(
            f"kicad-cli failed for {schematic}:\n{result.stdout}\n{result.stderr}"
        )

    if produced != output:
        shutil.move(str(produced), output)

    return output


def run_erc_json(schematic: Path, output: Path | None = None, cli: str | None = None) -> Path:
    """Run ``kicad-cli sch erc`` (JSON, all severities) on ``schematic``.

    KiCad may write project files while checking, so it runs on a copy of
    the schematic's directory.  The report's time stamp is removed so that
    re-running gives identical files.
    """
    cli = cli or find_kicad_cli()

    if cli is None:
        raise RuntimeError("kicad-cli not found (set KIGEN_KICAD_CLI)")

    schematic = Path(schematic).resolve()
    output = Path(output).resolve() if output else schematic.with_suffix(".erc.json")

    with tempfile.TemporaryDirectory() as temp:
        workdir = Path(temp) / "work"
        shutil.copytree(schematic.parent, workdir, ignore=shutil.ignore_patterns("*-backups", ".git"))
        result = _run(
            cli,
            ["sch", "erc", "--format", "json", "--severity-all", "-o", "kigen-oracle.erc.json", schematic.name],
            workdir,
        )
        produced = workdir / "kigen-oracle.erc.json"

        if not produced.exists():
            raise RuntimeError(f"kicad-cli ERC failed for {schematic}:\n{result.stdout}\n{result.stderr}")

        report = json.loads(produced.read_text(encoding="utf-8"))

    report.pop("date", None)
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return output


def run_drc_json(board: Path, output: Path | None = None, cli: str | None = None,
                 schematic_parity: bool = False) -> dict:
    """Run ``kicad-cli pcb drc`` (JSON, all severities) on ``board`` and
    return the report, without its time stamp.  Runs on a copy of the
    board's directory, as ERC does.  With ``schematic_parity`` KiCad also
    compares the board with the project's schematic."""
    cli = cli or find_kicad_cli()

    if cli is None:
        raise RuntimeError("kicad-cli not found (set KIGEN_KICAD_CLI)")

    board = Path(board).resolve()

    with tempfile.TemporaryDirectory() as temp:
        workdir = Path(temp) / "work"
        shutil.copytree(board.parent, workdir, ignore=shutil.ignore_patterns("*-backups", ".git"))
        result = _run(
            cli,
            ["pcb", "drc", "--format", "json", "--severity-all"]
            + (["--schematic-parity"] if schematic_parity else [])
            + ["-o", "kigen-oracle.drc.json", board.name],
            workdir,
        )
        produced = workdir / "kigen-oracle.drc.json"

        if not produced.exists():
            raise RuntimeError(f"kicad-cli DRC failed for {board}:\n{result.stdout}\n{result.stderr}")

        report = json.loads(produced.read_text(encoding="utf-8"))

    report.pop("date", None)

    if output:
        Path(output).write_text(json.dumps(report, indent=2), encoding="utf-8")

    return report



# -- KiCad's Python (pcbnew) -----------------------------------------------------------
#
# Some jobs have no kicad-cli command: filling zones, exporting a Specctra
# design.  They run a script in KiCad's own Python, from the same Docker
# image as kicad-cli, or with ``KIGEN_KICAD_PYTHON`` (a Python that can
# ``import pcbnew``) beside a native kicad-cli.

_FILL = """
import sys, pcbnew
board = pcbnew.LoadBoard(sys.argv[1])
pcbnew.ZONE_FILLER(board).Fill(board.Zones())
pcbnew.SaveBoard(sys.argv[2], board)
"""

_DSN = """
import sys, pcbnew
board = pcbnew.LoadBoard(sys.argv[1])
if not pcbnew.ExportSpecctraDSN(board, sys.argv[2]):
    sys.exit("export failed")
"""


def run_pcbnew(script: str, workdir: Path, args: list[str], cli: str | None = None) -> subprocess.CompletedProcess:
    """Run ``script`` with KiCad's Python in ``workdir`` (mounted as the
    working directory), with ``args``."""
    cli = cli or find_kicad_cli()
    if cli is None:
        raise RuntimeError("KiCad not found (set KIGEN_KICAD_CLI)")
    (workdir / "kigen_pcbnew.py").write_text(script, encoding="utf-8")
    if cli.startswith("docker:"):
        command = ["docker", "run", "--rm", "-u", "root", "-v", f"{workdir.resolve()}:/w", "-w", "/w",
                   "--entrypoint", "python3", cli.removeprefix("docker:"), "kigen_pcbnew.py", *args]
    else:
        python = os.environ.get("KIGEN_KICAD_PYTHON")
        if not python:
            raise RuntimeError("set KIGEN_KICAD_PYTHON to a Python that can import pcbnew")
        command = [python, "kigen_pcbnew.py", *args]
    result = subprocess.run(command, cwd=workdir, capture_output=True, text=True, check=False)
    if result.returncode:
        raise RuntimeError(f"pcbnew script failed:\n{result.stdout}\n{result.stderr}")
    return result


def _in_copy(board: Path, script: str, out_name: str, cli: str | None) -> bytes:
    board = Path(board).resolve()
    with tempfile.TemporaryDirectory() as temp:
        workdir = Path(temp) / "work"
        shutil.copytree(board.parent, workdir, ignore=shutil.ignore_patterns("*-backups", ".git"))
        run_pcbnew(script, workdir, [board.name, out_name], cli)
        return (workdir / out_name).read_bytes()


def fill_zones(board: Path, output: Path, cli: str | None = None) -> Path:
    """KiCad's zone filler on ``board`` (as pcbnew's "Fill All Zones"),
    the filled board written to ``output``."""
    Path(output).write_bytes(_in_copy(board, _FILL, "kigen-filled.kicad_pcb", cli))
    return Path(output)


def export_dsn(board: Path, output: Path, cli: str | None = None) -> Path:
    """The board as a Specctra design (pcbnew's "Export Specctra DSN"), for
    an autorouter."""
    Path(output).write_bytes(_in_copy(board, _DSN, "kigen-export.dsn", cli))
    return Path(output)
