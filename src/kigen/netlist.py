"""KiCad netlists: read the ``.net`` files KiCad exports, produce the same
net/node view from KiGen's connectivity, and compare the two.

``kicad-cli sch export netlist --format kicadsexpr`` is the ground truth
KiGen is validated against.  The rules reproduced here come from KiCad 9's
``NETLIST_EXPORTER_XML::makeListOfNets``:

* symbols with a ``#`` reference (power symbols, flags) are not nodes;
* symbols and sheets excluded from the board are not nodes;
* a node is ``(ref, shown pin number)``; duplicates are removed;
* ``pinfunction`` is the pin's shown name (omitted when empty);
* ``pintype`` gets ``+no_connect`` when the net has a no-connect marker and
  only one node, or all its pins are stacked on one spot of one symbol;
* a net with no nodes left is not written.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from kigen.sexpr import Atom, ListNode, parse


@dataclass(frozen=True)
class NetlistNode:
    ref: str
    pin: str
    pinfunction: str | None = None
    pintype: str | None = None


@dataclass
class NetlistNet:
    name: str
    nodes: list[NetlistNode] = field(default_factory=list)
    code: int | None = None
    net_class: str | None = None

    @property
    def pins(self) -> set[tuple[str, str]]:
        return {(node.ref, node.pin) for node in self.nodes}


@dataclass
class NetlistComponent:
    ref: str
    value: str | None = None
    footprint: str | None = None
    lib: str | None = None
    part: str | None = None
    sheet_path: str | None = None
    # For the board: the symbol's UUID path ("/sheet-uuid/.../symbol-uuid"),
    # and the sheet it is on (KiCad's Sheetname / Sheetfile properties).
    uuid_path: str | None = None
    sheet_name: str | None = None
    sheet_file: str | None = None
    datasheet: str | None = None
    description: str | None = None
    fields: dict[str, str] = field(default_factory=dict)
    in_bom: bool = True
    dnp: bool = False


@dataclass
class Netlist:
    nets: list[NetlistNet]
    components: list[NetlistComponent] = field(default_factory=list)
    source: str | None = None
    tool: str | None = None

    def net(self, name: str) -> NetlistNet | None:
        for net in self.nets:
            if net.name == name:
                return net

        return None

    def by_name(self) -> dict[str, NetlistNet]:
        return {net.name: net for net in self.nets}

    def net_of(self, ref: str, pin: str) -> NetlistNet | None:
        for net in self.nets:
            if (ref, pin) in net.pins:
                return net

        return None


# ---------------------------------------------------------------------------
# Reading KiCad .net files
# ---------------------------------------------------------------------------


def _head(node) -> str | None:
    if isinstance(node, ListNode) and node.items and isinstance(node.items[0], Atom):
        return node.items[0].value

    return None


def _children(node: ListNode, name: str) -> list[ListNode]:
    return [child for child in node.items[1:] if _head(child) == name]


def _child(node: ListNode, name: str) -> ListNode | None:
    found = _children(node, name)
    return found[0] if found else None


def _text(node: ListNode | None, name: str) -> str | None:
    if node is None:
        return None

    child = _child(node, name)

    if child is None or len(child.items) < 2 or not isinstance(child.items[1], Atom):
        return None

    return child.items[1].value


def _fields(comp: ListNode) -> dict[str, str]:
    """``(fields (field (name "N") "value") ...)``: user fields such as MPN."""
    found: dict[str, str] = {}
    block = _child(comp, "fields")

    for item in _children(block, "field") if block is not None else []:
        name = _text(item, "name")
        values = [part.value for part in item.items[1:] if isinstance(part, Atom)]
        if name:
            found[name] = values[-1] if values else ""

    return found


def parse_netlist(source: str | Path) -> Netlist:
    """Parse a KiCad s-expression netlist (``(export (version "E") ...)``).

    ``source`` is a path or the netlist text itself.
    """
    if isinstance(source, Path) or (isinstance(source, str) and not source.lstrip().startswith("(")):
        text = Path(source).read_text(encoding="utf-8")
    else:
        text = source

    root = parse(text)

    if _head(root) != "export":
        raise ValueError("Not a KiCad s-expression netlist (expected '(export ...)')")

    design = _child(root, "design")
    netlist = Netlist(nets=[], source=_text(design, "source"), tool=_text(design, "tool"))
    components = _child(root, "components")

    if components is not None:
        for comp in _children(components, "comp"):
            libsource = _child(comp, "libsource")
            sheetpath = _child(comp, "sheetpath")
            properties = {
                _text(prop, "name"): _text(prop, "value")
                for prop in _children(comp, "property")
            }
            netlist.components.append(
                NetlistComponent(
                    ref=_text(comp, "ref") or "",
                    value=_text(comp, "value"),
                    footprint=_text(comp, "footprint"),
                    lib=_text(libsource, "lib"),
                    part=_text(libsource, "part"),
                    sheet_path=_text(sheetpath, "names"),
                    uuid_path=(_text(sheetpath, "tstamps") or "/") + (_text(comp, "tstamps") or ""),
                    sheet_name=properties.get("Sheetname"),
                    sheet_file=properties.get("Sheetfile"),
                    datasheet=_text(comp, "datasheet"),
                    description=_text(comp, "description"),
                    fields=_fields(comp),
                    in_bom="exclude_from_bom" not in properties,
                    dnp="dnp" in properties,
                )
            )

    nets = _child(root, "nets")

    if nets is not None:
        for net in _children(nets, "net"):
            code = _text(net, "code")
            entry = NetlistNet(
                name=_text(net, "name") or "",
                code=int(code) if code and code.isdigit() else None,
                net_class=_text(net, "class"),
            )

            for node in _children(net, "node"):
                entry.nodes.append(
                    NetlistNode(
                        ref=_text(node, "ref") or "",
                        pin=_text(node, "pin") or "",
                        pinfunction=_text(node, "pinfunction"),
                        pintype=_text(node, "pintype"),
                    )
                )

            netlist.nets.append(entry)

    return netlist


# ---------------------------------------------------------------------------
# KiGen -> netlist view
# ---------------------------------------------------------------------------


def netlist_from_connectivity(result) -> Netlist:
    """The netlist KiCad would export for a
    :class:`kigen.connectivity.ConnectivityResult`."""
    nets: list[NetlistNet] = []

    for net in result.nets:
        pins = [pin for pin in net.pins if pin.on_board]
        pins.sort(key=lambda pin: (pin.reference or "", pin.shown_number))
        unique = []
        seen: set[tuple[str, str]] = set()

        for pin in pins:
            key = (pin.reference or "", pin.shown_number)

            if key not in seen:
                seen.add(key)
                unique.append(pin)

        stacked = True

        if len(unique) > 1:
            first = unique[0]
            stacked = all(
                pin.symbol is first.symbol
                and pin.sheet == first.sheet
                and pin.position == first.position
                and pin.library_pin.name == first.library_pin.name
                for pin in unique[1:]
            )

        entry = NetlistNet(name=net.name, code=net.code)

        for pin in unique:
            if not pin.in_netlist:
                continue

            pintype = pin.electrical_type

            if net.has_no_connect and (len(unique) == 1 or stacked):
                pintype += "+no_connect"

            entry.nodes.append(
                NetlistNode(
                    ref=pin.reference or "",
                    pin=pin.shown_number,
                    pinfunction=pin.shown_name or None,
                    pintype=pintype,
                )
            )

        if entry.nodes:
            nets.append(entry)

    netlist = Netlist(nets=nets, tool="KiGen")
    netlist.components = components_from_hierarchy(result.hierarchy)
    return netlist


def components_from_hierarchy(hierarchy) -> list[NetlistComponent]:
    """The ``(components ...)`` of KiCad's netlist: one entry per reference,
    in sheet order, with the UUID path a board footprint links to.

    As in ``NETLIST_EXPORTER_BASE``: ``#`` references and symbols or sheets
    excluded from the board are left out, and the units of one reference
    give one component (the first unit found)."""
    components: list[NetlistComponent] = []
    seen: set[str] = set()
    root_file = None

    for instance in hierarchy.kicad_order():
        if instance.is_root:
            source = getattr(instance.schematic, "source_path", None)
            root_file = Path(source).name if source else None
        if not instance.on_board:
            continue

        sheet_file = instance.sheet.file_name if instance.sheet is not None else root_file
        prefix = "/" + "".join(f"{uuid}/" for uuid in instance.sheet_uuids)

        for symbol in instance.schematic.placed_symbols():
            reference = symbol.reference_for(instance.kiid_path) or ""

            if not symbol.on_board or reference.startswith("#") or reference in seen:
                continue

            seen.add(reference)
            properties = dict(symbol.properties)
            library = symbol.resolve_library_symbol(instance.schematic)
            lib, _, part = (symbol.lib_id or "").partition(":")
            components.append(
                NetlistComponent(
                    ref=reference,
                    value=properties.get("Value", symbol.value),
                    footprint=properties.get("Footprint") or None,
                    lib=lib or None,
                    part=part or None,
                    sheet_path=instance.human_path,
                    uuid_path=prefix + (symbol.uuid or ""),
                    sheet_name=instance.names[-1] if instance.names else "",
                    sheet_file=sheet_file,
                    datasheet=properties.get("Datasheet"),
                    description=properties.get("Description") or (getattr(library, "description", None) if library else None),
                    fields={name: value for name, value in properties.items()
                            if name not in ("Reference", "Value") and not name.startswith("ki_")},
                    in_bom=symbol.in_bom and getattr(instance.sheet, "in_bom", True) is not False,
                    dnp=symbol.dnp or bool(getattr(instance.sheet, "dnp", False)),
                )
            )

    return components


# ---------------------------------------------------------------------------
# Comparison
# ---------------------------------------------------------------------------


@dataclass
class NetlistDifference:
    kind: str  # missing_net | extra_net | nodes | pin_attribute
    net: str
    detail: str

    def __str__(self) -> str:
        return f"{self.kind} {self.net!r}: {self.detail}"


@dataclass
class NetlistComparison:
    differences: list[NetlistDifference]
    expected_nets: int
    actual_nets: int

    @property
    def ok(self) -> bool:
        return not self.differences

    def summary(self, limit: int = 20) -> str:
        if self.ok:
            return f"identical ({self.expected_nets} nets)"

        lines = [
            f"{len(self.differences)} difference(s) "
            f"(expected {self.expected_nets} nets, got {self.actual_nets})"
        ]
        lines.extend(f"  {difference}" for difference in self.differences[:limit])

        if len(self.differences) > limit:
            lines.append(f"  ... {len(self.differences) - limit} more")

        return "\n".join(lines)


def compare_netlists(
    expected: Netlist,
    actual: Netlist,
    *,
    check_pin_attributes: bool = True,
) -> NetlistComparison:
    """Compare two netlists net by net (names, node sets, and optionally each
    node's ``pinfunction``/``pintype``).  Order and net codes are ignored."""
    differences: list[NetlistDifference] = []
    expected_by_name = expected.by_name()
    actual_by_name = actual.by_name()
    actual_by_pin = {pin: net for net in actual.nets for pin in net.pins}

    for name, net in expected_by_name.items():
        other = actual_by_name.get(name)

        if other is None:
            guesses = sorted({actual_by_pin[pin].name for pin in net.pins if pin in actual_by_pin})
            differences.append(
                NetlistDifference(
                    "missing_net",
                    name,
                    f"{sorted(net.pins)}; KiGen has these pins in {guesses}",
                )
            )
            continue

        if net.pins != other.pins:
            differences.append(
                NetlistDifference(
                    "nodes",
                    name,
                    f"missing {sorted(net.pins - other.pins)}, extra {sorted(other.pins - net.pins)}",
                )
            )

        if check_pin_attributes:
            other_nodes = {(node.ref, node.pin): node for node in other.nodes}

            for node in net.nodes:
                mine = other_nodes.get((node.ref, node.pin))

                if mine is None:
                    continue

                if (mine.pinfunction, mine.pintype) != (node.pinfunction, node.pintype):
                    differences.append(
                        NetlistDifference(
                            "pin_attribute",
                            name,
                            f"{node.ref}.{node.pin}: expected "
                            f"({node.pinfunction!r}, {node.pintype!r}), "
                            f"got ({mine.pinfunction!r}, {mine.pintype!r})",
                        )
                    )

    for name, net in actual_by_name.items():
        if name not in expected_by_name:
            differences.append(NetlistDifference("extra_net", name, str(sorted(net.pins))))

    return NetlistComparison(differences, len(expected.nets), len(actual.nets))


def compare_with_kicad(schematic_path: str | Path, netlist_path: str | Path, **kwargs) -> NetlistComparison:
    """Analyse ``schematic_path`` with KiGen and compare against a KiCad
    netlist exported from the same schematic."""
    from kigen.connectivity import analyze_connectivity

    result = analyze_connectivity(Path(schematic_path))
    return compare_netlists(parse_netlist(Path(netlist_path)), netlist_from_connectivity(result), **kwargs)
