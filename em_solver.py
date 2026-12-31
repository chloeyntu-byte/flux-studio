"""EM solvers beside EMX, and server submission.

This module only builds and parses: command lines, port lists, run.sh text, result-file location and the site
defaults.  Running (job directories, jobfiles, timeouts, cancel, logs, Touchstone import) stays in emx_adapter.

The solvers are 'emx' (built in) and any number of solver profiles; the ways to run on a server are submission
profiles.  A profile is a module of ``solver_profiles/`` with a ``PROFILE`` (a :class:`SolverProfile`) or a
``SUBMISSION`` (a :class:`Submission`).  A profile whose file is absent does not exist for Flux, so this module must
not name any of them.

Server submission with your own scheduler (run mode 'server'): the submission command is a template with {script}
(the run.sh in the job directory) and optional {account} {queue} {cpu} {mem} {log}.  The command must wait until the
job has finished (an interactive / blocking submission), because Flux imports the result when it returns.

Site values: a setting on the page, else the environment (flux_config.sh), else flux_site.json beside this file,
else empty.
"""
from collections import OrderedDict
import importlib
import json
import logging
import os
from pathlib import Path
import pkgutil
import re
import shlex
import shutil
import string

LOG = logging.getLogger(__name__)

SITE_FILE = Path(__file__).resolve().parent / 'flux_site.json'
SUBMIT_ENVIRONMENT = dict(submit_command='FLUX_SUBMIT_COMMAND', submit_account='FLUX_SUBMIT_ACCOUNT',
                          submit_queue='FLUX_SUBMIT_QUEUE', submit_cpu='FLUX_SUBMIT_CPU', submit_mem='FLUX_SUBMIT_MEM')
SUBMIT_PLACEHOLDERS = ('script', 'log', 'account', 'queue', 'cpu', 'mem')
RESULT_PLACEHOLDERS = ('name', 'corner', 'temperature', 'n', 'nports')
DEFAULT_RESULT_PATTERN = '{name}_{corner}_{temperature}_{n}.s{nports}p'
EMX_MAX_POINTS = 256
PLAIN_WORD = re.compile(r'^[A-Za-z0-9_.@+-]+$')


# ---------------------------------------------------------------------------------------------------------------
# profiles

_registry = None


def _load():
    global _registry
    if _registry is None:
        import solver_profiles
        solvers, submissions = [], [ServerSubmission()]
        for info in pkgutil.iter_modules(solver_profiles.__path__):
            module = importlib.import_module('solver_profiles.' + info[1])
            if hasattr(module, 'PROFILE'):
                solvers.append(module.PROFILE)
            if hasattr(module, 'SUBMISSION'):
                submissions.append(module.SUBMISSION)
        _registry = (OrderedDict((p.name, p) for p in sorted(solvers, key=lambda p: (p.order, p.name))),
                     OrderedDict((s.mode, s) for s in sorted(submissions, key=lambda s: (s.order, s.mode))))
    return _registry


def profiles():
    """Solver profiles by name, in page order ('emx' is built in and not one of them)."""
    return _load()[0]


def submissions():
    """Submission profiles by run mode, in page order."""
    return _load()[1]


def profile(name):
    return profiles()[solver_name(name)]


def solvers():
    return ('emx',) + tuple(profiles())


def run_modes():
    return ('local',) + tuple(submissions())


def _offered(items, name, current, environment):
    """Names worth showing: a tool-specific entry always, the generic one (``name``) only when its command is configured or
    it is in use; the generic server submission also when nothing specific is there."""
    generic = {'external': 'external_command', 'server': 'submit_command'}[name]
    return tuple(item for item in items if item != name or name == 'server' and len(items) == 1 or item == current or user_default(generic, environment))


def offered_solvers(current=None, environment=None):
    return ('emx',) + _offered(tuple(profiles()), 'external', current, environment)


def offered_run_modes(current=None, environment=None):
    return ('local',) + _offered(tuple(submissions()), 'server', current, environment)


