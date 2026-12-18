"""Workspace-library binding helpers (no Tk, no Cadence): read a cds.lib, pick a library, describe its technology.

The GUI binds one existing design library of a workspace (``cds.lib``) at the start; every generated cell is written
into it, so it shows in Virtuoso's Library Manager.  The technology read itself stays ``backend.register_library``
(native); this module only reads the mapping text and resolves what the user or the environment named.

``parse_cds_lib`` rules: DEFINE / UNDEFINE are applied in order (a later DEFINE wins); SOFTDEFINE adds a library only
when its directory exists; names and paths may be quoted; ``$VAR`` / ``~`` are expanded; ``#`` and ``--`` start a
comment only as a word of their own (so ``./#models`` and ``--lib`` stay arguments) and never inside quotes;
INCLUDE / SOFTINCLUDE are followed (cycles end); a relative path is relative to the directory of the real file holding
the line (a symlinked cds.lib uses its target's directory).
"""
import os
import shlex
from pathlib import Path

ENV_LIBRARY = 'TFGEN_LIBRARY'
ENV_WORKSPACE = 'TFGEN_WORKSPACE'
ENV_CDS_LIB = 'TFGEN_CDS_LIB'

_KNOWN = ('DEFINE', 'SOFTDEFINE', 'UNDEFINE', 'INCLUDE', 'SOFTINCLUDE', 'ASSIGN')


class LibraryNotFound(ValueError):
    """The named library is not defined in the mapping; ``available`` lists those that are."""

    def __init__(self, message, available=()):
        ValueError.__init__(self, message)
        self.available = list(available)


def strip_cds_comment(line):
    """``line`` without its comment: a ``#`` or ``--`` that starts the line, or stands alone as a word outside quotes."""
    quote = None
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = None
        elif ch in '"\'':
            quote = ch
        elif ch == '#' or line.startswith('--', i):
            n = 1 if ch == '#' else 2
            if i == 0 or (line[i - 1].isspace() and (len(line) == i + n or line[i + n].isspace())):
                return line[:i]
    return line


def _path(text, base):
    p = Path(os.path.expanduser(os.path.expandvars(text)))
    return p if p.is_absolute() else Path(base) / p


def parse_cds_lib(cds_lib):
    """(libraries, warnings): ``libraries`` is {name: Path} in definition order, ``warnings`` lists skipped lines.
    A missing top file is a ValueError, so is a missing INCLUDE target (a missing SOFTINCLUDE is skipped)."""
    libraries, warnings = {}, []
    _read(Path(cds_lib), libraries, warnings, [], True)
    return libraries, warnings


def _read(path, libraries, warnings, chain, required):
    real = os.path.realpath(str(path))
    if real in chain:
        return
    if not os.path.isfile(real):
        if required:
            raise ValueError('cds.lib {} does not exist.'.format(path))
        warnings.append('{}: skipped, included file does not exist'.format(path))
        return
    base = os.path.dirname(real)
    try:
        with open(real, errors='replace') as handle:
            lines = handle.read().splitlines()
    except OSError as exc:
        if required:
            raise ValueError('cds.lib {} cannot be read ({}).'.format(path, exc.strerror or exc))
        # an included mapping of someone else's that this user cannot read: its libraries are just not offered
        warnings.append('{}: skipped, cannot be read ({})'.format(path, exc.strerror or exc))
        return
    for number, raw in enumerate(lines, 1):
        text = strip_cds_comment(raw).strip()
        if not text:
            continue
        try:
            fields = shlex.split(text, comments=False, posix=True)
        except ValueError as exc:
            warnings.append('{}:{}: skipped, cannot parse ({})'.format(path, number, exc))
            continue
        word = fields[0].upper()
        if word not in _KNOWN:
            warnings.append('{}:{}: skipped, unknown statement {!r}'.format(path, number, fields[0]))
        elif word == 'ASSIGN':
            continue
        elif len(fields) < (3 if word in ('DEFINE', 'SOFTDEFINE') else 2):
            warnings.append('{}:{}: skipped, incomplete {}'.format(path, number, word))
        elif word == 'DEFINE':
            libraries[fields[1]] = _path(fields[2], base)
        elif word == 'SOFTDEFINE':
            target = _path(fields[2], base)
            if _is_dir(target):
                libraries[fields[1]] = target
        elif word == 'UNDEFINE':
            libraries.pop(fields[1], None)
        else:
            target = _path(fields[1], base)
            if word == 'INCLUDE' and not _is_file(target):
                warnings.append('{}:{}: INCLUDE file {} does not exist or cannot be read; skipped'.format(path, number, target))
                continue
            _read(target, libraries, warnings, chain + [real], False)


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


def library_choices(cds_lib):
    """The libraries of a cds.lib as [{name, path, exists}], and the parse warnings."""
    libraries, warnings = parse_cds_lib(cds_lib)
    return [dict(name=name, path=str(path), exists=_is_dir(path)) for name, path in libraries.items()], warnings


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
