"""DS -> Flux hand-off package ds.flux_handoff.v1 (docs/FLUX_API.md 12.3).

Only ``design`` draws geometry; ``ds_handoff`` is carried unchanged into candidate.json (design.ds_handoff) and
job.json (inputs.ds_handoff), completed by Flux with ``given`` (what DS's package gave, passed through), ``canonical``
(flux_api.canonical_design of the design actually generated) and ``flux_design_sha256`` (its digest); ``modified`` and
``changed_keys`` (what the user changed in the GUI after the import) are information only.  Flux does not rebuild
DS's digest from ``given``: the final design is the record.
Pure helpers: no Tk, no disk.
"""
import copy
import json

HANDOFF_SCHEMA = 'ds.flux_handoff.v1'
REPORT_SCHEMA = 'flux.import_report.v1'


# ``ds_handoff.geometry`` of a package that sends no geometry: 'none' (shared with DS).  Older DS packages wrote 'flux'
# for the same thing; they are read as 'none' and written back as 'none' (the old value kept in ``geometry_legacy``).
GEOMETRY_NONE = 'none'
LEGACY_GEOMETRY_NONE = ('flux',)


def normalize_geometry(handoff):
    """A copy of a ``ds_handoff`` block whose geometry marker is the unified ``'none'``."""
    out = copy.deepcopy(handoff or {})
    if out.get('geometry') in LEGACY_GEOMETRY_NONE:
        out['geometry_legacy'] = out['geometry']
        out['geometry'] = GEOMETRY_NONE
    return out


def is_handoff(source):
    return isinstance(source, dict) and source.get('schema') == HANDOFF_SCHEMA


def unwrap(source):
    """(design, ds_handoff) of a hand-off package; ValueError when malformed.

    A hand-off without geometry (structure, PGS / ring / centre-tap flags, leg side, ports, work library and
    EM frequency hint only) is valid: ``design.parameters`` may hold only flags or be absent, and ``design.layers``
    may be absent; Flux completes the sizes (geometry_free / complete_sizes) and the metals itself."""
    design, handoff = source.get('design'), source.get('ds_handoff')
    if handoff is not None and not isinstance(handoff, dict):
        raise ValueError('ds.flux_handoff.v1: ds_handoff must be an object.')
    if design is None and isinstance(handoff, dict):
        model = handoff.get('structure') or handoff.get('model')
        if isinstance(model, str):
            design = {'model': model}
    if not isinstance(design, dict) or not isinstance(design.get('model'), str):
        raise ValueError('ds.flux_handoff.v1: design must be an object with a model.')
    design = copy.deepcopy(design)
    if design.get('parameters') is None:
        design['parameters'] = {}
    if not isinstance(design.get('parameters'), dict):
        raise ValueError('ds.flux_handoff.v1: design.parameters must be an object.')
    if design.get('layers') is not None and not isinstance(design.get('layers'), dict):
        raise ValueError('ds.flux_handoff.v1: design.layers must be an object.')
    return design, normalize_geometry(handoff)


def is_size_field(entry):
    """A parameter that sets a size or a count (a number: diameter, width, spacing, turns, extents ...), as opposed
    to a flag / choice (PGS / ring / centre tap on, shapes, lead styles)."""
    return (entry or {}).get('type', 'float') in ('float', 'int')


def geometry_free(design, handoff, schema):
    """True when the hand-off carries no geometry: it says so (``ds_handoff.geometry == 'none'``; the older DS value ``'flux'`` is the same) or none of its
    parameters is a size field of the model ``schema`` (name -> entry)."""
    if normalize_geometry(handoff).get('geometry') == GEOMETRY_NONE:
        return True
    given = (design or {}).get('parameters') or {}
    return not any(is_size_field(schema.get(name)) for name in given if name in schema)


