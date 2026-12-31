"""``flux_run.log`` / ``flux_run.json``: the one summary a user or developer reads after a run.

One RunLog per campaign (a single EMX run is a campaign of one candidate), written into the campaign directory with
:mod:`jobfiles` (append only, no symlink, owner of the directory):

* ``flux_run.log``   plain text, one timestamped line per fact: header (Flux version / commit, user, host, workspace,
  cds.lib, library, technology), every effective setting, every key file path with where it came from, each stage's
  start / end / duration / exit code, progress, warnings, errors (an error names the file that holds the details) and
  a last RESULT line (success or failure, the stage that failed, the file to open next);
* ``flux_run.json``  the same facts as data (settings, paths, stages, messages, result);
* ``<parent>/flux_runs.tsv``  one line per run (time, run directory, solver, result) so the recent runs of a campaign
  root can be listed.

The detailed logs (``setup.log``, ``logs/solver.log``, ``logs/stream.log`` ...) stay where they are; this file refers to
each of them.  Logging never stops a run: a write error is remembered (``broken``) and the run goes on.
"""
import getpass
import json
import os
import socket
import threading
import time

import em_solver
import jobfiles

LOG_NAME = 'flux_run.log'
JSON_NAME = 'flux_run.json'
INDEX_NAME = 'flux_runs.tsv'
SCHEMA = 'flux.run.v1'


def _now():
    return time.strftime('%Y-%m-%d %H:%M:%S')


def _text(value):
    if isinstance(value, (list, tuple)):
        return ' '.join(str(v) for v in value)
    return str(value)


def _plain(value):
    """JSON-safe copy of a settings value."""
    try:
        return json.loads(json.dumps(value, default=str))
    except (TypeError, ValueError):
        return str(value)


