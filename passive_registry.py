"""Passive class registry (hierarchy contract section 27, draft): inductor / transformer classes over Flux structures.

Every Flux structure is registered in one of two classes.  A class fixes the standard ports (inductor: P, N, [CT];
transformer: P1, P2, S1, S2, [PCT], [SCT]) and the target names; a structure maps the standard ports to its own Flux
pin IDs, declares its parameter space, port layouts (which side and in which order its legs leave), a size model,
switch candidates, a model-pack id and a symbol-shape id.  Everything structure-specific is data in STRUCTURE_DATA;
the algorithms (class lookup, port mapping, layout matching, size fitting, switching) never branch on a structure name.

The registry is derived from ``flux_api.catalog()`` (parameters, pin roles) and completed with STRUCTURE_DATA.

    import passive_registry as reg
    reg.registry()                                 # JSON-able registry
    reg.structures('inductor')                     # ['differential_inductor', 'octagonal_inductor']
    reg.port_pin('octagonal_inductor', 'P')        # 'L1'
    reg.space('transformer')                       # optimizer space: structure categorical + conditional subspaces
    reg.switch(magnet, 'stacked_transformer', technology=tech)   # same ports, targets, constraints; new geometry
"""
import copy
import math

REGISTRY_SCHEMA = 'flux.passive.registry.v1'
SPACE_SCHEMA = 'flux.passive.space.v1'
SWITCH_SCHEMA = 'flux.passive.switch.v1'

# ------------------------------------------------------------------------------------------------ classes
CLASSES = {
    'inductor': dict(
        ports=['P', 'N', 'CT'], required=['P', 'N'], optional=['CT'],
        roles={'P': ('inductor', 'positive'), 'N': ('inductor', 'negative'), 'CT': ('inductor', 'center_tap')},
        windings={'inductor': ['P', 'N', 'CT']},
        targets=['L', 'f0', 'Q_min', 'srf_min', 'area'],
        # design_l_nh role keys (contract section 21) per class
        design_l_roles=['inductor'],
        description='two main ports P / N, optional centre tap CT'),
    'transformer': dict(
        ports=['P1', 'P2', 'S1', 'S2', 'PCT', 'SCT'], required=['P1', 'P2', 'S1', 'S2'], optional=['PCT', 'SCT'],
        roles={'P1': ('primary', 'positive'), 'P2': ('primary', 'negative'), 'PCT': ('primary', 'center_tap'),
               'S1': ('secondary', 'positive'), 'S2': ('secondary', 'negative'), 'SCT': ('secondary', 'center_tap')},
        windings={'primary': ['P1', 'P2', 'PCT'], 'secondary': ['S1', 'S2', 'SCT']},
        targets=['L1', 'L2', 'k', 'min_body_k', 'f0', 'Q_min', 'srf_min', 'area'],
        design_l_roles=['primary', 'secondary'],
        description='four main ports P1 / P2 (primary) and S1 / S2 (secondary), optional PCT / SCT; P1 and S1 carry the dot'),
}
# Optional ground port of both classes: GND is on while the PGS or the ring is drawn; its pins are the
# Flux ground pins (GND_PGS on the PGS metal at the coil centre, GND_RING on the ring's top edge on the axis).  Kept
# out of ``ports`` / port_table: those are the signal ports a leg, a port_map entry or a TAP landing names.
GROUND_PORT = 'GND'
GROUND = {'GND': dict(pins=['GND_PGS', 'GND_RING'], optional=True, winding_role='ground', terminal='ground',
                      switch_any=['pgs_enabled', 'ring_enabled'],
                      enabled_when={'any': [{'param': 'pgs_enabled', 'eq': True}, {'param': 'ring_enabled', 'eq': True}]},
                      pin_switch={'GND_PGS': 'pgs_enabled', 'GND_RING': 'ring_enabled'},
                      sides={'GND_PGS': ['center', 0], 'GND_RING': ['top', 0]},
                      description='optional ground: on when pgs_enabled or ring_enabled; GND_PGS / GND_RING are '
                                  'separate conductors joined in the parent (or by pgs_connect_ring)')}
for _cls in CLASSES.values():
    _cls['ground'] = ['GND']
# Targets (contract section 27.3): name -> unit / meaning.  Only data: Flux never derives geometry from them here.
TARGETS = {
    'L': ('nH', 'differential inductance P-N at f0 (open CT), coil + legs'),
    'L1': ('nH', 'primary inductance P1-P2 at f0, coil + legs'),
    'L2': ('nH', 'secondary inductance S1-S2 at f0, coil + legs'),
    'k': ('1', 'coupling coefficient at f0 (sign by the P1 / S1 dot convention)'),
    'min_body_k': ('1', 'minimum coupling magnitude of the coil body before adding legs'),
    'f0': ('Hz', 'design frequency (centre code)'),
    'Q_min': ('1', 'lower bound on Q at f0 (per winding for a transformer)'),
    'srf_min': ('Hz', 'lower bound on the self-resonance'),
    'area': ('um', 'area box [[x0, y0], [x1, y1]] the coil (without legs) must fit in, magnet frame'),
}
# Shared interfaces of both classes: magnet-level pgs / ring dicts <-> Flux shielding parameters.
SHARED = {
    'pgs': {'enabled': 'pgs_enabled', 'extent': 'pgs_extent', 'width': 'pgs_width', 'spine_width': 'pgs_spine_width',
            'spacing': 'pgs_spacing', 'shape': 'pgs_shape', 'connect_ring': 'pgs_connect_ring'},
    'ring': {'enabled': 'ring_enabled', 'extent': 'ring_extent', 'width': 'ring_width', 'shape': 'ring_shape',
             'ground_route_width': 'ground_route_width'},
}
SHARED_LAYER_ROLES = ('pgs', 'ring', 'ground_route')
# Example stack (the synthetic generic_a names, top first): layer sets below name metals by their position from the top (-1 = top metal).
DEFAULT_STACK = ['M1', 'M2', 'M3', 'M4', 'M5', 'M6', 'M7', 'M8', 'M9', 'AP']
MOVES = ('R0', 'MY', 'MX', 'R180')          # orientation corrections tried when matching a port layout

# ------------------------------------------------------------------------------------------------ structure data
# port layouts: ``ports`` {std port: [side, along]} (side bottom/top/left/right of the coil, along = order along
# that side, left -> right / bottom -> top), ``when`` predicates on the parameters, ``set`` parameters that select it.
# Optional: ``sense`` (transformers) whether the two windings run the same way from terminal 1 ('same') or mirrored
# ('opposite'); a switch keeps it, so the coupling keeps its sign at the fixed Active terminals.  ``fit`` {field:
# measure} the leg fields a switch fits so the terminals stay where Active planned them (default: terminal_gap):
# measure ['span', winding] = centre distance of the winding's two legs, ['pair_gap', w1, w2] = least centre distance
# between a leg of w1 and one of w2.  ``drop`` fields not carried into this layout.  ``avoid`` warning codes a
# switch candidate should not keep (a later clean candidate wins, else the first), ``extra_candidates`` appended
# to the structure's switch candidates for this layout.
# Taps are not part of a layout: their landing depends on tap_lead and is reported per switch.
# Optional ``pitch_fields`` (structure entry): fields besides ``leg_fields`` some layouts set leg spacings through.
_INDUCTOR_ALIASES = {}
# Switch candidates are tried in order (first that draws within the footprint wins): the mapped geometry, then
# narrower spacing / width so the inner diameter can grow inside the same footprint (crossover / terminal room).
_INDUCTOR_CANDIDATES = [{}, {'spacing': ['scale', 'spacing', 0.6]},
                        {'width': ['scale', 'width', 0.8], 'spacing': ['scale', 'spacing', 0.6]},
                        {'width': ['scale', 'width', 0.6], 'spacing': ['scale', 'spacing', 0.6]}]

# Structure packs add their entries with register_structure_data (passive classes work with any subset).
STRUCTURE_DATA = {
    'differential_inductor': dict(
        symbol_shape='inductor_symmetric',
        model_pack=dict(id=None, status='fmp_unavailable', covers=''),     # the model fitter is not part of this edition
        aliases=_INDUCTOR_ALIASES,
        variables={'turns': 'integer', 'inner_diameter': 'continuous', 'width': 'grid', 'spacing': 'grid'},
        leg_fields=['terminal_gap', 'leg_length'],
        size=dict(kind='spiral', turns='turns', width='width', spacing='spacing'),
        port_layouts=[dict(id='same_side', ports={'P': ['bottom', -1], 'N': ['bottom', 1]}, when=[], set={})],
        layer_sets=[{'body': -2, 'crossing': -3, 'tap': -4}],
        switch_candidates=_INDUCTOR_CANDIDATES),
}
# Parameters never carried across a switch (they belong to the drawing style of one structure); structure packs add
# the style fields of their structures.
STYLE_FIELDS = ('leg_quantization',)


# ------------------------------------------------------------------------------------------------ catalog link
_CATALOG_CACHE = {}


def _catalog():
    """Catalog body (without the version section: no git call per lookup), built once per set of registered
    models.  Port / class lookups call this hundreds of times per em_dep hash and the body is static apart from
    backend.register_model().  Read-only: callers copy what they return."""
    import backend
    import flux_api
    key = tuple(m['id'] for m in backend.MODEL_DEFINITIONS + backend.EXTRA_MODELS)
    body = _CATALOG_CACHE.get(key)
    if body is None:
        _CATALOG_CACHE.clear()
        body = _CATALOG_CACHE[key] = flux_api._catalog_body()
    return body