def complete_sizes(parameters, schema, own_sizes=None, defaults=None):
    """``parameters`` (a geometry-free hand-off's flags) completed for a new design: every field the hand-off does not
    give takes the user's draft of the same structure (``own_sizes``) when it has a value, else -- for the choices
    (leg quantization, lead styles, shapes) -- the structure's own default (``defaults``, then the field default),
    never the compatibility fallback meant for old design files.  Sizes the draft does not hold are left for the
    import, which fills the structure defaults; a size that can follow the coil (``auto``: PGS / ring extent) is given
    as None, which is the automatic size.  Returns (parameters, [size names taken from the draft])."""
    out = dict(parameters or {})
    taken = []
    for name, entry in (schema or {}).items():
        if name in out:
            continue
        value = (own_sizes or {}).get(name)
        if value in (None, ''):
            if (entry or {}).get('auto'):
                out[name] = None
                continue
            if is_size_field(entry):
                continue
            value = (defaults or {}).get(name, (entry or {}).get('default'))
            if value is None:
                continue
        elif is_size_field(entry):
            taken.append(name)
        out[name] = value
    return out, taken


def em_hint_frequencies(hint):
    """EMX sample frequencies (Hz, ascending) for a hand-off's ``em_hint`` ({f_min_hz, f_max_hz, f0_hz, ...}); None
    when the hint cannot give a band.  The grid holds one low point (``f_min_hz`` when it is at most 0.2 GHz, else
    0.1 GHz: DS wants a low-frequency sample), ``f0_hz`` and ``2*f0_hz``, and a regular grid (0.25 .. 5 GHz step,
    the smallest that needs at most 24 points) up to ``f_max_hz`` (or 2*f0 when that is higher)."""
    import math
    if not isinstance(hint, dict):
        return None

    def number(key):
        value = hint.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            return None
        return float(value)
    f_min, f_max, f0 = number('f_min_hz'), number('f_max_hz'), number('f0_hz')
    top = max(v for v in (f_max, 2 * f0 if f0 else None) if v) if (f_max or f0) else None
    if not top:
        return None
    low = f_min if f_min and f_min <= 0.2e9 else 0.1e9
    step = next((s for s in (0.25e9, 0.5e9, 1e9, 2e9, 5e9) if math.ceil(top / s) <= 24), 10e9)
    points = [low] + [k * step for k in range(1, int(math.ceil(top / step - 1e-9)) + 1)]
    if f0:
        points += [f0] + ([2 * f0] if 2 * f0 <= top * (1 + 1e-9) else [])
    out = []
    for value in sorted(round(p, 0) for p in points):
        if not out or value - out[-1] > 1e-6 * value:
            out.append(value)
    return out[:256]


