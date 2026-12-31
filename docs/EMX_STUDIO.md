# EMX simulation and optimization

Flux Studio provides an independent Tk workspace. It uses real saved OA layouts,
native stream-out and the installed EMX solver. It does not infer electromagnetic
results from preview polygons or a surrogate instead of running EMX.

## One page, three run types

The **EM simulation** page has a switch for the run type:

- **Single run**: the layout as drawn, once.
- **Sweep**: every combination of the chosen parameter values.
- **Optimize**: a search over parameter ranges for the goals and limits you give.

Each type shows only its own sections on the left; charts and results are on the right. **EM settings…** opens the
solver settings (Frequency, Accuracy, Files, Jobs, Advanced). Paths there are found automatically; type or browse only
to use something else. The line beside the button sums up the settings and names a missing file.

**Jobs** can run EMX on a server through your own submission command. A **Solver** row appears at the top of the window
only when there is a choice: after you set a command template of your own (`FLUX_EXTERNAL_SOLVER_COMMAND`) or install a solver
pack. See [FLUX_API.md](FLUX_API.md) section 13.

## Export an optimization video

After an optimization finishes, choose **More > Export optimization video**.
The speed is asked for; the default is 8 fps. The bundled encoder writes
`optimization-history.png` (APNG) next to the campaign's `index.json`.
Choose **More > Play optimization video** to open it in Flux with play, pause, and seeking.
**Open earlier results…** enables the same action for saved optimization campaigns.
**Cancel video export** stops an active export.

Each candidate gets one frame in its original optimization order. Saved
geometry produces the winding, via and pin drawing even when the solver failed.
A candidate without validated geometry gets a status frame. The ending chart
holds for three seconds. It shows measured objectives, absolute error for
target objectives, and the best feasible result found so far for each goal.
Pareto points are marked and missing measurements leave gaps in the measured
trace. Frames are streamed without saving individual images. An export keeps one finished video,
and a repeat export replaces the previous file of the same format on success.

For unattended export, use the same Python environment as Flux:

```sh
python3 optimization_video.py /path/to/campaign --fps 12
python3 video_player.py /path/to/campaign/optimization-history.png
```

The default export and player use Python's standard library and Tk. An existing
Pillow installation can accelerate rendering. For optional external formats,
choose `--format mp4` with FFmpeg/libx264 or `--format webm` with GStreamer/VP8.
You can also select the format with an explicit `--output` extension. The optional
`TFGEN_FFMPEG` variable selects an existing FFmpeg outside `PATH`.
Export uses the original geometry receipts. Legacy campaigns
can recover matching receipts from Flux's local runtime directory when readable.

The page and its settings window share one settings controller. Start
freezes the applied source and current settings; editing or switching pages
does not change an active campaign. Repeated source synchronization reuses
identical in-flight/completed path discovery; **Find again** forces a new check.

## First run

1. On **Layout**, choose a design library and a device model and edit the
   parameters. Wait for the check (click **Apply** when Live preview is off).
2. Open **EM simulation** and choose **Single run**, **Sweep** or **Optimize**.
   The applied layout is taken over by itself.
3. For a sweep or an optimization, select a parameter (Ctrl/Shift selects
   several), give its values or range and click **Use this range**. **Keep fixed**
   returns it to the drawn value. An optimization also needs at least one goal.
4. Check the line beside **EM settings…**; open the window only to change the
   solver, frequencies, accuracy or files.
5. Click the yellow run button (**Run EM**, **Start sweep** or **Start optimization**). Results appear as candidates finish. **Stop** cancels this
   campaign's pending work and extraction processes; an in-progress native cell
   write finishes before cancellation completes. Logs and completed results stay.
6. The first result opens a chart (one layout: inductance and Q over frequency).
   **New chart…** adds others. Right-click a result for its run log.
7. Earlier runs are listed under **History** at the bottom of the settings.

All model parameters and independent PGS/ring settings are available, including
booleans, optional values, discrete choices (including leg placement and lead crossing) and metal roles.
Changing the Layout page does not change an active campaign's frozen source.
Manual Layout generation waits until the campaign finishes; draft editing and
preview validation remain available.

## Sampling and pairing

