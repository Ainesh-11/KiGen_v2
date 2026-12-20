"""Load a complete (possibly hierarchical) KiCad schematic design.

KiCad designs are a tree of *sheet instances*.  A sheet file may be
instantiated several times (e.g. four identical ESC phases); each instance
has its own nets and its own reference designators, stored per instance
path in every symbol's ``(instances ...)`` block.

The instance path is KiCad's KIID path: ``/<root uuid>`` for the root sheet
and ``/<root uuid>/<sheet uuid>/...`` for sub-sheets.  The human readable
path used in net names is ``/`` for the root and ``/<Sheetname>/...`` below.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from kigen.schematic import KiCadSchematic
from kigen.sheets import Sheet, parse_sheets


@dataclass
class SheetInstance:
    schematic: KiCadSchematic
    kiid_path: str
    sheet_uuids: tuple[str, ...] = ()
    names: tuple[str, ...] = ()
    sheet: Sheet | None = None
    parent: "SheetInstance | None" = None
    page: str | None = None
    on_board: bool = True
    children: list["SheetInstance"] = field(default_factory=list)

    @property
    def human_path(self) -> str:
        """``/`` for the root sheet, ``/Name/Sub/`` below it."""
        if not self.names:
            return "/"

        return "/" + "/".join(self.names) + "/"

    @property
    def depth(self) -> int:
        """Number of sheets in the path, root included (``SCH_SHEET_PATH::size``)."""
        return len(self.sheet_uuids) + 1

    @property
    def is_root(self) -> bool:
        return self.parent is None

    def __hash__(self) -> int:
        return hash(self.kiid_path)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, SheetInstance) and other.kiid_path == self.kiid_path


@dataclass
class HierarchyIssue:
    code: str
    message: str
    sheet: str | None = None


@dataclass
class SchematicHierarchy:
    root: KiCadSchematic
    instances: list[SheetInstance]
    issues: list[HierarchyIssue] = field(default_factory=list)

    @property
    def root_instance(self) -> SheetInstance:
        return self.instances[0]

    def kicad_order(self) -> list[SheetInstance]:
        """The instances in KiCad's sheet-list order
        (``SCHEMATIC::BuildSheetListSortedByPageNumbers``): a depth-first walk
        that visits sibling sheets by position (x, then y, then UUID), then a
        stable sort by page number, numbers before other text."""
        walked: list[SheetInstance] = []

        def walk(instance: SheetInstance) -> None:
            walked.append(instance)
            children = sorted(
                instance.children,
                key=lambda child: (
                    child.sheet.x if child.sheet is not None else 0.0,
                    child.sheet.y if child.sheet is not None else 0.0,
                    (child.sheet.uuid or "") if child.sheet is not None else "",
                ),
            )

            for child in children:
                walk(child)

        walk(self.root_instance)

        def page_key(instance: SheetInstance):
            page = instance.page if instance.parent is not None else (instance.page or "1")
            page = page or ""

            try:
                return (0, int(page), "")
            except ValueError:
                return (1, 0, page)

        return sorted(walked, key=page_key)

    @classmethod
    def load(cls, path: str | Path) -> "SchematicHierarchy":
        root = KiCadSchematic.load(path)
        return cls.from_root(root)

    @classmethod
    def from_root(cls, root: KiCadSchematic, load_subsheets: bool = True) -> "SchematicHierarchy":
        """Build the instance tree starting at ``root``.

        Sub-sheet files are resolved relative to the directory of the file
        that references them (as KiCad does).  Each file is parsed once and
        shared by all of its instances.
        """
        cache: dict[Path, KiCadSchematic] = {}

        if root.source_path is not None:
            cache[Path(root.source_path).resolve()] = root

        root_uuid = root.uuid or "00000000-0000-0000-0000-000000000000"
        root_instance = SheetInstance(schematic=root, kiid_path=f"/{root_uuid}")
        hierarchy = cls(root=root, instances=[])

        def walk(instance: SheetInstance, stack: tuple[Path, ...]) -> None:
            hierarchy.instances.append(instance)

            if not load_subsheets:
                return

            for sheet in parse_sheets(instance.schematic):
                child_schematic = None
                base = (
                    Path(instance.schematic.source_path).resolve().parent
                    if instance.schematic.source_path is not None
                    else None
                )
                file_name = sheet.file_name.replace("\\", "/")
                child_path = (base / file_name).resolve() if base is not None else Path(file_name)

                if child_path in stack:
                    hierarchy.issues.append(
                        HierarchyIssue(
                            "recursive_sheet",
                            f"Sheet {sheet.name!r} recursively includes {sheet.file_name}",
                            instance.human_path,
                        )
                    )
                    continue

                if child_path in cache:
                    child_schematic = cache[child_path]
                elif child_path.exists():
                    child_schematic = KiCadSchematic.load(child_path)
                    cache[child_path] = child_schematic
                else:
                    hierarchy.issues.append(
                        HierarchyIssue(
                            "missing_sheet_file",
                            f"Sheet {sheet.name!r} references missing file {sheet.file_name}",
                            instance.human_path,
                        )
                    )
                    continue

                sheet_uuid = sheet.uuid or ""
                child = SheetInstance(
                    schematic=child_schematic,
                    kiid_path=f"{instance.kiid_path}/{sheet_uuid}",
                    sheet_uuids=instance.sheet_uuids + (sheet_uuid,),
                    names=instance.names + (sheet.name,),
                    sheet=sheet,
                    parent=instance,
                    page=sheet.pages.get(instance.kiid_path),
                    on_board=instance.on_board and sheet.on_board,
                )
                instance.children.append(child)
                walk(child, stack + (child_path,))

        root_path = Path(root.source_path).resolve() if root.source_path is not None else Path("<root>")
        walk(root_instance, (root_path,))
        return hierarchy
