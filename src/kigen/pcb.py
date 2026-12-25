"""Write KiCad 9 boards (``.kicad_pcb``) and their projects.

A board here is the schematic's netlist made physical: every component of
KiCad's own netlist export becomes its footprint, placed on the top or the
bottom side, each pad on the net of the pin with its number, and each
footprint linked to its symbol by the symbol's UUID path, so KiCad's
``pcb drc --schematic-parity`` can compare the two.  Nothing about the
nets is decided here: they come from the netlist.

Footprints come from ``.kicad_mod`` library files.  Placing one follows
KiCad 9's own rules, checked against pcbnew itself (see the tests):

* on the top side, geometry stays in footprint coordinates; pad and text
  angles are stored absolute (library angle plus the footprint's);
* on the bottom side the footprint is mirrored top-to-bottom as pcbnew's
  ``Flip`` does: ``y`` becomes ``-y``, F. layers become B. layers, pad
  angles become ``-angle``, text angles ``180 - angle`` and texts are
  mirrored, and the footprint's own angle is the negated top-side angle.

UUIDs are derived from the reference and the item's position in the
footprint, so writing the same board twice gives the same bytes.
"""

from __future__ import annotations

import json
import math
import uuid as uuidlib
from dataclasses import dataclass, field
from pathlib import Path

from kigen.netlist import Netlist, NetlistComponent
from kigen.sexpr import Atom, ListNode, dumps, parse

BOARD_VERSION = "20241229"
_NAMESPACE = uuidlib.UUID("6d1c3b9e-5a0f-4c41-9b7e-2f4a8c0d1e55")

# Items of a footprint whose "at" angle is a text angle.
_TEXTS = {"property", "fp_text", "fp_text_box"}
_POINTS = {"start", "end", "center", "mid", "xy", "offset", "at"}


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def fmt(value: float) -> str:
    """A length or angle as KiCad writes it: at most 6 decimals, no
    trailing zeros, no negative zero."""
    text = f"{round(value, 6):.6f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def _head(node) -> str | None:
    if isinstance(node, ListNode) and node.items and isinstance(node.items[0], Atom):
        return node.items[0].value
    return None


def _children(node: ListNode, name: str) -> list[ListNode]:
    return [item for item in node.items if _head(item) == name]


def _child(node: ListNode, name: str) -> ListNode | None:
    found = _children(node, name)
    return found[0] if found else None


def _list(*items) -> ListNode:
    return ListNode([item if isinstance(item, (Atom, ListNode)) else Atom(str(item)) for item in items])


def _q(text: str) -> Atom:
    return Atom(text, quoted=True)


def _n(value: float) -> Atom:
    return Atom(fmt(value))


def _uuid(*parts: object) -> str:
    return str(uuidlib.uuid5(_NAMESPACE, "/".join(str(part) for part in parts)))


def _norm360(angle: float) -> float:
    angle = math.fmod(angle, 360.0)
    return angle + 360.0 if angle < 0 else angle


def _norm180(angle: float) -> float:
    angle = _norm360(angle)
    return angle - 360.0 if angle > 180.0 else angle


def _flip_layer(name: str) -> str:
    if name.startswith("F."):
        return "B." + name[2:]
    if name.startswith("B."):
        return "F." + name[2:]
    return name


# ---------------------------------------------------------------------------
# Footprints
# ---------------------------------------------------------------------------


def load_footprint(lib_id: str, libraries: dict[str, Path]) -> ListNode:
    """Read ``Library:Name`` from ``libraries[Library]/Name.kicad_mod``."""
    nickname, _, name = lib_id.partition(":")

    if nickname not in libraries:
        raise KeyError(f"no footprint library {nickname!r} for {lib_id}")

    path = Path(libraries[nickname]) / f"{name}.kicad_mod"
    root = parse(path.read_text(encoding="utf-8"))

    if _head(root) != "footprint":
        raise ValueError(f"{path} is not a footprint")

    return root


def footprint_pads(footprint: ListNode) -> list[str]:
    """The pad numbers of a footprint, in file order (repeats kept)."""
    return [item.items[1].value for item in _children(footprint, "pad")]


@dataclass(frozen=True)
class PadNet:
    code: int
    name: str
    pinfunction: str | None = None
    pintype: str | None = None


@dataclass
class Placement:
    ref: str
    x: float
    y: float
    rotation: float = 0.0
    back: bool = False


def _transform_point(node: ListNode, back: bool) -> None:
    """Mirror a point list's y in place (start, end, at, xy ...)."""
    if back and len(node.items) >= 3:
        node.items[2] = _n(-float(node.items[2].value))


def _angle_of(at: ListNode) -> float:
    return float(at.items[3].value) if len(at.items) > 3 else 0.0


def _set_at(at: ListNode, angle: float, always: bool) -> None:
    del at.items[3:]
    if always or abs(angle) > 1e-9:
        at.items.append(_n(angle))


