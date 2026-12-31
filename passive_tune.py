"""Passive auto-tuning of one interface magnet (contract section 27.3 / 27.9, PLAN section 4.2): the Flux side.

Flux knows the interface (targets, the legs Active fixed, the ring / area, the TAP landings) and the structures
(registry, port layouts, leg fields, generation); the search itself and the quick models are the model
fitter's (``modelpack.quick.tune``).  This module turns the interface into a tune spec, gives the search a Flux feasibility
check, and confirms the best candidates with the real structure switch (``mode='exact'``) in the interface:

    flux_api.passive_tune(iface, 'L_XFMR', technology, structures=None, prior=None, bias=None, top_k=5)
      -> {status, spec, result (fmp), confirmed: [{structure, switch (flux.passive.switch.v1), switch_spec}], ...}

Legs as variables (W5a, PLAN section 8): with ``legs`` (the magnet's row of the layout generator's leg limits,
``vco.layout.leg_limits.v1``: per main leg its length / across position, per winding the pitch and its range, the
common shift range) the search also moves every main leg's length (one shift: Active moves with the coil) and each
winding's leg pitch (through the structure's terminal field, measured by :func:`pitch_params`); the area cap no longer
comes from Active (it moves), only from ``targets.area``; the confirmation passes the legs to the exact switch
(``leg_targets``) and ``switch_spec`` carries them (``legs``) for the layout plan.

``estimate=True`` (transformers) widens the search to coils no EMX backs yet: a stacked secondary with its own opening
and turn spacing, coplanar windings one inside the other, any turns 1..3 per winding.  Such candidates carry
``estimate`` (a note): starting points for EMX.  ``compact``: Q units given up per um of outer half width (True:
COMPACT_WEIGHT), so among coils that meet the targets the smaller one is taken.

``switch_spec`` is the ``--passive-switch`` entry of the Design Studio layout plan ({magnet: {structure, mode:
'exact', overrides, max_extent}}).  Without the model fitter the call returns ``fmp_unavailable`` (set FMP_ROOT).
"""
import copy
import math
import os
import sys

import passive_registry as reg

TUNE_SCHEMA = 'flux.passive.tune.v1'
RING_COIL_GAP_UM = 30.0         # the layout generator's ring rule (assembly.ring_coil_gap): ring inner edge to the coil body
POINT_MARGIN_UM = 1.0
CURRENT_WEIGHT, OTHER_WEIGHT = 3.0, 1.0
COMPACT_WEIGHT = 0.15
OWN_WINDING_FIELDS = ('secondary_inner_diameter', 'secondary_spacing')     # searched with estimates only
_SIDE_AXIS = {'top': (1, 1), 'bottom': (1, -1), 'right': (0, 1), 'left': (0, -1)}


FMP_FOUND = {}          # {'path', 'found_by'} of the checkout the last _fmp() imported


def _fmp():
    """(tune, bias, api) of the model fitter checkout flux_quick.fmp_root() chooses -- the one quick_model uses
    (same variables, same order); ``FMP_FOUND`` records it.  A checkout imported earlier from another root is dropped
    first, so a changed variable takes effect in the same process."""
    import flux_quick
    root, how = flux_quick.fmp_root()
    if root is None:
        raise ImportError('model fitter not found%s: set FLUX_FMP_ROOT / FMP_ROOT (or FLUX_FMP_ROOT in flux_config.sh), '
                          'put it beside the Flux folder, or put its fmp-app on PATH'
                          % (' (the folder named by %s has no modelpack/quick)' % how if how else ''))
    root = str(root)
    loaded = sys.modules.get('modelpack')
    if loaded is not None and os.path.dirname(os.path.dirname(os.path.realpath(getattr(loaded, '__file__', '') or ''))) != root:
        for name in [n for n in sys.modules if n.split('.')[0] == 'modelpack']:
            del sys.modules[name]
    while root in sys.path:
        sys.path.remove(root)
    sys.path.insert(0, root)              # first, so no other checkout earlier on the path can answer
    from modelpack.quick import tune, bias, api
    FMP_FOUND.clear()
    FMP_FOUND.update(path=root, found_by=how)
    return tune, bias, api


def _magnet(iface, name):
    for m in (iface.get('passive') or {}).get('magnets') or []:
        if m.get('name') == name or (name and m.get('role') == name):
            return m
    raise ValueError('No magnet %r in the interface.' % name)


