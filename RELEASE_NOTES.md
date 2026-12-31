# Flux Studio v1.5.0

From a single coil to the assembled passives of a circuit, with less waiting and clearer answers.

- **Passive_TOP page.** Open an interface file or a run profile, see the assembled magnetics with their pins, then check, draw or simulate them as one cell. Select a result of a sweep or optimization (in the table or on the Pareto front) and press **Use in Passive_TOP**: Flux lists the sizes that change before it takes the coil, and **Undo** goes back.
- **New charts and a history.** Charts are tiles on a page; with frequency on the axis every result is a curve. Every single run, sweep and optimization stays in **History**, with its table, charts and ranges. The table shows the self-resonance frequency.
- **More designs can be drawn.** Crossovers fold around the coil where there was no room, underpass and TAP metals follow what fits, and shield and ground ring follow the coil size by themselves.
- **Every pin is a port.** A layout with six pins gives an `.s6p`, ground pins included; L, Q and k stay the same. Several contacts on one leg work.
- **Problems show before the long part.** The EMX process file is found automatically, Spectre is tried before a solve, existing cells are reported before a run. A failed run says why; a wait for a lock or queue says for what and how long.
- **One solver in the settings.** EM settings is about EMX. A solver row appears only when you have configured another one.
- **Structure packs with one command.** `flux_cli.py packs install ZIP --trust-code`, `remove`, `verify`, or **More > Packs…**; **Export…** collects the files for the next tool.

Good to know when updating from v1.4:

- Run folders are now in `<workspace>/flux_runtime`; older ones stay where they are and open with **Open earlier results…**.
- Inductance goals are typed in pH on the page; files keep nH.
- S-parameter files of layouts with ground pins have more ports than before.
- Structure packs need the versions made for this release.

See CHANGELOG.md for the full list.
