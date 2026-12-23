"""Flux structure API without the GUI: catalog, check and generate.

    import flux_api
    cat = flux_api.catalog()                         # structures, options, combinations, parameters
    flux_api.check(design)                           # option/parameter errors (no PDK needed)
    flux_api.check(design, technology=snapshot)      # ... plus geometric feasibility
    out = flux_api.generate(design, technology=snapshot)
    out['pins']                                      # every pin incl. PCT/SCT: name, role, layer, bbox
    flux_api.version()                               # commit, dirty, catalog_sha256, em_dep_version
    flux_api.sketch(design)                          # offline drawing, nominal stack without a technology
    flux_api.form_rules('differential_inductor')     # form: groups, zh labels, enabled_when, constraints

``design`` is the usual Flux design dict ``{"model", "parameters", "layers"}``
(library/cell optional).  Stored designs (former model ids, files without the
newer options) are migrated exactly as when the
UI imports them.  ``technology`` is a Flux technology snapshot
(``flux.technology.snapshot.v1``, see flux_feasibility.save_snapshot), a path
to one, or a raw technology dict as loaded by ``technology.load_technology``.
Nothing here runs Virtuoso or EMX.  See docs/FLUX_API.md.
"""
import copy
import functools
import inspect
import json
from pathlib import Path

import leg_gaps
import structures

CATALOG_SCHEMA = 'flux.catalog.v1'
QUICK_SCHEMA = 'flux.quick_model.v1'
RESULT_SCHEMA = 'flux.generate.v1'

PIN_ROLES = {
    'P1': dict(winding='P', winding_role='primary', terminal='positive', generic='PRI_P'),
    'P2': dict(winding='P', winding_role='primary', terminal='negative', generic='PRI_N'),
    'PCT': dict(winding='P', winding_role='primary', terminal='center_tap', generic='PRI_CT'),
    'S1': dict(winding='S', winding_role='secondary', terminal='positive', generic='SEC_P'),
    'S2': dict(winding='S', winding_role='secondary', terminal='negative', generic='SEC_N'),
    'SCT': dict(winding='S', winding_role='secondary', terminal='center_tap', generic='SEC_CT'),
    'L1': dict(winding='L', winding_role='inductor', terminal='positive', generic='P'),
    'L2': dict(winding='L', winding_role='inductor', terminal='negative', generic='N'),
    'CTAP': dict(winding='L', winding_role='inductor', terminal='center_tap', generic='CT'),
    'GND_PGS': dict(winding=None, winding_role='ground', terminal='ground', generic='GND'),
    'GND_RING': dict(winding=None, winding_role='ground', terminal='ground', generic='GND'),
}

def _field_entry(field, model):
    entry = {key: copy.deepcopy(field[key]) for key in ('name', 'label', 'part', 'unit', 'default', 'min', 'max',
                                                        'options', 'applies', 'optional') if key in field}
    kind = field.get('type') or ('int' if field.get('integer') else 'enum' if field.get('options') else
                                 'bool' if isinstance(field.get('default'), bool) else 'float')
    entry['type'] = {'boolean': 'bool', 'integer': 'int', 'number': 'float'}.get(kind, kind)
    if field.get('integer'):
        entry['type'] = 'int'
    if 'step' in field:
        entry['step'] = field['step']
    if entry['type'] == 'float' and entry.get('unit') == 'um':
        entry['grid'] = 'PDK drawing grid (widths must lie on it; positions are snapped)'
    return entry


def _models():
    import backend
    return {item['id']: item for item in backend.models()}


def _ports(model, parameters):
    import structure_rules
    taps = []
    # One winding: L1 L2 CTAP; a pack structure names its own pins (hook pin_names, e.g. P1 P2 S1 S2 PCT SCT).
    names = list(structure_rules.hook(model, 'pin_names') or ['L1', 'L2', 'CTAP'])
    for name in names:
        role = dict(PIN_ROLES[name], name=name)
        if role['terminal'] == 'center_tap':
            role['optional'] = True
            role['switch'] = ('center_tap' if name == 'CTAP' else
                              'primary_center_tap' if name == 'PCT' else 'secondary_center_tap')
        taps.append(role)
    taps += [dict(PIN_ROLES[name], name=name, optional=True,
                  switch='pgs_enabled' if name == 'GND_PGS' else 'ring_enabled') for name in ('GND_PGS', 'GND_RING')]
    return taps


LEG_CLEAR_SCOPE = ('windings and TAP leads only: PGS, ring and ground-route shapes are not considered here; '
                   'generate() reports leg_gaps measured on the complete drawn design (shields included)')


def _tap_lead_options(model):
    """tap_lead values of a one-winding structure: what a TAP draws (a pack structure lists its own options in its
    catalog entry; hook ``tap_lead_resolution`` gives the auto resolution of a one-winding pack structure)."""
    import structure_rules
    routed_clear = none_clear = None        # leg clearance is not evaluated for spirals / inductors
    common_keys = dict(leg_gap_clear_scope=LEG_CLEAR_SCOPE)
    resolution = structure_rules.hook(model, 'tap_lead_resolution')
    if resolution is None:
        resolution = ('vertical at the top (legs only at the bottom)' if model == 'differential_inductor' else
                      'a contact more than 4 grid steps off the vertical axis: none (off-axis contact, pin on the TAP '
                      'stack); a contact on the axis: vertical on the side of the cell without legs, else lateral')
    auto = dict(tap_lead='auto', default=True, tap_side='n/a', resolves_to=resolution,
                pin='per TAP: a contact more than 4 grid steps off the vertical axis: none (pin on the TAP stack, '
                    'reason off-axis contact); else vertical on the side of the cell without legs; legs on both '
                    'sides, or that exit blocked: lateral; neither: the former routed lead (warning '
                    'tap_routed_fallback), else tap_lead_infeasible; metrics.tap_lead_resolved names the choice. '
                    'tap_side leg_side keeps the former routed lead; tap_side opposite_side with an off-axis contact '
                    'takes the routed lead',
                leg_gap_clear_with_taps=none_clear, **common_keys)
    routed = dict(tap_lead='routed', default=False,
                  pin='at the end of a lead on the TAP metal, at the cell edge (access_direction top/bottom)',
                  tap_side='n/a', leg_gap_clear_with_taps=routed_clear, **common_keys)
    lateral = dict(tap_lead='lateral', default=False,
                   pin='two same-name pins at both ends of a lead along the horizontal axis (left/right), one terminal',
                   tap_side='n/a',
                   two_taps=('one line at -d and one at +d about the horizontal axis, every stub and line '
                             'lateral_tap_spacing apart; which TAP takes which line is decided on the drawn shapes'),
                   leg_gap_clear_with_taps=none_clear, **common_keys)
    unrouted = dict(tap_lead='none', default=False,
                    pin='on the TAP stack: its rectangle lies inside the via enclosure on the TAP metal, above the '
                        'electrical midpoint; access_direction internal (EMX drives it from all sides)',
                    tap_side='n/a',
                    leg_gap_clear_with_taps=none_clear,
                    use='legs completely clear; the top-level routing connects the TAP', **common_keys)
    return [auto, routed, lateral, unrouted]


def catalog():
    """Structures, options, allowed combinations, ports, parameters, symmetry, form metadata (label_zh, help_zh,
    group, enabled_when / requires / excludes), semantics and ``version`` (see version())."""
    out = _catalog_body()
    out['version'] = _version(out)
    return out


