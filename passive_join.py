"""Metal between magnet terminals inside Passive_TOP: a net that only magnets use (``joined``), of several magnets or of one
(for example the two centre TAPs of a transformer).

``joined`` rows ``[magnet, terminal, net]``, as the packaged graph lists them (split.joined; terminal: standard port or
Flux pin ID), or ``{net, terminals: [[magnet, terminal], ...], width, layer | layers, path}``: optional path width, metal
and points (TOP frame) instead of the automatic route; ``layers``: the same run on several metals, strapped at its ends.  The terminals lose their pins and become one net of Passive_TOP.
"""
import math

import geometry as geo
from technology import drawing_grid

PREFIX = 'joined__'                     # ``instance`` of the drawn shapes
STEP = {'bottom': (0, -1), 'top': (0, 1), 'left': (-1, 0), 'right': (1, 0)}


def groups(value):
    """Canonical ``[{net, terminals, width?, layer?, path?}]``; ValueError when malformed."""
    if value in (None, []):
        return []
    if not isinstance(value, list):
        raise ValueError('joined must be a list')
    out, by_net = [], {}
    for row in value:
        if isinstance(row, dict):
            extra = {k: row[k] for k in ('width', 'layer', 'layers', 'path') if row.get(k) is not None}
            net, terminals = row.get('net'), row.get('terminals')
            if isinstance(terminals, list):              # also written as {magnet, terminal}
                terminals = [[v.get('magnet'), v.get('terminal')] if isinstance(v, dict) and set(v) == {'magnet', 'terminal'} else v
                             for v in terminals]
        elif isinstance(row, (list, tuple)) and len(row) == 3:
            net, terminals, extra = row[2], [row[:2]], {}
        else:
            raise ValueError('a joined row is [magnet, terminal, net] or {net, terminals}')
        if not isinstance(net, str) or not net or not isinstance(terminals, list) or not all(
                isinstance(t, (list, tuple)) and len(t) == 2 and all(isinstance(v, str) and v for v in t) for t in terminals):
            raise ValueError('a joined net needs its name and [magnet, terminal] pairs')
        if net not in by_net:
            by_net[net] = dict(net=net, terminals=[])
            out.append(by_net[net])
        by_net[net]['terminals'] += [list(t) for t in terminals]
        by_net[net].update(extra)
    used = [tuple(t) for g in out for t in g['terminals']]
    if len(set(used)) != len(used):
        raise ValueError('a terminal is joined twice')
    for group in out:
        if len(group['terminals']) < 2:
            raise ValueError('net %s joins fewer than two terminals' % group['net'])
        layers = group.get('layers')
        if layers is not None and ('layer' in group or not isinstance(layers, list) or not layers
                                   or not all(isinstance(v, str) for v in layers) or len(set(layers)) != len(layers)):
            raise ValueError('net %s: layers is a list of different metals, given instead of layer' % group['net'])
        width, path = group.get('width'), group.get('path')
        if width is not None and (isinstance(width, bool) or not isinstance(width, (int, float)) or not width > 0):
            raise ValueError('net %s: width must be a positive number' % group['net'])
        if path is not None and (len(group['terminals']) != 2 or not isinstance(path, list) or not all(
                isinstance(p, (list, tuple)) and len(p) == 2 and all(isinstance(v, (int, float)) and math.isfinite(v) for v in p) for p in path)):
            raise ValueError('net %s: path is a list of points between two terminals' % group['net'])
    return out


def pins(joined, instance, model):
    """Flux pin IDs of ``instance`` that are joined."""
    import passive_registry
    return {passive_registry.resolve_leg(model, t[1]) for g in joined for t in g['terminals'] if t[0] == instance}


def _center(port):
    (x0, y0), (x1, y1) = port['bbox']
    return [(x0 + x1) / 2, (y0 + y1) / 2]


def _width(port):
    (x0, y0), (x1, y1) = port['bbox']
    return x1 - x0 if STEP.get(port.get('access_direction'), (0, 1))[1] else y1 - y0


def route(a, b, width):
    """Points between two pins: out of each along its access direction, one straight run or one jog."""
    (ax, ay), (bx, by) = _center(a), _center(b)
    da, db = STEP.get(a.get('access_direction')), STEP.get(b.get('access_direction'))
    if da is None or db is None:
        da = da or db or ((0, 1) if abs(by - ay) >= abs(bx - ax) else (1, 0))
        db = db or da
    if bool(da[0]) != bool(db[0]):                           # one leaves sideways: a single corner
        middle = [[bx, ay]] if da[0] else [[ax, by]]
    elif da[1]:
        if abs(ax - bx) < 1e-9:
            middle = []
        else:
            level = (ay + by) / 2 if da[1] == -db[1] else (max(ay, by) + 1.5 * width if da[1] > 0 else min(ay, by) - 1.5 * width)
            middle = [[ax, level], [bx, level]]
    else:
        if abs(ay - by) < 1e-9:
            middle = []
        else:
            level = (ax + bx) / 2 if da[0] == -db[0] else (max(ax, bx) + 1.5 * width if da[0] > 0 else min(ax, bx) - 1.5 * width)
            middle = [[level, ay], [level, by]]
    points = [[ax, ay]] + middle + [[bx, by]]
    return [p for i, p in enumerate(points) if not i or math.hypot(p[0] - points[i - 1][0], p[1] - points[i - 1][1]) > 1e-9]


