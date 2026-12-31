"""Flux command line: structure catalog, design check and geometry generation.

    python3 flux_cli.py catalog --json
    python3 flux_cli.py check --json --design design.json [--snapshot tech-snapshot.json]
    python3 flux_cli.py generate --json --design design.json --snapshot tech-snapshot.json [--no-geometry]
    python3 flux_cli.py leg-gap-range --json --design design.json --snapshot tech-snapshot.json
    python3 flux_cli.py describe --json                        # capability list
    python3 flux_cli.py gui [--profile FILE | --interface FILE | --design FILE] [...]   # the window
    python3 flux_cli.py models | packs                         # models and external structure packs
    python3 flux_cli.py preview --technology tech.json --design design.json --output layout.json
    python3 flux_cli.py flow --profile profile.json [--json]   # Passive_TOP chain, writes <out_dir>/status.json
    python3 flux_cli.py em-status --interface interface.json [--json]
    python3 flux_cli.py tune --request request.json --out result.json [--json]   # flux_api.passive_tune
    python3 flux_cli.py registry --json [--technology FILE] [--tap-capable] [--space CLASS [--prior FILE] [--layout FILE]]

Every command takes ``--command-wrapper CMD`` (or VCO_COMMAND_WRAPPER): the external native commands (EMX, strmout,
the other solver and submission programs, Virtuoso, Spectre) then run as ``<CMD argv...> <command...>`` (CMD verbatim, ``{resource}`` filled in).

``--design -`` reads the design from stdin.  ``--snapshot`` is a Flux
technology snapshot (flux_feasibility.save_snapshot) or a technology JSON.
Exit status: 0 ok, 1 the design has errors (flow: failed; em-status: stale or missing), 2 unreadable input or a
missing dependency, 3 cancelled (flow).  With ``--json`` every
outcome, bad input included, is one JSON object ``{ok, errors, warnings, ...}``.
Nothing here starts Virtuoso or EMX.  See docs/FLUX_API.md.
"""
import argparse
import json
import math
import sys
from pathlib import Path


class UsageError(ValueError):
    """Command-line usage error (reported as JSON with --json)."""


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise UsageError('%s: %s' % (self.prog, message))


ENVELOPE_SCHEMAS = ('tfgen.design.v1', 'tfgen.design.v2')


def _strict_loads(text):
    """json.loads that rejects the non-standard constants NaN / Infinity / -Infinity."""
    def reject(constant):
        raise ValueError('Invalid JSON: non-standard constant %s.' % constant)
    return json.loads(text, parse_constant=reject)


def _read_design(source):
    text = sys.stdin.read() if source == '-' else Path(source).read_text()
    data = _strict_loads(text)
    if not isinstance(data, dict):
        raise ValueError('The design file must hold a JSON object (a design or a tfgen.design.v2 file).')
    if 'schema' in data and data['schema'] not in ENVELOPE_SCHEMAS:
        raise ValueError('Unsupported design file schema %r (supported: %s).' % (data['schema'], ', '.join(ENVELOPE_SCHEMAS)))
    envelope = 'design' in data or 'schema' in data
    if envelope:
        # tfgen.design.v2 envelope (validated before anything else is read):
        # its design must itself be an object, whatever else the file holds.
        if not isinstance(data.get('design'), dict):
            raise ValueError('tfgen.design.v2 envelope: "design" must be a JSON object, got %s.'
                             % type(data.get('design')).__name__)
        data = data['design']
    return data


