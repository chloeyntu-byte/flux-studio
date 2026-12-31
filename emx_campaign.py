"""Owned Flux EMX campaign coordinator; native OA/export serialized, solver bounded."""
import cell_lifecycle
import copy
import contextlib
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import pwd
import queue
import re
import shutil
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import backend
import em_solver
import emx_adapter
import runtime_config
import geometry
from structures import structure_options
import emx_search
import edition_data
import flux_version
import run_log

_NATIVE_LOCK = threading.Lock()
_SOLVER_SLOTS = threading.BoundedSemaphore(2)
CANDIDATE_SCHEMA = 'flux.emx.candidate.v1'


def _atomic(path, value):
    path = Path(path)
    temporary = path.with_name(path.name + '.tmp-' + uuid.uuid4().hex)
    with temporary.open('x', encoding='utf-8') as out:
        json.dump(value, out, indent=2, sort_keys=True, allow_nan=False)
        out.write('\n')
    if os.geteuid() == 0:
        owner = path.parent.stat()
        os.chown(str(temporary), owner.st_uid, owner.st_gid)
    os.replace(str(temporary), str(path))


def _merge_warnings(*groups):
    result = []
    for group in groups:
        for warning in group or []:
            if warning not in result:
                result.append(copy.deepcopy(warning))
    return result


def _counts(rows):
    return {state: sum(row.get('status') == state for row in rows)
            for state in ('completed', 'failed', 'rejected', 'cancelled')}


def _validate_goals(objectives, constraints, supported, pin_names=None, require_pins=False):
    def number(value, field, positive=False):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or (positive and value <= 0):
            raise ValueError('{} must be a {}finite number.'.format(field, 'positive ' if positive else ''))
        return value
    for kind, specs in (('objective', objectives), ('constraint', constraints)):
        for spec in specs:
            metric = spec.get('metric')
            if not isinstance(metric, str) or not metric:
                raise ValueError('{} metric is required.'.format(kind))
            if spec.get('pins'):
                emx_search.check_pins(metric, spec['pins'], pin_names)
            elif require_pins:
                raise ValueError('The layout uses custom leg pins; assign pins to {} {}.'.format(kind, metric))
            if supported is not None and metric not in supported and not spec.get('pins'):
                raise ValueError('{} metric {} is unavailable for this model; choose {}.'.format(kind, metric, ', '.join(supported)))
            number(spec.get('frequency_hz'), kind + ' frequency', positive=True)
            number(spec.get('scale', 1), kind + ' scale', positive=True)
            if kind == 'objective':
                if spec.get('direction') not in ('minimize', 'maximize', 'target'):
                    raise ValueError('Objective direction must be minimize, maximize or target.')
                if spec['direction'] == 'target':
                    number(spec.get('target'), 'objective target')
            else:
                operator = spec.get('operator')
                if operator not in ('<=', '>=', 'between'):
                    raise ValueError('Constraint operator must be <=, >= or between.')
                limit = spec.get('limit')
                if operator == 'between':
                    if not isinstance(limit, (list, tuple)) or len(limit) != 2:
                        raise ValueError('Between constraint requires two limits.')
                    low, high = (number(x, 'constraint limit') for x in limit)
                    if low > high:
                        raise ValueError('Between constraint limits must be ordered.')
                else:
                    number(limit, 'constraint limit')


def _metrics(summary):
    rows = []
    for sample in summary['samples']:
        row = {'frequency_hz': sample['frequency_hz']}
        for key in ('requested_frequency_hz', 'reported_frequency_hz', 'frequency_token', 'frequency_resolution_hz'):
            if key in sample:
                row[key] = sample[key]
        if sample.get('untrusted') or sample.get('skipped'):
            # An ill-conditioned (or singular) open-circuit Z gives no metric at this point: the row
            # keeps its frequency and the reason, and is not scored.
            row.update(untrusted=True, cond_open_z=sample.get('cond_open_z'), untrusted_reason=sample.get('skipped') or
                       'cond_1(I - S) %.3g above %g' % (sample.get('cond_open_z') or 0, emx_adapter.COND_LIMIT))
            rows.append(row)
            continue
        windings = sample['windings']
        for name, prefix in (('L', ''), ('P', 'p'), ('S', 's')):
            if name in windings:
                winding = windings[name]
                if winding.get('inductance_h') is not None:
                    row['L' + prefix] = winding['inductance_h'] * 1e9
                if winding.get('q') is not None:
                    row['Q' + prefix] = winding['q']
        if sample.get('coupling_k') is not None:
            row['k'] = sample['coupling_k']
        for key, value in (sample.get('pin_metrics') or {}).items():
            if value is not None:
                row[key] = value
        rows.append(row)
    return rows


def _slug(text, limit=40):
    return (re.sub(r'[^A-Za-z0-9]+', '_', str(text)).strip('_') or 'value')[:limit]


def _snp_name(source, row, port_count):
    design = row['design']
    model = _slug(design.get('model', 'device'), 25)
    fields = source.get('fields', [])
    pieces = [model]
    if any(field.get('name') == 'structure' for field in fields):
        structure = design.get('structure')
        if isinstance(structure, str) and structure:
            pieces.append(_slug(structure, 24))
    if row.get('values'):
        pairs = sorted(row['values'].items())
    else:
        parameters = design.get('parameters', {})
        pairs = [(field.get('name'), parameters.get(field.get('name'))) for field in fields
                 if field.get('part') in ('body', 'legs') and field.get('name') in parameters
                 and (isinstance(parameters.get(field.get('name')), (int, float)) and not isinstance(parameters.get(field.get('name')), bool)
                      or isinstance(parameters.get(field.get('name')), str) and (field.get('type') == 'enum' or field.get('options')))]
    tokens = []
    length = 0
    for name, value in pairs:
        if isinstance(value, float) and not math.isfinite(value):
            continue
        token = _slug(name, 32) + _slug(format(value, '.10g') if isinstance(value, (int, float)) and not isinstance(value, bool) else value, 24)
        if length + len(token) + bool(tokens) > 75:
            break
        tokens.append(token)
        length += len(token) + (1 if len(tokens) > 1 else 0)
    if tokens:
        pieces.append('_'.join(tokens))
    pieces.append(row['id'])
    return '{}.s{}p'.format('_'.join(pieces), port_count)


_PUBLIC_FIELD_KEYS = ('name', 'label', 'unit', 'type', 'part', 'min', 'max', 'minimum', 'maximum', 'step',
                      'value_step', 'grid_origin', 'options', 'choices', 'optional', 'integer', 'default')
_ROLE_BY_LABEL = {'L1': 'P', 'L2': 'N', 'CTAP': 'CT', 'TAP': 'CT'}


