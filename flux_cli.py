"""Flux command line: structure catalog, design check and geometry generation.

    python3 flux_cli.py catalog --json
    python3 flux_cli.py check --json --design design.json [--snapshot tech-snapshot.json]
    python3 flux_cli.py generate --json --design design.json --snapshot tech-snapshot.json [--no-geometry]
    python3 flux_cli.py leg-gap-range --json --design design.json --snapshot tech-snapshot.json
    python3 flux_cli.py models | packs
    python3 flux_cli.py preview --technology tech.json --design design.json --output layout.json

``--design -`` reads the design from stdin.  ``--snapshot`` is a Flux
technology snapshot (flux_feasibility.save_snapshot) or a technology JSON.
Exit status: 0 ok, 1 the design has errors, 2 unreadable input.  With ``--json`` every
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


def _backend_command(args):
    import backend
    if args.command == 'models':
        print(json.dumps(backend.models(), indent=2))
        return 0
    if args.command == 'packs':
        packs = backend.structure_pack_report()
        print(json.dumps(packs, indent=2))
        return 1 if any(pack['error'] for pack in packs) else 0
    try:
        context = backend.load_file_context(args.technology)
        source = json.loads(Path(args.design).read_text(encoding='utf-8'))
        design = source.get('design', source)
        design['library'] = context['selected_library']
        result = backend.preview(design)
        Path(args.output).write_text(json.dumps(result, indent=2, allow_nan=False) + '\n', encoding='utf-8')
        print('Layout validation: ' + ('PASS' if result['ok'] else 'FAIL'))
        return 0 if result['ok'] else 1
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print('Preview failed: ' + str(exc), file=sys.stderr)
        return 2


def main(argv=None):
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import flux_api
    argv = list(sys.argv[1:] if argv is None else argv)
    as_json = '--json' in argv
    parser = _Parser(description=__doc__.split('\n')[0])
    sub = parser.add_subparsers(dest='command')
    for name in ('catalog', 'check', 'generate', 'leg-gap-range'):
        command = sub.add_parser(name)
        command.add_argument('--json', action='store_true', help='print JSON')
        if name != 'catalog':
            command.add_argument('--design', required=True, help='design JSON file, or - for stdin')
            command.add_argument('--snapshot', help='technology snapshot / technology JSON')
            command.add_argument('--stored', action='store_true',
                                 help='read as a saved file (missing winding_style = legacy_spiral)')
        if name == 'generate':
            command.add_argument('--no-geometry', action='store_true', help='omit polygons/vias, keep pins and metrics')
    sub.add_parser('models', help='registered models (built-in and structure packs) with their schema')
    sub.add_parser('packs', help='structure packs found via FLUX_PACKS and packs/')
    preview = sub.add_parser('preview', help='offline preview of a design against a technology JSON')
    preview.add_argument('--technology', required=True)
    preview.add_argument('--design', required=True)
    preview.add_argument('--output', required=True)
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
    try:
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
    print(_dumps(result) if args.json else _summary(result))
    return 0 if result.get('ok') else 1


if __name__ == '__main__':
    sys.exit(main())