def _local(iface, magnet, at):
    import interface_v1
    import passive_top
    frame = interface_v1._frame(iface)
    place = passive_top.Transform(magnet.get('origin', [0, 0]), magnet.get('orientation', 'R0'))
    return place.inverse_point(frame.inverse_point(at))


def _local_box(iface, magnet, box):
    a, b = _local(iface, magnet, box[0]), _local(iface, magnet, box[1])
    return [[min(a[0], b[0]), min(a[1], b[1])], [max(a[0], b[0]), max(a[1], b[1])]]


def targets_of(iface, magnet):
    """Tuning targets (contract 27.3): magnet ``targets``; L from ``design_l_nh`` where missing (27.9 item 1); f0
    from the targets, else ``passive.em_spec.f0_hz``."""
    cls = reg.structure_class(reg.magnet_structure(magnet))
    t = dict(magnet.get('targets') or {})
    dl = magnet.get('design_l_nh') or {}
    for role, key in (('inductor', 'L'), ('primary', 'L1'), ('secondary', 'L2')):
        if key not in t and dl.get(role) is not None and (cls == 'inductor') == (key == 'L'):
            t[key] = dl[role]
    if not t.get('f0'):
        f0 = ((iface.get('passive') or {}).get('em_spec') or {}).get('f0_hz')
        if f0:
            t['f0'] = f0
    return cls, t


def _pins(design, technology):
    import flux_api
    r = flux_api.generate(design, technology, include_geometry=False)
    if not r.get('ok'):
        return None, None
    return {p['name']: p for p in r['pins']}, (r.get('metrics') or {}).get('body_extent')


def leg_terminals(iface, magnet, technology=None):
    """Per main standard port the far pin Active placed on the leg (the pin the L target refers to: the farthest
    connection point of the leg), in the magnet frame: {std: {anchor_um, across_um, side, width_um, point}}."""
    structure = reg.magnet_structure(magnet)
    cls = reg.structure_class(structure)
    table = reg.port_table(structure)
    pins, _ = _pins(reg.magnet_design(magnet), technology) if technology is not None else (None, None)
    widths = {}
    for item in (iface.get('active') or {}).get('legs') or []:
        if item.get('magnet') == magnet['name']:
            pin = reg.resolve_leg(structure, item.get('leg'))
            span = item.get('x_span_um')
            widths[pin] = (abs(span[1] - span[0]) if span else None) or item.get('width_um') or item.get('min_width_um')
    for leg in magnet.get('legs') or []:
        widths.setdefault(reg.resolve_leg(structure, leg.get('leg')), leg.get('width_um'))
    out = {}
    for std in reg.CLASSES[cls]['required']:
        pin = table[std]['pin']
        side = (pins or {}).get(pin, {}).get('access_direction')
        best = None
        for point in (iface.get('active') or {}).get('connection_points') or []:
            if point.get('magnet') != magnet['name'] or reg.resolve_leg(structure, point.get('leg')) != pin:
                continue
            x, y = _local(iface, magnet, point['at'])
            s = side or ('bottom' if y < 0 else 'top')
            axis, sign = _SIDE_AXIS[s]
            along = sign * (x if axis == 0 else y)
            across = y if axis == 0 else x
            if best is None or along > best['anchor_um']:
                best = dict(anchor_um=round(along, 6), across_um=round(across, 6), side=s, point=point['name'])
        if best is None:
            continue
        best['width_um'] = widths.get(pin) or 8.0
        out[std] = best
    return out


def stub_and_side(design, technology, cls, structure):
    """(stub_um, sides) of a design: how far the main-port pins reach past the winding (the stub the quick model
    includes), and the side each main port leaves on."""
    pins, ext = _pins(design, technology)
    if not pins or ext is None:
        return None, {}
    table = reg.port_table(structure)
    stubs, sides = [], {}
    for std in reg.CLASSES[cls]['required']:
        p = pins.get(table[std]['pin'])
        if not p or p.get('access_direction') not in _SIDE_AXIS:
            continue
        (x0, y0), (x1, y1) = p['bbox']
        s = p['access_direction']
        edge = {'top': y1, 'bottom': -y0, 'right': x1, 'left': -x0}[s]
        stubs.append(edge - ext)
        sides[std] = s
    return (sum(stubs) / len(stubs) if stubs else None), sides


def _chebyshev(box):
    """Square-coil distance from the magnet centre to a box (0 when the box covers the centre)."""
    (x0, y0), (x1, y1) = box
    return max(max(x0, -x1, 0.0), max(y0, -y1, 0.0))


