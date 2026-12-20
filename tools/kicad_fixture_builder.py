"""Tiny writer for hand-built KiCad 9 schematic fixtures.

This is *test tooling*, not part of the KiGen library.  It produces
deliberately small ``.kicad_sch`` files whose library symbols are copied
verbatim from a real KiCad symbol library, so that ``kicad-cli`` can load
them and export a reference ("golden") netlist.  Those golden netlists are
the ground truth the connectivity tests compare against.

UUIDs are derived deterministically from a seed, so regenerating a fixture
produces byte-identical output.
"""

from __future__ import annotations

import re
import uuid as uuid_module
from dataclasses import dataclass, field
from pathlib import Path

KICAD_SCH_VERSION = "20250114"


def _fmt(value: float) -> str:
    text = f"{value:.4f}".rstrip("0").rstrip(".")
    return "0" if text in {"-0", ""} else text


def _q(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{escaped}"'


def extract_library_symbol(library_file: Path, name: str) -> str:
    """Return the ``(symbol "name" ...)`` block from a ``.kicad_sym`` file.

    Raises if the symbol uses ``extends`` (KiCad flattens derived symbols
    when caching them in a schematic; pick the base symbol instead).
    """
    text = library_file.read_text(encoding="utf-8")
    match = re.search(r'^\t\(symbol "' + re.escape(name) + r'"\s*$', text, re.MULTILINE)

    if match is None:
        raise KeyError(f"{name} not found in {library_file}")

    start = match.start() + 1  # skip the leading tab
    depth = 0
    in_string = False
    escaped = False

    for index in range(start, len(text)):
        char = text[index]

        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue

        if char == '"':
            in_string = True
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1

            if depth == 0:
                block = text[start:index + 1]

                if "(extends " in block:
                    raise ValueError(f"{name} is a derived symbol; use its base symbol")

                return block

    raise ValueError(f"Unbalanced symbol block for {name}")


@dataclass
class _Sheet:
    name: str
    file_name: str
    x: float
    y: float
    width: float
    height: float
    pins: list[tuple[str, str, float, float, int]]
    uuid: str
    page: str


@dataclass
class SchematicBuilder:
    """Accumulates items and renders one ``.kicad_sch`` file."""

    seed: str
    project: str = "fixture"
    symbols_dir: Path | None = None
    # Path of sheet UUIDs from the root to this sheet ("" for the root).
    instance_paths: list[str] = field(default_factory=list)
    _items: list[str] = field(default_factory=list)
    _lib_symbols: dict[str, str] = field(default_factory=dict)
    _sheets: list[_Sheet] = field(default_factory=list)
    _counter: int = 0

    def __post_init__(self) -> None:
        self.file_uuid = self.new_uuid()

        if not self.instance_paths:
            # Root sheet: symbol instances live under "/<root uuid>".
            self.instance_paths = [f"/{self.file_uuid}"]

    # -- helpers -----------------------------------------------------------

    def new_uuid(self) -> str:
        self._counter += 1
        return str(uuid_module.uuid5(uuid_module.NAMESPACE_URL, f"{self.seed}/{self._counter}"))

    def add_library_symbol(self, lib_id: str, block: str | None = None) -> None:
        if lib_id in self._lib_symbols:
            return

        if block is None:
            if self.symbols_dir is None:
                raise ValueError("symbols_dir is required to copy library symbols")

            library, name = lib_id.split(":", 1)
            block = extract_library_symbol(self.symbols_dir / f"{library}.kicad_sym", name)
            # The schematic cache stores the symbol under its full lib_id;
            # sub-unit names ("R_1_1") keep the bare symbol name.
            block = block.replace(f'(symbol "{name}"', f'(symbol "{lib_id}"', 1)

        self._lib_symbols[lib_id] = block

    # -- items -------------------------------------------------------------

    def wire(self, x1: float, y1: float, x2: float, y2: float) -> None:
        self._items.append(
            f"(wire (pts (xy {_fmt(x1)} {_fmt(y1)}) (xy {_fmt(x2)} {_fmt(y2)})) "
            f"(stroke (width 0) (type default)) (uuid {_q(self.new_uuid())}))"
        )

    def bus(self, x1: float, y1: float, x2: float, y2: float) -> None:
        self._items.append(
            f"(bus (pts (xy {_fmt(x1)} {_fmt(y1)}) (xy {_fmt(x2)} {_fmt(y2)})) "
            f"(stroke (width 0) (type default)) (uuid {_q(self.new_uuid())}))"
        )

    def bus_entry(self, x: float, y: float, dx: float, dy: float) -> None:
        self._items.append(
            f"(bus_entry (at {_fmt(x)} {_fmt(y)}) (size {_fmt(dx)} {_fmt(dy)}) "
            f"(stroke (width 0) (type default)) (uuid {_q(self.new_uuid())}))"
        )

    def junction(self, x: float, y: float) -> None:
        self._items.append(
            f"(junction (at {_fmt(x)} {_fmt(y)}) (diameter 0) (color 0 0 0 0) "
            f"(uuid {_q(self.new_uuid())}))"
        )

    def no_connect(self, x: float, y: float) -> None:
        self._items.append(f"(no_connect (at {_fmt(x)} {_fmt(y)}) (uuid {_q(self.new_uuid())}))")

    def _label(self, kind: str, text: str, x: float, y: float, rotation: int, shape: str | None) -> None:
        shape_text = f" (shape {shape})" if shape else ""
        self._items.append(
            f"({kind} {_q(text)}{shape_text} (at {_fmt(x)} {_fmt(y)} {rotation}) "
            f"(effects (font (size 1.27 1.27)) (justify left bottom)) (uuid {_q(self.new_uuid())}))"
        )

    def label(self, text: str, x: float, y: float, rotation: int = 0) -> None:
        self._label("label", text, x, y, rotation, None)

    def global_label(self, text: str, x: float, y: float, rotation: int = 0, shape: str = "bidirectional") -> None:
        self._label("global_label", text, x, y, rotation, shape)

    def hierarchical_label(self, text: str, x: float, y: float, rotation: int = 0, shape: str = "bidirectional") -> None:
        self._label("hierarchical_label", text, x, y, rotation, shape)

    def symbol(
        self,
        lib_id: str,
        reference: str,
        value: str,
        x: float,
        y: float,
        rotation: int = 0,
        mirror: str | None = None,
        unit: int = 1,
        body_style: int | None = None,
        pins: tuple[str, ...] = (),
        on_board: bool = True,
        references: list[str] | None = None,
        dnp: bool = False,
        alternates: dict[str, str] | None = None,
    ) -> None:
        """Place a symbol.  ``references`` gives one reference per sheet
        instance when this builder is used for a multiply-instantiated sheet;
        ``alternates`` selects alternate pin functions (pin number -> name)."""
        self.add_library_symbol(lib_id)
        mirror_text = f" (mirror {mirror})" if mirror else ""
        style_text = f" (convert {body_style})" if body_style else ""
        refs = references or [reference] * len(self.instance_paths)
        alternates = alternates or {}
        pin_numbers = list(pins) + [number for number in alternates if number not in pins]
        pin_text = " ".join(
            f"(pin {_q(number)}"
            + (f" (alternate {_q(alternates[number])})" if number in alternates else "")
            + f" (uuid {_q(self.new_uuid())}))"
            for number in pin_numbers
        )
        instance_text = " ".join(
            f"(path {_q(path)} (reference {_q(ref)}) (unit {unit}))"
            for path, ref in zip(self.instance_paths, refs)
        )
        hidden = " (hide yes)" if reference.startswith("#") else ""
        self._items.append(
            f"(symbol (lib_id {_q(lib_id)}) (at {_fmt(x)} {_fmt(y)} {rotation}){mirror_text} "
            f"(unit {unit}){style_text} (exclude_from_sim no) (in_bom yes) "
            f"(on_board {'yes' if on_board else 'no'}) (dnp {'yes' if dnp else 'no'}) (uuid {_q(self.new_uuid())}) "
            f"(property \"Reference\" {_q(reference)} (at {_fmt(x)} {_fmt(y)} 0) "
            f"(effects (font (size 1.27 1.27)){hidden})) "
            f"(property \"Value\" {_q(value)} (at {_fmt(x)} {_fmt(y)} 0) "
            f"(effects (font (size 1.27 1.27)))) "
            f"(property \"Footprint\" \"\" (at {_fmt(x)} {_fmt(y)} 0) "
            f"(effects (font (size 1.27 1.27)) (hide yes))) "
            f"(property \"Datasheet\" \"\" (at {_fmt(x)} {_fmt(y)} 0) "
            f"(effects (font (size 1.27 1.27)) (hide yes))) "
            f"{pin_text} (instances (project {_q(self.project)} {instance_text})))"
        )

    def power(self, name: str, reference: str, x: float, y: float, rotation: int = 0, value: str | None = None) -> None:
        self.symbol(f"power:{name}", reference, value or name, x, y, rotation)

    def sheet(
        self,
        name: str,
        file_name: str,
        x: float,
        y: float,
        width: float,
        height: float,
        pins: list[tuple[str, str, float, float, int]] | None = None,
        page: str = "2",
    ) -> str:
        """Add a hierarchical sheet; returns its UUID.  Pins are
        ``(name, shape, x, y, rotation)`` and must lie on the border."""
        sheet = _Sheet(name, file_name, x, y, width, height, pins or [], self.new_uuid(), page)
        self._sheets.append(sheet)
        return sheet.uuid

    # -- rendering ---------------------------------------------------------

    def render(self, root: bool = True) -> str:
        lines = [
            "(kicad_sch",
            f"\t(version {KICAD_SCH_VERSION})",
            '\t(generator "eeschema")',
            '\t(generator_version "9.0")',
            f"\t(uuid {_q(self.file_uuid)})",
            '\t(paper "A4")',
            "\t(lib_symbols",
        ]

        for block in self._lib_symbols.values():
            lines.append("\t\t" + block.replace("\n", "\n\t"))

        lines.append("\t)")

        for item in self._items:
            lines.append("\t" + item)

        for sheet in self._sheets:
            pin_text = " ".join(
                f"(pin {_q(pin_name)} {shape} (at {_fmt(px)} {_fmt(py)} {rotation}) "
                f"(uuid {_q(self.new_uuid())}) (effects (font (size 1.27 1.27)) (justify left)))"
                for pin_name, shape, px, py, rotation in sheet.pins
            )
            instance_text = " ".join(
                f"(path {_q(path)} (page {_q(sheet.page)}))" for path in self.instance_paths
            )
            lines.append(
                f"\t(sheet (at {_fmt(sheet.x)} {_fmt(sheet.y)}) (size {_fmt(sheet.width)} {_fmt(sheet.height)}) "
                f"(exclude_from_sim no) (in_bom yes) (on_board yes) (dnp no) "
                f"(stroke (width 0.1524) (type solid)) (fill (color 0 0 0 0.0000)) "
                f"(uuid {_q(sheet.uuid)}) "
                f"(property \"Sheetname\" {_q(sheet.name)} (at {_fmt(sheet.x)} {_fmt(sheet.y - 0.7)} 0) "
                f"(effects (font (size 1.27 1.27)) (justify left bottom))) "
                f"(property \"Sheetfile\" {_q(sheet.file_name)} (at {_fmt(sheet.x)} {_fmt(sheet.y + sheet.height + 0.6)} 0) "
                f"(effects (font (size 1.27 1.27)) (justify left top))) "
                f"{pin_text} (instances (project {_q(self.project)} {instance_text})))"
            )

        if root:
            lines.append('\t(sheet_instances (path "/" (page "1")))')

        lines.append("\t(embedded_fonts no)")
        lines.append(")")
        return "\n".join(lines) + "\n"

    def write(self, path: Path, root: bool = True) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.render(root=root), encoding="utf-8")
        return path
