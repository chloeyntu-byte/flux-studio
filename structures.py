"""Winding model metadata, parameter screening and the TAP-lead resolution shared by all structures.

The open-source core builds one structure, the symmetric differential inductor (passive_symmetric.py).
Every other structure is registered at run time by a structure pack (structure_packs.py,
docs/STRUCTURE_PACKS.md) through ``register_structure``.  The rules of a pack structure (option
combinations, inferred parameters, TAP metal use, symmetry, stored-design migration) are registered
with it (structure_rules.py); the functions here dispatch to them and give a neutral answer for a
structure whose pack is not loaded.
"""
import copy
import math

import geometry as common
import leg_gaps
import structure_rules


def _field(name, label, default, minimum, maximum, step=0.1, integer=False):
    field = {'name': name, 'label': label, 'part': 'body', 'default': default,
             'min': minimum, 'max': maximum, 'step': step, 'unit': 'um'}
    if integer:
        field.update({'integer': True, 'unit': 'turns'})
    return field


# Fields of one symmetric winding (the differential inductor; structure packs may start from them).
_INDUCTOR_FIELDS = [
    _field('inner_diameter', 'Inner opening diameter', 100, 30, 1000),
    _field('width', 'Winding width', 8, 0.1, 100),
    _field('spacing', 'Turn spacing', 8, 0.1, 100),
    _field('turns', 'Turns', 2, 1, 8, 1, True),
    _field('leg_length', 'Lead extension', 45, 5, 500),
    _field('terminal_gap', 'Terminal edge gap', 12, 0.1, 200),
    {'name': 'center_tap', 'label': 'Add center TAP', 'part': 'body', 'type': 'boolean', 'default': False, 'import_default': True},
]
_DIFFERENTIAL_SCHEMA = copy.deepcopy(_INDUCTOR_FIELDS)
# Leg rounding: 'exact' (new designs; drawn leg gaps never below the request) or
# 'legacy' (files written before it): the former rounding, so stored geometry
# stays point for point.  Not a user option: hidden (applies to no style),
# carried by saved files.
_LEG_QUANTIZATION = {'name': 'leg_quantization', 'label': 'Leg rounding (stored designs)', 'part': 'body',
                     'type': 'enum', 'options': ['exact', 'legacy'], 'default': 'exact', 'import_default': 'legacy',
                     'applies': {'winding_style': []}}
_DIFFERENTIAL_SCHEMA.append(copy.deepcopy(_LEG_QUANTIZATION))
# TAP lead: 'routed' (lead from the TAP to the cell edge, as before) or 'none'
# (pin directly on the TAP stack's landing on the TAP metal; no lead at all).
_TAP_LEAD = {'name': 'tap_lead', 'label': 'TAP lead', 'part': 'body', 'type': 'enum',
             'options': ['auto', 'routed', 'lateral', 'none'], 'default': 'auto', 'import_default': 'routed'}
# TAP lead end (contract 27.9 item 2): where a routed TAP lead stops, as the distance from the coil centre along
# its exit (the outer edge of the TAP pin); 0 = with the legs (leg_length, as before).  Lets the TAP reach the
# landing Active planned while the coil is retuned (passive_registry.locate_taps).
_TAP_LEAD_END = dict(_field('tap_lead_end', 'Routed TAP lead end from the coil centre (blank = with the legs)', None, 0, 2000),
                     optional=True,
                     applies={'tap_lead': ['auto', 'routed']})
_DIFFERENTIAL_SCHEMA.append(copy.deepcopy(_TAP_LEAD))
_DIFFERENTIAL_SCHEMA.append(copy.deepcopy(_TAP_LEAD_END))


def _known(model):
    """Whether ``model`` is a registered model (built in, structure pack or register_model)."""
    if not isinstance(model, str):
        return False
    if model in _MODELS:
        return True
    import backend
    return backend._model_source(model) is not None


def style_defaults():
    """Values field_applies reads for a parameter a design does not have (core and registered structures)."""
    return _STYLE_DEFAULTS


def field_applies(field, parameters):
    """Whether a schema field is used by the design's selected style/placement."""
    rule = field.get('applies') if isinstance(field, dict) else None
    if not rule:
        return True
    p = parameters or {}
    for key, allowed in rule.items():
        value = p.get(key, _STYLE_DEFAULTS.get(key))
        if value not in allowed:
            return False
    return True


def inferred_values(model, parameters):
    """Parameters a structure derives when a design does not give them ({name: value}; hook ``inferred``).

    Each caller fills a name only where its own design lacks it (a new design: key missing; a form: blank)."""
    rule = structure_rules.hook(model, 'inferred')
    return dict(rule(parameters or {})) if rule else {}