def _finite(value):
    """JSON-safe copy: NaN/Infinity become null (strict JSON has no such numbers)."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {key: _finite(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_finite(item) for item in value]
    return value


def _dumps(value):
    return json.dumps(_finite(value), indent=1, allow_nan=False)


def _summary(result):
    lines = ['ok' if result.get('ok') else 'errors']
    for error in result.get('errors', []):
        lines.append('  error %s: %s' % (error.get('code'), error.get('message')))
    for warning in result.get('warnings', []):
        lines.append('  warning %s' % (warning.get('code') if isinstance(warning, dict) else warning))
    for net, item in sorted((result.get('ranges') or {}).items()):
        lines.append('  leg gap %-2s %-24s drawn %-10s range [%.3f, %.3f] um' % (
            net, item.get('parameter'), item.get('drawn'), item.get('min'), item.get('max')))
    for pin in result.get('pins', []):
        lines.append('  pin %-8s %-10s %-8s %s' % (pin['name'], pin.get('terminal'), pin['layer'], pin['center']))
    return '\n'.join(lines)


def _em_summary(result):
    lines = [str(result.get('status'))]
    for item in result.get('reasons', []):
        lines.append('  %s: %s' % (item['code'], item['message']))
    for error in result.get('errors', []):
        lines.append('  error %s: %s' % (error.get('code'), error.get('message')))
    return '\n'.join(lines)


def _process_summary(result):
    process = result['process'] or {}
    lines = [process['path']] if process else []
    for key in ('source', 'found_by', 'status', 'sha256'):
        if process.get(key):
            lines.append('  %s: %s' % (key.replace('_', ' '), process[key]))
    lines += ['  also found: %s' % row['path'] for row in process.get('candidates') or []]
    for kind in ('warnings', 'errors'):
        lines += ['  %s %s: %s' % (kind[:-1], item['code'], item['message']) for item in result[kind]]
    return '\n'.join(lines)


def _flow(flux_api, args):
    import flux_flow
    profile = args.profile
    try:
        data = flux_flow.read_profile(profile)
    except (OSError, ValueError) as exc:               # unreadable profile: no run directory yet, one error object
        error = {'part': 'profile', 'code': 'profile_unreadable', 'message': str(exc), 'fields': []}
        print(_dumps({'ok': False, 'status': 'failed', 'exit_code': 2, 'errors': [error], 'warnings': []}) if args.json
              else 'errors\n  error profile_unreadable: %s' % exc)
        return 2
    if isinstance(data, dict) and (args.out_dir or args.no_emx):
        base = str(Path(profile).resolve().parent)
        if args.out_dir:
            data['out_dir'] = str(Path(args.out_dir).resolve())
        if args.no_emx:
            data['emx'] = dict(data.get('emx') or {}, mode='none')
        # relative paths of the file stay relative to the file
        flux_flow_base = flux_flow.normalize_profile(data, base)
        data = flux_flow_base[0] if not flux_flow_base[1] else data
        profile = data
    else:
        profile = Path(profile)
    result = flux_api.passive_top_flow(profile, resume_checks=args.resume_checks)
    if args.json:
        print(_dumps(_public_flow(result)))
    else:
        print('%s (exit %s)' % (result['status'], result['exit_code']))
        for error in result.get('errors', []):
            print('  error %s: %s' % (error.get('code'), error.get('message')))
        for key, value in sorted((result.get('artifacts') or {}).items()):
            print('  %-14s %s' % (key, value))
    return result['exit_code']


TUNE_KEYS = ('iface', 'magnet', 'technology', 'structures', 'prior', 'bias', 'tolerance', 'top_k', 'seed', 'confirm_k',
             'search', 'limits', 'legs', 'require_k', 'q_floor', 'estimate', 'compact')
TUNE_INPUT_CODES = ('fmp_unavailable', 'tune_input')


def _json_file(value, base):
    """A JSON value, or the JSON file a string names (relative to ``base``)."""
    if isinstance(value, str):
        path = Path(value)
        return _strict_loads((path if path.is_absolute() else base / path).read_text())
    return value


def _tune(flux_api, args):
    """``tune --request R --out O``: R is a JSON object with the passive_tune arguments (``iface``, ``magnet``,
    ``technology`` [, ...]; ``iface`` / ``technology`` / ``prior`` / ``bias`` / ``legs`` / ``limits`` may be file names,
    relative to R).  O gets the flux.passive.tune.v1 result.  Exit 0 ok, 1 tune failed, 2 bad request or no fmp."""
    request_path = Path(args.request).resolve()
    try:
        request = _strict_loads(request_path.read_text())
        if not isinstance(request, dict):
            raise ValueError('The request must be a JSON object.')
        if 'interface' in request and 'iface' not in request:
            request['iface'] = request.pop('interface')
        if 'magnet_name' in request and 'magnet' not in request:
            request['magnet'] = request.pop('magnet_name')
        unknown = sorted(set(request) - set(TUNE_KEYS))
        if unknown:
            raise ValueError('Unknown request field(s): %s (allowed: %s).' % (', '.join(unknown), ', '.join(TUNE_KEYS)))
        for key in ('iface', 'magnet'):
            if not request.get(key):
                raise ValueError('The request needs %r.' % key)
        for key in ('iface', 'technology', 'prior', 'bias', 'legs', 'limits'):
            if key in request:
                request[key] = _json_file(request[key], request_path.parent)
        legs = request.get('legs')
        if isinstance(legs, dict) and legs.get('schema') == 'vco.layout.leg_limits.v1':     # the whole file: this magnet's row
            if request['magnet'] not in (legs.get('magnets') or {}):
                raise ValueError('The leg limits have no magnet %s.' % request['magnet'])
            request['legs'] = legs['magnets'][request['magnet']]
        request.setdefault('technology', None)
        result = flux_api.passive_tune(**request)
    except Exception as exc:
        result = {'schema': 'flux.passive.tune.v1', 'ok': False, 'warnings': [], 'errors': [
            {'part': 'input', 'code': 'invalid_input', 'message': str(exc) if isinstance(exc, (OSError, ValueError))
             else '%s: %s' % (type(exc).__name__, exc), 'fields': []}]}
        code = 2
    else:
        codes = set(e.get('code') for e in result.get('errors') or [])
        code = 0 if result.get('ok') else (2 if codes and codes <= set(TUNE_INPUT_CODES) else 1)
    try:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(_dumps(result))
    except OSError as exc:
        result = dict(result, ok=False, errors=list(result.get('errors') or []) + [
            {'part': 'output', 'code': 'output_unwritable', 'message': str(exc), 'fields': []}])
        code = 2
    if args.json:
        print(_dumps(result))
    else:
        print('%s (exit %d) -> %s' % ('ok' if result.get('ok') else 'errors', code, args.out))
        for error in result.get('errors') or []:
            print('  error %s: %s' % (error.get('code'), error.get('message')))
    return code


def _registry(flux_api, args):
    """``registry --json``: flux_api.passive_registry, or with ``--space CLASS`` flux_api.passive_space."""
    try:
        technology = _strict_loads(Path(args.technology).read_text()) if args.technology else None
        if args.space:
            result = flux_api.passive_space(args.space, prior=_strict_loads(Path(args.prior).read_text()) if args.prior else None,
                                            layout=_strict_loads(Path(args.layout).read_text()) if args.layout else None)
        else:
            result = flux_api.passive_registry(technology=technology, tap_capable=args.tap_capable)
    except Exception as exc:
        error = {'part': 'input', 'code': 'invalid_input', 'message': str(exc) if isinstance(exc, (OSError, ValueError))
                 else '%s: %s' % (type(exc).__name__, exc), 'fields': []}
        print(_dumps({'ok': False, 'errors': [error], 'warnings': []}) if args.json else 'errors\n  error invalid_input: %s' % error['message'])
        return 2
    print(_dumps(result))
    return 0


def _public_flow(result):
    return {k: v for k, v in result.items() if not k.startswith('_')}


MIN_PYTHON = (3, 7)              # module __getattr__ (structures, geometry) and more; this file itself parses on 3.6


def _packs(args):
    """packs list | install | remove | pack | verify: the packs of this Flux folder (pack_store.py)."""
    import pack_store
    try:
        if args.action in ('install', 'remove', 'pack') and not args.target:
            raise pack_store.PackError('packs %s needs %s.' % (args.action, {'install': 'a pack zip', 'remove': 'a pack id or name',
                                                                             'pack': 'a pack folder, id or name'}[args.action]))
        if args.action == 'install':
            result = pack_store.install(args.target, trust_code=args.trust_code, force=args.force)
        elif args.action == 'remove':
            result = pack_store.remove(args.target, force=args.force)
        elif args.action == 'pack':
            result = pack_store.build_zip(args.target, args.out, with_requires=args.with_requires)
        elif args.action == 'verify':
            result = pack_store.verify(args.target)
        else:
            result = pack_store.summary()
    except (pack_store.PackError, OSError) as exc:
        if args.json:
            print(_dumps(dict(ok=False, errors=[dict(part='pack', code='pack_failed', message=str(exc), fields=[])])))
        else:
            print(str(exc), file=sys.stderr)
        return 2
    if args.json:
        print(_dumps(result))
    elif args.action in (None, 'list', 'verify'):
        for row in result['packs']:
            state = '; '.join(row['errors']) or ('ok' if args.action == 'verify' else row['source'])
            print('%-32s %-8s %-10s %s' % (row['id'], row['version'] or '', row['kind'], 'FAILED: ' + state if row['errors'] else state))
        for row in result.get('errors', ()):
            print('%-32s FAILED: %s' % (row['path'], '; '.join(row['errors'])))
    elif args.action == 'install':
        for row in result['installed']:
            print('Installed {id} {version} in {folder}/ ({files} files).'.format(**row))
        for id in result['kept']:
            print('%s was already installed and stays.' % id)
        for id in result['other_kinds']:
            print('%s is a pack for another tool and was not installed.' % id)
        print('Restart Flux to use the new packs.')
    else:
        print({'remove': 'Removed {id} {version} ({files} files). Restart Flux.',
               'pack': 'Wrote {zip} ({files} files, sha256 {sha256}).'}[args.action].format(**result))
    return 0 if result['ok'] else 1


def _backend_command(args):
    """models / packs / preview: the structure packs and an offline preview, straight from the backend."""
    import backend
    if args.command == 'models':
        print(_dumps(backend.models()))
        return 0
    if args.command == 'packs' and args.action:
        return _packs(args)
    if args.command == 'packs':
        packs = backend.structure_pack_report()
        print(_dumps(packs))
        return 1 if any(pack['error'] for pack in packs) else 0
    try:
        context = backend.load_file_context(args.technology)
        design = _read_design(args.design)
        design['library'] = context['selected_library']
        result = backend.preview(design)
        Path(args.output).write_text(json.dumps(result, indent=2, allow_nan=False) + '\n', encoding='utf-8')
        print('Layout validation: ' + ('PASS' if result['ok'] else 'FAIL'))
        return 0 if result['ok'] else 1
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print('Preview failed: ' + str(exc), file=sys.stderr)
        return 2


GUI_OPTIONS = ('--design', '--interface', '--profile', '--context', '--technology', '--command-wrapper')


def _parser():
    """The argument parser; flux_flow.COMMANDS describes its commands (a test compares the two)."""
    parser = _Parser(description=__doc__.split('\n')[0])
    sub = parser.add_subparsers(dest='command')
    for name in ('catalog', 'check', 'generate', 'leg-gap-range', 'describe', 'flow', 'em-status', 'process-file', 'tune', 'registry'):
        command = sub.add_parser(name)
        command.add_argument('--json', action='store_true', help='print JSON')
        command.add_argument('--command-wrapper', metavar='CMD', default=None,
                             help='prefix argv for external native commands, shell string or JSON array, placeholder {resource}, used verbatim, e.g. "my-lock run eda:{resource} --" (env VCO_COMMAND_WRAPPER)')
        if name == 'flow':
            command.add_argument('--profile', required=True, help='flow profile (JSON)')
            command.add_argument('--out-dir', help='override the profile out_dir')
            only = command.add_mutually_exclusive_group()
            only.add_argument('--no-emx', action='store_true', help='draw only (profile emx.mode none)')
            only.add_argument('--resume-checks', action='store_true',
                              help='the solve in out_dir is good but its nport checks failed (Spectre did not start): run only the checks again')
            continue
        if name == 'tune':
            command.add_argument('--request', required=True, help='tune request (JSON: iface, magnet, technology, ...)')
            command.add_argument('--out', required=True, help='result JSON (flux.passive.tune.v1)')
            continue
        if name == 'registry':
            command.add_argument('--technology', help='technology snapshot JSON (adds tap_capable)')
            command.add_argument('--tap-capable', action='store_true', help='tap_capable on the nominal stack')
            command.add_argument('--space', metavar='CLASS', help='print the optimizer space of a class (passive_space)')
            command.add_argument('--prior', help='JSON {structure: weight} for --space')
            command.add_argument('--layout', help='JSON port-layout signature for --space')
            continue
        if name == 'em-status':
            command.add_argument('--interface', required=True, help='interface.v1 file')
            continue
        if name == 'process-file':
            command.add_argument('--technology', required=True, metavar='LIB', help='the technology library attached to the design library')
            command.add_argument('--workspace', help='the Virtuoso workspace of the run (its emxconfig.il comes first)')
            command.add_argument('--config', metavar='FILE', help='this emxconfig.il instead of the one found (as emx config_file)')
            command.add_argument('--process-file', metavar='FILE', help='the file the user chose (as emx process_file)')
            command.add_argument('--cadence-env', metavar='FILE', help='environment script of the Cadence tools (as native.cadence_env)')
            continue
        if name == 'describe':
            continue
        if name != 'catalog':
            command.add_argument('--design', required=True, help='design JSON file, or - for stdin')
            command.add_argument('--snapshot', help='technology snapshot / technology JSON')
            command.add_argument('--stored', action='store_true',
                                 help='read as a saved file (missing options mean what older files meant)')
        if name == 'generate':
            command.add_argument('--no-geometry', action='store_true', help='omit polygons/vias, keep pins and metrics')
    gui = sub.add_parser('gui', help='the window (app.py); options as there', add_help=False)
    for option in GUI_OPTIONS:
        gui.add_argument(option)
    gui.add_argument('--example', action='store_true')
    sub.add_parser('models', help='registered models (built-in and structure packs) with their schema')
    packs = sub.add_parser('packs', help='structure and solver packs: list, install, remove, zip, verify (alone: the external structure packs as JSON)')
    packs.add_argument('action', nargs='?', choices=('list', 'install', 'remove', 'pack', 'verify'))
    packs.add_argument('target', nargs='?', help='install: pack zip; remove, verify: pack id or name; pack: pack folder, .py file, or id or name of an installed pack')
    packs.add_argument('--trust-code', action='store_true', help='install: packs contain Python that runs inside Flux; confirm that you trust this one')
    packs.add_argument('--force', action='store_true', help='install: replace the installed version; remove: delete changed files too')
    packs.add_argument('--out', help='pack: zip file to write (default <id>-<version>.zip here)')
    packs.add_argument('--with-requires', action='store_true', help='pack: put the installed packs it needs into the same zip')
    packs.add_argument('--json', action='store_true', help='print JSON')
    preview = sub.add_parser('preview', help='offline preview of a design against a technology JSON')
    preview.add_argument('--technology', required=True)
    preview.add_argument('--design', required=True)
    preview.add_argument('--output', required=True)
    return parser


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    as_json = '--json' in argv
    if sys.version_info < MIN_PYTHON:
        message = 'Flux needs Python %d.%d or newer; this is Python %d.%d (%s).' % (
            MIN_PYTHON + tuple(sys.version_info[:2]) + (sys.executable,))
        print(_dumps({'ok': False, 'warnings': [], 'errors': [
            {'part': 'input', 'code': 'missing_dependency', 'message': message, 'fields': []}]}) if as_json
              else 'errors\n  error missing_dependency: %s' % message)
        return 2
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    if argv[:1] == ['gui']:                        # app.py reads its own options
        import app
        return app.main(argv[1:], prog='flux_cli.py gui')
    import flux_api
    parser = _parser()
    try:
        args = parser.parse_args(argv)
    except UsageError as exc:
        if as_json:
            print(_dumps({'ok': False, 'warnings': [], 'errors': [
                {'part': 'input', 'code': 'invalid_input', 'message': str(exc), 'fields': []}]}))
        else:
            parser.print_usage(sys.stderr)
            print(str(exc), file=sys.stderr)
        return 2
    if not args.command:
        parser.print_help()
        return 2
    if args.command in ('models', 'packs', 'preview'):
        return _backend_command(args)
    import command_hook
    previous = command_hook.configure(args.command_wrapper) if args.command_wrapper is not None else None
    try:
        command_hook.prefix()                      # a malformed wrapper is an input error here, not later
        if args.command == 'describe':
            result = flux_api.describe()
            print(_dumps(result))
            return 0 if result.get('ok', True) else 2
        if args.command == 'em-status':
            result = flux_api.em_status(args.interface)
            print(_dumps(result) if args.json else _em_summary(result))
            return 2 if not result.get('ok') else (0 if result.get('fresh') else 1)
        if args.command == 'process-file':
            result = flux_api.process_file(args.technology, dict(workspace=args.workspace, cadence_env=args.cadence_env),
                                           dict(config_file=args.config, process_file=args.process_file))
            print(_dumps(result) if args.json else _process_summary(result))
            return 0 if result['ok'] else 1 if result['errors'][0]['code'] == 'process_not_found' else 2
        if args.command == 'flow':
            return _flow(flux_api, args)
        if args.command == 'tune':
            return _tune(flux_api, args)
        if args.command == 'registry':
            return _registry(flux_api, args)
        if args.command == 'catalog':
            result = flux_api.catalog()
            text = _dumps(result) if args.json else '\n'.join(
                '%s: %s' % (item['id'], item['title']) for item in result['structures'])
            print(text)
            return 0
        design = _read_design(args.design)
        if getattr(args, 'snapshot', None):
            # Unreadable snapshot = unreadable input (exit 2), as the design file.
            args.snapshot = _strict_loads(Path(args.snapshot).read_text())
        if args.command == 'check':
            result = flux_api.check(design, args.snapshot, stored=args.stored)
        elif args.command == 'leg-gap-range':
            if not args.snapshot:
                raise ValueError('leg-gap-range needs --snapshot')
            result = flux_api.leg_gap_range(design, args.snapshot, stored=args.stored)
        else:
            if not args.snapshot:
                raise ValueError('generate needs --snapshot')
            result = flux_api.generate(design, args.snapshot, include_geometry=not args.no_geometry, stored=args.stored)
    except Exception as exc:          # any bad input: one structured error object, never a traceback
        error = {'part': 'input', 'code': 'invalid_input', 'message': '%s: %s' % (type(exc).__name__, exc)
                 if not isinstance(exc, (OSError, ValueError)) else str(exc), 'fields': []}
        print(_dumps({'ok': False, 'errors': [error], 'warnings': []}) if args.json
              else 'errors\n  error invalid_input: %s' % error['message'])
        return 2
    finally:
        if args.command_wrapper is not None:
            command_hook.configure(previous)
    print(_dumps(result) if args.json else _summary(result))
    return 0 if result.get('ok') else 1


if __name__ == '__main__':
    sys.exit(main())
