from dataclasses import dataclass, field, replace
from pathlib import Path

from kigen.hierarchical_labels import HierarchicalLabel
from kigen.library import LibrarySymbol
from kigen.sexpr import Atom, ListNode, SExprParser
from kigen.symbols import PlacedSymbol


@dataclass
class KiCadSchematic:
    """One ``.kicad_sch`` file (one sheet).

    For a design with sub-sheets use :class:`kigen.hierarchy.SchematicHierarchy`,
    which loads every sheet file and instance.
    """

    source_path: Path | None = None
    version: str | None = None
    generator: str | None = None
    root: ListNode | None = None
    _library_cache: dict[str, LibrarySymbol] | None = field(default=None, repr=False, compare=False)
    _library_cache_key: object = field(default=None, repr=False, compare=False)
    _library_quick_key: object = field(default=None, repr=False, compare=False)
    _library_node: object = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.source_path is not None:
            self.source_path = Path(self.source_path)
            self._load_from_path(self.source_path)

    @classmethod
    def load(cls, path: str | Path) -> "KiCadSchematic":
        return cls(source_path=Path(path))

    @classmethod
    def from_text(cls, text: str, source_path: Path | None = None) -> "KiCadSchematic":
        schematic = cls()
        schematic._load_from_text(text)
        schematic.source_path = source_path
        return schematic

    @property
    def uuid(self) -> str | None:
        return self._find_atom_value("uuid")

    # -- library symbols ---------------------------------------------------

    def _library_symbols_by_name(self) -> dict[str, LibrarySymbol]:
        # Cheap staleness check: tests and editors may append to the tree.
        root_items = self.root.items if self.root is not None else []
        cached_node = self._library_node
        quick_key = (id(self.root), len(root_items), len(cached_node.items) if cached_node is not None else -1)

        if self._library_cache is not None and self._library_quick_key == quick_key:
            return self._library_cache

        lib_symbols = self.get_section("lib_symbols")
        key = id(lib_symbols) if lib_symbols is None else (id(lib_symbols), len(lib_symbols.items))

        self._library_node = lib_symbols
        quick_key = (id(self.root), len(root_items), len(lib_symbols.items) if lib_symbols is not None else -1)

        if self._library_cache is not None and self._library_cache_key == key:
            self._library_quick_key = quick_key
            return self._library_cache

        symbols: dict[str, LibrarySymbol] = {}

        if lib_symbols is not None:
            for item in lib_symbols.items[1:]:
                if isinstance(item, ListNode):
                    symbol = LibrarySymbol.from_sexpr(item)
                    symbols[symbol.name] = symbol

        # Schematic caches are normally flattened, but resolve "extends"
        # defensively: a derived symbol inherits its parent's pins/power flag.
        for name, symbol in list(symbols.items()):
            if symbol.extends and not symbol.pins:
                library = name.split(":", 1)[0] + ":" if ":" in name else ""
                parent = symbols.get(library + symbol.extends) or symbols.get(symbol.extends)

                if parent is not None:
                    symbols[name] = replace(
                        symbol,
                        pins=list(parent.pins),
                        is_power=symbol.is_power or parent.is_power,
                        power_scope=symbol.power_scope or parent.power_scope,
                        unit_count=parent.unit_count,
                    )

        self._library_cache = symbols
        self._library_cache_key = key
        self._library_quick_key = quick_key
        return symbols

    def library_symbols(self) -> list[LibrarySymbol]:
        return list(self._library_symbols_by_name().values())

    def get_library_symbol(
        self,
        lib_id: str,
    ) -> LibrarySymbol | None:
        return self._library_symbols_by_name().get(lib_id)

    def hierarchical_labels(self) -> list[HierarchicalLabel]:
        from kigen.hierarchical_labels import parse_hierarchical_labels

        return parse_hierarchical_labels(self)

    # -- loading -----------------------------------------------------------

    def _load_from_path(self, path: Path) -> None:
        self._load_from_text(path.read_text(encoding="utf-8-sig"))

    def _load_from_text(self, text: str) -> None:
        root = SExprParser(text).parse()

        if not isinstance(root, ListNode):
            raise ValueError("KiCad schematic root must be a list")

        if not root.items:
            raise ValueError("KiCad schematic is empty")

        first = root.items[0]

        if not isinstance(first, Atom) or first.value != "kicad_sch":
            raise ValueError("File is not a KiCad schematic")

        self.root = root
        self.version = self._find_atom_value("version")
        self.generator = self._find_atom_value("generator")

    # -- generic section access -------------------------------------------

    def starts_with_kicad_sch(self) -> bool:
        if self.root is None or not self.root.items:
            return False

        first = self.root.items[0]

        return isinstance(first, Atom) and first.value == "kicad_sch"

    def size(self) -> int:
        if self.root is None:
            return 0

        return len(self.root.items)

    def top_level_sections(self) -> list[str]:
        if self.root is None:
            return []

        sections: list[str] = []

        for item in self.root.items[1:]:
            if not isinstance(item, ListNode):
                continue

            if not item.items:
                continue

            first = item.items[0]

            if isinstance(first, Atom):
                sections.append(first.value)

        return sections

    def has_section(self, name: str) -> bool:
        return name in self.top_level_sections()

    def get_section(self, name: str) -> ListNode | None:
        sections = self.get_sections(name)

        if not sections:
            return None

        return sections[0]

    def get_sections(self, name: str) -> list[ListNode]:
        if self.root is None:
            return []

        matches: list[ListNode] = []

        for item in self.root.items[1:]:
            if not isinstance(item, ListNode):
                continue

            if not item.items:
                continue

            first = item.items[0]

            if isinstance(first, Atom) and first.value == name:
                matches.append(item)

        return matches

    def placed_symbols(self) -> list[PlacedSymbol]:
        return [
            PlacedSymbol.from_sexpr(section)
            for section in self.get_sections("symbol")
        ]

    def _find_atom_value(self, name: str) -> str | None:
        section = self.get_section(name)

        if section is None:
            return None

        if len(section.items) < 2:
            return None

        value = section.items[1]

        if isinstance(value, Atom):
            return value.value

        return None


# Short alias for convenience.
Schematic = KiCadSchematic