def _catalog_body():
    import flux_form
    models = _models()
    out = dict(schema=CATALOG_SCHEMA, units={'length': 'um'}, reason_codes=copy.deepcopy(structures.REASONS),
               reason_precedence=list(structures.REASON_PRECEDENCE),
               symmetry_basis='combination tags here are the design intent; generate() and campaign rows report '
                              'structure_options.symmetry measured on the drawn geometry (never above the intent) '
                              'and warn symmetry_degraded when it is lower',
               pin_roles=copy.deepcopy(PIN_ROLES),
               symmetry_tags={'full': 'each winding symmetric about its own leg axis and the two windings mirror images',
                              'self': 'each winding symmetric about its own leg axis only',
                              'mirror': 'the two windings are mirror images only',
                              'none': 'no projected symmetry'},
               form_groups=copy.deepcopy(flux_form.GROUPS), expression_syntax=copy.deepcopy(flux_form.EXPRESSION_SYNTAX),
               reason_codes_zh=copy.deepcopy(flux_form.REASONS_ZH), semantics=flux_form.semantics(),
               structures=[])
    import structure_rules
    style_defaults = structures.style_defaults()
    for model_id, definition in models.items():
        names = {field['name'] for field in definition['parameter_schema']}
        parameters = []
        for field in definition['parameter_schema']:
            item = _field_entry(field, model_id)
            item.update(flux_form.field_form(model_id, field, names, style_defaults, structures.REASONS,
                                             flux_form.REASONS_ZH))
            parameters.append(item)
        zh = flux_form.STRUCTURE_SEMANTICS.get(model_id, {})
        entry = dict(id=model_id, title=definition['title'], title_zh=zh.get('title_zh'),
                     description=definition['description'], description_zh=zh.get('description_zh'),
                     layer_roles=list(definition['layer_roles']), parameters=parameters,
                     semantics=copy.deepcopy(flux_form.STRUCTURE_SEMANTICS.get(model_id, {})))
        entry['semantics']['port_layouts'] = flux_form.port_layouts(model_id)
        catalog_entry = structure_rules.hook(model_id, 'catalog_entry')
        if catalog_entry is not None:
            catalog_entry(definition, entry)        # a pack structure: its options and combinations
        else:
            entry['combinations'] = [dict(turns='any', allowed=True, ports=_ports(model_id, {}),
                                          symmetry=structures.symmetry_tag(model_id, {}),
                                          center_taps=dict(CTAP=True), tap_metal='with a centre TAP',
                                          tap_lead_options=_tap_lead_options(model_id),
                                          parameters=[f['name'] for f in definition['parameter_schema']])]
        out['structures'].append(entry)
    # Callers own the result: no list or dict of it is shared with module data or with a later call.
    return copy.deepcopy(out)


def _technology_entry(technology):
    import backend
    if technology is None:
        return None
    if isinstance(technology, (str, Path)):
        technology = json.loads(Path(technology).read_text())
    if technology.get('schema') == 'flux.technology.snapshot.v1':
        entry = {key: technology[key] for key in ('name', 'technology', 'layers', 'model_default_layers', 'warnings', '_tech')
                 if key in technology}
        entry['available'] = True
        return entry
    if 'layers' not in technology:
        raise ValueError('technology must be a Flux technology snapshot or a technology dict with layers.')
    return dict(name=technology.get('name', 'technology'), available=True, layers=technology['layers'],
                _tech=technology, warnings=[],
                model_default_layers={item['id']: backend.layer_defaults(technology, item['id'])
                                      for item in backend.models()})


def _issue(error):
    out = {key: copy.deepcopy(error.get(key)) for key in ('part', 'code', 'message', 'fields')}
    if error.get('allowed_range'):
        out['allowed_range'] = copy.deepcopy(error['allowed_range'])
    for key in ('leg', 'pin', 'required_extension_um', 'leg_length_um', 'electrical_division_ratio'):
        if key in error:
            out[key] = copy.deepcopy(error[key])
    return out


def _input_issues(design):
    """Type errors of the design envelope (before migration), and warnings
    for keys the model does not know.  Every public entry point (check,
    generate, the CLI) reports bad input this way instead of raising."""
    errors, warnings = [], []

    def error(code, message, fields=()):
        errors.append(dict(part='design', code=code, message=message, fields=list(fields)))
    if not isinstance(design, dict):
        error('invalid_design', 'The design must be a JSON object.')
        return errors, warnings
    model = design.get('model', 'transformer_implicit')
    if not isinstance(model, str):
        error('invalid_design', 'model must be a string.', ['model'])
    for key in ('structure', 'library', 'cell'):
        if key in design and design[key] is not None and not isinstance(design[key], str):
            error('invalid_design', '%s must be a string.' % key, [key])
    if design.get('parameters') is not None and not isinstance(design.get('parameters'), dict):
        error('invalid_design', 'parameters must be a JSON object.', ['parameters'])
    layers = design.get('layers', {})
    if layers is not None and not isinstance(layers, dict):
        error('invalid_design', 'layers must be a JSON object of role -> metal name.', ['layers'])
    elif layers:
        for role, metal in layers.items():
            if not isinstance(role, str) or not isinstance(metal, str):
                error('invalid_layer', 'Metal of role %s must be a metal name (string).' % role, [str(role)])
    if errors or not isinstance(model, str):
        return errors, warnings
    definition = _models().get(model)
    if definition is not None:
        import geometry
        known = {field['name'] for field in definition['parameter_schema']} | set(geometry.DEFAULT_PARAMETERS)
        unknown = sorted(name for name in (design.get('parameters') or {}) if name not in known)
        if unknown:
            warnings.append(dict(part='design', code='unknown_parameter',
                                 message='Ignored parameters unknown to %s: %s.' % (model, ', '.join(map(str, unknown))),
                                 fields=unknown))
        roles = sorted(role for role in (layers or {}) if role not in definition['layer_roles'])
        if roles:
            warnings.append(dict(part='design', code='unknown_layer_role',
                                 message='Ignored metal roles unknown to %s: %s.' % (model, ', '.join(roles)),
                                 fields=roles))
    return errors, warnings


def normalize(design, stored=False):
    """Migrated, defaults-completed design (raises ValueError when invalid).

    A design under a former model id is always migrated.  ``stored=True``
    reads the design like a saved file (a missing option means what files
    written before it existed meant); otherwise missing keys take the schema
    defaults of a new design.
    """
    import backend
    errors, unused = _input_issues(design)
    if errors:
        raise ValueError(errors[0]['message'])
    design = copy.deepcopy(design)
    design = structures.apply_import_defaults(design) if stored else structures.migrate_design(design, strict=True)
    design.setdefault('library', '')
    design.setdefault('cell', '')
    return backend.normalize_design(design)


def _validate(design, stored):
    """(normalized or None, errors, warnings) of the PDK-independent checks."""
    import geometry
    errors, warnings = _input_issues(design)
    if errors:
        return None, errors, warnings
    try:
        normalized = normalize(design, stored)
    except structures.PackRequired as exc:
        return None, [exc.issue()], warnings
    except ValueError as exc:
        return None, [dict(part='design', code='invalid_design', message=str(exc), fields=[])], warnings
    model, parameters = normalized['model'], normalized['parameters']
    errors = [_issue(error) for error in structures.validate_parameters(model, copy.deepcopy(parameters))]
    shielding = dict(geometry.DEFAULT_PARAMETERS, **parameters)
    errors += [_issue(error) for error in geometry.validate_shielding(shielding)]
    if not errors:
        issue = structures.option_issue(model, parameters)
        if issue:
            errors.append(dict(part='body', **issue))
    return normalized, errors, warnings