# KiCad 9 layer ids, which order a pad's layer list.
_LAYER_IDS = {"*.Cu": -1, "F&B.Cu": -1, "F.Cu": 0, "F.Mask": 1, "B.Cu": 2, "B.Mask": 3, "*.Mask": 1.5,
              "F.SilkS": 5, "B.SilkS": 7, "F.Adhes": 9, "B.Adhes": 11, "F.Paste": 13, "B.Paste": 15,
              "*.Paste": 14}


def _layer_rank(atom) -> float:
    value = atom.value if isinstance(atom, Atom) else ""
    if value.startswith("In") and value.endswith(".Cu"):
        return 2 + 2 * int(value[2:-3]) - 0.5 if value[2:-3].isdigit() else 50
    return _LAYER_IDS.get(value, 100)


def _walk(node: ListNode, back: bool, rotation: float, owner: str | None) -> None:
    """Transform one footprint item (and its children) in place."""
    head = _head(node)

    if back and head in ("fp_arc", "gr_arc"):
        start, end = _child(node, "start"), _child(node, "end")
        if start is not None and end is not None:
            i, j = node.items.index(start), node.items.index(end)
            start.items[0], end.items[0] = Atom("end"), Atom("start")
            node.items[i], node.items[j] = end, start

    for index, item in enumerate(node.items):
        if not isinstance(item, ListNode):
            continue

        sub = _head(item)

        if sub == "model":
            continue

        if sub in ("layer", "layers") and back:
            item.items[1:] = [
                Atom(_flip_layer(atom.value), quoted=atom.quoted) if isinstance(atom, Atom) else atom
                for atom in item.items[1:]
            ]
        if sub == "layers" and head == "pad":
            item.items[1:] = sorted(item.items[1:], key=_layer_rank)
        if sub in ("layer", "layers"):
            continue

        if sub == "at" and (head == "pad" or head in _TEXTS):
            angle = _angle_of(item)
            _transform_point(item, back)

            if head == "pad":
                absolute = (-angle if back else angle) + rotation
                _set_at(item, _norm360(absolute), always=False)
            else:
                absolute = (180.0 - angle if back else angle) + rotation
                _set_at(item, _norm180(absolute), always=True)
            continue

        if sub in _POINTS:
            _transform_point(item, back)

        if sub == "chamfer" and back:
            swap = {"top_left": "bottom_left", "top_right": "bottom_right",
                    "bottom_left": "top_left", "bottom_right": "top_right"}
            item.items[1:] = [Atom(swap.get(atom.value, atom.value)) for atom in item.items[1:]]
            continue

        if sub == "uuid":
            continue

        _walk(item, back, rotation, owner if owner else sub)


# KiCad 9's order of a footprint's items (pcb_io_kicad_sexpr.cpp, format(FOOTPRINT)).
_HEADER = ["locked", "placed", "layer", "uuid", "at", "descr", "tags", "property", "component_classes",
           "path", "sheetname", "sheetfile", "solder_mask_margin", "solder_paste_margin",
           "solder_paste_margin_ratio", "solder_paste_ratio", "clearance", "zone_connect",
           "thermal_width", "thermal_gap", "attr", "private_layers", "net_tie_pad_groups"]
_FIELD_ORDER = {"Reference": 0, "Value": 1, "Datasheet": 2, "Description": 3}


def _order(item) -> tuple[int, int]:
    """Sort key: header items in KiCad's order, the four standard fields
    first among properties; graphics, pads and the rest keep their order
    (``sorted`` is stable)."""
    head = _head(item)
    if head in _HEADER:
        rank = _HEADER.index(head)
        if head == "property":
            return (rank, _FIELD_ORDER.get(item.items[1].value, 4))
        return (rank, 0)
    if head in ("embedded_fonts", "embedded_files"):
        return (len(_HEADER) + 2, 0)
    if head == "model":
        return (len(_HEADER) + 3, 0)
    return (len(_HEADER) + 1, 0)


def rotate(x: float, y: float, angle: float) -> tuple[float, float]:
    """KiCad's RotatePoint: ``angle`` degrees counter-clockwise as seen on
    screen, where y points down."""
    c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    return (x * c + y * s, -x * s + y * c)


def _zone_to_board(zone: ListNode, x0: float, y0: float, angle: float) -> None:
    """A footprint's zones are stored in board coordinates."""
    def visit(node: ListNode) -> None:
        for item in node.items:
            if _head(item) == "xy":
                x, y = rotate(float(item.items[1].value), float(item.items[2].value), angle)
                item.items[1], item.items[2] = _n(x + x0), _n(y + y0)
            elif isinstance(item, ListNode):
                visit(item)
    visit(zone)