def import_default_value(model, field, parameters, fallback=None):
    """Value of a schema field missing from a stored design: what the field's ``import_default`` stands for.

    A plain value is used as it is; a structure may derive it from the other parameters (hook
    ``import_default``, e.g. a placement implied by the turns).  ``fallback`` when the field has none."""
    value = field.get('import_default')
    if value is None or isinstance(value, bool):
        return fallback
    rule = structure_rules.hook(model, 'import_default')
    derived = rule(field, parameters or {}) if rule else None
    return copy.deepcopy(value) if derived is None else derived


# Reason codes of the option checks (catalog reason_codes, precedence order): read as structures.REASONS /
# REASON_PRECEDENCE (module __getattr__ below: the packs are discovered first); structure packs add theirs.
_REASONS = structure_rules.LazyDict()
dict.update(_REASONS, leg_gaps.REASONS)
_REASON_PRECEDENCE = ['leg_gap_infeasible']
_PACK_TABLES = {'REASONS': '_REASONS', 'REASON_PRECEDENCE': '_REASON_PRECEDENCE'}


def option_issue(model, parameters):
    """Topological issue of a design's option combination (hook ``option_issue``), or None.

    Returns {'code', 'message', 'fields'}; never depends on the PDK.  check(), generate() and the UI option
    lists use it."""
    rule = structure_rules.hook(model, 'option_issue')
    return rule(parameters or {}) if rule else None


# Boolean switches that each add one TAP terminal (CTAP, PCT, SCT); the 'tap' metal role is
# required only while at least one of them is on.
TAP_SWITCHES = ('center_tap', 'primary_center_tap', 'secondary_center_tap')


def tap_enabled(parameters):
    return any((parameters or {}).get(name) is True for name in TAP_SWITCHES)


def tap_layer_required(model, parameters):
    """Whether a design uses its 'tap' metal role.

    Shared by the generators, UI enable state, local validation, design
    serialization and backend layer defaults.  Any enabled centre TAP; a
    structure may use (or keep) its TAP metal on other conditions (hook
    ``tap_layer_required``).
    """
    if not structure_rules.known(model):
        return False                       # a structure whose pack is not loaded uses no metal here
    rule = structure_rules.hook(model, 'tap_layer_required')
    if rule is not None:
        return bool(rule(parameters or {}))
    return tap_enabled(parameters)


# Former model ids of stored designs: {former id: structure that draws such designs now}.  A design file without
# a model id was written before model ids existed and has the first one.  The structure's pack migrates them
# (hook migrate_design); without it they are refused with PackRequired.
LEGACY_MODEL = 'transformer_implicit'
LEGACY_MODELS = {LEGACY_MODEL: 'coplanar_transformer'}


class PackRequired(ValueError):
    """A design needs a structure whose pack is not loaded (``structure``; ``model`` as the design names it).

    Reported as ``invalid_design`` (fields ``model``) whose message names the structure pack needed; the API's
    error records keep their keys (part, code, message, fields)."""
    code = 'invalid_design'
    reason = 'structure_pack_required'

    def __init__(self, model):
        self.model = model
        self.structure = LEGACY_MODELS.get(model, model) if isinstance(model, str) else model
        pack = '%s structure pack (%s)' % (self.structure, str(self.structure).replace('_', ' '))
        if self.structure != model:
            text = ('Structure pack required: former %s designs are drawn by the %s, which is not loaded. Install '
                    'it (FLUX_PACKS or the packs/ folder) and restart Flux.' % (model, pack))
        else:
            text = ('Unsupported body model %r: it needs the %s, which is not loaded. If it comes from a structure '
                    'pack, load that pack first (FLUX_PACKS or the packs/ folder) and restart Flux.' % (model, pack))
        ValueError.__init__(self, text)

    def issue(self):
        return dict(part='design', code=self.code, message=str(self), fields=['model'])


def pack_required(model):
    """PackRequired for a design model no registered structure draws (None when it can be read)."""
    if not isinstance(model, str):
        return None
    target = LEGACY_MODELS.get(model, model)
    return None if _known(target) else PackRequired(model)


def migrate_design(design, strict=False):
    """Rewrite a design stored under a former model id (LEGACY_MODELS) as the structure that now draws it.

    The structure's pack does the rewriting (hook ``migrate_design(design, strict)``).  A design without
    ``model`` is a v1 file of LEGACY_MODEL.  Without that pack, and for every other design, the design is
    returned unchanged (callers report PackRequired).
    """
    if not isinstance(design, dict):
        return design
    model = design.get('model', LEGACY_MODEL)
    target = LEGACY_MODELS.get(model) if isinstance(model, str) else None
    rule = structure_rules.hook(target, 'migrate_design') if target else None
    return rule(design, strict) if rule else design