def _catalog_entry(structure, catalog=None):
    for entry in (catalog or _catalog())['structures']:
        if entry['id'] == structure:
            return entry
    raise KeyError('Unknown structure %r.' % structure)


def _models():
    import flux_api
    return flux_api._models()


def class_of_pins(ports):
    """Class from a catalog port list (winding roles): any secondary winding -> transformer."""
    roles = {p.get('winding_role') for p in ports}
    return 'transformer' if 'secondary' in roles else 'inductor' if 'inductor' in roles else None


def _pin_map(cls, ports):
    """{std port: catalog pin entry} by (winding_role, terminal)."""
    by_role = {(p.get('winding_role'), p.get('terminal')): p for p in ports}
    out = {}
    for std, role in CLASSES[cls]['roles'].items():
        pin = by_role.get(role)
        if pin is None:
            raise ValueError('Structure has no pin for %s.' % std)
        out[std] = pin
    return out


def structures(cls=None):
    """Registered structure ids (of one class)."""
    out = []
    for entry in _catalog()['structures']:
        if entry['id'] not in STRUCTURE_DATA:
            continue
        if cls is None or class_of_pins(entry['combinations'][0]['ports']) == cls:
            out.append(entry['id'])
    return sorted(out)


def structure_class(structure):
    return class_of_pins(_catalog_entry(structure)['combinations'][0]['ports'])


def _ports(structure, catalog=None):
    entry = _catalog_entry(structure, catalog)
    cls = class_of_pins(entry['combinations'][0]['ports'])
    return cls, _pin_map(cls, entry['combinations'][0]['ports'])


def port_pin(structure, std):
    """Flux pin ID of a standard port."""
    return _ports(structure)[1][std]['name']


def pin_port(structure, pin):
    """Standard port of a Flux pin ID (None for ground pins)."""
    for std, entry in _ports(structure)[1].items():
        if entry['name'] == pin:
            return std
    return None


def port_table(structure):
    """{std port: {pin, winding_role, terminal, optional, switch}}."""
    cls, pins = _ports(structure)
    out = {}
    for std in CLASSES[cls]['ports']:
        pin = pins[std]
        out[std] = dict(pin=pin['name'], winding_role=pin['winding_role'], terminal=pin['terminal'],
                        optional=std in CLASSES[cls]['optional'], switch=pin.get('switch'))
    return out


def ground_table(structure=None):
    """{'GND': {pins, optional, switch_any, enabled_when, pin_switch, sides, ...}} (the same for every structure)."""
    return copy.deepcopy(GROUND)


def ground_present(params):
    """Whether the GND port exists for these parameters (pgs_enabled or ring_enabled; absent switches = on)."""
    p = params or {}
    return p.get('pgs_enabled', True) is True or p.get('ring_enabled', True) is True


def ground_pins_on(params):
    """Ground pins a design draws: GND_PGS with pgs_enabled, GND_RING with ring_enabled (absent switches = on)."""
    p = params or {}
    return {pin for pin, switch in GROUND[GROUND_PORT]['pin_switch'].items() if p.get(switch, True) is True}


def ground_refs(magnet, iface=None):
    """Ground names (GND, GND_PGS, GND_RING) the magnet's port_map, ports or connection points reference."""
    names = {GROUND_PORT} | set(GROUND[GROUND_PORT]['pins'])
    used = set((magnet.get('port_map') or {}).keys()) | set(magnet.get('ports') or [])
    for point in ((iface or {}).get('active') or {}).get('connection_points') or []:
        if point.get('magnet') == magnet.get('name'):
            used.add(point.get('leg'))
    return used & names


def ground_used(magnet, iface=None):
    """Whether the magnet's port_map, ports or connection points name GND / GND_PGS / GND_RING."""
    names = {GROUND_PORT} | set(GROUND[GROUND_PORT]['pins'])
    used = set((magnet.get('port_map') or {}).keys()) | set(magnet.get('ports') or [])
    for point in ((iface or {}).get('active') or {}).get('connection_points') or []:
        if point.get('magnet') == magnet.get('name'):
            used.add(point.get('leg'))
    return bool(used & names)


def resolve_leg(structure, leg):
    """A connection-point ``leg`` given as a standard port or a Flux pin ID -> the structure's pin ID."""
    table = port_table(structure)
    if leg in table:
        return table[leg]['pin']
    if any(item['pin'] == leg for item in table.values()):
        return leg
    return leg


# ------------------------------------------------------------------------------------------------ parameters
def _param_fields(structure, catalog=None):
    return {f['name']: f for f in _catalog_entry(structure, catalog)['parameters']}


def canonical(structure, name):
    return STRUCTURE_DATA[structure]['aliases'].get(name, name)


def own(structure, canonical_name):
    for k, v in STRUCTURE_DATA[structure]['aliases'].items():
        if v == canonical_name:
            return k
    return canonical_name if canonical_name not in STRUCTURE_DATA[structure]['aliases'] else None


def _variable(field, kind):
    out = dict(name=field['name'], kind=kind, unit=field.get('unit'))
    if kind == 'categorical':
        out['values'] = list(field.get('options') or [])
    else:
        out.update(min=field.get('min'), max=field.get('max'))
        if kind in ('integer', 'grid'):
            out['step'] = field.get('step') if kind == 'grid' else 1
        if kind == 'grid' and out['step'] is None:
            out['step'] = 0.005
    if field.get('applies'):
        out['condition'] = copy.deepcopy(field['applies'])
    return out


def _shared_variables(catalog=None):
    fields = _param_fields('differential_inductor', catalog)
    out = []
    for group, mapping in SHARED.items():
        for key, name in mapping.items():
            field = fields.get(name)
            if field is None:
                continue
            kind = 'bool' if field['type'] == 'bool' else 'categorical' if field['type'] == 'enum' else 'continuous'
            item = _variable(field, kind) if kind != 'bool' else dict(name=name, kind='bool')
            item.update(group=group, key=key)
            out.append(item)
    return out


def _parameter_value(params, name, defaults):
    value = params.get(name, defaults.get(name))
    return value


def _derived(params, name, defaults):
    """A parameter, or a derived quantity: ``smaller_turns`` = min(primary_turns, secondary_turns)."""
    if name == 'smaller_turns':
        try:
            return min(float(_parameter_value(params, 'primary_turns', defaults)),
                       float(_parameter_value(params, 'secondary_turns', defaults)))
        except (TypeError, ValueError):
            return None
    return _parameter_value(params, name, defaults)


def _predicate(params, pred, defaults):
    """One ``when`` predicate: [name, op, other | number] or [name, kind] with kind integer / half / odd / even."""
    if len(pred) == 2:
        name, kind = pred
        value = _derived(params, name, defaults)
        try:
            value = float(value)
        except (TypeError, ValueError):
            return False
        frac = abs(value - round(value))
        if kind in ('odd', 'even'):
            return frac < 1e-9 and int(round(value)) % 2 == (1 if kind == 'odd' else 0)
        return frac < 1e-9 if kind == 'integer' else abs(frac - 0.5) < 1e-9 if kind == 'half' else False
    name, op, other = pred
    a = _parameter_value(params, name, defaults)
    b = _parameter_value(params, other, defaults) if isinstance(other, str) else other
    try:
        a, b = float(a), float(b)
    except (TypeError, ValueError):
        return False
    return {'==': a == b, '<': a < b, '>': a > b, '<=': a <= b, '>=': a >= b, '!=': a != b}[op]


def layout_of(structure, params):
    """The port layout record that applies to ``params``, or None: of those whose ``set`` and ``when`` hold, the
    most specific (most ``set`` entries), the first on a tie."""
    defaults = _models()[structure]['defaults']
    best = None
    for layout in STRUCTURE_DATA[structure]['port_layouts']:
        if all(_parameter_value(params, k, defaults) == v for k, v in layout['set'].items()) and \
                all(_predicate(params, pred, defaults) for pred in layout['when']):
            if best is None or len(layout['set']) > len(best['set']):
                best = layout
    return best


# ------------------------------------------------------------------------------------------------ layouts / moves
def _matrix(name):
    import passive_top
    return passive_top.ORIENTATIONS[name]


def compose(outer, inner):
    """Orientation name of ``outer`` applied after ``inner`` (matrix product outer * inner)."""
    a1, b1, c1, d1 = _matrix(outer)
    a2, b2, c2, d2 = _matrix(inner)
    m = (a1 * a2 + b1 * c2, a1 * b2 + b1 * d2, c1 * a2 + d1 * c2, c1 * b2 + d1 * d2)
    import passive_top
    return next(k for k, v in passive_top.ORIENTATIONS.items() if tuple(v) == m)


SIDE_VECTORS = {'bottom': (0, -1), 'top': (0, 1), 'left': (-1, 0), 'right': (1, 0)}


def _ranked(ports):
    """Port positions along each side replaced by their rank about the side's middle: only the order
    along a side matters, so any numbers (layout orders, pin centres in um, Active orders like +-101) give the same
    signature."""
    by_side = {}
    for port, (side, along) in ports.items():
        by_side.setdefault(side, []).append((float(along), port))
    out = {}
    for side, items in by_side.items():
        items.sort()
        n = len(items)
        for index, (unused, port) in enumerate(items):
            out[port] = [side, index - (n - 1) / 2.0]
    return out


def _points(ports):
    out = {}
    for port, (side, along) in _ranked(ports).items():
        sx, sy = SIDE_VECTORS[side]
        # along runs left -> right on bottom / top, bottom -> top on left / right
        px, py = (along, 0) if sy else (0, along)
        out[port] = (100 * sx + px, 100 * sy + py)
    return out