- **linear** and **log** use a point count including both endpoints. Log values
  require positive endpoints. **step** includes only points on that step grid;
  an off-grid upper endpoint is not appended.
- **choices** accepts comma-separated values. Use `true,false` for booleans and
  `none` for an optional automatic value. Integer and half-turn requirements
  remain enforced. Geometry and native via checks validate each candidate.
- To move parameters together, give each its range, select them with Ctrl+click
  and press **Pair** (**Unpair** undoes it). Paired ranges may differ, but must
  have the same number of values; they are used point by point. The **Pair**
  column shows which belong together. Independent ranges form a Cartesian
  product. For example, three paired width and spacing values plus two diameters
  produce six candidates.
- Inductance targets and limits are typed in pH. Saved settings, the goal text
  and API requests keep nH.
- A parameter axis supports up to 10,000 discrete values. Optimization samples
  a factorized space without allocating the complete Cartesian product. Large
  sweep estimates can imply long runs; check the displayed count before Start.

## EMX settings and compatibility

Defaults are **Edge mesh 0.5 µm**, **Thickness 0.5 µm**, **Via merge 0.5 µm**,
**3D off**, at most **two simultaneous solver jobs**, **two threads per job**.
Thickness is the solver's vertical discretization control, not a modification
of the PDK metal thickness. Via merge is not a via placement or cut-size rule.
3D off is explicitly recorded as `--3d=-*`, including when Thickness is supplied.

Solver frequencies are entered in **GHz** in the window and stored in Hz in
settings files. The default is `1 2 3`.
Choose **single**, an explicit space/comma-separated **list**,
**linear** with an inclusive point count, **log** with an inclusive point count,
or a linear **step**. The saved `count` mode remains a compatible alias for
linear sampling. Logarithmic sampling requests actual solver frequencies; it
does not interpolate results. The current version supports
up to 256 distinct frequencies. EMX solves the complete selection of the
Frequency tab. Objectives, constraints and chart choices do not append frequencies.
If an objective or constraint frequency is absent, preflight reports an error;
change that frequency or the selection. Metrics use solved points
rather than interpolation.
EMX can print fewer digits in the SNP frequency column than it received on the
command line. Flux verifies a unique, ordered correspondence using the actual
printed resolution, retains both requested and reported frequencies, and uses
the requested physical frequency for derived metrics. Ambiguous close points,
missing points and genuinely incorrect frequencies are rejected.
The displayed memory allowance and timeout are configurable solver controls.
Concurrency is limited within the running application process; independent
Flux instances or external EMX jobs require their own resource coordination.

The **EMX program** and **Process file** fields show the files found, marked
*automatic*, and allow direct edits or **Browse** (*by hand*). Clearing a field
goes back to the file found automatically. The line below (all of it on hover) says where the process
file was found, what else was found, and any status its `CANDIDATE.json` gives;
a status is information and never stops a run. Relative manual paths are based on the applied
source workspace. **Find again** clears the manual paths and
repeats discovery. A library/technology switch invalidates old automatic values;
manual entries remain explicit overrides and must match the intended process.
Saved settings preserve manual paths, while automatically detected paths are
saved as automatic selections and resolved again on the target machine.
A detection error is shown beside the fields without blocking the Tk interface.

**Threads** defaults to 2 and accepts a positive integer override; **Jobs** is
the separate campaign concurrency control, limited to 2 simultaneous solvers.
The three mesh inputs default to 0.5 and are independently editable.

**Solver options** defaults to `--3d=-*` and accepts additional EMX arguments, for example `--verbose=1`. Quoted values are parsed as arguments, never as shell commands.
Use `--3d=*` to enable all 3D conductors, or a supported proc conductor selector
such as `--3d=m5,m6`. Only one 3D selector is accepted. An option entered here
takes precedence over the old saved 3D checkbox; legacy settings still load.
Arguments that would replace managed source, process, output, pins, frequencies,
mesh or thread settings are rejected with an explanation. Unsupported native
options remain visible in the solver's actual log and exit status.