# Metal roles a design uses only when its rules say so ('tap': any centre TAP, see tap_layer_required).
OPTIONAL_ROLES = ('tap', 'secondary_tap', 'lead')


def role_required(model, role, parameters):
    """Whether a metal role is used by the design (hook ``role_required(role, parameters)`` decides first)."""
    if not structure_rules.known(model):
        return False
    rule = structure_rules.hook(model, 'role_required')
    if rule is not None:
        decided = rule(role, parameters or {})
        if decided is not None:
            return bool(decided)
    if role == 'tap':
        return tap_layer_required(model, parameters)
    return role not in OPTIONAL_ROLES


def apply_import_defaults(design):
    """Fill parameters a saved design predates with the value it implied.

    First rewrites a design stored under a former model id (migrate_design).
    A schema field whose ``import_default`` is a value (not the boolean
    'fill on import' marker) states what files written before the field
    existed meant (import_default_value).  Used by every path that reads a
    stored design (presets, design files, minimal JSON, campaign history,
    feasibility CLI); new designs keep the schema default.

    A design that omits ``parameters`` is migrated as if it had ``{}``.  Never
    raises: malformed input is returned unchanged for the normal validation to
    report.
    """
    if not isinstance(design, dict):
        return design
    migrate_design(design)
    model = design.get('model', LEGACY_MODEL)
    definition = _MODELS.get(model) if isinstance(model, str) else None
    if definition is None:
        return design
    if design.get('parameters') is None:
        design['parameters'] = {}
    if not isinstance(design['parameters'], dict):
        return design
    for field in definition['parameter_schema']:
        value = field.get('import_default')
        if value is None or isinstance(value, bool) or field['name'] in design['parameters']:
            continue
        design['parameters'][field['name']] = import_default_value(model, field, design['parameters'])
    return design


_RULE_POLICY = {'name': 'rule_policy', 'label': 'PDK rule conflicts', 'part': 'body',
                'options': ['warn', 'strict'], 'default': 'warn', 'import_default': True}


def _definition(model_id, title, description, schema, roles):
    schema = copy.deepcopy(schema) + [copy.deepcopy(_RULE_POLICY)]
    return {'id': model_id, 'title': title, 'description': description,
            'defaults': {field['name']: field['default'] for field in schema},
            'parameter_schema': schema, 'layer_roles': roles}


# The model registries and the rule tables packs extend load the structure packs on their first read
# (structure_rules.LazyDict / LazyList), whichever entry point reads them first.
MODEL_DEFINITIONS = structure_rules.LazyList([
    _definition('differential_inductor', 'Differential inductor · Symmetric / optional TAP',
                'Mirror-symmetric serial winding, alternating crossovers, optional true midpoint TAP.',
                _DIFFERENTIAL_SCHEMA, ['body', 'crossing', 'tap']),
])
_MODELS = structure_rules.LazyDict((definition['id'], definition) for definition in list.__iter__(MODEL_DEFINITIONS))
# Defaults field_applies reads for a missing key; structure packs add the style defaults of their schemas.
_STYLE_DEFAULTS = structure_rules.LazyDict(list.__getitem__(MODEL_DEFINITIONS, 0)['defaults'])
# Builders of structures registered by structure packs: model -> builder(result, layers, technology, model)
_STRUCTURE_BUILDERS = {}


def register_structure(definition, builder):
    """Add a structure-pack model to the catalog; ``builder(result, layers, technology, model)`` draws it
    after the shared parameter validation (result['parameters'] holds the screened values)."""
    if definition['id'] in _MODELS:
        raise ValueError('Structure %r is already registered.' % definition['id'])
    MODEL_DEFINITIONS.append(definition)
    _MODELS[definition['id']] = definition
    _STRUCTURE_BUILDERS[definition['id']] = builder


def unregister_structure(model):
    if model == 'differential_inductor':
        return
    MODEL_DEFINITIONS[:] = [item for item in MODEL_DEFINITIONS if item['id'] != model]
    _MODELS.pop(model, None)
    _STRUCTURE_BUILDERS.pop(model, None)


def _error(part, code, message, fields=None):
    return {'part': part, 'code': code, 'message': message, 'fields': fields or []}


def _turn_step(field):
    """A non-integer turn count with its own step (e.g. half turns): values must lie on that step."""
    return field.get('unit') == 'turns' and not field.get('integer') and bool(field.get('step'))


def _on_step(value, step):
    count = value / float(step)
    return abs(count - round(count)) < 1e-9


