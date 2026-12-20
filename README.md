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
| **Connectivity and net naming (KiCad 9 rules)** | **Done. The netlist is identical to KiCad's on 36/36 KiCad demo projects and 28/28 golden fixtures.** |
| Hierarchy: nested sheets, multi-instance sheets, sheet pins, buses through sheets, bus aliases | Done (same validation) |
| Connectivity diagnostics (T without junction, pin on wire, conflicting names, …) | Done |
| KiCad netlist reader and diff, `kigen-nets` CLI | Done |
| Electrical rules check (pin-type conflicts, undriven power, …) | Not started |
| Schematic generation, component selection, footprints, PCB, DFM | Not started |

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

* a junction on the middle of a wire truncates the wire instead of splitting it;
* overlapping wires are not merged.

In these two cases kicad-cli's netlist differs from what the editor shows and
from what *Update PCB* uses. KiGen follows the editor and emits
`junction_splits_wire` / `overlapping_wires`, so the drawing can be fixed
(split the wire, remove the overlap) and both tools agree. The `cli_*` golden
fixtures record this. Each has an "editor twin", the same circuit drawn as the
editor saves it. KiGen's result for the `cli_*` file must equal KiCad's netlist
for the twin.

## Validation against KiCad

Everything is checked against real KiCad 9 (`kicad-cli 9.0.9`), never against
hand-written expectations.

* `tests/fixtures/kicad/`: 28 small schematics, one per rule (wires,
  junctions, labels, power, rounding, orientations, multi-unit, De Morgan,
  hidden power and NC pins, STM32H753 alternate pin functions, escaping,
  hierarchy, multi-instance, buses, bus aliases). Each has a golden `.net`
  exported by kicad-cli. Golden files are never edited by hand.
* `tests/test_kicad_golden.py` requires an exact match: net names, nodes,
  pin functions and pin types.
* `pytest -m kicad` re-exports every fixture with the installed kicad-cli to
  check the stored golden files are still current. It is skipped when there is
  no kicad-cli.
* `tools/validate_against_kicad.py DIR`: runs the same check on any project.
  On KiCad's own `demos/` (36 projects, up to 1800 nets and 4-level
  hierarchies with bus aliases), every project is identical.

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
  kicad_cli.py       runs kicad-cli (native or docker)
  cli.py             kigen-nets
tools/               fixture builder and generator, demo validator, inspector
tests/               unit tests plus golden tests against KiCad
examples/            blank and minimal KiCad 9 schematics, KiGenTest
```