def _set_mirror(text: ListNode, mirrored: bool) -> None:
    """KiCad mirrors a flipped text exactly when it lands on a back layer."""
    effects = _child(text, "effects")
    if effects is None:
        return
    justify = _child(effects, "justify")
    values = [atom.value for atom in justify.items[1:]] if justify is not None else []
    values = [value for value in values if value != "mirror"] + (["mirror"] if mirrored else [])
    if justify is not None:
        effects.items.remove(justify)
    if values:
        effects.items.append(_list("justify", *values))


def _property(name: str, value: str, layer: str, rotation: float, *, hide: bool,
              ref: str) -> ListNode:
    node = _list("property", _q(name), _q(value),
                 _list("at", 0, 0, fmt(rotation)),
                 _list("unlocked", "yes"),
                 _list("layer", _q(layer)))
    if hide:
        node.items.append(_list("hide", "yes"))
    node.items.append(_list("uuid", _q(_uuid(ref, "property", name))))
    node.items.append(_list("effects", _list("font", _list("size", "1.27", "1.27"), _list("thickness", "0.15"))))
    if layer.startswith("B."):
        _set_mirror(node, True)
    return node


_SKIP_FIELDS = {"Reference", "Value", "Footprint", "Datasheet", "Description"}


def place_footprint(
    library_fp: ListNode,
    lib_id: str,
    component: NetlistComponent,
    placement: Placement,
    pad_nets: dict[str, PadNet],
    *,
    reference_on_silk: bool = True,
) -> ListNode:
    """The board copy of ``library_fp`` for ``component``, at ``placement``.

    ``pad_nets`` maps pad number to net; pads it does not name (mechanical
    pads, pins on no net) get no net.  ``reference_on_silk=False`` hides
    the reference on the silkscreen (dense boards; the fabrication layer's
    ``${REFERENCE}`` text stays for the assembly drawing)."""
    fp = parse(dumps(library_fp))  # deep copy
    back = placement.back
    rotation = placement.rotation  # the angle KiCad stores (and shows) on either side
    ref = component.ref

    # Drop library-only header items; KiCad keeps the rest in order.
    fp.items = [item for item in fp.items
                if _head(item) not in ("version", "generator", "generator_version", "uuid")]
    fp.items[1] = _q(lib_id)

    layer = _child(fp, "layer")
    layer.items[1] = _q("B.Cu" if back else "F.Cu")
    at_index = fp.items.index(layer) + 1
    fp.items[at_index:at_index] = [
        _list("uuid", _q(_uuid(ref, "footprint"))),
        _list("at", _n(placement.x), _n(placement.y), *([_n(_norm180(rotation))] if abs(_norm180(rotation)) > 1e-9 else [])),
    ]

    present = {prop.items[1].value for prop in _children(fp, "property")}
    for name in ("Datasheet", "Description"):
        if name not in present:
            fp.items.append(_list("property", _q(name), _q(""), _list("at", 0, 0, 0), _list("layer", _q("F.Fab")),
                                  _list("hide", "yes"),
                                  _list("effects", _list("font", _list("size", "1.27", "1.27"), _list("thickness", "0.15")))))
    fp.items = fp.items[:2] + sorted(fp.items[2:], key=_order)

    for index, item in enumerate(fp.items):
        head = _head(item)
        if head in ("layer", "uuid", "at", "descr", "tags", "attr", "model", "embedded_fonts") or head is None:
            continue
        if head in ("embedded_files",):
            continue
        _walk(ListNode([Atom("_root"), item]), back, rotation, None)

    for item in fp.items:
        if _head(item) == "zone":
            _zone_to_board(item, placement.x, placement.y, rotation)

    if back:
        for item in fp.items:
            if _head(item) in _TEXTS:
                layer_node = _child(item, "layer")
                _set_mirror(item, layer_node is not None and layer_node.items[1].value.startswith("B."))

    if not reference_on_silk:
        for prop in _children(fp, "property"):
            layer_node = _child(prop, "layer")
            if prop.items[1].value == "Reference" and layer_node is not None \
                    and layer_node.items[1].value.endswith(".SilkS") and _child(prop, "hide") is None:
                prop.items.insert(prop.items.index(layer_node) + 1, _list("hide", "yes"))

    # Properties: the library's four, filled in, then the symbol's fields.
    fields = {"Reference": ref, "Value": component.value or "",
              "Datasheet": component.datasheet or "", "Description": component.description or ""}
    properties = _children(fp, "property")
    for prop in properties:
        name = prop.items[1].value
        if name in fields:
            prop.items[2] = _q(fields[name])

    last = properties[-1] if properties else layer
    insert = fp.items.index(last) + 1
    text_layer = "B.Fab" if back else "F.Fab"
    extra = [
        _property(name, value, text_layer, _norm180(rotation if not back else 180 + rotation), hide=True, ref=ref)
        for name, value in component.fields.items()
        if name not in _SKIP_FIELDS
    ]
    # ``path``, ``sheetname`` and ``sheetfile`` link the footprint to its symbol.
    link = [_list("path", _q(component.uuid_path))] if component.uuid_path else []
    if component.sheet_path is not None:
        link.append(_list("sheetname", _q(component.sheet_path)))
    if component.sheet_file is not None:
        link.append(_list("sheetfile", _q(component.sheet_file)))
    fp.items[insert:insert] = extra + link
    after_link = (link or extra or [last])[-1]

    # Attributes follow the symbol, as "Update PCB from schematic" sets them.
    attr = _child(fp, "attr")
    if attr is None:
        attr = _list("attr")
        fp.items.insert(fp.items.index(after_link) + 1, attr)
    flags = [atom.value for atom in attr.items[1:]]
    flags = [flag for flag in flags if flag not in ("exclude_from_bom", "dnp")]
    if not component.in_bom:
        flags.append("exclude_from_bom")
    if component.dnp:
        flags.append("dnp")
    order = ["smd", "through_hole", "board_only", "exclude_from_pos_files", "exclude_from_bom",
             "allow_missing_courtyard", "dnp", "allow_soldermask_bridges"]
    attr.items[1:] = [Atom(flag) for flag in sorted(flags, key=lambda f: order.index(f) if f in order else 99)]
    if len(attr.items) == 1:
        fp.items.remove(attr)

    # Pad nets.
    for pad in _children(fp, "pad"):
        net = pad_nets.get(pad.items[1].value) if pad.items[1].value else None
        if net is None:
            continue
        stop = len(pad.items)
        for index, item in enumerate(pad.items):
            if _head(item) in _AFTER_NET:
                stop = index
                break
        added = [_list("net", net.code, _q(net.name))]
        if net.pinfunction:
            added.append(_list("pinfunction", _q(net.pinfunction)))
        if net.pintype:
            added.append(_list("pintype", _q(net.pintype)))
        pad.items[stop:stop] = added

    _assign_uuids(fp, ref)
    return fp