def validate_parameters(model, p):
    """Type/range errors of a complete parameter dict; coerces numbers in place."""
    definition = _MODELS[model]
    errors = []
    for field in definition['parameter_schema']:
        name = field['name']
        if field.get('optional') and p.get(name) in (None, ''):
            p[name] = None
            continue
        if field.get('type') == 'boolean':
            if not isinstance(p[name], bool):
                errors.append(_error('body', 'parameter_type', '%s must be true or false.' % name, [name]))
            continue
        if field.get('options'):
            if p[name] not in field['options']:
                errors.append(_error('body', 'invalid_option', 'Unsupported %s option.' % name, [name]))
            continue
        try:
            if isinstance(p[name], bool):
                raise ValueError()
            value = float(p[name])
            if not math.isfinite(value) or not field['min'] <= value <= field['max']:
                raise ValueError()
            if field.get('integer') and (isinstance(p[name], bool) or value != int(value)):
                raise ValueError()
            if _turn_step(field) and not _on_step(value, field['step']):
                raise ValueError()
            p[name] = int(value) if field.get('integer') else value
        except (ValueError, TypeError, OverflowError):
            suffix = (' integer turns' if field.get('integer') else
                      ' turns in %g-turn increments' % field['step'] if _turn_step(field) else ' um')
            errors.append(_error('body', 'parameter_range',
                '%s must be between %s and %s%s.' % (field['label'], field['min'], field['max'], suffix), [name]))
    return errors


TAP_FALLBACK_CODES = ('tap_side_axis_conflict', 'tap_side_blocked_by_hop')


# Errors that no other TAP lead can fix: option combinations and the TAP contact itself.
TAP_NOT_LEAD_CODES = ('tap_side_not_applicable', 'tap_side_requires_routed_lead', 'tap_midpoint_blocked',
                      'tap_midpoint', 'tap_midpoint_offset', 'leg_gap_not_applicable', 'leg_gap_direct_interleaved')


def _lead_error(error):
    """Whether an error comes from a TAP lead (another lead might succeed).

    TAP codes other than option/contact errors count; so does a short whose
    colliding shapes include a TAP shape (geometry.validate_geometry records
    them in ``sources``, e.g. a vertical TAP lead crossing the ring on its own
    metal).
    """
    code = error.get('code', '')
    if code in TAP_NOT_LEAD_CODES or error.get('tap_shape') == 'stack':
        return False
    if code.startswith('tap_'):
        return True
    sources = error.get('sources', [])
    # A collision of a TAP lead (not the stack at its contact) with anything else.
    return any(source.endswith('/tap') and not source.startswith('tap_contact/') for source in sources)


def _mark_resolved(result, lead, reason):
    names = {port['name'] for port in result.get('geometry', {}).get('ports', [])} & {'PCT', 'SCT', 'CTAP'}
    result.setdefault('geometry', {}).setdefault('metrics', {})['tap_lead_resolved'] = {
        name: dict(lead=lead, reason=reason) for name in sorted(names)}


def tap_lead_gap(geometry):
    """Smallest drawn distance between the PCT and SCT leads on one metal (None: fewer than two leads)."""
    leads = {}
    for poly in geometry.get('polygons', []):
        if poly.get('points') and poly.get('feature') in ('tap_route', 'tap_lateral') and poly.get('tap_terminal'):
            leads.setdefault(poly['tap_terminal'], []).append(poly)
    if len(leads) < 2 or not {'PCT', 'SCT'} <= set(leads):
        return None
    pairs = [common.polygon_distance(a['points'], b['points']) for a in leads['PCT'] for b in leads['SCT']
             if a['layer'] == b['layer']]
    return min(pairs) if pairs else None


def _lead_flaws(result, wanted=None):
    """Lead problems of a generated result that another tap_lead may avoid (codes).

    Spacing issues (errors or warnings) whose shapes include a TAP lead, and
    two TAP leads on one metal closer than metrics.tap_lead_spacing
    (lateral_tap_spacing, measured on the drawn leads).
    """
    flaws = set()
    for issue in result.get('errors', []) + result.get('warnings', []):
        if issue.get('code') in ('metal_spacing', 'tap_spacing') and _lead_error(issue):
            flaws.add(issue['code'])
    metrics = (result.get('geometry') or {}).get('metrics', {})
    gap = tap_lead_gap(result.get('geometry') or {})
    wanted = metrics.get('tap_lead_spacing') if wanted is None else wanted
    if gap is not None and wanted is not None and gap + 1e-6 < wanted:
        flaws.add('lateral_tap_spacing')
    return sorted(flaws)


def _lead_accepted(result, wanted=None):
    return bool(result.get('ok')) and not _lead_flaws(result, wanted)