def _field_kind(field):
    kind = str(field.get('type') or ('enum' if field.get('options') or field.get('choices') else 'float')).lower()
    return {'bool': 'boolean', 'number': 'float', 'integer': 'int', 'choice': 'enum', 'select': 'enum'}.get(kind, kind)


def parameter_schema(fields):
    """Public parameter descriptors (source['fields'] without drafts or private context)."""
    result = []
    for field in fields or []:
        if not isinstance(field, dict) or not isinstance(field.get('name'), str):
            continue
        entry = {key: copy.deepcopy(field[key]) for key in _PUBLIC_FIELD_KEYS if key in field}
        entry['type'] = _field_kind(field)
        if field['name'].startswith('layers.'):
            entry.setdefault('part', 'layers')
        result.append(entry)
    return result


def _design_fields(fields):
    return [f for f in fields or [] if isinstance(f, dict) and isinstance(f.get('name'), str)
            and f['name'] != 'structure' and not f['name'].startswith('layers.') and f.get('part') != 'layers']


def _tap_names(fields):
    return [f['name'] for f in _design_fields(fields) if _field_kind(f) == 'boolean' and f['name'].endswith('center_tap')]


def complete_parameters(design, fields):
    """Write every design parameter explicitly; absent shield switches mean ON (geometry.shielding_state)."""
    parameters = design.setdefault('parameters', {})
    if not isinstance(parameters, dict):
        return design
    for field in _design_fields(fields):
        name = field['name']
        if name in parameters:
            continue
        if name in ('pgs_enabled', 'ring_enabled'):
            parameters[name] = True
        elif _field_kind(field) == 'boolean':
            parameters[name] = field.get('current', field.get('default', False)) is True
        elif 'current' in field:
            parameters[name] = copy.deepcopy(field['current'])
        elif 'default' in field:
            parameters[name] = copy.deepcopy(field['default'])
    for name in ('pgs_enabled', 'ring_enabled'):
        parameters.setdefault(name, True)
    for name in ['center_tap'] + _tap_names(fields):
        if name in parameters and not isinstance(parameters[name], bool):
            continue
        parameters[name] = parameters.get(name) is True
    return design


def design_options(parameters, fields=None):
    """Effective PGS / ring / TAP switches (R3); every boolean *center_tap parameter is reported."""
    parameters = parameters or {}
    pgs, ring, linked = geometry.shielding_state(parameters)
    options = dict(pgs=pgs, ring=ring, center_tap=parameters.get('center_tap', False) is True, pgs_connect_ring=linked)
    names = set(_tap_names(fields)) | {k for k, v in parameters.items() if k.endswith('center_tap') and isinstance(v, bool)}
    for name in sorted(names):
        options[name] = parameters.get(name, False) is True
    return options


def port_role(label):
    base = str(label).split(':')[0]
    return _ROLE_BY_LABEL.get(base, base)


def snp_port_order(ports):
    """File-order labels of the Touchstone: the definitions in included order (TAP and ground pins included)."""
    ports = ports or {}
    definitions = ports.get('definitions')
    if isinstance(definitions, list) and definitions:
        included = ports.get('included')
        by_solver = {d.get('solver_name'): d for d in definitions if isinstance(d, dict)}
        if isinstance(included, list) and included and all(name in by_solver for name in included):
            chosen = [by_solver[name] for name in included]
        else:
            chosen = [d for d in definitions if isinstance(d, dict) and d.get('driven', True)]
        return [str(d.get('label') or d.get('pin')) for d in chosen]
    return [str(name) for name in ports.get('signals') or []]


def guess_process(technology):
    """Process key for the model-fitter launcher.  The name patterns are data (edition_data.json); only an
    unambiguous match counts.  Without that file: FLUX_FMP_PROCESS, else None."""
    rules = edition_data.get('fitter_process')
    if rules is None:
        return os.environ.get('FLUX_FMP_PROCESS') or None
    text = re.sub(r'[_\-\s]', '', str(technology or '').lower())
    found = [key for key, pattern in rules.items() if re.search(pattern, text)]
    return found[0] if len(found) == 1 else None


def classify_failure(stage, message='', errors=None):
    """R7: {stage, code} for a failed/rejected/cancelled candidate."""
    if isinstance(errors, list):
        for error in errors:
            if isinstance(error, dict) and isinstance(error.get('code'), str) and error['code']:
                return dict(stage=stage, code=error['code'])
    whole = str(message or '').lower()
    text = whole.split(' last output: ', 1)[0]           # what the solver printed does not name the kind of failure ...
    if 'license' in whole and 'license' not in text:     # ... except a refused license
        text += ' license'
    # a batch that timed out quotes its last log lines: decide before their words do
    for needle, code in (('batch timed out', 'timeout'), (' timed_out; exit', 'timeout'), ('cancel', 'cancelled'), ('timed out', 'timeout'), ('timeout', 'timeout'),
                         ('touchstone', 'snp_invalid'), ('permission', 'permission'), ('not writable', 'permission'),
                         ('already exists', 'cell_exists'), ('license', 'license')):
        if needle in text:
            return dict(stage=stage, code=code)
    default = {'preview': 'layout_invalid', 'generate': 'generation_failed', 'export': 'export_failed',
               'solver': 'solver_failed'}.get(stage, 'failed')
    return dict(stage=stage, code=default)


def failure_text(row):
    """Why a candidate failed, in one short line for a table or a status bar; '' when it did not.  The solver's own last
    words come first: the full text (exit code, log path) is ``row['error']``."""
    if row.get('status') not in ('failed', 'rejected'):
        return ''
    text = ' '.join(str(row.get('error') or '').split())
    held = 'its last output line: '
    if held in text:
        return 'never started: ' + text.split(held, 1)[1]
    if 'time limit' not in text and ' Last output: ' in text:
        text = text.split(' Last output: ', 1)[1].rsplit(' See /', 1)[0].split(' | ')[-1].rstrip('.')
        return re.sub(r'^/\S*/(\w+: )', r'\1', text)
    return text