def _same(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        try:
            return abs(float(a) - float(b)) <= 1e-9
        except OverflowError:            # integers beyond float: compare exactly
            return a == b
    if a in ('', None) and b in ('', None):
        return True
    return a == b


def _raw_changed_keys(base, design):
    out = []
    if base.get('model') != design.get('model'):
        out.append('model')
    if (base.get('leg_pins') or None) != (design.get('leg_pins') or None):
        out.append('leg_pins')
    a, b = base.get('parameters') or {}, design.get('parameters') or {}
    for key in sorted(set(a) | set(b)):
        if not _same(a.get(key), b.get(key)):
            out.append(key)
    la, lb = base.get('layers') or {}, design.get('layers') or {}
    for role in sorted(set(la) | set(lb)):
        if la.get(role) != lb.get(role):
            out.append('layers.' + role)
    return out


def switch_baseline_draft(import_drafts, switch_saved, model):
    """The saved draft of ``model`` the hand-off baseline uses: the one from the snapshot taken when DS's design arrived
    (``import_drafts``, deep copies, never updated), and only when the GUI's switch to ``model`` did restore a saved
    draft (``switch_saved[model]`` is not None).  A draft the user edited or saved later in the session is never the
    baseline: the edit stays reported after switching away and back."""
    if (switch_saved or {}).get(model) is None:
        return None
    return copy.deepcopy((import_drafts or {}).get(model))


def baseline_design(entry, model, parameters, given_model, given_parameters, given_layers, given_leg_pins=None,
                    saved_draft=None, source_parameters=None):
    """The design Flux draws for ``model`` without any manual edit, from what DS gave (None when it cannot be built).

    Built from the functions the GUI itself uses, so it cannot disagree with it:
    - DS's own model: the import -- parameters completed as a stored file (flux_api.normalize(stored=True)), layers
      backend.final_layers (backend.fill_layers).
    - another model: a model switch -- the model's defaults (backend.switch_default) for every parameter outside
      backend.SHARED_KEYS (those keep DS's values), backend.preferred_layer for every metal outside
      backend.SHARED_ROLES (those keep DS's), leg pins none.  ``saved_draft``: that model's draft as it was when DS's
      design arrived (the GUI switches back to it: backend.switch_value, its layers when the library is the same).
    The layers are those a zero-edit candidate gets from the campaign source, by the same functions: the metal each
    role's field holds (DS's, else the library's), kept for the roles the source's own parameters use
    (``source_parameters``: the GUI's at capture; default the baseline's) -- backend.draft_layers --, completed by
    backend.complete_layers (capture_generation_context), and a TAP metal the draft did not hold derived for the
    candidate's own ``parameters`` (backend.derive_tap_layer = resolve_candidate_layers).  No role has a rule of its own.
    ``entry`` is the library entry (campaign: the frozen one)."""
    import backend
    import flux_api
    try:
        definition = flux_api._models()[model]
        roles = definition['layer_roles']
        same = given_model in (None, model)
        # the import keeps the parameters the model has (a legacy ring_gap is dropped, app._handoff_source)
        known = {f['name']: flux_api._field_entry(f, given_model or model)
                 for f in flux_api._models()[given_model or model]['parameter_schema']}
        given_parameters = {k: v for k, v in (given_parameters or {}).items() if k in known}
        free = not any(is_size_field(known[k]) for k in given_parameters)
        if free:
            # a hand-off without geometry is a new design (complete_sizes): these follow the coil
            given_parameters.update({k: None for k, f in known.items() if f.get('auto')})
        imported = flux_api.normalize({'model': given_model or model, 'parameters': given_parameters},
                                      stored=True)['parameters']
        given_layers = dict(given_layers or {})
        if same:
            params = imported
            used = {given_layers.get(key) for key in ('body', 'secondary', 'crossing', 'pgs')}
            values = {role: backend.preferred_layer(entry, model, role, given_layers.get(role), None, used, True)
                      for role in roles}
            values.update(backend.final_layers(entry, model, imported, given_layers, roles))
        else:
            values = {}
            for field in definition['parameter_schema']:
                name = field['name']
                values[name] = imported.get(name) if name in backend.SHARED_KEYS and name in imported else \
                    backend.switch_value((saved_draft or {}).get('parameters') if saved_draft else None,
                                         definition.get('defaults'), name, field)
            params = flux_api.normalize({'model': model, 'parameters': values}, stored=False)['parameters']
            used = {given_layers.get(key) for key in ('body', 'secondary', 'crossing', 'pgs')}
            values = {}
            for role in roles:
                values[role] = given_layers.get(role) if role in backend.SHARED_ROLES and given_layers.get(role) else \
                    backend.preferred_layer(entry, model, role, ((saved_draft or {}).get('layers') or {}).get(role),
                                            given_layers.get(role), used, True)
        source_params = dict(source_parameters or params)
        draft = backend.draft_layers(model, values, source_params, roles)
        layers, filled = backend.complete_layers(backend.normalize_design(
            {'model': model, 'parameters': source_params, 'layers': draft, 'library': '', 'cell': ''}), entry, roles)
        filled = [role for role in filled if role in backend.automatic_roles(model)]
        if filled:
            layers = backend.derive_tap_layer({'model': model, 'parameters': dict(parameters or params), 'layers': layers,
                                               'library': '', 'cell': ''}, entry, filled, source_params)['layers']
    except (ValueError, KeyError):
        return None
    if free and same:
        params = backend.fit_linked_ring(entry, params, layers)[0]
    out = {'model': model, 'parameters': params, 'layers': layers}
    if same and given_leg_pins:
        out['leg_pins'] = copy.deepcopy(given_leg_pins)
    elif not same and (saved_draft or {}).get('leg_pins'):
        out['leg_pins'] = copy.deepcopy(saved_draft['leg_pins'])      # the switch restores the saved draft's pins
    return out


def _baseline_changed_keys(baseline, design, imported_model):
    import flux_api
    try:
        cb, cd = flux_api.canonical_design(baseline), flux_api.canonical_design(design)
    except ValueError:
        return None

    def differs(x, y):
        return json.dumps(x, sort_keys=True) != json.dumps(y, sort_keys=True)
    out = ['model'] if imported_model not in (None, cd['model']) else []
    # exactly what the digest holds (canonical_design), nothing filtered: the digest changes iff a key is listed
    if differs(cb.get('leg_pins'), cd.get('leg_pins')):
        out.append('leg_pins')
    for key in sorted(set(cb['parameters']) | set(cd['parameters'])):
        if differs(cb['parameters'].get(key), cd['parameters'].get(key)):
            out.append(key)
    for role in sorted(set(cb['layers']) | set(cd['layers'])):
        if cb['layers'].get(role) != cd['layers'].get(role):
            out.append('layers.' + role)
    return out


def changed_keys(base, design, baseline=None, imported_model=None):
    """What the user changed, as the keys ``model``, parameter names, ``layers.<role>`` and ``leg_pins``.

    With a ``baseline`` (baseline_design: the design Flux draws for the candidate's model from what DS gave, with no
    manual edit) the keys are those whose canonical value (flux_api.canonical_design) differs from the baseline's,
    plus ``model`` when the model is not the one DS gave (``imported_model``): the metals and defaults Flux fills in
    are no change, a metal the user picked is, and so is 8.0000000006 -> 8.0.  Metals follow the candidate's own
    parameters, so a switch that changes what Flux derives (a TAP on) changes only that switch.  Without a baseline
    (no library context) two designs are compared as documented below.

    Two designs: ``model``, parameter names, ``layers.<role>`` and ``leg_pins`` (custom leg
    pins move EMX ports).  Compared by the digest's canonical values (flux_api.canonical_design):
    8.0000000006 -> 8.0 is a change, an explicitly written default is not.  Another model: ``model``, plus the
    parameters of the new model that differ from its defaults and from the old draft's value (what the user set
    there) and the layers whose metal differs from the old draft's."""
    if baseline is not None:
        keys = _baseline_changed_keys(baseline, design, imported_model)
        if keys is not None:
            return keys
    if not base:
        return []
    import flux_api
    try:
        ca, cb = flux_api.canonical_design(base), flux_api.canonical_design(design)
    except ValueError:
        return _raw_changed_keys(base, design)

    def differs(x, y, other_model=False):
        if other_model and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (x, y)):
            return float(x) != float(y)         # the two models type the same field int / float
        return json.dumps(x, sort_keys=True) != json.dumps(y, sort_keys=True)
    out = []
    if ca['model'] != cb['model']:
        out.append('model')
        defaults = flux_api.canonical_design({'model': cb['model']})['parameters']
        for key in sorted(cb['parameters']):
            value = cb['parameters'][key]
            if differs(value, defaults.get(key), True) and differs(value, ca['parameters'].get(key), True):
                out.append(key)
        for role in sorted(set(ca['layers']) & set(cb['layers'])):
            if ca['layers'][role] != cb['layers'][role]:
                out.append('layers.' + role)
        if differs(ca.get('leg_pins'), cb.get('leg_pins')) and cb.get('leg_pins'):
            out.append('leg_pins')
        return out
    if differs(ca.get('leg_pins'), cb.get('leg_pins')):
        out.append('leg_pins')
    for key in sorted(set(ca['parameters']) | set(cb['parameters'])):
        if differs(ca['parameters'].get(key), cb['parameters'].get(key)):
            out.append(key)
    for role in sorted(set(ca['layers']) | set(cb['layers'])):
        if ca['layers'].get(role) != cb['layers'].get(role):
            out.append('layers.' + role)
    return out