def is_tap_contact(poly):
    """A landing of the via stack at a TAP's contact (not part of a lead).

    The contact stacks are the only TAP landings that carry tap_terminal
    (lead landings, e.g. drops to the winding metal, do not); the
    differential inductor tags its contact stack section 'tap_mid'.
    """
    return poly.get('feature') == 'via_landing' and (bool(poly.get('tap_terminal')) or poly.get('section') == 'tap_mid')


def _contact_error(error):
    """An error at a TAP contact (its via stack), not at its lead."""
    if error.get('code') in TAP_NOT_LEAD_CODES or error.get('tap_shape') == 'stack':
        return True
    return any(source.startswith('tap_contact/') for source in error.get('sources', []))


def _tap_failure(errors):
    """Whether every error is a TAP lead error (so another TAP lead might succeed)."""
    return bool(errors) and all(_lead_error(error) for error in errors)


def generate_model(parameters, layers, technology, model='differential_inductor'):
    """Build a registered winding model; metrics.tap_lead_resolved is always a dict (see _generate_model)."""
    result = _generate_model(parameters, layers, technology, model)
    metrics = result.setdefault('geometry', {}).setdefault('metrics', {})
    resolved = dict(metrics.get('tap_lead_resolved') or {})
    mode = tap_lead(result.get('parameters') or {})
    for port in result['geometry'].get('ports', []):
        if port.get('kind') == 'tap' and port['name'] not in resolved:
            # Explicit modes (and any TAP the generator did not annotate): the mode itself.
            resolved[port['name']] = dict(lead=mode if mode != 'auto' else 'routed',
                                          reason='tap_lead %s' % mode if mode != 'auto' else 'tap_lead auto')
    metrics['tap_lead_resolved'] = resolved
    return result