def stages():
    """Job stage names that run a solver: 'emx', every profile and every submission."""
    return ('emx',) + tuple(profiles()) + tuple(s.prefix for s in submissions().values())


def solver_name(value):
    value = 'emx' if value in (None, '') else value
    if value not in solvers():
        raise ValueError('Unknown EM solver {!r}; use one of {}.'.format(value, ', '.join(solvers())))
    return value


def solver_label(solver, config=None):
    """Display name of a solver; ``config`` is a campaign / job config that may carry the profile's own settings."""
    solver = solver_name(solver)
    if solver == 'emx':
        return 'EMX'
    return profiles()[solver].label((config or {}).get(solver))


def max_points(solver):
    solver = solver_name(solver)
    return EMX_MAX_POINTS if solver == 'emx' else profiles()[solver].max_points


# ---------------------------------------------------------------------------------------------------------------
# site values


def environment_names():
    """Site setting name -> environment variable, of the core and of every profile."""
    names = dict(SUBMIT_ENVIRONMENT)
    for item in list(profiles().values()) + list(submissions().values()):
        names.update(item.environment)
    return names


def site_values():
    """The settings of flux_site.json; {} without the file.  A broken file is reported and ignored: the settings it
    should give are then asked for by name."""
    try:
        with open(str(SITE_FILE), 'r', encoding='utf-8') as stream:
            values = json.load(stream)
        if not isinstance(values, dict):
            raise ValueError('not a JSON object')
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        LOG.warning('%s ignored: %s', SITE_FILE, exc)
        return {}
    return values


def user_default(name, environment=None):
    """Environment variable (flux_config.sh) first, then flux_site.json, else ''."""
    environment = os.environ if environment is None else environment
    value = environment.get(environment_names()[name])
    if value is not None and str(value).strip() != '':
        return str(value).strip()
    value = site_values().get(name)
    return '' if value is None else str(value)


# ---------------------------------------------------------------------------------------------------------------
# settings


def positive(title, config, field, default, label, integer=False):
    value = config.get(field, default)
    if isinstance(value, bool):
        raise ValueError('{} {} must be a positive number.'.format(title, label))
    try:
        value = int(value) if integer and float(value) == int(float(value)) else float(value)
    except (TypeError, ValueError):
        raise ValueError('{} {} must be a positive number.'.format(title, label))
    if integer and not isinstance(value, int):
        raise ValueError('{} {} must be a positive integer.'.format(title, label))
    if value != value or value in (float('inf'),) or value <= 0:
        raise ValueError('{} {} must be a positive finite number.'.format(title, label))
    return value


def _items(value):
    if isinstance(value, str):
        return [t for t in re.split(r'[,\s]+', value.strip()) if t]
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _float_list(title, value, label):
    out = []
    for item in _items(value):
        try:
            number = float(item)
        except (TypeError, ValueError):
            raise ValueError('{} {} must be numbers.'.format(title, label))
        if isinstance(item, bool) or number != number or abs(number) > 1000:
            raise ValueError('{} {} must be finite numbers.'.format(title, label))
        if number not in out:
            out.append(number)
    if not out:
        raise ValueError('{} needs at least one {}.'.format(title, label))
    return out


def _word_list(title, value, label):
    out = []
    for item in _items(value):
        item = str(item)
        if not re.fullmatch(r'[A-Za-z0-9.+-]+', item):
            raise ValueError('{} {} must be a plain word (no underscore, space or quote): {!r}.'.format(title, label, item))
        if item not in out:
            out.append(item)
    if not out:
        raise ValueError('{} needs at least one {}.'.format(title, label))
    return out


def number_text(value):
    return format(value, '.10g')


