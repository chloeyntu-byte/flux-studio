"""An external EM solver and server submission beside EMX.

This module only builds and parses: command lines (from the user's command templates), port lists, run.sh text,
result-file location and the user defaults.  Running (job directories, jobfiles, timeouts, cancel, logs, Touchstone
import) stays in emx_adapter.

External solver: Flux knows nothing about the tool.  The user writes its command line as a template with
placeholders (see COMMAND_PLACEHOLDERS); list placeholders ({ports}, {include}, {corners}, {temperatures}, {freqs})
are expanded with per-item formats, so any option spelling can be produced.  The Touchstone files it writes are found
with a result-file pattern (see RESULT_PLACEHOLDERS).

Server submission: the user writes the submission command of their own scheduler as a template with {script} (the
run.sh in the job directory) and optional {account} {queue} {cpu} {mem} {log}.  The command must wait until the job
has finished (an interactive / blocking submission), because Flux imports the result when it returns.
"""
import os
import re
import shlex
import shutil
import string

SOLVERS = ('emx', 'external')
RUN_MODES = ('local', 'server')
DEFAULT_EXTERNAL_LABEL = 'External solver'
MAX_POINTS = {'emx': 256, 'external': 1024}

# BEGIN USER DEFAULTS -----------------------------------------------------------------------------------------
# Values of your own site (command templates, technology file, key, submission account / queue / cpu / mem).  The
# public build ships this block empty; the environment variables / flux_config.sh lines below override each entry.
# See docs/FLUX_API.md, "External EM solver and server submission".
USER_DEFAULTS = {}
# END USER DEFAULTS -------------------------------------------------------------------------------------------

USER_ENVIRONMENT = dict(
    external_executable='FLUX_EXTERNAL_SOLVER',
    external_command='FLUX_EXTERNAL_SOLVER_COMMAND',
    external_result='FLUX_EXTERNAL_SOLVER_RESULT',
    external_label='FLUX_EXTERNAL_SOLVER_LABEL',
    external_tech_file='FLUX_EXTERNAL_SOLVER_TECH',
    external_key='FLUX_EXTERNAL_SOLVER_KEY',
    submit_command='FLUX_SUBMIT_COMMAND',
    submit_account='FLUX_SUBMIT_ACCOUNT',
    submit_queue='FLUX_SUBMIT_QUEUE',
    submit_cpu='FLUX_SUBMIT_CPU',
    submit_mem='FLUX_SUBMIT_MEM',
)


def user_default(name, environment=None):
    """Environment variable (flux_config.sh) first, then the code default of the user block, else ''."""
    environment = os.environ if environment is None else environment
    value = environment.get(USER_ENVIRONMENT[name])
    if value is not None and str(value).strip() != '':
        return str(value).strip()
    return str(USER_DEFAULTS.get(name, ''))


def external_label(value=None, environment=None):
    """Display name of the external solver: the setting, FLUX_EXTERNAL_SOLVER_LABEL, else 'External solver'."""
    value = str(value or '').strip() or user_default('external_label', environment)
    return value or DEFAULT_EXTERNAL_LABEL


def solver_label(solver, config=None):
    solver = solver_name(solver)
    if solver == 'emx':
        return 'EMX'
    return external_label(((config or {}).get('external') or {}).get('label'))