def _generate_model(parameters, layers, technology, model='differential_inductor'):
    """Build a registered winding model and reuse the common postprocessor.

    tap_lead 'auto' (default for new designs) is resolved per TAP by the
    generators: a vertical lead on the side of the cell without legs, else a
    lateral lead (tap_lateral.py); metrics.tap_lead_resolved says which.  When
    the result still fails on TAP errors only, all TAPs are drawn lateral once
    more (warning tap_lateral_fallback); failing that, tap_lead_infeasible.
    """
    definition = _MODELS.get(model)
    p = copy.deepcopy(definition['defaults']) if definition else {}
    p.update(parameters or {})
    for name, value in inferred_values(model, p).items():
        if name not in (parameters or {}):
            p[name] = value
    if definition is not None and p.get('tap_lead') == 'auto' and p.get('tap_side') == 'leg_side':
        # An explicit leg_side asks for the routed lead between the legs: resolved before any check, so
        # the routed reason codes (tap_side_axis_conflict ...) are reported as for tap_lead routed.
        result = _generate_resolved(dict(copy.deepcopy(p), tap_lead='routed'), layers, technology, model, definition)
        result['parameters']['tap_lead'] = 'auto'
        _mark_resolved(result, 'routed', 'tap_side leg_side asks for the routed lead')
        return result
    if definition is not None and p.get('tap_lead') == 'auto' and tap_enabled(p):
        # Parameter and option-combination errors first, exactly as flux_api.check(): no fallback hides them.
        early = validate_parameters(model, copy.deepcopy(p)) or [issue for issue in [option_issue(model, p)] if issue]
        if early:
            return _generate_resolved(p, layers, technology, model, definition)
        first = _generate_resolved(copy.deepcopy(p), layers, technology, model, definition)
        off_axis = [name for name, value in (first.get('geometry') or {}).get('metrics', {}).get(
            'tap_lead_resolved', {}).items() if value.get('reason') == 'off-axis contact']
        if off_axis and p.get('tap_side') == 'opposite_side':
            # An explicit opposite_side asks for a lead, which an off-axis contact does not get from auto:
            # the routed lead is the one that keeps L (EMX checks: the routed lead keeps the tap-to-end balance).
            routed = _generate_resolved(dict(copy.deepcopy(p), tap_lead='routed'), layers, technology, model,
                                        definition)
            routed['parameters']['tap_lead'] = 'auto'
            _mark_resolved(routed, 'routed', 'off-axis contact; tap_side opposite_side asks for a lead')
            # Still tap_lead auto: its acceptance (section 8.7) binds these leads too, the spacing included.
            wanted = (first.get('geometry') or {}).get('metrics', {}).get('tap_lead_spacing')
            if wanted is not None:
                routed['geometry'].setdefault('metrics', {})['tap_lead_spacing'] = wanted
            if routed.get('ok') and 'lateral_tap_spacing' in _lead_flaws(routed, wanted):
                routed['ok'] = False
                routed['errors'].append(_error('tap', 'tap_lead_spacing',
                    'The PCT and SCT routed leads (tap_side opposite_side, off-axis contacts) are %.3f um apart, '
                    'below lateral_tap_spacing %.3f um; lower lateral_tap_spacing, enlarge the coil, or use tap_side '
                    'auto (pins on the TAP stacks).' % (tap_lead_gap(routed['geometry']), wanted),
                    ['lateral_tap_spacing', 'tap_side', 'tap_lead']))
            return routed
        if _lead_accepted(first):
            return first
        if any(_contact_error(issue) for issue in first.get('errors', [])):
            return first           # the TAP contact itself fails: no other lead helps, keep the diagnosis
        lead_problem = _tap_failure(first.get('errors')) or _lead_flaws(first)
        if not lead_problem:
            return first           # not a lead problem (e.g. no TAP stack fits the contact): errors as they are
        reasons = ', '.join(_lead_flaws(first) or sorted({error['code'] for error in first['errors']}))
        # All TAPs lateral, then the former routed leads; each must pass the same lead checks.
        lateral = _generate_resolved(dict(copy.deepcopy(p), tap_lead='lateral', tap_side='auto'), layers, technology,
                                     model, definition)
        # The spacing auto asked for binds every fallback, the routed one included.
        wanted = ((first.get('geometry') or {}).get('metrics', {}).get('tap_lead_spacing') or
                  (lateral.get('geometry') or {}).get('metrics', {}).get('tap_lead_spacing'))
        if _lead_accepted(lateral, wanted):
            lateral['parameters'].update(tap_lead='auto', tap_side=p.get('tap_side', 'auto'))
            _mark_resolved(lateral, 'lateral', 'fallback after: ' + reasons)
            lateral['warnings'].append(_error('tap', 'tap_lateral_fallback',
                'The TAP leads chosen by tap_lead auto were not acceptable (%s)%s; all TAPs leave sideways along the '
                'horizontal axis with a same-name pin on each side.' % (
                    reasons, '' if p.get('tap_side', 'auto') == 'auto' else ', so tap_side %s is not honoured' % p['tap_side']),
                ['tap_lead', 'tap_side']))
            return lateral
        routed = _generate_resolved(dict(copy.deepcopy(p), tap_lead='routed'), layers, technology, model, definition)
        if _lead_accepted(routed, wanted):
            routed['parameters']['tap_lead'] = 'auto'
            _mark_resolved(routed, 'routed', 'vertical and lateral leads not acceptable: ' + reasons)
            routed['warnings'].append(_error('tap', 'tap_routed_fallback',
                'tap_lead auto: neither the vertical exit on the side without legs nor lateral leads fit (%s); the '
                'former routed TAP leads are used.' % reasons, ['tap_lead']))
            return routed
        if first.get('ok') and 'lateral_tap_spacing' not in _lead_flaws(first):
            return first           # only a rule-level lead flaw that no other lead avoids: keep it (warnings)
        if first.get('ok'):
            # The requested spacing between the two TAP leads is an acceptance condition of auto.
            first['ok'] = False
            first['errors'].append(_error('tap', 'tap_lead_spacing',
                'The PCT and SCT leads are %.3f um apart, below lateral_tap_spacing %.3f um, and no other TAP lead '
                '(lateral, routed) meets it; lower lateral_tap_spacing or enlarge the coil.' % (
                    tap_lead_gap(first['geometry']), first['geometry']['metrics'].get('tap_lead_spacing')),
                ['lateral_tap_spacing', 'tap_lead']))
        first['errors'].append(_error('tap', 'tap_lead_infeasible',
            'No TAP lead fits: neither the vertical exit on the side without legs nor a lateral lead (%s) nor the '
            'former routed lead; use tap_lead none (pin on the TAP stack) or change the TAP metal, widths or diameter.'
            % ', '.join(sorted({error['code'] for error in lateral['errors']} | set(_lead_flaws(lateral)))),
            ['tap_lead', 'tap']))
        return first
    return _generate_resolved(p, layers, technology, model, definition)


def _generate_resolved(p, layers, technology, model, definition):
    geometry = {'polygons': [], 'vias': [], 'ports': [], 'bounds': [[0, 0], [0, 0]], 'metrics': {}}
    result = {'ok': False, 'errors': [], 'warnings': [], 'geometry': geometry, 'parameters': p}
    if definition is None:
        result['errors'].append(_error('body', 'unsupported_model', 'Unknown winding model.', ['model']))
        return result
    result['errors'].extend(validate_parameters(model, p))
    if result['errors']:
        return result
    if model == 'differential_inductor':
        from passive_symmetric import generate_differential
        return generate_differential(p, layers, technology)
    builder = _STRUCTURE_BUILDERS.get(model)
    if builder is None:
        result['errors'].append(_error('body', 'unsupported_model', 'Structure %s is not available (structure pack not '
                                       'loaded).' % model, ['model']))
        return result
    return builder(result, layers, technology, model)


