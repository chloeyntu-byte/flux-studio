"""The EMX process file of a technology: which one a run uses, and how it was found.

One fixed order, the same for the window, the command line and every run:

a. the user's own: ``process_file`` of the EMX settings, else ``TFGEN_EMX_PROCESS``.  It always wins; one that does not
   exist is an error, never a reason to search.
b. the entry of the attached technology in ``EMX_process_path`` / ``EMX_process_name`` of the ``emxconfig.il`` in use,
   when that file exists.
c. the folders that flux_site.json lists for the technology (``emx_process_folders``: ``{technology: [folder, ...]}``),
   in their order: the first folder with a ``.proc`` file.  Of several files there, the one that ``approved_default``
   of the folder's STATUS.json names if it exists, else the first by name.

The technology must match exactly; a file of another technology is never used.  What a CANDIDATE.json beside the file
says about its approval is recorded with the result (``status``, ``note``) and decides nothing.
"""
import json
import logging
import os
from pathlib import Path

from _vendor.vco_shared import edautil
import em_solver

LOG = logging.getLogger('flux.emx')
SCHEMA = 'flux.emx.process.v1'
SITE_KEY = 'emx_process_folders'
ENVIRONMENT = 'TFGEN_EMX_PROCESS'


class ProcessNotFound(ValueError):
    """No process file for the technology; ``searched`` lists every place looked at."""

    def __init__(self, message, searched=()):
        super().__init__(message)
        self.searched = list(searched)


class ProcessMissing(ValueError):
    """The file the user named does not exist or cannot be read."""


def candidate_status(process):
    """(status, warning) of the CANDIDATE.json beside a process file that names it (or names no file), else
    (None, None)."""
    data = _json(Path(process).parent / 'CANDIDATE.json')
    named = data.get('candidate')
    if named and Path(str(named)).name != Path(process).name:
        return None, None
    return tuple(str(data[key]) if data.get(key) else None for key in ('status', 'warning'))


def _json(path):
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _existing(value, base=None):
    path = Path(value).expanduser()
    path = (path if path.is_absolute() else Path(base or os.getcwd()) / path).resolve()
    return path, path.is_file() and os.access(str(path), os.R_OK)


def site_folders(technology, values=None):
    """The folders flux_site.json lists for this technology library, in order."""
    table = (em_solver.site_values() if values is None else values).get(SITE_KEY) or {}
    if not isinstance(table, dict):
        LOG.warning('%s of %s ignored: it must be {technology: [folder, ...]}.', SITE_KEY, em_solver.SITE_FILE)
        return []
    folders = table.get(technology) or []
    return [str(item) for item in ([folders] if isinstance(folders, str) else folders) if item]


def _folder_files(folder):
    """[(path, why)] of a folder's process files, the one to use first."""
    try:
        files = sorted(p for p in Path(folder).iterdir() if p.suffix == '.proc' and _existing(str(p))[1])
    except OSError:
        return []
    approved = _json(Path(folder) / 'STATUS.json').get('approved_default')
    first = [p for p in files if approved and p.name == Path(str(approved)).name]
    note = ', approved_default of its STATUS.json' if first else ', first of {} by name'.format(len(files)) if len(files) > 1 else ''
    return [(p, note if i == 0 else '') for i, p in enumerate(first + [p for p in files if p not in first])]


def automatic(technology, association=None, site=None):
    """(found, searched): ``found`` = [(path, found_by, process_source)], the one to use first; ``searched``: a line per
    place.  ``association``: dict(config, base, folder, name, problem) of the emxconfig.il in use, or dict(looked) with
    the places where none was."""
    found, searched = [], []
    seen = set()

    def add(path, found_by, kind):
        if str(path) not in seen:
            seen.add(str(path))
            found.append((str(path), found_by, kind))
    association = association or {}
    config = association.get('config')
    if not config:
        looked = [str(p) for p in association.get('looked') or []]
        searched.append('emxconfig.il: none found' + (' ({})'.format(', '.join(looked)) if looked else ''))
    elif association.get('problem') or not (association.get('folder') and association.get('name')):
        searched.append('{}: {}'.format(config, association.get('problem') or 'no process entry for ' + technology))
    else:
        path, there = _existing(str(Path(association['folder']) / association['name']), association.get('base'))
        searched.append('{}: entry {} -> {}{}'.format(config, technology, path, '' if there else ' (does not exist)'))
        if there:
            add(path, 'emxconfig.il entry {} ({})'.format(technology, config), 'exact attached-technology association')
    folders = site_folders(technology) if site is None else site
    if not folders:
        searched.append('{} ({}): no folder listed for {}'.format(em_solver.SITE_FILE.name, SITE_KEY, technology))
    for folder in folders:
        files = _folder_files(folder)
        searched.append('site folder {}: {}'.format(folder, ', '.join(p.name for p, _ in files) if files else 'no .proc file'))
        for path, note in files:
            add(path.resolve(), 'site folder {}{}'.format(folder, note), 'site configuration folder')
    return found, searched


def find(technology, chosen=None, chosen_by=None, base=None, association=None, site=None, shown=None):
    """dict(record, process_source, searched).  ``chosen``: the file the user named (``chosen_by``: where).  ``shown``:
    the record of a file found automatically before and shown to the user; the run keeps it while it exists.  Raises
    ProcessMissing for a named file that is not there, ProcessNotFound when nothing is found."""
    found, searched = automatic(technology, association, site)
    if shown and _existing(shown['path'])[1]:
        same = [row for row in found if row[0] == shown['path']]
        kept = same[0] if same else (shown['path'], shown.get('found_by') or 'found before', 'found automatically')
        found = [kept] + [row for row in found if row[0] != shown['path']]
    if chosen:
        path, there = _existing(chosen, base)
        if not there:
            raise ProcessMissing('EMX process file is unavailable: {} ({}).  Clear it to have the file found '
                                 'automatically.'.format(path, chosen_by or 'given'))
        first = (str(path), chosen_by or 'given', 'explicit project override')
    elif found:
        first = found[0]
    else:
        raise ProcessNotFound('No EMX process file for the attached technology {}. Looked at: {}. Choose the file in EM '
                              'settings (Process file) or set {}; a file of another technology is never used.'.format(
                                  technology, '; '.join(searched), ENVIRONMENT), searched)
    rest = [dict(path=path, found_by=by) for path, by, _ in found if path != first[0]]
    return dict(record=record(first[0], 'user' if chosen else 'auto', first[1], rest), process_source=first[2], searched=searched)


def record(path, source, found_by, candidates=()):
    """The ``process`` section of job.json, flow.json and the EM record."""
    status, note = candidate_status(path)
    return dict(path=str(path), sha256=edautil.sha256_file(path), source=source, found_by=found_by,
                candidates=list(candidates), status=status, note=note)