# Placeholders of the external solver command template.  Scalar values are shell-quoted when inserted; list values
# are built from their item formats (each item value shell-quoted) and joined with spaces; {options} is inserted as
# written (the "Options" field, the user's own extra arguments).
COMMAND_PLACEHOLDERS = {
    'exe': 'solver executable (setting, FLUX_EXTERNAL_SOLVER)',
    'gds': 'streamed layout file name in the job directory (layout.gds)',
    'top': 'top cell name',
    'tech': 'technology / configuration file of the solver',
    'key': 'licence or access key (may be blank)',
    'name': 'base name of the result (the top cell)',
    'outdir': 'job directory (absolute path; the command runs there)',
    'ports': 'every port, item format port_format ({name} {label})',
    'include': 'ports in the S-parameter output, item format include_format ({name} {label})',
    'nports': 'number of ports in the S-parameter output',
    'freqs': 'every frequency, item format freq_format ({hz} {ghz})',
    'fstart': 'sweep start (GHz)', 'fstep': 'sweep step (GHz)', 'fstop': 'sweep stop (GHz)',
    'sweep': 'sweep mode word',
    'corners': 'every corner, item format corner_format ({corner})',
    'temperatures': 'every temperature, item format temperature_format ({temperature})',
    'edge': 'edge (um)', 'thickness': 'thickness (um)', 'via': 'via merge (um)', 'parallel': 'parallel / threads',
    'equal_current': 'equal_current_flag when "Equal current" is checked, else nothing',
    'options': 'the Options field, inserted as written',
}
ITEM_FIELDS = dict(port_format=('name', 'label'), include_format=('name', 'label'), freq_format=('hz', 'ghz'),
                   corner_format=('corner',), temperature_format=('temperature',))
RESULT_PLACEHOLDERS = ('name', 'corner', 'temperature', 'n', 'nports')

EXTERNAL_DEFAULTS = dict(sweep_mode='linear', start_ghz=1.0, step_ghz=1.0, stop_ghz=100.0, edge_um=1.0, thickness_um=1.0,
                         via_merge_um=1.0, parallel=20, temperature_c=25.0, corners=('typical',), equal_current=False,
                         include_grounds=True, port_format='--port={name}={label}', include_format='--include={name}',
                         freq_format='{hz}', corner_format='--corner={corner}', temperature_format='--temperature={temperature}',
                         equal_current_flag='', result_pattern='{name}_{corner}_{temperature}_{n}.s{nports}p')
_WORD = re.compile(r'^[A-Za-z0-9_.@+-]+$')


def solver_name(value):
    value = 'emx' if value in (None, '') else value
    if value not in SOLVERS:
        raise ValueError('Unknown EM solver {!r}; use one of {}.'.format(value, ', '.join(SOLVERS)))
    return value


def max_points(solver):
    return MAX_POINTS[solver_name(solver)]


def _positive(config, field, default, label, integer=False):
    value = config.get(field, default)
    if isinstance(value, bool):
        raise ValueError('External solver {} must be a positive number.'.format(label))
    try:
        value = int(value) if integer and float(value) == int(float(value)) else float(value)
    except (TypeError, ValueError):
        raise ValueError('External solver {} must be a positive number.'.format(label))
    if integer and not isinstance(value, int):
        raise ValueError('External solver {} must be a positive integer.'.format(label))
    if value != value or value in (float('inf'),) or value <= 0:
        raise ValueError('External solver {} must be a positive finite number.'.format(label))
    return value


def external_grid_hz(start_ghz, step_ghz, stop_ghz):
    """Frequencies (Hz) of the start:step:stop sweep (GHz): the points the S file is expected to cover."""
    if step_ghz <= 0 or start_ghz <= 0 or stop_ghz < start_ghz:
        raise ValueError('External solver sweep needs 0 < start <= stop and a positive step (GHz).')
    count = int((stop_ghz - start_ghz) / step_ghz + 1e-9) + 1
    if count > MAX_POINTS['external']:
        raise ValueError('External solver sweep has {} points; at most {} are supported.'.format(count, MAX_POINTS['external']))
    return [float(round((start_ghz + i * step_ghz) * 1e9)) for i in range(count)]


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


def _fill(template, values):
    """Template text with every placeholder replaced by its (already quoted) value."""
    return ''.join(literal + (values[field] if field is not None else '')
                   for literal, field, _, _ in string.Formatter().parse(template))


def _items(value):
    if isinstance(value, str):
        return [t for t in re.split(r'[,\s]+', value.strip()) if t]
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _float_list(value, label):
    out = []
    for item in _items(value):
        try:
            number = float(item)
        except (TypeError, ValueError):
            raise ValueError('External solver {} must be numbers.'.format(label))
        if isinstance(item, bool) or number != number or abs(number) > 1000:
            raise ValueError('External solver {} must be finite numbers.'.format(label))
        if number not in out:
            out.append(number)
    if not out:
        raise ValueError('External solver needs at least one {}.'.format(label))
    return out