def check(design, technology=None, stored=False):
    """Errors and warnings of one design.

    Without ``technology``: input types, option combination and every
    parameter's type/range (winding and shielding).  With it: the complete
    geometric generation as in Preview.
    """
    normalized, errors, warnings = _validate(design, stored)
    if normalized is None:
        return dict(ok=False, errors=errors, warnings=warnings)
    model, parameters = normalized['model'], normalized['parameters']
    out = dict(ok=not errors, errors=errors, warnings=warnings, model=model,
               structure_options=structures.structure_options(model, parameters))
    if technology is None or errors:
        return out
    built = generate(design, technology, include_geometry=False, stored=stored)
    out.update(ok=built['ok'], errors=built['errors'], warnings=built['warnings'],
               structure_options=built.get('structure_options', out['structure_options']))
    if (built.get('metrics') or {}).get('leg_gap_range'):
        # The same verified ends as leg_gap_range(): each end generates when written back.
        ranges = copy.deepcopy(built['metrics']['leg_gap_range'])
        if built.get('ok'):
            _verify_range_ends(design, technology, stored, built, ranges)
        out['allowed_range'] = ranges
    return out


def leg_gap_range(design, technology, stored=False):
    """Allowed leg gap of each winding for this design on this PDK (um).

    Returns ``{ok, ranges, errors, warnings}``: ``ranges[winding]`` holds
    ``min``/``max`` (the gap the current geometry can draw exactly; min =
    max(drc_min, topology_min)), ``drawn`` (the gap actually drawn),
    ``requested``, ``parameter`` (the field that sets it) and ``grid``.  The
    other parameters (diameter, widths, gaps, turns, TAP switches, tap_side)
    are held fixed; ``ok`` is False when the design itself does not generate
    (a leg gap outside its range gives ``leg_gap_infeasible``).
    """
    built = generate(design, technology, include_geometry=False, stored=stored)
    ranges = copy.deepcopy((built.get('metrics') or {}).get('leg_gap_range'))
    for error in built.get('errors', []):
        if error.get('allowed_range') and not ranges:
            ranges = {error['allowed_range']['winding']: copy.deepcopy(error['allowed_range'])}
    if built.get('ok') and ranges:
        _verify_range_ends(design, technology, stored, built, ranges)
    return dict(ok=built.get('ok', False), ranges=ranges, errors=built.get('errors', []),
                warnings=built.get('warnings', []))


def _verify_range_ends(design, technology, stored, built, ranges):
    """Make min/max values that really generate when written back.

    The geometric range (legs on the outer flat, nested enclosure, TAP lead
    between legs, field domain) does not see everything a gap changes (a TAP
    stack can move with it).  Each end is therefore generated with that value
    written into the winding's own gap field (the differential inductor:
    terminal_gap); if it fails, the end moves towards
    the design's own (working) gap by bisection on the grid.  The geometric
    bounds stay as ``geometric_min`` / ``geometric_max``; ``verified`` is True.
    """
    import structure_rules
    model = built.get('model')
    grid = built.get('grid') or 0.001
    write_back = structure_rules.hook(model, 'gap_write_back_field')      # e.g. each winding's own gap field

    def works(field, value):
        trial = copy.deepcopy(design)
        trial.setdefault('parameters', {})[field] = value
        return bool(generate(trial, technology, include_geometry=False, stored=stored).get('ok'))
    for net, item in ranges.items():
        field = write_back(model, net, item) if write_back else item['parameter']
        anchor = item.get('drawn')
        item.update(geometric_min=item['min'], geometric_max=item['max'], write_back_field=field, verified=False)
        if anchor is None or not item['min'] <= anchor <= item['max'] + grid or not works(field, anchor):
            continue
        for end in ('max', 'min'):
            good, bad = anchor, item[end]
            if works(field, bad):
                continue
            # bisection between a working value and the failing end, on the grid
            while abs(bad - good) > grid * 1.5:
                middle = leg_gaps.grid_floor((good + bad) / 2, grid) if end == 'max' else \
                    leg_gaps.grid_ceil((good + bad) / 2, grid)
                if middle in (good, bad):
                    break
                if works(field, middle):
                    good = middle
                else:
                    bad = middle
            item[end] = round(good, 9)
        item['verified'] = True


def pins(geometry):
    """Every pin with role, layer, bbox and centre (TAPs included)."""
    out = []
    for port in geometry.get('ports', []):
        (x0, y0), (x1, y1) = port['bbox']
        role = PIN_ROLES.get(port['name'], dict(winding=port.get('winding'), winding_role=None,
                                                terminal=port.get('kind'), generic=port['name']))
        out.append(dict(name=port['name'], net=port.get('net'), layer=port['layer'], purpose='drawing',
                        bbox=[[x0, y0], [x1, y1]], center=[round((x0 + x1) / 2, 9), round((y0 + y1) / 2, 9)],
                        access_direction=port.get('access_direction'), kind=port.get('kind'), **role))
    return out


def generate(design, technology, include_geometry=True, stored=False, extend_legs=False, recorded_tap_landings=None):
    """Geometry, pins and metadata of one design (no Virtuoso, no EMX).

    Never raises on bad input: the same validation as check() runs first and
    any error (or an unexpected failure while drawing) is returned as
    ``{ok: False, errors: [...]}``.

    ``extend_legs=True``: a leg pin given from the leg root (``from_root_um``)
    or at a point (``at``) past the free end lengthens the legs (the
    ``leg_length`` parameter) instead of failing with ``leg_pin_beyond_leg``;
    ``leg_extension`` then reports the old and new parameter and leg lengths.
    """
    try:
        out = _generate(design, technology, include_geometry, stored, recorded_tap_landings)
        if extend_legs:
            out = _extend_legs(design, technology, include_geometry, stored, out)
        return out
    except Exception as exc:              # the error contract: structured, never a traceback
        _reraise_optional(exc)
        return dict(schema=RESULT_SCHEMA, ok=False, warnings=[], pins=[],
                    errors=[dict(part='design', code='generation_failed',
                                 message='%s: %s' % (type(exc).__name__, exc), fields=[])])


LEG_LENGTH_FIELD = 'leg_length'


def _extend_legs(design, technology, include_geometry, stored, out, attempts=4):
    """Regenerate with a longer ``leg_length`` until every absolute leg pin fits."""
    import leg_pins
    need = leg_pins.extension_requests(out.get('errors'))
    if not need:
        return out
    others = [e for e in out.get('errors', []) if e.get('code') != 'leg_pin_beyond_leg']
    if others:
        return out
    parameters = (out.get('design') or {}).get('parameters') or normalize(design, stored).get('parameters', {})
    model = out.get('model') or design.get('model')
    field = next((f for f in _models()[model]['parameter_schema'] if f['name'] == LEG_LENGTH_FIELD), None)
    old_legs = {e['leg']: e['leg_length_um'] for e in out['errors'] if e.get('code') == 'leg_pin_beyond_leg'}
    if field is None or LEG_LENGTH_FIELD not in parameters:
        out['errors'].append(dict(part='legs', code='leg_extension_unsupported', fields=['leg_pins'],
                                  message='Model %s has no leg_length parameter; the legs cannot be lengthened.' % model))
        return out
    start = float(parameters[LEG_LENGTH_FIELD])
    current = copy.deepcopy(design)
    value = start
    for _attempt in range(attempts):
        value = round(value + max(need.values()), 9)
        if field.get('max') is not None and value > float(field['max']) + 1e-9:
            out['errors'].append(dict(part='legs', code='leg_extension_limit', fields=['leg_length', 'leg_pins'],
                                      message='The leg pins need leg_length = %.4g um, above its maximum %.4g um.' % (value, field['max'])))
            return out
        current = copy.deepcopy(current)
        current.setdefault('parameters', {})[LEG_LENGTH_FIELD] = value
        out = _generate(current, technology, include_geometry, stored)
        need = leg_pins.extension_requests(out.get('errors'))
        if not need:
            break
    new_legs = ((out.get('metrics') or {}).get('leg_pins') or {}).get('legs', {})
    out['leg_extension'] = dict(parameter=LEG_LENGTH_FIELD, old=start, new=value, extended=bool(out.get('ok')),
                                legs={leg: dict(old=old_legs.get(leg), new=new_legs.get(leg)) for leg in sorted(set(old_legs) | set(new_legs))})
    if out.get('ok'):
        out.setdefault('warnings', []).append(dict(
            part='legs', code='leg_extended', fields=['leg_length'],
            message='leg_length raised from %.4g to %.4g um so every absolute leg pin lies on its leg.' % (start, value)))
    return out


