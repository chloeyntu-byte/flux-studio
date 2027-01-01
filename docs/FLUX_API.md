# Flux API (catalog / check / generate)

For callers without the GUI: a model-fitting program (fmp), a VCO design system
(Design Studio, "DS" below) and layout generators that draw black-box cells from
Flux pins. Sections 1-7 run neither Virtuoso nor EMX.

The symmetric differential inductor is built in. Other structures are added as
structure packs (`docs/STRUCTURE_PACKS.md`); what is specific to one (drawing
styles, combination rules, pin order, dimension rules) is documented with the
structure pack.

- Python: `flux_api.py` (`catalog()`, `check(design, technology=None)`, `generate(design, technology)`,
  `leg_gap_range(design, technology)`)
- CLI: `flux_cli.py catalog|check|generate|leg-gap-range [--json]`
- Lengths are µm. Every geometry coordinate is on the PDK drawing grid.

## 1. Design

```json
{"model": "differential_inductor",
 "parameters": {"turns": 2, "inner_diameter": 120, "width": 10, "spacing": 3,
                "terminal_gap": 20, "center_tap": true,
                "pgs_enabled": false, "ring_enabled": false},
 "layers": {"body": "M9", "crossing": "M8", "tap": "M7"}}
```

The metal names are those of `examples/generic_technology.json`.

- Missing parameters take the schema defaults of a new design (a structure may infer some from the others).
- Missing metals take the library defaults of that model. The TAP metal is
  filled only when the design uses it, never equal to the winding/underpass metal.
  A role is missing when its key is absent; `null` is refused (`invalid_layer`).
- An underpass (`crossing`) or TAP metal the design does not name must also draw. Where the library default finds no room
  for its via landing or wires, other metals are tried from the top of the stack down (via chain from the winding metal,
  no other active role on it) and the first that draws is used: first another metal for the role the error is about, then
  for the other role (the underpass may stand in the way of the TAP), then both; eight tries at most, without the choices
  that take no less room than a failed one. So a design that draws with one of the two metals named also draws with both
  automatic. Each change gives a warning, `crossing_layer_auto` or `tap_layer_auto`, with `default_layer`, `used_layer`,
  `reason` (the error code on the default, or `same_layer`: the other role took it) and `short_um` where known.
  `design.layers` of the result names the metals used, so a stored result draws the same again. A metal the design names
  is never replaced: the error stays, with its advice. When no metal draws, the errors are those of the defaults; they
  then name the metals tried and why each fails (`tried`: a list of `{crossing, tap, reason}`) in place of the advice to
  take another metal. A structure says which roles take part with the hook `automatic_roles` (docs/STRUCTURE_PACKS.md).
- `stored=True` (CLI `--stored`) reads the dict like a saved file: a missing key then means what it
  meant in files written before it existed.
- A design that names a former model id is migrated on read to the structure that now draws it.
- `library` / `cell` are optional here.
- **PGS / ring size follows the coil.** `pgs_extent` and `ring_extent` are `null` in a new design: the size is the outer
  edge of the outermost turn + 10 um (PGS) / + 30 um (ring inner edge), rounded up to the drawing
  grid; a number is used as it is. The design keeps the `null`; the sizes drawn are in `shield_extents` of the
  `generate()` result. A design read as a stored file (`stored=True`, design files, presets, campaigns, interface magnets)
  that does not have the key keeps the size it was drawn with (95 / 103 um).  The outermost turn is
  `metrics.winding_extent` where present (automatic sizes only, so that the hash of other designs stays), else `metrics.body_extent`: the latter also covers leads that return beside or
  cross below the turns.  When such a lead lies on the ring metal
  where the ring would run, the ring takes the smallest size that keeps the PDK spacing (warning `auto_ring_raised`;
  `extent()`, which does not draw, gives the + 30 um).

### Leg gaps and TAP side