def tap_lead_end(parameters, leg_end, builder=None, outside=None):
    """End of a routed TAP lead (distance from the coil centre): ``tap_lead_end`` when set (> 0), else the legs' end.
    A value inside the body (below ``outside``) is refused (tap_lead_end_short) and the legs' end is used."""
    try:
        value = float((parameters or {}).get('tap_lead_end') or 0)
    except (TypeError, ValueError):
        value = 0.0
    if value <= 0:
        return leg_end
    floor = outside if outside is not None else 0.0
    if value <= floor:
        if builder is not None:
            builder.errors.append(_error('tap', 'tap_lead_end_short',
                                         'tap_lead_end %.3f um ends inside the winding (outer edge %.3f um).' % (value, floor),
                                         ['tap_lead_end']))
        return leg_end
    return value


def tap_lead(parameters):
    """'auto' (routed, else lateral), 'routed' (lead to the cell edge), 'lateral' (along the horizontal
    axis to both sides, a same-name pin at each end) or 'none' (pin on the TAP stack itself)."""
    value = (parameters or {}).get('tap_lead') if isinstance(parameters, dict) else None
    return value if value in ('auto', 'routed', 'lateral', 'none') else 'auto'


# tap_lead auto: a contact farther than this many grid steps from x = 0 is off-axis (pin on the stack).
OFF_AXIS_GRIDS = 4
# A TAP contact stack shares a misaligned same-net via array only within this many grid steps.
TAP_SHARE_GRIDS = 2


def record_tap_stack(builder, geometry, name, attach, tap_layer, stack_width, width, tap_vias, via_count):
    """metrics.tap_stacks.<name>: the TAP contact stack as drawn (every model with TAP stacks).

    ``contact_via`` is the array that joins the winding metal ``attach`` (``shared``: it was already there,
    placed by another stack); ``cuts`` per via level against a full-width stack (``cut_ratio``): a narrower
    stack carries fewer cuts, the TAP current must be checked separately.
    """
    new = geometry['vias'][via_count:]
    contact = next((via for via in tap_vias if attach in (via['lower'], via['upper'])), None)
    drawn = {via['via_def']: int(via['rows']) * int(via['columns']) for via in tap_vias}
    full = builder.stack_cut_counts(attach, tap_layer, width)
    ratios = [drawn[key] / float(full[key]) for key in drawn if full.get(key)]
    geometry['metrics'].setdefault('tap_stacks', {})[name] = dict(
        attach_layer=attach, stack_width=stack_width, winding_width=width, cuts=drawn,
        full_width_cuts=full, cut_ratio=round(min(ratios), 4) if ratios else None,
        contact_via=dict(via_def=contact['via_def'], origin=list(contact['origin']), rows=contact['rows'],
                         columns=contact['columns'], shared=not any(via is contact for via in new)) if contact else None)


def lateral_tap_spacing(builder, tap_layer, widths, required_spacing):
    """Edge spacing between the leads of two TAPs on one metal (parameter lateral_tap_spacing).

    Default: the wider TAP width; an explicit value is used when larger; never
    below the PDK same-layer spacing of that metal.
    """
    widths = [w for w in widths if w] or [0.0]
    wide = max(widths)
    pdk = required_spacing(tap_layer, wide) if tap_layer in builder.rules else 0.0
    value = builder.parameters.get('lateral_tap_spacing')
    try:
        value = float(value) if value not in (None, '') else None
    except (TypeError, ValueError):
        value = None
    return max(value if value is not None else wide, pdk)


def tap_pin_rect(builder, tap_layer, midpoint, width, vias):
    """Pin rectangle of an unrouted TAP: inside the native via enclosure on the TAP metal.

    The via array of the stack that reaches the TAP metal gives the rectangle
    (cut array plus enclosure); a TAP that is drawn on the TAP metal itself
    (nested hop) gets a square one grid inside its width.
    """
    grid = builder.grid
    # The enclosure on the TAP-metal side of the via that reaches it (not the
    # merged bound of both sides): that is the metal the pin is drawn on.
    sides = [(via, 'upper' if via.get('upper') == tap_layer else 'lower') for via in vias
             if tap_layer in (via.get('lower'), via.get('upper'))]
    if sides:
        x0, y0, x1, y1 = (float(value) for value in common.via_required_box(*sides[-1]))
        inward = lambda value, up: round((math.ceil(value / grid - 1e-9) if up else math.floor(value / grid + 1e-9)) * grid, 9)
        return [[inward(x0, True), inward(y0, True)], [inward(x1, False), inward(y1, False)]]
    half = max(grid, math.floor((width / 2 - grid) / grid) * grid)
    return [[builder.snap(midpoint[0] - half), builder.snap(midpoint[1] - half)],
            [builder.snap(midpoint[0] + half), builder.snap(midpoint[1] + half)]]


