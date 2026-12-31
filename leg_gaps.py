"""Leg (terminal) gaps: exact drawing on the grid, allowed ranges and their measurement.

Shared by the generators (passive_symmetric and the builders of structure packs) and flux_api (check,
leg_gap_range, generate).  ``terminal_gap`` is the inner-edge distance of a winding's two legs (um), a lower bound the
caller needs (switched-capacitor array width plus clearance); the generator draws it exactly, rounded *up* to the
drawing grid, or reports ``leg_gap_infeasible`` with the range the current geometry allows.  It never draws a smaller
gap.  Structure packs install their own leg options here through structure_packs ``extend``.

Everything here except :func:`measure` is decided from the parameters alone.
"""
import math

import geometry as common

TOLERANCE = 1e-6

REASONS = {
    'leg_gap_infeasible': 'The requested leg gap cannot be drawn exactly with this geometry; the error carries the '
                          'allowed range (allowed_range).',
}


def legacy_quantization(p):
    """Stored designs written before exact leg gaps (import default 'legacy') keep the former rounding."""
    return isinstance(p, dict) and p.get('leg_quantization') == 'legacy'


def drawn_half(width, grid):
    """Half width a path of ``width`` is actually drawn with on the grid.

    Same expression as geometry._grid_offset_line for an axis segment: an odd
    number of grid steps cannot be split in two, so the drawn conductor is one
    grid narrower or wider than requested.  Leg positions use this, so the
    gap between drawn conductor edges is what the caller asked for.
    """
    return round(int(round((width / grid) / 2)) * grid, 9)


def pair_centre(gap, width, grid, legacy=False):
    """Leg-centre offset of a pair centred on x = 0 with inner-edge gap ``gap``.

    exact: smallest grid point whose drawn edges are >= gap apart; legacy:
    the former round((gap + width) / 2).
    """
    if legacy:
        return round(round((gap + width) / 2 / grid) * grid, 9)
    return grid_ceil(gap / 2 + drawn_half(width, grid), grid)


def pin_half(width, grid, legacy=False):
    """Half width of a leg's pin rectangle: the drawn conductor (legacy: width / 2 as before)."""
    return width / 2 if legacy else drawn_half(width, grid)


def grid_floor(value, grid):
    return round(math.floor(float(value) / grid + TOLERANCE) * grid, 9)


def grid_ceil(value, grid):
    return round(math.ceil(float(value) / grid - TOLERANCE) * grid, 9)


def field_domain(parameter):
    """(min, max) the schema accepts for the field that sets a gap (terminal_gap, per-winding gaps): the first
    registered structure that has the field (every structure that has a gap field gives it the same domain)."""
    import structures
    for definition in structures.MODEL_DEFINITIONS:
        for field in definition['parameter_schema']:
            if field['name'] == parameter and 'min' in field:
                return float(field['min']), float(field['max'])
    return 0.0, float('inf')


def record(net, parameter, value, source, drawn, high, grid, drc_min, topology_min=0.0):
    """allowed_range entry of one winding's leg gap (all um).

    min/max are the geometric range intersected with the input domain of the
    field that sets the gap, so both ends can be written back as they are.
    """
    lowest, highest = field_domain(parameter)
    high = min(high, grid_floor(highest, grid))
    drc_min = max(drc_min, lowest)
    low = max(drc_min, topology_min)
    return dict(winding=net, parameter=parameter, requested=value, source=source, drawn=drawn,
                min=round(low, 9), max=round(high, 9), topology_min=round(topology_min, 9),
                drc_min=round(drc_min, 9), grid=grid, feasible=high + TOLERANCE >= max(low, topology_min))


def check(builder, records):
    """leg_gap_infeasible errors for records whose requested gap is outside [topology_min, max].

    The DRC minimum stays a rule issue (terminal_spacing, warn/strict) as before.
    """
    found = False
    for item in records.values():
        value = item['requested']
        if value is None:
            continue
        grid = item['grid']
        high, low = item['max'], item['topology_min']
        if value > high + grid * TOLERANCE + 1e-9 or value < low - 1e-9:
            found = True
            allowed = dict(min=item['min'], max=item['max'], drc_min=item['drc_min'],
                           topology_min=item['topology_min'], grid=grid, winding=item['winding'],
                           parameter=item['parameter'])
            if high + 1e-9 < item['min']:
                span = 'no gap fits this geometry (the minimum %.3f um exceeds the maximum %.3f um)' % (item['min'], high)
            else:
                span = 'this geometry allows %.3f to %.3f um' % (item['min'], high)
            error = dict(part='legs', code='leg_gap_infeasible',
                         message='Leg gap of winding %s (%s = %.3f um) cannot be drawn exactly: %s (grid %g um). '
                                 'Increase the inner diameter, or change the gap or widths.'
                                 % (item['winding'], item['parameter'], value, span, grid),
                         fields=[item['parameter'], 'inner_diameter'], allowed_range=allowed)
            if error not in builder.errors:
                builder.errors.append(error)
        elif value < item['drc_min'] - 1e-9 and item['parameter'] != 'terminal_gap':
            # terminal_gap keeps the generator's own rule check.
            builder.rule_issue('legs', 'terminal_spacing', '%s must be at least %.4f um.'
                               % (item['parameter'], item['drc_min']), [item['parameter']])
    return found