# Pad items KiCad writes after (net ...) (pcb_io_kicad_sexpr.cpp, format(PAD)).
_AFTER_NET = {
    "die_length", "die_delay", "solder_mask_margin", "solder_paste_margin",
    "solder_paste_margin_ratio", "clearance", "zone_connect", "thermal_bridge_width",
    "thermal_bridge_angle", "thermal_gap", "options", "primitives", "teardrops",
    "tenting", "uuid",
}

_WITH_UUID = {
    "property", "fp_text", "fp_text_box", "fp_line", "fp_rect", "fp_circle", "fp_arc",
    "fp_poly", "fp_curve", "pad", "zone", "group", "dimension",
}


def _assign_uuids(fp: ListNode, ref: str) -> None:
    """Give every item that KiCad stores a UUID for a deterministic one."""
    for index, item in enumerate(fp.items):
        head = _head(item)
        if head not in _WITH_UUID:
            continue
        key = item.items[2].value if head == "property" else index
        wanted = _list("uuid", _q(_uuid(ref, head, key)))
        current = _child(item, "uuid")
        if current is not None:
            item.items[item.items.index(current)] = wanted
        elif head == "pad":
            item.items.append(wanted)
        else:
            # After (layer ...) as KiCad writes it, else at the end.
            layer = _child(item, "layer") or _child(item, "layers")
            position = item.items.index(layer) + 1 if layer is not None else len(item.items)
            if head == "property":
                hide = _child(item, "hide")
                position = item.items.index(hide) + 1 if hide is not None else position
            item.items.insert(position, wanted)


# ---------------------------------------------------------------------------
# Board
# ---------------------------------------------------------------------------


@dataclass
class CopperLayer:
    name: str
    thickness: float = 0.07  # 2 oz
    kind: str = "signal"     # signal | power | mixed | jumper


@dataclass
class Dielectric:
    kind: str  # "prepreg" | "core"
    thickness: float
    material: str = "FR4"
    epsilon_r: float = 4.5
    loss_tangent: float = 0.02


@dataclass
class Stackup:
    """Copper and dielectric from top to bottom.  ``coppers`` has one more
    entry than ``dielectrics``."""

    coppers: list[CopperLayer]
    dielectrics: list[Dielectric]
    mask_thickness: float = 0.01
    mask_color: str = "Black"
    silk_color: str = "White"
    finish: str = "ENIG"

    def __post_init__(self) -> None:
        if len(self.coppers) != len(self.dielectrics) + 1 or len(self.coppers) < 2:
            raise ValueError("a stackup needs n copper layers and n-1 dielectrics")
        if len(self.coppers) % 2:
            raise ValueError("KiCad boards have an even number of copper layers")

    @property
    def thickness(self) -> float:
        return (sum(layer.thickness for layer in self.coppers)
                + sum(layer.thickness for layer in self.dielectrics)
                + 2 * self.mask_thickness)


def copper_names(count: int) -> list[str]:
    return ["F.Cu"] + [f"In{index}.Cu" for index in range(1, count - 1)] + ["B.Cu"]


