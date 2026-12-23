# Flux API (catalog / check / generate)

For callers without the GUI: the fmp fitting program, the VCO design system and
layout generators that draw black-box cells from Flux pins. Nothing here runs
Virtuoso or EMX. Drawing styles of the two-winding structures are documented with the coplanar transformer structure pack.

- Python: `flux_api.py` (`catalog()`, `check(design, technology=None)`, `generate(design, technology)`,
  `leg_gap_range(design, technology)`)
- CLI: `flux_cli.py catalog|check|generate|leg-gap-range [--json]`
- Lengths are µm. Every geometry coordinate is on the PDK drawing grid.

## 1. Design

```json
{"model": "coplanar_transformer",
 "parameters": {"leg_placement": "same_side_paired", "crossing_style": "cross",
                "primary_turns": 2, "secondary_turns": 2,
                "primary_width": 10, "secondary_width": 10, "coupling_gap": 6,
                "terminal_gap": 12, "leg_pair_gap": 30, "inner_diameter": 110,
                "primary_center_tap": true, "secondary_center_tap": true,
                "pgs_enabled": false, "ring_enabled": false},
 "layers": {"body": "METAL5", "crossing": "METAL6", "tap": "METAL4"}}
```

- Missing parameters take the schema defaults of a new design
  (`winding_style: symmetric_interwoven`; a missing `leg_placement` is inferred
  from the turns: equal → `opposite`, differing by one → `same_side_nested`).
- Missing metals take the library defaults of that model (same-side paired keeps
  the former implicit defaults: underpass on the top metal). The TAP metal is
  filled only when the design uses it, never equal to the winding/underpass metal.
- `stored=True` (CLI `--stored`) reads the dict like a saved file: a missing
  `winding_style` then means `legacy_spiral`, as for files written before it existed.
- A former `transformer_implicit` design (also v1 files without `model`) is always
  migrated to `coplanar_transformer` / `same_side_paired` with unchanged geometry.
- `library` / `cell` are optional here.

### Leg gaps and TAP side (coplanar transformer structure pack)