def signature(ports, move='R0'):
    """{side: tuple(ports ordered along it)} of a layout after the orientation ``move``."""
    a, b, c, d = _matrix(move)
    sides = {}
    for port, (x, y) in _points(ports).items():
        x, y = a * x + b * y, c * x + d * y
        if abs(y) >= abs(x):
            side, along = ('top' if y > 0 else 'bottom'), x
        else:
            side, along = ('right' if x > 0 else 'left'), y
        sides.setdefault(side, []).append((along, port))
    return {side: tuple(p for _a, p in sorted(items)) for side, items in sorted(sides.items())}


def signature_from_pins(cls, pins_by_std):
    """Measured layout signature from generated pins ``{std: pin record}`` (main ports only)."""
    main = CLASSES[cls]['required']
    ports = {}
    for std in main:
        pin = pins_by_std.get(std)
        if pin is None:
            return None
        side = pin.get('access_direction')
        cx, cy = pin['center']
        if side not in SIDE_VECTORS:
            side = 'bottom' if abs(cy) >= abs(cx) and cy < 0 else 'top' if abs(cy) >= abs(cx) else 'left' if cx < 0 else 'right'
        ports[std] = [side, cx if side in ('bottom', 'top') else cy]
    return signature(ports)


def match_layout(target, structure, params=None, sense=None):
    """Layouts of ``structure`` (with the orientation move) whose signature equals ``target``: [(layout, move)].
    ``sense``: the old layout's winding sense; a layout with another one is not offered (a mirror move flips both
    windings and keeps it)."""
    out = []
    for layout in STRUCTURE_DATA[structure]['port_layouts']:
        if sense is not None and layout.get('sense') is not None and layout['sense'] != sense:
            continue
        for move in MOVES:
            if signature(layout['ports'], move) == target:
                out.append((layout, move))
    return out


# ------------------------------------------------------------------------------------------------ size model
def builds(structure, params):
    """Radial build (um) of each winding: {'primary': .., 'secondary': ..} or {'inductor': ..}."""
    size = STRUCTURE_DATA[structure]['size']
    defaults = _models()[structure]['defaults']

    def get(key):
        return float(_parameter_value(params, size[key], defaults))

    def spiral(n, w, s):
        n = int(math.ceil(n - 1e-9))
        return n * w + max(n - 1, 0) * s
    if size['kind'] == 'spiral':
        return {'inductor': spiral(get('turns'), get('width'), get('spacing'))}
    return {'primary': spiral(get('primary_turns'), get('primary_width'), get('spacing')),
            'secondary': spiral(get('secondary_turns'), get('secondary_width'), get('spacing'))}


def extent_estimate(structure, params):
    """Estimated outer half width of the winding body (um) from the size model (generate() measures body_extent)."""
    size = STRUCTURE_DATA[structure]['size']
    defaults = _models()[structure]['defaults']
    d = float(_parameter_value(params, 'inner_diameter', defaults))
    b = builds(structure, params)
    if size['kind'] == 'spiral':
        return d / 2 + b['inductor']
    get = lambda key: float(_parameter_value(params, size[key], defaults))   # noqa: E731
    if size['kind'] == 'interleaved':
        n = int(get('primary_turns')) + int(get('secondary_turns'))
        return d / 2 + int(get('primary_turns')) * get('primary_width') + int(get('secondary_turns')) * get('secondary_width') + \
            (n - 1) * get('coupling_gap')
    if size['kind'] == 'stacked':
        return d / 2 + max(b['primary'], get('offset') + b['secondary'])
    raise ValueError('Unknown size model %r.' % size['kind'])


def mean_diameter(structure, params, extent=None):
    defaults = _models()[structure]['defaults']
    d = float(_parameter_value(params, 'inner_diameter', defaults))
    ext = extent_estimate(structure, params) if extent is None else extent
    return d / 2 + ext


# ------------------------------------------------------------------------------------------------ registry export
def _describe_candidate(candidate):
    out = {}
    for k, v in candidate.items():
        out[k] = ('%s x build(%s)' % (v[2], v[1])) if isinstance(v, list) and v and v[0] == 'build' else \
            ('%s x %s' % (v[2], v[1])) if isinstance(v, list) and v and v[0] == 'scale' else v
    return out


def registry():
    """The JSON-able registry: classes, shared interfaces, targets and one entry per registered structure."""
    catalog = _catalog()
    out = dict(schema=REGISTRY_SCHEMA, classes=copy.deepcopy(CLASSES),
               targets={k: dict(unit=u, meaning=m) for k, (u, m) in TARGETS.items()},
               shared={k: dict(v) for k, v in SHARED.items()}, shared_layer_roles=list(SHARED_LAYER_ROLES),
               layer_index='layer sets name metals by position from the top of the stack (-1 = top metal)',
               structures=[])
    for entry in catalog['structures']:
        data = STRUCTURE_DATA.get(entry['id'])
        if data is None:
            continue
        cls = class_of_pins(entry['combinations'][0]['ports'])
        fields = {f['name']: f for f in entry['parameters']}
        out['structures'].append(dict(
            id=entry['id'], title=entry['title'], **{'class': cls},
            ports=port_table(entry['id']), ground_ports=ground_table(entry['id']),
            parameters=[_variable(fields[name], kind) for name, kind in data['variables'].items() if name in fields],
            leg_fields=list(data['leg_fields']),
            aliases=dict(data['aliases']),
            port_layouts=[dict(copy.deepcopy(l), ground=copy.deepcopy(GROUND[GROUND_PORT]['sides']))
                          for l in data['port_layouts']],
            size_model=copy.deepcopy(data['size']),
            layer_sets=copy.deepcopy(data['layer_sets']),
            switch_candidates=[_describe_candidate(c) for c in data['switch_candidates']],
            feasibility=dict(static='flux_api.check (options, ranges, combination rules; reason codes in catalog)',
                             geometric='flux_api.generate with a technology (PDK rules, TAP routing)'),
            model_pack=copy.deepcopy(data['model_pack']), symbol_shape=data['symbol_shape']))
    return out


# ------------------------------------------------------------------------------------------------ optimizer space
def space(cls, prior=None, layout=None):
    """Unified parameter space of one class for optimizers.

    ``structure`` is a categorical variable (values = registered structures of the class, ``weights`` from
    ``prior`` {structure: weight}, default uniform); each structure contributes a conditional subspace of its own
    geometric variables (active only when ``structure`` equals it).  PGS / ring parameters are a shared subspace.
    ``layout``: a target layout signature (from :func:`signature`, e.g. the legs Active fixed); structures / layouts
    that cannot produce it are dropped and the ``fixed`` parameters / ``constraints`` of the remaining layouts are
    listed (the orientation move is free).
    """
    if cls not in CLASSES:
        raise ValueError('Unknown passive class %r.' % cls)
    catalog = _catalog()
    ids = structures(cls)
    subspaces = []
    for structure in ids:
        data = STRUCTURE_DATA[structure]
        fields = _param_fields(structure, catalog)
        layouts = [dict(id=l['id'], set=dict(l['set']), when=[list(p) for p in l['when']], move=None)
                   for l in data['port_layouts']]
        if layout is not None:
            matched = match_layout(layout, structure)
            layouts = [dict(id=l['id'], set=dict(l['set']), when=[list(p) for p in l['when']], move=m) for l, m in matched]
            if not layouts:
                continue
        variables = [_variable(fields[name], kind) for name, kind in data['variables'].items() if name in fields]
        if layout is not None:
            allowed = {}
            for l in layouts:
                for k, v in l['set'].items():
                    allowed.setdefault(k, set()).add(v)
            for var in variables:
                if var['kind'] == 'categorical' and var['name'] in allowed:
                    var['values'] = [v for v in var['values'] if v in allowed[var['name']]]
        subspaces.append(dict(structure=structure, active_when={'structure': structure}, variables=variables,
                              layouts=layouts, leg_fields=list(data['leg_fields']),
                              constraints=dict(reason_codes='flux_api.check / generate; catalog reason_codes',
                                               layout_predicates=[l['when'] for l in layouts]),
                              model_pack=copy.deepcopy(data['model_pack'])))
    weights = {s['structure']: 1.0 for s in subspaces}
    for k, v in (prior or {}).items():
        if k in weights:
            weights[k] = float(v)
    total = sum(weights.values()) or 1.0
    return dict(schema=SPACE_SCHEMA, **{'class': cls},
                structure=dict(kind='categorical', values=[s['structure'] for s in subspaces],
                               weights={k: v / total for k, v in weights.items()}),
                conditional=subspaces, shared=_shared_variables(catalog),
                ports=list(CLASSES[cls]['ports']), targets=list(CLASSES[cls]['targets']),
                notes='variables of a subspace are active only when structure == its id; a categorical value or a '
                      'turn relation can switch the port layout (layouts[].when); check feasibility with '
                      'flux_api.check / generate before scoring')


