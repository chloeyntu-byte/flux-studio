[简体中文](README.zh-CN.md)

# Flux Studio

Parametric RF inductor layouts, EMX campaigns, and equivalent-circuit fitting in one desktop workspace. Structures are pluggable: the differential inductor is built in, and any other structure loads as a **structure pack**.

![Flux Studio: built-in differential inductor with centre TAP, PGS and ground ring](docs/screenshots/flux-example.png)

*The built-in differential inductor with centre TAP, patterned ground shield and ground ring, on the fictional example technology.*

## What it does

- Preview and generate a symmetric differential inductor (optional centre TAP) out of the box, with optional patterned ground shield and ground ring.
- Load further structures — transformers, single-ended or tapped inductors, baluns, your own variants — as [structure packs](docs/STRUCTURE_PACKS.md). Pack models get the same parameter panel, rule checks, native generation, EMX, optimization and SNPFit hand-off as the built-in inductor.
- Place your own pins along the terminal leads with the **Leg Pin manager**, and point every EMX objective or constraint at the pins it should be measured between.
- Look at the applied layout in **3D** next to the 2D editor (optional, through [Layout 3D Viewer](https://github.com/chloeyntu-byte/layout-3d-viewer)).
- Find the environment by itself: the workspace `cds.lib`, the technology attached to your design library, the Virtuoso, Spectre and EMX installations, the license file and the EMX process file. Without Cadence, a [technology file](docs/TECHNOLOGY.md) gives the metals and rules for offline geometry.
- Run one simulation, sweep parameters or optimize for several goals on one **EM simulation** page, with EMX, on this machine or through your scheduler; inspect result tables, heatmaps, surfaces and retained SNP files. Earlier runs stay in the **History** of the page.
- Put several magnetics into one cell on the **Passive_TOP** page: open an interface file, take the coil of an EM result, check, draw and simulate the whole with one multi-port EMX.
- Drive Flux without the GUI: `flux_api` / `flux_cli.py` catalog, check, generate, leg-gap range, offline sketch and form rules for external UIs; Passive_TOP assembly of several magnetics in one cell with one multi-port EMX; real-metal connectivity (`magconn`) and passivity / causality checks of N-port results (`nport_checks`).
- Take designs from another tool: `app.py --design FILE` loads a design file or a `ds.flux_handoff.v1` package; `flux_api.design_digest` gives both sides the same geometry identity, and every EMX candidate records the hand-off with the digest of the design it actually generated. Running Flux on another machine or as root: [docs/PORTABILITY.md](docs/PORTABILITY.md).
- Check designs in batches without Virtuoso from a saved technology snapshot (`flux_feasibility.py`), and keep EMX resource observations with every job.
- Open selected results in the bundled **SNPFit Studio**, or launch it independently to fit explicit RLC(K) circuits to Touchstone data; export numerical results and SPICE models.

## Built-in structure and structure packs

Flux has **one** built-in structure: the symmetric **differential inductor** with optional centre TAP, patterned ground shield and ground ring. Four more structures come as **structure packs**. They are open source under the MIT license, like Flux, but kept outside this repository; download them one by one from the [Flux page](https://rf-fieldwork.com/flux/?lang=en#packs):

| Pack | What it draws | Download |
| --- | --- | --- |
| **Octagonal inductor** 1.2.1<br>`octagonal_inductor` | Octagonal spiral inductor with one or more turns, half turns included. Whole turns put both legs on one side, half turns on opposite sides; a centre TAP is optional. | [flux-pack-octagonal_inductor-1.2.1.zip](https://pll-vco-hub.pages.dev/downloads/packs/flux/flux-pack-octagonal_inductor-1.2.1.zip) |
| **Coplanar transformer** 1.3.1<br>`coplanar_transformer` | Transformer with both windings on one metal: interwoven or concentric, any turn ratio, legs opposite, same-side paired or same-side nested, with an optional centre TAP on each winding. | [flux-pack-coplanar_transformer-1.3.1.zip](https://pll-vco-hub.pages.dev/downloads/packs/flux/flux-pack-coplanar_transformer-1.3.1.zip) |
| **Stacked transformer** 1.3.1<br>`stacked_transformer` | Transformer with its windings on two metals. Turns, width and opening are set per winding; legs go opposite, same-side paired or same-side nested, and the secondary can sit inside the primary opening. | [flux-pack-stacked_transformer-1.3.1.zip](https://pll-vco-hub.pages.dev/downloads/packs/flux/flux-pack-stacked_transformer-1.3.1.zip) |
| **Shared-terminal transformer** 1.0.1<br>`head_transformer` | Two stacked spirals wound the same way from one shared inner terminal (HEAD); the outer ends are AUX and VDD, three terminals in all. The layout pins are L1 (AUX), L2 (VDD) and CTAP (HEAD); Flux draws and simulates it like an inductor with a centre TAP. | [flux-pack-head_transformer-1.0.1.zip](https://pll-vco-hub.pages.dev/downloads/packs/flux/flux-pack-head_transformer-1.0.1.zip) |

Each pack file costs **two downloads** of your allowance. Every post or reply in the [forum](https://pll-vco-hub.pages.dev/forum/) gives you one, so two posts are enough for one pack. The allowance is kept in a browser cookie: post and download in the same browser. Asking for the same file again within 30 minutes costs nothing. If the allowance is too small, the link opens a page that says so.

The packs need Flux Studio v1.5.0 or later. How to install them is under [Structure packs](#structure-packs); you can also write your own.

## Feature tour

### Layout preview and shielding

Every parameter edit is validated by the same geometry core that writes the final layout. The preview follows while you type (**Live preview**); the line below it says whether the layout is valid, and **Show** lists the rule warnings.

![Parameters change, the geometry follows](docs/screenshots/flux-param-morph.gif)

*Inner diameter, turns and width change; the winding, crossovers, centre TAP, PGS and ground ring are regenerated each time (built-in differential inductor).*

The patterned ground shield (PGS) and the ground ring are independent, optional parts with their own metal, size and connection settings:

![PGS and ground ring on (left) and off (right)](docs/screenshots/flux-shields.png)

### Optional 3D preview

The 2D/3D selector on the preview toolbar switches between the 2D editor, **3D Studio** (solid metals) and **3D Metal** (metal-coloured layers with the PGS fingers visible). Every applied preview, including leg-pin edits, is pushed to the 3D view.

![3D Studio view of the differential inductor](docs/screenshots/flux-3d-studio.png)

![3D view rotating](docs/screenshots/flux-3d-rotate.gif)

![3D Metal view](docs/screenshots/flux-3d-metal.png)

**3D needs Layout 3D Viewer.** The preview uses the embedding interface of [Layout 3D Viewer](https://github.com/chloeyntu-byte/layout-3d-viewer): Flux imports its `native/embed.py` module, whose contract is described in that repository's [docs/EMBEDDING.md](https://github.com/chloeyntu-byte/layout-3d-viewer/blob/main/docs/EMBEDDING.md). Use the latest version of Layout 3D Viewer.

```sh
git clone https://github.com/chloeyntu-byte/layout-3d-viewer.git /path/to/layout-3d-viewer
# the Python that runs Flux needs PyOpenGL 3.1.7 and pyopengltk 0.0.4;
# installing them into a separate folder keeps that interpreter unchanged
python3 -m pip install --target /path/to/flux-gl PyOpenGL==3.1.7 pyopengltk==0.0.4

export FLUX_VL3D_ROOT=/path/to/layout-3d-viewer     # the Layout 3D Viewer checkout
export FLUX_VL3D_PYTHONPATH=/path/to/flux-gl        # optional: the folder above
python3 -B app.py --example
```

- Without `FLUX_VL3D_ROOT` Flux has the 2D preview only and behaves exactly as before; no 3D selector is shown.
- With a conda or miniforge Python, use the latest Layout 3D Viewer: its `prepare_runtime()`, which Flux calls before Tk starts, loads the system GL libraries so Tk and OpenGL share one X11 stack.
- `./launch.sh` passes both variables through, and they can also be set in `flux_config.sh` (see `examples/flux_config.sh`).
- If the 3D engine cannot be loaded or OpenGL fails when the view first opens, Flux reports the reason in the status line and stays in 2D.

### Leg Pin manager

**Leg pins** on the preview toolbar turns the Layout page into a pin editor for the terminal leads ("legs"). Everything except the legs is dimmed and pins are drawn in one bright colour; the left panel lists every leg with its pins, their distance from the free end and their length.

![Leg Pin manager with several renamed pins](docs/screenshots/flux-leg-pins.png)

- Click a leg to mark an insert point, then **Add pin** (1 µm long, as wide as the leg). Several pins per leg are allowed; a leg can also be left without a pin.
- Drag a pin to move it along its own leg (Esc cancels the drag); double-click or **Rename** to rename it; **Delete** removes it; **Default for leg / Default for all** restore the generated pins.
- Positions are stored as a fraction of the leg length, so when a sweep changes the lead extension every pin keeps its relative position.
- Pins with the same name form one shorted EMX terminal (Flux asks first). Names that would join two windings, mix signal and TAP pins, or reuse the ground pin names are refused.
- The pin layout is saved with design JSON, presets and EMX campaigns. A layout identical to the defaults is not stored.

![Dragging a pin along its leg](docs/screenshots/flux-pin-drag.gif)

![Lead extension sweeps: pins keep their relative position](docs/screenshots/flux-leg-scale.gif)

*Left: a pin dragged along its leg. Right: as the lead extension grows and shrinks, every pin keeps its fraction of the leg length.*

With the 3D preview enabled, Leg Pins puts the 2D editor and the 3D view side by side; the selected pin is marked in 3D, and clicking a pin in 3D selects it in the editor (repeated clicks step through pins that share a name).

![Leg Pins next to the 3D view](docs/screenshots/flux-leg-pins-3d.png)

### EM simulation: single run, sweep, optimize

The **EM simulation** page has one switch with three modes, and each shows only what it needs: **Single run** simulates the drawn layout, **Sweep** simulates every combination of the values you give, **Optimize** searches ranges for your goals and limits. Hover over any setting to read what it does.

![Sweep: ranges on the left, the number of runs on the start button](docs/screenshots/flux-sweep.png)

![Optimize: goals and limits first, then the search ranges](docs/screenshots/flux-optimize.png)

Solver settings (frequencies, accuracy, files, parallel jobs, command line) are shared by the three modes and open from **EM settings…**; the line beside the button sums them up.

![EM settings](docs/screenshots/flux-em-settings.png)

### EMX metrics on chosen pins

Objectives and constraints can name the pins a metric is measured between. In the goal editor, L, Q, Lp, Ls, Qp and Qs take a differential pair (+, −; all other signal pins are left open) and k takes two pairs. The goal is written as `L[rf_in,rf_out]`, also in the advanced text form (`L[rf_in,rf_out], 2e9, maximize`).

![EMX goals assigned to custom pins, with one result column per pin metric](docs/screenshots/flux-emx-pins.png)

- The same metric on different pins is a different goal, and the results table, charts and optimization video get one column per pin-assigned metric.
- Without custom pins, leaving the pins blank keeps the built-in winding pair. Once a layout uses custom leg pins, every metric must name its pins; goals whose pins no longer exist in the synced layout are shown in red.

### Sweeps and heatmaps

A sweep solves every combination of the chosen parameter values with EMX. The heatmap puts two swept parameters on the axes and colours each cell by one metric at one frequency (here Q at 1 GHz), so trends and the useful region are visible at a glance. Clicking a cell selects that candidate in the result table.

![Sweep results: Q heatmap from the synthetic ideal-circuit replay](docs/screenshots/flux-results.png)

*Synthetic replay of nine ideal-inductor SNPs (see Quick start); not an EM prediction.*

### Multi-objective optimization and the Pareto front

Optimize mode runs NSGA-II over the same parameters with several objectives and constraints at once, for example maximize Q at two frequencies while L stays close to a target. There is rarely a single winner. A design is on the **Pareto front** when no other feasible design is at least as good on every objective and better on one; everything off the front loses on at least one objective without gaining elsewhere. With two objectives the front is a curve, with three it is a surface that you can rotate, and moving along it shows what one objective costs in another.

### SNPFit: from S-parameters to an equivalent circuit

Select a result and hand it to the bundled **SNPFit Studio**. It fits an explicit RLC(K) circuit to the Touchstone data, compares the fitted model with the samples point by point (L and Q, and k between coupled windings), and can write a native schematic, symbol and layout illustration for the circuit. SNPFit also runs on its own for any Touchstone file (see Quick start).

![SNPFit on the synthetic RLC example: original and fitted L, Q and R](docs/screenshots/snpfit-results.png)

*The bundled synthetic RLC example, not a measurement.*

## Requirements

Flux itself needs an existing **Python 3.7+** with Tk; its geometry and CLI use only the standard library; EMX runs and their checks also need NumPy. The bundled **SNPFit Studio** needs **Python 3.11+** with NumPy and Matplotlib. The shared theme supports Python 3.6+ and Tk 8.5/8.6. Checked on Linux with Python 3.11, NumPy 2.4 and Matplotlib 3.10; no environment or system component is installed by the launchers.

Cadence Virtuoso/Ocean, EMX, stream export tooling, Spectre, a valid license environment and your own technology data are optional external requirements for the corresponding native operations. They are **not included**. Offline preview, synthetic examples and numerical SNPFit work without EDA software. The included tests mock the native tools.

## Quick start

From the repository root, using your existing interpreter:

```sh
python3 -B app.py --example
```

The fictional layout appears without starting native tools. Edit parameters, then **Save geometry…** to save the geometry JSON. With a design library loaded the button is **Generate layout**, which creates and verifies a new OA cell. Starting without `--example` looks for your workspace; when there is none, the page offers **Load library…** and the example technology.

The existing environment-aware launcher is also available:

```sh
TFGEN_PYTHON=python3 ./launch.sh --example
```

It probes existing Python/Tk installations and isolates the GUI child environment. Set `TFGEN_PYTHON` to an existing compatible interpreter if discovery is ambiguous. Optional local overrides can be copied from `examples/flux_config.sh` to the ignored `flux_config.sh`; inherited settings take precedence.

### SNPFit Studio independently

```sh
python3 -B -m snpfit gui --runtime ./local-runtime
```

Click **Load example**, confirm the 1-based port mapping, run **Quick Initial**, then **Fit**. Quick Initial creates an unverified circuit; Fit tunes its values. **Upgrade Structure** is a separate, explicit action. A complete qualification also needs suitable source frequency coverage, including resolved self-resonance; a low-frequency example is not a broadband certificate.

An environment-isolating bootstrap is provided for integrated/native use:

```sh
SNPFIT_PYTHON=python3 ./snpfit_launcher/launch gui --runtime ./local-runtime
```

`examples/ideal_rlc.s2p` and `examples/ideal_coupled.s4p` are generated from ideal lumped-element formulas, not measurements or process simulations. Regenerate them with:

```sh
python3 -B examples/generate_synthetic.py
```

To inspect the synthetic campaign (a replay of ideal inductor circuits), open **EM simulation**, choose **More → Open earlier results…** and select `examples/campaign`. A heatmap of the two swept parameters appears; **Edit…** changes the metric (Vertical = `Q`) or the frequency. Values are reconstructed from the retained ideal-circuit SNPs. Geometry labels are illustrative, not EM predictions, and native candidate actions are disabled for this replay.

## Structure packs

One structure is built in, the **differential inductor**. Everything else plugs in as a structure pack; four ready-made ones are [listed above](#built-in-structure-and-structure-packs).

### Install a downloaded pack

In the window: **More → Packs… → Install…**, choose the ZIP (do not unpack it), confirm that you trust its source, then **restart Flux**. The new structure is in the list at the top of the Layout page, its presets are under **Presets**. **Check all** compares the files with their checksums; **Remove** takes a pack out again.

Or on the command line, in the Flux folder:

```sh
sha256sum flux-pack-*.zip                                                      # compare with the list below
python3 -B flux_cli.py packs install flux-pack-octagonal_inductor-1.2.1.zip --trust-code
python3 -B flux_cli.py packs list
python3 -B flux_cli.py packs verify
python3 -B flux_cli.py packs remove octagonal_inductor
```

`--trust-code` is required because a pack is Python code that runs inside Flux with your permissions. The octagonal, coplanar and stacked packs share the drawing rules `winding_rules`, which each of these ZIPs contains; it is installed once, and a copy already installed is kept. Updating packs is described in [docs/STRUCTURE_PACKS.md](docs/STRUCTURE_PACKS.md#downloaded-packs).

SHA-256 of the current files:

```text
4456eb9519bd64f65956649abc3ceafe99fd952fceec773dff605e2894f32db4  flux-pack-octagonal_inductor-1.2.1.zip
be639338dcc230fd6f044e201e471b4b11118462fbe7e1b0c76dd58169261ee3  flux-pack-coplanar_transformer-1.3.1.zip
ed1cbbf6c8ebb7a398372d2f22ce94b7f4c0da0cbe9a7418cc16d332ecdce958  flux-pack-stacked_transformer-1.3.1.zip
5a7a39e56362af4fa16edecd2781e21303e0c448d653c006dfb60883f7f57271  flux-pack-head_transformer-1.0.1.zip
```

### Load or write your own

A pack is a Python file (or package) with a `register(flux)` function that calls `flux.register_model(definition, builder)`.

```sh
# load packs from a folder (or list pack files), then start Flux
FLUX_PACKS=/path/to/packs python3 -B app.py --example

# or install a pack permanently; packs/ is git-ignored apart from its README
cp my_structure_pack.py packs/

# see which packs loaded, which models they added, and any load errors
python3 -B flux_cli.py packs

# one-command install, check, removal; build a ZIP from a pack folder
python3 -B flux_cli.py packs install my_pack.zip --trust-code
python3 -B flux_cli.py packs verify [ID]
python3 -B flux_cli.py packs remove ID
python3 -B flux_cli.py packs pack path/to/pack_dir
```

What a pack gets for free:

- **UI** — the model appears in the Layout tab; its parameter panel, metal pickers and optional lead-variant buttons are generated from the definition.
- **Shared shielding** — PGS, ground ring and ground routing parameters are added to every pack model automatically.
- **Checks** — grid snapping, native via arrays, width/spacing rules, shorts, broken windings and rule-gap warnings via the shared geometry engine.
- **Downstream flow** — native OA generation, EMX campaigns (L/Q, or Lp/Ls/k/Qp/Qs for transformers), sweeps, NSGA-II optimization, result charts and SNPFit.
- **Isolation** — a broken pack is reported and skipped; built-in models keep working. `FLUX_PACKS_DISABLE=1` runs built-in models only.

A runnable example lives in [`examples/packs/`](examples/packs/example_tapped_inductor.py) (`FLUX_PACKS=examples/packs python3 -B app.py --example`). The full contract — definition keys, builder signature, port conventions for EMX and the helper API — is in [docs/STRUCTURE_PACKS.md](docs/STRUCTURE_PACKS.md).

## Working with VCO Design Studio and VCO TB Generator

The three tools run on their own and pass files to each other:

1. [VCO Design Studio](https://github.com/chloeyntu-byte/vco-design-studio) sets the oscillator circuit. In its **Passive structures…** window you choose the structure, leg side and shields of each coil and hand it off to Flux. The structures offered there are those of your Flux installation, so a pack installed in Flux can be chosen there for coils of its kind.
2. Flux opens the hand-off, where you size, draw and simulate the coil. **Export…** collects the design file and the S-parameters with their ports, and Design Studio takes the EM result back by port name.
3. [VCO TB Generator](https://github.com/chloeyntu-byte/vco-testbench-generator) opens from Design Studio and writes the testbench schematic, config and Maestro views in the same work library.

A walk through all three, with a film: https://rf-fieldwork.com/vco/?lang=en#flow

## Your technology and Cadence

`examples/generic_technology.json` is **fictional**. Its M1..M9/AP names, arbitrary layer numbers, stack order, via dimensions and rules do not represent any manufacturing process. Do not use it for fabrication or native stream mapping. See [technology configuration](docs/TECHNOLOGY.md) for the schema.

Load your JSON with **More → Open technology file…** or `app.py --technology your-technology.json`. These profiles support offline preview/JSON export only. Native output continues to use the exact attached OA technology, its real layer/via definitions and your existing library mapping; a generic profile cannot authorize native writes.

For native work, start Flux beside your workspace `cds.lib` or choose **Load library…**; Flux reads the attached technology and looks for the installed tools (see [docs/PORTABILITY.md](docs/PORTABILITY.md)). Only if something is not found, set it in `flux_config.sh` (template: `examples/flux_config.sh`). An invoking layout context can be passed with `./launch.sh --context context.json`. **EM settings… → Files** shows the process file, layer map and executable that were found and lets you choose others. Flux never supplies a process stack or license configuration.

SNPFit's native settings accept workspace, library/cell, existing library path, Virtuoso, Ocean, Spectre and an optional environment script. The standalone legacy API can use `SNPFIT_ENV_SCRIPT` or executables already on PATH. Flux forwards its selected result's recorded identity and native environment through the integration API. Native schematic/symbol operations require review of the selected target; integrated overwrite requests back up existing views first.

## CLI for agents

```sh
python3 -B flux_cli.py catalog --json
python3 -B flux_cli.py check --json --design design.json
python3 -B flux_cli.py models
python3 -B flux_cli.py packs
python3 -B flux_cli.py preview --technology examples/generic_technology.json \
  --design examples/layout_design.json --output layout.json
python3 -B -m snpfit models
python3 -B -m snpfit fit examples/ideal_rlc.s2p --model inductor_dm_gnd \
  --ports 1,2 --band-ghz 1 10 --error 20 --seconds 30 --runtime ./local-runtime
```

The legacy `fit` command checks its numerical L/Q targets and exports a result; it does not perform native verification. GUI Studio snapshots use the staged API (`python3 -m snpfit studio-action --help`). The integration API uses `python3 -m snpfit integration --request request.json`; this can write native views and requires a user-supplied target and EDA environment. Keep runtime requests private because they may contain environment snapshots.

## Validation

```sh
DISPLAY=:88 python3 -B -m unittest discover -s tests
DISPLAY=:88 SNPFIT_GUI_TESTS=1 python3 -B -m unittest discover -s tests_snpfit
```

Use your own private X display when reproducing these checks. The 3D tests use a stand-in engine and need no OpenGL. All included technology, winding references and SNP fixtures are synthetic. The retained suites cover geometry, process ownership, environment isolation, integration contracts, numerical fitting and GUI state; native tools are mocked. See [release notes](RELEASE_NOTES.md) and [screenshots](docs/screenshots/README.md).

## Limitations

- Geometry checks are not DRC/LVS signoff; use your actual technology decks and manufacturing rules.
- Missing rules or unverified metal order remain explicit warnings; no missing rule is invented.
- Touchstone support requires positive real reference impedances and explicit port mapping. Mixed-mode/compressed matrices are rejected.
- Numerical acceptance uses the actual source samples and the chosen fixture. Sparse samples cannot certify unresolved resonance or continuous broadband accuracy.
- SNPFit winding drawings are schematic illustrations; S data alone does not identify physical metal layers.
- Native tools, licenses, technology association and another machine's ABI remain user responsibilities. The included tests use examples and mocks only.

## Documentation

- [Moving to another workspace or machine](docs/PORTABILITY.md): discovery, the Virtuoso layout menu, `flux_config.sh`, startup diagnostics.
- [EM simulation and optimization](docs/EMX_STUDIO.md): run types, sampling, settings, objectives, results, resource observations.
- [Passive models](docs/PASSIVE_MODELS.md): model and dimension reference, shielding, native OA writing, parameter files, offline feasibility checks.
- [Flux API and CLI](docs/FLUX_API.md), [interface file draft](docs/INTERFACE_V1_DRAFT.md), [structure packs](docs/STRUCTURE_PACKS.md), [technology files](docs/TECHNOLOGY.md).

## RF-FIELDWORK

- Lab home (all tools, narrated films and progress): https://rf-fieldwork.com/?lang=en
- This tool's page (with a narrated film): https://rf-fieldwork.com/flux/?lang=en

Other open-source tools:

- [Tank Scan Lab](https://github.com/chloeyntu-byte/tank-scan-lab): LC tank scans (f0, Rp, gm, startup margin, loss shares), capacitor-array C/Q and resonance
- [Layout 3D Viewer](https://github.com/chloeyntu-byte/layout-3d-viewer): read IC layouts in 3D, locate pins and trace connections
- [VCO ISF Explorer](https://github.com/chloeyntu-byte/vco-isf-explorer): ISF, flicker-noise up-conversion and phase-noise contributions
- [Crescendo](https://github.com/chloeyntu-byte/crescendo): automatic device-size optimization inside Cadence Maestro
- [VCO Design Studio](https://github.com/chloeyntu-byte/vco-design-studio): LC VCO structures, packaged schematics and native export
- [VCO TB Generator](https://github.com/chloeyntu-byte/vco-testbench-generator): LC VCO testbenches and Maestro analysis setups

## License

MIT; see [LICENSE](LICENSE). The downloadable structure packs are released under the MIT license too; each ZIP contains the license text. The bundled raster font retains its [font license](video_font_LICENSE.txt). Viridis is a public-domain colormap by Nathaniel Smith and Stefan van der Walt.
