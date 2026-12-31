"""Side runs of a terminal leg (``active.leg_branches``): metal of Passive_TOP from a leg to a contact beside it.

One row: ``{magnet, leg, net?, layer | layers, width_um, path_um}`` in the frame of ``legs[].path_um``.  The first point lies
on the leg, the last one is the free end; 0/45/90 degree segments.  ``layers`` draws the run on several metals, strapped at both
ends.  Contacts on a branch are ordinary connection points of the same leg, on a metal of the branch.  A branch belongs to the net
of its leg, and both ends of a winding are one net, so what it may touch is decided by shape: its own leg only.
"""
import math

import geometry as geo
import leg_pins
from technology import drawing_grid

FEATURE = 'leg_branch'


def _error(code, message, **extra):
    return dict(part='legs', code=code, message=message, fields=['legs'], **extra)


def rows(value):
    """Canonical rows; ValueError when malformed."""
    if value in (None, []):
        return []
    if not isinstance(value, list):
        raise ValueError('leg_branches must be a list')
    out = []
    for item in value:
        if not isinstance(item, dict) or not all(isinstance(item.get(k), str) and item.get(k) for k in ('magnet', 'leg')):
            raise ValueError('a leg branch needs its magnet and leg')
        who = 'leg branch of %s.%s' % (item['magnet'], item['leg'])
        layers = item.get('layers', [item['layer']] if item.get('layer') else None)
        if not isinstance(layers, list) or not layers or not all(isinstance(v, str) and v for v in layers) \
                or len(set(layers)) != len(layers) or (item.get('layer') and 'layers' in item):
            raise ValueError('%s: give layer, or layers as a list of different metals' % who)
        width, path = item.get('width_um'), item.get('path_um')
        if isinstance(width, bool) or not isinstance(width, (int, float)) or not width > 0:
            raise ValueError('%s: width_um must be a positive number' % who)
        if not isinstance(path, list) or len(path) < 2 or not all(
                isinstance(p, (list, tuple)) and len(p) == 2
                and all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in p) for p in path):
            raise ValueError('%s: path_um needs at least two points' % who)
        for a, b in zip(path, path[1:]):
            dx, dy = abs(b[0] - a[0]), abs(b[1] - a[1])
            if max(dx, dy) < 1e-9 or (min(dx, dy) > 1e-9 and abs(dx - dy) > 1e-6):
                raise ValueError('%s: segment %s -> %s is not 0/45/90 degrees' % (who, list(a), list(b)))
        out.append(dict(magnet=item['magnet'], leg=item['leg'], layers=list(layers), width_um=float(width),
                        path_um=[[float(v) for v in p] for p in path], **({'net': item['net']} if item.get('net') else {})))
    return out


def _own(poly, leg):
    """A shape of the leg itself: redrawn (tagged) or generated (the same centre line)."""
    if poly.get('leg') == leg['id'] and poly.get('feature') in ('assembly_leg', 'leg_stub', 'leg_transition'):
        return True
    line = poly.get('centerline')
    return bool(line) and poly['layer'] == leg['layer'] and any(leg_pins._length(line) > 0 and all(
        abs(p[0] - q[0]) < 1e-6 and abs(p[1] - q[1]) < 1e-6 for p, q in zip(way, leg['centerline'])) and len(way) == len(leg['centerline'])
        for way in (line, line[::-1]))