# ------------------------------------------------------------------------------------------------ magnets
def magnet_design(magnet):
    """The Flux design of an interface magnet: ``design`` (former form) or built from class / structure / params.

    New form (contract section 27): ``structure`` + ``params`` (+ ``layers``, ``pgs``, ``ring``) -> design; when
    ``design`` is also present it must describe the same structure (``magnet_design_mismatch`` otherwise) and the
    derived design wins only when ``params`` is given.
    """
    structure = magnet.get('structure')
    design = magnet.get('design')
    if structure is None:
        return copy.deepcopy(design)
    if structure not in STRUCTURE_DATA:
        raise ValueError('Magnet %s: unknown structure %r.' % (magnet.get('name'), structure))
    cls = magnet.get('class')
    if cls is not None and structure_class(structure) != cls:
        raise ValueError('Magnet %s: structure %s is not of class %s.' % (magnet.get('name'), structure, cls))
    if design is not None and design.get('model') != structure:
        raise ValueError('Magnet %s: design model %s differs from structure %s (magnet_design_mismatch).'
                         % (magnet.get('name'), design.get('model'), structure))
    if magnet.get('params') is None:
        if design is None:
            raise ValueError('Magnet %s has neither params nor a design.' % magnet.get('name'))
        return copy.deepcopy(design)
    built = build_design(structure, magnet['params'], layers=magnet.get('layers') or (design or {}).get('layers'),
                         pgs=magnet.get('pgs'), ring=magnet.get('ring'))
    for key in ('structure', 'library', 'cell'):
        if design and key in design:
            built[key] = design[key]
    if design is not None:
        old = dict(design.get('parameters') or {})
        new = built['parameters']
        diff = sorted(k for k in set(old) | set(new) if old.get(k) != new.get(k))
        if diff or (design.get('layers') or {}) != (built.get('layers') or {}):
            raise ValueError('Magnet %s: design and params disagree on %s (magnet_design_mismatch).'
                             % (magnet.get('name'), ', '.join(diff) or 'layers'))
        return copy.deepcopy(design)
    return built


def build_design(structure, params, layers=None, pgs=None, ring=None):
    """Flux design dict from a structure's own params and the shared pgs / ring dicts."""
    p = copy.deepcopy(params or {})
    for group, values in (('pgs', pgs), ('ring', ring)):
        for key, value in (values or {}).items():
            if key not in SHARED[group]:
                raise ValueError('Unknown %s key %r.' % (group, key))
            p[SHARED[group][key]] = value
    out = {'model': structure, 'parameters': p}
    if layers:
        out['layers'] = dict(layers)
    return out


# Contract section 27 magnet fields Flux keeps when it writes the passive section back (no EM input).
MAGNET_KEEP_FIELDS = ('class', 'ports', 'port_map', 'targets', 'alternatives', 'origin_structure', 'leg_targets')


def magnet_fields(design):
    """class / structure / params / layers / pgs / ring of a Flux design (the section 27 form of a magnet)."""
    structure = design.get('model')
    params, pgs, ring = split_params(structure, design.get('parameters') or {})
    out = {'class': structure_class(structure), 'structure': structure, 'params': params,
           'layers': dict(design.get('layers') or {})}
    if pgs:
        out['pgs'] = pgs
    if ring:
        out['ring'] = ring
    return out


def magnet_structure(magnet):
    structure = magnet.get('structure') or (magnet.get('design') or {}).get('model')
    if structure not in STRUCTURE_DATA:
        raise ValueError('Magnet %s: no registered structure (%r).' % (magnet.get('name'), structure))
    return structure


def split_params(structure, parameters):
    """(own params, pgs dict, ring dict) of a Flux parameter dict."""
    p = dict(parameters or {})
    groups = {}
    for group, mapping in SHARED.items():
        groups[group] = {key: p.pop(name) for key, name in mapping.items() if name in p}
    return p, groups['pgs'], groups['ring']


def used_ports(magnet, iface=None):
    """Standard ports a magnet must keep: required ones, optional ones named by port_map or connection points."""
    structure = magnet_structure(magnet)
    cls = structure_class(structure)
    table = port_table(structure)
    pins = set((magnet.get('port_map') or {}).keys()) | set(magnet.get('ports') or [])
    for point in ((iface or {}).get('active') or {}).get('connection_points') or []:
        if point.get('magnet') == magnet.get('name'):
            pins.add(point.get('leg'))
    params = (magnet_design(magnet) or {}).get('parameters') or {}
    out = set(CLASSES[cls]['required'])
    for std, item in table.items():
        if item['pin'] in pins or std in pins or (item['switch'] and params.get(item['switch']) is True):
            out.add(std)
    return [p for p in CLASSES[cls]['ports'] if p in out]


# ------------------------------------------------------------------------------------------------ switching
def _layer_set(entry, stack, old_layers):
    """Metals of a layer set; None when a role falls on a metal the stack does not have (e.g. no metal above the thick metal)."""
    names = list(stack)
    out = {role: names[index] if -len(names) <= index < len(names) else None for role, index in entry.items()}
    if any(value is None for value in out.values()):
        return None
    for role in SHARED_LAYER_ROLES:
        if role in (old_layers or {}):
            out[role] = old_layers[role]
    return out


def _stack(technology):
    if technology is None:
        return list(DEFAULT_STACK)
    import flux_api
    entry = flux_api._technology_entry(technology)
    if entry['_tech'].get('contract_anchor'):
        import backend
        return backend.contract_stack(entry['_tech'])
    layers = sorted(entry['_tech']['layers'], key=lambda item: item.get('order', 0)) if entry['_tech'].get('layers') and \
        all('order' in item for item in entry['_tech']['layers']) else entry['_tech']['layers']
    return [item['name'] for item in layers]


def _candidate_value(value, structure, params):
    if isinstance(value, list) and value and value[0] == 'build':
        return round(float(value[2]) * builds(structure, params)[value[1]], 3)
    if isinstance(value, list) and value and value[0] == 'scale':
        # trade build for diameter (footprint kept): a scaled width / spacing, on a 0.01 um step
        return round(math.floor(float(value[2]) * float(params[value[1]]) * 100 + 1e-6) / 100, 2)
    return value


def _round_grid(value, step):
    return round(round(float(value) / step) * step, 6)


def _measure(design, technology):
    import flux_api
    out = flux_api.generate(design, technology, include_geometry=False)
    ext = (out.get('metrics') or {}).get('body_extent') if out.get('ok') else None
    return out, ext


def _old_signature(cls, structure, design, technology):
    """Layout signature of the current design: measured with a technology, else from the registry data."""
    if technology is not None:
        import flux_api
        out = flux_api.generate(design, technology, include_geometry=False)
        if out.get('ok'):
            table = port_table(structure)
            pins = {p['name']: p for p in out['pins']}
            sig = signature_from_pins(cls, {std: pins.get(item['pin']) for std, item in table.items()})
            if sig is not None:
                return sig, (out.get('metrics') or {}).get('body_extent'), out
    layout = layout_of(structure, design.get('parameters') or {})
    if layout is None:
        return None, None, None
    return signature(layout['ports']), None, None


SWITCH_MODES = ('footprint', 'mean_diameter', 'exact')


