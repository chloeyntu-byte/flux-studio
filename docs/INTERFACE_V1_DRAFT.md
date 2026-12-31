# vco.interface.v1 — field draft (Flux proposal, 2026-11-30)

Status: **draft**. The file belongs to the layout generator (VCO hierarchy contract v0.3, section 6 / 10); this is
Flux's proposal for its fields so that the Passive side can be implemented now. Field names may change when
the owner of the format publishes it; `interface_v1.py` follows this draft. In the JSON examples and the file itself
the layout generator's owner tag is the literal `layout-gen`.

Rules (contract section 6 / 10):
- One JSON file per `<TOP>`. Every section has an owner; **a party writes only its own section** and raises that
  section's `revision`. Flux writes `passive` only (`interface_v1.write_passive` refuses anything else).
- Units um; all coordinates are in the **TOP frame** unless stated. Passive_TOP is placed in the TOP at
  `top_assembly.passive_origin` / `passive_orientation` (Cadence orientation names); Flux converts TOP coordinates
  into its cell frame with that placement.
- Fixed order (contract 10.5): Passive geometry → TOP computes the ring → EMX with the ring. A change of the passive
  geometry or of the ring makes the stored nport stale (`interface_v1.em_status`).

## Top level

| field | owner | meaning |
|---|---|---|
| `schema` | layout generator | `"vco.interface.v1"` |
| `revision` | layout generator | file revision |
| `top` | layout generator | `{library, cell, technology, grid, units}` of `<TOP>` |
| `active` | **Active** (layout generator / layout optimizer) | below |
| `top_assembly` | **TOP** (layout generator) | below |
| `passive` | **Passive** (Flux) | below |
| `layer_rules` | layout generator | the PDK's layer roles (in no hashed section): `pdk`, `roles_file` (relative to the design system's root), `roles_sha256`, `uses` {top_thick, crossing, tap, ring, pgs, ground_route, leg_layers, leg_keepout_below}, `leg_keepout_below`, `em_dep_keepout_margin_um` {layer: um, default}, `drc_overrides`. Flux reads it by value: leg layers / leg keep-out (assembly constraints, `active.layer_rules` still overrides), the EM keep-out margins (below), the ground-route default.  Without it Flux uses its built-in constants. |

## `active` — written by the layout generator / layout optimizer, read by Flux

```json
"active": {
  "owner": "layout-gen", "revision": 3, "hash": "<sha256 of this section>",
  "cell": "DUT_ACTIVE", "instance": "Active_TOP", "bbox": [[x0, y0], [x1, y1]],
  "connection_points": [
    {"name": "TANK_P__B3", "net": "TANK_P", "layer": "M9", "at": [x, y],
     "magnet": "IND_TANK", "leg": "L1", "device": "CT_MAIN/B3:P",
     "pin_length_um": 2.0, "min_leg_width_um": 6.0}
  ],
  "legs":     [{"magnet": "IND_TANK", "leg": "L1", "min_length_um": 150.0, "min_width_um": 6.0}],
  "leg_gaps": [{"magnet": "IND_TANK", "legs": ["L1", "L2"], "min_gap_um": 30.0}],
  "keepouts": [{"name": "LIM_BRIDGE", "layer": "M8", "bbox": [[x0, y0], [x1, y1]]}],
  "layer_rules": {"leg_layers": ["M9"], "leg_shadow_layers": ["M1", "M2", "M3", "M4", "M5", "M6", "M7"]}
}
```

| field | meaning | Flux use |
|---|---|---|
| `connection_points[].name` | pin name = Active pin = Passive pin = EM port name (contract 11.1 `<net>__<use>`) | leg pin name |
| `.net` | TOP-level net the point joins | not used (recorded) |
| `.layer` | M9 / M8 | Flux checks nothing yet; the pin is drawn on the leg metal |
| `.at` | pin centre, TOP frame (settled) | leg pin `at_top` → `at` (must lie on the leg metal) |
| `.magnet`, `.leg` | Passive instance name and leg id (`L1`/`L2`/`CTAP`/`P1`/…) | leg selection |
| `.pin_length_um` | pin length along the leg = contact bar width along the leg (Active decides; default 1) | leg pin `length` |
| `.min_leg_width_um` | via / pin landing need at that point | `check_constraints` |
| `.device` | Active instance/terminal (information) | — |
| `legs[]` | minimum leg length (Active decides, contract 10.4) and minimum width (10.3) | `check_constraints`; points past the free end lengthen the leg |
| `leg_gaps[]` | minimum inner gap between two legs (array width) | `check_constraints` (Flux input: `*_terminal_gap`) |
| `keepouts[]` | Active structures Passive must not overlap (contract 13.2, e.g. the Lim cross-leg M8 bridge) | assembly `constraints.keepouts` (`assembly_keepout`) |
| `layer_rules` | optional override of the contract 13.2 defaults: legs only M9, M1-M7 under the legs are Active's | assembly `constraints` |