class SolverProfile:
    """One solver beside EMX.  Its settings live under ``config[name]``; the accuracy, parallel, temperature and
    equal-current settings are shared with EMX and sit in ``config`` itself."""

    name = ''                   # solver name in configs and records
    title = ''                  # name in messages and on the page
    order = 50                  # position in the page's solver switch
    max_points = 1024
    program = ''                # tool looked up on PATH; '' when the settings name the program
    environment = {}            # site setting -> environment variable; '<name>_executable' and ``tech_input`` among them
    tech_input = ''             # key of the technology file in a job's inputs and tool_sources
    defaults = {}               # sweep_mode, start_ghz, step_ghz, stop_ghz, edge_um, thickness_um, via_merge_um, ...
    result_pattern = DEFAULT_RESULT_PATTERN

    # page (emx_page); see solver_profiles/external.py for a profile that uses every hook
    label_var = None            # page variable that renames the solver
    page_defaults = {}          # values of the fields shared with EMX when this solver is chosen first
    sweep_modes = ('adaptive',)
    accuracy_options = ('', '', '')
    equal_note = ''
    key_label = 'Key'
    extra_label = 'Extra solver options'
    tech_label = 'Tech file'
    program_label = ''
    tech_title = ''             # title of the technology file dialog
    discovery_text = ''
    discrete_help = ''          # non-empty: the Frequency tab offers "Always solve at" (variable 'discrete')
    command_fields = ()         # (variable, label, config key, one-line help) of an editable command
    item_fields = ()            # the same, folded away as "Item formats"

    def label(self, own=None, environment=None):
        return self.title

    def page_values(self):
        """Initial values of the page variables only profiles use.  'techfile', 'key', 'temperature' and 'corner' are
        shown by several profiles, and each keeps its own values."""
        return {}

    def page_settings(self, get, include_grounds):
        """``config[name]`` from the page variables, as typed (no number conversion)."""
        raise NotImplementedError

    def page_problem(self, get):
        """What still has to be filled in, or None."""
        return None

    def preview_program(self, get):
        return self.program

    def tool(self, explicit, environment, search_path, remote):
        """Fields discover_config adds for the solver program."""
        key = self.name + '_executable'
        return {key: find_tool(self.program, explicit.get(key), environment.get(self.environment[key]), search_path)}

    def resolve(self, config, environment=None):
        """Validated settings of a campaign config."""
        raise NotImplementedError

    def common_settings(self, config, own):
        """The settings every profile has: sweep grid, shared accuracy fields, temperatures and corners."""
        title, defaults = self.title, self.defaults
        mode = str(own.get('sweep_mode', defaults['sweep_mode'])).strip()
        if not PLAIN_WORD.match(mode):
            raise ValueError('{} sweep mode must be a plain word such as {}.'.format(title, defaults['sweep_mode']))
        start = positive(title, own, 'start_ghz', defaults['start_ghz'], 'sweep start (GHz)')
        step = positive(title, own, 'step_ghz', defaults['step_ghz'], 'sweep step (GHz)')
        stop = positive(title, own, 'stop_ghz', defaults['stop_ghz'], 'sweep stop (GHz)')
        grid = self.grid_hz(start, step, stop)
        equal = config.get('equal_current', defaults['equal_current'])
        if not isinstance(equal, bool):
            raise ValueError('Equal current must be true or false.')
        temperatures = _float_list(title, config.get('temperature_c', defaults['temperature_c']), 'temperature (degrees C)')
        corners = _word_list(title, own.get('corners', defaults['corners']), 'corner')
        include = own.get('include_grounds', defaults['include_grounds'])
        if not isinstance(include, bool):
            raise ValueError('{} include_grounds must be true or false.'.format(title))
        shared = {key: positive(title, config, key, defaults[key], label, integer=key == 'parallel')
                  for key, label in (('edge_um', 'edge'), ('thickness_um', 'thickness'), ('via_merge_um', 'via merge'),
                                     ('parallel', 'parallel'))}
        return dict(shared, solver=self.name, sweep_mode=mode, start_ghz=start, step_ghz=step, stop_ghz=stop, frequencies_hz=grid,
                    equal_current=equal, temperature_c=temperatures[0], temperatures_c=temperatures, corners=corners,
                    include_grounds=include)

    def grid_hz(self, start_ghz, step_ghz, stop_ghz):
        """Frequencies (Hz) of the start:step:stop sweep (GHz): the points the S file is expected to cover."""
        if step_ghz <= 0 or start_ghz <= 0 or stop_ghz < start_ghz:
            raise ValueError('{} sweep needs 0 < start <= stop and a positive step (GHz).'.format(self.title))
        count = int((stop_ghz - start_ghz) / step_ghz + 1e-9) + 1
        if count > self.max_points:
            raise ValueError('{} sweep has {} points; at most {} are supported.'.format(self.title, count, self.max_points))
        return [float(round((start_ghz + i * step_ghz) * 1e9)) for i in range(count)]

    def executable(self, settings, config, run_mode):
        """(program for the command line, whether it is a local file to check, warning or None)."""
        path = config.get(self.name + '_executable')
        if path:
            return path, True, None
        if run_mode == 'local':
            raise ValueError('{} executable is unavailable: set {}, put {} on PATH or fill it in the settings.'.format(
                self.title, self.environment[self.name + '_executable'], self.program))
        return self.program, False, '{0} was not found here; run.sh calls "{0}" and the server environment must provide it.'.format(self.program)

    def command(self, settings, executable, gds, top, name, ports, included, outdir='.'):
        """(shell command line for run.sh, its words for the record)."""
        raise NotImplementedError

    def ground_note(self, include_grounds, count):
        """Warning of a job that has ground pins."""
        raise NotImplementedError

    def record_extras(self, settings):
        """More fields of the job record."""
        return {}