def switch(magnet, new_structure, technology=None, mode='footprint', iface=None, memory=True, overrides=None,
           max_candidates=None, max_extent=None, tap_reach=None, leg_targets=None, layout=None):
    """Move one magnet to another structure of the same class (contract section 27.4).

    Kept: name, role, origin, class, ports (standard), port_map (translated pin by pin through the standard
    ports), targets, design_l_nh, pgs / ring parameters, leg fields (terminal gaps, leg length) and the shared
    layer roles.  Changed: structure, params, layers and -- only when the new structure's legs leave in mirrored
    order -- the orientation (a move from MOVES composed with the old orientation, so every standard port keeps
    its side and its order; a mirror keeps the P1 / S1 dot relation of a transformer).
    Geometry: canonical parameters (turns, widths, spacing, gaps) are copied where the new structure has them;
    ``mode`` ``footprint`` (default) then fits inner_diameter so the winding's outer half width does not exceed
    the old one (legs, ring and PGS stay valid), ``mean_diameter`` keeps the mean diameter, ``exact`` takes the
    parameters as given (``overrides`` on top of the canonical copy; the tuner's mode: no size fit, no switch
    candidates, no memory).  ``max_extent`` (um, outer half width of the winding): the available area (contract
    27.9 item 3: ring inner edge less its spacing, or the targets area box; :func:`available_extent`); a candidate
    beyond it is infeasible (``area_exceeded``).  In ``footprint`` mode the cap replaces the old footprint as the
    size limit only when it is larger and ``mode`` is told so by ``max_extent``.  ``memory``: the
    magnet keeps the last params per structure under ``alternatives``; switching back restores them exactly.
    With ``technology`` every candidate is generated (coil only) and the first that draws wins; with ``iface`` the
    magnet is also assembled against the interface (legs re-rooted to the new coil) and TAP landings the Active
    side would have to move are listed under ``active_requests``.

    ``leg_targets`` (legs as joint tuning variables): {``shift_um``: the change of every main
    leg's length (coil terminal -> farthest Active connection point; Active moves with the coil, the layout generator
    re-plans it), ``pitch_um``: {winding: centre spacing of its two main legs}}.  The terminal fit then keeps the
    pitches given instead of the old ones and sets ``leg_length`` to the old lead extension plus the shift (the root
    is not held where Active was); a shift below the shortest lead is reported as ``legs.deficit_um`` for the
    layout generator to take out of the Active stack.  The interface assembly check is skipped (the Active side
    is re-planned); ``legs`` records the fit.

    ``overrides`` also set the PGS / ring (Flux names ``pgs_*`` / ``ring_*`` / ``ground_route_width``, e.g.
    ``{'pgs_enabled': False, 'ring_extent': 140}``): they replace the values copied from the old magnet (no PGS
    refit for an overridden ``pgs_extent``).  The GND port keeps its presence (``pgs_enabled or ring_enabled``)
    across the switch: an override that removes it while the magnet uses GND (port_map / connection points) is
    ``ground_port_removed``; one that adds or removes an unused GND gives the warning ``ground_port_changed``.

    ``layout`` (a port-layout id of the new structure): the preferred layout -- only it is tried (still with the
    orientation move the Active legs need; ``layout_incompatible`` when it cannot keep them).  A layout's ``set``
    never silently replaces an override: with ``layout`` an override of one of its ``set`` parameters to another
    value is ``layout_override_conflict``; without it, layouts whose ``set`` disagrees with the overrides are skipped
    (attempt code ``layout_override_conflict``; none left: the same error).
    """
    import flux_api
    out = dict(schema=SWITCH_SCHEMA, ok=False, errors=[], warnings=[], attempts=[])
    if mode not in SWITCH_MODES:
        out['errors'].append(dict(code='unknown_mode', message='Switch mode %r is not one of %s.' % (mode, SWITCH_MODES)))
        return out
    exact = mode == 'exact'
    old_structure = magnet_structure(magnet)
    cls = structure_class(old_structure)
    if new_structure not in STRUCTURE_DATA:
        out['errors'].append(dict(code='unknown_structure', message='Structure %r is not registered.' % new_structure))
        return out
    if structure_class(new_structure) != cls:
        out['errors'].append(dict(code='class_mismatch', message='%s is a %s, the magnet is a %s.'
                                  % (new_structure, structure_class(new_structure), cls)))
        return out
    old_design = magnet_design(magnet)
    old_params = dict(old_design.get('parameters') or {})
    keep_ports = used_ports(magnet, iface)
    sig, old_ext, _old_out = _old_signature(cls, old_structure, old_design, technology)
    if old_ext is None:
        old_ext = extent_estimate(old_structure, old_params)
    out.update(**{'class': cls}, old_structure=old_structure, new_structure=new_structure, ports=keep_ports,
               old_signature=sig, old_extent=old_ext)
    new = copy.deepcopy(magnet)
    alternatives = copy.deepcopy(magnet.get('alternatives') or {})
    alternatives[old_structure] = dict(design=copy.deepcopy(old_design), orientation=magnet.get('orientation', 'R0'))
    # Port map: Flux pin -> terminal, translated through the standard ports.
    if magnet.get('port_map'):
        new['port_map'] = {}
        for pin, terminal in magnet['port_map'].items():
            std = pin_port(old_structure, pin)
            new['port_map'][port_pin(new_structure, std) if std else pin] = terminal
    if new_structure == old_structure:
        out['warnings'].append(dict(code='same_structure', message='The magnet already uses %s.' % new_structure))
    remembered = alternatives.get(new_structure) if memory and not exact else None
    # ---- layouts: which (layout, move) keeps every main port on its side and in its order
    old_layout = layout_of(old_structure, old_params) if old_structure in STRUCTURE_DATA else None
    choices = match_layout(sig, new_structure, sense=(old_layout or {}).get('sense')) if sig is not None else \
        [(l, 'R0') for l in STRUCTURE_DATA[new_structure]['port_layouts']]
    layout_ids = [l['id'] for l in STRUCTURE_DATA[new_structure]['port_layouts']]
    if layout is not None:
        if layout not in layout_ids:
            out['errors'].append(dict(code='unknown_layout', message='%s has no port layout %r (%s).'
                                      % (new_structure, layout, ', '.join(layout_ids))))
            return out
        wanted = next(l for l in STRUCTURE_DATA[new_structure]['port_layouts'] if l['id'] == layout)
        fixed = dict(wanted.get('implies') or {}, **wanted['set'])
        clash = sorted(k for k, v in fixed.items() if k in (overrides or {}) and overrides[k] != v)
        if clash:
            out['errors'].append(dict(code='layout_override_conflict', fields=clash,
                                      message='Layout %s sets %s; the overrides ask for %s.' % (
                                          layout, {k: fixed[k] for k in clash},
                                          {k: overrides[k] for k in clash})))
            return out
        choices = [(l, m) for l, m in choices if l['id'] == layout]
        if not choices:
            out['errors'].append(dict(code='layout_incompatible',
                                      message='Layout %s cannot keep the main ports as %s (sides and order fixed by '
                                              'the Active legs).' % (layout, sig)))
            return out
    else:
        kept = []
        for l, m in choices:
            clash = sorted(k for k, v in dict(l.get('implies') or {}, **l['set']).items()
                           if k in (overrides or {}) and overrides[k] != v)
            if clash:
                out['attempts'].append(dict(layout=l['id'], move=m, ok=False, code='layout_override_conflict',
                                            message='%s sets %s' % (l['id'], {k: dict(l.get('implies') or {}, **l['set'])[k]
                                                                          for k in clash})))
            else:
                kept.append((l, m))
        if choices and not kept:
            out['errors'].append(dict(code='layout_override_conflict',
                                      message='Every compatible %s layout sets a parameter the overrides give '
                                              'another value (see attempts).' % new_structure))
            return out
        choices = kept
    out['layout_requested'] = layout
    if not choices:
        out['errors'].append(dict(code='no_compatible_port_layout',
                                  message='No %s layout leaves the main ports as %s (sides and order are fixed by '
                                          'the Active legs).' % (new_structure, sig)))
        return out
    # ---- base params: defaults of the new structure + canonical values of the old one
    defaults = _models()[new_structure]['defaults']
    fields = _param_fields(new_structure)
    own_old, pgs, ring = split_params(old_structure, old_params)
    base = {}
    for name, value in own_old.items():
        if name in STYLE_FIELDS and not (exact and new_structure == old_structure):
            continue
        target = own(new_structure, canonical(old_structure, name))
        if target is not None and target in fields:
            base[target] = value
    # the TAP lead end belongs to the old winding: locate_taps sets it again for the new one
    base.pop('tap_lead_end', None)
    # ports the magnet uses -> their switches on
    table = port_table(new_structure)
    for std in keep_ports:
        if table[std]['switch']:
            base[table[std]['switch']] = True
    for std, item in table.items():
        if item['switch'] and std not in keep_ports:
            base.setdefault(item['switch'], False)
    # integer / grid turns of the new structure
    for name, field in fields.items():
        if name in base and field.get('type') == 'int':
            base[name] = int(round(float(base[name])))
    shared_names = {name: (group, key) for group, mapping in SHARED.items() for key, name in mapping.items()}
    base.update({k: v for k, v in (overrides or {}).items() if k not in shared_names})
    # PGS / ring overrides replace the copied values
    shields = {'pgs': pgs, 'ring': ring}
    for name, value in (overrides or {}).items():
        if name in shared_names:
            group, key = shared_names[name]
            shields[group][key] = value
    pgs_key = SHARED['pgs'].get('extent')
    # GND keeps its presence; every ground pin the magnet references must still exist
    gnd_old = ground_present(old_params)
    pins_on = ground_pins_on({'pgs_enabled': pgs.get('enabled', True), 'ring_enabled': ring.get('enabled', True)})
    gnd_new = bool(pins_on)
    out['ground'] = dict(before=gnd_old, after=gnd_new, pins=sorted(pins_on))
    refs = ground_refs(magnet, iface)
    lost = sorted(name for name in refs if name in GROUND[GROUND_PORT]['pins'] and name not in pins_on)
    if GROUND_PORT in refs and not pins_on:
        lost.append(GROUND_PORT)
    if lost:
        switches = sorted({GROUND[GROUND_PORT]['pin_switch'][n] for n in lost if n in GROUND[GROUND_PORT]['pin_switch']}
                          or set(GROUND[GROUND_PORT]['switch_any']))
        out['errors'].append(dict(code='ground_port_removed', pins=lost, fields=switches,
                                  message='The magnet references %s (port_map / ports / connection points); the new '
                                          'design does not draw %s (%s off).' % (
                                              ', '.join(lost), 'it' if len(lost) == 1 else 'them', ', '.join(switches))))
        return out
    if gnd_old != gnd_new:
        out['warnings'].append(dict(code='ground_port_changed', fields=['pgs_enabled', 'ring_enabled'],
                                    message='The overrides %s the GND port (pgs_enabled or ring_enabled).'
                                            % ('add' if gnd_new else 'remove')))
    stack = _stack(technology)
    old_layers = old_design.get('layers') or {}
    target_ext = old_ext
    limit = float(max_extent) if max_extent is not None else (None if exact else old_ext)
    candidates = []
    for layout, move in choices:
        params0 = {k: v for k, v in base.items() if k not in layout.get('drop', ()) or k in (overrides or {})}
        params0.update(layout['set'])
        defaults_full = dict(defaults, **params0)
        if not all(_predicate(params0, pred, defaults) for pred in layout['when']):
            out['attempts'].append(dict(layout=layout['id'], move=move, ok=False, code='layout_predicate',
                                        message='%s needs %s' % (layout['id'], layout['when'])))
            continue
        if remembered and not any(c[4] == 'memory' for c in candidates):
            kept = remembered['design']
            kept_params = dict(kept.get('parameters') or {})
            kept_layout = layout_of(new_structure, kept_params)
            # the remembered design is reused only when it is this layout (so it has the requested layout
            # and the signature the Active legs need) and agrees with every override
            clash = sorted(k for k, v in (overrides or {}).items()
                           if k not in shared_names and k in kept_params and kept_params[k] != v)
            if kept_layout is None or kept_layout['id'] != layout['id'] or clash:
                out['attempts'].append(dict(layout=layout['id'], move=move, source='memory', ok=False,
                                            code='memory_rejected',
                                            message='remembered design is %s%s' % (
                                                kept_layout and kept_layout['id'],
                                                ', overrides differ on %s' % clash if clash else '')))
            else:
                layers = dict(kept.get('layers') or {})
                layers.update({k: v for k, v in old_layers.items() if k in SHARED_LAYER_ROLES})
                candidates.append((layout, move, split_params(new_structure, kept_params)[0], layers, 'memory'))
        for layer_entry in STRUCTURE_DATA[new_structure]['layer_sets']:
            layers = _layer_set(layer_entry, stack, old_layers)
            if layers is None:
                continue
            for cand in ([{}] if exact else
                         STRUCTURE_DATA[new_structure]['switch_candidates'] + layout.get('extra_candidates', [])):
                p = dict(params0)
                for k, v in cand.items():
                    p[k] = _candidate_value(v, new_structure, dict(defaults_full, **p))
                candidates.append((layout, move, p, layers, 'mapped'))
    chosen = fallback = None
    terminal_match = {}
    # every candidate by default (layouts x layer sets x switch candidates: e.g. 28 for stacked same side), the
    # first that draws wins; ``max_candidates`` caps the list (a truncation is reported)
    if max_candidates is not None and len(candidates) > int(max_candidates):
        out['warnings'].append(dict(code='switch_candidates_truncated', message='%d of %d switch candidates tried '
                                    '(max_candidates).' % (int(max_candidates), len(candidates))))
        candidates = candidates[:int(max_candidates)]
    for layout, move, p, layers, source in candidates:
        p = dict(p)
        if source == 'mapped':
            if not exact:
                p = _fit_size(new_structure, p, layers, target_ext, old_structure, old_params, mode, technology)
            if technology is not None and _old_out is not None and leg_targets:
                p, match = _fit_legs(new_structure, p, layers, old_structure, old_params, move, technology, leg_targets)
                terminal_match[id(p)] = match
            elif technology is not None and _old_out is not None:
                p, match = _fit_terminals(new_structure, p, layers, old_structure, _old_out['pins'], move, technology,
                                          fit=layout.get('fit'))
                terminal_match[id(p)] = match
        design = dict(model=new_structure, parameters=dict(p, **{SHARED['pgs'][k]: v for k, v in pgs.items()},
                                                          **{SHARED['ring'][k]: v for k, v in ring.items()}),
                      layers=layers)
        # envelope keys: the remembered design's own (memory), else library / cell of the current one
        envelope = remembered['design'] if source == 'memory' else {k: v for k, v in old_design.items()
                                                                     if k in ('library', 'cell')}
        for key in ('structure', 'library', 'cell'):
            if key in envelope:
                design[key] = copy.deepcopy(envelope[key])
        check = flux_api.check(design) if technology is None else None
        if technology is not None:
            built, ext = _measure(design, technology)
            ok = bool(built.get('ok'))
            errors = built.get('errors', [])
            if ok and mode == 'footprint' and ext is not None and ext > max(target_ext, limit or 0) + 1e-6:
                ok, errors = False, [dict(code='footprint_exceeded', message='outer half width %.3f > %.3f um' % (ext, target_ext))]
        else:
            ok, errors, ext = check['ok'], check['errors'], extent_estimate(new_structure, p)
        if ok and max_extent is not None and ext is not None and ext > float(max_extent) + 1e-6:
            ok, errors = False, [dict(code='area_exceeded', message='outer half width %.3f > available %.3f um'
                                      % (ext, float(max_extent)))]
        out['attempts'].append(dict(layout=layout['id'], move=move, source=source, ok=ok,
                                    codes=sorted({e.get('code') for e in errors}), extent=ext,
                                    layers={k: v for k, v in layers.items() if k not in SHARED_LAYER_ROLES},
                                    params={k: p[k] for k in sorted(p) if k in STRUCTURE_DATA[new_structure]['variables']
                                            or k in ('inner_diameter', 'coupling_gap')}))
        # a layout's ``avoid`` warnings (rule issues the geometry still has): a later clean candidate is preferred
        avoided = sorted({w.get('code') for w in built.get('warnings') or []} & set(layout.get('avoid', ()))) \
            if ok and technology is not None else []
        if avoided:
            out['attempts'][-1]['avoided'] = avoided
            if fallback is None:
                fallback = ((layout, move, p, layers, design, ext, source), terminal_match.get(id(p)), avoided)
            continue
        if ok:
            chosen = (layout, move, p, layers, design, ext, source)
            out['terminal_match'] = terminal_match.get(id(p))
            break
    if chosen is None and fallback is not None:
        chosen, out['terminal_match'], avoided = fallback
        out['warnings'].append(dict(code='switch_rule_warnings', message='Every %s candidate keeps rule warnings %s; '
                                    'the first one is used.' % (new_structure, avoided)))
    if chosen is None:
        codes = {c for a in out['attempts'] for c in a.get('codes') or ()}
        out['errors'].append(dict(code='area_exceeded' if codes == {'area_exceeded'} else 'no_feasible_candidate',
                                  message='No %s candidate generates with the kept ports and %s (see attempts).'
                                          % (new_structure, 'parameters' if exact else 'footprint')))
        return out
    layout, move, p, layers, design, ext, source = chosen
    # PGS refit: a mapped / exact winding of another size keeps the PGS coverage (extent / body extent),
    # unless the caller set the PGS extent; the remembered design keeps its own.
    if (source == 'mapped' and pgs.get('enabled') and isinstance(pgs.get('extent'), (int, float)) and ext and old_ext
            and abs(ext / old_ext - 1) > 1e-3 and pgs_key not in (overrides or {})):
        refit = dict(pgs, extent=round(float(pgs['extent']) * ext / old_ext, 3))
        trial = copy.deepcopy(design)
        trial['parameters'][pgs_key] = refit['extent']
        # the refitted PGS is generated again: a leg-target fit skips the interface check
        # and a call without an interface has none, so a PGS the coil cannot carry is not written
        checked = flux_api.generate(trial, technology, include_geometry=False) if technology is not None else \
            flux_api.check(trial)
        if checked.get('ok'):
            pgs = refit
            design = trial
            out['pgs_refit'] = dict(old_extent=float(old_design['parameters'].get(pgs_key, refit['extent'])),
                                    new_extent=refit['extent'], coverage=round(refit['extent'] / ext, 6))
        else:
            out['warnings'].append(dict(code='pgs_refit_refused', message='PGS extent %.3f um (coverage kept) does '
                                        'not generate (%s); the PGS keeps %s um.' % (
                                            refit['extent'], sorted({e.get('code') for e in checked.get('errors') or []}),
                                            pgs['extent'])))
    new.update(structure=new_structure, params=split_params(new_structure, design['parameters'])[0],
               layers=dict(layers), design=copy.deepcopy(design), ports=list(keep_ports), alternatives=alternatives)
    new['class'] = cls
    # the template structure before the first switch; later switches keep it (not an EM input)
    new['origin_structure'] = magnet.get('origin_structure') or old_structure
    if pgs:
        new['pgs'] = dict(pgs)
    if ring:
        new['ring'] = dict(ring)
    if 'model' in new:
        new['model'] = new_structure
    new['orientation'] = compose(magnet.get('orientation', 'R0'), move) if source != 'memory' \
        else remembered.get('orientation', compose(magnet.get('orientation', 'R0'), move))
    if source == 'memory':
        move = 'R0' if new['orientation'] == magnet.get('orientation', 'R0') else move
    # derived geometry records of the old structure are stale
    for key in ('geometry_hash', 'placed_hash', 'bounds', 'coil_bounds', 'layer_bounds', 'metal', 'legs', 'leg_extension',
                'flux_revision'):
        new.pop(key, None)
    out.update(ok=True, magnet=new, layout=layout['id'], move=move, orientation=new['orientation'], source=source,
               new_extent=ext, size=dict(mode=mode, old_extent=old_ext, new_extent=ext, max_extent=max_extent,
                                         inner_diameter=p.get('inner_diameter')))
    if iface is not None and technology is not None and source != 'memory':
        updates, located = locate_taps(new, iface, technology, reach=TAP_REACH_UM if tap_reach is None else tap_reach)
        if located:
            out['tap_leads'] = located
        if updates:
            trial = copy.deepcopy(new)
            trial['design']['parameters'].update(updates)
            trial['params'] = split_params(new_structure, trial['design']['parameters'])[0]
            import flux_api
            if flux_api.generate(trial['design'], technology, include_geometry=False).get('ok'):
                new = trial
                out['magnet'] = new
            else:
                for row in located:
                    row['status'] = 'refused_by_generator'
    if leg_targets:
        out['legs'] = out.get('terminal_match')
        out['interface_ok'] = None
        out['interface_check'] = 'deferred: the leg targets move Active; the layout generator re-plans it around the coil'
    elif iface is not None and technology is not None:
        _check_in_interface(out, iface, magnet, new, technology)
    return out