Contract 13.2 semantics Flux implements: the connection point coordinates are fixed (Flux never moves a pin; a pin
not drawn at its point fails the assembly); a leg is lengthened only at its free end, beyond the farthest point; the
legs are M9; Passive draws nothing on M1-M7 inside a leg footprint (PGS only under the coil); leg width >= every
`min_width_um` / `min_leg_width_um` (the assembly fails otherwise).

## `top_assembly` — written by the layout generator, read by Flux

```json
"top_assembly": {
  "owner": "layout-gen", "revision": 2,
  "passive_origin": [0, 0], "passive_orientation": "R0",
  "active_origin": [0, 0], "active_orientation": "R0",
  "gnd_ring": {"outer": [[x0, y0], [x1, y1]], "width": 20, "layer": "AP",
               "pin": "GND_RING", "net": "VSS", "rule": "coil + 30 um, encloses Active_TOP"},
  "vdd_ring": {"outer": [[x0, y0], [x1, y1]], "width": 10, "layer": "M9",
               "pin": "VDD_RING", "net": "VDD", "rule": "under the outer half of the AP ring"}
}
```

Ring structure (agreed with the layout generator, 2026-11-30): the GND ring is a single AP frame, 20 um wide, 30 um outside the coil; the VDD
ring is an M9 frame, 10 um wide, directly under the outer half of the AP ring; the VSS landings are discrete via stacks
and are not part of EM. The rings are never part of Passive_TOP: Flux writes a separate EM cell
(`<Passive_TOP>_EM`: an instance of Passive_TOP + the rings + the EM labels) and extracts that. In EM both rings are
two conductors with **no vias between them**: the AP GND ring (role `gnd`) and the M9 VDD ring as a second AC ground
(role `vdd_ac_ground`). Contract mode (reference `local`): every port returns to the GND ring pin, and the PGS and
the VDD ring carry the same label (EMX joins them), i.e. they are tied to the ring reference. Reference `fixed`:
each is its own fixed ground pin (`GND_RING`, `VDD_RING`, `PGS_GND`) at 0 V with the stack bottom. Each ring has its own layer(s), outer box, width, pin and net; `layers` lists several metals (one frame
per metal, same pin name, no vias). `encloses` (default true) asks Flux to check that every magnet lies inside the
ring opening; set it false where the legs leave the ring.

**Conflict (to be settled in the contract):** the M9 VDD ring and the M9 legs share a metal. If the Active_TOP sits
outside the ring opening, the legs must cross the ring and short to the VDD ring; Flux reports
`assembly_ring_leg_cross` (the AP GND ring crossing over an M9 leg is not a conflict). Options: (1) keep Active_TOP
inside the ring (the contract 6 rule "encloses Active_TOP"): no crossing, preferred; (2) open the M9 VDD ring where a
leg passes (gap >= M9 spacing on both sides), the VDD ring then closes on a lower metal under the AP ring outside the
leg footprints, owned by TOP; (3) move the VDD ring to M8 (then it must stay out of the leg footprints / keep-outs
too). Flux checks all three; it does not cut rings itself.

## `passive` — written by Flux only