def _generate(design, technology, include_geometry, stored, recorded_tap_landings=None):
    import backend
    import leg_pins
    from technology import drawing_grid
    try:
        entry = _technology_entry(technology)
    except (OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
        entry, problem = None, str(exc)
    else:
        problem = 'generate() needs a technology snapshot or technology dict.'
    if entry is None:
        return dict(schema=RESULT_SCHEMA, ok=False, warnings=[], pins=[],
                    errors=[dict(part='technology', code='invalid_technology', message=problem, fields=[])])
    normalized, errors, warnings = _validate(design, stored)
    if normalized is None or errors:
        # Same checks as check(): nothing is drawn from invalid parameters.
        return dict(schema=RESULT_SCHEMA, ok=False, warnings=warnings, pins=[], errors=errors,
                    model=normalized and normalized['model'])
    layers = backend.effective_layers(normalized, entry)
    result = backend._preview_entry(copy.deepcopy(normalized), entry, recorded_tap_landings)
    geometry = result.get('geometry') or {}
    model, parameters = normalized['model'], normalized['parameters']
    symmetry = geometry.get('metrics', {}).get('symmetry')
    measured = symmetry.get('measured') if isinstance(symmetry, dict) else None
    out = dict(schema=RESULT_SCHEMA, ok=bool(result.get('ok')) and not result.get('errors'),
               errors=[_issue(error) for error in result.get('errors', [])],
               warnings=warnings + [_issue(warning) for warning in result.get('warnings', [])],
               model=model, design=dict(normalized, layers={role: layers[role] for role in layers
                                                            if role in _models()[model]['layer_roles']}),
               structure_options=structures.structure_options(
                   model, parameters, measured),
               units={'length': 'um'}, grid=drawing_grid(entry['_tech']),
               bounds=geometry.get('bounds'), pins=pins(geometry),
               metrics=copy.deepcopy(geometry.get('metrics', {})))
    if geometry.get('ports'):
        out['tap_ratios'] = tap_ratios(out['metrics'], out['pins'], model)
    if normalized.get('leg_pins'):
        out['leg_pins'] = copy.deepcopy(normalized['leg_pins'])
        out['custom_pin_names'] = leg_pins.signal_pin_names(geometry) if out['ok'] else None
    if geometry.get('ports'):
        out['leg_gaps'] = leg_gaps.measure(geometry)
    if include_geometry:
        out['geometry'] = geometry
    return out


def tap_ratios(metrics, ports, model):
    """Geometric electrical tap estimate at each drawn TAP terminal."""
    taps = metrics.get('center_taps', {})
    ratios = {}
    for pin in ports:
        name = pin['name']
        if name in taps:
            record = taps[name]
            value = record.get('electrical_division_ratio', record.get('path_fraction'))
        elif name == 'CTAP' and model == 'differential_inductor':
            value = 0.5  # mirror arms join at the drawn TAP
        elif name == 'CTAP':
            value = metrics.get('tap_path_fraction')
        else:
            continue
        if value is not None:
            ratios[name] = value
    return ratios


def generate_assembly(assembly, technology):
    """Passive_TOP: several Flux designs placed in one cell (passive_top.assemble).

    Returns merged geometry, every pin (globally unique names, EMX port order),
    per-instance geometry hashes, legs in the TOP frame and the optional
    assembly ground ring.  Never raises on bad input (``assembly_failed``).
    See docs/FLUX_API.md section 8.
    """
    import sys
    import passive_top
    try:
        return passive_top.assemble(assembly, technology, flux_api=sys.modules[__name__])
    except Exception as exc:
        _reraise_optional(exc)
        return dict(schema=passive_top.RESULT_SCHEMA, ok=False, warnings=[], pins=[],
                    errors=[dict(part='assembly', code='assembly_failed',
                                 message='%s: %s' % (type(exc).__name__, exc), fields=[])])


# ---------------------------------------------------------------------------------------------------------------------
# Passive classes (hierarchy contract section 27, draft): inductor / transformer over the registered structures.
# docs/FLUX_API.md section 9.

def passive_registry(technology=None, tap_capable=False, offsets=True):
    """Class registry: classes, standard ports, targets, shared PGS / ring keys and one entry per structure
    (class, port map, parameter space, port layouts, size model, layer sets, model pack, symbol shape), plus
    ``compat``.  ``technology`` (or ``tap_capable=True`` for the nominal stack) adds ``tap_capable`` per structure
    (tap_capability(); keyed by the technology name, ``nominal`` flag)."""
    import passive_registry as reg
    import flux_ds
    out = reg.registry()
    comp = flux_ds.compat()
    for entry in out['structures']:
        entry['compat'] = comp['structures'].get(entry['id'])
    out['compat'] = dict(reference=comp['reference'], em_dep_version=comp['em_dep_version'],
                         em_dep_version_in_reference=comp['em_dep_version_in_reference'], features=comp['features'])
    if technology is not None or tap_capable:
        caps = flux_ds.tap_capability(technology, offsets=offsets)
        for entry in out['structures']:
            entry['tap_capable'] = {caps['technology']: dict(caps['structures'].get(entry['id']) or {},
                                                             nominal=caps['nominal'])}
    return out


def passive_space(cls, prior=None, layout=None):
    """Unified optimizer space of a class: ``structure`` categorical (``prior`` weights), conditional subspace per
    structure, shared PGS / ring subspace; ``layout`` (a port-layout signature) keeps only compatible layouts."""
    import passive_registry as reg
    return reg.space(cls, prior=prior, layout=layout)


def passive_generate(cls, structure, params, legs=None, pgs=None, ring=None, technology=None, layers=None,
                     name='MAGNET', include_geometry=True):
    """Class-level generation: coil body only (``legs=None``) or coil plus legs ({std port: spec}); ports by
    standard name.  Never raises on bad input (``ok: False`` with errors)."""
    import passive_generic
    try:
        return passive_generic.generate(cls, structure, params, legs=legs, pgs=pgs, ring=ring, technology=technology,
                                        layers=layers, name=name, include_geometry=include_geometry)
    except Exception as exc:
        _reraise_optional(exc)
        return dict(schema=passive_generic.GENERATE_SCHEMA, ok=False, warnings=[],
                    errors=[dict(code='generation_failed', message='%s: %s' % (type(exc).__name__, exc))])


def switch_structure(magnet, new_structure, technology=None, mode='footprint', iface=None, memory=True,
                     overrides=None, max_extent=None, tap_reach=None, leg_targets=None, layout=None):
    """Move an interface magnet to another structure of its class, keeping ports, port_map, targets and the
    external constraints (legs, footprint); see passive_registry.switch.  ``leg_targets`` ({shift_um, pitch_um:
    {winding: um}}): legs as tuning variables, Active re-planned around the coil.  ``overrides`` may also set the
    PGS / ring (pgs_* / ring_* names); ``layout``: the port layout id to use (wins over nothing silently: an override
    contradicting it is ``layout_override_conflict``).  Never raises on bad input."""
    import passive_registry as reg
    try:
        return reg.switch(magnet, new_structure, technology=technology, mode=mode, iface=iface, memory=memory,
                          overrides=overrides, max_extent=max_extent, tap_reach=tap_reach, leg_targets=leg_targets,
                          layout=layout)
    except Exception as exc:
        _reraise_optional(exc)
        return dict(schema=reg.SWITCH_SCHEMA, ok=False, warnings=[],
                    errors=[dict(code='switch_failed', message='%s: %s' % (type(exc).__name__, exc))])


def passive_assemble_interface(iface, technology, legs=True, reroot=False, designs=None, options=None,
                               include_geometry=True):
    """Passive_TOP of an interface with the Active legs (``legs=True``, optionally re-rooted onto moved coil
    terminals) or the coil bodies only (``legs=False``)."""
    import passive_generic
    return passive_generic.assemble_interface(iface, technology, legs=legs, reroot=reroot, designs=designs,
                                              options=options, include_geometry=include_geometry)


def passive_top_build(iface=None, assembly=None, technology=None, out_dir=None, native=None, cell=None, designs=None,
                      options=None, write_oa=True, export_gds=True, write_interface=True):
    """Assemble Passive_TOP of an interface (or a flux.assembly.v1) and, with a ``native`` context, write the OA cell
    and stream the GDS.  Returns ``flux.passive_top.build.v1`` ``{ok, status: built|assembled|failed, stage, errors,
    warnings, interface, assembly, gds, cell, oa, geometry_hash, em_dep_hash, em_status: not_solved}``; never raises.
    docs/FLUX_API.md section 15."""
    import flux_flow
    return flux_flow.passive_top_build(iface=iface, assembly=assembly, technology=technology, out_dir=out_dir,
                                       native=native, cell=cell, designs=designs, options=options, write_oa=write_oa,
                                       export_gds=export_gds, write_interface=write_interface)


def passive_top_emx(build=None, run_dir=None, em_spec=None, emx_options=None, quick=False, spectre=True, capacity=True,
                    emx='solve', **build_args):
    """EMX of a built Passive_TOP (``build``: the passive_top_build result of this process, or the build arguments),
    the nport checks and the EM record.  ``emx='none'`` draws only.  Returns ``flux.passive_top.emx.v1`` ``{ok,
    status: trusted|untrusted|stale|quick|geometry_only|failed, interface, gds, snp, em_status, trusted, errors,
    warnings}``; never raises.  docs/FLUX_API.md section 15."""
    import flux_flow
    return flux_flow.passive_top_emx(build=build, run_dir=run_dir, em_spec=em_spec, emx_options=emx_options, quick=quick,
                                     spectre=spectre, capacity=capacity, emx=emx, **build_args)


def em_status(iface, expected_solver=None):
    """Is the EM result of an interface up to date?  Flux is the only judge (interface_v1.em_status, scheme b).
    ``{ok, status: fresh|stale|missing, fresh, reasons: [{code, message}], em_dep, errors, warnings}``; never raises."""
    import flux_flow
    return flux_flow.em_status(iface, expected_solver=expected_solver)


def passive_top_flow(profile, command_wrapper=None, status_interval=10.0, install_signals=True):
    """Run a ``flux.flow.profile.v1`` profile (dict or JSON file): build, EMX or draw only, em_status; writes
    status.json.  ``exit_code`` 0 / 1 / 2 / 3 as the tool rules.  docs/FLUX_API.md section 15."""
    import flux_flow
    return flux_flow.passive_top_flow(profile, command_wrapper=command_wrapper, status_interval=status_interval,
                                      install_signals=install_signals)


def describe():
    """Capability list (``flux describe --json``): version, commit, API list, schema versions, commands, exit codes."""
    import flux_flow
    return flux_flow.describe()


def passive_tune(iface, magnet, technology, structures=None, prior=None, bias=None, tolerance=0.10, top_k=5, seed=0,
                 confirm_k=3, search=None, limits=None, legs=None, require_k=None, q_floor=None):
    """Auto-tune one interface magnet over every structure of its class: quick models of a separate model fitter,
    Flux feasibility, then the best candidates confirmed with the exact structure switch in the interface.  Returns
    flux.passive.tune.v1 with ``selected.switch_spec``.  Never raises (``tune_failed``; status ``fmp_unavailable`` in
    an edition without the tuner).  ``legs``: leg limits of the magnet, making leg length and per-winding pitch search
    variables.  ``require_k``: a transformer's k must meet its signed target for ``target_met``; by default L alone
    decides and k is a soft search term.  ``q_floor``: the minimum winding Q the result must keep."""
    try:
        import passive_tune as pt
    except ImportError as exc:
        if getattr(exc, 'name', None) != 'passive_tune':
            raise
        return dict(schema='flux.passive.tune.v1', ok=False, status='fmp_unavailable', warnings=[],
                    errors=[dict(code='fmp_unavailable', message='Auto-tuning is not part of this edition of Flux Studio.')])
    try:
        return pt.tune(iface, magnet, technology, structures=structures, prior=prior, bias=bias, tolerance=tolerance,
                       top_k=top_k, seed=seed, confirm_k=confirm_k, search=search, limits=limits, legs=legs,
                       require_k=require_k, q_floor=q_floor)
    except Exception as exc:
        _reraise_optional(exc)
        import traceback
        return dict(schema=pt.TUNE_SCHEMA, ok=False, warnings=[],
                    errors=[dict(code='tune_failed', message='%s: %s' % (type(exc).__name__, exc),
                                 trace=traceback.format_exc()[-2000:])])


# ---------------------------------------------------------------------------------------------------------------------
# External UI (VCO Design Studio): version, offline sketch, form rules.  docs/FLUX_API.md section 11.

VERSION_SCHEMA = 'flux.version.v1'
SKETCH_SCHEMA = 'flux.sketch.v1'
ROOT = Path(__file__).resolve().parent
VERSION_FILE = ROOT / 'VERSION'
NOMINAL_TECHNOLOGY_FILE = ROOT / 'flux_nominal_technology.json'


def _source_version():
    """{commit, dirty, source[, release]}: git of the Flux folder itself, else the VERSION file (flux_version)."""
    import flux_version
    return flux_version.identity(ROOT, VERSION_FILE)


def catalog_sha256(body):
    """sha256 of the canonical JSON of a catalog without its ``version`` section (sort_keys, compact, UTF-8)."""
    import hashlib
    body = {key: value for key, value in body.items() if key != 'version'}
    text = json.dumps(body, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def em_dep_version():
    """EM dependency scheme of the interface-file writer; None in an edition without it."""
    try:
        import interface_v1
    except ImportError:
        return None
    return interface_v1.EM_DEP_VERSION


def _version(body):
    out = dict(schema=VERSION_SCHEMA, **_source_version())
    out.update(catalog_schema=CATALOG_SCHEMA, catalog_sha256=catalog_sha256(body),
               em_dep_version=em_dep_version())
    return out


def version():
    """Flux identity for a caller that caches catalog / form rules: ``commit`` (git rev-parse HEAD, or the VERSION
    file of a packaged copy), ``dirty`` (tracked files modified; None when unknown), ``source`` (git / VERSION /
    unknown), ``catalog_schema``, ``catalog_sha256`` (canonical JSON of catalog() without ``version``) and
    ``em_dep_version`` (interface em_dep hash scheme).  Also catalog()['version']."""
    return _version(_catalog_body())


def eval_rule(expr, values, defaults=None, types=None, structure=None):
    """Reference evaluator of the form rule expressions (flux.rule_expr.v1; catalog()['expression_syntax']).

    ``defaults`` fill only missing parameters; ``types`` ({name: type}) normalizes numbers as check() reads them.
    ``structure`` (a catalog id) supplies both from form_rules() when they are not given."""
    import flux_form
    if structure is not None and (defaults is None or types is None):
        rules = form_rules(structure)
        defaults = rules['defaults'] if defaults is None else defaults
        types = rules['types'] if types is None else types
    return flux_form.eval_rule(expr, values, defaults, types)


def form_values(structure_id, values):
    """The values the form rules see for a design's parameters: defaults only where missing, numbers normalized by
    type (form_rules evaluation step 1)."""
    import flux_form
    rules = form_rules(structure_id)
    values = dict(values or {})
    for name, value in structures.inferred_values(structure_id, values).items():
        if values.get(name) in (None, ''):
            values[name] = value            # as check() completes a new design
    return flux_form.form_values(values, rules['defaults'], rules['types'])


def _store_as(name):
    """Where a PGS / ring parameter lives at class level: {group: pgs | ring, key} (passive_registry.SHARED)."""
    import passive_registry as reg
    for group, mapping in reg.SHARED.items():
        for key, flux_name in mapping.items():
            if flux_name == name:
                return dict(group=group, key=key, path='%s.%s' % (group, key))
    return None


def form_rules(structure_id):
    """Everything a form needs for one structure: groups (display order), fields in display order with label_zh /
    help_zh / group / enabled_when / requires / excludes, defaults, constraints (check()'s combination rules, in
    reason precedence) and the expression syntax.  Unknown structure: ValueError."""
    import flux_form
    body = _catalog_body()
    entry = next((item for item in body['structures'] if item['id'] == structure_id), None)
    if entry is None:
        raise ValueError('unknown structure %r; catalog() lists %s' % (
            structure_id, ', '.join(item['id'] for item in body['structures'])))
    rank = {group: index for index, group in enumerate(flux_form.GROUP_ORDER)}
    ordered = sorted(enumerate(entry['parameters']), key=lambda pair: (rank[pair[1]['group']], pair[0]))
    fields = []
    for unused, item in ordered:
        fields.append({key: copy.deepcopy(item[key]) for key in (
            'name', 'label', 'label_zh', 'help_zh', 'group', 'type', 'unit', 'default', 'min', 'max', 'step',
            'options', 'options_zh', 'optional', 'enabled_when') if key in item})
        store = _store_as(item['name'])
        if store:
            fields[-1]['store_as'] = store
        fields[-1]['requires'] = [c['code'] for c in item['requires']]
        fields[-1]['excludes'] = [c['code'] for c in item['excludes']]
    constraints = []
    for constraint in flux_form.constraints(structure_id):
        constraints.append(dict(copy.deepcopy(constraint), kind='requires' if 'require' in constraint else 'excludes',
                                message=structures.REASONS.get(constraint['code']),
                                message_zh=flux_form.REASONS_ZH.get(constraint['code'])))
    import structure_rules
    new_options = structure_rules.hook(structure_id, 'new_design_options')
    new_options = dict(new_options()) if new_options else {}
    return dict(
        schema=flux_form.FORM_RULES_SCHEMA, structure=structure_id, version=_version(body),
        title=entry['title'], title_zh=entry.get('title_zh'),
        groups=copy.deepcopy(flux_form.GROUPS), fields=fields,
        defaults={item['name']: copy.deepcopy(item.get('default')) for item in entry['parameters']},
        types={item['name']: item['type'] for item in entry['parameters']},
        constraints=constraints, new_design_options=new_options,
        expression_syntax=copy.deepcopy(flux_form.EXPRESSION_SYNTAX),
        evaluation=[
            'values = the design parameters, defaults only for parameters the design does not have (a hidden field '
            'keeps its value: an imported legacy_implicit 1:1 keeps primary_turns = secondary_turns = 1), each '
            'normalized by types[name] as check() reads it (flux_api.form_values; "2" -> 2 for int / float).',
            'A field is shown / used when its enabled_when is true.  Hidden fields still go into the design and are '
            'read by check() and the constraints (e.g. tap_side with tap_lead none): keep their value; a new design '
            'that never had one uses the default.',
            'A constraint is violated when its "when" is true and, if it has "require", that is false.  The design '
            'is allowed when no constraint is violated; the first violated one (list order) is the reason code '
            'check() reports.  fields[].requires / excludes name the constraints that involve the field.',
            'Ranges (min / max / step / integer / options) are separate from the constraints: check() reports them '
            'as parameter_range / invalid_option / parameter_type.',
            'Geometric feasibility (PDK rules, TAP routing, leg_gap_infeasible) needs check(design, technology) or '
            'generate(); it is not part of the form rules.'],
        semantics=dict(flux_form.semantics(), structure=copy.deepcopy(entry['semantics'])))


def _nominal_technology():
    return json.loads(NOMINAL_TECHNOLOGY_FILE.read_text(encoding='utf-8'))


NOMINAL_NAME = 'flux_nominal'


def _is_nominal(entry):
    """Whether a resolved technology is the built-in nominal stack (also when passed explicitly by path or dict)."""
    if not entry:
        return False
    tech = entry.get('_tech') if isinstance(entry.get('_tech'), dict) else {}
    return tech.get('nominal') is True or NOMINAL_NAME in (tech.get('technology'), tech.get('name'),
                                                            entry.get('technology'), entry.get('name'))


def _layer_stack(entry):
    """Metal names bottom to top by the layer ``order`` (input list order only breaks ties / missing orders)."""
    layers = [layer for layer in ((entry or {}).get('layers') or []) if isinstance(layer, dict) and layer.get('name')]
    def key(pair):
        index, layer = pair
        order = layer.get('order')
        number = isinstance(order, (int, float)) and not isinstance(order, bool)
        return (0 if number else 1, order if number else 0, index)
    return [layer['name'] for unused, layer in sorted(enumerate(layers), key=key)]


def sketch(design, technology=None, include_vias=True):
    """Offline drawing of one design: polygons and centre lines per layer (um), vias, pins, bounds.

    Without ``technology`` the built-in nominal stack (flux_nominal_technology.json, metals NM1..NM6, grid
    0.005 um) is used; design layers naming metals the nominal stack lacks take its defaults (warning
    nominal_layers_ignored).  ``nominal`` is read from the resolved technology: true for the nominal stack however
    it is passed (None, its path, its dict), false for a real technology (snapshot, path or dict).
    ``layer_stack``: metals bottom to top by their ``order``.  Same validation as generate(); errors are returned, never raised.  Nothing is
    written and no OA / Virtuoso is used.
    """
    warnings = []
    errors, unused = _input_issues(design)
    if errors:              # same envelope check as check() / generate(): e.g. layers 123
        return dict(schema=SKETCH_SCHEMA, ok=False, nominal=technology is None, model=None,
                    units={'length': 'um'}, grid=None, layers={}, bounds=None, shapes={}, polylines={}, vias=[],
                    pins=[], warnings=[], errors=errors)
    if technology is None:
        technology = _nominal_technology()
    try:
        entry = _technology_entry(technology)
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        entry = None                         # generate() reports invalid_technology
    nominal = _is_nominal(entry)
    stack = _layer_stack(entry)
    if nominal and design.get('layers'):
        foreign = sorted(role for role, metal in design['layers'].items() if metal not in stack)
        if foreign:
            warnings.append(dict(part='design', code='nominal_layers_ignored', fields=['layers'],
                                 message='The nominal stack has no metal for the design layers of %s; they take the '
                                         'nominal defaults.' % ', '.join(foreign)))
            design = dict(design, layers={role: metal for role, metal in design['layers'].items()
                                          if role not in foreign})
    built = generate(design, technology, include_geometry=True)
    layer_set = None
    if nominal and not built.get('ok') and not design.get('layers'):
        # on the nominal stack a design without layers takes the registry layer sets of its structure
        # (the sets a structure switch uses on a real PDK, mapped by position from the top) in order, as the class
        # flow does; the library default layers (first attempt) only stay when none of them draws.
        import passive_registry as reg
        for index, item in enumerate((reg.STRUCTURE_DATA.get(design.get('model')) or {}).get('layer_sets') or []):
            layers = reg._layer_set(item, stack, {})
            if layers is None:
                continue
            trial = generate(dict(design, layers=layers), technology, include_geometry=True)
            if trial.get('ok'):
                built, layer_set = trial, index
                warnings.append(dict(part='design', code='nominal_layer_set', fields=['layers'],
                                     message='The library default metals do not draw this design on the nominal '
                                             'stack; registry layer set %d of %s is used.' % (index, design['model'])))
                break
    geometry = built.get('geometry') or {}
    out = dict(schema=SKETCH_SCHEMA, ok=bool(built.get('ok')), nominal=nominal, model=built.get('model'),
               units={'length': 'um'}, grid=built.get('grid'),
               layers=copy.deepcopy((built.get('design') or {}).get('layers') or {}),
               bounds=copy.deepcopy(built.get('bounds') or geometry.get('bounds')),
               shapes={}, polylines={}, vias=[], pins=[], warnings=warnings + list(built.get('warnings') or []),
               errors=list(built.get('errors') or []))
    if stack:
        out['layer_stack'] = stack
    if nominal:
        out['nominal_technology'] = dict(name=NOMINAL_NAME, grid=built.get('grid'), layer_stack=stack,
                                         note='sketch only, not a PDK', layer_set=layer_set)
    for poly in geometry.get('polygons', []):
        layer = poly.get('layer')
        shape = dict(points=copy.deepcopy(poly.get('points')), part=poly.get('part'), net=poly.get('net'))
        if poly.get('feature'):
            shape['feature'] = poly['feature']
        out['shapes'].setdefault(layer, []).append(shape)
        if poly.get('centerline') and poly.get('width'):
            out['polylines'].setdefault(layer, []).append(dict(points=copy.deepcopy(poly['centerline']),
                                                               width=poly['width'], part=poly.get('part'),
                                                               net=poly.get('net')))
    if include_vias:
        for via in geometry.get('vias', []):
            out['vias'].append(dict(bbox=copy.deepcopy(via.get('bbox')), lower=via.get('lower'),
                                    upper=via.get('upper'), part=via.get('part')))
    for pin in built.get('pins') or []:
        out['pins'].append(dict(name=pin['name'], layer=pin['layer'], position=pin['center'], bbox=pin['bbox'],
                                access_direction=pin.get('access_direction'), terminal=pin.get('terminal'),
                                winding=pin.get('winding')))
    return out


# ---------------------------------------------------------------------------------------------------------------------
# Design Studio requests (docs/FLUX_API.md 11.9 - 11.12): flux_ds.py

def tap_capability(technology=None, structures=None, design=None, offsets=True):
    """{structures: {id: {CT | PCT | SCT | PCT+SCT: {capable, probe, tried, codes, reason?, design_check?}}},
    nominal, ...}: which centre TAPs each structure draws on this technology, decided by generating probe designs
    (nominal stack without one); capable null = no probe drew it (not proven impossible); ``design`` checks the
    caller's own parameters too; ``offsets``: min_offset (smallest offset parameter) per layer set, where a
    structure has one."""
    import flux_ds
    return flux_ds.tap_capability(technology, structures, design, offsets)


def compat():
    """flux.compat.v1: per structure / port layout / feature the record of where it lives, the contract
    section (``since`` is null in this edition); em_dep versions."""
    import flux_ds
    return flux_ds.compat()


def extent(design, technology=None):
    """flux.extent.v1: estimated coil_bounds / bounds (um) from the parameters, without drawing; warnings
    ring_extent_below_coil / pgs_extent_below_coil."""
    import flux_ds
    try:
        return flux_ds.extent(design, technology)
    except Exception as exc:
        _reraise_optional(exc)
        return dict(schema=flux_ds.EXTENT_SCHEMA, ok=False, estimate=True,
                    errors=[dict(part='design', code='extent_failed', message='%s: %s' % (type(exc).__name__, exc))])


def feasible_layouts(active, structures=None):
    """flux.feasible_layouts.v1: the port layouts (structure, layout, move, set, when) that keep an Active leg
    signature (flux.active_signature.v1 draft, flux_ds.ACTIVE_SIGNATURE_DRAFT)."""
    import flux_ds
    return flux_ds.feasible_layouts(active, structures)


# ---------------------------------------------------------------------------------------------------------------------
# DS pre-simulation / EM import (docs/FLUX_API.md 12): design digest, quick model.

DIGEST_SCHEMA = 'flux.design_digest.v1'


def canonical_design(design, stored=False):
    """The geometric content of a design in canonical form (see _canonical_once), made idempotent:
    ``canonical_design(canonical_design(x)) == canonical_design(x)``.  One pass can leave a value that the next
    normalization treats as a default (``tap_lead_end`` 4e-10 rounds to 0.0, and a 0.0 is dropped like the blank
    default); the pass is repeated on its own result until nothing changes, so a value that rounds to the default is
    handled like one that already was."""
    current = _canonical_once(design, stored)
    for unused in range(4):
        again = _canonical_once({k: v for k, v in current.items() if k != 'schema'})
        if again == current:
            return current
        current = again
    raise ValueError('the design has no stable canonical form')


def _canonical_once(design, stored=False):
    """The geometric content of a design in canonical form: {schema, model, parameters, layers[, leg_pins]}.

    normalize() (migration, schema defaults), then every parameter of the model's schema typed by the catalog
    (int / float numbers, numeric strings converted; floats rounded to 1e-9), None dropped; layers of the model's
    roles with a metal name; leg_pins when given.  Non-geometric keys (library, cell, structure, schema, provenance)
    and unknown parameters are left out.  Raises ValueError for an invalid design.
    """
    import math
    import flux_form
    if isinstance(design, dict) and isinstance(design.get('layers'), dict) and None in design['layers'].values():
        # a None metal is no metal (a hand-off's layers_filled uses it for a role the design does not use)
        design = dict(design, layers={r: m for r, m in design['layers'].items() if m is not None})
    normalized = normalize(design, stored)
    model = normalized['model']
    definition = _models()[model]
    types = {}
    for field in definition['parameter_schema']:
        types[field['name']] = _field_entry(field, model)['type']
    parameters = {}
    for name, value in (normalized.get('parameters') or {}).items():
        if name not in types:
            continue
        value = flux_form.normalize_value(value, types[name])
        if value is None:
            continue
        if types[name] in ('int', 'float') and (isinstance(value, bool) or not isinstance(value, (int, float))):
            # a number field that does not convert ("oops", true): no digest
            raise ValueError('parameter %s must be a number, not %r' % (name, value))
        if isinstance(value, float):
            if not math.isfinite(value):
                raise ValueError('parameter %s is not finite' % name)
            value = round(value, 9) + 0.0          # -0.0 -> 0.0
            if types[name] == 'int' and value == int(value):
                value = int(value)
            elif types[name] == 'float':
                value = float(value)
        elif isinstance(value, int) and not isinstance(value, bool):
            try:
                as_float = float(value)
            except OverflowError:
                raise ValueError('parameter %s is out of range' % name)
            if types[name] == 'float':
                value = as_float
        parameters[name] = value
    roles = set(definition['layer_roles'])
    layers = {role: metal for role, metal in (normalized.get('layers') or {}).items()
              if role in roles and isinstance(metal, str) and metal}
    out = dict(schema=DIGEST_SCHEMA, model=model, parameters=parameters, layers=layers)
    if normalized.get('leg_pins'):
        out['leg_pins'] = _canonical_numbers(copy.deepcopy(normalized['leg_pins']))
    return out


def _canonical_numbers(node):
    """Floats of a nested structure (leg_pins) rounded to 1e-9 with -0.0 -> 0.0; non-finite -> ValueError."""
    import math
    if isinstance(node, dict):
        return {k: _canonical_numbers(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_canonical_numbers(v) for v in node]
    if isinstance(node, float):
        if not math.isfinite(node):
            raise ValueError('leg_pins hold a non-finite number')
        return round(node, 9) + 0.0
    return node


def default_layers(model, technology, parameters=None, layers=None):
    """The layer overlay Flux applies to a design of ``model`` on ``technology`` (docs/FLUX_API.md 12.1b).

    ``layers`` (role -> metal) are the roles the design names itself.  The result is the overlay to lay over them,
    ``{**layers, **default_layers(model, tech, parameters, layers)}`` being the layers of the draft Flux builds, whose
    design_digest is the hand-off's ``flux_design_sha256``: the library default (backend.fill_layers) of every role
    the design uses (``tap`` / ``secondary_tap`` only when it has such a TAP, ``lead`` never; ``tap`` is moved off
    the body and underpass metals only when the stack has a third metal, with two metals it may equal one of them;
    a structure pack may keep its own set), and None for a given role the design does not use.
    With ``layers=None`` it is the complete default set.  ``parameters`` (defaults filled in) decide which roles
    are used.  Raises ValueError for an unknown model or an unusable technology."""
    import backend
    definition = _models().get(model)
    if definition is None:
        raise ValueError('unknown model %r' % (model,))
    entry = _technology_entry(technology)
    if entry is None:
        raise ValueError('a technology is required')
    if '_tech' not in entry:
        raise ValueError('the technology has no layer stack')
    complete = normalize({'model': model, 'parameters': dict(parameters or {})})['parameters']
    import ds_handoff
    given = dict(layers or {})
    final = backend.final_layers(entry, model, complete, given, definition['layer_roles'])
    return ds_handoff.layers_overlay({r: m for r, m in given.items() if r in definition['layer_roles']}, final,
                                     set(definition['layer_roles']))


def design_digest(design, stored=False):
    """sha256 (hex) of canonical_design(design): the identity of the geometry DS and Flux both compute.  Equal for
    designs that differ only in defaults spelled out, number types ("8", 8, 8.0), None values or non-geometric keys."""
    import hashlib
    text = json.dumps(canonical_design(design, stored), sort_keys=True, separators=(',', ':'), ensure_ascii=False,
                      allow_nan=False)
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def quick_model(design, technology=None, f_hz=None, f0_hz=None, legs=None, elements=True, name=None, gate=None,
                pack=None):
    """flux.quick_model.v1 of one design (docs/FLUX_API.md 12.2): the quick parametric model of a separate model
    fitter on the realized design, plus design_sha256 (design_digest) and the Flux version.  ``legs``: None (only the
    design's own leads), {'length_um': x} or {std port: {'length_um': x}}.  Never raises: status ok /
    fit_gate_failed / out_of_domain / unsupported_structure / invalid_input / fmp_unavailable (no fitter)."""
    try:
        import flux_quick
    except ImportError:
        return _quick_unavailable(design)
    try:
        return flux_quick.quick_model(design, technology=technology, f_hz=f_hz, f0_hz=f0_hz, legs=legs,
                                      elements=elements, name=name, gate=gate, pack=pack)
    except Exception as exc:
        _reraise_optional(exc)
        return dict(schema=QUICK_SCHEMA, status='invalid_input', warnings=[], reasons=[str(exc)],
                    errors=[dict(code='quick_model_failed', message='%s: %s' % (type(exc).__name__, exc))])


def _quick_unavailable(design):
    """quick_model without the fitter: check the design and digest it, then report ``fmp_unavailable``."""
    import passive_registry as reg
    ident = _source_version()
    out = dict(schema=QUICK_SCHEMA, status='ok', structure=None, reasons=[], errors=[], warnings=[],
               flux={k: ident.get(k) for k in ('commit', 'dirty', 'source')})
    issues, unused = _input_issues(design)
    if issues:
        out.update(status='invalid_input', errors=issues, reasons=[e['message'] for e in issues])
        return out
    try:
        canonical = canonical_design(design)
        out['design_sha256'] = design_digest(design)
    except ValueError as exc:
        out.update(status='invalid_input', reasons=[str(exc)], errors=[dict(code='invalid_design', message=str(exc))])
        return out
    structure = canonical['model']
    out['structure'] = structure
    out['class'] = reg.structure_class(structure) if structure in reg.STRUCTURE_DATA else None
    out['parameters'] = copy.deepcopy(canonical['parameters'])
    reason = 'The quick-model fitter is not part of this edition.'
    out.update(status='fmp_unavailable', reasons=[reason], errors=[dict(code='fmp_unavailable', message=reason)])
    return out


# ---------------------------------------------------------------------------------------------------------------------
# Optional modules: an edition without one answers with a structured "unavailable" result, not an ImportError.
OPTIONAL_MODULES = frozenset(('interface_v1', 'layer_roles', 'passive_tune', 'flux_flow', 'flux_quick'))


def _reraise_optional(exc):
    """Inside a never-raises handler: let a missing optional module through to the public-function guard."""
    if isinstance(exc, ImportError) and getattr(exc, 'name', None) in OPTIONAL_MODULES:
        raise exc


def _unavailable(name, module):
    return dict(ok=False, status='unavailable', warnings=[],
                errors=[dict(code='module_unavailable', module=module, part='edition',
                             message='%s needs the optional module %s, which is not part of this edition.'
                                     % (name, module))])


def _guard_optional(function):
    @functools.wraps(function)
    def call(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except ImportError as exc:
            if getattr(exc, 'name', None) in OPTIONAL_MODULES:
                return _unavailable(function.__name__, exc.name)
            raise
    return call


def _guard_public_functions():
    namespace = globals()
    for name, value in list(namespace.items()):
        if not name.startswith('_') and inspect.isfunction(value) and value.__module__ == __name__:
            namespace[name] = _guard_optional(value)


_guard_public_functions()