TAP_REACH_UM = 25.0       # a routed TAP lead reaches at most this far beyond its own end (ring coil gap 30 - stub 5)
_LOCAL_AXES = {'top': (1, 1), 'bottom': (1, -1), 'right': (0, 1), 'left': (0, -1)}


def locate_taps(magnet, iface, technology, reach=TAP_REACH_UM):
    """Contract 27.9 item 2: the routed TAP leads of ``magnet`` end at the TAP landings Active planned.

    Per used TAP port whose lead leaves the coil (access top / bottom / left / right): the Active connection point
    of that port, taken into the magnet frame, must lie on the lead's axis (within half the lead width) and at most
    ``reach`` beyond the lead's own end (the end with the shortest legs).  Then ``tap_lead_end`` puts the TAP pin
    centre on it.  Otherwise the lead keeps its own end -- never the legs' end that a leg-length fit would drag it
    to -- and the landing is left to ``active_requests``.  Returns (parameter updates, records)."""
    import flux_api
    import flux_interface
    import passive_top
    structure = magnet_structure(magnet)
    design = magnet_design(magnet)
    params = dict(design.get('parameters') or {})
    fields = _param_fields(structure)
    if 'tap_lead_end' not in fields or params.get('tap_lead') in ('none', 'lateral'):
        return {}, []
    leg_min = float(fields['leg_length']['min']) if 'leg_length' in fields else None
    own = dict(design, parameters=dict(params, tap_lead_end=0, **({'leg_length': leg_min} if leg_min else {})))
    now = flux_api.generate(design, technology, include_geometry=False)
    base = flux_api.generate(own, technology, include_geometry=False)
    if not (now.get('ok') and base.get('ok')):
        return {}, []
    pins_now = {q['name']: q for q in now['pins']}
    pins_own = {q['name']: q for q in base['pins']}
    frame = flux_interface._frame(iface)
    place = passive_top.Transform(magnet.get('origin', [0, 0]), magnet.get('orientation', 'R0'))
    table = port_table(structure)
    taps = {item['pin']: std for std, item in table.items() if item['terminal'] == 'center_tap'}
    want, records = {}, []
    for point in (iface.get('active') or {}).get('connection_points') or []:
        if point.get('magnet') != magnet.get('name') or point.get('at') is None:
            continue
        pin = resolve_leg(structure, point.get('leg'))
        if pin not in taps or pin not in pins_own or pin not in pins_now:
            continue
        side = pins_own[pin].get('access_direction')
        if side not in _LOCAL_AXES:
            continue
        axis, sign = _LOCAL_AXES[side]
        local = place.inverse_point(frame.inverse_point(point['at']))
        (x0, y0), (x1, y1) = pins_own[pin]['bbox']
        if axis == 0:
            across, across_c, half = local[1], (y0 + y1) / 2, (y1 - y0) / 2
        else:
            across, across_c, half = local[0], (x0 + x1) / 2, (x1 - x0) / 2
        own_end = sign * ((y1 if sign > 0 else y0) if axis == 1 else (x1 if sign > 0 else x0))
        (a0, b0), (a1, b1) = pins_now[pin]['bbox']
        now_end = sign * ((b1 if sign > 0 else b0) if axis == 1 else (a1 if sign > 0 else a0))
        depth = ((b1 - b0) if axis == 1 else (a1 - a0))
        along = sign * local[axis] + depth / 2 - own_end          # how far beyond its own end the pin must go
        row = dict(connection_point=point['name'], port=taps[pin], pin=pin, side=side, own_end_um=round(own_end, 6),
                   lead_end_um=round(now_end, 6), offset_um=round(abs(across - across_c), 6),
                   beyond_um=round(along, 6), reach_um=reach)
        if abs(across - across_c) <= half + 1e-6 and -1e-6 <= along <= reach + 1e-6:
            end = round(own_end + max(along, 0.0), 6)
            row['status'] = 'reached'
        else:
            end = round(own_end, 6)
            row['status'] = 'unreachable'
        want[pin] = end
        row['tap_lead_end_um'] = end
        row['_now_end'] = now_end
        records.append(row)
    if not records:
        return {}, records
    # One tap_lead_end per magnet moves every routed TAP lead: the end is chosen over all used TAPs -- one already
    # at its landing counts as much as one that must move -- the end most TAPs need (the
    # shortest on a tie); a TAP that needs another one keeps it as an Active request.
    votes = {}
    for row in records:
        votes.setdefault(row['tap_lead_end_um'], []).append(row)
    end = sorted(votes, key=lambda e: (-len(votes[e]), e))[0]
    for row in records:
        now_end = row.pop('_now_end')
        if row['tap_lead_end_um'] != end:
            row['status'] = 'unreachable' if row['status'] == 'reached' else row['status']
            row['shared_end_um'] = end
        row['moved'] = abs(end - now_end) > 1e-6
    if not any(row['moved'] for row in records):
        return {}, records
    return {'tap_lead_end': end}, records


