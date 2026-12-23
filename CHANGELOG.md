# Changelog

## v1.4.0 — 2026-12-23

- **New interface.** Two pages: **Layout** and **EM simulation**. The preview follows while you type; validation is one line with the details behind **Show**; library, files and rarely used actions moved to the title bar and **More**. Every setting explains itself on hover.
- **Single run, Sweep and Optimize are separate modes** of the EM simulation page, each with its own settings. The solver settings no longer have a page of their own: **EM settings…** opens them in a window (Frequency, Accuracy, Files, Jobs, Advanced).
- Results: a first chart appears by itself, results opened later offer the metrics that were measured, the run log and the solver log of each result open from its right-click menu.
- **Environment detection without configuration** (`site_detect.py`): when `PATH` and the environment name none, Flux looks for the installed Virtuoso, Spectre and EMX (installation variables, the installation the workspace `cds.lib` points into, beside other Cadence tools, usual folders) and for the license file; `FLUX_SITE_SEARCH=no` switches it off. The EMX layer map is matched to the process file. Load library offers recent workspaces; `flux_doctor.py` reports what was found.
- Technology files: **More > Open technology file…** or `--technology FILE` (`example` for the bundled one) works on the full Layout page and saves geometry with **Save geometry…**.
- EM solvers are described by profiles (`solver_profiles/`); the external command-line solver keeps its template, placeholders and result pattern. Command hooks can wrap every native child (`--command-wrapper`, `VCO_COMMAND_WRAPPER`).
- **Changed:** in a Passive_TOP assembly a leg on another layer (`assembly_leg_layer`), undeclared metal under a leg (`assembly_undeclared_area`) and missing leg-layer rules are warnings, no longer errors. Relative paths in a symlinked `cds.lib` start at the folder of the link, as in Virtuoso.
- One run log (`flux_run.log`) per results folder, with an index of all runs.
- Structure-specific geometry and rules left the core: `differential_pack.py` holds the one built-in structure and uses the same interface as every other pack. The repository is now a plain copy of the development tree without the separate structure packs.

## v1.3.3 — 2026-12-21