def available_extent(iface, magnet, stub_um=0.0, ring_gap_um=RING_COIL_GAP_UM, sides=None, ring_fixed=False):
    """Largest outer half width of the winding (contract 27.9 item 3) and its sources: the ``targets.area`` box; the
    Active side -- the nearest Active keep-out and the Active box when it does not cover the coil centre (the coil
    must not grow into Active), and the nearest leg connection point (the winding stays short of it; its stub and the
    leg may run under it); with ``ring_fixed`` the TOP ground ring's inner edge less the ring-to-coil gap.  Without
    ``ring_fixed`` the ring is not a limit: the layout generator fits the ring around the coil (ringfit, gap ``ring_gap_um``).
    Returns (extent or None, [sources])."""
    caps = []
    area = (magnet.get('targets') or {}).get('area')
    if area:
        (x0, y0), (x1, y1) = area
        caps.append(dict(source='targets.area', extent_um=min(-x0, -y0, x1, y1)))
    ring = ((iface.get('top_assembly') or {}).get('gnd_ring') or {}).get('inner')
    if ring and ring_fixed:
        (x0, y0), (x1, y1) = _local_box(iface, magnet, ring)
        caps.append(dict(source='gnd_ring.inner - %.1f' % ring_gap_um,
                         extent_um=min(-x0, -y0, x1, y1) - ring_gap_um))
    active = iface.get('active') or {}
    if active.get('bbox'):
        d = _chebyshev(_local_box(iface, magnet, active['bbox']))
        if d > 0:
            caps.append(dict(source='active.bbox', extent_um=d - POINT_MARGIN_UM))
    near_k = None
    for item in active.get('keepouts') or []:
        try:
            d = _chebyshev(_local_box(iface, magnet, item['bbox']))
        except (KeyError, TypeError, ValueError, IndexError):
            continue
        if d > 0:
            near_k = d if near_k is None else min(near_k, d)
    if near_k is not None:
        caps.append(dict(source='nearest active keep-out', extent_um=near_k - POINT_MARGIN_UM))
    structure = reg.magnet_structure(magnet)
    leg_pins = {reg.port_table(structure)[s]['pin'] for s in reg.CLASSES[reg.structure_class(structure)]['required']}
    near = None
    for point in active.get('connection_points') or []:
        if point.get('magnet') != magnet['name'] or reg.resolve_leg(structure, point.get('leg')) not in leg_pins:
            continue
        x, y = _local(iface, magnet, point['at'])
        # the winding must stay short of the pin (its stub and the leg may run under / past it)
        cap = max(abs(x), abs(y)) - float(point.get('pin_length_um', 1.0)) / 2 - POINT_MARGIN_UM
        near = cap if near is None else min(near, cap)
    if near is not None:
        caps.append(dict(source='nearest leg connection point', extent_um=near))
    if not caps:
        return None, caps
    return round(min(c['extent_um'] for c in caps), 3), caps


SIDE_OF = {'down': 'bottom', 'up': 'top', 'left': 'left', 'right': 'right'}
WIDTH_PARAM = {'inductor': 'width', 'primary': 'primary_width', 'secondary': 'secondary_width'}
PITCH_STEP_UM = 2.0
PITCH_SPAN_UM = 60.0            # search width above the current pitch when the layout gives no upper bound


def pitch_params(structure, design, technology, windings):
    """{winding: {param, slope, intercept, width_param}}: the terminal field of ``structure`` that sets each winding's
    leg gap (gap = span - winding width = intercept + slope x param, measured with two generations per field; the
    steepest field per winding)."""
    import flux_api
    cls = reg.structure_class(structure)
    params = dict(design['parameters'])

    def spans(q):
        d = dict(design, parameters=dict(q, pgs_enabled=False, ring_enabled=False))
        r = flux_api.generate(d, technology, include_geometry=False)
        if not r.get('ok'):
            return None
        return reg.winding_spans(cls, reg._terminal_frame(cls, structure, r['pins']))
    s0 = spans(params)
    if not s0:
        return {}
    fields = reg._param_fields(structure)
    best = {}
    for name in reg.pitch_fields(structure, params):
        base = float(params.get(name, fields[name].get('default')))
        s1 = None
        # forward step, else backward (a gap at the geometry's own maximum only draws smaller)
        for step in (PITCH_STEP_UM, -PITCH_STEP_UM):
            if float(fields[name]['min']) <= base + step <= float(fields[name]['max']):
                s1 = spans(dict(params, **{name: round(base + step, 3)}))
                if s1:
                    break
        if not s1:
            continue
        for w in windings:
            if w in s0 and w in s1:
                slope = (s1[w] - s0[w]) / step
                width = float(params.get(WIDTH_PARAM.get(w), 0.0) or 0.0)
                if abs(slope) > 1e-3 and abs(slope) > abs((best.get(w) or {}).get('slope', 0.0)):
                    # leg gap = span - winding width (the leg is drawn at the winding width)
                    best[w] = dict(param=name, slope=round(slope, 6), intercept=round(s0[w] - width - slope * base, 6),
                                   width_param=WIDTH_PARAM.get(w))
    return best


