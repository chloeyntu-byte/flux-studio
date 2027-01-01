# Changelog

## v1.5.1 — 2027-01-01

- **Security:** a structure pack zip with irregular file names is refused, and every file is checked to land inside the folder of its pack. Earlier versions accepted such names; in our tests their files stayed inside the pack folder. We recommend updating.
- A frequency list that ends below the highest harmonic of the band is reported before anything is drawn (`em_band_not_covered`). The message names the frequency that is needed, where the list ends and what to change.
- The example technology has other invented width and spacing rules (`examples/generic_technology.json`).
- `scripts/run_tests.py` runs every test module in a process of its own; the checks on GitHub use it.

## v1.5.0 — 2026-12-31

- EM settings has no *Solver* row while EMX is the only solver. It appears when a command template of your own is configured or a solver pack is installed.
- **Fixed: a Passive_TOP solve could fail at its last check** because Spectre started as a 32-bit program (*libelf.so.1*, exit 127) when Flux had no site setup. Spectre now runs as 64-bit unless you choose otherwise, and a flow tries it before anything is drawn or solved (`spectre_unavailable`).
- While Flux waits for a lock or queue to read a library, the empty layout view says for what and how long. When the read fails, it says why and has *Try again*.
- EM page: a result below a PDK rule shows the rule in the *Status* column. Loaded results say with which frequencies and mesh they were solved; the settings beside *EM settings…* are then marked *Next run*.
- Fixed: a dialog (for example *Load library*) could cut off its buttons when its text got longer after opening. It now grows.
- The *Leg pins* list is as wide as its pin names need.
- **A result of a sweep or optimization can become a coil of Passive_TOP**: select it (table or Pareto point) and press *Use in Passive_TOP*. Choose the magnetic; the window lists the sizes that change. Place, leg contacts, taps and target inductance stay. The Passive_TOP page names the result and the changes, *Undo* goes back, and a run uses a changed copy of the interface in its own folder; your file is not written.
- Passive_TOP page: the layout cell has a name field. A cell that is in the library already is reported before the run, and the next free name is filled in.
- EM page: results below a width or spacing rule of the PDK are marked in the table (*breaks PDK rule: …*). They still take part in the ranking.
- EM page: loading earlier results sets the run type (single, sweep, optimization) to that of the results.
- *Fit parametric model* says at once that results with leg pins cannot be fitted and what to run instead.
- **Fixed: several leg pins on one leg stopped EMX** (*not allowed to be on the same edge*). Two or more pins inside a leg that have no port kind are now fed from below. The *Leg pins* panel shows the kind of every pin (*EMX port*); a pin at the free end can be fed through the end or from below. A single such pin per leg stays as before.
- **Fixed: a hand-off without sizes could open with a ring too narrow for its link to the shield** (*Ring width must be at least …*). The ring is widened to what the library needs and the import note says so. Sizes that a file gives are not touched.
- **Fixed: *Fit parametric model* in the *More* menu often did not react to a click**, because the page refreshed the entry under the pointer.
- **Fixed: the model fitter refused layouts with a shield or ring** since ground pins are ports (*port_roles_invalid*). Its recognition page shows them as grounded.
- EM page: a failed run says why, in the status line and in the table (the solver's last words, or that the command never started). While a run waits for a lock or a queue it says *queued, waiting for …*; Passive_TOP runs do the same.
- EM page: charts over frequency stay when the next run is of another type (sweep, optimization); charts that cannot show the new results are replaced by a fitting one. Before, they went blank with *chart mode does not match campaign*.
- Model fitter, *write into an existing cell*: the pin of the cell that takes the substrate and shield can be named (for example `GND`); before, only `gnd!` or a pin called `SUB`.
- The Passive_TOP page shows the frequency list, process file and other solver settings a profile brings.
- The buttons of the *Leg pins* panel stay in place when the note below changes.
- **Fixed: a PGS ground lead could be wider than its metal allows** when the TOP lists a long sideways run as part of its stack; it is now at most the maximum width. Any Passive_TOP shape above the maximum width of its metal is refused (`assembly_metal_width`).
- Fixed: a Cadence batch stopped at its time limit could leave a Virtuoso process behind; the whole session is now ended.
- Flow profiles take `gds_check`, a command (for example a foundry DRC) that must pass on the streamed GDS before EMX starts.
- The model fitter (fmp) can come with Flux in `fmp/` and is then used without any setting, by *Fit parametric model*, the quick model and tuning. `FLUX_FMP_ROOT` and `FMP_APP` still choose another copy.
- Fixed: the inductance check after a Passive_TOP solve failed (*unknown design_l_nh winding roles*) for a pack inductor with parameters named like those of a transformer.
- Passive_TOP: `active.leg_branches` draws side runs from a leg to contacts beside it, on one or several metals, as part of the EM solve. Contacts on a TAP that leaves sideways are accepted where its metal is.
- Passive_TOP: a `pgs_ground` pin beside the coil on its horizontal axis gets a straight sideways shield lead; before, it was refused (`assembly_pgs_riser`).
- `flux_cli.py flow --resume-checks`: after a good solve whose nport checks failed (Spectre did not start), run only the checks again and rewrite the receipt; no new solve.
- **Changed EM page charts.** Charts are tiles on a page (at most three in a row, four as two by two) or on a page of their own (*Add to*). With **Frequency** on the horizontal axis every result is one curve; the **Curves** list shows and hides them. The chart settings are one row, *New chart…* and *Edit…* open and close them; the *Close* and *Frequency plot* buttons are gone.
- **History of EM runs** at the bottom of the EM settings: table, charts and ranges of every single run, sweep and optimization are kept in `<workspace>/flux_runtime/emx_history`, to load or delete. Run folders from before are listed too. S-parameter files are not copied.
- The results table shows the self-resonance frequency (SRF, SRFp, SRFs): the first crossing from inductive to capacitive between solved points, or `> highest solved frequency`.
- Sweep and optimization: **Pair** moves the selected parameters point by point (each with its own range, same number of values) and replaces *Change together with*; saved settings with a `group` load as pairs.
- Inductance targets and limits are typed in **pH** on the page; saved settings, goal text and requests keep nH.
- **Fixed: Create schematic failed** on S-parameters with a 0 Hz point (*Invalid sampled band*), without `CDS_AUTO_64BIT` in the environment (*Native Spectre replay failed*) and, with the bundled SNPFit, on some tapped inductors (*Saved center-path wire geometry differs*). Refusals are reported in words; **Open SNPFit** also works for layouts that no SNPFit model covers.
- `passive.em.magnet_dots` names the dotted terminals of each magnet after an EMX solve, from the sign of the mutual inductance.
- Loading a design resets fields the file leaves at their default (for example the TAP lead end); before, the value of the former draft stayed.
- Magnets that share a net inside Passive_TOP are joined in metal (`joined`, in the interface `passive.joined`). Two centre TAPs of one magnet can be joined the same way, and `layers` puts the run on several metals in parallel.
- An underpass on the ring's own metal (for example the top metal, for a higher Q) is refused where the ring would touch it; `passive.magnets[].layer_bounds` gives the box of each metal of a magnet for the layout around it.
- **Every pin is a port of the S-parameters, with every solver**: a layout with six pins gives an `.s6p`, ground pins included (EMX held them fixed and left them out before). The page no longer has the option *Ground pins are ports too*. L, Q and k are computed with the ground ports at 0 V and stay the same. Passive_TOP keeps its own port list.
- **One run folder for every version**: `<workspace>/flux_runtime` instead of `<folder name>_runtime`. Older folders stay where they are; *Open earlier results…* opens campaigns from them.
- **Fixed: results of a solver that writes the ground pins as ports showed "no S-parameters"**. The run completed, but the copy in `results/` got the extension of the signal count (`.s4p` for six ports) and the page could not read it. The copy is now named after the real port count, and L, Q and k are computed with the ground ports shorted to the reference, as EMX does. SNPFit gets the same. Earlier results open with *Open earlier results…*; no new run is needed.
- **Fixed: a start in a workspace with many libraries seemed to hang** ("Reading the library…", empty library list). Flux opened every library of the `cds.lib` in Virtuoso, one after the other. A plain start now lists the libraries from the `cds.lib` text and opens only the one you choose; it loads the library used last in that workspace, or the only one you can write to, without asking. Missing, locked and foreign libraries no longer matter; a folder on a dead network mount counts as missing after 3 seconds.
- **The EMX process file is found automatically**: the `emxconfig.il` entry of the attached technology, then the folders listed for it in `flux_site.json` (`emx_process_folders`). A file set in EM settings or `TFGEN_EMX_PROCESS` always comes first; one that does not exist is an error. The page marks the file *automatic* or *by hand*; clearing the field goes back to automatic. A `CANDIDATE.json` that says a file is not approved is recorded and shown, and no longer stops a run. Each run records the file, how it was found and what else was found (`process` in `job.json`, `flow.json` and the EM record); the same file gives the same hashes either way.
- `flux_cli.py process-file --technology LIB` says which EMX process file a run would use and where it was looked for, without starting EMX.
- The automatic PGS and ring sizes are measured from the outermost turn also where leads cross or return outside it. `body_extent` and `coil_bounds` are unchanged. A ring that would meet such a lead on its own metal is drawn just clear of it, with a warning.
- **The underpass and TAP metals follow what fits.** A design that does not name them is drawn on another metal where the library default has no room for its via landing or wires, one role changed if that is enough, else both, so that a design never fails that would draw with one of the two named; the warnings `crossing_layer_auto` and `tap_layer_auto` name both metals and what was missing. On the Layout page both rows have an *Automatic* switch and show `auto · <metal>`; picking a metal fixes it. Saved designs, layouts and EM runs name the metals used. A metal named by the design is never replaced. When nothing draws, the error lists the metals tried and why each fails.
- **Crossovers fold around the coil.** Where a small inner turn, a large spacing or a via landing larger than the wire left no room on the straight edge, the underpass now follows the octagon on its own metal and lands further down; pads may be wider than the wire, off its centre or shorter (`crossover.py`, `docs/CROSSOVERS.md`). The differential inductor uses it (`metrics.crossover_plan` says how each X was drawn); designs that could be drawn before keep their exact shapes. When it still does not fit, `crossover_room` and `via_width` name the missing um and the value that works.
- The PGS-to-ring connection keeps the PDK spacing to the legs: without room for its two vias side by side they are turned (ring wide enough) or land on another flank of the ring; otherwise an error names the sizes that work. A gap between two nets one grid step below the rule is reported.
- The shield and the ground ring follow the coil: left blank (new designs), the PGS reaches 10 µm and the inner ring edge 30 µm beyond the outermost turn, also for every candidate of a sweep. The field shows the size in use; a number sets it by hand. Existing files keep their sizes.
- A paired 1:1 winding may be as thin as its metal allows (warning, as for the other drawings).
- A design that cannot be drawn is refused within about a second; a diameter named in the message has been checked and may be a little above the smallest one.
- One code tree: the modules for the interface file (`interface_v1`), layer roles, passive auto-tuning (`passive_tune`), the Passive_TOP flow (`flux_flow`) and quick models (`flux_quick`) and SNPFit are in every copy; without an installed model fitter `quick_model` / `passive_tune` report `fmp_unavailable`.
- Structure packs install and remove with one command: `flux_cli.py packs install ZIP --trust-code | remove ID | pack DIR-or-ID | verify [ID] | list`. Packs have a manifest in the shared format `vco.pack.v2` with an id `<name>.passive`, versions and needed packs.
- A design, campaign or interface whose structure is not installed names the missing pack.
- **Passive_TOP page**: open an interface file or a run profile (`gui --interface`, `gui --profile`), see the assembled passives and the state of the EM record, check, draw or simulate them.
- **Export…** collects the files for the next tool: design, S-parameters with their ports, updated interface, GDS with a report of the coil positions. **More > Packs…** installs, removes and checks packs.
- A run folder Flux may not enter is reported as a missing permission, no longer as a symbolic link.
- `campaign.json` records which Flux ran it (`producer`: tool, version, commit, dirty); the record of each result names its format (`flux.emx.candidate.v1`).
- `tune` accepts the leg-limits file of the layout generator as it is.
- `flux_cli.py describe --json` lists what each command reads and writes and which tool is at the other end; the same table is in `docs/FLUX_API.md`.
- The command wrapper (`--command-wrapper`, `VCO_COMMAND_WRAPPER`) runs in the caller's environment; time spent waiting for it is no longer counted against the time limits.
- A SKILL error ends the Virtuoso batch at once instead of running into the timeout; the message quotes the error line.
- Virtuoso batches use a private virtual display (`CDS_NOGRAPH_DISPLAY`).
- The process file, layer map and tools chosen in `emx.options` of a flow also apply to the GDS stream stage.
- `keepouts[].provisional` is a marking only and no longer part of the EM dependency hash; existing hashes stay.
- The launcher prefers a Python that has numpy, and an EM job without numpy stops before the layout export and says how to choose the interpreter (`TFGEN_PYTHON`). Before, every simulation was solved and then failed on reading its result.
- Structure packs for Flux 1.4 need new versions: the structure-pack API is 2.1.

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