def solver_ports(contract, include_grounds=True):
    """Port / include lists from an EMX port contract: the same P000... numbering and pin labels as EMX --port; every
    port (signals first, then the declared ground pins) is also in the output unless include_grounds is off, in
    which case only the signal ports are (the EMX --include rule)."""
    definitions = contract['definitions']
    ports = [(row['solver_name'], row['label']) for row in definitions]
    included = [row['solver_name'] for row in definitions if include_grounds or row.get('driven', True)]
    return ports, included


# ---------------------------------------------------------------------------------------------------------------
# command text


def template_fields(template, allowed, label):
    """Placeholder names of a template; unknown names, positional or formatted fields are errors."""
    names = []
    try:
        parsed = list(string.Formatter().parse(template))
    except ValueError as exc:
        raise ValueError('Invalid {}: {} (write literal braces as {{{{ and }}}}).'.format(label, exc)) from exc
    for _, field, spec, conversion in parsed:
        if field is None:
            continue
        if field not in allowed or spec or conversion:
            raise ValueError('Unknown placeholder {{{}}} in the {}; use {}.'.format(
                field, label, ', '.join('{' + a + '}' for a in allowed)))
        names.append(field)
    return names


def fill_template(template, values):
    """Template text with every placeholder replaced by its (already quoted) value."""
    return ''.join(literal + (values[field] if field is not None else '')
                   for literal, field, _, _ in string.Formatter().parse(template))


def command_argv(line):
    """The words of a command line (the record of what runs; pipes and redirections stay as words)."""
    try:
        return shlex.split(line)
    except ValueError:
        return [line]


def shell_line(argv):
    """Shell text of an argument vector."""
    return ' '.join(shlex.quote(token) for token in argv)


def run_script_text(command_line):
    """run.sh: pipefail (so a solver failure is not hidden by a filter piped after it) and the full solver command."""
    return '#!/bin/bash\nset -o pipefail\n' + command_line.rstrip('\n') + '\n'


# ---------------------------------------------------------------------------------------------------------------
# server submission