def _copper_ids(count: int) -> dict[str, int]:
    """KiCad 9 layer ids: F.Cu 0, B.Cu 2, In1.Cu 4, In2.Cu 6 ..."""
    ids = {"F.Cu": 0, "B.Cu": 2}
    ids.update({f"In{index}.Cu": 2 + 2 * index for index in range(1, count - 1)})
    return ids


_USER_LAYERS = [
    (9, "F.Adhes", "user", "F.Adhesive"), (11, "B.Adhes", "user", "B.Adhesive"),
    (13, "F.Paste", "user", None), (15, "B.Paste", "user", None),
    (5, "F.SilkS", "user", "F.Silkscreen"), (7, "B.SilkS", "user", "B.Silkscreen"),
    (1, "F.Mask", "user", None), (3, "B.Mask", "user", None),
    (17, "Dwgs.User", "user", "User.Drawings"), (19, "Cmts.User", "user", "User.Comments"),
    (21, "Eco1.User", "user", "User.Eco1"), (23, "Eco2.User", "user", "User.Eco2"),
    (25, "Edge.Cuts", "user", None), (27, "Margin", "user", None),
    (31, "F.CrtYd", "user", "F.Courtyard"), (29, "B.CrtYd", "user", "B.Courtyard"),
    (35, "F.Fab", "user", None), (33, "B.Fab", "user", None),
    (39, "User.1", "user", None), (41, "User.2", "user", None),
    (43, "User.3", "user", None), (45, "User.4", "user", None),
]


@dataclass
class Board:
    """Everything a ``.kicad_pcb`` holds that KiGen writes."""

    stackup: Stackup
    width: float
    height: float
    corner_radius: float = 0.0
    origin: tuple[float, float] = (100.0, 100.0)  # top-left corner of the outline
    footprints: list[ListNode] = field(default_factory=list)
    nets: list[str] = field(default_factory=list)  # index 1.. ; net 0 is ""
    title: str = ""
    revision: str = ""
    company: str = ""
    graphics: list[ListNode] = field(default_factory=list)
    # Tracks, vias and zones (``kigen.routing`` nodes), after the graphics.
    copper: list[ListNode] = field(default_factory=list)

    def center(self) -> tuple[float, float]:
        return (self.origin[0] + self.width / 2, self.origin[1] + self.height / 2)


def _outline(board: Board) -> list[ListNode]:
    x0, y0 = board.origin
    x1, y1 = x0 + board.width, y0 + board.height
    r = board.corner_radius
    items: list[ListNode] = []

    def line(a, b, key):
        return _list("gr_line", _list("start", _n(a[0]), _n(a[1])), _list("end", _n(b[0]), _n(b[1])),
                     _list("stroke", _list("width", "0.05"), _list("type", "solid")),
                     _list("layer", _q("Edge.Cuts")), _list("uuid", _q(_uuid("outline", key))))

    def arc(start, mid, end, key):
        return _list("gr_arc", _list("start", _n(start[0]), _n(start[1])), _list("mid", _n(mid[0]), _n(mid[1])),
                     _list("end", _n(end[0]), _n(end[1])),
                     _list("stroke", _list("width", "0.05"), _list("type", "solid")),
                     _list("layer", _q("Edge.Cuts")), _list("uuid", _q(_uuid("outline", key))))

    if r <= 0:
        corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        return [line(corners[i], corners[(i + 1) % 4], i) for i in range(4)]

    k = r * (1 - math.sqrt(0.5))
    items.append(line((x0 + r, y0), (x1 - r, y0), "top"))
    items.append(arc((x1 - r, y0), (x1 - k, y0 + k), (x1, y0 + r), "tr"))
    items.append(line((x1, y0 + r), (x1, y1 - r), "right"))
    items.append(arc((x1, y1 - r), (x1 - k, y1 - k), (x1 - r, y1), "br"))
    items.append(line((x1 - r, y1), (x0 + r, y1), "bottom"))
    items.append(arc((x0 + r, y1), (x0 + k, y1 - k), (x0, y1 - r), "bl"))
    items.append(line((x0, y1 - r), (x0, y0 + r), "left"))
    items.append(arc((x0, y0 + r), (x0 + k, y0 + k), (x0 + r, y0), "tl"))
    return items