def symmetry_tag(model, parameters):
    """Projected symmetry of a design: 'full', 'self', 'mirror' or 'none' (None: unknown model).

    self: each winding is mirror symmetric about the axis of its own leg pair;
    mirror: the two windings are mirror images.  Decided from the parameters
    (hook ``symmetry_tag`` of a pack structure); tests check it on the geometry.
    """
    if model == 'differential_inductor':
        return 'self'
    rule = structure_rules.hook(model, 'symmetry_tag')
    if rule is not None:
        return rule(parameters or {})
    return 'none' if _known(model) else None


def structure_options(model, parameters, measured=None):
    """Explicit drawing-style record for campaign metadata and the API.

    ``symmetry_intent`` is the tag of the design's combination (catalog,
    symmetry_tag).  With ``measured`` (symmetry.measure of the generated
    geometry) ``symmetry`` is that intent degraded to what was actually drawn
    (a TAP moved off its axis, say) and ``symmetry_basis`` is 'geometry';
    without it ``symmetry`` is the intent and the basis 'design_intent'.
    A pack structure adds its own drawing options (hook ``structure_options``).
    """
    p = parameters or {}
    out = {'model': model}
    rule = structure_rules.hook(model, 'structure_options')
    if rule is not None:
        out.update(rule(p))
    else:
        out.update(winding_style=None, leg_placement=None, crossing_style=None)
        out.update(turns=p.get('turns'), center_tap=p.get('center_tap') is True)
    out['tap_lead'] = tap_lead(p)
    intent = symmetry_tag(model, p)
    out['symmetry_intent'] = intent
    if measured is None:
        out.update(symmetry=intent, symmetry_basis='design_intent')
    else:
        from symmetry import combine
        out.update(symmetry=combine(intent, measured), symmetry_basis='geometry')
    return out


def screen_parameters(definition, parameters):
    """Merge defaults and range-check body fields; returns an empty result.

    Structure packs may call this before building their own geometry.  The
    returned ``result`` follows the common polygons/vias/ports contract.
    """
    p = copy.deepcopy(definition['defaults']) if definition else {}
    p.update(parameters or {})
    geometry = {'polygons': [], 'vias': [], 'ports': [], 'bounds': [[0, 0], [0, 0]], 'metrics': {}}
    result = {'ok': False, 'errors': [], 'warnings': [], 'geometry': geometry, 'parameters': p}
    if definition is None:
        result['errors'].append(_error('body', 'unsupported_model', 'Unknown winding model.', ['model']))
        return result
    for field in definition['parameter_schema']:
        name = field['name']
        if field.get('optional') and p.get(name) in (None, ''):
            p[name] = None
            continue
        if field.get('type') == 'boolean':
            if not isinstance(p[name], bool):
                result['errors'].append(_error('body', 'parameter_type', '%s must be true or false.' % name, [name]))
            continue
        if field.get('options'):
            if p[name] not in field['options']:
                result['errors'].append(_error('body', 'invalid_option', 'Unsupported %s option.' % name, [name]))
            continue
        try:
            if isinstance(p[name], bool):
                raise ValueError()
            value = float(p[name])
            if not math.isfinite(value) or not field['min'] <= value <= field['max']:
                raise ValueError()
            if field.get('integer') and (isinstance(p[name], bool) or value != int(value)):
                raise ValueError()
            p[name] = int(value) if field.get('integer') else value
        except (ValueError, TypeError, OverflowError):
            suffix = ' integer turns' if field.get('integer') else ' %s' % field.get('unit', 'um')
            result['errors'].append(_error('body', 'parameter_range',
                '%s must be between %s and %s%s.' % (field['label'], field['min'], field['max'], suffix), [name]))
    return result


def __getattr__(name):
    # names structure packs install here (structure_packs extend) and the tables they add to are looked up after
    # loading the packs
    import structure_rules
    if name in _PACK_TABLES:
        structure_rules._ensure_packs()
        return globals()[_PACK_TABLES[name]]
    return structure_rules.lazy_extension(__name__, name)


# Tables structure packs extend: their first read loads the packs (structure_rules.LazyDict / LazyList), so a
# caller that reads them before the model list gets the same content as later.
import structure_rules as _structure_rules  # noqa: E402
_REASON_PRECEDENCE = _structure_rules.LazyList(_REASON_PRECEDENCE)