def _manifest(rows, meta=None):
    meta = meta or {}
    reserved = ['file', 'id', 'model', 'structure', 'ports', 'port_roles', 'technology', 'library', 'layers',
                'options', 'structure_options', 'snp_sha256']
    records = []
    for row in rows:
        if row.get('status') != 'completed' or not row.get('snp_path'):
            continue
        design = row.get('design') or {}
        network = row.get('network') or {}
        record = dict(file=Path(row['snp_path']).name, id=row.get('id'), model=design.get('model'),
                      structure=design.get('structure'))
        drawn = ((row.get('geometry') or {}).get('metrics') or {}) if isinstance(row.get('geometry'), dict) else {}
        for name, value in (design.get('parameters') or {}).items():
            if name not in reserved:
                if value is None and name in geometry.AUTO_EXTENT_MARGIN:
                    value = drawn.get(name)             # a fitter needs the size drawn, not "automatic"
                record[name] = copy.deepcopy(value)
        record.update(ports=list(network.get('snp_port_order') or snp_port_order(network.get('ports'))),
                      port_roles=list(network.get('snp_port_roles') or []),
                      technology=row.get('technology'), library=row.get('library') or design.get('library'),
                      layers=copy.deepcopy(design.get('layers') or {}),
                      options=copy.deepcopy(row.get('options') or design_options(design.get('parameters'))),
                      structure_options=copy.deepcopy(row.get('structure_options') or
                                                      structure_options(design.get('model'), design.get('parameters'))),
                      snp_sha256=network.get('snp_sha256'))
        records.append(record)
    return dict(schema='flux.emx.manifest.v1', run_id=meta.get('run_id'), units={'length': 'um'},
                technology=meta.get('technology'), library=meta.get('library'), model=meta.get('model'),
                reserved_keys=reserved, records=records)


class EMXUnavailable(ValueError):
    """EMX cannot run for this runtime; the message already names the fix."""


EMX_USER_HINT = ('EMX runs as the design user: set TFGEN_RUN_USER to that account (flux_config.sh or the launching '
                 'environment) and make the workspace writable by it; on a single-user machine where everything runs '
                 'as root, leave TFGEN_ALLOW_ROOT unset (or 1) so root runs EMX itself.')


def emx_blocker(runtime, workspace=None):
    """Why EMX cannot run for this bound runtime (a sentence naming the fix), or None when it can.  The same rule
    ``Campaign._open_output`` enforces, so it can be shown when a library is bound instead of when Run is pressed.
    A root design user (the design was opened by root) runs EMX as root unless TFGEN_ALLOW_ROOT=0
    (runtime_config.root_native_allowed)."""
    name = (runtime or {}).get('user')
    if not name:
        return None
    try:
        user = pwd.getpwnam(name)
    except KeyError:
        return 'Design user {} does not exist. {}'.format(name, EMX_USER_HINT)
    if os.geteuid() not in (0, user.pw_uid):
        return 'EMX cannot run: Flux runs as uid {} but the design user is {}. {}'.format(os.geteuid(), name, EMX_USER_HINT)
    if user.pw_uid == 0:
        allowed, why = runtime_config.root_native_allowed(runtime)
        if not allowed:
            return 'EMX cannot run: the design user is root and {}. {}'.format(why, EMX_USER_HINT)
    path = workspace or (runtime or {}).get('workspace')
    if path and Path(path).is_dir():
        try:
            ok = (emx_adapter._native_can_access(path, user, os.X_OK) and emx_adapter._native_can_access(path, user, os.W_OK))
        except (ValueError, OSError, subprocess.SubprocessError):
            ok = True          # cannot probe here: do not warn on a guess
        if not ok:
            return 'EMX cannot run: workspace {} is not writable by {}. {}'.format(path, name, EMX_USER_HINT)
    return None


