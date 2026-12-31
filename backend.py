"""Model-independent PDK discovery, parameter files and protected OA generation."""
import copy
import datetime
import json
from _vendor.vco_shared import edautil
import math
from pathlib import Path
import re
import threading

import geometry
import leg_pins
import structure_rules
import tap_metal
from structures import (MODEL_DEFINITIONS, generate_model, apply_import_defaults, tap_layer_required, role_required,
                        migrate_design, inferred_values, field_applies, LEGACY_MODEL, pack_required)
from technology import load_technology, drawing_grid, missing_rule_warnings, NAME

# cadence (OA writer / Virtuoso runner) is imported on first native use only: the offline API stays free of it.
ROOT = Path(__file__).resolve().parent          # = cadence.ROOT


def write_cell(*args, **kwargs):
    from cadence import write_cell as native_write_cell
    return native_write_cell(*args, **kwargs)

DEFAULT_MODEL = 'differential_inductor'
# Routing variants added with register_structure; a structure pack lists its own (hook routing_variants).
STRUCTURES = []
STRUCTURE_BUILDERS = {}
EXTRA_MODELS = []
MODEL_BUILDERS = {}
LIBRARIES = {}
LIBRARY_SCOPE = None
RUNTIME = None
LAUNCH_CONTEXT = None
CONTEXT_LOCK = threading.Lock()
GENERATE_LOCK = threading.Lock()
PRESET_LOCK = threading.Lock()
PRESETS = ROOT / 'presets'
SHARED_ROLES = ['pgs', 'ring', 'ground_route']
SHARED_KEYS = ['pgs_enabled', 'ring_enabled', 'pgs_extent', 'pgs_width', 'pgs_spacing', 'pgs_spine_width', 'pgs_shape',
               'ring_extent', 'ring_width', 'ring_shape', 'pgs_connect_ring', 'ground_route_width']
SOURCE_PROVENANCE_FIELDS = ('schema', 'library', 'cell', 'view', 'workspace',
                            'cds_lib', 'library_path', 'view_path', 'technology')


def public_source_context(source):
    """Export source identity only; keep runtime environment private."""
    if not isinstance(source, dict):
        return None
    return {key: copy.deepcopy(source[key]) for key in SOURCE_PROVENANCE_FIELDS if key in source}


def structure_pack_report():
    """Public summary of the external structure packs found at start-up."""
    import structure_packs
    structure_packs.ensure_loaded()
    return structure_packs.report()


def models():
    """Return body metadata plus the same independent shielding parameters.

    Built-in models come first, followed by the models structure packs registered with register_model."""
    shared = [f for f in geometry.PARAMETER_SCHEMA if f['part'] not in ('body', 'legs')]
    shared_defaults = {f['name']: geometry.DEFAULTS.get(f['name'], f.get('default')) for f in shared}
    # The former 'transformer_implicit' is coplanar_transformer with
    # leg_placement same_side_paired; old files migrate on read (normalize_design).
    result = []
    for source in MODEL_DEFINITIONS + EXTRA_MODELS:
        definition = copy.deepcopy(source)
        if any(source is item for item in EXTRA_MODELS):
            # A pack model may have copied a listed definition, or set its own shield defaults: keep what it says.
            own = {field['name'] for field in definition['parameter_schema']}
            definition['parameter_schema'] += [copy.deepcopy(f) for f in shared if f['name'] not in own]
            for name, value in shared_defaults.items():
                definition['defaults'].setdefault(name, copy.deepcopy(value))
        else:
            definition['parameter_schema'] += copy.deepcopy(shared)
            definition['defaults'].update(copy.deepcopy(shared_defaults))
        definition['layer_roles'] = list(dict.fromkeys(definition['layer_roles'] + SHARED_ROLES))
        result.append(definition)
    return result


def _model_source(model):
    """The registered definition of ``model`` as its pack gave it; None when there is none."""
    return next((item for item in MODEL_DEFINITIONS + EXTRA_MODELS if item['id'] == model), None)


def _pack_model(model):
    """The definition of a model registered with register_model; None for every other model."""
    return next((item for item in EXTRA_MODELS if item['id'] == model), None)


def structure_variants():
    """[{id, title, description}] of the legacy routing variants."""
    packed = [copy.deepcopy(item) for _, items in structure_rules.hooks('routing_variants') for item in items]
    return packed + copy.deepcopy(STRUCTURES)


def validate_definition(definition):
    """Refuse model metadata that could not be listed or screened (structure packs)."""
    def strings(value):
        return isinstance(value, list) and all(isinstance(item, str) and item for item in value)
    if not all(key in definition for key in ('title', 'description', 'defaults', 'parameter_schema', 'layer_roles')):
        raise ValueError('Model metadata is incomplete.')
    if not all(isinstance(definition[key], str) for key in ('title', 'description')):
        raise ValueError('Model title and description must be strings.')
    if not isinstance(definition['defaults'], dict):
        raise ValueError('defaults must be an object.')
    if not strings(definition['layer_roles']) or not definition['layer_roles']:
        raise ValueError('layer_roles must be a non-empty list of role names.')
    schema = definition['parameter_schema']
    if not isinstance(schema, list) or not all(
            isinstance(field, dict) and isinstance(field.get('name'), str) for field in schema):
        raise ValueError('parameter_schema must be a list of named fields.')
    if len({field['name'] for field in schema}) != len(schema):
        raise ValueError('parameter_schema has duplicate field names.')
    for field in schema:
        numeric = field.get('type') not in ('boolean', 'bool', 'enum') and not field.get('options')
        if field.get('options') is not None and not isinstance(field['options'], list):
            raise ValueError('Field %s options must be a list.' % field['name'])
        if numeric and not all(isinstance(field.get(key), (int, float)) and not isinstance(field.get(key), bool)
                               for key in ('min', 'max')):
            raise ValueError('Numeric field %s needs numeric min and max.' % field['name'])
        if field['name'] not in definition['defaults'] and 'default' not in field:
            raise ValueError('Field %s has no default.' % field['name'])
    variants = definition.get('structures')
    if variants is not None and (not isinstance(variants, list) or not variants or not all(
            isinstance(item, dict) and NAME.fullmatch(str(item.get('id', ''))) for item in variants)):
        raise ValueError('structures must be a non-empty list of {id, title, description}.')
    if 'emx_metrics' in definition and not strings(definition['emx_metrics']):
        raise ValueError('emx_metrics must be a list of metric names.')
    for key in ('default_layers', 'role_labels'):
        if key in definition and not isinstance(definition[key], dict):
            raise ValueError('%s must be an object.' % key)