| parameter | meaning | default |
|---|---|---|
| `primary_terminal_gap`, `secondary_terminal_gap` | two-winding structures: inner-edge distance of that winding's two legs, um. A lower bound the caller needs (e.g. switched-capacitor array width + clearance). Drawn exactly, rounded **up** to the next drawable value (at most 2 grid steps), never smaller. | `null` = `terminal_gap` (a structure may need a larger minimum) |
| `tap_side` | structures that offer it: `auto` (the structure's own TAP side) / `leg_side` / `opposite_side`, relative to the legs of the TAP's own winding | `auto` |
| `lateral_tap_spacing` | edge spacing between two TAP leads on one metal (two lateral lines, or two vertical leads side by side); blank = the wider TAP width; never below the PDK spacing of that metal | `null` |
| `tap_lead` | `auto` (default for new designs), per TAP: a contact more than 4 grid steps off the vertical axis gets no lead, its pin sits on the TAP stack as with `none` (`tap_lead_resolved` `{lead: none, reason: off-axis contact}`; a lead from such a contact across the coil unbalances the tap-to-end inductance); otherwise a vertical lead on the side of the cell without legs (any winding's legs); legs on both sides, or that exit blocked: `lateral`; then all-lateral again (`tap_lateral_fallback`), then the former routed leads (`tap_routed_fallback`), else `tap_lead_infeasible`; `metrics.tap_lead_resolved` names each choice; a ground-link conflict of a pin on its stack is a contact error (`tap_shape: stack`, no `tap_lead_infeasible`). Every fallback must also pass the lead checks: no spacing issue on a TAP lead, and two TAP leads on one metal at least `lateral_tap_spacing` apart (measured on the drawn leads); explicit `routed` ignores `lateral_tap_spacing`. Stored files import `routed`. `lateral`: from the contact a short stub to the horizontal axis (or the nearest free height, mirrored halves, warning `tap_lateral_offset`), then out of the coil to both sides on the TAP metal, a same-name pin at each end (`access_direction` `left` / `right`, one terminal, one EMX port); two TAPs on one metal at -d / +d with every stub and line >= `lateral_tap_spacing` apart (the assignment of the two lines is decided on the drawn shapes; the nearest free grid height is computed from the obstacles); no free height: `tap_lateral_blocked`. `routed`: a TAP-metal lead to the cell edge, pin at its end (former behaviour); `none`: no lead, the PCT/SCT/CTAP pin sits on the TAP stack itself (inside the via enclosure on the TAP metal, above the electrical midpoint), `access_direction: "internal"`. All models with TAPs. With `none` or `lateral`, `tap_side` must stay `auto` (`tap_side_requires_routed_lead`). Use `none` when the legs must be completely clear and the top-level routing connects the TAP | `auto` (stored files: `routed`) |

## 2. catalog()

```python
cat = flux_api.catalog()      # schema 'flux.catalog.v1'
```

Top level: `structures`, `reason_codes` (code → message), `reason_precedence`
(the order in which rules are applied: a combination reports only the first
failing one), `pin_roles`, `symmetry_tags`, `symmetry_basis`, `units`. Each structure:

| key | content |
|---|---|
| `id`, `title`, `description` | model id (`differential_inductor`, and the ids of installed structure packs) |
| `layer_roles` | metal roles (`body`, `crossing`, `tap`, `secondary`, `secondary_tap`, `pgs`, `ring`, `ground_route`) |
| `parameters` | name, label, unit, default, min, max, step, type (`float`/`int`/`bool`/`enum`), options, `applies` (`{winding_style: [...], leg_placement: [...]}`: all of them; or a list of such objects: any of them), grid note |
| `options` | drawing-style enums of a structure that offers several, with values/defaults; `new_designs` lists the styles a new design may pick, `legacy` marks compatibility styles (`null` for the differential inductor) |
| `combinations` | `structures.combination_matrix()`: every option combination and turn class (one row, turns `any`, for the differential inductor), rejected rows included, with `allowed`, `reason` (code); allowed rows add `ports` (name, winding, terminal role, generic name, optional switch), `port_layout`, `center_taps` (`PCT`/`SCT` support and placement rule), `symmetry` (design intent) and its conditions, `tap_metal`, `parameters` actually used, `conditions` (dimension rules), `legacy`, `recommended`; allowed rows also carry `tap_lead_options` (`auto` / `routed` / `lateral` / `none`: pin, tap_side use, `leg_gap_clear_with_taps` with its `leg_gap_clear_scope`), `leg_layout`, `leg_gap_clear` (bool: nothing between a winding's two legs, TAP leads aside), `leg_gap_clear_conditions`, `per_winding_leg_gap` and `tap_side_options` (below) |

The combination `symmetry` is the design intent. `generate()` measures the
drawn geometry (`symmetry.measure`) and reports
`structure_options = {..., symmetry_intent, symmetry, symmetry_basis}`:
`symmetry` is the intent degraded to what was drawn (never above it), basis
`geometry`; when it is lower the warning `symmetry_degraded` is added. `check()`
without a technology and the campaign-level `campaign.json` give the intent
(basis `design_intent`); every campaign row gives the measured label.
Both levels include the per-winding leg gaps of two-winding structures: a symmetry tag that needs mirrored
legs also needs equal effective leg gaps, and the measured label compares the drawn legs too (they are
winding centrelines).

## 3. check(design, technology=None, stored=False)

```python
flux_api.check(design)                    # options, combination, types and ranges
flux_api.check(design, technology=snap)   # ... plus the full geometric generation
```

Returns `{ok, errors, warnings, model, structure_options}` (with a technology also `allowed_range`, verified
exactly as `leg_gap_range` below); each error/warning is `{part, code, message, fields}`, `fields` naming the
parameters/metal roles to change. Combination errors use the reason codes of the catalog and are reported
without a technology. A leg gap the geometry cannot draw gives (design of section 1 with `terminal_gap: 190`,
`technology='examples/generic_technology.json'`)

```json
{"part": "legs", "code": "leg_gap_infeasible", "fields": ["terminal_gap", "inner_diameter"],
 "message": "Leg gap of winding L (terminal_gap = 190.000 um) cannot be drawn exactly: this geometry allows 1.520 to 50.420 um (grid 0.01 um). Increase the inner diameter, or change the gap or widths.",
 "allowed_range": {"min": 1.52, "max": 50.42, "drc_min": 1.52, "topology_min": 0.0, "grid": 0.01,
                   "winding": "L", "parameter": "terminal_gap"}}
```

## 3a. leg_gap_range(design, technology, stored=False)

```python
r = flux_api.leg_gap_range(design, snap)
r['ranges']['L']   # {'min', 'max', 'drc_min', 'topology_min', 'drawn', 'requested', 'parameter', 'source', 'grid', 'feasible'}
```

The gap of each winding (`L`; `P`/`S` of a two-winding structure) the current geometry can draw exactly,
with every other parameter fixed: `min = max(drc_min, topology_min)` (`topology_min`: a structure's own lower
bound, or room for a TAP lead that leaves between the legs), `max` from the coil size
(the leg must leave the outermost ring's flat edge), intersected with the input domain of the field that
sets the gap, and both ends are verified by generating the design with the end written into
`write_back_field` (the winding's own field); an end that fails moves inward by bisection on the grid
(`geometric_min` / `geometric_max` keep the unverified bounds, `verified: true`). `drawn` is the gap actually
drawn (measured between the drawn conductor edges, odd-grid widths included), `parameter` the
field that sets it (`primary_terminal_gap`, `secondary_terminal_gap` or `terminal_gap`), `source`
`explicit` / `terminal_gap` / `nested_minimum`. A larger `max` needs a larger `inner_diameter`.
`ok` is False when the design does not generate (for a gap outside its range: `leg_gap_infeasible`, the
ranges are still returned).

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
| `structure_options` | `{model, winding_style, leg_placement, crossing_style, turns, center_tap, tap_lead, symmetry_intent, symmetry, symmetry_basis}` for the differential inductor; a two-winding structure reports `primary_turns`, `secondary_turns`, `primary_center_tap`, `secondary_center_tap` and its own drawing options |
| `pins` | every pin, TAPs and ground pins included (below) |
| `bounds`, `grid`, `units` | |
| `metrics` | generator metrics (ring radii, crossover windows, `center_taps` with midpoint, path fraction, attach/route/pin layers, `leg_gap_range`, `tap_side`, `tap_exit_sides`, ...) |
| `shield_extents` | `{pgs_extent, ring_extent}` as numbers, also when the design leaves them blank (`null`: that shield is off); `metrics.auto_extents` holds the automatic ones only |
| `leg_gaps` | measured from the drawn pins and metal, per winding: `gap` (inner edges), `clear` (no metal of any net/layer between the straight legs), `intruders`, `pins` |
| `geometry` | polygons, native vias, ports (omitted with `include_geometry=False`) |

Pin record:

```json
{"name": "CTAP", "net": "L", "layer": "M7", "purpose": "drawing",
 "bbox": [[-5.0, 123.0], [5.0, 128.0]], "center": [0.0, 125.5],
 "access_direction": "top", "kind": "tap",
 "winding": "L", "winding_role": "inductor", "terminal": "center_tap", "generic": "CT"}
```

The pin rectangle is at the outer end of its lead, on the metal the OA writer uses
for the terminal (`evidence.verify_readback` checks name, net and layer). With `tap_lead: "none"` a TAP
pin is the via enclosure of its stack on the TAP metal with `"access_direction": "internal"`: EMX drives it
from all four sides (`emx_adapter.port_contract`), and OA gets `accessDir` top/bottom/left/right. A lateral TAP has two pins of one terminal: the OA writer names the first pin after the terminal and creates the second with a nil name (OA pin names must be unique); readback and EMX group pins by terminal. `metrics.tap_lead_resolved` is always a dict keyed by the logical TAP name (`CTAP`, `PCT`, `SCT`; `{}` without TAPs): a pin renamed in the leg/pin layout (e.g. `CTAP` -> `MY_TAP`) keeps its entry under the logical name. The OA writer draws into a private staging cell of the same library (`<cell>__tfgen_<12 hex>`), saves it, and only then moves it to the target: `ccpRename` without overwrite for a new cell, `dbCopyCellView` without overwrite into an existing cell (`allow_existing_cell`, the staging cell is then deleted). Both refuse when the target cell (or layout view) appeared meanwhile, so a cell or view another session saved under the target name is never reopened, overwritten or deleted, and its other views (schematic, symbol) are untouched. A failed write deletes only the staging cell; the target name is never touched by the cleanup, so a retry with the same name works. The readback opens the target and checks the `tfgenGeometryHash` property before verifying; readback and EMX source use the target cell name. The readback numbers every native via instance on its `VIA` row and its `VIAFIG` rows, so two arrays of one definition at one point (same net, different shape, both kept) are verified separately. `validate_geometry` rejects an identical native via array placed twice (`duplicate_via`) and checks the cuts of arrays on one cut layer near each other cut by cut: `via_cut_overlap` (overlapping or touching cuts that are not the same cut) and `via_cut_spacing` (closer than the smaller cut spacing of the two arrays, x and y spacing per direction, a diagonal pair inside the ellipse with those half-axes; with a zero spacing on one axis a diagonal pair is never a conflict). A via stack whose array would clash with a misaligned array of the same net shares that array instead (`metrics.shared_via_arrays`); a TAP stack shares only an array whose origin is within 2 grid steps of its contact, else that placement fails. The clash forecast used while placing TAPs and the placement itself make the same choice (`GeometryBuilder.choose_array`). `metrics.tap_stacks.<TAP>` reports the TAP via stack of every model with TAP stacks (a TAP drawn on the TAP metal itself has none): `attach_layer`, `contact_via` (the array joining the winding metal, `shared` when it belongs to another stack), `stack_width`, `winding_width`, `cuts` per via level, `full_width_cuts` and `cut_ratio` (minimum drawn/full-width ratio). A TAP stack may carry fewer cuts than a full-width one: check the TAP current separately (current density or EM); Flux does not.

### Minimal example: parameters → pins for a black-box cell

```python
import flux_api
snap = '/path/tech-snapshot.json'          # flux_feasibility.save_snapshot(...) once per PDK
                                           # offline: 'examples/generic_technology.json'
design = {'model': 'differential_inductor',
          'parameters': {'turns': 2, 'inner_diameter': 120, 'width': 10, 'spacing': 3,
                         'terminal_gap': 20, 'center_tap': True,
                         'pgs_enabled': False, 'ring_enabled': False}}
out = flux_api.generate(design, snap, include_geometry=False)
assert out['ok'], out['errors']
for pin in out['pins']:
    print(pin['name'], pin['generic'], pin['layer'], pin['bbox'])
# bounding box of the cell: out['bounds']; metals: out['design']['layers']
```

Same from the shell:

```sh
python3 flux_cli.py generate --json --no-geometry --design design.json --snapshot tech-snapshot.json
# offline, with the files of this repository:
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
the former one-direction pin facing the free end (EMX snaps its label to the nearest edge).  Exception
(`leg_pins.settle_contacts`): two or more differently named pins without `contact` inside one leg (not at its free end)
are taken as `bottom`, because EMX refuses two ports on one edge; `geometry.ports` carries the settled `contact`.  Magnets of a
Passive_TOP keep the contacts as given.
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
   generators measure from different roots, so the two legs or windings of a structure
   may measure differently -- fixed by the model, not choosable per leg); the per-winding gaps (`primary_terminal_gap`, ...) move legs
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
   transformers) in the model schemas (`structures.py` / the coil generators), the `leg_extension` logic, the digest and the registry `leg_fields`; not done.


### Contract 14/15 additions
- `instances[].legs.<leg>`: `path` (TOP frame, root to free end, 0/45/90 degree turns), `width` / `min_width`,
  `max_root_bridge_um` (default 0: the new leg must overlap the kept coil-side stub; with a bridge the first segment
  may be extended back into it). The replaced leg is removed except its coil-side part up to the new leg.
  `transition` per redrawn leg: stub / leg width, lateral offset, bridge, kept stub length.
- Declared rectangles (`bbox_top`, interface `bbox` / `rects`): one pin figure per rectangle, exactly there, on the
  metal of the named leg only.
- `instances[].pgs_riser` `{to, layer: M2, width, pin_length}`: PGS_GND lead from the PGS centre (small M1-M2 stack)
  along the coil axis; PGS_GND is on M2 at its end (contract 15(b); the TOP draws the stack to the AP ring).
- Rings: `gaps` (rectangles, optionally `{bbox, layer}`) cut the frame (contract 15(c)); covered leg crossings are not
  reported.
- `options.report_conflicts`: ring / Active conflicts go to `conflicts` (pre-assembly).
- `--uniform-sources` is added (merged into the caller's `options_text`) whenever the EM cell has internal (bottom)
  ports; it acts on every port region of the run, edge ports included. `--bottom` is managed (not a user option).
- nport metadata: `inputs_fingerprint` (geometry, rings, points, port contract), `solver` (process / layer map /
  executable hashes, tool version, command line, frequencies, port definitions, time-stamp-free GDS hash),
  `solver_fingerprint`, `fingerprint` (both). `interface_v1.em_status(iface, expected_solver=None)` checks all of
  them; `em.ring_hash` is the interface ring hash (top_assembly gnd_ring / vdd_ring records, vco.interface.v1
  section_hash), equal to what the design system's post-layout configuration checks.
- Hashes: `passive_top.digest` = vco.interface.v1 `section_hash` (every float on 0.005 um, ints kept).

### Known gaps (2026-11-30)

- **fmp segmented leg model** (the model fitter's `docs/SEGMENTED_LEG.md`, "已知限制"): transformers with every port
  open have a 30-90 % common-mode Z error (no mid-winding branch; differential mode unaffected, terminated common
  mode <= 2.3 %); pin pairs through a routed TAP have 15-28 % Q error. Sign-off
  post-layout uses the EMX nport (`schematic_nport`).
- **Leg widening on M8**: the generator never widens a leg on M8; Flux only checks declared areas
  (`passive_areas` / `declared_areas`) against Active keep-outs. Legs are widened on their own metal only
  (assembly leg override, section 8).
- **Leg width as a design parameter**: the independent leg width (and polyline legs) exist only in the assembly
  (`instances[].legs`); a single design's legs keep the coil width.
- **Rings**: rectangular frames (with gaps) only, one frame per metal, no vias between rings.
- **PGS_GND**: the M2 lead is drawn for the main coil only; other magnets' PGS keep their M1 centre pin (tied in EM by
  the ring label). The interface `top_assembly.PGS_GND` (old M9 (0,128) convention) must follow contract 15.
- **CT landing on M9** (contract 14, G41): not implemented; the CT pin is on the TAP metal (M7).
- **Active M9 structures** (contract 14.4): checked only when the interface lists them as `active.keepouts`
  (layer + rectangle); the current interface files list none (`hcells` are names only).
- **EMX at low frequency / floating conductors**: the open-circuit Z of a magnet whose pins are all open (no DC
  path to the reference) is ill-conditioned at low frequency: cond(I - S) is in the 1e4 range near 1 GHz and falls below
  100 only near 10 GHz.  L / Q of a pin pair with the CT open then scatter with frequency (deterministic, identical with
  double-precision output), while S is smooth; with the CT AC-grounded (its real termination: the supply) the same data
  give smooth L and Q.  Therefore
  `passive_top.pair_metrics` grounds the CT / TAP pins by default and adds the CT-open values as `<key>|ct_open`;
  every point carries `cond_open_z` (cond_1(I - S)) and `untrusted` (> `emx_adapter.COND_LIMIT` = 300); a singular
  I - S skips that point (warning) instead of failing the extraction.  Assemblies print double precision.
- **Rotation**: R90-type orientations need square via cuts and symmetric enclosures.
- **interface v1**: Flux reads the final schema fields it needs (connection points with bbox, legs with path_um or
  x_span_um/root_box/farthest_point_y_um, rings); `order`, `side`, `kind`, `hcells` are read but not used.
- GUI leg-pin editor: fixed (absolute pins are kept unless edited).
- **Metric conventions**: single designs and campaigns report winding L / Q with every other pin open (the
  CT too), as before.  Raw network summaries (`emx_adapter.summarize_network`, a single design's
  `job['network_summary']`) keep every value and mark points with cond_1(I - S) above `COND_LIMIT` as `untrusted`
  (with `cond_open_z`); only a singular I - S has no value (`skipped`).  Campaign rows drop the values of untrusted /
  skipped points (`untrusted_reason`) and do not score them.  Assemblies (`passive_top.pair_metrics`) AC-ground the CT / TAP pins by
  default (the circuit termination) and add the CT-open values as `|ct_open`; values are kept with `untrusted` /
  `cond_open_z` per point, a singular grounded reduction has no value, is `untrusted` and names its reason.
- **EM record life cycle**: `em.interface_sections` (the Active / TOP section hashes) and the solve hashes come
  only from an EMX solve (the nport metadata); a write-back without an nport for another assembly (geometry or inputs)
  sets `em.assembly_hash` / `em.ring_hash` to `invalidated` and records why (`em.invalidated`), so neither Flux nor
  the post-layout configuration can take the stored nport as current.  Active leg requirements (legs, leg_gaps) are assembly inputs.
- **Leg junction**: an axis-parallel redrawn leg keeps the generated stub only inside the coil outline and
  joins it with one rectangle as wide as the leg, from the root on the winding to half a leg width into the leg (only
  when the leg starts within the generated leg, else `assembly_leg_disconnected` unless max_root_bridge_um allows
  it): no stub overhang beside a narrower leg (which can break a spacing rule towards an Active bar) and no slot beside a wider
  one (G44).  `assembly_keepout_spacing`: a gap narrower than the layer spacing between the Passive metal (as a union)
  and an Active keep-out is an error, same net included (cells do not merge).  Keep-outs are rectangles cut from
  real Active shapes; Flux never checks their own width or density (a `kind: ring_stub` keep-out -- an Active line
  ending on a TOP ring -- or an M8 fragment may be narrow and merges in the TOP).  Only Passive-related rules count:
  overlap outside the declared pin boxes and spacing, for every kind including ring_stub.  For a Calibre check of
  Passive_TOP + keep-outs, split the rules into "Passive related" (failing on Passive_TOP alone, or spacing / overlap /
  enclosure with the keep-outs) and "TOP only" (density, width-type and USER_GUIDE rules that appear only with the
  keep-outs), which the layout generator's full TOP DRC decides.
- **Real-metal connectivity**: `magconn` judges connectivity from the actual conductors, never from
  how a leg or junction was drawn.  Conductors are the `drawing` LPPs of the native stream map only; pin / label
  purposes never conduct, they only attach a pin name to the conductor under the label
  point (TEXT, or a native property-1 pin shape).  Shapes on one metal are joined when they share area or an edge
  of positive length (a corner-only touch is no connection); a via cut joins the conductors it overlaps with positive
  area on both layers; Flux geometry vias are their real cut arrays with each side's own enclosure.  Rules: every
  winding (a net with any shape outside PGS / ring / ground route, ports or not) is exactly one component; a
  component holding a winding and any other net is a short; every component must belong to a winding or a declared
  ground / context net; every declared pin has a label on a conductor of its net, and a label off its nets is an
  error (one name on separate conductors, e.g. GND_RING on the GND and VDD rings with local returns, is a warning);
  no via cut dangles.  It runs (1) in `assemble` on the assembly geometry (`result.connectivity`; failure:
  `assembly_winding_disconnected`, ok false) and (2) in `emx_adapter.export_layout` on the streamed GDS of every
  assembly job (Passive_TOP via `export_gds`, the EM cell before EMX): failure raises, so no EM is solved; the report
  is `job.gds_audit.connectivity` and the nport metadata carries `connectivity` {assembly, em_gds}.  Engine:
  `shapely` (+ `gdstk` as GDS reader) when installed (optional), else `flux-exact` (Flux's own GDS reader for
  BOUNDARY / SREF / AREF / TEXT / property pins; exact overlap from a slab decomposition into non-overlapping convex
  trapezoids, fuzz-tested against shapely); the report names `method` and `reader`.  CLI:
  `python magconn.py LAYOUT.gds job.json`.  Bent generated legs (the leg runs across first): the stub is kept
  along its centre line to the coil outline and the junction rectangle reaches half the narrower width back into it.
- **Connectivity rules**: the GDS check covers the technology's whole conductor stack (every metal
  and via layer, `magconn.conductor_stack(tech)`, passed as `config.conductor_stack` by `export_gds` / `prepare_emx`)
  united with every conductor and via of the job's own EMX `.proc` (`magconn.proc_stack`; e.g. poly joined to
  M1 by the contact layer; an AND / count() layer expression is taken as the union of its layers, conservatively), whether the
  expected geometry uses them or not.  A GDS LPP that the stream map knows but that is no conductor / cut / pin /
  label (prBoundary, text ...) is non-electrical: ignored and listed (`ignored_lpps`, warning); an LPP
  the map does not know is an error (`unknown_lpps`).  Pin /
  label LPPs are every purpose naming a pin or a label in the same stream map the pin audit parses.  The checked cell
  is the job's source cell (the one the pin audit and EMX use), never inferred.  Any two different nets on one
  conductor are a short (GND + VDD, PGS + ring, ground + signal).  The only exception is the assembly option
  `shared_ground_conductors` (list of lists of at least two ground net names; a winding, a net with a driven EM port
  -- e.g. PGS_GND with `pgs_ground: port` --, an unknown name or any other shape is refused).  It is bound into the EM
  geometry (`em.geometry.metrics.shared_conductors`, hence the written EM cell's `em_hash`), the EM contract and
  fingerprint and the assembly inputs hash; `prepare_emx` derives it again from the declaration and refuses a
  mismatch; `emx_adapter.prepare_job` refuses `shared_conductors` in any config (backend / optimizer entries
  included); `em_status` is stale when the solved list is not the declared one.  Each allowed merge is one warning.  `export_gds(..., passive=write_oa record)` checks that the geometry is the one written to the
  cell; the assembly pipeline (write_oa -> export_gds -> prepare_emx and the run-script templates) always passes it.
  Without it the public call still works and the audit says `geometry identity not verified` (warning,
  `geometry_identity`).  `check_gds` re-reads the job's proc (conductors and vias) whatever the stored spec says.
  Threat model: Flux guards against misuse and inconsistency, not against deliberate tampering with job
  files and intermediate products.  E.g. editing a job's `connectivity_spec` (dropping its proc conductors, adding
  `expected.shared`) or swapping a solved GDS / Touchstone are out of scope as attacks; the low-cost guards are: a
  replay (`check_gds(..., process_file=job proc)`, the CLI) is refused when the spec has no proc or another proc;
  `nport_metadata` refuses a job whose GDS / Touchstone no longer match the sha256 the completed job froze; the
  interface write-back refuses an nport whose Touchstone sha256, port order or frequencies are not the solved ones.
  An in-process caller forging the in-memory assembly result and EM-cell record together is out of scope too.
  One physical cut may serve several proc via rules (e.g. the contact cut: PO-M1, psub-M1, nsub-M1); it is dangling only when
  none of them connects.  The EM port contract (signals, grounds, protocol, returns, bottom contacts) and the
  shared-ground whitelist are rebuilt from the assembly in `prepare_emx` / `nport_metadata` (`verified_em`); one
  normaliser (`magconn.normalize_shared`) serves the assembly option, the write-back and `em_status`.
  Single-design EMX (`backend.prepare_emx_job` of a saved generation) keeps the native pin audit only; the
  real-metal connectivity check applies to assembly jobs.  Both engines work on integer nm and use one rule: shared
  area > 1 nm^2, or a shared edge of at least 5 nm (one grid step; 45-degree edges included); a vertex joins nothing.
  A label on several conductors of different nets (a common corner) is `pin position ambiguous`; of one net it is
  fine; the result never depends on shape order.
- **EMX port numerics and companion nport**. Assemblies with `contact_center_1um` pins use `EMX_HP` first.
  This profile uses 1 µm global edges, 0.5 µm edges on M9, double-precision computation, uniform sources,
  `--answer-relative-tolerance=0`, `--relative-tolerance=1e-6`, `--simultaneous-frequencies=0`,
  `--max-blocking=3` and `--print-double`. The solver uses the physical contact-center boxes and defaults to
  single-ended excitation without differential modes. If the first full-grid extraction is untrusted, `EMX_HP_B`
  retries at 0.5 µm globally without a separate M9 override. Explicit `port_numerics` selects one profile.
  Quick diagnostics use one profile. `emx_selection.json` records every attempted profile and its verdict.

  For old pin geometry, the original automatic tiers continue to apply. Assembly EMX with mid-leg
  ports (a signal leg with two or more pins) starts at S3. It sets `internal_region_um` to 1 (`--internal=*,1`:
  every internal port connects through
  1 um, not the whole pin box), `mode_pairs` (`--mode=+P-N` per L1/L2 leg-pin pair at the same distance from the
  root) and `edge_width` {leg metal: 0.5} (`--edge-width=m9,0.5`).  These are managed EMX config keys (validated,
  not accepted in options_text) and part of the solver argv, hence of the solver fingerprint.  `port_numerics: 'S0'`
  keeps the former settings; single designs are unchanged.  Reason (EMX_PORT_NUMERICS.md, an 18-port case): with
  whole-box internal ports and single-ended superposition the tank Q jumped +-20 % with tiny geometry changes; S3
  makes R(f) monotonic and |dQ| <= 3 % against a 6-port reference, at about 2x the EMX time.  Mode pairs are
  ordered by pin name.  Under S3 the Q itself carries an EMX numerical
  sensitivity of about 1 % (the order of the --mode options and the frequency set: same layout and modes in
  another order up to 1.6 %, another frequency list up to 0.6 %); L moves < 0.1 %.  The 3 % trust threshold covers it.
  `prepare_emx(..., companion='auto')` + `run_companion(job, result, ctx)`: a companion few-port solve of the same
  streamed GDS and settings (differential modes dropped) with the pins chosen by topology: every CT / TAP
  pin; on a leg with three or more pins the pin farthest from the root and, for a magnet without CT / TAP, also the
  root terminal (OUT±); every pin of a leg with at most two pins (tail inductor).  Example, a tank with an auxiliary pair: OUTP/N__GM, VDD__CT, SN__AUX,
  SN__GM, TAIL__ISRC; `register_companion(meta, companion_meta, dir)` records it in the nport metadata.
  Single-ended CT-referenced quantities (L_half, L_cm, k) are taken from the companion.
- **Trust criterion**: cond_1(I - S) is information only for assemblies (`pair_metrics` marks a point
  untrusted only when it has no value); S3 raises cond to 500-1600 on accurate results while S0 had ~200 with +-20 %
  error.  `nport_checks` judges trust: R(f) of the pair rising monotonically over the band (`--mono-band`) and
  |dQ| <= 3 % against the companion (`--companion`, default: the registered one) at every acceptance frequency.
  trust = trusted (exit 0), untrusted (exit 1: R(f) not monotonic, |dQ| > 3 % or a band point the companion does not
  cover), `unverified (no companion)` (exit 3; R(f) alone is not enough: one S0 case was monotonic with |dQ| 11 %);
  exit 2 for errors (no comparable point, a requested Spectre comparison without result -- a failed run or a PSF not
  covering every requested frequency; the earlier `spectre_default` is kept).  Frequencies are compared with the EMX
  adapter's printed-precision rule.  Dangling vias are judged per cut layer, then per shape.
  Single-design campaigns keep their cond-based flag.
- **EM staleness by the EM dependency (scheme b, 2026-12-01)**: `interface_v1.EM_DEP_FIELDS` / `em_dependency_hash`
  (INTERFACE_V1_DRAFT, "EM dependency"): connection points, legs, leg_gaps, keep-outs meeting the EM projection
  (magnet bounds and legs, TOP frame, grown by `EM_DEP_KEEPOUT_MARGIN_UM` per layer, default
  `EM_DEP_KEEPOUT_MARGIN_DEFAULT_UM`; with a top-level `layer_rules` block its `em_dep_keepout_margin_um`, section 10)
  on a layer where that magnet has real metal there
  (`passive_top.layer_bounds` -> `passive.magnets[].layer_bounds`) or on a ring strip's layer, passive placement,
  pgs_ground and its fallbacks (top PGS_GND connection point, landing strip), rings (as drawn, openings cut),
  magnets in order with placement and design, options, declared areas, leg layer rules -- every field the assembly
  reads (`EM_DEP_PATHS`, test-checked).  Keep-out tests use sorted corners on the integer nm grid.  The assembly result
  carries `em_dep_hash` (from `assembly_from_interface`), nport metadata and the EM record store it, and `em_status`
  decides on it with assembly_hash, ring_hash, the shared-ground declaration and the solve fingerprint; a change of
  Active hcells, decap or keep-outs away from the Passive body stays current (`em_hints` lists the changed
  sections).  A write-back without nport invalidates the record only for another assembly or EM dependency.
  Records without `em_dep_hash` keep the whole-section rule (one-time backfill: `python interface_v1.py
  backfill-em-dep ...`, INTERFACE_V1_DRAFT).  `interface_v1` imports without Tk / GUI.
- **Contact strips (contract §19)**: an Active contact structure -- keep-out of `kind: contact_strip`, or `contact`
  with `points` / `connection_point` (`passive_top.is_contact_structure`; M9 strip / pad from a capacitor / gm to a
  leg landing; `net`, `connection_point`, `points`) -- may reach between the legs.  `check_constraints` resolves its
  leg (fields cross-checked with the connection-point boxes it meets; none / ambiguous / disagreeing -> 
  `assembly_contact_strip`), allows overlap / touch with that leg only inside and covering its connection-point box,
  and checks the layer spacing to all other Passive metal (`assembly_keepout_spacing`, same net included).  It is no
  EM dependency (EM_DEP_VERSION 5).  A non-coordinate `root` (e.g. `root: true` in a temporary passive section) is
  ignored by the EM projection instead of raising.
- **Contact structures by distance (EM_DEP_VERSION 6)**: `CONTACT_STRIP_MIN_PASSIVE_GAP_UM` = 5.0 um (passive_top,
  re-exported by interface_v1) and `interface_v1.contact_strip_clearance(iface, keepout, assembly=None)`: a keep-out
  meeting connection-point boxes is an Active contact structure (no EM input) when its rest is more than 5 um (integer
  nm; exactly 5.000 counts) from all Passive metal of the layer outside the exemption windows (pin box +-
  `CONTACT_STRIP_WINDOW_FACTOR` (2) x 5 um along its leg's centre line, full leg width; `passive_top.leg_window` / `contact_clearance`).  The marking, `provisional` included, is not hashed.  The passive section stores
  `magnets[].metal` and `legs[].centerline`; the backfill reads the metal from the frozen GDS.  Assembly:
  `assembly_contact_strip_gap` when marking and distance disagree.  INTERFACE_V1_DRAFT has the definition and a sketch.
- **Exact spacing**: `junction_notch` and `assembly_keepout_spacing` measure the union boundary of the
  metal edge to edge (Euclidean, corner to corner included; edges must face each other; a gap another shape covers
  is no gap), no raster, so the time does not grow with the keep-out area.  Abutting an Active keep-out (distance 0,
  no shared area) outside the declared landings is reported as a 0 um gap; the shared boundary is intersected with
  the landing boxes as exact intervals (no sampling).
- **EM staleness**: `em_status` also compares `em.interface_sections` with the present active /
  top_assembly section hashes (legs, leg_gaps ... changed with an unchanged geometry -> stale); nport metadata
  without complete `interface_sections` (legacy, or a section missing) is written as invalidated and is never
  current; a write-back without nport invalidates a stored EM record that lacks them too, so the post-layout
  configuration never selects that nport.
- **G36 auto width**: twice the largest normal distance of the landing rectangle's corners from the
  leg centre line (an off-centre 45-degree landing gets 8.49 um instead of 5.66 um).
- **G44 junction fill, native ablation**: removing the two top-metal fill blocks of an edge-leg pair brings back two
  spacing results; with them L_eff (10 GHz) is +0.012 % and Q -2.5 %.  Accepted.
- **Downstream EM status**: a post-layout configuration (the design system's `hier.em_status`) compares only em.assembly_hash with
  passive.assembly_hash and em.ring_hash with top_assembly.ring_hash.  A change of connection points, legs, keep-outs
  or pgs_ground that Flux has not re-assembled is therefore seen only by Flux (`em_status`, assembly_inputs_hash).
  Flux records em.interface_sections ({active, top_assembly} section hashes of the solve); comparing them with the
  present section hashes in hier.em_status would close this (proposal to the layout generator / Design Studio).
- **tap_lead none, differential R about +30 %** (seen on two campaigns, with a correspondingly lower Q):
  not the TAP stack.  A `none` TAP pin is a four-direction pin, i.e. an EMX internal port; with the default EMX
  source formulation the cells of its region are joined by a zero-impedance return even while the port is open, a
  parasitic path across the winding.  With `--uniform-sources` the `none` pin agrees with the routed tap within about
  1 %.  Fixed: `emx_adapter.prepare_job`
  always adds `--uniform-sources` when any internal shape exists (single designs and assemblies; also one internal
  region of a terminal that has edge regions).  Migration: every earlier EMX result with an internal connection
  region was solved without it and needs a rerun -- tap_lead `none` TAP pins, and any
  other four-direction pin (assembly bottom contacts of older versions, leg pins written as internal).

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

Where the pins are depends on the structure and is documented with each structure pack. Differential
inductor: `L1` bottom left (-x), `L2` bottom right, `CTAP` on the vertical axis (with `tap_lead: auto`, at the top).

## 6. Campaign metadata

EMX campaigns record the drawing style explicitly so fmp can group model packs:
`campaign.json` → `structure_options`; every row → `structure_options`; every
manifest record (`flux.emx.manifest.v1`) → `structure_options` (reserved key).

```json
"structure_options": {"model": "differential_inductor", "winding_style": null,
  "leg_placement": null, "crossing_style": null, "turns": 2, "center_tap": true,
  "tap_lead": "auto", "symmetry_intent": "self", "symmetry": "self", "symmetry_basis": "geometry"}
```

The drawing-style keys are `null` for a structure without drawing options; a structure pack records its own.

A candidate whose `pgs_extent` / `ring_extent` is no axis and blank in the design gets the size of its own coil. Row
and `<id>-candidate.json`: `design.parameters` keeps the `null`, `geometry.metrics` has `body_extent` (`winding_extent` where it differs), `pgs_extent`,
`ring_extent` as drawn; the flat manifest records hold the numbers.

## 7. CLI

```
python3 flux_cli.py catalog [--json]
python3 flux_cli.py check    --design FILE|- [--snapshot S] [--stored] [--json]
python3 flux_cli.py generate --design FILE|- --snapshot S [--no-geometry] [--stored] [--json]
python3 flux_cli.py leg-gap-range --design FILE|- --snapshot S [--stored] [--json]
```

The same CLI also has `models` (registered models with their schema), `preview` (offline preview against a
technology JSON), `packs` (loaded structure packs and load errors) and the pack commands `packs install ZIP --trust-code`,
`packs remove ID`, `packs pack DIR-or-ID` (build an installable ZIP from a pack folder) and `packs verify [ID]`; see
`docs/STRUCTURE_PACKS.md`.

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

Several Flux designs in one cell, for the VCO hierarchy contract's Passive_TOP (all magnetics + legs + PGS), and a
separate EM cell that adds the TOP rings as EM context. Module `passive_top.py`; interface file draft:
`docs/INTERFACE_V1_DRAFT.md` (`interface_v1.py`, which builds the assembly in contract mode).

```python
asm = {"schema": "flux.assembly.v1", "cell": "DUT_PASSIVE",
       "instances": [
         {"name": "IND_TANK", "design": tank_design, "origin": [0, 0], "orientation": "R0",
          "leg_pins": {"L1": [{"name": "TANK_P__B0", "at_top": [-15, -103], "length": 2, "layer": "M9"},
                              {"name": "TANK_P__GM", "at_top": [-15, -153], "length": 2, "layer": "M9"}],
                       "L2": [...]},
          "extend_legs": True},
         {"name": "IND_TAIL", "design": tail_design, "origin": [0, 260], "orientation": "MX",
          "leg_pins": {"L1": [{"name": "SN__GM", "at_top": [9, 343.01], "length": 2, "contact": "edge"}], ...}}],
       "rings": [{"role": "gnd", "outer": [[-133, -270], [133, 394]], "width": 20, "layer": "AP"},
                 {"role": "vdd_ac_ground", "outer": [[-133, -270], [133, 394]], "width": 10, "layer": "M9"}],
       "options": {"contract": True}}
out = flux_api.generate_assembly(asm, snapshot)
```

A complete example that runs offline on the synthetic technology of this repository:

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
- `rings` (`ring` = one ring of role `gnd`): TOP context rings, never part of Passive_TOP; `role` `gnd` (AP GND ring)
  or `vdd_ac_ground` (M9 VDD ring, a second AC ground), `outer` (or `inner`), `width`, `layer`/`layers`, `pin`
  (default `GND_RING` / `VDD_RING`), `net`, `encloses` (default true). No vias between rings.
- `options`:

| option | values | meaning |
|---|---|---|
| `contract` | false / true | VCO contract mode (set by `interface_v1`): the signal ports are exactly the declared connection points (undeclared default pins such as L1/L2/CTAP are dropped: `no_connect`), connection points land from below unless `contact` says otherwise, defaults `reference: local`, `constraints: "contract"` |
| `reference` | `fixed` / `local` | `fixed`: every ground conductor is a fixed ground pin (0 V with the proc stack-bottom), ports single-ended to the stack bottom. `local` (contract): every port returns to the GND ring pin (`local_returns`); the PGS (`pgs_ground: ring`) and the VDD ring carry the GND ring label, which EMX joins, so they are tied to that one reference and present in the port definitions. Needs a `gnd` ring |
| `pgs_ground` | `ring` / `port` | PGS tied to the reference (above) or a driven port |
| `pgs_pins` | `merged` / `per_instance` | Passive_TOP PGS pin: one `PGS_GND` (contract 10.6) or `<instance>__PGS_GND` |
| `ring_pins` | `separate` / `merged` | `fixed` only: one ground pin per ring or one `GND_RING` |
| `shared_ground_nets` | list | ring nets allowed to equal another net (else `assembly_net_alias`) |
| `point_tolerance_um` | 0.005 | a connection point must be drawn at its point in both coordinates within this |
| `check_spacing` | true | same-layer spacing/shorts between instances and rings |

- `instances[].leg_branches` (interface: `active.leg_branches`): side runs of a leg, for a contact beside it: `[{magnet, leg, net, layer | layers,
  width_um, path_um}]`, frame as `legs[].path_um`, 0/45/90 degrees.  The first point lies on the leg, the last is the free end; `layers` is the same
  run on several metals; Flux draws the vias to the leg and between the layers.  Contacts on a branch are ordinary `connection_points` of the
  same magnet and leg, on a metal of the branch, their rectangle fully on it.  The metal is part of the EM solve.  Errors:
  `assembly_leg_branch_off_leg`, `assembly_leg_branch_short`, `assembly_leg_branch_spacing` (anything but its own leg, also the other end of the
  same winding), `assembly_leg_branch`.  Active keep-outs hold; the ban on Passive metal under the legs does not apply to a declared branch.
  Hashes change only when the field is given.
- A contact rectangle of a TAP with `tap_lead` `lateral` must lie fully on the metal of that lead; nothing is moved or lengthened.
- `joined` (interface: `passive.joined`; the rows of `split.joined` in the packaged graph): `[[magnet, terminal, net], ...]`, terminals of a net
  that only magnets use, of several magnets or of one (the two centre TAPs of a transformer; standard port or Flux pin ID), or
  `{net, terminals: [[magnet, terminal], ...], width, layer | layers, path}`; `layers`: the same run on several metals, strapped at its ends;
  a terminal may also be written `{magnet, terminal}`.  Flux draws
  the connection in Passive_TOP (out of each pin along its access direction, straight or with one jog; `path`: your own points between two
  terminals), on the higher of the two metals and at the wider pin's width unless given.  The terminals lose their pins and form one net; the
  metal is part of the EM solve.  A run that touches or crowds a turn is an error (`assembly_short`, `assembly_spacing`), other problems are
  `assembly_joined`.  The result, `assembly.json` and `nport.json` list
  `joined[]` (layer or layers, width, paths, length_um, `connected`: the drawn metal of the net is one conductor).  Hashes change only when the field is given.
- `constraints` (VCO contract 13.2; `"contract"` = the technology's `contract_roles` `leg_layers` / `leg_keepout_below` as `leg_layers` /
  `leg_shadow_layers`; with none declared the leg rules are not applied and `assembly_no_leg_layer_rules` warns. An interface
  takes them from its `layer_rules` block or `active.layer_rules`. `keepouts[].provisional` marks a keep-out for the §19 re-evaluation
  (a marking that disagrees with the distance is no error; the flag is not in the EM dependency, so changing it at delivery keeps a solve valid);
  an old file whose `passive.owner` starts with `layout-gen` and has no such field is inferred once, with the warning
  `interface_provisional_inferred`):
  `leg_layers` (signal legs only on these; a leg elsewhere warns `assembly_leg_layer`; a TAP lead elsewhere warns `assembly_tap_lead_layer`),
  `leg_shadow_layers` (no Passive shape or via metal with area inside a leg's metal footprint beyond its winding:
  `assembly_leg_shadow`), `keepouts` (`[{layer, bbox, name}]`, any shared area: `assembly_keepout`), `passive_areas`
  (declared Passive areas; other Passive metal in a leg footprint should lie inside one; otherwise it warns `assembly_undeclared_area`),
  `min_leg_width` (`assembly_min_leg_width`). Overlaps are shared areas of the actual shapes (> 1e-6 um^2), so
  touching shapes are not reported.

### Output (`flux.assembly.result.v1`)
`ok`, `errors`, `warnings`, `cell`, `grid`, `options`, `constraints`;
`geometry` = Passive_TOP (magnetics only, nets `<instance>_<net>`), `geometry_hash` (canonical, section "hash rule"
in the interface draft), `oa_geometry_sha256` (the OA writer's `tfgenGeometryHash`); `pins` / `ports` (Passive_TOP
pins: signals in port order, PGS grounds; each pin `name`, `net`, `layer`, `bbox`, `center`, `access_direction`,
`contact`, `kind`, `role`, `instance`, `leg`, `from_root_um`, `driven`); `instances[]` (`name`, `model`,
`center_tap`, `no_connect`, `origin`, `orientation`, `design` as drawn, `leg_extension`, `geometry_hash`,
`placed_hash`, `bounds` (everything the magnet draws: coil, legs, stubs, CT lead, PGS, PGS_GND lead), `coil_bounds`
(the winding itself only: no legs, stubs, transitions, TAP / CT leads, side return lines, PGS or PGS_GND lead; what the TOP sizes the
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
passive = passive_top.write_oa(out, library, ctx, cell='DUT_PASSIVE')   # Passive_TOP: no rings; pin-purpose
                                                                            # rectangles + labels added (annotate_pins)
gds, audit = passive_top.export_gds(library, passive['cell'], out['geometry'], ctx, run_dir)   # formal GDS with pins
em_cell = passive_top.write_em_cell(out, library, ctx, passive)              # <cell>_EM: instance + rings + labels
job = passive_top.prepare_emx(passive, em_cell, out, ctx, overrides=emx_settings, run_dir=d)
emx_adapter.run_job(job, ctx['runtime'])
meta = passive_top.nport_metadata(job, out)        # flux.assembly.nport.v1, includes the EM input fingerprint
rows = passive_top.pair_metrics(job['outputs']['touchstone'], meta, [("TANK_P__GM", "TANK_N__GM")],
                                couplings=[(("TANK_P__GM", "TANK_N__GM"), ("SN__GM", "SN__VSS"))])
```

`prepare_emx` refuses a Passive_TOP or EM cell from a different assembly. For an interface-driven
extraction, call `interface_v1.extract_emx` after writing the native cells.

```python
receipt = interface_v1.extract_emx(iface, out, passive, em_cell, ctx, run_dir,
                                   overrides=emx_settings)
```

The operating band and design frequency come from `passive.em_spec` or the explicit `em_spec`
argument. See [the interface fields](INTERFACE_V1_DRAFT.md). The default grid ends at seven times
`f_max_hz` rounded up to the nearest 10 GHz boundary. It includes DC and steps of 0.5 GHz through
30 GHz, 1 GHz through 60 GHz, and 5 GHz above 60 GHz. The automated path adds both band edges
and `f0_hz`. Low-level callers can use `emx_frequencies(extra_hz, base_hz, f_max_hz)`, with the
legacy 100 GHz endpoint when no carrier maximum is supplied. An explicit `frequencies_hz`
replaces the base grid.

For internal ports the extractor tries S3, S4, then S4 with a 0.25 µm M9 mesh. Each attempt
solves a companion on the same streamed GDS and frequency grid with differential modes removed.
Terminal roles group the driven pins by magnet and winding. The Q check uses the farthest
positive and negative landing of each complete winding and AC-grounds that winding's declared
taps. The acceptance test requires nondecreasing R and maximum absolute relative Q error
of at most 3% at every sampled point in the operating band. The full nport, companion and
`emx_selection.json` show the selected tier and the results of all attempted tiers. When every
tier misses the criterion, the attempt artifacts remain available for diagnosis. A trusted
solve also publishes `interface.flux.json` and the per-winding, open-circuit L_eff comparison.

Use `extract_emx(..., quick=True, spectre=False)` for a single diagnostic setting. The extractor
uses seven working-band points by default. An explicit grid must contain 5–7 distinct points
including the band edges. It writes both main and companion check reports, the effective settings,
wall time and sampled process-group peak RSS. Quick extraction returns the check paths and never
writes a sign-off interface. The full-grid workflow keeps its harmonic coverage and solver policy.

Overridable settings include `edge_um`, `edge_width` (process layer to µm), `parallel`,
`frequencies_hz`, `uniform_sources` and `mode_pairs` (explicit pin pairs, `"auto"`, or `[]`).
Legacy pins also accept `internal_region_um`. With an interface in `contact_center_1um` mode,
Flux uses the declared native pin box and rejects an internal-region scaling override.
The interface still carries the actual metal overlap for §19 and leg constraints.
With internal ports, disabling uniform sources is supported as a diagnostic setting.

Every assembly nport deliverable carries `nport_checks` (`python nport_checks.py DIR [--pair P N] --band GHZ ...`,
writes `nport_checks.json` / `.md`). Repeat `--pair` for multiple comparisons, or omit it
to use the recorded winding-role pairs. The reports cover passivity (min eig(I - S^H S) >= -1e-6, numpy, every point), the passivity /
causality messages of Spectre reading the file, and the fundamental-band Q / L error of the pin pair (CT / TAP
AC-grounded, others open) between the nport itself and a Spectre AC on it.  Post-layout simulation reads nports with
Spectre's default reading (`interp=linear`), never `bbspice`, and the checks use the same reading; when Spectre is
not available (`TFGEN_SPECTRE`, the local wrapper, PATH) the causality and Q comparison are skipped and the report
says so.  Spectre runs with the same Cadence environment discovery as the EMX / Virtuoso children
(`runtime_config.cadence_env_file`: `TFGEN_CADENCE_ENV`, else `flux_config.sh`'s `TFGEN_CADENCE_ENV`), with a
`cadence_bridge_env.sh` beside the Flux folder or on `PATH` as the default, if there is one; the report records the script used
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
saved OA geometry, the EM cell rings, the job's port contract), from the result (`em_fingerprint`), and from the
interface file (`interface_v1.em_status`); `write_passive` refuses an nport whose fingerprint differs.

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
leg terminals: `terminal_gap`, `leg_length`, per-winding gaps); `aliases` (own name -> canonical name); `port_layouts` [{id, ports {std: [side, order]}, when (predicates),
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
a switch only offers layouts with the old layout's sense, so the coupling keeps its sign at the fixed terminals), `fit` {leg field: measure} (the leg fields fitted
instead of `terminal_gap`: `['span', winding]` the centre distance of the winding's two legs, `['pair_gap', w1, w2]`
the least centre distance between their legs; the generator reports the effective values in `metrics.leg_gaps`) and
`drop` (fields not carried into that layout). `layout_of` returns the most specific matching layout (most `set`
entries).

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
(`interface_v1.standard_legs` resolves them). em_dep v6 is unchanged: a former file hashes bit for bit as before,
a new-form magnet hashes its resolved design (targets / ports / class are no EM input). `write_passive` restates
the section 27 fields only for magnets already written in that form.

`gds_stream.write(path, cell, geometry, layer_map, pins)` writes a dry-run GDS (polygons, via enclosures, pins with
text); `gds_stream.default_layer_map(technology)` maps metals by `layers[].number`. The signed-off stream still
comes from Virtuoso (`passive_top.export_gds`).

### 9.1 Auto-tuning (W3; contract 27.9)

```python
flux_api.switch_structure(magnet, structure, technology, mode='exact', iface=None, overrides={...},
                          max_extent=None, tap_reach=None)
flux_api.passive_tune(iface, magnet, technology, structures=None, prior=None, bias=None, tolerance=0.10,
                      top_k=5, confirm_k=3, search=None, limits=None)                    # flux.passive.tune.v1
```

**Switch modes.** `exact` takes the parameters as given (the canonical copy plus `overrides`): no size fit, no switch
candidates, no memory; the tuner writes back with it.  `max_extent` (um, outer half width of the winding) is the
available area of 27.9 item 3; a larger winding is refused (`area_exceeded`).  Every mapped / exact switch keeps the
PGS coverage (`pgs_refit`: extent scaled with the winding).  `tap_lead_end` is never carried to the new winding.

**TAP lead end** (27.9 item 2).  New optional parameter `tap_lead_end` (every structure with a routed TAP): the
end of the TAP lead as the distance from the coil centre (the outer edge of the TAP pin); blank = with the legs
(`leg_length`, as before; a blank value normalizes away, so em_dep v6 / geometry hashes of every former design are
unchanged).  In a switch with `iface`, `passive_registry.locate_taps` puts the TAP pin on the TAP landing Active
planned when that landing lies on the lead's axis and at most `tap_reach` (default 25 um = ring coil gap 30 - stub 5)
beyond the lead's own end (`tap_leads[].status` `reached`); otherwise the lead keeps its own end -- never the end a
leg-length fit would drag it to -- and the landing goes to `active_requests` (`unreachable`).

**passive_tune** (module `passive_tune.py`) builds the model fitter's tune spec from the interface -- targets
(`targets`, L from `design_l_nh`, f0 from `passive.em_spec`), the far leg pins Active placed (`leg_terminals`:
anchor, across, width, side), per candidate structure the leg fields / layers the footprint switch fits, its stub,
the turn combinations whose port layout keeps the Active legs, and the area cap (`available_extent`: `targets.area`,
Active box / keep-outs, nearest leg connection point; the ground ring only with `ring_fixed`, since the layout generator fits
the ring around the coil) -- runs the fitter's `quick.tune` with a Flux feasibility callback (`flux_api.generate` of the
exact parameters), and confirms the top candidates and the best of every structure with the exact switch in the
interface.  `selected.switch_spec` is the Design Studio `--passive-switch` entry.  `limits` {param: [lo, hi]} adds the
caller's ranges (the layout generator's registry).  Without an installed fitter (`FLUX_FMP_ROOT`): `fmp_unavailable`.

`estimate=True` (two-winding structures; default off) also searches coils no EMX run backs yet (which ones is
documented with the structure pack).  Such a candidate carries `estimate` (a note), and `estimate_only` is added to the warnings when
it is the selected one: run EMX before using it.  `compact` (true, or Q units per um of outer half width; true = 0.15)
prefers the smaller of the coils that meet the targets.

### 9.2 Legs as tuning variables; stacked layer default (W5a; PLAN section 8)

```python
flux_api.switch_structure(magnet, structure, technology, mode='exact', overrides={...},
                          leg_targets={'shift_um': -2.0, 'pitch_um': {'primary': 52.0, 'secondary': 52.0}})
flux_api.passive_tune(iface, magnet, technology, ..., legs=<vco.layout.leg_limits.v1 row of the magnet>)
```

**Leg targets.** The Active blocks hang below the Flux leads, so a main leg (coil terminal = end of the shortest lead
-> farthest Active connection point) is `depth + (leg_length - 5)`.  With `leg_targets` the terminal fit no longer
holds the leg roots where Active was: `leg_length` = 5 + (old lead - 5) + `shift_um` (the Active stack moves with
the coil; the layout generator re-plans it), and the leg fields (`passive_registry.pitch_fields`: `terminal_gap`,
`primary_terminal_gap`, ... as the parameters use them) are fitted by Gauss-Newton on a finite-difference Jacobian so
that each winding's terminal centre spacing equals `pitch_um[winding]`.  A shift below the shortest lead is clamped
and reported as `legs.deficit_um` (the layout generator takes it out of the Active stack); beyond 500 um as
`excess_um`.  The interface assembly check is deferred (`interface_ok: null`).  The switch result carries `legs`
(`adjusted`, `pitch_um`, `residual`, `deficit_um`).

**passive_tune(legs=...)** builds `leg_vars` for the model fitter: one `leg_shift` in the layout's shift range and one
`leg_gap:<winding>` (inner-edge gap, Active's need) per terminal field; `pitch_params(structure, design, technology,
windings)` measures gap = intercept + slope x field per winding (two generations per field).  The leg model sees
legs of `length0 + shift` at a pitch of gap + winding width, independent of the coil size; the area cap comes only
from `targets.area`.  Confirmed candidates carry `legs_geometry`, and `selected.switch_spec[magnet].legs`
({shift_um, pitch_um, length_um}) is the layout plan's leg input.

The stacked layer default is documented with the structure pack.

## 10. PDK layer roles: roles file and interface `layer_rules`

A layout generator keeps one roles file per PDK in the design system's repository, `data/layout_rules/<pdk>.roles.json`
(schema `vco.layout_roles.v1`).  Flux reads its Flux-facing uses (`functional[*].flux_name`) and uses
only these names: `top_thick`, `crossing`, `tap`, `ring`, `pgs`, `ground_route`, `leg_layers`, `leg_keepout_below`,
plus `em_dep_keepout_margin_um`.  `leg_keepout_below` = metal1 .. top-1 without the ring and crossing uses (on a
six-metal stack e.g. M1-M4: an M5 ring and crossing may lie under the M6 legs; the leg-over-ring capacitance is
the layout generator's receipt field `leg_ring_overlap`, not Flux's).  Module `layer_roles`:

- `load(path)` / `resolve(roles)` -> `{pdk, uses, leg_keepout_below, em_dep_keepout_margin_um}` (the resolved form
  of the interface block, test-checked against the layout generator's output).
- `roles_for_interface(iface, ds_root=None, check_sha=True)`: the file named by `layer_rules.roles_file` under
  `ds_root` (else `$FLUX_DS_ROOT`); a file whose sha256 differs from `layer_rules.roles_sha256` is refused.
- `technology_with_roles(tech, roles)` (roles: path, loaded file or a `layer_rules` block): a technology copy whose
  `contract_roles` come from the roles file (`backend.layer_defaults`: body = top_thick, crossing, tap, ring, pgs,
  ground_route), replacing those of the technology file.  `contract_anchor` is set to top_thick when the plain stack
  would put the windings elsewhere (e.g. a six-metal stack whose top metal is M6); otherwise the plain defaults stay.  A technology
  file's own `contract_anchor` / `contract_roles` (same use names) stay the fallback without a roles file.

**Interface `layer_rules`** (top-level, written by the layout generator, in no hashed section; INTERFACE_V1_DRAFT top level):

- assembly constraints (`interface_v1.constraints`): `leg_layers` = `uses.leg_layers`, `leg_shadow_layers` =
  `leg_keepout_below`, then `active.layer_rules` overrides as before; without the block `CONTRACT_CONSTRAINTS` (M9
  legs, M1-M7 shadow).
- EM dependency: the keep-out margins are the block's `em_dep_keepout_margin_um` (`interface_v1.keepout_margin_um`;
  a layer not listed takes its `default`), else `EM_DEP_KEEPOUT_MARGIN_UM` / `_DEFAULT_UM`.
- PGS_GND lead default layer: `uses.ground_route`, else M2.

The block is **not** an EM-dependency field and is not hashed as such (`EM_DEP_BY_VALUE`): its values act through
the existing paths -- the margins are the dependency's `keepout_margin_um` and choose the keep-outs that count, the
leg layers / keep-out enter `assembly_inputs_hash` as constraints, the ground route enters the geometry.  The
assembly carries the block in `em_dependency_source`, so the result's `em_dep_hash` equals
`em_dependency_hash(iface, result)`.  Where a process's values equal the built-in constants, existing interfaces
give bit-identical section, assembly, assembly_inputs, em_dep and geometry hashes with or without the block (and as
before the change); `pdk`, `roles_file`, `roles_sha256` and `drc_overrides` play no part.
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

### 11.1 Installing and importing (同一安装路径下的 flux 文件夹)

Place the complete Flux directory (this repository, or a portable package of it)
as a folder named `flux` in the Design Studio installation, e.g. `<DS install>/flux/flux_api.py`. Flux modules
import each other by plain module name, so add **that folder** (not its parent) to `sys.path`; there is no
package `__init__`:

```python
import sys
from pathlib import Path
FLUX = Path(__file__).resolve().parent / 'flux'        # <DS install>/flux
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
behind (`TMPDIR` stays empty). No `DISPLAY` is needed. Module names Flux puts on `sys.path` are generic
(`geometry`, `technology`, `structures`, `backend`, ...): DS must not have its own top-level modules of these
names. `version()` runs `git rev-parse` / `git status` in the Flux folder (cwd = the folder, git 1.8 has no `-C`)
and trusts git only when its top level is the Flux folder itself, so a `flux` folder inside the DS repository
never reports the DS commit; otherwise it reads the `VERSION` file the packager writes (`flux_version.py`).

### 11.2 version()

```json
{"schema": "flux.version.v1", "commit": "5b98fe6f3eaeafa5e9682a49331d79afea24be12", "dirty": false,
 "source": "git", "catalog_schema": "flux.catalog.v1",
 "catalog_sha256": "d9d0c1627685fbbacdf4bf0e396e5ac1a6d9512e0ad30920a8873dbd36ea0c11", "em_dep_version": 6}
```

| key | meaning |
|---|---|
| `commit` | `git rev-parse HEAD` of the Flux folder when that folder is the top level of its own checkout; else the `VERSION` file (`{commit, dirty, source, release}`, written by the packager with the same rule: a source inside a parent repository gets `commit: null`, `source: unknown`); else `null` |
| `dirty` | tracked files modified (`git status --porcelain --untracked-files=no` not empty); `null` when unknown |
| `source` | `git` / `VERSION` / `unknown` (`release` added from the `VERSION` file; a `VERSION` file without a commit is `unknown`) |
| `catalog_sha256` | sha256 of `json.dumps(catalog without 'version', sort_keys=True, separators=(',', ':'), ensure_ascii=False)` in UTF-8 (`flux_api.catalog_sha256`). Cache key for catalog / form rules: any change of labels, rules, defaults or ranges changes it |
| `em_dep_version` | `interface_v1.EM_DEP_VERSION` (em_dep hash scheme of the interface) |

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
| `label_zh`, `help_zh` | Chinese label and one-line help (every parameter of every structure; same name with a structure-specific meaning has its own text) |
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
see (defaults only where missing, numbers normalized; inferred parameters as
`check()` does). Every call returns new objects: changing a result of `catalog()` / `form_rules()` never affects a
later call, `check()` or the catalog hash. `fields` are in display order (group order, then catalog order), each
with `name, label, label_zh, help_zh, group, type, unit, default, min, max, step, options, options_zh, optional,
enabled_when` and `requires` / `excludes` as lists of constraint codes. `constraints` are the combination rules of `check()`, one object per reason code, in `REASON_PRECEDENCE` order
(empty for the differential inductor): `code`, `kind`, `when`, `require`, `fields`, `message`, `message_zh`
(`when` / `require` are rule expressions, 11.3).

Rules of use:

1. `values` = the design's parameters, `defaults` only for the missing ones, normalized by `types` (11.3).
2. A field is shown when `enabled_when` is true. A hidden field still goes into the design and is read by check()
   and the constraints (e.g. `tap_side` with `tap_lead: none`): **keep the value the design has**; only a parameter
   the design never had takes its default.
3. A constraint is violated when `when` is true and (if present) `require` is false. The design is allowed when
   none is violated; the first violated one in list order is exactly the reason code `check()` reports (tested on
   random combinations, every catalog combination row and every `tap_side_options` entry).
4. Ranges (`min` / `max` / `step` / `type` / `options`) are separate: `check()` reports `parameter_range` /
   `invalid_option` / `parameter_type`.
5. Geometric feasibility (PDK rules, TAP routing, `leg_gap_infeasible`, `paired_lead_channel`, ...) needs
   `check(design, technology)` / `generate()`; it is not part of the form rules.
6. `new_design_options` lists, per drawing option, what a new design may pick (`{}` for the differential inductor).

### 11.6 sketch(design, technology=None)

Offline drawing for a preview pane. Same validation as `generate()`; never raises.

- **Without `technology`**: the nominal stack (6 metals `NM1`..`NM6`, vias `NV..`) is used: the shared, fictional
  `flux_nominal_technology.json`, or the file that the personal setting `nominal_technology` (`edition_data.json`)
  names, when that file exists; grid and rules, and so the sizes drawn on it, are those of the file. Design `layers`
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

Differential inductor of section 1 without `layers` (abridged):

```json
{"schema": "flux.sketch.v1", "ok": true, "nominal": true, "model": "differential_inductor",
 "units": {"length": "um"}, "grid": 0.005,
 "layers": {"body": "NM5", "crossing": "NM4", "tap": "NM3", "pgs": "NM1", "ring": "NM6", "ground_route": "NM2"},
 "nominal_technology": {"name": "flux_nominal", "grid": 0.005,
                        "layer_stack": ["NM1", "NM2", "NM3", "NM4", "NM5", "NM6"], "note": "sketch only, not a PDK", "layer_set": null},
 "bounds": [[-83.0, -128.0], [83.0, 128.0]],
 "shapes": {"NM5": [{"points": [[-14.845, -70.0], [-28.995, -70.0], ...], "part": "body", "net": "L", ...}, ...],
            "NM4": [...], "NM3": [...]},
 "polylines": {"NM5": [{"points": [[-14.845, -65.0], [-26.925, -65.0], ...], "width": 10.0, "part": "body", "net": "L"}, ...]},
 "vias": [{"bbox": [[9.975, 73.13], [19.715, 82.87]], "lower": "NM4", "upper": "NM5", "part": "crossing"}, ...],
 "pins": [{"name": "L1", "layer": "NM5", "position": [-15.0, -125.5], "bbox": [[-20.0, -128.0], [-10.0, -123.0]],
           "access_direction": "bottom", "terminal": "positive", "winding": "L"}, ...],
 "warnings": [{"code": "signoff_required", ...}], "errors": []}
```

`shapes`: closed polygons (um) per layer with `part` (`body`, `crossing`, `legs`, `tap`, `pgs`, `ring`,
`ground_route`), `net`, `feature`; `polylines`: winding centre lines with their width (where the generator
records one); `vias`: via-array boxes (`include_vias=False` drops them). On errors `ok: false`, `errors` as in
`generate()` and `shapes` empty when nothing was drawn. Every catalog structure's default design sketches (test).

### 11.7 Semantics (catalog()['semantics'], structures[].semantics)

Common definitions for inductors and transformers: `coordinates` (um, origin = coil centre, +x right / +y up at
R0, orientations R0 / MX / MY / R180), `leg_direction` (R0: main legs leave downwards, `access_direction` bottom;
top-side legs upwards), `placement` (`opposite`, `same_side_paired`, `same_side_nested`, `sense`), `tap_side`
(relative to the TAP's own winding legs; structures that offer it), `tap_lead` (`auto` / `routed` / `lateral` / `none`, all
structures with a TAP), `shielding` (PGS / GND ring switches, pins `GND_PGS` / `GND_RING`, `pgs_connect_ring`
link; ownership: drawn into the magnet cell; the rings of a Passive_TOP interface belong to the TOP).
Each structure entry has `semantics.exceptions` and `semantics.port_layouts`: `{id, when, ports, sense?,
registry_layout, note}`; `when` is a rule expression (11.3) and for every allowed design exactly one layout's `when`
holds; `ports` gives every main port `[side, order]` at R0 (side `top` / `bottom`, order sign = x side, magnitude =
rank outwards from the axis, 1 = innermost). Turn-dependent cases are separate layouts. Tested by drawing every layout over the turn parities and comparing each pin.
`registry_layout` names the `passive_registry` port layout with the same ports (`null`: the registry has none).

`semantics.inconsistencies` lists same-name differences between structures that are **reported, not changed**.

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
old PGS / ring are kept as before; a blank extent stays blank and follows the new coil (no refit).

**`layout=<port layout id>`.** `switch_structure(magnet, structure, layout='same_side', ...)` tries only that
layout of the new structure (with the orientation move the Active legs need). A remembered design (`alternatives`)
is reused only when it is that layout (`passive_registry.layout_of` of its parameters, which also fixes the leg
signature) and agrees with every override; otherwise the attempt is `memory_rejected` and the design is mapped as
without memory (also without `layout`). Precedence: an explicit `layout`
wins; an override of one of its `set` parameters to another value is `layout_override_conflict` (`fields` names
them); a layout that cannot keep the Active legs is `layout_incompatible`; an unknown id `unknown_layout`. Without
`layout`, a layout whose `set` disagrees with the overrides is skipped (attempt `layout_override_conflict`; none left:
the same error) -- a layout's `set` never silently replaces an override any more. A layout may carry
`implies` (the value it stands for without writing it into the design (writing the key would change the design's hashes); overrides are checked
against `set` and `implies`.

### 11.9 TAP capability per technology

```python
flux_api.tap_capability(technology=None, structures=None, design=None)   # flux.tap_capability.v1
flux_api.passive_registry(technology=T)                        # + structures[].tap_capable[<technology name>]
flux_api.passive_registry(tap_capable=True)                    # the same on the nominal stack
```

Decided by geometry, not by a table: for every structure and TAP case (inductors `CT`; transformers `PCT`, `SCT`,
`PCT+SCT`) probe designs are generated -- the structure defaults with PGS / ring off and each of its switch
candidates, and the same sized up to 1.5 / 2 / 3 x
the PDK minimum width and spacing of the metals in use (read from the technology rules, opening grown in
proportion), on every registry layer set of the stack and on the library default metals, `tap_lead` auto. The first
probe that draws makes the case `capable: true` (`probe`: parameters, metals and `layer_set`, the registry index of
the layer set -- `null` for the library default metals); `at_defaults` says whether the structure defaults already
draw it (else `condition` names what the probe needed). When no probe draws, the case is **`capable: null`** with
`reason: no_feasible_probe_found` and the error `codes` seen -- the probes found no example, which does not prove
the TAP impossible (never `false`). `design=` (a Flux design of one structure) also generates that design with each
TAP case switched on: `design_check {ok, codes}`; `ok` makes the case capable. Without a technology the nominal stack
is used and `nominal: true`.

**Same-name parameters on a switch.** `switch_structure` maps parameters through `passive_registry` aliases; names with
different canonical meanings are never copied across (`SameNameParameterTests`).

### 11.10 Compat

`flux_api.compat()` (also `passive_registry()['compat']` and `structures[].compat`): per structure, port layout and
feature the record `{since, marker, file, contract, note, in_reference}`. `since` is the first commit of one
development history that has it (marker / file name where the feature lives) and `in_reference` whether the commit
that history pins for its layout chain (`reference`) contains it. Both come from the installation's data file
(`edition_data.json`, `compat_history`); without it `since` and `reference` are `null` and `in_reference` is
`false`. Structures appear only when registered (the differential inductor plus the installed structure packs);
API-only features have `since: null` (the drawn geometry of a design is the same).

### 11.11 extent(design, technology=None)

Estimated boxes without drawing (`flux.extent.v1`): `coil_half_width`, `coil_bounds` (winding body), `bounds`
(everything drawn: legs from `leg_length`, TAP leads -- lateral to both sides, routed to `tap_lead_end` or with the
legs on their exit side, auto as the generator resolves it --, PGS `pgs_extent`, ring `ring_extent + ring_width`),
`bounds_max` (also every lead an `auto` TAP may fall back to), `tap_lead_resolution` (`none` / `predicted` /
`uncertain`: an auto TAP on an on-axis contact whose fallback depends on the drawn shapes), `leg_sides`,
`tap_lead_sides`, `port_layout`, `ring {extent, clear}`, `pgs {extent, covers}` (a blank extent: from the estimated
coil, `automatic: true`) and warnings
`ring_extent_below_coil` / `pgs_extent_below_coil`; `estimate: true`.

Accuracy (declared from measurement, `tests/test_ds_requests.py ExtentTests`, 160+ drawn cases: every port layout and
turn parity, wide windings, half turns, legs 300 um, TAP leads of every kind with `tap_lead_end` 250 .. 300 um, PGS
300 um, ring 400 + 20 um, every `tap_side`): `uncertainty_um` = **20 um** on every side of `bounds` (no drawn
case exceeds it, whatever the structure), `coil_uncertainty_um` =
**10 um** for `coil_bounds`; for `tap_lead_resolution: uncertain` the drawn bounds lie within `bounds_max` + 20 um.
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
right) is the Active order -- what `interface_v1` `active.legs` / connection points of the magnet give; `+-1`, `+-101`
and pin centres in um give the same result (`passive_registry.signature` ranks the positions per side, the switch
uses the same function). `sense` and `moves` optional.
Result `flux.feasible_layouts.v1`: `layouts` [{structure, layout, move, set, registry_when, when, sense, switch}] --
found by `passive_registry.match_layout`, the switch's own matcher; `set` the parameters the switch writes,
`registry_when` the switch's turn predicates (e.g. `[["smaller_turns", "even"]]`), `when` the same as a rule
expression (11.3), `switch` the call that selects it. Bad input:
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
the cause: the same design and layer set draw identically on a real nine-metal stack. Explicit `layers` and real technologies are unchanged.

## 12. DS pre-simulation and EM import (Flux part)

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
another. Numbers in `leg_pins` get the same rounding (`ratio` -0.0 == 0.0). A number field that does not convert
(`"oops"`, `"nan"`, `true`, an integer beyond float range) gives no digest (`ValueError`, never `OverflowError`). **Idempotent**: `canonical_design(canonical_design(x)) == canonical_design(x)`, so a value that rounds to the
default (e.g. `tap_lead_end` 4e-10, which rounds to 0.0 and means the blank default) is handled exactly like one that is
the default; this changes the digest of a design only when a parameter lies within 1e-9 of its default in that way (a
sub-nanometre boundary value), no other digest. Compared with the earlier form, digests of regular designs are unchanged; they change only
for sub-rounding inputs of the idempotent form -- `ring_extent: null` on a disabled ring, `tap_lead_end` 4e-10 (now the
blank default) -- as expected. A leg-pin `length` that rounds to zero (< 5e-10) has no canonical form and the hand-off
record refuses it (`ValueError`). Recording costs about 21 ms (was 7.6 ms).
DS computes
`realized_design_sha256` with it and Flux writes `flux_design_sha256` with it (12.3). Invalid design: `ValueError`.

### 12.1b default_layers(model, technology, parameters=None, layers=None)

```python
flux_api.default_layers('differential_inductor', tech)                          # the complete library default set
flux_api.default_layers('differential_inductor', tech, {'center_tap': True}, {'body': 'M9'})   # what Flux adds around DS's layers
```

The library default metals of a structure on a technology (snapshot or technology dict) -- `backend.final_layers` /
`backend.fill_layers` over `backend.model_layer_defaults`, the one rule the Open… import (the GUI draft) and this
function share, not a second table. The result is the **overlay** to lay over `layers` (the roles the design names) to
get the layers the draft Flux builds holds, i.e. `{**layers, **default_layers(...)}`: the library default of every role
the design uses (`pgs`, `ring`, `ground_route` always; `tap` / `secondary_tap` only when the design has such a TAP,
`lead` never: the draft does not carry them otherwise); `tap` is the library default, moved to another metal when it
equals the body or the underpass metal and the stack has a third (with only two metals it can coincide with one of
them). `crossing` and `tap` move to a metal that draws where the default finds no room (`crossing_layer_auto`,
`tap_layer_auto` above). A role the design names but does not use is reported
as `None` (no metal: `design_digest` drops it). With `layers=None` it is the complete default set. `parameters`
(defaults filled in) decide which roles are used. `ValueError`: unknown model, no technology. It is a convenience for
callers that want Flux's metals; the hand-off record does not depend on it.

### 12.2 quick_model(design, technology=None, *, f_hz, f0_hz, legs, elements=True, name=None, gate=None, pack=None) -- F4

```python
flux_api.quick_model(design, technology=None, f_hz=None, f0_hz=1.055e10, legs={'length_um': 130},
                     name='fmpq_L_TANK')                   # -> flux.quick_model.v1
```

Wraps the model fitter's **`quick.netmodel.model(structure, params, f_hz=None, legs=None, f0=None, sense=None, pack=None,
layers=None, name=None, gate=None)`** (result `fmp.quick_model.v1`). Without an installed fitter the result is
`status: fmp_unavailable` with the reason and still carries `design_sha256`. Flux's part:

- structure + params are exactly `canonical_design(design)` (a blank PGS / ring extent as the number it stands for: the
  fitter reads sizes only) -- the realized design (migration, schema defaults)
  with the digest's number typing, so equal `design_sha256` means equal fmp input (`"8"` and `8` give the same
  model and `params_sha256`); `layers` passed on,
  `sense` from the registry port layout (+1; -1 for mirrored windings; inductors
  none), legs from the caller: `None` = only the design's own leads; `{'length_um': L}` every main leg;
  `{std port: {'length_um': L}}` per leg (a top-level `length_um` is the default for ports not named); every main
  leg needs a finite length >= 0 (numbers read like the digest: `"50"` == 50), unknown ports are refused
  (`invalid_input`). With `technology` the design must generate -- with or without `legs` -- else `invalid_input`
  with the generator's errors (e.g. `same_underpass_layer`), never an estimate; with legs every main pin must be
  drawn (a custom leg pin of `leg_pins` stands for its leg), the leg width, centre pitch and metal come from them. Without a technology they come from the parameters
  (`legs_used[...].estimated`). `legs_spec` is what fmp received.
- **Automatic legs from `leg_length`**: fmp's coil model already contains Flux's 5 um leg stub (`leg_length = 5`;
  `flux_quick.FMP_BUILTIN_LEG_UM`, replaced by the constant the fmp package publishes -- `FLUX_LEG_LENGTH_UM`,
  `BUILTIN_LEG_LENGTH_UM`, `LEG_STUB_UM` or `STUB_UM` on its netmodel / legs module -- when it has one). With
  `legs=None`, a design whose `leg_length` exceeds that gets the excess as the legs: every main leg
  `length = leg_length - 5` (`leg_length <= 5`: no legs, `legs_used` stays `null`). Each `legs_used` entry then
  carries `source: "auto_from_design_leg_length"`, `design_leg_length` and `fmp_builtin`. An explicit `legs` is used
  as given (no `source` key, nothing added). The excess is read at the digest's precision (`leg_length` rounded to 1e-9,
  so `5` and `5.0000000001` both add nothing). Without a technology each winding's port pitch is its own gap plus the
  leg width (`primary_terminal_gap` / `secondary_terminal_gap`, else `terminal_gap`). If fmp refuses the automatic legs
  (`invalid_input`, e.g. it does not know the PDK's metal name) the model is retried with the fmp metal of nearest sheet
  resistance (fmp's leg spec takes a metal only by the name of its own table),
  else without a metal name (fmp default M9), then without legs; the warning `auto_legs_relaxed` (with `detail` per
  metal: drawn metal, its sheet resistance, metal modelled, its sheet resistance; `legs_used[].fmp_layer`) says which.
  The mapping is per leg: a metal fmp knows stays as drawn, only a refused leg is mapped (a leg whose PDK sheet
  resistance is missing, `inf`, `nan` or <= 0 goes to fmp's default alone). Modelling the PDK's real resistance can change
  the fit-gate result against the unmapped default (a tight `gate` may give `fit_gate_failed` where the default M9 passed:
  the legs are no longer too conductive). A PDK that fmp lets name its own sheet resistance would need an fmp interface (not added) (explicit legs are never relaxed); pass `legs={'length_um': 0}` to ask for no legs at all.
- **Technology of the pack** (`calibrated_technology`, `requested_technology`): the pack is calibrated for one
  process (fmp's `calibrated_technology` / `process`, else `process` of the pack's `manifest.json`); `requested_technology` is the name of the `technology` argument (`null` without one). Both are always in
  the result. When both are known and differ (the same process only when the names are the same or listed together in
  `flux_quick.TECHNOLOGY_ALIASES`, taken from the installation's data file; a variant of a process (e.g. a low-power
  flavour) is a different process), a result that would be `ok` becomes **`proxy`** (the numbers are
  those of the pack's calibrated process, not this technology's), with the warning `cross_technology_proxy` (`calibrated_technology`,
  `requested_technology`) and the message added to `reasons`; any other fmp status is kept (the warning is added
  too). The automatic leg-metal approximation across technologies (e.g. a PDK's M6 or AP the pack does not know,
  mapped to the nearest sheet resistance) is the same `auto_legs_relaxed` warning with `detail` and
  `legs_used[].fmp_layer`, so a `proxy` result shows both.
- adds `design_sha256` (12.1) and `flux {commit, dirty, source}`; fmp's own fields stay (`params_sha256`, `fmp
  {commit, dirty}` + `path`, `found_by`, `pack {path, manifest_sha256, verified}`, curves, `at_f0`, `srf_hz`,
  `valid`, `f_valid_max_hz`, `in_box`, `reasons`, `uncertainty`, `network`, `fit_error`, `fit_band_hz`);
  `schema` becomes `flux.quick_model.v1` (fmp's is kept as `fmp_schema`); convenience `prior_elements` (elements set
  from priors: the UI marks them) and `uncertainty_p90`.
- `status`: fmp's `ok` / `fit_gate_failed` (the network is still given; DS decides) / `out_of_domain` /
  `unsupported_structure` (no proxy of the same class: fmp is always asked for the design's own structure) /
  `invalid_input`; plus `proxy` (Flux: an otherwise `ok` model of another technology than the pack's); plus `fmp_unavailable` (fmp not found, import failure, `api.PackError`). Any other exception of
  fmp becomes `invalid_input` with the reason. Never raises.
- The fmp response must say `schema: fmp.quick_model.v1` and a known status, else `fmp_unavailable` (an unknown or
  missing schema is refused); its `class` must be the requested one; `network` must be an object; with `status: ok`
  a network with a Spectre `subckt` declaration is required (a `fit_gate_failed` model may come without netlist).
  `network.terminals` must be the standard-role order of the design's ports with SUB
  last -- inductor `P N [CT] SUB`, transformer `P1 P2 S1 S2 [PCT] [SCT] SUB` -- and the Spectre `subckt` must declare
  the same ports in the same order (fmp names the formal nodes `n_<terminal>`, SUB as is); nothing is reordered, a
  mismatch refuses the response (`flux_quick.check_network`). `elements=False` drops the network.
- **fmp discovery** (`flux_quick.fmp_root()`; a folder counts when it has `modelpack/quick/netmodel.py`; **the same
  function chooses the checkout for `quick_model` and for `passive_tune`**, which imports it as the public
  `modelpack` -- a different one imported earlier in the process is dropped first -- and records `fmp {path,
  found_by}` in its result like `quick_model` does):
  1. `$FLUX_FMP_ROOT`;
  2. `$FMP_ROOT` (the former variable; older callers set it);
  3. `FLUX_FMP_ROOT` in `flux_config.sh` next to Flux (`export FLUX_FMP_ROOT='../fmp'`; relative to the
     Flux folder; `${VAR:-default}`, `${VAR}`, `$VAR` and `~` are expanded, any other `$` / backquote form is an
     error, not a guess);
  4. sibling folders of the Flux folder: the fitter's folder names listed in the installation's data file
     (`edition_data.json`, `fitter_folders`; the main repository first, then git clones of it, master / main
     checkouts first) and `../fmp` (`found_by` `sibling...`);
  5. the checkout of an `fmp-app` found on `PATH` (there is no built-in host path).
  A folder named in 1, 2 or 3 without netmodel ends the search (`fmp_unavailable`, no silent switch to another
  checkout). `quick_model` loads the checkout under a private package name per path (`flux_fmp_<sha12>`), so it never touches the public `sys.path` / `sys.modules['modelpack']` that `passive_tune` uses; both import the same checkout. To pin DS to another checkout (e.g. a branch clone), point `FLUX_FMP_ROOT` at it; `fmp.found_by` says which rule chose the folder.
  fmp needs numpy (Flux does not); `out['fmp']` records the path, how it was found and its commit.

### 12.3 DS hand-off package ds.flux_handoff.v1 -- F2

`app.py --design FILE` and **Open…** accept `{"schema": "ds.flux_handoff.v1", "design": {...},
"ds_handoff": {...}}`. Module `ds_handoff.py` (pure helpers).

- **Hand-off without geometry (r17).** DS may send only what changes the symbol / pin count: `design.model` (the
  structure), the flags `center_tap` / `pgs_enabled` / `ring_enabled` / `pgs_connect_ring` (and other non-size
  choices), `design.leg_pins`, `design.library` / `cell`, plus `ds_handoff.geometry = "none"`, `expected_ports`,
  `em_hint`; `design.parameters` may be absent or flags only and `design.layers` absent (`ds_handoff.unwrap`). A
  package is geometry-free when it says so or names no size (number) field of the model (`ds_handoff.geometry_free`).
  The marker is `"none"` on both sides; the value `"flux"` of older DS packages is read as the same and written back as
  `"none"` (the old value stays in `ds_handoff.geometry_legacy`; `ds_handoff.normalize_geometry`).
  Flux then completes it (`ds_handoff.complete_sizes`): every size the user's draft of that structure holds (the
  current draft when it is the same structure, else its saved draft) is kept, other sizes take the structure's
  defaults, non-size choices (leg quantization, lead style, shapes) take the structure's default (not the
  compatibility fallback for old design files); the metals come from the bound library (winding on the top thick
  metal, `backend.coil_anchored`). With a PGS-to-ring link the ring is at least as wide as the link's via stack needs in
  that library (`backend.fit_linked_ring`; `import_report.ring_width` holds the new width, null when unchanged).
  `import_report.sizes_from` is `your draft` or `structure defaults`; the status line
  says so. A package with sizes loads as before. A hand-off loaded at start (`--design`) is applied at once when the
  draft is valid (preview only; Generate stays a separate step), and the EMX solver frequencies follow its
  `em_hint`; the note stays visible after EMX path detection.
- Only `design` draws geometry, through the same `apply_design` as any design file (minimal-JSON rules: missing
  parameters take the defaults, missing metals the library defaults). Parameters / layer roles the model does not
  have are left out (`dropped`); numeric strings of number parameters are converted (`coerced`). `library` / `cell`
  are suggestions: a library that is not loaded gives way to the current one (reported), the cell is kept when
  given.
- `apply_design` now returns (and keeps as `app.import_report`) `flux.import_report.v1` = `{dropped, coerced
  {key: [from, to]}, filled, given, canonical, flux_design_sha256, library?, cell?, ds_handoff?, warnings?}` (`given` is the design as DS wrote it, passed through; `canonical` is `canonical_design` of the applied design) -- for every opened file, so the keys a
  plain `tfgen.design.v2` file names but the model ignores are listed instead of dropped silently. The status line
  names dropped and adjusted keys.
- The `ds_handoff` block stays on the draft (`app.ds_handoff`, base = the draft right after the import) and goes with
  `Sync` into the EMX campaign source. Every candidate writes it **unchanged** plus `given`, `canonical`, `flux_design_sha256`
  (`design_digest` of that candidate's design), `modified`, `changed_keys` (parameters and `layers.<role>` the user
  changed in the GUI or a sweep varied), `flux_library`, `flux_cell` into `c<id>-candidate.json` `design.ds_handoff`
  and into `job.json` / `manual-replay.json` `inputs.ds_handoff` (a record, not a frozen file: the input-hash check
  exempts exactly this name; every other `inputs` entry must have `path` and `sha256` and match, else the job stops).
  `design.leg_pins` of the package is kept (validated like any design file); `changed_keys` also reports `model` and
  `leg_pins`, and the digest includes the pins. The record
  holds only what Flux knows for certain: `given` (what DS's package gave -- `model`, `parameters`, `layers`,
  `leg_pins`, passed through unfiltered; `ds_given_*` on the draft), `canonical` (`canonical_design` of the design
  that was actually generated: the final parameters, metals and leg pins, whatever the import completed or a
  candidate changed) and `flux_design_sha256` (its digest, `design_digest`; `null` with `flux_design_sha256_error`
  when the design has none). **Flux does not rebuild DS's digest from `given`**: there are no replay overlays
  (`params_filled`, `layers_filled`, `leg_pins_filled` were removed together with the self-check that raised
  `RuntimeError`); DS compares its own `realized_design_sha256` with `flux_design_sha256`, and reads `canonical` when
  they differ. `modified` / `changed_keys` are reference information: working them out never fails the record
  (on an error both are `null` with `changed_keys_error`). `changed_keys` after a model
  switch is `model` plus the new model's parameters the user set (different from the new defaults and from the old
  draft); an explicitly written default is no change. `modified` / `changed_keys` are measured against the **baseline**: the design Flux draws, with no manual edit, for the
  candidate's model from what DS gave (`ds_handoff.baseline_design`). It is built from the functions the GUI itself uses, so
  it cannot disagree with it: for DS's own model the import (parameters completed as a stored file, metals by
  `backend.final_layers` = `fill_layers`); for another model the model switch (`backend.switch_value` /
  `switch_default` for every parameter outside `backend.SHARED_KEYS` -- the target model's saved draft when the GUI's
  switch restored one, taken from a deep-copied snapshot made when DS's design arrived (`app.ds_import_drafts`; an edit made
  later in the session, switched away and back, stays a reported change), else its defaults; its leg pins come with the
  draft --, `backend.preferred_layer` for every metal outside `SHARED_ROLES`, no leg pins); then the same
  completion the campaign source gets (`effective_layers`, and a TAP metal derived for the candidate's own parameters,
  `backend.derive_tap_layer`). `changed_keys` is `canonical_design(candidate)` against `canonical_design(baseline)`, key by
  key -- the very content the digest holds, nothing filtered (a `layers.lead` sweep, a moved leg pin, 8.0000000006 -> 8.0
  are changes; a written default, the metals Flux fills in, a TAP metal derived for a disabled TAP are not) -- plus `model`
  when the model is not the one DS gave. So the digest of the candidate differs from the baseline's exactly when
  `changed_keys` (without `model`) is not empty. `modified` = `changed_keys` is not empty.
  The baseline's layers come from the same pipeline as a zero-edit candidate's, with no rule of its own for any role:
  the metal each role's field holds (DS's, else the library's) is kept for the roles the source's parameters use
  (`backend.draft_layers`: so a `lead` DS named that the GUI omits is not in it, and sweeping `layers.lead` is reported),
  completed by `backend.complete_layers` (what `capture_generation_context` does), and a TAP metal the draft did not hold
  is derived for the candidate's own parameters (`derive_tap_layer`). Known, rare: changing the library after the import
  and then restoring a saved draft can report `layers.secondary`. It is kept out of the design the generator sees: geometry and hashes are unchanged. Loading a design
  file that is not a hand-off ends it.


### 12.3a Workspace library: bound technology and hand-off conflicts

The GUI binds one **existing** design library of a workspace at the start (Load library: pick a `cds.lib` or a
workspace folder in a file dialog, choose one of the libraries it defines; or `TFGEN_LIBRARY`, see PORTABILITY.md).
Flux does not create libraries: every generated cell is written into that library (`backend.register_library` ->
`backend.generate` -> `cadence.write_cell`, checked against the library's `readPath` and attached technology), and
because the library is defined in the workspace `cds.lib`, Virtuoso's Library Manager lists it with the new cells.
`workspace_library.py` is the pure part (cds.lib parsing: quotes, INCLUDE / SOFTINCLUDE, UNDEFINE, relative paths from
the folder of the file as named (of the link for a symlink), `#` / `--` as separate words only).

While a library is bound the session is **locked to its technology**: the library list shows only that library and
every metal comes from its attached technology. A `ds.flux_handoff.v1` package whose `design.layers` name a metal that
technology does not have is imported with the library's own choice for that role (the same library defaults as a zero-edit
import), and `import_report` gains a `warnings` list (present only when there is something to say; no existing field
changes, the hand-off fields are untouched):

```
{"code": "layer_conflict_workspace_tech", "role": "body", "given": "M12", "used": "M9",
 "library": "<bound library>", "technology": "<its technology>", "message": "..."}
{"code": "library_conflict_workspace", "role": null, "given": "<library DS named>", "used": "<bound library>", ...}
```

`given` is what the package asked for, `used` what the draft holds now. The same messages are in the GUI's warnings
table and the status line after the import. `layers.<role>` also stays in `coerced` as before.

### 12.4 app.py --design FILE [--context JSON] -- F1

Loads FILE (tfgen.design.v1 / v2, minimal JSON, ds.flux_handoff.v1) into the draft on start, via `load_design_file`,
the path of **Open…**. Until a library with a PDK is bound the file waits and is applied as soon as one is loaded -- no
error exit. While it waits the draft already shows the file's parameters (model and the parameters the model has), and
the status names what is missing ("Design X: 5 parameter(s) of differential_inductor shown in the draft. Missing: a
design library (Load library) and its PDK technology. ...", also as a library warning); metals and the layout come
with the library. A hand-off's `ds_handoff.em_hint` fills the EMX solver frequencies (a low point of at most 0.2 GHz,
`f0`, `2*f0`, a regular grid up to `f_max_hz`) once per hand-off, as a list the user can edit in EM settings… > Frequency.

### 12.5 switch_structure without an interface -- F5

DS without a layout gets the realized design from a stock pseudo-magnet `{name, origin, orientation, design}`:
`flux_api.switch_structure(stock, structure, technology=T, mode='footprint' | 'mean_diameter' | 'exact',
overrides=..., memory=False)` -> `out['magnet']['design']` (the size-fitted / exact parameters and metals). No
`iface`: no assembly, no TAP landing requests (`interface_ok` absent). Without a technology the registry data and
`check()` decide. Then `check()` / `design_digest()` (12.1); tested in `SwitchWithoutInterfaceTests`.

### 12.6 Single-design EMX port contract, checked

`emx_adapter.port_contract(geometry)` on the drawn pins (tested for every port layout and turn parity, with and
without TAPs and PGS): protocol `fixed_ground_pins`; `GND_PGS` / `GND_RING` are undriven fixed-ground ports (not
`included`, not in the sNp); reference "proc stack-bottom reference with selected ground contacts fixed to zero";
one driven port per pin name (a lateral TAP's two same-name pins are one port), TAP included; roles by label
`L1 -> P`, `L2 -> N`, `CTAP -> CT`, transformers by name. **Difference to F.3:** the Touchstone order
(`emx_campaign.snp_port_order`) is the order the generator emits the pins, which depends on the layout.
Inductors are always `L1 L2 [CTAP]`. DS must map by the labels of `snp_port_order(candidate.network.ports)`, never
assume `P1 P2 S1 S2 PCT SCT`. Not changed (it would renumber existing results).

## 13. Other EM solvers and server submission

Code: `em_solver.py` (profile registry, shared settings, run.sh text, server submission, result location, site
values), `solver_profiles/` (one module per solver or submission profile) and `emx_adapter.py` (jobs, stages,
import).  EMX is built in and unchanged: its command line is byte-identical to before (locked by
`tests/test_em_solver.py`).  The page selects the solver at the top of "EM settings" (EMX and every available
profile); each solver keeps its own values.

### 13.1 Profiles

A module of `solver_profiles/` with a `PROFILE` (`em_solver.SolverProfile`: option mapping, defaults, the settings the
page shows, result file pattern) adds a solver; one with a `SUBMISSION` (`em_solver.Submission`) adds a run mode.
A profile whose file is absent does not exist: nothing else names it.  `external.py` (the solver below) is always
there; further profiles are site solver packs; an added profile documents itself in its own file under `docs/`.

### 13.2 External solver: command template

Flux knows nothing about the external tool; you write its command line once as a template in `FLUX_EXTERNAL_SOLVER_COMMAND` (flux_config.sh).
EM settings then offers the solver and shows the template under Command; without it, the window has EMX only.
Scalar placeholders are shell-quoted when filled; list placeholders are built from an item format per entry (each
value quoted) and joined with spaces; `{options}` is the Options field, inserted as written.  Literal braces are
written `{{` / `}}`.

| Placeholder | Filled with |
|---|---|
| `{exe}` | solver program (setting, `FLUX_EXTERNAL_SOLVER`, or leave it out and name the program in the template) |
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

Ports come from the EMX port contract (`P000` ...; signals first, then ground pins) and keep the EMX numbering and pin
labels.  Every port is in `{include}`, ground pins too, as in an EMX campaign (setting `include_grounds: false` of the
solver leaves the grounds out).  The S file port order is the include order; `snp_port_order` maps it back to the pin names.  Temperature and
Corner take several values (space or comma separated).  The frequency grid is start:step:stop (GHz, at most 1024
points).  Frequency batches and companion solves are EMX only.

Result files: "Result file pattern" (or `FLUX_EXTERNAL_SOLVER_RESULT`) names the Touchstones the tool writes, with
`{name}`, `{corner}`, `{temperature}`, `{n}`, `{nports}` (required) and `*` for any text; default
`{name}_{corner}_{temperature}_{n}.s{nports}p`, one file per corner / temperature combination, n counting from 0.
Flux matches the temperature as a number (25, 25.0, 25.00) and the corner without case, imports every file, uses
n = 0 for the metrics / UI, and copies the others to `results/` as `<name>__<corner>_<T>C_n<k>.sNp`; the campaign row
lists them in `extra_results` (corner, temperature, n, path, sha256).  If no file matches, `<name>.sNp` /
`<name>*.sNp` are tried, and then the error lists the files in the job directory.  The S file frequencies replace the
requested grid in the record (a warning notes a difference).

### 13.3 Server submission with your own scheduler (run mode `server`)

For every solver, EMX included.  "Submit command" (or `FLUX_SUBMIT_COMMAND`) is the command of your scheduler with
`{script}` (required: the run.sh of the job) and optional `{account}` `{queue}` `{cpu}` `{mem}` `{log}`, filled from
the fields below it (or `FLUX_SUBMIT_ACCOUNT` ...).  The command must wait until the server job has finished (a
blocking / interactive submission).  Flux writes `run.sh` (mode 0755, through `jobfiles`) into the job directory:
`#!/bin/bash`, `set -o pipefail`, then the full solver command line; then it runs the submission command there as a
managed child (stdout and stderr to `logs/solver.log`; no `&`).  Timeout and Stop apply to that process (Stop ends the
local submission client; whether the server job is also cancelled depends on your scheduler).  Afterwards the result
is located and imported like a local run.  `parallel` larger than `cpu` gives a hint, no error.  Every child (solver,
submission) starts through `_native_command`, i.e. the same run-identity check and `TFGEN_ALLOW_ROOT` rule as EMX.

### 13.4 Run record

`job.json`: `solver`, `command_line` (the full shell text), `execution` (`mode`, and for a server run
`<prefix>_argv`, `<prefix>_command`; prefix `submit` for mode `server`), `solver_argv`, a record named after the
solver (settings, ports, corners, temperatures, work dir), `<solver>_results`, stages named after the solver or the
prefix.  `campaign.json`: `solver`, `run_mode`; each row: `solver`, `run_mode`, `command_line`.

### 13.5 Your own defaults

Order of use: setting on the page, then environment (`flux_config.sh`), then `flux_site.json` beside `em_solver.py`
(one object, e.g. `{"external_tech_file": "...", "submit_queue": "..."}`), then empty.  The names are those of
`em_solver.environment_names()`.  `flux_site.json` holds the values of one site and belongs to that site's copy only;
`tests/test_em_solver.py` fails when one of its values appears in another file.  Its key `emx_process_folders`
(`{technology library: [folder, ...]}`) lists where EMX process files lie (15.4a).

## 14. Layer map (GDS stream) and the run log

### 14.1 Where the layer map comes from

The layer map (`layer purpose gdsLayer gdsDatatype` per line) is the stream map of the GDS export: it is strmout's
`-layerMap` and gives every pin its GDS layer / datatype.  It does not depend on the solver, so every solver needs the
same file; a solver's technology file is not a layer map.  `emx_adapter.discover_config` takes the first of:

1. the explicit field: EMX settings > "Layer map (GDS stream)" (Browse), config key `layer_map`;
2. the environment: `TFGEN_LAYER_MAP`, then `TFGEN_EMX_LAYER_MAP` (both accepted; the first one set wins);
3. `EMX_layer_table` of the emxconfig.il for this technology -- only when it names an existing file; a missing entry or
   file is not an error, the search goes on;
4. automatic detection (`layer_map.auto_detect`).

A file named by 1 or 2 that does not exist is an error (nothing is silently replaced).  the setup of another solver does not need
emxconfig.il: no EMX process, no `EMX_layer_table` entry and no EMX executable are required (an emxconfig that happens
to be found is only one optional layer-map source, step 3).  `passive_top.solver_record` also accepts a job of another solver.  The settings page shows the map in use and its source (explicit /
environment / emxconfig / auto-detected) under the field; a blank field means "detect".

Automatic detection.  The technology library is the library of the workspace's `cds.lib` (`workspace_library.parse_cds_lib`)
whose name is the attached technology.  Roots, in this order: that library's directory, then its parent, grandparent
and great-grandparent, then the workspace directory.  Below each root Flux looks at: the root's own files; `stream/`,
`streamout/`, `strmout/`, `layermap/`, `layermaps/`, `layer_map/`, `map/`, `maps/`, `tech/`, `techfile/`, `cds/`
directly under it; and `<root>/*/stream/*`, `<root>/*/streamout/*`, `<root>/*/strmout/*`, `<root>/*/layermap*/*`.
File names: `*.layermap`, `*.layerMap`, `*stream*.map`, `*.map` (best to last); names containing `display`, `rcx`,
`qrc`, `lvs`, `drc`, `xrc`, `pex`, `fill`, `dummy`, `density`, `antenna`, `calibre`, `ict`, `itf`, `techmap`, `devmap`,
`model` are skipped.  Content check: at least three rows with two names and two integers (`M9 drawing 125 2`);
files above 4 MB or beyond the first 300 examined are skipped.  Selection: once the pin LPPs are known
(`prepare_job`), the candidate that maps most of them wins, then the better name, then the nearer root, then the path;
all candidates are recorded (`job.layer_map_info`, `flux_run.log`).  Nothing found: the error lists the searched
locations and names the two ways out (Browse in EMX settings, or `TFGEN_LAYER_MAP`).

### 14.2 Run log: flux_run.log, flux_run.json, flux_runs.tsv

Every campaign (a single EMX run is a campaign of one candidate) writes, in its campaign directory (written with
`jobfiles`, append only, owner of the directory), by `run_log.RunLog`:

* `flux_run.log`: plain text, one timestamped line per fact (`time LEVEL [stage] [candidate] message`).  Header (Flux
  version / commit / dirty, run user, design user, host, workspace, cds.lib, library, technology), every effective
  setting (solver, run mode local / server with account, queue, cpu, mem, frequencies, accuracy, parallel, timeout,
  temperature and corners), per candidate the key paths with their origin (executables, solver technology file or EMX
  process, layer map and its source and all candidates, strmout, cds.lib, GDS, `run.sh`, submission command, run directory,
  logs directory, result file, the strmout and solver command lines), the stages (`setup`, `export`, `stream`,
  `gds-audit`, `solve`, `version` / the solver / the submission, `import`, `validate`) each with START and END (status, exit
  code, seconds, log file), progress, every WARNING, every ERROR (followed by `-> details: <file>`), and a last line
  `RESULT: SUCCESS|FAILED ...; failed stage: ...; next, read: <file>`.
* `flux_run.json`: the same as data (`header`, `settings`, `job_settings`, `paths`, `stages`, `messages`, `candidates`,
  `logs`, `result`; schema `flux.run.v1`).
* `<campaign root>/flux_runs.tsv`: the parent of the campaign directory gets one line per run:
  time, run directory, solver, `success` or the failure status, run id.

A logging error is kept in `RunLog.broken` and never stops a run.  The older receipts are unchanged: `setup.log`
(campaign level), `<id>-setup.log`, `<id>-candidate.json`, `index.json`, `index.csv`, `campaign.json`, `completion.json`,
`job.json`; `flux_run.log` names each of them.

`campaign.json` has `producer` = `{tool: "flux", version, commit, dirty}`, written when the run starts: the Flux the running
process was started from.  A results folder belongs to one run (a run always opens a new folder, nothing continues an old
one), so one producer covers every result in it.  `<id>-candidate.json` is the row of `index.json` plus
`schema: "flux.emx.candidate.v1"`; files written before this have neither key and are read as before.

### 14.3 Log directory of a candidate

All consoles and tool logs of one candidate are in `<campaign>/<id>/logs/`:

| file | content |
| --- | --- |
| `solver.log` | console of the solver: EMX, another solver (through `run.sh`) or the submission program |
| `stream-console.log` | console of the strmout run |
| `stream.log`, `stream-summary.txt` | strmout's own log and summary (`-logFile`, `-summaryFile`) |
| `version-console.log`, `source*-console.log`, `source*-ocean.log` | EMX version query, native source check |
| `setup.log` | the candidate's setup / error text (also for a candidate that failed before its directory existed) |

Decision: the logs were moved into `logs/` (instead of leaving a pointer file) because the stage records in `job.json`
(`stages[].log`) and the rows (`log_path`) carry the real path, so every reader that follows those records still finds the
log, and one directory is what the user wants to open.  Exceptions that stay where campaign readers look for them:
`<id>-setup.log` and `setup.log` at the campaign level (the logs/ copy is added, not instead).  `logs/` is also the
directory is the job directory's `logs/`, so a solver that writes `logs/` in its work directory puts its own log beside Flux's.  With
`cleanup_intermediates` the candidate directory (and its `logs/`) is removed after a success; `flux_run.log` then keeps
the stage record.

### 14.4 Viewing logs in the EMX page

Right-click a candidate in the results table: View solver log, View Flux run log (opens at the candidate's id), View
setup / error log, View strmout (stream) log, Open run folder (shows and copies the path; opens the file manager when
one is available), then Candidate details / Copy SNP path / Copy layout identity.  The viewer (`log_viewer.LogViewer`)
is read-only, scrolls, searches (Find / Next / Previous, Ctrl+F), refreshes (Refresh / F5 / Auto refresh, so a running
job can be followed) and copies the path.  A file that does not exist yet is announced and appears on refresh.


## 15. Passive_TOP chain through public entries, flow profile, tool contract v1.6

One in-process chain "assemble, write OA / GDS, EMX (or draw only), em_status" without importing any Flux internal
module.  All entries return a dict with `ok`, `status`, `errors` (`{part, code, message, fields}`), `warnings` and never
raise.  They only wrap `passive_top`, `interface_v1`, `backend`, `technology` and `nport_checks`; those modules and their
results are unchanged.  Implementation: `flux_flow.py`; the entries are re-exported by `flux_api`.

### 15.1 What a caller used to import, and the public entry

| Former internal call (layout optimizer, layout generator) | Public entry |
|---|---|
| `ddCreateLib` / `techBindTechFile` through the Design Studio's `run_skill`, cds.lib `DEFINE`, `os.chown` to the design account | `passive_top_build(native={..., create_library: true, tech_library: T})` (`flux_flow.ensure_library`) |
| `backend.register_library`, `technology.load_technology` | `passive_top_build(native=...)` (live technology of the library) |
| `os.environ[TFGEN_VIRTUOSO / TFGEN_CADENCE_ENV / TFGEN_SPECTRE / TFGEN_RUN_USER / TFGEN_DESIGN_ROOT]` | `native` keys `virtuoso`, `cadence_env`, `spectre`, `account`, `design_root` (set for the call only) |
| `interface_v1.assembly_from_interface`, `flux_api.generate_assembly` | `passive_top_build(iface=...)` / `passive_top_build(assembly=...)`; `flux_api.generate_assembly` stays public |
| `backend.capture_generation_context`, `passive_top.write_oa`, `passive_top.export_gds` | `passive_top_build(native=...)` (`write_oa`, `export_gds` switches) |
| `interface_v1.write_passive(interface, result)` for the draw-only Passive and `em_status == 'missing'` check | `passive_top_build` writes `interface.flux-geometry.json`; `passive_top_emx(emx='none')` |
| `passive_top.write_em_cell`, `interface_v1.extract_emx(..., before_solve=wait_for_emx_capacity)` | `passive_top_emx(build, run_dir, em_spec, emx_options, quick, capacity)` |
| `wait_for_emx_capacity` (50 GiB free, 8 GiB memory, at most 3 emx), `held('cpu:heavy')` | `capacity` argument (`flux_flow.wait_for_emx_capacity`, env `FLUX_EMX_MAX`); queueing locks come from the command wrapper (15.5), Flux names no lock |
| EMX_HP / S3 tier defaults, `timeout_seconds` 14400 | applied by Flux (`passive_top.solve_emx`, `emx_options` default `timeout_seconds: 14400`) |
| `nport_checks.run_pairs(directory, band, spectre=True, out=...)` | `passive_top_emx(spectre=True)` |
| `interface_v1.em_status(interface) == 'current'` | `em_status(iface)` -> `status: fresh` |
| `hasattr(interface_v1, 'extract_emx')`, `inspect.signature` probes of the Flux version | `describe()['api']` / `['capabilities']`; the legacy pre-`extract_emx` EMX branch is not offered |
| `legacy_grid`, `pairs_for` (legacy Flux only) | not needed: current Flux owns the EMX grid and the winding pairs |
| layout generator: `interface_v1.em_dependency_hash`, `em_status`, `passive_registry.*` | `em_status(iface)` (its `em_dep` block gives the stored and present em_dep hash); `passive_registry`, `passive_assemble_interface` stay public |

### 15.2 passive_top_build

```python
flux_api.passive_top_build(iface=None, assembly=None, technology=None, out_dir=None, native=None, cell=None,
                           designs=None, options=None, write_oa=True, export_gds=True, write_interface=True,
                           emx_options=None)
```

- `iface`: `vco.interface.v1` dict or path; or `assembly`: a `flux.assembly.v1` dict (exactly one).  `designs` / `options`
  as `interface_v1.assembly_from_interface`.  `cell` overrides the Passive_TOP cell name.
- `technology`: path / `flux.technology.snapshot.v1` / raw technology dict, for an assemble-only run.
- `native`: `{workspace, library, cds_lib?, create_library?, tech_library?, library_path?, account?, virtuoso?,
  cadence_env?, spectre?, emx?, design_root?}`.  With it the technology is read live from the library, the OA cell is
  written and the GDS streamed.  `create_library` makes a new library (must not exist) bound to `tech_library`, maps it in
  cds.lib and hands the directories to the design account when running as root.
- `emx_options`: the options of the later solve.  The explicit choices in it (`process_file`, `layer_map`, `config_file`,
  `emx_executable`, `strmout_executable`) also apply to the GDS stream, before `TFGEN_EMX_PROCESS` and the other variables.
  Give the same options to `passive_top_emx`; a flow profile passes its `emx.options` to both.
- `out_dir` (created): `assembly.json`, `interface.flux-geometry.json` (the interface with the new passive section, no EM
  record), `passive-stream/` (GDS, audit).

Result (`flux.passive_top.build.v1`):

```json
{"schema": "flux.passive_top.build.v1", "ok": true, "status": "built", "stage": "done",
 "errors": [], "warnings": [], "out_dir": "/abs/out", "library": "LIB", "cell": "TOYVCO_PASSIVE",
 "assembly": "/abs/out/assembly.json", "interface": "/abs/out/interface.flux-geometry.json",
 "gds": "/abs/out/passive-stream/passive.gds", "oa": {"library": "LIB", "cell": "TOYVCO_PASSIVE", "geometry_hash": "..."},
 "geometry_hash": "...", "em_dep_hash": "...", "ports": {}, "pin_count": 7, "em_status": "not_solved", "trusted": false}
```

`status`: `built` (OA and GDS written), `assembled` (no native context: `gds` is null, warning `oa_not_written`), `failed`
(`stage` says where: `input`, `technology`, `assemble`, `oa`, `gds`).  The result of this process also holds the private key
`_session` (in-memory handles for `passive_top_emx`); it is not JSON and `flux_flow._public()` drops it.

### 15.3 passive_top_emx

```python
flux_api.passive_top_emx(build=None, run_dir=None, em_spec=None, emx_options=None, quick=False, spectre=True,
                         capacity=True, emx='solve', **build_args)
```

- `build`: the result of `passive_top_build` from the same process (or give the build arguments and Flux builds first).
- `run_dir`: new EMX directory (default `<out_dir>/emx`).  `em_spec`: `{f_min_hz, f0_hz, f_max_hz, harmonics?}` (default
  `passive.em_spec` of the interface).  `harmonics` (default 7) is how far the EMX band reaches, up to `harmonics` × `f_max_hz`;
  it is not the harmonic count of a circuit simulation.  A `frequencies_hz` list must reach that frequency.  `emx_options`: EMX job overrides (`timeout_seconds` default 14400, `port_numerics`,
  `frequencies_hz`, ...).  `quick`: quick EMX (no trust claim).  `spectre`: Spectre causality / Q part of the nport checks.
  `capacity`: `True`, `False` or a dict of `wait_for_emx_capacity(min_free_gb, min_mem_gib, max_processes, timeout)`.
- `emx='none'`: draw only, nothing is solved: `status: geometry_only`, `em_status: not_solved`, `trusted: false`.

Result (`flux.passive_top.emx.v1`): `ok`, `status` (`trusted`, `untrusted`, `stale`, `quick`, `geometry_only`, `failed`),
`mode` (`new-emx`, `quick-emx`, `geometry-only`), `interface` (`<run_dir>/interface.flux.json`, the interface with a
current EM record), `gds`, `cell`, `snp`, `emx_selection`, `inductance_checks`, `nport_checks` (list of report paths),
`companion`, `em_status` (`fresh` / `not_solved` / ...), `trusted`, `build` (the build result), `errors`, `warnings`.  A
failed tier selection is `untrusted` / `emx_untrusted`; a failed nport check `untrusted` / `nport_checks_failed`; an EM
record that is not fresh after writing `stale` / `emx_stale`.  Needs a native context (the EM cell is an OA cell):
`native_unavailable` otherwise.  A draw-only build (flow `emx.mode none`, `emx='none'`) needs no EMX process file: none is
resolved, and the GDS connectivity audit uses the technology's conductor stack only.

### 15.4 em_status

```python
flux_api.em_status(iface, expected_solver=None)
```

Flux is the only judge of whether the EM result of an interface is up to date (the em_dep scheme of `interface_v1.em_status`;
Design Studio, layout generators and optimizers ask Flux and do not recompute).  `iface`: dict or path.

```json
{"schema": "flux.em_status.v1", "ok": true, "status": "stale", "fresh": false, "interface_status": "stale",
 "reasons": [{"code": "em_dep_changed", "message": "The EM dependency (connection points, legs, ...) differs ..."}],
 "em_dep": {"stored": "...", "present": "...", "stored_version": 6, "version": 6}, "hints": [], "process": null,
 "errors": [], "warnings": []}
```

`status`: `fresh` (record matches the interface and the solver policy), `stale` (a record exists but no longer matches),
`missing` (no EM record).  `interface_status` is the raw `current` / `stale` / `missing` of `interface_v1.em_status`.
`reasons` (empty when fresh) is diagnosis in the order of the checks: `no_em_record`, `em_invalidated`, `em_spec_changed`,
`assembly_changed`, `ring_changed`, `em_dep_changed`, `sections_changed` / `assembly_inputs_changed` (legacy records),
`em_record_incomplete`, `shared_ground_changed`, `inputs_fingerprint_changed`, `solver_record_altered`, `solver_policy`.
`ok: false` and `status: null` only when the interface cannot be read (`invalid_interface`).  CLI: `flux_cli.py em-status
--interface FILE [--json]`, exit 0 fresh, 1 stale or missing, 2 unreadable.  `process` is the EMX process file of the stored
result (15.4a); null for a record written before it was kept.  It takes no part in the comparison.

### 15.4a process_file: which EMX process file a run uses

```python
flux_api.process_file(technology, native=None, emx_options=None)
```

Answers from files only: no EMX program is started, no license is taken.  `technology`: the technology library attached to
the design library, spelled exactly.  `native`: `workspace`, `cds_lib`, `cadence_env`, ... as in a flow profile (15.6), all
optional; `emx_options`: `process_file`, `config_file`, ... of the run.  The order of the search is in
[PORTABILITY.md](PORTABILITY.md#emx-process-file): the user's file, the `emxconfig.il` entry of the technology, the site folders.

```json
{"schema": "flux.emx.process.v1", "ok": true, "technology": "myTechLib",
 "process": {"path": "/pdk/mytech/emx/stack.proc", "sha256": "...", "source": "auto",
             "found_by": "site folder /pdk/mytech/emx", "candidates": [{"path": "...", "found_by": "..."}],
             "status": null, "note": null},
 "searched": ["emxconfig.il: none found (...)", "site folder /pdk/mytech/emx: stack.proc"], "errors": [], "warnings": []}
```

`source`: `user` (EMX option `process_file` or `TFGEN_EMX_PROCESS`) or `auto`.  `candidates`: the other files found.
`status` and `note`: `status` and `warning` of the `CANDIDATE.json` beside the file, recorded only.  The same `process`
section is written to `job.json`, `campaign.json` (`process`: `source`, `found_by`, `status`), `emx_selection.json`,
`nport.json`, the EM record of the interface (`passive.em.process`) and `flow.json`.  It is in no hash: whether the same file was found or
given changes neither the em_dep hash nor the reuse of EMX results, which go by the file's SHA-256.

Errors: `process_not_found` (`searched` lists every place), `process_missing` (the user's file does not exist).  CLI:
`flux_cli.py process-file --technology LIB [--workspace DIR] [--config emxconfig.il] [--process-file FILE] [--cadence-env
FILE] [--json]`, exit 0 found, 1 not found, 2 the given file is missing or the input cannot be used.

### 15.5 Command wrapper hook (tool contract v1.5)

`--command-wrapper CMD` (every command of `flux_cli.py` that can start an EDA tool) or the environment variable `VCO_COMMAND_WRAPPER`, or the profile
field `command_wrapper`.  CMD is a shell-style string or a JSON array (`'["my-lock","run","eda:{resource}","--"]'`).
The prefix argv is put **verbatim** in front of every external EDA command: nothing is added, so a prefix that needs a
separator carries its own `--`.  Placeholders, replaced in every element: `{resource}` (the resource name below) and
`{library}` (OA library, empty in Flux).  The wrapper is the outermost layer, outside `runuser`.  Without a wrapper every
argv is exactly what it was.  Precedence: `--command-wrapper`, then `VCO_COMMAND_WRAPPER`, then the profile field (lowest); `''` / `[]` means
"none".  Flux does not name any lock: the caller decides, e.g. `--command-wrapper 'my-lock run eda:{resource} --'`.
Parsing and substitution are the vendored `edautil.command_wrapper`; `describe --json` reports `env`, `option`,
`placeholders`, `resources` and `active` of it.

| Command | `{resource}` |
|---|---|
| the solve stage of any solver, or its server submission | `emx` |
| every Virtuoso batch (`cadence.run_skill`, the source probe stages) | `virtuoso` |
| Spectre run of the nport checks | `spectre` |
| strmout stream stage | `strmout` |

Display of the batches: `virtuoso -nograph` ignores `DISPLAY`; all such runs of one account share one display that
Cadence starts and that can end under another run (`IO Error ... on Display`).  Flux therefore starts one private
virtual display (Xvfb or Xvnc) per Flux process and passes it in `CDS_NOGRAPH_DISPLAY`.  A value the caller has set is
kept.  `VCO_NOGRAPH_DISPLAY=shared` keeps Cadence's shared display; set it when the wrapper sends the command to another
machine, where the private display does not exist.  Without an X server program the shared display is used.

Wrapped, through the shared entries (no per-place change): the stages above (`emx_adapter._native_command`, also used by
the GUI's EMX runs when the variable is set in its environment), every Virtuoso batch (`cadence.run_skill`: library,
technology, OA cell writes) and the Spectre runs (`nport_checks.spectre_q`).  Not wrapped: the short `emx --version` /
`--license` probes, the `version` stage and the tool-path hints (`_native_command(..., queue=False)`).  A wrapper that
already holds a lock around the whole Flux run must not use the same resource again per command (it would wait on
itself).  Changed from the earlier revision: the old text-only form `<prefix> -- <command>` appended the `--` itself; a
prefix without a trailing `--` now runs as `<prefix> <command>`.  Module: `command_hook.py` (`configure`, `prefix`,
`wrap_argv(argv, resource)`, `resource_of`).

When a wrapped command ends non-zero before its child script started (the prefix itself failed), the error code is
`command_wrapper_failed` (exit 2) and the message names the prefix and its last output line.  Detection: with a wrapper,
`TFGEN_WRAPPER_MARK=1` is set and the child script prints `FLUX_WRAPPED_COMMAND_STARTED`; a prefix that drops the
environment or the child's output makes a tool failure look like a wrapper failure.

The prefix runs in the caller's environment.  The command's own values (`PATH`, `LD_LIBRARY_PATH`, `PYTHONHOME`, the
Cadence and license variables: `runtime_config.ENVIRONMENT_KEYS`) travel in `TFGEN_NATIVE_*` variables, never in the
argv, and the child script restores them, unset and empty included, before the command.  Time limits count from
`FLUX_WRAPPED_COMMAND_STARTED`, so waiting for a lock is not execution time; the stage record has the wait as
`wrapper_wait_seconds`.  A prefix that has not started the command after 24 h (`command_hook.QUEUE_LIMIT`) is stopped
and reported as `command_wrapper_failed`; cancelling works while it waits.  A wait over 1 s is told to
`emx_adapter.WAIT_LISTENERS` (`(run_dir, stage, 'queued' | 'running', wrapper)`): the EM page and the `message` of
`status.json` say *queued, waiting for …*.  A solver that ends non-zero is quoted: `... failed; exit N. Last output: ...`.

A SKILL error ends the Virtuoso batch at once (`run.il` loads `job.il` inside `errset`); the message starts with the
first `*Error*` line, and a batch stopped at its limit quotes its last log lines.  Flux takes environment and
executable from a running Virtuoso only when that editor started Flux or works in the requested workspace.

### 15.6 flow profile: `flux_cli.py flow --profile FILE`

```
python3 flux_cli.py flow --profile profile.json [--out-dir D] [--no-emx | --resume-checks] [--command-wrapper CMD] [--json]
```

JSON profile (YAML too when PyYAML is importable; this installation has none: JSON only).  Relative paths are relative to
the profile file.  Schema `flux.flow.profile.v1`:

```json
{"schema": "flux.flow.profile.v1",
 "interface": "interface.json",
 "technology": "tech-snapshot.json",
 "native": {"workspace": "/ws", "cds_lib": "/ws/cds.lib", "library": "LIB", "create_library": false,
            "tech_library": "MY_PDK_TECH", "account": "designer"},
 "out_dir": "run",
 "emx": {"mode": "solve", "em_spec": {"f_min_hz": 5e9, "f0_hz": 8e9, "f_max_hz": 12e9, "harmonics": 7},
         "options": {"timeout_seconds": 14400}, "quick": false, "spectre": true, "capacity": true},
 "command_wrapper": "my-lock run eda:{resource} --"}
```

The profile field `command_wrapper` (string or JSON array) is the lowest source: `--command-wrapper` and then `VCO_COMMAND_WRAPPER` (an empty value included) override it (see 15.5).

`gds_check` (optional, native runs): `{"command": ["my-drc", "--strict"], "timeout_seconds": 3600}`.  Flux runs `command GDS CELL FOLDER`
on the streamed Passive GDS before EMX (`FOLDER` = `<out_dir>/gds_check`).  Any exit code but 0 ends the run with
`gds_check_failed`, so nothing is solved and `trusted` stays false.  `flow.json` `gds_check` holds `ok`, `exit_code`, `log` and
the `result.json` the command wrote into `FOLDER`.

`interface`, `out_dir` and one of `technology` / `native` are required; `emx.mode` is `solve` (needs `native`) or `none`
(assemble, write OA / GDS when `native` is given, draw only).  Unknown fields are refused (`invalid_profile`).  Stages, in
order: `profile`, `assemble`, `oa`, `gds`, `emx`, `nport_checks`, `em_status`.

Result (`flux.flow.result.v1`, printed with `--json`, also `<out_dir>/flow.json`): `ok`, `status` (`done`, `failed`,
`cancelled`), `exit_code`, `errors`, `warnings`, `stages`, `artifacts` (`interface`, `gds`, `assembly`, `snp`,
`emx_selection`, `companion`, `passive_cell`, `em_cell`, `nport_checks`, `inductance_checks`), `em_status`, `trusted`,
`em_status_detail` (the 15.4 result), `process` (15.4a; null when nothing was solved), `status_file`.  The written `flow.json` also has `producer` {tool, version, commit,
dirty}; its paths inside `out_dir` are relative to it and listed as JSON pointers in `relative_paths` (the printed
result keeps absolute paths).  `status.json` `outputs` carries the same artifacts.

Artifact values: `passive_cell` / `em_cell` are `{"library": L, "cell": C, "view": "layout"}` (OA; only with a `native`
context, `em_cell` only once EMX started); `nport_checks` is the path of `<out_dir>/emx/checks/nport_checks.json` (quick
EMX: the diagnostic tier's report); `inductance_checks` is `<out_dir>/emx/inductance_checks.json` (full EMX only).  A
path is listed only when the file exists; nothing is listed for draw-only runs beyond the cells written.

EMX verdict (`emx_selection.json`).  Two receipt schemas exist: full EMX writes `status: trusted | untrusted | error |
running`; quick EMX writes `status: completed` plus `trust: trusted | untrusted | unverified (no companion)` (or
`error` / `running`).  The flow is ok when a full selection has `status == trusted`, or a quick selection has
`status == completed` and `trust == trusted`; otherwise `emx_untrusted` with the reason in the message (exit 1).  A
quick run never sets `trusted` (no EM record is published).

**Only the checks again: `--resume-checks`.**  When the solve is good and only the checks failed (`nport_checks_failed`,
typically because Spectre did not start: see `emx/checks/pair-*/spectre_default*/run/spectre.out`), correct the cause and run
the same command with `--resume-checks`.  Nothing is drawn or solved; the nport checks and `em_status` run on the files in
`out_dir`, and `flow.json` / `status.json` are written again, with `checks_resumed` {errors and producer of the first run, solved:
end of its solve}.  It is refused with `resume_refused` (exit 2, no file changed) when the stored run stopped elsewhere, its EMX
selection is not trusted, the S-parameter file changed, or the interface, `em_spec`, process file or requested frequencies of
the profile are not those of the solve.  Other EMX options are not compared.  Checks that fail for a real reason fail again.
Python: `flux_api.passive_top_flow(profile, resume_checks=True)`.

### 15.7 status.json and exit codes

`<out_dir>/status.json`, schema `vco.tool.status.v1`, written atomically, heartbeat every 10 s:

```json
{"schema": "vco.tool.status.v1", "tool": "flux", "tool_version": "<commit>", "run_id": "20261222T112958-4242",
 "run_dir": "/abs/run", "profile": "/abs/profile.json", "state": "running", "pid": 4242, "pgid": 4242,
 "started": "...", "updated": "...", "heartbeat": "...", "progress": 0.43, "message": "EMX",
 "stages": [{"id": "assemble", "label": "Assemble Passive_TOP", "kind": "em", "state": "done", "progress": 1.0, "started": "...", "ended": "..."}],
 "outputs": {"interface": "/abs", "gds": "/abs", "assembly": "/abs", "snp": "/abs",
             "passive_cell": {"library": "LIB", "cell": "TOP", "view": "layout"}, "em_cell": {"library": "LIB", "cell": "TOP_EM", "view": "layout"},
             "nport_checks": "/abs/emx/checks/nport_checks.json", "inductance_checks": "/abs/emx/inductance_checks.json"},
 "em_status": "fresh", "passive_trusted": true, "errors": [], "warnings": [], "error": null,
 "exit_code": null}
```

`exit_code` is null while running and the process exit code once the state is final.

`state`: `running`, then `done`, `failed` or `cancelled`; stage `state`: `pending`, `running`, `done`, `failed`, `skipped`,
`cancelled`.  Cancel: SIGTERM, or create `<out_dir>/control/cancel`; Flux stops its owned child process groups and writes
`cancelled`.  Exit codes of `flow`: 0 done, 1 failed (assembly refused, EMX or checks failed, stale result), 2 input or
dependency problem (unreadable or invalid profile or interface, no native context, no technology), 3 cancelled.  A profile
that cannot be read at all writes no status.json (there is no run directory yet) and prints one JSON error object.

### 15.8 describe --json

`python3 flux_cli.py describe --json` (`flux_api.describe()`), schema `flux.describe.v1`: `tool`, `version`, `commit`,
`dirty`, `source`, `contract` (`vco.tool.contract.v1.6`), `contract_revision` (`1.6`), `schemas` (profile, status, flow
result, build, emx, em_status, process_file, catalog, generate, interface, design, pack), `catalog_sha256`, `em_dep_version`, `api` (each public
function with `available`), `commands` (per command: `summary`, `usage`, `inputs`, `outputs`, `external_eda`, `resources`,
`consumes`, `produces`), `blocks` (`[{block, structures, pdks}]`: the installed structures; null means no limit), `kinds` (pack
kinds Flux loads), `depends` (libraries: `tool`, `version`, `commit`, `use`, `optional`, `found`),
`stages` (`kind` is `em`), `requires` (profile and native fields), `capabilities`,
`command_wrapper` (flag, env, option, placeholders, resources, active prefix, unwrapped commands), `status` (file, schema, heartbeat, cancel) and
`exit_codes`.
The CLI needs Python 3.7+; an older interpreter gets `missing_dependency`, exit 2.

#### Handing files over by hand (手动串联表)

Flux starts no other tool and no other tool has to start Flux: files go from one to the next.  `ds` is VCO Design Studio,
`layout-gen` the layout generator, `rc-annot` the RC annotation, `fmp` the model fitter, `lrcopt` the layout optimizer; `user` means you or your PDK.  The
rows are those of `consumes` / `produces` in `describe --json`; `profile.X` and `request.X` are fields of the JSON file given
with `--profile` / `--request`.  Where `flux.technology.snapshot.v1` is read, the bare technology object is accepted as well: the
`<pdk>.flux_technology.json` of `layout-gen` is one (no `schema` key).  `preview` and `gui --technology` read `flux.technology.v1` only.

| Command | | File | Argument or place | From / to |
|---|---|---|---|---|
| `gui` | reads | `tfgen.design.v2` | `--design` (optional) | flux, user |
| `gui` | reads | `ds.flux_handoff.v1` | `--design` (optional) | ds |
| `gui` | reads | `json` | `--design` (optional) | fmp, user |
| `gui` | reads | `vco.interface.v1` | `--interface` (optional) | layout-gen, flux, lrcopt |
| `gui` | reads | `flux.flow.profile.v1` | `--profile` (optional) | lrcopt, flux, user |
| `gui` | reads | `flux.technology.v1` | `--technology` (optional) | user |
| `gui` | reads | `tfgen.layout.context.v1` | `--context` (optional) | user |
| `gui` | writes | `tfgen.design.v2` | `Export… <cell>.design.json` | ds |
| `gui` | writes | `touchstone` | `Export… <result>.sNp` | ds, fmp |
| `gui` | writes | `flux.emx.candidate.v1` | `Export… <result>-candidate.json (ports)` | ds, fmp |
| `gui` | writes | `vco.interface.v1` | `Export… interface.flux.json` | layout-gen, ds, rc-annot, lrcopt |
| `gui` | writes | `flux.assembly.nport.v1` | `Export… <cell>.nport.json` | fmp |
| `gui` | writes | `gds` | `Export… <cell>.gds` | layout-gen, user |
| `gui` | writes | `flux.assembly.report.v1` | `Export… <cell>.report.json` | layout-gen |
| `gui` | writes | `flux.emx.campaign.v1` | `<results folder>` | fmp |
| `flow` | reads | `flux.flow.profile.v1` | `--profile` | user, lrcopt |
| `flow` | reads | `vco.interface.v1` | `profile.interface` | layout-gen, lrcopt |
| `flow` | reads | `flux.technology.snapshot.v1` | `profile.technology` (optional) | flux, layout-gen, user |
| `flow` | writes | `vco.interface.v1` | `<out_dir>/interface.flux-geometry.json` | layout-gen, rc-annot, lrcopt |
| `flow` | writes | `vco.interface.v1` | `<out_dir>/emx/interface.flux.json` | layout-gen, ds, rc-annot, lrcopt |
| `flow` | writes | `touchstone` | `flow.json artifacts.snp` | ds, fmp, lrcopt |
| `flow` | writes | `flux.assembly.nport.v1` | `<out_dir>/emx/nport.json` | fmp |
| `flow` | writes | `gds` | `flow.json artifacts.gds` | layout-gen, lrcopt, user |
| `flow` | writes | `flux.assembly.report.v1` | `<out_dir>/assembly.json` | layout-gen |
| `flow` | writes | `oa` | `flow.json artifacts.passive_cell` | user |
| `flow` | writes | `flux.flow.result.v1` | `<out_dir>/flow.json` | lrcopt, user |
| `flow` | writes | `vco.tool.status.v1` | `<out_dir>/status.json` | user |
| `em-status` | reads | `vco.interface.v1` | `--interface` | flux, layout-gen, lrcopt |
| `em-status` | writes | `flux.em_status.v1` | `stdout` | lrcopt, user |
| `process-file` | writes | `flux.emx.process.v1` | `stdout` | lrcopt, user |
| `check` | reads | `tfgen.design.v2` | `--design` | flux, user |
| `check` | reads | `flux.technology.snapshot.v1` | `--snapshot` (optional) | flux, layout-gen, user |
| `generate` | reads | `tfgen.design.v2` | `--design` | flux, user |
| `generate` | reads | `flux.technology.snapshot.v1` | `--snapshot` | flux, layout-gen, user |
| `leg-gap-range` | reads | `tfgen.design.v2` | `--design` | flux, user |
| `leg-gap-range` | reads | `flux.technology.snapshot.v1` | `--snapshot` | flux, layout-gen, user |
| `tune` | reads | `vco.interface.v1` | `request.iface` | layout-gen |
| `tune` | reads | `vco.layout.leg_limits.v1` | `request.legs` (optional) | layout-gen |
| `tune` | reads | `flux.technology.snapshot.v1` | `request.technology` (optional) | flux, layout-gen, user |
| `tune` | writes | `flux.passive.tune.v1` | `--out` | lrcopt, user |
| `registry` | reads | `flux.technology.snapshot.v1` | `--technology` (optional) | flux, layout-gen, user |
| `registry` | writes | `flux.passive.registry.v1` | `stdout` | lrcopt, user |
| `packs` | reads | `vco.pack.v2` | `install ZIP` | user |
| `packs` | writes | `vco.pack.v2` | `--out` | user |
| `preview` | reads | `tfgen.design.v2` | `--design` | flux, user |
| `preview` | reads | `flux.technology.v1` | `--technology` | user |

Files that only one of two tools names, and why:

| Between | File | Reason |
|---|---|---|
| fmp → flux | `fmp.quick_model.v1` | the return value of a library call inside the Flux process (`depends`): no command of fmp is run, no file is handed over |
| lrcopt → flux | `flux.flow.profile.v1` | lrcopt writes it into its own run folder and starts `flow` itself |
| fmp → flux | `json` of `gui --design` | the size file of `fmp to-flux`, which has no schema: `{model, parameters, layers[, cell, library]}` of a design |

### 15.8a tune and registry commands

```
python3 flux_cli.py tune --request request.json --out result.json [--json]
python3 flux_cli.py registry --json [--technology FILE] [--tap-capable] [--space CLASS [--prior FILE] [--layout FILE]]
```

`tune` calls `flux_api.passive_tune` (section 9.1).  `request.json` is one JSON object with the `passive_tune` arguments:
`iface` (a `vco.interface.v1` object or a file name, relative to the request; `interface` is accepted too), `magnet`
(name), `technology` (snapshot object, file name or null) and the optional `structures`, `prior`, `bias`, `tolerance`,
`top_k`, `seed`, `confirm_k`, `search`, `limits`, `legs`, `require_k`, `q_floor`, `estimate`, `compact` (`prior`, `bias`, `legs`, `limits` may be
file names too).  Unknown fields are refused.  `--out` always receives one JSON object: the `flux.passive.tune.v1` result,
or `{ok: false, errors: [invalid_input]}`; `--json` also prints it.  Exit 0 tuned, 1 tune failed (`tune_failed`), 2 bad
request / unreadable file / `tune_input` / `fmp_unavailable` (model fitter missing: set `FLUX_FMP_ROOT`).

`registry` prints `flux_api.passive_registry(technology, tap_capable)` as JSON; with `--space CLASS` it prints
`flux_api.passive_space(CLASS, prior, layout)` (the class optimizer space; `--prior` is `{structure: weight}`, `--layout` a
port-layout signature).  Exit 0, or 2 with `{ok: false, errors: [invalid_input]}` for an unreadable file or unknown class.
Both commands are listed in `describe --json` `commands`.

### 15.8b The Passive_TOP page and Export…

`python3 flux_cli.py gui --interface FILE` (or `--profile FILE`; the same options as `app.py`) opens the window on its
Passive_TOP page: the assembled passives of an interface with the library or technology file in use, the state of its EM
record, and three runs: **Check** (assemble only), **Draw** (OA cell and GDS) and **Draw + EMX**.  A run is `flow` with a
`profile.json` written into a new results folder; an opened profile keeps the fields the page does not show.  Nothing starts
by itself.

**Export…** lists every file that can be handed on, with the tool it is for: the design, the selected EM result (Touchstone
and the result's JSON with the port order), and of the last Passive_TOP run the interface, the Touchstone with its port table
(`flux.assembly.nport.v1`) and the GDS with `assembly.json` (`flux.assembly.report.v1`: the checks, and per magnet `bounds`
and `coil_bounds` in µm).  Files are copied unchanged.  **More > Packs…** lists, installs, removes and checks packs.

### 15.9 Example

```python
import flux_api
native = {'workspace': '/ws', 'library': 'TMP_F_ab12', 'create_library': True, 'tech_library': 'MY_PDK_TECH'}
build = flux_api.passive_top_build(iface='/run/interface.json', native=native, out_dir='/run/flux')
if build['ok']:
    solved = flux_api.passive_top_emx(build=build, run_dir='/run/flux/emx',
                                      em_spec={'f_min_hz': 5e9, 'f0_hz': 8e9, 'f_max_hz': 12e9})
    print(solved['status'], solved['interface'])
print(flux_api.em_status('/run/flux/emx/interface.flux.json')['status'])      # fresh
```

```
$ VCO_COMMAND_WRAPPER='my-lock run eda:{resource} --' python3 flux_cli.py flow --profile profile.json --json; echo $?
```