def _word_list(value, label):
    out = []
    for item in _items(value):
        item = str(item)
        if not re.fullmatch(r'[A-Za-z0-9.+-]+', item):
            raise ValueError('External solver {} must be a plain word (no underscore, space or quote): {!r}.'.format(label, item))
        if item not in out:
            out.append(item)
    if not out:
        raise ValueError('External solver needs at least one {}.'.format(label))
    return out


def _text(own, field, default, label):
    value = own.get(field)
    value = default if value is None else value
    if not isinstance(value, str) or '\x00' in value or '\n' in value:
        raise ValueError('External solver {} must be one line of text.'.format(label))
    return value.strip()


def resolve_external(config, environment=None):
    """Validated external-solver settings of a campaign config (shared names: edge_um, thickness_um, via_merge_um,
    parallel, equal_current, temperature_c; the rest under config['external'])."""
    config = dict(config or {})
    own = dict(config.get('external') or {})
    command = _text(own, 'command', user_default('external_command', environment), 'command template')
    if not command:
        raise ValueError('The external solver needs a command template: fill "Command template" or set FLUX_EXTERNAL_SOLVER_COMMAND.')
    used = template_fields(command, tuple(COMMAND_PLACEHOLDERS), 'external solver command template')
    try:
        shlex.split(_fill(command, {k: 'x' for k in COMMAND_PLACEHOLDERS}))
    except ValueError as exc:
        raise ValueError('Invalid external solver command template: {}'.format(exc)) from exc
    formats = {}
    for field, allowed in ITEM_FIELDS.items():
        formats[field] = _text(own, field, EXTERNAL_DEFAULTS[field], field.replace('_', ' '))
        template_fields(formats[field], allowed, field.replace('_', ' '))
    flag = _text(own, 'equal_current_flag', EXTERNAL_DEFAULTS['equal_current_flag'], 'equal-current flag')
    result = _text(own, 'result_pattern', user_default('external_result', environment) or EXTERNAL_DEFAULTS['result_pattern'],
                   'result file pattern')
    if 'nports' not in template_fields(result, RESULT_PLACEHOLDERS, 'result file pattern') or '/' in result:
        raise ValueError('The result file pattern must be a file name containing {nports}, e.g. {name}.s{nports}p.')
    tech = _text(own, 'tech_file', user_default('external_tech_file', environment), 'technology file')
    if 'tech' in used and not tech:
        raise ValueError('The command template uses {tech}: fill "Tech / config file" or set FLUX_EXTERNAL_SOLVER_TECH.')
    key = _text(own, 'key', user_default('external_key', environment), 'key')
    mode = str(own.get('sweep_mode', EXTERNAL_DEFAULTS['sweep_mode'])).strip()
    if not _WORD.match(mode):
        raise ValueError('External solver sweep mode must be a plain word such as linear.')
    start = _positive(own, 'start_ghz', EXTERNAL_DEFAULTS['start_ghz'], 'sweep start (GHz)')
    step = _positive(own, 'step_ghz', EXTERNAL_DEFAULTS['step_ghz'], 'sweep step (GHz)')
    stop = _positive(own, 'stop_ghz', EXTERNAL_DEFAULTS['stop_ghz'], 'sweep stop (GHz)')
    grid = external_grid_hz(start, step, stop)
    equal = config.get('equal_current', EXTERNAL_DEFAULTS['equal_current'])
    if not isinstance(equal, bool):
        raise ValueError('Equal current must be true or false.')
    temperatures = _float_list(config.get('temperature_c', EXTERNAL_DEFAULTS['temperature_c']), 'temperature (degrees C)')
    corners = _word_list(own.get('corners', EXTERNAL_DEFAULTS['corners']), 'corner')
    options = own.get('options', '')
    if not isinstance(options, str):
        raise ValueError('External solver options must be text.')
    try:
        shlex.split(options)
    except ValueError as exc:
        raise ValueError('Invalid external solver options: {}'.format(exc)) from exc
    include = own.get('include_grounds', EXTERNAL_DEFAULTS['include_grounds'])
    if not isinstance(include, bool):
        raise ValueError('External solver include_grounds must be true or false.')
    return dict(solver='external', label=external_label(own.get('label'), environment), command=command, placeholders=used,
                result_pattern=result, equal_current_flag=flag, tech_file=tech, key=key, sweep_mode=mode,
                start_ghz=start, step_ghz=step, stop_ghz=stop, frequencies_hz=grid,
                edge_um=_positive(config, 'edge_um', EXTERNAL_DEFAULTS['edge_um'], 'edge'),
                thickness_um=_positive(config, 'thickness_um', EXTERNAL_DEFAULTS['thickness_um'], 'thickness'),
                via_merge_um=_positive(config, 'via_merge_um', EXTERNAL_DEFAULTS['via_merge_um'], 'via merge'),
                parallel=_positive(config, 'parallel', EXTERNAL_DEFAULTS['parallel'], 'parallel', integer=True),
                equal_current=equal, temperature_c=temperatures[0], temperatures_c=temperatures, corners=corners,
                options=options.strip(), include_grounds=include, **formats)