def register_model(definition, builder):
    """Register body metadata and a common-contract geometry builder.

    ``builder(parameters, layers, technology, variant)`` returns ``{ok, errors, warnings, parameters, geometry}``.
    ``variant`` is the selected routing variant when the definition lists ``structures``, otherwise the model id.
    Optional keys: ``structures``, ``emx_metrics``, ``default_layers`` (role -> position from the top metal, 1 = top)
    and ``role_labels``.  See docs/STRUCTURE_PACKS.md."""
    if not isinstance(definition, dict) or not NAME.fullmatch(str(definition.get('id', ''))) or not callable(builder):
        raise ValueError('Invalid model definition or geometry builder.')
    if _model_source(definition['id']) is not None:
        raise ValueError('This model is already registered.')
    validate_definition(definition)
    EXTRA_MODELS.append(copy.deepcopy(definition))
    MODEL_BUILDERS[definition['id']] = builder


def unregister_model(model):
    """Remove an API 1 model again (structure_packs: a pack that failed while registering, tests)."""
    EXTRA_MODELS[:] = [item for item in EXTRA_MODELS if item['id'] != model]
    MODEL_BUILDERS.pop(model, None)


def register_structure(structure_id, title, description, builder):
    """Legacy extension point for an implicit-transformer routing variant."""
    if not NAME.fullmatch(structure_id) or not callable(builder):
        raise ValueError('Invalid routing variant or geometry builder.')
    if structure_id in STRUCTURE_BUILDERS or structure_id in [item['id'] for item in structure_variants()]:
        raise ValueError('This routing variant is already registered.')
    STRUCTURES.append({'id': structure_id, 'title': title, 'description': description})
    STRUCTURE_BUILDERS[structure_id] = builder


def contract_stack(tech):
    """Metal names bottom -> top, aligned so that index -2 is the contract anchor (the thick inductor metal).

    Flux writes structure metals relative to the top of the stack (-1 = the top metal, -2 = the one below).  A
    technology with ``contract_anchor`` (e.g. the anchor is its top metal) is aligned to the same convention: the
    metals above the anchor are cut to one and a missing one is ``None`` (that role is unavailable). Without
    ``contract_anchor`` the plain ordered stack is returned (unchanged behaviour).
    """
    names = [item['name'] for item in sorted(tech['layers'], key=lambda item: item.get('order', 0))]
    anchor = tech.get('contract_anchor')
    if not anchor or anchor not in names:
        return names
    index = names.index(anchor)
    return names[:index + 1] + (names[index + 1:index + 2] or [None])


