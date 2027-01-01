# Flux Studio v1.5.1

A small update of v1.5.0. We recommend it to everyone who installs structure packs.

- **Security:** a structure pack zip with irregular file names is refused, and every file is checked to land inside the folder of its pack. Earlier versions accepted such names; in our tests their files stayed inside the pack folder. We recommend updating.
- **Frequency lists.** A list that ends below the highest harmonic of the band now stops a flow before anything is drawn. The message names the frequency that is needed, where the list ends and what to change.
- **Example technology.** The fictional demo stack has other width and spacing rules.
- **Tests.** `scripts/run_tests.py` runs every test module in a process of its own.

Interface files, run folders and structure packs made for v1.5.0 keep working; the packs need no new version.

New in v1.5: the Passive_TOP page, charts with a history, folded crossovers and structure packs with one command. See [CHANGELOG.md](CHANGELOG.md) for the full list.