- EMX as root: when the design user is root itself (the design was opened by root, as on a single-user machine), root runs EMX directly, as it already ran the layout; solver outputs are written with umask 022. `TFGEN_ALLOW_ROOT=0` refuses it; multi-user setups keep the non-root design user.
- One run-identity check guards every EMX child process (path detection's `--version` / `--license` probes and tool-path hints as well as the solve): when root may not run EMX (`TFGEN_ALLOW_ROOT=0`, or Flux runs as root and the design user cannot be confirmed), detection runs nothing and asks for `TFGEN_RUN_USER` or an explicit EMX choice.
- EMX discovery checks the license of the detected `emx` (`--version`, `--license`) and falls back to another licensed version of the same installation; EMX Settings shows the chosen binary, its version and license state. `TFGEN_EMX_LICENSE_PROBE=0` skips the check; an explicit executable is used as given.
- A process file marked `NOT_APPROVED_AS_DEFAULT` by a `CANDIDATE.json` beside it is never selected automatically; path detection says why and asks for an explicit choice.
- A technology query that fails because the design user cannot read the PDK or the workspace `cds.lib` names the unreadable paths and the blocking directory.
- `ds.flux_handoff.v1` without geometry (structure, flags, leg pins, ports, work library, EM frequency hint): Flux keeps the user's own sizes for that structure, else the structure defaults; a hand-off given at start is applied at once; the EM frequency note stays visible after path detection.
- The bound library's default winding metal is the technology's top thick metal (lowest sheet resistance; a stack whose thick metal is the top metal puts the GND ring one metal lower).
- PDK rule warnings no longer open a modal dialog; they are listed in the validation results and the status line. Fitter messages are English only.
- External EM solver via command template: the EM solver page selects EMX or an external solver driven by your own command template (placeholders for layout, top cell, technology file, ports, include list, frequencies, corners / temperatures, output directory) and a result-file pattern; both share one settings panel with per-solver values; every corner / temperature result is imported and recorded in the campaign (`em_solver.py`, docs/FLUX_API.md section 13).
- Submit runs to a server via your own submission command: Run = Submit to server writes `run.sh` (with `pipefail`) into the job directory and runs your scheduler command (`{script}`, `{account}`, `{queue}`, `{cpu}`, `{mem}`; `FLUX_SUBMIT_COMMAND`) as a managed process with Stop, timeout, `run.log` and the recorded command.

## v1.3.2 — 2026-12-18

- Workspace mapping found by itself: Load library looks for `cds.lib`, `cds.lib.<x>` or `cds_<x>.lib` (backup copies ignored) in the folder holding the Flux folder, the Flux folder and the current directory, and loads it; the file dialog accepts the same names. A folder pick finds those names too.
- INCLUDE / SOFTINCLUDE files that are missing or not readable by the user are skipped with a note instead of stopping the load; only the chosen library has to be readable (Load stays disabled for an unreadable one).

## v1.3.1 — 2026-12-17

- Workspace library binding (`workspace_library.py`): Load library opens a file dialog for the workspace `cds.lib` (INCLUDE / SOFTINCLUDE, quotes and UNDEFINE honoured) and lists the libraries it defines; the chosen library and its technology are then locked for the session, and hand-off metals the technology lacks are replaced and reported as conflicts. `TFGEN_LIBRARY` (with `TFGEN_CDS_LIB` / `TFGEN_WORKSPACE`) binds a library at start without a dialog.
- Launcher: `TFGEN_LIBRARY` is read from `flux_config.sh` as a name, not anchored as a path.
- EMX: the requirement to run as a non-root design user is reported when a library is bound and when a run is refused; default timeout 1800 s, and a timeout points to EMX Settings.
- License problems give actionable hints in errors and in `flux_doctor.py`; the runtime falls back to the default Cadence environment script when none is configured.
- Cadence child processes run with umask 022, so cells written to the library are readable by the design user.

## v1.3.0 — 2026-12-16

- Headless API (`flux_api.py`, `flux_cli.py catalog / check / generate / leg-gap-range`): structure catalog with form metadata, version and option rules; design check; generation with pins; leg-gap range; offline sketch on a nominal stack (`flux_nominal_technology.json`, invented metals).
- External UI API (`flux_form.py`, `flux_ds.py`, `flux_version.py`): `version`, `form_rules` / `form_values`, rule expressions, semantics, TAP capability, `compat`, `extent`, `feasible_layouts`. In this edition `compat()` publishes no development-history commits (`since` and `reference` are null).
- Design digest and hand-off package: `flux_api.canonical_design` / `design_digest`, `default_layers`; `ds.flux_handoff.v1` packages (the hand-off format of VCO Design Studio) (`ds_handoff.py`) load through `app.py --design FILE` or Load JSON, with an import report and an EMX frequency hint; every EMX candidate records the hand-off (`design.ds_handoff`, job `inputs.ds_handoff`) with the digest of the design actually generated.
- `flux_api.quick_model` keeps its result shape but reports `fmp_unavailable`: the quick-model fitter is a separate tool, not part of this edition.
- TAP leads (`tap_lead` auto / routed / lateral / none, `tap_lateral.py`), per-winding leg gaps and TAP side (`leg_gaps.py`), projected symmetry measured on the drawn geometry (`symmetry.py`), absolute leg-pin points and leg extensions (`leg_pins.py`).
- Passive_TOP assembly (`passive_top.py`, `flux_api.generate_assembly`): several magnetics in one cell, ring context, multi-port EMX with an EM input fingerprint; contract mode reads its leg constraints from the technology file (`contract_constraints`, declared in the synthetic example technologies); class-level passive registry and generation (`passive_registry.py`, `passive_generic.py`) with whatever structures are loaded. Entry points that need the interface-file module (not included) report it unavailable.
- Real-metal connectivity check (`magconn.py`) and a minimal GDS writer for dry runs (`gds_stream.py`); N-port passivity / causality / Q checks (`nport_checks.py`); exact and segmented EMX frequency grids, DC point, single EMX runs; the native source probe retries once when Virtuoso stalls before its first marker.
- Native job folders: descriptor-based file writes in job directories (`jobfiles.py`: exclusive creation, no symlinks, checked owner and link count); as root for another account, jobs go to the installation's `runtime/`, `$TFGEN_JOB_ROOT/<hash>` or `/var/lib/flux/jobs/<hash>`, never the workspace, with skipped candidates recorded; generation takes one runtime snapshot and refuses a changed context. See [docs/PORTABILITY.md](docs/PORTABILITY.md).
- Structure-pack API 2 (`structure_packs.py`): `register_structure` (drawn after the shared parameter screening and TAP-lead resolution, with passive-registry data), `extend` and `provide_module`; API 1 packs keep working. Packs are unloaded cleanly. Structure-specific rules (schemas, option combinations, symmetry, TAP rules, form constraints, semantics, legacy-file migration) are registered by the packs (`register_rules`, see docs/STRUCTURE_PACKS.md); the core alone knows only the differential inductor. A design of a structure whose pack is not loaded is refused with `invalid_design` naming the pack.
- **Changed:** former implicit 1:1 design files now migrate to `coplanar_transformer` (same-side paired) and need the coplanar transformer structure pack; without it they report which pack to load.
- Fixes: switching to a model creates variables for fields its current style does not render; the headless API works without the interface-file module; the GUI's default metals follow the positions a pack model declares.

## v1.2.0 — 2026-11-14

- Leg Pin manager (`leg_pins.py`, Layout page **Leg Pins** mode): several named pins per terminal leg, add / delete / rename / drag along the leg, per-leg and global restore, non-leg geometry dimmed. Positions are stored as a fraction of the leg length and follow lead-extension sweeps. Pin layouts are saved with design JSON, presets and EMX campaigns.
- EMX metrics on chosen pins: `L[p,n]`, `Q[p,n]`, `Lp/Ls/Qp/Qs[p,n]` and `k[p1,n1,p2,n2]` goals; pin selectors in the goal editor; one result/chart/video column per pin-assigned metric; custom leg pins require explicit pins (`emx_search`, `emx_adapter`, `emx_campaign`, `emx_page`, `result_data`, `emx_charts`, `optimization_video`, `video_chart`).
- Optional 3D preview through the Layout 3D Viewer embedding interface: `FLUX_VL3D_ROOT` / `FLUX_VL3D_PYTHONPATH`, 2D / 3D Studio / 3D Metal selector, Leg Pins beside 3D, pin selection synchronised both ways, fallback to 2D when OpenGL fails. Without `FLUX_VL3D_ROOT` nothing changes. The launcher passes both variables.
- New tests: leg pins, Leg Pin manager, pin-assigned EMX goals and the 3D preview (with a stand-in engine). Flux suite: 509 tests; SNPFit suite: 164 tests (3 skipped).
- New screenshots and animations; README sections for the structure packs, 3D preview, Leg Pins and pin metrics.

## v1.1.0 — 2026-11-13

- Structure packs: structures other than the built-in differential inductor now load at start-up from `FLUX_PACKS` or `packs/` (`structure_packs.py`, `docs/STRUCTURE_PACKS.md`).
- The open-source edition keeps one built-in structure, the symmetric differential inductor with optional centre TAP. The implicit coplanar, octagonal, coplanar and stacked transformer/inductor builders were removed from this repository; they are distributed as structure packs.
- Model metadata now carries routing variants, EMX metrics, default metal positions and role labels, so the UI, backend and EMX source no longer special-case model ids.
- New `flux_cli.py packs` command and a runnable example pack (`examples/packs/example_tapped_inductor.py`).
- Default model is the differential inductor; `examples/layout_design.json` uses it.

## v1.0.0 — 2026-11-10

- Initial public source release of Flux Studio with bundled SNPFit Studio.
- Shared RF-FIELDWORK dark theme, yellow primary actions, status chips and progress feedback.
- Dark chart backgrounds and viridis magnitude heatmaps/surfaces.
- Offline user technology JSON and fictional M1..M9/AP example; native writes require an actual attached OA technology.
- Removed machine defaults and private technology, measurement, audit and runtime assets.
- Added reproducible ideal RLC/coupled-inductor SNP examples, bilingual instructions and GUI smoke checks.
- Kept geometry and fitting algorithms; adapted technology-dependent test fixtures to synthetic inputs and isolated a test plugin registration.