def layers_overlay(given, final, roles=None):
    """``layers_filled``: {role: metal} to lay over the layers DS ``given`` to get ``final`` exactly, i.e.
    ``{**given, **overlay}`` has the digest layers of the design.  The overlay holds every role whose metal differs
    from the given one: the metals Flux added, the ones Flux or a candidate changed, and None (no metal: the role is
    not part of the design) for a given role the design does not use.  ``roles``: the final design's model roles."""
    given, final = given or {}, final or {}
    out = {role: metal for role, metal in final.items() if given.get(role) != metal}
    for role in given:
        if role not in final and (roles is None or role in roles):
            out[role] = None
    return out


def record(handoff, base, design, given_layers=None, given_parameters=None, baseline=None, imported_model=None,
           given_leg_pins=None):
    """The ds_handoff block for a generated / solved design: the DS fields unchanged plus

    - ``given``: what DS's package gave, passed through ({model?, parameters, layers, leg_pins?}; omitted when the
      caller has none),
    - ``canonical``: flux_api.canonical_design of the final design (None when it has none),
    - ``flux_design_sha256`` (its digest; None and ``flux_design_sha256_error`` when it cannot be built),
    - ``modified`` / ``changed_keys`` (what the user changed after the import; reference only: a failure to work them
      out leaves them None with ``changed_keys_error``, it never fails the record),
    - the library / cell actually used."""
    import flux_api
    out = copy.deepcopy(handoff)
    if given_layers is not None or given_parameters is not None:
        given = {}
        if imported_model is not None:
            given['model'] = imported_model
        given['parameters'] = copy.deepcopy(given_parameters or {})
        given['layers'] = copy.deepcopy(given_layers or {})
        if given_leg_pins:
            given['leg_pins'] = copy.deepcopy(given_leg_pins)
        out['given'] = given
    try:
        out['canonical'] = flux_api.canonical_design(design)
        out['flux_design_sha256'] = flux_api.design_digest(design)
    except ValueError as exc:
        out['canonical'] = None
        out['flux_design_sha256'] = None
        out['flux_design_sha256_error'] = str(exc)
    try:
        keys = changed_keys(base, design, baseline, imported_model)
        out['modified'] = bool(keys)
        out['changed_keys'] = keys
    except Exception as exc:                 # noqa: BLE001 - reference information must not fail the record
        out['modified'] = None
        out['changed_keys'] = None
        out['changed_keys_error'] = '%s: %s' % (type(exc).__name__, exc)
    out['flux_library'] = design.get('library')
    out['flux_cell'] = design.get('cell')
    return out


