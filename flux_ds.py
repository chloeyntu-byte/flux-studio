"""Design Studio helpers on top of flux_api: TAP capability per technology, compat records, a light extent estimate
and the port layouts an Active leg signature allows.  Offline: no OA / Virtuoso, no disk writes.
docs/FLUX_API.md sections 11.9 - 11.14.
"""
import copy
import math

import edition_data

TAP_CAPABILITY_SCHEMA = 'flux.tap_capability.v1'
EXTENT_SCHEMA = 'flux.extent.v1'
LAYOUTS_SCHEMA = 'flux.feasible_layouts.v1'
ACTIVE_SIGNATURE_SCHEMA = 'flux.active_signature.v1'

# TAP cases probed per passive class (structure packs add the cases of their classes).
TAP_CASES = {
    'inductor': [('CT', {'center_tap': True})],
}


def _technology(technology):
    import flux_api
    if technology is None:
        return flux_api._nominal_technology(), True
    entry = flux_api._technology_entry(technology)
    return technology, flux_api._is_nominal(entry)


WIDTH_FIELDS = ('width', 'primary_width', 'secondary_width')
SPACING_FIELDS = ('spacing', 'coupling_gap')


def _rule_extremes(tech_dict, metals):
    """(largest min_width, largest min_spacing) over the metals (um; 0 when a rule is missing)."""
    widths, spaces = [0.0], [0.0]
    for layer in (tech_dict or {}).get('layers') or []:
        if isinstance(layer, dict) and layer.get('name') in metals:
            for key, bucket in (('min_width', widths), ('min_spacing', spaces)):
                value = layer.get(key)
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    bucket.append(float(value))
    return max(widths), max(spaces)