class Submission:
    """One way to run run.sh on a server.  ``mode`` is config['run']['mode']; ``prefix`` names the stage, the
    executable setting and the record fields (<prefix>_executable / _argv / _command)."""

    mode = ''
    prefix = ''
    order = 50
    program_name = None         # default program; None: the first word of the template
    executable_variable = None  # environment variable naming the program
    environment = {}
    where = ''                  # ", running X solver<where>" in progress messages

    # page (emx_page)
    radio_text = ''
    cpu_name = ''               # "... larger than the <cpu_name> cpu request"
    fields = ()                 # (field, label, unit, one-line help) -> page variable <prefix>_<field>

    def resolve(self, run, environment=None):
        raise NotImplementedError

    def template(self, run):
        raise NotImplementedError

    def _text(self, run, script, log):
        values = dict(script=shlex.quote(script), log=shlex.quote(log))
        for field in ('account', 'queue', 'cpu', 'mem'):
            values[field] = shlex.quote(str(run.get(field) if run.get(field) is not None else ''))
        return fill_template(self.template(run), values)

    def program(self, run):
        """First word of the submission command (the scheduler client), or ''."""
        try:
            words = shlex.split(self._text(run, './run.sh', 'run.log'))
        except ValueError:
            return ''
        return words[0] if words else ''

    def argv(self, run, executable=None, script='./run.sh', log='run.log'):
        """Argument vector of the submission command; ``executable`` (a resolved path) replaces its first word."""
        argv = shlex.split(self._text(run, script, log))
        if not argv:
            raise ValueError('The submission command is empty.')
        if executable:
            argv[0] = executable
        return argv

    def line(self, run, executable=None, script='./run.sh', log='run.log'):
        """The equivalent shell command (what the user would type in the job directory); Flux does not background it."""
        return shell_line(self.argv(run, executable, script, log)) + ' 2>&1 |tee {} &'.format(log)

    def find(self, run, environment, search_path):
        """The submission program of this machine, or None."""
        given = environment.get(self.executable_variable) if self.executable_variable else None
        return find_tool(self.program_name, run.get(self.prefix + '_executable'), given, search_path)


class ServerSubmission(Submission):
    """The user's own scheduler, described by a command template."""

    mode = 'server'
    prefix = 'submit'
    order = 90
    environment = SUBMIT_ENVIRONMENT
    where = ' on the server'
    radio_text = 'On the server'
    cpu_name = 'server'
    fields = (('command', 'Submit command', '', 'Your scheduler\'s blocking submit command. {script} is required; {account} {queue} {cpu} {mem} {log} are optional.'),
              ('account', 'Account', '', '{account}'), ('queue', 'Queue', '', '{queue}'),
              ('cpu', 'CPUs to request', '', '{cpu}'), ('mem', 'Memory to request', '', '{mem}'))

    def resolve(self, run, environment=None):
        command = run.get('command')
        command = str(command if command not in (None, '') else user_default('submit_command', environment)).strip()
        if not command or '\n' in command or '\x00' in command:
            raise ValueError('Submit to server needs a submission command template: fill "Submit command" or set FLUX_SUBMIT_COMMAND.')
        used = template_fields(command, SUBMIT_PLACEHOLDERS, 'submission command template')
        if 'script' not in used:
            raise ValueError('The submission command template must contain {script} (the run.sh of the job).')
        result = dict(mode=self.mode, command=command)
        for field in ('account', 'queue'):
            value = str(run.get(field) if run.get(field) is not None else user_default('submit_' + field, environment)).strip()
            if field in used and (not value or not re.fullmatch(r'[A-Za-z0-9_.@:+-]+', value)):
                raise ValueError('Server {} is used by the submission command and must be a plain word (set it in Run settings or {}).'.format(
                    field, SUBMIT_ENVIRONMENT['submit_' + field]))
            result[field] = value
        for field in ('cpu', 'mem'):
            raw = run.get(field) if run.get(field) not in (None, '') else user_default('submit_' + field, environment)
            if str(raw).strip() == '' and field not in used:
                result[field] = None
                continue
            try:
                value = int(str(raw).strip())
            except ValueError:
                raise ValueError('Server {} must be a positive integer.'.format(field))
            if value < 1:
                raise ValueError('Server {} must be a positive integer.'.format(field))
            result[field] = value
        try:
            self.argv(result)
        except ValueError as exc:
            raise ValueError('Invalid submission command template: {}'.format(exc)) from exc
        return result

    def template(self, run):
        return run['command']

    def find(self, run, environment, search_path):
        program = self.program(self.resolve(run, environment))
        return find_tool(program, run.get('submit_executable'), None, search_path)


