"""Past EM runs, kept in ``<workspace>/flux_runtime/emx_history`` and shared by every Flux version.

One file per run holds what the page needs to show it again (table rows with their metrics, the charts, the settings
of the sweep or search); ``index.json`` holds one short line per run so the list opens without reading them all.
S-parameter files are not copied: they stay in the run folder.  Runs that only exist as run folders under
``flux_runtime/emx_campaigns`` are listed from those folders.
"""
import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path

import runtime_config

SCHEMA = 'flux.emx.history.v1'
CAMPAIGN_SCHEMA = 'flux.emx.campaign.v1'
FOLDER = 'emx_history'
INDEX = 'index.json'
QUIET_SECONDS = 1800            # a run without an end record that changed more recently may still be running
# what of a run's source is kept: never the runtime (it holds the environment of the session)
SOURCE_KEYS = ('identity', 'design', 'fields', 'definition', 'port_contract', 'pins', 'custom_pins', 'offline')
_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$')


def runtime_root(workspace):
    return Path(workspace) / runtime_config.RUNTIME_FOLDER


def history_root(workspace):
    return runtime_root(workspace) / FOLDER


def _read(path):
    """The JSON object in ``path``; None when it is missing or damaged."""
    try:
        with Path(path).open(encoding='utf-8') as stream:
            value = json.load(stream)
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _write(path, value):
    """Atomic: a reader sees the old file or the new one.  Root keeps the owner of the folder."""
    temporary = path.with_name('.%s.%s' % (path.name, uuid.uuid4().hex))
    try:
        with temporary.open('x', encoding='utf-8') as out:
            json.dump(value, out, separators=(',', ':'), default=str)
        if os.geteuid() == 0:
            owner = path.parent.stat()
            os.chown(str(temporary), owner.st_uid, owner.st_gid)
        os.replace(str(temporary), str(path))
    finally:
        if temporary.exists():
            temporary.unlink()


def _folder(workspace, create=False):
    """The history folder; refused when it, or the runtime folder, is a link to somewhere else."""
    folder = history_root(workspace)
    if folder.is_symlink() or folder.parent.is_symlink():
        raise ValueError('The history folder is a link: %s' % folder)
    if create and not folder.is_dir():
        for level in (folder.parent, folder):
            if not level.is_dir():
                level.mkdir(mode=0o755)
                if os.geteuid() == 0:
                    owner = level.parent.stat()
                    os.chown(str(level), owner.st_uid, owner.st_gid)
    return folder


def _record_path(workspace, ident):
    if not _ID.match(str(ident)) or ident + '.json' == INDEX:
        raise ValueError('Invalid history id: %r' % (ident,))
    return history_root(workspace) / (ident + '.json')


def run_mode(config):
    if (config or {}).get('mode') == 'optimize':
        return 'optimize'
    return 'sweep' if any(a.get('enabled', True) for a in (config or {}).get('axes') or []) else 'single'


def summary(ident, run_id, folder, design, config, rows=None, counts=None, status='', created=None):
    """The list line of one run."""
    if rows is not None and counts is None:
        counts = {}
        for row in rows:
            counts[row.get('status')] = counts.get(row.get('status'), 0) + 1
    counts = counts or {}
    design = design or {}
    return dict(id=str(ident), run_id=str(run_id or ''), folder=str(folder or ''), created=created or time.time(),
                mode=run_mode(config), library=str(design.get('library') or ''), cell=str(design.get('cell') or ''),
                model=str(design.get('model') or ''), status=str(status or ''),
                completed=int(counts.get('completed') or 0),
                other=sum(int(counts.get(k) or 0) for k in ('failed', 'rejected', 'cancelled')),
                parameters=[str(a.get('name')) for a in (config or {}).get('axes') or [] if a.get('enabled', True)])


def snapshot(source, config, rows, pareto_ids, charts):
    """What shows the run again without its folder."""
    kept = {key: source[key] for key in SOURCE_KEYS if key in (source or {})}
    emx = (config or {}).get('emx') or {}
    settings = {key: (config or {}).get(key) for key in ('mode', 'axes', 'objectives', 'constraints')}
    settings['emx'] = {key: emx[key] for key in ('solver', 'frequencies_hz') if key in emx}
    lines = [{k: v for k, v in row.items() if k != '_data_pending'} for row in rows]
    return dict(source=kept, config=settings, rows=lines, pareto_ids=list(pareto_ids), charts=list(charts))