def _num(value):
    return format(value, '.10g')


def external_ports(contract, include_grounds=True):
    """Port / include lists from an EMX port contract: the same P000... numbering and pin labels as EMX --port; every
    port (signals first, then the declared ground pins) is also in the output unless include_grounds is off, in
    which case only the signal ports are (the EMX --include rule)."""
    definitions = contract['definitions']
    ports = [(row['solver_name'], row['label']) for row in definitions]
    included = [row['solver_name'] for row in definitions if include_grounds or row.get('driven', True)]
    return ports, included


def _items_text(fmt, rows):
    return ' '.join(_fill(fmt, {k: shlex.quote(str(v)) for k, v in row.items()}) for row in rows)


def build_external_command(settings, executable, gds, top, name, ports, included, outdir='.'):
    """The shell command line of the external solver: the command template with its placeholders filled."""
    values = dict(
        exe=shlex.quote(executable or ''), gds=shlex.quote(gds), top=shlex.quote(top), tech=shlex.quote(settings['tech_file']),
        key=shlex.quote(settings['key']) if settings['key'] else '', name=shlex.quote(name), outdir=shlex.quote(str(outdir)),
        ports=_items_text(settings['port_format'], [dict(name=n, label=l) for n, l in ports]),
        include=_items_text(settings['include_format'], [dict(name=n, label=dict(ports).get(n, n)) for n in included]),
        nports=str(len(included)),
        freqs=_items_text(settings['freq_format'], [dict(hz=format(f, '.17g'), ghz=_num(f / 1e9))
                                                    for f in external_grid_hz(settings['start_ghz'], settings['step_ghz'], settings['stop_ghz'])]),
        fstart=_num(settings['start_ghz']), fstep=_num(settings['step_ghz']), fstop=_num(settings['stop_ghz']),
        sweep=shlex.quote(settings['sweep_mode']),
        corners=_items_text(settings['corner_format'], [dict(corner=c) for c in settings['corners']]),
        temperatures=_items_text(settings['temperature_format'], [dict(temperature=repr(float(t))) for t in settings['temperatures_c']]),
        edge=_num(settings['edge_um']), thickness=_num(settings['thickness_um']), via=_num(settings['via_merge_um']),
        parallel=str(settings['parallel']), equal_current=settings['equal_current_flag'] if settings['equal_current'] else '',
        options=settings['options'])
    return re.sub(r'[ \t]{2,}', ' ', _fill(settings['command'], values)).strip()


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

SUBMIT_PLACEHOLDERS = ('script', 'log', 'account', 'queue', 'cpu', 'mem')


