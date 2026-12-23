"""External solver: Flux knows nothing about the tool.  The user writes its command line as a template with
placeholders (see COMMAND_PLACEHOLDERS); list placeholders ({ports}, {include}, {corners}, {temperatures}, {freqs})
are expanded with per-item formats, so any option spelling can be produced.  The Touchstone files it writes are found
with a result-file pattern (see em_solver.RESULT_PLACEHOLDERS).
"""
import re
import shlex

import em_solver
from em_solver import fill_template, number_text, template_fields

DEFAULT_LABEL = 'External solver'

# Scalar values are shell-quoted when inserted; list values are built from their item formats (each item value
# shell-quoted) and joined with spaces; {options} is inserted as written (the "Options" field).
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

DEFAULTS = dict(sweep_mode='linear', start_ghz=1.0, step_ghz=1.0, stop_ghz=100.0, edge_um=1.0, thickness_um=1.0,
                via_merge_um=1.0, parallel=20, temperature_c=25.0, corners=('typical',), equal_current=False,
                include_grounds=True, port_format='--port={name}={label}', include_format='--include={name}',
                freq_format='{hz}', corner_format='--corner={corner}', temperature_format='--temperature={temperature}',
                equal_current_flag='', result_pattern=em_solver.DEFAULT_RESULT_PATTERN)


def external_label(value=None, environment=None):
    """Display name of the external solver: the setting, FLUX_EXTERNAL_SOLVER_LABEL, else 'External solver'."""
    value = str(value or '').strip() or em_solver.user_default('external_label', environment)
    return value or DEFAULT_LABEL


def _text(own, field, default, label):
    value = own.get(field)
    value = default if value is None else value
    if not isinstance(value, str) or '\x00' in value or '\n' in value:
        raise ValueError('External solver {} must be one line of text.'.format(label))
    return value.strip()


def resolve_external(config, environment=None):
    """Validated external-solver settings of a campaign config (shared names: edge_um, thickness_um, via_merge_um,
    parallel, equal_current, temperature_c; the rest under config['external'])."""
    return PROFILE.resolve(config, environment)


def external_grid_hz(start_ghz, step_ghz, stop_ghz):
    return PROFILE.grid_hz(start_ghz, step_ghz, stop_ghz)


def _items_text(fmt, rows):
    return ' '.join(fill_template(fmt, {k: shlex.quote(str(v)) for k, v in row.items()}) for row in rows)


def build_external_command(settings, executable, gds, top, name, ports, included, outdir='.'):
    """The shell command line of the external solver: the command template with its placeholders filled."""
    values = dict(
        exe=shlex.quote(executable or ''), gds=shlex.quote(gds), top=shlex.quote(top), tech=shlex.quote(settings['tech_file']),
        key=shlex.quote(settings['key']) if settings['key'] else '', name=shlex.quote(name), outdir=shlex.quote(str(outdir)),
        ports=_items_text(settings['port_format'], [dict(name=n, label=l) for n, l in ports]),
        include=_items_text(settings['include_format'], [dict(name=n, label=dict(ports).get(n, n)) for n in included]),
        nports=str(len(included)),
        freqs=_items_text(settings['freq_format'], [dict(hz=format(f, '.17g'), ghz=number_text(f / 1e9)) for f in
                                                    external_grid_hz(settings['start_ghz'], settings['step_ghz'], settings['stop_ghz'])]),
        fstart=number_text(settings['start_ghz']), fstep=number_text(settings['step_ghz']), fstop=number_text(settings['stop_ghz']),
        sweep=shlex.quote(settings['sweep_mode']),
        corners=_items_text(settings['corner_format'], [dict(corner=c) for c in settings['corners']]),
        temperatures=_items_text(settings['temperature_format'], [dict(temperature=repr(float(t))) for t in settings['temperatures_c']]),
        edge=number_text(settings['edge_um']), thickness=number_text(settings['thickness_um']), via=number_text(settings['via_merge_um']),
        parallel=str(settings['parallel']), equal_current=settings['equal_current_flag'] if settings['equal_current'] else '',
        options=settings['options'])
    return re.sub(r'[ \t]{2,}', ' ', fill_template(settings['command'], values)).strip()