def leg_spec(limits_row, pitch_span=PITCH_SPAN_UM):
    """(legs, leg_vars) of the fmp spec from the layout generator's leg limits of one magnet."""
    legs = {}
    for std, row in limits_row['legs'].items():
        legs[std] = dict(length0_um=float(row['length_um']), across_um=float(row['across_um']),
                         width_um=float(row['width_um']), side=SIDE_OF.get(row.get('direction'), row.get('direction')),
                         winding=row.get('winding'))
    pitch = {}
    for w, row in limits_row['windings'].items():
        # the variable is the leg gap (inner edges: what the Active blocks between the legs need); the pitch the leg
        # model sees is the gap plus the candidate's winding width
        width = float(row.get('width_um') or 0.0)
        g0 = float(row.get('gap_um', float(row['pitch_um']) - width))
        lo, hi = row.get('gap_range') or [None if v is None else float(v) - width for v in row['range']]
        lo = float(lo) if lo is not None else g0
        hi = float(hi) if hi is not None else g0 + pitch_span
        pitch[w] = dict(range=[lo, max(lo, hi)], value0=g0, centre_um=float(row['centre_um']),
                        ports=list(row['ports']), width0_um=width)
    return legs, dict(shift=list(limits_row['shift']['range']), pitch=pitch)


def _turn_options(structure, signature, turns, params):
    keys = ['turns'] if reg.structure_class(structure) == 'inductor' else ['primary_turns', 'secondary_turns']
    ok = []
    for t in turns:
        tv = dict(zip(keys, t if isinstance(t, list) else [t]))
        q = dict(params, **tv)
        defaults = reg._models()[structure]['defaults']
        layouts = reg.match_layout(signature, structure) if signature is not None else \
            [(l, 'R0') for l in reg.STRUCTURE_DATA[structure]['port_layouts']]
        if any(all(reg._predicate(dict(q, **l['set']), pred, defaults) for pred in l['when']) for l, _ in layouts):
            ok.append(t)
    return ok


MODEL_LAYER_ROLES = ('body', 'secondary', 'crossing')   # metals that set a winding's L / Q / k
MISMATCH_PENALTY = 5.0                                    # score (Q-like units) of a candidate off its model's layers


def _effective_layers(design, technology):
    """The metals a design is drawn on (its own layers completed by the library defaults)."""
    import flux_api
    r = flux_api.generate(design, technology, include_geometry=False)
    return dict(((r.get('design') or {}).get('layers')) or design.get('layers') or {})


def model_mismatch(structure, layers, manifest_layers):
    """{role: [switched, model]} of the winding metals where the switched design differs from the layers the quick
    model was fitted on, or None."""
    if not manifest_layers:
        return None
    diff = {r: [layers.get(r), manifest_layers.get(r)] for r in MODEL_LAYER_ROLES
            if r in manifest_layers and layers.get(r) != manifest_layers.get(r)}
    return diff or None


def measured_switch(magnet, structure, technology, api, f0, leg_limits):
    """Try measured geometries when the usual footprint switch cannot reach the model's stack."""
    if not hasattr(api, 'body_samples') or not hasattr(api, 'matching_body_sample'):
        return None
    data = reg.STRUCTURE_DATA[structure]
    allowed = set(data['variables']) | {'terminal_gap', 'primary_terminal_gap', 'secondary_terminal_gap',
                                        'leg_pair_gap', 'pgs_extent'}
    allowed -= set(reg.STYLE_FIELDS)
    leg_targets = {'shift_um': leg_limits['shift']['range'][0]} if leg_limits else None
    for sample in api.body_samples(structure):
        override = {key: value for key, value in sample['params'].items() if key in allowed and value is not None}
        trial = reg.switch(magnet, structure, technology=technology, mode='exact', memory=False,
                           overrides=override, leg_targets=leg_targets)
        if not trial['ok']:
            continue
        design = reg.magnet_design(trial['magnet'])
        actual = api.matching_body_sample(structure, design['parameters'], [f0], layers=design['layers'])
        if actual and actual['id'] == sample['id']:
            return trial
    return None