def resolve_run(config, environment=None):
    """Execution mode of a campaign config: {'mode': 'local'} or the server fields (command template and the
    account, queue, cpu, mem it uses)."""
    run = dict((config or {}).get('run') or {})
    mode = run.get('mode', 'local')
    if mode not in RUN_MODES:
        raise ValueError('Run mode must be local or server.')
    if mode == 'local':
        return dict(mode='local')
    command = run.get('command')
    command = str(command if command not in (None, '') else user_default('submit_command', environment)).strip()
    if not command or '\n' in command or '\x00' in command:
        raise ValueError('Submit to server needs a submission command template: fill "Submit command" or set FLUX_SUBMIT_COMMAND.')
    used = template_fields(command, SUBMIT_PLACEHOLDERS, 'submission command template')
    if 'script' not in used:
        raise ValueError('The submission command template must contain {script} (the run.sh of the job).')
    result = dict(mode='server', command=command)
    for field, label in (('account', 'account'), ('queue', 'queue')):
        value = str(run.get(field) if run.get(field) is not None else user_default('submit_' + field, environment)).strip()
        if field in used and (not value or not re.fullmatch(r'[A-Za-z0-9_.@:+-]+', value)):
            raise ValueError('Server {} is used by the submission command and must be a plain word (set it in Run settings or {}).'.format(
                label, USER_ENVIRONMENT['submit_' + field]))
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
        submit_argv(result)
    except ValueError as exc:
        raise ValueError('Invalid submission command template: {}'.format(exc)) from exc
    return result


def _submit_text(run, script, log):
    values = dict(script=shlex.quote(script), log=shlex.quote(log))
    for field in ('account', 'queue', 'cpu', 'mem'):
        values[field] = shlex.quote(str(run.get(field) if run.get(field) is not None else ''))
    return _fill(run['command'], values)


def submit_program(run):
    """First word of the submission command (the scheduler client), or ''."""
    try:
        words = shlex.split(_submit_text(run, './run.sh', 'run.log'))
    except ValueError:
        return ''
    return words[0] if words else ''


def submit_argv(run, executable=None, script='./run.sh', log='run.log'):
    """Argument vector of the submission command; ``executable`` (a resolved path) replaces its first word."""
    argv = shlex.split(_submit_text(run, script, log))
    if not argv:
        raise ValueError('The submission command is empty.')
    if executable:
        argv[0] = executable
    return argv


def submit_line(run, executable=None, script='./run.sh', log='run.log'):
    """The equivalent shell command (what the user would type in the job directory); Flux itself does not background it."""
    return shell_line(submit_argv(run, executable, script, log)) + ' 2>&1 |tee {} &'.format(log)


def parallel_warning(parallel, run):
    """A hint (not an error) when the solver's parallel setting exceeds the cpu requested from the server."""
    if run.get('mode') == 'server' and isinstance(parallel, int) and run.get('cpu') and parallel > run['cpu']:
        return 'parallel ({}) is larger than the server cpu request ({}); the solver may oversubscribe the allocation.'.format(
            parallel, run['cpu'])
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
                  pattern=EXTERNAL_DEFAULTS['result_pattern']):
    """Find the Touchstones the external solver wrote, by the result-file ``pattern`` (default
    NAME_<corner>_<temperature>_<n>.s<N>p: one file per corner/temperature combination, n counting from 0).  The
    temperature is compared as a number (25, 25.0 and 25.00 are the same), the corner without regard to case; a
    pattern without {corner} / {temperature} does not filter by them.  Returns dict(path, ports, how, others,
    results) with ``results`` = every match as dict(path, ports, corner, temperature_c, n), n ascending; ``path`` is
    the n = 0 (lowest n) file.  Falls back to NAME.s<N>p / NAME*.s<N>p (work_dir, then one level below).  Nothing
    found raises FileNotFoundError naming the files that are really there."""
    work_dir = str(work_dir)
    wanted_c = {c.lower() for c in corners}
    wanted_t = [float(t) for t in temperatures]
    regex = result_regex(pattern, name)
    groups = regex.groupindex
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
            return dict(path=results[0]['path'], ports=results[0]['ports'], how='pattern',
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
    raise FileNotFoundError('The external solver produced no Touchstone named {} (pattern {!r}, corner {}, temperature {} C), '
                            'nor {}.s*p / {}*.s*p, in {}. Files there: {}.'.format(
                                pattern.replace('{name}', name), pattern, '/'.join(corners), '/'.join('%g' % t for t in wanted_t),
                                name, name, work_dir, _listing(work_dir)))