def _fit_size(structure, p, layers, target_ext, old_structure, old_params, mode, technology):
    """inner_diameter so that the outer half width meets ``target_ext`` (footprint) or the mean diameter matches."""
    fields = _param_fields(structure)
    lo, hi = float(fields['inner_diameter']['min']), float(fields['inner_diameter']['max'])
    step = 0.01
    if mode == 'mean_diameter':
        old_mean = mean_diameter(old_structure, old_params)
        # mean = d / 2 + ext(d) = d + build -> d = old_mean - build
        build = extent_estimate(structure, dict(p, inner_diameter=0.0))
        p['inner_diameter'] = min(max(_round_grid(old_mean - build, step), lo), hi)
        return p
    # footprint: ext(d) = d / 2 + build (size model), then corrected on the measured extent
    build = extent_estimate(structure, dict(p, inner_diameter=0.0))
    d = math.floor((2 * (target_ext - build)) / step + 1e-6) * step
    p['inner_diameter'] = min(max(round(d, 6), lo), hi)
    if technology is not None:
        for _ in range(3):
            design = dict(model=structure, parameters=dict(p, pgs_enabled=False, ring_enabled=False), layers=layers)
            built, ext = _measure(design, technology)
            if ext is None:
                break
            delta = target_ext - ext
            if -1e-6 <= delta < 0.5 * step + 1e-6:
                break
            d = math.floor((p['inner_diameter'] + 2 * delta) / step + 1e-6) * step
            if abs(d - p['inner_diameter']) < 1e-9:
                break
            p['inner_diameter'] = min(max(round(d, 6), lo), hi)
    return p


def _terminal_frame(cls, structure, pins, move='R0'):
    """Per main standard port ``(centre across the side, root along the access direction)`` after ``move``."""
    import passive_top
    t = passive_top.Transform([0, 0], move)
    table = port_table(structure)
    by_pin = {p['name']: p for p in pins}
    out = {}
    for std in CLASSES[cls]['required']:
        pin = by_pin.get(table[std]['pin'])
        if pin is None or pin.get('access_direction') not in SIDE_VECTORS:
            continue
        box = t.box(pin['bbox'])
        side = t.direction(pin['access_direction'])
        (x0, y0), (x1, y1) = box
        across = (x0 + x1) / 2 if side in ('bottom', 'top') else (y0 + y1) / 2
        root = {'bottom': y1, 'top': y0, 'left': x1, 'right': x0}[side]
        out[std] = (side, across, abs(root))
    return out


def _pair_spacing(cls, frame):
    spans = []
    for winding, ports in CLASSES[cls]['windings'].items():
        a, b = ports[0], ports[1]
        if a in frame and b in frame and frame[a][0] == frame[b][0]:
            spans.append(abs(frame[a][1] - frame[b][1]))
    return spans


def _fit_measure(cls, frame, spec):
    """A leg quantity of a terminal frame (see the ``fit`` key of a port layout), or None."""
    windings = CLASSES[cls]['windings']
    if spec[0] == 'span':
        a, b = windings[spec[1]][:2]
        if a in frame and b in frame and frame[a][0] == frame[b][0]:
            return abs(frame[a][1] - frame[b][1])
        return None
    if spec[0] == 'pair_gap':
        one = [frame[s] for s in windings[spec[1]][:2] if s in frame]
        two = [frame[s] for s in windings[spec[2]][:2] if s in frame]
        gaps = [abs(a[1] - b[1]) for a in one for b in two if a[0] == b[0]]
        return min(gaps) if gaps else None
    raise ValueError('Unknown fit measure %r.' % (spec,))


def _fit_terminals(structure, p, layers, old_structure, old_pins, move, technology, fit=None):
    """Keep the leg terminals where Active planned them: ``terminal_gap`` so the terminal pairs keep their centre
    spacing (or, with ``fit`` {field: measure} from the port layout, each listed leg field so its measure matches;
    the generator reports the field's effective value in metrics.leg_gaps), ``leg_length`` so the terminal roots
    keep their distance from the coil centre (never below the field minimum).  Fields a structure does not have
    are left alone.  Returns (params, residual record)."""
    cls = structure_class(structure)
    fields = _param_fields(structure)
    old = _terminal_frame(cls, old_structure, old_pins)
    record = dict(adjusted={}, residual=None)
    effective = {}

    def measure(params):
        design = dict(model=structure, parameters=dict(params, pgs_enabled=False, ring_enabled=False), layers=layers)
        import flux_api
        built = flux_api.generate(design, technology, include_geometry=False)
        effective.clear()
        effective.update(((built.get('metrics') or {}).get('leg_gaps') or {}) if built.get('ok') else {})
        return _terminal_frame(cls, structure, built['pins'], move) if built.get('ok') else None
    for _ in range(3 if fit else 2):
        new = measure(p)
        if not new or not old:
            break
        changed = False
        for name, spec in (fit or {}).items():
            want, have = _fit_measure(cls, old, spec), _fit_measure(cls, new, spec)
            if name not in fields or want is None or have is None or effective.get(name) is None:
                continue
            delta = want - have
            if abs(delta) > 1e-6:
                value = round(float(effective[name]) + delta, 3)
                value = min(max(value, float(fields[name]['min'])), float(fields[name]['max']))
                if abs(value - float(p[name] if p.get(name) is not None else effective[name])) > 1e-9:
                    p[name] = value
                    record['adjusted'][name] = value
                    changed = True
        spans_old, spans_new = _pair_spacing(cls, old), _pair_spacing(cls, new)
        if not fit and 'terminal_gap' in fields and spans_old and len(spans_old) == len(spans_new):
            delta = sum(a - b for a, b in zip(spans_old, spans_new)) / len(spans_old)
            if abs(delta) > 1e-6:
                value = round(float(p.get('terminal_gap', fields['terminal_gap'].get('default'))) + delta, 3)
                value = min(max(value, float(fields['terminal_gap']['min'])), float(fields['terminal_gap']['max']))
                if abs(value - float(p.get('terminal_gap', value))) > 1e-9:
                    p['terminal_gap'] = value
                    record['adjusted']['terminal_gap'] = value
                    changed = True
        roots = [old[s][2] - new[s][2] for s in old if s in new]
        if 'leg_length' in fields and roots:
            delta = sum(roots) / len(roots)
            if abs(delta) > 1e-6:
                value = round(float(p.get('leg_length', fields['leg_length'].get('default'))) + delta, 3)
                value = min(max(value, float(fields['leg_length']['min'])), float(fields['leg_length']['max']))
                if abs(value - float(p.get('leg_length', value))) > 1e-9:
                    p['leg_length'] = value
                    record['adjusted']['leg_length'] = value
                    changed = True
        if not changed:
            break
    new = measure(p)
    if new and old:
        record['residual'] = {s: dict(across_um=round(new[s][1] - old[s][1], 6), root_um=round(new[s][2] - old[s][2], 6))
                              for s in old if s in new}
    return p, record


