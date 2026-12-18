# Flux Studio v1.3.2

A small usability release on top of v1.3.1.

- **Workspace found by itself.** Load library looks for `cds.lib`, `cds.lib.<x>` or `cds_<x>.lib` in the folder holding the Flux folder, in the Flux folder and in the current directory, and loads it; you pick the file only when none is found. The file dialog and a folder pick accept the same names.
- **No blocking on other people's files.** An INCLUDEd mapping that is missing or that you may not read (for example a colleague's) is skipped with a note; only the library you choose has to be readable.

See CHANGELOG.md for the full history.