class ExternalProfile(em_solver.SolverProfile):
    name = 'external'
    title = 'External solver'
    order = 90
    environment = dict(external_executable='FLUX_EXTERNAL_SOLVER', external_command='FLUX_EXTERNAL_SOLVER_COMMAND',
                       external_result='FLUX_EXTERNAL_SOLVER_RESULT', external_label='FLUX_EXTERNAL_SOLVER_LABEL',
                       external_tech_file='FLUX_EXTERNAL_SOLVER_TECH', external_key='FLUX_EXTERNAL_SOLVER_KEY')
    tech_input = 'external_tech_file'
    defaults = DEFAULTS

    label_var = 'ext_label'
    page_defaults = dict(edge='1', thickness='1', via='1', parallel='20', timeout='7200', freq_mode='linear', freq_start='1',
                         freq_stop='100', freq_amount='1', extra='', equal_current=False)
    sweep_modes = ('linear', 'adaptive')
    accuracy_options = ('{edge}', '{thickness}', '{via}')
    equal_note = '{equal_current} becomes the "Equal-current flag" text (Command, Item formats).'
    key_label = 'Key ({key})'
    extra_label = 'Options ({options})'
    tech_label = 'Tech / config file'
    program_label = 'Solver program'
    tech_title = 'Choose external solver technology file'
    discovery_text = ('External solver: the program of this field, FLUX_EXTERNAL_SOLVER or PATH (or named in the command '
                      'template). Technology file and command are settings.')
    command_fields = (
        ('ext_label', 'Name', 'label', 'What the solver is called on this page.'),
        ('ext_command', 'Command template', 'command',
         'The solver\'s command line: {exe} {gds} {top} {tech} {ports} {include} {fstart} {fstep} {fstop} ...'),
        ('ext_result', 'Result file pattern', 'result_pattern',
         'The Touchstone it writes: {name} {corner} {temperature} {n} {nports}, * for any text.'))
    item_fields = (
        ('ext_port', 'Port item', 'port_format', 'One port of {ports}: {name} {label}.'),
        ('ext_include', 'Include item', 'include_format', 'One port of {include}: {name} {label}.'),
        ('ext_freq', 'Frequency item', 'freq_format', 'One frequency of {freqs}: {hz} {ghz}.'),
        ('ext_corner', 'Corner item', 'corner_format', 'One corner of {corners}: {corner}.'),
        ('ext_temperature', 'Temperature item', 'temperature_format', 'One temperature of {temperatures}: {temperature}.'),
        ('ext_equal', 'Equal-current flag', 'equal_current_flag', 'What {equal_current} becomes when equal current is on.'))

    def label(self, own=None, environment=None):
        return external_label((own or {}).get('label'), environment)

    def page_values(self):
        values = dict(external_executable=em_solver.user_default('external_executable'),
                      techfile=em_solver.user_default('external_tech_file'), key=em_solver.user_default('external_key'),
                      temperature='25.0', corner='typical')
        for variable, _, field, _ in self.command_fields + self.item_fields:
            values[variable] = DEFAULTS.get(field, '')
        values.update(ext_label=external_label(), ext_command=em_solver.user_default('external_command'),
                      ext_result=em_solver.user_default('external_result') or DEFAULTS['result_pattern'])
        return values

    def page_settings(self, get, include_grounds):
        own = dict(tech_file=get('techfile'), key=get('key'), sweep_mode=get('freq_mode'), options=get('extra'), corners=get('corner'),
                   include_grounds=include_grounds, start_ghz=get('freq_start'), step_ghz=get('freq_amount'), stop_ghz=get('freq_stop'))
        for variable, _, field, _ in self.command_fields + self.item_fields:
            own[field] = get(variable)
        return own

    def page_problem(self, get):
        return None if get('ext_command') else '{} needs its command template.'.format(external_label(get('ext_label')))

    def preview_program(self, get):
        return get('external_executable') or '<solver>'

    def tool(self, explicit, environment, search_path, remote):
        key = 'external_executable'
        given = explicit.get(key) or environment.get(self.environment[key])
        try:
            return {key: em_solver.find_tool('', explicit.get(key), environment.get(self.environment[key]), search_path)}
        except ValueError:
            # A bare name that is not on PATH here may still exist on the server that runs the job.
            if not remote or '/' in str(given):
                raise
        return {key: None, 'external_program': str(given)}

    def resolve(self, config, environment=None):
        config = dict(config or {})
        own = dict(config.get('external') or {})
        command = _text(own, 'command', em_solver.user_default('external_command', environment), 'command template')
        if not command:
            raise ValueError('The external solver needs a command template: fill "Command template" or set FLUX_EXTERNAL_SOLVER_COMMAND.')
        used = template_fields(command, tuple(COMMAND_PLACEHOLDERS), 'external solver command template')
        try:
            shlex.split(fill_template(command, {k: 'x' for k in COMMAND_PLACEHOLDERS}))
        except ValueError as exc:
            raise ValueError('Invalid external solver command template: {}'.format(exc)) from exc
        formats = {}
        for field, allowed in ITEM_FIELDS.items():
            formats[field] = _text(own, field, DEFAULTS[field], field.replace('_', ' '))
            template_fields(formats[field], allowed, field.replace('_', ' '))
        flag = _text(own, 'equal_current_flag', DEFAULTS['equal_current_flag'], 'equal-current flag')
        result = _text(own, 'result_pattern', em_solver.user_default('external_result', environment) or DEFAULTS['result_pattern'],
                       'result file pattern')
        if 'nports' not in template_fields(result, em_solver.RESULT_PLACEHOLDERS, 'result file pattern') or '/' in result:
            raise ValueError('The result file pattern must be a file name containing {nports}, e.g. {name}.s{nports}p.')
        tech = _text(own, 'tech_file', em_solver.user_default('external_tech_file', environment), 'technology file')
        if 'tech' in used and not tech:
            raise ValueError('The command template uses {tech}: fill "Tech / config file" or set FLUX_EXTERNAL_SOLVER_TECH.')
        key = _text(own, 'key', em_solver.user_default('external_key', environment), 'key')
        options = own.get('options', '')
        if not isinstance(options, str):
            raise ValueError('External solver options must be text.')
        try:
            shlex.split(options)
        except ValueError as exc:
            raise ValueError('Invalid external solver options: {}'.format(exc)) from exc
        return dict(self.common_settings(config, own), label=external_label(own.get('label'), environment), command=command,
                    placeholders=used, result_pattern=result, equal_current_flag=flag, tech_file=tech, key=key,
                    options=options.strip(), **formats)

    def executable(self, settings, config, run_mode):
        path = config.get('external_executable')
        if path:
            return path, True, None
        if 'exe' not in settings['placeholders']:
            return '', False, None          # the command template names its program itself
        if run_mode == 'local':
            raise ValueError('External solver executable is unavailable: set FLUX_EXTERNAL_SOLVER, put it on PATH or fill it in the settings.')
        program = config.get('external_program') or ''
        if not program:
            raise ValueError('The command template uses {exe}: fill "Solver executable" or set FLUX_EXTERNAL_SOLVER.')
        return program, False, '{} was not found here; run.sh calls "{}" and the server environment must provide it.'.format(
            settings['label'], program)

    def command(self, settings, executable, gds, top, name, ports, included, outdir='.'):
        line = build_external_command(settings, executable, gds, top, name, ports, included, outdir)
        return line, em_solver.command_argv(line)

    def ground_note(self, include_grounds, count):
        if not include_grounds:
            return 'Ground pins are defined as ports but not in the output (include list), as in EMX.'
        return ('Ground pins are in the output (all ports), so the S file has {} ports; L/Q use the signal ports with the '
                'ground ports as further ports.'.format(count))

    def record_extras(self, settings):
        return dict(result_pattern=settings['result_pattern'], label=settings['label'])


PROFILE = ExternalProfile()
