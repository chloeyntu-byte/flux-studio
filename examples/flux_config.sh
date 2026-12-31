# Optional local fallback. Automatic discovery is the default.
# Copy this file to flux_config.sh only if discovery needs help, then uncomment
# the relevant lines and use existing destination paths. Do not edit system files.
# TFGEN_* variables already set in the launching environment take precedence.
# Relative path values in this file are relative to the project directory.
# Relative path values inherited from your terminal are relative to its launch
# directory. Bare Python/Virtuoso command names are looked up in PATH.
# No path is evaluated as code by normalization. Use $HOME for a home path.

# export TFGEN_PYTHON='./.venv/bin/python'  # Or an existing absolute interpreter.
# export TFGEN_VIRTUOSO='virtuoso'         # Or an existing executable path.
# export TFGEN_CADENCE_ENV='../cadence_environment.sh'
# export TFGEN_WORKSPACE='..'
# export TFGEN_CDS_LIB='../cds.lib'
# export TFGEN_LIBRARY='MyDesignLib'     # Bind this library of the workspace cds.lib at start (no dialog).
# export TFGEN_DESIGN_ROOT='../designs'    # Optional additional restriction.
# export TFGEN_RUN_USER='desktop_user'  # Root launch fallback only.
# export TFGEN_ALLOW_ROOT=0              # Refuse EMX as root when the design user is root (default: allowed).
# export TFGEN_EMX_LICENSE_PROBE=0       # Skip the license self-check of the detected emx.

# EMX is optional for layout generation. Existing native PATH/setup hints and a
# unique EMX installation adjacent to the detected Cadence installation are
# discovered automatically. Use only the needed overrides when ambiguous or
# installed elsewhere; no tool, PDK or global shell configuration is modified.
# export TFGEN_EMX='emx'  # Or the actual executable path.
# export TFGEN_EMX_CONFIG='../local_emx/emxconfig.il'
# export TFGEN_EMX_PROCESS='../local_emx/matching_process.proc'  # Instead of the file found automatically.
# export TFGEN_LAYER_MAP='../local_emx/matching_layer_map'   # stream layer map for every solver; blank = auto-detect
# export TFGEN_EMX_LAYER_MAP='../local_emx/matching_layer_map'   # older name, still accepted
# export TFGEN_STRMOUT='strmout'

# Automatic dependency discovery normally makes these fields unnecessary.
# Explicit confirmed custom-Python dependencies remain authoritative overrides.
# Keep Cadence libraries out of Tk.
# The probe and actual GUI use these same optional interpreter-specific values.
# See docs/PORTABILITY.md for startup diagnostics and the meaning of these fields.
# export TFGEN_PYTHON_LD_LIBRARY_PATH='../python/lib'
# export TFGEN_PYTHONHOME='../python'
# export TFGEN_PYTHONPATH='../compatible_python_modules'
# export TFGEN_TCL_LIBRARY='../matching_tcl_data'
# export TFGEN_TK_LIBRARY='../matching_tk_data'

# Optional SNPFit Studio location. By default Flux uses its bundled SNPFit launcher.
# export TFGEN_SNPFIT_ROOT="../snpfit_studio"

# Optional 3D preview (Layout 3D Viewer).  Leave empty to keep the 2D preview only.
# FLUX_VL3D_ROOT: a Layout 3D Viewer checkout; FLUX_VL3D_PYTHONPATH: optional folder
# holding PyOpenGL 3.1.7 and pyopengltk 0.0.4 for the Python that runs Flux.
export FLUX_VL3D_ROOT="${FLUX_VL3D_ROOT:-}"
export FLUX_VL3D_PYTHONPATH="${FLUX_VL3D_PYTHONPATH:-}"

# Optional parametric-model fitter (a separate tool) used by "Fit parametric model" on the
# EM simulation page (More); started as: $FMP_APP <campaign_dir> --from-flux [--process ...].
# Default: fmp-app on PATH. The button is disabled
# when the path is missing or not executable.
# export FMP_APP="/path/to/fmp-app"

# Optional model fitter checkout for quick models and tuning (also FMP_ROOT); relative to the project directory.
# export FLUX_FMP_ROOT="../fmp"

# Optional external EM solver and server submission (EM settings offers the solver once its
# command is set here; Jobs = Submit to server).  Flux ships no values here; fill in your own.  See docs/FLUX_API.md, section 13.
# FLUX_EXTERNAL_SOLVER: the solver executable ({exe}); else a name or path written in the command template.
# export FLUX_EXTERNAL_SOLVER="/path/to/your_em_solver"
# The command template; placeholders such as {exe} {gds} {top} {tech} {ports} {include} {freqs} {corners}
# {temperatures} {name} {outdir} are filled by Flux (list placeholders use the item formats of the page).
# export FLUX_EXTERNAL_SOLVER_COMMAND='{exe} --layout={gds} --cell={top} --tech={tech} {ports} {include} --sweep={fstart}:{fstep}:{fstop} {corners} {temperatures} --output={name}'
# Result file name pattern: {name} {corner} {temperature} {n} {nports}, * for any text.
# export FLUX_EXTERNAL_SOLVER_RESULT='{name}_{corner}_{temperature}_{n}.s{nports}p'
# export FLUX_EXTERNAL_SOLVER_LABEL='External solver'
# export FLUX_EXTERNAL_SOLVER_TECH="/path/to/technology_file"
# export FLUX_EXTERNAL_SOLVER_KEY=''
# The submission command of your scheduler; it must wait until the job has finished.  {script} is the
# run.sh Flux writes in the job directory; {account} {queue} {cpu} {mem} {log} are optional.
# export FLUX_SUBMIT_COMMAND='your_submit_tool --account {account} --queue {queue} --cpus {cpu} --mem {mem} --wait {script}'
# export FLUX_SUBMIT_ACCOUNT=''
# export FLUX_SUBMIT_QUEUE=''
# export FLUX_SUBMIT_CPU=''
# export FLUX_SUBMIT_MEM=''