def resolve_run(config, environment=None):
    """Execution mode of a campaign config: {'mode': 'local'} or the fields of the chosen submission profile."""
    run = dict((config or {}).get('run') or {})
    mode = run.get('mode', 'local')
    if mode not in run_modes():
        raise ValueError('Run mode must be one of {}.'.format(', '.join(run_modes())))
    if mode == 'local':
        return dict(mode='local')
    return submissions()[mode].resolve(run, environment)


def submit_program(run):
    return submissions()[run['mode']].program(run)


def submit_argv(run, executable=None, script='./run.sh', log='run.log'):
    return submissions()[run['mode']].argv(run, executable, script, log)


def submit_line(run, executable=None, script='./run.sh', log='run.log'):
    return submissions()[run['mode']].line(run, executable, script, log)


def parallel_warning(parallel, run):
    """A hint (not an error) when the solver's parallel setting exceeds the cpu requested from the server."""
    if run.get('mode', 'local') != 'local' and isinstance(parallel, int) and run.get('cpu') and parallel > run['cpu']:
        return 'parallel ({}) is larger than the {} cpu request ({}); the solver may oversubscribe the allocation.'.format(
            parallel, submissions()[run['mode']].cpu_name, run['cpu'])
    return None


# ---------------------------------------------------------------------------------------------------------------
# tools and results


def find_tool(name, explicit=None, from_environment=None, search_path=None):
    """Explicit setting, then the environment value, then ``name`` on PATH.  An explicit value naming a path that is
    not an executable file is an error; nothing found returns None."""
    for value, origin in ((explicit, 'setting'), (from_environment, 'environment')):
        if value:
            if '/' in value:
                path = os.path.expanduser(value)
                if not (os.path.isfile(path) and os.access(path, os.X_OK)):
                    raise ValueError('{} executable is unavailable: {} ({}).'.format(name or 'The', value, origin))
                return path
            found = shutil.which(value, path=search_path)
            if not found:
                raise ValueError('{} executable is unavailable: {} ({}; PATH searched).'.format(name or 'The', value, origin))
            return found
    return shutil.which(name, path=search_path) if name else None


def _listing(directory, limit=60):
    rows = []
    for root, dirs, files in os.walk(str(directory)):
        depth = len(os.path.relpath(root, str(directory)).split(os.sep)) if root != str(directory) else 0
        if depth >= 2:
            dirs[:] = []
        dirs.sort()
        for name in sorted(files):
            rows.append(os.path.relpath(os.path.join(root, name), str(directory)))
    shown = rows[:limit]
    return ', '.join(shown) + (' ... ({} more)'.format(len(rows) - limit) if len(rows) > limit else '') if rows else '(empty)'


def _temperature(text):
    try:
        return float(text)
    except ValueError:
        return None


_RESULT_GROUPS = dict(corner=r'(?P<corner>.+?)', temperature=r'(?P<temperature>-?\d+(?:\.\d*)?)', n=r'(?P<n>\d+)',
                      nports=r'(?P<nports>\d+)')


def result_regex(pattern, name):
    """Regular expression of a result-file pattern: {name} literal, {corner} {temperature} {n} {nports} captured,
    ``*`` any text, everything else literal; case-insensitive."""
    template_fields(pattern, RESULT_PLACEHOLDERS, 'result file pattern')
    parts = []
    for literal, field, _, _ in string.Formatter().parse(pattern):
        parts.append('.*?'.join(re.escape(piece) for piece in literal.split('*')))
        if field == 'name':
            parts.append(re.escape(name))
        elif field is not None:
            group = _RESULT_GROUPS[field]
            parts.append(group if '(?P<' + field + '>' not in ''.join(parts) else '(?P={})'.format(field))
    return re.compile('^' + ''.join(parts) + '$', re.I)