def _rule_sized(base, structure, metals, tech_dict, factor, grid):
    """The probe with every winding width / spacing at least ``factor`` x the PDK minimum of the metals it may use
    (derived from the technology rules, not fixed numbers), and the opening grown to keep the same proportions."""
    min_w, min_s = _rule_extremes(tech_dict, metals)
    if not min_w and not min_s:
        return None
    p = dict(base)
    snap = lambda v: round(-(-v // grid) * grid, 6)      # noqa: E731  (ceil on the grid)
    changed = False
    for key in WIDTH_FIELDS:
        if key in p and min_w and float(p[key]) < factor * min_w:
            p[key], changed = snap(factor * min_w), True
    for key in SPACING_FIELDS:
        if key in p and min_s and float(p[key] or 0) < factor * min_s and key != OFFSET_PARAM.get(structure):
            p[key], changed = snap(factor * min_s), True
    if not changed:
        return None
    widest = max(float(p[k]) for k in WIDTH_FIELDS if k in p)
    if 'inner_diameter' in p:
        p['inner_diameter'] = max(float(p['inner_diameter']), snap(10 * widest))
    for key in ('terminal_gap',):
        if key in p and min_s:
            p[key] = max(float(p[key]), snap(2 * factor * min_s))
    return p


# An offset parameter a structure bisects for its TAP stacks (min_offset): {structure: parameter}; structure packs add
# theirs.
OFFSET_PARAM = {}


def min_offset(design, technology, hi=None, grid=None):
    """Smallest offset parameter (OFFSET_PARAM) at which ``design`` generates.

    Upper-bound candidates: the design's own offset when it draws (the caller's verified value), then 0.25 .. 4 x the
    winding build; the first that draws is bisected down on the drawing grid against the largest failing value below
    it.  Values above g_min (up to 2 x g_min or g_min + build, at least the drawing candidate) are generated again:
    ``status`` ``monotonic`` -- all draw: ``condition`` ``{param: coupling_gap, ge: g_min}``; ``bounded`` -- some
    fail (e.g. ring_enclosure as the coil grows): no ``ge`` condition, ``verified_interval`` [g_min, largest checked
    value that draws below the first failure] and ``failures_above``; ``codes_below`` are the errors one grid step
    below g_min.  None when no candidate draws (``unknown``).  g_min belongs to this geometry -- pass the real design.
    """
    import flux_api
    import passive_registry as reg
    model = design.get('model')
    name = OFFSET_PARAM.get(model)
    if name is None:
        return None
    tech, unused = _technology(technology)
    entry = flux_api._technology_entry(tech) or {}
    from technology import drawing_grid
    try:
        step = float(grid or drawing_grid(entry.get('_tech') or {})) or 0.005
    except Exception:      # noqa: BLE001
        step = 0.005
    params = dict(design.get('parameters') or {})
    full = dict(flux_api._models()[model]['defaults'], **params)
    build = max(reg.builds(model, full).values())
    snap = lambda v: round(round(v / step) * step, 6)      # noqa: E731

    def draws(value):
        trial = dict(design, parameters=dict(params, **{name: snap(value)}))
        built = flux_api.generate(trial, tech, include_geometry=False)
        return bool(built.get('ok')), sorted({e.get('code') for e in built.get('errors') or []})
    ok0, codes0 = draws(0.0)
    candidates = []
    import flux_form
    own = flux_form.normalize_value(params.get(name), 'float')
    own_ok = False
    if isinstance(own, float) and math.isfinite(own) and own > 0 and own < 1e6:
        # the caller's offset, as the digest reads it ("6.005" == 6.005): a candidate only when it draws
        own = snap(own)
        own_ok = draws(own)[0]
        if own_ok:
            candidates.append(own)
    elif params.get(name) is not None:
        params = dict(params)
        params.pop(name)             # non-finite / not a number: not used (generate reports parameter_range)
    candidates += [snap(f * build) for f in (0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 3.0, 4.0)]
    if ok0:
        good, bad, below = 0.0, None, []
    else:
        good, failing = None, [0.0]
        for value in candidates:
            if draws(value)[0]:
                good = value
                break
            failing.append(value)
        if good is None:
            return None
        bad = max([v for v in failing if v < good] or [0.0])
        while good - bad > step * 1.5:
            middle = snap((good + bad) / 2)
            if middle in (good, bad):
                break
            if draws(middle)[0]:
                good = middle
            else:
                bad = middle
        below = draws(good - step)[1] if good - step >= 0 else []
    top = hi if hi is not None else max(good * 2, good + 2 * build)
    checks = sorted({snap(good + (top - good) * k / 6) for k in range(1, 7)} - {good})
    above = [dict(value=v, ok=draws(v)[0]) for v in checks]
    monotonic = all(item['ok'] for item in above)
    widths = {w: float(full.get('%s_width' % w) or 0) for w in ('primary', 'secondary')}
    out = dict(parameter=name, g_min=good, grid=step, status='monotonic' if monotonic else 'bounded',
               ratio_to_width={w: round(good / v, 4) if v else None for w, v in widths.items()},
               ratio_to_build=round(good / build, 4) if build else None,
               checked_above=above, monotonic_above=monotonic, codes_below=below if not ok0 else [],
               codes_at_zero=codes0)
    # condition: the necessary lower bound of the offset for the TAP stacks (below g_min: tap_short); published
    # whenever g_min is known -- it does not promise the other rules (ring_enclosure, ...), which generate() checks
    # point by point; status / verified_interval / failures_above tell what was seen above g_min
    out['condition'] = {'param': name, 'ge': good}
    out['condition_meaning'] = ('necessary lower bound: below it the TAP via stack shorts (tap_short); other rules '
                                'are checked per value by generate()')
    if not monotonic:
        first_fail = min(item['value'] for item in above if not item['ok'])
        verified = [item['value'] for item in above if item['ok']] + ([candidates[0]] if own_ok else [])
        last_ok = max([good] + [v for v in verified if v < first_fail])
        out.update(verified_interval=[good, last_ok],
                   failures_above=[dict(value=item['value'], codes=draws(item['value'])[1])
                                   for item in above if not item['ok']])
    return out


def tap_capability(technology=None, structures=None, design=None, offsets=True):
    """Which centre TAPs each structure can draw on a technology, decided by generating probe designs.

    Probes per structure and TAP case (CT; PCT, SCT, PCT+SCT): the structure defaults with PGS / ring off, each of
    its switch candidates (e.g. an offset by a fraction of a winding build), and the same sized up to
    1.5 / 2 / 3 x the PDK minimum width / spacing of the metals in use (from the technology rules), on each registry
    layer set of the stack and on the library default metals; ``tap_lead`` auto.  The first probe that generates
    makes the case ``capable: true`` (``probe``: parameters, metals, registry layer-set index).  When every probe
    fails the case is ``capable: null`` with ``reason: no_feasible_probe_found`` and the ``codes`` seen -- the
    probes found no example, which does not prove the TAP impossible.  ``at_defaults``: some layer set draws it with
    the structure defaults (else ``condition``).  ``design`` (a Flux design of one structure): that design is
    generated with each TAP case switched on (``design_check`` {ok, codes}; ok makes the case capable).  Without
    ``technology`` the nominal stack is used and the result says ``nominal: true``.  ``offsets`` (default true): the
    structures with an offset parameter add ``min_offset`` (bisection per layer set; the slow part, about 20 s on a nine-metal stack).
    """
    import flux_api
    import passive_registry as reg
    tech, nominal = _technology(technology)
    stack = reg._stack(tech)
    entry_tech = flux_api._technology_entry(tech) or {}
    tech_dict = entry_tech.get('_tech') if isinstance(entry_tech.get('_tech'), dict) else {}
    from technology import drawing_grid
    try:
        grid = float(drawing_grid(tech_dict)) or 0.005
    except Exception:          # noqa: BLE001 - a technology without a usable grid still gets probes
        grid = 0.005
    out = dict(schema=TAP_CAPABILITY_SCHEMA, nominal=nominal, technology=_tech_name(tech), stack=stack,
               basis='geometry: probe designs generated on this stack (flux_api.generate)', structures={})
    models = flux_api._models()
    wanted = structures or sorted(reg.STRUCTURE_DATA)
    if design is not None:
        wanted = [design.get('model')] if isinstance(design, dict) and design.get('model') in reg.STRUCTURE_DATA \
            else []
        if not wanted:
            out['errors'] = [dict(code='invalid_design', message='design must name a registered structure')]
            return out
    for structure in wanted:
        if structure not in reg.STRUCTURE_DATA:
            # a model without passive-registry data (an API 1 structure pack, an unknown or unloaded id): no probes
            reason = 'not_in_passive_registry' if structure in models else 'unknown_structure'
            out['structures'][structure] = dict(supported=False, reason=reason, message=(
                'Structure %s has no passive-registry data (layer sets, size model); TAP capability is not probed.'
                % structure))
            continue
        data = reg.STRUCTURE_DATA[structure]
        cls = reg.structure_class(structure)
        defaults = dict(models[structure]['defaults'], pgs_enabled=False, ring_enabled=False)
        layer_sets = [(index, reg._layer_set(item, stack, {})) for index, item in enumerate(data['layer_sets'])]
        layer_sets = [(index, item) for index, item in layer_sets if item is not None] + [(None, None)]
        entry = {}
        for case, switches in TAP_CASES.get(cls, []):
            base = dict(defaults, **switches)
            plain = []
            for cand in [{}] + list(data['switch_candidates']):
                p = dict(base)
                for k, v in cand.items():
                    p[k] = reg._candidate_value(v, structure, dict(base, **p))
                if p not in plain:
                    plain.append(p)
            codes, found, tried, at_defaults = set(), None, 0, False
            for set_index, layers in layer_sets:
                metals = set((layers or {}).values()) or set(stack)
                probes = list(plain)
                for factor in (1.5, 2.0, 3.0):
                    for p0 in plain:
                        sized = _rule_sized(p0, structure, metals, tech_dict, factor, grid)
                        if sized is not None and sized not in probes:
                            probes.append(sized)
                for index, p in enumerate(probes):
                    tried += 1
                    built = flux_api.generate(dict(model=structure, parameters=p, layers=layers or {}), tech,
                                              include_geometry=False)
                    if built.get('ok'):
                        at_defaults = index == 0
                        found = dict(parameters={k: p[k] for k in sorted(p) if k in switches or k in (
                            'coupling_gap', 'inner_diameter', 'spacing', 'width', 'primary_width', 'secondary_width',
                            'terminal_gap')},
                            layers=dict((built.get('design') or {}).get('layers') or {}), layer_set=set_index)
                        break
                    codes.update(e.get('code') for e in built.get('errors') or [])
                if found:
                    break
            if found is not None and not at_defaults:
                for set_index, layers in layer_sets:
                    tried += 1
                    if flux_api.generate(dict(model=structure, parameters=plain[0], layers=layers or {}), tech,
                                         include_geometry=False).get('ok'):
                        at_defaults = True
                        break
            item = dict(capable=True if found is not None else None, at_defaults=at_defaults, probe=found,
                        tried=tried, codes=sorted(c for c in codes if c) if found is None else [],
                        condition=None if found is None or at_defaults else
                        'needs the probe parameters (not the structure defaults), e.g. %s' % {
                            k: v for k, v in found['parameters'].items() if k not in switches})
            if found is None:
                item['reason'] = 'no_feasible_probe_found'
            if structure in OFFSET_PARAM and design is None and offsets:
                # smallest offset per registry layer set, on the structure defaults (the probe's own value is not a
                # lower bound)
                offsets = {}
                for set_index, layers in layer_sets:
                    if set_index is None:
                        continue
                    found_min = min_offset(dict(model=structure, parameters=dict(base), layers=layers), tech)
                    offsets[str(set_index)] = found_min
                item['min_offset'] = dict(geometry='structure defaults (%s)' % ', '.join(
                    '%s=%s' % (k, base[k]) for k in ('primary_turns', 'secondary_turns', 'primary_width',
                                                     'secondary_width', 'spacing', 'inner_diameter') if k in base),
                    by_layer_set=offsets)
                needed = [v for v in offsets.values() if v is not None and v.get('condition')]
                if found is not None and needed and not at_defaults:
                    best = min(needed, key=lambda v: v['g_min'])
                    item['condition'] = dict(best['condition'])
                    item['condition_text'] = 'coupling_gap >= %g um (%.3g x the wider winding width) on layer set %s' % (
                        best['g_min'], max(r for r in best['ratio_to_width'].values() if r) if any(
                            best['ratio_to_width'].values()) else 0,
                        next(k for k, v in offsets.items() if v is best))
            if design is not None:
                trial = copy.deepcopy(design)
                trial.setdefault('parameters', {}).update(switches)
                built = flux_api.generate(trial, tech, include_geometry=False)
                item['design_check'] = dict(ok=bool(built.get('ok')),
                                            codes=sorted({e.get('code') for e in built.get('errors') or []}))
                if structure in OFFSET_PARAM and offsets:
                    item['design_check']['min_offset'] = min_offset(trial, tech)
                if built.get('ok'):
                    item['capable'] = True
                    item.pop('reason', None)
            entry[case] = item
        out['structures'][structure] = entry
    return out


def _tech_name(tech):
    import flux_api
    try:
        entry = flux_api._technology_entry(tech) or {}
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return str(tech)
    raw = entry.get('_tech') if isinstance(entry.get('_tech'), dict) else {}
    return raw.get('technology') or entry.get('technology') or raw.get('name') or entry.get('name') or str(tech)


# ---------------------------------------------------------------------------------------------------------------------
# Compat: from which Flux commit a structure / feature exists, contract sections, em_dep version.

# The commit a record dates from belongs to one development history: it comes from edition_data.json when present
# (``since`` is null without it).  ``reference`` is the Flux commit the layout chain is pinned at.
_HISTORY = edition_data.get('compat_history') or {}
REFERENCE = _HISTORY.get('reference')


def _since(key):
    return (_HISTORY.get('since') or {}).get(key)


def _rec(commit, marker, path, contract, note=''):
    return dict(since=commit, marker=marker, file=path, contract=contract, note=note)


STRUCTURE_COMPAT = {
    'differential_inductor': _rec(_since('differential_inductor'), "'differential_inductor'", 'structures.py', 'passive class inductor'),
}
# Records of pack structures and their layouts are added by the structure packs.
LAYOUT_COMPAT = {}
FEATURES = {
    'passive_registry': _rec(_since('passive_registry'), 'STRUCTURE_DATA = {', 'passive_registry.py', 'passive classes, structure switch'),
    'tap_lead': _rec(_since('tap_lead'), '_TAP_LEAD = ', 'structures.py', 'structure pack docs'),
    'tap_lead_lateral': _rec(_since('tap_lead_lateral'), "'lateral'", 'structures.py', 'structure pack docs'),
    'tap_lead_end': _rec(_since('tap_lead_end'), '_TAP_LEAD_END', 'structures.py', 'TAP lead end'),
    'em_dep_v6': _rec(_since('em_dep_v6'), 'EM_DEP_VERSION = 6', 'interface_v1.py', 'em_dep v6'),
    'external_ui_api': _rec(None, 'def form_rules', 'flux_api.py', 'docs/FLUX_API.md 11',
                            'version, sketch, form rules, semantics'),
    'ground_port': _rec(None, "GROUND_PORT = 'GND'", 'passive_registry.py', 'docs/FLUX_API.md 11.8',
                        'registry GND port, switch layout= / PGS-ring overrides'),
}
if not _since('em_dep_v6'):           # a record about the interface-file writer of one history only
    del FEATURES['em_dep_v6']
# whether each record is in the layout chain's pin (data; the test re-derives it with git merge-base)
IN_REFERENCE = dict(_HISTORY.get('in_reference') or {})
IN_REFERENCE[None] = False


def _with_reference(record):
    out = copy.deepcopy(record)
    out['in_reference'] = IN_REFERENCE.get(record['since'], False)
    return out


def compat():
    """Per structure, port layout and feature: ``since`` (first master commit with it; null = this branch only),
    ``contract`` section, ``in_reference`` (present in the layout chain's pinned commit ``reference``) and the
    em_dep version of this Flux."""
    import flux_api
    import passive_registry as reg
    out = dict(schema='flux.compat.v1', reference=REFERENCE, em_dep_version=flux_api.em_dep_version(),
               em_dep_version_in_reference=6 if REFERENCE else None, structures={},
               features={k: _with_reference(v) for k, v in FEATURES.items()},
               rule='a structure / layout can be drawn by the layout chain at reference when in_reference is true '
                    'for it (and for the features the design uses: tap_lead_end, a lead metal role, ...); the '
                    'em_dep hash of a magnet must use em_dep_version_in_reference')
    for structure in sorted(reg.STRUCTURE_DATA):
        # a structure of a pack this table does not know has no history record
        record = STRUCTURE_COMPAT.get(structure) or _rec(None, None, None, 'structure pack', 'registered at run time')
        out['structures'][structure] = _with_reference(record)
        out['structures'][structure]['layouts'] = {
            l['id']: _with_reference(LAYOUT_COMPAT.get((structure, l['id']), record))
            for l in reg.STRUCTURE_DATA[structure]['port_layouts']}
    return out


# ---------------------------------------------------------------------------------------------------------------------
# Extent

# Leg root below / above the body edge: the drawn leg end lies at most this far beyond body half width + leg_length
# (margin below); a structure with a deeper reach adds its own margin (hook ``leg_reach_margin``).
LEG_ROOT_MARGIN_UM = 9.0
# Declared tolerance of every side of coil_bounds / bounds against the drawn geometry (an estimate, not a guaranteed
# bound for every structure and technology; generate() gives the exact box).
EXTENT_UNCERTAINTY_UM = 20.0
COIL_UNCERTAINTY_UM = 10.0


def _off_axis_tap(model, values):
    """TAP contacts more than 4 grid steps off the vertical axis (tap_lead auto draws no lead): docs 1, tap_lead.
    The differential inductor's CTAP is on the axis; a pack structure answers with its hook ``off_axis_tap``."""
    import structure_rules
    rule = structure_rules.hook(model, 'off_axis_tap')
    return bool(rule(values)) if rule else False


def _routed_sides(model, values, taps):
    """Exit sides of routed TAP leads (top / bottom), as the generators draw them: the top for the differential
    inductor (legs at the bottom); a pack structure answers with its hook ``routed_tap_sides``."""
    import structure_rules
    if not structure_rules.known(model):
        return set()                       # a structure whose pack is not loaded has no exit side here
    rule = structure_rules.hook(model, 'routed_tap_sides')
    return set(rule(values, taps)) if rule else {'top'}


def extent(design, technology=None):
    """Light outer boxes of a design (um, coil centre at the origin): ``coil_bounds`` (winding body) and
    ``bounds`` (everything drawn: legs, TAP leads, PGS, ring), for warning that a ring / PGS extent is below the
    coil.  Estimated from the parameters (passive_registry size model, leg_length, tap_lead / tap_lead_end,
    pgs_extent, ring_extent + ring_width; a blank extent follows the estimated coil, ``automatic: true``); nothing is
    drawn.  ``uncertainty_um``: the declared accuracy of every
    side (EXTENT_UNCERTAINTY_UM).
    """
    import flux_api
    import flux_form
    import passive_registry as reg
    import structures
    errors, unused = flux_api._input_issues(design)
    if errors:
        return dict(schema=EXTENT_SCHEMA, ok=False, errors=errors, estimate=True)
    try:
        normalized = flux_api.normalize(design)
        model, p = normalized['model'], normalized['parameters']
        if model not in reg.STRUCTURE_DATA:
            return dict(schema=EXTENT_SCHEMA, ok=False, estimate=True, errors=[dict(
                part='design', code='invalid_design', fields=['model'],
                message='extent() estimates from the passive-registry size model; structure %s has none (a structure '
                        'pack registered with API 1): generate the layout and read its bounds instead.' % model)])
        half = round(reg.extent_estimate(model, p), 6)
    except structures.PackRequired as exc:
        return dict(schema=EXTENT_SCHEMA, ok=False, estimate=True, errors=[exc.issue()])
    except (KeyError, TypeError, ValueError) as exc:
        return dict(schema=EXTENT_SCHEMA, ok=False, estimate=True,
                    errors=[dict(part='design', code='invalid_design', message=str(exc), fields=[])])
    values = flux_form.form_values(p)
    layout = flux_form.port_layout_of(model, values)
    sides = set()
    for item in flux_form.PORT_LAYOUTS.get(model, []):
        if item['id'] == layout:
            sides = {side for side, unused in item['ports'].values()}
    sides = sides or {'bottom'}
    leg = float(p.get('leg_length') or 0)
    import structure_rules
    margin = structure_rules.hook(model, 'leg_reach_margin')
    reach = half + leg + LEG_ROOT_MARGIN_UM / 2 + (margin(values) if margin else 0)
    ext = {'left': half, 'right': half, 'bottom': half, 'top': half}
    size = reg.STRUCTURE_DATA[model]['size']
    if size['kind'] == 'spiral':
        try:                               # a spiral ending on a half turn has one turn less on its right side
            if abs(float(values[size['turns']]) % 1 - .5) < 1e-9:
                ext['right'] = round(half - float(values[size['width']]) - float(values[size['spacing']]), 6)
        except (KeyError, TypeError, ValueError):
            pass
    for side in sides:
        ext[side] = max(ext[side], reach)
    # TAP leads: lateral -> left / right to half + leg_length; routed -> its exit side to tap_lead_end (blank: half
    # + leg_length); auto -> none for an off-axis contact, else vertical on the side without legs, else lateral
    taps = [(name, values.get(key) is True) for name, key in (('CTAP', 'center_tap'), ('PCT', 'primary_center_tap'),
                                                              ('SCT', 'secondary_center_tap'))]
    taps = [name for name, on in taps if on]
    lead = values.get('tap_lead', 'auto')
    tap_side = values.get('tap_side', 'auto')
    further = structure_rules.hook(model, 'lateral_reach_margin')
    lateral_reach = half + leg + (further(values) if further else 0)
    tap_sides, envelope, resolution = {}, {}, 'none' if not taps or lead == 'none' else 'predicted'
    if taps and lead != 'none':
        end = values.get('tap_lead_end')
        routed_reach = float(end) if end not in (None, '') else half + leg
        routed = {side: routed_reach for side in _routed_sides(model, values, taps)}
        lateral = {'left': lateral_reach, 'right': lateral_reach}
        free = {side: routed_reach for side in {'top', 'bottom'} - sides}
        if lead == 'lateral':
            tap_sides = lateral
        elif lead == 'routed' or (lead == 'auto' and tap_side == 'leg_side'):
            tap_sides = routed
        elif _off_axis_tap(model, values):
            tap_sides = routed if tap_side == 'opposite_side' else {}
        else:
            # auto, contact on the axis: vertical on the side without legs, else lateral; the generator falls back
            # (lateral, routed) when a lead is blocked -- not predictable without drawing
            resolution = 'uncertain'
            tap_sides = free if free else lateral
            for item in (free, lateral, routed):
                for side, value in item.items():
                    envelope[side] = max(envelope.get(side, 0), value)
    ext_max = dict(ext)
    for side, value in tap_sides.items():
        ext[side] = max(ext[side], value)
    for side, value in list(tap_sides.items()) + list(envelope.items()):
        ext_max[side] = max(ext_max[side], value)
    ring = pgs = None
    import geometry
    sizes = geometry.shield_extents(values, extent=half)

    def automatic(name):
        return {} if values.get(name) not in (None, '') else dict(automatic=True)
    if sizes['ring_extent'] is not None:
        r = float(sizes['ring_extent']) + float(values.get('ring_width') or 0)
        ring = dict(extent=float(sizes['ring_extent']), clear=float(sizes['ring_extent']) > half, **automatic('ring_extent'))
        for box in (ext, ext_max):
            for side in box:
                box[side] = max(box[side], r)
    if sizes['pgs_extent'] is not None:
        pgs = dict(extent=float(sizes['pgs_extent']), covers=float(sizes['pgs_extent']) >= half, **automatic('pgs_extent'))
        for box in (ext, ext_max):
            for side in box:
                box[side] = max(box[side], pgs['extent'])
    warnings = []
    if ring and not ring['clear']:
        warnings.append(dict(code='ring_extent_below_coil', fields=['ring_extent'],
                             message='ring_extent %.3f um is not outside the coil (half width %.3f um).'
                                     % (ring['extent'], half)))
    if pgs and not pgs['covers']:
        warnings.append(dict(code='pgs_extent_below_coil', fields=['pgs_extent'],
                             message='pgs_extent %.3f um does not cover the coil (half width %.3f um).'
                                     % (pgs['extent'], half)))
    r6 = lambda v: round(v, 6)     # noqa: E731
    return dict(schema=EXTENT_SCHEMA, ok=True, estimate=True, model=model, units={'length': 'um'},
                uncertainty_um=EXTENT_UNCERTAINTY_UM, coil_uncertainty_um=COIL_UNCERTAINTY_UM, coil_half_width=half, coil_bounds=[[-half, -half], [half, half]],
                bounds=[[r6(-ext['left']), r6(-ext['bottom'])], [r6(ext['right']), r6(ext['top'])]],
                bounds_max=[[r6(-ext_max['left']), r6(-ext_max['bottom'])], [r6(ext_max['right']), r6(ext_max['top'])]],
                tap_lead_resolution=resolution,
                leg_sides=sorted(sides), tap_lead_sides=sorted(tap_sides), port_layout=layout, ring=ring, pgs=pgs,
                warnings=warnings, errors=[], nominal=technology is None,
                note='estimate from the parameters; sketch() / generate() give the drawn bounds')


# ---------------------------------------------------------------------------------------------------------------------
# Port layouts for an Active signature

ACTIVE_SIGNATURE_DRAFT = {
    'schema': ACTIVE_SIGNATURE_SCHEMA,
    'status': 'draft',
    'class': 'inductor | transformer',
    'legs': 'list of {port: standard port (P, N / P1, P2, S1, S2), side: bottom | top | left | right, '
            'order: position along that side counted left -> right (bottom / top) or bottom -> top (left / right); '
            'any numbers (um or ranks), only their relative order on the same side matters}; main ports only; TAPs '
            'and GND are not part of a signature',
    'source': 'interface_v1 active.legs / connection_points of one magnet, in the magnet frame (R0): the side a leg '
              'leaves the coil on and the order of the legs along it (passive_registry.signature)',
    'optional': {'sense': 'same | opposite: keep only layouts whose windings run that way (transformers)',
                 'moves': 'orientation moves allowed (default R0, MY, MX, R180)'},
    'example': {'schema': ACTIVE_SIGNATURE_SCHEMA, 'class': 'transformer',
                'legs': [{'port': 'P1', 'side': 'bottom', 'order': 1}, {'port': 'P2', 'side': 'bottom', 'order': -1},
                         {'port': 'S1', 'side': 'top', 'order': -1}, {'port': 'S2', 'side': 'top', 'order': 1}]},
}


def _signature(active):
    """passive_registry.signature of the legs: ``order`` only ranks the legs along one side (any numbers)."""
    import passive_registry as reg
    ports = {}
    for leg in active.get('legs') or []:
        if leg.get('side') not in reg.SIDE_VECTORS:
            raise ValueError('leg %r: side must be one of %s' % (leg, sorted(reg.SIDE_VECTORS)))
        ports[leg['port']] = [leg['side'], float(leg.get('order', 0))]
    return reg.signature(ports), ports


def feasible_layouts(active, structures=None):
    """Port layouts (with the orientation move) of every structure of the class that keep the Active legs as given.

    ``active``: flux.active_signature.v1 (ACTIVE_SIGNATURE_DRAFT).  Offline: the registry layouts and the turn
    conditions of the catalog semantics (``when``) are returned, nothing is generated.
    """
    import flux_api
    import flux_form
    import passive_registry as reg
    errors = []
    if not isinstance(active, dict):
        errors.append(dict(code='invalid_signature', message='active must be a flux.active_signature.v1 object'))
        return dict(schema=LAYOUTS_SCHEMA, ok=False, errors=errors, layouts=[])
    cls = active.get('class')
    if cls not in reg.CLASSES:
        errors.append(dict(code='invalid_signature', message='class must be one of %s' % sorted(reg.CLASSES)))
        return dict(schema=LAYOUTS_SCHEMA, ok=False, errors=errors, layouts=[])
    try:
        target, ports = _signature(active)
    except (KeyError, TypeError, ValueError) as exc:
        return dict(schema=LAYOUTS_SCHEMA, ok=False, layouts=[],
                    errors=[dict(code='invalid_signature', message=str(exc))])
    missing = sorted(set(reg.CLASSES[cls]['required']) - set(ports))
    if missing:
        return dict(schema=LAYOUTS_SCHEMA, ok=False, layouts=[],
                    errors=[dict(code='invalid_signature', message='main ports missing: %s' % ', '.join(missing))])
    moves = active.get('moves') or list(reg.MOVES)
    semantic = {m: {l['id']: l for l in flux_form.port_layouts(m)} for m in reg.STRUCTURE_DATA}
    out = []
    for structure in (structures or reg.structures(cls)):
        # the switch's own matcher (passive_registry.match_layout: signature by rank, sense, orientation moves)
        for layout, move in reg.match_layout(target, structure, sense=active.get('sense')):
            if move not in moves:
                continue
            sem = semantic[structure].get(layout['id'], {})
            out.append(dict(structure=structure, layout=layout['id'], move=move, set=dict(layout['set']),
                            registry_when=[list(pred) for pred in layout['when']],
                            when=copy.deepcopy(sem.get('when', True)), sense=layout.get('sense'),
                            switch='switch_structure(magnet, %r, layout=%r)' % (structure, layout['id'])))
        # layouts only in the catalog semantics: never chosen by a switch
        for layout_id, sem in semantic[structure].items():
            if sem.get('registry_layout') is not None:
                continue
            if active.get('sense') and sem.get('sense') and sem['sense'] != active['sense']:
                continue
            for move in moves:
                if reg.signature(sem['ports'], move) == target:
                    out.append(dict(structure=structure, layout=layout_id, move=move, set=None, registry_when=None,
                                    when=copy.deepcopy(sem['when']), sense=sem.get('sense'), switch=None,
                                    note='catalog semantics only: structure switches do not offer it'))
    return dict(schema=LAYOUTS_SCHEMA, ok=True, errors=[], **{'class': cls}, signature=target, layouts=out,
                draft=copy.deepcopy(ACTIVE_SIGNATURE_DRAFT))
