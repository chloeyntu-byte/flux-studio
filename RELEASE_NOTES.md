# Flux Studio v1.4.0

A new interface, and less to configure.

- **Two pages instead of three.** Draw on **Layout**, simulate on **EM simulation**. The preview follows while you type, and only what you need is on the screen.
- **Single run, Sweep, Optimize.** Three separate modes, each with its own settings and a sentence saying what it does. The start button shows how many simulations a sweep takes.
- **EM settings in a window.** Frequencies, accuracy, files, parallel jobs and the solver choice open from one button and apply to all three modes; the current values are summed up beside it.
- **Finds your tools.** Flux looks for the installed Virtuoso, Spectre and EMX, the license file, the process file and its layer map by itself; `flux_config.sh` is only needed when something is not found. `python3 flux_doctor.py` shows what was found.
- **Works without Cadence.** Open a technology file (or the fictional example), draw, and save the geometry.
- **Logs in one place.** One run log per results folder; right-click a result for its solver log.

Design files, structure packs, presets, earlier results and the command line of v1.3 keep working.

See CHANGELOG.md for the full history.