def import_report(source_design, schema_keys, roles, imported, applied):
    """What an import kept: ``dropped`` (parameters / layer roles the model does not have), ``coerced`` {key: [from,
    to]} (values the draft holds differently: number types, snapping, blank optional fields, replaced metals),
    ``filled`` (parameters the file did not give: defaults), ``given`` (the design as DS gave it, passed through),
    ``canonical`` (flux_api.canonical_design of the applied design) and its ``flux_design_sha256``."""
    import flux_api
    params = source_design.get('parameters') or {}
    layers = source_design.get('layers') or {}
    dropped = sorted(k for k in params if k not in schema_keys) + \
        sorted('layers.' + r for r in layers if r not in roles)
    coerced = {}
    got = applied.get('parameters') or {}
    for key, value in params.items():
        if key in schema_keys and key in got and (not _same(value, got[key]) or type(value) is not type(got[key])) \
                and not (value in ('', None) and got[key] in ('', None)):
            if isinstance(value, (int, float)) and isinstance(got[key], (int, float)) and \
                    not isinstance(value, bool) and not isinstance(got[key], bool) and _same(value, got[key]):
                continue                        # 8 -> 8.0: the same number
            coerced[key] = [value, got[key]]
    for role, metal in layers.items():
        now = (applied.get('layers') or {}).get(role)
        if role in roles and now != metal:
            coerced['layers.' + role] = [metal, now]
    if (source_design.get('leg_pins') or None) != (applied.get('leg_pins') or None):
        if source_design.get('leg_pins') and not applied.get('leg_pins'):
            dropped.append('leg_pins')
        else:
            coerced['leg_pins'] = [source_design.get('leg_pins'), applied.get('leg_pins')]
    filled = sorted(k for k in got if k not in params)
    try:
        digest = flux_api.design_digest(applied)
    except ValueError:
        digest = None
    try:
        canonical = flux_api.canonical_design(applied)
    except ValueError:
        canonical = None
    out = dict(schema=REPORT_SCHEMA, dropped=dropped, coerced=coerced, filled=filled,
               given=copy.deepcopy(source_design), canonical=canonical, flux_design_sha256=digest)
    for key in ('library', 'cell'):
        if source_design.get(key) and source_design.get(key) != applied.get(key):
            out[key] = dict(requested=source_design.get(key), used=applied.get(key))
    return out
