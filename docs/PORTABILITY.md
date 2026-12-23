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
upward for the nearest `cds.lib`. **Load library** can select another existing workspace, library and mapping file.

## Where native job folders go

Native jobs (technology probe, cell write, EMX) run in a job folder whose place depends on who runs Flux:

- **As the design user** (the normal case): `<workspace>/<app>_runtime/jobs`.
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

## Only if discovery needs help

Copy `examples/flux_config.sh` to `flux_config.sh` in the application directory and uncomment only the lines you
need. Already-set `TFGEN_*` variables in the launching environment take precedence. Relative paths in
`flux_config.sh` are relative to the application directory.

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
| `FLUX_SITE_SEARCH` | `no` switches off the search for installations and license files that are not on `PATH` or in the environment. |
| `TFGEN_JOB_ROOT` | Root automation only: parent of the per-workspace job folders (see above). |

## Destination validation

On any destination, verify the source library/PDK, draw a valid design, generate one uniquely named test cell and
inspect its saved OA verification before production use. A new PDK still needs local preview, native
write/readback and foundry DRC verification. No `.cdsinit`, shared environment script, PDK, installation, license
file or system service is changed by copying or loading this application.

## EMX process files that need an explicit choice

A process file whose folder holds a `CANDIDATE.json` with status `NOT_APPROVED_AS_DEFAULT` (naming that file) is never
selected automatically: path detection leaves *Process file* empty and says why. Choose the file explicitly (EM
settings > Files > Process file, or `TFGEN_EMX_PROCESS`) to use it.