Layout pins show their entire actual generated contact regions in distinct
metal-layer colors, with small labels in the immediate vicinity. Labels avoid
covering the highlighted regions; off-screen and hidden-layer pins are omitted
from the preview. The labels and full-region highlights follow layer visibility. The EMX pin summary is read-only: signal
terminals, an enabled TAP and the ground contacts are all ports of the S-parameters, signals first, so a layout with
six pins gives an `.s6p`; L, Q and k hold the ground ports at 0 V. Pin names, ordering and grounding cannot be overridden
through Solver options. The list comes from the same port contract used for
native GDS audits and extraction.

By default, the process and layer map come from the exact attached-technology association
in the installed EMX configuration. Unknown technologies do not silently use a
different PDK. Discovery first respects explicit settings and native tool paths;
without those hints, it checks known EMX configuration locations only under
EMX products adjacent to the verified Cadence installation, then the folders the
site file lists for the technology. The order and the site list are described in
[PORTABILITY.md](PORTABILITY.md#emx-process-file). It does not search the complete
filesystem.

If discovery needs help, copy `examples/flux_config.sh` to `flux_config.sh` in
the application directory and uncomment only the required EMX entries. For
example, set `TFGEN_EMX_CONFIG` to the actual `emxconfig.il`, and optionally
`TFGEN_EMX` to the executable. An explicit matching process and map can use
`TFGEN_EMX_PROCESS` and `TFGEN_EMX_LAYER_MAP`; `TFGEN_STRMOUT` selects the export
tool. Relative paths in this local file are relative to the application
directory. Already-set launching environment values take priority. An invalid
explicit selection is reported rather than silently replaced. These optional
EMX settings are checked when EMX is used; layout-only use still works without
EMX installed. [PORTABILITY.md](PORTABILITY.md) explains shared launcher precedence.
No workstation paths or PDK names are built into the new execution or UI modules.
The GUI and native tools keep their separate environments.

## Objectives and constraints

Enter one comma-separated specification per line on **Goals**:

```text
Q, 1e9, maximize
L, 3e9, target, 2.5
```

Constraints use `<=`, `>=`, or `between`; a between limit is `low:high`:

```text
L, 2e9, >=, 1.5
Q, 3e9, between, 5:20
```

The optional fifth field is a positive normalization scale. Inductor metrics
are **L, Q**; transformer metrics are **Lp, Ls, k, Qp, Qs**. Inductance values
and targets are in **nH**, frequency in **Hz**, and Q/k are dimensionless.
Each specification may use its own frequency, which must match a solved
frequency. Feasibility takes precedence
over objective ranking. Missing or nonfinite metrics fail that evaluation.

Metrics come from the full open-circuit Z matrix: a winding uses
`Zdiff = Z++ + Z-- - Z+- - Z-+`, `L = Im(Zdiff)/(2πf)` and
`Q = Im(Zdiff)/Re(Zdiff)`. Transformer k is signed mutual inductance divided by
`sqrt(Lp*Ls)` when defined. Other signal terminals, including an independent
center TAP, are open for these derived metrics. Ground contacts are
ports as well and are held at 0 V for these metrics. Negative post-resonance values are not
clipped. Compare the same terminal/reference definitions in external tools.

**Advanced optimizer** is collapsed initially. NSGA-II supports one or multiple
objectives; differential evolution and Bayesian optimization use one objective.
Population, generations and seed are configurable. Differential evolution needs
at least four individuals; a small finite space can be exhausted before all
requested generations. Candidates are unique within a campaign. The software
stores optimizer state for audit; resuming an interrupted optimization is not
implemented in this version. Sweep does not use an optimization algorithm.

## Results, files and reproduction

The first result opens a chart by itself. **New chart…** adds another: choose
the axes and, under **Add to**, **Same page** (a tile beside the charts in front,
at most three in a row, four as two by two) or **New page**, then select **Add
chart**. **Edit…** changes the chart in use (click a tile to use it); press
**New chart…** or **Edit…** again to close the settings. **Remove** or the × of a
tile removes a chart, retaining all candidate data. Settings save/load includes
chart definitions; settings without charts start with the automatic one.

With **Frequency** as the horizontal axis every result is one curve over the
solved frequencies and no frequency is chosen. The **Curves** list beside the
charts shows or hides single curves (click the box) or all of them.

The table lists the self-resonance frequency (**SRF**, per winding for a
transformer): the first frequency at which the reactance of the winding turns
from inductive to capacitive, interpolated between solved points. Without such a
crossing it reads `> highest solved frequency`; nothing is extrapolated.

### History

Every single run, sweep and optimization is kept in
`flux_runtime/emx_history` of the workspace, so it is there the next time Flux
starts: its table with the metrics, its charts and the ranges and goals of the
run. S-parameter files are not copied; they stay in the run folder, and a run
whose folder is gone can still be looked at. Runs made before this list existed
appear from their folders in `flux_runtime/emx_campaigns`. **Load** shows a run
without simulating anything or changing the settings on the left. **Delete**
asks first and removes the record, plus the run folder when Flux made it inside
the runtime folder; a folder elsewhere is kept. A run that may still be running
is not deleted.

| Campaign dimensions | Display |
| --- | --- |
| Sweep, one independent parameter | Parameter X versus selected metric Y at an exact solved frequency. |
| Sweep, two independent parameters | Parameter X and Grid Y form a measured-cell heatmap; the selected metric supplies color. An explicit saved `style="line"` retains grouped curves. |
| Sweep, three independent parameters | X and Grid Y are parameters, the selected metric is color, and the third parameter is a dropdown slice. |
| Sweep, more than three independent parameters | Parameter-versus-metric curves grouped by every other independent parameter. |
| Optimization, one/two objectives | Metric-versus-metric projection of the full feasible Pareto set. |
| Optimization, three objectives | A rotatable X/Y/Z Pareto mesh whose vertices are measured feasible candidates. |
| Optimization, more than three objectives | Multiple pairwise projections; **Goal against goal** explicitly creates objective pairs, including different frequencies. |

Paired sweep parameters count as one independent dimension and move together.
Both numeric and categorical parameters are supported. Missing or rejected
samples are left out and lines do not bridge missing configured coordinates.
Heatmap tiles use the configured parameter-grid coordinates and actual measured values. Missing/rejected cells stay empty; neighboring tiles do not expand over them. No values are averaged or synthesized. The color scale shows real numerical limits. If several
candidates share a heatmap coordinate, a persistent note reports that fact;
clicking that position cycles candidates rather than averaging their values.

Optimization X/Y/Z may use any model metric, including non-objective metrics. Older three-objective settings using Color are read as Z.
Their frequencies may differ. The displayed set is always the feasible front
in the original full objective space, so a projection need not be a local
front under its two raw coordinates. Target objectives rank their distance to
the target while axes show measured values. A single-objective optimizer can
therefore display its best feasible candidate using an L/Q metric pair.

Three-objective facets connect original measured Pareto vertices; they do not
create additional evaluated designs or prove a continuous/global optimum. Only
completed feasible candidates from the full original objective space enter the
front. If fewer than three unique non-collinear X/Y coordinates exist, or the
same X/Y has different Z values, the chart retains the measured 3D points and
explains why no single-valued surface is drawn. Repeated identical coordinates
retain their individual candidate IDs. There is no smoothing or extrapolation.

Click a point, curve or legend to link to the candidate table. The selected
candidate's whole sweep curve is highlighted; the exact candidate remains
selected in the table. Each chart has an independent hideable legend. Reset,
pan and zoom do not alter data. On a 3D chart, drag rotates, the wheel zooms and Reset restores the view. Numeric axis ticks and hover values retain the measured units. New results preserve manual views. Chart CSV export includes measured X/Y/Z and candidate IDs, plus color/slice metadata for heatmaps.

The table's **Results at** list selects a solved point. It exposes **L/Q**
for inductors or **Lp/Ls/k/Qp/Qs** for transformers, including quantities unused
by objectives or constraints. Click a metric heading for ascending/descending
sorting over every candidate; missing values stay last. These metrics precede
parameters and file paths, which remain accessible with horizontal scrolling.

Rows use separate background fills for execution failures/rejected geometry,
constraint-infeasible results, feasible results and the current feasible Pareto
set. The on-screen status legend explains each fill. **Optimal** means the
current observed feasible Pareto set, not a proven global optimum. Failed or
rejected candidates have no measured metric or evaluated constraint value;
the table shows a dash rather than a fabricated zero or constraint verdict.

Right-click a candidate to open its actual EMX log, inspect public candidate
details and warnings, or copy the exact layout identity/SNP path. A candidate
that fails before EMX starts has a setup/native log rather than invented solver
output. The campaign log, stage messages and progress report actual activity.
Physical rule warnings remain visible in candidate details; real shorts,
disconnections or invalid via fits reject only that candidate. The batch continues
with later candidates; optimization records unsuccessful evaluations without
fabricating metrics. Structured errors retain the affected part and fields.
A rejected candidate can therefore make the overall status partial even when
every valid candidate was successfully simulated.

The default output is below the active workspace in
`flux_runtime/emx_campaigns` (one folder for every Flux version); an explicit output folder
is supported. Every campaign has a private directory. All its SNPs are together
in **results/** with model, varied parameters and a unique identifier in their
filenames. **index.json/csv**, each candidate's JSON, **campaign.json** and
**completion.json** link full dimensions/layers, cells, logs, settings, metrics
and Pareto membership. Each exported job retains **manual-replay.json**, exact
native arguments, ordered ports, process/map/tool and OA input hashes.

Campaign-owned OA cells are temporary and are deleted after each candidate is
processed. A cleanup failure is reported with a retry handle. SNPs and the
campaign/index records remain; use **More > Open earlier results…** to reopen the campaign
folder and rebuild table and chart metrics from retained SNPs without its OA,
GDS or job directory. Missing or altered SNPs are reported rather than replaced
with cached measurements. Source identity and target cell remain those recorded
for the campaign, even if the current Layout page changes.

Select a completed row with a valid SNP to choose **Create layout**,
**Create schematic**, or **Open SNPFit**. These are
separate actions. Layout regeneration uses the recorded design and target; it
preserves an existing layout and requires that target layout to be absent.
Schematic and symbol are installed in the recorded canonical cell; existing
views are backed up before replacement, while the layout is preserved. The
selected target is shown in the result panel. Flux uses the bundled SNPFit Studio
by default; set `TFGEN_SNPFIT_ROOT` when another copy is needed.

Schematic fitting requires at least two distinct positive measured SNP
frequencies. A single-frequency result can still open in SNPFit Studio for
viewing. Acceptance compares the original sampled points with L error at most
5% and Q error at most 20%; it is not broadband qualification. The result view
shows original and fitted curves; **Only fit comparison** temporarily hides the
other charts and individual comparison curves can be deleted.

Saved settings are model-scoped and exclude private native environments.
Automatic output paths are rebound to the new workspace on load; an explicit
user-selected path is retained. **Clean successful intermediates** removes only
the successful job's GDS. Parameters, logs, receipts, SNPs and optimizer records
stay. Project upgrades must preserve user output directories.

An extraction finishing is not foundry DRC or accuracy signoff. Same-machine testing,
relocation and a second physical machine must be reported separately.

## Optional PGS and ground ring

Layout has independent Include PGS / Include GND ring switches. Apply the design
before syncing EMX. Pins are derived from the applied geometry: body only has no
physical ground contacts; PGS adds GND_PGS; ring adds GND_RING. Signal and TAP
ports retain their names and order. Stream-out and native pin audits use exactly
this set, and only existing contacts become ground ports, held at 0 V for the
metrics. With no ground contacts, signals use the process stack-bottom reference;
this is not a claim of a reference-free floating network.

The PGS-to-ring route/vias require both parts; a remembered link is dormant while
either is disabled. Dimensions/metals of inactive parts stay saved, are disabled
in Layout controls, and do not block body generation. Re-enabling a part restores
its settings and rule checks. Shield switches are model-independent, saved with
presets, and frozen in each sweep/optimization candidate just like other applied
parameters. Old parameter files keep both parts enabled.

## Resource observations and execution controls

The adapter needs NumPy besides Python's standard library. It uses an existing EMX installation, exporter, actual design-user environment, process file and layer map. Resource observations do not establish process accuracy or complete foundry DRC.

### Measured data

Each `job.json` stage has a `resources` object and a corresponding `<stage>-resources.jsonl`. Source verification, export, tool-version query and EMX solving are measured separately. The observer samples the stage's own process group approximately once per second and records:

- Process-group RSS and virtual-memory sums, CPU user/system time, kernel read/write bytes and process count.
- Host available memory, swap, load and CPU/iowait counters.
- Periodic and final task-directory logical and allocated disk use.

Summary fields include `max_sampled_rss_sum_bytes`, `max_sampled_vms_sum_bytes`, `max_sampled_cpu_user_seconds`, `max_sampled_cpu_system_seconds`, `min_host_mem_available_bytes` and `last_task_disk`. Sampling errors are recorded separately and do not turn a solver failure into success or prevent a solver result from being checked.

These are sampled observations. Subsecond jobs and brief peaks can be missed; exited children are not complete lifetime accounting. RSS sums can count memory shared by several processes more than once. Directory measurements describe retained and sampled files; they do not guarantee capture of a temporary file created and deleted between samples.

The development campaign additionally uses a separate QA supervisor based on the machine's existing GNU `time`. Its `resources.gnu_time` contains complete child CPU accounting and maximum individual-process RSS, even for short jobs. This maximum is different from simultaneous process-group RSS. The QA supervisor is not a mandatory application dependency and its absence on a new machine does not block generation or extraction.

CPU time divided by elapsed time gives average core usage: a value near 2 means approximately two busy cores. Host CPU percentages describe the whole VM and must be interpreted with its CPU count and any concurrent work. Neither convention should be confused with the other.

### Explicit experiment controls

`prepare_emx_job(..., overrides=...)` accepts `frequencies_hz`, `edge_um`, `parallel`, `memory_mb` and `timeout_seconds`. They are task controls, rather than universal safe values for every layout or PDK. Smaller edge widths refine the in-plane mesh; this alone does not prove field-model convergence or foundry accuracy.

EMX's memory setting is a soft target, not an operating-system hard cap. Observe actual memory and available host memory. A coarse pilot is useful before refining a large winding or dense shield. Preserve completed results and label timeouts/cancellations explicitly; partial SNP data are not a successful extraction.

Passive assembly extraction accepts optional `overrides.frequency_batch_size` from 2 to 256. Main and companion runs use the same audited GDS and divide their exact frequency grids into consecutive native solves. Each segment directory contains its solver receipt and raw Touchstone. The completed parent receipt and the solver fingerprint identify the executed segments. The combined model preserves every native S matrix at its verified frequency. Check the combined grid with the usual passivity and working-band checks and compare working-band Q and L against a stable reference before using batches for sign-off.

For controlled mesh or thread comparisons, freeze the same OA source, process/map/tool hashes, port definitions and frequency points. Change only the intended control. For physical size or turn-count series, retain all other chosen body and shield parameters and report both conductor complexity and physical extent. A combined parameter sweep cannot by itself attribute resource changes to one parameter.

### Native user and private directories

A root GUI/controller can delegate tools to the actual non-root design user. When the design user is root itself (the design was opened by root), root runs EMX directly, without `runuser`, with umask 022 for the solver outputs; `TFGEN_ALLOW_ROOT=0` refuses that ([PORTABILITY.md](PORTABILITY.md)). When the design user cannot read the PDK or the workspace `cds.lib` (for example a 0700 home directory), the technology query names the unreadable paths and the directory that blocks them instead of reporting missing metal functions.

Newly created native runtime directories are private and owned by that user. Existing parents must already be traversable by that user; the application reports the blocking path instead of changing an existing directory's ownership or permissions. Task directories are created exclusively, with directory descriptors and no-follow checks.

Native EMX input files, including `cds.lib` and `probe.il`, are created exclusively and owned by the design user with mode `0600`. This works with a restrictive controller umask without changing global umask, environment, installation permissions or PDK files. GUI libraries remain isolated from native children.

### Validation boundaries

The four-process campaign records accepted/rejected designs, real saved OA checks, native GDS pin attributes, complete frequency sets, finite SNP data and sampled physical sanity. Narrow or closely spaced designs may be intentionally accepted under warning policy; extraction completion does not certify their design-rule compliance.

Discrete passivity, reciprocity, positive low-frequency L, plausible coupling and differential TAP balance are useful checks. They do not establish broadband causality, exact SRF, agreement with a foundry model or all-machine portability. Detailed counts, measured resource ranges and remaining limits belong to the dated campaign report.
