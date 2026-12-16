"""Offline feasibility checks for optimizers (no Virtuoso, no OA writes).

A technology snapshot is captured once from a registered library (that step
needs the native technology probe); afterwards every check is pure Python
geometry generation using the same builders as Preview/Generate.

    snap = save_snapshot('MYLIB', '/path/tech-snapshot.json')   # after register_library
    check({'model': 'differential_inductor', 'parameters': {...}}, snap)

CLI (JSON lines, one design per line on stdin; one result per line on stdout):
    python3 flux_feasibility.py --snapshot tech-snapshot.json < designs.jsonl
"""
import argparse
import copy
import json
import sys
import time
from pathlib import Path

SCHEMA = 'flux.technology.snapshot.v1'
_KEYS = ('name', 'technology', 'layers', 'model_default_layers', 'warnings', '_tech')


def snapshot_from_entry(entry):
    if not entry or not entry.get('available'):
        raise ValueError('Register an available library before capturing a technology snapshot.')
    snap = {key: copy.deepcopy(entry[key]) for key in _KEYS if key in entry}
    snap.update(schema=SCHEMA, captured_utc=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()))
    return snap


def save_snapshot(library, path):
    import backend
    snap = snapshot_from_entry(backend.LIBRARIES.get(library))
    path = Path(path)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(snap, indent=1, sort_keys=True))
    tmp.replace(path)
    return snap


def load_snapshot(source):
    snap = json.loads(Path(source).read_text()) if not isinstance(source, dict) else source
    if snap.get('schema') != SCHEMA or '_tech' not in snap:
        raise ValueError('Not a Flux technology snapshot (%s).' % SCHEMA)
    return snap


def _entry(snap):
    entry = {key: snap[key] for key in _KEYS if key in snap}
    entry['available'] = True
    return entry


def check(design, snapshot, geometry=False):
    """Return {'ok', 'errors', 'warnings'[, 'geometry']} for one design dict."""
    import backend
    snap = load_snapshot(snapshot)
    try:
        # Stored or optimizer designs that predate a parameter keep its implied value.
        from structures import apply_import_defaults
        normalized = backend.normalize_design(apply_import_defaults(copy.deepcopy(design)))
        result = backend._preview_entry(normalized, _entry(snap))
    except ValueError as exc:
        return {'ok': False, 'errors': [{'part': 'design', 'code': 'invalid_design', 'message': str(exc), 'fields': []}],
                'warnings': []}
    errors = [{'part': e.get('part'), 'code': e.get('code'), 'message': e.get('message'),
               'fields': list(e.get('fields') or [])} for e in result.get('errors', [])]
    out = {'ok': bool(result.get('ok')) and not errors, 'errors': errors,
           'warnings': sorted({w.get('code') for w in result.get('warnings', []) if w.get('code')})}
    if geometry:
        out['geometry'] = result.get('geometry')
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--snapshot', required=True, help='technology snapshot JSON (flux.technology.snapshot.v1)')
    ap.add_argument('--geometry', action='store_true', help='include generated geometry in each result')
    a = ap.parse_args(argv)
    snap = load_snapshot(a.snapshot)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            result = check(json.loads(line), snap, geometry=a.geometry)
        except ValueError as exc:
            result = {'ok': False, 'errors': [{'part': 'design', 'code': 'invalid_json', 'message': str(exc), 'fields': []}],
                      'warnings': []}
        sys.stdout.write(json.dumps(result) + '\n')
        sys.stdout.flush()
    return 0


if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    sys.exit(main())
