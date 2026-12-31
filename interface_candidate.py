"""An EM result (a candidate of a sweep or an optimization) as the coil of an interface magnet.

``apply(iface, magnet, design)`` gives a copy of the interface with the coil sizes and winding metals of ``design``.
What ties the magnet to the layout around it stays: place and orientation, leg length and leg metals (the legs reach the
contacts of the interface), taps, shield and ring style.  A shield or ring with a given size keeps its distance to the
coil edge.  Target inductances stay too: the check after the solve compares with what the circuit asked for.
"""
import copy

import interface_v1

KEPT_PREFIXES = ('pgs_', 'ring_', 'ground_', 'leg_', 'tap_')
KEPT = ('center_tap', 'rule_policy')
KEPT_LAYERS = ('pgs', 'ring', 'ground_route', 'tap')
STALE = ('geometry_hash', 'bounds', 'coil_bounds', 'legs', 'layer_bounds', 'flux_revision')      # of the former coil


def _fields(model):
    import ds_handoff
    import flux_api
    fields = {f['name']: flux_api._field_entry(f, model) for f in flux_api._models()[model]['parameter_schema']}
    kept = lambda name: name in KEPT or name.startswith(KEPT_PREFIXES)
    return [n for n, f in fields.items() if not kept(n) and ds_handoff.is_size_field(f)], \
           [n for n, f in fields.items() if not kept(n) and not ds_handoff.is_size_field(f)]


def _coil_edge(design, technology):
    import flux_api
    plain = dict(design, leg_pins=None, parameters=dict(design['parameters'], pgs_extent=None, ring_extent=None))
    out = flux_api.generate(plain, technology)
    edge = ((out.get('geometry') or {}).get('metrics') or {}).get('body_extent')
    if not out.get('ok') or edge is None:
        raise ValueError('The coil cannot be drawn: %s' % ('; '.join(e['message'] for e in out.get('errors') or []) or 'no size'))
    return float(edge)


def magnets_for(iface, design):
    """Names of the magnets of ``iface`` this design can replace: the same structure."""
    model = (design or {}).get('model')
    return [m['name'] for m in (iface.get('passive') or {}).get('magnets') or []
            if (m.get('structure') or (m.get('design') or {}).get('model')) == model]


def apply(iface, name, design, technology):
    """(new interface, [(field, old, new)], [notes])."""
    out = copy.deepcopy(iface)
    magnet = next((m for m in (out.get('passive') or {}).get('magnets') or [] if m.get('name') == name), None)
    if magnet is None or name not in magnets_for(iface, design):
        raise ValueError('Magnet %s is not a %s.' % (name, (design or {}).get('model')))
    old = interface_v1.magnet_design(magnet)
    new, given = copy.deepcopy(old), design.get('parameters') or {}
    sizes, choices = _fields(old['model'])
    changes, notes = [], []
    for key in sizes:
        if given.get(key) is not None and given[key] != old['parameters'].get(key):
            new['parameters'][key] = given[key]
            changes.append((key, old['parameters'].get(key), given[key]))
    layers = dict(old.get('layers') or {})
    for role, metal in (design.get('layers') or {}).items():
        if role in layers and role not in KEPT_LAYERS and metal != layers[role]:
            changes.append(('metal ' + role, layers[role], metal))
            layers[role] = metal
    if layers:
        new['layers'] = layers
    for key in choices:
        if key in given and key in old['parameters'] and given[key] != old['parameters'][key]:
            notes.append('%s stays %s (the result was simulated with %s)' % (key.replace('_', ' '), old['parameters'][key], given[key]))
    if not changes:
        return copy.deepcopy(iface), [], notes
    for key in ('pgs_extent', 'ring_extent'):
        extent = old['parameters'].get(key)
        if isinstance(extent, (int, float)) and old['parameters'].get(key[:4].rstrip('_') + '_enabled') is not False:
            moved = round(extent + _coil_edge(new, technology) - _coil_edge(old, technology), 3)
            if moved != extent:
                new['parameters'][key] = moved
                changes.append((key, extent, moved))
    taken = {key: value for key, value in new['parameters'].items() if value != old['parameters'].get(key)}
    if magnet.get('design') is not None:
        magnet['design'] = new
    if magnet.get('params') is not None:
        for key, value in taken.items():
            group = key.split('_')[0]
            if key in ('pgs_extent', 'ring_extent') and isinstance(magnet.get(group), dict):
                magnet[group]['extent'] = value
            else:
                magnet['params'][key] = value
    if layers and magnet.get('layers') is not None:
        magnet['layers'] = copy.deepcopy(layers)
    for key in STALE:
        magnet.pop(key, None)
    for key in ('em', 'hash', 'assembly_hash'):
        out['passive'].pop(key, None)                       # they describe the former coil
    interface_v1.magnet_design(magnet)                      # design and params agree
    return out, changes, notes