def build_spec(iface, magnet_name, technology, structures=None, prior=None, bias=None, tolerance=0.10,
               ring_gap_um=RING_COIL_GAP_UM, top_k=5, seed=0, limits=None, legs=None, require_k=None,
               q_floor=None, estimate=False, compact=False):
    """(fmp tune spec, context) for one magnet: targets, legs, the candidate structures (each with the leg fields
    and layers the switch fits for it, its stub and area cap, the winding sense of its port layout and the turn
    combinations whose port layout keeps the Active legs), shields and prior weights.

    A structure the switch can only draw on other winding metals than its quick model was fitted on (e.g. when centre
    TAPs force a lower layer set) is not searched unless ``structures`` names it
    (or it is the current one); then it is searched with ``model_mismatch`` recorded and a score penalty.
    ``require_k``: k must meet its target for ``target_met`` (else L alone; k is a soft term).  ``q_floor`` and the
    structures ``structures`` names (``explicit_structures``: searched even without a calibrated quick model of the
    drawn layout) go to the fmp spec, which applies them."""
    _, B, api = _fmp()
    magnet = _magnet(iface, magnet_name)
    current = reg.magnet_structure(magnet)
    cls, targets = targets_of(iface, magnet)
    if not targets.get('f0'):
        raise ValueError('No f0: give targets.f0 or passive.em_spec.f0_hz.')
    design = reg.magnet_design(magnet)
    old = reg._old_signature(cls, current, design, technology)
    signature, old_ext = old[0], old[1]
    manifest = api.manifest()['structures']
    wide = bool(estimate) and cls == 'transformer'
    if wide:
        try:
            from modelpack.quick import estimate as wider
        except ImportError:
            raise ValueError('This model fitter has no estimates (modelpack.quick.estimate); update it.')
    explicit = set(structures or ())
    names = list(structures or [s for s in reg.structures(cls) if s in manifest])
    weights = dict(prior or {})
    context = dict(magnet=magnet['name'], current=current, signature=signature, extent_um=old_ext, structures={})
    cands = {}
    pgs = dict(magnet.get('pgs') or reg.split_params(current, design['parameters'])[1] or {})
    if not pgs:
        p = design['parameters']
        pgs = dict(enabled=p.get('pgs_enabled'), extent=p.get('pgs_extent'), width=p.get('pgs_width'),
                   spacing=p.get('pgs_spacing'))
    ring = dict(magnet.get('ring') or {})
    for s in names:
        row = dict(structure=s)
        context['structures'][s] = row
        if s not in manifest:
            row.update(status='no_model')
            continue
        if s == current:
            d = design
            row['switch'] = 'current'
        else:
            sw = reg.switch(magnet, s, technology=technology, mode='footprint', memory=False)
            if (not sw.get('ok') or model_mismatch(s, reg.magnet_design(sw['magnet'])['layers'],
                                                        manifest[s].get('layers'))):
                sw = measured_switch(magnet, s, technology, api, targets['f0'], legs) or sw
            if not sw.get('ok'):
                row.update(status='refused', codes=[e.get('code') for e in sw.get('errors') or []])
                continue
            d = sw['magnet']['design']
            row['switch'] = dict(layout=sw.get('layout'), move=sw.get('move'))
        fields = reg._param_fields(s)
        leg_min = float(fields['leg_length']['min']) if 'leg_length' in fields else None
        stub_design = copy.deepcopy(d)
        # The main-terminal reference exists even when the current TAP
        # landing is invalid. Candidate generation still enforces the TAP.
        for flag in ('center_tap', 'primary_center_tap', 'secondary_center_tap'):
            if flag in stub_design['parameters']:
                stub_design['parameters'][flag] = False
        if leg_min is not None:
            stub_design['parameters']['leg_length'] = leg_min
        stub, sides = stub_and_side(stub_design, technology, cls, s)
        if stub is None:
            row.update(status='not_generated')
            continue
        variables = set(reg.STRUCTURE_DATA[s]['variables']) | {'inner_diameter', 'coupling_gap'}
        fixed = {k: v for k, v in d['parameters'].items()
                 if k not in variables and not k.startswith('pgs_') and not k.startswith('ring_')
                 and k not in ('ground_route_width',)}
        # drawing-style fields the quick models do not search stay as the switched design has them: the feasibility
        # check must draw the coil the switch will draw
        fixed.update({k: v for k, v in d['parameters'].items() if k in reg.STYLE_FIELDS and v is not None})
        if leg_min is not None:
            fixed['leg_length'] = leg_min
        fixed.pop('tap_lead_end', None)
        if wide:
            for name in OWN_WINDING_FIELDS:
                fixed.pop(name, None)
        if legs:
            # Active moves with the coil: only the targets' area box caps the winding
            area = (magnet.get('targets') or {}).get('area')
            caps = [dict(source='targets.area', extent_um=min(-area[0][0], -area[0][1], area[1][0], area[1][1]))] \
                if area else []
            cap = caps[0]['extent_um'] if caps else None
        else:
            cap, caps = available_extent(iface, magnet, stub, ring_gap_um, sides)
        turns = _turn_options(s, signature, wider.turns() if wide else manifest[s]['turns'], d['parameters'])
        if not turns:
            row.update(status='no_turns_for_layout')
            continue
        drawn = _effective_layers(d, technology)
        mismatch = model_mismatch(s, drawn, manifest[s].get('layers'))
        if mismatch:
            row['model_mismatch'] = mismatch
            if s != current and s not in explicit:
                row.update(status='model_layers_mismatch', layers=d.get('layers'))
                continue
        w = float(weights.get(s, CURRENT_WEIGHT if s == current else OTHER_WEIGHT))
        cands[s] = dict(weight=w, fixed=fixed, stub_um=round(stub, 4), turns=turns, max_extent_um=cap, layers=drawn)
        if cls == 'transformer':
            # the winding sense of the port layout the switch drew (mirrored windings: k < 0 at P1 / S1)
            layout = reg.layout_of(s, d['parameters'])
            cands[s]['sense'] = (layout or {}).get('sense') or 'same'
            row['sense'] = cands[s]['sense']
        if mismatch:
            cands[s].update(model_mismatch=mismatch, mismatch_penalty=MISMATCH_PENALTY)
        if legs:
            cands[s]['pitch_params'] = pitch_params(s, stub_design, technology, list(legs['windings']))
            row['pitch_params'] = cands[s]['pitch_params']
        if limits:
            # the caller's parameter limits (e.g. the layout generator's registry ranges), by parameter name
            cands[s]['ranges'] = {k: list(v) for k, v in limits.items()}
        row.update(status='candidate', weight=w, stub_um=round(stub, 4), turns=turns, max_extent_um=cap, caps=caps,
                   layers=d.get('layers'), fixed=fixed)
    if not cands:
        raise ValueError('No candidate structure of class %s can keep the Active legs.' % cls)
    leg_vars = None
    if legs:
        leg_rows, leg_vars = leg_spec(legs)
    else:
        leg_rows = leg_terminals(iface, magnet, technology)
    coverage = None
    if pgs.get('enabled') and old_ext:
        import geometry
        # relative to the outermost turn, as the fitter's size model (body_extent may also cover leads below the turns)
        turns = float(((old[2] or {}).get('metrics') or {}).get('winding_extent') or old_ext)
        extent = pgs.get('extent') or geometry.auto_extent('pgs_extent', turns)        # blank: follows the coil
        coverage = float(extent) / turns
    spec = dict(schema='fmp.quick.tune.spec.v1', **{'class': cls}, targets=targets, tolerance=tolerance,
                require_k=(cls == 'transformer' if require_k is None else bool(require_k)),
                legs=leg_rows, candidates=cands, top_k=top_k, seed=seed,
                shield=dict(pgs=dict(enabled=bool(pgs.get('enabled')), width=pgs.get('width', 1.0),
                                     spacing=pgs.get('spacing', 3.0), coverage=coverage or 1.0),
                            ring=dict(enabled=bool(ring.get('enabled')))),
                current=dict(structure=current, params=dict(design['parameters'])),
                bias=bias if bias is not None else B.prior())
    if leg_vars:
        spec['leg_vars'] = leg_vars
    if q_floor is not None:
        spec['q_floor'] = float(q_floor)
    if wide:
        spec['estimate'] = True
    if compact:
        spec['size_weight'] = COMPACT_WEIGHT if compact is True else float(compact)
    if explicit:
        spec['explicit_structures'] = sorted(explicit)
    context['layers'] = {s: context['structures'][s].get('layers') for s in cands}
    return spec, context