def _index(folder):
    data = _read(folder / INDEX)
    entries = data.get('runs') if data and data.get('schema') == SCHEMA else None
    return {k: v for k, v in entries.items() if isinstance(v, dict) and v.get('id') == k} if isinstance(entries, dict) else {}


def save(workspace, line, shown=None):
    """Write or update one run.  ``shown`` (from :func:`snapshot`) replaces the stored copy when given."""
    folder = _folder(workspace, create=True)
    path = _record_path(workspace, line['id'])
    record = _read(path) or {}
    old = record.get('summary') or _index(folder).get(line['id'])
    if old:
        line = dict(line, created=old.get('created') or line['created'])
        line['folder'] = line['folder'] or old.get('folder', '')
    record = dict(schema=SCHEMA, summary=line, shown=shown if shown is not None else record.get('shown'))
    _write(path, record)
    entries = _index(folder)
    entries[line['id']] = dict(line, stored=record['shown'] is not None)
    _write(folder / INDEX, dict(schema=SCHEMA, runs=entries))


def load(workspace, ident):
    """The stored record of one run, or None."""
    record = _read(_record_path(workspace, ident))
    return record if record and record.get('schema') == SCHEMA else None


def _folder_rows(directory):
    try:
        with (Path(directory) / 'index.json').open(encoding='utf-8') as stream:
            rows = json.load(stream)
        return len(rows) if isinstance(rows, list) else 0
    except (OSError, ValueError):
        return 0


def open_run(workspace, line, current_source=None):
    """A past run in the form of :func:`result_data.load_campaign`, with its charts.  The stored copy is used; the run
    folder is read when there is none, or when it has results the copy missed."""
    from result_data import attach_current, load_campaign
    record = load(workspace, line['id']) or {}
    shown = record.get('shown')
    folder = line.get('folder') or ''
    if not (isinstance(shown, dict) and isinstance(shown.get('rows'), list) and isinstance(shown.get('source'), dict)
            and isinstance(shown.get('config'), dict) and all(isinstance(r, dict) and 'id' in r for r in shown['rows'])):
        shown = None
    if shown and len(shown['rows']) >= (_folder_rows(folder) if folder else 0):
        result = dict(source=attach_current(dict(shown['source']), current_source), config=shown['config'],
                      rows=shown['rows'], original_run_id=line.get('run_id'))
    else:
        if not folder or not (Path(folder) / 'campaign.json').is_file():
            raise ValueError('The run folder is missing and no stored copy was kept: %s' % (folder or line['id']))
        result = load_campaign(folder, current_source)
        kept = {str(r['id']): r for r in (shown or {}).get('rows', [])}
        for row in result['rows']:
            old = kept.get(str(row['id'])) or {}
            if old.get('metrics'):
                row.update({k: old[k] for k in ('metrics', 'objective_values', 'objectives', 'feasible', 'violation') if k in old})
    result['charts'] = [c for c in (shown or {}).get('charts') or [] if isinstance(c, dict)]
    result['history'] = line
    return result


def _folder_line(directory):
    """The list line of a run folder that has no record; None when it is not a run of Flux."""
    meta = _read(directory / 'campaign.json')
    if not meta or meta.get('schema') != CAMPAIGN_SCHEMA:
        return None
    ident = str(meta.get('run_id') or directory.name)
    if not _ID.match(ident):
        return None
    end = _read(directory / 'completion.json') or {}
    try:
        created = (directory / 'campaign.json').stat().st_mtime
    except OSError:
        return None
    config = meta.get('config') if isinstance(meta.get('config'), dict) else {}
    return summary(ident, meta.get('run_id'), directory, meta.get('design'), config, counts=end.get('counts'),
                   status=end.get('status') or 'unfinished', created=created)