```json
"passive": {
  "owner": "flux", "revision": 2, "hash": "<sha256 of the section without revision/hash>",
  "cell": "DUT_PASSIVE", "instance": "Passive_TOP",
  "declared_areas": [{"layer": "M8", "bbox": [[x0, y0], [x1, y1]], "use": "leg widening IND_TANK.L1"}],
  "magnets": [
    {"name": "IND_TANK", "model": "differential_inductor", "design": {"model": "...", "parameters": {}, "layers": {}},
     "origin": [0, 0], "orientation": "R0",
     "geometry_hash": "<sha256 of the magnet's own geometry>", "placed_hash": "<after placement>",
     "bounds": [[x0, y0], [x1, y1]], "leg_extension": {"parameter": "leg_length", "old": 80, "new": 117},
     "legs": [{"leg": "L1", "layer": "M9", "width_um": 10, "length_um": 122.2,
               "root": [x, y], "free_end": [x, y]}]}
  ],
  "pins": [{"name": "TANK_P__B3", "layer": "M9", "bbox": [[...], [...]], "center": [x, y],
            "magnet": "IND_TANK", "leg": "L1", "from_root_um": 25.0, "role": "signal", "driven": true}],
  "port_order": ["TANK_P__B3", "..."], "ground_pins": ["PGS_GND", "GND_RING", "VDD_RING"],
  "assembly_hash": "<sha256 of the merged Passive_TOP geometry>",
  "ring_hash": "<hash of gnd_ring + vdd_ring as drawn>", "rings": [{"role": "gnd", "...": "..."}],
  "options": {"contract": true, "pgs_ground": "ring", "reference": "local"}, "reference": "<port reference text>",
  "points": [{"name": "TANK_P__B3", "magnet": "IND_TANK", "leg": "L1", "at": [x, y], "layer": "M9",
              "contact": null, "length": 2.0}],
  "em_contract": {"signals": ["..."], "grounds": ["GND_RING"], "protocol": "local_returns",
                  "return_map": {"TANK_P__B3": "GND_RING"}, "bottom": ["TANK_P__B3"]},
  "em_fingerprint": "<EM input fingerprint of this passive section>",
  "em": {"tool": "EMX", "fingerprint": "<EM input fingerprint of the extraction>",
         "touchstone": ".../response.s7p", "touchstone_sha256": "...",
         "port_order": ["..."], "assembly_hash": "...", "ring_hash": "...",
         "reference": "...", "frequencies_hz": [0, 1e8, "..."]}
}
```

| field | meaning |
|---|---|
| `declared_areas` | areas Passive occupies outside M9 inside a leg footprint (contract 13.2: M8 widening); must not overlap `active.keepouts` |
| `magnets[].design` | the Flux design as drawn (extended `leg_length` included): Passive owns coil geometry, leg width, PGS (contract 6) |
| `magnets[].bounds` / `coil_bounds` | `bounds`: everything the magnet draws (legs, CT lead, PGS_GND lead included); `coil_bounds`: the winding only -- size the rings from this one |
| `magnets[].geometry_hash` | sha256 of the magnet geometry in its own frame (independent of placement) |
| `magnets[].legs` | leg metal, width, drawn length, root (coil side) and free end in the Passive_TOP frame |
| `pins` | every Passive_TOP pin; `port_order` = SNP port order (1-based index = position) |
| `assembly_hash` | hash of the whole Passive_TOP geometry (all magnets, ring as drawn for EM) |
| `em` | last EMX result; current only while `em.assembly_hash == assembly_hash`, `em.ring_hash` equals the hash of the present `top_assembly.gnd_ring` + `vdd_ring`, and `em.em_dep_hash` equals the present EM dependency hash (below); `em.interface_sections` (whole-section hashes) is reference only |

Passive pin coordinates are in the Passive_TOP cell frame (equal to TOP when Passive_TOP sits at R0 / (0, 0)).

