"""Stream layer map (``layer purpose gdsLayer gdsDatatype``) of the GDS export: where it comes from.

The map is what strmout uses to write the layout to GDS (``-layerMap``) and what Flux uses to give every pin its GDS
layer / datatype.  It has nothing to do with the field solver, so EMX and every other solver need the same file.  No Tk, no
Cadence; standard library plus :mod:`workspace_library` (the cds.lib reader).

Order of the sources (first hit wins, the choice and its origin are recorded):

1. an explicit field (EMX settings "Layer map (GDS stream)", ``layer_map`` of the config);
2. the environment: ``TFGEN_LAYER_MAP``, then ``TFGEN_EMX_LAYER_MAP`` (both accepted);
3. ``EMX_layer_table`` of the emxconfig.il for this technology -- used only when it names an existing file;
4. automatic detection near the technology library the workspace's cds.lib attaches (see :func:`auto_detect`).

A given file (1, 2) that does not exist is an error; a missing emxconfig entry or file is not (the next source runs).
"""
import fnmatch
import os
import shlex
from pathlib import Path

ENV_NAMES = ('TFGEN_LAYER_MAP', 'TFGEN_EMX_LAYER_MAP')
SOURCE_EXPLICIT = 'explicit field'
SOURCE_EMXCONFIG = 'emxconfig EMX_layer_table'
SOURCE_AUTO = 'auto-detected'

MIN_ROWS = 3                       # a candidate needs at least this many four-column rows
MAX_BYTES = 4 * 1024 * 1024        # larger files are not layer maps
MAX_EXAMINED = 300                 # candidate files read per search
PARENT_LEVELS = 3                  # the technology library directory and this many levels above it

# file name patterns, best first (the rank is the index); matched case-sensitively as written, then lower-cased
NAME_PATTERNS = ('*.layermap', '*.layerMap', '*stream*.map', '*.map')
# names that are clearly something else (a rule deck's map, a display file ...): skipped
EXCLUDED_WORDS = ('display', 'rcx', 'qrc', 'lvs', 'drc', 'xrc', 'pex', 'fill', 'dummy', 'density', 'antenna', 'calibre',
                  'ict', 'itf', 'techmap', 'devmap', 'model')
# directories searched below each root (flat), and one level further (<root>/*/<name>/*)
SUBDIRS = ('stream', 'streamout', 'strmout', 'layermap', 'layermaps', 'layer_map', 'map', 'maps', 'tech', 'techfile', 'cds')


def parse_rows(path):
    """{(layer, purpose): (gds_layer, gds_datatype)} of the four-column rows of ``path``, and the number of rows read.
    Comments start with ``#`` (the reader of prepare_job); two different numbers for one key are kept as the first."""
    mapping, rows = {}, 0
    with open(str(path), 'r', encoding='utf-8', errors='replace') as handle:
        for line in handle:
            try:
                tokens = shlex.split(line, comments=True)
            except ValueError:
                continue
            if len(tokens) < 4:
                continue
            try:
                value = (int(tokens[2]), int(tokens[3]))
            except ValueError:
                continue
            rows += 1
            mapping.setdefault((tokens[0], tokens[1]), value)
    return mapping, rows


def name_rank(name):
    """Index of the first NAME_PATTERNS entry the file name matches, or None."""
    for rank, pattern in enumerate(NAME_PATTERNS):
        if fnmatch.fnmatchcase(name, pattern) or fnmatch.fnmatchcase(name.lower(), pattern.lower()):
            return rank
    return None


def _excluded(path):
    name = path.name.lower()
    return any(word in name for word in EXCLUDED_WORDS)


def search_roots(technology, runtime):
    """([(label, directory)], notes): the technology library directory and its parents, from the workspace's cds.lib.
    ``notes`` says why the list is short (no cds.lib, technology library not defined)."""
    import workspace_library
    runtime = runtime or {}
    notes = []
    cds_lib = runtime.get('cds_lib') or (str(Path(runtime['workspace']) / 'cds.lib') if runtime.get('workspace') else None)
    roots = []
    if not cds_lib or not Path(cds_lib).is_file():
        notes.append('no cds.lib found ({}): the technology library cannot be located'.format(cds_lib or 'none given'))
    else:
        try:
            libraries, _ = workspace_library.parse_cds_lib(cds_lib)
        except ValueError as exc:
            libraries = {}
            notes.append('cds.lib {} could not be read: {}'.format(cds_lib, exc))
        path = libraries.get(technology)
        if path is None:
            notes.append('technology library {} is not defined in {}'.format(technology, cds_lib))
        else:
            current = Path(path)
            for level in range(PARENT_LEVELS + 1):
                if current.is_dir():
                    roots.append(('technology library' if level == 0 else 'technology library +{} up'.format(level), current))
                if current.parent == current:
                    break
                current = current.parent
            if not roots:
                notes.append('technology library {} -> {} is not a directory'.format(technology, path))
    workspace = runtime.get('workspace')
    if workspace and Path(workspace).is_dir():
        roots.append(('workspace', Path(workspace)))
    return roots, notes