def draw(joined, polygons, vias, ports, technology, error):
    """Draw every joined net into the TOP-frame shapes; returns (ports left, records).  ``error(code, message)`` reports."""
    import passive_registry
    grid = drawing_grid(technology)
    order = [layer['name'] for layer in technology.get('layers', [])]
    records, left = [], list(ports)
    taken = {q['net'] for q in polygons} | {p['name'] for p in ports}
    for group in joined:
        net = group['net']
        if net in taken:
            error('assembly_joined', 'The joined net %s is also a net or pin of Passive_TOP.' % net)
            continue
        ends = []
        for magnet, terminal in group['terminals']:
            found = [p for p in left if p.get('instance') == magnet and terminal in (p.get('source_name'), p.get('leg'), p.get('name'))
                     and p.get('role') not in ('pgs', 'design_ring')]
            if len(found) != 1:
                error('assembly_joined', '%s has %s for the joined net %s.' % (magnet, 'no terminal %s' % terminal if not found else 'several pins %s' % terminal, net))
                break
            ends.append(found[0])
        if len(ends) != len(group['terminals']):
            continue
        layers = group.get('layers') or [group.get('layer') or max((p['layer'] for p in ends), key=order.index)]
        unknown = [layer for layer in layers if layer not in order]
        if unknown:
            error('assembly_joined', 'The metal %s of the joined net %s is not in the technology.' % (', '.join(unknown), net))
            continue
        width = float(group.get('width') or max(_width(p) for p in ends))
        builder = geo.GeometryBuilder({'rule_policy': 'strict'}, {}, technology)
        name = PREFIX + net
        paths = []
        for a, b in zip(ends, ends[1:]):
            points = [_center(a)] + [list(map(float, p)) for p in group['path']] + [_center(b)] if group.get('path') else route(a, b, width)
            points = [[builder.snap(x), builder.snap(y)] for x, y in points]
            for layer in layers:
                builder.add_path(points, width, layer, 'legs', net, whole=True, feature='joined')
            paths.append(points)
        for port in ends:
            metals = sorted({port['layer'], *layers}, key=order.index)
            if len(metals) > 1:
                lower, upper = metals[0], metals[-1]
                builder.add_via_stack(_center(port), lower, upper, min(width, _width(port)), 'legs', net,
                                      vertical=bool(STEP.get(port.get('access_direction'), (0, 1))[1]))
        if builder.errors:
            for item in builder.errors:
                error('assembly_joined', 'Joined net %s: %s' % (net, item.get('message')))
            continue
        old = {p['net'] for p in ends}
        for item in polygons + vias + left:
            if item.get('net') in old:
                item['net'] = net
        made = builder.geometry['polygons']
        for item in made + builder.geometry['vias']:
            item['instance'] = name
        for item in made:
            if item.get('feature') == 'joined':
                item['contacts'] = [_center(port) for port in ends]
        polygons.extend(made)
        vias.extend(builder.geometry['vias'])
        left = [p for p in left if not any(p is q for q in ends)]
        records.append(dict(net=net, terminals=[list(t) for t in group['terminals']], layer=layers[0], width=width, paths=paths,
                            **({'layers': list(layers)} if len(layers) > 1 else {}),
                            length_um=round(sum(math.hypot(q[0] - p[0], q[1] - p[1]) for path in paths for p, q in zip(path, path[1:])), 3)))
    return left, records


def meets(first, second):
    """Whether two shapes of different owners may touch: a joined run and the leads of its own net, and a turn only right at
    a terminal the run starts from (a TAP whose contact lies on the winding itself)."""
    if first.get('net') != second.get('net'):
        return False
    runs = [str(item.get('instance') or '').startswith(PREFIX) for item in (first, second)]
    run, other = (first, second) if runs[0] else (second, first)
    return any(runs) and (all(runs) or other.get('part') != 'body' or _at_contact(run, other))


def _at_contact(run, turn):
    """The overlap of a run and a turn shape is the contact of one of the run's terminals."""
    a, b = (geo._bbox(q['points']) for q in (run, turn))
    overlap = max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])
    reach = float(run.get('width') or 0) + min(b[2] - b[0], b[3] - b[1])
    return any(geo._point_inside((x, y), turn['points']) and overlap[0] >= x - reach and overlap[1] >= y - reach
               and overlap[2] <= x + reach and overlap[3] <= y + reach for x, y in run.get('contacts') or [])