| parameter | meaning | default |
|---|---|---|
| `primary_terminal_gap`, `secondary_terminal_gap` | inner-edge distance of that winding's two legs, um. A lower bound the caller needs (e.g. switched-capacitor array width + clearance). Drawn exactly, rounded **up** to the next drawable value (at most 2 grid steps), never smaller. | `null` = `terminal_gap` (nested outer pair: the nested minimum) |
| `tap_side` | `auto` (each structure's former TAP side) / `leg_side` / `opposite_side`, relative to the legs of the TAP's own winding | `auto` |
| `lateral_tap_spacing` | edge spacing between two TAP leads on one metal (two lateral lines, or two vertical leads side by side); blank = the wider TAP width; never below the PDK spacing of that metal | `null` |
| `tap_lead` | `auto` (default for new designs), per TAP: a contact more than 4 grid steps off the vertical axis (the rule is the contact position, not the turn count: in practice same-side paired, legacy_spiral and stacked windings of two or more turns, and every spiral inductor except 1 turn -- 1.5 turns has its contact off the axis and resolves to `none`) gets no lead, its pin sits on the TAP stack as with `none` (`tap_lead_resolved` `{lead: none, reason: off-axis contact}`: a lead from such a contact across the coil unbalances the tap-to-end inductance), with `tap_side: opposite_side` the former routed leads instead (still under the auto acceptance: two TAP leads closer than `lateral_tap_spacing` fail with `tap_lead_spacing`); a ground-link conflict of such a pin is a contact error (`tap_shape: stack`, no `tap_lead_infeasible`); otherwise a vertical lead on the side of the cell without legs (any winding's legs); legs on both sides, or that exit blocked: `lateral`; then all-lateral again (`tap_lateral_fallback`), then the former routed leads (`tap_routed_fallback`), else `tap_lead_infeasible`; `metrics.tap_lead_resolved` names each choice; `tap_side: leg_side` is resolved to `routed` before any check (its reason codes, e.g. `tap_side_axis_conflict`, are reported). Every fallback must also pass the lead checks: no spacing issue on a TAP lead, and two TAP leads on one metal at least `lateral_tap_spacing` apart (measured on the drawn leads); explicit `routed` ignores `lateral_tap_spacing`. Stored files import `routed`. `lateral`: from the contact a short stub to the horizontal axis (or the nearest free height, mirrored halves, warning `tap_lateral_offset`), then out of the coil to both sides on the TAP metal, a same-name pin at each end (`access_direction` `left` / `right`, one terminal, one EMX port); two TAPs on one metal at -d / +d with every stub and line >= `lateral_tap_spacing` apart (the assignment of the two lines is decided on the drawn shapes; the nearest free grid height is computed from the obstacles); no free height: `tap_lateral_blocked`. `routed`: a TAP-metal lead to the cell edge, pin at its end (former behaviour); `none`: no lead, the PCT/SCT/CTAP pin sits on the TAP stack itself (inside the via enclosure on the TAP metal, above the electrical midpoint), `access_direction: "internal"`. All models with TAPs (coplanar, stacked, differential and spiral inductors). With `none` or `lateral`, `tap_side` must stay `auto` (`tap_side_requires_routed_lead`). Use `none` when the legs must be completely clear and the top-level routing connects the TAP | `auto` (stored files: `routed`) |

Per-winding gaps apply to `symmetric_interwoven` (not to same_side_paired `direct`, whose legs interleave:
`leg_gap_direct_interleaved`); `tap_side` to `symmetric_interwoven` and `legacy_implicit`.
Example (Du-style 2:1 nested, each winding with its own array between its legs):

```json
{"model": "coplanar_transformer",
 "parameters": {"leg_placement": "same_side_nested", "primary_turns": 2, "secondary_turns": 1,
                "inner_diameter": 260, "primary_width": 16, "secondary_width": 16, "coupling_gap": 5,
                "secondary_terminal_gap": 60, "secondary_center_tap": true, "tap_side": "leg_side"}}
```

## 2. catalog()

```python
cat = flux_api.catalog()      # schema 'flux.catalog.v1'
```

Top level: `structures`, `reason_codes` (code → message), `reason_precedence`
(the order in which rules are applied: a combination reports only the first
failing one), `pin_roles`, `symmetry_tags`, `symmetry_basis`, `units`. Each structure:

| key | content |
|---|---|
| `id`, `title`, `description` | model id (`coplanar_transformer`, `stacked_transformer`, `differential_inductor`, `octagonal_inductor`) |
| `layer_roles` | metal roles (`body`, `crossing`, `tap`, `secondary`, `secondary_tap`, `pgs`, `ring`, `ground_route`) |
| `parameters` | name, label, unit, default, min, max, step, type (`float`/`int`/`bool`/`enum`), options, `applies` (`{winding_style: [...], leg_placement: [...]}`), grid note |
| `options` | coplanar only: `winding_style`, `leg_placement`, `crossing_style` with values/defaults; `new_designs` lists the styles a new design may pick, `legacy` marks compatibility styles |
| `combinations` | `structures.combination_matrix()`: every style × placement × crossing × turn class (`1:1`, `N:N` with N ≥ 2, `|dN|=1`, `|dN|>=2`), rejected rows included, with `allowed`, `reason` (code); allowed rows add `ports` (name, winding, terminal role, generic name, optional switch), `port_layout`, `center_taps` (`PCT`/`SCT` support and placement rule), `symmetry` (design intent) and its conditions, `tap_metal`, `parameters` actually used, `conditions` (dimension rules), `legacy`, `recommended`; allowed rows also carry `tap_lead_options` (`auto` / `routed` / `lateral` / `none`: pin, tap_side use, `leg_gap_clear_with_taps` with its `leg_gap_clear_scope`; also on the stacked and inductor rows), `leg_layout`, `leg_gap_clear` (bool: nothing between a winding's two legs, TAP leads aside), `leg_gap_clear_conditions`, `per_winding_leg_gap` and `tap_side_options` (below) |

`tap_side_options` (generated for the row's own turns; where the parity matters the row lists both:
opposite 1:1 `N = 1 (odd)`, opposite N:N `N even` / `N odd`, nested `n odd (e.g. 2:1)` / `n even (e.g. 3:2)`):
one entry per `tap_side` × TAP switches (`["PCT","SCT"]`, `["PCT"]`, `["SCT"]`), carrying the concrete
`primary_turns` / `secondary_turns` it was evaluated with; every entry's `allowed` / `reason` equals what
`check()` returns for that design (tested for every entry):

```json
{"tap_side": "leg_side", "taps": ["PCT", "SCT"], "allowed": false, "reason": "tap_side_axis_conflict"}
{"tap_side": "leg_side", "taps": ["SCT"], "allowed": true, "reason": null,
 "exits": {"SCT": {"side": "leg_side", "route": "vertical axis, crossing the coil"}},
 "midpoint": "exact: innermost-ring join of the two mirror arms", "symmetry": "self",
 "leg_gap_clear": {"P": false, "S": false}}
```


Example combination (abridged):

```json
{"winding_style": "symmetric_interwoven", "leg_placement": "same_side_paired", "crossing_style": "cross",
 "turns": "N:N", "allowed": true, "reason": null, "legacy": false, "recommended": true,
 "port_layout": "all at the bottom, left to right P1 P2 S2 S1; TAPs at their half-length points",
 "center_taps": {"PCT": true, "SCT": true, "placement": "half-length point of the port-to-port centreline; ..."},
 "symmetry": "mirror", "symmetry_conditions": "PCT/SCT switched alike; otherwise none",
 "tap_metal": "with a centre TAP (1:1); always for N >= 2 (inner leads)",
 "parameters": ["winding_style", "leg_placement", "crossing_style", "inner_diameter", "primary_width",
                "secondary_width", "primary_turns", "secondary_turns", "coupling_gap", "leg_length",
                "terminal_gap", "leg_pair_gap", "primary_center_tap", "secondary_center_tap", "rule_policy", "..."]}
{"winding_style": "symmetric_interwoven", "leg_placement": "opposite", "crossing_style": "cross",
 "turns": "|dN|=1", "allowed": false, "reason": "opposite_requires_equal_turns"}
```

Allowed coplanar combinations: opposite 1:1 and N:N (full), same_side_paired 1:1
and N:N cross (mirror), same_side_paired 1:1 direct (mirror), same_side_nested
|ΔN|=1 (self), legacy_spiral any turns (none), legacy_implicit 1:1 (import only,
mirror). `check()` gives the same `allowed`/`reason` as the matching catalog row
for every turn count (tested exhaustively for 1–8 turns).

The combination `symmetry` is the design intent. `generate()` measures the
drawn geometry (`symmetry.measure`) and reports
`structure_options = {..., symmetry_intent, symmetry, symmetry_basis}`:
`symmetry` is the intent degraded to what was drawn (never above it), basis
`geometry`; when it is lower the warning `symmetry_degraded` is added. `check()`
without a technology and the campaign-level `campaign.json` give the intent
(basis `design_intent`); every campaign row gives the measured label.
Both levels include the per-winding leg gaps: the intent `mirror` (paired) and `full`
(opposite) require equal effective leg gaps, and the measured label compares the drawn legs
too (they are winding centrelines), so unequal gaps give `none` / `self` either way.

## 3. check(design, technology=None, stored=False)

```python
flux_api.check(design)                    # options, combination, types and ranges
flux_api.check(design, technology=snap)   # ... plus the full geometric generation
```

Returns `{ok, errors, warnings, model, structure_options}` (with a technology also `allowed_range`, verified
exactly as `leg_gap_range` below); each error/warning is `{part, code, message, fields}`, `fields` naming the
parameters/metal roles to change. Combination errors use the reason codes of the catalog
(`tap_side_axis_conflict`, `tap_side_blocked_by_hop`, `leg_gap_direct_interleaved`, ... are reported
without a technology). A leg gap the geometry cannot draw gives

```json
{"part": "legs", "code": "leg_gap_infeasible", "fields": ["primary_terminal_gap", "inner_diameter"],
 "message": "Leg gap of winding P (primary_terminal_gap = 120.000 um) cannot be drawn exactly: this geometry allows 0.470 to 100.915 um (grid 0.005 um). ...",
 "allowed_range": {"min": 0.47, "max": 100.915, "drc_min": 0.47, "topology_min": 0.0, "grid": 0.005,
                   "winding": "P", "parameter": "primary_terminal_gap"}}
```

## 3a. leg_gap_range(design, technology, stored=False)

```python
r = flux_api.leg_gap_range(design, snap)
r['ranges']['L']   # differential inductor ('P' / 'S' with a two-winding pack): {'min', 'max', 'drc_min', 'topology_min', 'drawn', 'requested', 'parameter', 'source', 'grid', 'feasible'}
```

The gap of each winding (`P`/`S`, differential inductor `L`) the current geometry can draw exactly,
with every other parameter fixed: `min = max(drc_min, topology_min)` (`topology_min`: nested outer pair
around the inner pair, or room for a TAP lead that leaves between the legs), `max` from the coil size
(the leg must leave the outermost ring's flat edge), intersected with the input domain of the field that
sets the gap, and both ends are verified by generating the design with the end written into
`write_back_field` (the winding's own field); an end that fails moves inward by bisection on the grid
(`geometric_min` / `geometric_max` keep the unverified bounds, `verified: true`). `drawn` is the gap actually
drawn (measured between the drawn conductor edges, odd-grid widths included), `parameter` the
field that sets it (`primary_terminal_gap`, `secondary_terminal_gap` or `terminal_gap`), `source`
`explicit` / `terminal_gap` / `nested_minimum`. A larger `max` needs a larger `inner_diameter`.
`ok` is False when the design does not generate (for a gap outside its range: `leg_gap_infeasible`, the
ranges are still returned). Formulas: the coplanar transformer structure pack documentation.

Without a technology `check()` still validates every public input: the design
envelope (`model`/`structure`/`library`/`cell` strings, `parameters` and `layers`
objects, every metal a string: `invalid_design`, `invalid_layer`), every winding
parameter and every active shielding parameter (`pgs_shape`, `pgs_width`,
`ring_shape`, `ground_route_width`, ... : `parameter_type`, `invalid_option`,
`parameter_range`). Unknown parameter names and metal roles are ignored with the
warnings `unknown_parameter` / `unknown_layer_role`. `check()` and `generate()`
never raise on a bad design; `generate()` raises only for a missing/unreadable
technology.

## 4. generate(design, technology, include_geometry=True, stored=False)

Error contract: `generate()` first runs the same validation as `check()` and draws nothing when it
fails (same codes, e.g. `parameter_range` for `ground_route_width=[]`); a missing or unreadable
technology gives `invalid_technology`, and any unexpected failure while drawing is returned as
`generation_failed`. It never raises for bad input.

`technology` is a Flux technology snapshot (`flux_feasibility.save_snapshot`, schema
`flux.technology.snapshot.v1`), its path, or a technology dict (`technology.load_technology`).

Returns (schema `flux.generate.v1`):

| key | content |
|---|---|
| `ok`, `errors`, `warnings` | as check |
| `model`, `design` | normalized design including the effective metals of every used role |
| `structure_options` | `{model, winding_style, leg_placement, crossing_style, primary_turns, secondary_turns, primary_center_tap, secondary_center_tap, symmetry}` |
| `pins` | every pin, TAPs and ground pins included (below) |
| `bounds`, `grid`, `units` | |
| `metrics` | generator metrics (ring radii, crossover windows, `center_taps` with midpoint, path fraction, attach/route/pin layers, `leg_gap_range`, `tap_side`, `tap_exit_sides`, ...) |
| `leg_gaps` | measured from the drawn pins and metal, per winding: `gap` (inner edges), `clear` (no metal of any net/layer between the straight legs), `intruders`, `pins` |
| `geometry` | polygons, native vias, ports (omitted with `include_geometry=False`) |

Pin record:

```json
{"name": "PCT", "net": "P", "layer": "METAL4", "purpose": "drawing",
 "bbox": [[47.29, -182.21], [57.29, -177.21]], "center": [52.29, -179.71],
 "access_direction": "bottom", "kind": "tap",
 "winding": "P", "winding_role": "primary", "terminal": "center_tap", "generic": "PRI_CT"}
```

The pin rectangle is at the outer end of its lead, on the metal the OA writer uses
for the terminal (`evidence.verify_readback` checks name, net and layer). With `tap_lead: "none"` a TAP
pin is the via enclosure of its stack on the TAP metal with `"access_direction": "internal"`: EMX drives it
from all four sides (`emx_adapter.port_contract`), and OA gets `accessDir` top/bottom/left/right. A lateral TAP has two pins of one terminal: the OA writer names the first pin after the terminal and creates the second with a nil name (OA pin names must be unique); readback and EMX group pins by terminal. `metrics.tap_lead_resolved` is always a dict keyed by the logical TAP name (`CTAP`, `PCT`, `SCT`; `{}` without TAPs): a pin renamed in the leg/pin layout (e.g. `CTAP` -> `MY_TAP`) keeps its entry under the logical name. The OA writer draws into a private staging cell of the same library (`<cell>__tfgen_<12 hex>`), saves it, and only then moves it to the target: `ccpRename` without overwrite for a new cell, `dbCopyCellView` without overwrite into an existing cell (`allow_existing_cell`, the staging cell is then deleted). Both refuse when the target cell (or layout view) appeared meanwhile, so a cell or view another session saved under the target name is never reopened, overwritten or deleted, and its other views (schematic, symbol) are untouched. A failed write deletes only the staging cell; the target name is never touched by the cleanup, so a retry with the same name works. The readback opens the target and checks the `tfgenGeometryHash` property before verifying; readback and EMX source use the target cell name. The readback numbers every native via instance on its `VIA` row and its `VIAFIG` rows, so two arrays of one definition at one point (same net, different shape, both kept) are verified separately. `validate_geometry` rejects an identical native via array placed twice (`duplicate_via`) and checks the cuts of arrays on one cut layer near each other cut by cut: `via_cut_overlap` (overlapping or touching cuts that are not the same cut) and `via_cut_spacing` (closer than the smaller cut spacing of the two arrays, x and y spacing per direction, a diagonal pair inside the ellipse with those half-axes; with a zero spacing on one axis a diagonal pair is never a conflict). A via stack whose array would clash with a misaligned array of the same net shares that array instead (`metrics.shared_via_arrays`); a TAP stack shares only an array whose origin is within 2 grid steps of its contact, else that placement fails (paired N >= 2: `tap_midpoint_blocked`). The clash forecast used while placing TAPs and the placement itself make the same choice (`GeometryBuilder.choose_array`). `metrics.tap_stacks.<TAP>` reports the TAP via stack of every model with TAP stacks (coplanar, stacked, differential and spiral inductors; a TAP drawn on the TAP metal itself has none): `attach_layer`, `contact_via` (the array joining the winding metal, `shared` when it belongs to another stack; the paired half-length check measures this array), `stack_width`, `winding_width`, `cuts` per via level, `full_width_cuts` and `cut_ratio` (minimum drawn/full-width ratio). Paired N >= 2 tries the exact half-length point with stacks of 0.9 .. 0.5 of the width before tap_midpoint_blocked, so a TAP stack may carry fewer cuts than a full-width one: check the TAP current separately (current density or EM); Flux does not.

### Minimal example: parameters → pins for a black-box cell

```python
import json, flux_api
snap = json.load(open('examples/generic_technology.json'))   # your technology JSON or a saved snapshot
design = {'model': 'differential_inductor',
          'parameters': {'turns': 3, 'width': 8, 'spacing': 4, 'inner_diameter': 110, 'terminal_gap': 12,
                         'leg_length': 45, 'center_tap': True}}
out = flux_api.generate(design, snap, include_geometry=False)
assert out['ok'], out['errors']
for pin in out['pins']:
    print(pin['name'], pin['generic'], pin['layer'], pin['bbox'])
# bounding box of the cell: out['bounds']; metals: out['design']['layers']
```

Same from the shell:

```sh
python3 flux_cli.py generate --json --no-geometry --design examples/layout_design.json --snapshot examples/generic_technology.json
```

## 4a. Leg pins: ratio, distance from the leg root, absolute point

`design['leg_pins']` (see `leg_pins.py`) puts several named pins on a leg (at most 32 per leg); the key is
the leg id (its default pin name: `L1`, `P2`, `CTAP`, ...). Each pin gives **one** position:

| key | meaning | follows a longer leg |
|---|---|---|
| `ratio` (default 0) | distance from the leg's free end to the pin's end-side edge / leg length | scales with the leg |
| `from_root_um` | um along the leg centreline from the leg **root** (first centreline point, where the leg leaves the coil) to the pin **centre** | stays at the same physical point |
| `at: [x, y]` | pin centre in the design's own frame (um); must lie on the leg metal (at most half the leg width from the centreline); the pin is centred on its projection | stays |

`length` is the pin length along the leg (default 1 um); the pin is the full leg width, on the leg metal.
`contact` (optional): `bottom` (landing from below: four-direction pin, EMX internal port on the conductor
bottom) or `edge` (through the leg end: free end only, else `leg_pin_edge_contact`); without it the pin keeps
the former one-direction pin facing the free end (EMX snaps its label to the nearest edge).
Stored ratio designs are unchanged (same normalized rows, same geometry). A `from_root_um` / `at` pin is never
moved: one that reaches into the coil is `leg_pin_before_root`, one off the leg metal `leg_pin_off_leg`, one past
the free end `leg_pin_beyond_leg` with `leg`, `pin`, `leg_length_um` and `required_extension_um` (grid-rounded up).
`generate(design, technology, extend_legs=True)` lengthens the legs instead: it raises `leg_length` by the
largest request and regenerates (up to 4 times), adds the warning `leg_extended` and

```json
"leg_extension": {"parameter": "leg_length", "old": 80.0, "new": 115.845, "extended": true,
                  "legs": {"L1": {"old": 85.155, "new": 121.0}, "L2": {"old": null, "new": 121.0}, ...}}
```

(`legs.*.old` is known only for the legs that asked for more length). Above the parameter's maximum:
`leg_extension_limit`; a model without `leg_length`: `leg_extension_unsupported`. The placed pins carry
`position_mode` and `leg_from_root` in `geometry.ports` and `metrics.leg_pins.pins`. The GUI leg-pin editor
shows such pins at their placed position; a pin that is not edited is saved unchanged, an edited one as a ratio.

### 4b. Legs of different length (P / N, primary / secondary)

Two different things are meant by "leg length"; Flux draws them differently.

1. **One design (`generate`, `leg_pins`)**: the metal legs of a design follow the single parameter `leg_length`
   (`metrics.leg_pins.legs`: equal for every leg of an equal-leg model such as the differential inductor; the
   generators measure from different roots, so a stacked transformer's two windings come out as e.g. 85 and 96.51 um
   and an octagonal inductor's two legs as 94.01 and 84 um -- fixed by the model, not choosable per leg); the per-winding gaps (`primary_terminal_gap`, ...) move legs
   sideways, not along. `leg_pins` can therefore make the **pins** (EMX ports) sit at different distances on equal
   metal legs: give each leg its own `from_root_um` (or `at`), e.g. P pin 30 um and N pin 60 um from the root. The
   metal beyond a pin stays (a dangling stub: it is part of the EMX structure), a pin cannot be trimmed back. Set
   `leg_length` to the longest leg needed (or use `generate(..., extend_legs=True)`, which lengthens **all** legs).
   `x_span_um`, `path_um`, `root_box` and `farthest_point_y_um` are not `leg_pins` keys: they are interface
   (`active.legs`) fields, see 2.

   ```json
   {"model": "differential_inductor", "parameters": {"leg_length": 80},
    "leg_pins": {"L1": [{"name": "P_PIN", "from_root_um": 30, "length": 2}],
                 "L2": [{"name": "N_PIN", "from_root_um": 60, "length": 2}]}}
   ```

2. **Metal legs of different length**: only through the leg stage -- `passive_generate(cls, structure, params,
   legs={std port: {'length': L, 'pins': [...]}})` (straight, per port;
   or `{'path': [...], 'width': w}` for a polyline) and, the same machinery underneath, `generate_assembly` `instances[].legs` / the interface
   `active.legs` (`path_um` from the root to the free end with 0/45/90 degree turns, or `x_span_um` + `root_box` +
   `farthest_point_y_um` for a straight leg). Every port gets its own length and width, so P and N of an
   inductor, or the primary and secondary legs of a transformer, may differ freely; `legs[].length_um` reports what
   was drawn and the leg pins are placed on each leg (`ratio` 0 = free end). The leg stage needs a technology
   and the coil is drawn with the shortest stub (`leg_length` at its minimum); the legs are re-drawn from the coil
   terminal. `quick_model(legs={std port: {'length_um': L}})` already takes per-port lengths for the model side.

   ```python
   flux_api.passive_generate('inductor', 'differential_inductor', {}, technology=tech,
       legs={'P': {'length': 60, 'pins': [{'name': 'P_PIN', 'ratio': 0, 'length': 2}]},
             'N': {'length': 120, 'pins': [{'name': 'N_PIN', 'ratio': 0, 'length': 2}]}})
   ```

   Not supported: different metal leg lengths inside a plain `generate()` design (one `leg_length`). Supporting
   it would need a per-leg length parameter family (e.g. `leg_length_p` / `leg_length_n`, per winding for
   transformers) in the model schemas (`structures.py` / the coil generators `coplanar_*`, `stacked`, differential
   inductor), the `leg_extension` logic, the digest and the registry `leg_fields`; not done.


### Contract 14/15 additions
- `instances[].legs.<leg>`: `path` (TOP frame, root to free end, 0/45/90 degree turns), `width` / `min_width`,
  `max_root_bridge_um` (default 0: the new leg must overlap the kept coil-side stub; with a bridge the first segment
  may be extended back into it). The replaced leg is removed except its coil-side part up to the new leg.
  `transition` per redrawn leg: stub / leg width, lateral offset, bridge, kept stub length.
- Declared rectangles (`bbox_top`, interface `bbox` / `rects`): one pin figure per rectangle, exactly there, on the
  metal of the named leg only.
- `instances[].pgs_riser` `{to, layer, width, pin_length}`: PGS_GND lead from the PGS centre (a small via stack from
  the PGS metal) along the coil axis; PGS_GND is on the riser metal at its end (`layer`, else the design's
  `ground_route` metal; the TOP draws the stack to its ground ring).
- Rings: `gaps` (rectangles, optionally `{bbox, layer}`) cut the frame (contract 15(c)); covered leg crossings are not
  reported.
- `options.report_conflicts`: ring / Active conflicts go to `conflicts` (pre-assembly).
- `--uniform-sources` is added (merged into the caller's `options_text`) whenever the EM cell has internal (bottom)
  ports; it acts on every port region of the run, edge ports included. `--bottom` is managed (not a user option).
- nport metadata: `inputs_fingerprint` (geometry, rings, points, port contract), `solver` (process / layer map /
  executable hashes, tool version, command line, frequencies, port definitions, time-stamp-free GDS hash),
  `solver_fingerprint`, `fingerprint` (both); `em.ring_hash` is the hash of the context rings.
- Hashes: `passive_top.digest` is the canonical section hash (every float on 0.005 um, ints kept).

## 5. Pin names and roles

| Flux pin | Winding | Terminal | Generic | Typical design-system name |
|---|---|---|---|---|
| P1 | primary (P) | positive end | PRI_P | P / LP+ / D+ (drain side of Guo) |
| P2 | primary (P) | negative end | PRI_N | N / LP− / D− |
| PCT | primary (P) | centre tap | PRI_CT | CT / DCT (Guo: to HEAD) |
| S1 | secondary (S) | positive end | SEC_P | P / LS+ / G+ (gate side of Guo) |
| S2 | secondary (S) | negative end | SEC_N | N / LS− / G− |
| SCT | secondary (S) | centre tap | SEC_CT | CT / GCT (Guo: to VDC) |
| L1 | inductor | positive end | P | P |
| L2 | inductor | negative end | N | N |
| CTAP | inductor | centre tap | CT | CT |
| GND_PGS, GND_RING | — | ground | GND | GND (connect in the parent; the two are separate conductors) |

Which winding the caller uses as drain/gate (or Du's resistor between PCT and SCT,
Murphy/Lim's tied taps) is the caller's choice: Flux only fixes P/S, 1/2 and CT.
The coupling sign between P1→P2 and S1→S2 depends on the drawing style; take it from
EMX (`k` sign) or `metrics.winding_sense` (opposite), not from the pin names.

Where the pins are:

| Style | Pins |
|---|---|
| opposite N:N | P1 (right) P2 (left) at the bottom, S1 (left) S2 (right) at the top; PCT/SCT on the vertical axis (even N: SCT top, PCT bottom; odd N reversed) |
| same_side_paired cross | P1 P2 S2 S1 left to right at the bottom; TAPs exactly at their half-length points for N ≥ 2 (else error `tap_midpoint_blocked`; 2:2: PCT right of S1, SCT left of P1; 3:3: PCT/SCT at the top corners); 1:1: at the top, measured from the drawn winding arms. The receipt gives `tap_ratios` and the ratio must be in 0.47–0.53. `tap_side` never moves the TAP contact: a TAP sent to the other side, or whose straight exit would land between a winding's legs, runs sideways to outside the coil and then outside it, so its pin is never between a winding's legs |
| same_side_paired direct (1:1) | P1 S2 P2 S1 at the bottom |
| same_side_nested | both pairs on one side, the smaller winding's pair nested inside; TAPs on the vertical axis (a TAP on the leg side lies between the inner pair's legs) |
| legacy_spiral | P1 P2 at the bottom, S1 S2 at the top |
| stacked | P1 P2 at the bottom, S1 S2 at the top (return metal); PCT on `tap`, SCT on `secondary_tap` |
| stacked same_side_paired | P1 P2 S2 S1 at the bottom (primary pair left, wound clockwise from P1; secondary right, counter-clockwise from S1, as coplanar paired); pins at `primary_terminal_gap` / `secondary_terminal_gap` / `leg_pair_gap` (blank: straight from the slots) |
| stacked same_side_nested | S2 P2 P1 S1 (`nested_outer: secondary`) or P2 S2 S1 P1 (`primary`) at the bottom; both windings counter-clockwise from terminal 1; pins at the per-winding leg gaps |

## 6. Campaign metadata

EMX campaigns record the drawing style explicitly so fmp can group model packs:
`campaign.json` → `structure_options`; every row → `structure_options`; every
manifest record (`flux.emx.manifest.v1`) → `structure_options` (reserved key).

```json
"structure_options": {"model": "coplanar_transformer", "winding_style": "symmetric_interwoven",
  "leg_placement": "same_side_paired", "crossing_style": "cross", "primary_turns": 2,
  "secondary_turns": 2, "primary_center_tap": true, "secondary_center_tap": true,
  "tap_side": "leg_side", "primary_terminal_gap": 60.0, "secondary_terminal_gap": 60.0,
  "symmetry_intent": "mirror", "symmetry": "mirror", "symmetry_basis": "geometry"}
```

`tap_side` is null for legacy_spiral; `primary_terminal_gap` / `secondary_terminal_gap` are the
requested values (null = `terminal_gap`, nested outer pair: the nested minimum; null for legacy styles).

## 7. CLI

```
python3 flux_cli.py catalog [--json]
python3 flux_cli.py check    --design FILE|- [--snapshot S] [--stored] [--json]
python3 flux_cli.py generate --design FILE|- --snapshot S [--no-geometry] [--stored] [--json]
python3 flux_cli.py leg-gap-range --design FILE|- --snapshot S [--stored] [--json]
```

`leg-gap-range` prints `flux_api.leg_gap_range` (`{ok, ranges, errors, warnings}`; exit 1 when the design
itself does not generate, the ranges are printed anyway).

`--design` accepts a design dict or a `tfgen.design.v2` file. Exit status 0 = ok,
1 = design errors (listed), 2 = unreadable input (missing file, invalid JSON,
missing/unreadable snapshot). With `--json` every outcome is one JSON object
`{ok, errors, warnings, ...}` on stdout — bad input included (`invalid_input`
with exit 2), never a traceback: a wrong `tfgen.design.v2` envelope (`design` not an object, a file
that is not a JSON object) and argparse usage errors (missing `--design`, unknown option or command)
are reported this way too. A `tfgen.design.v2` envelope is checked first even when the file also has a top-level
`model`. All JSON output is strict (`allow_nan=False`): non-finite numbers are written as `null`. Input is strict too: bare `NaN` / `Infinity` in a design or snapshot file and an unsupported `schema` (only `tfgen.design.v1` / `tfgen.design.v2`) are `invalid_input` with exit 2. For batch feasibility over many
designs (JSON lines) `flux_feasibility.py` remains available.

## 8. Passive_TOP assembly: generate_assembly(assembly, technology)

Several Flux designs in one cell (all magnetics + legs + PGS, "Passive_TOP"), and a separate EM cell that adds the
context rings as EM context. Module `passive_top.py`. Runnable on the synthetic technology of this repository:

```python
import json, flux_api
tech = json.load(open('tests/fixtures/generic_a.json'))
tank = {'model': 'differential_inductor',
        'parameters': {'turns': 2, 'inner_diameter': 120, 'width': 10, 'spacing': 3, 'leg_length': 80,
                       'terminal_gap': 20, 'center_tap': True, 'tap_lead': 'routed',
                       'pgs_enabled': False, 'ring_enabled': False}}
tail = {'model': 'differential_inductor',
        'parameters': {'turns': 1, 'inner_diameter': 60, 'width': 6, 'spacing': 3, 'leg_length': 40,
                       'terminal_gap': 12, 'center_tap': False, 'pgs_enabled': False, 'ring_enabled': False}}
asm = {'schema': 'flux.assembly.v1', 'cell': 'PASSIVE_DUT',
       'instances': [
           {'name': 'IND_TANK', 'design': tank, 'origin': [0, 0], 'orientation': 'R0',
            'leg_pins': {'L1': [{'name': 'TANK_P__B0', 'from_root_um': 25, 'length': 2},
                                {'name': 'TANK_P__GM', 'from_root_um': 75, 'length': 2}],
                         'L2': [{'name': 'TANK_N__B0', 'at_top': [15.0, -103.0], 'length': 2},
                                {'name': 'TANK_N__GM', 'at_top': [15.0, -153.0], 'length': 2}],
                         'CTAP': [{'name': 'TAP__CT', 'ratio': 0.0, 'length': 2}]}},
           {'name': 'IND_TAIL', 'design': tail, 'origin': [0, 260], 'orientation': 'MX',
            'leg_pins': {'L1': [{'name': 'SN__GM', 'ratio': 0.0, 'length': 2}],
                         'L2': [{'name': 'SN__VSS', 'ratio': 0.0, 'length': 2}]}}],
       'ring': {'outer': [[-170, -230], [170, 380]], 'width': 10, 'layer': 'M9'}}
out = flux_api.generate_assembly(asm, tech)
assert out['ok'], out['errors']
print([pin['name'] for pin in out['pins']])
```

### Input
- `instances[].design`: an ordinary Flux design; `origin` (on the drawing grid) and `orientation`
  (`R0 R90 R180 R270 MX MY MXR90 MYR90`, Cadence meaning: an instance point p is drawn at origin + M p).
  R90-type orientations swap via rows/columns and need square cuts and symmetric enclosures (`assembly_rotation_via`).
- `instances[].leg_pins` replaces the design's `leg_pins` per leg (section 4a); a connection point gives `at_top`
  (pin centre in the cell frame), optionally `layer` (checked against the leg) and `contact`. `extend_legs` as in
  `generate(..., extend_legs=True)`: only at the free end, beyond the farthest point.
- `rings` (`ring` = one ring of role `gnd`): TOP context rings, never part of Passive_TOP; their metals are given by
  the caller or the technology file; `role` `gnd` (ground ring)
  or `vdd_ac_ground` (supply ring, a second AC ground), `outer` (or `inner`), `width`, `layer`/`layers`, `pin`
  (default `GND_RING` / `VDD_RING`), `net`, `encloses` (default true). No vias between rings.
- `options`:

| option | values | meaning |
|---|---|---|
| `contract` | false / true | hierarchy contract mode (normally set by an interface-file reader): the signal ports are exactly the declared connection points (undeclared default pins such as L1/L2/CTAP are dropped: `no_connect`), connection points land from below unless `contact` says otherwise, defaults `reference: local`, `constraints: "contract"` |
| `reference` | `fixed` / `local` | `fixed`: every ground conductor is a fixed ground pin (0 V with the proc stack-bottom), ports single-ended to the stack bottom. `local` (contract): every port returns to the GND ring pin (`local_returns`); the PGS (`pgs_ground: ring`) and the VDD ring carry the GND ring label, which EMX joins, so they are tied to that one reference and present in the port definitions. Needs a `gnd` ring |
| `pgs_ground` | `ring` / `port` | PGS tied to the reference (above) or a driven port |
| `pgs_pins` | `merged` / `per_instance` | Passive_TOP PGS pin: one `PGS_GND` (contract 10.6) or `<instance>__PGS_GND` |
| `ring_pins` | `separate` / `merged` | `fixed` only: one ground pin per ring or one `GND_RING` |
| `shared_ground_nets` | list | ring nets allowed to equal another net (else `assembly_net_alias`) |
| `point_tolerance_um` | 0.005 | a connection point must be drawn at its point in both coordinates within this |
| `check_spacing` | true | same-layer spacing/shorts between instances and rings |

- `constraints` (hierarchy contract 13.2; `"contract"` = the layer groups the technology file declares in `contract_constraints`, example: `examples/generic_technology.json`; without that declaration the leg-layer and leg-shadow rules are not applied and contract mode warns `assembly_no_leg_layer_rules`):
  `leg_layers` (signal legs only on these; a leg elsewhere warns `assembly_leg_layer`; a TAP lead elsewhere warns `assembly_tap_lead_layer`),
  `leg_shadow_layers` (no Passive shape or via metal with area inside a leg's metal footprint beyond its winding:
  `assembly_leg_shadow`), `keepouts` (`[{layer, bbox, name}]`, any shared area: `assembly_keepout`), `passive_areas`
  (declared Passive areas; other Passive metal in a leg footprint should lie inside one; otherwise it warns `assembly_undeclared_area`),
  `min_leg_width` (`assembly_min_leg_width`). Overlaps are shared areas of the actual shapes (> 1e-6 um^2), so
  touching shapes are not reported.

### Output (`flux.assembly.result.v1`)
`ok`, `errors`, `warnings`, `cell`, `grid`, `options`, `constraints`;
`geometry` = Passive_TOP (magnetics only, nets `<instance>_<net>`), `geometry_hash` (canonical, canonical
hash rule), `oa_geometry_sha256` (the OA writer's `tfgenGeometryHash`); `pins` / `ports` (Passive_TOP
pins: signals in port order, PGS grounds; each pin `name`, `net`, `layer`, `bbox`, `center`, `access_direction`,
`contact`, `kind`, `role`, `instance`, `leg`, `from_root_um`, `driven`); `instances[]` (`name`, `model`,
`center_tap`, `no_connect`, `origin`, `orientation`, `design` as drawn, `leg_extension`, `geometry_hash`,
`placed_hash`, `bounds` (everything the magnet draws: coil, legs, stubs, CT lead, PGS, PGS_GND lead), `coil_bounds`
(the winding itself only: no legs, stubs, transitions, TAP / CT leads, side return lines (legacy_spiral: the winding turns), PGS or PGS_GND lead; what the TOP sizes the
rings from), `legs` with `width`, `length_um`, `root`, `free_end`, `centerline`); `rings`, `ring`
(the gnd ring), `ring_hash` (gnd + vdd rings), `ring_geometry`; `points` (declared connection points);
`em` (`geometry` of the EM cell, its `ports`/labels, `signals`, `grounds`, `protocol`, `return_map`, `bottom`);
`em_fingerprint`; `reference` (text).

Errors: instance errors keep their code with `instance` set; `assembly_pin_conflict`, `assembly_pin_moved`,
`assembly_point_layer`, `assembly_short`, `assembly_spacing`, `assembly_via_cut_*`, `assembly_ring_enclosure`,
`assembly_ring_leg_cross`, `assembly_net_alias`, `assembly_ring`, `assembly_origin`, `assembly_orientation`,
`assembly_option`, `assembly_instance_name`, `assembly_invalid`, the constraint codes above; unexpected failures
`assembly_failed`.

### Port types (EMX)
A leg pin's `contact` (section 4a) chooses its EMX port: `bottom` = a landing from below (Active via stack): a
four-direction pin, which EMX makes an internal port the size of the rectangle centred on it, attached to the
conductor bottom (`--bottom=<pin>`); `edge` = through the leg's end section (edge port, free end only); none = the
former one-direction pin whose label EMX snaps to the nearest edge (single designs unchanged).

### Native steps

```python
import passive_top, emx_adapter
passive = passive_top.write_oa(out, library, ctx, cell='PASSIVE_DUT')   # Passive_TOP: no rings; pin-purpose
                                                                            # rectangles + labels added (annotate_pins)
gds, audit = passive_top.export_gds(library, passive['cell'], out['geometry'], ctx, run_dir)   # formal GDS with pins
em_cell = passive_top.write_em_cell(out, library, ctx, passive)              # <cell>_EM: instance + rings + labels
job = passive_top.prepare_emx(passive, em_cell, out, ctx, overrides=emx_settings, run_dir=d)
emx_adapter.run_job(job, ctx['runtime'])
meta = passive_top.nport_metadata(job, out)        # flux.assembly.nport.v1, includes the EM input fingerprint
rows = passive_top.pair_metrics(job['outputs']['touchstone'], meta, [("TANK_P__GM", "TANK_N__GM")],
                                couplings=[(("TANK_P__GM", "TANK_N__GM"), ("SN__GM", "SN__VSS"))])
```

The native steps need Virtuoso and EMX (not run offline). `prepare_emx` refuses a Passive_TOP or EM cell from a
different assembly. The default EMX grid includes DC and steps of 0.5 GHz through 30 GHz, 1 GHz through 60 GHz and
5 GHz above; `emx_frequencies(extra_hz, base_hz, f_max_hz)` builds it for low-level callers, and an explicit
`frequencies_hz` replaces it.

Every assembly nport deliverable carries `nport_checks` (`python nport_checks.py DIR [--pair P N] --band GHZ ...`,
writes `nport_checks.json` / `.md`). Repeat `--pair` for multiple comparisons, or omit it
to use the recorded winding-role pairs. The reports cover passivity (min eig(I - S^H S) >= -1e-6, numpy, every point), the passivity /
causality messages of Spectre reading the file, and the fundamental-band Q / L error of the pin pair (CT / TAP
AC-grounded, others open) between the nport itself and a Spectre AC on it.  Post-layout simulation reads nports with
Spectre's default reading (`interp=linear`), never `bbspice`, and the checks use the same reading; when Spectre is
not available (`TFGEN_SPECTRE`, the local wrapper, PATH) the causality and Q comparison are skipped and the report
says so.  Spectre runs with the same Cadence environment discovery as the EMX / Virtuoso children
(`runtime_config.cadence_env_file`: `TFGEN_CADENCE_ENV`, else `flux_config.sh`'s `TFGEN_CADENCE_ENV`), with no
default script; the report records the script used
(`spectre.environment`), and a failed run without any script says so (a license error is the likely cause).  `nport_checks` resolves DIR to an absolute path, never deletes an earlier `spectre_default` before a new
run has succeeded, marks singular samples (ideal open / short) as skipped, always writes the passivity report, and
exits 2 when no requested band frequency gives a comparison (off grid or singular).
`nport_metadata`: per port `index` (SNP order), `name` (= Passive_TOP pin and OA terminal), `instance`, `leg`,
`from_root_um` (every leg pin, end pins included), `emx_port` (`edge`/`internal`), `contact`, `center`, `layer`;
`grounds`, `instances` (`model`, `center_tap`, `no_connect`, legs with `width_um`, `length_um`), `ground_protocol`,
`return_map`, `reference`, `assembly_hash`, `ring_hash`, `fingerprint` and `fingerprint_inputs`.

### EM input fingerprint
`passive_top.em_fingerprint(passive_hash, ring_hash, points, em_contract)` (canonical sha256) covers the
Passive_TOP geometry as written, the context rings, the declared connection points and the port contract (order,
grounds, protocol, return map, bottom contacts). It is computed from the extraction itself (`job_fingerprint`: the
saved OA geometry, the EM cell rings, the job's port contract) and from the result (`em_fingerprint`);
`write_passive` refuses an nport whose fingerprint differs.


## 9. Passive classes: registry, class space, structure switch, coil / leg stages (contract section 27, draft)

Every structure belongs to one **class**. The class fixes the standard ports and the targets; the structure maps
them to its Flux pin IDs. Modules: `passive_registry.py` (data + matching / switching), `passive_generic.py`
(coil and leg stages, interface assembly), `gds_stream.py` (dry-run GDS writer).

| class | main ports | optional | targets |
|---|---|---|---|
| `inductor` | `P` (`L1`), `N` (`L2`) | `CT` (`CTAP`) | `L`, `f0`, `Q_min`, `srf_min`, `area` |
| `transformer` | `P1`, `P2`, `S1`, `S2` (same pin IDs) | `PCT`, `SCT` | `L1`, `L2`, `k`, `f0`, `Q_min`, `srf_min`, `area` |

`P1` and `S1` carry the dot. Shared by both classes: `pgs` {`enabled`, `extent`, `width`, `spine_width`,
`spacing`, `shape`, `connect_ring`} and `ring` {`enabled`, `extent`, `width`, `shape`, `ground_route_width`}
(mapped onto the Flux `pgs_*` / `ring_*` parameters), and the legs (Active fixes them in the interface).

```python
flux_api.passive_registry()          # flux.passive.registry.v1
flux_api.passive_space('inductor', prior={'differential_inductor': 3}, layout=None)   # flux.passive.space.v1
flux_api.passive_generate(cls, structure, params, legs=None, pgs=None, ring=None, technology=None, layers=None,
                          name='MAGNET', include_geometry=True)                       # flux.passive.generate.v1
flux_api.switch_structure(magnet, new_structure, technology=None, mode='footprint', iface=None, memory=True,
                          overrides=None)                                             # flux.passive.switch.v1
flux_api.passive_assemble_interface(iface, technology, legs=True, reroot=False)
```

**Registry entry** (per structure, everything structure-specific lives in `passive_registry.STRUCTURE_DATA`):
`class`; `ports` {std: {pin, winding_role, terminal, optional, switch}} (derived from the catalog pin roles);
`parameters` (optimizer variables: `continuous` / `integer` / `grid` with `step` / `categorical` with `values`,
`min` / `max` from the catalog, `condition` = the catalog `applies` rule); `leg_fields` (parameters that place the
leg terminals: `terminal_gap`, `leg_length`, per-winding gaps); `aliases` (own name -> canonical name, e.g. the
stacked `coupling_gap` is `secondary_offset`); `port_layouts` [{id, ports {std: [side, order]}, when (predicates),
set (parameters that select it)}]; `size_model` (`spiral` / `interleaved` / `stacked`: outer half width from the
parameters; `generate()` measures `metrics.body_extent`); `layer_sets` (metal roles by position from the top of
the stack, -1 = top metal); `switch_candidates`; `feasibility` (static: `check`; geometric: `generate`);
`model_pack` {id, status}; `symbol_shape`.

**Space**: `structure` is categorical with normalized `weights` (from `prior`, default uniform); `conditional`
holds one subspace per structure, active when `structure` equals it; `shared` holds the PGS / ring variables.
`layout` (a signature from `passive_registry.signature`, i.e. the sides and order Active fixed for the legs) keeps
only the layouts that can produce it (with the orientation `move` they need) and narrows categorical variables.

**Switch** keeps name, role, origin, `class`, `ports`, `port_map` (translated pin by pin through the standard
ports), `targets`, `design_l_nh`, pgs / ring and the shared layer roles. It picks the first new-structure layout
whose signature, after an orientation move (`R0`, `MY`, `MX`, `R180`, composed with the magnet orientation), equals
the current one -- every main port keeps its side and its order; a mirror keeps the P1 / S1 dot relation. Then
canonical parameters are copied, `inner_diameter` is fitted (`footprint`: outer half width never above the old one;
`mean_diameter`), with a technology `terminal_gap` / `leg_length` are fitted so the leg terminals stay where Active
planned them (`terminal_match` reports the residual), and the switch candidates are generated in order until one
draws. Optional ports in use (port_map, connection points, switch on) stay on. `memory`: the magnet keeps
`alternatives` {structure: {design, orientation}}; switching back restores that design and orientation exactly.
With `iface` the magnet is assembled in the interface (`reroot='auto'`) and `interface_ok` / `active_requests`
(TAP landings the Active side has to move: `tap_landing_moved`, proposed box / point / layer) are reported.
Codes: `unknown_structure`, `class_mismatch`, `no_compatible_port_layout`, `no_feasible_candidate`,
`same_structure` (warning). Never raises (`switch_failed`).
A port layout may also carry `sense` (`same` / `opposite`: whether the two windings run the same way from terminal 1;
a switch only offers layouts with the old layout's sense, so the coupling keeps its sign at the fixed terminals --
coplanar paired is `opposite`, opposite and nested are `same`), `fit` {leg field: measure} (the leg fields fitted
instead of `terminal_gap`: `['span', winding]` the centre distance of the winding's two legs, `['pair_gap', w1, w2]`
the least centre distance between their legs; the generator reports the effective values in `metrics.leg_gaps`) and
`drop` (fields not carried into that layout). `layout_of` returns the most specific matching layout (most `set`
entries). Stacked same-side layouts: `leg_placement` `same_side_paired` / `same_side_nested` (+ `nested_outer`)
put all four legs below the coil on the crossing metal. The slots stay within the innermost octagon's bottom flat:
when the requested legs fit there (and the windings' terminals keep pad + clearance apart on the via-chain metals) the
slots are the legs; else the slots are packed around the axis (the leg gap, else `terminal_gap`, narrowed to the largest that fits) and
the legs jog sideways on the crossing metal below the outer landings, one level per depth of `structures.fan_depths`
(`metrics.same_side_legs`: `straight`, `slot_gap`, `ends`, `pins`, `jog_levels`). Errors: `terminal_slot_room`,
`leg_fanout_crossing`, `terminal_spacing`. du (coplanar paired 1:1) and lim (coplanar nested 1:2) switch to these;
the legs keep their x exactly, the roots sit below the stacked via landings (`terminal_match.root_um`), which the
Active re-plan absorbs.

**Coil and legs are two stages**: `passive_generate(..., legs=None)` draws the coil body with the shortest leg
stub (`leg_length` at its minimum) and no leg pins; `legs={std: {length} | {path, width?, min_width?}, pins?}`
attaches the legs to the coil terminals through the Passive_TOP assembly (same legs, pins and checks as the
interface flow). `passive_assemble_interface(iface, tech, legs=False)` places every magnet's coil body (pins
renamed `<magnet>__<std port>`); `legs=True` is `assembly_from_interface` in contract mode; `reroot=True` /
`'auto'` moves the root of a redrawn leg along its first segment onto the new coil terminal (`'auto'`: only legs
that fail with `assembly_leg_disconnected` / `assembly_leg_over_coil`).

**Interface** (`assembly_from_interface`, `em_dependency`, `constraints`, `check_constraints`,
`contact_strip_clearance`, `leg_paths`): a magnet may be written in the section 27 form (`class`, `structure`,
`params`, `layers`, `pgs`, `ring`, `ports`, `targets`, `alternatives`) next to or instead of `design`; both
present must agree (`magnet_design_mismatch`). Active legs / connection points may name standard ports
(`flux_interface.standard_legs` resolves them). em_dep v6 is unchanged: a former file hashes bit for bit as before,
a new-form magnet hashes its resolved design (targets / ports / class are no EM input). `write_passive` restates
the section 27 fields only for magnets already written in that form.

`gds_stream.write(path, cell, geometry, layer_map, pins)` writes a dry-run GDS (polygons, via enclosures, pins with
text); `gds_stream.default_layer_map(technology)` maps metals by `layers[].number`. The signed-off stream still
comes from Virtuoso (`passive_top.export_gds`).

## 11. External UI integration (外部 UI 接入，VCO Design Studio)

Everything a structure-selection UI needs, without the Flux GUI, Virtuoso, OA or a PDK:

```python
flux_api.version()                         # flux.version.v1: which Flux the UI talks to
flux_api.catalog()                         # + form metadata, semantics and catalog()['version']
flux_api.form_rules(structure_id)          # flux.form_rules.v1: one structure's complete form
flux_api.eval_rule(expr, values, defaults=None)   # reference evaluator of the rule expressions
flux_api.check(design)                     # unchanged: option / range / combination errors
flux_api.sketch(design, technology=None)   # flux.sketch.v1: offline drawing (nominal stack without a PDK)
```

### 11.1 Installing and importing

Place the complete Flux directory (this repository) as a folder named `flux` inside the calling tool's installation,
e.g. `<tool>/flux/flux_api.py`. Flux modules import each other by plain module name, so add **that folder** (not its
parent) to `sys.path`; there is no package `__init__`:

```python
import sys
from pathlib import Path
FLUX = Path(__file__).resolve().parent / 'flux'        # <tool>/flux
if str(FLUX) not in sys.path:
    sys.path.insert(0, str(FLUX))
import flux_api
print(flux_api.version()['commit'])
```

Requirements and guarantees (tested in `tests/test_ds_ui_api.py`, `ExternalImportTests`, from an empty temporary
working directory in a child process): Python >= 3.7 standard library only; importing `flux_api` and calling
`version`, `catalog`, `check`, `sketch` (nominal and with a technology file) and `form_rules` loads no `tkinter`,
no `matplotlib` and none of the OA / Virtuoso modules (`cadence`, `runtime_config`, `cell_lifecycle`, `app`,
`emx_*`); nothing is written into the caller's working directory and no temporary file or directory is left
behind. No `DISPLAY` is needed. Module names Flux puts on `sys.path` are generic (`geometry`, `technology`,
`structures`, `backend`, ...): the caller must not have its own top-level modules of these names. `version()` runs
`git rev-parse` / `git status` in the Flux folder and trusts git only when its top level is the Flux folder itself,
so a `flux` folder inside another repository never reports that repository's commit; otherwise it reads the
`VERSION` file a packager writes (`flux_version.py`).


### 11.2 version()

```json
{"schema": "flux.version.v1", "commit": "<40-hex commit of the Flux checkout>", "dirty": false,
 "source": "git", "catalog_schema": "flux.catalog.v1",
 "catalog_sha256": "<sha256 of the catalog body>", "em_dep_version": null}
```

| key | meaning |
|---|---|
| `commit` | `git rev-parse HEAD` of the Flux folder when that folder is the top level of its own checkout; else the `VERSION` file (`{commit, dirty, source, release}`, written by a packager with the same rule: a source inside a parent repository gets `commit: null`, `source: unknown`); else `null` |
| `dirty` | tracked files modified (`git status --porcelain --untracked-files=no` not empty); `null` when unknown |
| `source` | `git` / `VERSION` / `unknown` (`release` added from the `VERSION` file; a `VERSION` file without a commit is `unknown`) |
| `catalog_sha256` | sha256 of `json.dumps(catalog without 'version', sort_keys=True, separators=(',', ':'), ensure_ascii=False)` in UTF-8 (`flux_api.catalog_sha256`). Cache key for catalog / form rules: any change of labels, rules, defaults or ranges changes it |
| `em_dep_version` | em_dep hash scheme of the interface-file module; `null` in this edition (module not included) |

`catalog()['version']` holds the same object; `form_rules()['version']` too.

### 11.3 Rule expressions (flux.rule_expr.v1)

One small JSON expression language is used for every rule (`enabled_when`, constraint `when` / `require`).
DS evaluates it generically; `flux_api.eval_rule` is the reference implementation (also `catalog()
['expression_syntax']`).

```
Expr    := true | false | {"all": [Expr, ...]} | {"any": [Expr, ...]} | {"not": Expr} | Compare
Compare := {"param": NAME, OP: Operand} | {"term": Term, OP: Operand}        exactly one OP key
OP      := "eq" | "ne" | "lt" | "le" | "gt" | "ge" | "in" | "not_in"
Operand := Literal | Term-object | [Literal, ...]                            list only for in / not_in
Term    := Literal | {"param": NAME} | {"abs": Term} | {"sub": [Term, Term]}
         | {"min": [Term, ...]} | {"max": [Term, ...]} | {"mod": [Term, Term]}
Literal := null | true | false | number | string
```

Evaluation:

- **Values**: the design's parameters; `form_rules().defaults` (= catalog defaults) fill **only parameters the
  design does not have** -- a present value, hidden or `null`, is never replaced. `{"param": X}` of an unknown name
  is `null`.
- **Normalization by type first** (DS must do it before evaluating; `flux_api.form_values` /
  `eval_rule(..., types=form_rules().types)` / `eval_rule(..., structure=id)` do it), exactly as `check()` reads a
  value: an empty string is `null`; for `int` / `float` parameters a numeric string or number becomes a number
  (`"2"` -> 2, `"8.5"` -> 8.5, `"2.0"` -> 2 for `int`); booleans and values that do not convert stay unchanged
  (check() reports them: `parameter_type` / `parameter_range`). Strings are never converted for `enum` / `bool`.
  Without this step `{"param": "primary_turns", "eq": 2}` is false for `"2"` (a string is not a number).
- `all` of an empty list is true, `any` of an empty list false, `not` negates. All operands of `all` / `any` are
  evaluated (no short-circuit is needed for correctness: terms have no side effects).
- `eq` / `ne`: `null` equals only `null`; booleans equal only booleans (`true` is not `1`); numbers compare as reals
  (`2 == 2.0`); strings exactly; different kinds are unequal.
- `lt` / `le` / `gt` / `ge`: true only if both sides are numbers (booleans are not numbers), else false.
- `in` / `not_in`: right side a literal list; membership by `eq`.
- `abs`, `sub`, `min`, `max`, `mod`: numbers only; a non-number argument makes the term `null`; `mod` is the floored
  remainder (`mod(x, 2)` is 0 or 1 for integers >= 0), `mod(x, 0)` is `null`.
- Malformed nodes (unknown key, two operators, a non-list for `all` / `in`, wrong arity) are errors
  (`eval_rule` raises `ValueError`), never silently true or false.

Example: `{"all": [{"param": "pgs_enabled", "eq": true}, {"param": "ring_enabled", "eq": true}]}`;
turn parity of the smaller winding: `{"term": {"mod": [{"min": [{"param": "primary_turns"},
{"param": "secondary_turns"}]}, 2]}, "eq": 1}`.

### 11.4 Form metadata in catalog()

Each `structures[].parameters[]` entry adds:

| key | content |
|---|---|
| `label_zh`, `help_zh` | Chinese label and one-line help (every parameter of every structure; same name with a structure-specific meaning has its own text, e.g. stacked `coupling_gap` = 次级径向偏移) |
| `options_zh` | enum option labels |
| `group` | `body` / `legs` / `tap` / `pgs` / `ring` / `advanced`; display order in `catalog()['form_groups']` (`order` 1..6, `label_zh`) |
| `enabled_when` | expression: the field is used / shown. It is the schema `applies` (`structures.field_applies`) AND the shielding switches (`geometry.shielding_parameter_active`: `pgs_*` need `pgs_enabled`, `ring_*` need `ring_enabled`, `pgs_connect_ring` both, `ground_route_width` both + `pgs_connect_ring`) AND, for `tap_side` / `tap_lead` / `tap_lead_end` / `lateral_tap_spacing`, a centre TAP on (`structures.tap_enabled`). `leg_quantization` is `false` (stored designs only) |
| `requires` | constraints of kind *requires* that involve the field (full objects, below) |
| `excludes` | constraints of kind *excludes* that involve the field |

Top level adds `form_groups`, `expression_syntax`, `reason_codes_zh`, `semantics` (11.7), `version` (11.2); each
structure adds `semantics` (exceptions, port layouts).

### 11.5 form_rules(structure_id)

```python
rules = flux_api.form_rules('differential_inductor')   # unknown id: ValueError
```

`{schema: 'flux.form_rules.v1', structure, version, groups, fields, defaults, types, constraints,
new_design_options, expression_syntax, evaluation, semantics}` (`types`: parameter -> `int` / `float` / `bool` /
`enum`, the normalization of 11.3). `flux_api.form_values(structure_id, parameters)` returns the values the rules
see (defaults only where missing, numbers normalized; coplanar: a missing `leg_placement` inferred from the turns as
`check()` does). Every call returns new objects: changing a result of `catalog()` / `form_rules()` never affects a
later call, `check()` or the catalog hash. `fields` are in display order (group order, then catalog order), each
with `name, label, label_zh, help_zh, group, type, unit, default, min, max, step, options, options_zh, optional,
enabled_when` and `requires` / `excludes` as lists of constraint codes. `constraints` (coplanar only; the other
structures have none) are the combination rules of `check()` translated one to one from
`structures.coplanar_combination` and `leg_gaps.combination_issue`, in `REASON_PRECEDENCE` order:

```json
{"code": "direct_requires_paired", "kind": "requires",
 "when": {"all": [{"param": "winding_style", "eq": "symmetric_interwoven"}, {"param": "crossing_style", "eq": "direct"}]},
 "require": {"param": "leg_placement", "eq": "same_side_paired"},
 "fields": ["crossing_style", "leg_placement"],
 "message": "crossing_style direct only exists for same_side_paired (it removes the inner-lead crossover).",
 "message_zh": "直接引出只适用于同侧并排"}
```

Rules of use:

1. `values` = the design's parameters, `defaults` only for the missing ones, normalized by `types` (11.3).
2. A field is shown when `enabled_when` is true. A hidden field still goes into the design and is read by check()
   and the constraints (e.g. `tap_side` with `tap_lead: none`): **keep the value the design has**; only a parameter
   the design never had takes its default. (Resetting hidden fields to defaults would turn an imported
   `legacy_implicit` 1:1 into 2:2 and get it rejected.)
3. A constraint is violated when `when` is true and (if present) `require` is false. The design is allowed when
   none is violated; the first violated one in list order is exactly the reason code `check()` reports (tested on
   random combinations, every catalog combination row and every `tap_side_options` entry).
4. Ranges (`min` / `max` / `step` / `type` / `options`) are separate: `check()` reports `parameter_range` /
   `invalid_option` / `parameter_type`.
5. Geometric feasibility (PDK rules, TAP routing, `leg_gap_infeasible`, `paired_lead_channel`, ...) needs
   `check(design, technology)` / `generate()`; it is not part of the form rules.
6. `new_design_options.winding_style` lists what a new design may pick (`legacy_implicit` is import-only; its
   turns must be 1:1 although `primary_turns` / `secondary_turns` are hidden for it -- they come from the import).

Coplanar constraints: `legacy_implicit_single_turn`, `direct_requires_paired`, `symmetric_turns_mismatch`,
`opposite_requires_equal_turns`, `paired_requires_equal_turns`, `nested_requires_turn_difference_one`,
`direct_requires_single_turn`, `paired_requires_equal_widths`, `tap_side_requires_routed_lead`,
`tap_side_not_applicable`, `leg_gap_not_applicable`, `leg_gap_direct_interleaved`, `tap_side_blocked_by_hop`,
`tap_side_axis_conflict` (the last two written out from `leg_gaps.axis_tap_plan`: turn parity via `mod`).

### 11.6 sketch(design, technology=None)

Offline drawing for a preview pane. Same validation as `generate()`; never raises.

- **Without `technology`**: the nominal stack `flux_nominal_technology.json` (6 metals `NM1`..`NM6`, vias `NV..`,
  grid of the synthetic `tests/fixtures/generic_a.json`, its rules under neutral names) is used; design `layers`
  naming metals the nominal stack does not have take the nominal defaults (warning `nominal_layers_ignored`), and
  the result has **`nominal: true`** -- label it "示意，非实际层". Roles get the library default metals of the
  nominal stack (`layers`: role -> `NMx`).
- `nominal` is read from the **resolved** technology (`nominal: true` / name `flux_nominal` in it): passing the
  nominal file explicitly (path or dict) also gives `nominal: true`; any real technology (snapshot, path or dict as
  for `generate`) gives `nominal: false`.
- `layer_stack` (both cases; also `nominal_technology.layer_stack`): metals bottom to top by their `order`, whatever
  the order of the input list.
- Bad input (`layers: 123`, a metal that is not a string, a non-object design or parameters) is reported like
  `check()` (`invalid_design` / `invalid_layer`, `ok: false`), never raised; a bad technology gives
  `invalid_technology`.

```json
{"schema": "flux.sketch.v1", "ok": true, "nominal": true, "model": "coplanar_transformer",
 "units": {"length": "um"}, "grid": 0.005,
 "layers": {"body": "NM5", "crossing": "NM4", "tap": "NM6", "pgs": "NM1", "ring": "NM6", "ground_route": "NM2"},
 "nominal_technology": {"name": "flux_nominal", "grid": 0.005,
                        "layer_stack": ["NM1", "NM2", "NM3", "NM4", "NM5", "NM6"], "note": "sketch only, not a PDK"},
 "bounds": [[-108.0, -144.29], [108.0, 144.29]],
 "shapes": {"NM5": [{"points": [[-8.0, 83.0], [-34.38, 83.0], ...], "part": "body", "net": "S",
                     "feature": "winding_quadrant"}, ...], "NM4": [...], "NM1": [...], "NM6": [...]},
 "polylines": {"NM5": [{"points": [[-8.0, 87.0], ...], "width": 8.0, "part": "body", "net": "S"}, ...]},
 "vias": [{"bbox": [[13.17, -74.83], [20.83, -67.17]], "lower": "NM4", "upper": "NM5", "part": "crossing"}, ...],
 "pins": [{"name": "P1", "layer": "NM5", "position": [12.0, -141.79], "bbox": [[8.0, -144.29], [16.0, -139.29]],
           "access_direction": "bottom", "terminal": "positive", "winding": "P"}, ...],
 "warnings": [], "errors": []}
```

`shapes`: closed polygons (um) per layer with `part` (`body`, `crossing`, `legs`, `tap`, `pgs`, `ring`,
`ground_route`), `net`, `feature`; `polylines`: winding centre lines with their width (where the generator
records one); `vias`: via-array boxes (`include_vias=False` drops them). On errors `ok: false`, `errors` as in
`generate()` and `shapes` empty when nothing was drawn. Every catalog structure's default design sketches (test).

### 11.7 Semantics (catalog()['semantics'], structures[].semantics)

Common definitions for inductors and transformers: `coordinates` (um, origin = coil centre, +x right / +y up at
R0, orientations R0 / MX / MY / R180), `leg_direction` (R0: main legs leave downwards, `access_direction` bottom;
top-side legs upwards), `placement` (`opposite`, `same_side_paired`, `same_side_nested`, `sense`), `tap_side`
(relative to the TAP's own winding legs; coplanar only), `tap_lead` (`auto` / `routed` / `lateral` / `none`, all
structures with a TAP), `shielding` (PGS / GND ring switches, pins `GND_PGS` / `GND_RING`, `pgs_connect_ring`
link; ownership: drawn into the magnet cell; the rings of a Passive_TOP interface belong to the TOP).
Each structure entry has `semantics.exceptions` and `semantics.port_layouts`: `{id, when, ports, sense?,
registry_layout, note}`; `when` is a rule expression (11.3) and for every allowed design exactly one layout's `when`
holds; `ports` gives every main port `[side, order]` at R0 (side `top` / `bottom`, order sign = x side, magnitude =
rank outwards from the axis, 1 = innermost). Turn-dependent cases are separate layouts: octagonal inductor integer
turns (`same_side`: L1 bottom right) vs half turns (`opposite_sides`: L1 top left); coplanar `same_side_nested`
with the smaller turn count odd (bottom, terminal 1 right) vs even (`...:top`: legs at the top, terminal 1 left,
the odd layout turned by R180). Tested by drawing every layout over the turn parities and comparing each pin.
`registry_layout` names the `passive_registry` port layout with the same ports (`null`: the registry has none).

`semantics.inconsistencies` lists same-name differences that are **reported, not changed**:

| item | difference |
|---|---|
| L1 side | octagonal inductor, integer turns: `L1` (P) bottom right (+x), half turns: top left; differential inductor: `L1` bottom left (-x) |
| `same_side_nested` legs side | coplanar: bottom only when the smaller turn count is odd, top when even (2:3, 3:2, ...); stacked: always bottom. `passive_registry` now registers both (`...:top` for an even smaller turn count), so switches and `feasible_layouts` use the drawn side |
| `leg_placement: same_side_nested` | coplanar: \|dN\| = 1, the winding with more turns is outer; stacked: any turns, `nested_outer` chooses |
| `coupling_gap` | coplanar: P-S ring edge gap; stacked: secondary radial offset (min 0) |
| `primary_/secondary_terminal_gap` | coplanar: every symmetric_interwoven placement, blank = `terminal_gap`; stacked: same-side only, blank = straight from the slot |
| `leg_pair_gap` | coplanar: required (default 30); stacked: optional (blank = straight) |
| `spacing` | coplanar: same-winding ring spacing, opposite only; stacked / inductors: turn spacing |
| `tap_side` | coplanar only |

### 11.8 GND port, PGS / ring on a switch, preferred layout

**GND (optional standard port of both classes).** `passive_registry()['classes'][cls]['ground'] == ['GND']`; every
structure entry has `ground_ports.GND = {pins: ['GND_PGS', 'GND_RING'], optional: true, switch_any: ['pgs_enabled',
'ring_enabled'], enabled_when: {"any": [{"param": "pgs_enabled", "eq": true}, {"param": "ring_enabled", "eq":
true}]}, pin_switch: {GND_PGS: pgs_enabled, GND_RING: ring_enabled}, sides}`. GND stays out of `ports` /
`port_table` (those are the signal ports legs, port maps and TAP landings name). Every port layout (registry and
`catalog` semantics) carries `ground: {"GND_PGS": ["center", 0], "GND_RING": ["top", 0]}`: GND_PGS is an internal pin
at the coil centre on the PGS metal, GND_RING sits on the ring's top edge on the vertical axis (access `top`) -- the
same in every layout and turn parity (tested on the drawn pins with every PGS / ring combination).
`switch_structure` keeps the presence of GND (`out['ground'] = {before, after, pins}`). Every ground name the
magnet references (port_map keys, `ports`, connection-point legs) is checked pin by pin: `GND_PGS` needs
`pgs_enabled`, `GND_RING` needs `ring_enabled`, `GND` either; an override that drops a referenced one is
`ground_port_removed` with `pins` (which) and `fields` (the switch that drops it), e.g. `GND_RING -> VSS` mapped and
`ring_enabled: false`. Changing an unreferenced GND gives the warning `ground_port_changed`.

**PGS / ring on a switch.** `overrides` takes the Flux names `pgs_*`, `ring_*`, `ground_route_width` too (chosen
over separate `pgs=` / `ring=` arguments: one mechanism for every parameter). They replace the values copied from
the old magnet (`magnet.pgs` / `magnet.ring` follow); an overridden `pgs_extent` is not refitted. Without them the
old PGS / ring are kept as before.

**`layout=<port layout id>`.** `switch_structure(magnet, structure, layout='same_side_paired', ...)` tries only that
layout of the new structure (with the orientation move the Active legs need). A remembered design (`alternatives`)
is reused only when it is that layout (`passive_registry.layout_of` of its parameters, which also fixes the leg
signature) and agrees with every override; otherwise the attempt is `memory_rejected` and the design is mapped as
without memory (also without `layout`). Precedence: an explicit `layout`
wins; an override of one of its `set` parameters to another value is `layout_override_conflict` (`fields` names
them); a layout that cannot keep the Active legs is `layout_incompatible`; an unknown id `unknown_layout`. Without
`layout`, a layout whose `set` disagrees with the overrides is skipped (attempt `layout_override_conflict`; none left:
the same error) -- a layout's `set` never silently replaces an override any more. A layout may carry
`implies` (the value it stands for without writing it into the design, e.g. stacked `opposite` implies
`leg_placement: opposite`, its default -- writing the key would change the design's hashes); overrides are checked
against `set` and `implies`.

### 11.9 TAP capability per technology

```python
flux_api.tap_capability(technology=None, structures=None, design=None)   # flux.tap_capability.v1
flux_api.passive_registry(technology=T)                        # + structures[].tap_capable[<technology name>]
flux_api.passive_registry(tap_capable=True)                    # the same on the nominal stack
```

Decided by geometry, not by a table: for every structure and TAP case (inductors `CT`; transformers `PCT`, `SCT`,
`PCT+SCT`) probe designs are generated -- the structure defaults with PGS / ring off and each of its switch
candidates (e.g. the stacked secondary offset by 0.8 .. 1.2 of its build), and the same sized up to 1.5 / 2 / 3 x
the PDK minimum width and spacing of the metals in use (read from the technology rules, opening grown in
proportion), on every registry layer set of the stack and on the library default metals, `tap_lead` auto. The first
probe that draws makes the case `capable: true` (`probe`: parameters, metals and `layer_set`, the registry index of
the layer set -- `null` for the library default metals); `at_defaults` says whether the structure defaults already
draw it (else `condition` names what the probe needed). When no probe draws, the case is **`capable: null`** with
`reason: no_feasible_probe_found` and the error `codes` seen -- the probes found no example, which does not prove
the TAP impossible (never `false`). `design=` (a Flux design of one structure) also generates that design with each
TAP case switched on: `design_check {ok, codes}`; `ok` makes the case capable. Without a technology the nominal stack
is used and `nominal: true`.

**Minimum secondary offset (stacked).** For the stacked transformer every TAP case adds `min_offset`:
`by_layer_set` {registry index: `flux_ds.min_offset`} on the structure defaults -- `g_min` (smallest `coupling_gap`
that draws, bisection on the drawing grid from a failing 0), `ratio_to_width` {primary, secondary},
`ratio_to_build`, `condition` (`{"param": "coupling_gap", "ge": g_min}`, a rule expression), `checked_above` /
`monotonic_above` (three larger values generated again), `codes_below`. When the defaults need an offset the case's
`condition` / `condition_text` give the smallest over the layer sets.

**Meaning of `condition` (`{"param": "coupling_gap", "ge": g_min}`), fixed:** the *necessary lower bound* of the
secondary offset for the TAP via stacks -- below g_min the generator reports `tap_short`. It is published whenever
g_min is known and promises nothing about the other rules (`ring_enclosure`, spacing, area ...): generate() checks
every concrete value. `min_offset` reads the design's own offset like the digest (`"12.5"` == 12.5; non-finite,
non-numeric or out-of-range values are ignored, never raised) and tries it first when it draws; it bisects against
the largest failing value below and records `codes_below` one grid step under g_min (`tap_short`). Six values up to
max(2 g_min, g_min + 2 x build) are generated again as information: `status: monotonic` (all draw) or `bounded`
(some fail) with `verified_interval` [g_min, largest drawing value checked below the first failure] and
`failures_above` [{value, codes}]. Nothing draws -> `None` (unknown). `g_min` belongs to the geometry (turns, widths,
spacing, metals) -- no constant ratio: `tap_capability(T, design=D)` bisects the caller's own design
(`design_check.min_offset`). Stacked transformers are a structure pack: these fields appear when that pack is loaded.
Example (stacked transformer pack loaded; the thresholds depend on the technology rules and the drawing grid, so
read them from your own technology):

```python
import json, flux_api
tech = json.load(open('tests/fixtures/generic_a.json'))
if 'stacked_transformer' in [s['id'] for s in flux_api.catalog()['structures']]:      # the pack is loaded
    caps = flux_api.tap_capability(tech, structures=['stacked_transformer'])
    for case, item in caps['structures']['stacked_transformer'].items():
        if isinstance(item, dict) and item.get('min_offset'):
            print(case, {k: v['g_min'] for k, v in item['min_offset']['by_layer_set'].items() if v})
```


### 11.10 Compat

`flux_api.compat()` (also `passive_registry()['compat']` and `structures[].compat`): per structure, port layout and
feature the record `{since, marker, file, contract, note, in_reference}`. In this edition the development history
before the public release is not published: `since` and `reference` are `null` and `in_reference` is `false`;
`marker` / `file` still name where the feature lives. Structures appear only when they are registered (the
differential inductor, plus the structure packs that are loaded).


### 11.11 extent(design, technology=None)

Estimated boxes without drawing (`flux.extent.v1`): `coil_half_width`, `coil_bounds` (winding body), `bounds`
(everything drawn: legs from `leg_length`, TAP leads -- lateral to both sides, routed to `tap_lead_end` or with the
legs on their exit side, auto as the generator resolves it --, PGS `pgs_extent`, ring `ring_extent + ring_width`),
`bounds_max` (also every lead an `auto` TAP may fall back to), `tap_lead_resolution` (`none` / `predicted` /
`uncertain`: an auto TAP on an on-axis contact whose fallback depends on the drawn shapes), `leg_sides`,
`tap_lead_sides`, `port_layout`, `ring {extent, clear}`, `pgs {extent, covers}` and warnings
`ring_extent_below_coil` / `pgs_extent_below_coil`; `estimate: true`.

Accuracy: the boxes are estimates from the parameters, not drawn geometry. `uncertainty_um` (sides of `bounds`) and
`coil_uncertainty_um` (sides of `coil_bounds`) are the estimator's declared tolerances (module constants
`EXTENT_UNCERTAINTY_UM`, `COIL_UNCERTAINTY_UM`); they are not a guaranteed bound for every structure, technology or
parameter set. When the exact box matters, generate the design (`generate()`, its `bounds`). For
`tap_lead_resolution: uncertain` use `bounds_max`.
Input errors as `check()`.

### 11.12 feasible_layouts(active)

Offline: which port layouts keep the legs Active fixed. Signature draft `flux.active_signature.v1`
(`flux_ds.ACTIVE_SIGNATURE_DRAFT`, returned as `draft`):

```json
{"schema": "flux.active_signature.v1", "class": "transformer",
 "legs": [{"port": "P1", "side": "bottom", "order": 1}, {"port": "P2", "side": "bottom", "order": -1},
          {"port": "S1", "side": "top", "order": -1}, {"port": "S2", "side": "top", "order": 1}],
 "sense": "same", "moves": ["R0", "MY", "MX", "R180"]}
```

`legs`: main ports only (standard names), `side` the coil side the leg leaves on in the magnet frame, `order` any
numbers (ranks or um) whose **relative** order along that side (left -> right on bottom / top, bottom -> top on left /
right) is the Active order -- what `flux_interface` `active.legs` / connection points of the magnet give; `+-1`, `+-101`
and pin centres in um give the same result (`passive_registry.signature` ranks the positions per side, the switch
uses the same function). `sense` and `moves` optional.
Result `flux.feasible_layouts.v1`: `layouts` [{structure, layout, move, set, registry_when, when, sense, switch}] --
found by `passive_registry.match_layout`, the switch's own matcher; `set` the parameters the switch writes,
`registry_when` the switch's turn predicates (e.g. `[["smaller_turns", "even"]]`), `when` the same as a rule
expression (11.3), `switch` the call that selects it. Coplanar nested layouts exist for both parities: the bottom ids
(smaller turn count odd) and `...:top` (even, legs at the top); the registry has both, so a 3:2 nested design is
`same_side_nested:primary_outer:top` at R0 for both functions, and the switch refuses the bottom id for it
(`layout_predicate`). Only `legacy_spiral` is catalog-semantics-only (`set: null`, `switch: null`). Bad input:
`invalid_signature`.

### 11.13 Chinese titles, store_as

`catalog().structures[]` add `title_zh`, `description_zh`; `semantics.exceptions_zh` parallels `exceptions`;
`form_rules()` adds `title` / `title_zh`. Every PGS / ring field of `form_rules().fields` has
`store_as: {group: pgs | ring, key, path}` -- its place in the class-level `pgs` / `ring` dicts
(`passive_registry.SHARED`, e.g. `ring_extent` -> `ring.extent`, `ground_route_width` -> `ring.ground_route_width`).

### 11.14 Nominal sketch of stacked TAPs

On the nominal stack a design without `layers` that the library default metals cannot draw takes the registry layer
sets of its structure in order (the sets a structure switch uses on a real PDK, positions from the top); the first
that draws is used (warning `nominal_layer_set`, `nominal_technology.layer_set`). The nominal stack itself was not
the cause: the same design and layer set draw identically on the reference-stack fixture, and stacked PCT+SCT with
`coupling_gap` 0 fails with `tap_short` there too (11.9). Explicit `layers` and real technologies are unchanged.

## 12. Design digest, hand-off package and EM import

### 12.1 design_digest(design)

```python
flux_api.canonical_design(design, stored=False)  # {schema: flux.design_digest.v1, model, parameters, layers[, leg_pins]}
flux_api.design_digest(design, stored=False)     # sha256 hex of its canonical JSON (sort_keys, compact, UTF-8)
```

Pure (no technology, no disk). Canonical form: `normalize()` (migration, schema defaults), every parameter of the
model typed by the catalog (`int` / `float`, numeric strings converted, floats rounded to 1e-9), `None` dropped,
unknown parameters and the non-geometric keys (`library`, `cell`, `structure`, `schema`, provenance) left out,
`layers` of the model's roles with a metal name, `leg_pins` when given; `-0.0` is `0.0`. So `"8"`, `8` and `8.0`, a
default spelled out or omitted, a blank optional field: the same digest; any geometric parameter, metal or leg pin:
another. Numbers in `leg_pins` get the same rounding. A number field that does not convert (`"oops"`, `"nan"`,
`true`, an integer beyond float range) gives no digest (`ValueError`, never `OverflowError`). The canonical form is
idempotent: `canonical_design(canonical_design(d)) == canonical_design(d)`. A calling tool computes its own digest
of the design it hands over with the same function; Flux records the digest of the design it actually generated
(12.3).

### 12.1b default_layers(model, technology, parameters=None, layers=None)

```python
flux_api.default_layers('differential_inductor', tech)                          # the complete library default set
flux_api.default_layers('differential_inductor', tech, params, {'body': 'M9'})  # what Flux adds around given layers
```

The library default metals of a structure on a technology (snapshot or technology dict) -- `backend.final_layers` /
`backend.fill_layers` over `backend.model_layer_defaults`, the one rule the design-file import (**Open…**, the GUI draft) and this
function share. The result is the **overlay** to lay over `layers` (the roles the design names) to get the layers the
draft Flux builds holds, i.e. `{**layers, **default_layers(...)}`: the library default of every role the design uses
(`pgs`, `ring`, `ground_route` always; `tap` / `secondary_tap` only when the design has such a TAP); `tap` is the
library default, moved to another metal when it equals the body or the underpass metal and the stack has a third. A
role the design names but does not use is reported as `None`. With `layers=None` it is the complete default set.
`ValueError`: unknown model, no technology.

### 12.2 quick_model(design, technology=None, ...)

```python
flux_api.quick_model(design)        # -> flux.quick_model.v1
```

The quick parametric model is computed by a separate model-fitting tool that is not part of this edition. The
function keeps its result shape so callers can rely on it: input problems give `status: invalid_input` with
`errors`; a valid design gives `structure`, `class`, `parameters` (canonical), `design_sha256` (12.1), `flux {commit,
dirty, source}` and `status: fmp_unavailable` with the reason. It never raises and needs no technology, OA or disk.

### 12.3 Hand-off package ds.flux_handoff.v1

`app.py --design FILE` and **Open…** accept `{"schema": "ds.flux_handoff.v1", "design": {...},
"ds_handoff": {...}}`, the package VCO Design Studio writes. Module `ds_handoff.py` (pure helpers, no Tk, no disk).
The schema and key names are a frozen interface shared with VCO Design Studio, which reads the records below.

- **Hand-off without geometry (r17).** DS may send only what changes the symbol / pin count: `design.model` (the
  structure), the flags `center_tap` / `pgs_enabled` / `ring_enabled` / `pgs_connect_ring` (and other non-size
  choices), `design.leg_pins`, `design.library` / `cell`, plus `ds_handoff.geometry = "none"`, `expected_ports`,
  `em_hint`; `design.parameters` may be absent or flags only and `design.layers` absent (`ds_handoff.unwrap`). A
  package is geometry-free when it says so or names no size (number) field of the model (`ds_handoff.geometry_free`).
  Flux then completes it (`ds_handoff.complete_sizes`): every size the user's draft of that structure holds (the
  current draft when it is the same structure, else its saved draft) is kept, other sizes take the structure's
  defaults, non-size choices (leg quantization, lead style, shapes) take the structure's default (not the
  compatibility fallback for old design files); the metals come from the bound library (winding on the top thick
  metal, `backend.coil_anchored`). `import_report.sizes_from` is `your draft` or `structure defaults`; the status line
  says so. A package with sizes loads as before. A hand-off loaded at start (`--design`) is applied at once when the
  draft is valid (preview only; Generate stays a separate step), and the EMX solver frequencies follow its
  `em_hint`; the note stays visible after EMX path detection.
- Only `design` draws geometry, through the same `apply_design` as any design file (minimal-JSON rules: missing
  parameters take the defaults, missing metals the library defaults). Parameters / layer roles the model does not
  have are left out (`dropped`); numeric strings of number parameters are converted (`coerced`). `library` / `cell`
  are suggestions: a library that is not loaded gives way to the current one (reported), the cell is kept when given.
- `apply_design` returns (and keeps as `app.import_report`) `flux.import_report.v1` = `{dropped, coerced {key: [from,
  to]}, filled, given, canonical, flux_design_sha256, library?, cell?, ds_handoff?, warnings?}`. Keys a plain design file names
  but the model ignores are listed instead of dropped silently; the status line names dropped and adjusted keys.
- The `ds_handoff` block stays on the draft and goes with `Sync` into the EMX campaign source. Every candidate writes it
  **unchanged** plus `given` (what the package gave, passed through), `canonical` (`canonical_design` of the design
  actually generated), `flux_design_sha256` (its digest), `modified`, `changed_keys` (parameters, `layers.<role>`,
  `model` and `leg_pins` changed in the GUI or by a sweep), `flux_library`, `flux_cell` into
  `c<id>-candidate.json` `design.ds_handoff` and into `job.json` / `manual-replay.json` `inputs.ds_handoff` (a record, not
  a frozen input: the input-hash check exempts exactly this name).
- Flux does not rebuild the caller's digest from `given`: the caller compares its own digest with
  `flux_design_sha256` and reads `canonical` when they differ. `changed_keys` is measured against the **baseline**
  (`ds_handoff.baseline_design`): the design Flux draws, with no manual edit, for the candidate's model from what
  the package gave, built from the functions the GUI itself uses (`backend.final_layers`, `backend.switch_value`,
  `backend.preferred_layer`, `backend.complete_layers`, `backend.derive_tap_layer`). Working them out never fails
  the record (on an error both are `null` with `changed_keys_error`). Loading a design file that is not a hand-off
  ends the hand-off.

### 12.3a Workspace library: bound technology and hand-off conflicts

The GUI binds one **existing** design library of a workspace at the start (Load library: pick a `cds.lib` or a
workspace folder in a file dialog, choose one of the libraries it defines; or `TFGEN_LIBRARY`, see
docs/PORTABILITY.md). Flux does not create libraries: every generated cell is written into that library
(`backend.register_library` -> `backend.generate` -> `cadence.write_cell`, checked against the library's `readPath`
and attached technology). `workspace_library.py` is the pure part (cds.lib parsing: quotes, INCLUDE / SOFTINCLUDE,
UNDEFINE, relative paths from the folder of the file as named, i.e. of the link for a symlink, `#` / `--` as separate words only).

While a library is bound the session is **locked to its technology**: the library list shows only that library and
every metal comes from its attached technology. A hand-off package whose `design.layers` name a metal that technology
does not have is imported with the library's own choice for that role, and `import_report` gains a `warnings` list
(present only when there is something to say; no existing field changes):

```
{"code": "layer_conflict_workspace_tech", "role": "body", "given": "M12", "used": "M9",
 "library": "<bound library>", "technology": "<its technology>", "message": "..."}
{"code": "library_conflict_workspace", "role": null, "given": "<library the package named>", "used": "<bound library>", ...}
```

`given` is what the package asked for, `used` what the draft holds now. The same messages are in the GUI's warnings
table and the status line after the import.

### 12.4 app.py --design FILE [--context JSON]

Loads FILE (tfgen.design.v1 / v2, minimal JSON, ds.flux_handoff.v1) into the draft on start, via `load_design_file`,
the **Open…** path. Until a library with a PDK is bound the file waits and is applied as soon as one is loaded -- no
error exit. While it waits the draft already shows the file's parameters and the status names what is missing.
A hand-off's `ds_handoff.em_hint` (`{f_min_hz, f_max_hz, f0_hz}`) fills the EMX solver frequencies once per hand-off
(a low point of at most 0.2 GHz, `f0`, `2*f0`, a regular grid up to `f_max_hz`; `ds_handoff.em_hint_frequencies`),
as a list the user can edit in EM settings.

### 12.5 switch_structure without an interface

A caller without a layout gets the realized design from a stock pseudo-magnet `{name, origin, orientation, design}`:
`flux_api.switch_structure(stock, structure, technology=T, mode='footprint' | 'mean_diameter' | 'exact',
overrides=..., memory=False)` -> `out['magnet']['design']` (the size-fitted / exact parameters and metals). No
assembly, no TAP landing requests. Without a technology the registry data and `check()` decide. Then `check()` /
`design_digest()` (12.1).

### 12.6 Single-design EMX port contract

`emx_adapter.port_contract(geometry)` on the drawn pins: protocol `fixed_ground_pins`; `GND_PGS` / `GND_RING` are
undriven fixed-ground ports (not `included`, not in the sNp); one driven port per pin name (a lateral TAP's two
same-name pins are one port), TAP included; roles by label `L1 -> P`, `L2 -> N`, `CTAP -> CT`, transformers by name.
The Touchstone order (`emx_campaign.snp_port_order`) is the order the generator emits the pins, which depends on the
layout; inductors are always `L1 L2 [CTAP]`. Callers map by the labels of `snp_port_order(candidate.network.ports)`.

## 13. External EM solver and server submission

Code: `em_solver.py` (command templates, ports, run.sh text, result location, user defaults) and `emx_adapter.py`
(jobs, stages, import).  EMX is unchanged: its command line is byte-identical to before (locked by
`tests/test_em_solver.py`).  **EM settings…** on the EM simulation page selects the solver (EMX / external solver) at its top; both share
one set of fields that load the values of the selected solver (each solver keeps its own values).  The external
solver's name on the page is its Label setting (default "External solver", or `FLUX_EXTERNAL_SOLVER_LABEL`).

### 13.1 External solver: command template

Flux knows nothing about the external tool; you write its command line once as a template.  Scalar placeholders are
shell-quoted when filled; list placeholders are built from an item format per entry (each value quoted) and joined
with spaces; `{options}` is the Options field, inserted as written.  Literal braces are written `{{` / `}}`.

| Placeholder | Filled with |
|---|---|
| `{exe}` | solver executable (setting, `FLUX_EXTERNAL_SOLVER`, or leave it out and name the program in the template) |
| `{gds}` / `{top}` / `{name}` | streamed layout file (`layout.gds`, in the job directory) / top cell / result base name (the top cell) |
| `{outdir}` | job directory (absolute); the command also runs there |
| `{tech}` / `{key}` | technology or configuration file of the solver / licence or access key (may be blank) |
| `{ports}` | every port, item format "Port item" (`{name}` = `P000`..., `{label}` = pin label), default `--port={name}={label}` |
| `{include}` / `{nports}` | ports in the S output, item format "Include item" (default `--include={name}`) / their number |
| `{freqs}` | every frequency, item format "Frequency item" (`{hz}`, `{ghz}`), default `{hz}` |
| `{fstart}` `{fstep}` `{fstop}` `{sweep}` | sweep start / step / stop in GHz and the sweep mode word |
| `{corners}` / `{temperatures}` | every corner / temperature, item formats "Corner item" (`{corner}`) / "Temperature item" (`{temperature}`) |
| `{edge}` `{thickness}` `{via}` `{parallel}` | the shared accuracy fields and parallel setting |
| `{equal_current}` | the "Equal-current flag" text when "Equal current" is checked, else nothing |
| `{options}` | the Options field |

Example (a fictitious tool): `{exe} --layout={gds} --cell={top} --tech={tech} {ports} {include}
--sweep={fstart}:{fstep}:{fstop} {corners} {temperatures} --output={name}`.  Pipes and redirections may be part of
the template; run.sh sets `pipefail`, so a filter piped after the solver does not hide its failure.

Ports come from the same EMX port contract (`P000` ...; signals first, then ground pins) and keep the EMX numbering
and pin labels.  "Ground pins in the output" (default on) puts every port in `{include}`; off gives the EMX rule
(signal ports only).  The S file port order is the include order; `snp_port_order` maps it back to the pin names.
Temperature and Corner take several values (space or comma separated); each is one item of `{temperatures}` /
`{corners}`.  The frequency grid is start:step:stop (GHz, at most 1024 points).  Frequency batches and companion
solves are EMX only.

Result files: the "Result file pattern" (or `FLUX_EXTERNAL_SOLVER_RESULT`) names the Touchstones the tool writes,
with `{name}`, `{corner}`, `{temperature}`, `{n}`, `{nports}` (required) and `*` for any text; default
`{name}_{corner}_{temperature}_{n}.s{nports}p`, one file per corner / temperature combination, n counting from 0.
Flux matches the temperature as a number (25, 25.0, 25.00) and the corner without case, imports every file, uses
n = 0 for the metrics / UI, and copies the others to `results/` as `<name>__<corner>_<T>C_n<k>.sNp`; the campaign row
lists them in `extra_results` (corner, temperature, n, path, sha256).  If no file matches, `<name>.sNp` /
`<name>*.sNp` are tried, and then the error lists the files in the job directory.  The S file frequencies replace
the requested grid in the record (a warning notes a difference).

### 13.2 Submit to server

EM settings > Jobs: On this machine / Submit to server, for EMX and the external solver.  "Submit command" (or
`FLUX_SUBMIT_COMMAND`) is the command of your own scheduler with `{script}` (required: the run.sh of the job) and
optional `{account}` `{queue}` `{cpu}` `{mem}` `{log}`, filled from the Account / Queue / CPU / Mem fields (or
`FLUX_SUBMIT_ACCOUNT` ...).  The command must wait until the server job has finished (a blocking / interactive
submission).  Flux writes `run.sh` (mode 0755, through `jobfiles`) into the job directory: `#!/bin/bash`,
`set -o pipefail`, then the full solver command line; then it runs the submission command in that directory as a
managed child (stdout and stderr to `run.log`, the same as `2>&1 |tee run.log`; no `&`).  Timeout and Stop apply to
that process (Stop ends the local submission client; whether the server job is also cancelled depends on your
scheduler).  Afterwards the result is located and imported like a local run.  The equivalent command is shown
(read-only) there and recorded as `execution.submit_command`.  `parallel` larger than `cpu` gives a
hint, no error.  Every child (solver, submission) starts through `_native_command`, i.e. the same run-identity
check and `TFGEN_ALLOW_ROOT` rule as EMX.

### 13.3 Run record

`job.json`: `solver` (`emx` / `external`), `command_line` (the full shell text), `execution` (`mode`, and for a
server run `submit_argv`, `submit_command`), `solver_argv` (external: the words of the command line), `external`
(settings, ports, corners, temperatures, result pattern, work dir), `external_results`, stages `external` / `submit` /
`emx`.  `campaign.json`: `solver`, `run_mode`; each row: `solver`, `run_mode`, `command_line`.

### 13.4 Your own defaults

Site values (command templates, technology file, key, account / queue / cpu / mem) are never shipped.  Order of
use: setting on the page, then environment (`flux_config.sh`, see `examples/flux_config.sh`), then an
optional `flux_site.json` beside `em_solver.py` (git-ignored; names as in the environment). None is shipped.