class RunLog:
    def __init__(self, directory, run_id=None, solver=None):
        self.directory = str(directory)
        self.run_id = run_id
        self.solver = solver
        self.lock = threading.RLock()
        self.broken = None
        self.started = time.time()
        self.data = dict(schema=SCHEMA, run_id=run_id, run_dir=self.directory, solver=solver, header={}, settings={},
                         paths=[], stages=[], messages=[], candidates=[], result=None, logs=[])
        self._open = {}
        self._errors = []

    # ---- writing -------------------------------------------------------------------------------------------

    def _emit(self, text):
        try:
            jobfiles.append(self.directory, LOG_NAME, text if text.endswith('\n') else text + '\n', 0o644, owner='dir')
        except (OSError, ValueError) as exc:          # JobFileError is a ValueError
            self.broken = str(exc)

    def _save_json(self):
        try:
            jobfiles.replace(self.directory, JSON_NAME, json.dumps(self.data, indent=2, sort_keys=True, default=str) + '\n',
                             0o644, owner='dir')
        except (OSError, ValueError) as exc:
            self.broken = str(exc)

    def line(self, level, message, stage=None, candidate=None, **extra):
        """One log line (``LEVEL [stage] [candidate] message``); WARNING and ERROR lines are also kept for the RESULT."""
        with self.lock:
            tag = ''.join(' [{}]'.format(t) for t in (stage, candidate) if t)
            self._emit('{} {:<7}{} {}'.format(_now(), level, tag, message))
            see = extra.get('see')
            if see:
                self._emit('{} {:<7}{} -> details: {}'.format(_now(), level, tag, see))
            entry = dict(time=_now(), level=level, stage=stage, candidate=candidate, message=str(message))
            entry.update({k: v for k, v in extra.items() if v is not None})
            self.data['messages'].append(entry)
            if level == 'ERROR':
                self._errors.append(entry)

    def info(self, message, **kw):
        self.line('INFO', message, **kw)

    def warning(self, message, **kw):
        self.line('WARNING', message, **kw)

    def error(self, message, see=None, **kw):
        self.line('ERROR', message, see=see, **kw)

    def section(self, title):
        with self.lock:
            self._emit('{} INFO    ==== {} ===='.format(_now(), title))

    def kv(self, group, label, value, bucket='settings'):
        """``[group] label = value`` (a setting) and the same in the JSON; a dict is written one line per key."""
        if isinstance(value, dict):
            for key, item in value.items():
                self.kv(group, '{}.{}'.format(label, key), item, bucket)
            return
        with self.lock:
            self._emit('{} INFO    [{}] {} = {}'.format(_now(), group, label, _text(value)))
            self.data.setdefault(bucket, {}).setdefault(group, {})[label] = _plain(value)

    def path(self, label, value, source=None, candidate=None):
        """A key file or directory and, when known, where the value came from."""
        with self.lock:
            suffix = ' (source: {})'.format(source) if source else ''
            tag = ' [{}]'.format(candidate) if candidate else ''
            self._emit('{} INFO    [path]{} {} = {}{}'.format(_now(), tag, label, _text(value), suffix))
            self.data['paths'].append(dict(label=label, path=_plain(value), source=source, candidate=candidate))

    def log_file(self, label, value, candidate=None):
        """A detail log that exists / will exist for this run (listed in the JSON, and in the RESULT's hint)."""
        with self.lock:
            self._emit('{} INFO    [log]{} {} = {}'.format(_now(), ' [{}]'.format(candidate) if candidate else '', label, value))
            self.data['logs'].append(dict(label=label, path=str(value), candidate=candidate))

    # ---- header --------------------------------------------------------------------------------------------

    def header(self, source=None, runtime=None, config=None):
        import flux_version
        ident = flux_version.identity()
        runtime = runtime or {}
        source = source or {}
        identity = source.get('identity') or {}
        head = dict(flux_version=ident.get('release') or ident.get('source'), commit=ident.get('commit'), dirty=ident.get('dirty'),
                    run_user=getpass.getuser(), design_user=runtime.get('user'), host=socket.gethostname(),
                    pid=os.getpid(), workspace=runtime.get('workspace'), cds_lib=runtime.get('cds_lib'),
                    library=identity.get('library') or (source.get('design') or {}).get('library'),
                    technology=identity.get('technology'), run_id=self.run_id, run_dir=self.directory, solver=self.solver,
                    started=_now())
        with self.lock:
            self.data['header'] = head
            self.section('Flux run log')
            for key, value in head.items():
                self._emit('{} INFO    [header] {} = {}'.format(_now(), key, '' if value is None else _text(value)))
            self._emit('{} INFO    [header] files: flux_run.log (this file), flux_run.json (same facts as data), '
                       'index.json / candidates in this directory, <candidate>/logs/ (solver.log, stream.log ...)'.format(_now()))
        self._save_json()

    # ---- stages --------------------------------------------------------------------------------------------

    def stage_begin(self, stage, candidate=None, detail=None):
        with self.lock:
            self._open[(stage, candidate)] = time.monotonic()
            self.line('INFO', 'START' + (' ' + _text(detail) if detail else ''), stage=stage, candidate=candidate)

    def stage_end(self, stage, candidate=None, status='completed', exit_code=None, seconds=None, log=None, error=None):
        with self.lock:
            began = self._open.pop((stage, candidate), None)
            if seconds is None and began is not None:
                seconds = round(time.monotonic() - began, 3)
            ok = status in ('completed', 'ok', 'skipped')
            text = 'END status={} exit_code={} seconds={}'.format(status, exit_code, '' if seconds is None else '%.3f' % seconds)
            if log:
                text += ' log=' + str(log)
            self.line('INFO' if ok else 'ERROR', text, stage=stage, candidate=candidate, see=log if not ok else None)
            self.data['stages'].append(dict(stage=stage, candidate=candidate, status=status, exit_code=exit_code, seconds=seconds,
                                            log=str(log) if log else None, error=error))
        self._save_json()

    def phase(self, stage, candidate=None, detail=None):
        """Context manager: stage_begin / stage_end around a block; an exception ends it as failed and propagates."""
        return _Phase(self, stage, candidate, detail)

    # ---- candidates and result -----------------------------------------------------------------------------

    def candidate_done(self, row):
        """A candidate's outcome: status, failure stage, files to read."""
        with self.lock:
            failure = row.get('failure') or {}
            entry = dict(id=row.get('id'), status=row.get('status'), failed_stage=failure.get('stage'), code=failure.get('code'),
                         error=row.get('error'), snp_path=row.get('snp_path'), log_path=row.get('log_path'),
                         setup_log_path=row.get('setup_log_path'), run_dir=row.get('run_dir') or row.get('job_dir'),
                         seconds=row.get('elapsed_seconds'))
            self.data['candidates'].append(entry)
            ok = row.get('status') == 'completed'
            for warning in row.get('warnings') or []:
                self.line('WARNING', warning, stage='result', candidate=row.get('id'))
            if ok:
                self.line('INFO', 'RESULT completed in {} s; result file {}'.format(row.get('elapsed_seconds'), row.get('snp_path')),
                          stage='result', candidate=row.get('id'))
            else:
                self.line('ERROR', '{}: {}'.format(row.get('status'), row.get('error') or row.get('status')), stage=failure.get('stage') or 'result',
                          candidate=row.get('id'), see=row.get('log_path') or row.get('setup_log_path'))
        self._save_json()

    def fail_open(self, candidate, error):
        """End every stage of ``candidate`` still open (an exception left it) as failed."""
        with self.lock:
            names = [name for (name, who) in list(self._open) if who == candidate]
        for name in names:
            self.stage_end(name, candidate, status='failed', error=str(error))

    def job(self, job, candidate):
        """Settings, tools, key files (with their origin) and detail logs of one prepared job."""
        inputs = job.get('inputs') or {}
        sources = job.get('tool_sources') or {}
        execution = job.get('execution') or {}
        solver = job.get('solver', 'emx')
        effective = job.get('effective_settings') or {}
        group = 'job ' + str(candidate)
        self.kv(group, 'solver', solver, 'job_settings')
        self.kv(group, 'run mode', execution.get('mode', 'local'), 'job_settings')
        for key in ('frequencies_hz', 'edge_um', 'thickness_um', 'via_merge_um', 'parallel', 'memory_mb', 'timeout_seconds',
                    'equal_current', 'uniform_sources', 'extra_argv', 'three_d_selector') + tuple(em_solver.profiles()):
            if key in effective and effective[key] not in (None, [], {}):
                value = effective[key]
                if key == 'frequencies_hz':
                    value = '{} points, {:g} .. {:g} Hz'.format(len(value), min(value), max(value)) if value else value
                self.kv(group, key, value, 'job_settings')
        if effective.get('timeout_seconds') is None and (job.get('resources') or {}).get('timeout_seconds') is not None:
            self.kv(group, 'timeout_seconds', job['resources']['timeout_seconds'], 'job_settings')
        submission = em_solver.submissions().get(execution.get('mode'))
        if submission:
            for key in ('command', 'account', 'queue', 'cpu', 'mem'):
                if execution.get(key) not in (None, ''):
                    self.kv(group, submission.prefix + ' ' + key, execution.get(key), 'job_settings')
        profile = em_solver.profiles().get(solver)
        tech_rows = ((solver + ' technology file', profile.tech_input),) if profile else ()
        for label, key in ((solver + ' executable', solver + '_executable'),) + tech_rows + (
                ('EMX process file', 'process_file'), ('strmout', 'strmout_executable'), ('cds.lib', 'cds_lib')):
            row = inputs.get(key)
            if row:
                self.path(label, row.get('path'), sources.get(key), candidate)
        found = job.get('process') or {}
        for name, key in (('EMX process file found by', 'found_by'), ('EMX process file status', 'status')):
            if found.get(key):
                self.kv(group, name, found[key], 'job_settings')
        tech_file = ((job.get(solver) or {}).get('settings') or {}).get('tech_file') if profile else None
        if tech_file and profile.tech_input not in inputs:
            self.warning('{0} technology file {1} does not exist on this host (it must exist where {0} runs)'.format(
                solver, tech_file), stage='setup', candidate=candidate)
        info = job.get('layer_map_info') or {}
        if info.get('path'):
            self.path('layer map (GDS stream)', info['path'], info.get('source'), candidate)
            for item in info.get('candidates') or []:
                self.path('layer map candidate', '{} ({} rows, found under {}, covers {} pin LPPs)'.format(
                    item['path'], item['rows'], item['root'], item.get('coverage', '?')), None, candidate)
        definitions = (job.get('ports') or {}).get('definitions') or []
        if definitions:
            self.info('ports: ' + ', '.join('{}={}'.format(d.get('solver_name'), d.get('label')) for d in definitions), stage='setup', candidate=candidate)
        self.path('run directory', job.get('run_dir'), None, candidate)
        self.path('logs directory', os.path.join(str(job.get('run_dir')), 'logs'), 'solver.log, stream.log, stream-console.log, setup.log', candidate)
        outputs = job.get('outputs') or {}
        self.path('GDS', outputs.get('gds'), 'strmout export', candidate)
        self.path('result (Touchstone)', outputs.get('touchstone'), None, candidate)
        self.path('run.sh', os.path.join(str(job.get('run_dir')), 'run.sh'), 'written at solve time' if execution.get('mode', 'local') != 'local' or solver != 'emx' else 'not used (EMX runs directly)', candidate)
        if submission and execution.get(submission.prefix + '_command'):
            prefix = submission.prefix
            self.path(prefix + ' command', execution[prefix + '_command'], None, candidate)
            self.path(prefix + ' executable', execution.get(prefix + '_executable'), sources.get(prefix + '_executable'), candidate)
        self.path('strmout command', ' '.join(job.get('stream_argv') or []), None, candidate)
        self.path('solver command', job.get('command_line'), None, candidate)
        for name, where in (('solver console', 'logs/solver.log'), ('strmout log', 'logs/stream.log'),
                            ('strmout console', 'logs/stream-console.log'), ('job record', 'job.json')):
            self.log_file(name, os.path.join(str(job.get('run_dir')), where), candidate)
        for warning in job.get('warnings') or []:
            self.warning(warning, stage='setup', candidate=candidate)

    def progress(self, completed, total, generation=None):
        self.line('INFO', 'progress {}/{}'.format(completed, '?' if total is None else total), stage='progress')

    def close(self, status, rows=(), output_dir=None, error=None, error_log=None):
        """The RESULT line, the JSON, and the line in the campaign root's flux_runs.tsv."""
        rows = list(rows)
        failed = [r for r in rows if r.get('status') != 'completed']
        first = failed[0] if failed else None
        stage = ((first or {}).get('failure') or {}).get('stage') if first else None
        if first:
            bad = [st for st in self.data['stages'] if st.get('candidate') == first.get('id')
                   and st.get('status') not in ('completed', 'ok', 'skipped')]
            if bad:                       # the stage that really failed (the first one), not the coarse failure class
                stage = bad[0]['stage']
        if error:
            stage = stage or 'campaign'
        look = None
        if first:
            look = first.get('log_path') or first.get('setup_log_path') or first.get('job_dir')
        look = error_log or look
        ok = status == 'completed'
        with self.lock:
            seconds = round(time.time() - self.started, 1)
            if error:
                self.line('ERROR', 'campaign error: ' + str(error), stage='campaign', see=error_log)
            text = 'RESULT: {} ({} of {} candidates completed, {} s)'.format(
                'SUCCESS' if ok else ('FAILED' if status in ('failed',) else status.upper()), len(rows) - len(failed), len(rows), seconds)
            if not ok:
                text += '; failed stage: {}'.format(stage or 'unknown')
                text += '; next, read: {}'.format(look or os.path.join(self.directory, LOG_NAME))
                if first:
                    text += ' (candidate {}: {})'.format(first.get('id'), str(first.get('error') or first.get('status'))[:300])
            self._emit('{} {:<7} {}'.format(_now(), 'INFO' if ok else 'ERROR', text))
            self.data['result'] = dict(status=status, ok=ok, failed_stage=stage, next_file=look, seconds=seconds,
                                       candidates=len(rows), failed=len(failed), error=str(error) if error else None, finished=_now())
        self._save_json()
        self._index(status, ok)
        return text

    def _index(self, status, ok):
        parent = os.path.dirname(self.directory.rstrip('/'))
        line = '\t'.join((_now(), self.directory, self.solver or '', 'success' if ok else status, str(self.run_id or ''))) + '\n'
        try:
            jobfiles.append(parent, INDEX_NAME, line, 0o644, owner='dir')
        except (OSError, ValueError) as exc:
            self.broken = str(exc)
            self.line('WARNING', 'could not append to {}/{}: {}'.format(parent, INDEX_NAME, exc), stage='index')


class _Phase:
    def __init__(self, log, stage, candidate, detail):
        self.log, self.stage, self.candidate, self.detail = log, stage, candidate, detail

    def __enter__(self):
        self.log.stage_begin(self.stage, self.candidate, self.detail)
        return self

    def __exit__(self, kind, value, trace):
        if kind is None:
            self.log.stage_end(self.stage, self.candidate)
        else:
            self.log.stage_end(self.stage, self.candidate, status='failed', error=str(value))
        return False


class NullRunLog:
    """Stands in until the run directory exists: every call is a no-op."""
    broken = None

    def __getattr__(self, name):
        if name.startswith('_'):
            raise AttributeError(name)
        return lambda *args, **kwargs: None

    def phase(self, *args, **kwargs):
        return _NullContext()


class _NullContext:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False