def _stackup_node(stackup: Stackup) -> ListNode:
    node = _list("stackup",
                 _list("layer", _q("F.SilkS"), _list("type", _q("Top Silk Screen")), _list("color", _q(stackup.silk_color))),
                 _list("layer", _q("F.Paste"), _list("type", _q("Top Solder Paste"))),
                 _list("layer", _q("F.Mask"), _list("type", _q("Top Solder Mask")), _list("color", _q(stackup.mask_color)),
                       _list("thickness", _n(stackup.mask_thickness))))
    for index, copper in enumerate(stackup.coppers):
        node.items.append(_list("layer", _q(copper.name), _list("type", _q("copper")),
                                _list("thickness", _n(copper.thickness))))
        if index < len(stackup.dielectrics):
            d = stackup.dielectrics[index]
            node.items.append(_list("layer", _q(f"dielectric {index + 1}"), _list("type", _q(d.kind)),
                                    _list("thickness", _n(d.thickness)), _list("material", _q(d.material)),
                                    _list("epsilon_r", _n(d.epsilon_r)), _list("loss_tangent", _n(d.loss_tangent))))
    node.items += [
        _list("layer", _q("B.Mask"), _list("type", _q("Bottom Solder Mask")), _list("color", _q(stackup.mask_color)),
              _list("thickness", _n(stackup.mask_thickness))),
        _list("layer", _q("B.Paste"), _list("type", _q("Bottom Solder Paste"))),
        _list("layer", _q("B.SilkS"), _list("type", _q("Bottom Silk Screen")), _list("color", _q(stackup.silk_color))),
        _list("copper_finish", _q(stackup.finish)),
        _list("dielectric_constraints", "no"),
    ]
    return node


def board_text(board: Board) -> str:
    """The ``.kicad_pcb`` text of ``board``."""
    count = len(board.stackup.coppers)
    ids = _copper_ids(count)
    layers = _list("layers")
    for copper in board.stackup.coppers:
        layers.items.append(_list(ids[copper.name], _q(copper.name), copper.kind))
    for number, name, kind, user in _USER_LAYERS:
        entry = _list(number, _q(name), kind)
        if user:
            entry.items.append(_q(user))
        layers.items.append(entry)

    root = _list("kicad_pcb",
                 _list("version", BOARD_VERSION),
                 _list("generator", _q("pcbnew")),
                 _list("generator_version", _q("9.0")),
                 _list("general", _list("thickness", _n(board.stackup.thickness)), _list("legacy_teardrops", "no")),
                 _list("paper", _q("A4")))

    if board.title or board.revision or board.company:
        block = _list("title_block")
        if board.title:
            block.items.append(_list("title", _q(board.title)))
        if board.revision:
            block.items.append(_list("rev", _q(board.revision)))
        if board.company:
            block.items.append(_list("company", _q(board.company)))
        root.items.append(block)

    root.items.append(layers)
    root.items.append(_list("setup", _stackup_node(board.stackup),
                            _list("pad_to_mask_clearance", 0),
                            _list("allow_soldermask_bridges_in_footprints", "no"),
                            _list("tenting", "front", "back")))
    root.items.append(_list("net", 0, _q("")))
    for code, name in enumerate(board.nets, start=1):
        root.items.append(_list("net", code, _q(name)))
    root.items += board.footprints
    root.items += _outline(board)
    root.items += board.graphics
    root.items += board.copper
    root.items.append(_list("embedded_fonts", "no"))
    return dumps(root) if dumps(root).endswith("\n") else dumps(root) + "\n"


# ---------------------------------------------------------------------------
# From a netlist
# ---------------------------------------------------------------------------


def pad_nets_for(netlist: Netlist) -> tuple[list[str], dict[str, dict[str, PadNet]]]:
    """Net names in board order and, per reference, pad number to net.

    Nets are numbered in the netlist's order (KiCad's own export order)."""
    names: list[str] = []
    by_ref: dict[str, dict[str, PadNet]] = {}
    for net in netlist.nets:
        names.append(net.name)
        code = len(names)
        for node in net.nodes:
            by_ref.setdefault(node.ref, {})[node.pin] = PadNet(code, net.name, node.pinfunction, node.pintype)
    return names, by_ref


def build_board(
    netlist: Netlist,
    placements: dict[str, Placement],
    libraries: dict[str, Path],
    board: Board,
    *,
    reference_on_silk: bool = True,
) -> Board:
    """Fill ``board`` with every netlist component at its placement.

    Raises if a component has no footprint or no placement, or a pin has
    no pad to carry its net."""
    names, by_ref = pad_nets_for(netlist)
    board.nets = names
    cache: dict[str, ListNode] = {}
    missing = [c.ref for c in netlist.components if c.ref not in placements]
    if missing:
        raise ValueError(f"no placement for {', '.join(sorted(missing))}")

    for component in sorted(netlist.components, key=lambda c: _ref_key(c.ref)):
        if not component.footprint:
            raise ValueError(f"{component.ref} has no footprint")
        if component.footprint not in cache:
            cache[component.footprint] = load_footprint(component.footprint, libraries)
        library_fp = cache[component.footprint]
        nets = by_ref.get(component.ref, {})
        unpadded = sorted(set(nets) - set(footprint_pads(library_fp)))
        if unpadded:
            raise ValueError(f"{component.ref}: pins {unpadded} have no pad in {component.footprint}")
        board.footprints.append(place_footprint(library_fp, component.footprint, component,
                                                placements[component.ref], nets,
                                                reference_on_silk=reference_on_silk))
    return board


def _ref_key(ref: str) -> tuple[str, int, str]:
    prefix = ref.rstrip("0123456789")
    number = ref[len(prefix):]
    return (prefix, int(number) if number else -1, ref)


