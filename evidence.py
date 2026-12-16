"""Read back real OA geometry and compare it with the preview contract."""
import ast
from collections import Counter
import math
import re


def sexpr(text):
    tokens = re.findall(r'"(?:\\.|[^"\\])*"|[()]|[^\s()]+', text)
    index = 0

    def parse():
        nonlocal index
        token = tokens[index]
        index += 1
        if token == '(':
            result = []
            while tokens[index] != ')':
                result.append(parse())
            index += 1
            return result
        if token.startswith('"'):
            return ast.literal_eval(token)
        if token == 'nil':
            return None
        try:
            return float(token)
        except ValueError:
            return token
    result = parse()
    if index != len(tokens):
        raise ValueError('Unexpected trailing SKILL data')
    return result


def close_numbers(a, b, tol=1e-6):
    if isinstance(a, (tuple, list)) and isinstance(b, (tuple, list)):
        return len(a) == len(b) and all(close_numbers(x, y, tol) for x, y in zip(a, b))
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isclose(a, b, abs_tol=tol, rel_tol=0)
    return a == b


def verify_readback(readback, geometry, grid):
    rows = [line.split('\t') for line in readback.splitlines()]
    polygons = [row for row in rows if row[0] == 'POLYGON' and sexpr(row[1]) == 'polygon']
    expected_polygons = geometry['polygons']
    if len(polygons) != len(expected_polygons):
        raise RuntimeError('OA polygon count does not match the applied geometry.')
    # OA list order is implementation dependent; compare canonical cyclic rings.
    def canonical(points):
        points = [tuple(round(float(c), 6) for c in p) for p in points]
        if points[0] == points[-1]:
            points.pop()
        reverse = list(reversed(points))
        return min([tuple(points[i:] + points[:i]) for i in range(len(points))] +
                   [tuple(reverse[i:] + reverse[:i]) for i in range(len(reverse))])
    expected = sorted((p['layer'], p.get('net', 'GND'), canonical(p['points'])) for p in expected_polygons)
    actual = sorted((sexpr(r[2])[0], sexpr(r[5]), canonical(sexpr(r[3]))) for r in polygons)
    if actual != expected:
        raise RuntimeError('OA polygon coordinates, layers or nets do not match the applied geometry.')
    actual_vias = [row for row in rows if row[0] == 'VIA']
    if len(actual_vias) != len(geometry['vias']):
        raise RuntimeError('OA native via count does not match the applied geometry.')
    via_figures = [r for r in rows if r[0] == 'VIAFIG']
    # Newer readbacks carry an instance number on VIA (column 6) and VIAFIG (column 5):
    # two arrays of one definition at one origin (same net, different shape) are checked one by one.
    by_instance = all(len(r) > 6 for r in actual_vias) and all(len(r) > 5 for r in via_figures)
    total_cuts = 0
    unused = list(actual_vias)
    for via in sorted(geometry['vias'], key=lambda v: (v['via_def'], tuple(v['origin']))):
        span = [via['columns'] * via['cut_size'][0] + (via['columns']-1) * via['cut_spacing'][0],
                via['rows'] * via['cut_size'][1] + (via['rows']-1) * via['cut_spacing'][1]]
        enc = [max(via['lower_enclosure'][k], via['upper_enclosure'][k]) for k in (0, 1)]
        predicted = [[via['origin'][k] - span[k]/2 - enc[k] for k in (0, 1)],
                     [via['origin'][k] + span[k]/2 + enc[k] for k in (0, 1)]]
        placed = [r for r in unused if sexpr(r[1]) == via['via_def'] and close_numbers(sexpr(r[2]), via['origin'], grid/2)]
        if not placed:
            raise RuntimeError('OA native via definition or origin does not match the applied geometry.')
        fits = [r for r in placed if close_numbers(sexpr(r[3]), predicted, grid/2 + 1e-6)]
        row = next((r for r in fits if sexpr(r[5]) == via['net']), fits[0] if fits else placed[0])
        unused.remove(row)
        if sexpr(row[5]) != via['net']:
            raise RuntimeError('OA native via net does not match the applied geometry.')
        if not close_numbers(sexpr(row[3]), predicted, grid/2 + 1e-6):
            raise RuntimeError('OA native via enclosure dimensions do not match the calculated rules.')
        if by_instance:
            master_figures = [r for r in via_figures if r[5] == row[6]]
        else:
            master_figures = [r for r in via_figures
                              if sexpr(r[2]) == via['via_def'] and close_numbers(sexpr(r[1]), via['origin'])]
        # Master figures are local to the via origin. Check both conductor
        # layers: the combined via bbox only exposes the larger enclosure.
        for side in ('lower', 'upper'):
            enclosure = via[side + '_enclosure']
            expected_metal = [[-span[k]/2 - enclosure[k] for k in (0, 1)],
                              [span[k]/2 + enclosure[k] for k in (0, 1)]]
            actual_metal = [sexpr(r[4]) for r in master_figures if sexpr(r[3]) == via[side]]
            if not close_numbers(actual_metal, [expected_metal], grid/2 + 1e-6):
                raise RuntimeError('OA native via %s metal enclosure does not match the calculated rules.' % side)
        actual_cuts = sorted(sexpr(r[4]) for r in master_figures
                             if sexpr(r[3]) == via['cut_layer'])
        expected_cuts = []
        for iy in range(via['rows']):
            for ix in range(via['columns']):
                x = (ix - (via['columns'] - 1)/2) * (via['cut_size'][0] + via['cut_spacing'][0])
                y = (iy - (via['rows'] - 1)/2) * (via['cut_size'][1] + via['cut_spacing'][1])
                expected_cuts.append([[x - via['cut_size'][0]/2, y - via['cut_size'][1]/2],
                                      [x + via['cut_size'][0]/2, y + via['cut_size'][1]/2]])
        if not close_numbers(actual_cuts, sorted(expected_cuts), grid/2 + 1e-6):
            raise RuntimeError('OA native via rows/columns/cutSpacing/cutSize do not match the applied geometry.')
        total_cuts += via['rows'] * via['columns']
    cuts = [r for r in rows if r[0] == 'VIAFIG' and sexpr(r[3]) in {v['cut_layer'] for v in geometry['vias']}]
    if len(cuts) != total_cuts:
        raise RuntimeError('OA native via master cut count does not match the calculated array.')
    actual_ports = [r for r in rows if r[0] == 'PORT']
    # Same-named pins (several leg pins joined as one terminal) share one OA
    # terminal that carries one pin figure per geometry port.
    expected_terms = {}
    for port in geometry['ports']:
        expected_terms.setdefault(port['name'], []).append(port)
    if len(actual_ports) != len(expected_terms):
        raise RuntimeError('OA port count does not match the applied geometry.')
    by_name = {r[1]: r for r in actual_ports}
    pin_access = {}
    for r in rows:
        if r[0] == 'PINACCESS':
            pin_access.setdefault(r[1], []).append(r)
    for name, ports in expected_terms.items():
        row = by_name.get(name)
        boxes = sorted(port['bbox'] for port in ports)
        actual_boxes = sexpr(row[3]) if row else None
        if (not row or any(sexpr(row[2]) != port['net'] for port in ports) or not isinstance(actual_boxes, list) or
                len(actual_boxes) != len(boxes) or not close_numbers(sorted(actual_boxes), boxes, grid/2)):
            raise RuntimeError('OA port name, net, terminal binding or bounds do not match the applied geometry.')
        if sorted(map(str, sexpr(row[4]))) != sorted(str([port['layer'], 'drawing']) for port in ports):
            raise RuntimeError('OA port metal layer does not match the applied geometry.')
        wanted = sorted(port['access_direction'] for port in ports if port.get('access_direction'))
        if wanted:
            directions = pin_access.get(name, [])

            def access(value):
                # An internal pin (tap_lead none) is written with all four directions.
                value = sexpr(value)
                if isinstance(value, list) and sorted(map(str, value)) == ['bottom', 'left', 'right', 'top']:
                    return 'internal'
                return str(value[0]) if value else ''
            if (len(directions) != len(ports) or any(sexpr(d[3]) != 'inputOutput' for d in directions) or
                    sorted(access(d[2]) for d in directions) != wanted):
                raise RuntimeError('OA native pin access direction or terminal direction does not match the extraction contract.')
            # Pin by pin (as the EMX source readback matches GDS pins): each expected pin needs a read-back pin
            # with the same rectangle, layer and access direction.  Rows without a rectangle (older readbacks)
            # fall back to the per-terminal comparison above.
            if all(len(d) >= 6 for d in directions):
                remaining = list(directions)
                for port in ports:
                    found = next((d for d in remaining if close_numbers(sexpr(d[4]), port['bbox'], grid / 2) and
                                  str(sexpr(d[5])) == str([port['layer'], 'drawing']) and
                                  access(d[2]) == port.get('access_direction', access(d[2]))), None)
                    if found is None:
                        raise RuntimeError('OA pin %s: no read-back pin with the same rectangle, layer and access '
                                           'direction.' % name)
                    remaining.remove(found)
    expected_groups = Counter()
    for figures in (geometry['polygons'], geometry['vias'], geometry['ports']):
        for figure in figures:
            part = figure.get('part', 'body')
            part = 'pgs' if part in ('pgs', 'ground_route') else ('ring' if part == 'ring' else 'body')
            expected_groups['TFGEN_' + part.upper()] += 1
    actual_group_rows = [r for r in rows if r[0] == 'GROUP']
    actual_groups = {r[1]: int(r[2]) for r in actual_group_rows}
    if len(actual_group_rows) != len(expected_groups) or actual_groups != dict(expected_groups):
        raise RuntimeError('OA group names or figure counts do not match the applied geometry.')
    return {'polygons_equal': True, 'ports_equal': True, 'pin_access_directions_equal': True, 'native_via_bounds_equal': True,
            'native_metal_enclosures_equal': True, 'groups_equal': True,
            'native_cut_arrays_equal': True, 'native_cut_count': total_cuts,
            'grid': grid, 'readback': 'actual saved OA polygons and native via masters'}