def locate_sparam(work_dir, name, port_count=None, corners=('typical',), temperatures=(25.0,),
                  pattern=DEFAULT_RESULT_PATTERN, solver='The external solver'):
    """Find the Touchstones a solver wrote, by the result-file ``pattern`` (default NAME_<corner>_<temperature>_<n>.s<N>p:
    one file per corner/temperature combination, n counting from 0).  The temperature is compared as a number
    (25, 25.0 and 25.00 are the same), the corner without regard to case; a pattern without {corner} / {temperature}
    does not filter by them.  Returns dict(path, ports, how, others, results) with ``results`` = every match as
    dict(path, ports, corner, temperature_c, n), n ascending; ``path`` is the n = 0 (lowest n) file.  Falls back to
    NAME.s<N>p / NAME*.s<N>p (work_dir, then one level below).  Nothing found raises FileNotFoundError naming the
    files that are really there."""
    work_dir = str(work_dir)
    wanted_c = {c.lower() for c in corners}
    wanted_t = [float(t) for t in temperatures]
    regex = result_regex(pattern, name)
    groups = regex.groupindex
    matched = 'corner/temperature/n' if pattern == DEFAULT_RESULT_PATTERN else 'pattern'
    folders = [work_dir] + sorted(os.path.join(work_dir, d) for d in os.listdir(work_dir)
                                  if os.path.isdir(os.path.join(work_dir, d)) and not os.path.islink(os.path.join(work_dir, d)))
    for folder in folders:
        results = []
        for n in sorted(os.listdir(folder)):
            m = regex.match(n)
            if not m or not os.path.isfile(os.path.join(folder, n)):
                continue
            corner = m.group('corner') if 'corner' in groups else None
            temperature = _temperature(m.group('temperature')) if 'temperature' in groups else None
            if corner is not None and corner.lower() not in wanted_c:
                continue
            if 'temperature' in groups and (temperature is None or not any(abs(temperature - t) < 1e-9 for t in wanted_t)):
                continue
            results.append(dict(path=os.path.join(folder, n), ports=int(m.group('nports')), corner=corner,
                                temperature_c=temperature, n=int(m.group('n')) if 'n' in groups else 0))
        if results:
            results.sort(key=lambda r: (r['n'], r['path']))
            return dict(path=results[0]['path'], ports=results[0]['ports'], how=matched,
                        others=[r['path'] for r in results[1:]], results=results)
    stem = '^' + re.escape(name)
    tiers = (('exact', stem + r'\.s(\d+)p$', 0), ('case-insensitive', stem + r'\.s(\d+)p$', re.I),
             ('prefix', stem + r'.*\.s(\d+)p$', re.I))
    for how, tier, flags in tiers:
        tier = re.compile(tier, flags)
        for folder in folders:
            found = sorted((os.path.join(folder, n) for n in os.listdir(folder)
                            if tier.match(n) and not regex.match(n) and os.path.isfile(os.path.join(folder, n))),
                           key=lambda p: (-(int(re.search(r'\.s(\d+)p$', p, re.I).group(1)) == port_count) if port_count else 0,
                                          -os.path.getmtime(p), p))
            if found:
                ports = int(re.search(r'\.s(\d+)p$', found[0], re.I).group(1))
                return dict(path=found[0], ports=ports, how=how, others=found[1:],
                            results=[dict(path=found[0], ports=ports, corner=None, temperature_c=None, n=0)])
    shown = fill_template(pattern, dict(name=name, corner='<corner>', temperature='<temperature>', n='<n>', nports='<nports>'))
    raise FileNotFoundError('{} produced no Touchstone named {} (pattern {!r}, corner {}, temperature {} C), then {}.s*p and '
                            '{}*.s*p, in {}. Files there: {}.'.format(solver, name, shown, '/'.join(corners),
                                                                      '/'.join('%g' % t for t in wanted_t), name, name, work_dir,
                                                                      _listing(work_dir)))
