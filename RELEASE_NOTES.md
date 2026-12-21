# Flux Studio v1.3.3

A usability release on top of v1.3.2.

- **EMX on a single-user machine.** When everything runs as root, root now runs EMX itself, as it already ran the layout (`TFGEN_ALLOW_ROOT=0` turns this off). Multi-user setups keep the non-root design user. When root may not run EMX, or the design user cannot be confirmed, nothing runs EMX, not even path detection's license check: Flux asks you to name the design user or choose the EMX program.
- **A working EMX is picked for you.** Path detection checks the license of the `emx` it finds and falls back to another licensed version of the same installation; EMX Settings shows which binary and version are used. Process files marked as not approved for default use are only used when you choose them.
- **Clear errors.** When the design user cannot read the PDK or the workspace `cds.lib`, the message names the path and the directory that blocks it.
- **Hand-offs without geometry.** A `ds.flux_handoff.v1` package may carry only the structure, its flags, pins, library and EM frequency hint; Flux uses your own sizes for that structure, or its defaults, applies the hand-off at start, and fills the EMX frequencies from the hint. The default winding metal is the technology's top thick metal.
- **Quieter start.** PDK rule warnings are listed in the validation results instead of a modal dialog; all messages are in English.
- **External EM solver via command template.** Besides EMX, the EM solver page can run any command-line EM solver: write its command once as a template (layout, top cell, technology file, ports, frequencies, corners, temperatures) and tell Flux how its result files are named; results of every corner and temperature are imported.
- **Submit runs to a server via your own submission command.** Choose Submit to server and give your scheduler's command with `{script}`; Flux writes `run.sh`, waits for the job, and imports the result as for a local run.

See CHANGELOG.md for the full history.