LEG_PITCH_STEP_UM = 2.0       # finite-difference step of a leg field (pitch Jacobian)
LEG_PITCH_TOL_UM = 0.01


def winding_spans(cls, frame):
    """{winding: centre spacing of its two main terminals} of a terminal frame (both on one side)."""
    out = {}
    for winding, ports in CLASSES[cls]['windings'].items():
        a, b = ports[0], ports[1]
        if a in frame and b in frame and frame[a][0] == frame[b][0]:
            out[winding] = abs(frame[a][1] - frame[b][1])
    return out


def pitch_fields(structure, params):
    """Leg fields (other than the lead extension) that can set terminal spacings: those the parameters use."""
    fields = _param_fields(structure)
    names = list(STRUCTURE_DATA[structure]['leg_fields'])
    # fields some layouts set their leg gaps through (registry data ``pitch_fields`` of a pack structure)
    names += [k for k in STRUCTURE_DATA.get(structure, {}).get('pitch_fields', ()) if k not in names]
    # the fields the port layout fits (same-side: each winding's leg gap, the pair gap) set its terminals even while
    # unset (blank = straight from the slot): always offered
    layout = layout_of(structure, params) if structure in STRUCTURE_DATA else None
    fitted = set((layout or {}).get('fit') or ())
    out = []
    for name in names:
        if name == 'leg_length' or name not in fields:
            continue
        if params.get(name) is not None or name == 'terminal_gap' or name in fitted:
            out.append(name)
    return out


def _fit_legs(structure, p, layers, old_structure, old_params, move, technology, targets):
    """Leg targets: ``leg_length`` = shortest lead + (old lead - its shortest) + ``shift_um``, clamped to the
    field range (the clamped part is ``deficit_um``); leg fields fitted so each winding's terminal spacing equals
    ``pitch_um[winding]`` (Gauss-Newton on a finite-difference Jacobian over :func:`pitch_fields`, field bounds
    kept).  Returns (params, record)."""
    import flux_api
    cls = structure_class(structure)
    fields = _param_fields(structure)
    record = dict(mode='leg_targets', targets=copy.deepcopy(targets), adjusted={}, residual=None)
    if 'leg_length' in fields:
        lo, hi = float(fields['leg_length']['min']), float(fields['leg_length']['max'])
        old_fields = _param_fields(old_structure)
        old_lo = float(old_fields['leg_length']['min']) if 'leg_length' in old_fields else lo
        old_len = float(old_params.get('leg_length', old_lo) if old_params.get('leg_length') is not None else old_lo)
        want = lo + (old_len - old_lo) + float(targets.get('shift_um') or 0.0)
        value = round(min(max(want, lo), hi), 3)
        p['leg_length'] = value
        record['adjusted']['leg_length'] = value
        record['leg_length_wanted'] = round(want, 6)
        record['deficit_um'] = round(max(0.0, lo - want), 6)
        record['excess_um'] = round(max(0.0, want - hi), 6)

    def spans(params):
        design = dict(model=structure, parameters=dict(params, pgs_enabled=False, ring_enabled=False), layers=layers)
        built = flux_api.generate(design, technology, include_geometry=False)
        if not built.get('ok'):
            return None
        return winding_spans(cls, _terminal_frame(cls, structure, built['pins'], move))
    want = {w: float(v) for w, v in (targets.get('pitch_um') or {}).items() if v is not None}
    names = pitch_fields(structure, p)
    s0 = spans(p) if want else None
    if want and s0:
        import numpy as np
        rows = [w for w in want if w in s0]
        for _ in range(3):
            err = np.array([s0[w] - want[w] for w in rows])
            if not rows or np.max(np.abs(err)) <= LEG_PITCH_TOL_UM:
                break
            cols, jac = [], []
            for name in names:
                base = float(p.get(name, fields[name].get('default')))
                s1 = None
                for step in (LEG_PITCH_STEP_UM, -LEG_PITCH_STEP_UM):
                    if float(fields[name]['min']) <= base + step <= float(fields[name]['max']):
                        s1 = spans(dict(p, **{name: round(base + step, 3)}))
                        if s1 is not None:
                            break
                if s1 is None:
                    continue
                col = [(s1[w] - s0[w]) / step for w in rows]
                if max(abs(c) for c in col) > 1e-6:
                    cols.append(name)
                    jac.append(col)
            if not cols:
                break
            delta = np.linalg.lstsq(np.array(jac).T, -err, rcond=None)[0]
            q = dict(p)
            for name, d in zip(cols, delta):
                base = float(p.get(name, fields[name].get('default')))
                q[name] = round(min(max(base + float(d), float(fields[name]['min'])), float(fields[name]['max'])), 3)
            s1 = spans(q)
            if s1 is None:
                break
            p = q
            s0 = s1
            for name in cols:
                record['adjusted'][name] = p[name]
        record['pitch_um'] = {w: round(v, 6) for w, v in s0.items()}
        record['residual'] = {w: round(s0[w] - want[w], 6) for w in want if w in s0}
    elif want:
        record['pitch_um'] = None
        record['residual'] = 'not generated'
    return p, record


def _check_in_interface(out, iface, old_magnet, new_magnet, technology):
    """Assemble the switched magnet in the interface (legs re-rooted to the new coil); TAP landings to move."""
    import flux_interface
    import passive_generic
    trial = copy.deepcopy(iface)
    magnets = trial.setdefault('passive', {}).setdefault('magnets', [])
    for i, m in enumerate(magnets):
        if m.get('name') == old_magnet.get('name'):
            magnets[i] = copy.deepcopy(new_magnet)
    res = passive_generic.assemble_interface(trial, technology, legs=True, reroot='auto', include_geometry=False,
                                             designs={new_magnet['name']: magnet_design(new_magnet)})
    out['assembly'] = dict(ok=res['ok'], errors=res['errors'][:20], reroot=res.get('reroot'))
    out['interface_ok'] = bool(res['ok'])
    requests = []
    if not res['ok']:
        # TAP landings (optional ports) are structure specific: propose the new TAP pin as the landing.
        coil = passive_generic.interface_pins(new_magnet, technology)
        table = port_table(new_magnet['structure'])
        taps = {item['pin']: std for std, item in table.items() if item['terminal'] == 'center_tap'}
        frame = flux_interface._frame(iface)
        import passive_top
        place = passive_top.Transform(new_magnet.get('origin', [0, 0]), new_magnet.get('orientation', 'R0'))
        for point in (iface.get('active') or {}).get('connection_points') or []:
            if point.get('magnet') != new_magnet.get('name'):
                continue
            leg = resolve_leg(new_magnet['structure'], point.get('leg'))
            if leg not in taps:
                continue
            failed = any(point['name'] in e.get('message', '') or 'leg %s does not exist' % leg in e.get('message', '')
                         for e in res['errors'])
            pin = coil.get(leg)
            if not failed or pin is None:
                continue
            box = frame.box(place.box(pin['bbox']))
            requests.append(dict(connection_point=point['name'], leg=point.get('leg'), port=taps[leg],
                                 current_at=point.get('at'), current_bbox=point.get('bbox'), proposed_bbox=box,
                                 proposed_at=[round((box[0][0] + box[1][0]) / 2, 6), round((box[0][1] + box[1][1]) / 2, 6)],
                                 layer=pin['layer'], access_direction=pin.get('access_direction'),
                                 reason='tap_landing_moved'))
    out['active_requests'] = requests


def register_structure_data(structure, data):
    """Registry data of a structure-pack model (same keys as the STRUCTURE_DATA entries)."""
    STRUCTURE_DATA[structure] = data


def unregister_structure_data(structure):
    if structure != 'differential_inductor':
        STRUCTURE_DATA.pop(structure, None)


# Tables structure packs extend: their first read loads the packs (structure_rules.LazyDict / LazyList), so a
# caller that reads them before the model list gets the same content as later.
import structure_rules as _structure_rules  # noqa: E402
STRUCTURE_DATA = _structure_rules.LazyDict(STRUCTURE_DATA)