def turns_extent(result):
    """Outer half width of the turns alone in a flux_api.generate result (metrics.body_extent may also cover leads that
    cross below them), None when nothing was drawn."""
    from geometry import outer_turn_extent
    if not result.get('geometry'):
        return None
    metrics, p = result.get('metrics') or {}, (result.get('design') or {}).get('parameters') or {}
    drawn = outer_turn_extent(result['geometry'])
    if metrics.get('symmetry_tag') == 'mirror' and metrics.get('ring_centerline_radii') and p.get('primary_width'):
        # mirrored windings (equal widths): their turns carry no tag in the drawing
        return min(drawn, metrics['ring_centerline_radii'][0] + float(p['primary_width']) / 2)
    return drawn


def feasibility(technology, context):
    """fmp feasibility callback: flux_api.generate of the exact parameters with the structure's switched layers."""
    import flux_api

    def check(structure, params):
        design = dict(model=structure, parameters=dict(params, rule_policy='warn'))
        layers = context['layers'].get(structure)
        if layers:
            design['layers'] = layers
        r = flux_api.generate(design, technology)
        codes = sorted({e.get('code') for e in r.get('errors') or []} |
                       {w.get('code') for w in r.get('warnings') or [] if w.get('code') in ('metal_spacing', 'tap_spacing', 'coupling_spacing', 'turn_spacing')})
        return dict(ok=bool(r.get('ok')) and not codes, codes=codes, extent=(r.get('metrics') or {}).get('body_extent'),
                    winding_extent=turns_extent(r), tap_ratios=r.get('tap_ratios', {}))
    return check