class Campaign:
    def __init__(self, source, config):
        self.source = copy.deepcopy(source)
        self.config = copy.deepcopy(config)
        self.run_id = uuid.uuid4().hex
        self.events = queue.Queue()
        self.cancel_event = threading.Event()
        self._thread = None
        self._active = False
        self._started = False
        self._start_lock = threading.Lock()
        self._optimizer = None
        self._preflight_warnings = []
        self.rows = []
        self.output_dir = None
        self.runlog = run_log.NullRunLog()
        self.space = emx_search.SearchSpace(self.source['fields'], self.config.get('axes', []))
        if self.config.get('mode', 'sweep') not in ('sweep', 'optimize'):
            raise ValueError('Unknown campaign mode.')
        concurrency = self.config.get('concurrency', 2)
        if isinstance(concurrency, bool) or not isinstance(concurrency, int) or not 1 <= concurrency <= 2:
            raise ValueError('Campaign concurrency must be 1 or 2.')
        self.concurrency = concurrency
        _validate_goals(self.config.get('objectives', []), self.config.get('constraints', []),
                        self.source.get('definition', {}).get('emx_metrics'),
                        self.source.get('pins'), bool(self.source.get('custom_pins')))
        self.emx = copy.deepcopy(self.config.get('emx', {}))
        self.solver = em_solver.solver_name(self.emx.get('solver'))
        self.run_mode = em_solver.resolve_run(self.emx)['mode']
        self.settings = emx_adapter.resolve_run_settings(self.emx)
        frequencies = self.emx.get('frequencies_hz', [])
        if not isinstance(frequencies, (list, tuple)) or not frequencies:
            raise ValueError('Provide at least one EMX frequency.')
        if (any(isinstance(f, bool) or not isinstance(f, (float, int)) or not math.isfinite(f) or f < 0 for f in frequencies)
                or all(f == 0 for f in frequencies)):
            raise ValueError('EMX frequencies must be finite and non-negative (0 Hz allowed), with at least one positive value.')
        if len(frequencies) > em_solver.max_points(self.solver):
            raise ValueError('At most {} {} frequencies are supported.'.format(em_solver.max_points(self.solver),
                                                                                em_solver.solver_label(self.solver, self.emx)))
        for spec in self.config.get('objectives', []) + self.config.get('constraints', []):
            freq = spec['frequency_hz']
            matches = [f for f in frequencies if abs(f - freq) <= max(abs(freq) * 1e-12, 1e-12)]
            if len(matches) != 1:
                raise ValueError('Objective or constraint frequency {} Hz is missing or ambiguous in EMX settings. Available frequencies (Hz): {}. Change the EMX frequencies or the objective/constraint.'.format(freq, list(frequencies)))
        self.settings['frequencies_hz'] = list(frequencies)
        if self.config.get('mode') == 'optimize' and not self.config.get('objectives'):
            raise ValueError('Optimization requires at least one objective.')
        algorithm = self.config.get('optimizer', {}).get('algorithm', 'nsga2')
        if self.config.get('mode') == 'optimize' and algorithm != 'nsga2' and len(self.config.get('objectives', [])) != 1:
            raise ValueError('The selected optimizer supports one objective only.')
        if self.config.get('mode') == 'optimize':
            options = self.config.get('optimizer', {})
            seed = options.get('seed', 1)
            if isinstance(seed, bool) or not isinstance(seed, int):
                raise ValueError('Optimizer seed must be an integer.')
            if algorithm in ('de', 'differential_evolution') and (isinstance(options.get('population', 12), bool) or not isinstance(options.get('population', 12), int) or options.get('population', 12) < 4):
                raise ValueError('Differential evolution population must be at least 4.')
            self._optimizer = emx_search.Optimizer(self.space, **options)
            if algorithm in ('de', 'differential_evolution') and self.space.size < 4:
                self._preflight_warnings.append('Fewer than four unique candidates exist; all available candidates can be evaluated but a differential-evolution generation cannot be formed.')

    @property
    def is_running(self):
        return self._active or bool(self._thread and self._thread.is_alive())

    def _waiting(self, run_dir, stage, state, wrapper):
        """A command of one of this run's jobs waits for its command wrapper, or has got its turn."""
        path = Path(run_dir)
        if not self.output_dir or path.parent != Path(self.output_dir):
            return
        message = '{}: {}'.format(path.name, 'queued, waiting for {}'.format(wrapper) if state == 'queued' else '{} running'.format(stage))
        self.runlog.info(message, stage=stage, candidate=path.name)
        self._event('state', stage=stage, waiting=state == 'queued', message=message)

    def _event(self, kind, **values):
        self.events.put(dict(type=kind, run_id=self.run_id, **values))

    def start(self):
        with self._start_lock:
            if self._started:
                raise RuntimeError('Campaign has already started.')
            self._started = True
            self._active = True
            self._thread = threading.Thread(target=self._run_impl, name='flux-emx-' + self.run_id[:8], daemon=True)
            try:
                self._thread.start()
            except BaseException:
                self._active = False
                raise
        return self

    def run(self):
        with self._start_lock:
            if self._started:
                raise RuntimeError('Campaign has already started.')
            self._started = True
            self._active = True
        return self._run_impl()

    @contextlib.contextmanager
    def _worker_pool(self):
        with ThreadPoolExecutor(max_workers=self.concurrency) as pool:
            try:
                yield pool
            except BaseException:
                # Signal active and queued work before Executor.__exit__ waits.
                self.cancel_event.set()
                raise

    def cancel(self):
        self.cancel_event.set()

    def _open_output(self):
        parent = emx_adapter._run_path(self.config['output_dir'])
        if parent.exists():
            if not parent.is_dir():
                raise ValueError('Campaign output parent is not a directory.')
            directory = parent / ('flux_emx_' + self.run_id[:12])
        else:
            directory = parent
            parent = directory.parent
        user = pwd.getpwnam(self.source['runtime']['user'])
        blocker = emx_blocker(self.source['runtime'])
        if blocker:
            raise EMXUnavailable(blocker)
        ancestor = parent
        while not ancestor.exists():
            ancestor = ancestor.parent
        if (not ancestor.is_dir() or not emx_adapter._native_can_access(ancestor, user, os.X_OK)
                or not emx_adapter._native_can_access(ancestor, user, os.W_OK)):
            raise EMXUnavailable('Campaign output ancestor is not writable and traversable by the native user: {}. {}'.format(ancestor, EMX_USER_HINT))
        flags = os.O_RDONLY | os.O_DIRECTORY | getattr(os, 'O_NOFOLLOW', 0)
        descriptor = os.open('/', flags)
        try:
            for part in ancestor.parts[1:]:
                child = os.open(part, flags, dir_fd=descriptor)
                os.close(descriptor)
                descriptor = child
            components = list(directory.relative_to(ancestor).parts)
            if not components:
                raise ValueError('Campaign output directory must be newly created.')
            for part in components:
                os.mkdir(part, 0o700, dir_fd=descriptor)
                child = os.open(part, flags, dir_fd=descriptor)
                os.close(descriptor)
                descriptor = child
                os.fchmod(descriptor, 0o700)
                if os.geteuid() == 0:
                    os.fchown(descriptor, user.pw_uid, user.pw_gid)
            os.mkdir('results', 0o700, dir_fd=descriptor)
            child = os.open('results', flags, dir_fd=descriptor)
            try:
                os.fchmod(child, 0o700)
                if os.geteuid() == 0:
                    os.fchown(child, user.pw_uid, user.pw_gid)
            finally:
                os.close(child)
        finally:
            os.close(descriptor)
        self.output_dir = str(directory)
        self._campaign_meta = self._campaign_metadata()
        self._write_campaign()
        self._start_run_log()

    def _start_run_log(self):
        """flux_run.log / flux_run.json of this run: header and every effective setting (docs/FLUX_API.md, Run log)."""
        log = self.runlog = run_log.RunLog(self.output_dir, self.run_id, self.solver)
        log.header(self.source, self.source.get('runtime'))
        log.kv('campaign', 'mode', self.config.get('mode', 'sweep'))
        log.kv('campaign', 'candidates', 'up to {}'.format(self.space.size))
        log.kv('campaign', 'concurrency', self.concurrency)
        log.kv('campaign', 'output_dir', self.output_dir)
        log.kv('campaign', 'cleanup_intermediates', bool(self.config.get('cleanup_intermediates')))
        log.kv('solver', 'solver', self.solver)
        log.kv('solver', 'run mode', self.run_mode)
        for key, value in sorted((self.settings or {}).items()):
            if key in ('environment',) or value in (None, [], {}, ''):
                continue
            if key == 'frequencies_hz':
                value = '{} points, {:g} .. {:g} Hz'.format(len(value), min(value), max(value))
            log.kv('settings', key, value)
        for key, value in sorted(self.emx.items()):
            if key in ('environment', 'frequencies_hz') or value in (None, [], {}, ''):
                continue
            log.kv('emx config', key, value)
        log.log_file('campaign index', os.path.join(self.output_dir, 'index.json'))
        log.log_file('campaign setup errors', os.path.join(self.output_dir, 'setup.log'))
        log.log_file('index of runs', os.path.join(os.path.dirname(self.output_dir), run_log.INDEX_NAME))
        for warning in self._preflight_warnings:
            log.warning(warning, stage='preflight')

    def _campaign_metadata(self):
        public_config = copy.deepcopy(self.config)
        public_config['emx'] = {k: v for k, v in self.emx.items() if k != 'environment'}
        identity = self.source.get('identity') or {}
        library = self.source.get('library') if isinstance(self.source.get('library'), dict) else {}
        tech = library.get('_tech') if isinstance(library.get('_tech'), dict) else {}
        layers = tech.get('layers') or library.get('layers') or []
        stack = [item.get('name') for item in sorted((x for x in layers if isinstance(x, dict) and x.get('name')),
                                                       key=lambda x: (x.get('order') is None, x.get('order') or 0))]
        process_file = self.emx.get('process_file') or self.settings.get('process_file') or None
        process = dict(id=guess_process(identity.get('technology')), technology=identity.get('technology'),
                       library=identity.get('library') or (self.source.get('design') or {}).get('library'),
                       emx_proc=process_file, proc_sha256=None, layer_stack=stack)
        axes = []
        for dimension, axis in enumerate(getattr(self.space, '_axes', [])):
            for name, values in axis:
                axes.append(dict(name=name, values=copy.deepcopy(values), dimension=dimension, count=len(values)))
        space = dict(mode=self.config.get('mode', 'sweep'), axes=axes, dimensions=self.space.dimensions,
                     size=self.space.size)
        return dict(schema='flux.emx.campaign.v1', metadata_version=2, run_id=self.run_id, producer=flux_version.producer(),
                    identity=identity, design=self.source['design'], config=public_config,
                    structure_options=structure_options((self.source.get('design') or {}).get('model'),
                                                        (self.source.get('design') or {}).get('parameters')),
                    solver=self.solver, run_mode=self.run_mode, effective_settings=self.settings, warnings=self._preflight_warnings,
                    parameter_schema=parameter_schema(self.source.get('fields')), units={'length': 'um'},
                    process=process, space=space,
                    metric_definition='Differential winding impedance with other signals open; L in nH, Q dimensionless, k signed.')

    def _write_campaign(self):
        meta = getattr(self, '_campaign_meta', None)
        if meta and self.output_dir:
            _atomic(Path(self.output_dir) / 'campaign.json', meta)

    def _write_candidate(self, row):
        _atomic(Path(self.output_dir) / (row['id'] + '-candidate.json'), dict(schema=CANDIDATE_SCHEMA, **row))

    def _note_process(self, job):
        meta = getattr(self, '_campaign_meta', None)
        proc = ((job or {}).get('inputs') or {}).get('process_file') or {}
        if not meta or not proc.get('path') or meta['process'].get('proc_sha256'):
            return
        found = (job or {}).get('process') or {}
        meta['process'].update(emx_proc=proc['path'], proc_sha256=proc.get('sha256'),
                               **{key: found.get(key) for key in ('source', 'found_by', 'status') if key in found})
        try:
            self._write_campaign()
        except OSError:
            pass

    def _finalize_row(self, row):
        """Fitting metadata (R3/R4/R5/R7) for every row, whatever produced it."""
        identity = self.source.get('identity') or {}
        design = row.get('design') if isinstance(row.get('design'), dict) else None
        row.setdefault('technology', (row.get('source') or {}).get('technology') or identity.get('technology'))
        row.setdefault('library', (design or {}).get('library') or identity.get('library'))
        if design is not None:
            complete_parameters(design, self.source.get('fields'))
            row['options'] = design_options(design.get('parameters'), self.source.get('fields'))
            measured = (((row.get('geometry') or {}).get('metrics') or {}).get('symmetry_measured')
                        if isinstance(row.get('geometry'), dict) else None)
            row['structure_options'] = structure_options(design.get('model'), design.get('parameters'), measured)
        network = row.get('network')
        if isinstance(network, dict) and network.get('ports') and 'snp_port_order' not in network:
            network['snp_port_order'] = snp_port_order(network['ports'])
            network['snp_port_roles'] = [port_role(label) for label in network['snp_port_order']]
        if row.get('status') == 'completed':
            row['failure'] = None
        elif not row.get('failure'):
            stage = 'solver' if row.get('job_dir') else 'preview'
            row['failure'] = classify_failure(stage, row.get('error') or row.get('status'), row.get('errors'))
        return row

    def _cleanup_job_dir(self, row):
        """R9: config.cleanup_intermediates removes a successful candidate's job folder (results/ keeps the SNP)."""
        if not self.config.get('cleanup_intermediates') or row.get('status') != 'completed' or not row.get('job_dir'):
            return
        if row.get('retention', {}).get('state') not in ('deleted', 'not_created', None):
            return  # keep native receipts while a cell cleanup handle is outstanding
        job_dir = Path(row['job_dir'])
        try:
            if job_dir.parent.resolve() != Path(self.output_dir).resolve() or job_dir.name != row['id'] or job_dir.is_symlink():
                return
            if job_dir.is_dir():
                shutil.rmtree(str(job_dir))
        except OSError as exc:
            row['warnings'] = _merge_warnings(row.get('warnings'), ['Could not remove intermediates: ' + str(exc)])
            return
        row['intermediates'] = 'removed'
        if row.get('log_path') and str(row['log_path']).startswith(str(job_dir) + os.sep):
            row['log_path'] = None

    def _save_manifest(self):
        identity = self.source.get('identity') or {}
        meta = dict(run_id=self.run_id, technology=identity.get('technology'),
                    library=identity.get('library') or (self.source.get('design') or {}).get('library'),
                    model=(self.source.get('design') or {}).get('model'))
        results = Path(self.output_dir) / 'results'
        if results.is_dir():
            _atomic(results / 'manifest.json', _manifest(self.rows, meta))

    def _save(self):
        directory = Path(self.output_dir)
        _atomic(directory / 'index.json', self.rows)
        temp = directory / ('index.csv.tmp-' + uuid.uuid4().hex)
        with temp.open('x', newline='', encoding='utf-8') as out:
            fields = ['id', 'index', 'generation', 'status', 'values', 'source', 'job_dir', 'log_path', 'snp_path', 'metrics', 'objectives', 'objective_values', 'violation', 'feasible', 'error', 'errors', 'network', 'retention', 'technology', 'library', 'options', 'structure_options', 'failure', 'geometry']
            writer = csv.DictWriter(out, fieldnames=fields, extrasaction='ignore')
            writer.writeheader()
            for row in self.rows:
                writer.writerow({key: json.dumps(row.get(key), ensure_ascii=False, sort_keys=True) if isinstance(row.get(key), (dict, list)) else row.get(key) for key in fields})
        if os.geteuid() == 0:
            owner = directory.stat()
            os.chown(str(temp), owner.st_uid, owner.st_gid)
        os.replace(str(temp), str(directory / 'index.csv'))

    def _prepare(self, values, index, generation):
        started = time.monotonic()
        identifier = 'c{:05d}_{}'.format(index, uuid.uuid4().hex[:10])
        row = dict(id=identifier, index=index, generation=generation, status='rejected', values=values,
                   design=None, source={}, job_dir=None, log_path=None, snp_path=None, metrics=[],
                   objectives=[], objective_values=[], violation=None, feasible=False, warnings=[], error=None, errors=[], elapsed_seconds=0,
                   retention={'state': 'not_created'})
        job = None
        stage = 'preview'
        if self.output_dir:
            row['run_dir'] = str(Path(self.output_dir) / identifier)
        self.runlog.stage_begin('setup', identifier, 'layout preview, generation and job preparation for parameters {}'.format(
            json.dumps(values, sort_keys=True, default=str)[:300]))
        try:
            if self.cancel_event.is_set():
                row['status'] = 'cancelled'
                self.runlog.stage_end('setup', identifier, 'cancelled')
                return row, None, started
            design = complete_parameters(emx_search.apply_values(self.source['design'], values), self.source.get('fields'))
            # Record the metals this candidate actually uses (a filled-in TAP
            # metal follows the candidate's own turns and TAP switches).
            design = backend.resolve_candidate_layers(design, self.source, values)
            design['cell'] = 'F_{}_{}'.format(_slug(design.get('model', 'device'), 32), identifier)
            row['design'] = design
            handoff = None
            if self.source.get('ds_handoff') is not None:
                # DS hand-off (docs/FLUX_API.md 12.3): carried unchanged, completed with this candidate's digest; kept
                # out of the design the generator sees (no effect on geometry or its hashes)
                import ds_handoff
                baseline = None
                if self.source.get('ds_given_parameters') is not None:
                    try:
                        baseline = ds_handoff.baseline_design(
                            backend._frozen_entry(self.source, design.get('library')), design.get('model'),
                            design.get('parameters'), self.source.get('ds_given_model'),
                            self.source.get('ds_given_parameters'), self.source.get('ds_given_layers'),
                            self.source.get('ds_given_leg_pins'),
                            self.source.get('ds_switch_draft'),
                            (self.source.get('design') or {}).get('parameters'))
                    except ValueError:
                        baseline = None
                handoff = ds_handoff.record(self.source['ds_handoff'], self.source.get('ds_handoff_base'), design,
                                            self.source.get('ds_given_layers'),
                                            self.source.get('ds_given_parameters'), baseline,
                                            self.source.get('ds_given_model'), self.source.get('ds_given_leg_pins'))
                row['design'] = dict(design, ds_handoff=handoff)
            self._event('state', stage='preview', message='{}: validating layout'.format(identifier))
            preview = backend.preview_in_context(design, self.source)
            row['warnings'] = _merge_warnings(row['warnings'], preview.get('warnings'))
            extent = ((preview.get('geometry') or {}).get('metrics') or {}).get('body_extent')
            if isinstance(extent, (int, float)) and not isinstance(extent, bool) and math.isfinite(extent):
                # Coil outer half-width (um); lets fitters express PGS/ring sizes as gaps.  The PGS / ring sizes drawn:
                # the design keeps a blank (automatic) one blank.
                drawn = preview['geometry']['metrics']
                row['geometry'] = {'metrics': {'body_extent': float(extent)}}
                if drawn.get('winding_extent') is not None:                      # leads reach beyond the outermost turn
                    row['geometry']['metrics']['winding_extent'] = drawn['winding_extent']
                row['geometry']['metrics'].update({name: value for name, value in geometry.shield_extents(
                    design.get('parameters'), drawn).items() if value is not None})
            measured = (((preview.get('geometry') or {}).get('metrics') or {}).get('symmetry') or {}).get('measured')
            if measured:
                # Symmetry of the drawn candidate (structure_options.symmetry).
                row.setdefault('geometry', {}).setdefault('metrics', {})['symmetry_measured'] = measured
            if not preview.get('ok'):
                self.runlog.fail_open(identifier, 'layout validation failed')
                row['errors'] = copy.deepcopy(preview.get('errors', []))
                row['error'] = 'Layout validation failed: ' + str(preview.get('errors', []))
                row['failure'] = classify_failure('preview', row['error'], row['errors'])
                return row, None, started
            if self.cancel_event.is_set():
                row['status'] = 'cancelled'
                return row, None, started
            stage = 'generate'
            self._event('state', stage='generate', message='{}: generating and verifying layout'.format(identifier))
            row['retention'] = dict(state='generation_in_progress', library=design.get('library'), cell=design['cell'])
            generated = backend.generate_in_context(design, self.source)
            row['warnings'] = _merge_warnings(row['warnings'], generated.get('warnings'))
            if not generated.get('ok'):
                self.runlog.fail_open(identifier, 'layout generation failed')
                row['retention']['state'] = 'generation_unverified'
                row['errors'] = copy.deepcopy(generated.get('errors', []))
                row['error'] = 'Layout generation failed: ' + str(generated.get('errors', []))
                row['failure'] = classify_failure('generate', row['error'], row['errors'])
                row['log_path'] = generated.get('run_dir')
                return row, None, started
            row['source'] = dict(self.source['identity'], cell=design['cell'], view='layout')
            try:
                row['retention'] = dict(state='pending', handle=cell_lifecycle.prepare(generated, self.source))
            except Exception as exc:
                row['retention'] = dict(state='prepare_failed', error=str(exc), receipt=generated.get('run_dir'))
                row['warnings'].append('Cell cleanup preparation failed: ' + str(exc))
            generation_dir = generated.get('run_dir')
            if generation_dir:
                generation_log = Path(generation_dir) / 'stdout.log'
                row['log_path'] = str(generation_log) if generation_log.is_file() else str(generation_dir)
            if self.cancel_event.is_set():
                row['status'] = 'cancelled'
                return row, None, started
            stage = 'export'
            self._event('state', stage='export', message='{}: verifying source and exporting layout'.format(identifier))
            job_dir = Path(self.output_dir) / identifier
            job = backend.prepare_emx_job(generated, overrides=dict(self.emx, ground_outputs=True), run_dir=job_dir, source_context=self.source)
            if handoff is not None:
                job['inputs']['ds_handoff'] = copy.deepcopy(handoff)
            self._note_process(job)
            self.runlog.stage_end('setup', identifier, 'completed')
            self.runlog.job(job, identifier)
            emx_adapter.OBSERVERS[str(job['run_dir'])] = self.runlog
            job['metric_specs'] = emx_search.metric_specs(self.config.get('objectives', []), self.config.get('constraints', []))
            row['source'] = {k: job['source'][k] for k in ('library', 'cell', 'view', 'technology', 'workspace', 'cds_lib', 'library_path')}
            row['job_dir'] = str(job_dir)
            emx_adapter.export_layout(job, self.source['runtime'], self.cancel_event)
            _atomic(job_dir / 'manual-replay.json', dict(source=job['source'], inputs=job['inputs'], ports=job['ports'], effective_settings=job['effective_settings'], stream_argv=job['stream_argv'], emx_argv=job.get('emx_argv'), solver=job.get('solver', 'emx'), command_line=job.get('command_line'), execution=job.get('execution'), solver_argv=job.get('solver_argv'), outputs=job['outputs'], instructions='The temporary OA cell is removed after extraction. Regenerate this candidate layout from its saved design before manual replay. Enter the effective settings, process/map and ordered ports shown here; argv records the original native CLI execution.'))
            return row, job, started
        except Exception as exc:
            row['status'] = 'cancelled' if self.cancel_event.is_set() else 'failed'
            row['error'] = str(exc)
            row['failure'] = classify_failure(stage, 'cancelled' if row['status'] == 'cancelled' else str(exc))
            self.runlog.fail_open(identifier, exc)
            if row.get('retention', {}).get('state') == 'generation_in_progress':
                row['retention']['state'] = 'generation_unverified'
                row['retention']['error'] = 'Generation did not return a verified write receipt; inspect the cell and native logs.'
                row['warnings'].append(row['retention']['error'])
            if job and job.get('stages'):
                row['log_path'] = job['stages'][-1].get('log') or row['log_path']
            return row, None, started

    def _solve(self, row, job, started):
        row['warnings'] = _merge_warnings(row.get('warnings'), job.get('warnings'))
        try:
            if self.cancel_event.is_set():
                row['status'] = 'cancelled'
                row['error'] = 'Cancelled before EMX solver launch.'
                return row
            solver = job.get('solver', 'emx')
            label = em_solver.solver_label(solver, {solver: (job.get(solver) or {}).get('settings')})
            execution = job.get('execution') or {}
            submission = em_solver.submissions().get(execution.get('mode'))
            where = submission.where if submission else ''
            submitted = execution.get(submission.prefix + '_command') if submission else None
            self._event('state', stage='solver', message='{}: running {} solver{}'.format(row['id'], label, where))
            self._event('log', message='{}: {}'.format(row['id'], submitted or job.get('command_line') or ''))
            row.update(solver=job.get('solver', 'emx'), run_mode=(job.get('execution') or {}).get('mode', 'local'),
                       command_line=job.get('command_line'))
            emx_adapter.run_job(job, self.source['runtime'], self.cancel_event)
            self.runlog.info('solver finished; tool version: {}'.format(str(job.get('tool_version') or '')[:200]), stage='solve', candidate=row['id'])
            row['command_line'] = job.get('command_line')
            row['metrics'] = _metrics(job['network_summary'])
            row['warnings'] = _merge_warnings(row['warnings'], job.get('warnings'),
                ['Pin metric %s unavailable: %s' % item for item in sorted((job['network_summary'].get('pin_metric_errors') or {}).items())])
            name = _snp_name(self.source, row, emx_adapter.touchstone_ports(job['ports']))
            destination = Path(self.output_dir) / 'results' / name
            shutil.copyfile(job['outputs']['touchstone'], str(destination))
            if os.geteuid() == 0:
                owner = destination.parent.stat()
                os.chown(str(destination), owner.st_uid, owner.st_gid)
            row['snp_path'] = str(destination)
            extras = []
            for item in job.get(solver + '_results') or []:
                if item['path'] == job['outputs']['touchstone']:
                    row[solver + '_primary'] = dict(corner=item['corner'], temperature_c=item['temperature_c'], n=item['n'])
                    continue
                suffix = '__{}_{:g}C_n{}'.format(item['corner'], item['temperature_c'], item['n'])
                target = destination.with_name(destination.name[:destination.name.rindex('.s')] + suffix + Path(item['path']).suffix)
                shutil.copyfile(item['path'], str(target))
                if os.geteuid() == 0:
                    owner = target.parent.stat()
                    os.chown(str(target), owner.st_uid, owner.st_gid)
                extras.append(dict(corner=item['corner'], temperature_c=item['temperature_c'], n=item['n'],
                                   snp_path=str(target), snp_sha256=item['sha256']))
            if extras:
                row['extra_results'] = extras
            import hashlib
            with destination.open('rb') as stream:
                snp_hash = hashlib.sha256(stream.read()).hexdigest()
            order = snp_port_order(job['ports'])
            row['network'] = dict(ports=copy.deepcopy(job['ports']), frequencies_hz=copy.deepcopy(job['frequencies_hz']), snp_sha256=snp_hash,
                                  snp_port_order=order, snp_port_roles=[port_role(label) for label in order])
            if self.config.get('objectives') or self.config.get('constraints'):
                evaluation = emx_search.evaluate_response(row['metrics'], self.config.get('objectives', []), self.config.get('constraints', []))
                row.update(evaluation)
            else:
                row.update(feasible=True, violation=0.0)
            row['status'] = 'completed'
            if job['outputs'].get('gds') and Path(job['outputs']['gds']).is_file():
                # Only this owned, validated job's reproducible GDS; OA and records remain.
                Path(job['outputs']['gds']).unlink()
                row['warnings'].append('Owned intermediate GDS removed after success.')
        except Exception as exc:
            row['status'] = 'cancelled' if self.cancel_event.is_set() else 'failed'
            row['error'] = str(exc)
            row['failure'] = classify_failure('solver', 'cancelled' if row['status'] == 'cancelled' else str(exc))
            self.runlog.fail_open(row['id'], exc)
        finally:
            stages = job.get('stages', [])
            if stages:
                row['log_path'] = stages[-1].get('log') or row['log_path']
            row['elapsed_seconds'] = round(time.monotonic() - started, 3)
        return row

    def _record_failure(self, row):
        if not row.get('error') or not self.output_dir:
            return
        path = Path(self.output_dir) / (row['id'] + '-setup.log')
        try:
            with path.open('x', encoding='utf-8') as out:
                if os.geteuid() == 0:
                    owner = path.parent.stat()
                    os.fchown(out.fileno(), owner.st_uid, owner.st_gid)
                out.write('Candidate {}: {}\n'.format(row['id'], row['error']))
            row['setup_log_path'] = str(path)
            self._copy_setup_log(row)
            existing = row.get('log_path')
            if not existing or not Path(existing).is_file():
                row['log_path'] = str(path)
        except OSError:
            row['setup_log_path'] = None
            row['warnings'] = _merge_warnings(row.get('warnings'), ['Could not save the setup error log.'])

    def _copy_setup_log(self, row):
        """The same error text as <candidate>/logs/setup.log, beside the solver / strmout logs.  The root-level
        <id>-setup.log stays (campaign readers and receipts name it); the candidate directory is created here when the
        run failed before one existed."""
        import jobfiles
        try:
            jobfiles.make_dir(self.output_dir, row['id'], 0o700, owner='dir')
            jobfiles.make_dir(Path(self.output_dir) / row['id'], emx_adapter.LOG_DIR, 0o755, owner='dir')
            text = 'Candidate {}: {}\n'.format(row['id'], row['error'])
            if row.get('log_path'):
                text += 'Detail log: {}\n'.format(row['log_path'])
            jobfiles.write_new(Path(self.output_dir) / row['id'] / emx_adapter.LOG_DIR, 'setup.log', text, 0o644, owner='dir')
            row['setup_log_copy'] = str(Path(self.output_dir) / row['id'] / emx_adapter.LOG_DIR / 'setup.log')
        except (OSError, ValueError) as exc:
            row['warnings'] = _merge_warnings(row.get('warnings'), ['Could not save logs/setup.log: ' + str(exc)])

    def _global_error_log(self, message):
        if not self.output_dir:
            return None
        path = Path(self.output_dir) / 'setup.log'
        try:
            with path.open('x', encoding='utf-8') as out:
                if os.geteuid() == 0:
                    owner = path.parent.stat()
                    os.fchown(out.fileno(), owner.st_uid, owner.st_gid)
                out.write('Campaign setup or execution failed: {}\n'.format(message))
            return str(path)
        except OSError:
            return None

    def _solve_guarded(self, row, job, started):
        while not self.cancel_event.is_set():
            if _SOLVER_SLOTS.acquire(timeout=.1):
                try:
                    return self._solve(row, job, started)
                finally:
                    _SOLVER_SLOTS.release()
        row.update(status='cancelled', error='Cancelled before solver slot became available.',
                   elapsed_seconds=round(time.monotonic() - started, 3))
        return row

    def _run_impl(self):
        status = 'failed'
        emx_adapter.WAIT_LISTENERS.append(self._waiting)
        try:
            self._open_output()
            self._event('state', stage='running', message='Campaign started')
            self.runlog.info('campaign started', stage='campaign')
            for warning in self._preflight_warnings:
                self._event('log', message=warning)
            mode = self.config.get('mode', 'sweep')
            optimizer = self._optimizer
            sweep = iter(self.space.iter_sweep()) if optimizer is None else None
            total_expected = self.space.size if optimizer is None else min(self.space.size, optimizer.population * optimizer.generations)
            total_visible = total_expected if total_expected <= 9007199254740991 else None
            self._event('progress', completed=0, total=total_visible, total_expected=str(total_expected), generation=0)
            index = 0
            generation = 0
            with self._worker_pool() as pool:
                while not self.cancel_event.is_set():
                    if optimizer is not None:
                        batch = optimizer.ask()
                    else:
                        batch = []
                        for _ in range(self.concurrency):
                            try:
                                batch.append(next(sweep))
                            except StopIteration:
                                break
                    if not batch:
                        break
                    pending = []
                    for values in batch:
                        index += 1
                        with _NATIVE_LOCK:
                            row, job, started = self._prepare(values, index, generation)
                        if job is None:
                            row['elapsed_seconds'] = round(time.monotonic() - started, 3)
                            pending.append((row, None))
                        else:
                            pending.append((row, pool.submit(self._solve_guarded, row, job, started)))
                        if self.cancel_event.is_set():
                            break
                    batch_rows = []
                    for row, future in pending:
                        if future is not None:
                            row = future.result()
                        self._finalize_row(row)
                        # Persist the SNP contract and retry handle before native deletion.
                        self._write_candidate(row)
                        retention = row.get('retention', {})
                        if retention.get('state') == 'pending':
                            try:
                                with _NATIVE_LOCK:
                                    retention['cleanup_log'] = cell_lifecycle.delete(retention['handle'], self.source['runtime'])
                                retention['state'] = 'deleted'
                            except Exception as exc:
                                retention['state'] = 'cleanup_failed'
                                retention['error'] = str(exc)
                                row['warnings'].append('Cell cleanup failed; retry handle retained: ' + str(exc))
                        self._record_failure(row)
                        self._cleanup_job_dir(row)
                        emx_adapter.OBSERVERS.pop(str(Path(self.output_dir) / row['id']), None)
                        if row.get('intermediates') == 'removed':
                            self.runlog.info('intermediates (job directory with its logs/) removed after success; flux_run.log keeps the record',
                                             stage='cleanup', candidate=row['id'])
                        self.runlog.candidate_done(row)
                        self.rows.append(row)
                        batch_rows.append(row)
                        self._write_candidate(row)
                        self._save()
                        if row.get('status') == 'completed':
                            self._save_manifest()
                        self._event('candidate', row=copy.deepcopy(row))
                        self._event('progress', completed=len(self.rows), total=total_visible, total_expected=str(total_expected), generation=generation)
                        self.runlog.progress(len(self.rows), total_visible, generation)
                    if optimizer is not None and not self.cancel_event.is_set():
                        optimizer.tell([dict(values=r['values'], objectives=r['objectives'], violation=r['violation'] if r['violation'] is not None else 0.0, ok=r['status'] == 'completed') for r in batch_rows])
                        _atomic(Path(self.output_dir) / 'optimizer-checkpoint.json', dict(algorithm=optimizer.algorithm, generation=optimizer.generation, seen=sorted(optimizer.seen), history=optimizer.history, parents=optimizer.parents, random_state=optimizer.rng.getstate(), objective_count=optimizer.objective_count))
                    generation += 1
            status = ('cancelled' if self.cancel_event.is_set() else
                      'failed' if not any(r['status'] == 'completed' for r in self.rows) else
                      'partial' if any(r['status'] != 'completed' for r in self.rows) else 'completed')
            try:
                self._save_manifest()
            except (OSError, ValueError) as exc:
                self._event('log', message='Could not write results/manifest.json: ' + str(exc))
            successful = [dict(r, ok=True) for r in self.rows if r['status'] == 'completed']
            frontier = emx_search.pareto(successful) if self.config.get('objectives') else []
            counts = _counts(self.rows)
            _atomic(Path(self.output_dir) / 'completion.json', dict(status=status, pareto_ids=[r['id'] for r in frontier], candidates=len(self.rows), counts=counts))
            self.runlog.close(status, self.rows, self.output_dir)
            self._event('complete', status=status, output_dir=self.output_dir, rows=copy.deepcopy(self.rows), pareto_ids=[r['id'] for r in frontier], counts=counts)
            return self.rows
        except Exception as exc:
            log_path = self._global_error_log(str(exc))
            self.runlog.close('failed', self.rows, self.output_dir, error=exc, error_log=log_path)
            message = (str(exc) if log_path or isinstance(exc, EMXUnavailable) else
                       str(exc) + ' (Unable to save an error log: the campaign output directory could not be created.)')
            self._event('error', message=message, log_path=log_path)
            self._event('complete', status='failed', output_dir=self.output_dir, rows=copy.deepcopy(self.rows), pareto_ids=[], counts=_counts(self.rows))
            return self.rows
        finally:
            emx_adapter.WAIT_LISTENERS.remove(self._waiting)
            self._active = False
