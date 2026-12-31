"""Workspace-library binding helpers (no Tk, no Cadence): read a cds.lib, pick a library, describe its technology.

The GUI binds one existing design library of a workspace (``cds.lib``) at the start; every generated cell is written
into it, so it shows in Virtuoso's Library Manager.  The technology read itself stays ``backend.register_library``
(native); this module only reads the mapping text and resolves what the user or the environment named.

``parse_cds_lib`` is ``edautil.cdslib.read`` with its default (Virtuoso IC 6.1.8) semantics:
a later DEFINE wins (also across INCLUDE); SOFTDEFINE adds a library only when its directory exists; ``$VAR`` / ``~``
are expanded; double quotes group, single quotes are ordinary characters; a word that starts with ``#`` after a
complete statement or with ``--`` anywhere is a comment, ``#`` / ``--`` inside a word is text; INCLUDE / SOFTINCLUDE are
followed (a missing INCLUDE only warns, cycles end); a relative path is relative to the directory of the cds.lib as
named, i.e. of the link for a symlinked file (not of its target), and to the directory of an included file for its
own lines.
"""
import os
from pathlib import Path

from _vendor.vco_shared import edautil

ENV_LIBRARY = 'TFGEN_LIBRARY'
ENV_WORKSPACE = 'TFGEN_WORKSPACE'
ENV_CDS_LIB = 'TFGEN_CDS_LIB'


class LibraryNotFound(ValueError):
    """The named library is not defined in the mapping; ``available`` lists those that are."""

    def __init__(self, message, available=()):
        ValueError.__init__(self, message)
        self.available = list(available)


def parse_cds_lib(cds_lib):
    """(libraries, warnings): ``libraries`` is {name: Path} in definition order, ``warnings`` lists what Virtuoso warns
    about or the reader skipped.  A missing or unreadable top file is a ValueError.  An INCLUDE / SOFTINCLUDE target
    that is missing or exists but cannot be read (a PDK mapping of someone else's) only warns and is skipped
    (``strict_include`` False), so it never blocks choosing a library."""
    try:
        doc = edautil.cdslib.read(str(cds_lib), strict_include=False)
    except OSError as exc:                   # CdsLibError (missing / unreadable top file) is itself a ValueError
        raise ValueError('cds.lib {} cannot be read ({}).'.format(cds_lib, exc.strerror or exc))
    return {name: Path(path) for name, path in doc['libs'].items()}, list(doc['warnings'])


def _is_file(path):
    try:
        return Path(path).is_file()
    except OSError:
        return False


def _is_dir(path):
    try:
        return Path(path).is_dir()
    except OSError:
        return False


def is_mapping_name(name):
    """A library mapping file name: ``cds.lib``, ``cds.lib.<x>`` or ``cds_<x>.lib`` (backup copies excluded)."""
    low = name.lower()
    if any(mark in low for mark in ('.bak', '~', '.orig', '.old', '.swp')):
        return False
    return low == 'cds.lib' or low.startswith('cds.lib.') or (low.startswith('cds_') and low.endswith('.lib'))


def mapping_files(folder):
    """The library mapping files of a folder, ``cds.lib`` first, then ``cds.lib.<x>``, then ``cds_<x>.lib``."""
    try:
        names = [entry.name for entry in os.scandir(str(folder)) if entry.is_file() and is_mapping_name(entry.name)]
    except OSError:
        return []

    def rank(name):
        low = name.lower()
        return (0 if low == 'cds.lib' else 1 if low.startswith('cds.lib.') else 2, low)
    return [Path(folder) / name for name in sorted(names, key=rank)]


def discover_mapping(folders):
    """The first library mapping file found in ``folders`` (in order), or None: the folder holding the Flux folder,
    the Flux folder itself, the current directory."""
    seen = set()
    for folder in folders:
        try:
            key = os.path.realpath(str(folder))
        except OSError:
            continue
        if key in seen:
            continue
        seen.add(key)
        found = mapping_files(folder)
        if found:
            return found[0]
    return None


def default_search_folders(root):
    """Where Flux looks for the workspace mapping by itself: the folder holding the Flux folder, the Flux folder,
    the current directory."""
    root = Path(root).resolve()
    return [root.parent, root, Path.cwd()]


def resolve_selection(selection):
    """(workspace, cds_lib) for a path the user picked: a library mapping file (cds.lib, cds.lib.<x>, cds_<x>.lib), or a
    folder holding one (looked up in the folder itself, then in its parents, nearest first).  The workspace is the
    folder of that file."""
    path = Path(os.path.expanduser(str(selection).strip()))
    if not str(selection).strip():
        raise ValueError('Nothing selected.')
    if path.is_dir():
        for folder in (path,) + tuple(path.resolve().parents):
            found = mapping_files(folder)
            if found:
                return folder, found[0]
        raise ValueError('No cds.lib (or cds.lib.<x> / cds_<x>.lib) found in {} or above it.'.format(path))
    if path.is_file():
        return path.parent, path
    raise ValueError('{} does not exist.'.format(path))


def folder_access(paths, limit=3.0):
    """{path: (exists, readable, writable)} for this user.  A folder that does not answer within ``limit`` seconds in all
    (a dead network mount) counts as missing, so that one bad library never holds up the others."""
    import threading
    import time
    found = {}

    def look(path):
        exists = _is_dir(path)
        found[path] = (exists, exists and os.access(path, os.R_OK | os.X_OK), exists and os.access(path, os.W_OK | os.X_OK))
    threads = [threading.Thread(target=look, args=(path,), daemon=True) for path in dict.fromkeys(str(p) for p in paths)]
    for thread in threads:
        thread.start()
    end = time.monotonic() + limit
    for thread in threads:
        thread.join(max(0.0, end - time.monotonic()))
    return {str(path): found.get(str(path), (False, False, False)) for path in paths}