def store(geometry, records):
    geometry.setdefault('metrics', {})['leg_gap_range'] = {net: dict(item) for net, item in records.items()}


# ----------------------------------------------------------------------------
# Measurement from drawn geometry (flux_api.generate reports it; tests audit
# with their own independent implementation).


def _vertical_run(geometry, port):
    """(x0, x1, y_far, y_near) of the straight vertical leg strip under a pin.

    Walks from the pin end towards the coil along the pin centre line while
    the strip continues and nothing of the same net widens it sideways (a
    turn into a ring or a horizontal run ends the straight leg).
    """
    (x0, y0), (x1, y1) = port['bbox']
    cx = (x0 + x1) / 2
    down = port.get('access_direction', 'bottom') != 'top'
    far = y0 if down else y1
    polys = [poly for poly in geometry.get('polygons', []) if poly.get('points') and poly['layer'] == port['layer']
             and poly.get('net') == port.get('net')]
    boxes = [(poly['points'], common._bbox(poly['points'])) for poly in polys]
    side = 0.01

    def metal(point):
        x, y = point
        return any(box[0] - 1e-6 <= x <= box[2] + 1e-6 and box[1] - 1e-6 <= y <= box[3] + 1e-6 and
                   common._point_inside(point, points) for points, box in boxes)
    step = max(1e-3, (x1 - x0) / 20)
    sign = 1 if down else -1
    y, near = far, far
    for unused in range(200000):
        probe = y + sign * step
        if not metal([cx, probe]) or metal([x0 - side, probe]) or metal([x1 + side, probe]):
            break
        y = near = probe
    return x0, x1, far, near


def measure(geometry):
    """Leg gap and clearance of every winding from the drawn pins and metal.

    For each winding with two signal pins: ``gap`` = inner-edge distance of
    the two pins; the region between the two legs, from the pin ends to where
    the shorter straight leg ends, must contain no metal of any net or layer
    (``clear``).  Returned per winding.
    """
    out = {}
    ports = [port for port in geometry.get('ports', []) if port.get('kind', 'signal') == 'signal'
             and port.get('net') not in (None, 'GND')]
    for net in sorted({port['net'] for port in ports}):
        pair = sorted((port for port in ports if port['net'] == net), key=lambda port: port['bbox'][0][0])
        if len(pair) != 2:
            continue
        left, right = (_vertical_run(geometry, port) for port in pair)
        gap = right[0] - left[1]
        down = pair[0].get('access_direction', 'bottom') != 'top'
        if down:
            y_low, y_high = max(left[2], right[2]), min(left[3], right[3])
        else:
            y_low, y_high = max(left[3], right[3]), min(left[2], right[2])
        region = [left[1], y_low, right[0], y_high]
        inside = []
        if region[2] - region[0] > 1e-6 and region[3] - region[1] > 1e-6:
            shrunk = [region[0] + 1e-4, region[1] + 1e-4, region[2] - 1e-4, region[3] - 1e-4]
            rect = common._rect(shrunk)
            for poly in geometry.get('polygons', []):
                if not poly.get('points'):
                    continue
                box = common._bbox(poly['points'])
                if box[2] < shrunk[0] or box[0] > shrunk[2] or box[3] < shrunk[1] or box[1] > shrunk[3]:
                    continue
                if common.polygon_distance(rect, poly['points']) <= 1e-9:
                    inside.append(dict(net=poly.get('net'), layer=poly['layer'], feature=poly.get('feature'),
                                       part=poly.get('part')))
        out[net] = dict(pins=[port['name'] for port in pair], gap=round(gap, 9), clear=not inside,
                        region=[round(v, 9) for v in region], intruders=inside[:8])
    return out


def __getattr__(name):
    # names structure packs install here (structure_packs extend) are looked up after loading the packs
    import structure_rules
    return structure_rules.lazy_extension(__name__, name)
