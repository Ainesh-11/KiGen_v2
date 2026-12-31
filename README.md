# KiGen

KiGen is a pure-Python framework (Python ≥ 3.12, no runtime dependencies) for
reading, analysing and, eventually, generating KiCad 9 schematics. The aim is
to automate professional hardware design without guessing electrical
connections, pin assignments or file formats. The first target design is an
STM32H753 flight controller with a 4-in-1 ESC, but nothing in KiGen is specific
to that board.

## Status

| Area | State |
|---|---|
| S-expression reader/writer | Done. Tested on 167 KiCad files: the parsed trees match exactly. |
| Schematic model: symbols, library cache, pins, wires, buses, junctions, labels, sheets | Done |
| Pin geometry: rotation, mirror, units, De Morgan body style, alternate pin functions, hidden power pins | Done. Checked against KiCad on every orientation. |
| **Connectivity and net naming (KiCad 9 rules)** | **Done. The netlist is identical to KiCad's on 36/36 KiCad demo projects and 30/30 golden fixtures.** |
| Hierarchy: nested sheets, multi-instance sheets, sheet pins, buses through sheets, bus aliases | Done (same validation) |
| Connectivity diagnostics (T without junction, pin on wire, conflicting names, …) | Done |
| KiCad netlist reader and diff, `kigen-nets` CLI | Done |
| **Electrical rules check (KiCad 9 ERC)** | **Done for every check that does not depend on installed libraries. The report is identical to `kicad-cli sch erc` on 35/36 demo projects (about 2,400 violations) and 30/30 fixtures. See [ERC](#electrical-rules-check-erc).** |
| **Schematic writer** | **Hierarchical: place library symbols, connect pins by net, mark no-connects, build hierarchical sheets (including one design placed several times), verify. Every saved file is read back and must give exactly the intended nets. KiCad accepts the cached symbols for about 1,750 library symbols (1,330 derived) from 221 KiCad libraries, plus all 100 power symbols. See [Writing schematics](#writing-schematics).** |
| Component selection for the STM32H753 + 4-in-1 ESC board | Parts chosen and checked against datasheets, KiCad libraries and the AM32/PX4 sources. See [designs/fc_h753_aio](designs/fc_h753_aio/README.md). |
| Symbol generator | Done: IC boxes from a pin table, or a KiCad drawing reused with new pins. KiCad accepts the generated symbols. See [Making symbols](#making-symbols). |
| Footprint generator | Done: footprints from a land pattern table; KiCad loads them and its DRC is clean. See [Making footprints](#making-footprints). |
| Flight controller symbols | Done for the four parts KiCad lacks (ICM-42688-P, BMP390, DRV8328C, BSZ018N04LS6), checked against datasheets and KiCad footprints. |
| Flight controller schematic | Done: two boards (FC and 4-in-1 ESC, stacked), committed as two KiCad projects (`designs/fc_h753_aio/kicad/fc`, `kicad/esc`) and verified with KiCad (ERC and netlist). Open items before layout in `parts.py`. |
| PCB writer (`kigen.pcb`) | Done: boards from the schematic's netlist with KiCad 9's footprint transform, checked against pcbnew and by `kicad-cli pcb drc --schematic-parity`. Both boards are placed (`kigen.placement`: floorplan plus connection- and pin-driven search, DRC-clean in KiCad). Routing: Freerouting plus KiGen's finishing router; the FC is routed (KiCad DRC 0/0); the ESC is routed to KiCad DRC 0/0 too, its last 4 connections drawn as a hand edit over the router's session (`routes/esc_4in1.hand.json`). |
| Footprints still missing (BMP390, BSZ018N04LS6), PCB, DFM | Not started |

## Install

```bash
pip install -e ".[dev]"
```

```bash
pytest
```

## Use

```bash
kigen-nets board.kicad_sch            # nets (unconnected single pins hidden) + diagnostics
kigen-nets board.kicad_sch --all      # include unconnected-(...) nets
kigen-nets board.kicad_sch --json     # machine readable
kigen-nets board.kicad_sch --strict   # exit 1 on any warning (for CI)
kigen-nets board.kicad_sch --compare board.net   # diff against a KiCad netlist export
kigen-nets board.kicad_sch --kicad    # export with kicad-cli and diff
```

```python
from kigen import analyze_connectivity

result = analyze_connectivity("examples/minimal.kicad_sch")

for net in result.nets:
    print(net.name, net.nodes)          # ('C1', '1'), ('R1', '2'), ...

result.net_for_pin("R1", "2").name      # '/FILTERED'

for d in result.diagnostics:           # warnings and errors, with sheet and position
    print(d)

analyze_connectivity("board.kicad_sch", strict=True)  # raises ConnectivityError on any warning
```

`result.subgraphs` holds KiCad's lower-level connected groups (including
wire-only groups that form no net). `kigen.netlist.netlist_from_connectivity`
gives the exact view KiCad's netlist exporter writes: no `#` power symbols,
no off-board symbols, `pinfunction` and `pintype` included.

## Writing schematics

`kigen.writer` turns an explicit design intent into a KiCad 9 schematic: you
say which pins go on which net, and it draws them.

```python
from kigen import Schematic, SymbolLibraries

libs = SymbolLibraries("/usr/share/kicad/symbols")    # KiCad's library directory
sch = Schematic("uart_demo", libs)
mcu = sch.place("MCU_ST_STM32H7:STM32H753VITx", value="STM32H753VIT6",
                footprint="Package_QFP:LQFP-100_14x14mm_P0.5mm")
uart = sch.place("Connector_Generic:Conn_01x04")
sch.power_net("+3V3")
sch.power_net("GND")
sch.connect("UART_TX", mcu.use_alternate("PA9", "USART1_TX"), uart[1])
sch.connect("UART_RX", mcu.use_alternate("PA10", "USART1_RX"), uart[2])
sch.connect("+3V3", mcu.pins_named("VDD"), mcu["VDDA"], mcu["VBAT"], uart[3])
sch.connect("GND", mcu.pins_named("VSS"), mcu["VSSA"], uart[4])
sch.power_flag("+3V3")
sch.power_flag("GND")
sch.no_connect(sch.unassigned_pins())   # everything else deliberately unused
sch.save("uart_demo/uart_demo.kicad_sch", project=True)
sch.verify(kicad=True).raise_for_problems()
```

Rules that keep it from guessing:

* Symbols come from real KiCad libraries. Derived symbols (`extends`) are
  flattened with KiCad's rules (`LIB_SYMBOL::Flatten`). With the libraries
  configured, KiCad's own ERC finds no difference between the cached symbol
  and its library copy.
* A pin is addressed by number, or by name only when the name is unique on
  the placed unit. `mcu["VDD"]` is an error when there are five VDD pins (use
  `pins_named`), as is a pin the package does not have (no `VDD33USB` on
  LQFP-100), or an alternate function given as a pin name.
* Alternate pin functions must exist in the library (`use_alternate`).
* A pin goes on one net only, and cannot be both connected and no-connect.
  Net names with whitespace, bus syntax or `/` are rejected.
* Stacked pins (one visible pin with hidden pins at the same place, common in
  KiCad's MCU symbols) are connected together, because KiCad joins them by
  position. A hidden pin with no visible pin at its place cannot be wired:
  KiCad connects a hidden power input to the net of its name, and
  `verify()` lists those under `implicit_connections`.
* Power nets use power symbols named after the net. `power:<net>` is used
  when it exists, otherwise `power:GND` or `power:VCC` with the net name as
  its value (KiCad names power nets after the value).

Each connected pin gets a 2.54 mm wire stub pointing away from the body,
ending in a net label or a power symbol. Wires never cross or meet except at
their own pin, so the drawing cannot create a connection by accident.
Positions are optional: parts without one are packed in rows, and the
smallest paper size that fits (A4 to A0) is chosen. Each part's box includes
its pin labels and its visible Reference and Value text, so text never
overlaps a neighbour. `sch.new_row()` starts a new row with the next part,
which keeps a functional group (say, one half bridge) together. Output is
deterministic: the same design always gives the same bytes.

`verify()` reads the saved file back with KiGen's KiCad-exact connectivity
and fails when any of these hold:

* an intended net is split, merged with another, or misnamed;
* a net picks up a pin nobody asked for, e.g. because two parts were placed
  so that one's stub touches the other's pin;
* with `strict` (the default), a visible pin is neither connected nor
  marked no-connect;
* with `erc` (the default), KiGen's ERC reports an error;
* with `kicad=True`, kicad-cli's netlist differs from KiGen's.

### Hierarchical sheets

A sheet is a `Schematic` too. Its ports are the nets it shares with its
parent. `add_sheet` places it as a sheet block that has one pin per port:
input ports go on the left edge, all other ports on the right.

```python
channel = Schematic("channel", libs)          # one LED channel
channel.port("IN", "input")                   # drawn with hierarchical labels
channel.power_net("GND")
r = channel.place("Device:R", "R1", "1k")
led = channel.place("Device:LED", "D1")
channel.connect("IN", r[1])
channel.connect("MID", r[2], led["A"])
channel.connect("GND", led["K"])

root = Schematic("board", libs)
root.power_net("GND")
j = root.place("Connector_Generic:Conn_01x04", "J1")
a = root.add_sheet(channel, "chan_a")         # the same design, placed twice
b = root.add_sheet(channel, "chan_b")
root.connect("CTRL_A", j[2], a["IN"])         # sheet pins connect like pins
root.connect("CTRL_B", j[3], b["IN"])
root.connect("GND", j[4])
...
root.save("board/board.kicad_sch")            # also writes channel.kicad_sch
root.verify(kicad=True).raise_for_problems()
```

* Each sheet design is written once, as `<name>.kicad_sch`, next to the
  root. Each placement is a separate instance with its own KIID path and
  page number. Two designs whose names map to the same file are an error.
* References are unique across the whole hierarchy. The first instance keeps
  the references it was given. Later instances, and other sheets that reuse
  a reference, are renumbered. In the example above, `chan_a` gets R1/D1 and
  `chan_b` gets R2/D2. In KiCad's file each symbol lists one reference per
  instance path.
* Net names follow KiCad. A net local to a sheet is `/chan_a/MID`. A net
  that leaves a sheet through a port takes the parent's name (`/CTRL_A`).
  Power nets and `global_net()` nets (drawn with global labels) are global
  by name.
* A block pin left unconnected in the parent fails strict verification.
  A port with no pin inside its sheet, a loop in the hierarchy, and two
  sheets with one name on one parent are errors.
* `power_flag()` also works on signal nets. Use it where ERC cannot see
  through a part, e.g. a regulator input fed through a filter resistor.
* `allow(code, *pins, reason=...)` accepts an ERC violation the datasheet
  calls for, e.g. two tri-state outputs that a library symbol types as
  plain outputs. `save()` runs the ERC, takes the violations of that rule
  that concern those pins and no other pin of the sheet, in every
  instance, and writes them into the root's `.kicad_pro` as exclusions
  with the reason as their comment. KiCad then shows them as excluded,
  with the reason. `verify()` lists them in `erc_allowed`, and fails if an
  allowance matches nothing. A reason is required.
* `verify()` runs from the root. It works out the intended nets of every
  instance (through sheet pins, and by name for global nets) and checks each
  one as for a single sheet. Problems are reported by sheet path
  (`/chan_b/MID`).

The test suite builds a root with a connector, a power sheet with a nested
filter sheet, and one channel design placed twice. kicad-cli gives the same
netlist and finds no ERC violation on any of the five sheets. With the
libraries configured, that includes every sheet's symbol cache.

### Making symbols

`kigen.symbol_gen` draws library symbols for parts KiCad's libraries lack.
Its input is the datasheet's pin table: each pin's number, name and KiCad
electrical type, plus the side of the box each pin goes on.

```python
from kigen.symbol_gen import PinDef, SymbolDef, box_symbol, library

ldo = SymbolDef(
    name="MY_LDO", reference="U",
    pins=[PinDef("1", "IN", "power_in"), PinDef("2", "GND", "power_in"),
          PinDef("3", "OUT", "power_out"), PinDef("4", "EN", "input"),
          PinDef("5", "GND", "power_in")],
    layout={"left": ["1", None, "4"], "right": ["3"], "bottom": ["2", "5"]},
    footprint="Package_TO_SOT_SMD:SOT-23-5",
)
open("My.kicad_sym", "w").write(library([box_symbol(ldo)]))
```

* Every pin must be placed exactly once. `None` in a side's list leaves a
  gap. An unknown electrical type is an error.
* Pins with the same name on the same side are stacked, as in KiCad's own
  libraries. The first pin stays visible and keeps its type. The rest are
  hidden and made `passive`, so they join the net by position only, never
  by name.
* Pins are placed on the 1.27 mm grid, with names facing inward.
  Reference and Value sit clear of the pins.
* `symbol_from_template(node, definition)` reuses an existing drawing,
  e.g. KiCad's MOSFET symbol. Pins are matched by name, so the template
  needs one visible pin for each name in the table.
* The same input always gives the same bytes.

In the tests, kicad-cli loads a generated library through a project
`sym-lib-table`. It reads the same nets as KiGen and reports no library
violation. As a control, a library with a moved pin must be reported as
`lib_symbol_mismatch`. KiCad does not compare pin names, so the tests
check names against the datasheet table themselves.

### Making footprints

`kigen.footprint_gen` writes `.kicad_mod` footprints from a land pattern
drawing: each pad's number, centre, size, corner radius and layers, and the
package body. Fab outline with the pin-1 chamfer, silkscreen kept 0.2 mm
clear of copper, a pin-1 mark and the courtyard (0.25 mm out, 0.01 mm
grid) are derived, after KiCad's library conventions.

```python
from kigen.footprint_gen import FootprintDef, Pad, footprint

text = footprint(FootprintDef(
    name="MY_PART", description="...", body=(2.0, 2.0),
    pads=[Pad("1", -0.75, 0, 0.3, 0.5), Pad("2", 0.75, 0, 0.3, 0.5)],
))
```

* A terminal drawn as several pieces gives each piece its pin's number;
  pieces of one terminal may touch, pads of two numbers may not overlap.
* A pad with no number is a stencil aperture and must be on `F.Paste` only
  (use `COPPER_NO_PASTE` for copper whose paste is apertures).
* `check_board()` places footprints on a minimal board with a net per pad,
  for `kicad-cli pcb drc` (`kicad_cli.run_drc_json`). The tests give pads
  of one symbol pin name one net: DRC must be clean, and must report a
  short when one piece is put on another net.

## Electrical rules check (ERC)

```bash
kigen-erc board.kicad_sch               # violations grouped by sheet; exit 1 on errors
kigen-erc board.kicad_sch --json        # the same JSON format as kicad-cli sch erc
kigen-erc board.kicad_sch --kicad       # run kicad-cli ERC too and compare
kigen-erc board.kicad_sch --compare erc.json --fail-on-warnings
```

```python
from kigen import run_erc

report = run_erc("board.kicad_sch")     # settings from board.kicad_pro
for violation in report.errors():
    print(violation)                    # ERROR pin_to_pin [/power/] at (x, y): ...
report.by_code("power_pin_not_driven")
report.to_kicad_json()                  # kicad-cli's report format
```

`kigen.erc` ports KiCad 9's `CONNECTION_GRAPH::RunERC` and `ERC_TESTER`:
the checks, their order and default severities, and the project's
`rule_severities`, pin conflict map and connection grid from `.kicad_pro`.

* **Connection checks:** multiple net names, bus/net conflicts, nets drawn
  onto a bus through an entry that are not bus members, floating
  wires, unconnected wire ends and bus entries, unconnected pins,
  no-connect flags (connected or dangling), dangling local, global and
  netclass labels (rule areas included), hierarchical label/sheet pin
  mismatches, single global labels.
* **Tester checks:** duplicate sheet names, different footprints or nets
  across units, missing units, pin-to-pin conflicts (the KiCad pin map and
  its nearest-pin heuristics), undriven inputs and power inputs, similar
  labels, same local and global names, pins of no-connect type that are
  wired, off-grid ends, four-way junctions, a label on several wires.
* **Not run:** library and footprint checks, simulation models and text
  variables. Their result depends on which libraries are installed.

**Exclusions.** Violations excluded in KiCad (saved in `.kicad_pro` as
`erc_exclusions`) are excluded by KiGen too. Each violation has
`exclusion_key`, the string KiCad saves for it: rule, marker position, the
UUIDs of its two items, and the sheet paths of the marker and items. KiGen
reproduces it for every check. Writing KiGen's keys into a project makes
kicad-cli exclude the same violations (1,643 of 1,643 on KiCad's demos, and
on every fixture).

```python
report = run_erc("board.kicad_sch")
report.violations          # active violations only
report.excluded            # excluded in the project, with .comment
report.stale_exclusions    # saved exclusions that no longer match anything
report.violations[0].exclusion_key   # paste into erc_exclusions to exclude it
```

KiCad cannot exclude a violation on a symbol pin that has no
`(pin "N" (uuid ...))` entry in the schematic, because it gives such pins a
new UUID on every load. KiGen leaves those pins without a UUID, so no saved
exclusion matches them.

Each violation keeps the sheet it is on (`violation.sheet`). KiCad's report
lists every check that does not record its item's sheet under the root sheet,
wherever the item is; `to_kicad_json()` and `violation.report_sheet` follow
that.

KiCad quirks that KiGen reproduces, each confirmed with kicad-cli:

* A shared sheet file is checked once per driver. KiCad meets the **last**
  instance in sheet order first, because an `unordered_map` iterates in
  reverse.
* Among equally good driver labels, KiCad picks the one first in the file.
* A net on a bus entry is checked against the bus members under the names
  both had before a parent sheet renamed them, so a group bus member stays a
  member after the rename.
* `bus_to_bus_conflict` (a bus label and a sheet pin or hierarchical label
  sharing no member) is never reported by KiCad 9: during ERC only the
  driver's connection is typed as a bus, so the check never sees two buses
  (probed with group and vector buses). KiGen does not report it either.
* KiCad's report merges markers that lie at *different* points the same
  distance from the origin. `CompareMarkers` compares positions with
  `VECTOR2::operator<`, which compares vector lengths. So, for example, a
  marker at (50, 100) mm disappears when another is at (100, 50) mm. KiGen
  still reports these. `compare_erc_reports` lists them as `hidden_by_kicad`,
  not as differences.

* KiCad's JSON report names items by UUID, and KiGen's names the same ones
  (`to_kicad_json()` includes them).

Known differences, where KiCad's own order is not reproducible: which of two
identical pins (same reference and number) on a net KiCad names as undriven
after an unstable sort (one demo), and which two crossing wires it names for a
label on both (R-tree order). KiCad's R-tree also decides which unit of a
partly placed multi-unit symbol carries the `missing_unit` marker. Excluded
markers loaded with the project change that order, so KiCad itself can move
such a marker to another unit, and the saved exclusion then no longer
applies.

## Connectivity: the rules KiGen implements

These are KiCad 9's rules, ported from its source (`CONNECTION_GRAPH`,
`SCH_CONNECTION`, `SCHEMATIC::CleanUp`, `NETLIST_EXPORTER_XML`) and then
confirmed with `kicad-cli`. They are not approximations.

* **Coordinates** are integers in 100 nm units (KiCad internal units) and
  matching is exact. Nothing uses a tolerance.
* **Wires connect only at their end points.** A wire ending on the middle of
  another wire is *not* connected unless a junction is there. A pin on the
  middle of a wire is *not* connected. Crossing wires without a junction stay
  separate.
* **Junctions** split wires on load, so a junction on a wire's middle connects
  everything there. Collinear overlapping wires are merged on load.
* **Labels** attach to a wire's middle (within 1 IU), but only if nothing else
  is at the label's point. A label where two wires cross joins both wires.
* **Wires and buses never connect directly.** Bus entries and bus labels do
  that job. A pin of type `no_connect` never connects to anything.
* **Net names** come from the strongest driver:
  `global label = global power pin > local label > hierarchical label > sheet pin > pin`.
  Ties are broken alphabetically. A power pin beats a local label. Local and
  hierarchical names get the sheet path prefix (`/child/SIG`). Unnamed nets
  are `Net-(R1-Pad2)`, and single-pin nets are `unconnected-(R1-Pad2)`.
* **Hierarchy**: sheet pins join hierarchical labels. A name chosen on a
  parent beats one on a child. Multi-instance sheets give per-instance nets
  and references, while global labels and power nets are shared.
* **Buses**: vectors (`D[0..7]`), groups (`CTRL{CLK EN}`) and bus aliases.
  Vector members match by index through sheets, group members by name.

### Diagnostics

| Code | Severity | Meaning |
|---|---|---|
| `unconnected_t` | warning | A wire ends on the middle of another wire without a junction, so it is not connected. |
| `pin_on_wire_middle` | warning | A pin touches the middle of a wire, so it is not connected. |
| `unattached_label` | warning | A label touches nothing. |
| `multiple_net_names` | warning | Two different names on one net. The message names the winner, worded like KiCad's ERC. |
| `junction_splits_wire` | warning | A junction on a wire's middle (see the next section). |
| `overlapping_wires` / `overlapping_buses` | warning | Collinear lines overlap (see the next section). |
| `hier_label_mismatch` | warning | A sheet pin has no hierarchical label, or the other way round. |
| `unannotated_symbol` | warning | A `R?` symbol: its pins do not name nets. |
| `pin_on_bus` | error | A pin connected directly to a bus. |
| `missing_library_symbol` | error | A placed symbol is missing from `lib_symbols`. |
| `missing_sheet_file` / `recursive_sheet` | error | Problems with the hierarchy. |
| `unresolved_text_variable` | warning | A `${VAR}` in a label that KiGen cannot resolve. |

### Schematic editor vs kicad-cli

kicad-cli 9 runs the same load-time clean-up as the editor, but it has no
schematic "holder". As a result:

* a junction or bus-entry end on the middle of a wire or bus truncates it at
  the first such point instead of splitting it, and the rest of the line is
  lost;
* overlapping wires are not merged.

In these two cases kicad-cli's netlist differs from what the editor shows and
from what *Update PCB* uses. KiGen follows the editor and emits
`junction_splits_wire` / `overlapping_wires`, so the drawing can be fixed
(split the wire, remove the overlap) and both tools agree. The `cli_*` golden
fixtures record this. Each has an "editor twin", the same circuit drawn as the
editor saves it. KiGen's result for the `cli_*` file must equal KiCad's netlist
for the twin.

`analyze_connectivity(..., cli_semantics=True)` and `run_erc(...,
cli_semantics=True)` reproduce kicad-cli instead. Use this only to compare
with kicad-cli output; `kigen-erc --kicad` and `--compare` turn it on.

## Validation against KiCad

Everything is checked against real KiCad 9 (`kicad-cli 9.0.9`), never against
hand-written expectations.

* `tests/fixtures/kicad/`: 30 small schematics, one per rule (wires,
  junctions, labels, power, rounding, orientations, multi-unit, De Morgan,
  hidden power and NC pins, STM32H753 alternate pin functions, escaping,
  hierarchy, multi-instance, buses, bus aliases). Each has a golden `.net`
  exported by kicad-cli, and `.erc.json`, kicad-cli's ERC report. Golden
  files are never edited by hand.
* `tests/test_kicad_golden.py` requires an exact match: net names, nodes,
  pin functions and pin types. `tests/test_erc_golden.py` requires the same
  ERC violations: type, severity, sheet and items.
* `pytest -m kicad` re-exports every fixture (netlist and ERC) with the
  installed kicad-cli to check the stored golden files are still current. It is skipped when there is
  no kicad-cli.
* `tools/validate_against_kicad.py DIR [--erc]`: runs the same check on any
  project. On KiCad's own `demos/` (36 projects, up to 1800 nets and 4-level
  hierarchies with bus aliases), every netlist is identical, and with `--erc`
  35 of 36 ERC reports are (see the known differences above).

kicad-cli lookup order: the `KIGEN_KICAD_CLI` variable (a path, or
`docker:kicad/kicad:9.0`), then `kicad-cli` on `PATH`, then the docker image
if it is already pulled.

To regenerate the fixtures (needs kicad-cli and the KiCad symbol libraries):

```bash
python tools/make_kicad_fixtures.py --symbols /path/to/kicad-symbols [--only NAME ...]
```

## Layout

```
src/kigen/
  sexpr.py           S-expression reader/writer
  schematic.py       KiCadSchematic: file model, library cache
  symbols.py library.py pins.py geometry.py   placed symbols, library symbols, transforms
  wires.py junctions.py labels.py global_labels.py hierarchical_labels.py items.py sheets.py
  hierarchy.py       sheet tree and instances
  connectivity.py    KiCad 9 connectivity engine and diagnostics
  netlist.py         KiCad netlist reader, exporter-equivalent view, diff
  erc.py             KiCad 9 electrical rules check, KiCad report comparison
  writer.py          schematic writer: libraries, placement, nets, sheets, verification
  symbol_gen.py      library symbols from pin tables
  footprint_gen.py   footprints from land pattern tables, a DRC check board
  kicad_cli.py       runs kicad-cli (native or docker): netlists, ERC and DRC reports; pcbnew scripts (zone fill, Specctra export)
  pcb.py placement.py   board writer, placer
  copper.py          pad, via and track copper as exact shapes
  routing.py         tracks, vias and zones; plane fanout, via stitching; Specctra design and session; Freerouting runner
  finish.py          finishing router: KiCad's connectivity, maze search with rip-up and local repair
  fab.py             Gerbers, drill, BOM and placement files from kicad-cli
  cli.py             kigen-nets, kigen-erc
tools/               fixture builder and generator, demo validator, inspector, test-library extractor
tests/               unit tests plus golden tests against KiCad (fixtures/symbols and fixtures/footprints: excerpts of KiCad's libraries)
designs/             designs built with KiGen (fc_h753_aio: the flight controller)
examples/            blank and minimal KiCad 9 schematics, KiGenTest
```
