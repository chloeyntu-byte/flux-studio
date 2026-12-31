# Moving Flux Studio to another Linux workspace or machine

The normal setup is automatic: copy the complete application into the destination workspace, then load its menu
from Virtuoso. You do not need to export runtime paths or prepare a configuration file when discovery succeeds.

## Normal setup

1. Use a working Linux Virtuoso desktop session whose existing `cds.lib` resolves your design library and attached
   PDK. The desktop user must be able to create a new cell in that design library.
2. Extract the complete Flux directory into the workspace beside its `cds.lib`. Keep the directory writable by the
   desktop user, including newly created `runtime/`, `presets/` and diagnostic files. A local archive extraction
   preserves the supplied permissions; shared-folder mirrors may not preserve execution bits.
3. In that workspace's CIW, load the menu (the same line can go into your user-local `.cdsinit`):

   ```skill
   load(strcat(getWorkingDir() "/flux-studio/cadence/flux_layout_menu.il"))
   ```

   The relative load line assumes Virtuoso's working directory is that workspace and the folder is named
   `flux-studio`; otherwise load the actual absolute `cadence/flux_layout_menu.il` path.
4. Open a layout window and choose **Flux Studio → Open RF Layout Generator**. Check the library and
   technology shown at the top, set the parameters, and choose **Generate layout** with a new cell name. The source cell is never
   overwritten.

For standalone use, run `./launch.sh` from the workspace. Discovery looks in the caller's working directory and
upward for the nearest `cds.lib` and lists its libraries, those you can write to first; only the one you choose is
opened. The library used last in that workspace, or the only writable one, is loaded without asking
(`TFGEN_LIBRARY=NAME` names it). **Load library** can select another existing workspace, library and mapping file.

## Where native job folders go

Native jobs (technology probe, cell write, EMX) run in a job folder whose place depends on who runs Flux:

