# Passive models and EMX handoff

The symmetric differential inductor (`differential_inductor`) is built in. Other structures are added as structure
packs ([STRUCTURE_PACKS.md](STRUCTURE_PACKS.md)); their models are documented with the structure pack.

The model set combines common geometry from reference layouts of four processes. Selecting a PDK changes discovered layers, native vias and available rules; it does not select a different shape implementation.

## Reference families

| Common family | Reference observations | Built-in model |
| --- | --- | --- |
| Symmetric differential spiral | Mirrored serial arms, alternating top/bottom crossovers, inner join; center-tapped variants in the references that expose a genuine CTAP | `differential_inductor` |

This family was inspected in actual PDK layouts, including CDF parameters and native terminal layers. A terminal named `B` is not assumed to be a center tap. This set is not a replica of each foundry PCell or an endorsement of foundry EM accuracy.

## Turns, TAP and shields

Turn counts accept integers 1 through 8. The UI does not silently round unsupported turn counts.

**Center TAP** is an independent option. It adds the physical `CTAP` pin on its selected TAP metal. For the differential inductor, `terminal_gap` is drawn exactly (rounded up to the grid, never down; bounded by the outermost turn's flat edge, else `leg_gap_infeasible` with `allowed_range`), and the tap contacts the actual midpoint of the inner join; the two serial arms are independently traversed and checked for equal geometric length.

Where the straight edge at the axis has no room for an X of the differential inductor (small opening, large spacing, or via landings larger than the wire), its underpass follows the turn and lands on a further edge, with pads of their own size; both arms keep equal lengths. `metrics.crossover_plan` lists each X (`flat` or `folded`, `_wide_pad`), its landings, their positions and pad sizes. See `docs/CROSSOVERS.md`.

TAP remains a signal terminal, rather than being automatically grounded. Its metal differs from the winding and return metals. Native landing dimensions and every intervening layer are checked. If the upper ground-ring connection occupies the same center-line landing region, the TAP exit moves sideways by a derived clearance; the PGS and ring remain unchanged.

PGS and ring settings are shared, independent of body selection. Larger turn counts, widths or turn spacings may require a larger ring. The generator reports the conflict instead of moving either shield. All masks use manufacturing-grid axis-aligned or 45-degree edges, including approximate-circle PGS finger envelopes.

## Warning policy and physical limits

The model exposes **Numeric rule policy**. The default `warn` preserves requested dimensions when a known numeric width, spacing or minimum-area rule is violated, and reports the affected winding/layer/field. `strict` blocks the same numeric conflicts. Missing numeric PDK rules remain warnings under either policy.

Native-via coverage is exact: the cut array plus enclosure on each end metal must lie inside the union of that net's shapes on the layer (`geometry.rect_coverage`, a sweep over the 0/45/90-degree outlines in exact rational arithmetic: coordinates are their written decimals scaled to integers, the required box is summed exactly, and no tolerance or grid-size threshold is used), so a notch or slot of any width inside the required area is reported as `via_coverage`; shapes that only touch along a line still count as one.

Both policies block actual shorts, unintended turn-to-turn shortcuts, disconnections, degenerate/off-grid masks, invalid layer identities, absent native-via chains, insufficient cut/enclosure coverage and invalid via landing fit. Resource limits also remain enforced. A rejected case is not counted as a generated layout.

The generator verifies the extracted subset of rules and its own geometry. It does not claim complete foundry DRC, density, slotting, antenna or RF signoff.

## Saved-layout EMX API

`backend.prepare_emx_job(generated, overrides=None, run_dir=None)` accepts the successful return value of `backend.generate(...)`, checks its saved geometry hash and exact loaded library binding, and returns a prepared job. It does not submit a solver. A UI worker or future optimizer may pass it to `emx_adapter.run_job(job, runtime_snapshot, cancel_event)`; export can also be requested separately using `export_layout`.

The adapter discovers an existing EMX executable and XStream exporter, then resolves the process file and datatype-aware layer map by the exact attached technology identity in an existing `emxconfig.il`; for the process file the folders listed in `flux_site.json` follow ([PORTABILITY.md](PORTABILITY.md#emx-process-file)). Unknown technologies never fall back to the first proc file or another vendor's stack. Explicit project overrides include `config_file`, `emx_executable`, `strmout_executable`, `process_file`, `layer_map` and `process_qualification`. Environment hints are `TFGEN_EMX`, `TFGEN_EMX_CONFIG`, `TFGEN_STRMOUT`, `TFGEN_EMX_PROCESS` and `TFGEN_EMX_LAYER_MAP`; no local installation path is built into the adapter.

Jobs freeze source OA, mapping, tool and process hashes, explicit frequency points, mesh settings, thread and time limits. Each stage records status, exit code and logs; cancellation applies to its own process group. GUI library variables are removed before restoring the invoking native environment for child tools.

Native inputs and newly created native task directories belong to the actual design user, including when a root controller uses a restrictive umask. Existing private directory permissions are not widened. Per-stage resource sampling is best effort and does not replace solver exit/status checks; see [EMX_STUDIO.md](EMX_STUDIO.md#resource-observations-and-execution-controls).

Every port has a name, net, metal, rectangular contact, winding, endpoint, kind and access direction. The OA writer sets real native pin access directions. Before solving, the adapter reads back the native pins and audits their exported GDS property, layer, datatype, rectangle and direction. It never substitutes display TEXT to conceal a missing native pin.

Signal endpoints and optional CTAP enter the response network. `GND_PGS` and `GND_RING` are physical ground contacts and ports of their own; L, Q and k are computed with them at 0 V. This specifies external grounding; it does not claim that disconnected shield pieces are internally shorted. TAP termination and reference-plane assumptions must be selected explicitly in any future optimization workflow.

The resulting complete finite SNP includes port order and provenance. Low-frequency L/Q (and mutual coupling of two-winding structures) are workflow diagnostics, not foundry model accuracy. A successful trial extraction does not certify its process/material file.

## Validation scope

Validation distinguishes recorded four-process fixtures, actual native OA generation/readback, real headless Tk controls, and real EMX extraction. Parameter sweeps include submicron through wide tracks, narrow through large gaps, one through eight turns, TAP on/off and shield connections. The task report records precise counts and accepted-warning versus rejected-warning cases.

Real EMX smoke jobs use a sparse frequency set and coarse resources. They establish usable native pin export and finite, plausible passive results. They do not replace a frequency sweep or accuracy study. Tests on four processes on one Linux machine do not establish validation on a second physical machine.

## Models and dimensions

All dimensions are in µm. Concentric winding tracks, the PGS and the ground ring use `(0,0)` as their center.

| Model | Body parameters | Routing |
| --- | --- | --- |
| `differential_inductor` | Inner opening diameter, width, turn spacing, 1–8 integer turns, terminal gap, lead extension, optional TAP | Mirrored serial half-windings with alternating top/bottom crossovers and an inner center join |

Programmatic use without the GUI (catalog, check, generate with all pins): `flux_api.py`, `flux_cli.py`, see [FLUX_API.md](FLUX_API.md).

For multi-turn models, adjacent turns connect using axis-aligned and 45° segments with the requested track pitch and terminal slot. Every generated polygon edge and path segment is checked on integer manufacturing-grid coordinates for 0°/45°/90° directions. Grid quantization preserves these directions instead of independently rounding the endpoints. The same checks cover PGS fingers and spines, ground-ring pieces and via landings. Approximate circular PGS describes the finger-end envelope; its metal edges still use those directions.

The models summarize common winding families observed across the four reference processes; their geometry has no per-PDK implementation branches. Reference coverage, TAP semantics, numeric-rule warnings and the saved-layout EMX interface are described above.

Underpass traces cross winding tracks without contact. Native via stacks connect the intended endpoints. Turn counts are integers. Winding openings and terminal positions must leave room for actual via pads and spacing, including intermediate metals in a via chain. Derived transition positions do not introduce extra user parameters.

## Independent shielding

**Include PGS** and **Include GND ring** are independent switches. The design
is body only, body + PGS, body + ring, or all three. Disabled parts retain their
saved dimensions and layer choices, while their controls and validation are inactive.
Old parameter files default to both enabled. Native OA groups, ground nets/pins,
preview labels, EMX pin lists and extraction arguments follow the actual geometry;
no physical ground pin is invented for a body-only layout. Its EMX reference remains
the process stack-bottom reference. The signal/TAP pins are unchanged.

The PGS-to-ring link is active only with both shields enabled. Its saved preference
is retained when either shield is off, with a warning; no dangling route or via is
created. Re-enabling both restores the option and validates its metal/via rules.

**PGS** supports square, regular octagon and approximate circle outlines. Extent means half-size for square/octagon and radius for circle. A fixed 2 × 2 µm square forms the central hub. Four diagonal spines support equally spaced fingers. Spine width follows finger width by default, or can be set independently. Finger endpoints are quantized inward on a 0.1 µm grid; the generator checks the actual metal envelope against the selected outline.

**Ground ring** supports square and regular octagon. **Ring inner half-size** fixes the physical distance from the center to the inner horizontal/vertical edge. The ring width is a perpendicular metal width. Its actual clearance to the body is reported. Switching the body model preserves PGS and ring parameters and geometry; a physical conflict must be resolved explicitly.

**Connect PGS to ring** adds a separate metal trace along `x=0`, from the PGS hub upward to the ring. Native vias connect both ends. This routing metal must differ from PGS, ring, and every metal used by the body, including intermediate via landings. All intermediate ground-stack pads are checked for winding collisions. The center stack must fit inside the fixed hub; the endpoint stack must fit the ring width under the selected PDK's actual via rules. Invalid selections identify the relevant layer or dimension.

When all parts are enabled the generated layout contains three editable figure groups: `TFGEN_BODY`, `TFGEN_PGS` (including optional ground routing and its vias), and `TFGEN_RING`. Enabled parts expose `GND_PGS` and/or `GND_RING`; the physical ground ports share the OA net name `GND`. The optional connection determines whether these conductors are physically connected within the generated cell.

## PDK discovery and native OA writing

Menu launch uses the current layout's workspace and mapping. Standalone launch finds the nearest workspace `cds.lib` and lists its attached design libraries. **Load library** accepts another existing workspace and optional mapping file. The actual attached OA technology supplies the metal order, manufacturing grid, width/spacing tables, native standard-via definitions, array spacing and enclosure. Default layer choices follow the discovered stack:

| Role | Automatic choice | Constraint |
| --- | --- | --- |
| Body | Second-highest metal | Selected geometry must pass actual width/spacing rules |
| Crossover / return | Third-highest metal | Native via chain and isolated routing required |
| TAP | Fourth-highest metal when enabled | Different from winding/return; native landing and shield clearance required |
| PGS | Lowest metal | Below every actual body metal |
| Ground ring | Highest metal | Checked against actual body envelope and via pads |
| Ground route | Second-lowest metal | When connected, unused by body, PGS and ring |

Layer names can be selected independently in the UI; defaults are logical stack choices, not foundry-specific names. All positively identified metals remain selectable even if the PDK does not publish numeric width or spacing rules. Missing rules produce a status-line notice (no modal dialog) once per loaded library/source, remain visible in the results, and do not disable Apply or Generate. User dimensions are retained; only unavailable checks are skipped. **Numeric rule policy**: `warn` retains user dimensions and reports known width/spacing conflicts; `strict` rejects them. Actual shorts, winding shortcuts, disconnected conductors, invalid layers and unfit native vias remain errors in either policy. The writer authorizes the exact natively resolved design library, protects technology/foundry/installation libraries, and rechecks its live path and attached technology before creating a new cell. It has no fixed home-directory write root.

Via arrays fill their legal overlap with the largest integer row/column array permitted by native rules. RF landings use at least two columns. Intermediate landing metals are explicit geometry. Missing native via chains, nonzero unsupported via offsets, inadequate landing room and excessive arrays are reported before generation. Limits are 10,000 cuts per array and 50,000 cuts per cell; the generator rejects excess rather than silently reducing coverage.

After writing, the cell is reopened and checked against the preview contract: polygon coordinates/layers/nets, every native via cut array and its metal enclosure, terminal pins/nets, and group members. Each task retains its parameters, geometry, native SKILL, logs, OA readback and verification result under `runtime/`.

If the manufacturing grid is unavailable, the drawing grid uses verified database units when exposed, otherwise a generic 0.005 um working grid with a warning. An unavailable physical metal order is also reported, and only that unverified PGS-order check is skipped. Actual layer identities and native via cut/enclosure geometry are never guessed. Small metal stacks can load; the chosen model must still satisfy its actual layer and via requirements. These checks establish generator geometry, connectivity and the extracted rule subset. Complete foundry DRC, density/slot/antenna rules and RF electromagnetic behavior require their respective validation flows.

## Parameter files and preview

**Save as…**, **Open…** and named presets use `tfgen.design.v2` JSON. Each file describes exactly one body model together with its shared PGS/ring settings and layer choices. Loading it changes the draft, which is then checked and displayed (click **Apply** when Live preview is off). Other model drafts remain available when switching models.

Legacy `tfgen.design.v1` files are also read. Files that name a former model id are migrated on load (documented with the structure pack). Existing files are backed up before replacement with `.bak-YYYYMMDD-HHMMSS` names.

The preview supports layer visibility, origin and port annotations, mouse-wheel zoom, drag to pan, and fit-to-view. Clicking an error selects its parameter page and field. A compact full message area retains long explanations. Dense cut arrays are simplified at distant zoom levels; actual OA arrays remain complete. PDK queries, geometry checking and OA writes run off the Tk main thread. Generation uses the frozen applied snapshot and locks the relevant controls until completion.

## Reusable interfaces

- `backend.models()` returns body schemas, defaults and layer roles, plus the shared shielding schema.
- `backend.register_model(definition, builder)` registers another body model without changing PDK discovery, shielding UI, parameter files or OA writing.
- `geometry.GeometryBuilder` constructs manufacturing-grid polygons, paths and native via stacks.
- `geometry.postprocess_geometry(...)` supplies independent shielding, optional ground routing and common physical checks.
- `technology.load_technology(library, workspace, run_dir, cds_lib=...)` reads the live attached technology using an optional invoking mapping.
- `backend.normalize_design(...)` performs pure parameter-file normalization and legacy migration.
- `cadence.write_cell(...)` writes only a previously absent cell and verifies its saved OA contents.
- `backend.capture_generation_context(...)` freezes the applied design, descriptors, exact library/technology binding and native runtime. `preview_in_context` and `generate_in_context` use that captured source even when the Layout page changes.
- `backend.prepare_emx_job(generated, overrides, run_dir, source_context=...)` freezes an already saved/verified layout; `emx_adapter.run_job(job, runtime, cancel_event)` runs native export and extraction with explicit port, process and resource contracts.
- `emx_campaign.Campaign(source, config)` coordinates serial layout generation/export, bounded EMX workers, cancellation, progress, logs and results. `emx_search` handles factorized parameter spaces, objectives/constraints and search without importing Tk or submitting simulations.

## Offline feasibility checks

Optimizers can screen designs without Virtuoso. After a library is registered,
`flux_feasibility.save_snapshot(library, path)` writes a technology snapshot
(`flux.technology.snapshot.v1`). `flux_feasibility.check(design, snapshot)` then
returns `ok`, `errors` (code, message, fields) and warning codes using the same
geometry builders as Preview. For batches, pipe one design JSON per line:
`python3 flux_feasibility.py --snapshot tech-snapshot.json < designs.jsonl`.

Winding widths used by native-via landings must lie on the manufacturing grid;
otherwise the result is `off_grid_width` with the two nearest valid values. An
EMX source probe that times out during Virtuoso initialization (before any
progress marker) is retried once with its own logs.