# ---------------------------------------------------------------------------
# Project (.kicad_pro): design rules and net classes
# ---------------------------------------------------------------------------


@dataclass
class NetClass:
    name: str
    clearance: float
    track_width: float
    via_diameter: float
    via_drill: float
    patterns: list[str] = field(default_factory=list)
    diff_pair_width: float = 0.2
    diff_pair_gap: float = 0.15


@dataclass
class DesignRules:
    min_clearance: float
    min_track_width: float
    min_via_diameter: float
    min_through_hole_diameter: float
    min_via_annular_width: float
    min_hole_clearance: float
    min_hole_to_hole: float
    min_copper_edge_clearance: float
    min_silk_clearance: float = 0.15
    min_text_height: float = 1.0
    min_text_thickness: float = 0.15
    solder_mask_min_width: float = 0.1
    min_microvia_diameter: float = 0.2
    min_microvia_drill: float = 0.1
    # KiCad custom rules (a ``.kicad_dru`` file's text) for what one global
    # value cannot say, such as a stricter clearance for some hole types.
    custom_rules: str = ""


def project_settings(rules: DesignRules, classes: list[NetClass], existing: dict | None = None) -> dict:
    """A ``.kicad_pro`` dict with these rules and net classes, merged into
    ``existing`` (the schematic's project) so its schematic settings stay."""
    project = json.loads(json.dumps(existing or {}))
    board = project.setdefault("board", {})
    design = board.setdefault("design_settings", {})
    design["rules"] = {
        "max_error": 0.005,
        "min_clearance": rules.min_clearance,
        "min_connection": rules.min_track_width,
        "min_copper_edge_clearance": rules.min_copper_edge_clearance,
        "min_groove_width": 0.0,
        "min_hole_clearance": rules.min_hole_clearance,
        "min_hole_to_hole": rules.min_hole_to_hole,
        "min_microvia_diameter": rules.min_microvia_diameter,
        "min_microvia_drill": rules.min_microvia_drill,
        "min_resolved_spokes": 2,
        "min_silk_clearance": rules.min_silk_clearance,
        "min_text_height": rules.min_text_height,
        "min_text_thickness": rules.min_text_thickness,
        "min_through_hole_diameter": rules.min_through_hole_diameter,
        "min_track_width": rules.min_track_width,
        "min_via_annular_width": rules.min_via_annular_width,
        "min_via_diameter": rules.min_via_diameter,
        "solder_mask_clearance": 0.0,
        "solder_mask_min_width": rules.solder_mask_min_width,
        "solder_mask_to_copper_clearance": 0.0,
        "use_height_for_length_calcs": True,
    }
    design.setdefault("track_widths", [0.0])
    design.setdefault("via_dimensions", [{"diameter": 0.0, "drill": 0.0}])
    design.setdefault("diff_pair_dimensions", [{"gap": 0.0, "via_gap": 0.0, "width": 0.0}])

    net_settings = project.setdefault("net_settings", {})
    net_settings["classes"] = [
        {
            "bus_width": 12,
            "clearance": c.clearance,
            "diff_pair_gap": c.diff_pair_gap,
            "diff_pair_via_gap": 0.25,
            "diff_pair_width": c.diff_pair_width,
            "line_style": 0,
            "microvia_diameter": 0.3,
            "microvia_drill": 0.1,
            "name": c.name,
            "pcb_color": "rgba(0, 0, 0, 0.000)",
            "priority": 2147483647 if c.name == "Default" else index,
            "schematic_color": "rgba(0, 0, 0, 0.000)",
            "track_width": c.track_width,
            "via_diameter": c.via_diameter,
            "via_drill": c.via_drill,
            "wire_width": 6,
        }
        for index, c in enumerate(classes)
    ]
    net_settings["netclass_patterns"] = [
        {"netclass": c.name, "pattern": pattern} for c in classes for pattern in c.patterns
    ]
    net_settings.setdefault("meta", {"version": 4})
    return project


# ---------------------------------------------------------------------------
# Geometry and board-only items
# ---------------------------------------------------------------------------


def courtyard_box(library_fp: ListNode, side: str = "F") -> tuple[float, float, float, float]:
    """``(xmin, ymin, xmax, ymax)`` of a library footprint's courtyard, in
    footprint coordinates; the pads' extent when it has no courtyard."""
    xs: list[float] = []
    ys: list[float] = []
    for item in library_fp.items:
        head = _head(item)
        layer = _child(item, "layer") if isinstance(item, ListNode) else None
        if head in ("fp_line", "fp_rect", "fp_poly", "fp_circle", "fp_arc") and layer is not None \
                and layer.items[1].value == f"{side}.CrtYd":
            if head == "fp_circle":
                cx, cy = (float(v.value) for v in _child(item, "center").items[1:3])
                ex, ey = (float(v.value) for v in _child(item, "end").items[1:3])
                r = math.hypot(ex - cx, ey - cy)
                xs += [cx - r, cx + r]
                ys += [cy - r, cy + r]
                continue
            for point in _points(item):
                xs.append(point[0])
                ys.append(point[1])
    if not xs:
        for pad in _children(library_fp, "pad"):
            at, size = _child(pad, "at"), _child(pad, "size")
            x, y = float(at.items[1].value), float(at.items[2].value)
            w, h = float(size.items[1].value), float(size.items[2].value)
            r = math.hypot(w, h) / 2
            xs += [x - r, x + r]
            ys += [y - r, y + r]
    return (min(xs), min(ys), max(xs), max(ys))