def switch_overrides(candidate):
    """Parameters the exact switch writes: the tuned variables (turns, diameters, widths, gaps)."""
    s = candidate['structure']
    names = set(reg.STRUCTURE_DATA[s]['variables']) | {'inner_diameter', 'coupling_gap'}
    if candidate.get('estimate'):
        names.update(OWN_WINDING_FIELDS)
    if (candidate.get('coil_body') or {}).get('sample'):
        names.add('pgs_extent')
        if candidate.get('legs_geometry'):
            names.update(('terminal_gap', 'leg_pair_gap'))
    return {k: v for k, v in candidate['params'].items() if k in names and k not in reg.STYLE_FIELDS}


def leg_targets_of(candidate, mapped=None):
    """Leg targets of a candidate: the shift and, for the windings whose pitch a terminal field sets (``mapped``,
    the candidate structure's ``pitch_params``), the pitch; another winding's pitch follows from the coil."""
    g = candidate.get('legs_geometry')
    if not g:
        return None
    pitch = {w: v for w, v in g['pitch_um'].items() if mapped is None or w in mapped}
    return dict(shift_um=g['shift_um'], pitch_um=pitch, length_um=dict(g['length_um']))


def confirm(iface, magnet_name, candidate, technology, max_extent=None, mapped=None):
    """The real switch (``mode='exact'``) of a candidate in the interface: generation with the Active-fitted leg
    fields, TAP leads located (27.9 item 2), area cap (item 3), interface assembly and TAP requests."""
    magnet = _magnet(iface, magnet_name)
    overrides = switch_overrides(candidate)
    lt = leg_targets_of(candidate, mapped)
    sw = reg.switch(magnet, candidate['structure'], technology=technology, mode='exact', iface=iface, memory=True,
                    overrides=overrides, max_extent=max_extent,
                    leg_targets={k: v for k, v in (lt or {}).items() if k in ('shift_um', 'pitch_um')} or None)
    sample_id = (candidate.get('coil_body') or {}).get('sample')
    if sample_id and sw['ok']:
        _, _, api = _fmp()
        design = reg.magnet_design(sw['magnet'])
        structure = candidate['structure']
        _, targets = targets_of(iface, magnet)
        sample = api.matching_body_sample(structure, design['parameters'], [float(targets['f0'])],
                                          layers=design['layers'])
        if not sample or sample['id'] != sample_id:
            sw['ok'] = False
            sw['errors'].append(dict(code='measured_body_changed', message=
                                     'The exact switch changed the geometry or metals of measured body %s.' % sample_id))
    spec = {magnet['name']: dict(structure=candidate['structure'], mode='exact', overrides=overrides)}
    if lt:
        spec[magnet['name']]['legs'] = lt
    if max_extent is not None:
        spec[magnet['name']]['max_extent'] = max_extent
    keep = ('ok', 'errors', 'warnings', 'attempts', 'layout', 'move', 'orientation', 'new_extent', 'size', 'terminal_match',
            'interface_ok', 'active_requests', 'tap_leads', 'pgs_refit', 'legs')
    return dict(switch={k: sw.get(k) for k in keep}, magnet=sw.get('magnet'), switch_spec=spec)