def scan(workspace):
    """Every known run, newest first.  Reads the index, records it does not list and run folders not seen before."""
    folder = _folder(workspace)
    entries = _index(folder)
    before = json.dumps(entries, sort_keys=True)
    records = {p.stem for p in folder.glob('*.json') if p.name != INDEX and not p.name.startswith('.')} if folder.is_dir() else set()
    for ident in records - set(entries):
        record = _read(folder / (ident + '.json'))
        if record and record.get('schema') == SCHEMA and (record.get('summary') or {}).get('id') == ident:
            entries[ident] = dict(record['summary'], stored=record.get('shown') is not None)
    for ident in [i for i in entries if i not in records]:
        line = entries[ident]
        # without a record the run folder is all there is; a record that was deleted takes its line with it
        if line.get('stored') is not None or not (Path(line.get('folder') or '.') / 'campaign.json').is_file():
            del entries[ident]
    for ident, line in list(entries.items()):
        # a run that was still going (or whose window closed) when its line was written
        if line.get('status') in ('', 'unfinished') and (Path(line.get('folder') or '.') / 'completion.json').is_file():
            fresh = _folder_line(Path(line['folder']))
            if fresh and fresh['id'] == ident:
                entries[ident] = dict(line, status=fresh['status'], completed=fresh['completed'], other=fresh['other'])
    known = {os.path.realpath(line['folder']) for line in entries.values() if line.get('folder')}
    campaigns = runtime_root(workspace) / 'emx_campaigns'
    try:
        found = [p for p in campaigns.iterdir() if p.is_dir() and not p.is_symlink()]
    except OSError:
        found = []
    for directory in found:
        if os.path.realpath(str(directory)) in known:
            continue
        line = _folder_line(directory)
        if line and line['id'] not in entries:
            entries[line['id']] = line
    if json.dumps(entries, sort_keys=True) != before:
        try:
            _folder(workspace, create=True)
            _write(folder / INDEX, dict(schema=SCHEMA, runs=entries))
        except (OSError, ValueError):
            pass            # the list still shows; it is rebuilt next time
    return sorted(entries.values(), key=lambda line: line.get('created') or 0, reverse=True)


def may_be_running(line, now=None):
    """A run folder without an end record that changed recently: another window may be working in it."""
    folder = Path(line.get('folder') or '')
    if not line.get('folder') or not (folder / 'campaign.json').is_file() or (folder / 'completion.json').is_file():
        return False
    meta = _read(folder / 'campaign.json') or {}
    timeout = ((meta.get('config') or {}).get('emx') or {}).get('timeout_seconds')
    quiet = max(QUIET_SECONDS, float(timeout) + 600 if isinstance(timeout, (int, float)) else 0)
    newest = 0.0
    try:
        for path in [folder] + list(folder.iterdir()):
            newest = max(newest, path.lstat().st_mtime)
    except OSError:
        return True
    return (now or time.time()) - newest < quiet


def removable_folder(workspace, line):
    """(folder to delete or None, why it is kept).  Only a run folder of this run inside the runtime folder."""
    if not line.get('folder'):
        return None, ''
    folder = Path(line['folder'])
    if not folder.exists():
        return None, ''
    root = os.path.realpath(str(runtime_root(workspace)))
    real = os.path.realpath(str(folder))
    keep = 'Its folder was kept (%s): '
    if folder.is_symlink() or not real.startswith(root + os.sep) or real in (
            os.path.join(root, 'emx_campaigns'), os.path.join(root, FOLDER)):
        return None, keep % folder + 'it is not inside the runtime folder.'
    meta = _read(folder / 'campaign.json')
    if not meta or meta.get('schema') != CAMPAIGN_SCHEMA or str(meta.get('run_id') or folder.name) != (line.get('run_id') or line['id']):
        return None, keep % folder + 'it does not hold this run.'
    return Path(real), ''


def delete(workspace, ident):
    """Remove one run: its record, its list line and, when Flux made it inside the runtime folder, its run folder.
    Returns a note about anything that was kept."""
    folder = _folder(workspace)
    path = _record_path(workspace, ident)
    record = _read(path) or {}
    entries = _index(folder)
    line = record.get('summary') or entries.get(ident)
    if not line:
        raise ValueError('This run is no longer in the history.')
    if may_be_running(line):
        raise ValueError('This run has no end record and changed recently: it may be running in another window.')
    target, note = removable_folder(workspace, line)
    if target is not None:
        try:
            shutil.rmtree(str(target))
        except OSError as exc:
            note = 'Its folder could not be removed completely: %s' % exc
    if path.is_file():
        path.unlink()
    if ident in entries:
        del entries[ident]
        _write(folder / INDEX, dict(schema=SCHEMA, runs=entries))
    return note