def _points(node: ListNode) -> list[tuple[float, float]]:
    found: list[tuple[float, float]] = []
    for item in node.items:
        if _head(item) in ("start", "end", "mid", "xy"):
            found.append((float(item.items[1].value), float(item.items[2].value)))
        elif isinstance(item, ListNode):
            found += _points(item)
    return found


def placed_box(box: tuple[float, float, float, float], placement: Placement) -> tuple[float, float, float, float]:
    """A footprint-coordinate box where ``placement`` puts it on the board
    (the bounding box of the four moved corners)."""
    xmin, ymin, xmax, ymax = box
    corners = [(xmin, ymin), (xmax, ymin), (xmax, ymax), (xmin, ymax)]
    if placement.back:
        corners = [(x, -y) for x, y in corners]
    moved = [rotate(x, y, placement.rotation) for x, y in corners]
    return (min(x for x, _ in moved) + placement.x, min(y for _, y in moved) + placement.y,
            max(x for x, _ in moved) + placement.x, max(y for _, y in moved) + placement.y)


def mounting_hole_footprint(name: str, drill: float, keepout: float = 0.5, description: str = "") -> ListNode:
    """A library footprint (``.kicad_mod`` form) for a board-only
    non-plated hole, with a courtyard ``keepout`` beyond its edge on both
    sides.  Board-only: KiCad's parity check expects no symbol for it."""
    r = drill / 2
    c = r + keepout
    stroke = _list("stroke", _list("width", "0.05"), _list("type", "solid"))
    font = _list("effects", _list("font", _list("size", 1, 1), _list("thickness", "0.15")))
    hidden_font = _list("effects", _list("font", _list("size", "1.27", "1.27"), _list("thickness", "0.15")))
    return _list(
        "footprint", _q(name),
        _list("version", BOARD_VERSION),
        _list("generator", _q("kigen")),
        _list("generator_version", _q("9.0")),
        _list("layer", _q("F.Cu")),
        _list("descr", _q(description or f"Non-plated mounting hole, {fmt(drill)} mm")),
        _list("tags", _q("mounting hole")),
        _list("property", _q("Reference"), _q("H**"), _list("at", 0, _n(-c - 1), 0), _list("layer", _q("F.SilkS")),
              _list("hide", "yes"), font),
        _list("property", _q("Value"), _q(name), _list("at", 0, _n(c + 1), 0), _list("layer", _q("F.Fab")), font),
        _list("property", _q("Datasheet"), _q(""), _list("at", 0, 0, 0), _list("layer", _q("F.Fab")),
              _list("hide", "yes"), hidden_font),
        _list("property", _q("Description"), _q(""), _list("at", 0, 0, 0), _list("layer", _q("F.Fab")),
              _list("hide", "yes"), hidden_font),
        _list("attr", "board_only", "exclude_from_pos_files", "exclude_from_bom"),
        _list("fp_circle", _list("center", 0, 0), _list("end", _n(c), 0), stroke, _list("fill", "no"),
              _list("layer", _q("F.CrtYd"))),
        _list("fp_circle", _list("center", 0, 0), _list("end", _n(c), 0), stroke, _list("fill", "no"),
              _list("layer", _q("B.CrtYd"))),
        _list("pad", _q(""), "np_thru_hole", "circle", _list("at", 0, 0), _list("size", _n(drill), _n(drill)),
              _list("drill", _n(drill)), _list("layers", _q("*.Cu"), _q("*.Mask"))),
        _list("embedded_fonts", "no"),
    )


def library_text(footprint: ListNode) -> str:
    """A library footprint's ``.kicad_mod`` text."""
    text = dumps(footprint)
    return text if text.endswith("\n") else text + "\n"


def place_board_item(library_fp: ListNode, lib_id: str, ref: str, x: float, y: float,
                     rotation: float = 0.0, back: bool = False) -> ListNode:
    """A board-only footprint (no symbol): a mounting hole, a fiducial."""
    values = {p.items[1].value: p.items[2].value for p in _children(library_fp, "property")}
    component = NetlistComponent(ref=ref, value=values.get("Value", ""), datasheet="", description="")
    return place_footprint(library_fp, lib_id, component, Placement(ref, x, y, rotation, back), {})