def draw(geometry, branches, legs, design, technology, errors, name):
    """Draw ``branches`` (rows with ``path`` in the instance frame) into ``geometry``; returns their records."""
    if not branches:
        return []
    grid = drawing_grid(technology)
    order = [layer['name'] for layer in technology.get('layers', [])]
    rules = {layer['name']: layer for layer in technology.get('layers', [])}
    records = []
    for index, item in enumerate(branches):
        who = '%s: branch %d of leg %s' % (name, index + 1, item['leg'])
        leg = legs.get(item['leg'])
        if leg is None or leg['part'] != 'legs':
            errors.append(_error('assembly_leg_branch', '%s: there is no such signal leg.' % who, instance=name))
            continue
        unknown = [layer for layer in item['layers'] if layer not in order]
        if unknown:
            errors.append(_error('assembly_leg_branch', '%s: %s is not in the technology.' % (who, ', '.join(unknown)), instance=name))
            continue
        path = [[round(round(v / grid) * grid, 9) for v in p] for p in item['path']]
        metal = [q['points'] for q in geometry['polygons'] if q['layer'] == leg['layer'] and _own(q, leg)]
        if not any(geo._point_inside(tuple(path[0]), points) for points in metal):
            errors.append(_error('assembly_leg_branch_off_leg', '%s: its first point %s is not on the %s metal of the leg.'
                                 % (who, (item.get('path_um') or path)[0], leg['layer']), instance=name))
            continue
        width = item['width_um']
        builder = geo.GeometryBuilder(dict(design['parameters'], rule_policy='strict'), design['layers'], technology)
        for layer in item['layers']:
            builder.add_path(path, width, layer, 'legs', leg['net'], whole=True, feature=FEATURE, leg=leg['id'], branch=index)
        (ax, ay), (bx, by) = path[0], path[1]
        for point, metals, wide, vertical in (
                (path[0], {leg['layer'], *item['layers']}, min(width, leg['width']), abs(by - ay) >= abs(bx - ax)),
                (path[-1], set(item['layers']), width, abs(path[-1][1] - path[-2][1]) >= abs(path[-1][0] - path[-2][0]))):
            metals = sorted(metals, key=order.index)
            if len(metals) > 1:
                builder.add_via_stack(point, metals[0], metals[-1], wide, 'legs', leg['net'], vertical=vertical)
        if builder.errors:
            errors.extend(_error('assembly_leg_branch', '%s: %s' % (who, e.get('message')), instance=name) for e in builder.errors)
            continue
        made = builder.geometry['polygons']
        for shape in made + builder.geometry['vias']:
            shape.update(leg=leg['id'], branch=index)
            shape.setdefault('feature', FEATURE)
        for shape in made:
            for other in geometry['polygons']:
                if other['layer'] != shape['layer'] or (other.get('leg') == leg['id'] and other.get('branch') is not None) or _own(other, leg):
                    continue
                need = geo._spacing(rules.get(shape['layer'], {}), max(width, float(other.get('width') or 0)), 1e9, False)
                box, obox = geo._bbox(shape['points']), geo._bbox(other['points'])
                if geo._bbox_distance(box, obox) >= need:
                    continue
                gap = geo.polygon_distance(shape['points'], other['points'], limit=need)
                if gap < need - 1e-6:
                    errors.append(_error('assembly_leg_branch_short' if gap <= 1e-8 else 'assembly_leg_branch_spacing',
                                         '%s: on %s it is %.3f um from %s %s; it needs %.3f um.' % (
                                             who, shape['layer'], gap, other.get('part'), other.get('feature') or other.get('leg') or '', need),
                                         instance=name, layer=shape['layer']))
                    break
        geometry['polygons'].extend(made)
        geometry['vias'].extend(builder.geometry['vias'])
        along, _offset, _beyond = leg_pins.project(leg, path[0])
        records.append(dict(leg=leg['id'], net=leg['net'], layers=list(item['layers']), width=width, path=path, from_root_um=round(along, 6),
                            length_um=round(sum(math.hypot(q[0] - p[0], q[1] - p[1]) for p, q in zip(path, path[1:])), 6)))
    return records


def port(records, leg_id, pin, geometry, grid):
    """The pin when its rectangle lies on a branch of the leg (on the pin's layer), else None."""
    if pin.get('bbox') is None:
        return None
    box = [[round(round(v / grid) * grid, 9) for v in p] for p in pin['bbox']]
    for record in records:
        if record['leg'] != leg_id:
            continue
        for layer in record['layers']:
            if pin.get('layer') not in (None, layer):
                continue
            metal = [q['points'] for q in geometry['polygons'] if q['layer'] == layer and q.get('leg') == leg_id
                     and q.get('feature') == FEATURE]
            if not geo.rect_coverage([*box[0], *box[1]], metal)[0]:
                continue
            line = dict(centerline=record['path'], length=record['length_um'])
            along, _offset, _beyond = leg_pins.project(line, [(box[0][0] + box[1][0]) / 2, (box[0][1] + box[1][1]) / 2])
            contact = pin.get('contact') or 'bottom'
            return dict(name=pin['name'], layer=layer, bbox=box, net=record['net'], part='legs', kind='signal', winding=None, endpoint=None,
                        access_direction='internal', leg=leg_id, leg_ratio=0.0, leg_distance=0.0, custom_leg_pin=True, position_mode='bbox',
                        leg_from_root=round(record['from_root_um'] + along, 6), declared_bbox=True, contact=contact, emx_contact=contact)
    return None