- **As the design user** (the normal case): `<workspace>/flux_runtime/jobs`, shared by every Flux version.
- **As root running the tools for another account**: never the workspace. In order: the installation's `runtime/`
  when it belongs to root and is not group/other-writable; else `$TFGEN_JOB_ROOT/<sha256(workspace)[:16]>` (the
  folder must exist and pass the same root path rules; an empty `TFGEN_JOB_ROOT` is skipped); else
  `/var/lib/flux/jobs/<sha256(workspace)[:16]>` (created by root, 0755; root's home is not used because the account
  cannot enter it). Every level is root's, 0755; only the single job folder belongs to the account. Candidates that
  cannot be used (missing, not root's down from `/`, not enterable by the account, a level that is not exactly
  root's 0755) are skipped in order and recorded, with the reason, in `job-location.json` of the job folder and in
  the `job_location` of the write receipt.
- **As root for root itself**: the workspace, `cds.lib`, the target library and every directory above them must
  belong to root without group/other write permission (a sticky root-owned directory such as `/tmp` is accepted);
  included mapping files others can write are shown as runtime warnings. EMX then runs as root too (the design was
  opened by root: a single-user machine where everything runs as root), directly and with umask 022 for its outputs;
  `TFGEN_ALLOW_ROOT=0` refuses that and asks for `TFGEN_RUN_USER`. In a multi-user setup the design user is a non-root
  account and nothing changes.
- **Readable paths**: when the design user cannot read the PDK or the workspace `cds.lib` (for example a 0700 home
  directory), the technology query names the unreadable paths and the directory that blocks them.

Files in job folders are written through `jobfiles.py`: exclusive creation, no symlinks, checked owner and link
count, one log descriptor shared with the child. **Running Flux as root is a convenience, not a security boundary
against the design account**: these rules make the obvious attacks by a design account fail, but do not claim to
stop a determined one. If isolation matters, run Flux as the design user itself.

Known limits: the INCLUDE scan of a `cds.lib` can miss `~user` forms, variable forms it does not know, files it
cannot read and chains deeper than its limit, and only the first warning is spelled out in the runtime status line;
included files are checked for owner and mode, not the directories above them; the symlink-chain enumeration used
to find the Cadence installation stops after 16 hops; EMX campaign output folders and cell-archive manifests
(user-chosen folders in the design workspace) are still written by path.

**Workspace library.** Load library opens a file dialog: pick the workspace `cds.lib` (or a folder; the nearest
`cds.lib` in it or above is used), then choose one of the libraries it defines. The mapping is read with INCLUDE /
SOFTINCLUDE, quotes and UNDEFINE honoured and relative paths taken from the folder of the
file as named (for a symlink: the folder of the link). The chosen library,
its attached technology and the identified metal groups are shown, the library list is then locked to it, and every
metal follows that technology. Typing the library name and paths is still possible under *Advanced*. If a hand-off
package names a metal the library's technology lacks, the library's own metal is used and the conflict is reported
(role, given value, value used) in the warnings table, the status line and `import_report.warnings`.

## What is discovered

- Python: an existing interpreter with Python >= 3.7 and working Tkinter/Tcl (project `.venv`, launch `PATH`, active
  Conda / virtual environment, common user or `/opt` Conda installations). No package is installed.
- Virtuoso, Spectre and EMX: the menu caller's process executable and user are preferred; live-editor and `PATH`
  discovery are the standalone fallbacks. After that an installation on the machine is looked for: the installation
  variables (`CDSHOME`, `IC_HOME`, ...), the installation the workspace `cds.lib` points into, the folders beside another
  Cadence tool on `PATH`, then the usual installation folders, newest version first. Programs that other users could
  replace are not taken. There is no fixed installation path or design-user account.
- License: the environment or environment script when there is one; otherwise `license.dat` in or beside the found
  installation. The path is given to the Cadence child processes only.
- Recent workspaces: the Load library window offers the workspaces used before (`~/.config/flux/recent.json`) and those
  open in Virtuoso.
- Workspace and mapping: the menu supplies the current layout's workspace and loaded mapping file; standalone
  discovery follows the nearest workspace mapping or a suitable live Virtuoso session.
- PDK: the backend probes the selected library's attached technology, grid, metals, spacing rules and native vias.
  Without Cadence, **More > Open technology file…** (or `--technology FILE`) takes them from a JSON file.
- Cadence environment: a small whitelist from the invoking editor is passed privately to isolated native children
  (`PATH`, `CDS_LIC_FILE`, `LM_LICENSE_FILE`, `LD_LIBRARY_PATH`, `LD_PRELOAD`, `PYTHONHOME`, `PYTHONPATH`,
  `TCL_LIBRARY`, `TK_LIBRARY`, `QT_PLUGIN_PATH`, `CDSHOME`, `IC_HOME`, `CDS_ROOT`, `CDS_INST_DIR`, `OA_HOME`,
  `CDS_AUTO_64BIT`). A separate Cadence environment script is optional (`TFGEN_CADENCE_ENV`).

## The Virtuoso layout menu

The menu discovers available `maskLayout*` editor types and adds its menu trigger without removing other triggers. Reloading the file updates the callbacks without adding another trigger. No `.cdsinit` is changed. To make the menu persistent, the user can add the same `load(...)` line to the chosen local startup configuration.

Open a new layout editor window after loading. Its **Flux Studio → Open RF Layout Generator** menu opens a separate native Tkinter window. Each click captures that editor's current library, cell, view, attached technology, library/view paths, working directory, actual loaded mapping file, and a limited runtime environment. The converter identifies the invoking Virtuoso process through its actual process ancestry. The generator binds to this source context and requires a new target cell. The source layout is not modified.

Context files are created in a unique owner-only temporary directory. The SKILL snapshot uses quoted data, and Python parses it without evaluating code. Shell arguments use single-quote escaping independently of SKILL's display format. Only `PATH`, `CDS_LIC_FILE`, `LM_LICENSE_FILE`, `LD_LIBRARY_PATH`, `LD_PRELOAD`, `PYTHONHOME`, `PYTHONPATH`, `TCL_LIBRARY`, `TK_LIBRARY`, `QT_PLUGIN_PATH`, `CDSHOME`, `IC_HOME`, `CDS_ROOT`, `CDS_INST_DIR`, `OA_HOME` and `CDS_AUTO_64BIT` are captured for isolated Cadence children; GUI Python starts with inherited loader/toolkit overrides removed. The backend confirms the source path and technology with a fresh native probe. Exported parameter JSON contains source provenance only, without runtime environment or process details.

The private directory contains `context.tsv`, `context.json`, and `launch.log`. Capture or conversion errors appear in a visible dialog; later UI startup diagnostics remain in `launch.log`. Each invocation has its own directory and UI. Closing a generated UI does not close its source Virtuoso window.

The menu invokes its launcher through Bash, and that stage reads the main launcher through Bash too. Their shell execution bits may be absent on a shared-folder mirror; the scripts still need to be readable. For local fallback configuration, relative fields in `flux_config.sh` are anchored to the project directory; inherited relative environment paths are anchored to the launching directory. Bare Python/Virtuoso command names use `PATH`.

The API choices follow Cadence's community guidance: [register a user-menu factory with the third `deRegUserTriggers` argument](https://community.cadence.com/cadence_technology_forums/f/custom-ic-skill/45528/user-triggers-for-layout-l-and-layout-xl-using-deregusertriggers-command) and [derive a loaded script's path with `get_filename(piport)`](https://community.cadence.com/cadence_technology_forums/f/custom-ic-skill/36310/how-to-get-the-file-path-of-current-running-skill-script/1352227).

Rollback: remove only the optional startup load line you added and restart that Virtuoso session. The application folder can be removed independently of libraries and PDKs.

## Desktop shortcut

A project-local `Transformer-Generator.desktop` entry, where the folder has one, finds its own directory and starts
`launch.sh` through Bash; keep it inside the folder. For a shortcut elsewhere run
`bash scripts/create_shortcut.sh /chosen/output/Flux.desktop`; it writes only that new file, stores the current
location (recreate it after moving the folder) and refuses to overwrite a file.

## Only if discovery needs help

Copy `examples/flux_config.sh` to `flux_config.sh` in the application directory and uncomment only the lines you
need. Both launchers load it automatically. Already-set `TFGEN_*` variables in the launching environment take precedence. Relative paths in
`flux_config.sh` are relative to the application directory; relative values inherited from the terminal are relative
to its launch directory; bare program names are looked up in `PATH`. Do not copy a stale `flux_config.sh` to another
machine: review its paths or remove it so automatic discovery can work.

| Field | When to use it |
| --- | --- |
| `TFGEN_PYTHON` | An existing Python >= 3.7 with working Tkinter when automatic search cannot find it. |
| `TFGEN_VIRTUOSO` | The Virtuoso executable when no live caller or suitable `PATH` entry is available. |
| `TFGEN_CADENCE_ENV` | Optional Bash environment script sourced for native Cadence children. |
| `TFGEN_WORKSPACE` / `TFGEN_CDS_LIB` | Standalone fallback workspace / mapping file. |
| `TFGEN_LIBRARY` | Name of an existing design library defined in the workspace `cds.lib` (`TFGEN_CDS_LIB`, else the `cds.lib` of `TFGEN_WORKSPACE` / the launch directory). Flux binds it at start without a dialog, loads its technology and writes every generated cell into it. A name the `cds.lib` does not define (or an unreadable mapping) is reported with the libraries that are defined, and the Load library dialog opens. |
| `TFGEN_DESIGN_ROOT` | Optionally narrow generation to one existing design directory (`/` is rejected). |
| `TFGEN_RUN_USER` | Root automation only: the intended design user. |
| `TFGEN_ALLOW_ROOT` | `0`: refuse native EM runs as root when the design user is root (default: allowed, as for the layout); `1`: state it explicitly. |
| `TFGEN_EMX_LICENSE_PROBE` | `0`: skip the license self-check of the detected `emx` (`emx --version`, `emx --license`). By default an unlicensed detected `emx` gives way to another licensed version of the same installation; the choice, version and license state are shown in EM settings. An explicitly chosen executable is used as given. |
| `FLUX_SMOOTH_FONTS` | `no` keeps the Tk of the selected Python. By default, when that Tk draws only bitmap fonts and the found Cadence installation has a Tk 8.6 with smooth fonts, the Flux window uses that library; the tools Flux starts get the original environment back. |
| `FLUX_TK_LIB_DIR` | Directory with another smooth-font `libtk8.6.so` / `libtcl8.6.so` to use instead. |
| `FLUX_SITE_SEARCH` | `no` switches off the search for installations and license files that are not on `PATH` or in the environment. |
| `TFGEN_EMX_PROCESS` | The EMX process file to use instead of the one found automatically (see below). |
| `TFGEN_JOB_ROOT` | Root automation only: parent of the per-workspace job folders (see above). |

## Destination validation

On any destination, verify the source library/PDK, draw a valid design, generate one uniquely named test cell and
inspect its saved OA verification before production use. A new PDK still needs local preview, native
write/readback and foundry DRC verification. No `.cdsinit`, shared environment script, PDK, installation, license
file or system service is changed by copying or loading this application.

## EMX process file

The process file is found automatically and can be set by hand. The first of these that exists is used:

1. Your own: *Process file* in EM settings > Files (`process_file` of the EMX options), else `TFGEN_EMX_PROCESS`. A file
   named here that does not exist is an error; nothing else is tried.
2. The entry of the attached technology in `EMX_process_path` / `EMX_process_name` of the `emxconfig.il` in use.
3. The folders that `flux_site.json` (in the application folder; you write it) lists for the technology, in their order:
   the first folder with a `.proc` file. Of several files there, the one `approved_default` of the folder's `STATUS.json`
   names, else the first by name.

```json
{"emx_process_folders": {"myTechLib": ["/pdk/mytech/emx", "/pdk/mytech/emx/trial"]}}
```

The technology library must match exactly; the file of another technology is never used. When nothing is found, the error
lists every place looked at. A `CANDIDATE.json` beside the file (for example status `NOT_APPROVED_AS_DEFAULT`) is recorded
with the run and shown in EM settings; it does not stop a run. Every run records the file, its SHA-256, whether it was
found automatically or given, where, and the other files found (`process` in `job.json` and `flow.json`). To ask without
running anything: `python3 flux_cli.py process-file --technology myTechLib --workspace DIR`.

## Requirements that cannot be inferred or installed

The destination needs Python >= 3.7 with Tkinter/Tk, a Linux graphical session and, for native work, a compatible
Virtuoso installation, license and PDK. The layout part uses Python's standard library only, EMX runs also need NumPy; bundled SNPFit
Studio needs Python 3.11+, NumPy and Matplotlib, and `nport_checks` needs NumPy. Discovery installs nothing.

PDK discovery keeps every positively identified metal, including layers without numeric width or spacing rules:
missing checks produce warnings and permit user-sized geometry, known rules stay enforced. An unavailable
manufacturing grid uses the verified database unit, else a 0.005 um drawing grid with a warning. Missing or invalid
native via geometry, shorts, disconnections and inadequate via coverage block generation.

## Write protection and saved designs

There is no fixed target root: Flux writes only into the exact design library resolved by the active mapping and a
fresh technology probe, refuses technology, foundry and Cadence installation libraries, and never overwrites an
existing cell (`TFGEN_DESIGN_ROOT` only narrows the scope). Saved parameters contain library and metal-layer names:
load the destination library first and update the selections if the names differ. Exported design JSON carries source
provenance only, no runtime environment.

## Startup diagnostics

Keep the copied project beside the workspace's `cds.lib`, load the layout menu
(above), or run `bash launch.sh`.

From inside the project, use this non-generating diagnosis:

```bash
bash launch.sh --diagnose
```

It probes the selected interpreter in the isolated GUI environment first,
initializes and destroys a hidden real Tk window, and prints its private launch
log location. After selection, diagnosis also compares the original inherited
environment and that environment with only `LD_LIBRARY_PATH` removed. These
comparisons run in subshells and never change the selected GUI environment.
A normal menu click records the actual source library/cell/view. Printing a
context path alone does not prove that a GUI appeared.

Logs retain the actual interpreter, version, configuration source, failed stage,
exception, probe exit code and attempted candidate directories. They do not dump
the complete environment, license values or context contents. A menu launch
failure shows the reason and actual log path in the CIW and an error dialog.
The supervisor reports its actual exit separately from IPC status; no completion
report is treated as proof of success. Normal GUI closure is not a launch error.

### What automatic recovery does

1. Clear inherited loader, Python, Tcl/Tk and Qt overrides; apply only explicit
   project-local interpreter overrides if supplied. Probe version, tkinter/ttk
   import and Tcl initialization. A working clean interpreter gets no additional
   library or data path.
2. Only a demonstrated missing shared library or Tcl/Tk data file triggers
   discovery. Derive a bounded set of directories from the interpreter's lexical
   and resolved executable, installation and virtual-environment prefixes,
   `sys.prefix`/`base_prefix`, `_tkinter`, ELF RPATH/RUNPATH and toolkit layouts.
   Prefix `lib`, `lib64` and `lib/tcl-tk/lib` layouts are included. Original loader
   paths are lookup clues only; empty entries, `.` and relative entries are
   ignored. If those candidates have no compatible provider, query the existing
   system library cache read-only for the exact missing SONAME and validate its
   matching candidates. No whole-filesystem or shared-software-root scan occurs.
3. Inspect the required library's ELF architecture, SONAME and Tcl/Tk ABI. Add
   only a directory supplying an actual missing dependency, then reprobe; repeat
   within a fixed limit for transitive dependencies. Do not restore the complete
   Cadence/Qt loader environment, rename libraries or fabricate version links.
4. If Tcl or Tk cannot find `init.tcl` or `tk.tcl`, look for matching data near the
   selected prefixes and providers, and verify initialization with that path.
   A display/authentication failure is reported, rather than treated as a missing
   library.
5. Use the validated environment unchanged for conversion, final Tk preflight
   and the UI. There is no persistent discovery cache to carry machine paths
   across a move. Each invocation creates a private transient result and checks
   its identity before applying allowlisted environment fields.

If the selected executable cannot start, the resolver can run under another
existing Python 3.6 or later and inspect its ELF/prefix without importing Tk
there. If no such controller can execute, the original loader exception and
bootstrap failure remain visible. An explicit interpreter is never silently
replaced by another GUI interpreter.

### Configuration and explicit fallback

The optional `flux_config.sh` belongs beside `launch.sh`. Use ASCII quotes, LF
line endings, and no spaces around `=`. Select an executable file, not its bin
directory. Syntax errors, CRLF and failed assignments/exports are logged before
Python selection. For example:

```bash
export TFGEN_PYTHON='../python/bin/python3'
```

Relative values in this file are relative to the application directory. Relative
inherited values use the launch directory. Bare executable names use PATH;
absolute paths and symlink installations are supported. Directory names may
contain spaces. Inherited `TFGEN_*` fields retain precedence over the local file;
the log identifies `source=inherited`, `source=config` or `source=automatic`.

To exclude a confirmed stale terminal interpreter override once:

```bash
env -u TFGEN_PYTHON bash launch.sh --diagnose
```

This does not alter an already running Virtuoso. On versions providing
`unsetShellEnvVar`, a confirmed stale value can be cleared in that specific CIW:

```skill
unsetShellEnvVar("TFGEN_PYTHON")
```

Check `isCallable('unsetShellEnvVar)` first on an unverified Cadence version.
Reload the delivered menu file or use a new selected session afterward. Do not
stop an existing session or edit global shell startup files for this test.

Explicit interpreter dependency fields remain authoritative fallback settings:

| Optional field | GUI variable | Purpose |
| --- | --- | --- |
| `TFGEN_PYTHON_LD_LIBRARY_PATH` | `LD_LIBRARY_PATH` | Only this interpreter's required shared-library directories |
| `TFGEN_PYTHONHOME` | `PYTHONHOME` | Its matching installation prefix, if deliberately needed |
| `TFGEN_PYTHONPATH` | `PYTHONPATH` | Its separately installed compatible modules |
| `TFGEN_TCL_LIBRARY` | `TCL_LIBRARY` | Directory containing matching `init.tcl` |
| `TFGEN_TK_LIBRARY` | `TK_LIBRARY` | Directory containing matching `tk.tcl` |

Normally leave them unset. A failed explicit loader/data override is diagnosed,
not automatically replaced. Use only existing destination directories supported
by the actual exception. Loader/module lists are colon-separated; empty entries
are rejected. Automatic discovery never creates a local configuration file.

### Native child isolation and protected context

Capture the original seven loader/Python/Tcl/Tk/Qt variables before the first
cleanup, preserving unset, set-empty and set-nonempty as different states. A
second launcher retains that first snapshot. Native children first remove GUI
values, then restore the invoking editor snapshot, including explicit absence.
The current menu snapshot has priority over older process/environment data.
Neither GUI library paths nor Tcl/Tk data paths leak through an `os.environ` copy.

Context directories and files must belong to the launching user and be private;
symlink context paths are rejected. Safe early logs use mode 600 in mode 700
directories. Replays preserve old logs and report a new nonce log path. Unsafe
symlink, hardlinked, public or foreign-owned existing logs are rejected.

A matching protected `context.json` can be reused without reconverting or
overwriting it. Direct conversion retains exclusive creation. If an older JSON
cannot represent an explicitly captured unset state, it is rejected safely;
click the layout menu to create a fresh context. A missing temporary directory
also needs a fresh click.

```bash
bash launch.sh --context /tmp/your_private_context/context.json
bash cadence/launch_from_layout.sh /tmp/your_private_context/context.tsv
```

`python3 flux_doctor.py` works without a display (`--json` for a JSON report; `--display` also tests Tk photo
playback). **More > Environment check** shows the core, native, media and loaded PDK status. The checks only inspect
local capabilities.