def thick_metal(tech):
    """The technology's top thick metal (the winding metal): the highest of the metals with the lowest sheet
    resistance among the upper half of the stack; None without sheet resistances.  Of equal ones the upper metal
    wins."""
    stack = sorted(tech.get('layers') or [], key=lambda item: item.get('order', 0))
    upper = stack[len(stack) // 2:]
    rated = [item for item in upper if isinstance(item.get('sheet_resistance'), (int, float))
             and not isinstance(item.get('sheet_resistance'), bool) and item['sheet_resistance'] > 0]
    if not rated:
        return None
    low = min(item['sheet_resistance'] for item in rated)
    return [item for item in rated if item['sheet_resistance'] <= low * (1 + 1e-6)][-1]['name']


def coil_anchored(tech):
    """``tech`` as the workspace library defaults see it: a technology without a contract anchor whose top thick
    metal (thick_metal) is not second from the top (e.g. it is the top metal itself) gets that metal as its anchor,
    so the winding defaults to the top thick metal and the other roles keep their positions relative to it.  Other
    stacks are unchanged.  Used for the bound library's defaults only; flux_api with an explicit technology keeps its
    documented defaults."""
    if tech.get('contract_anchor'):
        return tech
    names = [item['name'] for item in sorted(tech.get('layers') or [], key=lambda item: item.get('order', 0))]
    thick = thick_metal(tech)
    if thick and len(names) > 2 and thick != names[-2]:     # one / two metals: the plain positions
        out = dict(tech, contract_anchor=thick)
        roles = dict(tech.get('contract_roles') or {})
        if thick == names[-1] and not roles.get('ring'):
            # nothing above the winding: the GND ring goes one metal down, so the legs (on the winding metal) cross it
            roles['ring'] = names[-2]
            out['contract_roles'] = roles
        return out
    return tech


def layer_defaults(tech, model=None):
    if model is None:                  # the library's own default set: the first transformer when its pack is loaded
        model = 'transformer_implicit' if structure_rules.known('coplanar_transformer') else DEFAULT_MODEL
    if tech.get('contract_anchor'):
        return _anchored_layer_defaults(tech, model)
    stack = sorted(tech['layers'], key=lambda item: item['order'])
    if not stack:
        raise ValueError('No identified PDK metal layers are available.')
    count = len(stack)
    result = {'body': stack[-min(2, count)]['name'], 'crossing': stack[-1]['name'],
              'pgs': stack[0]['name'], 'ring': stack[-1]['name'],
              'ground_route': stack[min(1, count - 1)]['name'], 'tap': stack[-min(4, count)]['name']}
    if model == 'differential_inductor':
        result['crossing'] = stack[-min(3, count)]['name']
    rule = structure_rules.hook(model, 'layer_defaults')
    if rule is not None:
        # a pack structure's own metals: pick(n) = the n-th metal from the top (the bottom one in a short stack)
        rule(tech, result, lambda position: stack[-min(position, count)]['name'], None)
    source = _pack_model(model)
    if source is not None:
        _pack_model_layers(source, result, lambda position: stack[-min(position, count)]['name'])
    return result


def _pack_model_layers(definition, result, pick):
    """Default metals of a register_model structure: the underpass two metals below the winding, a secondary beside
    it, unless the model declares positions from the top metal (``default_layers``)."""
    result['crossing'] = pick(3)
    result.setdefault('secondary', result['body'])
    for role, position in (definition.get('default_layers') or {}).items():
        if isinstance(position, int) and not isinstance(position, bool) and position >= 1:
            result[role] = pick(position)


def _anchored_layer_defaults(tech, model):
    """layer_defaults for a technology with ``contract_anchor``: same relative positions as without it, a role that
    would land above the anchor where no metal exists falls back to the anchor (ring, crossing of the implicit
    transformer) or to the explicit ``contract_roles`` of the technology.

    ``contract_roles`` uses the Flux contract use names of a layout generator roles file (top_thick, crossing, tap, ring,
    pgs, ground_route; ``layer_roles.technology_with_roles`` fills them from a roles file); top_thick is the body."""
    import layer_roles
    design_roles = layer_roles.DESIGN_ROLES
    stack = contract_stack(tech)
    roles = {design_roles[use]: value for use, value in (tech.get('contract_roles') or {}).items()
             if use in design_roles}
    anchor = tech['contract_anchor']

    def at(position):
        return stack[position] if -len(stack) <= position < len(stack) else None

    result = {'body': anchor, 'crossing': at(-1) or anchor, 'pgs': stack[0], 'ring': roles.get('ring') or at(-1) or anchor,
              'ground_route': stack[min(1, len(stack) - 1)], 'tap': at(-4)}
    if model == 'differential_inductor':
        result['crossing'] = at(-3)
    rule = structure_rules.hook(model, 'layer_defaults')
    if rule is not None:
        # a pack structure's own metals: pick(n) = the n-th metal from the top of the aligned stack (None: no metal)
        rule(tech, result, lambda position: at(-position), anchor)
    source = _pack_model(model)
    if source is not None:
        _pack_model_layers(source, result, lambda position: at(-position) or anchor)
    fixed = structure_rules.hook(model, 'fixed_contract_roles')       # roles the contract roles do not override
    for role, value in roles.items():
        if role in result and isinstance(value, str) and not fixed:
            result[role] = value
    return {role: value for role, value in result.items() if value is not None}


def distinct_tap(tech, body, crossing):
    """Default TAP metal that differs from the body and underpass metals.

    Prefers the nearest metal above both (a TAP stack then never lands on the
    underpass metal), otherwise the highest remaining metal; None if the
    stack has no third metal.
    """
    stack = sorted(tech['layers'], key=lambda item: item['order'])
    order = {item['name']: item['order'] for item in stack}
    others = [item for item in stack if item['name'] not in (body, crossing)]
    if not others:
        return None
    top = max(order.get(body, -1), order.get(crossing, -1))
    above = [item for item in others if item['order'] > top]
    return (above[0] if above else others[-1])['name']


def draw_body(model, structure, parameters, layers, tech):
    """The registered builder's result for one set of metals (shared by the preview and the choice of the metals)."""
    builder = MODEL_BUILDERS.get(model, generate_model)
    variant = structure if (_model_source(model) or {}).get('structures') else model
    return geometry.settle_auto_ring(lambda p: builder(p, layers, tech, variant), parameters, layers, tech)


def automatic_roles(model, parameters=None):
    """The metal roles the backend may choose where the library default finds no room (tap_metal.settle): underpass and
    TAP, or those the structure names (hook ``automatic_roles``).  With ``parameters``: those the design uses."""
    roles = structure_rules.hook(model, 'automatic_roles', tap_metal.ROLES)
    return tuple(role for role in roles if parameters is None or role_active(model, role, parameters))


def fit_layers(model, parameters, layers, named, tech, structure='layout'):
    """``layers`` with an underpass / TAP metal that draws in place of a library default that finds no room; roles in
    ``named`` stay.  ``tech``: a technology or a library entry (the entry the UI holds has no vias: the backend's own of
    the same library is drawn with)."""
    roles = [role for role in automatic_roles(model, parameters) if role not in named and layers.get(role)]
    full = tech if tech.get('vias') else tech.get('_tech') or (LIBRARIES.get(tech.get('name')) or {}).get('_tech')
    if not roles or not full:
        return layers
    try:
        return tap_metal.settle(lambda trial: draw_body(model, structure, parameters, trial, full), parameters, layers, full,
                                roles, used=used_roles(model, parameters, layers))[0]
    except (KeyError, TypeError, ValueError):
        return layers                   # incomplete parameters: the preview reports them


def used_roles(model, parameters, layers):
    return {role for role in layers if role_active(model, role, parameters)}


def default_tap(model, parameters, layers, tech):
    """TAP metal to fill for a design that names none; None when it uses none.

    Decided from this design's own parameters (tap_layer_required) and
    selected body/underpass metals, so every path that fills layers (preview,
    campaign candidates, minimal JSON import) picks the same, non-colliding
    metal (fit_layers then replaces it where it finds no room).  ``tech``: a technology, or a library entry.
    """
    if not tap_layer_required(model, parameters):
        return None
    metal = layers.get('tap')
    if not metal or metal in (layers.get('body'), layers.get('crossing')):
        metal = distinct_tap(tech, layers.get('body'), layers.get('crossing')) or metal
    return metal


def layer_defaults_model(model, parameters):
    """The model whose library default metals a design takes: its own, or the one a pack structure names for some of
    its designs (hook ``layer_defaults_model``, e.g. a former model id whose metals stored designs keep)."""
    rule = structure_rules.hook(model, 'layer_defaults_model')
    return (rule(parameters or {}) if rule else None) or model


def model_layer_defaults(entry, model, parameters=None):
    """Library default metals of a design: the one function every path uses.

    Preview/generate (effective_layers), flux_api, campaign candidates, the
    minimal-JSON import and the UI defaults all call this.  The metals
    follow the model and, where a pack structure says so, its parameters
    (layer_defaults_model: e.g. designs that keep the metals of a former
    model id, so migrated files without explicit metals are unchanged).
    ``entry`` is a library entry: the
    backend's own (with ``_tech``) or the public one the UI holds (with the
    ordered ``layers``).
    """
    tech = entry.get('_tech') or {'layers': entry.get('layers') or []}
    alias = layer_defaults_model(model, parameters)
    if alias != model:
        return layer_defaults(tech, alias)
    return dict((entry.get('model_default_layers') or {}).get(model) or layer_defaults(tech, model))


def fit_linked_ring(entry, parameters, layers):
    """``parameters`` of a design whose sizes Flux chooses (a hand-off without geometry): the ring at least as wide as
    its link to the PGS needs in this library.  Returns (parameters, the new width or None)."""
    tech = (entry or {}).get('_tech') or (LIBRARIES.get((entry or {}).get('name')) or {}).get('_tech')
    if not tech or 'ring_width' not in (parameters or {}):
        return parameters, None
    try:
        need, width = geometry.linked_ring_width(parameters, layers, tech), float(parameters['ring_width'])
    except (KeyError, TypeError, ValueError):
        return parameters, None
    if need is None or width >= need - 1e-9:
        return parameters, None
    return dict(parameters, ring_width=need), need


def switch_default(defaults, name, schema_entry):
    """Value of a parameter after a model switch without a saved draft: the model's default, else the field's."""
    return (defaults or {}).get(name, (schema_entry or {}).get('default'))


def switch_value(saved_parameters, defaults, name, schema_entry):
    """A parameter after a model switch: the saved draft of that model's when there is one (``saved_parameters`` not
    None), else switch_default.  The GUI's model switch and the hand-off baseline both read it here."""
    if saved_parameters is not None:
        return saved_parameters.get(name)
    return switch_default(defaults, name, schema_entry)


def preferred_layer(library, model, role, desired=None, current=None, used=(), prefer_defaults=False):
    """The metal a role takes in a draft (no Tk): ``desired`` when the library has it, else the library default of
    the model (``prefer_defaults``: before the ``current`` value, else after it), else a position in the stack.
    ``used``: the metals the body / secondary / crossing / pgs roles hold now.  The one function behind the GUI's
    model switch, library change and flux_ds' baseline."""
    layers = sorted((library or {}).get('layers', []), key=lambda layer: layer.get('order', 0))
    names = list(dict.fromkeys(layer['name'] for layer in layers if isinstance(layer.get('name'), str) and layer['name']))
    if desired in names:
        return desired
    choices = ((library or {}).get('model_default_layers', {}).get(model) or (library or {}).get('default_layers', {}))
    candidates = [choices.get(role), current] if prefer_defaults else [current, choices.get(role)]
    for candidate in candidates:
        if candidate in names:
            return candidate
    if not names:
        return ''
    if role == 'pgs':
        return names[0]
    if role == 'ground_route':
        return names[min(1, len(names) - 1)]
    if role in ('tap', 'secondary_tap'):
        available = [name for name in names if name not in set(used)]
        return available[-1] if available else ''
    offset = {'body': 1, 'secondary': 2, 'crossing': 2}
    # positions a structure declares for its roles (role -> position from the top metal)
    declared = next((item.get('default_layers') for item in models() if item['id'] == model), None)
    offset.update({key: value for key, value in (declared or {}).items()
                   if isinstance(value, int) and not isinstance(value, bool) and value >= 1})
    return names[max(0, len(names) - offset.get(role, 1))]


def role_active(model, role, parameters):
    """Whether a draft / hand-off carries a metal for ``role``: the shared PGS / ring roles always, the optional TAP
    roles (tap, secondary_tap, lead) only when the design uses them -- the rule collect_design applies."""
    return role in SHARED_ROLES or role_required(model, role, parameters)


def fill_layers(entry, model, parameters, given, roles):
    """The metals the library adds to a design that names ``given`` (role -> metal): the library default of every
    active role in ``roles`` it did not name (``tap`` only when the design uses a TAP metal, then never the body /
    underpass metal), or a metal that draws where that finds no room (fit_layers).  One function for the minimal-JSON import (app), flux_api.default_layers and the DS hand-off
    record; roles the design does not use (role_active) are not filled."""
    defaults = model_layer_defaults(entry, model, parameters)
    given = given or {}
    filled = {}
    for role in roles:
        if role == 'tap' or role in given or not defaults.get(role) or not role_active(model, role, parameters):
            continue
        filled[role] = defaults[role]
    if 'tap' in roles and 'tap' not in given:
        tap = default_tap(model, parameters, dict(defaults, **given), entry)
        if tap:
            filled['tap'] = tap
    if set(filled) & set(automatic_roles(model)):
        fitted = fit_layers(model, parameters, dict(defaults, **dict(given, **filled)), given, entry)
        filled = {role: fitted[role] for role in filled}
    return filled


def final_layers(entry, model, parameters, given, roles):
    """The layers of the design a draft holds after the import: ``given`` plus fill_layers, without the roles the
    design does not use."""
    merged = dict(given or {}, **fill_layers(entry, model, parameters, given, roles))
    return {role: metal for role, metal in merged.items() if role in roles and role_active(model, role, parameters)}


def quiet_roles(model, parameters):
    """Metal roles a design holds only when it uses them (hook ``quiet_roles``: roles added after designs were stored)."""
    return [role for role in structure_rules.hook(model, 'quiet_roles') or () if not role_required(model, role, parameters)]


def effective_layers(normalized, entry, fit=True, automatic=()):
    """Library default metals completed by the design's explicit selections.

    When the design needs a TAP metal (tap_layer_required) but did not name one,
    the default must not collide with the selected body/underpass metals.  The
    underpass and TAP metals it does not name must also draw (fit_layers; ``fit``
    False: whether they do is not looked at).  ``automatic``: roles whose metal in
    the design is the default to start from, not the design's choice.
    """
    layers = dict(model_layer_defaults(entry, normalized['model'], normalized['parameters']))
    layers.update(normalized['layers'])
    if 'lead' not in normalized['layers']:
        # stacked: no lead lift unless the design names a lead metal; the default (= crossing, no lift) is not
        # written into the layers, so a design without one keeps the layers -- and em_dep -- it had
        # before the role existed
        layers.pop('lead', None)
    for role in quiet_roles(normalized['model'], normalized['parameters']):
        layers.pop(role, None)
    if 'tap' not in normalized['layers']:
        tap = default_tap(normalized['model'], normalized['parameters'], layers, entry['_tech'])
        if tap:
            layers['tap'] = tap
    if not fit:
        return layers
    return fit_layers(normalized['model'], normalized['parameters'], layers, set(normalized['layers']) - set(automatic),
                      entry['_tech'], normalized.get('structure', 'layout'))


def normalize_design(design):
    """Pure one-model normalization, including one-time legacy ring migration."""
    if not isinstance(design, dict):
        raise ValueError('Design parameters must be a JSON object.')
    # A design stored under a former model id becomes the structure that draws it now (its pack migrates it).
    design = migrate_design(copy.deepcopy(design), strict=True)
    model = design.get('model', LEGACY_MODEL)
    models()                    # structure packs register on first use
    missing = pack_required(model)
    if missing is not None:
        raise missing
    if model == LEGACY_MODEL:
        raise ValueError('Unsupported implicit-transformer routing variant.')
    definition = next((item for item in models() if item['id'] == model), None)
    if definition is None:
        raise ValueError('Unsupported body model %r. If it comes from a structure pack, load that pack first.'
                         % (model,))
    supplied = design.get('parameters', {})
    layers = design.get('layers', {})
    if not isinstance(supplied, dict) or not isinstance(layers, dict):
        raise ValueError('Parameters and metal selections must be objects.')
    parameters = copy.deepcopy(definition['defaults'])
    names = {field['name'] for field in definition['parameter_schema']}
    parameters.update({name: copy.deepcopy(value) for name, value in supplied.items() if name in names})
    for name, value in inferred_values(model, parameters).items():
        if name not in supplied:
            parameters[name] = value
    if 'ring_extent' not in supplied and 'ring_gap' in supplied and geometry.shielding_state(parameters)[1]:
        raise ValueError('Legacy ring-gap migration is only supported for transformer_implicit.')
    # Save one body only. Obsolete parameters from another model never survive.
    parameters.pop('ring_gap', None)
    # tap_lead_end 0 (the default) means "with the legs": dropped, so designs without it normalize -- and hash --
    # exactly as before the parameter existed (em_dep v6).
    if not parameters.get('tap_lead_end'):
        parameters.pop('tap_lead_end', None)
    for name, value in (structure_rules.hook(model, 'quiet_fields') or {}).items():     # likewise, per structure
        if parameters.get(name) == value:
            parameters.pop(name)
    unused = quiet_roles(model, parameters)
    variants = [item['id'] for item in definition.get('structures') or []]
    structure = design.get('structure', variants[0]) if variants else 'layout'
    if variants and structure not in variants:
        raise ValueError('Unsupported routing variant for this model.')
    normalized = {'model': model, 'structure': structure, 'library': design.get('library', ''),
                  'cell': design.get('cell', ''), 'parameters': parameters,
                  'layers': {role: copy.deepcopy(layers[role]) for role in definition['layer_roles']
                             if role in layers and role not in unused}}
    pins = leg_pins.normalize_layout(design.get('leg_pins'))
    if pins:
        normalized['leg_pins'] = pins
    return normalized


def register_library(name, workspace, cds_lib=None):
    from cadence import configure_context, job_dir
    from runtime_config import permitted_library, public_runtime
    global LIBRARY_SCOPE, RUNTIME
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ValueError('Invalid library name.')
    workspace = Path(workspace).expanduser().resolve()
    mapping = Path(cds_lib).expanduser() if cds_lib else workspace / 'cds.lib'
    if not mapping.is_absolute():
        mapping = workspace / mapping
    mapping = mapping.resolve()
    if not workspace.is_dir() or not mapping.is_file():
        raise ValueError('Select an existing workspace and library mapping file.')
    with CONTEXT_LOCK:
        same_source = (LAUNCH_CONTEXT and LAUNCH_CONTEXT.get('library') == name and
                       Path(LAUNCH_CONTEXT.get('workspace', '')).expanduser().resolve() == workspace)
        snapshot = configure_context(context=LAUNCH_CONTEXT if same_source else None,
                                     workspace=str(workspace), cds_lib=str(mapping))
        scope = (str(workspace), str(mapping))
        if LIBRARY_SCOPE != scope:
            LIBRARIES.clear()
            LIBRARY_SCOPE = scope
        RUNTIME = snapshot
        tech = load_technology(name, str(workspace), job_dir('technology', runtime=snapshot), cds_lib=str(mapping), runtime=snapshot)
        if same_source:
            if (LAUNCH_CONTEXT.get('library_path') and
                    Path(tech['library_path']).resolve() != Path(LAUNCH_CONTEXT['library_path']).resolve()):
                raise ValueError('The invoking editor and batch process resolved different library paths.')
            if LAUNCH_CONTEXT.get('technology') and LAUNCH_CONTEXT['technology'] != tech['technology']:
                raise ValueError('The invoking editor and batch process resolved different attached technologies.')
        permission = {'library': name, 'library_path': tech['library_path'],
                      'workspace': str(workspace), 'cds_lib': str(mapping)}
        permitted_library(tech['library_path'], str(workspace), tech,
                          context=LAUNCH_CONTEXT if same_source else permission, runtime=snapshot)
        tech['_permission_context'] = permission
        definitions = models()
        entry = {'name': name, 'workspace': str(workspace), 'cds_lib': str(mapping),
                 'technology': tech['technology'], 'layers': tech['layers'],
                 'defaults': copy.deepcopy(geometry.DEFAULTS),
                 'default_layers': layer_defaults(coil_anchored(tech)),
                 'model_default_layers': {item['id']: layer_defaults(coil_anchored(tech), item['id']) for item in definitions},
                 'available': True, 'grid': drawing_grid(tech), 'evidence': tech.get('evidence'),
                 'warnings': missing_rule_warnings(tech),
                 'runtime': public_runtime(snapshot), '_tech': tech}
        if len(tech['layers']) < 3:
            entry['warnings'].append({'part': 'technology', 'code': 'metal_stack_small',
                'message': 'Fewer than three metals were identified. All identified metals remain selectable; the chosen model and shielding must fit the actual layer stack.',
                'fields': ['library']})
        LIBRARIES[name] = entry
        public = public_library(entry)
        public['libraries'] = [public_library(item) for item in LIBRARIES.values()]
        return public


def load_technology_file(filename):
    """Offer the technology of a JSON file (``flux.technology.v1``) as a library without Cadence: layouts are checked and
    drawn as usual, and exported as JSON geometry only."""
    from technology import load_profile
    tech = load_profile(filename)
    name = tech.get('library', 'Offline')
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ValueError('The library name of the technology file must be letters, digits and underscores.')
    entry = {'name': name, 'technology': tech.get('technology', name), 'layers': tech['layers'],
             'defaults': copy.deepcopy(geometry.DEFAULTS),
             'default_layers': layer_defaults(coil_anchored(tech)),
             'model_default_layers': {item['id']: layer_defaults(coil_anchored(tech), item['id']) for item in models()},
             'available': True, 'offline': True, 'source_file': str(Path(filename).expanduser().resolve()),
             'grid': drawing_grid(tech), 'warnings': missing_rule_warnings(tech), '_tech': tech}
    with CONTEXT_LOCK:
        if name in LIBRARIES and not LIBRARIES[name].get('offline'):
            raise ValueError('A Cadence library named {} is already loaded; rename the library in the technology file.'.format(name))
        LIBRARIES[name] = entry
        public = public_library(entry)
        public['libraries'] = [public_library(item) for item in LIBRARIES.values()]
        return public


def load_file_context(filename):
    """load_technology_file with the rest of a load_context answer: the call of v1.3 (flux_cli preview, scripts)."""
    library = load_technology_file(filename)
    name = library['name']
    return dict(version='1.0.0', libraries=[public_library(LIBRARIES[name])], models=models(),
                structure_packs=structure_pack_report(), defaults=copy.deepcopy(geometry.DEFAULTS),
                parameter_schema=copy.deepcopy(geometry.PARAMETER_SCHEMA), presets=[], selected_library=name)


def public_library(entry):
    return {key: copy.deepcopy(value) for key, value in entry.items() if not key.startswith('_')}


def load_context(launch_context=None, workspace=None, cds_lib=None):
    from cadence import configure_context, list_libraries
    from runtime_config import NO_LIBRARIES, permitted_library, public_runtime
    global LIBRARY_SCOPE, RUNTIME, LAUNCH_CONTEXT
    source = copy.deepcopy(launch_context)
    if source is not None:
        if not isinstance(source, dict) or source.get('schema') != 'tfgen.layout.context.v1':
            raise ValueError('Unsupported layout launch context.')
    snapshot = configure_context(context=source, workspace=workspace, cds_lib=cds_lib)
    actual_workspace, mapping = snapshot['workspace'], snapshot['cds_lib']
    with CONTEXT_LOCK:
        scope = (actual_workspace, mapping)
        if LIBRARY_SCOPE != scope:
            LIBRARIES.clear()
            LIBRARY_SCOPE = scope
        RUNTIME, LAUNCH_CONTEXT = snapshot, source
    if source:
        sources = [(source.get('library', ''), actual_workspace, mapping)]
    else:
        sources = []
        for item in list_libraries(actual_workspace, cds_lib=mapping, runtime=snapshot):
            if item.get('is_technology') or not item.get('technology') or not NAME.fullmatch(item.get('name', '')):
                continue
            identity = dict(item, library=item['name'], cds_lib=mapping)
            try:
                permitted_library(item['library_path'], actual_workspace, identity, runtime=snapshot)
            except ValueError:
                continue
            sources.append((item['name'], actual_workspace, mapping))
        if not sources:
            raise ValueError(NO_LIBRARIES.format(mapping) + ' Choose another workspace, or set TFGEN_WORKSPACE / TFGEN_CDS_LIB in flux_config.sh.')
    for name, workspace, mapping in sources:
        try:
            register_library(name, workspace, mapping)
        except Exception as exc:
            LIBRARIES[name] = {'name': name, 'workspace': workspace, 'cds_lib': mapping,
                               'available': False, 'layers': [], 'error': str(exc)}
    return {'version': '2.7.1', 'libraries': [public_library(entry) for entry in LIBRARIES.values()],
            'models': models(), 'structures': structure_variants(),
            'structure_packs': structure_pack_report(),
            'defaults': copy.deepcopy(geometry.DEFAULTS), 'parameter_schema': copy.deepcopy(geometry.PARAMETER_SCHEMA),
            'presets': preset_list(), 'selected_library': source.get('library') if source else None,
            'source_context': public_source_context(source), 'runtime': public_runtime(snapshot)}


def annotate_symmetry(model, parameters, result, grid):
    """Record the symmetry of the drawn geometry next to the design intent.

    ``metrics.symmetry = {intent, measured, label}``: intent is the tag of the
    combination (structures.symmetry_tag, as listed by the catalog), measured
    comes from the drawn centrelines (symmetry.measure, the criterion the
    tests use) and label is the intent degraded to what was measured.  A label
    below the intent (a TAP moved off its axis, say) adds the warning
    ``symmetry_degraded``.
    """
    from structures import symmetry_tag
    import symmetry
    geometry_ = result.get('geometry') or {}
    if not result.get('ok') or not geometry_.get('polygons'):
        return None
    intent = symmetry_tag(model, parameters)
    measured = symmetry.measure(geometry_, grid) if intent != 'none' else 'none'
    label = symmetry.combine(intent, measured)
    geometry_.setdefault('metrics', {})['symmetry'] = dict(intent=intent, measured=measured, label=label)
    if label != intent:
        result.setdefault('warnings', []).append({
            'part': 'body', 'code': 'symmetry_degraded',
            'message': 'The drawn geometry is {} symmetric, not {} as this combination intends (a TAP or lead left '
                       'its symmetric position); the reported symmetry is {}.'.format(measured, intent, label),
            'fields': ['primary_center_tap', 'secondary_center_tap', 'pgs_connect_ring']})
    return label


def _preview_entry(normalized, entry, recorded_tap_landings=None, automatic=()):
    """``automatic``: effective_layers."""
    if not entry or not entry.get('available'):
        raise ValueError('Load an available target library first.')
    layers = effective_layers(normalized, entry, fit=False)
    params = normalized['parameters']
    if recorded_tap_landings:
        params = dict(params, _recorded_tap_landings=recorded_tap_landings)
    def draw(metals):
        return draw_body(normalized['model'], normalized['structure'], params, metals, entry['_tech'])
    result = draw(layers)
    if not isinstance(result, dict) or not isinstance(result.get('geometry'), dict):
        raise ValueError('The %s geometry builder returned an invalid result.' % normalized['model'])
    free = [role for role in automatic_roles(normalized['model'], normalized['parameters'])
            if layers.get(role) and (role not in normalized['layers'] or role in automatic)]
    if free:
        # the library's metals, or those drawn with where one finds no room (warnings crossing_layer_auto, tap_layer_auto)
        layers, result, notes = tap_metal.settle(draw, normalized['parameters'], layers, entry['_tech'], free, result,
                                                 used_roles(normalized['model'], normalized['parameters'], layers))
        result['default_layers'] = {role: layers[role] for role in free}
        result.setdefault('warnings', []).extend(notes)
    if normalized.get('leg_pins') and result.get('ok'):
        leg_pins.apply_layout(result, normalized['leg_pins'], drawing_grid(entry['_tech']))
    annotate_symmetry(normalized['model'], normalized['parameters'], result, drawing_grid(entry['_tech']))
    selected = {metal for role, metal in layers.items() if geometry.shielding_role_active(role, normalized['parameters'])}
    for warning in entry.get('warnings', missing_rule_warnings(entry['_tech'], selected)):
        if warning.get('layer') and warning['layer'] not in selected:
            continue
        if warning not in result.setdefault('warnings', []):
            result['warnings'].append(copy.deepcopy(warning))
    return result


def preview(design):
    """``design['automatic_layers']`` (the GUI): roles in ``layers`` whose metal is a default to start from."""
    normalized = normalize_design(design)
    return _preview_entry(normalized, LIBRARIES.get(normalized['library']), automatic=design.get('automatic_layers') or ())


def capture_generation_context(design, expected_library=None):
    """Capture a model and exact native source without blocking the Tk thread.

    The private snapshot may be held in memory by a campaign. Its native
    environment must never be persisted in public campaign settings or logs.
    """
    normalized = normalize_design(design)
    if not CONTEXT_LOCK.acquire(blocking=False):
        raise RuntimeError('Technology loading is in progress. Retry after it finishes.')
    try:
        entry = LIBRARIES.get(normalized['library'])
        if entry and entry.get('offline'):
            raise ValueError('EM simulation needs a Cadence library; this technology comes from a file.')
        if not entry or not entry.get('available') or not RUNTIME:
            raise ValueError('Load an available target library before starting EMX.')
        identity = dict(library=normalized['library'], workspace=entry['workspace'],
                        cds_lib=entry['cds_lib'], technology=entry['technology'],
                        library_path=entry['_tech']['library_path'])
        for key in ('workspace', 'cds_lib'):
            if Path(RUNTIME[key]).resolve() != Path(identity[key]).resolve():
                raise ValueError('The selected library and native runtime no longer match. Reload the library.')
        if expected_library is not None:
            if expected_library.get('name', normalized['library']) != normalized['library']:
                raise ValueError('The layout source changed. Apply the current library design again.')
            for key in ('workspace', 'cds_lib', 'technology'):
                if expected_library.get(key) is not None and expected_library[key] != identity[key]:
                    raise ValueError('The layout source changed. Apply the current library design again.')
            expected_path = expected_library.get('library_path')
            if expected_path and Path(expected_path).resolve() != Path(identity['library_path']).resolve():
                raise ValueError('The layout library binding changed. Reload and apply it again.')
        definition = next(item for item in models() if item['id'] == normalized['model'])
        definition.pop('default_layers', None)     # library data, not part of the EM source
        definition['emx_metrics'] = list(definition.get('emx_metrics') or ['L', 'Q'])
        # Metals the design did not name were filled from library defaults; a
        # filled underpass / TAP metal is re-derived per candidate (resolve_candidate_layers).
        normalized['layers'], filled_layers = complete_layers(normalized, entry, definition['layer_roles'])
        fields = []
        for field in definition['parameter_schema']:
            field = copy.deepcopy(field)
            name = field['name']
            kind = field.get('type') or ('int' if field.get('integer') else
                    'enum' if field.get('options') else
                    'bool' if isinstance(normalized['parameters'].get(name), bool) else 'float')
            field['type'] = {'number': 'float', 'integer': 'int', 'boolean': 'bool'}.get(kind, kind)
            if field.get('integer'):
                field['type'] = 'int'
            if name == 'turns' and not field.get('integer') and field.get('step') == 0.5:
                field['value_step'] = 0.5          # half-turn windings
            field['current'] = copy.deepcopy(normalized['parameters'].get(name))
            # Parameters the selected style/placement does not use stay listed but inactive.
            field['active'] = field_applies(field, normalized['parameters'])
            fields.append(field)
        if definition.get('structures'):
            fields.append(dict(name='structure', label='Lead routing', type='enum',
                               options=[item['id'] for item in definition['structures']],
                               current=normalized['structure']))
        for role in definition['layer_roles']:
            fields.append(dict(name='layers.' + role, label=role.replace('_', ' ').title() + ' metal',
                               part='layers', type='enum', options=[item['name'] for item in entry['layers']],
                               current=normalized['layers'].get(role)))
        layout = normalized.get('leg_pins')
        try:
            built = _preview_entry(copy.deepcopy(normalized), entry)
            pins = leg_pins.signal_pin_names(built['geometry']) if built.get('ok') else None
            sizes = geometry.shield_extents(normalized['parameters'], built['geometry'].get('metrics')) if built.get('ok') else {}
        except Exception:
            pins, sizes = None, {}
        for field in fields:
            if field.get('auto') and field['current'] is None:
                field['automatic'] = sizes.get(field['name'])      # the size drawn for a blank one
        if pins is None:
            pins = leg_pins.layout_pin_names(layout)
        return copy.deepcopy(dict(schema='flux.emx.source.v1', design=normalized,
                                  pins=pins, custom_pins=leg_pins.requires_pin_mapping(layout),
                                  definition=definition, fields=fields, library=entry,
                                  runtime=RUNTIME, identity=identity, filled_layers=filled_layers))
    finally:
        CONTEXT_LOCK.release()


def _frozen_entry(source_context, library):
    if not isinstance(source_context, dict) or source_context.get('schema') != 'flux.emx.source.v1':
        raise ValueError('A captured layout source is required for this campaign.')
    if source_context.get('identity', {}).get('library') != library:
        raise ValueError('The candidate library differs from the frozen campaign source.')
    entry = source_context.get('library')
    if not entry or not entry.get('available'):
        raise ValueError('The frozen design library is unavailable.')
    return entry


def resolve_candidate_layers(design, source_context, values=None):
    """Campaign candidate with the underpass and TAP metals it would get in a direct preview.

    Such a metal is the user's choice only when the source design named it
    (it is not in ``source_context['filled_layers']``) or when it is a swept
    axis (``layers.tap`` in this candidate's ``values``); it is then kept as is.
    Otherwise it is derived for this candidate from its own final parameters
    and layers (swept body/underpass included) by exactly the function a
    direct preview of the same candidate without that metal uses
    (effective_layers), so both paths build the same geometry.  The underpass
    starts from the library default of the source design, whatever style the
    candidate has.
    """
    if not isinstance(design, dict) or not isinstance(design.get('layers'), dict):
        return design
    filled = (source_context or {}).get('filled_layers') or ()
    filled = [role for role in filled if role in tap_metal.ROLES and 'layers.' + role not in (values or {})]
    if not filled:
        return design
    return derive_tap_layer(design, _frozen_entry(source_context, design.get('library')), filled,
                            ((source_context or {}).get('design') or {}).get('parameters'))


def complete_layers(normalized, entry, roles):
    """(layers, filled roles) of a campaign source: the draft's layers completed by effective_layers and restricted to
    the model's roles; ``filled`` are the roles the draft did not hold.  capture_generation_context and the hand-off
    baseline (ds_handoff.baseline_design) build the source's layers here."""
    explicit = set(normalized['layers'])
    layers = effective_layers(normalized, entry)
    layers = {role: layers[role] for role in roles if role in layers}
    return layers, sorted(role for role in layers if role not in explicit)


def draft_layers(model, values, parameters, roles):
    """The layers a GUI draft holds (collect_design): the metal of every shared role and of every optional role the
    design uses with ``parameters``, nothing for the others.  ``values``: the metal each role's field has."""
    return {role: values[role] for role in roles
            if values.get(role) and (role in SHARED_ROLES or role_active(model, role, parameters))}


def derive_tap_layer(design, entry, filled=('tap',), source_parameters=None):
    """The design with the metals of ``filled`` (underpass, TAP) a direct preview without them would give it
    (effective_layers); shared by resolve_candidate_layers, the hand-off baseline and the GUI's saved drafts.
    ``source_parameters``: the design whose library default the underpass starts from (None: from the metal it has)."""
    candidate = copy.deepcopy(design)
    if 'tap' in filled:
        candidate['layers'].pop('tap', None)
    normalized = normalize_design(candidate)
    if 'crossing' in filled and source_parameters is not None:
        start = model_layer_defaults(entry, normalized['model'], source_parameters).get('crossing')
        if start:
            normalized['layers']['crossing'] = start
    layers = effective_layers(normalized, entry, automatic=filled)
    for role in filled:
        if role in layers:
            candidate['layers'][role] = layers[role]
    return candidate


def preview_in_context(design, source_context):
    normalized = normalize_design(design)
    if normalized['model'] != source_context.get('design', {}).get('model'):
        raise ValueError('Candidates must keep the captured body model.')
    return _preview_entry(normalized, _frozen_entry(source_context, normalized['library']))


def generate_in_context(design, source_context, allow_existing_cell=False):
    """Write one new cell using only the campaign's captured tech and runtime."""
    from runtime_config import permitted_library
    normalized = normalize_design(design)
    entry = _frozen_entry(source_context, normalized['library'])
    with GENERATE_LOCK:
        result = preview_in_context(normalized, source_context)
        if not result['ok']:
            return result
        name = normalized['cell']
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise ValueError('Candidate cell names must be valid and at most 80 characters.')
        library_path = permitted_library(entry['_tech']['library_path'], entry['workspace'], entry['_tech'],
                                         context=entry['_tech'].get('_permission_context'),
                                         runtime=source_context['runtime'])
        if (library_path / name).exists() and (not allow_existing_cell or (library_path / name / 'layout').exists()):
            raise ValueError('The candidate cell/layout already exists. Existing layout views are never overwritten.')
        options = dict(runtime=source_context['runtime'])
        if allow_existing_cell:
            options['allow_existing_cell'] = True
        return write_cell(normalized['library'], name, entry['workspace'], entry['_tech'], result,
                          normalized, **options)


def prepare_emx_job(generated, overrides=None, run_dir=None, source_context=None):
    """Future UI/optimizer entry: extract the saved generation, never a draft.

    The returned job can be passed to emx_adapter.run_job(job, RUNTIME, cancel).
    Process/map discovery remains an exact attached-technology association.
    """
    import hashlib
    import uuid
    import emx_adapter
    if not isinstance(generated, dict) or not generated.get('ok'):
        raise ValueError('Generate and verify a new layout before preparing EMX.')
    library, cell = generated.get('library'), generated.get('cell')
    entry = _frozen_entry(source_context, library) if source_context is not None else LIBRARIES.get(library)
    if not entry or not entry.get('available') or not NAME.fullmatch(cell or ''):
        raise ValueError('Load the exact generated layout library before preparing EMX.')
    saved = Path(generated.get('run_dir', '')) / 'geometry.json'
    if saved.is_symlink() or not saved.is_file():
        raise ValueError('The saved generation geometry contract is unavailable.')
    import jobfiles
    geometry = json.loads(jobfiles.read_text_file(saved))['geometry']
    digest = hashlib.sha256(json.dumps(geometry, sort_keys=True).encode()).hexdigest()
    if digest != generated.get('geometry_hash'):
        raise ValueError('The saved geometry differs from the verified generation.')
    tech = entry['_tech']
    source = dict(library=library, cell=cell, view='layout', technology=entry['technology'],
                  workspace=entry['workspace'], cds_lib=entry['cds_lib'], library_path=tech['library_path'])
    runtime = source_context['runtime'] if source_context is not None else RUNTIME
    config = emx_adapter.discover_config(entry['technology'], runtime, overrides)
    if run_dir is None:
        from runtime_config import RUNTIME_FOLDER
        run_dir = Path(entry['workspace']) / RUNTIME_FOLDER / 'emx_runs' / uuid.uuid4().hex
    return emx_adapter.prepare_job(source, geometry, config, run_dir)


def preset_path(name):
    if not isinstance(name, str) or len(name) > 64 or not name or not re.fullmatch(r'[\w \-]+', name):
        raise ValueError('Preset names support letters, digits, spaces, underscores and hyphens, up to 64 characters.')
    PRESETS.mkdir(exist_ok=True)
    return PRESETS / (name + '.json')


def _preset_files():
    """{name: file}: the user's presets and those of the installed structure packs; the user's own come first."""
    files = {}
    for folder in [PRESETS] + sorted(ROOT.glob('builtin_packs/*/presets')) + sorted(ROOT.glob('packs/*/presets')):
        for file in sorted(folder.glob('*.json')):
            files.setdefault(file.stem, file)
    return files


def preset_list():
    return [{'name': name, 'updated': datetime.datetime.fromtimestamp(file.stat().st_mtime).isoformat(timespec='seconds')}
            for name, file in sorted(_preset_files().items())]


def _same_source(entry, runtime):
    """The library entry and the runtime snapshot name the same workspace and mapping."""
    return all(Path(entry[key]).resolve() == Path(runtime[key]).resolve() for key in ('workspace', 'cds_lib'))


def generate(design):
    from runtime_config import permitted_library
    if not GENERATE_LOCK.acquire(blocking=False):
        raise RuntimeError('Another cell is being generated. Wait for it to finish.')
    try:
        normalized = normalize_design(design)
        # The snapshot and the library entry are taken together, first; the preview, the authorization and the write
        # all use these two, and a context refreshed meanwhile is refused instead of mixing two workspaces.
        runtime, entry = RUNTIME, LIBRARIES.get(normalized['library'])
        if entry and entry.get('offline'):
            raise ValueError('This technology comes from a file: JSON geometry export only. Writing a layout cell needs a Cadence library.')
        stale = dict(ok=False, part='library', code='context_changed', fields=['library'],
                     message='The library context changed between the preview and the write (another workspace or '
                             'mapping). Preview the design again.')

        def refused():
            return dict(ok=False, errors=[{k: v for k, v in stale.items() if k != 'ok'}], warnings=[])
        result = _preview_entry(normalized, entry)
        if not result['ok']:
            return result                    # no such / unusable library: the preview says so
        if not runtime or not _same_source(entry, runtime):
            return refused()
        if RUNTIME is not runtime or LIBRARIES.get(normalized['library']) is not entry:
            return refused()
        name = normalized['cell']
        if not isinstance(name, str) or not NAME.fullmatch(name):
            result['ok'] = False
            result['errors'].append({'part': 'cell', 'code': 'cell_name', 'message': 'Cell names must start with a letter and contain only letters, digits and underscores (up to 80 characters).', 'fields': ['cell']})
            return result
        try:
            library_path = permitted_library(entry['_tech']['library_path'], entry['workspace'],
                                             entry['_tech'], context=entry['_tech'].get('_permission_context'),
                                             runtime=runtime)
        except ValueError as exc:
            result['ok'] = False
            result['errors'].append({'part': 'library', 'code': 'protected_library', 'message': str(exc), 'fields': ['library']})
            return result
        if (library_path / name).exists():
            result['ok'] = False
            result['errors'].append({'part': 'cell', 'code': 'cell_exists', 'message': 'The target cell already exists. Choose a new cell name.', 'fields': ['cell']})
            return result
        if {warning.get('code') for warning in result.get('warnings', [])} & set(tap_metal.WARNINGS.values()):
            normalized['layers'].update(result['default_layers'])       # the cell's design names the metals it is drawn on
        return write_cell(normalized['library'], name, entry['workspace'], entry['_tech'], result, normalized,
                          runtime=runtime)
    finally:
        GENERATE_LOCK.release()


def save_preset(name, design):
    normalized = normalize_design(design)
    file = preset_path(name)
    with PRESET_LOCK:
        if file.exists():
            backup = file.with_name(file.name + '.bak-' + datetime.datetime.now().strftime('%Y%m%d-%H%M%S'))
            backup.write_bytes(file.read_bytes())
        edautil.atomic_write_text(str(file), json.dumps({'schema': 'tfgen.design.v2', 'design': normalized}, ensure_ascii=False, indent=2, allow_nan=False))
    return {'ok': True, 'name': name, 'presets': preset_list()}


def load_preset(name):
    file = preset_path(name)
    value = json.loads((file if file.exists() else _preset_files().get(name, file)).read_text(encoding='utf-8'))
    if not isinstance(value, dict) or value.get('schema') not in ('tfgen.design.v1', 'tfgen.design.v2'):
        raise ValueError('Unsupported parameter file version.')
    # A preset saved before a field existed keeps the meaning it had then
    # (import_default), e.g. a legacy coplanar winding.
    design = copy.deepcopy(value.get('design'))
    return {'schema': 'tfgen.design.v2', 'design': normalize_design(apply_import_defaults(design))}