def library_choices(cds_lib):
    """The libraries of a cds.lib as [{name, path, exists, readable, writable}], those this user can write to first, and
    the parse warnings.  No library is opened: a missing, locked or foreign one costs nothing."""
    libraries, warnings = parse_cds_lib(cds_lib)
    access = folder_access(libraries.values())
    rows = [dict(zip(('exists', 'readable', 'writable'), access[str(path)]), name=name, path=str(path))
            for name, path in libraries.items()]
    return sorted(rows, key=lambda row: (not (row['readable'] and row['writable']), not row['readable'])), warnings


def start_library(cds_lib, choices, recent=()):
    """The library to load at the start without asking: the one last used from this cds.lib (``recent``:
    site_detect.recent), else the only one this user can write to, else None."""
    usable = [row['name'] for row in choices if row['readable'] and row['writable']]
    real = os.path.realpath(str(cds_lib))
    for row in recent:
        if os.path.realpath(row['cds_lib']) == real and row['library'] in usable:
            return row['library']
    return usable[0] if len(usable) == 1 else None


def describe_library(entry):
    """One line for a loaded library entry (``backend.register_library``): its technology and its metal groups.
    The metals are the identified stack bottom -> top, grouped by name prefix (M1-M9 / AP); the defaults follow."""
    if not isinstance(entry, dict) or not entry.get('available', True) and not entry.get('layers'):
        return 'No technology identified.'
    tech = entry.get('technology') or 'unavailable'
    if isinstance(tech, dict):
        tech = tech.get('name', tech.get('library', 'attached technology'))
    return 'Technology {}  ·  metals {}'.format(tech, metal_groups(entry.get('layers') or []))


def metal_groups(layers):
    """'M1-M9 (9), AP (1)': the layers by order, runs of one prefix followed by consecutive numbers kept together."""
    import re
    names = [layer['name'] for layer in sorted(layers, key=lambda item: item.get('order', 0))
             if isinstance(layer.get('name'), str) and layer['name']]
    if not names:
        return 'none'
    groups = []
    for name in names:
        match = re.fullmatch(r'([A-Za-z_]*?)(\d+)', name)
        if match and groups and groups[-1]['prefix'] == match.group(1) and groups[-1]['last'] is not None \
                and int(match.group(2)) == groups[-1]['last'] + 1:
            groups[-1]['names'].append(name)
            groups[-1]['last'] = int(match.group(2))
        else:
            groups.append(dict(prefix=match.group(1) if match else None, names=[name],
                               last=int(match.group(2)) if match else None))
    return ', '.join('{}-{} ({})'.format(g['names'][0], g['names'][-1], len(g['names'])) if len(g['names']) > 1
                     else g['names'][0] for g in groups)


def environment_binding(environ=None, default_workspace=None):
    """The library the environment asks for, or None: {library, workspace, cds_lib, libraries} (``TFGEN_LIBRARY``
    with ``TFGEN_CDS_LIB`` / ``TFGEN_WORKSPACE``, else ``default_workspace``'s cds.lib).  ValueError when the
    mapping cannot be read; ``LibraryNotFound`` (with the libraries that exist) when the name is not defined."""
    environ = os.environ if environ is None else environ
    name = (environ.get(ENV_LIBRARY) or '').strip()
    if not name:
        return None
    mapping_value = (environ.get(ENV_CDS_LIB) or '').strip()
    workspace_value = (environ.get(ENV_WORKSPACE) or '').strip() or (str(default_workspace) if default_workspace else '')
    if mapping_value:
        mapping = Path(os.path.expanduser(mapping_value))
        if not mapping.is_absolute():
            mapping = Path(os.path.expanduser(workspace_value or '.')) / mapping
        workspace = Path(os.path.expanduser(workspace_value)) if workspace_value else mapping.parent
    elif workspace_value:
        workspace, mapping = resolve_selection(workspace_value)
    else:
        raise ValueError('{} is set to {} but no workspace or cds.lib is known: set {} or {}.'.format(
            ENV_LIBRARY, name, ENV_WORKSPACE, ENV_CDS_LIB))
    libraries, _ = parse_cds_lib(mapping)
    if name not in libraries:
        raise LibraryNotFound('{}={} is not defined in {}. Defined: {}.'.format(
            ENV_LIBRARY, name, mapping, ', '.join(libraries) or 'none'), list(libraries))
    return dict(library=name, workspace=str(workspace.resolve()), cds_lib=str(mapping.resolve()),
                libraries=list(libraries))


def conflict_warnings(given_layers, applied_layers, roles, technology=None, library=None):
    """Import warnings for metals a DS hand-off gave that the bound workspace library's technology replaced:
    [{code: 'layer_conflict_workspace_tech', role, given, used, library, technology, message}], by role."""
    out = []
    for role in sorted(given_layers or {}):
        if role not in roles:
            continue
        given, used = given_layers[role], (applied_layers or {}).get(role)
        if used != given:
            out.append(dict(
                code='layer_conflict_workspace_tech', role=role, given=given, used=used, library=library,
                technology=technology,
                message='Layer role {}: the hand-off gave {} but workspace library {} (technology {}) '
                        'fixes the metals; {} is used instead.'.format(role, given, library or '?', technology or '?', used)))
    return out