def tune(iface, magnet_name, technology, structures=None, prior=None, bias=None, tolerance=0.10, top_k=5, seed=0,
         confirm_k=3, ring_gap_um=RING_COIL_GAP_UM, search=None, limits=None, legs=None, require_k=None,
         q_floor=None, estimate=False, compact=False):
    """Tune one magnet; see the module doc.  ``search``: extra fmp tune spec keys (n_screen, n_seeds, ...);
    ``limits``: {parameter: [lo, hi]} every candidate must also respect (the layout generator's ranges);
    ``require_k``: k counts for target_met (contract 27.10; default: required for transformers)."""
    out = dict(schema=TUNE_SCHEMA, ok=False, errors=[], warnings=[])
    try:
        T, B, api = _fmp()
        out['fmp'] = dict(FMP_FOUND)
    except Exception as exc:
        out['status'] = 'fmp_unavailable'
        out['errors'].append(dict(code='fmp_unavailable', message='the quick models of the model fitter are not importable '
                                  '(set FLUX_FMP_ROOT / FMP_ROOT to its checkout, place it beside the Flux folder, or put fmp-app on PATH): %s' % exc))
        return out
    try:
        spec, context = build_spec(iface, magnet_name, technology, structures, prior, bias, tolerance, ring_gap_um,
                                   top_k, seed, limits, legs, require_k, q_floor, estimate, compact)
    except ValueError as exc:
        out['errors'].append(dict(code='tune_input', message=str(exc)))
        return out
    spec.update(search or {})
    result = T.tune(spec, feasibility(technology, context))
    for s, reason in (result.get('excluded') or {}).items():
        # left out by fmp: no calibrated quick model of the layout the switch draws (named structures stay in)
        context['structures'].setdefault(s, dict(structure=s)).update(status='uncalibrated_model', reason=reason)
    confirmed = []
    rows = list(result['candidates'][:confirm_k])
    for s, c in result['best_per_structure'].items():
        if not any(r is c or (r['structure'] == s and r['variables'] == c['variables']) for r in rows):
            rows.append(c)
    for c in rows:
        cap = spec['candidates'][c['structure']].get('max_extent_um')
        row = confirm(iface, magnet_name, c, technology, cap,
                      mapped=list((spec['candidates'][c['structure']].get('pitch_params') or {})))
        row.update(structure=c['structure'], variables=c['variables'], predicted=c['predicted'], model=c['model'],
                   errors=c['errors'], target_met=c['target_met'], score=c['score'],
                   coil_body=c.get('coil_body'), leg_L_nH=c.get('leg_L_nH'),
                   legs_geometry=c.get('legs_geometry'), model_mismatch=c.get('model_mismatch'))
        if c.get('estimate'):
            row['estimate'] = c['estimate']
        confirmed.append(row)
    out.update(ok=True, status=result['status'], spec={k: v for k, v in spec.items() if k != 'bias'},
               bias=spec['bias'] if isinstance(spec['bias'], dict) and 'cases' not in spec['bias'] else
               {k: v for k, v in spec['bias'].items() if k != 'cases'},
               context=context, result=result, confirmed=confirmed)
    best = next((r for r in confirmed if r['switch']['ok']), None)
    out['selected'] = best
    if best is not None and best.get('model_mismatch'):
        out['warnings'].append(dict(code='model_layers_mismatch', message='%s is drawn on %s, its quick model was '
                                    'fitted on the second value per role: the prediction is less reliable.'
                                    % (best['structure'], best['model_mismatch'])))
    if best is not None and best.get('estimate'):
        out['warnings'].append(dict(code='estimate_only', message='%s: %s. Run EMX before using it.'
                                    % (best['structure'], best['estimate'])))
    if best is None:
        out['warnings'].append(dict(code='no_confirmed_candidate', message='No tuned candidate passed the exact switch.'))
    return out