def _scan_patterns(root):
    """Directories (flat listing) and a description to search below one root."""
    found = [(root, str(root) + '/' + '|'.join(NAME_PATTERNS))]
    for sub in SUBDIRS:
        found.append((root / sub, '{}/{}/*'.format(root, sub)))
    try:
        children = sorted(p for p in root.iterdir() if p.is_dir() and not p.is_symlink())
    except OSError:
        children = []
    for child in children[:200]:
        for sub in ('stream', 'streamout', 'strmout'):
            found.append((child / sub, '{}/*/{}/*'.format(root, sub)))
        try:
            for item in sorted(child.iterdir()):
                if item.is_dir() and item.name.lower().startswith('layermap'):
                    found.append((item, '{}/*/layermap*/*'.format(root)))
        except OSError:
            pass
    return found


def auto_detect(technology, runtime, required=None):
    """Look for a stream layer map near the technology library.  Returns dict(candidates, searched, notes):

    * ``candidates``: every file that passed the content check, best first -- dict(path, rows, rank, root, distance,
      coverage, missing); ``rank`` is the NAME_PATTERNS index, ``distance`` the root's level (0 = the technology
      library itself), ``coverage`` how many of the ``required`` (layer, purpose) keys it maps;
    * ``searched``: the locations looked at, as text;
    * ``notes``: why a search was not possible or what was skipped.

    Content check: at least MIN_ROWS rows of ``layer purpose gdsLayer gdsDatatype``.  Sorting: LPP coverage (more
    first), name rank, root distance, path."""
    roots, notes = search_roots(technology, runtime)
    searched, seen, candidates, examined = [], set(), [], 0
    required = list(required or [])
    for distance, (label, root) in enumerate(roots):
        for directory, description in _scan_patterns(root):
            searched.append('{} [{}]'.format(description, label))
            if not directory.is_dir():
                continue
            try:
                names = sorted(os.listdir(str(directory)))
            except OSError:
                continue
            for name in names:
                path = directory / name
                rank = name_rank(name)
                if rank is None or _excluded(path) or not path.is_file():
                    continue
                key = str(path.resolve())
                if key in seen:
                    continue
                seen.add(key)
                if examined >= MAX_EXAMINED:
                    notes.append('stopped after examining {} candidate files'.format(MAX_EXAMINED))
                    break
                examined += 1
                try:
                    if path.stat().st_size > MAX_BYTES:
                        continue
                    mapping, rows = parse_rows(path)
                except OSError:
                    continue
                if rows < MIN_ROWS:
                    continue
                missing = [k for k in required if tuple(k) not in mapping]
                candidates.append(dict(path=key, rows=rows, rank=rank, root=label, distance=distance,
                                       coverage=len(required) - len(missing), missing=['/'.join(k) for k in missing]))
    candidates.sort(key=lambda c: (-c['coverage'], c['rank'], c['distance'], c['path']))
    return dict(candidates=candidates, searched=list(dict.fromkeys(searched)), notes=notes)


def describe_search(result):
    """Plain text of an auto_detect result for an error message or a log."""
    lines = ['searched {} location(s):'.format(len(result['searched']))]
    lines += ['  ' + s for s in result['searched'][:40]]
    if len(result['searched']) > 40:
        lines.append('  ... ({} more)'.format(len(result['searched']) - 40))
    lines += ['note: ' + n for n in result['notes']]
    return '\n'.join(lines)


def not_found_message(technology, searched_text, given=()):
    """The error of "no layer map anywhere": what was tried and how to fix it."""
    return ('No stream layer map (layer purpose gdsLayer gdsDatatype) was found for technology {tech}. Tried: explicit '
            'field / {env} (not set), EMX_layer_table of emxconfig.il (no usable entry), automatic detection near the '
            'technology library ({searched}). Choose the file in EMX settings > "Layer map (GDS stream)" (Browse), or set '
            'TFGEN_LAYER_MAP.{given}').format(tech=technology, env=' / '.join(ENV_NAMES),
                                              searched=searched_text.replace('\n', '; '), given=(' ' + ' '.join(given)) if given else '')


def choose_for_lpps(config, required):
    """The map to use once the pin LPPs ``required`` are known.  An auto-detected map is re-chosen among the recorded
    candidates by how many of ``required`` they map (more first, then the usual name / distance order); any other
    source keeps its file.  Returns (path, candidates) with ``coverage`` / ``missing`` filled in for every candidate."""
    path = config.get('layer_map')
    candidates = [dict(c) for c in (config.get('layer_map_candidates') or [])]
    if config.get('layer_map_source') != SOURCE_AUTO or not required:
        return path, candidates
    for item in candidates:
        try:
            mapping, _ = parse_rows(item['path'])
        except OSError:
            mapping = {}
        missing = [k for k in required if tuple(k) not in mapping]
        item['coverage'], item['missing'] = len(required) - len(missing), ['/'.join(k) for k in missing]
    candidates.sort(key=lambda c: (-c['coverage'], c['rank'], c['distance'], c['path']))
    return (candidates[0]['path'] if candidates else path), candidates