### Contract section 27 fields (draft, optional)
`passive.magnets[]` may carry `class` (`inductor` / `transformer`), `structure` (registered Flux model id),
`params` (that structure's parameters, um), `layers`, `pgs`, `ring`, `ports` (standard ports in use), `targets`
and `alternatives`; `design` stays the resolved Flux design and both must agree. `active.connection_points[].leg`,
`active.legs[].leg` and `active.leg_gaps[].legs` may name standard ports (`P`, `N`, `CT`, `P1` ... `SCT`). em_dep v6
is unchanged (docs/FLUX_API.md section 9).

### Optional analysis fields

| Field | Meaning |
|---|---|
| `passive.em_spec` | Operating range and design frequency in Hz as `{f_min_hz, f0_hz, f_max_hz}`. The automated extractor uses the range for R/Q validation and f0 for L_eff. |
| `passive.magnets[].design_l_nh` | Design L in nH by winding role. Use `{"inductor": 0.42}` or `{"primary": 0.40, "secondary": 0.35}`. |
| `passive.em.q_pairs` | Test pairs derived from the Flux terminal roles of the declared interface legs. Each entry lists the magnet, winding, pin pair and grounded taps. |
| `passive.em.magnet_dots` | Dotted terminals of every magnet with two coupled windings, from the sign of the solved mutual inductance, written like `split.magnet_dots` of the design: `magnet`, `k` > 0, two `windings` of `dot`, `end`, `dot_net`, `end_net` (plus the solved `pins` and `f_hz`). Compare by net: legs on opposite sides and paired legs number S1 / S2 in opposite winding senses. The halves of a tapped inductor also carry `k_measured`: it includes the shared TAP lead and may be slightly negative for a plain winding; below -0.2 the halves are wound against each other. A magnet without a value carries `error`. A coil whose tap has no pin (a net joined inside Passive_TOP) is not listed. |
| `passive.em.port_numerics`, `numerics_selection`, `companion`, `inductance_checks` | Selected settings, attempt results, companion nport identity and open-circuit L_eff results. Out-of-tolerance results include an estimated size adjustment. |

These are additive fields and stay outside the em_dep v6 geometry hash. After an automatic
solve, changing the operating band or f0 marks the extraction stale. A design-L edit changes the
comparison target and can be checked against the existing companion using `inductance_checks`.
`emx_selection.json` includes `inductance_checks` under each completed tier attempt, including
untrusted attempts. The attempt's trust status applies to these diagnostic results. Only a
trusted tier publishes `interface.flux.json` with the solved nport.

## Flux functions (`interface_v1.py`)

| function | does |
|---|---|
| `read_connection_points(iface)` | `{magnet: {leg: [{name, at_top, length}]}}` in the Passive_TOP frame |
| `rings(iface)` / `ring(iface)` | the GND and VDD rings as assembly `rings` inputs / the GND ring alone |
| `assembly_from_interface(iface, designs=None, options=None, extend_legs=True)` | `flux.assembly.v1` input |
| `constraints(iface)` | assembly `constraints` (contract 13.2 + keep-outs, declared areas, min widths), Passive_TOP frame |
| `check_constraints(iface, result)` | min leg length / width / gap problems (report) |
| `write_passive(iface, result, nport=None)` | copy of the file with a new `passive` section (revision + 1) |
| `extract_emx(iface, result, passive, em_cell, source_context, run_dir, ...)` | solve and verify nport, then publish `interface.flux.json` after a trusted solve |
| `em_status(iface)` | `missing` / `stale` / `current` |
| `em_dependency_hash(iface, assembly=None)` | EM dependency hash (`EM_DEP_FIELDS`, below) |
| `em_hints(iface)` | sections changed since the solve that are outside the EM dependency (information) |

## EM dependency (scheme b, 2026-12-01)

An EMX solve of Passive_TOP depends only on `interface_v1.EM_DEP_FIELDS`, i.e. every interface field the assembly
reads (`EM_DEP_PATHS`; a test records the paths `assembly_from_interface` reads and checks them against it; exempt:
`schema`, `passive.cell`): `active.connection_points`, `active.legs`, `active.leg_gaps`, `active.layer_rules`, the
`active.keepouts` that meet the EM projection, `top_assembly.passive_origin` / `passive_orientation` /
`pgs_ground`, the PGS_GND fallbacks `top_assembly.connection_points[name == PGS_GND]` and
`vss_landing.landing_strip_um`, `gnd_ring` / `vdd_ring` (segments, openings, gaps included),
`passive.magnets[]` in order with name, origin, orientation and design (the order is the port order),
`passive.options` (incl. `shared_ground_conductors`) and `passive.declared_areas`.
Everything else (Active `hcells`, decap, keep-outs away from the Passive body, the leg-shadow M1-M7 that belongs to
Active ...) does not make the nport stale.

- EM projection: per magnet the bounding box of `bounds` and of its legs (`root` and `free_end` +- half the leg
  width), mapped to the TOP frame with the passive placement, grown per keep-out layer by
  `EM_DEP_KEEPOUT_MARGIN_UM` (the largest, wide-metal spacing of the layer, from the data of the installation);
  a layer not listed uses `EM_DEP_KEEPOUT_MARGIN_DEFAULT_UM` = 2.0 um.  An interface with a top-level `layer_rules`
  block uses its `em_dep_keepout_margin_um` instead (its `default` for a layer not listed).  The block itself is not hashed: its margins are the dependency's `keepout_margin_um` and select
  the keep-outs, so for a table equal to the built-in one the hash is unchanged with or without the block.  A keep-out belongs to the dependency only
  when its `bbox` meets a grown projection AND the grown bounding box of that magnet's real metal on the keep-out's
  layer (`passive.magnets[].layer_bounds`, Passive_TOP frame: polygons and via enclosures per layer, e.g. M9 / M8
  coil and legs, M7 CT lead, M1 PGS, M2 PGS_GND lead), or a grown ring strip on its layer (`gnd_ring` / `vdd_ring`:
  rings as the assembly draws them: `passive_top.build_rings`, openings / gaps cut out).  An Active keep-out on M3
  under a leg without Passive M3 does not count; an M1 keep-out under a coil with a PGS does; a keep-out inside a
  ring opening, farther than the margin from the remaining ring metal, does not.  Rectangle corners are sorted as
  the assembly does and the test runs on the integer nm grid; touching counts (a gap of exactly the margin counts).
  The chosen entries are sorted by their canonical JSON.  A passive section without `layer_bounds` (older Flux) uses
  the projection for every layer.  `version` 3.
- Contact structures by distance (contract §19, `version` 6; supersedes the marking rule of version 5 below): a
  keep-out sharing area with connection-point boxes (`active.connection_points[].bbox` / `rects`, its layer) is
  measured by `interface_v1.contact_strip_clearance(iface, keepout)` (public; the layout generator calls the same): from the
  keep-out minus those boxes to all Passive metal of the layer -- own leg, other leg, leads, coil, other magnets,
  rings -- except, per box, one exemption window on its own leg: the box extended by
  `CONTACT_STRIP_WINDOW_FACTOR` x `CONTACT_STRIP_MIN_PASSIVE_GAP_UM` = 2 x 5.0 = 10 um along the leg's centre line on
  both ends (around corners of a polyline leg), across the full leg width.  More than 5.000 um (integer nm grid) ->
  not an EM input; 5.000 um or less -> counted.  Geometry: Flux's Passive geometry.  The
  marking (`kind`, `net`, `connection_point`, `points`, `provisional`) plays no part and is not hashed.  5 um is the chosen
  threshold of negligible EM coupling.  The Passive metal comes from the assembly, else from
  `passive.magnets[].metal` (+ `legs[].centerline`, the drawn centre line: for a redrawn polyline leg its path, as
  `active.legs[].path_um`, in the Passive_TOP frame); without metal nothing is excluded.  A section without
  `centerline` (older Flux) takes the redrawn path from `active.legs` (`interface_v1.leg_paths`), else root -> free
  end; the backfill writes it the same way.  Assembly check: a marked
  structure (`contact_strip`, or `contact` with points) at 5 um or less, or an unmarked keep-out that meets a
  connection-point box and is more than 5 um clear, is `assembly_contact_strip_gap` (marking and distance must agree).

      own leg (M9)      exemption window = pin box +- 10 um along the leg, full leg width
         |  |
         |##|<-- window top (pin + 10 um)
         |##|
         |PP|=========== contact strip (rest)      ---- > 5 um ---->  other leg / coil / ring
         |##|   PP = pin box (strip / leg overlap)
         |##|<-- window bottom (pin - 10 um)
         |  |   distance measured from the strip rest to all Passive metal outside the window

- Contact structures (contract §19, `version` 5): `active.keepouts[]` of `kind: contact_strip`, and of `kind: contact`
  with `points` / `connection_point` (the layout generator's landing pads and the strips older files mark `contact`) -- Active's
  M9 from a capacitor / gm up to a leg landing, allowed between the legs, owned by Active and its RC extraction -- are
  never part of the EM dependency (EMX solves legs and coil; their coupling to the strip is neglected): the same
  geometry marked `contact` + points or `contact_strip` hashes alike.  A `contact` without points
  is an ordinary keep-out.  The connection
  points are: moving one is stale.  Format (layout generator): `{name, layer, bbox, kind: "contact_strip", net,
  connection_point, points: [connection_point]}`; the connection-point box (pin) is the strip / leg M9 overlap.
- Assembly check of a contact structure (Flux; `contact_strip`, or `contact` with points): owner leg from `connection_point` (= `points`, else error) and `net`
  (the connection point is named `<net>__...`), cross-checked with the connection-point boxes the strip shares area
  with (different -> error); without the fields the boxes alone decide (none or several legs -> error).  With its own
  leg's M9 it may overlap or touch, but the overlap must stay inside, and cover, that leg's connection-point box;
  to every other Passive metal (other leg, coil, other magnets, rings, PGS leads, via metal) the layer spacing
  applies, same net included (cells do not merge).
- Write-back of an nport: accepted when the solve's `em_dep_hash` equals the present EM dependency (the whole
  `assembly_inputs_hash` is then reference only; missing `interface_sections` do not make it stale).
- Hash: the hash rule below (0.005 grid, ints kept, sort_keys, compact) over
  `{version, fields, keepout_margin_um (with default), active: {connection_points, legs, leg_gaps, keepouts},
  top_assembly: {passive_origin, passive_orientation, pgs_ground, gnd_ring, vdd_ring, pgs_gnd_points,
  vss_landing_strip_um}, passive: {magnets [{name, origin, orientation, design}], options, declared_areas}}` (active
  also with `layer_rules`).
  The margins are part of it, so a change of the constants makes older records stale.  Without an assembly the
  passive section supplies designs, options and the projection (`magnets[].bounds`, `legs`).
- Flux records `em.em_dep_hash` from the solve (nport metadata) next to `em.interface_sections`.  Records without
  `em_dep_hash` (older Flux) are judged by the whole-section rule as before.
- One-time backfill of an older record: `python interface_v1.py backfill-em-dep INTERFACE.flux.json --nport
  nport.json --passive-gds PASSIVE.gds [--passive-job passive_stream/job.json] [--write]`.  Refused unless the
  interface of the solve is recoverable: the file's active / top_assembly section hashes equal
  `em.interface_sections`, the passive section is the assembly of `em.assembly_hash` (intact passive hash, EM input
  fingerprint reproduced) and the nport metadata is that solve; the Passive GDS must carry the sha256 frozen by its
  export job.  `layer_bounds` are read from that GDS (conductors of the job's EMX proc, named by its stream map;
  shapes attributed to the magnet whose `bounds` contain them), never by re-assembling with the present Flux.
  Dry run by default; `--write` backs the file up (`.bak-YYYYmmdd-HHMMSS`) and writes `em.em_dep_hash`,
  `em.em_dep_version`, `passive.magnets[].layer_bounds` and the receipt `em.backfill` (source paths and sha256,
  checks, GDS sha256, layer map / proc, Flux version, UTC time).  It also checks that em_status is current and stays
  current after a change outside the dependency.  `--redo` backfills again a record backfilled under an older
  `EM_DEP_VERSION` (same checks; the receipt notes the re-backfill and keeps the former one as `redo_of`).

## Open points for the layout generator
- Settled (with the layout generator, 2026-11-30): `at` is the pin centre in the TOP frame; `pin_length_um` is decided by Active and
  equals the contact bar width along the leg. Ring structure and hashes: see above / below.
- Still open: the M9 VDD ring vs M9 leg crossing (above); the layout generator finalises the schema from this draft
  (`active` gets `order` and `side`).

## Hash rule (agreed with the layout generator)

Every hash is sha256 over a canonical JSON: drop the top-level `revision` and `hash` fields; coordinates (keys
`points centerline bbox origin bounds local_bounds at center outer inner root free_end width width_um length_um
from_root_um`) as floats rounded to the 0.005 um grid (3 decimals); `json.dumps(sort_keys=True,
separators=(",", ":"), ensure_ascii=True)`. Geometry hashes are always over the canonical geometry, never over file
bytes (`passive_top.digest` / `canonical_json`). `ring_hash` = hash of `{"gnd_ring": <record>, "vdd_ring": <record>}`
(records: role, outer, inner, width, layers, pin, net, encloses; a missing ring is `null`). The stored nport is
`current` only when `em.assembly_hash == passive.assembly_hash`, `em.ring_hash` equals the hash of the present
`gnd_ring` + `vdd_ring`, and `em.fingerprint` equals the EM input fingerprint of the present inputs:
`passive_top.em_fingerprint(passive.assembly_hash, ring_hash, connection points, passive.em_contract)`. The same
fingerprint is computed from the extraction itself (the OA geometry written, the EM cell rings, the EMX port contract)
and `write_passive` refuses an nport whose fingerprint differs from the assembly it describes.
